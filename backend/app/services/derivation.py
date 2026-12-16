"""派生的观察口径计算。

**唯一来源**：联系状态、距今天数等派生字段只在这里算，路由与前端都不重复实现。
阈值一律取自 `app.enums` 的 `THRESHOLD_*`，本文件不出现魔数。

m2b §2.5 的文案红线在此落地：联系状态是**观察口径**（60/180 天，中性标签），
与 30 天「走访超期」（考核红线、红色告警）是两回事，界面上不得混用「超期」二字。
"""

from __future__ import annotations

from datetime import date

from app.enums import (
    THRESHOLD_CONTACT_ACTIVE_DAYS,
    THRESHOLD_CONTACT_LONG_ABSENT_DAYS,
    ContactStatus,
)


def today() -> date:
    """当前本地日期。

    集中一处便于测试注入；也避免各处 `datetime.now().date()` 写法漂移。
    """
    return date.today()


def days_between(start: date, end: date) -> int:
    return (end - start).days


def days_since_last_visit(last_visit_date: date | None, fallback: date | None) -> int | None:
    """距最近走访天数。

    无走访记录时**回落到建档日期**（m2a §5.3：「客户无走访记录时，联系状态按建档日期
    计算并标注」）。两者都没有则返回 None，由调用方决定展示方式。

    注意：`fallback` 可能晚于今天（极端情况如系统时钟回拨），故下限取 0，
    避免出现「-3 天未走访」这种荒谬展示。
    """
    anchor = last_visit_date or fallback
    if anchor is None:
        return None
    return max(0, days_between(anchor, today()))


def derive_contact_status(last_visit_date: date | None, fallback: date | None) -> ContactStatus | None:
    """联系状态（派生，不入库）。

    ≤60 天 → 活跃；61–180 天 → 待联系；>180 天 → 长期未联系。
    """
    days = days_since_last_visit(last_visit_date, fallback)
    if days is None:
        return None
    if days <= THRESHOLD_CONTACT_ACTIVE_DAYS:
        return ContactStatus.ACTIVE
    if days <= THRESHOLD_CONTACT_LONG_ABSENT_DAYS:
        return ContactStatus.TO_CONTACT
    return ContactStatus.LONG_ABSENT


def is_visit_overdue(is_key_customer: bool, days_since_visit: int | None) -> bool:
    """走访是否超期 —— **仅对重点客户成立**（m2b §2.5）。

    非重点客户无论多久没走访都不算「超期」，只是联系状态偏冷。
    返回 True 时界面才可用红色告警与「超期」字样。
    """
    from app.enums import THRESHOLD_KEY_CUSTOMER_VISIT_OVERDUE_DAYS

    if not is_key_customer or days_since_visit is None:
        return False
    return days_since_visit > THRESHOLD_KEY_CUSTOMER_VISIT_OVERDUE_DAYS
