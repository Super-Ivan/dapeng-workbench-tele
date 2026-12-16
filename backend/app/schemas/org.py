"""组织维度（小组 / 客户经理）的**写入**请求模型。

只放请求体：响应模型仍是 `schemas/sector.py` 的 `GroupOut` / `ManagerOut`
（它们同时服务于下拉选项，跨模块复用，不搬到这里）。

## 为什么更新模型全部字段可空

`PUT` 采用**局部更新**语义：只改请求体里显式出现的字段。Pydantic v2 的
`model_fields_set` / `model_dump(exclude_unset=True)` 能把「没传」与「显式传 null」
区分开 —— 对 `group_id` 尤其关键：

- 没传 → 保持原组不变；
- 显式传 `null` → 把该经理移到「未分组」。

若把二者都当成 None，就没法表达「解除分组」，界面上的「移出小组」将无法实现。
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class GroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=50, description="小组名（唯一，含已停用的）")
    sort_order: int | None = Field(default=None, description="留空则排在末尾")


class GroupUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=50)
    sort_order: int | None = None


class ManagerCreate(BaseModel):
    name: str = Field(min_length=1, max_length=50, description="客户经理姓名（可重名）")
    group_id: int | None = Field(
        default=None, description="所属小组；留空表示未分组；给了就必须是已存在的小组"
    )
    sort_order: int | None = Field(default=None, description="留空则排在末尾")


class ManagerUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=50)
    group_id: int | None = Field(
        default=None,
        description="不传=不改组；传 null=移出小组；传 id=改到该组（必须存在）",
    )
    sort_order: int | None = None
