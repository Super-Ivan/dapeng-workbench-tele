"""积分跟进（M5）请求/响应模型。

字段对齐 `m5-score.md` §2.4 / §2.5 / §3.2。

**四处刻意的取舍**：

1. **`weekly_complete` 没有 `ge=0`**。这是 M5 最容易写错的一处：双线发展积分含
   「存量降值」，净值为负是常态（真实数据中有 `-41.8`）。加 `ge=0` 会让真实数据
   **无法录入**，且症状是「保存报错」而非「数字不对」，排查时很难联想到是校验太严。
   下界只挡荒谬值（`SCORE_WEEKLY_COMPLETE_MIN`）。

2. **`period_start` / `period_end` 可空**。留空表示「按该子项的周界规则预填」——
   这是绝大多数情况。只有人工修正（如假期顺延）才需要显式传（§2.3）。

3. **`weight` / `target_value` / `bonus_cap_pct` 用 `None` 表示「用默认」，0 是合法值**。
   `target_value = 0` 有明确语义（目标值未设置 → 该子项得 0 分），
   因此不能把它和「未填」合并。

4. **响应里带上 `weight_warning` 等派生提示**，让前端不自己算「合计是否为 100」——
   弱校验的文案属于业务规则，前端拼一份就会与后端漂移。
"""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field

from app.enums import SCORE_WEEKLY_COMPLETE_MIN

# ============================================================
# 维度定义（只读）
# ============================================================


class ScoreMetricOut(BaseModel):
    """积分维度定义（9 行，种子驱动、界面只读）。"""

    model_config = ConfigDict(from_attributes=True)

    metric_key: str
    category: str
    sub_category: str
    default_weight: float
    period_rule: str = Field(description="standard（上周五~本周四）/ n_standard（上周四~本周三）")
    data_source: str = Field(description="CDAP / DATADIY —— 取数系统")
    caliber: str = Field(description="huaxiao（按划小）/ lanzhuang（按揽装）")
    sort_order: int = 0
    is_active: bool = True


# ============================================================
# 积分明细与汇总行
# ============================================================


class ScoreItemOut(BaseModel):
    """单条子项明细。

    `weight_snapshot` / `target_snapshot` 是**算分当时的配置快照**，用于事后自证
    「这条得分是按什么算出来的」—— 目标值被改过之后，只看当前配置是解释不通的。
    """

    model_config = ConfigDict(from_attributes=True)

    metric_key: str
    category: str | None = None
    sub_category: str | None = None
    data_source: str | None = None
    caliber: str | None = None
    period_rule: str | None = None
    weekly_complete: float = Field(description="周完成量，**可为负**")
    weekly_progress: float | None = Field(default=None, description="周进度；目标值未设置时为空")
    score: float
    period_start: date | None = None
    period_end: date | None = None
    weight: float | None = Field(default=None, description="生效权重（当前配置）")
    target_value: float | None = Field(
        default=None, description="生效目标值；为空或 0 表示「目标值未设置」，该行得分 0"
    )
    weight_snapshot: float | None = None
    target_snapshot: float | None = None


class RankTrendOut(BaseModel):
    """排名变化（派生自相邻周，§2.7）。**不存冗余列。**"""

    current_rank: int | None = None
    last_week_rank: int | None = None
    before_last_week_rank: int | None = None
    rank_change: int | None = Field(
        default=None, description="本周 - 上周；正数为退步、负数为进步。上周无记录时为 null"
    )
    is_new: bool = Field(default=False, description="上周无记录 → 界面显示「新增」而非升降")


class ScoreBoardRow(BaseModel):
    """榜单行（个人或小组）。"""

    id: int
    week_label: str
    period_start: date
    period_end: date
    scope_type: str
    calc_mode: str = Field(description="manual（人工录入）/ derived（成员汇总，界面只读）")
    group_id: int | None = None
    group_name: str | None = None
    manager_id: int | None = None
    manager_name: str | None = None
    total_score: float
    rank_no: int
    missing_members: int = Field(
        default=0, description="小组行：该周未录入的成员数（按 0 分计）"
    )
    member_count: int | None = Field(default=None, description="小组的成员总数（含未录入）")
    trend: RankTrendOut
    items: list[ScoreItemOut] = Field(default_factory=list)


class ScoreOverviewOut(BaseModel):
    """积分总览（`/scores` 一次取全，§3.2）。"""

    week_label: str
    period_start: date
    period_end: date
    #: N标品三项的取数区间与榜单口径不同 —— 界面顶部提示条要显示两个区间（验收 11）
    n_standard_period_start: date | None = None
    n_standard_period_end: date | None = None
    individuals: list[ScoreBoardRow]
    groups: list[ScoreBoardRow]
    total_weight: float
    weight_warning: str | None = None
    entry_count: int = Field(description="本周已录入的个人记录数")
    #: 近 4 周排名缩略（§3.2「趋势缩略图」）：[{week_label, {对象名: 名次}}]
    trend_thumbnail: list[dict] = Field(default_factory=list)


# ============================================================
# 录入
# ============================================================


class ScoreItemInput(BaseModel):
    """录入页提交的单个子项。"""

    metric_key: str
    weekly_complete: float = Field(
        default=0,
        ge=SCORE_WEEKLY_COMPLETE_MIN,
        description="周完成量。**允许为负**（双线发展积分含存量降值），下界只挡荒谬值",
    )
    period_start: date | None = Field(default=None, description="留空则按该子项周界规则预填")
    period_end: date | None = None


class ScoreEntryIn(BaseModel):
    """录入/覆盖某经理某周积分（§4.1）。

    表单一次提交即该周的**完整状态**：未提交的子项按 0 计，而不是保留旧值 ——
    否则「把某个数字清空」会变得不可能（清空 = 不提交 = 保留旧值）。
    """

    week_label: str = Field(min_length=4, max_length=40)
    manager_id: int
    items: list[ScoreItemInput] = Field(default_factory=list)
    remark: str | None = Field(default=None, max_length=300)


class ScoreEntryOut(BaseModel):
    """保存结果。含重算后的总得分与名次，供界面直接提示（§4.1 末尾）。"""

    score_id: int
    week_label: str
    manager_id: int
    manager_name: str
    total_score: float
    rank_no: int
    created: bool = Field(description="true=新增；false=覆盖既有记录（即「已进入编辑模式」）")
    message: str
    items: list[ScoreItemOut] = Field(default_factory=list)


class ScoreEntryFormOut(BaseModel):
    """录入页初始化数据：既有记录（编辑）或空白模板（新增）。

    无记录时**不报 404** —— 没有记录就是「新增模式」，是正常状态（§4.1）。
    """

    week_label: str
    manager_id: int
    manager_name: str
    period_start: date
    period_end: date
    n_standard_period_start: date | None = None
    n_standard_period_end: date | None = None
    exists: bool
    score_id: int | None = None
    total_score: float = 0
    rank_no: int | None = None
    metrics: list[ScoreItemOut]
    total_weight: float
    weight_warning: str | None = None


# ============================================================
# 目标值维护（§2.5 / §4.4）
# ============================================================


class ScoreTargetRow(BaseModel):
    metric_key: str
    category: str
    sub_category: str
    period_rule: str
    #: 取数系统与口径是维度的固有属性（不像权重/目标值那样按周变），
    #: 但目标值页同样需要把它显示出来 —— 改目标值的人正是要按系统去取数的人。
    data_source: str
    caliber: str
    weight: float
    target_value: float | None = Field(
        default=None, description="为空或 0 = 目标值未设置，该子项得分按 0 计"
    )
    bonus_cap_pct: float
    is_inherited: bool = Field(
        default=False, description="true = 该周未单独设置，继承自全局默认"
    )


class ScoreTargetsOut(BaseModel):
    week_label: str | None = Field(default=None, description="null 表示全局默认配置")
    metrics: list[ScoreTargetRow]
    total_weight: float
    weight_warning: str | None = Field(
        default=None, description="权重合计偏离 100 时的提示文案；**只提示不阻止保存**"
    )
    has_week_config: bool = True
    affected_entries: int = Field(
        default=0, description="该周已有的个人记录数（保存将触发这些记录重算）"
    )


class ScoreTargetInput(BaseModel):
    metric_key: str
    weight: float | None = Field(default=None, ge=0)
    target_value: float | None = Field(default=None, ge=0)
    bonus_cap_pct: float | None = Field(default=None, ge=0)


class ScoreTargetsIn(BaseModel):
    week_label: str | None = Field(default=None, description="null 表示修改全局默认值")
    items: list[ScoreTargetInput] = Field(min_length=1)


# ============================================================
# 趋势与历史（§4.5 / §5.1）
# ============================================================


class TrendSeriesOut(BaseModel):
    """一个对象的排名时间序列。**缺失周不插值为 0**，而是留 None（§4.5）。"""

    id: int
    name: str
    ranks: list[int | None]
    scores: list[float | None]


class ScoreTrendOut(BaseModel):
    scope_type: str
    week_labels: list[str]
    series: list[TrendSeriesOut]
    insufficient: bool = Field(
        default=False, description="周次少于 2 周时无法展示趋势（§5.2）"
    )
    message: str | None = None


class ScoreHistoryRow(BaseModel):
    id: int
    week_label: str
    period_start: date
    period_end: date
    scope_type: str
    calc_mode: str
    manager_id: int | None = None
    manager_name: str | None = None
    group_id: int | None = None
    group_name: str | None = None
    total_score: float
    rank_no: int
    created_at: datetime | None = None
    updated_at: datetime | None = None


class ScoreHistoryOut(BaseModel):
    items: list[ScoreHistoryRow]
    total: int
    page: int
    page_size: int


class WeekOptionOut(BaseModel):
    """可选周次（用于各页的周选择器）。`current` 用于禁用未来周（§6）。"""

    week_label: str
    period_start: date
    period_end: date
    n_standard_period_start: date
    n_standard_period_end: date
    is_current: bool = False
