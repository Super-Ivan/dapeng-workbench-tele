"""商机阶段由 9 个精简为 6 个：存量 stage 值合并迁移

Revision ID: e2f3a4b5c6d7
Revises: d1e2f3a4b5c6
Create Date: 2026-09-22 10:00:00.000000

背景（V2.3 阶段精简）：

    阶段由 9 个精简为 6 个，合并关系（旧 → 新）::

        proposal（方案报价） → requirement（需求和报价）   [并入 requirement]
        contract（合同评审） → sign（签约录单）            [并入 sign]
        done（已交付）       → implement（交付实施）        [并入 implement]

    ``lead`` / ``contact`` / ``lost`` 值不变。三条映射的源值互不重叠，也不构成
    链式改名（源值都不是另一条的**目标值**），故无需临时列 / 两阶段写，
    可安全地逐条 UPDATE。

变更内容：

    回填两张表里出现旧阶段值的三个位置：
      - ``opportunities.stage``
      - ``opportunity_stage_logs.from_stage``（可为 NULL，等值匹配天然跳过）
      - ``opportunity_stage_logs.to_stage``

幂等 / 可逆：

    - 重复执行 ``upgrade()`` 无害：旧值第一次已被改写，第二次匹配不到。
    - ``downgrade()`` **无法精确还原**被合并的两个来源 —— 库中只留下合并后的值，
      无从判断某一行原本属于哪一半。采用合理近似：把每个合并后的值映射回
      「合并时被并入的一方」（``requirement``→``proposal``、``sign``→``contract``、
      ``implement``→``done``）。这意味着回滚后**原本就是** requirement/sign/implement
      的行也会一并变成 proposal/contract/done，属于已知的近似损失，回滚前须知悉。
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "e2f3a4b5c6d7"
down_revision: str | None = "d1e2f3a4b5c6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


#: 升级映射：旧值 → 新值（与 `enums.OpportunityStage` 的 6 阶段契约一致）
STAGE_MERGE_MAP: dict[str, str] = {
    "proposal": "requirement",
    "contract": "sign",
    "done": "implement",
}

#: 降级近似映射：合并后的值 → 被并入的一方（无法精确还原，见模块 docstring）
STAGE_SPLIT_MAP: dict[str, str] = {
    "requirement": "proposal",
    "sign": "contract",
    "implement": "done",
}

#: 含阶段值的表与列（阶段留痕的两端都要改）
_STAGE_TABLES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("opportunities", ("stage",)),
    ("opportunity_stage_logs", ("from_stage", "to_stage")),
)


def apply_stage_mapping(bind, mapping: dict[str, str]) -> None:
    """把 ``mapping`` 逐条 UPDATE 到所有阶段列。

    抽成独立函数（而非写死在 ``upgrade`` 里）是为了让迁移映射可被测试直接驱动，
    见 ``tests/test_m3_opportunity.py::test_stage_merge_migration_maps_old_values``。
    """
    for table, columns in _STAGE_TABLES:
        for column in columns:
            for old, new in mapping.items():
                bind.execute(
                    sa.text(f"UPDATE {table} SET {column} = :new WHERE {column} = :old"),
                    {"new": new, "old": old},
                )


def upgrade() -> None:
    apply_stage_mapping(op.get_bind(), STAGE_MERGE_MAP)


def downgrade() -> None:
    apply_stage_mapping(op.get_bind(), STAGE_SPLIT_MAP)
