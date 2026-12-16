"""演示数据导入器（CLI）。

用法：
    python -m app.scripts.seed_demo                   # 幂等导入（已存在的跳过）
    python -m app.scripts.seed_demo --reset           # 先清空走访/跟进/提醒/合同，再导入
    python -m app.scripts.seed_demo --only org        # 只导组织与板块
    python -m app.scripts.seed_demo --only contracts  # 只导存量合同台账

导入 `backend/seeds/` 下的合成数据文件：
    sectors.json            7 个板块（A~G）
    groups_managers.json    2 个小组 + 6 位客户经理
    demo_customers.csv      45 家合成客户（含板块归属，其中 3 家故意不归类）
    demo_visits.json        35 条走访 + 9 条独立跟进事项
    demo_opportunities.json 演示商机（M3 看板）
    demo_monitor_events.json 演示采集批次与片区动态（M4）
    score_metrics.json      9 个积分维度定义（M5）
    demo_contracts.json     14 条存量合同台账（M6，覆盖三档到期窗口 × 我方/竞对）

三条刻意的设计：

1. **不走服务层的写入接口，直接落 ORM。**
   服务层的 `FollowUpInlineInput` / `FollowUpCreate` 校验器会拒绝「截止日期早于今天」，
   而演示数据**必须**能造出超期状态 —— 一个没有红色超期告警的演示首页，
   既看不出提醒引擎在工作，也无法用于验收 m2b。所以这里绕开校验器。
   绕开的代价是 `customers.last_visit_date` 不再自动维护，故导入结束时显式调用
   `recompute_last_visit_date()` —— 那是该字段**文档规定的唯一维护点**，
   用它兜底既能保证不变式，又没有第二份实现。

2. **日期一律相对「今天」换算。**
   种子文件里存的是 `visit_date_offset_days` / `due_offset_days` /
   `expiry_offset_days` / `signed_offset_days` 等偏移，这里加上 `date.today()`
   得到真实日期。这样任何时候 clone 下来导入，拿到的都是「刚发生过」的数据，
   不会因为绝对日期写死而迅速腐坏成一屏空提醒。

3. **全部按业务主键幂等。**
   板块按 `name`、小组按 `name`、经理按 `name`、客户按 `direct_sales_code`。
   重复执行不会产生重复行；走访按 (客户, 走访日期, 摘要) 去重；
   存量合同按 (客户名, 合同名) 业务键去重（与 m6 §2.2 一致）。

本脚本**不写审计日志**：种子数据不是用户操作，其来源是仓库里的合成文件本身，
记一条 actor="seed" 的审计只会往追溯链里掺水。
"""

from __future__ import annotations

import argparse
import csv
import json
import sys

# Windows 控制台默认多为 GBK，脚本里的 ⚠ 等符号会让 print 抛 UnicodeEncodeError、
# 直接中断整个导入（表现为"种子导入到一半崩了"）。兜底：不可编码字符替换为 "?"，
# 日志字符不该让数据导入失败。
for _stream in (sys.stdout, sys.stderr):
    _reconfigure = getattr(_stream, "reconfigure", None)
    if _reconfigure is not None:
        _reconfigure(errors="replace")
from datetime import date, datetime, time, timedelta
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.config import SEEDS_DIR
from app.database import SessionLocal
from app.enums import OPPORTUNITY_STAGE_GROUPS
from app.models.customer import Customer, CustomerSector, Sector
from app.models.mixins import now
from app.models.monitor import MonitorEvent, MonitorIngestRun, Project
from app.models.opportunity import Opportunity
from app.models.org import Group, Manager
from app.models.score import ScoreMetric, ScoreWeekly
from app.models.visit import FollowUp, ReminderLog, Visit
from app.services.score import recent_week_labels
from app.services.visits import recompute_last_visit_date

#: 在途阶段取值 —— 收尾摘要里「在途 N 条」的口径，与看板列一致（公共定义 §3.3）
IN_PROGRESS_STAGE_VALUES = [stage.value for stage in OPPORTUNITY_STAGE_GROUPS["in_progress"]]


class Stats:
    """导入计数。分「新建 / 跳过 / 更新」三态 —— 只报「导入 N 条」看不出幂等是否生效。"""

    def __init__(self) -> None:
        self.created = 0
        self.skipped = 0
        self.updated = 0

    def as_dict(self) -> dict[str, int]:
        return {"created": self.created, "skipped": self.skipped, "updated": self.updated}

    def __str__(self) -> str:
        return f"新建 {self.created} · 更新 {self.updated} · 跳过 {self.skipped}"


def _load_json(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"缺少种子文件：{path}")
    return json.loads(path.read_text(encoding="utf-8"))


# ============================================================
# 1. 板块
# ============================================================


def seed_sectors(db: Session) -> Stats:
    stats = Stats()
    payload = _load_json(SEEDS_DIR / "sectors.json")

    existing = {s.name: s for s in db.execute(select(Sector)).scalars()}
    for item in payload["sectors"]:
        name = item["name"]
        sector = existing.get(name)
        if sector is None:
            db.add(
                Sector(
                    name=name,
                    description=item.get("description"),
                    color=item.get("color"),
                    sort_order=item.get("sort_order", 0),
                    is_active=True,
                )
            )
            stats.created += 1
            continue

        # 已存在：只补空字段，不覆盖 —— 部署方可能手工调过颜色/描述/排序，
        # 重跑种子把它们打回去等于"用演示数据覆盖真实配置"。
        touched = False
        for field in ("description", "color"):
            if getattr(sector, field) is None and item.get(field) is not None:
                setattr(sector, field, item[field])
                touched = True
        if not sector.is_active:
            sector.is_active = True
            touched = True
        if touched:
            stats.updated += 1
        else:
            stats.skipped += 1

    db.flush()
    return stats


# ============================================================
# 2. 小组与客户经理
# ============================================================


def seed_org(db: Session) -> Stats:
    stats = Stats()
    payload = _load_json(SEEDS_DIR / "groups_managers.json")

    groups = {g.name: g for g in db.execute(select(Group)).scalars()}
    managers = {m.name: m for m in db.execute(select(Manager)).scalars()}

    for group_item in payload["groups"]:
        group = groups.get(group_item["name"])
        if group is None:
            group = Group(name=group_item["name"], sort_order=group_item.get("sort_order", 0))
            db.add(group)
            db.flush()
            groups[group.name] = group
            stats.created += 1
        else:
            stats.skipped += 1

        for manager_item in group_item.get("managers", []):
            manager = managers.get(manager_item["name"])
            if manager is None:
                manager = Manager(
                    name=manager_item["name"],
                    group_id=group.id,
                    sort_order=manager_item.get("sort_order", 0),
                )
                db.add(manager)
                db.flush()
                managers[manager.name] = manager
                stats.created += 1
            elif manager.group_id != group.id:
                # 经理换了小组：种子文件是权威，跟随修正
                manager.group_id = group.id
                stats.updated += 1
            else:
                stats.skipped += 1

    db.flush()
    return stats


# ============================================================
# 3. 客户
# ============================================================


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "y", "是"}


def seed_customers(db: Session) -> Stats:
    stats = Stats()
    path = SEEDS_DIR / "demo_customers.csv"
    if not path.exists():
        raise FileNotFoundError(f"缺少种子文件：{path}")

    sectors = {s.name: s for s in db.execute(select(Sector)).scalars()}
    managers = {m.name: m for m in db.execute(select(Manager)).scalars()}
    existing = {c.direct_sales_code: c for c in db.execute(select(Customer)).scalars()}

    # utf-8-sig：Excel 另存的 CSV 带 BOM，不剥掉的话第一个列名会变成 "\ufeffdirect_sales_code"
    with path.open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            code = (row.get("direct_sales_code") or "").strip()
            if not code:
                continue

            manager_name = (row.get("manager_name") or "").strip()
            manager = managers.get(manager_name)
            if manager_name and manager is None:
                print(f"  ! 客户 {code} 的客户经理「{manager_name}」不在种子组织里，置空")

            is_key = _truthy(row.get("is_key_customer"))
            source = (row.get("key_customer_source") or "").strip() or None
            if not is_key:
                source = None  # 非重点客户不得残留来源，否则界面会显示"可取消"的假标记

            values = {
                "name": (row.get("name") or "").strip(),
                "district": (row.get("district") or "").strip() or None,
                "service_center": (row.get("service_center") or "").strip() or None,
                "direct_sales_person": (row.get("direct_sales_person") or "").strip() or None,
                "manager_id": manager.id if manager else None,
                "is_key_customer": is_key,
                "key_customer_source": source,
                "contact_person": (row.get("contact_person") or "").strip() or None,
                "contact_phone": (row.get("contact_phone") or "").strip() or None,
                "address": (row.get("address") or "").strip() or None,
                "local_note": (row.get("local_note") or "").strip() or None,
            }
            if not values["name"]:
                print(f"  ! 客户 {code} 缺少名称，跳过")
                continue

            customer = existing.get(code)
            if customer is None:
                customer = Customer(direct_sales_code=code, data_source="crm_import", **values)
                db.add(customer)
                db.flush()
                existing[code] = customer
                stats.created += 1
            else:
                changed = False
                for key, value in values.items():
                    # 双源字段只增不减：上游说是重点就保留，种子文件不因为这次"没写 true"而取消
                    if key == "is_key_customer":
                        if value and not customer.is_key_customer:
                            customer.is_key_customer = True
                            customer.key_customer_source = source or "crm"
                            changed = True
                        continue
                    if key == "key_customer_source":
                        continue
                    if getattr(customer, key) != value:
                        setattr(customer, key, value)
                        changed = True
                stats.updated += 1 if changed else 0
                stats.skipped += 0 if changed else 1

            # 板块归属：首个自动成主；显式 primary_sector 优先
            sector_name = (row.get("sector") or "").strip()
            primary_name = (row.get("primary_sector") or "").strip() or sector_name
            wanted: list[tuple[Sector, bool]] = []
            seen: set[int] = set()
            for raw, is_primary in ((sector_name, False), (primary_name, True)):
                if not raw:
                    continue
                sector = sectors.get(raw)
                if sector is None:
                    print(f"  ! 客户 {code} 的板块「{raw}」不在种子板块里，跳过该归属")
                    continue
                if sector.id in seen:
                    continue
                seen.add(sector.id)
                wanted.append((sector, is_primary))
            if not wanted:
                continue
            # 唯一归属必然是主归属（不变式：有归属则恰有一条 is_primary）
            if len(wanted) == 1:
                wanted = [(wanted[0][0], True)]

            db.flush()
            _sync_sector_links(db, customer, wanted)

    db.flush()
    return stats


def _sync_sector_links(db: Session, customer: Customer, wanted: list[tuple[Sector, bool]]) -> None:
    """把客户的板块关联对齐到 wanted。

    分两步走而不是"先删后建"：先摘掉所有主归属再设新主归属 ——
    部分唯一索引 `ux_customer_sectors_primary` 在同一事务内也会立即生效，
    不先摘旧的就插新的必然撞索引。
    """
    current = {
        link.sector_id: link
        for link in db.execute(
            select(CustomerSector).where(CustomerSector.customer_id == customer.id)
        ).scalars()
    }
    wanted_map = {sector.id: is_primary for sector, is_primary in wanted}

    for sector_id, link in current.items():
        if sector_id not in wanted_map:
            db.delete(link)
    db.flush()

    for sector_id, is_primary in wanted_map.items():
        link = current.get(sector_id)
        if link is None:
            db.add(CustomerSector(customer_id=customer.id, sector_id=sector_id, is_primary=False))
        else:
            link.is_primary = False
    db.flush()

    primary_id = next((sid for sid, is_primary in wanted_map.items() if is_primary), None)
    if primary_id is None:
        primary_id = next(iter(wanted_map), None)
    if primary_id is None:
        return
    link = db.execute(
        select(CustomerSector).where(
            CustomerSector.customer_id == customer.id,
            CustomerSector.sector_id == primary_id,
        )
    ).scalar_one_or_none()
    if link is not None:
        link.is_primary = True
    db.flush()


# ============================================================
# 4. 走访与跟进事项
# ============================================================


def _reset_visits(db: Session) -> None:
    """清空走访、跟进事项、提醒记录，并重置派生字段。"""
    db.execute(delete(ReminderLog))
    db.execute(delete(FollowUp))
    db.execute(delete(Visit))
    db.execute(Customer.__table__.update().values(last_visit_date=None))
    db.flush()


def _add_follow_up(
    db: Session,
    *,
    customer_id: int,
    visit_id: int | None,
    owner_manager_id: int | None,
    item: dict,
    ref: date,
) -> None:
    db.add(
        FollowUp(
            visit_id=visit_id,
            customer_id=customer_id,
            owner_manager_id=owner_manager_id,
            content=item["content"].strip(),
            due_date=ref + timedelta(days=int(item.get("due_offset_days", 0))),
            priority=item.get("priority", "medium"),
            status=item.get("status", "pending"),
            status_note=item.get("status_note"),
        )
    )


def seed_visits(db: Session) -> Stats:
    stats = Stats()
    payload = _load_json(SEEDS_DIR / "demo_visits.json")
    ref = date.today()

    customers = {c.direct_sales_code: c for c in db.execute(select(Customer)).scalars()}
    managers = {m.name: m for m in db.execute(select(Manager)).scalars()}

    # 去重键：同客户 + 同日期 + 同摘要前缀。摘要前 30 字足以区分同一客户同一天的多条走访，
    # 又不受文本细微改动影响 —— 用整段摘要做键会让"改了个错别字"变成"又插一条"。
    existing: set[tuple[int, date, str]] = set()
    for customer_id, visit_date, summary in db.execute(
        select(Visit.customer_id, Visit.visit_date, Visit.summary)
    ).all():
        existing.add((customer_id, visit_date, summary[:30]))

    # 独立跟进事项没有走访那样的天然复合键，用「客户 + 内容前缀 + 截止日期」兜底。
    # 单独去重是必须的：漏掉这一处，每次重跑都会把它们再插一遍 —— 而这恰恰是
    # 幂等性最容易被悄悄破坏的地方（走访去了重，跟进没去，看起来"大部分没重复"）。
    existing_standalone: set[tuple[int, str, date]] = set()
    for customer_id, content, due_date in db.execute(
        select(FollowUp.customer_id, FollowUp.content, FollowUp.due_date).where(
            FollowUp.visit_id.is_(None)
        )
    ).all():
        existing_standalone.add((customer_id, content[:30], due_date))

    touched_customers: set[int] = set()
    for item in payload.get("visits", []):
        code = item["customer_code"]
        customer = customers.get(code)
        if customer is None:
            print(f"  ! 走访引用的客户 {code} 不存在，跳过")
            stats.skipped += 1
            continue

        visit_date = ref + timedelta(days=int(item["visit_date_offset_days"]))
        summary = item["summary"].strip()
        key = (customer.id, visit_date, summary[:30])
        if key in existing:
            stats.skipped += 1
            continue

        owner_name = (item.get("owner_manager_name") or "").strip()
        owner = managers.get(owner_name)
        if owner_name and owner is None:
            print(f"  ! 走访负责人「{owner_name}」不在种子组织里，回落到客户当前经理")
        owner_id = owner.id if owner else customer.manager_id

        visit = Visit(
            customer_id=customer.id,
            visit_date=visit_date,
            our_participants=item["our_participants"],
            their_participants=item.get("their_participants"),
            summary=summary,
            key_conclusions=item.get("key_conclusions"),
            owner_manager_id=owner_id,
            created_by="seed",
        )
        db.add(visit)
        db.flush()

        for fu_item in item.get("follow_ups", []):
            _add_follow_up(
                db,
                customer_id=customer.id,
                visit_id=visit.id,
                owner_manager_id=owner_id,
                item=fu_item,
                ref=ref,
            )
        existing.add(key)
        touched_customers.add(customer.id)
        stats.created += 1

    for item in payload.get("standalone_follow_ups", []):
        code = item["customer_code"]
        customer = customers.get(code)
        if customer is None:
            print(f"  ! 独立跟进事项引用的客户 {code} 不存在，跳过")
            stats.skipped += 1
            continue
        due_date = ref + timedelta(days=int(item.get("due_offset_days", 0)))
        key = (customer.id, item["content"].strip()[:30], due_date)
        if key in existing_standalone:
            stats.skipped += 1
            continue
        _add_follow_up(
            db,
            customer_id=customer.id,
            visit_id=None,
            owner_manager_id=customer.manager_id,
            item=item,
            ref=ref,
        )
        existing_standalone.add(key)
        touched_customers.add(customer.id)
        stats.created += 1

    db.flush()

    # `last_visit_date` 的唯一维护点（services/visits.py）。这里不自己算 ——
    # 自己算就等于多出第二份实现，早晚与走访写入路径漂移。
    for customer_id in sorted(touched_customers):
        recompute_last_visit_date(db, customer_id)

    return stats


# ============================================================
# 5. 商机（M3 看板演示必需的「有内容」保证）
# ============================================================


def seed_projects(db: Session) -> Stats:
    """把区域 profile 的项目池同步进库（只读表的唯一写入通道）。

    刻意复用 `services/ingest.sync_projects_from_profile` 而不是自己写 INSERT：
    那是项目池**唯一**的同步实现（HTTP 契约与种子脚本共用同一个函数），
    在这里复制一份会让「停用而非删除」「sector 回落 profile」这些规则出现第二个版本。
    """
    from app.services import ingest as ingest_service

    before = db.execute(select(func.count(Project.id))).scalar_one()
    result = ingest_service.sync_projects_from_profile(db)
    stats = Stats()
    stats.created = result.created
    stats.updated = result.updated
    stats.skipped = max(0, before - result.updated)
    return stats


def seed_opportunities(db: Session) -> Stats:
    """导入演示商机。

    **走服务层的 `create_opportunity`，不直接落 ORM。** 与走访那一段的取舍相反，
    原因是这里必须复现三件由服务层保证的事：首条阶段留痕（`from_stage=NULL`）、
    `stage_changed_at == created_at`（否则新建商机立刻显示「停滞 N 天」）、以及审计写入。
    自己 INSERT 就等于把这三条不变式抄一遍，早晚与 M3 的服务层漂移。

    代价是拿到对象后要**回填演示所需的时序**（制造停滞 / 本月签约）。这是刻意的：
    接口层不允许把「创建时间」设在过去，而演示数据必须能造出「90 天没动过」这种状态 ——
    否则看板的停滞标记与「本月已签约」永远是 0，等于没演示。
    """
    from app.models.opportunity import Opportunity, OpportunityStageLog
    from app.schemas.opportunity import OpportunityCreate
    from app.services import opportunity as opportunity_service

    stats = Stats()
    payload = _load_json(SEEDS_DIR / "demo_opportunities.json")
    today = date.today()
    ts = now()

    customers = {c.direct_sales_code: c for c in db.execute(select(Customer)).scalars()}
    existing = {
        (opp.customer_id, opp.title)
        for opp in db.execute(select(Opportunity)).scalars()
    }

    def _month_day(value: int) -> date:
        """本月第 N 日，并夹到今天为止（不造出「未来才创建」的留痕）。"""
        candidate = date(today.year, today.month, min(int(value), 28))
        return min(candidate, today)

    for item in payload["opportunities"]:
        customer = customers.get(item["customer_code"])
        if customer is None:
            print(f"  ⚠️ 跳过：客户编码不存在 {item['customer_code']}（{item['title']}）")
            stats.skipped += 1
            continue
        if (customer.id, item["title"]) in existing:
            stats.skipped += 1
            continue

        opp = opportunity_service.create_opportunity(
            db,
            OpportunityCreate(
                customer_id=customer.id,
                title=item["title"],
                stage=item["stage"],
                est_amount=item.get("est_amount"),
                actual_amount=item.get("actual_amount"),
                est_close_date=(
                    _month_day(item["est_close_month_day"])
                    if "est_close_month_day" in item
                    else (
                        today + timedelta(days=int(item["est_close_offset_days"]))
                        if "est_close_offset_days" in item
                        else None
                    )
                ),
                next_action=item.get("next_action"),
                next_action_date=(
                    today + timedelta(days=int(item["next_action_offset_days"]))
                    if "next_action_offset_days" in item
                    else None
                ),
            ),
            actor="seed",
        )

        # 回填时序：创建时间、最近阶段变更时间，以及首条留痕的时间（三者同源才自洽）
        if "stage_changed_month_day" in item:
            stage_at = _month_day(item["stage_changed_month_day"])
        else:
            stage_at = ts - timedelta(days=int(item.get("stage_changed_offset_days", 0)))
        opp.stage_changed_at = stage_at
        opp.created_at = ts - timedelta(days=int(item.get("created_offset_days", 0)))
        db.flush()

        db.execute(
            OpportunityStageLog.__table__.update()
            .where(
                OpportunityStageLog.opportunity_id == opp.id,
                OpportunityStageLog.from_stage.is_(None),
            )
            .values(changed_at=stage_at)
        )
        stats.created += 1

    db.flush()
    return stats


# ============================================================
# 6. 采集批次与片区动态事件（M4 演示）
# ============================================================


def seed_monitor_events(db: Session) -> Stats:
    """导入演示采集批次与事件。

    **刻意走真实的 ingest 服务**（`start_run` → `ingest_events` → `finish_run`），
    而不是直接落 ORM。两个好处：
    ① 演示数据与真实采集写入路径完全一致 —— 去重指纹、未知枚举降级、赛道→板块映射、
       高价值推导、`event_count` 以库内为准，全都真实跑一遍；
    ② 它顺带成为一次端到端自检：如果哪天契约改坏了，导入种子时就会暴露，
       而不是等真实采集上线才发现。

    幂等靠 `content_hash` 的 UNIQUE 约束：重复导入时 `ingest_events` 会如实报「跳过」。
    因此这里**不预查**是否已导入过 —— 那会引入第二份去重实现。
    """
    from app.schemas.ingest import IngestEventIn, IngestRunFinish
    from app.services import ingest as ingest_service

    stats = Stats()
    payload = _load_json(SEEDS_DIR / "demo_monitor_events.json")
    today = date.today()

    for spec in payload["runs"]:
        day = today + timedelta(days=int(spec["started_offset_days"]))
        started_at = datetime.combine(day, time(hour=int(spec.get("started_hour", 8)), minute=0))

        run = ingest_service.start_run(db, slot=spec["slot"], trigger=spec["trigger"])
        # 回填批次时间：接口层只接受"现在"，而演示必须能造出跨天的批次
        # （否则质量趋势图只有一根柱子、新鲜度也永远落在「正常」档）。
        run.started_at = started_at

        items: list[IngestEventIn] = []
        for event_spec in spec["events"]:
            event_date = today + timedelta(days=int(event_spec.get("event_date_offset_days", 0)))
            data = {key: value for key, value in event_spec.items() if key != "event_date_offset_days"}
            items.append(IngestEventIn.model_validate({**data, "event_date": event_date}))

        result = ingest_service.ingest_events(db, run_id=run.id, items=items)
        stats.created += result.created
        stats.skipped += result.skipped

        ingest_service.finish_run(
            db,
            run.id,
            IngestRunFinish(
                status=spec["status"],
                source_counts=spec.get("source_counts"),
                merged_count=spec.get("merged_count"),
                strong_hits=spec.get("strong_hits"),
                candidate_hits=spec.get("candidate_hits"),
                noise_blocked=spec.get("noise_blocked"),
                source_count=spec.get("source_count"),
                failed_sources=spec.get("failed_sources"),
                error_msg=spec.get("error_msg"),
            ),
        )
        # finish_run 会把 finished_at 设成"现在"，这里同样回填到批次当天，
        # 让「新鲜度」与「耗时」两个口径自洽（否则会出现耗时数天的荒谬批次）
        run.finished_at = started_at + timedelta(minutes=6 if spec["status"] == "partial" else 3)
    db.flush()
    return stats


# ============================================================
# 7. 积分维度定义（M5）
# ============================================================


def seed_score_metrics(db: Session) -> Stats:
    """导入 9 个积分维度定义 + 全局默认目标值。

    `score_metrics` 是**只读表**（m5 §2.1），种子是它唯一的写入通道。
    幂等按 `metric_key` 判重；已存在则**更新**（而非跳过）—— 维度定义的修正
    （如周界规则写错了）必须能通过重跑种子生效，否则只能手工改库。
    """
    from app.enums import DEFAULT_BONUS_CAP_PCT
    from app.models.score import ScoreMetric, ScoreWeekly, ScoreTarget

    stats = Stats()
    payload = _load_json(SEEDS_DIR / "score_metrics.json")

    existing = {metric.metric_key: metric for metric in db.execute(select(ScoreMetric)).scalars()}
    for spec in payload["metrics"]:
        metric = existing.get(spec["metric_key"])
        if metric is None:
            db.add(ScoreMetric(**spec))
            stats.created += 1
            continue
        for key, value in spec.items():
            setattr(metric, key, value)
        stats.updated += 1

    # 全局默认目标值（week_label 为空）。幂等：同一 metric_key 的全局行只保留一条。
    defaults = payload.get("default_targets", {})
    for metric_key, target in defaults.items():
        if metric_key.startswith("_"):
            continue
        row = db.execute(
            select(ScoreTarget).where(
                ScoreTarget.metric_key == metric_key, ScoreTarget.week_label.is_(None)
            )
        ).scalar_one_or_none()
        if row is None:
            db.add(
                ScoreTarget(
                    week_label=None,
                    metric_key=metric_key,
                    target_value=None if target is None else target,
                    bonus_cap_pct=DEFAULT_BONUS_CAP_PCT,
                )
            )
            stats.created += 1
        else:
            row.target_value = None if target is None else target
            if row.bonus_cap_pct is None:
                row.bonus_cap_pct = DEFAULT_BONUS_CAP_PCT
            stats.updated += 1

    db.flush()
    return stats


def seed_score_entries(db: Session) -> Stats:
    """造几周的演示积分，让积分总览与趋势页有内容可看。

    **走服务层的 `upsert_individual`**，而不是直接写 ORM —— 这样它顺带验证了
    整条算分链路（子项得分、总得分、排名、小组派生）。直接落 ORM 会绕过全部规则，
    造出一份"看起来对但算不出来"的数据。

    刻意造出的状态（供肉眼验证规则，不是数据错误）：
      · 双线发展积分有一周为**负**（存量降值）→ 验证「负进度得 0 分」；
      · 有两个子项**目标值未设置**（种子里留空）→ 该行得 0 并标注；
      · 最后一周刻意让排名**换位** → 验证 ↑↓ 排名变化；
      · 有一周少录一名经理 → 小组榜显示「N 名成员未录入」。
    """
    from sqlalchemy import select as _select

    from app.models.score import ScoreMetric, ScoreWeekly
    from app.services import score as score_service

    stats = Stats()
    metrics = [row.metric_key for row in db.execute(_select(ScoreMetric)).scalars()]
    if not metrics:
        print("  ⚠️ 积分维度未导入，跳过演示积分（请先运行 --only scores）")
        return stats

    managers = list(db.execute(select(Manager)).scalars())
    if not managers:
        print("  ⚠️ 没有客户经理，跳过演示积分")
        return stats

    # 近 4 周（含当前周），由远及近录入
    weeks = list(reversed(recent_week_labels(4, today=date.today())))

    #: 每人每周的完成量系数：让 6 个人分数有区分度，且最后两周名次发生变化
    #: 结构：{经理名: [第 1 周, 第 2 周, 第 3 周, 第 4 周]}，值是"目标值的倍数"
    plan: dict[str, list[float]] = {
        "张三": [1.10, 1.05, 0.95, 1.25],
        "赵六": [0.95, 1.15, 1.20, 0.90],
        "李四": [1.05, 0.95, 1.00, 1.15],
        "钱七": [0.80, 0.90, 1.10, 1.05],
        "王五": [0.90, 0.85, 0.90, 1.10],
        "孙八": [0.70, 0.75, 0.80, 0.95],
    }

    for week_index, week_label in enumerate(weeks):
        config = score_service.resolve_config(db, week_label)
        for order, manager in enumerate(managers):
            factors = plan.get(manager.name)
            if factors is None:
                continue
            # 第 2 周刻意少录一名经理 → 触发「N 名成员未录入」标注
            if week_index == 1 and order == len(managers) - 1:
                continue

            factor = factors[week_index]
            items: list[dict] = []
            for metric_key in metrics:
                target = config[metric_key]["target_value"]
                if target is None or float(target) <= 0:
                    # 目标值未设置：给个完成量但不会产生得分 —— 正是要演示的场景
                    complete = 10.0
                else:
                    complete = round(float(target) * factor, 2)
                # 双线发展积分在某一周为负（存量降值），验证负进度归零
                if metric_key == "shuangxian" and week_index == 2 and order == 0:
                    complete = -41.8
                items.append({"metric_key": metric_key, "weekly_complete": complete})

            score_service.upsert_individual(
                db,
                week_label=week_label,
                manager_id=manager.id,
                items=items,
                actor="seed",
            )
            stats.created += 1

    db.flush()
    return stats


# ============================================================
# 8. 存量合同台账（M6 到期雷达）
# ============================================================


def _reset_contracts(db: Session) -> None:
    """清空存量合同台账。

    **不做物理删除的业务表在这里是例外** —— 那条例外约束的是"运行期业务数据"
    （误删代价高、需审计留痕）；种子重置面向的是**演示库**，清空的是种子自己
    造出来的合成行，与清空走访同理。真实部署不会对生产库执行 `--reset`。
    """
    from app.models.existing_contract import ExistingContract

    db.execute(delete(ExistingContract))
    db.flush()


def seed_contracts(db: Session) -> Stats:
    """导入演示存量合同台账（M6，m6-existing-renewal.md §2）。

    **刻意直接落 ORM，不复用 `services/existing_contracts.import_contracts`。**
    取舍与走访一致、与商机相反：服务层导入的幂等语义是「命中即非空字段覆盖更新」
    （承载 CRM 导出续约：新到期日自动刷新台账）。但种子重跑的期望是「命中即跳过」——
    演示时有人手工改过归属/到期日（比如现场演示「抢回翻转」），重跑种子不该把它
    们打回文件值。业务键 `(客户名, 合同名)` 与 m6 §2.2 对齐，去重口径一致。

    日期用 `signed_offset_days` / `expiry_offset_days` 相对今天换算，理由见模块
    docstring 第 2 条。覆盖三档到期窗口（临期 / 空窗 / 失守）× 两种归属
    （我方 / 竞对），让合同页与到期雷达一次就能看到全部状态。

    客户按 `customer_name` 精确匹配主数据（不模糊猜，同 m6 §2.2）；未匹配置空并
    在界面提示补录。`project_id` 只在项目池里存在时关联，否则置空并提示 ——
    种子可随仓库发布，但部署方的项目池未必与示例 profile 完全一致。
    """
    from app.models.existing_contract import ExistingContract

    stats = Stats()
    payload = _load_json(SEEDS_DIR / "demo_contracts.json")
    ref = date.today()

    customers = {c.name: c for c in db.execute(select(Customer)).scalars()}
    project_ids = {p.id for p in db.execute(select(Project)).scalars()}
    manager_names = {m.name for m in db.execute(select(Manager)).scalars()}
    existing = {
        (row.customer_name, row.contract_name)
        for row in db.execute(select(ExistingContract)).scalars()
    }

    for item in payload["contracts"]:
        customer_name = item["customer_name"].strip()
        contract_name = item["contract_name"].strip()
        if (customer_name, contract_name) in existing:
            stats.skipped += 1
            continue

        customer = customers.get(customer_name)
        if customer is None:
            print(f"  ! 合同「{contract_name}」的客户「{customer_name}」不在客户主数据里，置空关联")

        project_id = item.get("project_id")
        if project_id and project_id not in project_ids:
            print(f"  ! 合同「{contract_name}」关联的项目 {project_id} 不在项目池里，置空关联")
            project_id = None

        owner_name = (item.get("owner") or "").strip()
        if owner_name and owner_name not in manager_names:
            print(f"  ! 合同「{contract_name}」的负责人「{owner_name}」不在种子组织里（原样保留）")

        db.add(
            ExistingContract(
                customer_id=customer.id if customer else None,
                customer_name=customer_name,
                contract_name=contract_name,
                project_id=project_id,
                amount=item.get("amount"),
                signed_date=(
                    ref + timedelta(days=int(item["signed_offset_days"]))
                    if "signed_offset_days" in item
                    else None
                ),
                expiry_date=ref + timedelta(days=int(item["expiry_offset_days"])),
                ownership=item.get("ownership", "ours"),
                counterparty=item.get("counterparty"),
                owner=owner_name or None,
                status=item.get("status", "active"),
                notes=item.get("notes"),
            )
        )
        existing.add((customer_name, contract_name))
        stats.created += 1

    db.flush()
    return stats


# ============================================================
# 入口
# ============================================================


def run(*, reset: bool = False, only: str | None = None) -> dict[str, Stats]:
    db = SessionLocal()
    result: dict[str, Stats] = {}
    try:
        if reset:
            print("→ 清空既有走访 / 跟进事项 / 提醒记录 / 存量合同…")
            _reset_visits(db)
            _reset_contracts(db)

        if only in (None, "org"):
            print("→ 导入板块…")
            result["板块"] = seed_sectors(db)
            print("→ 导入小组与客户经理…")
            result["组织"] = seed_org(db)
        if only in (None, "customers"):
            print("→ 导入客户及其板块归属…")
            result["客户"] = seed_customers(db)
        if only in (None, "visits"):
            print("→ 导入走访与跟进事项…")
            result["走访"] = seed_visits(db)
        if only in (None, "projects"):
            print("→ 同步项目池（区域 profile）…")
            result["项目池"] = seed_projects(db)
        if only in (None, "opportunities"):
            print("→ 导入演示商机…")
            result["商机"] = seed_opportunities(db)
        if only in (None, "monitor"):
            print("→ 导入演示采集批次与片区动态事件…")
            result["片区动态"] = seed_monitor_events(db)
        if only in (None, "scores"):
            print("→ 导入积分维度定义与全局默认目标值…")
            result["积分维度"] = seed_score_metrics(db)
        if only in (None, "score_entries"):
            print("→ 导入演示积分（近 4 周）…")
            result["演示积分"] = seed_score_entries(db)
        if only in (None, "contracts"):
            print("→ 导入存量合同台账…")
            result["存量合同"] = seed_contracts(db)

        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    return result


def _summary(db: Session) -> list[str]:
    """导入后的库内实数。用真实计数收尾，而不是复述"我导入了多少"。"""
    from app.models.existing_contract import ExistingContract

    return [
        f"板块 {db.execute(select(func.count(Sector.id))).scalar_one()} 个",
        f"小组 {db.execute(select(func.count(Group.id))).scalar_one()} 个 / "
        f"经理 {db.execute(select(func.count(Manager.id))).scalar_one()} 位",
        f"客户 {db.execute(select(func.count(Customer.id))).scalar_one()} 家 "
        f"（重点 {db.execute(select(func.count(Customer.id)).where(Customer.is_key_customer.is_(True))).scalar_one()} 家）",
        f"走访 {db.execute(select(func.count(Visit.id))).scalar_one()} 条 / "
        f"跟进事项 {db.execute(select(func.count(FollowUp.id))).scalar_one()} 条",
        f"商机 {db.execute(select(func.count(Opportunity.id))).scalar_one()} 条 "
        f"（在途 {db.execute(select(func.count(Opportunity.id)).where(Opportunity.stage.in_(IN_PROGRESS_STAGE_VALUES))).scalar_one()} 条）",
        f"项目池 {db.execute(select(func.count(Project.id))).scalar_one()} 个",
        f"采集批次 {db.execute(select(func.count(MonitorIngestRun.id))).scalar_one()} 个 / "
        f"片区动态 {db.execute(select(func.count(MonitorEvent.id))).scalar_one()} 条",
        f"积分维度 {db.execute(select(func.count(ScoreMetric.id))).scalar_one()} 个 / "
        f"积分记录 {db.execute(select(func.count(ScoreWeekly.id))).scalar_one()} 条",
        f"存量合同 {db.execute(select(func.count(ExistingContract.id))).scalar_one()} 条 "
        f"（我方 {db.execute(select(func.count(ExistingContract.id)).where(ExistingContract.ownership == 'ours')).scalar_one()} 条 / "
        f"竞对 {db.execute(select(func.count(ExistingContract.id)).where(ExistingContract.ownership == 'competitor')).scalar_one()} 条）",
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.scripts.seed_demo",
        description="导入 backend/seeds/ 下的合成演示数据（幂等）",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="先清空走访/跟进事项/提醒记录与存量合同再导入（客户与板块不会被删除）",
    )
    parser.add_argument(
        "--only",
        choices=[
            "org",
            "customers",
            "visits",
            "projects",
            "opportunities",
            "monitor",
            "scores",
            "score_entries",
            "contracts",
        ],
        default=None,
        help="只导入其中一组",
    )
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    print(f"种子目录：{SEEDS_DIR}")
    result = run(reset=args.reset, only=args.only)

    print()
    for name, stats in result.items():
        print(f"  {name:<6} {stats}")
    print()

    db = SessionLocal()
    try:
        for line in _summary(db):
            print(f"  · {line}")
    finally:
        db.close()
    print()
    print("完成。启动服务后可立即看到首页提醒、客户清单与走访记录。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
