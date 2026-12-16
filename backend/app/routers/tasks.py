"""任务接口（`/api/tasks/*`）。

两类东西共用这个前缀，因为它们**共用同一套访问控制**（m1-auth §5.2：允许用户会话
与 AGENT_TOKEN）：

1. **提醒批次触发**（`POST /reminders/run`）—— 内置调度会自动跑，也允许人在界面上
   手动跑一次（排查用），或由 Agent 代触发。两条路径走同一段业务代码，保证行为一致。
2. **分析任务队列**（`GET /tasks`、`/claim`、`/result`、`/fail`）—— 日报短摘要与 BEIK
   共用一条队列（`PROJECT_SPEC` §3.8）。Agent 是可选加速层：它拉取、认领、回传，
   工作台只负责排队与存结果。**Agent 不接入时这些接口无人调用，界面照常可用。**

**路由顺序**：`/reminders/run` 是字面路径，`/{task_id}/claim|result|fail` 的第二段
是字面量，两者不会互相吞掉 —— 但仍把字面路径写在前面，避免以后新增
`/{task_id}/{action}` 形式的通配路由时踩到顺序坑。
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.errors import BusinessError
from app.schemas.reminder import ReminderBatchResult
from app.schemas.task import AnalysisTaskOut, TaskFailIn, TaskListOut, TaskResultIn
from app.security import Principal, require_agent
from app.services import ingest_contract
from app.services import reminders as reminder_service
from app.services import tasks as task_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/tasks", tags=["tasks"])


def _accept_contract(version: str) -> None:
    """契约版本协商。

    与采集契约同一套规则（`ingest_contract.check_version`）：
    主版本不匹配拒绝、次版本差异只记 warning。

    ⚠️ 这里曾经和采集契约一样是**死字段** —— `contract_version` 在
    `TaskResultIn` / `TaskFailIn` 上都声明了，但没有任何地方读取。
    两侧版本不一致时不会报错，只会表现为字段被静默误读。
    """
    ok, message = ingest_contract.check_version(version)
    if not ok:
        raise BusinessError(message or "契约版本不受支持", field="contract_version")
    if message:
        logger.warning("任务契约版本提示：%s", message)


# ============================================================
# 提醒批次（M2b）
# ============================================================


@router.post("/reminders/run", response_model=ReminderBatchResult)
def run_reminders(
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_agent),
) -> ReminderBatchResult:
    """立即执行一次提醒批次。

    **幂等**：同一天重复调用不会产生重复提醒 —— 记录层唯一约束会挡下，
    结果里的 `already_logged` 会如实报出被跳过的条数。因此这里不需要额外的"今日已跑过"拦截，
    多一道状态反而多一个可能与事实不符的地方。
    """
    result = reminder_service.run_reminder_batch(db)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return result


# ============================================================
# 分析任务队列（M4 起：日报短摘要 / BEIK 共用）
# ============================================================


@router.get("", response_model=TaskListOut)
def list_tasks(
    status: str | None = Query(
        default=None, description="pending / running / completed / failed；Agent 通常传 pending"
    ),
    task_type: str | None = Query(default=None, description="daily_report / beik"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    _: Principal = Depends(require_agent),
) -> TaskListOut:
    """拉取任务清单（Agent 的主要用法：`?status=pending`）。"""
    items, total = task_service.list_tasks(
        db, status=status, task_type=task_type, limit=limit, offset=offset
    )
    return TaskListOut(
        items=[AnalysisTaskOut.model_validate(task) for task in items], total=total
    )


@router.post("/{task_id}/claim", response_model=AnalysisTaskOut)
def claim_task(
    task_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_agent),
) -> AnalysisTaskOut:
    """认领任务：`pending` → `running`。

    对 `running` 的重复认领幂等（返回既有任务，容忍 Agent 的网络重试）；
    对已终结的任务认领报 409 —— 那说明 Agent 拿的是过期清单，应当重新拉取。
    """
    task = task_service.claim_task(db, task_id, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return AnalysisTaskOut.model_validate(task)


@router.post("/{task_id}/result", response_model=AnalysisTaskOut)
def submit_result(
    task_id: int,
    payload: TaskResultIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_agent),
) -> AnalysisTaskOut:
    """回传结果（`PROJECT_SPEC` §3.8）。

    `summary`（≤300 字）是 `/monitor` 摘要卡片的唯一 LLM 数据源；超长直接 422，
    **不静默截断** —— 截断会让人以为拿到的是完整摘要。
    """
    _accept_contract(payload.contract_version)
    task = task_service.submit_result(db, task_id, payload, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return AnalysisTaskOut.model_validate(task)


@router.post("/{task_id}/fail", response_model=AnalysisTaskOut)
def fail_task(
    task_id: int,
    payload: TaskFailIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_agent),
) -> AnalysisTaskOut:
    """回传失败（含原因），`retry_count` 自增。

    不设自动重试上限：重试策略属于 Agent 侧决策，工作台只如实记账，
    界面据 `retry_count` 提示「已重试 N 次」。
    """
    _accept_contract(payload.contract_version)
    task = task_service.fail_task(db, task_id, payload, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return AnalysisTaskOut.model_validate(task)
