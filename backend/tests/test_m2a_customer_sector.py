"""板块与客户主数据（M2a）的接口级测试。

重点覆盖**不变式**与**验收标准**，而不是 CRUD 的表面路径：
「有归属则有唯一主归属」这条规则有四个破坏点（加关联 / 设主归属 / 移出 / 软删板块），
每个都单独立测试；任何一处漏守，界面上就会表现为"客户看不到板块"或"两个主归属"。
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy import text

# ============================================================
# 板块 CRUD
# ============================================================


def test_list_sectors_returns_seeded_seven(api, seed_org) -> None:
    resp = api.get("/api/sectors")

    assert resp.status_code == 200
    body = resp.json()
    assert [s["name"] for s in body] == list(seed_org["sector_names"])
    assert all(s["is_active"] for s in body)


def test_create_sector_appends_with_auto_sort_order(api, seed_org) -> None:
    resp = api.post("/api/sectors", json={"name": "新能源装备"})

    assert resp.status_code == 201
    created = resp.json()
    # 排在最后一个之后（种子里是 10..70）
    assert created["sort_order"] > 70
    assert created["customer_count"] == 0


def test_duplicate_sector_name_is_rejected_with_field(api, seed_org) -> None:
    resp = api.post("/api/sectors", json={"name": "文旅升级"})

    assert resp.status_code == 409
    body = resp.json()
    assert body["field"] == "name", "错误必须能定位到具体表单字段"


def test_sector_name_stays_reserved_after_soft_delete(api, seed_org) -> None:
    """软删的板块占着名字，避免恢复时撞名（m2a §6）。"""
    sector_id = seed_org["sector_ids"][0]
    assert api.delete(f"/api/sectors/{sector_id}").status_code == 200

    resp = api.post("/api/sectors", json={"name": seed_org["sector_names"][0]})

    assert resp.status_code == 409
    assert "已被删除" in resp.json()["detail"], "提示要告诉用户去哪儿恢复，而不只是说重名"
    assert resp.json()["field"] == "name"


# ============================================================
# 板块归属不变式
# ============================================================


def _make_customer(api, code: str = "DP0001", name: str = "甲公司", manager_id=None) -> int:
    payload = {"direct_sales_code": code, "name": name}
    if manager_id is not None:
        payload["manager_id"] = manager_id
    resp = api.post("/api/customers", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def test_first_sector_link_becomes_primary(api, seed_org) -> None:
    cid = _make_customer(api)
    sid = seed_org["sector_ids"][0]

    resp = api.post(f"/api/customers/{cid}/sectors", json={"sector_id": sid})

    assert resp.status_code == 200
    tags = resp.json()["sectors"]
    assert len(tags) == 1 and tags[0]["is_primary"] is True


def test_adding_second_sector_does_not_change_primary(api, seed_org) -> None:
    """「只加关联，不隐含改主归属」（m2a §4.1）—— 拖拽加关联时全靠这条。"""
    cid = _make_customer(api)
    first, second = seed_org["sector_ids"][0], seed_org["sector_ids"][1]
    api.post(f"/api/customers/{cid}/sectors", json={"sector_id": first})

    resp = api.post(f"/api/customers/{cid}/sectors", json={"sector_id": second})

    by_id = {t["sector_id"]: t for t in resp.json()["sectors"]}
    assert by_id[first]["is_primary"] is True
    assert by_id[second]["is_primary"] is False


def test_set_primary_switches_exclusively(api, seed_org) -> None:
    cid = _make_customer(api)
    first, second = seed_org["sector_ids"][0], seed_org["sector_ids"][1]
    api.post(f"/api/customers/{cid}/sectors", json={"sector_id": first})
    api.post(f"/api/customers/{cid}/sectors", json={"sector_id": second})

    resp = api.put(f"/api/customers/{cid}/sectors/primary", json={"sector_id": second})

    flags = {t["sector_id"]: t["is_primary"] for t in resp.json()["sectors"]}
    assert flags == {first: False, second: True}, "主归属必须恰好一条"


def test_remove_primary_without_new_primary_is_rejected_and_changes_nothing(api, seed_org) -> None:
    """验收 6：移除主归属但仍有其它板块时，必须指定新主归属，且**不做任何变更**。"""
    cid = _make_customer(api)
    first, second = seed_org["sector_ids"][0], seed_org["sector_ids"][1]
    api.post(f"/api/customers/{cid}/sectors", json={"sector_id": first})
    api.post(f"/api/customers/{cid}/sectors", json={"sector_id": second})
    api.put(f"/api/customers/{cid}/sectors/primary", json={"sector_id": first})

    resp = api.post(f"/api/customers/{cid}/sectors/remove", json={"sector_id": first})

    assert resp.status_code == 400
    assert resp.json()["field"] == "new_primary_sector_id"

    detail = api.get(f"/api/customers/{cid}").json()
    flags = {t["sector_id"]: t["is_primary"] for t in detail["sectors"]}
    assert flags == {first: True, second: False}, "被拒绝的请求不得留下半截改动"


def test_remove_primary_with_new_primary_moves_the_mark(api, seed_org) -> None:
    cid = _make_customer(api)
    first, second = seed_org["sector_ids"][0], seed_org["sector_ids"][1]
    api.post(f"/api/customers/{cid}/sectors", json={"sector_id": first})
    api.post(f"/api/customers/{cid}/sectors", json={"sector_id": second})
    api.put(f"/api/customers/{cid}/sectors/primary", json={"sector_id": first})

    resp = api.post(
        f"/api/customers/{cid}/sectors/remove",
        json={"sector_id": first, "new_primary_sector_id": second},
    )

    assert resp.status_code == 200
    tags = resp.json()["sectors"]
    assert len(tags) == 1
    assert tags[0]["sector_id"] == second and tags[0]["is_primary"] is True


def test_remove_last_sector_returns_customer_to_unclassified(api, seed_org) -> None:
    """验收 7：仅剩一个归属时移除 → 客户回到未归类，且不存在 is_primary 记录。"""
    cid = _make_customer(api)
    only = seed_org["sector_ids"][2]
    api.post(f"/api/customers/{cid}/sectors", json={"sector_id": only})

    resp = api.post(f"/api/customers/{cid}/sectors/remove", json={"sector_id": only})

    assert resp.status_code == 200
    assert resp.json()["sectors"] == []
    assert resp.json()["primary_sector_name"] is None

    unclassified = api.get("/api/customers", params={"unclassified": "true"}).json()
    assert [c["id"] for c in unclassified["items"]] == [cid]


def test_new_primary_must_be_an_existing_link(api, seed_org) -> None:
    cid = _make_customer(api)
    first, second = seed_org["sector_ids"][0], seed_org["sector_ids"][1]
    api.post(f"/api/customers/{cid}/sectors", json={"sector_id": first})
    api.post(f"/api/customers/{cid}/sectors", json={"sector_id": second})

    resp = api.post(
        f"/api/customers/{cid}/sectors/remove",
        json={"sector_id": first, "new_primary_sector_id": seed_org["sector_ids"][5]},
    )

    assert resp.status_code == 400
    assert resp.json()["field"] == "new_primary_sector_id"


def test_duplicate_link_is_rejected(api, seed_org) -> None:
    cid = _make_customer(api)
    sid = seed_org["sector_ids"][0]
    api.post(f"/api/customers/{cid}/sectors", json={"sector_id": sid})

    resp = api.post(f"/api/customers/{cid}/sectors", json={"sector_id": sid})

    assert resp.status_code == 409


def test_cannot_link_inactive_sector(api, seed_org) -> None:
    """已删除板块不可再归类 —— 否则「恢复板块」的语义会被绕过去。"""
    cid = _make_customer(api)
    sid = seed_org["sector_ids"][0]
    api.delete(f"/api/sectors/{sid}")

    resp = api.post(f"/api/customers/{cid}/sectors", json={"sector_id": sid})

    assert resp.status_code == 400
    assert "已删除" in resp.json()["detail"]


def test_partial_unique_index_blocks_two_primaries(db_session, seed_org) -> None:
    """数据库层的兜底：绕过服务层直插两条 is_primary=true 必须被拦住。

    这条测试守的是**索引本身**。若哪天迁移里把它改成普通唯一约束
    （`UNIQUE(customer_id, is_primary)`），`is_primary=false` 的多行会互相冲突，
    症状是"加第二个板块失败"，而不是这条测试失败 —— 所以这里直接断言索引行为。
    """
    from app.models import Customer, CustomerSector

    customer = Customer(direct_sales_code="DP9999", name="越权测试客户")
    db_session.add(customer)
    db_session.flush()
    first, second = seed_org["sector_ids"][0], seed_org["sector_ids"][1]
    db_session.add(CustomerSector(customer_id=customer.id, sector_id=first, is_primary=True))
    db_session.flush()
    db_session.add(CustomerSector(customer_id=customer.id, sector_id=second, is_primary=True))

    with pytest.raises(Exception) as exc:  # noqa: PT011 —— 断言的是"抛了"，具体类型由驱动决定
        db_session.flush()

    assert "UNIQUE" in str(exc.value).upper()
    db_session.rollback()


def test_multiple_non_primary_links_are_allowed(db_session, seed_org) -> None:
    """反向确认：部分唯一索引只约束 is_primary=true，多条 false 应能共存。"""
    from app.models import Customer, CustomerSector

    customer = Customer(direct_sales_code="DP8888", name="多板块客户")
    db_session.add(customer)
    db_session.flush()
    for sid in seed_org["sector_ids"][:4]:
        db_session.add(CustomerSector(customer_id=customer.id, sector_id=sid, is_primary=False))
    db_session.flush()

    count = db_session.execute(
        text("SELECT COUNT(*) FROM customer_sectors WHERE customer_id = :cid"),
        {"cid": customer.id},
    ).scalar_one()
    assert count == 4


# ============================================================
# 软删除板块（验收 8 / 9）
# ============================================================


def test_delete_impact_previews_before_confirming(api, seed_org) -> None:
    first, second = seed_org["sector_ids"][0], seed_org["sector_ids"][1]
    a = _make_customer(api, "DP1001", "A公司")
    b = _make_customer(api, "DP1002", "B公司")
    # A 只归属 first（以 first 为主）；B 归属 first + second，first 为主
    api.post(f"/api/customers/{a}/sectors", json={"sector_id": first})
    api.post(f"/api/customers/{b}/sectors", json={"sector_id": first})
    api.post(f"/api/customers/{b}/sectors", json={"sector_id": second})

    impact = api.get(f"/api/sectors/{first}/delete-impact").json()

    assert impact["customer_count"] == 2
    assert impact["primary_customer_count"] == 2


def test_soft_delete_reassigns_primary_or_falls_back_to_unclassified(api, seed_org) -> None:
    """验收 8：有其它板块的转其它板块；只有它的回未归类。"""
    first, second = seed_org["sector_ids"][0], seed_org["sector_ids"][1]
    only_first = _make_customer(api, "DP2001", "只归属一个")
    has_backup = _make_customer(api, "DP2002", "还有别的")
    api.post(f"/api/customers/{only_first}/sectors", json={"sector_id": first})
    api.post(f"/api/customers/{has_backup}/sectors", json={"sector_id": first})
    api.post(f"/api/customers/{has_backup}/sectors", json={"sector_id": second})

    resp = api.delete(f"/api/sectors/{first}")

    assert resp.status_code == 200
    assert resp.json()["primary_customer_count"] == 2

    # 有备用的：主归属自动转为 second
    after = api.get(f"/api/customers/{has_backup}").json()
    assert after["primary_sector_name"] == seed_org["sector_names"][1]

    # 没备用的：回到未归类（关键：不能变成"谁也看不见"的孤儿）
    lonely = api.get(f"/api/customers/{only_first}").json()
    assert lonely["primary_sector_name"] is None
    unclassified_ids = [
        c["id"]
        for c in api.get("/api/customers", params={"unclassified": "true"}).json()["items"]
    ]
    assert only_first in unclassified_ids


def test_soft_deleted_sector_is_listed_on_customer_as_inactive(api, seed_org) -> None:
    """软删板块的关联在详情里仍以置灰标签展示 —— 藏起来会让用户以为数据丢了。"""
    first = seed_org["sector_ids"][0]
    cid = _make_customer(api, "DP3001", "置灰验证")
    api.post(f"/api/customers/{cid}/sectors", json={"sector_id": first})
    api.delete(f"/api/sectors/{first}")

    detail = api.get(f"/api/customers/{cid}").json()

    assert len(detail["sectors"]) == 1
    assert detail["sectors"][0]["is_active"] is False
    # 但主归属不认已被软删的板块
    assert detail["primary_sector_name"] is None


def test_restore_sector_does_not_restore_primary(api, seed_org) -> None:
    """恢复不自动恢复主归属（m2a §4.3）—— 静默改回会让用户不明所以。"""
    first, second = seed_org["sector_ids"][0], seed_org["sector_ids"][1]
    cid = _make_customer(api, "DP3002", "恢复验证")
    api.post(f"/api/customers/{cid}/sectors", json={"sector_id": first})
    api.post(f"/api/customers/{cid}/sectors", json={"sector_id": second})
    api.delete(f"/api/sectors/{first}")
    # 此时 second 成为主归属
    assert api.get(f"/api/customers/{cid}").json()["primary_sector_name"] == seed_org["sector_names"][1]

    api.post(f"/api/sectors/{first}/restore")

    detail = api.get(f"/api/customers/{cid}").json()
    flags = {t["sector_id"]: t["is_primary"] for t in detail["sectors"]}
    assert flags[second] is True, "恢复板块不得抢走现有主归属"


def test_soft_deleted_sector_hidden_by_default(api, seed_org) -> None:
    sid = seed_org["sector_ids"][0]
    api.delete(f"/api/sectors/{sid}")

    assert sid not in [s["id"] for s in api.get("/api/sectors").json()]

    with_inactive = api.get("/api/sectors", params={"include_inactive": "true"}).json()
    assert sid in [s["id"] for s in with_inactive]


def test_reorder_updates_sort_order(api, seed_org) -> None:
    ids = seed_org["sector_ids"]
    payload = {"items": [{"id": ids[0], "sort_order": 999}]}

    resp = api.post("/api/sectors/reorder", json=payload)

    assert resp.status_code == 200
    listed = api.get("/api/sectors").json()
    assert listed[-1]["id"] == ids[0]


# ============================================================
# 重点客户（双源字段，只增不减）
# ============================================================


def test_mark_and_unmark_local_key_customer(api, seed_org) -> None:
    cid = _make_customer(api)

    marked = api.put(f"/api/customers/{cid}/key-customer", json={"is_key_customer": True}).json()
    assert marked["is_key_customer"] is True
    assert marked["key_customer_source"] == "local"
    assert marked["can_cancel_key"] is True

    unmarked = api.put(f"/api/customers/{cid}/key-customer", json={"is_key_customer": False}).json()
    assert unmarked["is_key_customer"] is False
    assert unmarked["key_customer_source"] is None


def test_crm_sourced_key_mark_cannot_be_cancelled(api, seed_org, db_session) -> None:
    """来源含 crm 时不可在界面取消（m2a §2.3）。"""
    from app.models import Customer

    cid = _make_customer(api, "DP4001", "CRM重点客户")
    # 模拟导入：标记与来源由上游写入
    db_session.execute(
        text(
            "UPDATE customers SET is_key_customer = 1, key_customer_source = 'crm' WHERE id = :cid"
        ),
        {"cid": cid},
    )
    db_session.commit()

    detail = api.get(f"/api/customers/{cid}").json()
    assert detail["can_cancel_key"] is False

    resp = api.put(f"/api/customers/{cid}/key-customer", json={"is_key_customer": False})

    assert resp.status_code == 409
    assert resp.json()["field"] == "is_key_customer"
    # 原值不得被改动
    assert api.get(f"/api/customers/{cid}").json()["is_key_customer"] is True
    assert db_session.get(Customer, cid).key_customer_source == "crm"


def test_local_mark_on_crm_key_customer_upgrades_source_to_both(api, seed_org, db_session) -> None:
    cid = _make_customer(api, "DP4002", "双源客户")
    db_session.execute(
        text(
            "UPDATE customers SET is_key_customer = 1, key_customer_source = 'crm' WHERE id = :cid"
        ),
        {"cid": cid},
    )
    db_session.commit()

    resp = api.put(f"/api/customers/{cid}/key-customer", json={"is_key_customer": True})

    assert resp.json()["key_customer_source"] == "both"


# ============================================================
# 客户删除保护（验收 9）
# ============================================================


def _add_visit(api, cid: int, *, days_ago: int = 0) -> int:
    visit_date = date.today() - timedelta(days=days_ago)
    resp = api.post(
        "/api/visits",
        json={
            "customer_id": cid,
            "visit_date": visit_date.isoformat(),
            "our_participants": ["张三"],
            "summary": "与客户就下一年度合作框架做了初步沟通，对方态度积极。",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def test_customer_with_visits_cannot_be_deleted(api, seed_org) -> None:
    cid = _make_customer(api, "DP5001", "有走访")
    _add_visit(api, cid)

    resp = api.delete(f"/api/customers/{cid}")

    assert resp.status_code == 409
    assert "走访" in resp.json()["detail"]


def test_customer_with_only_follow_ups_cannot_be_deleted(api, seed_org) -> None:
    """PRD 只写了"走访或商机"，但 follow_ups 也是级联删除 —— 不拦就会静默丢数据。"""
    cid = _make_customer(api, "DP5002", "只有跟进")
    resp = api.post(
        "/api/follow-ups",
        json={
            "customer_id": cid,
            "content": "回访确认对方预算审批进度",
            "due_date": (date.today() + timedelta(days=3)).isoformat(),
        },
    )
    assert resp.status_code == 201

    resp = api.delete(f"/api/customers/{cid}")

    assert resp.status_code == 409
    assert "跟进事项" in resp.json()["detail"]


def test_clean_customer_can_be_deleted(api, seed_org) -> None:
    cid = _make_customer(api, "DP5003", "干净客户")

    assert api.delete(f"/api/customers/{cid}").status_code == 200
    assert api.get(f"/api/customers/{cid}").status_code == 404


def test_duplicate_direct_sales_code_rejected(api, seed_org) -> None:
    _make_customer(api, "DP6001", "甲")

    resp = api.post("/api/customers", json={"direct_sales_code": "DP6001", "name": "乙"})

    assert resp.status_code == 409
    assert resp.json()["field"] == "direct_sales_code"


# ============================================================
# 派生字段与筛选
# ============================================================


def test_contact_status_derived_from_last_visit(api, seed_org) -> None:
    old = _make_customer(api, "DP7001", "很久没联系")
    _add_visit(api, old, days_ago=100)

    detail = api.get(f"/api/customers/{old}").json()

    assert detail["days_since_visit"] == 100
    assert detail["contact_status"] == "to_contact"  # 61–180 天
    # 非重点客户不适用 30 天红线 —— 界面不得用「超期」描述联系状态（m2b §2.5）
    assert detail["visit_overdue"] is False


def test_visit_overdue_only_for_key_customers(api, seed_org) -> None:
    cid = _make_customer(api, "DP7002", "重点且久未走访")
    _add_visit(api, cid, days_ago=45)
    api.put(f"/api/customers/{cid}/key-customer", json={"is_key_customer": True})

    detail = api.get(f"/api/customers/{cid}").json()

    assert detail["days_since_visit"] == 45
    assert detail["visit_overdue"] is True


def test_long_absent_status(api, seed_org) -> None:
    cid = _make_customer(api, "DP7003", "长期未联系")
    _add_visit(api, cid, days_ago=200)

    assert api.get(f"/api/customers/{cid}").json()["contact_status"] == "long_absent"


def test_sector_filter_is_union(api, seed_org) -> None:
    """板块多选取并集（命中任一即匹配），其余条件取交集。"""
    first, second, third = seed_org["sector_ids"][:3]
    in_first = _make_customer(api, "DP8001", "甲板块")
    in_second = _make_customer(api, "DP8002", "乙板块")
    in_third = _make_customer(api, "DP8003", "丙板块")
    api.post(f"/api/customers/{in_first}/sectors", json={"sector_id": first})
    api.post(f"/api/customers/{in_second}/sectors", json={"sector_id": second})
    api.post(f"/api/customers/{in_third}/sectors", json={"sector_id": third})

    resp = api.get("/api/customers", params={"sector_ids": [first, second]})

    ids = {c["id"] for c in resp.json()["items"]}
    assert ids == {in_first, in_second}


def test_keyword_filter_matches_name_and_code(api, seed_org) -> None:
    _make_customer(api, "DP9001", "某海洋科技")
    _make_customer(api, "DP9002", "某文旅")

    assert [c["name"] for c in api.get("/api/customers", params={"keyword": "海洋"}).json()["items"]] == [
        "某海洋科技"
    ]
    assert [c["name"] for c in api.get("/api/customers", params={"keyword": "DP9002"}).json()["items"]] == [
        "某文旅"
    ]


def test_unknown_contact_status_returns_400_with_field(api, seed_org) -> None:
    resp = api.get("/api/customers", params={"contact_status": "whatever"})

    assert resp.status_code == 400
    assert resp.json()["field"] == "contact_status"


def test_customer_list_sorted_by_last_visit_desc_nulls_last(api, seed_org) -> None:
    never = _make_customer(api, "DPA001", "从未走访")
    recent = _make_customer(api, "DPA002", "最近走访")
    older = _make_customer(api, "DPA003", "较久走访")
    _add_visit(api, recent, days_ago=1)
    _add_visit(api, older, days_ago=30)

    ids = [c["id"] for c in api.get("/api/customers").json()["items"]]

    assert ids.index(recent) < ids.index(older) < ids.index(never)


def test_visit_days_sort_puts_overdue_key_customers_first(api, seed_org, db_session) -> None:
    """`sort=visit_days` 必须与首页「待走访」区排序一致 —— 否则「查看全部」第一屏对不上。

    首页只显示前 10 条，用户点「查看全部」看到的第一条必须还是那条最该联系的客户。
    """
    from app.models import Customer

    stale_key = _make_customer(api, "DPB001", "重点且久未走访")
    milder_key = _make_customer(api, "DPB002", "重点但超期较少")
    plain_absent = _make_customer(api, "DPB003", "非重点久未联系")
    fresh = _make_customer(api, "DPB004", "刚走访过")

    _add_visit(api, stale_key, days_ago=90)
    _add_visit(api, milder_key, days_ago=45)
    _add_visit(api, plain_absent, days_ago=200)
    _add_visit(api, fresh, days_ago=2)

    db_session.execute(
        text("UPDATE customers SET is_key_customer = 1 WHERE id IN (:a, :b)"),
        {"a": stale_key, "b": milder_key},
    )
    db_session.commit()

    ids = [
        c["id"]
        for c in api.get("/api/customers", params={"sort": "visit_days"}).json()["items"]
    ]

    # 重点客户超 30 天者置顶且超得多的在前，然后才是非重点（哪怕它更久没联系）
    assert ids.index(stale_key) < ids.index(milder_key) < ids.index(plain_absent)
    # 刚走访过的排最后
    assert ids[-1] == fresh


def test_visit_days_sort_puts_never_visited_last(api, seed_org) -> None:
    """从未走访的客户按建档日算天数（≈0），因此排最后而不是被当成"最久没联系"。

    若这里排到最前，首屏会被刚导入、还没分配客户经理的存量客户占满。
    """
    never = _make_customer(api, "DPC001", "从未走访")
    stale = _make_customer(api, "DPC002", "久未走访")
    _add_visit(api, stale, days_ago=100)

    ids = [
        c["id"]
        for c in api.get("/api/customers", params={"sort": "visit_days"}).json()["items"]
    ]

    assert ids.index(stale) < ids.index(never)


def test_unknown_sort_returns_400_with_field(api, seed_org) -> None:
    resp = api.get("/api/customers", params={"sort": "by_luck"})

    assert resp.status_code == 400
    assert resp.json()["field"] == "sort"


# ============================================================
# 路由与权限
# ============================================================


def test_m2_endpoints_require_auth(client, seed_org) -> None:
    for path in ("/api/customers", "/api/sectors", "/api/visits", "/api/follow-ups", "/api/dashboard"):
        assert client.get(path).status_code == 401, path


def test_ingest_token_cannot_touch_m2(client, seed_org, db_session) -> None:
    from tests.conftest import TEST_INGEST_TOKEN

    resp = client.get("/api/customers", headers={"Authorization": f"Bearer {TEST_INGEST_TOKEN}"})

    assert resp.status_code == 403


def test_org_options_available_for_dropdowns(api, seed_org) -> None:
    managers = api.get("/api/org/managers").json()
    groups = api.get("/api/org/groups").json()

    assert [m["name"] for m in managers] == list(seed_org["manager_names"])
    assert managers[0]["group_name"] == "政企一组"
    assert [g["name"] for g in groups] == ["政企一组"]


def test_business_write_records_audit(api, seed_org, audit_reader) -> None:
    """回归锁定：业务写入的审计必须落库。

    历史 bug：`record_audit` 一律开独立会话，而调用方事务已持有 SQLite 写锁 →
    两边互等到超时，审计**静默**丢失（异常被兜底吞掉，只在日志里留一行 ERROR）。
    这条测试就是那道防线。
    """
    cid = _make_customer(api, "DPB001", "审计验证")
    api.post(f"/api/customers/{cid}/sectors", json={"sector_id": seed_org["sector_ids"][0]})

    actions = [row["action"] for row in audit_reader()]

    assert "customer_create" in actions
    assert "customer_sector_assign" in actions
    # 顺带确认审计里的 actor 是登录用户，而不是匿名
    assert all(row["actor"] == "user" for row in audit_reader())
