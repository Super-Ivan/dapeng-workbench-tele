"""提醒引擎（对应 PRD m2b §4.2 / §4.4）。

## 两层结构

| 层 | 粒度 | 幂等 |
|----|------|------|
| 记录层 `reminder_log` | 逐事项 × 逐级别 × 逐日 | ✅ `(follow_up_id, level, sent_date)` 唯一约束 |
| 推送层 notifier | **按负责人聚合**，每人每天至多 1 条 | 由记录层间接保证 |

两层**刻意不统一**：日志要能精确回答"这条事项哪天被提醒过"，
而人只想要一条汇总消息。把两者合并成一种粒度，必然牺牲其中一边。

## 降级保证

推送渠道全部失败时，首页**仍然**展示提醒内容 —— 因为首页直接查跟进事项表，
不依赖 `reminder_log`。也就是说提醒批次的失败只会让"推送"丢，不会让"提醒"丢。
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.enums import (
    FOLLOW_UP_ACTIVE_STATUSES,
    THRESHOLD_FOLLOW_UP_DUE_SOON_DAYS,
    PushStatus,
    ReminderLevel,
)
from app.models.org import Manager
from app.models.visit import FollowUp, ReminderLog
from app.notifiers import AggregatedMessage, send_to_all
from app.notifiers.base import ReminderItem
from app.schemas.reminder import ChannelOutcome, ReminderBatchResult
from app.services.derivation import today

logger = logging.getLogger(__name__)

#: 记录层写入时 `channel` 列的取值 —— 多渠道路由后这一列不够表达，但 M2 只有站内。
CHANNEL_STATION = "station"


def compute_level(due_date: date, ref_date: date) -> ReminderLevel | None:
    """按截止日期算提醒级别；不属于任何档位则返回 None（不进提醒范围）。

    三档：明天 → 即将到期；今天 → 今日到期；早于今天 → 已超期。
    `due_date > 明天` 一律跳过 —— 提前太多天提醒等于没有提醒。
    """
    tomorrow = ref_date + timedelta(days=THRESHOLD_FOLLOW_UP_DUE_SOON_DAYS)
    if due_date < ref_date:
        return ReminderLevel.OVERDUE
    if due_date == ref_date:
        return ReminderLevel.DUE_TODAY
    if due_date == tomorrow:
        return ReminderLevel.DUE_SOON
    return None


def _pending_items(
    db: Session, ref_date: date
) -> tuple[list[tuple[FollowUp, ReminderLevel]], int]:
    """查出本批次待提醒事项，并剔除已有当日记录的那些（幂等）。

    返回 (待提醒列表, 因幂等被跳过的条数)。
    """
    rows = (
        db.execute(
            select(FollowUp)
            .options(selectinload(FollowUp.customer))
            .where(FollowUp.status.in_([s.value for s in FOLLOW_UP_ACTIVE_STATUSES]))
            .order_by(FollowUp.due_date, FollowUp.id)
        )
        .scalars()
        .all()
    )

    # 一次查出今天已有的记录，避免逐条查（N+1）
    logged: set[tuple[int, str]] = {
        (int(fid), str(level))
        for fid, level in db.execute(
            select(ReminderLog.follow_up_id, ReminderLog.level).where(
                ReminderLog.sent_date == ref_date
            )
        ).all()
    }

    pending: list[tuple[FollowUp, ReminderLevel]] = []
    duplicate = 0
    for fu in rows:
        level = compute_level(fu.due_date, ref_date)
        if level is None:
            continue
        if (fu.id, level.value) in logged:
            duplicate += 1
            continue
        pending.append((fu, level))
    return pending, duplicate


def _fold(results: dict) -> tuple[PushStatus, str]:
    """把多渠道结果折成 `reminder_log` 的一行状态。

    优先级 SENT > FAILED > SKIPPED：只要有任一渠道送达，这条事项就算"提醒到了"，
    因为渠道之间是**冗余**关系而非分片关系。（`skipped` 是限流，不代表内容丢失，
    但也不代表送达，故排最后。）
    """
    if not results:
        return PushStatus.FAILED, "no-channel"

    for channel, outcome in results.items():
        if outcome.status == PushStatus.SENT:
            return PushStatus.SENT, channel
    for channel, outcome in results.items():
        if outcome.status == PushStatus.FAILED:
            return PushStatus.FAILED, channel

    return PushStatus.SKIPPED, next(iter(results))


def _aggregate(
    db: Session, pending: list[tuple[FollowUp, ReminderLevel]], ref_date: date
) -> list[AggregatedMessage]:
    """按负责人聚合。排序规则：已超期 → 今日到期 → 即将到期（m2b §2.3.1）。

    未指定负责人的事项（`owner_manager_id` 为空）自成一组，名字显示为「未分配」——
    丢掉它们会让"没人负责的待办"永远无人知晓，这恰恰是最该被看见的一类。
    """
    groups: dict[int | None, list[tuple[FollowUp, ReminderLevel]]] = defaultdict(list)
    for fu, level in pending:
        groups[fu.owner_manager_id].append((fu, level))

    owner_ids = [oid for oid in groups if oid is not None]
    names: dict[int, str] = {}
    if owner_ids:
        names = {
            int(mid): str(name)
            for mid, name in db.execute(
                select(Manager.id, Manager.name).where(Manager.id.in_(owner_ids))
            ).all()
        }

    order = {
        ReminderLevel.OVERDUE: 0,
        ReminderLevel.DUE_TODAY: 1,
        ReminderLevel.DUE_SOON: 2,
    }

    messages: list[AggregatedMessage] = []
    for owner_id, entries in groups.items():
        entries.sort(key=lambda pair: (order[pair[1]], pair[0].due_date, pair[0].id))
        message = AggregatedMessage(
            owner_manager_id=owner_id,
            owner_name=names.get(owner_id, "未分配") if owner_id is not None else "未分配",
            items=[
                ReminderItem(
                    follow_up_id=fu.id,
                    customer_name=fu.customer.name if fu.customer else "（客户已删除）",
                    content=fu.content,
                    due_date=fu.due_date,
                    level=level.value,
                    # 负数表示超期天数，0 表示今天到期 —— 与 FollowUpOut.days_remaining 同口径
                    days_offset=(fu.due_date - ref_date).days,
                )
                for fu, level in entries
            ],
        )
        messages.append(message)

    # 输出顺序稳定（按超期最严重 / 数量多的靠前），便于人工核对与测试断言
    messages.sort(
        key=lambda m: (
            min(item.days_offset for item in m.items),
            -(m.owner_manager_id or 0),
        )
    )
    return messages


def run_reminder_batch(db: Session, *, ref_date: date | None = None) -> ReminderBatchResult:
    """执行一次提醒批次。可被调度器调用，也可被接口手动触发（幂等，重复触发安全）。"""
    ref = ref_date or today()

    pending, duplicate = _pending_items(db, ref)
    messages = _aggregate(db, pending, ref)

    channel_stats: dict[str, dict[str, int | str]] = {}
    written = 0

    for message in messages:
        results = send_to_all(message)

        for channel, outcome in results.items():
            bucket = channel_stats.setdefault(
                channel, {"sent": 0, "failed": 0, "skipped": 0, "detail": ""}
            )
            if outcome.status == PushStatus.SENT:
                bucket["sent"] = int(bucket["sent"]) + 1
            elif outcome.status == PushStatus.FAILED:
                bucket["failed"] = int(bucket["failed"]) + 1
                bucket["detail"] = outcome.detail
            else:
                bucket["skipped"] = int(bucket["skipped"]) + 1
                bucket["detail"] = outcome.detail

        status, channel = _fold(results)
        for item in message.items:
            db.add(
                ReminderLog(
                    follow_up_id=item.follow_up_id,
                    level=item.level,
                    channel=channel,
                    sent_date=ref,
                    status=status.value,
                )
            )
            written += 1
        db.flush()

    result = ReminderBatchResult(
        run_date=ref,
        candidates=len(pending),
        already_logged=duplicate,
        recorded=written,
        owners=len(messages),
        channels=[
            ChannelOutcome(channel=name, **stats)  # type: ignore[arg-type]
            for name, stats in sorted(channel_stats.items())
        ],
        message_preview=[m.render() for m in messages],
    )
    logger.info(
        "提醒批次完成：%s，候选 %d 条 / 新记录 %d 条 / 幂等跳过 %d 条 / 聚合为 %d 人",
        ref.isoformat(),
        result.candidates,
        result.recorded,
        result.already_logged,
        result.owners,
    )
    return result
