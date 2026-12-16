"""筛选维度条数（facets）的共用实现。

侧边筛选栏的每一行都要显示「条数 + 占比填充」（m4 §3.3），M3 商机看板与 M4 片区动态
共用同一套组件，因此这里也共用同一套组装逻辑 —— 两处各写一遍必然出现
「一个看板的占比填充是相对最大值、另一个是相对总数」这类看不见的分歧。

## 计数口径（一处容易做错的地方）

**每个维度的条数是在「应用了其他维度筛选、但不应用本维度筛选」的条件下统计的**
（标准 faceting 语义）。

反例：若按全部条件（含本维度）统计，用户勾中「文旅升级」后，侧栏里其余板块的条数
会齐刷刷变成 0 —— 侧栏看起来像坏了，而用户下一步恰恰是要再勾一个板块。

## 缺失桶（missing bucket）

「未映射板块的事件」「未指定经理的商机」这类**在该维度上没有值**的集合必须显式列出，
否则「各选项条数之和 < 总数」会被当成算错。缺失桶固定排在最后，并用 `is_missing` 标记。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.schemas.common import FacetDimension, FacetOption


def count_by(db: Session, *, column, conditions: list) -> dict[Any, int]:
    """按单列分组计数。

    `column` 为 None 的行会落到 `None` 这个键上 —— 调用方据此决定要不要出缺失桶。
    """
    rows = db.execute(
        select(column, func.count()).where(*conditions).group_by(column)
    ).all()
    return {value: int(count) for value, count in rows}


def build_dimension(
    *,
    key: str,
    label: str,
    counts: dict[Any, int],
    labels: dict[Any, str],
    missing_label: str | None = None,
    multi_valued: bool = False,
    note: str | None = None,
) -> FacetDimension:
    """把计数结果组装成维度。

    - 已知选项**全部保留**（含 0 条）：它们是真实存在的分类，用户需要看到"有这个板块"。
      排序按条数降序，同数按名称，保证每次刷新顺序稳定（顺序抖动会让侧栏"自己动起来"）。
    - 缺失桶仅在**确实有条数**时出现 —— 0 条的「未映射板块」是纯噪声。
    - `max_count` 由后端给出：占比填充的宽度基准必须两边一致，前端自己取 max
      会在"某维度当前全为 0"时出现除零。
    """
    known: list[FacetOption] = [
        FacetOption(value=_stringify(value), label=name, count=counts.get(value, 0))
        for value, name in labels.items()
    ]
    known.sort(key=lambda option: (-option.count, option.label))

    options = list(known)
    missing_count = counts.get(None, 0)
    if missing_count and missing_label:
        options.append(
            FacetOption(
                value=None,
                label=missing_label,
                count=missing_count,
                is_missing=True,
            )
        )

    return FacetDimension(
        key=key,
        label=label,
        options=options,
        max_count=max((option.count for option in options), default=0),
        multi_valued=multi_valued,
        note=note,
    )


def _stringify(value: Any) -> str:
    """选项值统一成字符串。

    `value` 为 None 时不走到这里（那条归缺失桶）。`sector_id` 是整数，
    但前端回传 Query 参数时一定是字符串，这里提前统一，避免两边类型不一致。
    """
    return str(value)
