"""组织维度：小组与客户经理。

对应 PROJECT_SPEC §3.4.2 `groups` / `managers`。
积分模块（M5）的「小组榜」正是按 `managers.group_id` 汇总派生，因此本表是 M5 的上游依赖。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Boolean, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.mixins import TimestampMixin

if TYPE_CHECKING:
    from app.models.customer import Customer


class Group(Base, TimestampMixin):
    """小组（PK 赛的参赛单位之一）。

    注意：小组**不录入积分**，其积分榜由成员个人分汇总派生（见 m5-score §2.2）。
    """

    __tablename__ = "groups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, comment="小组名")
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    managers: Mapped[list["Manager"]] = relationship(
        back_populates="group", order_by="Manager.sort_order"
    )

    def __repr__(self) -> str:
        return f"<Group {self.name}>"


class Manager(Base, TimestampMixin):
    """客户经理。

    客户通过 `customers.manager_id` 归属到人；走访与跟进事项则通过
    `owner_manager_id` **写入时快照**归因（见 m2b §2.4），二者不可混用。
    """

    __tablename__ = "managers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(50), nullable=False, comment="姓名")
    group_id: Mapped[int | None] = mapped_column(
        ForeignKey("groups.id", ondelete="SET NULL"), nullable=True, index=True
    )
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    group: Mapped[Group | None] = relationship(back_populates="managers")
    customers: Mapped[list["Customer"]] = relationship(back_populates="manager")

    def __repr__(self) -> str:
        return f"<Manager {self.name}>"
