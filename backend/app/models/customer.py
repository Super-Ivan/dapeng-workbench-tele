"""板块与客户主数据。

对应 PROJECT_SPEC §3.4.2 `sectors` / `customers` / `customer_sectors`，
字段与权属逐条对齐 `m2a-customer-sector.md` §2.1–2.3。

两条硬约束在此落地：
1. **板块归属不变式**（m2a §2.2）：同一客户下 `is_primary=true` 至多一条 —— 用 SQLite 部分唯一索引兜底；
2. **四档字段权属**（m2a §2.3）：上游/本地/双源/派生 —— 由 `data_source` 与导入服务共同保证，
   本文件只负责把「哪些列存在、哪些列可空」表达清楚。
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Optional

from sqlalchemy import (
    Boolean,
    Date,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.mixins import TimestampMixin

if TYPE_CHECKING:
    from app.models.opportunity import Opportunity
    from app.models.org import Manager
    from app.models.visit import FollowUp, Visit


class Sector(Base, TimestampMixin):
    """板块（业务赛道分组）。

    初始 7 个（A~G，见公共定义 §4），支持界面增删改；删除为**软删除**，
    客户关联保留但不展示，并触发主归属置空（逻辑在服务层，见 m2a §4.3）。
    """

    __tablename__ = "sectors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, comment="板块名称")
    description: Mapped[str | None] = mapped_column(String(200), nullable=True)
    color: Mapped[str | None] = mapped_column(String(20), nullable=True, comment="看板/树视图标识色")
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False, comment="软删除标记"
    )

    customer_links: Mapped[list["CustomerSector"]] = relationship(
        back_populates="sector", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<Sector {self.name}>"


class Customer(Base, TimestampMixin):
    """客户主数据。

    主数据上游为 CRM 导出（只读 + 本地补充字段），工作台是本地补充字段与
    走访/跟进/商机的权威源。字段权属见类内逐条 `comment`。
    """

    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # ---------- 上游字段：导入时覆盖 ----------
    direct_sales_code: Mapped[str] = mapped_column(
        String(50), unique=True, nullable=False, index=True, comment="上游·直销编码（CRM 唯一标识）"
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False, index=True, comment="上游·客户名称")
    district: Mapped[str | None] = mapped_column(String(50), nullable=True, comment="上游·区县局")
    service_center: Mapped[str | None] = mapped_column(
        String(50), nullable=True, comment="上游·营服中心"
    )
    direct_sales_person: Mapped[str | None] = mapped_column(
        String(50), nullable=True, comment="上游·直销人员（与客户经理并列，可能不同）"
    )
    manager_id: Mapped[int | None] = mapped_column(
        ForeignKey("managers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="上游·客户经理",
    )

    # ---------- 双源字段：只增不减 ----------
    is_key_customer: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, index=True, comment="双源·是否重点客户（只增不减）"
    )

    # ---------- 派生字段：系统计算，不接受导入 ----------
    key_customer_source: Mapped[str | None] = mapped_column(
        String(10),
        nullable=True,
        comment="派生·重点客户来源 crm/local/both；非重点客户为 NULL，决定界面可否取消",
    )

    # ---------- 本地字段：导入时保留 ----------
    contact_person: Mapped[str | None] = mapped_column(String(50), nullable=True, comment="本地·联系人")
    contact_phone: Mapped[str | None] = mapped_column(
        String(50), nullable=True, comment="本地·联系电话"
    )
    address: Mapped[str | None] = mapped_column(String(200), nullable=True, comment="本地·地址")
    local_note: Mapped[str | None] = mapped_column(String(500), nullable=True, comment="本地·备注")

    # ---------- 元信息 ----------
    data_source: Mapped[str] = mapped_column(
        String(20), default="crm_import", nullable=False, comment="主数据来源 crm_import/manual"
    )
    last_visit_date: Mapped[date | None] = mapped_column(
        Date,
        nullable=True,
        index=True,
        comment="派生·最近走访日期；唯一维护点 = 走访写入事务内同步更新（m2b §4.1）",
    )

    # ---------- 关系 ----------
    manager: Mapped[Optional["Manager"]] = relationship(back_populates="customers")
    sector_links: Mapped[list["CustomerSector"]] = relationship(
        back_populates="customer", cascade="all, delete-orphan"
    )
    visits: Mapped[list["Visit"]] = relationship(
        back_populates="customer", cascade="all, delete-orphan"
    )
    follow_ups: Mapped[list["FollowUp"]] = relationship(
        back_populates="customer", cascade="all, delete-orphan"
    )
    opportunities: Mapped[list["Opportunity"]] = relationship(
        back_populates="customer", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<Customer {self.direct_sales_code} {self.name}>"


class CustomerSector(Base):
    """客户-板块关联（多对多），承载主归属标记。

    不变式（m2a §2.2）：若某客户存在 ≥1 条关联，则其中恰有一条 `is_primary=true`。
    **SQLite 陷阱**：普通 `UNIQUE(customer_id, is_primary)` 无法表达「仅对 true 生效」，
    且部分索引不受 `is_primary=false` 干扰 —— 故用**部分唯一索引**（`WHERE is_primary = 1`）。
    """

    __tablename__ = "customer_sectors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_id: Mapped[int] = mapped_column(
        ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sector_id: Mapped[int] = mapped_column(
        ForeignKey("sectors.id", ondelete="CASCADE"), nullable=False, index=True
    )
    is_primary: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, comment="主归属；同一客户下至多一条为真"
    )

    customer: Mapped["Customer"] = relationship(back_populates="sector_links")
    sector: Mapped["Sector"] = relationship(back_populates="customer_links")

    __table_args__ = (
        UniqueConstraint("customer_id", "sector_id", name="ux_customer_sectors_pair"),
        Index(
            "ux_customer_sectors_primary",
            "customer_id",
            unique=True,
            sqlite_where=text("is_primary = 1"),
        ),
    )

    def __repr__(self) -> str:
        return f"<CustomerSector c={self.customer_id} s={self.sector_id} primary={self.is_primary}>"
