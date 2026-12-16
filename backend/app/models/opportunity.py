"""商机与阶段变更留痕。

字段对齐 `m3-opportunity.md` §2.1 / §2.4 与 PROJECT_SPEC §3.4。

**四处关键设计**（都来自文档里的明确决策，改动前请先读 PRD）：

1. **金额用 `Float` 而非 `Numeric`**：SQLite 没有原生 DECIMAL，声明 `Numeric` 只会
   带来 Decimal↔float 的转换负担（并在 SQLAlchemy 抛 SAWarning）而无实际精度收益。
   金额单位为万元、保留 1 位小数，float 精度远超所需；展示层统一格式化。

2. **`source_visit_id` / `source_event_id` 是弱引用（不加 FK 约束）**：
   m3 §6 要求「走访记录被删除后商机保留，来源走访位显示『走访记录已删除』」。
   若加 FK 则只剩两条路 —— `ON DELETE CASCADE`（连商机一起删，不可接受）或
   `SET NULL`（丢掉「曾关联」这一事实，界面就无法显示「已删除」）。
   故只存 id 不加约束，由读取方 join 不到时判定为「已删除」。
   `source_event_id` 同理（M4 信号转商机，事件可能被噪音清理）。

3. **`owner_manager_id` 写入时快照**（与 `visits` / `follow_ups` 一致，m2b §2.4）：
   创建时取客户当时的客户经理，之后不随客户换人而变 —— 否则 M5 积分回溯会把
   历史商机整批"搬到"新经理名下。

4. **`stage_changed_at` 是冗余的可索引列**，不能从 `opportunity_stage_logs` 现算：
   停滞判定（>90 天）要在列表排序与筛选里用，从子表取 MAX 既慢又难写进同一个 WHERE。
   创建时等于 `created_at`，每次阶段变更同步更新，**唯一维护点**在服务层。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Optional

from sqlalchemy import (
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.mixins import TimestampMixin, now

if TYPE_CHECKING:
    from app.models.customer import Customer
    from app.models.monitor import Project
    from app.models.org import Manager
    from app.models.visit import Visit


class Opportunity(Base, TimestampMixin):
    """商机（人工确认并管理的销售机会）。

    与 `monitor_events` 的「商机信号」是两个不同对象，见 m3 §2.1 与公共定义 §6。
    """

    __tablename__ = "opportunities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_id: Mapped[int] = mapped_column(
        ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        index=True,
        comment="商机名称 5~100 字；同一客户下在途商机不可重名（软约束，仅告警不阻断）",
    )
    stage: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        index=True,
        comment="lead/contact/requirement/sign/implement/lost",
    )
    est_amount: Mapped[float | None] = mapped_column(
        Float, nullable=True, comment="预计金额（万元），非必填"
    )
    actual_amount: Mapped[float | None] = mapped_column(
        Float,
        nullable=True,
        comment="实际金额（万元）；签约时提示填写，支撑赢单率与预计/实际偏差复盘",
    )
    est_close_date: Mapped[date | None] = mapped_column(
        Date,
        nullable=True,
        index=True,
        comment="预计签约日期；无硬校验（允许早于创建日期，见 m3 §4.5）",
    )
    next_action: Mapped[str | None] = mapped_column(
        String(200), nullable=True, comment="下一步行动，最长 200 字"
    )
    next_action_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, index=True, comment="下一步行动日期；超期仅站内标注"
    )
    owner_manager_id: Mapped[int | None] = mapped_column(
        ForeignKey("managers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="负责客户经理（写入时快照，见模块 docstring 第 3 条）",
    )
    stage_changed_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=now,
        nullable=False,
        index=True,
        comment="最近阶段变更时间；停滞判定与看板排序基准，创建时 = created_at",
    )
    source_visit_id: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        index=True,
        comment="来源走访（弱引用，不加 FK —— 走访删除后需保留并显示「已删除」，见 docstring 第 2 条）",
    )
    source_event_id: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        index=True,
        comment="来源信号（M4 信号转商机回填；弱引用，M3 恒为空）",
    )
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="关联项目池（D109轻量关联）；从项目详情新增商机时自动带",
    )

    # ---------- 关系 ----------
    customer: Mapped["Customer"] = relationship(back_populates="opportunities")
    owner_manager: Mapped[Optional["Manager"]] = relationship()
    project: Mapped[Optional["Project"]] = relationship()
    stage_logs: Mapped[list["OpportunityStageLog"]] = relationship(
        back_populates="opportunity",
        cascade="all, delete-orphan",
        order_by="OpportunityStageLog.changed_at.desc()",
    )

    def __repr__(self) -> str:
        return f"<Opportunity {self.id} {self.stage} {self.title!r}>"


class OpportunityStageLog(Base):
    """阶段变更记录（详情页时间线数据源）。

    每次阶段变更写一条独立记录，**不复用 `audit_log`**（m3 §2.4）：
    `audit_log` 存 JSON 前后值，时间线要读它得解析 JSON；且它是审计证据，
    不保证业务语义稳定，而阶段时间线是业务视图，两者演化节奏不同。

    `from_stage` 为 NULL 表示创建时的首条记录。
    """

    __tablename__ = "opportunity_stage_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    opportunity_id: Mapped[int] = mapped_column(
        ForeignKey("opportunities.id", ondelete="CASCADE"), nullable=False, index=True
    )
    from_stage: Mapped[str | None] = mapped_column(
        String(20), nullable=True, comment="原阶段；创建首条时为 NULL"
    )
    to_stage: Mapped[str] = mapped_column(String(20), nullable=False, comment="新阶段")
    note: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="阶段备注：回退时必填、推进至 lost 时选填（即丢单原因）"
    )
    actor: Mapped[str] = mapped_column(String(50), nullable=False, comment="操作者")
    changed_at: Mapped[datetime] = mapped_column(
        DateTime, default=now, nullable=False, index=True
    )

    opportunity: Mapped["Opportunity"] = relationship(back_populates="stage_logs")

    def __repr__(self) -> str:
        return f"<StageLog op={self.opportunity_id} {self.from_stage}->{self.to_stage}>"
