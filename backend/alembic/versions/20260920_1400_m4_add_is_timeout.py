"""m4 采集批次新增显式超时标记 `is_timeout`

Revision ID: a7b8c9d0e1f2
Revises: f6a7b8c9d0e1
Create Date: 2026-09-20 14:00:00.000000

背景（m4 §3.2 采集状态页）：

- 批次级超时（`sweep_timed_out_runs`：超过 30 分钟未结束 → 标记 `failed`）
  的 `duration_seconds` 是清理时刻才落 `finished_at` 算出的挂起时长，并非真实耗时，
  界面须把耗时列改显「超时」。
- 此前前端靠 `error_msg.includes("采集超时")` 判定，属**文案耦合**：后端改一次
  措辞前端就静默失效。本迁移把判定固化为一个显式布尔列。
- 与采集器上报的**来源请求超时**严格区分：后者也写 `error_msg`，但耗时真实，
  `is_timeout` 必须为 false。

变更内容：

1. `monitor_ingest_runs` 新增 `is_timeout`（NOT NULL，默认 0）。
2. **存量回填**：历史上已被超时巡检标记失败的批次（`status='failed'` 且
   `error_msg` 含「采集超时」）补 `is_timeout=1` —— 否则老数据会漏判。

幂等 / 可逆：`upgrade()` 检测列是否存在后再加；`downgrade()` 删列。
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "a7b8c9d0e1f2"
down_revision: str | None = "f6a7b8c9d0e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _has_column(table: str, column: str) -> bool:
    """列是否已存在（幂等保护：迁移被重复执行时不因"列已存在"而失败）。"""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    return column in {col["name"] for col in inspector.get_columns(table)}


def upgrade() -> None:
    if not _has_column("monitor_ingest_runs", "is_timeout"):
        op.add_column(
            "monitor_ingest_runs",
            sa.Column(
                "is_timeout",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("0"),
                comment="是否为批次级超时被自动标记失败；前端据此把耗时改显「超时」",
            ),
        )

    # 存量回填：仅限"确由超时巡检标记"的失败批次（status=failed 且 error_msg 含特有措辞）。
    op.get_bind().execute(
        sa.text(
            "UPDATE monitor_ingest_runs SET is_timeout = 1 "
            "WHERE status = 'failed' AND error_msg LIKE '%采集超时%'"
        )
    )


def downgrade() -> None:
    if _has_column("monitor_ingest_runs", "is_timeout"):
        with op.batch_alter_table("monitor_ingest_runs") as batch_op:
            batch_op.drop_column("is_timeout")
