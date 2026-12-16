"""m6 existing_contracts table

Revision ID: b9c4d5e6f7a8
Revises: a8b3c4d5e6f7
Create Date: 2026-09-17 16:30:00.000000

M6 存量合同台账与到期提醒（阶段一）：新表 `existing_contracts`。
字段依据 `docs/PRD/modules/m6-existing-renewal.md` §2.1 / ADR-009 / D93。
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b9c4d5e6f7a8'
down_revision: str | None = 'a8b3c4d5e6f7'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'existing_contracts',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            'customer_id',
            sa.Integer(),
            sa.ForeignKey('customers.id', ondelete='SET NULL'),
            nullable=True,
            comment='客户主数据关联；导入时按客户名匹配，未匹配置空并在界面提示补录（同 unmapped_tracks 先例，不猜测）',
        ),
        sa.Column('customer_name', sa.String(100), nullable=False, comment='导入原始客户名；匹配成功后界面显示以 customers 表为准，此列供追溯与再次匹配'),
        sa.Column('contract_name', sa.String(200), nullable=False, comment='合同/项目名称'),
        sa.Column('project_id', sa.String(50), sa.ForeignKey('projects.id', ondelete='SET NULL'), nullable=True, comment='关联项目池（可选）；关联后自产 renewal 事件携带 chain/track'),
        sa.Column('amount', sa.String(50), nullable=True, comment='合同金额（阶段一只展示，不参与计算）'),
        sa.Column('signed_date', sa.Date(), nullable=True, comment='签约日'),
        sa.Column('expiry_date', sa.Date(), nullable=False, comment='到期日 —— 一切提醒的计算基准'),
        sa.Column('owner', sa.String(50), nullable=True, comment='负责人（客户经理）'),
        sa.Column('status', sa.String(20), nullable=False, server_default='active', comment='active（在册）/ lost（推定丢单）/ archived（停用）；无 renewed —— 续约=改到期日'),
        sa.Column('notes', sa.Text(), nullable=True, comment='备注'),
        sa.Column('created_at', sa.DateTime(), nullable=False, server_default=sa.func.now(), comment='创建时间'),
        sa.Column('updated_at', sa.DateTime(), nullable=False, server_default=sa.func.now(), comment='更新时间'),
        sa.UniqueConstraint('customer_name', 'contract_name', name='uq_existing_contracts_business_key'),
    )
    op.create_index('ix_existing_contracts_customer_id', 'existing_contracts', ['customer_id'])
    op.create_index('ix_existing_contracts_expiry_date', 'existing_contracts', ['expiry_date'])
    op.create_index('ix_existing_contracts_project_id', 'existing_contracts', ['project_id'])
    op.create_index('ix_existing_contracts_status', 'existing_contracts', ['status'])


def downgrade() -> None:
    op.drop_index('ix_existing_contracts_status', table_name='existing_contracts')
    op.drop_index('ix_existing_contracts_project_id', table_name='existing_contracts')
    op.drop_index('ix_existing_contracts_expiry_date', table_name='existing_contracts')
    op.drop_index('ix_existing_contracts_customer_id', table_name='existing_contracts')
    op.drop_table('existing_contracts')
