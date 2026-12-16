"""积分接口（`/api/scores/*`，供界面使用）。

对应 `PROJECT_SPEC` §3.5「积分模块」与 `m5-score.md` §3.1 的五个页面。
访问控制：仅用户会话（`require_user`）—— 积分是团队内部经营数据，服务令牌不需要它。

**一处必须写明的接口设计**：录入接口是 `POST`（upsert）而不是 `PUT`。
因为「新增」与「编辑」对用户是同一个动作（选周次 + 选对象 + 填数 + 保存），
系统自动识别该走哪条路（§6 异常表：重复录入自动进入编辑模式并提示）。
让前端先查再决定用 POST 还是 PUT，等于把「已经存在了吗」这个竞态问题推给客户端。

**合计与排名一律服务端算**（§4.1 关键约束）：录入响应里回带重算后的
`total_score` 与 `rank_no`，前端只展示，不自行计算后提交。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.enums import (
    DEFAULT_BONUS_CAP_PCT,
    EXPECTED_TOTAL_WEIGHT,
    PAGE_SIZE_DEFAULT,
    PAGE_SIZE_MAX_HEAVY,
    SCORE_BOARD_PERIOD_RULE,
    SCORE_TOTAL_MAX,
    SCORE_TREND_DEFAULT_WEEKS,
    PeriodRule,
    ScoreScope,
)
from app.errors import NotFoundError
from app.models.org import Group, Manager
from app.models.score import ScoreWeekly
from app.schemas.score import (
    ScoreBoardRow,
    ScoreEntryFormOut,
    ScoreEntryIn,
    ScoreEntryOut,
    ScoreHistoryOut,
    ScoreHistoryRow,
    ScoreItemOut,
    ScoreMetricOut,
    ScoreOverviewOut,
    ScoreTargetsIn,
    ScoreTargetsOut,
    ScoreTrendOut,
    TrendSeriesOut,
    WeekOptionOut,
)
from app.security import Principal, require_user
from app.services import query
from app.services import score as score_service

router = APIRouter(prefix="/api/scores", tags=["scores"])


# ============================================================
# 维度定义
# ============================================================


@router.get("/metrics", response_model=list[ScoreMetricOut])
def list_metrics(
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> list[ScoreMetricOut]:
    """9 个积分维度定义（**只读**）。含周界规则与取数系统 —— 录入页据此标注取数路径。"""
    return [ScoreMetricOut.model_validate(metric) for metric in score_service.list_metrics(db)]


@router.get("/weeks", response_model=list[WeekOptionOut])
def list_weeks(
    count: int = Query(default=12, ge=1, le=60),
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> list[WeekOptionOut]:
    """可选周次及其两条周界（标准 / N标品）。

    一次把两条区间都返回：录入页顶部的提示条要显示
    「本周期：其他业务 08-28~09-03；N标品 08-27~09-02」，两个区间必须同源，
    分两次请求会出现半新半旧。
    """
    current = score_service.current_week_label()
    options: list[WeekOptionOut] = []
    for label in score_service.week_options(db, count=count):
        standard_start, standard_end = score_service.period_for(
            label, SCORE_BOARD_PERIOD_RULE.value
        )
        n_start, n_end = score_service.period_for(label, PeriodRule.N_STANDARD.value)
        options.append(
            WeekOptionOut(
                week_label=label,
                period_start=standard_start,
                period_end=standard_end,
                n_standard_period_start=n_start,
                n_standard_period_end=n_end,
                is_current=label == current,
            )
        )
    return options


# ============================================================
# 总览
# ============================================================


@router.get("/overview", response_model=ScoreOverviewOut)
def get_overview(
    week_label: str | None = Query(default=None, description="留空取当前 PK 赛周"),
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> ScoreOverviewOut:
    """积分总览（个人榜 + 小组榜 + 子项明细 + 趋势缩略），一次取全（§3.2）。"""
    week = week_label or score_service.current_week_label()
    # 读取路径上的派生行修复（m5 §6 / 验收 18）：小组榜的定义是「**当前**成员在该周的
    # 总分」，而成员归属可能被工作台之外的路径改掉（种子脚本 / 运维改库 / 将来的组织
    # 管理界面）。不在读取时修复，一次归属调整会让历史周的小组榜静默停留在旧成员构成上。
    score_service.ensure_derived(db, week)
    # 这次 GET 会在读取路径上写库（见上），因此按 app/routers/__init__.py 的约定显式提交：
    # 否则提交被拖到响应发出之后（get_db 清理阶段），此刻失败调用方已收到 200。
    # 就地提交，让后续的响应组装读到的就是已落盘的状态。
    db.commit()
    board_start, board_end = score_service.period_for(week, SCORE_BOARD_PERIOD_RULE.value)
    n_start, n_end = score_service.period_for(week, PeriodRule.N_STANDARD.value)

    config = score_service.resolve_config(db, week)
    individuals = _board_rows(db, week, ScoreScope.INDIVIDUAL, config)
    groups = _board_rows(db, week, ScoreScope.GROUP, config)

    return ScoreOverviewOut(
        week_label=week,
        period_start=board_start,
        period_end=board_end,
        n_standard_period_start=n_start,
        n_standard_period_end=n_end,
        individuals=individuals,
        groups=groups,
        total_weight=score_service.total_weight_of(config),
        weight_warning=score_service.weight_warning(config),
        entry_count=score_service.count_entries(db, week),
        trend_thumbnail=_trend_thumbnail(db, week),
    )


def _board_rows(
    db: Session, week: str, scope: ScoreScope, config: dict
) -> list[ScoreBoardRow]:
    """组装榜单行（含名称、趋势、明细）。"""
    stmt = (
        select(ScoreWeekly)
        .where(ScoreWeekly.week_label == week, ScoreWeekly.scope_type == scope.value)
        # 排名 0 表示尚未排过（理论上不会出现，recalc 后必然有值）；排在最后
        .order_by(ScoreWeekly.rank_no.asc(), ScoreWeekly.total_score.desc())
    )
    rows = list(db.execute(stmt).scalars())

    manager_names = {
        manager.id: manager.name for manager in db.execute(select(Manager)).scalars()
    }
    group_names = {group.id: group.name for group in db.execute(select(Group)).scalars()}
    member_counts: dict[int, int] = {}
    for manager in db.execute(select(Manager.group_id)).scalars():
        if manager is not None:
            member_counts[manager] = member_counts.get(manager, 0) + 1

    result: list[ScoreBoardRow] = []
    for row in rows:
        is_group = scope is ScoreScope.GROUP
        target_id = row.group_id if is_group else row.manager_id
        if target_id is None:
            continue
        trend = score_service.rank_history(
            db, week_label=week, scope_type=scope.value, target_id=target_id
        )
        result.append(
            ScoreBoardRow(
                id=row.id,
                week_label=row.week_label,
                period_start=row.period_start,
                period_end=row.period_end,
                scope_type=row.scope_type,
                calc_mode=row.calc_mode,
                group_id=row.group_id,
                group_name=group_names.get(row.group_id) if row.group_id else None,
                manager_id=row.manager_id,
                manager_name=manager_names.get(row.manager_id) if row.manager_id else None,
                total_score=float(row.total_score),
                rank_no=row.rank_no,
                missing_members=row.missing_members,
                member_count=member_counts.get(row.group_id) if is_group else None,
                trend=trend,
                items=_items_of(row, config),
            )
        )
    return result


def _items_of(row: ScoreWeekly, config: dict) -> list[ScoreItemOut]:
    """子项明细：把生效配置与记录上的快照一起给出。

    两个值都给是因为它们的用途不同：
    - 生效值（`weight` / `target_value`）用于界面展示「当前按什么算」；
    - 快照（`*_snapshot`）用于解释「这条得分当时按什么算」—— 目标值改过之后
      只看生效值会算不出记录里的分数，用户会以为系统坏了。
    """
    items: list[ScoreItemOut] = []
    for item in sorted(row.items, key=lambda entry: entry.id):
        cfg = config.get(item.metric_key) or {}
        metric = item.metric
        items.append(
            ScoreItemOut(
                metric_key=item.metric_key,
                category=metric.category if metric else None,
                sub_category=metric.sub_category if metric else None,
                data_source=metric.data_source if metric else None,
                caliber=metric.caliber if metric else None,
                period_rule=metric.period_rule if metric else None,
                weekly_complete=float(item.weekly_complete),
                weekly_progress=(
                    None if item.weekly_progress is None else float(item.weekly_progress)
                ),
                score=float(item.score),
                period_start=item.period_start,
                period_end=item.period_end,
                weight=cfg.get("weight"),
                target_value=cfg.get("target_value"),
                weight_snapshot=(
                    None if item.weight_snapshot is None else float(item.weight_snapshot)
                ),
                target_snapshot=(
                    None if item.target_snapshot is None else float(item.target_snapshot)
                ),
            )
        )
    return items


def _trend_thumbnail(db: Session, week: str) -> list[dict]:
    """近 4 周排名缩略（§3.2）。缺失周留 None，不插值为 0。"""
    labels = [week] + score_service.previous_week_labels(week, 3)  # noqa: SLF001
    items: list[dict] = []
    for label in reversed(labels):
        ranks: dict[str, int] = {}
        rows = db.execute(
            select(ScoreWeekly).where(
                ScoreWeekly.week_label == label,
                ScoreWeekly.scope_type == ScoreScope.INDIVIDUAL.value,
            )
        ).scalars()
        names = {manager.id: manager.name for manager in db.execute(select(Manager)).scalars()}
        for row in rows:
            if row.manager_id and row.manager_id in names:
                ranks[names[row.manager_id]] = row.rank_no
        items.append({"week_label": label, "ranks": ranks})
    return items


# ============================================================
# 录入
# ============================================================


@router.get("/entry-form", response_model=ScoreEntryFormOut)
def get_entry_form(
    week_label: str = Query(...),
    manager_id: int = Query(...),
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> ScoreEntryFormOut:
    """录入页初始化：既有记录（编辑模式）或空白模板（新增模式）。

    无记录时返回 `exists=false` 的空白模板而**不是 404** —— 那是正常状态（§4.1）。
    模板里按各子项自己的周界规则预填取数区间（§2.3：N标品早一天）。
    """
    manager = db.get(Manager, manager_id)
    if manager is None:
        raise NotFoundError("客户经理不存在", field="manager_id")

    board_start, board_end = score_service.period_for(week_label, SCORE_BOARD_PERIOD_RULE.value)
    n_start, n_end = score_service.period_for(week_label, PeriodRule.N_STANDARD.value)
    config = score_service.resolve_config(db, week_label)
    metrics = score_service.list_metrics(db)

    record = score_service.get_individual_entry(db, week_label, manager_id)
    if record is not None:
        return ScoreEntryFormOut(
            week_label=week_label,
            manager_id=manager_id,
            manager_name=manager.name,
            period_start=board_start,
            period_end=board_end,
            n_standard_period_start=n_start,
            n_standard_period_end=n_end,
            exists=True,
            score_id=record.id,
            total_score=float(record.total_score),
            rank_no=record.rank_no,
            metrics=_items_of(record, config),
            total_weight=score_service.total_weight_of(config),
            weight_warning=score_service.weight_warning(config),
        )

    # 无记录：给出空白模板，区间按各子项规则预填
    blank: list[ScoreItemOut] = []
    for metric in metrics:
        cfg = config.get(metric.metric_key, {})
        item_start, item_end = score_service.period_for(week_label, metric.period_rule)
        blank.append(
            ScoreItemOut(
                metric_key=metric.metric_key,
                category=metric.category,
                sub_category=metric.sub_category,
                data_source=metric.data_source,
                caliber=metric.caliber,
                period_rule=metric.period_rule,
                weekly_complete=0,
                weekly_progress=None,
                score=0,
                period_start=item_start,
                period_end=item_end,
                weight=cfg.get("weight"),
                target_value=cfg.get("target_value"),
            )
        )
    return ScoreEntryFormOut(
        week_label=week_label,
        manager_id=manager_id,
        manager_name=manager.name,
        period_start=board_start,
        period_end=board_end,
        n_standard_period_start=n_start,
        n_standard_period_end=n_end,
        exists=False,
        metrics=blank,
        total_weight=score_service.total_weight_of(config),
        weight_warning=score_service.weight_warning(config),
    )


@router.post("/entries", response_model=ScoreEntryOut)
def upsert_entry(
    payload: ScoreEntryIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> ScoreEntryOut:
    """录入或覆盖某经理某周积分（**upsert**，§4.1）。

    得分与排名一律服务端重算（不信任前端提交的任何计算结果）；
    随后在同一事务内重建小组派生行并重排两榜（§4.2 / 验收 7）。
    """
    existed = score_service.get_individual_entry(db, payload.week_label, payload.manager_id)
    record = score_service.upsert_individual(
        db,
        week_label=payload.week_label,
        manager_id=payload.manager_id,
        items=[item.model_dump() for item in payload.items],
        remark=payload.remark,
        actor=principal.name,
    )
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    manager = db.get(Manager, payload.manager_id)
    config = score_service.resolve_config(db, payload.week_label)

    return ScoreEntryOut(
        score_id=record.id,
        week_label=record.week_label,
        manager_id=payload.manager_id,
        manager_name=manager.name if manager else "",
        total_score=float(record.total_score),
        rank_no=record.rank_no,
        created=existed is None,
        message=(
            f"已录入 {manager.name if manager else ''} {record.week_label} 积分，"
            f"总得分 {float(record.total_score):.2f}，排名 {record.rank_no}。"
        ),
        items=_items_of(record, config),
    )


@router.delete("/entries/{score_id}")
def delete_entry(
    score_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> dict[str, str]:
    """删除个人积分记录并重算该周榜单（§5.1）。小组派生行不可通过本接口删除。"""
    score_service.delete_individual(db, score_id, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return {"detail": "已删除并重算该周榜单"}


# ============================================================
# 目标值与权重
# ============================================================


@router.get("/targets", response_model=ScoreTargetsOut)
def get_targets(
    week_label: str | None = Query(default=None, description="留空 = 全局默认配置"),
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> ScoreTargetsOut:
    """读取目标值与权重。未单独设置的周次回落全局默认并标注「继承自全局默认」（§4.4）。"""
    data = score_service.get_targets(db, week_label)
    affected = score_service.count_entries(db, week_label) if week_label else 0
    return ScoreTargetsOut(**data, affected_entries=affected)


@router.put("/targets", response_model=ScoreTargetsOut)
def save_targets(
    payload: ScoreTargetsIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> ScoreTargetsOut:
    """保存目标值与权重。

    **权重合计不等于 100 只提示、不阻止保存**（§4.4 弱校验）：赛制中途调整时权重必然
    短暂不等于 100，强校验会把用户卡在「先凑数才能继续」的死路上。
    保存会触发受影响周次的重新算分（验收 14）。
    """
    data = score_service.save_targets(
        db,
        week_label=payload.week_label,
        items=[item.model_dump() for item in payload.items],
        actor=principal.name,
    )
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    affected = score_service.count_entries(db, payload.week_label) if payload.week_label else 0
    return ScoreTargetsOut(**data, affected_entries=affected)


# ============================================================
# 趋势与历史
# ============================================================


@router.get("/trend", response_model=ScoreTrendOut)
def get_trend(
    scope_type: str = Query(default=ScoreScope.INDIVIDUAL.value, description="individual / group"),
    weeks: int = Query(default=SCORE_TREND_DEFAULT_WEEKS, ge=2, le=26),
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> ScoreTrendOut:
    """排名趋势（§4.5）。**缺失周留空而不是插 0** —— 插 0 会被读成「第 0 名」。"""
    labels = list(reversed(score_service.recent_week_labels(weeks)))
    if scope_type == ScoreScope.GROUP.value:
        # 小组趋势同样依赖派生行，修一遍再读
        for label in labels:
            score_service.ensure_derived(db, label)
    # 组趋势会在读取路径上为每个周次写派生行（见上）；按 app/routers/__init__.py 的约定
    # 显式提交，且**整批一次**——若逐周次提交，会把一次读变成 N 次事务。
    # 个人趋势不写库，这里的提交是空操作（仍显式给出，让写-提交边界不随 scope 而变）。
    db.commit()
    rows = list(
        db.execute(
            select(ScoreWeekly).where(
                ScoreWeekly.scope_type == scope_type,
                ScoreWeekly.week_label.in_(labels),
            )
        ).scalars()
    )

    manager_names = {m.id: m.name for m in db.execute(select(Manager)).scalars()}
    group_names = {g.id: g.name for g in db.execute(select(Group)).scalars()}
    is_group = scope_type == ScoreScope.GROUP.value

    buckets: dict[int, dict] = {}
    for row in rows:
        key = row.group_id if is_group else row.manager_id
        if key is None:
            continue
        entry = buckets.setdefault(key, {"ranks": {}, "scores": {}})
        entry["ranks"][row.week_label] = row.rank_no
        entry["scores"][row.week_label] = float(row.total_score)

    # 有数据的周次不足 2 周就无法画趋势（§5.2）
    populated = {row.week_label for row in rows}
    insufficient = len(populated) < 2

    series: list[TrendSeriesOut] = []
    for key, entry in buckets.items():
        series.append(
            TrendSeriesOut(
                id=key,
                name=(group_names if is_group else manager_names).get(key, f"#{key}"),
                ranks=[entry["ranks"].get(label) for label in labels],
                scores=[entry["scores"].get(label) for label in labels],
            )
        )
    series.sort(key=lambda item: item.name)

    return ScoreTrendOut(
        scope_type=scope_type,
        week_labels=labels,
        series=series,
        insufficient=insufficient,
        message="数据不足 2 周，暂无法展示趋势" if insufficient else None,
    )


@router.get("/history", response_model=ScoreHistoryOut)
def get_history(
    week_label: str | None = Query(default=None),
    scope_type: str | None = Query(default=None),
    manager_id: int | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=PAGE_SIZE_DEFAULT, ge=1, le=PAGE_SIZE_MAX_HEAVY),
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> ScoreHistoryOut:
    """历史积分查询（§5.1）：按周次 / 范围 / 对象筛选，分页。"""
    conditions = []
    if week_label:
        conditions.append(ScoreWeekly.week_label == week_label)
    if scope_type:
        conditions.append(ScoreWeekly.scope_type == scope_type)
    if manager_id is not None:
        conditions.append(ScoreWeekly.manager_id == manager_id)

    # ⚠️ 排序末位 `rank_no.asc()` **不是唯一 tiebreaker**：`scope_type=None` 时
    # individual 与 group 行可共享同一 `rank_no` → 理论上翻页可能重复/漏行。
    # 本次按「行为不变」原样保留；修它（末位补 `ScoreWeekly.id`）属于**行为变更**，
    # 需作为独立改动并配「翻页不重不漏」的测试，不要顺手改。
    rows, total = query.paginate(
        db,
        select(ScoreWeekly).where(*conditions),
        order_by=(ScoreWeekly.week_label.desc(), ScoreWeekly.rank_no.asc()),
        page=page,
        page_size=page_size,
    )
    manager_names = {m.id: m.name for m in db.execute(select(Manager)).scalars()}
    group_names = {g.id: g.name for g in db.execute(select(Group)).scalars()}

    return ScoreHistoryOut(
        items=[
            ScoreHistoryRow(
                id=row.id,
                week_label=row.week_label,
                period_start=row.period_start,
                period_end=row.period_end,
                scope_type=row.scope_type,
                calc_mode=row.calc_mode,
                manager_id=row.manager_id,
                manager_name=manager_names.get(row.manager_id) if row.manager_id else None,
                group_id=row.group_id,
                group_name=group_names.get(row.group_id) if row.group_id else None,
                total_score=float(row.total_score),
                rank_no=row.rank_no,
                created_at=row.created_at,
                updated_at=row.updated_at,
            )
            for row in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


# ============================================================
# 元信息（供界面渲染说明性文案，避免前端硬编码规则）
# ============================================================


@router.get("/rules")
def get_rules() -> dict:
    """积分规则元信息。

    前端需要的规则文案（周界说明、加成上限、理论区间、派生说明）集中从这里取，
    不在界面里硬编码 —— 规则改了只改后端一处。
    """
    return {
        "period_rules": {
            PeriodRule.STANDARD.value: "上周五 ~ 本周四",
            PeriodRule.N_STANDARD.value: "上周四 ~ 本周三（N标品数据出数晚一天）",
        },
        "bonus_cap_default_pct": DEFAULT_BONUS_CAP_PCT,
        "expected_total_weight": EXPECTED_TOTAL_WEIGHT,
        "score_total_max": SCORE_TOTAL_MAX,
        "derived_notice": "小组榜由成员个人积分汇总派生，不可独立录入或编辑",
        "negative_notice": "周完成量允许为负；负进度该项得 0 分（不会产生负分）",
        "caliber_notice": "双基发展积分取自 CDAP（按划小），其余 8 项取自 DATADIY（按揽装）；口径不同不可混算",
    }
