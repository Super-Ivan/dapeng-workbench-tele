"""m4 drop legacy is_high_value column

Revision ID: c0d5e6f7a8b9
Revises: b9c4d5e6f7a8
Create Date: 2026-09-18 00:55:00.000000

V2.0 从代码层移除了 `is_high_value`（自动高价值判定不准，shared-definitions V2.0），
但当时保留了 DB 列 —— 该列是 **NOT NULL**，而 ORM 已不再写入它，
导致 V2.0 之后**所有新事件插入在 SAVEPOINT flush 时必撞约束**，
且被 `except IntegrityError` 误计为「内容指纹冲突 · 跳过重复」——
写入静默失败，统计口径失真（e2e 守了这道门禁，全量回归揪出）。

修复：彻底删除该列（SQLite 3.35+ 原生 DROP COLUMN；列上有索引，须先删索引）。
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'c0d5e6f7a8b9'
down_revision: str | None = 'b9c4d5e6f7a8'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 先删索引：SQLite 的 DROP COLUMN 不允许列仍被索引引用
    op.execute("DROP INDEX IF EXISTS ix_monitor_events_is_high_value")
    # 再删列（历史数据随列丢弃 —— 该字段已被产品决策废弃，无分析价值）
    op.execute("ALTER TABLE monitor_events DROP COLUMN is_high_value")


def downgrade() -> None:
    # 恢复列与索引。历史值不可恢复（已随 upgrade 丢弃），恢复为全部 false。
    import sqlalchemy as sa

    with op.batch_alter_table('monitor_events', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                'is_high_value',
                sa.Boolean(),
                nullable=False,
                server_default=sa.text('0'),
                comment='（已废弃，V2.0 移除；本列由 downgrade 重建）',
            )
        )
    op.execute("UPDATE monitor_events SET is_high_value = 0")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_monitor_events_is_high_value ON monitor_events (is_high_value)"
    )
