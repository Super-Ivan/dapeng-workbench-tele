"""分析任务队列服务（日报短摘要 / BEIK，统一队列）。

对应 `PROJECT_SPEC` §3.8 与 §3.6 契约。

## 为什么这张表是"延迟归队列"而不是"直接调用 Agent"

Agent 是**可选加速层**（D17）：它按需开机，不保证随时在线。任务先落库排队，
Agent 开机后拉取执行、结果回传 —— 这样"Agent 今天没开"既不会让日报与 BEIK 丢失，
也不阻塞工作台（D18：统计摘要不依赖 LLM，界面照常可用）。

## 四处判断

1. **投递幂等靠数据库的部分唯一索引**，不靠"先查后插"。同一 `(task_type, ref_id)`
   在 `pending` 状态下的唯一性由 `uq_analysis_tasks_pending` 表达；应用层冲突时
   静默复用既有任务。为什么不是普通 UNIQUE：同一份日报完成后**重跑是正常操作**
   （数据订正后重新生成），普通唯一约束会让它永远无法重跑。

2. **`claim` 的重复调用是幂等的**。同一个 Agent 网络抖动后重试认领很常见；
   此时返回"你已经在跑的那个任务"比报 409 更有用。只有对**已终结**的任务认领才拒绝。

3. **`result` / `fail` 对已终结任务不报错**（记 warning 后应用）。契约要求写入接口幂等。

4. **`retry_count` 由服务层自增**，不接受上报 —— 重试次数是工作台对"被尝试过几次"的
   记账，让被计数者自己报数就失去了意义。
"""

from __future__ import annotations

import logging

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.enums import ANALYSIS_TASK_OPEN_STATUSES, AnalysisTaskStatus, AnalysisTaskType
from app.errors import BusinessError, ConflictError, NotFoundError
from app.models.mixins import now
from app.models.task import AnalysisTask
from app.schemas.task import TaskFailIn, TaskResultIn
from app.services.audit import record_audit

logger = logging.getLogger(__name__)

#: 已终结状态 —— 用于「是否还能再操作」的判定
_TERMINAL = {AnalysisTaskStatus.COMPLETED.value, AnalysisTaskStatus.FAILED.value}


def enqueue_task(
    db: Session,
    *,
    task_type: str,
    ref_id: str,
    payload: dict | None = None,
    priority: str = "medium",
) -> AnalysisTask | None:
    """投递一个分析任务。

    队列里已有同一 `(task_type, ref_id)` 的 **pending** 任务时**不重复投递**，
    返回既有任务（返回值即"最终生效的那条"）。并发冲突由部分唯一索引兜住，
    捕获后回查既有任务返回 —— 这正是"能用数据库保证的幂等就不靠应用层"的用法。
    """
    existing = (
        db.execute(
            select(AnalysisTask).where(
                AnalysisTask.task_type == task_type,
                AnalysisTask.ref_id == ref_id,
                AnalysisTask.status == AnalysisTaskStatus.PENDING.value,
            )
        )
        .scalars()
        .first()
    )
    if existing is not None:
        return existing

    task = AnalysisTask(
        task_type=task_type,
        ref_id=ref_id,
        payload=payload,
        status=AnalysisTaskStatus.PENDING.value,
        priority=priority,
    )
    try:
        with db.begin_nested():
            db.add(task)
    except IntegrityError:
        # 并发投递：另一个请求刚插进去。回查后复用，不报错。
        logger.info("分析任务并发投递，复用既有 pending 任务：%s/%s", task_type, ref_id)
        return (
            db.execute(
                select(AnalysisTask).where(
                    AnalysisTask.task_type == task_type,
                    AnalysisTask.ref_id == ref_id,
                    AnalysisTask.status == AnalysisTaskStatus.PENDING.value,
                )
            )
            .scalars()
            .first()
        )
    db.flush()
    logger.info("分析任务已入队：id=%s %s/%s", task.id, task_type, ref_id)
    return task


def get_task(db: Session, task_id: int) -> AnalysisTask:
    task = db.get(AnalysisTask, task_id)
    if task is None:
        raise NotFoundError("分析任务不存在")
    return task


def list_tasks(
    db: Session,
    *,
    status: str | None = None,
    task_type: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[AnalysisTask], int]:
    """任务列表 + 总数。`status=pending` 是 Agent 的主要用法（拉取待办）。"""
    if status is not None and status not in {item.value for item in AnalysisTaskStatus}:
        raise BusinessError(f"未知的任务状态：{status}", field="status")
    if task_type is not None and task_type not in {item.value for item in AnalysisTaskType}:
        raise BusinessError(f"未知的任务类型：{task_type}", field="task_type")

    conditions = []
    if status is not None:
        conditions.append(AnalysisTask.status == status)
    if task_type is not None:
        conditions.append(AnalysisTask.task_type == task_type)

    # 本接口是 **`limit/offset` 契约**（Agent 拉取待办，见 `routers/tasks.py`），
    # 与 `page/page_size` 的 8 个列表端点不同 —— **刻意不走 `query.paginate`**，
    # 不要当成漏网的重复而"顺手"统一：分页参数语义不同，统一会改掉 Agent 的调用契约。
    total = int(
        db.execute(select(func.count(AnalysisTask.id)).where(*conditions)).scalar_one()
    )
    items = (
        db.execute(
            select(AnalysisTask)
            .where(*conditions)
            # 优先级高的先出、同优先级先到先做 —— Agent 拉取的顺序即业务顺序
            .order_by(AnalysisTask.priority.asc(), AnalysisTask.id.asc())
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )
    return list(items), total


def claim_task(db: Session, task_id: int, *, actor: str) -> AnalysisTask:
    """认领任务：`pending` → `running`。

    对 `running` 的重复认领是幂等的（返回既有任务）；对已终结的任务认领报 409 ——
    那说明 Agent 拿到了一份过期的任务清单，应当重新拉取而不是被静默放过。
    """
    task = get_task(db, task_id)
    if task.status in _TERMINAL:
        raise ConflictError(f"任务已结束（{task.status}），无法认领，请重新拉取任务清单")
    if task.status == AnalysisTaskStatus.RUNNING.value:
        return task

    task.status = AnalysisTaskStatus.RUNNING.value
    task.claimed_at = now()
    db.flush()
    record_audit(
        db=db,
        actor=actor,
        action="analysis_task_claim",
        entity_type="analysis_task",
        entity_id=task.id,
        after={"task_type": task.task_type, "ref_id": task.ref_id},
    )
    return task


def submit_result(db: Session, task_id: int, payload: TaskResultIn, *, actor: str) -> AnalysisTask:
    """回传结果：`pending` / `running` → `completed`。

    `summary` 的字数上限由 schema 的 `max_length` 兜住（超长 422，**不静默截断** ——
    截断会让人以为拿到的是完整摘要）。
    """
    task = get_task(db, task_id)
    if task.status in _TERMINAL:
        logger.warning("对已结束的任务回传结果（task_id=%s status=%s）", task.id, task.status)

    result: dict = {}
    if payload.analysis is not None:
        result["analysis"] = payload.analysis
    if payload.raw_markdown is not None:
        result["raw_markdown"] = payload.raw_markdown
    if payload.summary is not None:
        result["summary"] = payload.summary
    if payload.analyzed_at is not None:
        result["analyzed_at"] = payload.analyzed_at.isoformat(sep=" ")

    task.result = result
    task.status = AnalysisTaskStatus.COMPLETED.value
    task.finished_at = now()
    task.error_msg = None  # 成功后清掉历史失败原因，避免界面同时显示"完成"与"失败于…"
    db.flush()

    record_audit(
        db=db,
        actor=actor,
        action="analysis_task_result",
        entity_type="analysis_task",
        entity_id=task.id,
        after={
            "task_type": task.task_type,
            "ref_id": task.ref_id,
            "has_summary": payload.summary is not None,
            "has_analysis": payload.analysis is not None,
        },
    )
    return task


def fail_task(db: Session, task_id: int, payload: TaskFailIn, *, actor: str) -> AnalysisTask:
    """回传失败：→ `failed`，`retry_count` 自增，写入原因。

    不设自动重试上限（Agent 侧自行决策），界面按 `retry_count` 提示「已重试 N 次」。
    """
    task = get_task(db, task_id)
    task.status = AnalysisTaskStatus.FAILED.value
    task.error_msg = payload.reason[:500]
    task.retry_count += 1
    task.finished_at = now()
    db.flush()

    record_audit(
        db=db,
        actor=actor,
        action="analysis_task_fail",
        entity_type="analysis_task",
        entity_id=task.id,
        after={"retry_count": task.retry_count, "reason": payload.reason},
    )
    return task


def latest_daily_summary(db: Session, report_date: str) -> str | None:
    """取某日已完成日报任务的 `result.summary`（`/monitor` 摘要卡片的数据源）。

    刻意只读 `daily_report` 且只读 `summary`：`analysis` 与 `raw_markdown` 属于
    客户侧 BEIK 与长文归档，与「片区动态摘要卡片」是两件事。
    """
    task = (
        db.execute(
            select(AnalysisTask)
            .where(
                AnalysisTask.task_type == AnalysisTaskType.DAILY_REPORT.value,
                AnalysisTask.ref_id == report_date,
                AnalysisTask.status == AnalysisTaskStatus.COMPLETED.value,
            )
            .order_by(AnalysisTask.finished_at.desc(), AnalysisTask.id.desc())
        )
        .scalars()
        .first()
    )
    if task is None or not isinstance(task.result, dict):
        return None
    summary = task.result.get("summary")
    return summary if isinstance(summary, str) and summary.strip() else None


def count_open_tasks(db: Session) -> int:
    """未完成任务数（验收 16 的观测口径：队列里躺着任务不影响摘要展示）。"""
    open_values = [status.value for status in ANALYSIS_TASK_OPEN_STATUSES]
    return int(
        db.execute(
            select(func.count(AnalysisTask.id)).where(AnalysisTask.status.in_(open_values))
        ).scalar_one()
    )
