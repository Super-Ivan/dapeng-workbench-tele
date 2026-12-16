"""筛选条件的公共机制：把「按名字索引的条件字典」翻译成 SQLAlchemy 条件列表。

看板 / 列表 / 统计条 / facets 共用同一份筛选实现 —— 各写一遍就是
「统计数字与列表对不上」的标准开端（首页说 17 条、点进去看到 12 条，
用户就再也不信统计了）。

本模块集中**与具体实体无关**的查询组装原语，供 `opportunity` / `monitor` /
`existing_contracts` 三处共用。实体专属的条件构造仍留在各自 service 里。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.enums import PAGE_SIZE_DEFAULT


def pick(conditions: dict[str, Any], *, exclude: str | None = None) -> list:
    """从条件字典里取条件列表，可排除某一维度自身。

    **条件用字典按名字收集，而不是列表**，正是为了让 faceting 能准确地"去掉自己"。
    若用列表，就得按对象值反查并删除本维度的条件 —— SQLAlchemy 的条件对象之间
    没有稳定的相等语义，很容易误删别的维度，且删错了不会报错、只会让数字悄悄不对。
    """
    return [
        condition
        for name, condition in conditions.items()
        if name != exclude and condition is not None
    ]


def paginate(
    db: Session,
    stmt,
    *,
    order_by: Sequence,
    page: int = 1,
    page_size: int = PAGE_SIZE_DEFAULT,
) -> tuple[list, int]:
    """分页取行：计数与列表**共用同一 WHERE**，返回 `(本页行, 满足筛选的总数)`。

    - `total` 是**满足筛选条件的总数**（非本页条数），与 `schemas.common.Page.total` 同义；
    - `order_by` **由调用方传入**，本函数不发明排序。末位应是唯一 tiebreaker（如主键
      `id`），否则同值行在翻页时顺序不定，会出现重复或漏行；
    - `offset/limit` 由本函数按 `page` / `page_size` 计算。
    - **传入的 `stmt` 不应自带 `order_by`**：排序一律经 `order_by` 参数传入。SQLAlchemy 的
      `order_by` 是**追加**（不会覆盖），若 `stmt` 已带排序，实际排序会是「stmt 的 + 这里的」
      拼在一起，与调用方预期不符；计数走的 `order_by(None)` 也会把两者一起清掉。
    """
    total = int(
        db.execute(
            select(func.count()).select_from(stmt.order_by(None).subquery())
        ).scalar_one()
    )
    rows = (
        db.execute(
            stmt.order_by(*order_by).offset((page - 1) * page_size).limit(page_size)
        )
        .scalars()
        .all()
    )
    return list(rows), total
