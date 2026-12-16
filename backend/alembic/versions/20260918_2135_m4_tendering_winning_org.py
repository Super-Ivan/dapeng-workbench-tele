"""m4 事件新增招标/中标单位字段（V2.2，契约 1.5）

Revision ID: d4e5f6a7b8c9
Revises: a1b2c3d4e5f6
Create Date: 2026-09-18 21:35:00.000000

背景（m4 §2.1 / §3.2，V2.2）：
- 详情抽屉与卡片需要展示「谁招的标、谁中的标」—— 此前只有 department
  （匹配到的新区部门）近似承载采购方，中标单位完全没有地方放。
- 契约新增两个**可选**字段（向后兼容，1.4 → 1.5）：
  * tendering_org  招标/采购单位 —— 详情重点区展示，未提供时界面回落 department（历史数据兼容）；
  * winning_org    中标/成交/签约单位 —— 仅 result / signing 类型在界面展示（卡片 + 详情重点区）。
- 两列均为 nullable、纯展示字段：不参与内容指纹（hash 仍为 标题+日期）、
  不做筛选维度、不做归档/标记逻辑 —— 加列对历史数据零影响。
"""

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'd4e5f6a7b8c9'
down_revision: str | None = 'a1b2c3d4e5f6'
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        'monitor_events',
        sa.Column(
            'tendering_org',
            sa.String(length=200),
            nullable=True,
            comment='招标/采购单位（V2.2，契约1.5）；详情重点区展示，未提供时界面回落 department',
        ),
    )
    op.add_column(
        'monitor_events',
        sa.Column(
            'winning_org',
            sa.String(length=200),
            nullable=True,
            comment='中标/成交/签约单位（V2.2，契约1.5）；仅 result/signing 类型在界面展示',
        ),
    )


def downgrade() -> None:
    op.drop_column('monitor_events', 'winning_org')
    op.drop_column('monitor_events', 'tendering_org')
