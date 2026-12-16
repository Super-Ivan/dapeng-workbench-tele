"""分析任务队列（延迟任务，Agent 按需消费）。

字段对齐 PROJECT_SPEC §3.4.2 `analysis_tasks` 与 §3.7「延迟归队列」；
由 M4 的跨进程契约引入（`GET /api/tasks?status=pending`、`POST /api/tasks/{id}/result`），
但**不属于片区动态模块** —— M2 的 BEIK 分析用的是同一条队列，
故单独成模块，避免 `monitor.py` 越界。

**四处关键设计**：

1. **为什么要有这张表**（PROJECT_SPEC D17）：Agent 是**可选加速层**，
   按需开机。任务先落库排队，Agent 开机后拉取执行，结果回传。
   这样"Agent 今天没开"不会让日报与 BEIK 分析丢失，也不会阻塞工作台 ——
   工作台自给自足（D18），统计摘要不依赖 LLM。

2. **`ref_id` 存 TEXT 且不加外键**：它是**多态**的 —— `daily_report` 存日期
   （如 `2026-09-12`），`beik` 存 `customer_id`。类型都不同，无法建一条外键；
   且任务历史不应因客户被删而消失（与 `opportunities.source_visit_id` 同样的
   弱引用思路）。读取方按 `task_type` 自行解释这个值。

3. **`(task_type, ref_id)` 的唯一性用「部分唯一索引」表达，只约束 `pending`**：
   需求是「同一任务已存在 pending 时不重复投放」（PROJECT_SPEC §3.4.2 约束），
   是个**带条件的唯一性**。普通 UNIQUE 会让同一份日报在完成后永远无法重跑
   （重跑是正常操作：数据订正后重新生成）；应用层"先查后插"又在并发下不可靠
   （调度器与手动触发可能同时投放）。SQLite 支持部分索引，用它精确表达该约束 ——
   与 `monitor_events.content_hash` 同样的判断：**能用数据库保证的幂等就不要靠应用层**。

4. **`result.summary` 不单独建列**：m4 §2.6 要求 `/monitor` 展示 ≤300 字短摘要，
   但那是 `result` JSON 的一个字段，单独建列就是同一份数据存两处。300 字长度限制
   在服务层写入时校验（超长拒绝，不静默截断 —— 截断会让人以为摘要完整）。

5. **`error_msg` 是文档字段表之外的唯一一处主动补充**：PROJECT_SPEC §3.7 的
   `POST /api/tasks/{id}/fail` 契约要求回传 `reason`，但字段表里没有任何地方能存它。
   塞进 `result` 会让"结果"同时表示成功与失败两种语义，界面判定须先读 `status`
   再决定怎么解释 `result`，容易出错。故单列 `error_msg`，只存最近一次失败原因。
   （文档侧需在 M4 收尾时同步补上，见任务 #23。）
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.mixins import TimestampMixin


class AnalysisTask(Base, TimestampMixin):
    """待办分析任务。

    生命周期：`pending` →（Agent 认领）`running` → `completed` / `failed`。
    失败可重试，`retry_count` 自增；不设自动重试上限（Agent 侧自行决策），
    界面按 `retry_count` 提示"已重试 N 次"。
    """

    __tablename__ = "analysis_tasks"
    __table_args__ = (
        Index(
            "uq_analysis_tasks_pending",
            "task_type",
            "ref_id",
            unique=True,
            sqlite_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_type: Mapped[str] = mapped_column(
        String(20), nullable=False, index=True, comment="daily_report / beik"
    )
    ref_id: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        index=True,
        comment="关联对象：daily_report 为日期（2026-09-12），beik 为 customer_id；多态，不加 FK",
    )
    payload: Mapped[dict | None] = mapped_column(
        JSON, nullable=True, comment="任务入参（如日期区间、客户 ID 列表），由 Agent 解释"
    )
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="pending",
        index=True,
        comment="pending/running/completed/failed",
    )
    result: Mapped[dict | None] = mapped_column(
        JSON,
        nullable=True,
        comment="结果 JSON：analysis（结构化字段）/ raw_markdown / summary（≤300 字短摘要）",
    )
    priority: Mapped[str] = mapped_column(
        String(10), nullable=False, default="medium", index=True, comment="high/medium/low"
    )
    retry_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, comment="失败重试次数；不设自动上限，界面据此提示"
    )
    claimed_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="Agent 认领时间；长期停留 running 视为异常批次"
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="完成时间（completed / failed 才有值）"
    )
    error_msg: Mapped[str | None] = mapped_column(
        String(500), nullable=True, comment="失败原因摘要（重试后保留最近一次）"
    )

    def __repr__(self) -> str:
        return f"<AnalysisTask {self.id} {self.task_type}:{self.ref_id} {self.status}>"
