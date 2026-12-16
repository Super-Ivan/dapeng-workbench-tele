"""演示合同种子（`seed_demo.seed_contracts`）的幂等与覆盖度测试。

种子的核心承诺有两条：**重跑不产生重复行**（业务键幂等），以及**三档到期窗口
× 我方/竞对都造得出来**（否则合同页/到期雷达在演示时是空的）。这里把这两条
钉住，避免将来有人改种子文件时悄悄丢掉某个窗口档位。
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import select

from app.models import Customer, ExistingContract
from app.scripts.seed_demo import _reset_contracts, seed_contracts
from app.services.renewal_scan import classify_window, is_lost


def _rows(db_session) -> list[ExistingContract]:
    return list(db_session.scalars(select(ExistingContract)))


def test_seed_contracts_idempotent(db_session):
    first = seed_contracts(db_session)
    db_session.commit()
    assert first.created == 14
    assert first.skipped == 0
    assert len(_rows(db_session)) == 14

    # 重复执行：业务键 (客户名, 合同名) 命中 → 全部跳过，不新增
    second = seed_contracts(db_session)
    db_session.commit()
    assert second.created == 0
    assert second.skipped == 14
    assert len(_rows(db_session)) == 14


def test_seed_contracts_covers_all_windows_and_ownerships(db_session):
    seed_contracts(db_session)
    db_session.commit()

    active = [r for r in _rows(db_session) if r.status == "active"]
    buckets = {
        (r.ownership, classify_window((r.expiry_date - date.today()).days)) for r in active
    }
    # 我方三档（临期 / 空窗 / 失守）+ 竞对两档（临期 / 空窗）
    assert ("ours", "pre_expiry") in buckets
    assert ("ours", "gap") in buckets
    assert ("competitor", "pre_expiry") in buckets
    assert ("competitor", "gap") in buckets
    # 失守不在 classify_window 的返回里（它只分临期/空窗），用 is_lost 单独判
    assert any(
        r.ownership == "ours" and is_lost((r.expiry_date - date.today()).days) for r in active
    )

    # 竞对行必须带 counterparty，我方行不带（界面/事件文案依赖）
    for row in active:
        if row.ownership == "competitor":
            assert row.counterparty
        else:
            assert row.counterparty is None


def test_seed_contracts_reset_clears_rows(db_session):
    seed_contracts(db_session)
    db_session.commit()
    assert len(_rows(db_session)) == 14

    _reset_contracts(db_session)
    db_session.commit()
    assert _rows(db_session) == []


def test_seed_contracts_links_known_customer(db_session):
    """客户名能匹配主数据时回填 customer_id；种子里的客户名必须与 CSV 一致。"""
    db_session.add(Customer(direct_sales_code="WS0001", name="示例新能源科技有限公司"))
    db_session.commit()

    seed_contracts(db_session)
    db_session.commit()

    linked = [r for r in _rows(db_session) if r.customer_name == "示例新能源科技有限公司"]
    assert linked, "种子里应含该客户的合同"
    assert all(r.customer_id is not None for r in linked)
