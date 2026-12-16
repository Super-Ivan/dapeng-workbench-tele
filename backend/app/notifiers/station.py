"""站内通道 —— M2 唯一实现的推送渠道，也是**兜底通道**。

它为什么几乎"什么都不做"：站内推送的投递面**就是首页驾驶舱**，而首页是直接查
`follow_ups` 实时算出来的（见 `services/dashboard.py`），不需要预先写入任何
"消息表"。因此 `send()` 恒返回成功 —— 这个"必成功"不是偷懒，而是 PRD §4.4
「站内通道必成功、不可禁用」的直接体现：只要进程活着、库能读，提醒就一定看得见。

反过来说，**外部渠道失败时提醒仍然可达**，正是因为这条通道独立于网络与限流。
"""

from __future__ import annotations

from app.enums import PushStatus, ReminderChannel
from app.notifiers.base import AggregatedMessage, Notifier, NotifierResult


class StationNotifier(Notifier):
    channel = ReminderChannel.STATION

    @property
    def enabled(self) -> bool:
        # 兜底通道恒启用：任何配置都不应让它消失，否则"首页永远可用"的保证就断了
        return True

    @property
    def is_fallback(self) -> bool:
        return True

    def send(self, message: AggregatedMessage) -> NotifierResult:
        # 投递面即首页，无需外部调用；这里只确认消息可渲染（渲染失败说明数据有问题）
        try:
            body = message.render()
        except Exception as exc:  # noqa: BLE001 —— 实现方不得抛异常（见基类约定）
            return NotifierResult(PushStatus.FAILED, f"站内消息渲染失败：{exc}")
        return NotifierResult(PushStatus.SENT, f"站内可见（{len(body)} 字符）")
