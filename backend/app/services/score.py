"""积分跟进服务（M5）。

对应 `m5-score.md` §2.3 / §2.6 / §2.7 / §4.1–§4.5。**这是 M5 的全部业务规则落点**，
前端只做展示预览（§4.1 关键约束：得分与排名一律由服务端计算，不信任前端值）。

## 七处关键判断

1. **周界按「锚定周四」推导，不按 ISO 自然周**（§2.3）。PK 赛周不是自然周：
   标准 = 上周五 ~ 本周四，N标品 = 上周四 ~ 本周三（早一天）。
   推导方式：先求该周的**周四**（`date.fromisocalendar(year, week, 4)`），
   标准周界 = [周四-6, 周四]，N标品 = [周四-7, 周四-1]。
   这样「YYYY-WNN」这个标签天然以**结束日（周四）所在周**为归属，不会跨年错位。

2. **算分用 `clamp(P, 0, 1)` 而不是 `min(P, 1)`**（§2.6 修正 ①）。
   `min(P,1)` 在 `P<0` 时等于 `P`（负数）→ 会算出**负分**，既与真实规则
   「如周对标为负数，该项得分为 0」冲突，又构成双重扣分（业务下滑已经在完成量上体现了，
   再扣总分是第二次惩罚）。

3. **总得分 = 各子项「已四舍五入」得分之和**。先各自 round(2) 再累加，
   这样界面上逐项相加必然等于合计 —— 否则用户按行加会差 0.01，进而怀疑算错了。

4. **目标值 ≤ 0 时该子项得 0 且标记「未设置」**（§2.6 修正 ②），不报错、不除以零。

5. **排名 = 标准竞赛排名**（1,2,2,4）：同分共享名次，下一名跳号（§2.7）。
   「上周 / 上上周排名」**不存储**，按相邻周记录派生 —— 冗余列在相邻周被删改时
   会变脏且无法自动修复。

6. **小组行一律 `derived`，由成员汇总**（§4.2）。未录入成员**按 0 计而不是跳过**：
   跳过会让小组分虚高（分母变小），按 0 计才反映「本周这个人没产出」的真实状态；
   同时记下 `missing_members` 供界面标注。

7. **成员归属变更后，历史周按当前归属重算**（§6）。小组榜的定义是
   「**当前**小组成员在该周的总分」；冻结历史归属会让同一小组在不同周有不同成员构成，
   榜单无法比较。真实模板是公式引用，成员一调即全量重算，本模块与之保持一致。
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.enums import (
    DEFAULT_BONUS_CAP_PCT,
    EXPECTED_TOTAL_WEIGHT,
    SCORE_BOARD_PERIOD_RULE,
    SCORE_DECIMALS,
    PeriodRule,
    ScoreCalcMode,
    ScoreScope,
)
from app.errors import BusinessError, NotFoundError
from app.models.mixins import now
from app.models.org import Group, Manager
from app.models.score import ScoreItem, ScoreMetric, ScoreTarget, ScoreWeekly
from app.services.audit import record_audit

logger = logging.getLogger(__name__)

#: 一分 = 2 位小数的量化单位（Decimal 用，避免二进制浮点的 0.005 误差）
_Q2 = Decimal("0.01")


def _q2(value: float | Decimal) -> Decimal:
    """四舍五入到 2 位小数（**银行家舍入的反面**：用 ROUND_HALF_UP）。

    这里刻意不用 Python 默认的 ROUND_HALF_EVEN：积分是要跟人对账的数字，
    `22.005 → 22.00`（银行家舍入）会让用户算出 22.01 而认为系统错了。
    业务取整一律「四舍五入」。
    """
    return Decimal(str(value)).quantize(_Q2, rounding=ROUND_HALF_UP)


# ============================================================
# 周次与周界（纯函数，便于单测）
# ============================================================


def week_anchor_thursday(year: int, week: int) -> date:
    """取某 ISO 周的周四 —— 周界推导的锚点。

    为什么锚在周四：标准周界的**结束日**就是周四（上周五 ~ 本周四）。
    以结束日作为归属，`YYYY-WNN` 的语义就是「这周的 PK 赛周」，
    不会出现「周五录入时算到上一周」这类跨年/跨周的错位。
    """
    try:
        return date.fromisocalendar(year, week, 4)
    except ValueError as exc:
        # 请求了不存在的周（如某年的第 53 周、或 week=0/54）
        raise BusinessError(f"周次不存在：{year}-W{week:02d}", field="week_label") from exc


def period_for(week_label: str, rule: str) -> tuple[date, date]:
    """按周界规则求 `week_label` 对应的取数区间。

    返回 `(period_start, period_end)`，闭区间。两类规则（§2.3）：

    - `standard`  → [周四-6, 周四]   = 上周五 ~ 本周四
    - `n_standard` → [周四-7, 周四-1] = 上周四 ~ 本周三

    `week_label` 非法（非 `YYYY-WNN` 且没有人工指定区间）时抛 400 ——
    自定义标签（如「PK赛第 3 周」）无法推导区间，必须由调用方显式传日期。
    """
    year, week = parse_week_label(week_label)
    anchor = week_anchor_thursday(year, week)
    if rule == PeriodRule.N_STANDARD.value:
        return anchor - timedelta(days=7), anchor - timedelta(days=1)
    return anchor - timedelta(days=6), anchor


def parse_week_label(week_label: str) -> tuple[int, int]:
    """解析 `YYYY-WNN`（兼容 `YYYYWNN` / `YYYY-WN`）。失败抛 400。"""
    raw = (week_label or "").strip().upper().replace("-W", "W")
    if "W" not in raw:
        raise BusinessError(
            f"周次格式无法解析：{week_label!r}。请用 YYYY-WNN（如 2026-W36）；"
            "自定义标签需显式指定取数区间。",
            field="week_label",
        )
    year_part, _, week_part = raw.partition("W")
    if not (year_part.isdigit() and week_part.isdigit()):
        raise BusinessError(
            f"周次格式无法解析：{week_label!r}。请用 YYYY-WNN（如 2026-W36）。",
            field="week_label",
        )
    return int(year_part), int(week_part)


def week_label_of(day: date) -> str:
    """某一天所属的 PK 赛周标签（`YYYY-WNN`）。

    归属规则与 `week_anchor_thursday` 对齐：先求该天所在 PK 赛周的**周四**，再用它的
    ISO 周作为标签。注意周五/周六/周日已经进入下一周（新周期从周五开始），
    所以不能直接对 `day` 取 `isocalendar()`。
    """
    weekday = day.weekday()  # 周一=0 … 周日=6
    if weekday <= 3:  # 周一 ~ 周四：本周四就是本周期结束日
        anchor = day + timedelta(days=3 - weekday)
    else:  # 周五 ~ 周日：下一个周四才是本周期结束日
        anchor = day + timedelta(days=10 - weekday)
    iso_year, iso_week, _ = anchor.isocalendar()
    return f"{iso_year}-W{iso_week:02d}"


def current_week_label(*, today: date | None = None) -> str:
    """当前 PK 赛周（用于「不可选未来周」的上限）。"""
    return week_label_of(today or date.today())


def recent_week_labels(count: int, *, today: date | None = None) -> list[str]:
    """最近 `count` 个 PK 赛周，由近及远（含当前周）。

    跨年时直接改用「锚点周四往前推 7×n 天再求标签」—— 手动对周数做减法要额外处理
    「第 1 周往前是上一年的第 52/53 周」，而按日期推进天然正确。
    """
    ref = today or date.today()
    labels: list[str] = []
    year, week = parse_week_label(current_week_label(today=ref))
    anchor = week_anchor_thursday(year, week)
    for back in range(count):
        labels.append(week_label_of(anchor - timedelta(days=7 * back)))
    return labels


# ============================================================
# 算分（§2.6）
# ============================================================


def compute_item_score(
    *, weekly_complete: float, target_value: float | None, weight: float, bonus_cap_pct: float
) -> tuple[Decimal, Decimal | None, bool]:
    """计算单个子项得分。

    返回 `(得分, 周进度, 目标值是否未设置)`。公式见 §2.6：

    ```
    进度 P = C / T
    基础分 = clamp(P, 0, 1) × W
    加成   = W × clamp(P - 1, 0, 上限/100)
    得分   = 基础分 + 加成
    ```

    三处必须守住的语义：
    - `P < 0` → 基础分 0（**不是负分**）；加成也为 0（`P-1` 更负）。
    - `T` 为 0 或空 → 得分 0、进度为空、标记「目标值未设置」，**不报错**。
    - 加成封顶：`P=150%` 与 `P=120%` 都是满加成（上限 20%）。
    """
    if target_value is None or float(target_value) <= 0:
        return _q2(0), None, True

    target = Decimal(str(target_value))
    complete = Decimal(str(weekly_complete))
    weight_dec = Decimal(str(weight))

    progress = complete / target

    # 基础分：clamp(进度, 0, 1)
    base_ratio = min(max(progress, Decimal(0)), Decimal(1))
    base = weight_dec * base_ratio

    # 超额加成：clamp(进度 - 1, 0, 上限)
    cap_ratio = Decimal(str(bonus_cap_pct)) / Decimal(100)
    bonus_ratio = min(max(progress - Decimal(1), Decimal(0)), cap_ratio)
    bonus = weight_dec * bonus_ratio

    return _q2(base + bonus), progress.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP), False


def assign_ranks(scores: list[tuple[Any, Decimal]]) -> dict[Any, int]:
    """标准竞赛排名（1,2,2,4）：同分共享名次并跳号（§2.7）。

    输入 `[(键, 总得分)]`，返回 `{键: 名次}`。实现要点：名次等于「该对象在降序序列中的
    序号」，而序号只在得分与**前一名不同**时前进 —— 于是同分天然并列、下一名天然跳号。
    """
    ordered = sorted(scores, key=lambda pair: pair[1], reverse=True)
    result: dict[Any, int] = {}
    previous_score: Decimal | None = None
    previous_rank = 0
    for index, (key, score) in enumerate(ordered, start=1):
        if previous_score is not None and score == previous_score:
            result[key] = previous_rank
            continue
        result[key] = index
        previous_rank = index
        previous_score = score
    return result


# ============================================================
# 维度与目标值读取
# ============================================================


def list_metrics(db: Session, *, include_inactive: bool = False) -> list[ScoreMetric]:
    stmt = select(ScoreMetric).order_by(ScoreMetric.sort_order, ScoreMetric.id)
    if not include_inactive:
        stmt = stmt.where(ScoreMetric.is_active.is_(True))
    return list(db.execute(stmt).scalars())


def metric_map(db: Session) -> dict[str, ScoreMetric]:
    return {metric.metric_key: metric for metric in list_metrics(db)}


def resolve_config(db: Session, week_label: str) -> dict[str, dict[str, float]]:
    """解析某周的「权重 / 目标值 / 加成上限」，按子项返回。

    两级取值：**周级覆盖优先，缺项回落全局默认，再缺回落 `score_metrics.default_weight`**
    （§2.5 / §4.4）。逐字段回落而不是整行回落 —— 用户可能只想覆盖目标值而保留权重，
    整行回落会让「只改了目标值」意外把权重也重置回默认。
    """
    metrics = list_metrics(db)
    overrides: dict[str, ScoreTarget] = {}
    rows = db.execute(
        select(ScoreTarget).where(
            (ScoreTarget.week_label == week_label) | (ScoreTarget.week_label.is_(None))
        )
    ).scalars()
    global_rows: dict[str, ScoreTarget] = {}
    for row in rows:
        if row.week_label == week_label:
            overrides[row.metric_key] = row
        elif row.week_label is None:
            global_rows[row.metric_key] = row

    config: dict[str, dict[str, float]] = {}
    for metric in metrics:
        week_row = overrides.get(metric.metric_key)
        default_row = global_rows.get(metric.metric_key)

        weight = _first_not_none(
            week_row.weight if week_row else None,
            default_row.weight if default_row else None,
            metric.default_weight,
        )
        target = _first_not_none(
            week_row.target_value if week_row else None,
            default_row.target_value if default_row else None,
        )
        cap = _first_not_none(
            week_row.bonus_cap_pct if week_row else None,
            default_row.bonus_cap_pct if default_row else None,
            DEFAULT_BONUS_CAP_PCT,
        )
        config[metric.metric_key] = {
            "weight": float(weight),
            "target_value": None if target is None else float(target),
            "bonus_cap_pct": float(cap),
        }
    return config


def _first_not_none(*values: Any) -> Any:
    """取第一个非 None 的值。注意**不把 0 当作缺失** —— 目标值 0 是合法且有语义的
    （表示「未设置」），用 `or` 连锁会把它跳过。"""
    for value in values:
        if value is not None:
            return value
    return None


def total_weight_of(config: dict[str, dict[str, float]]) -> float:
    """权重合计。界面据此决定是否显示「建议保持 100 分」的黄条（§4.4 弱校验）。"""
    return round(sum(item["weight"] for item in config.values()), 2)


def weight_warning(config: dict[str, dict[str, float]]) -> str | None:
    """权重合计偏离 100 时的提示文案；正常返回 None。"""
    total = total_weight_of(config)
    if abs(total - EXPECTED_TOTAL_WEIGHT) < 0.01:
        return None
    return f"权重合计为 {total:g} 分，建议保持 {EXPECTED_TOTAL_WEIGHT:g} 分"


# ============================================================
# 写入口：录入 / 编辑个人积分（§4.1）
# ============================================================


def upsert_individual(
    db: Session,
    *,
    week_label: str,
    manager_id: int,
    items: list[dict[str, Any]],
    remark: str | None = None,
    actor: str,
) -> ScoreWeekly:
    """录入或覆盖某经理某周的积分（**自动识别新增/编辑**，§6 异常表）。

    `items` 元素：`{metric_key, weekly_complete, period_start?, period_end?}`。
    只提交的维度会被写入；未提交的维度**按 0 计**（不是保留旧值）——
    表单一次提交就是该周的完整状态，保留旧值会让「清空某个数字」变得不可能。
    """
    if week_label > current_week_label():
        raise BusinessError(
            f"不可录入未来周次（当前为 {current_week_label()}）", field="week_label"
        )

    manager = db.get(Manager, manager_id)
    if manager is None:
        raise NotFoundError("客户经理不存在", field="manager_id")

    config = resolve_config(db, week_label)
    if not config:
        raise BusinessError("尚未配置积分维度，请先导入 score_metrics 种子数据")

    board_start, board_end = period_for(week_label, SCORE_BOARD_PERIOD_RULE.value)
    submitted = {item["metric_key"]: item for item in items}

    score = _find_individual(db, week_label, manager_id)
    created = score is None
    if score is None:
        score = ScoreWeekly(
            week_label=week_label,
            period_start=board_start,
            period_end=board_end,
            scope_type=ScoreScope.INDIVIDUAL.value,
            calc_mode=ScoreCalcMode.MANUAL.value,
            manager_id=manager_id,
            total_score=_q2(0),
            rank_no=0,
        )
        db.add(score)
        db.flush()
    else:
        score.period_start = board_start
        score.period_end = board_end
        score.remark = remark

    total = Decimal(0)
    existing_items = {item.metric_key: item for item in score.items}

    metrics = metric_map(db)
    for metric_key, cfg in config.items():
        metric = metrics.get(metric_key)
        if metric is None:
            continue

        payload = submitted.get(metric_key)
        complete = float(payload["weekly_complete"]) if payload else 0.0

        # 取数区间：优先用提交值（人工修正），否则按该子项自己的周界规则预填（§2.3）
        default_start, default_end = period_for(week_label, metric.period_rule)
        item_start = _parse_date(payload.get("period_start")) if payload else None
        item_end = _parse_date(payload.get("period_end")) if payload else None
        item_start = item_start or default_start
        item_end = item_end or default_end
        if item_end < item_start:
            raise BusinessError("结束日期不可早于开始日期", field="period_end")

        value, progress, target_missing = compute_item_score(
            weekly_complete=complete,
            target_value=cfg["target_value"],
            weight=cfg["weight"],
            bonus_cap_pct=cfg["bonus_cap_pct"],
        )
        if target_missing:
            # 目标值未设置不是错误，但必须留痕 —— 否则"为什么这项是 0 分"无从解释
            logger.info("子项目标值未设置，得分按 0 计：%s/%s", week_label, metric_key)

        item = existing_items.get(metric_key)
        if item is None:
            # ⚠️ 必须经**关系**追加，不能只 `db.add(ScoreItem(score_id=...))`。
            # 新建对象的集合在 SQLAlchemy 里已被初始化为「已加载的空集合」，
            # 光把子行 add 进会话不会让 `score.items` 看到它们 —— 于是响应里明细为空，
            # 而库里其实有数据（症状是"保存成功但页面没数字"，极难定位）。
            item = ScoreItem(metric_key=metric_key)
            score.items.append(item)
        item.weekly_complete = _q2(complete)
        item.weekly_progress = progress
        item.score = value
        item.period_start = item_start
        item.period_end = item_end
        item.weight_snapshot = _q2(cfg["weight"])
        item.target_snapshot = None if cfg["target_value"] is None else _q2(cfg["target_value"])

        total += value

    score.total_score = total
    db.flush()

    record_audit(
        db=db,
        actor=actor,
        action="score_upsert",
        entity_type="score_weekly",
        entity_id=score.id,
        after={
            "week_label": week_label,
            "manager_id": manager_id,
            "total_score": str(score.total_score),
            "created": created,
        },
    )

    recalc_week(db, week_label)
    return score


def delete_individual(db: Session, score_id: int, *, actor: str) -> None:
    """删除某条个人积分记录，并重算该周榜单（§5.1 副作用）。"""
    score = db.get(ScoreWeekly, score_id)
    if score is None:
        raise NotFoundError("积分记录不存在")
    if score.calc_mode == ScoreCalcMode.DERIVED.value:
        # 派生行不可直接删 —— 它由成员记录的存在性决定（§4.2「小组行不做删除」）
        raise BusinessError(
            "小组积分为成员汇总的派生结果，不可直接删除；请调整成员的个人积分。",
            field="score_id",
        )

    week_label = score.week_label
    detail = {"manager_id": score.manager_id, "total_score": str(score.total_score)}
    db.delete(score)
    db.flush()

    record_audit(
        db=db,
        actor=actor,
        action="score_delete",
        entity_type="score_weekly",
        entity_id=score_id,
        before=detail,
    )
    recalc_week(db, week_label)


# ============================================================
# 小组汇总（§4.2）
# ============================================================


def recalc_week(db: Session, week_label: str) -> None:
    """重算某周的**小组派生行**与**两榜排名**。

    调用时机：任何个人积分写入/删除之后，以及目标值变更之后（§4.1 / §4.2 流程图）。
    **顺序必须是「先汇总小组，再排名」**：小组行参与小组榜排名，先排名会用到旧的组内汇总。
    """
    ensure_derived(db, week_label)
    _assign_individual_ranks(db, week_label)
    db.flush()


def _rebuild_group_rows(db: Session, week_label: str) -> None:
    """按当前成员归属重建该周的小组派生行。

    **用 upsert + 清理失效行，而不是「全删再全插」**。两者语义等价，但后者会让小组行的
    `id` 每次重算都变 —— 而重算会在读取路径上发生（见 `ensure_derived`），
    于是一次普通的页面刷新就会让所有小组行的 id 全部改变。id 稳定才能让前端
    拿它当 key、也才能让「这条小组行」在日志与审计里被指认。

    三件事按序做：
    1. 该周有成员记录的组 → upsert（不存在则建）；
    2. 该周**没有**任何成员记录的组 → 删除其行（§4.2：全部成员记录被删除时小组行同步删除）；
    3. 明细项整组替换（子项集合可能因配置变更而增减，逐项 upsert 反而更容易漏）。
    """
    dates = db.execute(
        select(ScoreWeekly.period_start, ScoreWeekly.period_end)
        .where(
            ScoreWeekly.week_label == week_label,
            ScoreWeekly.scope_type == ScoreScope.INDIVIDUAL.value,
        )
        .limit(1)
    ).first()
    board_start, board_end = (
        (dates[0], dates[1])
        if dates is not None
        else period_for(week_label, SCORE_BOARD_PERIOD_RULE.value)
    )

    managers = list(db.execute(select(Manager)).scalars())
    groups = list(db.execute(select(Group)).scalars())

    individuals = {
        row.manager_id: row
        for row in db.execute(
            select(ScoreWeekly).where(
                ScoreWeekly.week_label == week_label,
                ScoreWeekly.scope_type == ScoreScope.INDIVIDUAL.value,
            )
        ).scalars()
    }
    existing_group_rows = {
        row.group_id: row
        for row in db.execute(
            select(ScoreWeekly).where(
                ScoreWeekly.week_label == week_label,
                ScoreWeekly.scope_type == ScoreScope.GROUP.value,
            )
        ).scalars()
    }

    # 成员全部未录入的组：本周该组无产出。**不建行** —— 建一排 0 分幽灵行会让
    # 「哪几组真正参与了」变得看不出来，而榜单的语义是「本周有数据的组之间 PK」。
    active_group_ids: set[int] = set()

    for group in groups:
        members = [manager for manager in managers if manager.group_id == group.id]
        if not members or not any(member.id in individuals for member in members):
            continue
        active_group_ids.add(group.id)

        total = Decimal(0)
        item_totals: dict[str, Decimal] = {}
        period_pair: tuple[date | None, date | None] = (board_start, board_end)
        for member in members:
            row = individuals.get(member.id)
            if row is None:
                continue
            total += row.total_score
            for item in row.items:
                item_totals[item.metric_key] = item_totals.get(item.metric_key, Decimal(0)) + item.score
            period_pair = (row.period_start, row.period_end)

        group_row = existing_group_rows.get(group.id)
        if group_row is None:
            group_row = ScoreWeekly(
                week_label=week_label,
                scope_type=ScoreScope.GROUP.value,
                calc_mode=ScoreCalcMode.DERIVED.value,
                group_id=group.id,
                rank_no=0,
            )
            db.add(group_row)
        group_row.period_start = period_pair[0] or board_start
        group_row.period_end = period_pair[1] or board_end
        group_row.total_score = _q2(total)
        group_row.missing_members = sum(1 for member in members if member.id not in individuals)
        db.flush()

        db.execute(delete(ScoreItem).where(ScoreItem.score_id == group_row.id))
        for metric_key, value in item_totals.items():
            db.add(
                ScoreItem(
                    score_id=group_row.id,
                    metric_key=metric_key,
                    weekly_complete=_q2(0),  # 小组不录完成量，只有得分汇总
                    score=_q2(value),
                )
            )

    # 清理：不再符合条件的组（成员全被删/全部调走）要撤掉行
    for group_id, group_row in existing_group_rows.items():
        if group_id not in active_group_ids:
            db.delete(group_row)

    db.flush()


def ensure_derived(db: Session, week_label: str) -> None:
    """**读取路径上的派生行修复**（§6 验收 18）。

    为什么读取时也要重建：小组榜的定义是「**当前**成员在该周的总分」。
    而成员归属可能被工作台之外的路径改掉 —— 种子脚本、运维直接改库、或将来加入的
    组织管理界面。若只在「写入个人积分」时重算，一次归属调整会让所有历史周的小组榜
    停留在旧成员构成上，且**没有任何提示**。

    代价是读取也会写库。这里接受这个代价，理由有三：
    ① 派生行不含任何人工数据，重建永远安全且幂等；
    ② 量级极小（组成员 × 周次，本团队是 2 组 × N 周）；
    ③ 换来的是「小组榜永远按当前归属自洽」这个强不变量 —— 比省几次写入重要得多。

    `recalc_week` 里也会调它：写入后必须立刻重算，不能让看的人等到下次读取。
    """
    _rebuild_group_rows(db, week_label)
    _assign_group_ranks(db, week_label)
    db.flush()


def _assign_individual_ranks(db: Session, week_label: str) -> None:
    rows = list(
        db.execute(
            select(ScoreWeekly).where(
                ScoreWeekly.week_label == week_label,
                ScoreWeekly.scope_type == ScoreScope.INDIVIDUAL.value,
            )
        ).scalars()
    )
    ranks = assign_ranks([(row.id, Decimal(row.total_score)) for row in rows])
    for row in rows:
        row.rank_no = ranks.get(row.id, 0)


def _assign_group_ranks(db: Session, week_label: str) -> None:
    rows = list(
        db.execute(
            select(ScoreWeekly).where(
                ScoreWeekly.week_label == week_label,
                ScoreWeekly.scope_type == ScoreScope.GROUP.value,
            )
        ).scalars()
    )
    ranks = assign_ranks([(row.id, Decimal(row.total_score)) for row in rows])
    for row in rows:
        row.rank_no = ranks.get(row.id, 0)


# ============================================================
# 读取面
# ============================================================


def _find_individual(db: Session, week_label: str, manager_id: int) -> ScoreWeekly | None:
    return db.execute(
        select(ScoreWeekly).where(
            ScoreWeekly.week_label == week_label,
            ScoreWeekly.scope_type == ScoreScope.INDIVIDUAL.value,
            ScoreWeekly.manager_id == manager_id,
        )
    ).scalar_one_or_none()


def get_individual_entry(db: Session, week_label: str, manager_id: int) -> ScoreWeekly | None:
    """录入页回显用。**返回 None 而不是抛 404**：没有记录就是"新增模式"，不是错误（§4.1）。"""
    return _find_individual(db, week_label, manager_id)


def rank_history(db: Session, *, week_label: str, scope_type: str, target_id: int) -> dict[str, Any]:
    """派生「本周 / 上周 / 上上周」名次与变化（§2.7）。

    不存储冗余列，按相邻周查。正数为退步、负数为进步（名次数字越小越好）；
    上周无记录时返回 `change=None`，界面显示「新增」。
    """
    labels = previous_week_labels(week_label, 2)

    def _rank(target_week: str) -> int | None:
        stmt = select(ScoreWeekly.rank_no).where(
            ScoreWeekly.week_label == target_week,
            ScoreWeekly.scope_type == scope_type,
        )
        stmt = stmt.where(
            ScoreWeekly.manager_id == target_id
            if scope_type == ScoreScope.INDIVIDUAL.value
            else ScoreWeekly.group_id == target_id
        )
        return db.execute(stmt).scalar_one_or_none()

    current = _rank(week_label)
    last = _rank(labels[0]) if len(labels) > 0 else None
    before_last = _rank(labels[1]) if len(labels) > 1 else None

    return {
        "current_rank": current,
        "last_week_rank": last,
        "before_last_week_rank": before_last,
        # 正数 = 名次数字变大 = 退步；负数 = 进步。界面用 ↑↓ 表达
        "rank_change": None if (current is None or last is None) else current - last,
        "is_new": last is None,
    }


def previous_week_labels(week_label: str, count: int) -> list[str]:
    """该周之前 `count` 个 PK 赛周标签，由近及远。"""
    year, week = parse_week_label(week_label)
    anchor = week_anchor_thursday(year, week)
    return [week_label_of(anchor - timedelta(days=7 * (index + 1))) for index in range(count)]


def week_options(db: Session, *, count: int = 12) -> list[str]:
    """可选周次（最近 N 周）∪ 库中已有记录的周次。

    并上库中周次是为了让**历史周仍然可选** —— 只看「最近 N 周」的话，
    更早的赛季数据会变得无法查询（§5.2 要求「按周次查询历史」）。
    """
    labels = set(recent_week_labels(count))
    labels |= set(db.execute(select(ScoreWeekly.week_label).distinct()).scalars())
    return sorted(labels, reverse=True)


# ============================================================
# 目标值维护（§4.4）
# ============================================================


def get_targets(db: Session, week_label: str | None) -> dict[str, Any]:
    """读取某周（或全局默认）的目标值配置。缺失时回落全局默认并标注。"""
    key = week_label
    config = resolve_config(db, key or current_week_label())

    rows = list(
        db.execute(
            select(ScoreTarget).where(
                ScoreTarget.week_label.is_(None) if key is None else ScoreTarget.week_label == key
            )
        ).scalars()
    )
    overridden = {row.metric_key for row in rows}
    metrics = list_metrics(db)

    # 该周是否**真的**有独立配置：没有则全部标记「继承自全局默认」（§4.4）
    has_week_config = bool(overridden) if key is not None else True
    week_targets = {
        row.metric_key: row
        for row in db.execute(
            select(ScoreTarget).where(ScoreTarget.week_label == key)
        ).scalars()
    }

    return {
        "week_label": key,
        "metrics": [
            {
                "metric_key": metric.metric_key,
                "category": metric.category,
                "sub_category": metric.sub_category,
                "period_rule": metric.period_rule,
                "data_source": metric.data_source,
                "caliber": metric.caliber,
                "weight": config[metric.metric_key]["weight"],
                "target_value": config[metric.metric_key]["target_value"],
                "bonus_cap_pct": config[metric.metric_key]["bonus_cap_pct"],
                "is_inherited": (metric.metric_key not in week_targets)
                if key is not None
                else False,
            }
            for metric in metrics
        ],
        "total_weight": total_weight_of(config),
        "weight_warning": weight_warning(config),
        "has_week_config": has_week_config,
    }


def save_targets(
    db: Session, *, week_label: str | None, items: list[dict[str, Any]], actor: str
) -> dict[str, Any]:
    """保存目标值与权重。**权重合计不做强校验**（§4.4），只提示不阻止。"""
    for item in items:
        if item.get("target_value") is not None and float(item["target_value"]) < 0:
            raise BusinessError("目标值不可为负", field="target_value")
        if item.get("bonus_cap_pct") is not None and float(item["bonus_cap_pct"]) < 0:
            raise BusinessError("加成上限不可为负", field="bonus_cap_pct")
        if item.get("weight") is not None and float(item["weight"]) < 0:
            raise BusinessError("权重不可为负", field="weight")

    metrics = metric_map(db)
    for item in items:
        metric_key = item["metric_key"]
        if metric_key not in metrics:
            raise BusinessError(f"未知的积分子项：{metric_key}", field="metric_key")

        row = db.execute(
            select(ScoreTarget).where(
                ScoreTarget.metric_key == metric_key,
                ScoreTarget.week_label.is_(None)
                if week_label is None
                else ScoreTarget.week_label == week_label,
            )
        ).scalar_one_or_none()

        if row is None:
            row = ScoreTarget(week_label=week_label, metric_key=metric_key)
            db.add(row)

        if "weight" in item:
            row.weight = None if item["weight"] is None else _q2(item["weight"])
        if "target_value" in item:
            row.target_value = None if item["target_value"] is None else _q2(item["target_value"])
        if "bonus_cap_pct" in item:
            row.bonus_cap_pct = (
                None if item["bonus_cap_pct"] is None else _q2(item["bonus_cap_pct"])
            )
    db.flush()

    record_audit(
        db=db,
        actor=actor,
        action="score_targets_save",
        entity_type="score_targets",
        entity_id=week_label or "default",
        after={"week_label": week_label, "metrics": [item["metric_key"] for item in items]},
    )

    # 目标值影响算分 → 该周已有记录必须重算（§4.4 流程图末尾）。
    # 全局默认变更会影响**所有**没有周级覆盖的周，故全量重算 —— 这是低频运维动作。
    # ⚠️ 顺序不能颠倒：`recalc_week` 会依据**个人行当前的总分**重建小组行。
    # 若先 recalc 再 `_recompute_items`，小组分用的就是改动前的个人分 ——
    # 表现为「个人榜更新了、小组榜还是旧的」，而两者在同一屏上，用户会以为系统坏了。
    if week_label is not None:
        _recompute_items(db, week_label)
        recalc_week(db, week_label)
    else:
        labels = list(db.execute(select(ScoreWeekly.week_label).distinct()).scalars())
        for label in labels:
            _recompute_items(db, label)
            recalc_week(db, label)

    return get_targets(db, week_label)


def _recompute_items(db: Session, week_label: str) -> None:
    """按当前配置重算某周全部**个人**行的子项得分与总分（目标值/权重变更后调用）。

    只重算 `manual` 行：派生行的值来自成员汇总，会在 `recalc_week` 里随之重建。
    """
    config = resolve_config(db, week_label)
    rows = list(
        db.execute(
            select(ScoreWeekly).where(
                ScoreWeekly.week_label == week_label,
                ScoreWeekly.scope_type == ScoreScope.INDIVIDUAL.value,
            )
        ).scalars()
    )
    for row in rows:
        total = Decimal(0)
        for item in row.items:
            cfg = config.get(item.metric_key)
            if cfg is None:
                continue
            # 重算时优先用**记录上保存的取数区间**，避免人工修正被覆盖
            value, progress, _ = compute_item_score(
                weekly_complete=float(item.weekly_complete),
                target_value=cfg["target_value"],
                weight=cfg["weight"],
                bonus_cap_pct=cfg["bonus_cap_pct"],
            )
            item.score = value
            item.weekly_progress = progress
            item.weight_snapshot = _q2(cfg["weight"])
            item.target_snapshot = None if cfg["target_value"] is None else _q2(cfg["target_value"])
            total += value
        row.total_score = total
    db.flush()


def _parse_date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    if isinstance(value, datetime):
        return value.date()
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise BusinessError(f"日期格式无法解析：{value!r}", field="period_start") from exc


def count_entries(db: Session, week_label: str) -> int:
    """某周的个人记录条数（用于目标值页的「将触发重算 N 条」提示，§4.4）。"""
    return int(
        db.execute(
            select(func.count(ScoreWeekly.id)).where(
                ScoreWeekly.week_label == week_label,
                ScoreWeekly.scope_type == ScoreScope.INDIVIDUAL.value,
            )
        ).scalar_one()
    )


def db_now() -> datetime:
    """暴露 `now()` 给路由层（保持时间口径单一来源）。"""
    return now()
