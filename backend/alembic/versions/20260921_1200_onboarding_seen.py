"""`app_settings` 新增「新手引导已看过」标记列 `onboarding_seen_at`

Revision ID: d1e2f3a4b5c6
Revises: c9d0e1f2a3b4
Create Date: 2026-09-21 12:00:00.000000

背景：
- 新手引导是否展示需要**部署级持久标记**，否则每次刷新/重开都会再弹一次。
- 复用既有的单行表 `app_settings`（`id=1`），不新开表：它本就是"工作台级设置"
  的归处，多一个字段比多一张单行表更省事。

变更内容：`app_settings` 加一列 `onboarding_seen_at`（可空）：
  NULL = 从没看过（引导应自动展示）；非空 = 看过的时刻。

幂等 / 可逆：SQLite 加列走 `batch_alter_table`（重建表）；
`upgrade()` 检测列是否已存在后再加，`downgrade()` 反向删除。
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "d1e2f3a4b5c6"
down_revision: str | None = "c9d0e1f2a3b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMN = "onboarding_seen_at"
_TABLE = "app_settings"


def _has_column(table: str, column: str) -> bool:
    """列是否已存在（幂等保护：迁移被重复执行时不因"列已存在"而失败）。"""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if table not in inspector.get_table_names():
        return False
    return column in {col["name"] for col in inspector.get_columns(table)}


def upgrade() -> None:
    if _has_column(_TABLE, _COLUMN):
        return

    # SQLite 不支持裸 ADD COLUMN 之外的列约束变更，统一走 batch 重建表。
    with op.batch_alter_table(_TABLE) as batch:
        batch.add_column(
            sa.Column(
                _COLUMN,
                sa.DateTime(timezone=True),
                nullable=True,
                comment="新手引导「已看过」的时间；NULL = 从未看过（引导应自动展示）",
            )
        )


def downgrade() -> None:
    if not _has_column(_TABLE, _COLUMN):
        return

    with op.batch_alter_table(_TABLE) as batch:
        batch.drop_column(_COLUMN)
