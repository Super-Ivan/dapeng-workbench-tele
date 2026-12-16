"""新增工作台级设置表 `app_settings`（对外地址可覆盖）

Revision ID: c9d0e1f2a3b4
Revises: a7b8c9d0e1f2
Create Date: 2026-09-21 10:00:00.000000

背景：
- 对外地址此前只有两条路径：`WORKBENCH_PUBLIC_URL`（env，显式）→ 请求上下文推断。
  实测问题是 env 里填了占位域名就恒错，且改它必须改环境并重启容器。
- 改为「默认自动推断 + 界面可覆盖」后，需要一个**库内单行表**存放覆盖值：
  库里无值 → 推断；库里有值 → 用库值（优先级见 `services/settings.py`）。

变更内容：新建 `app_settings`（单行，应用层约束 `id=1`）：
  `id` / `public_url` / `created_at` / `updated_at`。

幂等 / 可逆：`upgrade()` 检测表是否存在后再建；`downgrade()` 删表。
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "c9d0e1f2a3b4"
down_revision: str | None = "a7b8c9d0e1f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _has_table(table: str) -> bool:
    """表是否已存在（幂等保护：迁移被重复执行时不因"表已存在"而失败）。"""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    return table in inspector.get_table_names()


def upgrade() -> None:
    if _has_table("app_settings"):
        return

    op.create_table(
        "app_settings",
        sa.Column(
            "id",
            sa.Integer(),
            primary_key=True,
            autoincrement=False,
            nullable=False,
            comment="单行表固定为 1（应用层约束）",
        ),
        sa.Column(
            "public_url",
            sa.String(length=200),
            nullable=True,
            comment="工作台对外地址覆盖值（http(s):// 开头，无尾斜杠）；NULL = 不覆盖，自动推断",
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    if _has_table("app_settings"):
        op.drop_table("app_settings")
