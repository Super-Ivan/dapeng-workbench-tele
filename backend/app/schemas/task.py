"""分析任务队列的请求/响应模型（`/api/tasks/*`）。

对应 `PROJECT_SPEC` §3.8「BEIK 与日报的 Agent 对接（统一队列）」与 §3.6 契约。

**统一队列**：日报短摘要（`daily_report`）与 BEIK 分析（`beik`）共用一张表、一套接口。
Agent 是**可选加速层**（D17/D18）：任务先落库排队，Agent 开机后拉取执行 ——
「Agent 今天没开」不会让任务丢失，也不会阻塞工作台（统计摘要不依赖 LLM）。

**一处明说**：`summary`（≤300 字短摘要）是 `/monitor` 摘要卡片的唯一 LLM 数据源（m4 §2.6）。
超长**拒绝**而非静默截断 —— 截断会让人以为拿到的是完整摘要。
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

#: 短摘要字数上限（m4 §2.6）。与模型注释同源，改这里必须同步改文档。
SUMMARY_MAX_CHARS = 300


class AnalysisTaskOut(BaseModel):
    """任务视图（Agent 拉取与界面展示共用）。"""

    # 由 ORM 的 AnalysisTask 直接校验而来（路由层 model_validate），必须开 from_attributes
    model_config = ConfigDict(from_attributes=True)

    id: int
    task_type: str = Field(description="daily_report / beik")
    ref_id: str = Field(description="daily_report 存日期（2026-09-12），beik 存 customer_id")
    status: str = Field(description="pending / running / completed / failed")
    priority: str = Field(description="high / medium / low")
    payload: dict | None = Field(default=None, description="任务入参，由 Agent 解释")
    result: dict | None = Field(
        default=None, description="结果 JSON：analysis / raw_markdown / summary（≤300 字）"
    )
    retry_count: int = 0
    error_msg: str | None = Field(default=None, description="最近一次失败原因（重试后保留最新）")
    claimed_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class TaskResultIn(BaseModel):
    """回传任务结果（`POST /api/tasks/{id}/result`）。

    `analysis` 与 `summary` 都可选：BEIK 只填 `analysis`，日报短摘要只填 `summary`，
    不要把两者做成互斥 —— 排他校验会在「日报顺便带上结构化字段」时误伤。
    """

    contract_version: str = Field(default="1.1")
    status: str = Field(default="completed", description="回传后的任务状态，通常为 completed")
    analysis: dict | None = Field(default=None, description="结构化分析字段（BEIK 四维 / 日报条目）")
    raw_markdown: str | None = Field(default=None, description="原始 Markdown，仅存档，工作台不渲染长文")
    summary: str | None = Field(
        default=None,
        max_length=SUMMARY_MAX_CHARS,
        description=f"≤{SUMMARY_MAX_CHARS} 字短摘要；仅日报用它，超长直接拒绝（不静默截断）",
    )
    analyzed_at: datetime | None = Field(default=None, description="分析完成时刻（Agent 侧时钟）")


class TaskFailIn(BaseModel):
    """回传失败（`POST /api/tasks/{id}/fail`）。

    `retry_count` 由服务层自增，**不接受上报**：重试次数是工作台对「这个任务被尝试过几次」
    的记账，交给调用方填等于让被计数者自己报数。
    """

    contract_version: str = Field(default="1.1")
    reason: str = Field(min_length=1, max_length=500, description="失败原因摘要，写入 error_msg")


class TaskListOut(BaseModel):
    """任务列表。带 `total` 便于 Agent 判断「积压还有多少」。"""

    items: list[AnalysisTaskOut]
    total: int
