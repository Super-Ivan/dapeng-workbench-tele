"""首页驾驶舱的响应模型（m2b §3.2）。"""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, Field


class FollowUpCard(BaseModel):
    """首页三大提醒区（已超期 / 今日到期 / 即将到期）的卡片。"""

    follow_up_id: int
    customer_id: int
    customer_name: str
    content: str
    due_date: date
    days_offset: int = Field(description="与今天的差：负数=超期天数，0=今天到期，正数=还剩几天")
    priority: str
    status: str
    owner_manager_id: int | None = None
    owner_manager_name: str | None = None


class ToVisitItem(BaseModel):
    """待走访区条目。

    `visit_overdue` 为真才允许红色置顶与「已超 N 天」文案 —— 该标志仅重点客户可能为真。
    """

    customer_id: int
    name: str
    is_key_customer: bool = False
    last_visit_date: date | None = None
    days_since_visit: int | None = None
    contact_status: str | None = None
    visit_overdue: bool = False
    manager_name: str | None = None


class IngestStatus(BaseModel):
    """底部采集状态条。

    M4 未实现前该区块读数据文件；文件不存在时如实显示「尚无采集记录」，
    不用假数据装点门面。
    """

    status: str = Field(description="fresh / warning / stale / unknown")
    last_success_at: datetime | None = None
    message: str


class DashboardStats(BaseModel):
    due_today: int = 0
    overdue: int = 0
    due_this_week: int = 0
    overdue_key_customers: int = 0


class DashboardBadge(BaseModel):
    """侧边栏「今日待跟进」的数字角标（system-overview §3.1）。

    **为什么单独开一个接口，而不是让侧栏读 `/api/dashboard`**：
    `/dashboard` 一次返回整屏（超期/今日/即将到期的完整卡片 + 待走访清单 +
    采集状态），侧边栏在**每个页面**都会渲染，为显示一个数字拉整屏数据既慢又浪费。
    这里只返回几个计数，与 M3 的 `/opportunities/badge` 同形。

    为什么这个数字必须存在：「今日待跟进」从落地页降为组内一项后，
    若不带任何提示，「今天有 N 条超期」这件**必须处理的事**就会被埋掉。
    """

    count: int = Field(default=0, description="角标显示的数字 = 超期的跟进事项数")
    overdue_follow_ups: int = 0
    due_today: int = 0
    overdue_key_customers: int = Field(
        default=0, description="走访超期的重点客户数（不并入角标，仅在悬浮说明里展示）"
    )


class DashboardOut(BaseModel):
    today: date
    stats: DashboardStats
    overdue: list[FollowUpCard] = Field(default_factory=list)
    due_today: list[FollowUpCard] = Field(default_factory=list)
    due_soon: list[FollowUpCard] = Field(default_factory=list)
    to_visit: list[ToVisitItem] = Field(default_factory=list)
    to_visit_total: int = Field(default=0, description="截断前的总数，供「查看全部」展示")
    to_visit_truncated: bool = False
    ingest: IngestStatus
