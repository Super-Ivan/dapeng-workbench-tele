"""m4 废弃赛道 / 片区链，事件板块改由项目继承（ADR-010，契约 1.7）

Revision ID: f6a7b8c9d0e1
Revises: e5f6a7b8c9d0
Create Date: 2026-09-20 09:00:00.000000

变更内容（ADR-010 R3/R4；`docs/PRD/radar-restructure.md` §3）：

1. **存量事件板块回填（口径收紧）**：`monitor_events.sector_id` 的唯一真源改为
   「匹配到的项目的板块」——
     - 有 `project_id` 且项目有 `sector_id` → 取 `project.sector_id`；
     - 其余（无项目 / 项目无板块）→ **置 NULL**（界面标「未归类」）。
   原先靠 `track → 板块` 映射反推、但未匹配到项目的历史事件，会因此变为「未归类」。
   这是**刻意的口径收紧**：宁可少归类，也不让错误映射误导判断（ADR-010 理由 4）。

2. **去列**：`monitor_events.chain` / `monitor_events.track` / `projects.chain` /
   `projects.track` 全部删除（含相关索引）。

3. **幂等 / 可逆**：本迁移可重复执行；`downgrade()` 反向加回四个可空列与索引。

⚠️ 历史迁移 `20260913_0947_*` 里建这四列的部分**保持不变**（那是历史事实）；
本迁移负责把它们删掉。
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f6a7b8c9d0e1'
down_revision: str | None = 'e5f6a7b8c9d0'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _has_column(table: str, column: str) -> bool:
    """列是否仍存在（幂等保护：迁移被重复执行时不因"列不存在"而失败）。"""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    return column in {col["name"] for col in inspector.get_columns(table)}


def _index_names(table: str) -> set[str]:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    return {idx["name"] for idx in inspector.get_indexes(table)}


def upgrade() -> None:
    bind = op.get_bind()

    # --- 1. 存量事件板块回填（口径收紧，按项目继承；其余置 NULL）---
    #
    # 一条 SQL 完成：以 projects 表为唯一真源，LEFT JOIN 后无项目/项目无板块者
    # 自然落 NULL。不依赖已删除的 chain/track。
    bind.execute(
        sa.text(
            "UPDATE monitor_events "
            "SET sector_id = ("
            "    SELECT p.sector_id FROM projects p WHERE p.id = monitor_events.project_id"
            ")"
        )
    )

    # --- 2. 去列（SQLite 需 batch 模式重建表；索引随列一并处理）---
    if _has_column("monitor_events", "chain") or _has_column("monitor_events", "track"):
        with op.batch_alter_table("monitor_events") as batch_op:
            for index_name in ("ix_monitor_events_chain", "ix_monitor_events_track"):
                try:
                    batch_op.drop_index(index_name)
                except Exception:  # noqa: BLE001 —— 索引可能本就不存在（幂等）
                    pass
            if _has_column("monitor_events", "chain"):
                batch_op.drop_column("chain")
            if _has_column("monitor_events", "track"):
                batch_op.drop_column("track")

    if _has_column("projects", "chain") or _has_column("projects", "track"):
        with op.batch_alter_table("projects") as batch_op:
            for index_name in ("ix_projects_chain", "ix_projects_track"):
                try:
                    batch_op.drop_index(index_name)
                except Exception:  # noqa: BLE001
                    pass
            if _has_column("projects", "chain"):
                batch_op.drop_column("chain")
            if _has_column("projects", "track"):
                batch_op.drop_column("track")


def downgrade() -> None:
    # 反向加回四个可空列（原列在旧模型中为 NOT NULL，但回滚时无法恢复数据，
    # 加可空列即可让应用旧版本重新可写；历史数据由备份恢复）。
    if not _has_column("projects", "chain"):
        op.add_column(
            "projects",
            sa.Column("chain", sa.String(50), nullable=True, comment="片区链（已废弃）"),
        )
    if not _has_column("projects", "track"):
        op.add_column(
            "projects",
            sa.Column("track", sa.String(50), nullable=True, comment="赛道（已废弃）"),
        )
    if not _has_column("monitor_events", "chain"):
        op.add_column(
            "monitor_events",
            sa.Column("chain", sa.String(50), nullable=True, comment="片区链（已废弃）"),
        )
    if not _has_column("monitor_events", "track"):
        op.add_column(
            "monitor_events",
            sa.Column("track", sa.String(50), nullable=True, comment="赛道（已废弃）"),
        )

    project_indexes = _index_names("projects")
    event_indexes = _index_names("monitor_events")

    with op.batch_alter_table("projects") as batch_op:
        if "ix_projects_chain" not in project_indexes:
            batch_op.create_index("ix_projects_chain", ["chain"], unique=False)
        if "ix_projects_track" not in project_indexes:
            batch_op.create_index("ix_projects_track", ["track"], unique=False)

    with op.batch_alter_table("monitor_events") as batch_op:
        if "ix_monitor_events_chain" not in event_indexes:
            batch_op.create_index("ix_monitor_events_chain", ["chain"], unique=False)
        if "ix_monitor_events_track" not in event_indexes:
            batch_op.create_index("ix_monitor_events_track", ["track"], unique=False)
