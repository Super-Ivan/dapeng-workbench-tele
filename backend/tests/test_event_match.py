"""工作台侧「保守兜底匹配」的规则、接入与回填测试。

覆盖三件事：

1. **匹配器判据**（`services/event_match.py`）：高分**且**领先才命中；
   分够但被第二名逼近 → 不命中；无信号 → 不命中；停用项目不参与。
2. **写入路径只补空**：采集侧已给 `project_id` 的事件绝不被兜底覆盖；
   开关关闭时完全不跑；兜底命中会留下可溯源的 `raw_data` 标记。
3. **存量回填 CLI**：dry-run 不写库、apply 幂等、板块随项目继承。

所有锚点均为**合成占位词**（无真实地名 / 机构名）。
"""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from app.config import settings
from app.models.customer import Sector
from app.models.mixins import now
from app.models.monitor import MonitorEvent, MonitorIngestRun, Project
from app.services import event_match
from app.services.event_match import (
    AUTO_MATCH_RAW_KEY,
    ProjectAnchor,
    build_anchor_index,
    match_event,
)
from tests.conftest import TEST_INGEST_TOKEN

# ============================================================
# 合成锚点（刻意与种子/真实数据无交集）
# ============================================================

ALPHA = ProjectAnchor(
    project_id="proj_alpha",
    aliases=("合成铝业", "铝业基地"),
    geography_anchors=("合成街道",),
    entity_anchors=("合成集团",),
)
BETA = ProjectAnchor(
    project_id="proj_beta",
    aliases=("合成物流",),
    geography_anchors=(),
    entity_anchors=(),
)

#: 命中 ALPHA 得 6(别名) + 2(地理) + 1(主体) + 1(标题别名) = 10
ALPHA_TITLE = "合成铝业基地在合成街道开工"
ALPHA_SUMMARY = "合成集团投资建设综合项目"


# ============================================================
# 一、匹配器判据（纯函数）
# ============================================================


def test_high_score_and_lead_matches() -> None:
    """高分 + 领先 → 命中，并给出分数与信号类别（可溯源）。"""
    outcome = match_event(
        title=ALPHA_TITLE, summary=ALPHA_SUMMARY, anchors=[ALPHA, BETA]
    )

    assert outcome.project_id == "proj_alpha"
    assert outcome.score >= event_match.DEFAULT_MIN_SCORE
    assert outcome.matched_by is not None and "alias" in outcome.matched_by
    assert "geography" in outcome.matched_by


def test_enough_score_but_second_close_is_rejected() -> None:
    """分数够但被第二名逼近 → **不命中**（宁可不匹配，也不赌一个）。

    构造：top = 10（3 别名 + 标题），second = 8（2 别名 + 1 地理），分差 2 < 3。
    """
    top = ProjectAnchor(
        project_id="proj_top",
        aliases=("甲区", "乙区", "丙区"),
        geography_anchors=(),
        entity_anchors=(),
    )
    second = ProjectAnchor(
        project_id="proj_second",
        aliases=("丁区", "戊区"),
        geography_anchors=("己路",),
        entity_anchors=(),
    )

    # title 含 top 的别名（拿到标题加成），summary 含 second 的别名与地理
    outcome = match_event(
        title="甲区乙区丙区综合动态",
        summary="丁区戊区己路相关消息",
        anchors=[top, second],
    )

    assert outcome.project_id is None, "领先不足时必须放弃，而不是挑一个"
    assert outcome.score >= event_match.DEFAULT_MIN_SCORE, "分数本身是够的，卡在领先量"


def test_no_signal_does_not_match() -> None:
    """没有任何锚点命中 → 分数为 0，不命中。"""
    outcome = match_event(
        title="与项目池完全无关的一条动态",
        summary="包含的词语都不在任何项目锚点里",
        anchors=[ALPHA, BETA],
    )

    assert outcome.project_id is None
    assert outcome.score == 0
    assert outcome.matched_by is None


def test_empty_anchors_does_not_match() -> None:
    """项目池为空（或全部停用）时安全返回不命中。"""
    outcome = match_event(title=ALPHA_TITLE, summary=ALPHA_SUMMARY, anchors=[])
    assert outcome.project_id is None


def test_inactive_project_is_excluded(db) -> None:
    """停用项目**不参与**匹配（与 build_project_reference 的 active 口径一致）。"""
    off = Project(
        id="proj_off",
        name="停用项目",
        priority="A",
        aliases=["合成铝业", "铝业基地"],
        geography_anchors=["合成街道"],
        entity_anchors=["合成集团"],
        is_active=False,
    )
    on = Project(
        id="proj_on",
        name="启用项目",
        priority="A",
        aliases=["完全无关的别名"],
        is_active=True,
    )
    db.add_all([off, on])
    db.flush()

    index = build_anchor_index([off, on])
    assert [item.project_id for item in index] == ["proj_on"]

    outcome = match_event(title=ALPHA_TITLE, summary=ALPHA_SUMMARY, anchors=index)
    assert outcome.project_id is None, "停用项目的锚点即使命中也不该被兜底采纳"


def test_build_anchor_index_accepts_dicts_default_active() -> None:
    """dict 形态（项目池接口的返回）可被预加载；缺 is_active 视为启用。"""
    index = build_anchor_index(
        [
            {
                "id": "proj_dict",
                "aliases": ["合成铝业", "铝业基地", "铝业基地"],  # 重复项应去重
                "geography_anchors": ["合成街道"],
                "entity_anchors": ["合成集团"],
            }
        ]
    )
    assert len(index) == 1
    assert index[0].aliases == ("合成铝业", "铝业基地")


# ============================================================
# 二、写入路径接入（HTTP）
# ============================================================


def _ingest_h() -> dict[str, str]:
    return {"Authorization": f"Bearer {TEST_INGEST_TOKEN}"}


def _start_run(client) -> int:
    resp = client.post(
        "/api/ingest/runs",
        headers=_ingest_h(),
        json={"slot": "morning", "trigger": "scheduled"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["run_id"]


def _post_events(client, run_id: int, events: list[dict]):
    return client.post(
        "/api/ingest/events",
        headers=_ingest_h(),
        json={"contract_version": "1.7", "run_id": run_id, "events": events},
    )


def _event_payload(title: str, **kw) -> dict:
    base = {
        "title": title,
        "event_date": date.today().isoformat(),
        "source": "合成来源",
        "source_group": "official",
        "event_type": "construction",
        "confidence": "none",
    }
    base.update(kw)
    return base


def _seed_project(db, *, project_id: str, sector_id: int | None = None, **anchors) -> None:
    db.add(
        Project(
            id=project_id,
            name=f"项目 {project_id}",
            priority="A",
            aliases=anchors.get("aliases"),
            geography_anchors=anchors.get("geography_anchors"),
            entity_anchors=anchors.get("entity_anchors"),
            is_active=anchors.get("is_active", True),
            sector_id=sector_id,
        )
    )
    db.commit()


def _event_rows(run_id: int) -> list[dict]:
    """用**全新会话**读取（HTTP 侧的提交对当前会话不一定可见）。"""
    from app.database import SessionLocal

    with SessionLocal() as db:
        rows = (
            db.execute(select(MonitorEvent).where(MonitorEvent.run_id == run_id))
            .scalars()
            .all()
        )
        return [
            {
                "id": row.id,
                "project_id": row.project_id,
                "sector_id": row.sector_id,
                "raw_data": row.raw_data,
                "title": row.title,
            }
            for row in rows
        ]


def test_ingest_fills_empty_project_id_and_inherits_sector(client, db_session) -> None:
    """采集侧没给 project_id 时，工作台兜底补上，并继承项目板块 + 留溯源标记。"""
    sector = Sector(name="合成板块", sort_order=1)
    db_session.add(sector)
    db_session.commit()
    _seed_project(
        db_session,
        project_id="proj_alpha",
        sector_id=sector.id,
        aliases=["合成铝业", "铝业基地"],
        geography_anchors=["合成街道"],
        entity_anchors=["合成集团"],
    )

    run_id = _start_run(client)
    resp = _post_events(
        client, run_id, [_event_payload(ALPHA_TITLE, summary=ALPHA_SUMMARY)]
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["created"] == 1

    rows = _event_rows(run_id)
    assert len(rows) == 1
    row = rows[0]
    assert row["project_id"] == "proj_alpha", "兜底应补上 project_id"
    assert row["sector_id"] == sector.id, "板块应随命中项目继承（ADR-010 R4）"
    assert AUTO_MATCH_RAW_KEY in (row["raw_data"] or {}), "必须留下可溯源的兜底标记"
    assert row["raw_data"][AUTO_MATCH_RAW_KEY]["project_id"] == "proj_alpha"


def test_ingest_does_not_overwrite_collection_side_match(client, db_session) -> None:
    """**只补空**：采集侧已给 project_id 的事件，即使别的项目锚点更强也不覆盖。"""
    _seed_project(
        db_session,
        project_id="proj_alpha",
        aliases=["与标题无关的别名"],
    )
    # beta 的锚点才是真正命中标题的那个
    _seed_project(
        db_session,
        project_id="proj_beta",
        aliases=["合成铝业", "铝业基地"],
        geography_anchors=["合成街道"],
        entity_anchors=["合成集团"],
    )

    run_id = _start_run(client)
    resp = _post_events(
        client,
        run_id,
        [
            _event_payload(
                ALPHA_TITLE,
                summary=ALPHA_SUMMARY,
                project_id="proj_alpha",  # 采集侧的判定
            )
        ],
    )
    assert resp.status_code == 200, resp.text

    row = _event_rows(run_id)[0]
    assert row["project_id"] == "proj_alpha", "不得覆盖采集侧已有的匹配结果"
    assert AUTO_MATCH_RAW_KEY not in (row["raw_data"] or {}), "覆盖时不该留下兜底标记"


def test_ingest_skips_fallback_when_switch_off(client, db_session, monkeypatch) -> None:
    """开关关闭时完全不跑兜底：事件保持未归类。"""
    monkeypatch.setattr(settings, "auto_match_unmatched", False)
    _seed_project(
        db_session,
        project_id="proj_alpha",
        aliases=["合成铝业", "铝业基地"],
        geography_anchors=["合成街道"],
        entity_anchors=["合成集团"],
    )

    run_id = _start_run(client)
    resp = _post_events(
        client, run_id, [_event_payload(ALPHA_TITLE, summary=ALPHA_SUMMARY)]
    )
    assert resp.status_code == 200, resp.text

    row = _event_rows(run_id)[0]
    assert row["project_id"] is None, "开关关闭时不该兜底匹配"
    assert AUTO_MATCH_RAW_KEY not in (row["raw_data"] or {})


# ============================================================
# 三、存量回填 CLI
# ============================================================


def _seed_run(db) -> int:
    run = MonitorIngestRun(
        slot="ad_hoc",
        trigger="manual",
        started_at=now(),
        status="success",
    )
    db.add(run)
    db.flush()
    return run.id


def _seed_orphan_event(db, *, run_id: int, title: str, index: int) -> int:
    event = MonitorEvent(
        run_id=run_id,
        title=title,
        summary=ALPHA_SUMMARY,
        event_date=date(2026, 1, 1),
        source="合成来源",
        source_group="official",
        event_type="other",
        confidence="none",
        project_id=None,
        content_hash=f"backfill-hash-{index}",
    )
    db.add(event)
    db.flush()
    return event.id


def _read_event(event_id: int) -> dict:
    from app.database import SessionLocal

    with SessionLocal() as db:
        row = db.get(MonitorEvent, event_id)
        assert row is not None
        return {
            "project_id": row.project_id,
            "sector_id": row.sector_id,
            "raw_data": row.raw_data,
        }


def test_backfill_dry_run_does_not_write(db_session, capsys) -> None:
    """dry-run 只预览、不写库。"""
    from app.scripts import backfill_event_matches

    sector = Sector(name="合成板块", sort_order=1)
    db_session.add(sector)
    db_session.commit()
    _seed_project(
        db_session,
        project_id="proj_alpha",
        sector_id=sector.id,
        aliases=["合成铝业", "铝业基地"],
        geography_anchors=["合成街道"],
        entity_anchors=["合成集团"],
    )
    run_id = _seed_run(db_session)
    event_id = _seed_orphan_event(db_session, run_id=run_id, title=ALPHA_TITLE, index=1)
    db_session.commit()

    code = backfill_event_matches.main(["--dry-run"])
    out = capsys.readouterr().out

    assert code == 0
    assert "将匹配：1 条" in out, out
    assert _read_event(event_id)["project_id"] is None, "dry-run 不得写库"


def test_backfill_apply_is_idempotent_and_inherits_sector(db_session, capsys) -> None:
    """apply 写入 project_id + 继承板块 + 留溯源；重复执行幂等（第二次 0 条）。"""
    from app.scripts import backfill_event_matches

    sector = Sector(name="合成板块", sort_order=1)
    db_session.add(sector)
    db_session.commit()
    _seed_project(
        db_session,
        project_id="proj_alpha",
        sector_id=sector.id,
        aliases=["合成铝业", "铝业基地"],
        geography_anchors=["合成街道"],
        entity_anchors=["合成集团"],
    )
    run_id = _seed_run(db_session)
    event_id = _seed_orphan_event(db_session, run_id=run_id, title=ALPHA_TITLE, index=2)
    db_session.commit()

    assert backfill_event_matches.main(["--apply"]) == 0
    first_out = capsys.readouterr().out
    assert "已匹配：1 条" in first_out, first_out

    row = _read_event(event_id)
    assert row["project_id"] == "proj_alpha"
    assert row["sector_id"] == sector.id, "板块应随命中项目继承"
    assert AUTO_MATCH_RAW_KEY in (row["raw_data"] or {})

    # 第二次：已匹配的跳过 → 0 条
    assert backfill_event_matches.main(["--apply"]) == 0
    second_out = capsys.readouterr().out
    assert "候选事件（project_id 为空）：0 条" in second_out, second_out
    assert "已匹配：0 条" in second_out, second_out
    assert _read_event(event_id)["project_id"] == "proj_alpha"
