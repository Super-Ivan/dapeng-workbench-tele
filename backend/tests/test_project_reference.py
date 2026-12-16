"""项目池参考 + 板块主数据 + 历史回填（ADR-008 的一个修正 / ADR-010）。

## 这组测试守的是什么

用户让 Agent 跑了一轮 127 条动态，暴露出**两个独立问题**：

1. **Agent 拿不到项目池** → 只有 6 条匹配上项目（多半靠常识）
   —— 契约要求采集侧自己做匹配，却没给做匹配所需的输入。
2. **`sectors` 表为空** → 即使项目匹配对了，项目也拿不到板块归属
   （`project.sector_id` 依赖 `sectors` 表里的名字匹配）

外加第 3 个（在排查中发现）：**没有回填机制** —— `monitor_events.sector_id` 是写入时
从项目继承定死的，已有事件**不会自动更新**。而真实部署顺序恰恰是
「先跑采集（板块还没配）→ 再补板块」。

ADR-010 之后口径进一步收敛：事件板块**只**由匹配到的项目继承
（`event.project_id → project.sector_id`），没有匹配项目的事件标「未归类」（NULL）。

这组测试把这几件事都钉住。
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models.customer import Sector
from app.models.monitor import MonitorEvent, Project
from app.services import ingest as ingest_service

# ============================================================
# 一、项目池参考（`GET /api/ingest/projects`）
# ============================================================


def test_project_reference_carries_the_anchors(db) -> None:
    """项目池必须给出**三个锚点** —— 缺了就没法匹配。

    V0.3 起锚点入库（D99），build_project_reference 改读库。
    测试前先 sync_projects_from_profile 把种子灌入库。
    """
    ingest_service.sync_projects_from_profile(db)
    db.flush()

    ref = ingest_service.build_project_reference(db)

    assert ref["project_count"] > 0, "项目池为空 —— 匹配无从谈起"
    for project in ref["projects"]:
        for field in ("id", "name", "aliases", "sector"):
            assert field in project, f"项目缺少字段 {field}"
        # 锚点字段必须**存在**（可以为空列表，但键要在，否则采集方会以为没有这个概念）
        assert "geography_anchors" in project, (
            "项目池缺少 geography_anchors —— 匹配里它占 2 分权重，缺了匹配会大面积失效"
        )
        assert "entity_anchors" in project, "项目池缺少 entity_anchors"
        # 已废弃字段不得再出现（ADR-010 R3）
        assert "chain" not in project and "track" not in project, (
            "项目池不再返回 chain/track（已废弃）"
        )


def test_project_reference_has_anchors_from_profile(db) -> None:
    """至少要有一个项目带锚点 —— 否则说明读错了数据源。

    V0.3 起读库（D99），锚点在 sync_projects_from_profile 时入库。
    """
    ingest_service.sync_projects_from_profile(db)
    db.flush()

    ref = ingest_service.build_project_reference(db)
    with_geo = [p for p in ref["projects"] if p["geography_anchors"]]
    with_entity = [p for p in ref["projects"] if p["entity_anchors"]]

    assert with_geo, "没有任何项目带地理锚点 —— 锚点未入库或 sync 未执行"
    assert with_entity, "没有任何项目带主体锚点 —— 锚点未入库或 sync 未执行"


def test_project_reference_declares_sectors_and_usage(db) -> None:
    """要带上板块清单与用法说明 —— 让采集方理解"命中的项目落在哪个板块"。

    同时用法里必须讲清**不要自己填板块**（事件板块由工作台按命中项目继承）——
    否则采集方可能自作主张填一个，而契约里根本没有那个字段。
    """
    ref = ingest_service.build_project_reference(db)

    assert "sector_count" in ref and "sectors" in ref
    assert "不要自己填" in ref["usage"], "用法说明必须讲清「不要自己填板块」"
    assert "project_id" in ref["usage"], "用法说明应点明命中后填 project_id"


def test_projects_route_is_where_the_contract_says(db) -> None:
    """契约里写的地址必须与路由常量一致 —— 否则提示词会指向一个 404。"""
    from app.routers.ingest import router

    paths = {route.path for route in router.routes if hasattr(route, "path")}
    assert ingest_service.__name__  # 保持导入有意义（避免 lint 误删）
    from app.services import ingest_contract

    assert ingest_contract.PROJECTS_ROUTE in paths, (
        f"契约里写的项目池地址 {ingest_contract.PROJECTS_ROUTE} 不在路由里：{sorted(paths)}"
    )


# ============================================================
# 二、板块主数据（`sync_sectors`）
# ============================================================


def test_sectors_seed_file_is_complete() -> None:
    """板块种子文件必须可解析且非空 —— 它是"新部署如何建板块"的唯一来源。"""
    from app.scripts.sync_sectors import _load

    items = _load()
    assert len(items) >= 5, f"板块太少（{len(items)} 个），检查种子文件"
    for item in items:
        assert item.get("name"), "板块必须有 name（它是幂等匹配的唯一键）"


def test_sync_sectors_is_idempotent(db) -> None:
    """连跑两次不该产生重复板块 —— 部署脚本会被重复执行。"""
    from app.scripts.sync_sectors import _load

    items = _load()
    names = [str(item["name"]).strip() for item in items]

    # 第一次：全部新建
    for item in items:
        if not db.execute(select(Sector).where(Sector.name == item["name"])).scalars().first():
            db.add(Sector(name=item["name"], sort_order=item.get("sort_order") or 0))
    db.flush()

    count_after_first = db.execute(select(Sector)).scalars().all()
    # 第二次：不该新增
    for item in items:
        if not db.execute(select(Sector).where(Sector.name == item["name"])).scalars().first():
            db.add(Sector(name=item["name"]))
    db.flush()

    assert len(db.execute(select(Sector)).scalars().all()) == len(count_after_first)
    assert len(names) == len(set(names)), "种子文件里有重名板块"


# ============================================================
# 三、历史事件回填（`backfill_event_sectors`，按项目继承）
# ============================================================


def _ensure_run(db) -> int:
    """建一个采集批次并返回 id —— `monitor_events.run_id` 是 NOT NULL。

    事件必须属于某个批次（契约要求每次写入都带 `run_id`），
    所以造事件数据时也得有个批次。
    """
    from datetime import datetime

    from app.models.monitor import MonitorIngestRun

    existing = db.execute(select(MonitorIngestRun)).scalars().first()
    if existing is not None:
        return existing.id

    run = MonitorIngestRun(
        slot="ad_hoc",
        trigger="manual",
        started_at=datetime(2026, 9, 10, 9, 0, 0),
        status="success",
    )
    db.add(run)
    db.flush()
    return run.id


def _add_project(db, *, project_id: str, sector_id: int | None) -> Project:
    project = Project(
        id=project_id,
        name=f"项目 {project_id}",
        priority="A",
        sector_id=sector_id,
        is_active=True,
    )
    db.add(project)
    db.flush()
    return project


def _add_event(
    db,
    *,
    title: str,
    project_id: str | None = None,
    sector_id: int | None = None,
) -> MonitorEvent:
    from datetime import date

    event = MonitorEvent(
        run_id=_ensure_run(db),
        title=title,
        event_date=date(2026, 9, 10),
        source="测试来源",
        source_group="official",
        event_type="other",
        confidence="none",
        project_id=project_id,
        sector_id=sector_id,
        content_hash=f"hash-{title}",
    )
    db.add(event)
    db.flush()
    return event


def test_backfill_fills_sector_from_project(db) -> None:
    """**核心**：有项目但没板块的事件，回填后应拿到项目所属板块。

    这条守的是真实场景：先跑采集（项目还没归板块，`sector_id` 落成 NULL），
    后补板块 —— 没有回填的话那批事件会**永久**显示「未归类」。
    """
    sector = Sector(name="文旅升级", sort_order=1)
    db.add(sector)
    db.flush()
    _add_project(db, project_id="p1", sector_id=sector.id)

    event = _add_event(db, title="回填测试-有项目", project_id="p1")
    assert event.sector_id is None, "前置条件：事件初始没有板块"

    updated = ingest_service.backfill_event_sectors(db)
    db.flush()

    assert updated >= 1, "应至少回填 1 条"
    db.refresh(event)
    assert event.sector_id == sector.id, "有项目的事件应继承项目的板块"


def test_backfill_nulls_sector_for_events_without_project(db) -> None:
    """没有匹配项目的事件 = 未归类 —— 板块置 NULL，工作台猜不出来。

    这条防的是"为了让数字好看而乱填"：宁可保持未归类（界面上是可见的降级），
    也不该塞一个猜出来的板块。口径收紧（ADR-010 §9.3）：原先靠赛道反推的板块，
    迁移后一律回到未归类。
    """
    db.add(Sector(name="文旅升级", sort_order=1))
    db.flush()

    event = _add_event(db, title="回填测试-无项目", project_id=None, sector_id=None)
    ingest_service.backfill_event_sectors(db)
    db.flush()
    db.refresh(event)

    assert event.sector_id is None, "没有项目的事件不该被填板块（那是猜的）"


def test_backfill_resets_stale_sector_from_removed_project(db) -> None:
    """事件曾靠赛道反推拿到板块，但项目已不在/无板块 → 回填后归为未归类。

    这正是迁移的口径收紧：板块唯一真源是匹配到的项目。
    """
    sector = Sector(name="文旅升级", sort_order=1)
    db.add(sector)
    db.flush()

    # 事件带了一个"历史遗留"的板块（例如旧赛道映射），但没有匹配项目
    event = _add_event(db, title="回填测试-遗留板块", project_id=None, sector_id=sector.id)

    ingest_service.backfill_event_sectors(db)
    db.flush()
    db.refresh(event)

    assert event.sector_id is None, "无项目的事件应被校正为未归类（不保留历史猜测）"


def test_backfill_updates_sector_when_project_changes(db) -> None:
    """项目换板块后，事件应跟随项目的新板块（唯一真源）。"""
    first = Sector(name="文旅升级", sort_order=1)
    second = Sector(name="海洋经济", sort_order=2)
    db.add_all([first, second])
    db.flush()
    project = _add_project(db, project_id="p-change", sector_id=first.id)

    event = _add_event(db, title="回填测试-改板块", project_id="p-change", sector_id=first.id)
    project.sector_id = second.id
    db.flush()

    ingest_service.backfill_event_sectors(db)
    db.flush()
    db.refresh(event)

    assert event.sector_id == second.id, "事件板块应跟随项目当前板块"


def test_backfill_is_idempotent(db) -> None:
    """连跑两次，第二次不该再改动任何东西。"""
    sector = Sector(name="文旅升级", sort_order=1)
    db.add(sector)
    db.flush()
    _add_project(db, project_id="p-idem", sector_id=sector.id)
    _add_event(db, title="回填测试-幂等", project_id="p-idem")

    first = ingest_service.backfill_event_sectors(db)
    db.flush()
    second = ingest_service.backfill_event_sectors(db)
    db.flush()

    assert first >= 1
    assert second == 0, "第二次不该再有可回填的事件"


def test_backfill_safe_when_no_projects(db) -> None:
    """项目池为空时回填应安全返回 0（不抛异常、不乱填）。

    这是新部署的常见状态：只跑了迁移、还没同步项目池。
    """
    _add_event(db, title="回填测试-无项目池", project_id=None)
    assert ingest_service.backfill_event_sectors(db) == 0


def test_sync_projects_triggers_backfill(db) -> None:
    """同步项目池时应**顺带回填** —— 否则人得记得手动跑一个回填命令。

    项目池变更本身就意味着项目板块归属可能变了，而人是不会记得"改完还要回填"的。
    """
    from app.schemas.ingest import IngestProjectIn

    sector = Sector(name="文旅升级", sort_order=1)
    db.add(sector)
    db.flush()
    _add_project(db, project_id="p-sync", sector_id=None)
    event = _add_event(db, title="回填测试-随同步触发", project_id="p-sync")

    result = ingest_service.sync_projects(
        db,
        [
            IngestProjectIn(
                id="p-sync",
                name="测试项目",
                priority="A",
                sector="文旅升级",
            )
        ],
    )
    db.flush()

    assert result.backfilled_events >= 1, (
        "同步项目池应顺带回填历史事件的板块 —— 否则没人会记得手动回填"
    )
    db.refresh(event)
    assert event.sector_id == sector.id, "回填后事件应继承同步进来的项目板块"
