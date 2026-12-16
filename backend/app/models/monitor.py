"""片区动态（M4）：项目池、监控事件、采集批次。

字段对齐 `m4-monitor.md` §2.1–§2.5 与 PROJECT_SPEC §3.4。

**五处关键设计**（全部有文档依据，改动前请先读 PRD）：

1. **`projects.id` 是 TEXT 主键（如 `wangmuxu`）**，不是自增整数。项目标识由采集层的
   `projects.seed.json` 定义，是跨进程共享的**稳定业务键** —— 用自增 id 会让每次
   重新同步产生一批"新项目"，历史事件的 `project_id` 全部悬空。

2. **`projects` 表只读**（m4 §2.5 / F1.5）：由 `pipeline/config/region/projects.seed.json`
   经种子脚本同步，界面不提供编辑。`sector_id` 是**板块归属的直接字段**（板块是工作台
   主数据，ADR-010 R3「板块是唯一分组轴」）。**赛道（`track`）/ 片区链（`chain`）已废弃**，
   项目不再有这两个字段；事件的板块归属改由匹配到的项目继承（见 `MonitorEvent.sector_id`），
   没有匹配项目的事件标「未归类」，**不猜、不填默认值**。

3. **事件表 `monitor_events` 的唯一约束落在 `content_hash` 上**，去重靠数据库而不是
   应用层先查后插。原因：爬取层重试是常态，先查后插在"两个请求同时进来"时仍会重复；
   UNIQUE 约束是唯一能保证幂等的东西，应用层的批量预查只是为了让返回体里的
   「跳过 M 条」计数准确。

4. **事件表上允许工作台写入的字段有且仅有三个：`customer_id` / `project_id` /
   `sector_id`**（m4 §4.6、ADR-009 §3 的「事件表只读不变式」中，这三项合起来是唯一例外；
   另见 ADR-010 R4 的项目→板块继承）。三者的共同性质是**人类对采集匹配结果的关联修正**：
   采集层不认识工作台客户、也可能把项目判错或漏判，不给人工修正的口子，
   「按客户/项目/板块看动态」就会大面积为空或长期错位。三者写入一律写审计留痕；
   **其余字段（`title` / `url` / `event_date` / …）仍由采集层写入、工作台只读**。

5. **加星 / 归档落在独立表 `monitor_event_marks`，不给事件表加列**（m4 §4.7 /
   公共定义 §3.12 / D63）。第 4 条那三个关联例外的正当性是「采集层不认识工作台主数据、
   或匹配会错」，属于**修正采集结果**；而加星/归档**完全是人自己的批注**，性质上不是
   "修正采集字段"。再往事件表加两列，这条不变式就名存实亡了。
   独立成表还天然支持多人各自标记（当前单口令，结构上给未来留余地）。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Optional

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.enums import EventMarkKind
from app.models.mixins import TimestampMixin, now

if TYPE_CHECKING:
    from app.models.customer import Customer, Sector


class Project(Base, TimestampMixin):
    """项目池（只读）。

    规模：18 个项目（m4 §2.5）。采集层用它做匹配基准，工作台用它做筛选与聚合。
    板块归属由 `sector_id` 直接表达（ADR-010：板块是唯一分组轴）。
    """

    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(
        String(50),
        primary_key=True,
        comment="项目标识（如 wangmuxu），来自 projects.seed.json，跨进程稳定",
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False, comment="项目名称")
    aliases: Mapped[list | None] = mapped_column(
        JSON, nullable=True, comment="别名列表（采集层匹配用），工作台仅展示"
    )
    priority: Mapped[str] = mapped_column(
        String(1), nullable=False, index=True, comment="优先级 A/B/C"
    )
    sector_id: Mapped[int | None] = mapped_column(
        ForeignKey("sectors.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="所属板块（唯一分组轴）；为空表示该项目尚未归入板块，界面须显式标注",
    )
    # --- V0.3 新增：战略字段（D108/D110）---
    stage: Mapped[str | None] = mapped_column(
        String(20), nullable=True, index=True,
        comment="项目阶段: planning(规划)/filing(报建)/construction(在建)/completed(竣工)/operation(运营)",
    )
    description: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="项目简述（一句话说明这个大项目是什么）",
    )
    # --- V0.3 新增：匹配锚点入库（D99）---
    geography_anchors: Mapped[list | None] = mapped_column(
        JSON, nullable=True, comment="地理锚点（V0.3入库，原仅在 profile 文件中）",
    )
    entity_anchors: Mapped[list | None] = mapped_column(
        JSON, nullable=True, comment="主体锚点（V0.3入库，原仅在 profile 文件中）",
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, comment="是否启用（配置项，不删除记录）"
    )
    synced_at: Mapped[datetime] = mapped_column(
        DateTime, default=now, nullable=False, comment="最近一次从配置同步的时间"
    )

    sector: Mapped[Optional["Sector"]] = relationship()
    events: Mapped[list["MonitorEvent"]] = relationship(back_populates="project")

    def __repr__(self) -> str:
        return f"<Project {self.id} {self.priority} {self.name!r}>"


class Region(Base, TimestampMixin):
    """区域设置（单行表，D102）—— 区域名与街道白名单入库，界面可维护。

    首启时从 profile 文件的 region 段初始化；此后 .env 的 REGION_NAME
    降级为种子 fallback。应用层约束 id=1（不允许多行）。
    """

    __tablename__ = "region"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False, comment="区域名称")
    streets: Mapped[list | None] = mapped_column(
        JSON, nullable=True, comment="街道白名单列表",
    )

    def __repr__(self) -> str:
        return f"<Region {self.name!r}>"


class MonitorIngestRun(Base):
    """采集批次（一次采集任务的执行记录）。

    本表是**采集质量唯一的可见窗口**（m4 §2.3）：`strong_hits` / `candidate_hits` /
    `noise_blocked` 三项支撑采集状态页的质量趋势图。只记 `event_count` 无法发现
    「匹配规则失效」或「噪声源激增」—— 趋势要靠分项计数才看得出。
    """

    __tablename__ = "monitor_ingest_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slot: Mapped[str] = mapped_column(
        String(20), nullable=False, index=True, comment="morning/noon/evening/ad_hoc"
    )
    trigger: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="scheduled/manual"
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime, default=now, nullable=False, index=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="running",
        index=True,
        comment="running/success/partial/failed",
    )
    source_counts: Mapped[dict | None] = mapped_column(
        JSON,
        nullable=True,
        comment="各来源分组的原始条数，如 {official: 20, procurement: 33, ...}",
    )
    merged_count: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="归一化处理后的合并事件数"
    )
    strong_hits: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="confidence=strong 的事件数"
    )
    candidate_hits: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="confidence=candidate 的事件数"
    )
    noise_blocked: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="被判定为噪音而拦截的事件数"
    )
    source_count: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="本次参与采集的来源数"
    )
    event_count: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="本次实际写入工作台的事件数（去重后）"
    )
    failed_sources: Mapped[list | None] = mapped_column(
        JSON, nullable=True, comment="失败来源清单：来源名 + 错误摘要"
    )
    error_msg: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="批次级失败原因摘要"
    )
    is_timeout: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        comment=(
            "是否为批次级超时被自动标记失败（sweep_timed_out_runs）。"
            "显式判据：前端据此把失真的挂起时长改显「超时」，不再匹配 error_msg 文案 —— "
            "采集器上报的来源请求超时也会写 error_msg，但那是真实耗时，不该被替换"
        ),
    )

    events: Mapped[list["MonitorEvent"]] = relationship(back_populates="run")

    @property
    def duration_seconds(self) -> float | None:
        """耗时。未结束时为 None —— 不返回「已运行时长」，那是另一个语义。"""
        if self.finished_at is None:
            return None
        return (self.finished_at - self.started_at).total_seconds()

    def __repr__(self) -> str:
        return f"<IngestRun {self.id} {self.slot} {self.status}>"


class MonitorEvent(Base, TimestampMixin):
    """片区动态事件（采集层写入；工作台仅可写三个关联修正字段，见模块文档第 4 条）。"""

    __tablename__ = "monitor_events"
    __table_args__ = (
        UniqueConstraint("content_hash", name="uq_monitor_events_content_hash"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("monitor_ingest_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="所属采集批次",
    )
    event_date: Mapped[date] = mapped_column(
        Date, nullable=False, index=True, comment="事件发生/发布日期"
    )
    collected_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
        index=True,
        comment="采集入库时间（V1.8）；与event_date不同，这是事件进入工作台的时刻",
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False, index=True)
    summary: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="摘要，可为空；工作台不渲染长文"
    )
    source: Mapped[str] = mapped_column(String(50), nullable=False, index=True, comment="来源站点名")
    source_group: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        index=True,
        comment="official/procurement/intent/exchange/search/internal（internal=工作台自产，如合同到期提醒）",
    )
    url: Mapped[str | None] = mapped_column(String(500), nullable=True, comment="原文链接")
    event_type: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        index=True,
        comment="10 类（含 renewal）；未知枚举降级为 other（不报错、不丢数据）",
    )
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="命中的项目池项目；未命中为 NULL（不猜测）。人工可改（link-project），写审计",
    )
    sector_id: Mapped[int | None] = mapped_column(
        ForeignKey("sectors.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment=(
            "所属板块（默认继承自匹配到的项目）；没有匹配到项目时为 NULL（未归类）。"
            "人工可直接标注（link-sector，仅无项目时），写审计"
        ),
    )
    customer_id: Mapped[int | None] = mapped_column(
        ForeignKey("customers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="关联客户；工作台可写（m4 §4.6 补关联），写审计",
    )
    street_scope: Mapped[str | None] = mapped_column(
        String(10), nullable=True, index=True, comment="街道范围；NULL 表示未限定"
    )
    department: Mapped[str | None] = mapped_column(
        String(50), nullable=True, index=True, comment="匹配到的新区部门"
    )
    tendering_org: Mapped[str | None] = mapped_column(
        String(200),
        nullable=True,
        comment="招标/采购单位（V2.2，契约1.5）。详情重点区展示；未提供时界面回落 department",
    )
    winning_org: Mapped[str | None] = mapped_column(
        String(200),
        nullable=True,
        comment="中标/成交/签约单位（V2.2，契约1.5）。仅 result/signing 类型在界面展示（卡片与详情）",
    )
    confidence: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        index=True,
        default="none",
        comment="strong/candidate/none（未知值降级为 none）",
    )
    is_noise: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        index=True,
        comment="疑似误命中（如外地主体），默认不展示",
    )
    raw_data: Mapped[dict | None] = mapped_column(
        JSON, nullable=True, comment="采集层原始记录，便于溯源与未知枚举回填"
    )
    content_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        comment="去重指纹（标题 + 事件日期的摘要）；UNIQUE 约束保证幂等",
    )

    run: Mapped["MonitorIngestRun"] = relationship(back_populates="events")
    project: Mapped[Optional["Project"]] = relationship(back_populates="events")
    sector: Mapped[Optional["Sector"]] = relationship()
    customer: Mapped[Optional["Customer"]] = relationship()
    marks: Mapped[list["MonitorEventMark"]] = relationship(
        back_populates="event",
        cascade="all, delete-orphan",
        # 收集顺序固定，避免同一事件多个标记时响应体顺序随机（测试会因此抖动）
        order_by="MonitorEventMark.id",
    )

    @property
    def is_starred(self) -> bool:
        """是否已加星。派生自 `marks`，**不是事件表字段**（见模块 docstring 第 6 条）。"""
        return any(m.kind == EventMarkKind.STAR.value for m in self.marks)

    @property
    def is_archived(self) -> bool:
        """是否已归档。归档只影响默认展示，**不改采集统计口径**（D65）。"""
        return any(m.kind == EventMarkKind.ARCHIVE.value for m in self.marks)

    def __repr__(self) -> str:
        return f"<MonitorEvent {self.id} {self.event_type} {self.title[:20]!r}>"


class MonitorEventMark(Base):
    """事件标记（加星 / 归档）—— **事件表之外**的工作台侧写入口子（m4 §4.7）。

    这是`monitor_events` 之外的单列表，刻意不往事件表加 `is_starred` / `is_archived`
    两列：事件表的采集字段**全部由采集层写入、工作台只读**（仅三个关联修正字段例外，
    见模块文档第 4 条），而加星/归档是**人的主观批注**，两者性质不同
    （m4 §2.1 / 公共定义 §3.12 / D63）。

    **两处与邻近表的刻意差异，改动前先看这里**：

    1. **唯一约束 `(event_id, kind)` 是普通 UNIQUE，不是部分唯一索引** ——
       与 `analysis_tasks`（`WHERE status='pending'`）不同：那两张表用部分索引是因为
       需要「同一对象的多个历史行 + 至多一个活跃行」，而本表**没有状态列**，
       取消标记 = 删行（DELETE 接口），不存在「同一事件同一 kind 允许有第二条」的场景。
       两列都是 NOT NULL，也就没有「NULL 绕过 UNIQUE」那个漏洞，普通约束已经够用。
       写成部分索引只会让人以为这里也有状态维度。

    2. **只有 `marked_at`，不套 `TimestampMixin`** —— 标记是一次性记录，
       没有"最后修改时间"这个语义（改备注 = 撤销后重新标记）。与 `MonitorIngestRun`
       同样是「事实记录型」表。字段名对齐 m4 §4.7 流程图里的 `marked_at`。

    **取消标记是删行，不是置位**：审计日志（`monitor_event_unmark`）会留下
    「谁在什么时候取消过」的痕迹，所以历史可追溯，不需要软删除。
    """

    __tablename__ = "monitor_event_marks"
    __table_args__ = (
        UniqueConstraint("event_id", "kind", name="uq_monitor_event_marks_event_kind"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[int] = mapped_column(
        ForeignKey("monitor_events.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="被标记的事件；事件永不删除（M4 §7），级联只是兜底",
    )
    kind: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        index=True,
        comment="star（加星，照常展示）/ archive（归档，默认不展示）",
    )
    actor: Mapped[str] = mapped_column(
        String(50), nullable=False, comment="标记人（单口令下为当前登录标识）"
    )
    note: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="备注（可选），如「已转商机」「客户现场已确认」"
    )
    marked_at: Mapped[datetime] = mapped_column(
        DateTime, default=now, nullable=False, index=True, comment="标记时间（本地时区）"
    )

    event: Mapped["MonitorEvent"] = relationship(back_populates="marks")

    def __repr__(self) -> str:
        return f"<MonitorEventMark {self.id} event={self.event_id} {self.kind}>"
