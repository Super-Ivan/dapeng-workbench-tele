"""走访记录、跟进事项与提醒引擎（M2b）的接口级测试。

三处最容易写错、且错了很难发现的规则，各有一组测试守着：

1. **`last_visit_date` 的重算** —— 删/改走访后必须重算，否则客户会凭空"走访超期"；
2. **负责人写入时快照** —— 客户经理换人不得搬走历史归因（M5 积分的前提）；
3. **提醒幂等 + 按人聚合** —— 记录层逐事项、推送层逐人，两层粒度不能统一。
"""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select

TODAY = date.today()


def _make_customer(api, code: str, name: str, manager_id: int | None = None) -> int:
    payload = {"direct_sales_code": code, "name": name}
    if manager_id is not None:
        payload["manager_id"] = manager_id
    resp = api.post("/api/customers", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _make_visit(api, cid: int, *, days_ago: int = 0, follow_ups: list[dict] | None = None) -> dict:
    resp = api.post(
        "/api/visits",
        json={
            "customer_id": cid,
            "visit_date": (TODAY - timedelta(days=days_ago)).isoformat(),
            "our_participants": ["张三"],
            "summary": "与客户就专线扩容与下一阶段合作框架做了沟通，对方表示会内部评估。",
            "follow_ups": follow_ups or [],
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


# ============================================================
# 走访创建
# ============================================================


def test_create_visit_with_inline_follow_ups(api, seed_org) -> None:
    cid = _make_customer(api, "DPV001", "走访客户", manager_id=seed_org["manager_ids"][0])

    visit = _make_visit(
        api,
        cid,
        follow_ups=[
            {
                "content": "发送扩容方案与报价",
                "due_date": (TODAY + timedelta(days=2)).isoformat(),
                "priority": "high",
            },
            {
                "content": "约技术团队做一次现场勘查",
                "due_date": (TODAY + timedelta(days=5)).isoformat(),
            },
        ],
    )

    assert len(visit["follow_ups"]) == 2
    assert [f["status"] for f in visit["follow_ups"]] == ["pending", "pending"]
    # 内联事项的负责人跟随走访负责人（快照）
    assert {f["owner_manager_id"] for f in visit["follow_ups"]} == {seed_org["manager_ids"][0]}


def test_visit_updates_customer_last_visit_date(api, seed_org) -> None:
    cid = _make_customer(api, "DPV002", "最近走访")
    _make_visit(api, cid, days_ago=3)

    detail = api.get(f"/api/customers/{cid}").json()

    assert detail["last_visit_date"] == (TODAY - timedelta(days=3)).isoformat()
    assert detail["days_since_visit"] == 3
    assert detail["visit_count"] == 1


def test_older_visit_does_not_move_last_visit_date_backwards(api, seed_org) -> None:
    """补录一条更早的走访，不得把"最近走访日期"往回拉。"""
    cid = _make_customer(api, "DPV003", "补录客户")
    _make_visit(api, cid, days_ago=2)

    _make_visit(api, cid, days_ago=30)

    detail = api.get(f"/api/customers/{cid}").json()
    assert detail["last_visit_date"] == (TODAY - timedelta(days=2)).isoformat()
    assert detail["visit_count"] == 2


def test_future_visit_date_is_rejected(api, seed_org) -> None:
    cid = _make_customer(api, "DPV004", "未来走访")

    resp = api.post(
        "/api/visits",
        json={
            "customer_id": cid,
            "visit_date": (TODAY + timedelta(days=1)).isoformat(),
            "our_participants": ["张三"],
            "summary": "这条不该写进去，因为走访日期是明天，属于未来时间。",
        },
    )

    assert resp.status_code == 422


def test_summary_minimum_length_is_enforced(api, seed_org) -> None:
    cid = _make_customer(api, "DPV005", "摘要太短")

    resp = api.post(
        "/api/visits",
        json={
            "customer_id": cid,
            "visit_date": TODAY.isoformat(),
            "our_participants": ["张三"],
            "summary": "聊了聊",
        },
    )

    assert resp.status_code == 422


def test_blank_participants_are_rejected(api, seed_org) -> None:
    cid = _make_customer(api, "DPV006", "参与人空白")

    resp = api.post(
        "/api/visits",
        json={
            "customer_id": cid,
            "visit_date": TODAY.isoformat(),
            "our_participants": ["  ", ""],
            "summary": "我方参与人员清洗后为空，应该被拒绝而不是写入空数组。",
        },
    )

    assert resp.status_code == 422


# ============================================================
# 负责人快照（m2b §2.4）
# ============================================================


def test_owner_is_snapshotted_at_write_time(api, seed_org) -> None:
    """客户经理换人后，历史走访的归属**不变**（M5 积分能算对的前提）。"""
    zhang, li = seed_org["manager_ids"]
    cid = _make_customer(api, "DPV007", "换经理客户", manager_id=zhang)
    visit = _make_visit(api, cid)
    assert visit["owner_manager_id"] == zhang

    api.patch(f"/api/customers/{cid}", json={"manager_id": li})

    detail = api.get(f"/api/visits/{visit['id']}").json()
    assert detail["owner_manager_id"] == zhang, "历史走访归因不得随客户经理变更而搬家"

    # 新走访才取新经理
    new_visit = _make_visit(api, cid, days_ago=0)
    assert new_visit["owner_manager_id"] == li


def test_visit_filter_uses_owner_snapshot_not_current_manager(api, seed_org) -> None:
    zhang, li = seed_org["manager_ids"]
    cid = _make_customer(api, "DPV008", "筛选客户", manager_id=zhang)
    visit = _make_visit(api, cid)
    api.patch(f"/api/customers/{cid}", json={"manager_id": li})

    by_zhang = api.get("/api/visits", params={"owner_manager_id": zhang}).json()
    by_li = api.get("/api/visits", params={"owner_manager_id": li}).json()

    assert [v["id"] for v in by_zhang["items"]] == [visit["id"]]
    assert by_li["items"] == []


def test_explicit_owner_override_is_allowed(api, seed_org) -> None:
    """录入人可能代他人记录 —— 显式指定负责人必须能生效。"""
    zhang, li = seed_org["manager_ids"]
    cid = _make_customer(api, "DPV009", "代录客户", manager_id=zhang)

    resp = api.post(
        "/api/visits",
        json={
            "customer_id": cid,
            "visit_date": TODAY.isoformat(),
            "our_participants": ["张三", "李四"],
            "summary": "这次走访由李四主导，张三代为录入，负责人应记在李四名下。",
            "owner_manager_id": li,
        },
    )

    assert resp.json()["owner_manager_id"] == li


# ============================================================
# 走访删除与 last_visit_date 重算（验收 8）
# ============================================================


def test_delete_visit_keeps_follow_ups_as_standalone(api, seed_org) -> None:
    """删除走访默认**保留**其下跟进事项，转为独立事项（m2b §5.1）。"""
    cid = _make_customer(api, "DPV010", "删走访")
    visit = _make_visit(
        api,
        cid,
        follow_ups=[
            {"content": "发送正式报价单", "due_date": (TODAY + timedelta(days=1)).isoformat()}
        ],
    )
    fu_id = visit["follow_ups"][0]["id"]

    resp = api.post(f"/api/visits/{visit['id']}/delete", json={"delete_follow_ups": False})

    assert resp.status_code == 200
    remaining = api.get("/api/follow-ups").json()
    assert [f["id"] for f in remaining["items"]] == [fu_id]
    assert remaining["items"][0]["visit_id"] is None, "保留下来的事项应转为独立事项"


def test_delete_visit_with_follow_ups_flag_removes_them(api, seed_org) -> None:
    cid = _make_customer(api, "DPV011", "连删走访")
    visit = _make_visit(
        api,
        cid,
        follow_ups=[
            {"content": "这条应随走访一起删除", "due_date": (TODAY + timedelta(days=1)).isoformat()}
        ],
    )

    api.post(f"/api/visits/{visit['id']}/delete", json={"delete_follow_ups": True})

    assert api.get("/api/follow-ups").json()["total"] == 0


def test_last_visit_date_is_recomputed_after_deleting_latest_visit(api, seed_org) -> None:
    """删掉最新一条走访后，客户不得再显示为"刚刚走访过"。"""
    cid = _make_customer(api, "DPV012", "重算客户")
    _make_visit(api, cid, days_ago=40)
    latest = _make_visit(api, cid, days_ago=1)
    assert api.get(f"/api/customers/{cid}").json()["days_since_visit"] == 1

    api.post(f"/api/visits/{latest['id']}/delete", json={"delete_follow_ups": False})

    detail = api.get(f"/api/customers/{cid}").json()
    assert detail["days_since_visit"] == 40
    assert detail["last_visit_date"] == (TODAY - timedelta(days=40)).isoformat()


def test_last_visit_date_becomes_null_after_deleting_all_visits(api, seed_org) -> None:
    cid = _make_customer(api, "DPV013", "全删客户")
    visit = _make_visit(api, cid, days_ago=5)

    api.post(f"/api/visits/{visit['id']}/delete", json={"delete_follow_ups": False})

    detail = api.get(f"/api/customers/{cid}").json()
    assert detail["last_visit_date"] is None
    assert detail["visit_count"] == 0
    # 回落到建档日期：刚建的客户，联系状态应为"活跃"
    assert detail["contact_status"] == "active"


def test_last_visit_date_recomputed_when_visit_date_is_edited(api, seed_org) -> None:
    cid = _make_customer(api, "DPV014", "改日期客户")
    visit = _make_visit(api, cid, days_ago=1)

    api.patch(f"/api/visits/{visit['id']}", json={"visit_date": (TODAY - timedelta(days=45)).isoformat()})

    assert api.get(f"/api/customers/{cid}").json()["days_since_visit"] == 45


# ============================================================
# 跟进事项
# ============================================================


def _make_follow_up(api, cid: int, *, days_ahead: int = 1, content: str | None = None, **extra) -> dict:
    payload = {
        "customer_id": cid,
        "content": content or "按约定回访确认对方内部审批进度",
        "due_date": (TODAY + timedelta(days=days_ahead)).isoformat(),
        **extra,
    }
    resp = api.post("/api/follow-ups", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_create_standalone_follow_up_defaults_to_customer_manager(api, seed_org) -> None:
    zhang = seed_org["manager_ids"][0]
    cid = _make_customer(api, "DPF001", "独立事项", manager_id=zhang)

    fu = _make_follow_up(api, cid)

    assert fu["visit_id"] is None
    assert fu["owner_manager_id"] == zhang
    assert fu["status"] == "pending"
    assert fu["days_remaining"] == 1


def test_follow_up_due_date_cannot_be_in_the_past_on_create(api, seed_org) -> None:
    cid = _make_customer(api, "DPF002", "过去截止")

    resp = api.post(
        "/api/follow-ups",
        json={
            "customer_id": cid,
            "content": "这条的截止日期是昨天，创建时应被拒绝。",
            "due_date": (TODAY - timedelta(days=1)).isoformat(),
        },
    )

    assert resp.status_code == 422


def test_editing_overdue_item_without_touching_due_date_is_allowed(api, seed_org) -> None:
    """m2b §2.2 修正：编辑一条**已过期**事项（只改优先级）不得被"截止日期不可早于今天"拦住。

    这正是最需要被处理的一类事项，卡住它们等于把用户逼去"删掉重建"。
    """
    cid = _make_customer(api, "DPF003", "过期事项")
    fu = _make_follow_up(api, cid, days_ahead=2)
    # 用直连会话把截止日期改到过去，模拟"事项放久了自然过期"
    from app.database import SessionLocal

    with SessionLocal() as db:
        from app.models import FollowUp

        row = db.get(FollowUp, fu["id"])
        row.due_date = TODAY - timedelta(days=10)
        db.commit()

    resp = api.patch(f"/api/follow-ups/{fu['id']}", json={"priority": "high"})

    assert resp.status_code == 200, resp.text
    assert resp.json()["priority"] == "high"
    assert resp.json()["days_remaining"] == -10


def test_editing_due_date_to_the_past_is_rejected(api, seed_org) -> None:
    """但**主动把截止日期改成过去**仍须拒绝。"""
    cid = _make_customer(api, "DPF004", "改到过去")
    fu = _make_follow_up(api, cid, days_ahead=5)

    resp = api.patch(f"/api/follow-ups/{fu['id']}", json={"due_date": (TODAY - timedelta(days=1)).isoformat()})

    assert resp.status_code == 400
    assert resp.json()["field"] == "due_date"


def test_resubmitting_same_due_date_is_not_treated_as_change(api, seed_org) -> None:
    """前端整表单提交时会把原截止日期一起带上，不能因此误判为"改了日期"。"""
    cid = _make_customer(api, "DPF005", "原值回传")
    fu = _make_follow_up(api, cid, days_ahead=2)
    from app.database import SessionLocal

    with SessionLocal() as db:
        from app.models import FollowUp

        row = db.get(FollowUp, fu["id"])
        row.due_date = TODAY - timedelta(days=3)
        original = row.due_date.isoformat()
        db.commit()

    resp = api.patch(f"/api/follow-ups/{fu['id']}", json={"due_date": original, "content": "内容改一下措辞"})

    assert resp.status_code == 200, resp.text


def test_status_transitions_and_terminal_states(api, seed_org) -> None:
    cid = _make_customer(api, "DPF006", "状态流转")
    fu = _make_follow_up(api, cid)

    to_progress = api.put(f"/api/follow-ups/{fu['id']}/status", json={"status": "in_progress"})
    assert to_progress.json()["status"] == "in_progress"

    done = api.put(f"/api/follow-ups/{fu['id']}/status", json={"status": "completed", "status_note": "对方已确认"})
    assert done.json()["status"] == "completed"
    assert done.json()["status_note"] == "对方已确认"

    # 回退到待跟进（PRD 要求二次确认，确认动作在前端；后端只需允许）
    back = api.put(f"/api/follow-ups/{fu['id']}/status", json={"status": "pending"})
    assert back.json()["status"] == "pending"


def test_unknown_status_is_rejected_with_field(api, seed_org) -> None:
    cid = _make_customer(api, "DPF007", "怪状态")
    fu = _make_follow_up(api, cid)

    resp = api.put(f"/api/follow-ups/{fu['id']}/status", json={"status": "done"})

    assert resp.status_code == 400
    assert resp.json()["field"] == "status"


def test_batch_complete_reports_skipped_terminal_items(api, seed_org) -> None:
    cid = _make_customer(api, "DPF008", "批量办结")
    first = _make_follow_up(api, cid, content="第一条待办事项内容")
    second = _make_follow_up(api, cid, content="第二条待办事项内容")
    third = _make_follow_up(api, cid, content="第三条待办事项内容")
    api.put(f"/api/follow-ups/{third['id']}/status", json={"status": "closed"})

    resp = api.post(
        "/api/follow-ups/batch-complete", json={"ids": [first["id"], second["id"], third["id"]]}
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["completed"] == 2
    assert body["skipped"] == 1
    assert "跳过 1 条" in body["detail"], "跳过的条数必须报出来，静默吞掉会让用户以为系统坏了"


def test_batch_complete_rejects_unknown_ids(api, seed_org) -> None:
    cid = _make_customer(api, "DPF009", "脏 id")
    fu = _make_follow_up(api, cid)

    resp = api.post("/api/follow-ups/batch-complete", json={"ids": [fu["id"], 999999]})

    assert resp.status_code == 404


def test_follow_up_list_sorted_by_due_date_and_filterable(api, seed_org) -> None:
    cid = _make_customer(api, "DPF010", "排序筛选")
    late = _make_follow_up(api, cid, days_ahead=9, content="最晚的一条待办事项")
    early = _make_follow_up(api, cid, days_ahead=1, content="最早的一条待办事项")

    items = api.get("/api/follow-ups").json()["items"]
    assert [f["id"] for f in items] == [early["id"], late["id"]]

    api.put(f"/api/follow-ups/{early['id']}/status", json={"status": "completed"})
    pending = api.get("/api/follow-ups", params={"statuses": ["pending"]}).json()
    assert [f["id"] for f in pending["items"]] == [late["id"]]

    high = _make_follow_up(api, cid, days_ahead=3, priority="high", content="高优先级待办事项")
    only_high = api.get("/api/follow-ups", params={"priorities": ["high"]}).json()
    assert [f["id"] for f in only_high["items"]] == [high["id"]]
