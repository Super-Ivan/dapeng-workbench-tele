"""走访记录、跟进事项、提醒记录。

字段对齐 `m2b-visit-followup.md` §2.1–2.3 与 PROJECT_SPEC §3.4.2。

三处关键设计（都源自真实踩过的坑，改动前请先读文档）：
1. **负责人写入时快照**（m2b §2.4）：`owner_manager_id` 在创建时取客户当时的 `manager_id`，
   之后不随客户经理换人而变 —— 否则 M5 积分回溯会把历史数据整批"搬到"新经理名下。
2. **提醒两层结构**（m2b §2.3.1）：`reminder_log` **逐事项 × 逐级别 × 逐日**写入以保证幂等与可追溯；
   "每人每天至多一条"是**推送层**（notifier）的聚合职责，不在此表体现。
3. **`last_visit_date` 唯一维护点**：只在走访写入事务内更新，其它任何路径不得改它。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Optional

from sqlalchemy import (
    JSON,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.mixins import TimestampMixin, now

if TYPE_CHECKING:
    from app.models.customer import Customer
    from app.models.org import Manager


class Visit(Base, TimestampMixin):
    """走访记录。"""

    __tablename__ = "visits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_id: Mapped[int] = mapped_column(
        ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    visit_date: Mapped[date] = mapped_column(
        Date, nullable=False, index=True, comment="走访日期，不可晚于当天（Pydantic 校验）"
    )
    our_participants: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, comment="我方参与人员，JSON 数组，至少 1 人"
    )
    their_participants: Mapped[list[str] | None] = mapped_column(
        JSON, nullable=True, comment="对方参与人员，JSON 数组"
    )
    summary: Mapped[str] = mapped_column(Text, nullable=False, comment="沟通内容摘要，20~2000 字")
    key_conclusions: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="关键结论，最长 1000 字"
    )
    owner_manager_id: Mapped[int | None] = mapped_column(
        ForeignKey("managers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="负责人（写入时快照，默认取客户当前客户经理，可改）",
    )
    beik_ref_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="BEIK 分析关联；M2 隐藏此字段，表结构预留"
    )
    created_by: Mapped[str | None] = mapped_column(String(50), nullable=True, comment="录入人")

    customer: Mapped["Customer"] = relationship(back_populates="visits")
    follow_ups: Mapped[list["FollowUp"]] = relationship(
        back_populates="visit", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<Visit {self.id} c={self.customer_id} {self.visit_date}>"


class FollowUp(Base, TimestampMixin):
    """跟进事项。

    可挂在走访下（`visit_id` 非空），也可独立创建（`visit_id` 为空）。
    """

    __tablename__ = "follow_ups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    visit_id: Mapped[int | None] = mapped_column(
        ForeignKey("visits.id", ondelete="CASCADE"), nullable=True, index=True
    )
    customer_id: Mapped[int] = mapped_column(
        ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    owner_manager_id: Mapped[int | None] = mapped_column(
        ForeignKey("managers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="负责人（写入时快照，见 m2b §2.4）",
    )
    content: Mapped[str] = mapped_column(Text, nullable=False, comment="事项内容，5~500 字")
    due_date: Mapped[date] = mapped_column(
        Date,
        nullable=False,
        index=True,
        comment="截止日期；仅用户主动修改时校验「不可早于今天」（m2b §2.2）",
    )
    priority: Mapped[str] = mapped_column(
        String(10), default="medium", nullable=False, comment="high/medium/low"
    )
    status: Mapped[str] = mapped_column(
        String(20),
        default="pending",
        nullable=False,
        index=True,
        comment="pending/in_progress/completed/closed，见公共定义 §3.1",
    )
    status_note: Mapped[str | None] = mapped_column(
        String(300), nullable=True, comment="状态备注，最长 300 字"
    )

    visit: Mapped[Optional["Visit"]] = relationship(back_populates="follow_ups")
    customer: Mapped["Customer"] = relationship(back_populates="follow_ups")
    reminder_logs: Mapped[list["ReminderLog"]] = relationship(
        back_populates="follow_up", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<FollowUp {self.id} {self.status} due={self.due_date}>"


class ReminderLog(Base):
    """提醒记录（两层结构的**记录层**）。

    唯一约束 `(follow_up_id, level, sent_date)` 是幂等基石：同一事项、同一级别、
    同一天只会有一条。超期项每日重复提醒，因此「1 条事项超期 200 天」会留下 200 条记录 ——
    这是**刻意保留的追溯历史**，刷屏由推送层聚合消除，不在这里做收敛。
    """

    __tablename__ = "reminder_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    follow_up_id: Mapped[int] = mapped_column(
        ForeignKey("follow_ups.id", ondelete="CASCADE"), nullable=False, index=True
    )
    level: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="due_soon/due_today/overdue，见公共定义 §3.2"
    )
    channel: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="推送渠道，M2 仅 station，见公共定义 §3.10"
    )
    sent_date: Mapped[date] = mapped_column(
        Date, nullable=False, index=True, comment="提醒归属日期（幂等维度之一）"
    )
    sent_at: Mapped[datetime] = mapped_column(
        DateTime, default=now, nullable=False, comment="实际写入时间"
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="sent/failed/skipped，见公共定义 §3.10"
    )

    follow_up: Mapped["FollowUp"] = relationship(back_populates="reminder_logs")

    __table_args__ = (
        UniqueConstraint(
            "follow_up_id", "level", "sent_date", name="ux_reminder_log_daily"
        ),
    )

    def __repr__(self) -> str:
        return f"<ReminderLog fu={self.follow_up_id} {self.level} {self.sent_date} {self.status}>"
