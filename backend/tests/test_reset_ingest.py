"""清零脚本 `app.scripts.reset_ingest` 的行为。

这个脚本是**不可逆删除**，所以它的守卫比一般脚本更需要测试盯住：

1. **删除顺序** —— 先删引用方（marks）、再删被引用方（events → runs）。
   顺序反了在有外键约束时会直接报错，在 SQLite 默认配置下则可能静默留下孤儿。
2. **默认不删** —— 不带 `--yes` 必须一行都不动。手滑执行是最现实的误用。
3. **只清采集产物** —— 主数据（板块 / 项目池）必须留着，
   否则清一次就得重跑初始化，等于把"方便重跑"变成"制造麻烦"。

用 `client` fixture 是为了让 `app_engine` 先把表建到测试库上 ——
脚本走的是 `SessionLocal`（全局引擎，读同一个 `DATABASE_URL`），
用内存库的 `db` fixture 是碰不到它的。
"""

from __future__ import annotations

from datetime import date

import pytest

from app.database import SessionLocal
from app.models.customer import Sector
from app.models.monitor import MonitorEvent, MonitorIngestRun
from app.scripts import reset_ingest


@pytest.fixture
def seeded(client) -> int:
    """塞一条采集批次 + 一条事件 + 一个板块，返回事件 id。"""
    db = SessionLocal()
    try:
        run = MonitorIngestRun(slot="ad_hoc", trigger="manual", status="success")
        db.add(run)
        db.flush()

        event = MonitorEvent(
            title="待清零的测试事件",
            event_date=date(2026, 9, 15),
            source="测试来源",
            source_group="official",
            event_type="other",
            confidence="none",
            run_id=run.id,
            content_hash="reset-test-hash",
        )
        db.add(event)
        if not db.query(Sector).filter_by(name="清零测试板块").first():
            db.add(Sector(name="清零测试板块"))
        db.commit()
        return event.id
    finally:
        db.close()


def _event_count() -> int:
    db = SessionLocal()
    try:
        return db.query(MonitorEvent).count()
    finally:
        db.close()


def _sector_count() -> int:
    db = SessionLocal()
    try:
        return db.query(Sector).count()
    finally:
        db.close()


def test_scope_deletes_children_before_parents() -> None:
    """marks → events → runs：先删引用方，再删被引用方。"""
    names = [name for name, _model in reset_ingest.DEFAULT_SCOPE]
    assert names.index("monitor_event_marks") < names.index("monitor_events")
    assert names.index("monitor_events") < names.index("monitor_ingest_runs")


def test_master_data_is_out_of_default_scope() -> None:
    """默认范围不能碰到主数据 —— 清一次就要重跑初始化的话，这脚本没人敢用。"""
    names = [name for name, _model in reset_ingest.DEFAULT_SCOPE]
    assert "sectors" not in names
    assert "projects" not in names


def test_dry_run_deletes_nothing(seeded: int) -> None:
    """不带 `--yes` 只预览。删除不可逆，默认必须是安全的那一边。"""
    assert _event_count() == 1

    assert reset_ingest.main([]) == 0

    assert _event_count() == 1, "预览模式删了数据 —— 这是最危险的回归"


def test_yes_clears_events_but_keeps_sectors(seeded: int) -> None:
    sectors_before = _sector_count()
    assert sectors_before >= 1

    assert reset_ingest.main(["--yes"]) == 0

    assert _event_count() == 0, "采集事件没清掉"
    assert _sector_count() == sectors_before, "板块被误删 —— 主数据必须保留"


def test_empty_database_is_not_an_error(client) -> None:
    """全空时应该友好退出（返回 0），而不是报「删了 0 条」这种虚惊。"""
    assert reset_ingest.main(["--yes"]) == 0
