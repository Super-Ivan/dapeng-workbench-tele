"""提醒引擎与首页驾驶舱（M2b §4.2 / §3.2）的测试。

提醒是**定时静默执行**的东西，出错时用户最先感知到的不是报错而是"今天怎么没事"。
因此这里的重点不是"能不能发"，而是：

- **幂等**：同一天重复跑不会重复记录；
- **聚合**：记录层逐事项、推送层逐人，两层粒度都对；
- **降级**：批次根本没跑过，首页也必须是完整的。
"""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select

TODAY = date.today()


def _make_customer(api, code: str, name: str, manager_id: int | None = None) -> int:
    payload = {"direct_sales_code": code, "name": name}
    if manager_id is not None:
        payload["manager_id"] = manager_id
    resp = api.post("/api/customers", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _follow_up(
    api, cid: int, *, days_offset: int, content: str, owner_manager_id=None, priority="medium"
) -> dict:
    """建一条跟进事项。

    截止日期只能建成"今天或以后"（接口层不允许过去）。要造**超期**场景，
    建完再调 `_force_overdue` 把日期压到过去 —— 这既符合真实成因（事项放久了自然过期），
    也顺带证明"接口不允许过去"这条校验确实生效。
    """
    assert days_offset >= 0, "接口不允许创建截止日期在过去的事项，请用 _force_overdue"
    payload = {
        "customer_id": cid,
        "content": content,
        "due_date": (TODAY + timedelta(days=days_offset)).isoformat(),
        "priority": priority,
    }
    if owner_manager_id is not None:
        payload["owner_manager_id"] = owner_manager_id
    resp = api.post("/api/follow-ups", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _force_overdue(api, fu_id: int, days: int) -> None:
    """把截止日期压到过去，模拟"事项放久了自然超期"。"""
    from app.database import SessionLocal
    from app.models import FollowUp

    with SessionLocal() as db:
        row = db.get(FollowUp, fu_id)
        row.due_date = TODAY - timedelta(days=days)
        db.commit()


# ============================================================
# 提醒级别
# ============================================================


def test_compute_level_covers_three_bands_and_skips_others() -> None:
    from app.enums import ReminderLevel
    from app.services.reminders import compute_level

    assert compute_level(TODAY, TODAY) is ReminderLevel.DUE_TODAY
    assert compute_level(TODAY + timedelta(days=1), TODAY) is ReminderLevel.DUE_SOON
    assert compute_level(TODAY - timedelta(days=7), TODAY) is ReminderLevel.OVERDUE
    # 还早着呢 —— 提前太多天提醒等于没有提醒
    assert compute_level(TODAY + timedelta(days=2), TODAY) is None
    assert compute_level(TODAY + timedelta(days=30), TODAY) is None


def test_terminal_follow_up_leaves_reminder_scope(api, seed_org) -> None:
    cid = _make_customer(api, "DPR001", "终止事项")
    fu = _follow_up(api, cid, days_offset=0, content="今天到期的待办事项")
    api.put(f"/api/follow-ups/{fu['id']}/status", json={"status": "completed"})

    result = api.post("/api/tasks/reminders/run").json()

    assert result["candidates"] == 0
    assert result["recorded"] == 0


# ============================================================
# 提醒批次：记录层
# ============================================================


def test_batch_records_one_row_per_item_level_day(api, seed_org) -> None:
    cid = _make_customer(api, "DPR002", "记录层")
    overdue = _follow_up(api, cid, days_offset=1, content="这条会变成超期事项")
    _force_overdue(api, overdue["id"], 5)
    today_item = _follow_up(api, cid, days_offset=0, content="今天到期的待办事项")
    soon_item = _follow_up(api, cid, days_offset=1, content="明天到期的待办事项")
    _follow_up(api, cid, days_offset=10, content="十天后的待办，不该进提醒")

    result = api.post("/api/tasks/reminders/run").json()

    assert result["candidates"] == 3
    assert result["recorded"] == 3

    from app.database import SessionLocal
    from app.models import ReminderLog

    with SessionLocal() as db:
        rows = db.execute(select(ReminderLog).order_by(ReminderLog.follow_up_id)).scalars().all()
        levels = {r.level for r in rows}

    assert levels == {"overdue", "due_today", "due_soon"}
    assert today_item["id"] in {r.follow_up_id for r in rows}
    assert soon_item["id"] in {r.follow_up_id for r in rows}


def test_batch_is_idempotent_within_the_same_day(api, seed_org) -> None:
    """同一事项 × 同一级别 × 同一天只记一次（唯一约束 + 前置查询双重保证）。"""
    cid = _make_customer(api, "DPR003", "幂等验证")
    _follow_up(api, cid, days_offset=0, content="今天到期的待办事项")

    first = api.post("/api/tasks/reminders/run").json()
    second = api.post("/api/tasks/reminders/run").json()

    assert first["recorded"] == 1
    assert second["recorded"] == 0
    assert second["already_logged"] == 1

    from app.database import SessionLocal
    from app.models import ReminderLog

    with SessionLocal() as db:
        assert len(db.execute(select(ReminderLog)).scalars().all()) == 1


def test_overdue_item_is_reminded_again_on_a_later_day(api, seed_org, db_session) -> None:
    """超期项每日重复提醒 —— 记录层刻意不做收敛，刷屏由推送层聚合消除。"""
    from app.models import FollowUp, ReminderLog
    from app.services.reminders import run_reminder_batch

    cid = _make_customer(api, "DPR004", "每日重复")
    fu = _follow_up(api, cid, days_offset=0, content="超期且每日提醒的事项")
    _force_overdue(api, fu["id"], 3)

    run_reminder_batch(db_session, ref_date=TODAY)
    db_session.commit()
    run_reminder_batch(db_session, ref_date=TODAY + timedelta(days=1))
    db_session.commit()

    rows = db_session.execute(select(ReminderLog)).scalars().all()
    assert len(rows) == 2, "同一条超期事项在不同日期应各留一条记录"
    assert db_session.get(FollowUp, fu["id"]).status == "pending"


# ============================================================
# 提醒批次：推送层聚合
# ============================================================


def test_messages_are_aggregated_per_owner(api, seed_org) -> None:
    """每人每天至多一条消息（m2b §2.3.1）—— 这是"不刷屏"的全部实现。"""
    zhang, li = seed_org["manager_ids"]
    a = _make_customer(api, "DPR010", "甲客户", manager_id=zhang)
    b = _make_customer(api, "DPR011", "乙客户", manager_id=zhang)
    c = _make_customer(api, "DPR012", "丙客户", manager_id=li)
    _follow_up(api, a, days_offset=0, content="甲客户今天到期的待办事项")
    _follow_up(api, b, days_offset=0, content="乙客户今天到期的待办事项")
    _follow_up(api, c, days_offset=0, content="丙客户今天到期的待办事项")

    result = api.post("/api/tasks/reminders/run").json()

    assert result["recorded"] == 3, "记录层仍是逐事项"
    assert result["owners"] == 2, "推送层聚合为两人"
    assert len(result["message_preview"]) == 2

    zhang_message = next(m for m in result["message_preview"] if "张三" in m)
    assert "共 2 条" in zhang_message
    assert zhang_message.count("·") == 2


def test_message_ordering_is_overdue_then_today_then_soon(api, seed_org) -> None:
    zhang = seed_org["manager_ids"][0]
    cid = _make_customer(api, "DPR013", "排序客户", manager_id=zhang)
    soon = _follow_up(api, cid, days_offset=1, content="明天到期的待办事项")
    overdue = _follow_up(api, cid, days_offset=1, content="已经超期的待办事项")
    _force_overdue(api, overdue["id"], 9)
    _follow_up(api, cid, days_offset=0, content="今天到期的待办事项")

    result = api.post("/api/tasks/reminders/run").json()

    message = result["message_preview"][0]
    lines = message.split("\n")[1:]
    assert "已超期 9 天" in lines[0]
    assert "今日到期" in lines[1]
    assert "还剩 1 天" in lines[2]
    assert soon["id"] != overdue["id"]


def test_items_without_owner_form_their_own_group(api, seed_org) -> None:
    """没有负责人的事项不能被丢掉 —— 那恰恰是最该被看见的一类。"""
    cid = _make_customer(api, "DPR014", "无主客户")
    _follow_up(api, cid, days_offset=0, content="没人负责的待办事项")

    result = api.post("/api/tasks/reminders/run").json()

    assert result["owners"] == 1
    assert "未分配" in result["message_preview"][0]


def test_station_channel_is_fallback_and_always_succeeds(api, seed_org) -> None:
    cid = _make_customer(api, "DPR015", "站内通道")
    _follow_up(api, cid, days_offset=0, content="站内通道验证待办事项")

    result = api.post("/api/tasks/reminders/run").json()

    stations = [c for c in result["channels"] if c["channel"] == "station"]
    assert len(stations) == 1
    assert stations[0]["sent"] == 1

    from app.notifiers import all_notifiers

    station = next(n for n in all_notifiers() if n.name == "station")
    assert station.enabled is True
    assert station.is_fallback is True, "兜底通道不可被禁用"


def test_failed_channel_does_not_block_other_channels(monkeypatch, api, seed_org) -> None:
    """单渠道失败不影响其它渠道（PRD §4.4 要求②）。"""
    from app.enums import ReminderChannel
    from app.notifiers import base as notifier_base

    class ExplodingNotifier(notifier_base.Notifier):
        channel = ReminderChannel.EMAIL

        def send(self, message):  # noqa: ANN001
            raise RuntimeError("模拟外部渠道炸了")

    cid = _make_customer(api, "DPR016", "通道隔离")
    _follow_up(api, cid, days_offset=0, content="验证渠道之间互不牵连")

    import app.notifiers as registry

    monkeypatch.setattr(registry, "_NOTIFIERS", [*registry._NOTIFIERS, ExplodingNotifier()])

    result = api.post("/api/tasks/reminders/run").json()

    outcomes = {c["channel"]: c for c in result["channels"]}
    assert outcomes["station"]["sent"] == 1, "站内通道必须照常送达"
    assert outcomes["email"]["failed"] == 1
    # 只要有任一渠道送达，这条事项就算提醒到了
    assert result["recorded"] == 1

    from app.database import SessionLocal
    from app.models import ReminderLog

    with SessionLocal() as db:
        assert db.execute(select(ReminderLog)).scalars().one().status == "sent"


# ============================================================
# 首页驾驶舱
# ============================================================


def test_dashboard_stats_and_three_reminder_bands(api, seed_org) -> None:
    cid = _make_customer(api, "DPD001", "驾驶舱客户", manager_id=seed_org["manager_ids"][0])
    overdue = _follow_up(api, cid, days_offset=1, content="已超期的待办事项甲")
    _force_overdue(api, overdue["id"], 4)
    _follow_up(api, cid, days_offset=0, content="今天到期的待办事项乙")
    _follow_up(api, cid, days_offset=1, content="明天到期的待办事项丙")
    _follow_up(api, cid, days_offset=5, content="本周内到期的待办事项丁")
    _follow_up(api, cid, days_offset=40, content="很久以后才到期的待办事项戊")

    dash = api.get("/api/dashboard").json()

    assert dash["today"] == TODAY.isoformat()
    assert dash["stats"] == {
        "due_today": 1,
        "overdue": 1,
        # 「本周」= 今天起 7 天内（含今天），已超期的不计入 → 今天/明天/+5 共 3 条
        "due_this_week": 3,
        "overdue_key_customers": 0,
    }
    assert [c["days_offset"] for c in dash["overdue"]] == [-4]
    assert [c["days_offset"] for c in dash["due_today"]] == [0]
    assert [c["days_offset"] for c in dash["due_soon"]] == [1]
    assert dash["overdue"][0]["owner_manager_name"] == "张三"


def test_dashboard_works_without_any_reminder_run(api, seed_org) -> None:
    """降级要求：推送批次一次都没跑过，首页也必须完整可用。"""
    cid = _make_customer(api, "DPD002", "降级验证")
    _follow_up(api, cid, days_offset=0, content="从未跑过提醒批次的事项")

    from app.database import SessionLocal
    from app.models import ReminderLog

    with SessionLocal() as db:
        assert db.execute(select(ReminderLog)).scalars().all() == []

    dash = api.get("/api/dashboard").json()

    assert dash["stats"]["due_today"] == 1
    assert len(dash["due_today"]) == 1


def test_dashboard_to_visit_puts_overdue_key_customers_on_top(api, seed_org) -> None:
    """置顶条件 = **重点客户 + 超 30 天**，两个条件缺一不可（m2b §3.2）。

    四种组合放在一起，才能同时锁定两件事：① 够格的重点客户必须压过"天数更多的普通客户"；
    ② 光有「重点」还不够 —— 20 天没走访的重点客户不该插到 90 天的普通客户前面，
    否则阈值形同虚设。
    """
    zhang = seed_org["manager_ids"][0]
    key_overdue = _make_customer(api, "DPD010", "重点客户已超期", manager_id=zhang)
    normal_late = _make_customer(api, "DPD011", "普通客户久未走访", manager_id=zhang)
    key_not_overdue = _make_customer(api, "DPD013", "重点客户未超期", manager_id=zhang)
    normal_recent = _make_customer(api, "DPD012", "普通客户刚走访", manager_id=zhang)

    for cid, days_ago in ((key_overdue, 40), (normal_late, 90), (key_not_overdue, 20), (normal_recent, 2)):
        api.post(
            "/api/visits",
            json={
                "customer_id": cid,
                "visit_date": (TODAY - timedelta(days=days_ago)).isoformat(),
                "our_participants": ["张三"],
                "summary": "本次沟通围绕年度合作与专线扩容需求展开，对方愿意继续推进。",
            },
        )
    api.put(f"/api/customers/{key_overdue}/key-customer", json={"is_key_customer": True})
    api.put(f"/api/customers/{key_not_overdue}/key-customer", json={"is_key_customer": True})

    items = api.get("/api/dashboard").json()["to_visit"]
    ids = [i["customer_id"] for i in items]

    assert ids[0] == key_overdue, "够格的重点客户必须压过天数更多的普通客户"
    assert ids.index(normal_late) < ids.index(key_not_overdue), "「重点」不足以置顶，还须超 30 天"
    assert ids.index(key_not_overdue) < ids.index(normal_recent)

    top = items[0]
    assert top["visit_overdue"] is True
    assert top["days_since_visit"] == 40
    assert items[1]["visit_overdue"] is False


def test_dashboard_to_visit_is_truncated_to_ten(api, seed_org) -> None:
    """整体截断默认前 10 条，并给出截断前总数（m2b §3.2）。"""
    for index in range(14):
        _make_customer(api, f"DPD1{index:02d}", f"批量客户{index}")

    dash = api.get("/api/dashboard").json()

    assert len(dash["to_visit"]) == 10
    assert dash["to_visit_total"] == 14
    assert dash["to_visit_truncated"] is True


def test_dashboard_counts_overdue_key_customers(api, seed_org) -> None:
    cid = _make_customer(api, "DPD020", "超标重点客户")
    api.post(
        "/api/visits",
        json={
            "customer_id": cid,
            "visit_date": (TODAY - timedelta(days=45)).isoformat(),
            "our_participants": ["张三"],
            "summary": "上一次走访已经是一个半月前，需要尽快安排下一次拜访。",
        },
    )
    api.put(f"/api/customers/{cid}/key-customer", json={"is_key_customer": True})

    assert api.get("/api/dashboard").json()["stats"]["overdue_key_customers"] == 1


# ============================================================
# 采集状态条（M4 起读 monitor_ingest_runs 表，不再是中间文件）
# ============================================================


def _make_run(status: str, *, finished_ago: timedelta | None = None) -> None:
    """直接落一条采集批次，供采集状态条断言。

    刻意直连库而不是走 `/api/ingest/*`：本文件测的是**首页如何解读采集状态**，
    不是采集契约本身（那属于 M4 的测试）。用接口造数据会把两件事的失败耦在一起。
    """
    from app.database import SessionLocal
    from app.models.mixins import now
    from app.models.monitor import MonitorIngestRun

    with SessionLocal() as db:
        finished_at = None if finished_ago is None else now() - finished_ago
        db.add(
            MonitorIngestRun(
                slot="morning",
                trigger="scheduled",
                started_at=(finished_at or now() - timedelta(hours=1)),
                finished_at=finished_at,
                status=status,
            )
        )
        db.commit()


def test_ingest_status_is_unknown_without_runs(api, seed_org) -> None:
    """一条采集记录都没有时如实显示「尚无成功采集记录」，不编造绿灯。"""
    ingest = api.get("/api/dashboard").json()["ingest"]

    assert ingest["status"] == "unknown"
    assert ingest["last_success_at"] is None
    assert "尚无成功采集记录" in ingest["message"]


def test_ingest_status_fresh_warning_and_stale(api, seed_org) -> None:
    """按距最近成功采集的时长分档：≤12h 正常 / 12–24h 黄 / >24h 红（验收 15）。"""
    from app.database import SessionLocal
    from app.models.mixins import now
    from app.models.monitor import MonitorIngestRun

    cases = [
        (timedelta(hours=1), "fresh"),
        (timedelta(hours=18), "warning"),
        (timedelta(hours=40), "stale"),
    ]
    for lag, expected in cases:
        with SessionLocal() as db:
            db.add(
                MonitorIngestRun(
                    slot="morning",
                    trigger="scheduled",
                    started_at=now() - lag - timedelta(minutes=5),
                    finished_at=now() - lag,
                    status="success",
                )
            )
            db.commit()
        assert api.get("/api/dashboard").json()["ingest"]["status"] == expected, lag


def test_ingest_status_red_when_latest_run_failed(api, seed_org) -> None:
    """最近一次采集全部来源失败 → 立刻红色横幅，不受"距上次成功多久"影响（验收 2）。

    这是最容易做错的一条：只按时长判断会把「5 小时前成功、刚刚这一班全挂」
    显示成绿灯 —— 而 PRD 明确要求采集异常 24 小时内首屏可见。
    """
    _make_run("success", finished_ago=timedelta(hours=3))
    assert api.get("/api/dashboard").json()["ingest"]["status"] == "fresh"

    from app.database import SessionLocal
    from app.models.mixins import now
    from app.models.monitor import MonitorIngestRun

    with SessionLocal() as db:
        db.add(
            MonitorIngestRun(
                slot="noon",
                trigger="scheduled",
                started_at=now() - timedelta(minutes=10),
                finished_at=now() - timedelta(minutes=2),
                status="failed",
                error_msg="全部来源不可达",
            )
        )
        db.commit()

    ingest = api.get("/api/dashboard").json()["ingest"]
    assert ingest["status"] == "stale"
    assert "全部来源失败" in ingest["message"]
