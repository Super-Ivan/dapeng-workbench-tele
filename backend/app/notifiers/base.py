"""推送适配层 —— 抽象接口（m2b §4.4）。

设计约束（PRD 明列的 4 条）：
1. **渠道可独立启停** —— 每个渠道自带 `enabled` 开关；
2. **单渠道失败不影响其它渠道与批次推进** —— 调用方逐个 try，异常不外溢；
3. **限流与网络错误分别处理** —— `skipped` 表示限流（不重试），`failed` 表示网络/其它（可重试）；
4. **站内通道强制启用** —— 它是兜底，任何情况下不可禁用，保证首页永远可用。

M2 只实现站内通道；企业微信 / 邮件 / 浏览器推送均为后续阶段，此处只留位置。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date

from app.enums import PushStatus, ReminderChannel


@dataclass(slots=True)
class ReminderItem:
    """聚合消息里的一条待办。"""

    follow_up_id: int
    customer_name: str
    content: str
    due_date: date
    level: str
    days_offset: int


@dataclass(slots=True)
class AggregatedMessage:
    """**实际推送单元** —— 按负责人聚合后的消息（每人每天至多 1 条，m2b §2.3.1）。

    注意与 `reminder_log` 的粒度差异：日志是**逐事项**的，消息是**逐人**的。
    这个差异是两层结构的全部要点，不要试图统一它们。
    """

    owner_manager_id: int | None
    owner_name: str
    items: list[ReminderItem] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.items)

    def render(self) -> str:
        """纯文本正文。站内与外部渠道共用同一份内容，避免各渠道文案漂移。"""
        lines = [f"【今日待跟进】{self.owner_name}，共 {self.count} 条"]
        for item in self.items:
            if item.days_offset < 0:
                suffix = f"已超期 {abs(item.days_offset)} 天"
            elif item.days_offset == 0:
                suffix = "今日到期"
            else:
                suffix = f"还剩 {item.days_offset} 天"
            lines.append(f"· [{suffix}] {item.customer_name}：{item.content}")
        return "\n".join(lines)


@dataclass(slots=True)
class NotifierResult:
    status: PushStatus
    detail: str = ""


class Notifier(ABC):
    """推送渠道基类。"""

    channel: ReminderChannel

    @property
    def name(self) -> str:
        return self.channel.value

    @property
    def enabled(self) -> bool:
        """是否启用。子类可覆写读配置；站内通道恒为 True。"""
        return True

    @property
    def is_fallback(self) -> bool:
        """兜底通道标记 —— 不允许被禁用。"""
        return False

    @abstractmethod
    def send(self, message: AggregatedMessage) -> NotifierResult:
        """发送一条聚合消息。实现方**不得抛异常**，失败要转成 NotifierResult。"""
