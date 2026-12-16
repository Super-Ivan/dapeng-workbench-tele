"""数据模型约束测试。

这里测的不是"代码能跑"，而是**文档里那几条硬约束真的被数据库兜住了** ——
尤其是两个在 SQLite 上极易写错的约束。这两条一旦失效，症状是"数据悄悄脏掉"，
线上很难发现，所以必须有测试钉住。
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    Customer,
    CustomerSector,
    FollowUp,
    Group,
    Manager,
    ReminderLog,
    Sector,
    Visit,
)

EXPECTED_TABLES = {
    "groups",
    "managers",
    "sectors",
    "customers",
    "customer_sectors",
    "visits",
    "follow_ups",
    "reminder_log",
    "audit_log",
}


# ============================================================
# 基础：表齐了没
# ============================================================


def test_all_tables_created(db: Session) -> None:
    """九个表必须全部建出 —— 少一个通常意味着 models/__init__.py 漏登记。"""
    from sqlalchemy import inspect

    names = set(inspect(db.get_bind()).get_table_names())
    missing = EXPECTED_TABLES - names
    assert not missing, f"缺表：{missing}（检查 app/models/__init__.py 是否登记）"


def test_all_models_configurable(db: Session) -> None:
    """能配置 mapper 说明关系注解（含字符串前向引用）都解析成功。"""
    from sqlalchemy.orm import configure_mappers

    configure_mappers()  # 解析失败会在此抛异常


# ============================================================
# 板块归属不变式（m2a §2.2）
# ============================================================


def _make_customer(db: Session) -> Customer:
    c = Customer(direct_sales_code="kh:test-001", name="示例客户甲")
    db.add(c)
    db.flush()
    return c


def test_customer_sector_pair_unique(db: Session) -> None:
    """同一客户 + 同一板块，不得重复关联。"""
    c = _make_customer(db)
    s = Sector(name="测试板块")
    db.add(s)
    db.flush()

    db.add(CustomerSector(customer_id=c.id, sector_id=s.id, is_primary=True))
    db.flush()

    db.add(CustomerSector(customer_id=c.id, sector_id=s.id, is_primary=False))
    with pytest.raises(IntegrityError):
        db.flush()


def test_only_one_primary_sector_per_customer(db: Session) -> None:
    """**核心不变式**：同一客户下 is_primary=true 至多一条。

    普通 UNIQUE(customer_id, is_primary) 做不到这件事（它连"两条 false"都会拦），
    必须是部分唯一索引。这条测试就是钉住那个索引真的存在。
    """
    c = _make_customer(db)
    s1 = Sector(name="板块一")
    s2 = Sector(name="板块二")
    db.add_all([s1, s2])
    db.flush()

    db.add(CustomerSector(customer_id=c.id, sector_id=s1.id, is_primary=True))
    db.flush()

    # 第二条主归属 —— 必须被拦
    db.add(CustomerSector(customer_id=c.id, sector_id=s2.id, is_primary=True))
    with pytest.raises(IntegrityError):
        db.flush()


def test_multiple_non_primary_sectors_allowed(db: Session) -> None:
    """非主归属可以有多条 —— 部分索引不能误伤这部分。"""
    c = _make_customer(db)
    sectors = [Sector(name=f"板块{i}") for i in range(1, 4)]
    db.add_all(sectors)
    db.flush()

    for s in sectors:
        db.add(CustomerSector(customer_id=c.id, sector_id=s.id, is_primary=False))
    db.flush()  # 不应抛异常

    assert db.query(CustomerSector).filter_by(customer_id=c.id).count() == 3


def test_primary_allowed_across_different_customers(db: Session) -> None:
    """不同客户各自的主归属互不影响 —— 索引必须按 customer_id 分组。"""
    c1 = _make_customer(db)
    c2 = Customer(direct_sales_code="kh:test-002", name="示例客户乙")
    db.add(c2)
    db.flush()

    s = Sector(name="共用板块")
    db.add(s)
    db.flush()

    db.add(CustomerSector(customer_id=c1.id, sector_id=s.id, is_primary=True))
    db.add(CustomerSector(customer_id=c2.id, sector_id=s.id, is_primary=True))
    db.flush()  # 不应抛异常


# ============================================================
# 直销编码唯一（CRM 唯一标识）
# ============================================================


def test_direct_sales_code_unique(db: Session) -> None:
    db.add(Customer(direct_sales_code="kh:dup", name="甲"))
    db.flush()
    db.add(Customer(direct_sales_code="kh:dup", name="乙"))
    with pytest.raises(IntegrityError):
        db.flush()


# ============================================================
# 提醒幂等（m2b §2.3，两层结构的记录层）
# ============================================================


def _make_follow_up(db: Session) -> FollowUp:
    c = _make_customer(db)
    fu = FollowUp(
        customer_id=c.id,
        content="回访确认合同条款",
        due_date=date.today() + timedelta(days=1),
    )
    db.add(fu)
    db.flush()
    return fu


def test_reminder_log_idempotent_same_day(db: Session) -> None:
    """同一事项 + 同一级别 + 同一天：只能有一条。这是幂等的基石。"""
    fu = _make_follow_up(db)
    today = date.today()

    db.add(
        ReminderLog(
            follow_up_id=fu.id, level="due_soon", channel="station",
            sent_date=today, status="sent",
        )
    )
    db.flush()

    db.add(
        ReminderLog(
            follow_up_id=fu.id, level="due_soon", channel="station",
            sent_date=today, status="sent",
        )
    )
    with pytest.raises(IntegrityError):
        db.flush()


def test_reminder_log_different_levels_same_day(db: Session) -> None:
    """同一天不同级别互不冲突（级别是幂等维度之一）。"""
    fu = _make_follow_up(db)
    today = date.today()

    db.add(
        ReminderLog(follow_up_id=fu.id, level="due_today", channel="station",
                    sent_date=today, status="sent")
    )
    db.add(
        ReminderLog(follow_up_id=fu.id, level="overdue", channel="station",
                    sent_date=today, status="failed")
    )
    db.flush()  # 不应抛异常


def test_reminder_log_repeats_across_days(db: Session) -> None:
    """超期项每日重复提醒 —— 跨天必须允许，不能被幂等约束误拦。

    若这条挂了，说明约束写成了 UNIQUE(follow_up_id, level)，超期提醒只会响一次。
    """
    fu = _make_follow_up(db)

    for offset in range(3):
        db.add(
            ReminderLog(
                follow_up_id=fu.id, level="overdue", channel="station",
                sent_date=date.today() + timedelta(days=offset), status="sent",
            )
        )
    db.flush()  # 不应抛异常

    assert db.query(ReminderLog).filter_by(follow_up_id=fu.id).count() == 3


# ============================================================
# 关系与级联
# ============================================================


def test_visit_updates_and_cascade(db: Session) -> None:
    """走访删除时，其下跟进事项级联删除（不能留孤儿）。"""
    c = _make_customer(db)
    v = Visit(
        customer_id=c.id,
        visit_date=date.today(),
        our_participants=["张三"],
        summary="就年度合作框架进行了沟通，双方确认下一步推进方向。",
    )
    db.add(v)
    db.flush()

    fu = FollowUp(
        visit_id=v.id, customer_id=c.id, content="三日内提交方案",
        due_date=date.today() + timedelta(days=3),
    )
    db.add(fu)
    db.flush()
    fu_id = fu.id

    db.delete(v)
    db.flush()

    assert db.get(FollowUp, fu_id) is None


def test_manager_relations(db: Session) -> None:
    """小组 - 经理 - 客户 三层关联可正常导航。"""
    g = Group(name="测试小组")
    db.add(g)
    db.flush()

    m = Manager(name="张三", group_id=g.id)
    db.add(m)
    db.flush()

    c = Customer(direct_sales_code="kh:rel-001", name="关联客户", manager_id=m.id)
    db.add(c)
    db.flush()
    db.refresh(m)

    assert m.group is not None and m.group.name == "测试小组"
    assert len(m.customers) == 1 and m.customers[0].name == "关联客户"
    assert c.manager.name == "张三"


# ============================================================
# 字段默认值（与文档口径一致）
# ============================================================


def test_field_defaults_match_spec(db: Session) -> None:
    """默认值必须与 PRD 一致：跟进事项默认待跟进/中优先级。"""
    fu = _make_follow_up(db)
    db.refresh(fu)

    assert fu.status == "pending"  # 公共定义 §3.1
    assert fu.priority == "medium"  # m2b §2.2
    assert fu.owner_manager_id is None  # 未指定负责人时为空，由服务层快照填充

    c = db.query(Customer).filter_by(direct_sales_code="kh:test-001").one()
    assert c.is_key_customer is False  # 双源字段默认非重点
    assert c.data_source == "crm_import"
