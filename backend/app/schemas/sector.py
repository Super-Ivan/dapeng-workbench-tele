"""板块与组织的响应/请求模型。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


# ============================================================
# 小组 / 客户经理（下拉选项用）
# ============================================================


class ManagerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    group_id: int | None = None
    group_name: str | None = None
    is_active: bool = True
    customer_count: int = 0


class GroupOut(BaseModel):
    """小组（下拉选项 / 组织维护）。

    `is_active` 是 V0.3 开放界面维护后补的：停用/启用接口要能把**变更后的状态**
    返回给前端，只回 id/name 的话前端只能盲猜或再拉一次列表。字段带默认值，
    对既有只读下拉调用方是纯增量。
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    is_active: bool = True


# ============================================================
# 板块
# ============================================================


class SectorCreate(BaseModel):
    name: str = Field(min_length=1, max_length=50)
    description: str | None = Field(default=None, max_length=200)
    color: str | None = Field(default=None, max_length=20)
    sort_order: int | None = None


class SectorUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=50)
    description: str | None = Field(default=None, max_length=200)
    color: str | None = Field(default=None, max_length=20)
    sort_order: int | None = None
    is_active: bool | None = None


class SectorOut(BaseModel):
    """板块（含统计）。

    统计口径说明：`customer_count` 只统计**该板块下可见的客户**，
    与板块列表页展示一致。软删除的板块不参与任何统计。
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    description: str | None = None
    color: str | None = None
    sort_order: int = 0
    is_active: bool = True
    customer_count: int = 0
    key_customer_count: int = 0


class SectorDeleteImpact(BaseModel):
    """软删除板块前的影响面预览（m2a §4.3 的二次确认弹窗数据）。"""

    sector_id: int
    sector_name: str
    customer_count: int = Field(description="该板块下的客户关联数")
    primary_customer_count: int = Field(description="以该板块为主归属的客户数，即主归属会被重算的那些")


class SectorReorderItem(BaseModel):
    id: int
    sort_order: int


class SectorReorderRequest(BaseModel):
    items: list[SectorReorderItem] = Field(min_length=1)
