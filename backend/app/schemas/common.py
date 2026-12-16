"""通用响应模型。"""

from __future__ import annotations

from typing import Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    """分页结果。

    统一形状（`items/total/page/page_size`）而非直接返回数组 —— 前端分页控件
    需要知道总数才能算页数，否则得再发一次 count 请求。
    """

    items: list[T]
    total: int = Field(description="满足筛选条件的总条数（非当前页条数）")
    page: int
    page_size: int

    @property
    def pages(self) -> int:
        if self.page_size <= 0:
            return 0
        return (self.total + self.page_size - 1) // self.page_size


class MessageResponse(BaseModel):
    detail: str


class IdResponse(BaseModel):
    id: int


# ============================================================
# 筛选维度条数（facets，M3 商机看板与 M4 片区动态共用）
# ============================================================
#
# 侧边筛选栏每一行都要显示「条数 + 占比填充」（m4 §3.3），因此必须由后端给出
# 每组选项的命中数。**计数口径是「排除本维度自身筛选后的命中数」**（标准 faceting）：
# 只按其他维度过滤，本维度不过滤。
#
# 为什么不是「按全部条件过滤」：那样一旦勾中某一项，其余项的条数会齐刷刷变成 0，
# 侧栏看起来像坏了 —— 而用户下一步恰恰是要再勾一项。


class FacetOption(BaseModel):
    """一个可选项。"""

    value: str | None = Field(
        default=None,
        description=(
            "选项值。**为 None 表示「缺失桶」** —— 未映射板块 / 未指定经理 / 未归属板块这类"
            "「该事件（商机）在这个维度上没有值」的集合。缺失桶必须显式列出，"
            "否则「各板块条数之和 < 总数」会让人以为数字算错了"
        ),
    )
    label: str
    count: int
    is_missing: bool = Field(default=False, description="true = 缺失桶（无值），固定排在最末")


class FacetDimension(BaseModel):
    """一个筛选维度（如「板块」「事件类型」「客户经理」）。"""

    key: str = Field(description="维度标识，供前端回传筛选参数（如 sector / event_type）")
    label: str
    options: list[FacetOption]
    max_count: int = Field(
        default=0, description="本维度最大条数。占比填充宽度 = count / max_count，前端不必再算"
    )
    multi_valued: bool = Field(
        default=False,
        description=(
            "该维度是否为多值（一个对象可同时属于多个值）。"
            "为 true 时**各选项条数之和可能大于总数**（如商机按客户板块统计，"
            "客户可归属多个板块）—— 这是多值维度的正常性质，不是算错"
        ),
    )
    note: str | None = Field(
        default=None, description="需要向用户解释的口径说明；前端可作 tooltip 展示"
    )


class FacetsOut(BaseModel):
    """筛选维度条数（一次返回全部维度，避免侧栏分组逐个请求）。"""

    total: int = Field(description="当前筛选条件下的命中总数（与列表 total 同口径）")
    dimensions: list[FacetDimension]

