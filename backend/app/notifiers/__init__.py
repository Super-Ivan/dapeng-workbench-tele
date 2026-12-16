"""推送适配层的渠道注册表。

新增渠道只需：① 实现 `Notifier` 子类；② 加进 `_NOTIFIERS`。
提醒引擎与业务代码**不需要改动** —— 这就是"可插拔"的验收标准。
"""

from __future__ import annotations

from app.enums import PushStatus
from app.notifiers.base import AggregatedMessage, Notifier, NotifierResult
from app.notifiers.station import StationNotifier

_NOTIFIERS: list[Notifier] = [
    StationNotifier(),
    # 后续：WeComBotNotifier() / EmailNotifier()
]


def all_notifiers() -> list[Notifier]:
    return list(_NOTIFIERS)


def enabled_notifiers() -> list[Notifier]:
    return [n for n in _NOTIFIERS if n.enabled]


def send_to_all(message: AggregatedMessage) -> dict[str, NotifierResult]:
    """把一条聚合消息发给所有已启用渠道。

    **单渠道失败绝不影响其它渠道**（PRD §4.4 要求②）：每个渠道独立 try，
    异常在此转成 FAILED 结果。返回 `{渠道名: 结果}` 供批次汇总。
    """
    results: dict[str, NotifierResult] = {}
    for notifier in enabled_notifiers():
        try:
            results[notifier.name] = notifier.send(message)
        except Exception as exc:  # noqa: BLE001 —— 兜底：基类约定不抛，但子类可能违约
            results[notifier.name] = NotifierResult(PushStatus.FAILED, f"渠道异常：{exc}")
    return results


__all__ = [
    "AggregatedMessage",
    "Notifier",
    "NotifierResult",
    "all_notifiers",
    "enabled_notifiers",
    "send_to_all",
]
