"""客户主数据的请求/响应模型。

四档字段权属（m2a §2.3）在**请求模型层面**就已分野，而不是靠服务层记规矩：

- `CustomerCreate` / `CustomerUpdate` 只暴露**上游 + 本地**字段；
- `is_key_customer`（双源）走**独立接口** `/key-customer`，因为它有「只增不减」与
  「来源含 crm 时不可取消」两条额外规则，混在通用编辑里必然被绕过；
- `key_customer_source`、`last_visit_date`（派生）**不出现在任何写入模型里**，
  物理上无法被客户端改写。
"""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import Page


class SectorTagOut(BaseModel):
    """客户所属板块标签。"""

    sector_id: int
    name: str
    color: str | None = None
    is_primary: bool = False
    is_active: bool = True


class CustomerListItem(BaseModel):
    """列表行。派生字段一并算好返回，避免前端各页各算一遍。"""

    id: int
    direct_sales_code: str
    name: str
    district: str | None = None
    service_center: str | None = None
    direct_sales_person: str | None = None
    manager_id: int | None = None
    manager_name: str | None = None
    is_key_customer: bool = False
    key_customer_source: str | None = None
    sectors: list[SectorTagOut] = Field(default_factory=list)
    primary_sector_name: str | None = None
    last_visit_date: date | None = None
    days_since_visit: int | None = None
    contact_status: str | None = None
    visit_overdue: bool = Field(default=False, description="重点客户超 30 天未走访；仅此时为真")
    visit_count: int = 0
    open_follow_up_count: int = 0
    opportunity_count: int = Field(
        default=0,
        description="在途商机数（M3 填充客户详情页「商机」区标题）。含已结束的条数按需另查列表接口",
    )


class CustomerDetail(CustomerListItem):
    """详情页。多出联系人/电话/地址/备注与建档时间。"""

    contact_person: str | None = None
    contact_phone: str | None = None
    address: str | None = None
    local_note: str | None = None
    data_source: str = "crm_import"
    created_at: datetime | None = None
    updated_at: datetime | None = None
    can_cancel_key: bool = Field(
        default=True, description="重点标记可否在界面取消；来源含 crm 时为 false"
    )


class CustomerCreate(BaseModel):
    direct_sales_code: str = Field(min_length=1, max_length=50, description="必填且唯一")
    name: str = Field(min_length=1, max_length=100)
    district: str | None = Field(default=None, max_length=50)
    service_center: str | None = Field(default=None, max_length=50)
    direct_sales_person: str | None = Field(default=None, max_length=50)
    manager_id: int | None = None
    contact_person: str | None = Field(default=None, max_length=50)
    contact_phone: str | None = Field(default=None, max_length=50)
    address: str | None = Field(default=None, max_length=200)
    local_note: str | None = Field(default=None, max_length=500)


class CustomerUpdate(BaseModel):
    """编辑客户。

    全部字段可选（PATCH 语义）；未提供的字段不动。
    注意 `direct_sales_code` 可改 —— 上游偶尔会重编码，但改后仍需唯一。
    """

    direct_sales_code: str | None = Field(default=None, min_length=1, max_length=50)
    name: str | None = Field(default=None, min_length=1, max_length=100)
    district: str | None = Field(default=None, max_length=50)
    service_center: str | None = Field(default=None, max_length=50)
    direct_sales_person: str | None = Field(default=None, max_length=50)
    manager_id: int | None = None
    contact_person: str | None = Field(default=None, max_length=50)
    contact_phone: str | None = Field(default=None, max_length=50)
    address: str | None = Field(default=None, max_length=200)
    local_note: str | None = Field(default=None, max_length=500)


# ---------- 板块归属操作 ----------


class AssignSectorRequest(BaseModel):
    """加关联。拖拽与「加板块」都走这里 —— 只加关联，不改主归属（m2a §4.1）。"""

    sector_id: int


class SetPrimarySectorRequest(BaseModel):
    sector_id: int


class RemoveSectorRequest(BaseModel):
    sector_id: int
    new_primary_sector_id: int | None = Field(
        default=None,
        description="被移除的是主归属且仍有其它板块时**必填**，否则不允许移除（m2a §4.1）",
    )


class SetKeyCustomerRequest(BaseModel):
    is_key_customer: bool


# ---------- CSV 导入（HTTP 通道） ----------


class CustomerImportError(BaseModel):
    """一行数据被拒的原因。`row` 是**物理行号**（表头=1），便于对着 Excel 定位。"""

    row: int
    reason: str
    code: str | None = Field(default=None, description="该行的直营码（能解析出来时给出）")


class CustomerImportResult(BaseModel):
    """客户 CSV 导入结果。

    **逐行结果，不整批回滚**：出错的行只报该行，其余行照常入库。
    `skipped` = 整行空白或与库中现状完全一致（幂等重复导入的预期结果）；
    `failed` = 校验失败、未写库的行数。
    """

    created: int = 0
    updated: int = 0
    skipped: int = 0
    failed: int = 0
    errors: list[CustomerImportError] = Field(default_factory=list)
    unmatched_sectors: list[str] = Field(
        default_factory=list, description="文件中无法匹配到板块的板块名（去重）"
    )
    unmatched_managers: list[str] = Field(
        default_factory=list, description="文件中无法匹配到组织表成员的客户经理姓名（去重）"
    )


class CustomerPage(Page[CustomerListItem]):
    pass
