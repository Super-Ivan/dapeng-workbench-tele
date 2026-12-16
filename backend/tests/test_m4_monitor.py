"""片区动态（M4）的接口级与规则级测试。

对应 `m4-monitor.md` §8 的 18 条验收标准，外加几组「错了很难被发现」的边界。
五组最值得留意的守卫：

1. **幂等靠数据库而非「先查后插」** —— 用「同一批内重复两条」与「第二批带重复」两种
   路径把 `content_hash` UNIQUE 约束钉住。去重一旦退回应用层预查，并发下必然漏网。
2. **未知枚举必须降级承接** —— `event_type=unknown_type` 落 `other`、`confidence` 落
   `none`，且接口**不返回错误**。这条被误改成「校验拒绝」就会让采集层整批 100 条全灭，
   正是契约纪律明令禁止的结果。
3. **新鲜度里「最近批次失败」优先于时长** —— 「5 小时前成功、刚刚这班全失败」必须报红。
   只按时长判断会显示绿灯，把「采集已中断」藏起来。
4. **转商机不重复创建** —— 第二次调用返回既有商机而非新建。§4.3 约束表与验收口径
   本身有冲突（见 `services/monitor.py` 模块文档第 4 条），这里用验收口径把设计锁住。
5. **通知失败不得残留 `running` 批次** —— 否则一次触发失败会让手动采集永久不可用。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from fastapi.testclient import TestClient

from app.enums import Confidence, EventType, IngestStatus
from app.services.ingest import (
    compute_content_hash,
    normalize_confidence,
    normalize_event_type,
)
from tests.conftest import TEST_AGENT_TOKEN, TEST_INGEST_TOKEN

TODAY = date.today()


# ============================================================
# 辅助
# ============================================================


def _ingest_h() -> dict[str, str]:
    return {"Authorization": f"Bearer {TEST_INGEST_TOKEN}"}


def _agent_h() -> dict[str, str]:
    return {"Authorization": f"Bearer {TEST_AGENT_TOKEN}"}


def _event(title: str, **kw) -> dict:
    """一条契约事件载荷（§2.7）。默认是一份「文旅升级/strong」的高价值采购公告。"""
    base: dict = {
        "title": title,
        "event_date": TODAY.isoformat(),
        "source": "新区政府采购",
        "source_group": "procurement",
        "event_type": EventType.PROCUREMENT.value,
        "confidence": Confidence.STRONG.value,
    }
    base.update(kw)
    return base


def _start_run(client: TestClient, *, slot: str = "morning") -> int:
    resp = client.post(
        "/api/ingest/runs",
        headers=_ingest_h(),
        json={"slot": slot, "trigger": "scheduled"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["run_id"]


def _post_events(client: TestClient, run_id: int, events: list[dict]):
    return client.post(
        "/api/ingest/events",
        headers=_ingest_h(),
        json={"contract_version": "1.1", "run_id": run_id, "events": events},
    )


def _finish(client: TestClient, run_id: int, **kw):
    payload = {"status": "success", **kw}
    return client.post(
        f"/api/ingest/runs/{run_id}/finish", headers=_ingest_h(), json=payload
    )


def _seed_events(client: TestClient, events: list[dict]) -> int:
    """开一个批次、写入事件并结束，返回 run_id。"""
    run_id = _start_run(client)
    resp = _post_events(client, run_id, events)
    assert resp.status_code == 200, resp.text
    _finish(client, run_id)
    return run_id


def _make_customer(api, code: str, name: str, manager_id: int | None = None) -> int:
    payload: dict = {"direct_sales_code": code, "name": name}
    if manager_id is not None:
        payload["manager_id"] = manager_id
    resp = api.post("/api/customers", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _make_run(
    status: str,
    *,
    finished_ago: timedelta | None = None,
    started_ago: timedelta | None = None,
    error_msg: str | None = None,
    **counts,
) -> int:
    """直接落一条采集批次（供新鲜度 / 趋势断言）。

    刻意直连库：本文件测的是「工作台如何解读采集状态」与「看板如何呈现」，
    用 `/api/ingest/*` 造数会把契约本身的失败耦进这些测试。
    """
    from app.database import SessionLocal
    from app.models.mixins import now
    from app.models.monitor import MonitorIngestRun

    with SessionLocal() as db:
        finished_at = None if finished_ago is None else now() - finished_ago
        started_at = now() - (started_ago or finished_ago or timedelta(hours=1))
        run = MonitorIngestRun(
            slot="morning",
            trigger="scheduled",
            started_at=started_at,
            finished_at=finished_at,
            status=status,
            error_msg=error_msg,
            **counts,
        )
        db.add(run)
        db.commit()
        return run.id


def _event_id_by_title(api, title: str) -> int:
    # include_noise=True：本文件既有非噪音也有噪音事件，统一口径取 id，
    # 否则噪音用例会栽在「找不到事件」上（默认不展示噪音是 §5.2 的正确行为）
    resp = api.get(
        "/api/monitor/events", params={"keyword": title, "page_size": 50, "include_noise": True}
    )
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    matched = [item for item in items if item["title"] == title]
    assert matched, f"未找到事件：{title}"
    return matched[0]["id"]


# ============================================================
# 纯函数：指纹 / 枚举降级
# ============================================================


def test_content_hash_normalizes_whitespace_only() -> None:
    """指纹只归一空白，不动标点与大小写。

    来源站点常把同一标题在换行/全角空格上写得不一样，不归一会入库两条；
    但更激进的归一（去标点、转小写）会把「一期」「二期」这类真正不同的公告合并。
    """
    a = compute_content_hash("旧城改造项目 采购公告", TODAY)
    b = compute_content_hash("旧城改造项目\n采购公告", TODAY)
    c = compute_content_hash("旧城改造项目\t采购公告", TODAY)
    d = compute_content_hash("旧城改造项目采购公告（二期）", TODAY)

    assert a == b == c
    assert a != d


def test_content_hash_separates_by_date() -> None:
    """同一标题、不同日期是两条不同事件。"""
    assert compute_content_hash("采购公告", TODAY) != compute_content_hash(
        "采购公告", TODAY - timedelta(days=1)
    )


def test_unknown_enum_degrades() -> None:
    """未知枚举降级：`event_type`→other，`confidence`→none；已知名的原样保留。"""
    assert normalize_event_type("unknown_type") == EventType.OTHER.value
    assert normalize_event_type(EventType.SIGNING.value) == EventType.SIGNING.value
    assert normalize_confidence("maybe") == Confidence.NONE.value
    assert normalize_confidence(Confidence.CANDIDATE.value) == Confidence.CANDIDATE.value


# ============================================================
# 采集契约：写入面（仅 INGEST_TOKEN）
# ============================================================


def test_start_run_returns_run_id(client: TestClient) -> None:
    resp = client.post("/api/ingest/runs", headers=_ingest_h(), json={"slot": "morning"})

    assert resp.status_code == 201, resp.text
    assert isinstance(resp.json()["run_id"], int)


def test_ingest_events_counts_created_and_skipped(client: TestClient) -> None:
    """验收 3：50 条里 5 条已存在 → 新增 45、跳过 5，库内不产生重复。"""
    run_a = _start_run(client)
    existing = [_event(f"已存在公告 {i}") for i in range(5)]
    assert _post_events(client, run_a, existing).json()["created"] == 5

    run_b = _start_run(client)
    batch = existing + [_event(f"新公告 {i}") for i in range(45)]
    result = _post_events(client, run_b, batch).json()

    assert result["received"] == 50
    assert result["created"] == 45
    assert result["skipped"] == 5
    assert result["failed"] == 0

    # 库内不重复：全量拉取确认无标题重复
    all_items = client.get(
        "/api/monitor/events", headers=_login_headers(client), params={"page_size": 100}
    )
    assert all_items.status_code == 200, all_items.text
    titles = [item["title"] for item in all_items.json()["items"]]
    assert len(titles) == len(set(titles)) == 50


def test_duplicate_inside_single_batch_is_skipped(client: TestClient) -> None:
    """同一批内重复两条也只落一条 —— 这正是「不是先查后插」的证据。"""
    run_id = _start_run(client)
    result = _post_events(client, run_id, [_event("重复标题"), _event("重复标题")]).json()

    assert result["created"] == 1
    assert result["skipped"] == 1


def test_events_batch_over_limit_is_rejected(client: TestClient) -> None:
    """每批 ≤100 是硬约束：这不是「降级承接」场景，而是调用方该分片却没分片。"""
    run_id = _start_run(client)
    resp = _post_events(client, run_id, [_event(f"事件 {i}") for i in range(101)])

    assert resp.status_code == 422


def test_unknown_event_type_degrades_and_keeps_raw_data(client: TestClient) -> None:
    """验收 4：未知 `event_type` → 落 other、`raw_data` 完整保留、接口不返回错误。"""
    run_id = _start_run(client)
    resp = _post_events(
        client,
        run_id,
        [
            _event(
                "某新型公告",
                event_type="unknown_type",
                raw_data={"origin": "新来源", "type_label": "新型公告"},
            )
        ],
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["created"] == 1

    event_id = _event_id_by_title_from_client(client, "某新型公告")
    detail = client.get(f"/api/monitor/events/{event_id}", headers=_login_headers(client)).json()
    assert detail["event_type"] == EventType.OTHER.value
    assert detail["raw_data"]["origin"] == "新来源"


def test_unknown_confidence_degrades_to_none(client: TestClient) -> None:
    run_id = _start_run(client)
    _post_events(client, run_id, [_event("置信度怪值公告", confidence="super-strong")])

    event_id = _event_id_by_title_from_client(client, "置信度怪值公告")
    detail = client.get(f"/api/monitor/events/{event_id}", headers=_login_headers(client)).json()
    assert detail["confidence"] == Confidence.NONE.value


def test_event_referencing_unknown_project_keeps_event(client: TestClient, seed_org) -> None:
    """**不编造**：项目不在池中就置空，但事件不丢。

    契约 1.7 下事件提交的 `chain`/`track` 是遗留字段：受理但**忽略、不入库**。
    项目匹配不上 → `project_id` 置空 → 事件「未归类」（`sector_id` NULL）。
    """
    run_id = _start_run(client)
    _post_events(
        client,
        run_id,
        [
            _event(
                "神秘项目采购公告",
                project_id="not-in-pool",
                chain="滨海文旅链",
                track="海洋",
            )
        ],
    )

    event_id = _event_id_by_title_from_client(client, "神秘项目采购公告")
    detail = client.get(f"/api/monitor/events/{event_id}", headers=_login_headers(client)).json()
    assert detail["project"] is None
    # 遗留字段被忽略：不报错、不入库、不返回
    assert "chain" not in detail and "track" not in detail
    # 无匹配项目 → 未归类
    assert detail["sector_id"] is None
    assert detail["sector_name"] is None


def test_legacy_chain_track_accepted_ignored_not_stored(client: TestClient, seed_org) -> None:
    """契约 1.7 兼容：提交含 `chain`/`track` 的事件 → 受理、字段被忽略、不入库、不报错。"""
    from app.models.monitor import MonitorEvent

    run_id = _start_run(client)
    resp = _post_events(
        client,
        run_id,
        [
            _event(
                "带遗留字段的公告",
                chain="某片区链",
                track="某赛道",
            )
        ],
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["created"] == 1, "含遗留字段的事件必须被受理"

    event_id = _event_id_by_title_from_client(client, "带遗留字段的公告")
    detail = client.get(f"/api/monitor/events/{event_id}", headers=_login_headers(client)).json()
    assert "chain" not in detail and "track" not in detail

    # 模型与表上都不再存在这两列（迁移删列）——字段被彻底忽略
    assert not hasattr(MonitorEvent, "chain") and not hasattr(MonitorEvent, "track")
    columns = {c.name for c in MonitorEvent.__table__.columns}
    assert "chain" not in columns and "track" not in columns


def test_event_sector_inherits_from_matched_project(client: TestClient, seed_org) -> None:
    """事件有项目 → `sector_id` 来自项目；无项目 → NULL（未归类）。"""
    _seed_project(client, "inh-1", "继承板块项目", "海洋经济")

    run_id = _start_run(client)
    _post_events(
        client,
        run_id,
        [
            _event("继承板块公告", project_id="inh-1"),
            _event("未归类公告"),
        ],
    )

    matched = client.get(
        f"/api/monitor/events/{_event_id_by_title_from_client(client, '继承板块公告')}",
        headers=_login_headers(client),
    ).json()
    unmatched = client.get(
        f"/api/monitor/events/{_event_id_by_title_from_client(client, '未归类公告')}",
        headers=_login_headers(client),
    ).json()

    assert matched["project"] is not None
    assert matched["sector_name"] == "海洋经济"
    assert matched["sector_id"] == matched["project"]["sector_id"]

    assert unmatched["project"] is None
    assert unmatched["sector_id"] is None
    assert unmatched["sector_name"] is None


def test_finish_run_ignores_reported_event_count(client: TestClient) -> None:
    """`event_count` 以库内为准：上报 999 也不采信（看板数字必须与列表对得上）。"""
    run_id = _start_run(client)
    _post_events(client, run_id, [_event("唯一公告")])
    body = _finish(client, run_id, event_count=999, merged_count=1).json()

    assert body["event_count"] == 1
    assert body["status"] == IngestStatus.SUCCESS.value


def test_finish_run_unknown_status_degrades_to_partial(client: TestClient) -> None:
    """批次必须落到终态：未知 status → partial（不是 failed，事件可能已写入）。"""
    run_id = _start_run(client)
    body = _finish(client, run_id, status="weird_status").json()

    assert body["status"] == IngestStatus.PARTIAL.value


def test_finish_run_enqueues_daily_report_idempotently(client: TestClient) -> None:
    """产出事件的批次投递日报任务；重复 finish 不堆积（部分唯一索引保证）。"""
    run_id = _start_run(client)
    _post_events(client, run_id, [_event("日报素材公告")])
    _finish(client, run_id, status=IngestStatus.SUCCESS.value)
    _finish(client, run_id, status=IngestStatus.SUCCESS.value)  # 重放

    tasks = client.get(
        "/api/tasks", headers=_agent_h(), params={"task_type": "daily_report"}
    ).json()
    assert tasks["total"] == 1


# ============================================================
# 项目池同步与板块归属（ADR-010：板块是唯一分组轴）
# ============================================================


def test_project_sector_assignment_from_contract(client: TestClient, seed_org) -> None:
    """验收 13（改写）：项目提交 `sector` → 项目落到对应板块；事件继承之。"""
    from app.models.customer import Sector

    client.post(
        "/api/ingest/projects",
        headers=_ingest_h(),
        json={
            "projects": [
                {
                    "id": "t-sec",
                    "name": "板块归属项目",
                    "priority": "A",
                    "sector": "政务与公共服务",
                }
            ]
        },
    )
    _seed_events(client, [_event("板块继承公告", project_id="t-sec")])

    detail = client.get(
        f"/api/monitor/projects/t-sec", headers=_login_headers(client)
    ).json()
    assert detail["sector_name"] == "政务与公共服务"
    assert detail["sector_id"] is not None

    # 命中该项目的事件继承其板块
    event_id = _event_id_by_title_from_client(client, "板块继承公告")
    event = client.get(
        f"/api/monitor/events/{event_id}", headers=_login_headers(client)
    ).json()
    assert event["project"]["sector_name"] == "政务与公共服务"
    assert event["sector_id"] == detail["sector_id"]


def test_project_sync_creates_updates_and_deactivates(client: TestClient, seed_org) -> None:
    """覆盖式幂等：清单里没有的项目被**停用**（不删除，历史事件仍指向它）。

    契约 1.7：`chain` / `track` 仍可提交，但被忽略、不入库。
    """
    first = client.post(
        "/api/ingest/projects",
        headers=_ingest_h(),
        json={
            "contract_version": "1.1",
            "projects": [
                {
                    "id": "t-alpha",
                    "name": "测试项目甲",
                    "priority": "A",
                    "chain": "遗留链",
                    "track": "遗留赛道",
                    "sector": "文旅升级",
                },
                {
                    "id": "t-beta",
                    "name": "测试项目乙",
                    "priority": "B",
                    "chain": "遗留链",
                    "track": "遗留赛道",
                },
            ],
        },
    ).json()

    assert first["created"] == 2
    assert first["updated"] == 0
    assert "unmapped_tracks" not in first, "遗留字段清单已随赛道废弃而移除"

    second = client.post(
        "/api/ingest/projects",
        headers=_ingest_h(),
        json={
            "contract_version": "1.1",
            "projects": [
                {
                    "id": "t-alpha",
                    "name": "测试项目甲（改名）",
                    "priority": "A",
                    "sector": "文旅升级",
                }
            ],
        },
    ).json()

    assert second["updated"] == 1
    assert second["deactivated"] == 1

    # 遗留字段被忽略：项目不带 chain/track
    body = client.get("/api/monitor/projects", headers=_login_headers(client)).json()
    alpha = next(p for p in body["items"] if p["id"] == "t-alpha")
    assert "chain" not in alpha and "track" not in alpha


def test_project_sync_empty_list_is_ignored(client: TestClient, seed_org) -> None:
    """空清单是上游异常信号：只记 warning、不误清项目池。"""
    client.post(
        "/api/ingest/projects",
        headers=_ingest_h(),
        json={
            "projects": [
                {
                    "id": "t-keep",
                    "name": "保留项目",
                    "priority": "A",
                    "sector": "文旅升级",
                }
            ]
        },
    )

    result = client.post(
        "/api/ingest/projects", headers=_ingest_h(), json={"projects": []}
    ).json()

    assert result["deactivated"] == 0
    projects = client.get("/api/monitor/projects", headers=_login_headers(client)).json()
    assert any(p["id"] == "t-keep" for p in projects["items"])


def test_projects_list_no_longer_exposes_chain_or_track(client: TestClient, seed_org) -> None:
    """项目池不再返回 chain/track/unmapped_tracks（ADR-010 R3）。"""
    client.post(
        "/api/ingest/projects",
        headers=_ingest_h(),
        json={
            "projects": [
                {
                    "id": "t-clean",
                    "name": "干净项目",
                    "priority": "A",
                    "chain": "遗留链",
                    "track": "遗留赛道",
                    "sector": "文旅升级",
                }
            ]
        },
    )

    body = client.get("/api/monitor/projects", headers=_login_headers(client)).json()

    assert "chains" not in body and "chain_count" not in body and "unmapped_tracks" not in body
    item = next(p for p in body["items"] if p["id"] == "t-clean")
    assert "chain" not in item and "track" not in item

    status = client.get("/api/monitor/status", headers=_login_headers(client)).json()
    assert "unmapped_tracks" not in status


def test_projects_list_exposes_aliases_for_search(client: TestClient, seed_org) -> None:
    """列表端点必须透出 aliases，否则前端「按项目名/别名搜索」静默失效。

    `ProjectDetailOut` 早有该字段，但列表响应此前没有 —— 别名搜索只在点开
    详情后才有数据可查，列表页的搜索框等于白摆。
    """
    client.post(
        "/api/ingest/projects",
        headers=_ingest_h(),
        json={
            "projects": [
                {
                    "id": "t-alias",
                    "name": "别名项目",
                    "priority": "A",
                    "sector": "文旅升级",
                    "aliases": ["别名甲", "别名乙"],
                },
                {
                    "id": "t-noalias",
                    "name": "无别名项目",
                    "priority": "B",
                    "sector": "文旅升级",
                },
            ]
        },
    )

    body = client.get("/api/monitor/projects", headers=_login_headers(client)).json()
    items = {p["id"]: p for p in body["items"]}

    assert items["t-alias"]["aliases"] == ["别名甲", "别名乙"]
    # 无别名的项目字段必须存在（值为 None），不靠前端判断字段是否缺失
    assert "aliases" in items["t-noalias"]
    assert items["t-noalias"]["aliases"] is None


# ============================================================
# 读取面：新鲜度
# ============================================================


def test_freshness_unknown_without_any_run(api, seed_org) -> None:
    body = api.get("/api/monitor/latest").json()
    assert body["freshness"]["status"] == "unknown"
    assert "尚无成功采集记录" in body["freshness"]["message"]


def test_freshness_fresh_warning_stale_by_lag(api, seed_org) -> None:
    """验收 15：30 小时前成功 → 红；15 小时前成功 → 黄；3 小时前 → 绿。"""
    _make_run("success", finished_ago=timedelta(hours=3))
    assert api.get("/api/monitor/latest").json()["freshness"]["status"] == "fresh"

    _make_run("success", finished_ago=timedelta(hours=15))
    assert api.get("/api/monitor/latest").json()["freshness"]["status"] == "warning"

    _make_run("success", finished_ago=timedelta(hours=30))
    assert api.get("/api/monitor/latest").json()["freshness"]["status"] == "stale"


def test_partial_batch_counts_as_fresh(api, seed_org) -> None:
    """`partial` 批次必须算作「数据更新过」，否则新鲜度会持续误报。

    这是实施管道时发现的真实缺陷：原先只认 `success`，于是只要有任何一路来源
    长期不可用（典型：某交易平台需浏览器而部署环境没装 Playwright），
    每次采集都是 `partial` → 新鲜度永远找不到"最近成功"→
    看板长期显示「采集已中断」，而数据其实每天都在正常进来。
    一个持续误报的指示器等于没有指示器。
    """
    _make_run("success", finished_ago=timedelta(hours=48))
    _make_run("partial", finished_ago=timedelta(hours=2), error_msg=None)

    freshness = api.get("/api/monitor/latest").json()["freshness"]
    assert freshness["status"] == "fresh"
    assert freshness["lag_hours"] is not None and freshness["lag_hours"] < 12


def test_consecutive_failures_uses_same_baseline_as_freshness(api, seed_org) -> None:
    """连续失败数「自最近一次产出数据以来」计数，基准与新鲜度一致。

    ⚠️ 这里要区分两个**不同**的问题，它们用不同判据、可能给出不同结论：
    - 「**最新一班**怎么样」→ 看最近一次批次的状态（§4.4：全部失败就报红，
      不受时长影响 —— 失败是事实，必须立刻可见）；
    - 「**数据最后成功进来是什么时候**」→ 看最近一次 `success`/`partial` 的时间
      （决定 12h/24h 的黄红档）。

    两者不矛盾：下面这个场景里「最新一班失败了」（该报红），
    但「10 小时前刚成功过一批」（所以连续失败数只有 1，且时间差本身没超阈值）。
    """
    _make_run("partial", finished_ago=timedelta(hours=10))
    _make_run("failed", finished_ago=timedelta(hours=5))

    status = api.get("/api/monitor/status").json()
    # partial 计为「产出过数据」→ 其后只有 1 次 failed 计入连续失败
    assert status["consecutive_failures"] == 1
    # 而最新一班是全失败 → 按 §4.4 报红（与上面的口径不冲突）
    assert status["freshness"]["status"] == "stale"
    assert status["freshness"]["last_success_at"] is not None


def test_freshness_red_when_latest_run_failed(api, seed_org) -> None:
    """验收 2：最近一次批次全部失败 → 红，且**不受「距上次成功多久」影响**。

    只按时长判断会把「刚失败」显示成绿灯，把采集中断藏起来。
    """
    _make_run("success", finished_ago=timedelta(hours=1))
    _make_run("failed", finished_ago=timedelta(minutes=5), error_msg="全部来源不可达")

    freshness = api.get("/api/monitor/latest").json()["freshness"]
    assert freshness["status"] == "stale"
    assert "全部来源失败" in freshness["message"]
    assert "全部来源不可达" in freshness["message"]


# ============================================================
# 读取面：事件与统计
# ============================================================


def test_stats_and_list_share_scope(api, seed_org, client) -> None:
    """统计卡片与事件列表同源：今日事件数 == 列表默认返回条数。"""
    _seed_events(
        client,
        [
            _event("今日强命中 A"),
            _event("今日强命中 B"),
            _event("今日候选 C", confidence=Confidence.CANDIDATE.value),
        ],
    )

    summary = api.get("/api/monitor/latest").json()
    listing = api.get("/api/monitor/events").json()

    assert summary["stats"]["today_events"] == 3
    assert summary["stats"]["strong_hits"] == 2
    assert summary["stats"]["candidate_hits"] == 1
    assert listing["total"] == 3


def test_noise_hidden_by_default_and_visible_when_asked(api, seed_org, client) -> None:
    """验收 7：噪音默认不展示；显式 include_noise 才出现。"""
    _seed_events(
        client,
        [
            _event("正常公告"),
            _event("外地误命中公告", is_noise=True),
        ],
    )

    default = api.get("/api/monitor/events").json()
    assert default["total"] == 1
    assert default["items"][0]["title"] == "正常公告"

    with_noise = api.get("/api/monitor/events", params={"include_noise": True}).json()
    assert with_noise["total"] == 2
    noise = next(i for i in with_noise["items"] if i["title"] == "外地误命中公告")
    assert noise["is_noise"] is True


def test_candidate_events_are_pending_verification(api, seed_org, client) -> None:
    """验收 8：`confidence=candidate` 的事件可被「待核验」口径筛出。"""
    _seed_events(
        client,
        [
            _event("候选待核验 A", confidence=Confidence.CANDIDATE.value),
            _event("强命中 B", confidence=Confidence.STRONG.value),
        ],
    )

    pending = api.get("/api/monitor/events", params={"confidence": "candidate"}).json()
    assert [item["title"] for item in pending["items"]] == ["候选待核验 A"]


def test_event_detail_blocks_conversion_for_noise(api, seed_org, client) -> None:
    """验收 11：噪音事件不显示「转为商机」入口（`can_convert=false` + 原因）。"""
    _seed_events(client, [_event("噪音采购公告", is_noise=True)])

    event_id = _event_id_by_title(api, "噪音采购公告")
    detail = api.get(f"/api/monitor/events/{event_id}").json()

    assert detail["can_convert"] is False
    assert "噪音" in detail["convert_blocked_reason"]


def test_event_without_project_shows_no_fabricated_data(api, seed_org, client) -> None:
    """验收 12：未匹配项目的事件卡片项目位为空，不编造任何项目/板块信息。"""
    _seed_events(client, [_event("未匹配的片区动态")])

    event_id = _event_id_by_title(api, "未匹配的片区动态")
    detail = api.get(f"/api/monitor/events/{event_id}").json()

    assert detail["project"] is None
    assert detail["sector_id"] is None
    assert detail["sector_name"] is None


# ============================================================
# 信号转商机（§4.3）
# ============================================================


def test_convert_event_to_opportunity_links_source(api, seed_org, client) -> None:
    """验收 9：转商机后 `source_event_id` 指向该事件，事件详情显示「已转为商机」。"""
    _seed_events(client, [_event("高价值采购公告")])
    cid = _make_customer(api, "DX9001", "某核电工程有限公司")
    event_id = _event_id_by_title(api, "高价值采购公告")

    resp = api.post(
        f"/api/monitor/events/{event_id}/to-opportunity", json={"customer_id": cid}
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["created"] is True
    assert body["title"] == "高价值采购公告"

    detail = api.get(f"/api/opportunities/{body['opportunity_id']}").json()
    assert detail["source_event_id"] == event_id
    # D109 回归：信号转商机不携带项目关联，project_id 必须保持 None
    assert detail["project_id"] is None
    assert detail["project_name"] is None

    event_detail = api.get(f"/api/monitor/events/{event_id}").json()
    assert [o["id"] for o in event_detail["related_opportunities"]] == [body["opportunity_id"]]


def test_converting_twice_does_not_duplicate(api, seed_org, client, db_session) -> None:
    """验收 10：已转过 → 返回既有商机、`created=false`、不创建重复商机。"""
    from sqlalchemy import func, select

    from app.models.opportunity import Opportunity

    _seed_events(client, [_event("高价值采购公告")])
    cid = _make_customer(api, "DX9002", "示范新区投资控股有限公司")
    event_id = _event_id_by_title(api, "高价值采购公告")

    first = api.post(
        f"/api/monitor/events/{event_id}/to-opportunity", json={"customer_id": cid}
    ).json()
    second = api.post(
        f"/api/monitor/events/{event_id}/to-opportunity", json={"customer_id": cid}
    ).json()

    assert second["created"] is False
    assert second["opportunity_id"] == first["opportunity_id"]
    assert "已转为商机" in second["message"]

    # 直接数库：该来源事件只挂了 1 条商机（「不重复创建」的最硬证据）
    count = db_session.execute(
        select(func.count(Opportunity.id)).where(Opportunity.source_event_id == event_id)
    ).scalar_one()
    assert count == 1


def test_converting_noise_event_is_rejected(api, seed_org, client) -> None:
    """验收 11 的写侧镜像：噪音事件转商机 → 400，且带原因。"""
    _seed_events(client, [_event("噪音采购公告", is_noise=True)])
    cid = _make_customer(api, "DX9003", "示范新区某公司")
    event_id = _event_id_by_title(api, "噪音采购公告")

    resp = api.post(
        f"/api/monitor/events/{event_id}/to-opportunity", json={"customer_id": cid}
    )

    assert resp.status_code == 400
    assert "噪音" in resp.json()["detail"]


# ============================================================
# 补关联客户（§4.6，唯一允许的工作台侧写入）
# ============================================================


def test_link_customer_updates_and_audits(api, seed_org, client, audit_reader) -> None:
    """验收 17：补关联后 `customer_id` 更新，且审计日志产生一条记录。"""
    _seed_events(client, [_event("待关联公告")])
    cid = _make_customer(api, "DX9004", "某核电工程有限公司")
    event_id = _event_id_by_title(api, "待关联公告")

    resp = api.post(f"/api/monitor/events/{event_id}/link-customer", json={"customer_id": cid})

    assert resp.status_code == 200, resp.text
    assert resp.json()["customer"]["id"] == cid

    audits = [row for row in audit_reader() if row["action"] == "monitor_event_link_customer"]
    # entity_id 是字符串列（审计表不假设被审计实体的主键类型）
    assert audits and audits[-1]["entity_id"] == str(event_id)


def test_link_customer_can_be_cleared(api, seed_org, client) -> None:
    """误关联要能改回来：传 null 解除关联。"""
    _seed_events(client, [_event("误关联公告")])
    cid = _make_customer(api, "DX9005", "某某公司")
    event_id = _event_id_by_title(api, "误关联公告")

    api.post(f"/api/monitor/events/{event_id}/link-customer", json={"customer_id": cid})
    cleared = api.post(f"/api/monitor/events/{event_id}/link-customer", json={"customer_id": None})

    assert cleared.status_code == 200
    assert cleared.json()["customer"] is None


# ============================================================
# 项目池与采集状态页
# ============================================================


def test_projects_list_groups_by_sector(api, seed_org, client) -> None:
    """项目池按**板块**折叠（ADR-010：板块为唯一分组轴），并给出「近 30 天有动态」的项目数。"""
    client.post(
        "/api/ingest/projects",
        headers=_ingest_h(),
        json={
            "projects": [
                {
                    "id": "t-g1",
                    "name": "项目甲",
                    "priority": "A",
                    "sector": "文旅升级",
                },
                {
                    "id": "t-g2",
                    "name": "项目乙",
                    "priority": "B",
                    "sector": "文旅升级",
                },
                {
                    "id": "t-g3",
                    "name": "项目丙（未归类）",
                    "priority": "B",
                },
            ]
        },
    )
    _seed_events(client, [_event("项目甲动态", project_id="t-g1")])

    body = api.get("/api/monitor/projects").json()

    assert body["total"] == 3
    assert len(body["items"]) == 3
    sector_group = next(g for g in body["sectors"] if g["sector_name"] == "文旅升级")
    assert sector_group["project_count"] == 2
    # 无板块项目归入「未归类」分组，且置于最后
    assert body["sectors"][-1]["sector_name"] == "未归类"
    assert body["sectors"][-1]["project_count"] == 1
    assert body["active_with_events"] >= 1


def test_ingest_status_reports_counts_and_trend(api, seed_org, client) -> None:
    """验收 18：批次行的四项计数与质量趋势当日堆叠柱一致。"""
    run_id = _start_run(client)
    _post_events(client, run_id, [_event("批次素材公告")])
    _finish(
        client,
        run_id,
        status=IngestStatus.PARTIAL.value,
        merged_count=163,
        strong_hits=50,
        candidate_hits=32,
        noise_blocked=12,
        source_count=5,
        failed_sources=[{"source": "需浏览器的来源", "error": "连接超时"}],
    )

    status = api.get("/api/monitor/status").json()
    latest = status["runs"][0]

    assert latest["merged_count"] == 163
    assert latest["strong_hits"] == 50
    assert latest["candidate_hits"] == 32
    assert latest["noise_blocked"] == 12

    today_point = next(p for p in status["trend"] if p["day"] == TODAY.isoformat())
    assert today_point["strong_hits"] == 50
    assert today_point["candidate_hits"] == 32
    assert today_point["noise_blocked"] == 12


def test_ingest_status_lists_failed_source(api, seed_org, client) -> None:
    """部分来源失败：来源覆盖表须标注失败来源（§6）。"""
    run_id = _start_run(client)
    _post_events(client, run_id, [_event("正常来源公告")])
    _finish(
        client,
        run_id,
        status=IngestStatus.PARTIAL.value,
        failed_sources=[{"source": "需浏览器的来源", "error": "连接超时"}],
    )

    sources = api.get("/api/monitor/status").json()["sources"]
    failed = [s for s in sources if s["status"] == "failed"]
    assert failed and failed[0]["source"] == "需浏览器的来源"


def test_consecutive_failures_since_last_success(api, seed_org) -> None:
    """自最近一次成功以来连续失败的批次数（从未成功时统计全部失败）。"""
    _make_run("failed", finished_ago=timedelta(hours=5))
    _make_run("success", finished_ago=timedelta(hours=4))
    _make_run("failed", finished_ago=timedelta(hours=3))
    _make_run("failed", finished_ago=timedelta(hours=2))

    assert api.get("/api/monitor/status").json()["consecutive_failures"] == 2


# ============================================================
# 分析任务队列（Agent 侧，仅 AGENT_TOKEN）
# ============================================================


def test_task_queue_claim_result_flow(client: TestClient) -> None:
    """日报任务全流程：拉取 → 认领 → 回传结果；`summary` 落库。"""
    run_id = _start_run(client)
    _post_events(client, run_id, [_event("日报素材")])
    _finish(client, run_id)

    pending = client.get("/api/tasks", headers=_agent_h(), params={"status": "pending"}).json()
    assert pending["total"] == 1
    task_id = pending["items"][0]["id"]

    claimed = client.post(f"/api/tasks/{task_id}/claim", headers=_agent_h())
    assert claimed.status_code == 200
    assert claimed.json()["status"] == "running"

    # 重复认领幂等（Agent 网络重试）
    again = client.post(f"/api/tasks/{task_id}/claim", headers=_agent_h())
    assert again.status_code == 200
    assert again.json()["status"] == "running"

    done = client.post(
        f"/api/tasks/{task_id}/result",
        headers=_agent_h(),
        json={"analysis": {"headline": "今日 3 条强命中"}, "summary": "今日片区动态共 3 条强命中。"},
    )
    assert done.status_code == 200, done.text
    body = done.json()
    assert body["status"] == "completed"
    assert body["result"]["summary"] == "今日片区动态共 3 条强命中。"

    # 已终结任务再认领 → 409（Agent 拿的是过期清单）
    assert client.post(f"/api/tasks/{task_id}/claim", headers=_agent_h()).status_code == 409


def test_task_summary_over_limit_is_rejected(client: TestClient) -> None:
    """`summary` 超 300 字 → 422，**不静默截断**。"""
    run_id = _start_run(client)
    _post_events(client, run_id, [_event("日报素材")])
    _finish(client, run_id)
    task_id = client.get("/api/tasks", headers=_agent_h()).json()["items"][0]["id"]

    resp = client.post(
        f"/api/tasks/{task_id}/result", headers=_agent_h(), json={"summary": "字" * 301}
    )

    assert resp.status_code == 422


def test_task_fail_increments_retry_count(client: TestClient) -> None:
    """`retry_count` 由服务层自增，不接受上报。"""
    run_id = _start_run(client)
    _post_events(client, run_id, [_event("日报素材")])
    _finish(client, run_id)
    task_id = client.get("/api/tasks", headers=_agent_h()).json()["items"][0]["id"]

    first = client.post(
        f"/api/tasks/{task_id}/fail", headers=_agent_h(), json={"reason": "模型超时"}
    )
    assert first.status_code == 200
    assert first.json()["retry_count"] == 1
    assert first.json()["error_msg"] == "模型超时"
    assert first.json()["status"] == "failed"


def test_llm_summary_surfaces_on_monitor_summary(api, seed_org, client) -> None:
    """验收 16 的正面：有已完成日报任务时，`llm_summary` 出现在看板摘要里。

    （「无日报任务时也不出空缺」这条由 `test_monitor_summary_without_llm` 覆盖。）
    """
    run_id = _start_run(client)
    _post_events(client, run_id, [_event("日报素材")])
    _finish(client, run_id)

    tasks = client.get("/api/tasks", headers=_agent_h()).json()
    task_id = tasks["items"][0]["id"]
    client.post(f"/api/tasks/{task_id}/claim", headers=_agent_h())
    client.post(
        f"/api/tasks/{task_id}/result",
        headers=_agent_h(),
        json={"summary": "结构化统计照常，另附一句短摘要。"},
    )

    assert api.get("/api/monitor/latest").json()["llm_summary"] == "结构化统计照常，另附一句短摘要。"


def test_monitor_summary_without_llm(api, seed_org) -> None:
    """验收 16：队列里躺着未完成任务时，结构化统计照常返回、`llm_summary` 为空。"""
    body = api.get("/api/monitor/latest").json()

    assert body["llm_summary"] is None
    assert "stats" in body and "freshness" in body


# ============================================================
# 手动采集（§4.1）与超时兜底
# ============================================================


def test_manual_run_without_trigger_url_returns_503(api, seed_org, db_session) -> None:
    """未接执行器 → 503，且**不留任何批次记录**。

    刻意不写「失败批次」：通知都没送出去就什么都没执行，记一条 `failed` 既把
    「没跑」说成「跑失败了」，又会让「最近一次采集全部来源失败」把看板无端变红。
    请求级事务回滚天然保证「不残留 running 批次」。
    """
    from app.models.monitor import MonitorIngestRun

    resp = api.post("/api/monitor/pipeline/run", json={"slot": "ad_hoc"})

    assert resp.status_code == 503
    assert "未配置采集执行入口" in resp.json()["detail"]
    assert "标记失败" not in resp.json()["detail"]

    assert db_session.query(MonitorIngestRun).count() == 0


def test_manual_run_trigger_call_failure_returns_502(api, seed_org, monkeypatch, db_session) -> None:
    """执行器调用失败 → 502，同样不留批次记录（与 503 同一套「不留痕」语义）。"""
    import httpx

    from app.config import settings
    from app.models.monitor import MonitorIngestRun
    from app.services import ingest as ingest_service

    monkeypatch.setattr(settings, "pipeline_trigger_url", "http://nas.local/trigger")

    def _boom(*_args, **_kwargs):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(ingest_service.httpx, "post", _boom)

    resp = api.post("/api/monitor/pipeline/run", json={"slot": "ad_hoc"})

    assert resp.status_code == 502
    assert "调用失败" in resp.json()["detail"]
    assert db_session.query(MonitorIngestRun).count() == 0


def test_manual_run_rejected_when_already_running(api, seed_org) -> None:
    """验收 5：已有批次运行中再点采集 → 409「已有采集任务正在运行」。"""
    _make_run("running", started_ago=timedelta(minutes=2))

    resp = api.post("/api/monitor/pipeline/run", json={"slot": "ad_hoc"})

    assert resp.status_code == 409
    assert "已有采集任务正在运行" in resp.json()["detail"]


def test_manual_run_success_when_trigger_configured(api, seed_org, monkeypatch) -> None:
    """配好入口时：预创建批次 → 202 返回可轮询的 `run_id`，批次保持 running。"""
    from app.config import settings
    from app.services import ingest as ingest_service

    monkeypatch.setattr(settings, "pipeline_trigger_url", "http://nas.local/trigger")
    calls: list[dict] = []

    class _FakeResponse:
        def raise_for_status(self) -> None:
            return None

    def _fake_post(url, json=None, headers=None, timeout=None):  # noqa: ANN001
        calls.append({"url": url, "json": json, "headers": headers})
        return _FakeResponse()

    monkeypatch.setattr(ingest_service.httpx, "post", _fake_post)

    resp = api.post("/api/monitor/pipeline/run", json={"slot": "ad_hoc"})

    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]
    assert calls and calls[0]["json"]["run_id"] == run_id

    status = api.get(f"/api/monitor/pipeline/status/{run_id}").json()
    assert status["status"] == IngestStatus.RUNNING.value
    assert status["is_terminal"] is False


def test_timed_out_run_is_swept_to_failed(api, seed_org) -> None:
    """§6：超过 30 分钟未结束的批次被标记失败 —— 否则会永久挡住后续采集。"""
    run_id = _make_run("running", started_ago=timedelta(minutes=45))

    # 任一触碰「当前是否有批次在跑」的读取都会顺带清理超时批次
    api.get("/api/monitor/status")

    run = next(r for r in api.get("/api/monitor/status").json()["runs"] if r["id"] == run_id)
    assert run["status"] == IngestStatus.FAILED.value
    assert run["error_msg"] and "超时" in run["error_msg"]


def test_timeout_flag_is_explicit(api, seed_org) -> None:
    """显式超时标记：超时批次 `is_timeout=true`；普通成功/失败批次 false。

    这是给前端判定耗时列的依据 —— 它必须来自字段而非 `error_msg` 文案匹配。
    特别地，**采集器上报的来源请求超时**（`error_msg` 里同样出现「超时」）
    不是批次级超时，`is_timeout` 必须为 false（其耗时是真实的）。
    """
    timed_out_id = _make_run("running", started_ago=timedelta(minutes=45))
    success_id = _make_run("success", finished_ago=timedelta(hours=2))
    failed_id = _make_run(
        "failed",
        finished_ago=timedelta(hours=2),
        error_msg="采集器上报：某来源连接超时",
    )

    # 任一触碰「当前是否有批次在跑」的读取都会顺带清理超时批次
    api.get("/api/monitor/status")

    runs = {r["id"]: r for r in api.get("/api/monitor/status").json()["runs"]}
    assert runs[timed_out_id]["is_timeout"] is True
    assert runs[timed_out_id]["status"] == IngestStatus.FAILED.value
    assert runs[success_id]["is_timeout"] is False
    assert runs[failed_id]["is_timeout"] is False


def test_pipeline_status_reports_terminal(client: TestClient, api, seed_org) -> None:
    """轮询到终态：`is_terminal=true` 且文案含新增条数。"""
    run_id = _start_run(client)
    _post_events(client, run_id, [_event("完成公告")])
    _finish(client, run_id)

    body = api.get(f"/api/monitor/pipeline/status/{run_id}").json()
    assert body["is_terminal"] is True
    assert body["status"] == IngestStatus.SUCCESS.value
    assert "新增 1 条" in body["message"]


# ============================================================
# 访问控制（矩阵：采集写入 ≠ 业务读取 ≠ Agent 队列）
# ============================================================


def test_ingest_route_rejects_user_session(api) -> None:
    assert api.post("/api/ingest/events", json={}).status_code == 403


def test_ingest_route_rejects_agent_token(client: TestClient) -> None:
    assert client.post("/api/ingest/runs", headers=_agent_h(), json={}).status_code == 403


def test_monitor_route_requires_user_session(client: TestClient) -> None:
    """片区动态读取面只放行用户会话：未登录 401、INGEST 令牌 403。"""
    assert client.get("/api/monitor/latest").status_code == 401
    assert client.get("/api/monitor/latest", headers=_ingest_h()).status_code == 403


def test_task_queue_requires_agent_token(client: TestClient) -> None:
    """任务队列仅放行 AGENT_TOKEN：INGEST 令牌 403；用户会话亦不支持。"""
    assert client.get("/api/tasks", headers=_ingest_h(), params={"status": "pending"}).status_code == 403
    assert client.post("/api/tasks/1/claim", headers=_ingest_h()).status_code == 403


# ============================================================
# 内部辅助：用裸 client + 登录态取事件 id（供契约测试用）
# ============================================================


def _login_headers(client: TestClient) -> dict[str, str]:
    from tests.conftest import TEST_PASSWORD

    resp = client.post("/api/auth/login", json={"password": TEST_PASSWORD})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _event_id_by_title_from_client(client: TestClient, title: str) -> int:
    resp = client.get(
        "/api/monitor/events",
        headers=_login_headers(client),
        params={"keyword": title, "page_size": 50, "include_noise": True},
    )
    assert resp.status_code == 200, resp.text
    matched = [item for item in resp.json()["items"] if item["title"] == title]
    assert matched, f"未找到事件：{title}"
    return matched[0]["id"]


# ============================================================
# 写入路径的持久化保证
#
# 背景：调试采集管道时观察到一次「/events 返回 200、批次 event_count 记为 2，
# 但库里 0 条且 sqlite_sequence 无 id 空洞」—— 即从未提交，日志无异常，不可复现。
# 现象本身 unacceptable：调用方拿到 200 就会认为成功、不再重试，数据静默丢失。
# 加固方式是路由内显式 commit + 提交后回读校验。下面两条钉住这个保证。
# ============================================================


def test_events_are_durable_immediately_after_response(client: TestClient, app_engine) -> None:
    """`/events` 返回 200 时，数据必须**已经**在库里（不能依赖响应后的提交）。

    用一条**独立连接**去查（不共用请求的会话），这样才真正验证了"已提交"——
    同一会话内查得到只说明 flush 过，说明不了持久化。
    """
    from sqlalchemy import text

    run_id = _start_run(client)
    resp = _post_events(client, run_id, [_event("持久化验证公告")])
    assert resp.status_code == 200, resp.text
    assert resp.json()["created"] == 1

    with app_engine.connect() as conn:
        count = conn.execute(
            text("SELECT COUNT(*) FROM monitor_events WHERE run_id = :rid"), {"rid": run_id}
        ).scalar_one()
    assert count == 1, "响应 200 时数据必须已落盘"


def test_run_is_durable_immediately_after_response(client: TestClient, app_engine) -> None:
    """`/runs` 返回 201 时批次必须已落盘 —— 后续 events 都依赖它存在。"""
    from sqlalchemy import text

    run_id = _start_run(client)

    with app_engine.connect() as conn:
        status = conn.execute(
            text("SELECT status FROM monitor_ingest_runs WHERE id = :rid"), {"rid": run_id}
        ).scalar_one_or_none()
    assert status == "running"


def test_finish_is_durable_immediately_after_response(client: TestClient, app_engine) -> None:
    """`/finish` 返回 200 时终态必须已落盘。

    这条尤其重要：一个没落到终态的批次会一直占着「并发只允许 1 个」的名额，
    让后续所有手动采集被 409 挡住。
    """
    from sqlalchemy import text

    run_id = _start_run(client)
    _post_events(client, run_id, [_event("终态验证公告")])
    _finish(client, run_id)

    with app_engine.connect() as conn:
        row = conn.execute(
            text("SELECT status, event_count FROM monitor_ingest_runs WHERE id = :rid"),
            {"rid": run_id},
        ).first()
    assert row is not None
    assert row[0] == IngestStatus.SUCCESS.value
    assert row[1] == 1


# ============================================================
# 事件标记（加星 / 归档，§4.7，v1.3 新增）
#
# 这一组要守住的核心不是"能加星"，而是**两条不变式**：
#   ① 事件表仍然只读 —— 标记只落 monitor_event_marks，事件行本身一个字段都不变；
#   ② 归档不改变采集统计口径（D65）—— 否则"把看不顺眼的归档掉"就能把质量数字改好看。
# ============================================================


def test_mark_star_and_archive_roundtrip(api, client) -> None:
    """加星 / 归档 / 取消，三条路径都要能走通（验收：标记可撤销）。"""
    _seed_events(client, [_event("标记往返公告")])
    event_id = _event_id_by_title(api, "标记往返公告")

    starred = api.post(
        f"/api/monitor/events/{event_id}/mark", json={"kind": "star"}
    ).json()
    assert starred["is_starred"] is True
    assert starred["is_archived"] is False

    archived = api.post(
        f"/api/monitor/events/{event_id}/mark", json={"kind": "archive", "note": "已转商机"}
    ).json()
    # 两个标记互不影响：事件可以同时"重点看"且"已处理"
    assert archived["is_starred"] is True
    assert archived["is_archived"] is True

    unstarred = api.delete(f"/api/monitor/events/{event_id}/mark/star").json()
    assert unstarred["is_starred"] is False
    assert unstarred["is_archived"] is True

    restored = api.delete(f"/api/monitor/events/{event_id}/mark/archive").json()
    assert restored["is_starred"] is False
    assert restored["is_archived"] is False


def test_mark_does_not_touch_event_row(api, client, db_session) -> None:
    """标记只写独立表 —— 事件行必须逐字段保持不变（保住「事件表只读」不变式）。"""
    _seed_events(client, [_event("只读不变式公告")])
    event_id = _event_id_by_title(api, "只读不变式公告")

    from app.models import MonitorEvent

    def _snapshot() -> dict:
        db_session.expire_all()
        row = db_session.get(MonitorEvent, event_id)
        return {
            column.name: getattr(row, column.name)
            for column in MonitorEvent.__table__.columns
        }

    before = _snapshot()
    api.post(f"/api/monitor/events/{event_id}/mark", json={"kind": "star"})
    api.post(f"/api/monitor/events/{event_id}/mark", json={"kind": "archive"})
    assert _snapshot() == before


def test_mark_is_idempotent_and_audited_once(api, client, audit_reader) -> None:
    """同一事件同一标记重复提交：不产生第二条、不重复写审计（幂等）。"""
    _seed_events(client, [_event("幂等标记公告")])
    event_id = _event_id_by_title(api, "幂等标记公告")

    for _ in range(3):
        resp = api.post(f"/api/monitor/events/{event_id}/mark", json={"kind": "star"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["is_starred"] is True

    marks = [row for row in audit_reader() if row["action"] == "monitor_event_mark"]
    assert len(marks) == 1, f"重复标记不该重复写审计，实际 {len(marks)} 条"

    # 取消已不存在的标记同样幂等，且不留审计
    api.delete(f"/api/monitor/events/{event_id}/mark/star")
    api.delete(f"/api/monitor/events/{event_id}/mark/star")
    unmarks = [row for row in audit_reader() if row["action"] == "monitor_event_unmark"]
    assert len(unmarks) == 1


def test_unknown_mark_kind_rejected(api, client) -> None:
    """未知标记类型要明确报错，不能静默落库一个谁也看不懂的 kind。"""
    _seed_events(client, [_event("非法标记公告")])
    event_id = _event_id_by_title(api, "非法标记公告")

    resp = api.post(f"/api/monitor/events/{event_id}/mark", json={"kind": "pin"})
    assert resp.status_code == 400
    assert "kind" in resp.text


def test_archived_hidden_by_default(api, client) -> None:
    """归档 = 默认不展示，勾「包含已归档」后可见（§4.7 展示规则）。"""
    _seed_events(client, [_event("归档隐藏公告"), _event("正常展示公告")])
    archived_id = _event_id_by_title(api, "归档隐藏公告")
    api.post(f"/api/monitor/events/{archived_id}/mark", json={"kind": "archive"})

    default_titles = [
        item["title"]
        for item in api.get("/api/monitor/events", params={"page_size": 100}).json()["items"]
    ]
    assert "归档隐藏公告" not in default_titles
    assert "正常展示公告" in default_titles

    included = api.get(
        "/api/monitor/events", params={"page_size": 100, "include_archived": True}
    ).json()["items"]
    row = next(item for item in included if item["title"] == "归档隐藏公告")
    assert row["is_archived"] is True


def test_starred_filter_returns_only_starred(api, client) -> None:
    """「仅已加星」开关只留加星事件。"""
    _seed_events(client, [_event("加星公告"), _event("未加星公告")])
    starred_id = _event_id_by_title(api, "加星公告")
    api.post(f"/api/monitor/events/{starred_id}/mark", json={"kind": "star"})

    body = api.get("/api/monitor/events", params={"starred": True, "page_size": 100}).json()
    titles = [item["title"] for item in body["items"]]
    assert titles == ["加星公告"]
    assert body["total"] == 1


def test_archive_does_not_change_ingest_stats(api, client) -> None:
    """⚠️ D65：归档**不得**改变采集统计口径。

    这是本组最重要的一条。若归档能影响统计，"把看不顺眼的归档掉"就成了
    一个把质量数字改好看的后门，指标随即失去意义。
    """
    _seed_events(client, [_event("口径验证公告一"), _event("口径验证公告二")])
    before = api.get("/api/monitor/latest").json()
    before_status = api.get("/api/monitor/status").json()

    for title in ("口径验证公告一", "口径验证公告二"):
        api.post(
            f"/api/monitor/events/{_event_id_by_title(api, title)}/mark", json={"kind": "archive"}
        )

    after = api.get("/api/monitor/latest").json()
    after_status = api.get("/api/monitor/status").json()

    assert after["stats"] == before["stats"], "归档后统计卡片不该变"

    before_run = before_status["runs"][0]
    after_run = after_status["runs"][0]
    for field in ("event_count", "strong_hits", "candidate_hits", "noise_blocked", "merged_count"):
        assert after_run[field] == before_run[field], f"归档后批次口径 {field} 不该变"


# ============================================================
# 筛选维度条数（facets，§3.3）
# ============================================================


def _seed_project(client: TestClient, project_id: str, name: str, sector: str | None) -> None:
    """通过契约接口建一个项目（含板块归属），供事件继承板块。"""
    payload: dict = {"id": project_id, "name": name, "priority": "A"}
    if sector is not None:
        payload["sector"] = sector
    resp = client.post("/api/ingest/projects", headers=_ingest_h(), json={"projects": [payload]})
    assert resp.status_code == 200, resp.text


def test_event_facets_counts_match_list_total(api, client, seed_org) -> None:
    """侧栏数字必须就是"点下去会得到的条数"，否则数字失去承诺意义。

    ADR-010：事件板块由匹配到的项目继承，未匹配项目的事件标「未归类」。
    """
    _seed_project(client, "fa-a", "板块甲项目", "文旅升级")
    _seed_project(client, "fa-b", "板块乙项目", "海洋经济")
    _seed_events(
        client,
        [
            _event("板块甲公告一", project_id="fa-a"),
            _event("板块甲公告二", project_id="fa-a"),
            _event("板块乙公告", project_id="fa-b"),
            _event("无板块公告"),  # 无匹配项目 → 未归类
        ],
    )

    facets = api.get("/api/monitor/events/facets").json()
    listing = api.get("/api/monitor/events", params={"page_size": 100}).json()
    assert facets["total"] == listing["total"] == 4

    sector_dim = next(d for d in facets["dimensions"] if d["key"] == "sector")
    counts = {opt["label"]: opt["count"] for opt in sector_dim["options"]}
    assert counts["文旅升级"] == 2
    assert counts["海洋经济"] == 1
    # 缺失桶必须显式出现，否则「各板块之和 < 总数」看起来像算错
    assert counts["未归类"] == 1
    assert sum(counts.values()) == facets["total"]

    # 随便挑一个板块点下去，条数要与侧栏显示一致
    sector_opt = next(o for o in sector_dim["options"] if o["label"] == "文旅升级")
    filtered = api.get(
        "/api/monitor/events", params={"sector_ids": sector_opt["value"], "page_size": 100}
    ).json()
    assert filtered["total"] == sector_opt["count"] == 2


def test_event_facets_exclude_own_dimension(api, client, seed_org) -> None:
    """勾中某板块后，其他板块的条数**不该归零**（标准 faceting 语义）。

    按"全部条件"计数是最容易写出的实现，但那会让侧栏在勾第一项之后就整片变成 0，
    看起来像坏了 —— 而用户下一步恰恰是要再勾一项。
    """
    _seed_project(client, "fb-a", "维度甲项目", "文旅升级")
    _seed_project(client, "fb-b", "维度乙项目", "海洋经济")
    _seed_events(
        client,
        [
            _event("维度甲公告一", project_id="fb-a"),
            _event("维度甲公告二", project_id="fb-a"),
            _event("维度乙公告", project_id="fb-b"),
        ],
    )

    facets = api.get(
        "/api/monitor/events/facets", params={"sector_ids": _sector_id(api, "文旅升级")}
    ).json()
    sector_dim = next(d for d in facets["dimensions"] if d["key"] == "sector")
    other = next(o for o in sector_dim["options"] if o["label"] == "海洋经济")
    assert other["count"] == 1, "其他板块的条数应保留，否则用户无法继续往下勾"

    # 但**其他**维度的计数必须受本维度约束（这里只有一个维度，用事件类型反证）
    type_dim = next(d for d in facets["dimensions"] if d["key"] == "event_type")
    assert max(o["count"] for o in type_dim["options"]) == 2


def test_event_facets_reports_archived_matched(api, client) -> None:
    """`archived_matched` 是空状态判断的依据（§4.7 约束 4）。

    「全部归档时不得显示『暂无动态』」—— 那会让人以为采集没出数据。
    前端必须知道藏起来了几条，才能改成「当前筛选下的动态均已归档」+ 快捷开关。
    """
    _seed_events(client, [_event("全归档公告A"), _event("全归档公告B")])
    for title in ("全归档公告A", "全归档公告B"):
        api.post(
            f"/api/monitor/events/{_event_id_by_title(api, title)}/mark", json={"kind": "archive"}
        )

    facets = api.get("/api/monitor/events/facets").json()
    assert facets["total"] == 0
    assert facets["archived_matched"] == 2


def _sector_id(api, name: str) -> int:
    """按板块名取 id（板块是种子数据，名字比 id 稳定）。"""
    sectors = api.get("/api/sectors").json()
    rows = sectors["items"] if isinstance(sectors, dict) else sectors
    return next(row["id"] for row in rows if row["name"] == name)


# ============================================================
# 排除事件类型（exclude_event_types）——把「合同到期提醒」拆出主事件流
#
# 背景：`renewal`（来源「合同到期提醒」）的 `event_date` 是合同的**未来到期日**，
# 而列表按 `event_date DESC` 排序 —— 它们永远排在最前。线上 156 条 > 每页 40，
# 第一页整页都是到期提醒，真正的片区动态被整页挤出首屏。
# 看板改为：主事件流排除 renewal，renewal 单独请求、单独分区。
# 这一组守的是三件事：
#   ① 排除只影响这一维，其余过滤与排序不变；
#   ② `total` 是**排除后**的总数（前端分页依赖它）；
#   ③ facets 与列表同参数，否则「侧栏说 N 条、列表只显示 N-x」。
# ============================================================


def _seed_renewal_mix(client: TestClient) -> None:
    """两条片区新闻 + 两条未来到期的合同提醒。

    到期提醒刻意用**未来日期**：正是它导致默认排序下占满首屏 —— 若哪天排序改回
    按采集时间，本组测试仍能通过（它们断言的是过滤语义，不是排序）。
    """
    _seed_events(
        client,
        [
            _event("片区新闻-采购公告", event_type=EventType.PROCUREMENT.value),
            _event("片区新闻-政策发布", event_type=EventType.POLICY.value),
            _event(
                "到期提醒-早早到期",
                event_type=EventType.RENEWAL.value,
                source="合同到期提醒",
                event_date="2027-01-01",
            ),
            _event(
                "到期提醒-很晚到期",
                event_type=EventType.RENEWAL.value,
                source="合同到期提醒",
                event_date="2027-06-01",
            ),
        ],
    )


def test_exclude_event_types_pulls_renewal_out(api, client) -> None:
    """只给 exclude：主事件流里不再出现到位提醒，且 `total` 是排除后的总数。"""
    _seed_renewal_mix(client)

    original = api.get("/api/monitor/events", params={"page_size": 100}).json()
    assert original["total"] == 4
    # 未来到期日在倒序下确实排在最前（这就是要拆走它的原因）
    assert [item["title"] for item in original["items"]][:2] == [
        "到期提醒-很晚到期",
        "到期提醒-早早到期",
    ]

    resp = api.get(
        "/api/monitor/events",
        params={"exclude_event_types": "renewal", "page_size": 100},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 2, "total 必须是排除后的总数（前端分页依赖它）"
    assert {item["title"] for item in body["items"]} == {
        "片区新闻-采购公告",
        "片区新闻-政策发布",
    }
    assert all(item["event_type"] != EventType.RENEWAL.value for item in body["items"])


def test_exclude_event_types_combines_with_include(api, client) -> None:
    """exclude + include 组合：语义是「在 event_types 结果里再排除 exclude」。

    两者是 AND。给出 `event_types=[procurement, policy, renewal]` 且排除 renewal
    应恰好留下 procurement + policy —— 既不是「并集」（那会放回 renewal），
    也不是「交集失效」（那会连 policy 一起丢）。
    """
    _seed_renewal_mix(client)

    body = api.get(
        "/api/monitor/events",
        params=[
            ("event_types", EventType.PROCUREMENT.value),
            ("event_types", EventType.POLICY.value),
            ("event_types", EventType.RENEWAL.value),
            ("exclude_event_types", EventType.RENEWAL.value),
            ("page_size", 100),
        ],
    ).json()
    assert body["total"] == 2
    assert {item["title"] for item in body["items"]} == {
        "片区新闻-采购公告",
        "片区新闻-政策发布",
    }

    # 反向验证：只 include 同一组时 renewal 必须在（说明上一条是被 exclude 掉、而非本来就没有）
    included_only = api.get(
        "/api/monitor/events",
        params=[
            ("event_types", EventType.PROCUREMENT.value),
            ("event_types", EventType.POLICY.value),
            ("event_types", EventType.RENEWAL.value),
            ("page_size", 100),
        ],
    ).json()
    assert included_only["total"] == 4


def test_exclude_all_event_types_returns_empty_without_error(api, client) -> None:
    """排除集覆盖全部类型（或全部所选类型）→ 空结果，不报错（HTTP 200）。"""
    _seed_renewal_mix(client)

    all_values = [member.value for member in EventType]
    resp = api.get(
        "/api/monitor/events",
        params=[*[("exclude_event_types", value) for value in all_values], ("page_size", 100)],
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 0
    assert body["items"] == []

    # 与 include 冲突：在所选两种类型里把其中一种排除，只剩一种
    conflict = api.get(
        "/api/monitor/events",
        params=[
            ("event_types", EventType.PROCUREMENT.value),
            ("event_types", EventType.POLICY.value),
            ("exclude_event_types", EventType.PROCUREMENT.value),
            ("exclude_event_types", EventType.POLICY.value),
            ("page_size", 100),
        ],
    ).json()
    assert conflict["total"] == 0
    assert conflict["items"] == []


def test_empty_exclude_event_types_is_noop(api, client) -> None:
    """缺省与空值都不改变结果 —— 与 `event_types` 等既有多选参数的语义一致。"""
    _seed_renewal_mix(client)

    omitted = api.get("/api/monitor/events", params={"page_size": 100}).json()
    blank = api.get(
        "/api/monitor/events",
        params={"exclude_event_types": "", "page_size": 100},
    )
    assert blank.status_code == 200, blank.text
    # 未给 exclude（以及给了个空值）都不应把结果清空
    assert omitted["total"] == 4
    assert blank.json()["total"] == 4


def test_event_facets_respect_exclude_event_types(api, client) -> None:
    """facets 必须与列表用同一排除参数，否则侧栏数字与列表条数对不上。"""
    _seed_renewal_mix(client)

    facets = api.get(
        "/api/monitor/events/facets", params={"exclude_event_types": "renewal"}
    ).json()
    listing = api.get(
        "/api/monitor/events",
        params={"exclude_event_types": "renewal", "page_size": 100},
    ).json()
    assert facets["total"] == listing["total"] == 2

    type_dim = next(d for d in facets["dimensions"] if d["key"] == "event_type")
    counts = {opt["value"]: opt["count"] for opt in type_dim["options"]}
    assert counts[EventType.RENEWAL.value] == 0, "被排除的类型在侧栏必须计 0"
    # 各类型计数之和 == total：侧栏不会出现「说 N 条、点进去只有 N-x」
    assert sum(counts.values()) == facets["total"]

    # 侧栏每个非零类型的计数，必须等于按该类型单独查列表的条数（口径一致）
    for value, count in counts.items():
        if count == 0:
            continue
        sub = api.get(
            "/api/monitor/events",
            params=[
                ("event_types", value),
                ("exclude_event_types", EventType.RENEWAL.value),
                ("page_size", 100),
            ],
        ).json()
        assert sub["total"] == count, f"侧栏事件类型 {value} 的条数与列表不符"


# ============================================================
# Agent 贡献可见性（v0.8）
#
# 这一组守的是「Agent 的价值可见」这件事本身。
#
# 背景：Agent 补充的条目与脚本抓的在数据层**完全同构**，唯一区别是
# `raw_data.list_id == "agent_contribution"`。而脚本白名单只有 4 个政府网站列表页，
# Agent 能覆盖白名单之外的来源（实测补进过白名单之外的采购平台）。
#
# 不把这个标识暴露到界面上的后果是：用的人看到的是"和以前一样的一堆动态"，
# 既不知道 Agent 干了活，也就没有动力去用它 —— Agent 参与形同虚设。
# ============================================================


def test_agent_contributed_flag_is_exposed(api, client) -> None:
    """Agent 补充的条目必须能被识别出来，脚本抓的则不能。"""
    _seed_events(
        client,
        [
            _event(
                "Agent 补的条目",
                source="某政府采购网",
                raw_data={"list_id": "agent_contribution", "origin_event_type": "招标公告"},
            ),
            _event(
                "脚本抓的条目",
                source="新区政府采购",
                raw_data={"list_id": "zfcg", "origin_event_type": "采购公告"},
            ),
        ],
    )

    body = api.get("/api/monitor/events", params={"page_size": 100}).json()
    flags = {item["title"]: item["is_agent_contributed"] for item in body["items"]}

    assert flags["Agent 补的条目"] is True, "带 agent_contribution 标识的条目应被识别"
    assert flags["脚本抓的条目"] is False, "脚本来源的条目不该被标成 Agent 贡献"


def test_agent_contributed_tolerates_missing_raw_data(api, client) -> None:
    """`raw_data` 缺失或形状异常时**不得报错**，一律判为非 Agent 贡献。

    真实历史数据里 `raw_data` 可能是 NULL（早期批次或采集层没上报），
    而"取一个可能不存在的 JSON 字段"是很容易写出 500 的地方。
    """
    _seed_events(
        client,
        [
            _event("无 raw_data 的条目"),  # _event 默认不带 raw_data
            _event("raw_data 是空对象的条目", raw_data={}),
            _event("raw_data 是数组的条目", raw_data={"list_id": "agent_contribution"}),
        ],
    )

    resp = api.get("/api/monitor/events", params={"page_size": 100})
    assert resp.status_code == 200, f"不该因 raw_data 缺失而出错：{resp.text}"

    flags = {item["title"]: item["is_agent_contributed"] for item in resp.json()["items"]}
    assert flags["无 raw_data 的条目"] is False
    assert flags["raw_data 是空对象的条目"] is False
    assert flags["raw_data 是数组的条目"] is True


def test_agent_contributed_total_is_cumulative(api, client) -> None:
    """⚠️ 统计项是**累计**口径，不是今日。

    Agent 通常隔几天才被叫去跑一轮。用今日口径的话它会长期显示 0，
    反而让人以为 Agent 从没干过活 —— 那正是这一项要解决的问题本身。

    这里刻意用**昨天的日期**写入：若实现误用了"今日"口径，这条测试会失败。
    """
    yesterday = (TODAY - timedelta(days=1)).isoformat()
    _seed_events(
        client,
        [
            _event(
                "昨天由 Agent 补的条目",
                event_date=yesterday,
                source="某政府采购网",
                raw_data={"list_id": "agent_contribution"},
            ),
            _event("昨天脚本抓的条目", event_date=yesterday),
        ],
    )

    stats = api.get("/api/monitor/latest").json()["stats"]

    assert "agent_contributed_total" in stats, "统计里必须有这一项"
    # 该事件日期是昨天，所以「今日事件」为 0，但累计口径必须计入
    assert stats["agent_contributed_total"] >= 1, (
        f"昨天的 Agent 贡献应计入累计（实际 {stats['agent_contributed_total']}）—— "
        f"用今日口径就看不见 Agent 干过活了"
    )


def test_event_list_orders_by_event_date_desc_not_collected_at(api, client) -> None:
    """事件列表默认按**事件时间**从新到旧（V2.1，m4 §3.2）。

    此前 collected_at（采集时间）优先，补跑历史 / 混采时组内顺序会乱——
    采集时间 ≠ 事件发生时间，"最新动态优先"应以事件时间为准。
    本测试刻意让 collected_at 与 event_date **反向**，确保排序不依赖采集时间。
    """
    _seed_events(
        client,
        [
            _event(
                "老事件新采集",
                event_date="2026-09-01",
                collected_at="2026-09-18T10:00:00",  # 最新采集
            ),
            _event(
                "新事件老采集",
                event_date="2026-09-15",
                collected_at="2026-09-16T10:00:00",  # 最早采集
            ),
            _event(
                "中间事件",
                event_date="2026-09-10",
                collected_at="2026-09-17T10:00:00",
            ),
        ],
    )

    resp = api.get("/api/monitor/events", params={"page_size": 100})
    assert resp.status_code == 200, resp.text
    mine = {"老事件新采集", "新事件老采集", "中间事件"}
    titles = [item["title"] for item in resp.json()["items"] if item["title"] in mine]
    # 期望：事件时间倒序 —— 新事件老采集 → 中间 → 老事件新采集
    assert titles == ["新事件老采集", "中间事件", "老事件新采集"], (
        f"列表应按 event_date 倒序，实际顺序：{titles}。"
        f"若变成 [老事件新采集, 中间, 新事件老采集]，说明 collected_at 又被排到 event_date 前面了"
    )


def test_tendering_and_winning_org_stored_and_exposed(api, client) -> None:
    """招标/中标单位（V2.2，契约 1.5）：写入、存储与接口透出。

    - `winning_org` 进**列表项**（中标签约卡片直接显示谁中标，不用点开详情）
    - `tendering_org` 仅**详情**透出（详情重点区展示，列表不载荷）
    - 两个字段**不参与内容指纹**：同标题同日期、只有 org 差异的重复提交仍应幂等跳过
    """
    _seed_events(
        client,
        [
            _event(
                "某园区安防系统采购结果公告",
                event_type=EventType.RESULT.value,
                tendering_org="某园区管理处",
                winning_org="某建设集团有限公司",
            ),
        ],
    )

    # 列表接口：winning_org 透出（卡片用）；tendering_org 不出现在列表载荷
    resp = api.get("/api/monitor/events", params={"keyword": "某园区安防系统采购结果公告"})
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert items, "事件应已写入"
    item = items[0]
    assert item["winning_org"] == "某建设集团有限公司"
    assert "tendering_org" not in item, "tendering_org 只在详情接口给，列表不该带"

    # 详情接口：两个字段都透出
    detail = api.get(f"/api/monitor/events/{item['id']}").json()
    assert detail["tendering_org"] == "某园区管理处"
    assert detail["winning_org"] == "某建设集团有限公司"

    # 幂等：同标题 + 同日期（org 不同）→ 指纹命中，跳过而不是新建
    run2 = _start_run(client)
    result = _post_events(
        client,
        run2,
        [
            _event(
                "某园区安防系统采购结果公告",
                event_type=EventType.RESULT.value,
                winning_org="另一家不该出现的公司",
            ),
        ],
    ).json()
    assert result["created"] == 0 and result["skipped"] == 1, (
        f"org 字段不参与指纹，重复提交应幂等跳过（实际 created={result['created']}）"
    )


# ============================================================
# 项目「长期无动态」（V0.3 阶段 3）
#
# 关键取舍：从无关联事件的新项目 `days_since_last_event is None`、`is_stagnant=False`
# —— 没有基准日就判停滞会让项目池全是红点，指标随即失去意义。
# ============================================================


def test_project_stagnation_flags(api, client, seed_org) -> None:
    _seed_project(client, "t-old", "沉寂项目", None)
    _seed_project(client, "t-recent", "活跃项目", None)
    _seed_project(client, "t-none", "崭新项目", None)

    _seed_events(
        client,
        [
            _event(
                "沉寂项目历史公告",
                project_id="t-old",
                event_date=(TODAY - timedelta(days=90)).isoformat(),
            ),
            _event("活跃项目今日公告", project_id="t-recent", event_date=TODAY.isoformat()),
        ],
    )

    body = api.get("/api/monitor/projects").json()
    items = {p["id"]: p for p in body["items"]}

    old = items["t-old"]
    assert old["last_event_date"] == (TODAY - timedelta(days=90)).isoformat()
    assert old["days_since_last_event"] == 90
    assert old["is_stagnant"] is True

    recent = items["t-recent"]
    assert recent["days_since_last_event"] == 0
    assert recent["is_stagnant"] is False

    fresh = items["t-none"]
    assert fresh["last_event_date"] is None
    assert fresh["days_since_last_event"] is None
    assert fresh["is_stagnant"] is False, "无基准日不判停滞"

    # 详情聚合与列表同口径
    detail = api.get("/api/monitor/projects/t-old").json()
    assert detail["days_since_last_event"] == 90
    assert detail["is_stagnant"] is True


def test_project_stagnation_boundary_is_exactly_60_days(api, client, seed_org) -> None:
    """阈值是「≥60 天」而非「>60 天」。"""
    _seed_project(client, "t-60", "临界项目", None)
    _seed_events(
        client,
        [
            _event(
                "临界项目公告",
                project_id="t-60",
                event_date=(TODAY - timedelta(days=60)).isoformat(),
            ),
        ],
    )

    item = next(
        p for p in api.get("/api/monitor/projects").json()["items"] if p["id"] == "t-60"
    )
    assert item["days_since_last_event"] == 60
    assert item["is_stagnant"] is True


