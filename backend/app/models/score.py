"""积分跟进（M5）：维度定义、周积分、积分明细、周级目标与权重。

字段对齐 `m5-score.md` §2 与 `PROJECT_SPEC` §3.4。四张表的分工：

| 表 | 职责 | 写入方 |
|----|------|--------|
| `score_metrics` | 9 个维度的**定义**（一级/二级/默认权重/**周界规则**/**取数系统**/**口径**） | 种子数据（只读） |
| `score_targets` | 周级**权重与目标值覆盖**；`week_label` 为空即全局默认 | 界面维护 |
| `scores_weekly` | 某个「周次 × 对象」的汇总行（个人 manual / 小组 derived） | 个人行人工录入，小组行派生 |
| `score_items` | 上述汇总行的 9 条子项明细 | 同上 |

## 六处关键设计（都有文档依据，改动前先读 PRD）

1. **`score_metrics` 是只读表、种子驱动**（m5 §2.1）。把「维度 + 周界 + 取数路径」变成
   数据而非硬编码，是开源通用化（D21）的前提 —— 换片区只替换种子文件。
   界面不得提供编辑入口；要改维度请改 `backend/seeds/score_metrics.json`。

2. **周界分两级记录**（m5 §2.3）。`scores_weekly.period_start/period_end` 是**榜单展示**
   口径（固定「标准」规则）；`score_items.period_start/period_end` 是该子项**真实取数区间**。
   N标品三项比其他六项**早一天** —— 若只记榜单级区间，用户会按错误区间取数。
   两级分别承担「榜单标题」与「取数指引」两个不同职责，缺一不可。

3. **唯一性用两个部分唯一索引**（m5 §7 修正）。原设计
   `UNIQUE(week_label, scope_type, group_id, manager_id)` 在 SQLite 中**因 NULL 互不相等而失效**
   （小组行的 `manager_id` 为 NULL → 可重复插入任意多次）。
   改用 `WHERE scope_type = 'group'` / `'individual'` 两个部分索引，
   「同一周同一小组一行」「同一周同一经理一行」两个不变量才真正被数据库强制保证。

4. **`calc_mode` 区分人工行与派生行**（m5 §4.2）。小组行一律 `derived`，
   界面只读、不呈现任何编辑入口 —— 否则「同一份业绩填两次、成员改了小组没同步」
   这类误差会立刻回来。

5. **排名不冗余存储**（m5 §2.7）。只存 `rank_no`（本周），「上周排名 / 上上周排名」
   按相邻周记录**派生**。冗余三列在相邻周被删改时会变脏且无法自动修复。

6. **`weekly_complete` 允许为负**（m5 §2.4）。双线发展积分含「存量降值」，净值可为负
   （真实数据中有 `-41.8`）。**不做维度级限制**：赛制可能调整，拦截只会制造
   「必须绕开系统」的场景。故该列无 CHECK 约束，服务层也不按维度分别校验。
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.mixins import TimestampMixin


class ScoreMetric(Base):
    """积分维度定义（9 行，种子驱动，**只读**）。

    `period_rule` / `data_source` / `caliber` 三列是 v0.5 新增的「业务事实落点」：
    N标品周界早一天、双基发展积分取 CDAP 按划小 —— 这些以前只存在于人的记忆和 Excel 批注里。
    """

    __tablename__ = "score_metrics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    category: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="一级分类：政企高套/一根线/一张网/N标品"
    )
    sub_category: Mapped[str] = mapped_column(String(30), nullable=False, comment="二级分类")
    metric_key: Mapped[str] = mapped_column(
        String(30), nullable=False, unique=True, comment="枚举值（gaotao/shuangxian/…），跨表稳定键"
    )
    default_weight: Mapped[float] = mapped_column(
        Numeric(6, 2), nullable=False, comment="默认权重分；权重合计 100"
    )
    period_rule: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="standard",
        comment="周界规则：standard（上周五~本周四）/ n_standard（上周四~本周三）",
    )
    data_source: Mapped[str] = mapped_column(
        String(20), nullable=False, default="DATADIY", comment="取数系统：CDAP / DATADIY"
    )
    caliber: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="lanzhuang",
        comment="口径：huaxiao（按划小）/ lanzhuang（按揽装）。**口径不同不可混算**",
    )
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    def __repr__(self) -> str:
        return f"<ScoreMetric {self.metric_key} w={self.default_weight} {self.period_rule}>"


class ScoreTarget(Base, TimestampMixin):
    """周级权重与目标值（`week_label` 为空 = 全局默认）。

    **权重合计不做强校验**（m5 §4.4）：只提示、不阻止。赛制中途调整、临时新增子项时
    权重必然短暂不等于 100，强校验会把用户卡死在「先凑数才能继续」的死路上。
    """

    __tablename__ = "score_targets"
    __table_args__ = (
        # 同一 week_label 下同一 metric_key 只能有一行。
        # 这里**可以**用普通 UNIQUE：`week_label` 为 NULL（全局默认）时，
        # SQLite 视 NULL 互不相等 → 全局默认可以重复。故全局默认的幂等由服务层
        # 「先查后写」保证；周级覆盖则由本约束在库层兜住。
        # 理由：全局默认是**单例配置**，改它是低频运维动作，应用层查一次足够；
        # 而周级覆盖会被反复 upsert，必须靠库层约束。
        UniqueConstraint("week_label", "metric_key", name="uq_score_targets_week_metric"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    week_label: Mapped[str | None] = mapped_column(
        String(40), nullable=True, index=True, comment="为空表示全局默认；有值则覆盖该周"
    )
    metric_key: Mapped[str] = mapped_column(
        ForeignKey("score_metrics.metric_key", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    weight: Mapped[Decimal | None] = mapped_column(
        Numeric(6, 2), nullable=True, comment="权重覆盖值；为空则沿用 score_metrics.default_weight"
    )
    target_value: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 2), nullable=True, comment="目标值；为空或 0 时该子项得分按 0 计"
    )
    bonus_cap_pct: Mapped[Decimal | None] = mapped_column(
        Numeric(6, 2), nullable=True, comment="超额加成上限（百分比），为空取默认 20"
    )

    metric: Mapped["ScoreMetric"] = relationship()

    def __repr__(self) -> str:
        return f"<ScoreTarget {self.week_label or 'DEFAULT'} {self.metric_key}>"


class ScoreWeekly(Base, TimestampMixin):
    """周积分汇总行（个人行 manual / 小组行 derived）。"""

    __tablename__ = "scores_weekly"
    __table_args__ = (
        # ⚠️ 这两个部分唯一索引是本表最重要的设计（m5 §7）。
        # 不能退回 UNIQUE(week_label, scope_type, group_id, manager_id)：
        # SQL 中 NULL 互不相等，小组行（manager_id 为 NULL）与个人行（group_id 为 NULL）
        # 都能重复插入 —— 约束形同虚设，且失效是静默的。
        Index(
            "ux_scores_group",
            "week_label",
            "group_id",
            unique=True,
            sqlite_where=text("scope_type = 'group'"),
        ),
        Index(
            "ux_scores_individual",
            "week_label",
            "manager_id",
            unique=True,
            sqlite_where=text("scope_type = 'individual'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    week_label: Mapped[str] = mapped_column(
        String(40), nullable=False, index=True, comment="PK 赛周标识（建议 YYYY-WNN）"
    )
    period_start: Mapped[date] = mapped_column(
        Date, nullable=False, comment="榜单周口径起（按「标准」规则 = 上周五）"
    )
    period_end: Mapped[date] = mapped_column(
        Date, nullable=False, comment="榜单周口径止（按「标准」规则 = 本周四）"
    )
    scope_type: Mapped[str] = mapped_column(
        String(20), nullable=False, index=True, comment="individual / group"
    )
    calc_mode: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="manual",
        comment="manual（人工录入）/ derived（成员汇总派生，界面只读）",
    )
    group_id: Mapped[int | None] = mapped_column(
        ForeignKey("groups.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
        comment="scope_type=group 时使用",
    )
    manager_id: Mapped[int | None] = mapped_column(
        ForeignKey("managers.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
        comment="scope_type=individual 时使用",
    )
    total_score: Mapped[Decimal] = mapped_column(
        Numeric(10, 2),
        nullable=False,
        default=0,
        comment="总得分（理论 0~120；下限恒为 0，因负进度归零）",
    )
    rank_no: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, comment="本周名次（并列同名次并跳号）"
    )
    #: 小组行专用：该周未录入的成员数（按 0 分计）。**必须存**：否则界面无法标注
    #: 「N 名成员未录入」，而「跳过未录入成员」会让小组分虚高（分母变小）。
    missing_members: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, comment="小组行：该周未录入的成员数（按 0 分计）"
    )
    remark: Mapped[str | None] = mapped_column(Text, nullable=True, comment="备注")

    items: Mapped[list["ScoreItem"]] = relationship(
        back_populates="weekly", cascade="all, delete-orphan", order_by="ScoreItem.id"
    )

    def __repr__(self) -> str:
        target = self.manager_id if self.scope_type == "individual" else self.group_id
        return f"<ScoreWeekly {self.week_label} {self.scope_type}#{target} {self.total_score}>"


class ScoreItem(Base, TimestampMixin):
    """积分明细（某汇总行下的 9 条子项）。"""

    __tablename__ = "score_items"
    __table_args__ = (
        UniqueConstraint("score_id", "metric_key", name="uq_score_items_metric"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    score_id: Mapped[int] = mapped_column(
        ForeignKey("scores_weekly.id", ondelete="CASCADE"), nullable=False, index=True
    )
    metric_key: Mapped[str] = mapped_column(
        ForeignKey("score_metrics.metric_key", ondelete="CASCADE"), nullable=False, index=True
    )
    weekly_complete: Mapped[Decimal] = mapped_column(
        Numeric(12, 2),
        nullable=False,
        default=0,
        comment="周完成量。**允许为负**（双线发展积分含存量降值，净值可为负）",
    )
    weekly_progress: Mapped[Decimal | None] = mapped_column(
        Numeric(8, 4), nullable=True, comment="周进度 = 完成量 / 目标值；目标值为 0 时为空"
    )
    score: Mapped[Decimal] = mapped_column(
        Numeric(8, 2),
        nullable=False,
        default=0,
        comment="子项得分 = clamp(进度,0,1)×权重 + 权重×clamp(进度-1, 0, 上限)",
    )
    period_start: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="该子项**实际取数区间**起（N标品比其他项早一天）"
    )
    period_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    #: 写入时的权重与目标值快照。**为什么不 join 实时算**：`score_targets` 会被改，
    #: 而历史周的得分一旦重算就变了；快照让「这条得分当时是按什么算的」可自证 ——
    #: 这与 `opportunities.owner_manager_id` 的「写入时快照」是同一条原则。
    weight_snapshot: Mapped[Decimal | None] = mapped_column(
        Numeric(6, 2), nullable=True, comment="算分时使用的权重（快照，用于事后自证）"
    )
    target_snapshot: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 2), nullable=True, comment="算分时使用的目标值（快照）"
    )

    #: 关系名刻意叫 `weekly` 而不是 `score` —— `score` 已被"子项得分"这个数值列占用。
    #: 两者同名的后果是后定义者静默覆盖前者，取到的值类型与预期完全不符。
    weekly: Mapped["ScoreWeekly"] = relationship(back_populates="items")
    metric: Mapped["ScoreMetric"] = relationship()

    def __repr__(self) -> str:
        return f"<ScoreItem {self.metric_key} c={self.weekly_complete} s={self.score}>"
