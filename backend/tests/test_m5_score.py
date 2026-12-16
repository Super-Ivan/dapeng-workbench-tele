"""积分跟进（M5）的规则级与接口级测试。

对应 `m5-score.md` §8 的 18 条验收标准。五组最值得留意的守卫：

1. **负进度得 0 分**（验收 3/4）。这是 V1.0 的**真实缺陷**：`min(P,1)×W` 在 `P<0` 时
   等于 `P`（负数）→ 算出负分，既与真实规则「周对标为负数，该项得分为 0」冲突，
   又构成双重扣分。测试用真实数据 `-41.8` 把 `clamp(P,0,1)` 钉住。
2. **周完成量允许为负**（验收 4）。V1.0 的 `ge=0` 会让真实数据**无法录入**。
   这里断言负值能正常保存 —— 那条校验一旦被"好心"加回来，测试立刻红。
3. **小组榜是派生**（验收 5/6/7/12/18）。断言「小组分 = Σ 成员分」「未录入按 0 计」，
   并断言**不存在**任何直接编辑小组行的接口。
4. **并列名次跳号**（验收 9）。1,2,2,4 而不是 1,2,2,3。
5. **两条周界相差一天**（验收 11）。N标品早一天是业务事实，写错会让用户按错误区间取数。
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.enums import SCORE_BOARD_PERIOD_RULE, PeriodRule
from app.services.score import (
    assign_ranks,
    compute_item_score,
    current_week_label,
    period_for,
    recent_week_labels,
    week_label_of,
)
from tests.conftest import TEST_PASSWORD

#: 固定用「上一个完整 PK 赛周」，避免测试在周中/周末边界上抖动
WEEK = recent_week_labels(2)[1]
PREV_WEEK = recent_week_labels(3)[2]


def _login_headers(client) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"password": TEST_PASSWORD})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _metrics_of(api, week: str) -> dict[str, dict]:
    resp = api.get("/api/scores/targets", params={"week_label": week})
    assert resp.status_code == 200, resp.text
    return {row["metric_key"]: row for row in resp.json()["metrics"]}


def _set_target(api, metric_key: str, *, weight: float, target: float, cap: float = 20):
    resp = api.put(
        "/api/scores/targets",
        json={
            "week_label": WEEK,
            "items": [
                {
                    "metric_key": metric_key,
                    "weight": weight,
                    "target_value": target,
                    "bonus_cap_pct": cap,
                }
            ],
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _submit(api, manager_id: int, items: dict[str, float], week: str = WEEK):
    return api.post(
        "/api/scores/entries",
        json={
            "week_label": week,
            "manager_id": manager_id,
            "items": [
                {"metric_key": key, "weekly_complete": value} for key, value in items.items()
            ],
        },
    )


# ============================================================
# 纯函数：算分（验收 1/2/3/13）
# ============================================================


@pytest.mark.parametrize(
    ("complete", "expected"),
    [
        (-50, "0.00"),
        (0, "0.00"),
        (50, "10.00"),
        (100, "20.00"),
        (110, "22.00"),
        (120, "24.00"),
        (150, "24.00"),
    ],
)
def test_score_examples_match_prd_table(complete: float, expected: str) -> None:
    """§2.6 的算例表逐行对齐（权重 20 / 目标 100 / 上限 20%）。"""
    score, _, _ = compute_item_score(
        weekly_complete=complete, target_value=100, weight=20, bonus_cap_pct=20
    )
    assert str(score) == expected


def test_negative_complete_never_produces_negative_score() -> None:
    """验收 3/4：负进度得 0 分。

    真实数据中的 -41.8 是最关键的用例 —— V1.0 的 `min(P,1)×W` 会在这里算出 -8.36。
    """
    score, progress, _ = compute_item_score(
        weekly_complete=-41.8, target_value=100, weight=20, bonus_cap_pct=20
    )
    assert score == Decimal("0.00")
    assert float(progress) < 0  # 进度如实记录为负（数据是真的），只是得分不为负


def test_bonus_cap_is_configurable() -> None:
    """加成上限可调：上限 10% 时满分是 22 而不是 24。"""
    capped, _, _ = compute_item_score(
        weekly_complete=150, target_value=100, weight=20, bonus_cap_pct=10
    )
    assert str(capped) == "22.00"


def test_target_missing_yields_zero_without_error() -> None:
    """验收 13：目标值为 0 或空 → 得分 0、进度为空、标记未设置，**不报错**。"""
    for target in (0, None):
        score, progress, missing = compute_item_score(
            weekly_complete=50, target_value=target, weight=5, bonus_cap_pct=20
        )
        assert str(score) == "0.00"
        assert progress is None
        assert missing is True


# ============================================================
# 纯函数：周界（验收 11）
# ============================================================


def test_two_period_rules_differ_by_one_day() -> None:
    """验收 11：标准=上周五~本周四；N标品=上周四~本周三，**相差一天**。"""
    standard_start, standard_end = period_for("2026-W36", PeriodRule.STANDARD.value)
    n_start, n_end = period_for("2026-W36", PeriodRule.N_STANDARD.value)

    # PRD §2.3 的示例区间的字面值
    assert (standard_start, standard_end) == (date(2026, 8, 28), date(2026, 9, 3))
    assert (n_start, n_end) == (date(2026, 8, 27), date(2026, 9, 2))

    assert standard_end.weekday() == 3  # 周四
    assert standard_start.weekday() == 4  # 周五
    assert n_end.weekday() == 2  # 周三
    assert (standard_start - n_start).days == 1


def test_week_label_ownership_puts_friday_into_next_week() -> None:
    """归属以「结束日周四」为准：周五已属新周期，不能直接取 isocalendar。"""
    assert week_label_of(date(2026, 9, 7)) == "2026-W37"  # 周一
    assert week_label_of(date(2026, 9, 10)) == "2026-W37"  # 周四
    assert week_label_of(date(2026, 9, 11)) == "2026-W38"  # 周五 → 新周期
    assert week_label_of(date(2026, 9, 13)) == "2026-W38"  # 周日


def test_recent_week_labels_go_backwards_without_breaks() -> None:
    labels = recent_week_labels(4)
    assert labels[0] == current_week_label()
    # 相邻两个标签的锚点相差正好 7 天
    for newer, older in zip(labels, labels[1:]):
        a_new = period_for(newer, PeriodRule.STANDARD.value)[1]
        a_old = period_for(older, PeriodRule.STANDARD.value)[1]
        assert (a_new - a_old).days == 7


def test_invalid_week_label_is_rejected() -> None:
    from app.errors import BusinessError

    with pytest.raises(BusinessError):
        period_for("第 3 周", PeriodRule.STANDARD.value)


# ============================================================
# 纯函数：排名（验收 9）
# ============================================================


def test_tie_shares_rank_and_skips_next() -> None:
    """验收 9：1,2,2,4（不是 1,2,2,3）。"""
    ranks = assign_ranks(
        [("a", Decimal("80")), ("b", Decimal("60")), ("c", Decimal("60")), ("d", Decimal("40"))]
    )
    assert ranks == {"a": 1, "b": 2, "c": 2, "d": 4}


def test_triple_tie_skips_to_fourth() -> None:
    ranks = assign_ranks(
        [
            ("a", Decimal("100")),
            ("b", Decimal("100")),
            ("c", Decimal("100")),
            ("d", Decimal("50")),
        ]
    )
    assert ranks["d"] == 4


# ============================================================
# 种子种子数据（供下面的接口测试用）
# ============================================================


@pytest.fixture
def seed_scores(app_engine, seed_org) -> dict:
    """导入积分维度定义，并把该周的权重/目标值设成便于断言的确定值。

    刻意**不依赖 `backend/seeds/score_metrics.json` 的具体目标值** ——
    那份种子是演示数据，会随业务调整而变化。测试自己设一套固定值，
    这样验收断言的数字才是稳定的（否则改种子就会让一堆测试莫名其妙地红）。
    """
    from app.database import SessionLocal
    from app.models.score import ScoreTarget
    from app.scripts.seed_demo import seed_score_metrics

    with SessionLocal() as db:
        seed_score_metrics(db)
        # 固定一套测试用目标值：shuangxian 权重 20 / 目标 100（对齐 §2.6 算例）
        fixed = {
            "shuangxian": (20.0, 100.0),
            "gaotao": (15.0, 100.0),
            "quanguang": (20.0, 100.0),
        }
        for metric_key, (weight, target) in fixed.items():
            row = db.query(ScoreTarget).filter_by(week_label=WEEK, metric_key=metric_key).first()
            if row is None:
                row = ScoreTarget(week_label=WEEK, metric_key=metric_key)
                db.add(row)
            row.weight = weight
            row.target_value = target
            row.bonus_cap_pct = 20
        db.commit()

    return {"week": WEEK, "prev_week": PREV_WEEK}


# ============================================================
# 录入与算分（验收 1/2/3/4/13/15）
# ============================================================


def test_entry_computes_score_server_side(api, seed_org, seed_scores) -> None:
    """验收 1：权重 20 / 目标 100 录 110 → 22.00；且得分由**服务端**算。"""
    resp = _submit(api, seed_org["manager_ids"][0], {"shuangxian": 110})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["created"] is True
    shuangxian = next(i for i in body["items"] if i["metric_key"] == "shuangxian")
    assert shuangxian["score"] == 22.0
    assert shuangxian["weekly_progress"] == 1.1


def test_entry_caps_bonus(api, seed_org, seed_scores) -> None:
    """验收 2：录 150 → 24.00（加成触达 20% 上限）。"""
    resp = _submit(api, seed_org["manager_ids"][0], {"shuangxian": 150})
    shuangxian = next(i for i in resp.json()["items"] if i["metric_key"] == "shuangxian")
    assert shuangxian["score"] == 24.0


def test_negative_complete_saves_and_scores_zero(api, seed_org, seed_scores) -> None:
    """验收 3：`-41.8` 正常保存、该项 0 分、总分不小于 0。"""
    resp = _submit(api, seed_org["manager_ids"][0], {"shuangxian": -41.8})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    shuangxian = next(i for i in body["items"] if i["metric_key"] == "shuangxian")
    assert shuangxian["weekly_complete"] == -41.8
    assert shuangxian["score"] == 0.0
    assert body["total_score"] >= 0


def test_negative_other_metric_is_not_blocked(api, seed_org, seed_scores) -> None:
    """验收 4：**不得出现「周完成量不可为负数」的拦截**（非双线子项也一样）。

    这是 V1.0 的真实缺陷：`ge=0` 会让真实数据无法录入，且症状是"保存报错"
    而不是"数字不对"，排查时很难联想到是校验太严。
    """
    resp = _submit(api, seed_org["manager_ids"][0], {"gaotao": -5})

    assert resp.status_code == 200, resp.text
    gaotao = next(i for i in resp.json()["items"] if i["metric_key"] == "gaotao")
    assert gaotao["score"] == 0.0


def test_repeated_entry_switches_to_edit_without_duplicate(api, seed_org, seed_scores) -> None:
    """验收 15：同周同对象再提交 → 覆盖而非新增，库内无重复行。"""
    manager_id = seed_org["manager_ids"][0]
    first = _submit(api, manager_id, {"shuangxian": 50})
    assert first.json()["created"] is True

    second = _submit(api, manager_id, {"shuangxian": 100})
    assert second.json()["created"] is False
    assert second.json()["score_id"] == first.json()["score_id"]

    history = api.get("/api/scores/history", params={"week_label": WEEK}).json()
    individuals = [row for row in history["items"] if row["scope_type"] == "individual"]
    assert len(individuals) == 1
    assert individuals[0]["total_score"] == 20.0


def test_unsubmitted_metrics_count_as_zero(api, seed_org, seed_scores) -> None:
    """表单一次提交即该周完整状态：未提交的子项按 0 计，而不是保留旧值。

    否则「把某个数字清空」会变得不可能（清空 = 不提交 = 保留旧值）。
    """
    manager_id = seed_org["manager_ids"][0]
    _submit(api, manager_id, {"shuangxian": 100, "gaotao": 100})
    assert api.get("/api/scores/history", params={"week_label": WEEK}).json()["items"][0][
        "total_score"
    ] == 35.0  # 20 + 15

    after = _submit(api, manager_id, {"shuangxian": 100})
    assert after.json()["total_score"] == 20.0  # gaotao 被清零


def test_future_week_is_rejected(api, seed_org, seed_scores) -> None:
    """§6：不可录入未来周次。"""
    from app.services.score import period_for as _period

    # 造一个确实在当前周之后的标签
    current = current_week_label()
    future_anchor = _period(current, PeriodRule.STANDARD.value)[1] + timedelta(days=7)
    future = week_label_of(future_anchor)

    resp = _submit(api, seed_org["manager_ids"][0], {"shuangxian": 10}, week=future)
    assert resp.status_code == 400
    assert "未来周次" in resp.json()["detail"]


# ============================================================
# 小组派生（验收 5/6/7/12/18）
# ============================================================


def test_group_total_is_sum_of_members(api, seed_org, seed_scores) -> None:
    """验收 5：三人 80/60/40 → 小组总分 = Σ 成员总分，且小组行标 `derived`。"""
    m1, m2 = seed_org["manager_ids"]
    _submit(api, m1, {"shuangxian": 80})  # 16
    _submit(api, m2, {"shuangxian": 60})  # 12
    _submit(api, m1, {"shuangxian": 80})  # 重复提交仍是 16

    overview = api.get("/api/scores/overview", params={"week_label": WEEK}).json()
    members_total = sum(row["total_score"] for row in overview["individuals"])

    assert len(overview["groups"]) == 1
    group = overview["groups"][0]
    assert group["total_score"] == members_total
    assert group["calc_mode"] == "derived"


def test_group_ranks_members_missing_as_zero(api, seed_org, seed_scores) -> None:
    """验收 6：成员未录入按 0 计，并标注「N 名成员未录入」。

    跳过未录入成员会让小组分**虚高**（分母变小），按 0 计才反映真实状态。
    """
    from app.database import SessionLocal
    from app.models.org import Manager

    # 加第三名成员，制造「有人未录入」的场景
    with SessionLocal() as db:
        db.add(Manager(name="王五", group_id=seed_org["group_id"], sort_order=3))
        db.commit()

    m1, m2 = seed_org["manager_ids"]
    _submit(api, m1, {"shuangxian": 80})  # 16
    _submit(api, m2, {"shuangxian": 60})  # 12

    group = api.get("/api/scores/overview", params={"week_label": WEEK}).json()["groups"][0]
    assert group["total_score"] == 28.0  # 16 + 12 + 0（王五按 0 计）
    assert group["missing_members"] == 1
    assert group["member_count"] == 3


def test_group_recalc_is_automatic_on_member_edit(api, seed_org, seed_scores) -> None:
    """验收 7：改一名成员的完成量 → 小组分**同一事务内**被重算，无需手工操作。"""
    m1, m2 = seed_org["manager_ids"]
    _submit(api, m1, {"shuangxian": 50})
    _submit(api, m2, {"shuangxian": 50})

    before = api.get("/api/scores/overview", params={"week_label": WEEK}).json()["groups"][0]
    assert before["total_score"] == 20.0  # 10 + 10

    _submit(api, m1, {"shuangxian": 100})
    after = api.get("/api/scores/overview", params={"week_label": WEEK}).json()["groups"][0]
    assert after["total_score"] == 30.0  # 20 + 10


def test_group_row_has_no_direct_edit_path(api, seed_org, seed_scores) -> None:
    """验收 12：小组行 `derived` 只读 —— 不存在任何直接编辑入口，删除也被拒绝。"""
    m1 = seed_org["manager_ids"][0]
    _submit(api, m1, {"shuangxian": 50})

    group = api.get("/api/scores/overview", params={"week_label": WEEK}).json()["groups"][0]
    assert group["calc_mode"] == "derived"

    # 直接删小组行应被拒（它不是人工数据，由成员记录的存在性决定）
    resp = api.delete(f"/api/scores/entries/{group['id']}")
    assert resp.status_code == 400
    assert "派生" in resp.json()["detail"]


def test_group_recalculated_when_member_moves_group(api, seed_org, seed_scores) -> None:
    """验收 18：成员调组后，历史周的小组汇总按当前归属重算。

    小组榜的定义是「**当前**成员在该周的总分」；冻结历史归属会让同一小组在不同周
    有不同成员构成，榜单无法比较。
    """
    from app.database import SessionLocal
    from app.models.org import Group, Manager

    m1, m2 = seed_org["manager_ids"]
    _submit(api, m1, {"shuangxian": 100})  # 20 → 一组
    _submit(api, m2, {"shuangxian": 50})  # 10 → 一组

    with SessionLocal() as db:
        second = Group(name="政企二组", sort_order=2)
        db.add(second)
        db.flush()
        manager = db.get(Manager, m2)
        manager.group_id = second.id
        second_id = second.id
        db.commit()

    groups = {
        row["group_name"]: row
        for row in api.get(
            "/api/scores/overview", params={"week_label": WEEK}
        ).json()["groups"]
    }
    assert groups["政企一组"]["total_score"] == 20.0  # 只剩 m1
    assert groups["政企二组"]["total_score"] == 10.0  # m2 跟过来了
    assert second_id is not None


def test_group_row_disappears_when_all_members_deleted(api, seed_org, seed_scores) -> None:
    """§4.2：全部成员记录被删除时，小组行同步删除（而不是留着 0 分幽灵行）。"""
    m1 = seed_org["manager_ids"][0]
    created = _submit(api, m1, {"shuangxian": 50}).json()

    api.delete(f"/api/scores/entries/{created['score_id']}")

    overview = api.get("/api/scores/overview", params={"week_label": WEEK}).json()
    assert overview["individuals"] == []
    assert overview["groups"] == []


def test_partial_unique_index_blocks_duplicate_group_row(api, seed_org, seed_scores, db_session) -> None:
    """验收 16：库层面拒绝同周同小组的第二行（部分唯一索引 `ux_scores_group`）。

    这条直接写库、绕过服务层 —— 验的是**数据库约束真的生效**。
    原设计 `UNIQUE(week_label, scope_type, group_id, manager_id)` 在 SQLite 中
    因 NULL 互不相等而失效，正是靠这条测试才能发现。
    """
    from sqlalchemy.exc import IntegrityError

    from app.models.score import ScoreWeekly

    m1 = seed_org["manager_ids"][0]
    _submit(api, m1, {"shuangxian": 50})  # 触发小组行生成

    existing = (
        db_session.query(ScoreWeekly)
        .filter_by(week_label=WEEK, scope_type="group")
        .one()
    )

    duplicate = ScoreWeekly(
        week_label=WEEK,
        period_start=existing.period_start,
        period_end=existing.period_end,
        scope_type="group",
        calc_mode="derived",
        group_id=existing.group_id,
        total_score=1,
        rank_no=9,
    )
    db_session.add(duplicate)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_individual_index_blocks_duplicate_entry(api, seed_org, seed_scores, db_session) -> None:
    """个人行同理：同周同一经理成一行（`ux_scores_individual`）。"""
    from sqlalchemy.exc import IntegrityError

    from app.models.score import ScoreWeekly

    m1 = seed_org["manager_ids"][0]
    _submit(api, m1, {"shuangxian": 50})
    existing = (
        db_session.query(ScoreWeekly)
        .filter_by(week_label=WEEK, scope_type="individual", manager_id=m1)
        .one()
    )

    db_session.add(
        ScoreWeekly(
            week_label=WEEK,
            period_start=existing.period_start,
            period_end=existing.period_end,
            scope_type="individual",
            calc_mode="manual",
            manager_id=m1,
            total_score=5,
            rank_no=1,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


# ============================================================
# 个人榜与排名变化（验收 8/9/10）
# ============================================================


def test_individual_board_sorted_with_rank_change(api, seed_org, seed_scores) -> None:
    """验收 8：个人榜按总分降序、含名次与较上周变化。"""
    m1, m2 = seed_org["manager_ids"]

    # 上周：m1 领先
    _submit(api, m1, {"shuangxian": 100}, week=PREV_WEEK)
    _submit(api, m2, {"shuangxian": 50}, week=PREV_WEEK)
    # 本周：m2 反超
    _submit(api, m1, {"shuangxian": 50})
    _submit(api, m2, {"shuangxian": 100})

    board = api.get("/api/scores/overview", params={"week_label": WEEK}).json()["individuals"]
    assert [row["manager_name"] for row in board] == ["李四", "张三"]
    assert [row["rank_no"] for row in board] == [1, 2]

    zhang = next(row for row in board if row["manager_name"] == "张三")
    assert zhang["trend"]["last_week_rank"] == 1
    assert zhang["trend"]["rank_change"] == 1  # 正数 = 退步


def test_rank_change_is_new_without_previous_week(api, seed_org, seed_scores) -> None:
    """验收 10：上周未录入 → 变化列显示「新增」而不是升降。"""
    m1 = seed_org["manager_ids"][0]
    _submit(api, m1, {"shuangxian": 100})

    board = api.get("/api/scores/overview", params={"week_label": WEEK}).json()["individuals"]
    assert board[0]["trend"]["is_new"] is True
    assert board[0]["trend"]["rank_change"] is None


def test_tied_scores_share_rank_in_board(api, seed_org, seed_scores) -> None:
    """验收 9（接口层）：两人同分 → 并列，下一名跳号。"""
    from app.database import SessionLocal
    from app.models.org import Manager

    with SessionLocal() as db:
        db.add_all(
            [
                Manager(name="甲", group_id=seed_org["group_id"], sort_order=3),
                Manager(name="乙", group_id=seed_org["group_id"], sort_order=4),
            ]
        )
        db.commit()
        all_ids = [row.id for row in db.query(Manager).order_by(Manager.id).all()]

    m1, m2 = seed_org["manager_ids"]
    top_two, bottom_two = {m1, m2}, [mid for mid in all_ids if mid not in (m1, m2)]
    assert len(bottom_two) == 2

    for manager_id in top_two:
        _submit(api, manager_id, {"shuangxian": 100})
    for manager_id in bottom_two:
        _submit(api, manager_id, {"shuangxian": 50})

    board = api.get("/api/scores/overview", params={"week_label": WEEK}).json()["individuals"]
    ranks = sorted(row["rank_no"] for row in board)
    assert ranks == [1, 1, 3, 3]  # 两人并列第一，下一名跳号到 3


# ============================================================
# 目标值与权重（验收 13/14/17）
# ============================================================


def test_target_value_zero_marks_not_configured(api, seed_org, seed_scores) -> None:
    """验收 13（接口层）：目标值 0 → 录入时该行得分 0，不报错。"""
    _set_target(api, "shuangxian", weight=20, target=0)
    resp = _submit(api, seed_org["manager_ids"][0], {"shuangxian": 50})

    assert resp.status_code == 200, resp.text
    row = next(i for i in resp.json()["items"] if i["metric_key"] == "shuangxian")
    assert row["score"] == 0.0
    assert row["weekly_progress"] is None
    assert row["target_value"] == 0


def test_changing_target_recomputes_existing_entries(api, seed_org, seed_scores) -> None:
    """验收 14：改权重后该周已有记录被重算（含小组榜）。"""
    m1, m2 = seed_org["manager_ids"]
    _submit(api, m1, {"shuangxian": 100})  # 权重 20 → 20 分
    _submit(api, m2, {"shuangxian": 50})  # 10 分

    before = api.get("/api/scores/overview", params={"week_label": WEEK}).json()
    assert before["groups"][0]["total_score"] == 30.0

    _set_target(api, "shuangxian", weight=10, target=100)  # 权重降到 10

    after = api.get("/api/scores/overview", params={"week_label": WEEK}).json()
    assert after["individuals"][0]["total_score"] == 10.0
    assert after["groups"][0]["total_score"] == 15.0  # 10 + 5


def test_weight_total_mismatch_warns_but_saves(api, seed_org, seed_scores) -> None:
    """§4.4 弱校验：权重合计 ≠ 100 → 提示但不阻止保存。

    强校验会在赛制中途调整时把用户卡死在「先凑数才能继续」的死路上。
    """
    body = _set_target(api, "shuangxian", weight=999, target=100)

    assert body["total_weight"] != 100
    assert body["weight_warning"] is not None
    assert "建议保持" in body["weight_warning"]


def test_negative_target_is_rejected(api, seed_org, seed_scores) -> None:
    """§4.4：目标值 / 加成上限为负 → 字段级错误，阻止保存。"""
    resp = api.put(
        "/api/scores/targets",
        json={"week_label": WEEK, "items": [{"metric_key": "shuangxian", "target_value": -1}]},
    )
    assert resp.status_code == 422


def test_entry_form_marks_cdap_metric(api, seed_org, seed_scores) -> None:
    """验收 17：双基发展积分标 CDAP 按划小，其余 8 项标 DATADIY 按揽装。"""
    body = api.get(
        "/api/scores/entry-form", params={"week_label": WEEK, "manager_id": seed_org["manager_ids"][0]}
    ).json()

    assert body["exists"] is False  # 无记录时是「新增模式」，不是 404
    by_key = {row["metric_key"]: row for row in body["metrics"]}
    assert by_key["shuangji"]["data_source"] == "CDAP"
    assert by_key["shuangji"]["caliber"] == "huaxiao"
    for key, row in by_key.items():
        if key == "shuangji":
            continue
        assert row["data_source"] == "DATADIY"
        assert row["caliber"] == "lanzhuang"


def test_entry_form_prefills_two_periods(api, seed_org, seed_scores) -> None:
    """验收 11（接口层）：N标品三行的取数区间与其余六行**不同**，且都可见。"""
    body = api.get(
        "/api/scores/entry-form", params={"week_label": WEEK, "manager_id": seed_org["manager_ids"][0]}
    ).json()

    by_key = {row["metric_key"]: row for row in body["metrics"]}
    n_standard = ["yunbiaopin", "shilianwang", "anquandanao"]

    standard_start = by_key["shuangxian"]["period_start"]
    n_start = by_key["yunbiaopin"]["period_start"]

    assert standard_start != n_start
    for key in n_standard:
        assert by_key[key]["period_rule"] == "n_standard"
        assert by_key[key]["period_start"] == n_start
    for key in ("gaotao", "shuangxian", "quanguang"):
        assert by_key[key]["period_rule"] == "standard"
        assert by_key[key]["period_start"] == standard_start

    # 顶部提示条用的两个区间也要有值
    assert body["period_start"] == standard_start
    assert body["n_standard_period_start"] == n_start


def test_entry_form_reports_existing_record(api, seed_org, seed_scores) -> None:
    """已有记录时进入编辑模式并回显原值（§4.1 / §6）。"""
    m1 = seed_org["manager_ids"][0]
    _submit(api, m1, {"shuangxian": 80})

    body = api.get(
        "/api/scores/entry-form", params={"week_label": WEEK, "manager_id": m1}
    ).json()
    assert body["exists"] is True
    assert body["total_score"] == 16.0
    assert body["rank_no"] == 1
    row = next(i for i in body["metrics"] if i["metric_key"] == "shuangxian")
    assert row["weekly_complete"] == 80


# ============================================================
# 趋势（§4.5 / §5.2）
# ============================================================


def test_trend_needs_two_weeks(api, seed_org, seed_scores) -> None:
    """§5.2：数据不足 2 周 → 提示「暂无法展示趋势」。"""
    m1 = seed_org["manager_ids"][0]
    _submit(api, m1, {"shuangxian": 80})

    body = api.get("/api/scores/trend").json()
    assert body["insufficient"] is True
    assert "不足 2 周" in body["message"]


def test_trend_leaves_gaps_not_zero(api, seed_org, seed_scores) -> None:
    """§4.5：某周无记录 → 该点留空，**不插值为 0**（插 0 会被读成「第 0 名」）。"""
    m1 = seed_org["manager_ids"][0]
    _submit(api, m1, {"shuangxian": 80}, week=PREV_WEEK)
    _submit(api, m1, {"shuangxian": 100}, week=WEEK)

    body = api.get("/api/scores/trend", params={"weeks": 4}).json()
    assert body["insufficient"] is False

    series = next(item for item in body["series"] if item["id"] == m1)
    gaps = [rank for rank in series["ranks"] if rank is None]
    assert gaps, "缺失周应留 None 而不是 0"
    assert 0 not in series["ranks"]


def test_trend_supports_group_scope(api, seed_org, seed_scores) -> None:
    m1 = seed_org["manager_ids"][0]
    _submit(api, m1, {"shuangxian": 80}, week=PREV_WEEK)
    _submit(api, m1, {"shuangxian": 100}, week=WEEK)

    body = api.get("/api/scores/trend", params={"scope_type": "group", "weeks": 4}).json()
    assert body["scope_type"] == "group"
    assert len(body["series"]) >= 1


# ============================================================
# 读路径写库的提交纪律（GET /overview 与 GET /trend）
# ============================================================
#
# 这两条 GET 会在**读取路径**上调用 `ensure_derived` 修复/补建小组派生行
# （m5 §6 / 验收 18 —— 刻意设计，见 `app/services/score.py::ensure_derived`）。
# 既有约定是「任何写都必须显式 `db.commit()`」（`app/routers/__init__.py`）。
# 下面几条证明这两条读接口也遵守它：写入在**响应发出之前**已落盘，而不是被拖到
# `get_db` 的清理阶段（那时失败，调用方已拿到 200）。


def _seed_individual_directly(manager_id: int, week: str, *, total: str = "20.00") -> None:
    """直接插入一条个人汇总行（绕过服务层）。

    绕过服务层是刻意的：`upsert_individual` 会顺带重建小组行。直接插个人行则库里
    **只有个人行、没有小组派生行** —— 小组行只能由 GET 里的 `ensure_derived` 补建。
    于是「GET 之后用新连接能否看到小组行」就精确检验了该 GET 是否真的提交。
    """
    from app.database import SessionLocal
    from app.models.score import ScoreWeekly

    start, end = period_for(week, SCORE_BOARD_PERIOD_RULE.value)
    with SessionLocal() as db:
        db.add(
            ScoreWeekly(
                week_label=week,
                period_start=start,
                period_end=end,
                scope_type="individual",
                calc_mode="manual",
                manager_id=manager_id,
                total_score=Decimal(total),
                rank_no=1,
            )
        )
        db.commit()


def _group_rows_of(week: str) -> list[tuple[int, float]]:
    """用**新的**连接读小组派生表 —— 只有已提交的数据才可能被看到。"""
    from app.database import SessionLocal
    from app.models.score import ScoreWeekly

    with SessionLocal() as db:
        rows = db.query(ScoreWeekly).filter_by(week_label=week, scope_type="group").all()
        return [(row.group_id, float(row.total_score)) for row in rows]


def test_overview_commits_derived_rows_before_responding(api, seed_org, seed_scores) -> None:
    """GET /overview 之后，小组派生行对新连接可见（真提交，不是请求内未提交事务）。"""
    group_id = seed_org["group_id"]
    _seed_individual_directly(seed_org["manager_ids"][0], WEEK)

    assert _group_rows_of(WEEK) == []  # 前置：读之前没有小组派生行

    resp = api.get("/api/scores/overview", params={"week_label": WEEK})
    assert resp.status_code == 200, resp.text
    assert len(resp.json()["groups"]) == 1

    # 新连接只能读到已提交的数据；若只 flush 未 commit，这条必红
    assert _group_rows_of(WEEK) == [(group_id, 20.0)]


def test_overview_commit_is_inside_handler_not_deferred_to_cleanup(
    client, seed_org, seed_scores
) -> None:
    """判别说：把 `get_db` 的清理期提交拿掉，handler 仍必须自己提交。

    默认 `get_db` 在请求结束（响应构建之后）才隐式 `commit()` —— 那正是本仓库要防的
    路径：它把「返回 200」与「已落盘」解耦。这里把依赖覆盖成**不提交**的版本；
    若 `/overview` 没有显式 `db.commit()`，小组派生行会随会话关闭被回滚，新连接查不到。
    """
    from app.database import SessionLocal, get_db
    from app.main import app

    headers = _login_headers(client)  # 先登录（登录端点不持有请求会话，不受覆盖影响）
    group_id = seed_org["group_id"]
    _seed_individual_directly(seed_org["manager_ids"][0], WEEK)

    def _db_without_cleanup_commit():
        session = SessionLocal()
        try:
            yield session
        finally:
            session.close()  # 不提交：未提交事务随 close 回滚

    app.dependency_overrides[get_db] = _db_without_cleanup_commit
    try:
        resp = client.get("/api/scores/overview", params={"week_label": WEEK}, headers=headers)
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert resp.status_code == 200, resp.text
    assert _group_rows_of(WEEK) == [(group_id, 20.0)]


def test_trend_group_scope_commits_all_weeks(api, seed_org, seed_scores) -> None:
    """GET /trend 的组趋势会对每个周次 `ensure_derived`；整批一次提交，且各周都真落盘。"""
    group_id = seed_org["group_id"]
    _seed_individual_directly(seed_org["manager_ids"][0], PREV_WEEK, total="10.00")
    _seed_individual_directly(seed_org["manager_ids"][0], WEEK, total="20.00")

    assert _group_rows_of(PREV_WEEK) == [] and _group_rows_of(WEEK) == []

    resp = api.get("/api/scores/trend", params={"scope_type": "group", "weeks": 4})
    assert resp.status_code == 200, resp.text
    assert len(resp.json()["series"]) >= 1

    # 循环里对多个周次都写了派生行 —— 一次提交要覆盖全部，不能只落最后一个
    assert _group_rows_of(PREV_WEEK) == [(group_id, 10.0)]
    assert _group_rows_of(WEEK) == [(group_id, 20.0)]


def test_read_endpoints_return_when_nothing_to_derive(api, seed_org, seed_scores) -> None:
    """无写发生时两条读接口仍正常返回 —— 空提交是幂等的空操作，不应报错。"""
    overview = api.get("/api/scores/overview", params={"week_label": WEEK})
    assert overview.status_code == 200, overview.text
    assert overview.json()["groups"] == []

    # 个人趋势根本不调用 ensure_derived（无写路径）
    trend = api.get("/api/scores/trend", params={"weeks": 4})
    assert trend.status_code == 200, trend.text

    # 两个方向都没有派生行落库
    assert _group_rows_of(WEEK) == []


# ============================================================
# 元信息与周次
# ============================================================


def test_weeks_endpoint_exposes_both_periods(api, seed_org, seed_scores) -> None:
    body = api.get("/api/scores/weeks", params={"count": 3}).json()

    assert len(body) == 3
    assert body[0]["is_current"] is True
    for row in body:
        assert row["period_start"] != row["n_standard_period_start"]
        # JSON 里日期是字符串，按 date 解析后再比较天数差
        standard = date.fromisoformat(row["period_start"])
        n_standard = date.fromisoformat(row["n_standard_period_start"])
        assert (standard - n_standard).days == 1


def test_rules_endpoint_carries_domain_facts(api, seed_org, seed_scores) -> None:
    """规则的说明文案由后端给，前端不硬编码（改了只改一处）。"""
    body = api.get("/api/scores/rules").json()

    assert body["period_rules"]["standard"] == "上周五 ~ 本周四"
    assert "N标品" in body["period_rules"]["n_standard"]
    assert body["expected_total_weight"] == 100
    assert body["score_total_max"] == 120
    assert "CDAP" in body["caliber_notice"]


def test_metrics_endpoint_readonly_list(api, seed_org, seed_scores) -> None:
    body = api.get("/api/scores/metrics").json()

    assert len(body) == 9
    assert sum(row["default_weight"] for row in body) == 100
    assert {row["metric_key"] for row in body} == {
        "gaotao",
        "shuangxian",
        "jisuzhuanxian",
        "shuangji",
        "shangqifenxiang",
        "quanguang",
        "yunbiaopin",
        "shilianwang",
        "anquandanao",
    }


def test_score_routes_require_user_session(client, seed_org, seed_scores) -> None:
    """M5 接口只放行用户会话：INGEST / AGENT 令牌一律 403。"""
    from tests.conftest import TEST_AGENT_TOKEN, TEST_INGEST_TOKEN

    assert client.get("/api/scores/overview").status_code == 401
    for token in (TEST_INGEST_TOKEN, TEST_AGENT_TOKEN):
        resp = client.get("/api/scores/overview", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 403
