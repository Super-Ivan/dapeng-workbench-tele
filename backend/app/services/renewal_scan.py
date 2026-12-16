"""M6 到期扫描：基于合同台账自产 renewal 事件（ADR-009）。

**权属结论（ADR-009，改动前必读）**：
「合同还有 30 天到期」是我方内部数据的确定性推导，**不是关于外部世界的情报**；
让采集器经手只是零信息增益的中转，还会把最关键的警报挂在最不可控组件的存活上。
故本服务由工作台 scheduler 调用，**直插 `monitor_events`**（不走 ingest API），
以 `source_group = internal` 自证身份；该值对采集器封闭（契约 1.4 校验拒绝）。

## 双视角措辞（V1.1，D96）

台账含我方与竞对两类合同：同一个到期倒计时，对两类合同是**相反的攻防含义**。
我方合同到期 → 防守（续约）；竞对合同到期 → 进攻（抢单）。事件标题/摘要按
`ownership` 四组分化；失守归档理由同样分化。窗口阈值（30/90）两类合同共用。

## 幂等设计（与 M4 content_hash 机制的衔接）

M4 幂等靠 `content_hash = SHA256(归一标题 + event_date)` 的 UNIQUE 约束。
本服务的标题**刻意不含剩余天数**（天数放 summary / raw_data）：

- 窗口内每天扫描：hash 不变 → 命中已有行 → 就地 UPDATE `raw_data.remaining_days`
  / `summary` / `collected_at`（天数刷新，不产生新事件）
- 窗口阶段切换（临期 → 空窗）：标题措辞变化 → 新 hash → 新事件插入，
  同时归档旧阶段事件（同一合同的其它活跃自产 renewal 事件）
- 合同续约（`expiry_date` 被改）：旧窗口 hash 不再命中 → 旧事件归档
  （`PUT /api/contracts/{id}` 里已同步归档，本扫描兜底再扫一遍）
- 合同恢复（`archived`/`lost` → `active`，批量或逐条 PUT）：归档只是打标记、不删事件，
  hash 不变故命中**已归档**旧事件；此时若该事件**仅被系统归档**、合同仍 active 且处于
  提醒窗口内，则撤销系统归档标记（**人工归档保持粘性**）—— 提醒自动回来。详见
  `_reactivate_event`。

## 生命周期窗口（m6 §1.2 / shared-definitions §3.11）

| 阶段 | 窗口 | 行为 |
|------|------|------|
| 临期 | 到期前 30 天内 | 正常提醒，`window_phase=pre_expiry` |
| 空窗 | 到期后 90 天内 | 高优先级措辞（竞对切入窗口），`window_phase=gap` |
| 失守 | 到期超 90 天 | 事件自动归档（archive 标记，可撤销） |
| 无窗口 | 其余 | 不生成事件 |
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session
from app.enums import (
    Confidence,
    EventMarkKind,
    EventType,
    ExistingContractStatus,
    RENEWAL_ACTOR,
    RENEWAL_SOURCE,
    RENEWAL_SOURCE_GROUP_INTERNAL,
    RENEWAL_WINDOW_DAYS_AFTER,
    RENEWAL_WINDOW_DAYS_BEFORE,
)
from app.models.existing_contract import ExistingContract
from app.models.mixins import now
from app.models.monitor import MonitorEvent, MonitorEventMark, MonitorIngestRun, Project
from app.services.audit import record_audit
from app.services.ingest import compute_content_hash

#: 窗口参数（单一来源：`app/enums.py` §3.11 `RENEWAL_WINDOW_DAYS_*`）。
#: 30 = 临期提前天数；90 = 空窗→失守边界。
#: 此处以「导入自 enums」的形式保留同名符号，`renewal_scan.RENEWAL_WINDOW_DAYS_*`
#: 仍可被引用（见 `__all__`），但数值只在 enums 定义一次。
#: ⚠️ 与台账 `due30`/`due90` 筛选窗口**是两组不同的常量**（数值碰巧相同，刻意分开定义，
#: 详见 enums 处注释）——提醒窗口调参不应悄悄改掉筛选语义。

#: 扫描批次在 `monitor_ingest_runs.slot` 上的标识。
#: 契约里采集器的 slot 枚举是 morning/noon/evening/ad_hoc —— 本值仅由工作台内部
#: 写入（不走 ingest 校验），批次历史里天然形成"扫描日志"。
RENEWAL_SCAN_SLOT = "renewal"

#: raw_data 里标记"这是工作台自产事件"的键（ADR-009：溯源自证 + 幂等键载体）。
_ORIGIN = "workbench_scheduler"


@dataclass
class RenewalScanResult:
    """扫描结果（schema：RenewalScanResult）。"""

    run_id: int
    contracts_scanned: int = 0
    created: int = 0
    updated: int = 0
    archived: int = 0
    notes: list[str] = field(default_factory=list)


def classify_window(days_until_expiry: int) -> str | None:
    """窗口分类（纯函数，便于单测）。

    `days_until_expiry` = expiry_date - today（正=未到，负=已过 N 天）。
    返回 `pre_expiry` / `gap` / None（无窗口）。失守（>90 天）由调用方归档处理，
    不在此返回 —— 它要的是"归档"而非"生成"。
    """
    if 1 <= days_until_expiry <= RENEWAL_WINDOW_DAYS_BEFORE:
        return "pre_expiry"
    if -RENEWAL_WINDOW_DAYS_AFTER <= days_until_expiry <= 0:
        return "gap"
    return None


def is_lost(days_until_expiry: int) -> bool:
    """失守判定：到期超 90 天（推定丢单，事件自动归档）。"""
    return days_until_expiry < -RENEWAL_WINDOW_DAYS_AFTER


def _is_competitor(contract: ExistingContract) -> bool:
    """竞对合同判定（D96）：归属字段为准；迁移前的旧行无此属性时按我方处理。"""
    return getattr(contract, "ownership", None) == "competitor"


def build_title(contract: ExistingContract, phase: str) -> str:
    """事件标题 —— **不含剩余天数**（天数进 summary/raw_data，保证 hash 稳定）。

    措辞按**归属 × 窗口**四组分化（m6 V1.1 §2.3，D96）：
    - 我方（防守）：临期「存量到期」/ 空窗「已过期未续约（竞对切入窗口）」—— V1.0 措辞不变；
    - 竞对（进攻）：临期「提前接触窗口」/ 空窗「抢回机会窗口」。
    同一个到期倒计时，对两类合同是相反的攻防含义。
    """
    name = f"{contract.customer_name} · {contract.contract_name}"
    d = contract.expiry_date.isoformat()
    if _is_competitor(contract):
        if phase == "pre_expiry":
            return f"竞对合同临期 · {name}（{d} 到期，提前接触窗口）"
        return f"竞对合同到期 · {name}（{d} 已到期，抢回机会窗口）"
    if phase == "pre_expiry":
        return f"存量到期 · {name}（{d} 到期）"
    return f"已过期未续约 · {name}（{d} 已到期，竞对切入窗口）"


def build_summary(contract: ExistingContract, days: int, phase: str) -> str:
    """摘要行：窗口语义（按归属分化）+ 剩余天数 + 金额/签约日/负责人/竞对方。"""
    parts: list[str] = []
    if _is_competitor(contract):
        if phase == "pre_expiry":
            parts.append(f"距到期 {days} 天，竞对合同进入接触期 —— 提前对接客户，评估替换方案")
        else:
            parts.append(f"已过期 {abs(days)} 天，客户未与竞对续约 —— 抢回机会窗口，高优先级")
        if getattr(contract, "counterparty", None):
            parts.append(f"竞对方 {contract.counterparty}")
    else:
        if phase == "pre_expiry":
            parts.append(f"距到期 {days} 天，建议启动续约跟进")
        else:
            parts.append(f"已过期 {abs(days)} 天，未续约 —— 竞争对手切入窗口，高优先级")
    if contract.amount:
        parts.append(f"金额 {contract.amount}")
    if contract.signed_date:
        parts.append(f"签约 {contract.signed_date.isoformat()}")
    if contract.owner:
        parts.append(f"负责人 {contract.owner}")
    return " · ".join(parts)


def _find_own_events(db: Session, contract_id: int) -> list[MonitorEvent]:
    """找某合同的全部**活跃**（未归档）自产 renewal 事件。

    自产事件的识别：event_type=renewal + source_group=internal + raw_data.origin 匹配 +
    raw_data.contract_id 匹配。不依赖 title 格式 —— 措辞将来调整也不影响找回。
    事件量 = 合同数 × 窗口数（很小），Python 层过滤 raw_data 即可，无需 JSON1 函数。
    """
    stmt = (
        select(MonitorEvent)
        .where(
            MonitorEvent.event_type == EventType.RENEWAL.value,
            MonitorEvent.source_group == RENEWAL_SOURCE_GROUP_INTERNAL,
        )
        .order_by(MonitorEvent.id)
    )
    candidates = db.scalars(stmt).all()
    result = []
    for ev in candidates:
        raw = ev.raw_data or {}
        if raw.get("origin") != _ORIGIN:
            continue
        if raw.get("contract_id") != contract_id:
            continue
        if any(m.kind == EventMarkKind.ARCHIVE.value for m in ev.marks):
            continue
        result.append(ev)
    return result


def _load_own_events_index(db: Session) -> dict[object, list[MonitorEvent]]:
    """一次性加载全部**活跃**自产 renewal 事件，按 `contract_id` 分组。

    `_find_own_events` 每次调用都会重新加载**全部** internal renewal 事件，再在
    Python 层按 `contract_id` 过滤；而扫描对每份合同都要查 1~2 次，1349 份合同
    就是上千次全表加载。本函数在扫描入口加载一次，循环内 O(1) 取某合同的事件。

    过滤与排序口径与 `_find_own_events` **完全一致**：同样的 origin 过滤、同样的
    归档过滤、同样按 `id` 升序；只是把"每次查"换成"查一次 + 分组复用"。
    """
    stmt = (
        select(MonitorEvent)
        .where(
            MonitorEvent.event_type == EventType.RENEWAL.value,
            MonitorEvent.source_group == RENEWAL_SOURCE_GROUP_INTERNAL,
        )
        .order_by(MonitorEvent.id)
    )
    index: dict[object, list[MonitorEvent]] = {}
    for ev in db.scalars(stmt).all():
        raw = ev.raw_data or {}
        if raw.get("origin") != _ORIGIN:
            continue
        if any(m.kind == EventMarkKind.ARCHIVE.value for m in ev.marks):
            continue
        index.setdefault(raw.get("contract_id"), []).append(ev)
    return index


def _archive_event(db: Session, event: MonitorEvent, *, reason: str) -> bool:
    """给自产事件打归档标记（幂等；系统来源标记，可人工撤销、写审计日志）。

    幂等检查兼顾两类来源：**已落库**的标记（`event.marks` 关系）与
    **本会话刚 add 尚未 flush** 的标记（`db.new`）—— 后者不在关系集合里，
    只查关系会在同会话重复调用时撞 `event_id+kind` UNIQUE 约束
    （PUT 翻转场景双触发时揭出，已修调用方合并为单次，此处再固防御）。
    """
    if any(m.kind == EventMarkKind.ARCHIVE.value for m in event.marks):
        return False
    for obj in db.new:
        if (
            isinstance(obj, MonitorEventMark)
            and obj.event_id == event.id
            and obj.kind == EventMarkKind.ARCHIVE.value
        ):
            return False
    db.add(
        MonitorEventMark(
            event_id=event.id,
            kind=EventMarkKind.ARCHIVE.value,
            actor=RENEWAL_ACTOR,
            note=f"系统自动归档：{reason}",
        )
    )
    record_audit(
        db=db,
        actor=RENEWAL_ACTOR,
        action="monitor_event_mark",
        entity_type="monitor_event",
        entity_id=event.id,
        after={"kind": EventMarkKind.ARCHIVE.value, "note": f"系统自动归档：{reason}"},
    )
    return True


def _human_archive_marks(event: MonitorEvent) -> list[MonitorEventMark]:
    """该事件上的**人工**归档标记（`actor != RENEWAL_ACTOR`）。

    判别依据是 `MonitorEventMark.actor`：系统归档一律由 `_archive_event` 以
    `RENEWAL_ACTOR="system"` 写入，用户在界面手动归档则记登录标识。只要存在**任何**
    一条人工归档标记，人的显式决定就保持粘性 —— 子系统不得悄悄撤销（本函数即该
    判据的单一来源，`_reactivate_event` 据此拒绝撤销）。
    """
    return [
        m
        for m in event.marks
        if m.kind == EventMarkKind.ARCHIVE.value and m.actor != RENEWAL_ACTOR
    ]


def _reactivate_event(
    db: Session, event: MonitorEvent, *, contract: ExistingContract, phase: str
) -> bool:
    """**受控重新激活**：在「本该提醒」的前提下，撤销**系统**归档标记。

    背景（修复的裂缝）：归档 renewal 提醒是**打 `MonitorEventMark(kind=archive)` 标记、
    不删事件行**；恢复合同只改 `status`，不动事件。恢复后重跑扫描时，`_ensure_event`
    先按 `content_hash` 找到那条**已归档**旧事件（标题与到期日未变 → hash 相同），
    原本只就地刷新 summary/raw_data，归档标记原样保留 → 事件既不可见、又占着 hash
    唯一约束挡住新建，提醒**永久回不来**。无论批量恢复还是逐条 PUT 改回 active，走的
    都是同一条路，故在命中已存在事件的这条分支上补上重新激活。

    触发条件**三条同时成立**（缺一不可）：
    1. 事件上不存在任何**人工**归档标记 —— 人的显式决定粘性（见 `_human_archive_marks`）；
    2. 合同当前 `status == active`（非 active 不该再提醒）；
    3. 当前窗口是「临期」或「空窗」—— 即"本该提醒"；失守在扫描入口就被 `is_lost`
       分流去归档、根本到不了这里，此处的显式判断是**自证意图**，防止将来调用点变化
       时误撤销失守归档。

    满足时删除全部系统归档标记（`(event_id, kind)` 唯一，故至多一条）并逐条写审计
    （沿用 `monitor_event_unmark`，actor 仍为 `system`，与人工取消留痕对称）；返回是否
    发生了撤销。**幂等**：无系统归档标记时不动、不写审计，连续扫描结果稳定。
    """
    if contract.status != ExistingContractStatus.ACTIVE.value:
        return False
    if phase not in ("pre_expiry", "gap"):
        return False
    if _human_archive_marks(event):
        return False

    revoked = False
    for mark in list(event.marks):
        if mark.kind != EventMarkKind.ARCHIVE.value or mark.actor != RENEWAL_ACTOR:
            continue
        db.delete(mark)
        record_audit(
            db=db,
            actor=RENEWAL_ACTOR,
            action="monitor_event_unmark",
            entity_type="monitor_event",
            entity_id=event.id,
            before={
                "kind": EventMarkKind.ARCHIVE.value,
                "actor": mark.actor,
                "marked_at": mark.marked_at,
                "reason": "合同恢复为 active 且在提醒窗口内，撤销系统归档",
            },
        )
        revoked = True
    return revoked


def _ensure_event(
    db: Session,
    run_id: int,
    contract: ExistingContract,
    phase: str,
    days: int,
) -> str:
    """upsert 单条合同的事件：存在同 hash → 刷新天数；否则插入；返回 "updated"/"created"/"noop"。

    事件归属板块**直接取合同关联项目的 `sector_id`**（`event.project_id → project.sector_id`，
    ADR-010 R4）；没有关联项目时 `sector_id` 为 NULL（未归类）。不再携带 chain/track。
    """
    title = build_title(contract, phase)
    content_hash = compute_content_hash(title, contract.expiry_date)

    raw_data = {
        "origin": _ORIGIN,
        "contract_id": contract.id,
        "expiry_date": contract.expiry_date.isoformat(),
        "remaining_days": days,
        "window_phase": phase,
        # 归属溯源（D96）：看板与排查据此区分防守/进攻视角；不改幂等键结构
        "ownership": getattr(contract, "ownership", "ours"),
        "counterparty": getattr(contract, "counterparty", None),
    }
    summary = build_summary(contract, days, phase)
    collected_at = now()

    existing = db.scalars(
        select(MonitorEvent).where(MonitorEvent.content_hash == content_hash)
    ).first()

    if existing is not None:
        # 受控重新激活：若该事件仅被**系统**归档、合同仍 active 且处于提醒窗口，
        # 撤销系统归档标记，让恢复合同后的提醒重新可见（详见 `_reactivate_event`）。
        # 人工归档、失守、非 active 一律维持现状。
        _reactivate_event(db, existing, contract=contract, phase=phase)
        existing.summary = summary
        existing.raw_data = raw_data
        existing.collected_at = collected_at
        # V2.2 改名（存量到期提醒 → 合同到期提醒）后，把活跃旧事件的 source
        # 顺带刷成新值 —— update 分支本就是"每日刷新"机制，旧事件次日自然统一，
        # 无需数据迁移（source 不参与幂等键）。
        existing.source = RENEWAL_SOURCE
        return "updated"

    project: Project | None = None
    if contract.project_id:
        project = db.get(Project, contract.project_id)
    sector_id = project.sector_id if project else None

    db.add(
        MonitorEvent(
            run_id=run_id,
            event_date=contract.expiry_date,
            collected_at=collected_at,
            title=title,
            summary=summary,
            source=RENEWAL_SOURCE,
            source_group=RENEWAL_SOURCE_GROUP_INTERNAL,
            url=None,
            event_type=EventType.RENEWAL.value,
            project_id=contract.project_id,
            sector_id=sector_id,
            customer_id=contract.customer_id,
            confidence=Confidence.STRONG.value,
            is_noise=False,
            raw_data=raw_data,
            content_hash=content_hash,
        )
    )
    return "created"


def run_renewal_scan(db: Session, *, trigger: str = "scheduled") -> RenewalScanResult:
    """扫描入口（scheduler 每日 / 界面手动触发共用）。

    每次扫描创建一个 `slot=renewal` 的采集批次 —— 不改 `monitor_events.run_id`
    的非空约束（PRD 设计时未预见，见 ADR-009 影响），批次历史天然成为扫描日志。
    """
    today = date.today()
    run = MonitorIngestRun(
        slot=RENEWAL_SCAN_SLOT,
        trigger=trigger,
        started_at=now(),
        status="running",
    )
    db.add(run)
    db.flush()

    result = RenewalScanResult(run_id=run.id)
    contracts = db.scalars(
        select(ExistingContract).where(
            ExistingContract.status == ExistingContractStatus.ACTIVE.value
        )
    ).all()
    result.contracts_scanned = len(contracts)

    # 全部活跃自产事件加载**一次**并按合同分组，循环内 O(1) 取用 ——
    # 取代旧实现"每份合同都重新加载全部 internal renewal 事件"（N 份合同 → N 次全表）。
    # 事件只在循环内新增/打标，不改动"某个合同已加载的事件列表"，故一次快照即可。
    own_events_by_contract = _load_own_events_index(db)

    for contract in contracts:
        days = (contract.expiry_date - today).days
        own_events = own_events_by_contract.get(contract.id, [])

        # 失守：自动归档该合同全部活跃自产事件；归档理由按归属分化（m6 V1.1 §2.4）：
        # 我方行 = 推定失守；竞对行 = 推定竞对已续约、机会关闭（提醒语义相反，同一阈值）
        if is_lost(days):
            reason = (
                "到期超 90 天，推定竞对已续约，机会关闭"
                if _is_competitor(contract)
                else "到期超 90 天未续约，推定失守"
            )
            for ev in own_events:
                if _archive_event(db, ev, reason=reason):
                    result.archived += 1
            continue

        phase = classify_window(days)
        if phase is None:
            # 窗口外（如续约后被推远到 200 天后）也要归档旧事件 ——
            # 「无提醒语义」意味着旧提醒事件不再代表现状，遗留活跃会误导看板。
            # PUT / 导入路径已即时归档，这里是 scheduler 兜底（直改 DB 也一致）。
            for ev in own_events:
                if _archive_event(db, ev, reason="合同已不在提醒窗口内（续约推远/时间推移），旧提醒归档"):
                    result.archived += 1
            continue

        outcome = _ensure_event(db, run.id, contract, phase, days)
        if outcome == "created":
            result.created += 1
        elif outcome == "updated":
            result.updated += 1

        # 归档同合同其它阶段的遗留事件（窗口切换：临期→空窗时旧事件不再代表现状）
        keep_hash = compute_content_hash(build_title(contract, phase), contract.expiry_date)
        for ev in own_events:
            if ev.content_hash != keep_hash:
                if _archive_event(db, ev, reason="窗口阶段切换，旧阶段事件归档"):
                    result.archived += 1

    run.status = "success"
    run.finished_at = now()
    run.event_count = result.created
    run.strong_hits = result.created + result.updated
    return result


def archive_contract_renewal_events(
    db: Session,
    contract: ExistingContract,
    *,
    reason: str,
    own_events_index: dict[object, list[MonitorEvent]] | None = None,
) -> int:
    """归档某合同的全部活跃自产事件（合同被改到期日/标记丢单/停用时由 PUT 调用）。

    返回归档条数。幂等：已归档的不重复打标记。

    `own_events_index`（可选）：调用方在**循环外**用 `_load_own_events_index(db)`
    预加载的「按合同分组的事件索引」。传入时本函数 O(1) 取某合同的事件，
    不再触发一次全表加载 —— 批量归档/批量导入 N 份合同因此只加载一次。
    **不传时行为与历史实现完全一致**（逐份 `_find_own_events` 全表加载），
    故单条调用方（`update_contract`）无需改动。

    传入索引时，本函数在归档后**清空该合同在索引中的条目**：索引是循环前的一次
    快照，而归档会使条目失效；清空保证「同一批次内再次归档同一合同」看到的仍是
    「无活跃事件」，与逐次 `_find_own_events` 的口径一致，不会重复打标记。
    （这是必要的：`autoflush=False` 下同会话新加的标记不在 `event.marks` 关系里，
    单靠 `_archive_event` 的幂等检查无法发现它。）
    """
    if own_events_index is None:
        events = _find_own_events(db, contract.id)
    else:
        events = own_events_index.get(contract.id, [])
    archived = 0
    for ev in events:
        if _archive_event(db, ev, reason=reason):
            archived += 1
    if own_events_index is not None:
        # 快照已消费：合同的全部活跃事件都被归档，之后不再有活跃事件。
        own_events_index[contract.id] = []
    return archived


#: 供 router 展示"最后扫描时间"用（批次历史里 slot=renewal 的最近一条）。
def latest_scan_run(db: Session) -> MonitorIngestRun | None:
    stmt = (
        select(MonitorIngestRun)
        .where(MonitorIngestRun.slot == RENEWAL_SCAN_SLOT)
        .order_by(MonitorIngestRun.started_at.desc())
        .limit(1)
    )
    return db.scalars(stmt).first()


__all__ = [
    "RENEWAL_WINDOW_DAYS_AFTER",
    "RENEWAL_WINDOW_DAYS_BEFORE",
    "archive_contract_renewal_events",
    "build_summary",
    "build_title",
    "classify_window",
    "is_lost",
    "latest_scan_run",
    "run_renewal_scan",
]
