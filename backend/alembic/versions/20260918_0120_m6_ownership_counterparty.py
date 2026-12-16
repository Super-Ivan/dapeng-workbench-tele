"""m6 add ownership and counterparty columns

Revision ID: a1b2c3d4e5f6
Revises: c0d5e6f7a8b9
Create Date: 2026-09-18 01:20:00.000000

M6 V1.1 竞对合同视角（D96~D98，m6-existing-renewal.md V1.1）：
- `ownership`：合同归属（ours=我方·防守续约 / competitor=竞对·进攻抢单）。
  存量数据与旧 CSV 模板默认 ours，兼容不破。
- `counterparty`：竞对方名称（仅 competitor 行有意义）。

提醒文案按归属四组分化（renewal_scan.build_title / build_summary）；
失守语义分化（我方推定失守 / 竞对推定已续约机会关闭）。
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'a1b2c3d4e5f6'
down_revision: str | None = 'c0d5e6f7a8b9'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table('existing_contracts', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                'ownership',
                sa.String(length=20),
                nullable=False,
                server_default='ours',
                comment='归属（D96）：ours=我方合同（防守·续约提醒）/ competitor=竞对合同（进攻·抢单提醒）',
            )
        )
        batch_op.add_column(
            sa.Column(
                'counterparty',
                sa.String(length=100),
                nullable=True,
                comment='竞对方名称（仅 competitor 行有意义；事件与界面展示）',
            )
        )


def downgrade() -> None:
    with op.batch_alter_table('existing_contracts', schema=None) as batch_op:
        batch_op.drop_column('counterparty')
        batch_op.drop_column('ownership')
