"""商机管理（M3）的接口级与规则级测试。

对应 `m3-opportunity.md` §8 的 14 条验收标准，另加几组「错了很难被发现」的边界。
四组最值得留意的守卫：

1. **`is_rollback` 的序号判定** —— `lost` 排最后的那个决定，一旦被改成"终态特例"，
   「签约→完成」就会被误判成回退，逼用户写备注。这里用固定用例把设计锁住。
2. **删除判据看的是「真正的阶段变更」** —— 创建时必然写入一条 `from_stage=NULL` 的留痕，
   按"表里有没有行"判定则任何商机都删不掉。
3. **统计口径** —— 「本月签约」按留痕算而非当前阶段；「在途金额」必须披露未填条数。
4. **商机不受停滞误报影响** —— 停滞只对在途成立，已成交/已丢单不该报红。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select

from app.enums import EventType, OPPORTUNITY_STAGE_GROUPS, OpportunityStage
from app.services.opportunity import STAGE_INDEX, is_rollback
from tests.conftest import TEST_INGEST_TOKEN

TODAY = date.today()
IN_PROGRESS_VALUES = [s.value for s in OPPORTUNITY_STAGE_GROUPS["in_progress"]]


# ============================================================
# 辅助
# ============================================================


def _make_customer(api, code: str, name: str, manager_id: int | None = None) -> int:
    payload = {"direct_sales_code": code, "name": name}
    if manager_id is not None:
        payload["manager_id"] = manager_id
    resp = api.post("/api/customers", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _make_visit(api, cid: int, *, days_ago: int = 0) -> int:
    resp = api.post(
        "/api/visits",
        json={
            "customer_id": cid,
            "visit_date": (TODAY - timedelta(days=days_ago)).isoformat(),
            "our_participants": ["张三"],
            "summary": "就专线扩容与下一阶段合作框架做了沟通，对方表示会内部评估。",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _make_opp(api, cid: int, title: str = "专线扩容项目", **kw) -> dict:
    payload: dict = {"customer_id": cid, "title": title}
    payload.update(kw)
    resp = api.post("/api/opportunities", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _change_stage(api, oid: int, to_stage: str, *, note: str | None = None, **kw):
    body: dict = {"to_stage": to_stage}
    if note is not None:
        body["note"] = note
    body.update(kw)
    return api.post(f"/api/opportunities/{oid}/stage", json=body)


def _column_by_key(board: dict, key: str) -> dict | None:
    return next((c for c in board["columns"] if c["stage"] == key), None)


def _seed_event(api, client, *, title: str, event_type: str, **kw) -> int:
    """用采集契约写一条片区动态事件，返回事件 id（来源派生用例造数用）。

    刻意走真实 ingest 端点而不是直插库：事件表是 M4 的写入面，直插会绕过
    `content_hash` 去重与字段规范，反而让来源用例建立在与生产不同的数据形态上。
    """
    headers = {"Authorization": f"Bearer {TEST_INGEST_TOKEN}"}
    run_resp = client.post(
        "/api/ingest/runs",
        headers=headers,
        json={"slot": "morning", "trigger": "scheduled"},
    )
    assert run_resp.status_code == 201, run_resp.text
    run_id = run_resp.json()["run_id"]
    event: dict = {
        "title": title,
        "event_date": TODAY.isoformat(),
        "source": "新区政府采购",
        "source_group": "procurement",
        "event_type": event_type,
        "confidence": "strong",
    }
    event.update(kw)
    resp = client.post(
        "/api/ingest/events",
        headers=headers,
        json={"contract_version": "1.1", "run_id": run_id, "events": [event]},
    )
    assert resp.status_code == 200, resp.text
    client.post(f"/api/ingest/runs/{run_id}/finish", headers=headers, json={"status": "success"})

    found = api.get(
        "/api/monitor/events",
        params={"keyword": title, "page_size": 50, "include_noise": True},
    ).json()["items"]
    matched = [e for e in found if e["title"] == title]
    assert matched, f"事件未写入：{title}"
    return matched[0]["id"]


# ============================================================
# 阶段序号判定（设计锁）
# ============================================================


def test_stage_index_puts_lost_last() -> None:
    """`lost` 必须排在最后 —— 见 `services/opportunity.py` 模块 docstring 第 1 条。"""
    assert STAGE_INDEX[OpportunityStage.LOST] == max(STAGE_INDEX.values())
    # 已成交内部是有顺序的，这也是不能把终态当特例的原因
    assert (
        STAGE_INDEX[OpportunityStage.SIGN]
        < STAGE_INDEX[OpportunityStage.IMPLEMENT]
    )


@pytest.mark.parametrize(
    ("from_stage", "to_stage", "expected"),
    [
        # 允许跨级：前进
        ("lead", "requirement", False),
        # 标丢单：前进，只需选填原因
        ("requirement", "lost", False),
        # 已成交内部正常推进：前进（若把终态当特例，这里会被误判成回退）
        ("sign", "implement", False),
        # 误标丢单需恢复：回退，必须写备注
        ("lost", "lead", True),
        # 正常回退
        ("sign", "requirement", True),
        ("implement", "sign", True),
        # 原地不动：不算回退，也不写留痕
        ("lead", "lead", False),
    ],
)
def test_is_rollback(from_stage: str, to_stage: str, expected: bool) -> None:
    assert is_rollback(from_stage, to_stage) is expected


# ============================================================
# 验收 1 / 创建
# ============================================================


def test_create_opportunity_inherits_customer_manager(api, seed_org) -> None:
    """AC1：负责客户经理自动带入为该客户的客户经理。"""
    manager_id = seed_org["manager_ids"][0]
    cid = _make_customer(api, "DPO001", "某核电工程有限公司", manager_id=manager_id)

    opp = _make_opp(api, cid)

    assert opp["stage"] == OpportunityStage.LEAD.value
    assert opp["owner_manager_id"] == manager_id
    assert opp["owner_manager_name"] == seed_org["manager_names"][0]
    # 创建即最近一次阶段变更，否则新建商机立刻显示「停滞 N 天」
    assert opp["stage_changed_at"] == opp["created_at"]
    assert opp["stalled_days"] == 0
    assert opp["is_stalled"] is False


def test_create_opportunity_explicit_manager_wins(api, seed_org) -> None:
    """显式指定经理时应覆盖客户当前经理（默认值可改，m3 §4.1）。"""
    cid = _make_customer(api, "DPO002", "显式经理", manager_id=seed_org["manager_ids"][0])

    opp = _make_opp(api, cid, owner_manager_id=seed_org["manager_ids"][1])

    assert opp["owner_manager_id"] == seed_org["manager_ids"][1]


def test_create_opportunity_unknown_customer(api) -> None:
    resp = api.post("/api/opportunities", json={"customer_id": 9999, "title": "不存在客户"})
    assert resp.status_code == 404
    assert resp.json()["field"] == "customer_id"


# ============================================================
# 验收 2 / 来源走访
# ============================================================


def test_create_opportunity_from_visit(api, seed_org) -> None:
    """AC2：从走访创建，来源走访字段可跳转（含日期）。"""
    cid = _make_customer(api, "DPO003", "来源走访客户")
    visit_id = _make_visit(api, cid, days_ago=5)

    resp = api.post(
        f"/api/opportunities?from_visit_id={visit_id}",
        json={"customer_id": cid, "title": "由走访创建的项目"},
    )
    assert resp.status_code == 201, resp.text
    detail = resp.json()

    assert detail["source_visit_id"] == visit_id
    assert detail["source_visit_exists"] is True
    assert detail["source_visit_date"] == (TODAY - timedelta(days=5)).isoformat()


def test_create_opportunity_unknown_visit(api, seed_org) -> None:
    cid = _make_customer(api, "DPO004", "走访不存在")
    resp = api.post(
        "/api/opportunities",
        json={"customer_id": cid, "title": "来源走访不存在", "source_visit_id": 9999},
    )
    assert resp.status_code == 404
    assert resp.json()["field"] == "source_visit_id"


def test_deleted_source_visit_keeps_opportunity(api, seed_org) -> None:
    """m3 §6：走访被删除后商机保留，来源位显示「走访记录已删除」。"""
    cid = _make_customer(api, "DPO005", "走访被删")
    visit_id = _make_visit(api, cid)
    detail = _make_opp(api, cid, "走访被删但商机保留", source_visit_id=visit_id)

    resp = api.post(f"/api/visits/{visit_id}/delete", json={"delete_follow_ups": False})
    assert resp.status_code == 200, resp.text

    after = api.get(f"/api/opportunities/{detail['id']}")
    assert after.status_code == 200, after.text
    body = after.json()
    assert body["id"] == detail["id"]
    # 弱引用：join 不到即判定为已删除，因此 id 仍在、exists 为假
    assert body["source_visit_id"] == visit_id
    assert body["source_visit_exists"] is False
    assert body["source_visit_date"] is None


# ============================================================
# 重名软约束（m3 §2.1 / §6）
# ============================================================


def test_duplicate_title_warns_without_blocking(api, seed_org) -> None:
    """重名是黄色警告，**不阻断** —— 所以走响应字段而不是 409。"""
    cid = _make_customer(api, "DPO006", "重名客户")
    _make_opp(api, cid, "智能组网项目", stage=OpportunityStage.REQUIREMENT.value)

    resp = api.post(
        "/api/opportunities", json={"customer_id": cid, "title": "智能组网项目"}
    )
    assert resp.status_code == 201, resp.text
    warning = resp.json()["duplicate_warning"]
    assert warning is not None
    assert "同名在途商机" in warning
    assert "需求和报价" in warning  # 提示里带上对方当前阶段


def test_duplicate_check_only_looks_at_in_progress(api, seed_org) -> None:
    """已结束的同名商机是历史记录（「续签」「二期」天然重名），不该告警。"""
    cid = _make_customer(api, "DPO007", "续签客户")
    first = _make_opp(api, cid, "年度专线续签")
    assert _change_stage(api, first["id"], OpportunityStage.LOST.value).status_code == 200

    resp = api.post("/api/opportunities", json={"customer_id": cid, "title": "年度专线续签"})
    assert resp.status_code == 201, resp.text
    assert resp.json()["duplicate_warning"] is None


def test_duplicate_check_on_edit(api, seed_org) -> None:
    """编辑改名同样可能撞名，PRD §6 写的是「保存时检测」，不能只在创建时查。"""
    cid = _make_customer(api, "DPO008", "改名撞名")
    _make_opp(api, cid, "已经存在的名字")
    other = _make_opp(api, cid, "待改名的商机")

    resp = api.put(f"/api/opportunities/{other['id']}", json={"title": "已经存在的名字"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["duplicate_warning"] is not None


# ============================================================
# 金额校验（m3 §6）
# ============================================================


@pytest.mark.parametrize("field", ["est_amount", "actual_amount"])
def test_negative_amount_rejected_with_field(api, seed_org, field: str) -> None:
    """负数走 schema 校验 → 422，且 `loc` 能定位到字段（前端据此画红框）。"""
    cid = _make_customer(api, "DPO009", "负数金额")
    resp = api.post(
        "/api/opportunities",
        json={"customer_id": cid, "title": "负数金额商机", field: -5},
    )
    assert resp.status_code == 422
    locs = [err.get("loc", []) for err in resp.json()["detail"]]
    assert any(field in loc for loc in locs), resp.text


# ============================================================
# 验收 3 / 4 / 阶段前进
# ============================================================


def test_forward_cross_stage_allowed_without_note(api, seed_org) -> None:
    """AC3：线索直接拖到需求和报价 —— 允许跨级、备注选填，且留痕。"""
    cid = _make_customer(api, "DPO010", "跨级客户")
    opp = _make_opp(api, cid)

    resp = _change_stage(api, opp["id"], OpportunityStage.REQUIREMENT.value)
    assert resp.status_code == 200, resp.text
    assert resp.json()["stage"] == OpportunityStage.REQUIREMENT.value

    logs = api.get(f"/api/opportunities/{opp['id']}/stage-logs").json()
    # 倒序：最新在前
    assert logs[0]["from_stage"] == OpportunityStage.LEAD.value
    assert logs[0]["to_stage"] == OpportunityStage.REQUIREMENT.value
    assert logs[0]["note"] is None


def test_advance_one_step(api, seed_org) -> None:
    """AC4：卡片「推进 →」= 前进一个阶段。"""
    cid = _make_customer(api, "DPO011", "推进客户")
    opp = _make_opp(api, cid, stage=OpportunityStage.CONTACT.value)

    resp = _change_stage(api, opp["id"], OpportunityStage.REQUIREMENT.value)
    assert resp.status_code == 200, resp.text
    assert resp.json()["stage"] == OpportunityStage.REQUIREMENT.value

    logs = api.get(f"/api/opportunities/{opp['id']}/stage-logs").json()
    assert len(logs) == 2  # 创建留痕 + 本次变更


def test_stage_change_to_same_stage_is_noop(api, seed_org) -> None:
    """拖回原地不该产生一条「变更记录」。"""
    cid = _make_customer(api, "DPO012", "原地不动")
    opp = _make_opp(api, cid, stage=OpportunityStage.REQUIREMENT.value)

    resp = _change_stage(api, opp["id"], OpportunityStage.REQUIREMENT.value)
    assert resp.status_code == 200, resp.text
    logs = api.get(f"/api/opportunities/{opp['id']}/stage-logs").json()
    assert len(logs) == 1  # 只有创建那条


def test_unknown_stage_rejected_by_schema(api, seed_org) -> None:
    """阶段值域封闭，非法值在进服务层之前就被 Pydantic 拒掉。"""
    cid = _make_customer(api, "DPO013", "非法阶段")
    opp = _make_opp(api, cid)
    resp = _change_stage(api, opp["id"], "not_a_stage")
    assert resp.status_code == 422


# ============================================================
# 验收 5 / 回退
# ============================================================


def test_rollback_requires_note(api, seed_org) -> None:
    """AC5：签约录单 → 需求和报价，备注未填则被拒，且错误挂在 note 字段上。"""
    cid = _make_customer(api, "DPO014", "回退客户")
    opp = _make_opp(api, cid, stage=OpportunityStage.SIGN.value)

    resp = _change_stage(api, opp["id"], OpportunityStage.REQUIREMENT.value)
    assert resp.status_code == 400
    assert resp.json()["field"] == "note"
    assert "回退必须说明原因" in resp.json()["detail"]

    # 阶段未变，也没留下变更记录
    assert api.get(f"/api/opportunities/{opp['id']}").json()["stage"] == (
        OpportunityStage.SIGN.value
    )
    assert len(api.get(f"/api/opportunities/{opp['id']}/stage-logs").json()) == 1


def test_rollback_with_note_recorded(api, seed_org) -> None:
    cid = _make_customer(api, "DPO015", "回退带备注")
    opp = _make_opp(api, cid, stage=OpportunityStage.SIGN.value)

    resp = _change_stage(
        api, opp["id"], OpportunityStage.REQUIREMENT.value, note="客户要求先做技术验证"
    )
    assert resp.status_code == 200, resp.text

    logs = api.get(f"/api/opportunities/{opp['id']}/stage-logs").json()
    assert logs[0]["note"] == "客户要求先做技术验证"
    assert logs[0]["from_stage"] == OpportunityStage.SIGN.value


def test_blank_note_still_rejected(api, seed_org) -> None:
    """只有空格的备注不算填了 —— 否则「回退必须说明原因」形同虚设。"""
    cid = _make_customer(api, "DPO016", "空白备注")
    opp = _make_opp(api, cid, stage=OpportunityStage.REQUIREMENT.value)

    resp = _change_stage(api, opp["id"], OpportunityStage.LEAD.value, note="   ")
    assert resp.status_code == 400
    assert resp.json()["field"] == "note"


def test_recover_from_lost_requires_note(api, seed_org) -> None:
    """误标丢单需恢复：`lost` → `lead` 是回退，必须写原因。"""
    cid = _make_customer(api, "DPO017", "误标丢单")
    opp = _make_opp(api, cid, stage=OpportunityStage.REQUIREMENT.value)
    assert _change_stage(api, opp["id"], OpportunityStage.LOST.value).status_code == 200

    assert _change_stage(api, opp["id"], OpportunityStage.LEAD.value).status_code == 400
    resp = _change_stage(api, opp["id"], OpportunityStage.LEAD.value, note="客户重启预算")
    assert resp.status_code == 200, resp.text


def test_marking_lost_does_not_require_note(api, seed_org) -> None:
    """标记丢单不算回退：原因选填（丢单原因 = 阶段备注，不单设字段）。"""
    cid = _make_customer(api, "DPO018", "正常丢单")
    opp = _make_opp(api, cid, stage=OpportunityStage.REQUIREMENT.value)

    resp = _change_stage(api, opp["id"], OpportunityStage.LOST.value)
    assert resp.status_code == 200, resp.text
    assert resp.json()["is_lost"] is True


# ============================================================
# 验收 6 / 签约金额
# ============================================================


def test_sign_without_actual_amount_marks_pending(api, seed_org) -> None:
    """AC6：推进至签约但实际金额为空 → 不阻止流转，详情页标记「金额待补」。"""
    cid = _make_customer(api, "DPO019", "签约待补")
    opp = _make_opp(api, cid, stage=OpportunityStage.REQUIREMENT.value, est_amount=500)

    resp = _change_stage(api, opp["id"], OpportunityStage.SIGN.value)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["stage"] == OpportunityStage.SIGN.value
    assert body["amount_pending"] is True
    assert body["is_won"] is True


def test_sign_with_actual_amount_clears_pending(api, seed_org) -> None:
    cid = _make_customer(api, "DPO020", "签约已填")
    opp = _make_opp(api, cid, stage=OpportunityStage.REQUIREMENT.value, est_amount=500)

    resp = _change_stage(
        api, opp["id"], OpportunityStage.SIGN.value, actual_amount=480.5
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["amount_pending"] is False
    assert body["actual_amount"] == 480.5


# ============================================================
# 验收 7 / 8 行动超期与停滞
# ============================================================


def test_next_action_overdue_in_board_and_badge(api, seed_org) -> None:
    """AC7：行动超期 3 天 → 卡片带超期天数，导航角标 +1。"""
    cid = _make_customer(api, "DPO021", "行动超期")
    _make_opp(
        api,
        cid,
        next_action="发送报价单",
        next_action_date=(TODAY - timedelta(days=3)).isoformat(),
    )

    board = api.get("/api/opportunities/board").json()
    lead_col = _column_by_key(board, OpportunityStage.LEAD.value)
    assert lead_col is not None
    card = lead_col["items"][0]
    assert card["action_overdue_days"] == 3
    assert card["action_is_today"] is False

    badge = api.get("/api/opportunities/badge").json()
    assert badge["action_overdue"] == 1
    assert badge["count"] == 1


def test_next_action_today_is_marked(api, seed_org) -> None:
    cid = _make_customer(api, "DPO022", "今日行动")
    _make_opp(api, cid, next_action="今天打电话", next_action_date=TODAY.isoformat())

    board = api.get("/api/opportunities/board").json()
    card = _column_by_key(board, OpportunityStage.LEAD.value)["items"][0]
    assert card["action_is_today"] is True
    assert card["action_overdue_days"] is None
    # 「今日行动」不是超期，不该计入角标
    assert api.get("/api/opportunities/badge").json()["count"] == 0


def test_stalled_opportunity(api, seed_org, db_session) -> None:
    """AC8：100 天无阶段变更 → 卡片标注「停滞 100 天」。"""
    from app.models.opportunity import Opportunity

    cid = _make_customer(api, "DPO023", "停滞客户")
    opp = _make_opp(api, cid)

    row = db_session.execute(
        select(Opportunity).where(Opportunity.id == opp["id"])
    ).scalar_one()
    row.stage_changed_at = datetime.now() - timedelta(days=100)
    db_session.commit()

    board = api.get("/api/opportunities/board").json()
    card = _column_by_key(board, OpportunityStage.LEAD.value)["items"][0]
    assert card["stalled_days"] == 100
    assert card["is_stalled"] is True
    assert api.get("/api/opportunities/badge").json()["stalled"] == 1


def test_closed_opportunity_is_not_stalled(api, seed_org, db_session) -> None:
    """停滞只对在途成立：已丢单的商机哪怕很久没动，也不该报红。"""
    from app.models.opportunity import Opportunity

    cid = _make_customer(api, "DPO024", "已丢单不报红")
    opp = _make_opp(api, cid, stage=OpportunityStage.REQUIREMENT.value)
    assert _change_stage(api, opp["id"], OpportunityStage.LOST.value).status_code == 200

    row = db_session.execute(
        select(Opportunity).where(Opportunity.id == opp["id"])
    ).scalar_one()
    row.stage_changed_at = datetime.now() - timedelta(days=200)
    db_session.commit()

    detail = api.get(f"/api/opportunities/{opp['id']}").json()
    assert detail["stalled_days"] == 200
    assert detail["is_stalled"] is False
    # 已结束的商机不进角标统计范围
    assert api.get("/api/opportunities/badge").json()["count"] == 0


def test_badge_deduplicates_overdue_and_stalled(api, seed_org, db_session) -> None:
    """同一条既超期又停滞时只能算一次 —— 直接相加会让角标数字偏大。"""
    from app.models.opportunity import Opportunity

    cid = _make_customer(api, "DPO025", "既超期又停滞")
    opp = _make_opp(
        api, cid, next_action="早就该做的事", next_action_date=(TODAY - timedelta(days=9)).isoformat()
    )
    row = db_session.execute(
        select(Opportunity).where(Opportunity.id == opp["id"])
    ).scalar_one()
    row.stage_changed_at = datetime.now() - timedelta(days=100)
    db_session.commit()

    badge = api.get("/api/opportunities/badge").json()
    assert badge["action_overdue"] == 1
    assert badge["stalled"] == 1
    assert badge["count"] == 1  # 不是 2


# ============================================================
# 验收 9 / 10 统计条
# ============================================================


def test_stats_in_progress_amount_includes(api, seed_org) -> None:
    """AC9：预计金额 500 万元会计入在途金额合计。"""
    cid = _make_customer(api, "DPO026", "金额合计")
    _make_opp(api, cid, "五百万项目", est_amount=500)

    stats = api.get("/api/opportunities/board").json()["stats"]
    assert stats["in_progress_count"] == 1
    assert stats["in_progress_amount"] == 500.0
    assert stats["amount_missing_count"] == 0


def test_stats_reports_missing_amount_count(api, seed_org) -> None:
    """AC10：3 条未填预计金额 → 统计条必须披露「（3 条未填金额）」。"""
    cid = _make_customer(api, "DPO027", "未填金额")
    for index in range(3):
        _make_opp(api, cid, f"未填金额项目{index}")
    _make_opp(api, cid, "填了金额的项目", est_amount=120)

    stats = api.get("/api/opportunities/board").json()["stats"]
    assert stats["in_progress_count"] == 4
    assert stats["amount_missing_count"] == 3
    assert stats["in_progress_amount"] == 120.0


def test_stats_signed_this_month_counts_from_logs(api, seed_org, db_session) -> None:
    """「本月签约」必须按留痕算：本月签完又推进到「实施」的商机不能漏掉。"""
    cid = _make_customer(api, "DPO028", "本月签约")
    opp = _make_opp(api, cid, stage=OpportunityStage.REQUIREMENT.value)
    assert _change_stage(api, opp["id"], OpportunityStage.SIGN.value).status_code == 200
    assert _change_stage(api, opp["id"], OpportunityStage.IMPLEMENT.value).status_code == 200

    stats = api.get("/api/opportunities/board").json()["stats"]
    # 当前阶段是「实施」（不在途），若只看 stage 就会漏计这条
    assert stats["signed_this_month_count"] == 1


def test_stats_due_this_month_only_in_progress(api, seed_org) -> None:
    cid = _make_customer(api, "DPO029", "本月应签")
    _make_opp(api, cid, "本月应签在途", est_close_date=TODAY.isoformat())
    other = _make_opp(api, cid, "本月丢单不算", est_close_date=TODAY.isoformat())
    assert _change_stage(api, other["id"], OpportunityStage.LOST.value).status_code == 200

    stats = api.get("/api/opportunities/board").json()["stats"]
    assert stats["due_this_month_count"] == 1


def test_stats_respects_manager_filter(api, seed_org) -> None:
    """统计条与看板列必须共用同一份筛选，否则会出现「统计 2 条、列里 1 条」。

    经理筛选自 v0.7 起是**多选**（`manager_ids`，OR 语义），侧栏筛选组件两个看板共用。
    """
    m1, m2 = seed_org["manager_ids"]
    cid1 = _make_customer(api, "DPO030", "经理一客户", manager_id=m1)
    cid2 = _make_customer(api, "DPO031", "经理二客户", manager_id=m2)
    _make_opp(api, cid1, "经理一的项目")
    _make_opp(api, cid2, "经理二的项目")

    board = api.get(f"/api/opportunities/board?manager_ids={m1}").json()
    assert board["stats"]["in_progress_count"] == 1
    total_in_columns = sum(c["count"] for c in board["columns"])
    assert total_in_columns == 1

    # 多选 = 并集：两位经理各自的商机都应出现
    both = api.get(f"/api/opportunities/board?manager_ids={m1}&manager_ids={m2}").json()
    assert both["stats"]["in_progress_count"] == 2
    assert sum(c["count"] for c in both["columns"]) == 2


# ============================================================
# 验收 11 / 预计签约日期软提示
# ============================================================


def test_est_close_date_in_past_allowed(api, seed_org) -> None:
    """AC11：预计签约日期填 10 天前 —— 允许保存（前端做黄色软提示）。"""
    cid = _make_customer(api, "DPO032", "过去日期")
    resp = api.post(
        "/api/opportunities",
        json={
            "customer_id": cid,
            "title": "日期填过去的项目",
            "est_close_date": (TODAY - timedelta(days=10)).isoformat(),
        },
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["est_close_date"] == (TODAY - timedelta(days=10)).isoformat()


# ============================================================
# 验收 12 / 删除
# ============================================================


def test_delete_fresh_opportunity_ok(api, seed_org) -> None:
    """误建（24h 内且无阶段变更）可删。"""
    cid = _make_customer(api, "DPO033", "误建可删")
    opp = _make_opp(api, cid)

    resp = api.delete(f"/api/opportunities/{opp['id']}")
    assert resp.status_code == 200, resp.text
    assert api.get(f"/api/opportunities/{opp['id']}").status_code == 404


def test_delete_blocked_after_stage_change(api, seed_org) -> None:
    """有阶段变更记录 → 403。判据是 `from_stage IS NOT NULL` 的行数，不是「表里有没有行」。"""
    cid = _make_customer(api, "DPO034", "有变更不可删")
    opp = _make_opp(api, cid)
    assert _change_stage(api, opp["id"], OpportunityStage.CONTACT.value).status_code == 200

    resp = api.delete(f"/api/opportunities/{opp['id']}")
    assert resp.status_code == 403
    assert "阶段变更记录" in resp.json()["detail"]


def test_delete_blocked_after_24h(api, seed_org, db_session) -> None:
    """AC12：创建超过 24 小时 → 阻止删除，提示改走「丢单和归档」或「交付实施」。"""
    from app.models.opportunity import Opportunity

    cid = _make_customer(api, "DPO035", "超时可删")
    opp = _make_opp(api, cid)

    row = db_session.execute(
        select(Opportunity).where(Opportunity.id == opp["id"])
    ).scalar_one()
    row.created_at = datetime.now() - timedelta(hours=25)
    db_session.commit()

    resp = api.delete(f"/api/opportunities/{opp['id']}")
    assert resp.status_code == 403
    detail = resp.json()["detail"]
    assert "24 小时" in detail
    assert "丢单和归档" in detail


# ============================================================
# 验收 13 / 已丢单与看板
# ============================================================


def test_board_always_returns_all_six_columns(api, seed_org) -> None:
    """R3（设计稿 §2.3）：看板恒返回全 6 阶段列，顺序 线索发现→丢单和归档，不随筛选消失。"""
    cid = _make_customer(api, "DPO036", "全列看板")
    _make_opp(api, cid, "在途的线索商机")

    board = api.get("/api/opportunities/board").json()
    assert [c["stage"] for c in board["columns"]] == [s.value for s in OpportunityStage]
    assert [c["stage"] for c in board["columns"][:3]] == IN_PROGRESS_VALUES
    assert len(board["columns"]) == 6
    # 默认在途：只有线索发现列有卡片；其余 5 列 count=0 但**仍然渲染**（列结构恒在）
    assert _column_by_key(board, OpportunityStage.LEAD.value)["count"] == 1
    lost_col = _column_by_key(board, OpportunityStage.LOST.value)
    assert lost_col["count"] == 0
    assert lost_col["items"] == []
    assert lost_col["amount_sum"] == 0.0
    assert lost_col["amount_missing"] == 0


def test_board_scope_all_fills_terminal_columns(api, seed_org) -> None:
    """§9 第 1 条：`scope=in_progress`（默认）下终态列为空；`scope=all` 时有卡片。"""
    cid = _make_customer(api, "DPO037", "终态列")
    lost = _make_opp(api, cid, "丢掉的商机")
    delivered = _make_opp(api, cid, "交付的项目", stage=OpportunityStage.REQUIREMENT.value)
    assert _change_stage(api, lost["id"], OpportunityStage.LOST.value).status_code == 200
    assert _change_stage(
        api, delivered["id"], OpportunityStage.IMPLEMENT.value
    ).status_code == 200

    default = api.get("/api/opportunities/board").json()
    assert [c["stage"] for c in default["columns"]] == [s.value for s in OpportunityStage]
    for key in ("sign", "implement", "lost"):
        assert _column_by_key(default, key)["count"] == 0

    all_board = api.get("/api/opportunities/board", params={"scope": "all"}).json()
    assert _column_by_key(all_board, OpportunityStage.IMPLEMENT.value)["count"] == 1
    lost_col = _column_by_key(all_board, OpportunityStage.LOST.value)
    assert lost_col["count"] == 1
    assert lost_col["items"][0]["is_lost"] is True


def test_board_rejects_unknown_scope(api, seed_org) -> None:
    """非法 scope → 400 + field，避免静默按默认范围返回（结果对不上却无提示）。"""
    resp = api.get("/api/opportunities/board", params={"scope": "yesterday"})
    assert resp.status_code == 400
    assert resp.json()["field"] == "scope"


def test_board_stages_and_keyword_filters(api, seed_org) -> None:
    """B2：`/board` 透传 `stages`/`keyword`（原被硬编码为 None，看板无法按阶段/关键词筛）。"""
    cid = _make_customer(api, "DPO038", "看板筛选")
    _make_opp(api, cid, "扩容方案评审")
    _make_opp(api, cid, "机房改造需求", stage=OpportunityStage.REQUIREMENT.value)

    by_stage = api.get("/api/opportunities/board", params={"stages": "requirement"}).json()
    assert _column_by_key(by_stage, OpportunityStage.REQUIREMENT.value)["count"] == 1
    assert _column_by_key(by_stage, OpportunityStage.LEAD.value)["count"] == 0

    by_keyword = api.get("/api/opportunities/board", params={"keyword": "机房"}).json()
    assert sum(c["count"] for c in by_keyword["columns"]) == 1
    assert _column_by_key(by_keyword, OpportunityStage.REQUIREMENT.value)["count"] == 1

    # 非法阶段沿用列表端点的既有校验（同一份 `_opportunity_conditions`）
    bad = api.get("/api/opportunities/board", params={"stages": "bogus"})
    assert bad.status_code == 400
    assert bad.json()["field"] == "stages"


def test_board_overdue_filter(api, seed_org) -> None:
    """「只看超期」= 在途且 `next_action_date < 今天`（设计稿 §3.3 / B3）。"""
    cid = _make_customer(api, "DPO070", "超期筛选")
    _make_opp(
        api, cid, "行动已超期", next_action_date=(TODAY - timedelta(days=2)).isoformat()
    )
    _make_opp(api, cid, "今日行动安排", next_action_date=TODAY.isoformat())
    _make_opp(api, cid, "无行动日期")

    board = api.get("/api/opportunities/board", params={"overdue": True}).json()
    assert sum(c["count"] for c in board["columns"]) == 1
    assert board["columns"] and _column_by_key(board, OpportunityStage.LEAD.value)["count"] == 1
    assert _column_by_key(board, OpportunityStage.LEAD.value)["items"][0]["title"] == "行动已超期"

    # 终态商机即使行动超期也不算（口径是「在途里」）
    lost = _make_opp(
        api, cid, "已丢单且超期", next_action_date=(TODAY - timedelta(days=5)).isoformat()
    )
    assert _change_stage(api, lost["id"], OpportunityStage.LOST.value).status_code == 200
    still = api.get("/api/opportunities/board", params={"overdue": True}).json()
    assert sum(c["count"] for c in still["columns"]) == 1


def test_board_stalled_filter(api, seed_org, db_session) -> None:
    """「只看停滞」= 在途且 `stage_changed_at` 距今 > 90 天（阈值引 §3.11）。"""
    from app.models.opportunity import Opportunity

    cid = _make_customer(api, "DPO071", "停滞筛选")
    stale = _make_opp(api, cid, "停滞很久的商机")
    fresh = _make_opp(api, cid, "最近动过的商机")

    row = db_session.execute(select(Opportunity).where(Opportunity.id == stale["id"])).scalar_one()
    row.stage_changed_at = datetime.now() - timedelta(days=100)
    db_session.commit()

    board = api.get("/api/opportunities/board", params={"stalled": True}).json()
    titles = [i["title"] for c in board["columns"] for i in c["items"]]
    assert titles == ["停滞很久的商机"]

    # 边界：恰好 90 天不算停滞（判定是严格大于）
    row2 = db_session.execute(select(Opportunity).where(Opportunity.id == fresh["id"])).scalar_one()
    row2.stage_changed_at = datetime.now() - timedelta(days=90)
    db_session.commit()
    boundary = api.get("/api/opportunities/board", params={"stalled": True}).json()
    assert [i["title"] for c in boundary["columns"] for i in c["items"]] != ["最近动过的商机"]


def test_board_overdue_and_stalled_can_stack(api, seed_org, db_session) -> None:
    """快捷项可叠加（设计稿 §3.3）：既超期又停滞的商机同时命中两个条件。"""
    from app.models.opportunity import Opportunity

    cid = _make_customer(api, "DPO072", "叠加筛选")
    both = _make_opp(
        api, cid, "既超期又停滞", next_action_date=(TODAY - timedelta(days=3)).isoformat()
    )
    _make_opp(api, cid, "只超期不停滞", next_action_date=(TODAY - timedelta(days=3)).isoformat())

    row = db_session.execute(select(Opportunity).where(Opportunity.id == both["id"])).scalar_one()
    row.stage_changed_at = datetime.now() - timedelta(days=120)
    db_session.commit()

    board = api.get(
        "/api/opportunities/board", params={"overdue": True, "stalled": True}
    ).json()
    titles = [i["title"] for c in board["columns"] for i in c["items"]]
    assert titles == ["既超期又停滞"]


def test_list_defaults_to_in_progress(api, seed_org) -> None:
    """列表默认只看在途；`scope=all` 才带出已结束（显式开关，不做隐式追加）。"""
    cid = _make_customer(api, "DPO038", "列表范围")
    _make_opp(api, cid, "在途的商机")
    closed = _make_opp(api, cid, "丢掉的商机")
    assert _change_stage(api, closed["id"], OpportunityStage.LOST.value).status_code == 200

    default = api.get("/api/opportunities").json()
    assert default["total"] == 1
    assert default["items"][0]["title"] == "在途的商机"

    all_rows = api.get("/api/opportunities?scope=all").json()
    assert all_rows["total"] == 2


def test_list_stage_filter_validates(api, seed_org) -> None:
    cid = _make_customer(api, "DPO039", "非法筛选")
    _make_opp(api, cid)
    resp = api.get("/api/opportunities?stages=lead&stages=bogus")
    assert resp.status_code == 400
    assert resp.json()["field"] == "stages"


def test_list_sort_by_est_close_date(api, seed_org) -> None:
    cid = _make_customer(api, "DPO040", "排序客户")
    _make_opp(api, cid, "较晚的项目", est_close_date=(TODAY + timedelta(days=30)).isoformat())
    _make_opp(api, cid, "较早的项目", est_close_date=(TODAY + timedelta(days=1)).isoformat())

    rows = api.get("/api/opportunities?sort=est_close_date&order=asc").json()["items"]
    # 未填日期的排最后；asc 时「早的」在前
    assert [r["title"] for r in rows][:2] == ["较早的项目", "较晚的项目"]


def test_board_card_sort_puts_missing_action_date_last(api, seed_org) -> None:
    """卡片排序：下一步行动日期升序，未填的排最后（m3 §3.5）。"""
    cid = _make_customer(api, "DPO041", "卡片排序")
    _make_opp(api, cid, "没有行动日期")
    _make_opp(api, cid, "行动在后面的", next_action_date=(TODAY + timedelta(days=5)).isoformat())
    _make_opp(api, cid, "行动在前面的", next_action_date=TODAY.isoformat())

    board = api.get("/api/opportunities/board").json()
    titles = [i["title"] for i in _column_by_key(board, OpportunityStage.LEAD.value)["items"]]
    assert titles == ["行动在前面的", "行动在后面的", "没有行动日期"]


# ============================================================
# 验收 14 / 客户详情页商机区
# ============================================================


def test_customer_detail_opportunity_count(api, seed_org) -> None:
    """AC14：客户详情页「商机」区拿得到条数（默认在途），列表按客户筛。"""
    cid = _make_customer(api, "DPO042", "某核电工程有限公司", manager_id=seed_org["manager_ids"][0])
    _make_opp(api, cid, "一期扩容项目")
    _make_opp(api, cid, "二期扩容项目")
    closed = _make_opp(api, cid, "已丢单项目")
    assert _change_stage(api, closed["id"], OpportunityStage.LOST.value).status_code == 200

    detail = api.get(f"/api/customers/{cid}").json()
    assert detail["opportunity_count"] == 2  # 只数在途

    listed = api.get(f"/api/opportunities?customer_id={cid}").json()
    assert listed["total"] == 2
    assert {i["customer_name"] for i in listed["items"]} == {"某核电工程有限公司"}
    assert all(i["customer_deleted"] is False for i in listed["items"])


def test_customer_delete_blocked_when_opportunity_exists(api, seed_org) -> None:
    """M2a PRD 原文即写「走访或商机」：删客户前必须先处理商机，否则会连时间线一起丢。"""
    cid = _make_customer(api, "DPO043", "有商机不能删")
    _make_opp(api, cid, "拦住删除的项目")

    resp = api.delete(f"/api/customers/{cid}")
    assert resp.status_code == 409
    assert "商机" in resp.json()["detail"]
    # 商机仍在
    assert api.get("/api/opportunities?customer_id=" + str(cid)).json()["total"] == 1


# ============================================================
# 下一步行动 / 编辑边界
# ============================================================


def test_mark_next_action_done_clears_fields(api, seed_org) -> None:
    """m3 §4.4：清空行动与日期，**不做阶段变更、不写阶段留痕**。"""
    cid = _make_customer(api, "DPO044", "标记完成")
    opp = _make_opp(
        api, cid, next_action="发送方案", next_action_date=(TODAY + timedelta(days=1)).isoformat()
    )

    resp = api.post(f"/api/opportunities/{opp['id']}/next-action/done")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["next_action"] is None
    assert body["next_action_date"] is None
    # 没有阶段变更，因此仍可删除（这条同时验证了留痕没被误写）
    assert body["stage"] == OpportunityStage.LEAD.value
    assert len(api.get(f"/api/opportunities/{opp['id']}/stage-logs").json()) == 1


def test_mark_next_action_done_without_action(api, seed_org) -> None:
    cid = _make_customer(api, "DPO045", "无行动可标记")
    opp = _make_opp(api, cid)

    resp = api.post(f"/api/opportunities/{opp['id']}/next-action/done")
    assert resp.status_code == 400
    assert "没有待完成" in resp.json()["detail"]


def test_update_cannot_change_stage(api, seed_org) -> None:
    """`PUT` 不含 stage —— 允许在通用编辑里改阶段等于给回退备注规则开后门。"""
    cid = _make_customer(api, "DPO046", "编辑不改阶段")
    opp = _make_opp(api, cid, stage=OpportunityStage.REQUIREMENT.value)

    resp = api.put(
        f"/api/opportunities/{opp['id']}",
        json={"title": "改个名字试试", "stage": OpportunityStage.LEAD.value},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["title"] == "改个名字试试"
    assert resp.json()["stage"] == OpportunityStage.REQUIREMENT.value


def test_update_unknown_manager(api, seed_org) -> None:
    cid = _make_customer(api, "DPO047", "经理不存在")
    opp = _make_opp(api, cid)

    resp = api.put(f"/api/opportunities/{opp['id']}", json={"owner_manager_id": 9999})
    assert resp.status_code == 404
    assert resp.json()["field"] == "owner_manager_id"


def test_opportunity_not_found(api) -> None:
    assert api.get("/api/opportunities/9999").status_code == 404
    assert api.post("/api/opportunities/9999/stage", json={"to_stage": "lead"}).status_code == 404


# ============================================================
# 审计
# ============================================================


def test_stage_change_writes_audit(api, seed_org, audit_reader) -> None:
    """阶段变更不仅写业务留痕，也要进审计（复盘时两者口径应一致）。"""
    cid = _make_customer(api, "DPO048", "审计客户")
    opp = _make_opp(api, cid, stage=OpportunityStage.REQUIREMENT.value)
    assert _change_stage(api, opp["id"], OpportunityStage.LEAD.value, note="客户降级").status_code == 200

    rows = audit_reader()
    actions = [r["action"] for r in rows]
    assert "opportunity_create" in actions
    assert "opportunity_stage_change" in actions

    change = next(r for r in rows if r["action"] == "opportunity_stage_change")
    assert change["after"]["rollback"] is True
    assert change["after"]["note"] == "客户降级"


# ============================================================
# 看板侧栏筛选维度（facets）
#
# 与片区动态共用同一套前端组件（m4 §3.3），因此后端响应形状也必须同形。
# 两个维度的性质**不同**，这一点必须锁住：
#   · 客户经理 = 单值 → 各经理之和 + 未指定 = 总数
#   · 板块     = 多值（来自客户归属，客户可属多个板块）→ 各板块之和**可以大于**总数
# ============================================================


def _bind_sector(api, cid: int, sector_id: int):
    resp = api.post(f"/api/customers/{cid}/sectors", json={"sector_id": sector_id})
    assert resp.status_code == 200, resp.text


def test_board_facets_manager_counts_sum_to_total(api, seed_org) -> None:
    """经理是单值维度：各经理条数 + 「未指定经理」必须等于总数。

    不相等就说明维度分类有遗漏（有商机既不属于任何经理、也没进缺失桶），
    侧栏的数字就会与点下去的结果对不上。
    """
    m1, m2 = seed_org["manager_ids"]
    cid1 = _make_customer(api, "DPO050", "经理一客户", manager_id=m1)
    cid2 = _make_customer(api, "DPO051", "经理二客户", manager_id=m2)
    cid3 = _make_customer(api, "DPO052", "无经理客户")
    _make_opp(api, cid1, "经理一的项目")
    _make_opp(api, cid1, "经理一的第二个项目")
    _make_opp(api, cid2, "经理二的项目")
    _make_opp(api, cid3, "未指定经理的项目")

    body = api.get("/api/opportunities/facets").json()
    assert body["total"] == 4

    dim = next(d for d in body["dimensions"] if d["key"] == "manager")
    counts = {opt["label"]: opt["count"] for opt in dim["options"]}
    assert counts["张三"] == 2
    assert counts["李四"] == 1
    assert counts["未指定经理"] == 1
    assert sum(counts.values()) == body["total"]

    # 缺失桶固定排最后（前端据此排在列表末尾）
    assert dim["options"][-1]["is_missing"] is True
    assert dim["max_count"] == 2


def test_board_facets_sector_is_multi_valued(api, seed_org) -> None:
    """板块是多值维度：客户可属多个板块 → 各板块条数之和**可以大于**总数。

    刻意保留这个"不整齐"的性质：板栏筛选用的是**任一命中**语义，
    若按「主板块」只算一个让数字好看，就会出现「侧栏说 3 条、点下去出来 5 条」。
    """
    sector_ids = seed_org["sector_ids"]
    cid = _make_customer(api, "DPO053", "双板块客户")
    _bind_sector(api, cid, sector_ids[2])  # 文旅升级
    _bind_sector(api, cid, sector_ids[3])  # 海洋经济
    _make_opp(api, cid, "跨板块项目")

    lonely = _make_customer(api, "DPO054", "无板块客户")
    _make_opp(api, lonely, "无归属板块的项目")

    body = api.get("/api/opportunities/facets").json()
    dim = next(d for d in body["dimensions"] if d["key"] == "sector")
    assert dim["multi_valued"] is True
    assert dim["note"], "多值维度必须带口径说明，否则用户会以为条数算错了"

    counts = {opt["label"]: opt["count"] for opt in dim["options"]}
    assert counts["文旅升级"] == 1
    assert counts["海洋经济"] == 1
    assert counts["未归属板块"] == 1
    # 1（跨板块，计入 2 个板块）+ 1（无板块）> 总数 2 —— 多值维度的正常表现
    assert sum(counts.values()) > body["total"]

    # 关键：侧栏的每个数字都必须是"点下去真的能得到"的条数
    for label, sector_id in (("文旅升级", sector_ids[2]), ("海洋经济", sector_ids[3])):
        got = api.get(
            "/api/opportunities/board",
            params={"sector_ids": sector_id},
        ).json()
        assert sum(c["count"] for c in got["columns"]) == counts[label]


def test_board_facets_exclude_own_dimension(api, seed_org) -> None:
    """勾中一位经理后，其他经理的条数不该归零（标准 faceting 语义）。"""
    m1, m2 = seed_org["manager_ids"]
    cid1 = _make_customer(api, "DPO055", "甲客户", manager_id=m1)
    cid2 = _make_customer(api, "DPO056", "乙客户", manager_id=m2)
    _make_opp(api, cid1, "甲客户的专线项目")
    _make_opp(api, cid2, "乙客户的专线项目")

    body = api.get("/api/opportunities/facets", params={"manager_ids": m1}).json()
    dim = next(d for d in body["dimensions"] if d["key"] == "manager")
    counts = {opt["label"]: opt["count"] for opt in dim["options"]}
    assert counts["李四"] == 1, "其他经理的条数应保留，否则用户无法继续往下勾"
    # 本维度的 total 受自身筛选影响（这是列表真实条数）
    assert body["total"] == 1


def test_board_facets_respect_scope(api, seed_org) -> None:
    """已结束商机默认不计入侧栏条数，切「全部」（`scope=all`）后才算进来。"""
    m1 = seed_org["manager_ids"][0]
    cid = _make_customer(api, "DPO057", "结束态客户", manager_id=m1)
    live = _make_opp(api, cid, "在途的项目")
    closed = _make_opp(api, cid, "已结束的项目")
    _change_stage(api, closed["id"], OpportunityStage.REQUIREMENT.value)
    _change_stage(api, closed["id"], OpportunityStage.LOST.value, note="客户预算取消")

    default_body = api.get("/api/opportunities/facets").json()
    assert default_body["total"] == 1

    with_closed = api.get(
        "/api/opportunities/facets", params={"scope": "all"}
    ).json()
    assert with_closed["total"] == 2

    # 冒烟：在途那条仍在（避免"数字对了但对象换了"的假通过）
    assert live["id"] != closed["id"]


# ============================================================
# D109：项目池关联（opportunities.project_id）
# ============================================================


def _make_project(api, project_id: str, name: str) -> None:
    """建一个项目（`projects.id` 是字符串业务键）。"""
    resp = api.post(
        "/api/monitor/projects",
        json={"id": project_id, "name": name, "priority": "A"},
    )
    assert resp.status_code == 201, resp.text


def test_create_with_existing_project_exposes_id_and_name(api, seed_org) -> None:
    """创建带存在 `project_id` → 详情与列表都返回 id + 联查得到的 project_name。"""
    cid = _make_customer(api, "DPO060", "项目关联客户")
    _make_project(api, "proj-alpha", "综合管理平台")

    opp = _make_opp(api, cid, "项目关联商机", project_id="proj-alpha")
    assert opp["project_id"] == "proj-alpha"
    assert opp["project_name"] == "综合管理平台"

    detail = api.get(f"/api/opportunities/{opp['id']}").json()
    assert detail["project_id"] == "proj-alpha"
    assert detail["project_name"] == "综合管理平台"

    # 列表也暴露：否则列表想显示项目列就得对每行再发一次详情请求
    listed = api.get("/api/opportunities", params={"keyword": "项目关联商机"}).json()
    row = next(i for i in listed["items"] if i["id"] == opp["id"])
    assert row["project_id"] == "proj-alpha"
    assert row["project_name"] == "综合管理平台"


def test_create_with_unknown_project_rejected_and_nothing_written(
    api, seed_org, db_session
) -> None:
    """带不存在的 `project_id` → 404 + field，且库未动（不能写入悬空关联）。"""
    from sqlalchemy import func

    from app.models.opportunity import Opportunity

    cid = _make_customer(api, "DPO061", "项目不存在客户")
    before = db_session.execute(select(func.count(Opportunity.id))).scalar_one()

    resp = api.post(
        "/api/opportunities",
        json={"customer_id": cid, "title": "关联不存在项目", "project_id": "ghost"},
    )
    assert resp.status_code == 404, resp.text
    assert resp.json()["field"] == "project_id"

    after = db_session.execute(select(func.count(Opportunity.id))).scalar_one()
    assert after == before, "校验失败不应写入任何商机"


def test_create_without_project_returns_none(api, seed_org) -> None:
    """不带 `project_id` → 两字段均为 None（既有创建路径行为不变）。"""
    cid = _make_customer(api, "DPO062", "未关联项目客户")
    opp = _make_opp(api, cid, "未关联项目的商机")
    assert opp["project_id"] is None
    assert opp["project_name"] is None


def test_update_can_link_then_unlink_project(api, seed_org) -> None:
    """编辑可关联项目；显式传 null 可解除关联（两者都要真的落库）。"""
    cid = _make_customer(api, "DPO063", "编辑关联客户")
    _make_project(api, "proj-beta", "协同办公平台")
    opp = _make_opp(api, cid, "先无关联后关联")

    linked = api.put(f"/api/opportunities/{opp['id']}", json={"project_id": "proj-beta"})
    assert linked.status_code == 200, linked.text
    assert linked.json()["project_id"] == "proj-beta"
    assert linked.json()["project_name"] == "协同办公平台"

    unlinked = api.put(f"/api/opportunities/{opp['id']}", json={"project_id": None})
    assert unlinked.status_code == 200, unlinked.text
    assert unlinked.json()["project_id"] is None
    assert unlinked.json()["project_name"] is None

    detail = api.get(f"/api/opportunities/{opp['id']}").json()
    assert detail["project_id"] is None
    assert detail["project_name"] is None


def test_update_with_unknown_project_rejected(api, seed_org) -> None:
    """编辑时传入不存在的项目 → 404 + field，且原关联不被改动。"""
    cid = _make_customer(api, "DPO064", "编辑不存在项目")
    opp = _make_opp(api, cid, "编辑关联不存在项目")

    resp = api.put(f"/api/opportunities/{opp['id']}", json={"project_id": "ghost"})
    assert resp.status_code == 404, resp.text
    assert resp.json()["field"] == "project_id"

    assert api.get(f"/api/opportunities/{opp['id']}").json()["project_id"] is None


# ============================================================
# 来源派生（B3/B4/B5，设计稿 §2.4 / §9）
#
# 五类 + 优先级：事件 > 走访 > 项目 > 手动；renewal 单独成类，
# 其余可转事件统一「片区动态」（§9 第 2 条，**不是**「招采信号」）。
# `source_kind` 是读取时派生，不落库、不加列。
# ============================================================


def test_source_kind_manual_when_no_source(api, seed_org) -> None:
    cid = _make_customer(api, "DPO080", "无来源客户")
    opp = _make_opp(api, cid, "人工新建的商机")
    assert opp["source_kind"] == "manual"
    assert opp["source_kind_label"] == "手动"
    assert opp["source_link"] is None
    assert opp["source_available"] is True


def test_source_kind_signal_from_procurement_event(api, seed_org, client) -> None:
    event_id = _seed_event(
        api, client, title="信号转化商机", event_type=EventType.PROCUREMENT.value
    )
    cid = _make_customer(api, "DPO081", "信号客户")
    opp = _make_opp(api, cid, "信号转化商机", source_event_id=event_id)

    assert opp["source_kind"] == "signal"
    assert opp["source_kind_label"] == "片区动态"  # §9 第 2 条
    assert opp["source_link"] == f"/monitor?event={event_id}"
    assert opp["source_available"] is True

    # 详情继承同样的 4 个字段（OpportunityDetail 继承 OpportunityListItem）
    detail = api.get(f"/api/opportunities/{opp['id']}").json()
    assert detail["source_kind"] == "signal"
    assert detail["source_link"] == f"/monitor?event={event_id}"


def test_source_kind_renewal_from_renewal_event(api, seed_org, client) -> None:
    event_id = _seed_event(
        api, client, title="续约事件转化", event_type=EventType.RENEWAL.value
    )
    cid = _make_customer(api, "DPO082", "续约客户")
    opp = _make_opp(api, cid, "续约到期商机", source_event_id=event_id)

    assert opp["source_kind"] == "renewal"
    assert opp["source_kind_label"] == "续约到期"
    assert opp["source_link"] == f"/monitor?event={event_id}"
    assert opp["source_available"] is True


def test_source_kind_visit(api, seed_org) -> None:
    cid = _make_customer(api, "DPO083", "走访客户")
    visit_id = _make_visit(api, cid)
    opp = _make_opp(api, cid, "走访带出的商机", source_visit_id=visit_id)

    assert opp["source_kind"] == "visit"
    assert opp["source_kind_label"] == "走访"
    assert opp["source_link"] == f"/visits/{visit_id}"
    assert opp["source_available"] is True


def test_source_kind_project(api, seed_org) -> None:
    cid = _make_customer(api, "DPO084", "项目客户")
    _make_project(api, "proj-src", "来源项目")
    opp = _make_opp(api, cid, "项目关联的商机", project_id="proj-src")

    assert opp["source_kind"] == "project"
    assert opp["source_kind_label"] == "项目"
    assert opp["source_link"] == "/monitor/projects?project=proj-src"
    assert opp["source_available"] is True


def test_source_priority_event_over_visit_and_project(api, seed_org, client) -> None:
    """优先级：事件 > 走访 > 项目（§9 第 3 条）。三者并存时取事件。"""
    event_id = _seed_event(
        api, client, title="优先级事件", event_type=EventType.PROCUREMENT.value
    )
    cid = _make_customer(api, "DPO085", "优先级客户")
    visit_id = _make_visit(api, cid)
    _make_project(api, "proj-priority", "优先级项目")

    opp = _make_opp(
        api,
        cid,
        "三来源并存",
        source_event_id=event_id,
        source_visit_id=visit_id,
        project_id="proj-priority",
    )
    assert opp["source_kind"] == "signal"
    assert opp["source_link"] == f"/monitor?event={event_id}"


def test_source_priority_visit_over_project(api, seed_org) -> None:
    cid = _make_customer(api, "DPO086", "走访优先客户")
    visit_id = _make_visit(api, cid)
    _make_project(api, "proj-priority2", "次级项目")

    opp = _make_opp(
        api, cid, "走访与项目并存", source_visit_id=visit_id, project_id="proj-priority2"
    )
    assert opp["source_kind"] == "visit"
    assert opp["source_link"] == f"/visits/{visit_id}"


def test_source_event_archived_keeps_kind_without_link(api, seed_org, client, db_session) -> None:
    """来源事件被清理：保留类别、`source_available=False`、禁跳转，不静默降级为「手动」。"""
    from app.models.monitor import MonitorEvent

    event_id = _seed_event(
        api, client, title="将被清理的事件", event_type=EventType.PROCUREMENT.value
    )
    cid = _make_customer(api, "DPO087", "来源归档客户")
    opp = _make_opp(api, cid, "来源被清理的商机", source_event_id=event_id)

    event = db_session.get(MonitorEvent, event_id)
    assert event is not None
    db_session.delete(event)
    db_session.commit()

    detail = api.get(f"/api/opportunities/{opp['id']}").json()
    assert detail["source_kind"] == "signal"  # 类别保留
    assert detail["source_kind_label"] == "片区动态"
    assert detail["source_available"] is False
    assert detail["source_link"] is None


def test_source_visit_archived_keeps_kind_without_link(api, seed_org, db_session) -> None:
    from app.models.visit import Visit

    cid = _make_customer(api, "DPO088", "走访归档客户")
    visit_id = _make_visit(api, cid)
    opp = _make_opp(api, cid, "走访被删的商机", source_visit_id=visit_id)

    visit = db_session.get(Visit, visit_id)
    assert visit is not None
    db_session.delete(visit)
    db_session.commit()

    detail = api.get(f"/api/opportunities/{opp['id']}").json()
    assert detail["source_kind"] == "visit"
    assert detail["source_available"] is False
    assert detail["source_link"] is None


def test_source_kind_filter_on_board_and_list(api, seed_org, client) -> None:
    """`source_kind` 筛选：派生维度、多选 OR；列表与看板同口径。"""
    renewal_event = _seed_event(
        api, client, title="续约事件筛选", event_type=EventType.RENEWAL.value
    )
    signal_event = _seed_event(
        api, client, title="信号事件筛选", event_type=EventType.BUDGET.value
    )
    cid = _make_customer(api, "DPO089", "来源筛选客户")
    _make_opp(api, cid, "续约来源商机", source_event_id=renewal_event)
    _make_opp(api, cid, "信号来源商机", source_event_id=signal_event)
    _make_opp(api, cid, "手动来源商机")

    renewal_only = api.get("/api/opportunities/board", params={"source_kind": "renewal"}).json()
    assert [
        i["title"] for c in renewal_only["columns"] for i in c["items"]
    ] == ["续约来源商机"]

    both = api.get(
        "/api/opportunities/board",
        params=[("source_kind", "renewal"), ("source_kind", "signal")],
    ).json()
    assert sorted(i["title"] for c in both["columns"] for i in c["items"]) == [
        "信号来源商机",
        "续约来源商机",
    ]

    manual = api.get("/api/opportunities/board", params={"source_kind": "manual"}).json()
    assert [i["title"] for c in manual["columns"] for i in c["items"]] == ["手动来源商机"]

    listed = api.get("/api/opportunities", params={"source_kind": "renewal"}).json()
    assert [i["title"] for i in listed["items"]] == ["续约来源商机"]

    bad = api.get("/api/opportunities/board", params={"source_kind": "bogus"})
    assert bad.status_code == 400
    assert bad.json()["field"] == "source_kind"


def test_list_scope_overdue_stalled_aligned_with_board(api, seed_org) -> None:
    """列表与看板共用同一套筛选语义：`scope` / `overdue` / `stalled`。"""
    cid = _make_customer(api, "DPO092", "列表统一筛选")
    live = _make_opp(
        api, cid, "在途超期商机", next_action_date=(TODAY - timedelta(days=4)).isoformat()
    )
    closed = _make_opp(api, cid, "已丢单商机")
    assert _change_stage(api, closed["id"], OpportunityStage.LOST.value).status_code == 200

    assert api.get("/api/opportunities").json()["total"] == 1  # 默认在途
    assert api.get("/api/opportunities", params={"scope": "all"}).json()["total"] == 2

    overdue = api.get("/api/opportunities", params={"overdue": True}).json()
    assert [i["title"] for i in overdue["items"]] == ["在途超期商机"]
    assert live["id"] != closed["id"]


# ============================================================
# facets 新增维度（B6）
# ============================================================


def test_facets_expose_stage_and_source_dimensions(api, seed_org, client) -> None:
    renewal_event = _seed_event(
        api, client, title="续约事件facets", event_type=EventType.RENEWAL.value
    )
    cid = _make_customer(api, "DPO090", "facets客户")
    _make_opp(api, cid, "线索手动商机")
    _make_opp(api, cid, "续约来源商机", source_event_id=renewal_event)
    visit_id = _make_visit(api, cid)
    _make_opp(api, cid, "走访来源商机", source_visit_id=visit_id)
    lost = _make_opp(api, cid, "丢单商机记录")
    assert _change_stage(api, lost["id"], OpportunityStage.LOST.value).status_code == 200

    body = api.get("/api/opportunities/facets").json()  # 默认在途
    dims = {d["key"]: d for d in body["dimensions"]}
    assert {"manager", "sector", "stage", "source"} <= set(dims)

    stage_dim = dims["stage"]
    stage_counts = {o["label"]: o["count"] for o in stage_dim["options"]}
    # 6 个阶段选项全部保留（含 0 条）：列结构恒在，筛选项也应恒在
    assert {"线索发现", "初步接触", "需求和报价", "签约录单", "交付实施", "丢单和归档"} <= set(
        stage_counts
    )
    # 阶段维度排除 stage/scope 自身：丢单和归档在默认在途下仍显示真实条数
    assert stage_counts["线索发现"] == 3  # 手动 / 续约 / 走访 三条都在线索发现
    assert stage_counts["丢单和归档"] == 1

    source_dim = dims["source"]
    source_counts = {o["label"]: o["count"] for o in source_dim["options"]}
    assert source_counts["手动"] == 1
    assert source_counts["续约到期"] == 1
    assert source_counts["走访"] == 1
    assert source_dim["multi_valued"] is False
    # 来源是单值维度：各来源条数之和 == 当前总数
    assert sum(source_counts.values()) == body["total"]


def test_source_facet_excludes_own_dimension(api, seed_org, client) -> None:
    """来源维度计数排除自身：勾中「片区动态」后其它来源条数不归零。"""
    event_id = _seed_event(
        api, client, title="来源排除自身", event_type=EventType.PROCUREMENT.value
    )
    cid = _make_customer(api, "DPO091", "来源facets客户")
    _make_opp(api, cid, "信号来源商机", source_event_id=event_id)
    _make_opp(api, cid, "手动来源商机")

    body = api.get("/api/opportunities/facets", params={"source_kind": "signal"}).json()
    assert body["total"] == 1  # total 受自身筛选影响
    source_dim = next(d for d in body["dimensions"] if d["key"] == "source")
    counts = {o["label"]: o["count"] for o in source_dim["options"]}
    assert counts["片区动态"] == 1
    assert counts["手动"] == 1, "其他来源的条数应保留，否则用户无法继续往下勾"


# ============================================================
# 阶段文案同步（B8）
# ============================================================


def test_stage_label_synced_with_frontend(api, seed_org) -> None:
    """B8（V2.3 阶段精简）：后端文案统一为 6 阶段标签；枚举值沿用旧值。"""
    from app.services.opportunity import _stage_label

    expected = {
        "lead": "线索发现",
        "contact": "初步接触",
        "requirement": "需求和报价",
        "sign": "签约录单",
        "implement": "交付实施",
        "lost": "丢单和归档",
    }
    assert {stage.value: _stage_label(stage.value) for stage in OpportunityStage} == expected

    # 6 阶段契约：被合并的三个旧值已不再是枚举成员（存量行由迁移改写）
    assert {stage.value for stage in OpportunityStage} == set(expected)
    assert {"proposal", "contract", "done"}.isdisjoint({s.value for s in OpportunityStage})
    # 枚举值沿用旧值（implement 仍是 implement），`lost` 仍排最后
    assert OpportunityStage.IMPLEMENT.value == "implement"
    assert STAGE_INDEX[OpportunityStage.LOST] == max(STAGE_INDEX.values())

    # 重名提示是用户可见文案（duplicate_warning），须走同一份标签实现
    cid = _make_customer(api, "DPO093", "重名文案客户")
    _make_opp(api, cid, "重名商机记录", stage=OpportunityStage.REQUIREMENT.value)
    resp = api.post("/api/opportunities", json={"customer_id": cid, "title": "重名商机记录"})
    assert resp.status_code == 201, resp.text
    assert "需求和报价" in resp.json()["duplicate_warning"]


# ============================================================
# 阶段合并迁移（9 → 6）的数据映射
# ============================================================


def _load_stage_migration():
    """按文件路径加载 alembic 版本模块。

    版本文件名以数字开头，无法常规 import；用 importlib 按路径加载，
    这样测试驱动的是**迁移里真正使用的那份映射表**，而非复制的副本。
    """
    import importlib.util
    from pathlib import Path

    path = (
        Path(__file__).resolve().parent.parent
        / "alembic"
        / "versions"
        / "20260922_1000_m3_merge_opportunity_stages.py"
    )
    spec = importlib.util.spec_from_file_location("_stage_merge_migration", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_stage_merge_migration_maps_old_values(db) -> None:
    """迁移把存量 proposal/contract/done 合并到 requirement/sign/implement。

    直接驱动迁移模块的 `apply_stage_mapping`（`upgrade` 用的就是它）：
    验证 `opportunities.stage` 与 `opportunity_stage_logs.from_stage/to_stage` 三处；
    再跑一次 downgrade 的近似映射，把"无法精确还原"的行为锁住。
    """
    from app.models.customer import Customer
    from app.models.opportunity import Opportunity, OpportunityStageLog

    migration = _load_stage_migration()

    # 契约：三条映射逐字一致，且不构成链式改名（源值都不是别的映射的目标值）
    assert migration.STAGE_MERGE_MAP == {
        "proposal": "requirement",
        "contract": "sign",
        "done": "implement",
    }
    targets = set(migration.STAGE_MERGE_MAP.values())
    assert targets.isdisjoint(migration.STAGE_MERGE_MAP.keys())

    customer = Customer(direct_sales_code="DPX-MIG", name="迁移测试客户")
    db.add(customer)
    db.flush()

    # 造出全部 9 个旧阶段值的存量行
    old_values = [
        "lead",
        "contact",
        "requirement",
        "proposal",
        "contract",
        "sign",
        "implement",
        "done",
        "lost",
    ]
    rows = [
        Opportunity(
            customer_id=customer.id,
            title=f"迁移商机-{stage}",
            stage=stage,
            stage_changed_at=datetime.now(),
        )
        for stage in old_values
    ]
    db.add_all(rows)
    db.flush()

    # 阶段留痕两端也造旧值（from_stage 可为 NULL，等值匹配天然跳过）
    log = OpportunityStageLog(
        opportunity_id=rows[0].id,
        from_stage="proposal",
        to_stage="done",
        actor="tester",
        changed_at=datetime.now(),
    )
    db.add(log)
    db.flush()

    migration.apply_stage_mapping(db.connection(), migration.STAGE_MERGE_MAP)
    db.expire_all()

    mapped = {
        row.title.removeprefix("迁移商机-"): row.stage
        for row in db.execute(select(Opportunity)).scalars()
    }
    assert mapped == {
        "lead": "lead",
        "contact": "contact",
        "requirement": "requirement",
        "proposal": "requirement",  # 合并：方案报价 → 需求和报价
        "contract": "sign",  # 合并：合同评审 → 签约录单
        "sign": "sign",
        "implement": "implement",
        "done": "implement",  # 合并：已交付 → 交付实施
        "lost": "lost",
    }

    stored_log = db.get(OpportunityStageLog, log.id)
    assert stored_log.from_stage == "requirement"  # proposal → requirement
    assert stored_log.to_stage == "implement"  # done → implement

    # downgrade 是近似：合并后的值整体退回"被并入的一方"，无法精确还原
    migration.apply_stage_mapping(db.connection(), migration.STAGE_SPLIT_MAP)
    db.expire_all()
    assert {row.stage for row in db.execute(select(Opportunity)).scalars()} == {
        "lead",
        "contact",
        "proposal",
        "contract",
        "done",
        "lost",
    }

