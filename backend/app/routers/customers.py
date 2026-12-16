"""客户主数据接口（对应 PRD m2a §4）。

三个刻意的设计：
1. **重点客户标记走独立子资源** `/key-customer`，不混进 `PATCH /customers/{id}` ——
   它有「只增不减」与「来源含 crm 时不可取消」两条额外规则，混在通用编辑里必然被绕过；
2. **板块归属走子资源** `/sectors`，三种操作各自独立端点，语义不重叠；
3. **CSV 导入通道** `/import-template` 与 `/import`（合同台账、项目池之外的第三个
   批量入口；客户此前只有 CLI）。解析与写库在 `services/customer_csv.py`，与 CLI
   共用同一份列别名与字段权属。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Query, UploadFile
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.enums import PAGE_SIZE_DEFAULT, PAGE_SIZE_MAX_STANDARD
from app.schemas.common import MessageResponse, Page
from app.schemas.customer import (
    AssignSectorRequest,
    CustomerCreate,
    CustomerDetail,
    CustomerImportResult,
    CustomerListItem,
    CustomerUpdate,
    RemoveSectorRequest,
    SetKeyCustomerRequest,
    SetPrimarySectorRequest,
)
from app.security import Principal, require_user
from app.services import customer_csv as customer_csv_service
from app.services import customers as customer_service

router = APIRouter(prefix="/api/customers", tags=["customers"])


@router.get("", response_model=Page[CustomerListItem])
def list_customers(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=PAGE_SIZE_DEFAULT, ge=1, le=PAGE_SIZE_MAX_STANDARD),
    keyword: str | None = Query(default=None, description="按客户名或直销编码模糊匹配"),
    sector_ids: list[int] | None = Query(default=None, description="多选，命中任一即匹配（OR）"),
    manager_id: int | None = Query(default=None),
    is_key_customer: bool | None = Query(default=None),
    contact_status: str | None = Query(
        default=None, description="active / to_contact / long_absent，见公共定义 §3.9"
    ),
    unclassified: bool = Query(default=False, description="true 时只看未归类客户（存量底座）"),
    sort: str = Query(
        default="recent_visit",
        description=(
            "recent_visit=最近走访在前（默认）；"
            "visit_days=待走访优先，重点客户超 30 天者置顶（首页「查看全部」用）"
        ),
    ),
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> Page[CustomerListItem]:
    return customer_service.list_customers(
        db,
        page=page,
        page_size=page_size,
        keyword=keyword,
        sector_ids=sector_ids,
        manager_id=manager_id,
        is_key_customer=is_key_customer,
        contact_status=contact_status,
        unclassified=unclassified,
        sort=sort,
    )


@router.post("", response_model=CustomerDetail, status_code=201)
def create_customer(
    payload: CustomerCreate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> CustomerDetail:
    customer = customer_service.create_customer(db, payload, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return customer_service.get_customer_detail(db, customer.id)


# ============================================================
# CSV 导入 / 模板（客户侧的空白补齐）
# ============================================================


@router.get("/import-template", response_class=PlainTextResponse)
def download_import_template(
    _: Principal = Depends(require_user),
) -> PlainTextResponse:
    """客户导入模板（CSV，UTF-8 BOM，表头 + 1 行示例）。

    ⚠️ 必须声明在 `GET /{customer_id}` **之前**：否则 `"import-template"` 会被
    当成整数路径参数解析而返回 422。
    """
    return PlainTextResponse(
        customer_csv_service.get_import_template(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=customers-template.csv"},
    )


@router.post("/import", response_model=CustomerImportResult)
async def import_customers(
    file: UploadFile = File(description="CSV 文件（UTF-8，表头见模板）"),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> CustomerImportResult:
    """CSV 批量导入客户（**幂等 upsert by 直营码**，错误逐条返回不整批回滚）。

    - `板块` 支持多值（`|` / 顿号 / 逗号分隔），按**板块名**解析；未匹配 → 该行失败并列出。
    - `客户经理` 按**姓名**解析到组织表；未匹配 → 该行失败并列出。
    - `重点客户` 接受 是/否/true/false/1/0，且**只增不减**（写「否」不取消已有标记）。
    - 板块归属写 `customer_sectors`，列表第一个为该客户的主归属（不变式由服务层守护）。
    """
    raw = await file.read()
    result = customer_csv_service.import_customers_csv(db, raw, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return CustomerImportResult(**result)


@router.get("/{customer_id}", response_model=CustomerDetail)
def get_customer(
    customer_id: int,
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> CustomerDetail:
    return customer_service.get_customer_detail(db, customer_id)


@router.patch("/{customer_id}", response_model=CustomerDetail)
def update_customer(
    customer_id: int,
    payload: CustomerUpdate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> CustomerDetail:
    customer_service.update_customer(db, customer_id, payload, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return customer_service.get_customer_detail(db, customer_id)


@router.delete("/{customer_id}", response_model=MessageResponse)
def delete_customer(
    customer_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> MessageResponse:
    """删除客户。有走访或跟进事项时会被拦下（409），需先处理关联数据。"""
    customer_service.delete_customer(db, customer_id, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return MessageResponse(detail="客户已删除")


# ============================================================
# 重点客户标记（双源字段）
# ============================================================


@router.put("/{customer_id}/key-customer", response_model=CustomerDetail)
def set_key_customer(
    customer_id: int,
    payload: SetKeyCustomerRequest,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> CustomerDetail:
    """设置/取消重点客户标记。

    用 PUT 而非 PATCH：这是一个**幂等的整体状态设置**，不是字段的部分修改。
    取消时若来源含 crm 会返回 409 —— 上游认定的重点客户不因本地操作而降级。
    """
    customer_service.set_key_customer(db, customer_id, payload.is_key_customer, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return customer_service.get_customer_detail(db, customer_id)


# ============================================================
# 板块归属（不变式守护点）
# ============================================================


@router.post("/{customer_id}/sectors", response_model=CustomerDetail)
def assign_sector(
    customer_id: int,
    payload: AssignSectorRequest,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> CustomerDetail:
    """加关联。**只加关联，不隐含改主归属**；首个归属自动成为主归属。"""
    customer_service.assign_sector(db, customer_id, payload.sector_id, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return customer_service.get_customer_detail(db, customer_id)


@router.put("/{customer_id}/sectors/primary", response_model=CustomerDetail)
def set_primary_sector(
    customer_id: int,
    payload: SetPrimarySectorRequest,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> CustomerDetail:
    """设为主归属。同一事务内先摘旧后设新（部分唯一索引要求）。"""
    customer_service.set_primary_sector(db, customer_id, payload.sector_id, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return customer_service.get_customer_detail(db, customer_id)


@router.post("/{customer_id}/sectors/remove", response_model=CustomerDetail)
def remove_sector(
    customer_id: int,
    payload: RemoveSectorRequest,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> CustomerDetail:
    """移出板块。

    用 POST + body 而非 `DELETE /sectors/{sector_id}`：因为移除主归属时**必须**带上
    `new_primary_sector_id`，DELETE 带 body 在代理/网关链路上支持度差，容易踩坑。
    """
    customer_service.remove_sector(
        db,
        customer_id,
        payload.sector_id,
        new_primary_sector_id=payload.new_primary_sector_id,
        actor=principal.name,
    )
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return customer_service.get_customer_detail(db, customer_id)
