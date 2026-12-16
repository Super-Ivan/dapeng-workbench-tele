"""m4 add collected_at to monitor_events

Revision ID: a8b3c4d5e6f7
Revises: 1dfb3df1cc7a
Create Date: 2026-09-16 10:00:00.000000

"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a8b3c4d5e6f7'
down_revision: str | None = '1dfb3df1cc7a'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # V1.8: 新增 collected_at 字段 —— 事件被采集入库的时刻。
    # 与 event_date（事件发生/发布日期）语义不同：补跑历史数据时两者可相差很远。
    # 旧数据 collected_at 为 NULL，前端显示时降级为 created_at。
    with op.batch_alter_table('monitor_events', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                'collected_at',
                sa.DateTime(),
                nullable=True,
                comment='采集入库时间（V1.8新增）；与event_date不同，这是事件进入工作台的时刻',
            )
        )
        batch_op.create_index('ix_monitor_events_collected_at', ['collected_at'], unique=False)

    # 回填旧数据：collected_at = created_at（TimestampMixin 的入库时间）
    op.execute(
        "UPDATE monitor_events SET collected_at = created_at WHERE collected_at IS NULL"
    )


def downgrade() -> None:
    with op.batch_alter_table('monitor_events', schema=None) as batch_op:
        batch_op.drop_index('ix_monitor_events_collected_at')
        batch_op.drop_column('collected_at')
