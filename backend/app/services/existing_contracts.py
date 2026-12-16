"""存量合同台账（M6）业务逻辑：CRUD、CSV 导入幂等、客户匹配。

设计依据：`docs/PRD/modules/m6-existing-renewal.md` §2 / §3；ADR-009；D93。

**导入幂等**（m6 §2.2）：业务键 = `customer_name + contract_name`（一期一约）。
命中 → 非空字段覆盖更新（承载续约场景：CRM 导出新到期日再上传，台账自动刷新）；
完全相同 → 跳过；未命中 → 新建。错误逐条返回（行号+原因），**不整批回滚**。

**客户匹配**：导入行只有客户名 → **先精确等值**（`customers.name == name`），
不中再按**归一 key**（全角→半角 / 去空白 / 去分隔符 / 剥机构前缀）匹配；
未匹配置空并在导入结果里报 `unmatched_customers`（同「未匹配不猜测」先例）。
归一 key 撞车（多个客户同 key）时**视为未匹配**，宁可「未关联」也不错关联
（见 `_CustomerNameIndex`）。

**续约/丢单的联动**（m6 §2.4）：`expiry_date` 变更或 status → lost/archived 时，
同步归档该合同全部活跃 renewal 事件 —— 不等次日扫描，避免新旧窗口事件并存。
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.enums import (
    CONTRACT_FILTER_DUE_LATER_DAYS,
    CONTRACT_FILTER_DUE_SOON_DAYS,
    ExistingContractOwnership,
    ExistingContractStatus,
    OWNERSHIP_HEADER_MAP,
)
from app.errors import ConflictError, NotFoundError
from app.models.customer import Customer
from app.models.existing_contract import ExistingContract
from app.services import query
from app.services.audit import record_audit
from app.services.batch import batch_apply
from app.services.renewal_scan import _load_own_events_index, archive_contract_renewal_events
from app.services.tabular_import import parse_loose_date


def _to_out(contract: ExistingContract, *, today: date | None = None) -> dict:
    """行 → 响应字典（remaining_days 派生）。schema 层再 from_dict 校验。"""
    today = today or date.today()
    return {
        "id": contract.id,
        "customer_id": contract.customer_id,
        "customer_name": contract.customer_name,
        "contract_name": contract.contract_name,
        "project_id": contract.project_id,
        "amount": contract.amount,
        "signed_date": contract.signed_date,
        "expiry_date": contract.expiry_date,
        "ownership": contract.ownership,
        "counterparty": contract.counterparty,
        "owner": contract.owner,
        "status": ExistingContractStatus(contract.status),
        "notes": contract.notes,
        "remaining_days": (contract.expiry_date - today).days,
    }


def _norm_ownership_from_import(raw: object) -> str | None:
    """CSV 归属列 → 枚举值；**未填写返回 None（不覆盖）**，空≠我方。

    与建表默认不同：更新场景里「缺列」意味着"这份导出没有归属信息"，
    静默把竞对行改回我方会把进攻视角的台账行洗掉。

    非空的**未知值不再静默降级为「我方」**：写错一个词（如「我司」）会把
    竞对行洗成我方，且在更新时覆盖库内既有值 —— 数据损坏型默认。未知值
    抛 `ValueError`，由 import_contracts 计入该行 failed 并给出可读原因。
    """
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if text not in OWNERSHIP_HEADER_MAP:
        raise ValueError(f"归属只能填「我方」或「竞对」，收到「{text}」")
    return OWNERSHIP_HEADER_MAP[text]


#: 归一匹配的机构地域前缀（长前缀优先迭代剥离）。
#: 源数据里同一个局存在「星海市示范新区政务…」「示范新区政务…」「南岭…」等多种写法，
#: 剥掉地域前缀后只剩机构主体名，才能跨写法对齐。
_ORG_PREFIXES: tuple[str, ...] = tuple(
    sorted({"星海市示范新区", "星海市", "示范新区", "南岭省", "南岭"}, key=len, reverse=True)
)

#: 归一匹配忽略的分隔/修饰字符（NFKC 已把全角括号/逗号等折成半角，这里保留全角变体兜底）。
_NAME_NOISE_CHARS: frozenset[str] = frozenset(
    "·・-—_（）()【】[]{}〔〕《》<>「」『』，,。.、/\\|｜:：;；!！?？\"'“”‘’"
)

#: 归一 key 撞车（多个客户同一 key）的哨兵值。
_AMBIGUOUS: object = object()


def normalize_customer_name(name: str) -> str:
    """客户/机构名 → 归一 key（只用于匹配，不改写落库的原始名）。

    规则逐条（顺序有意义）：

    1. `unicodedata.normalize("NFKC", …)`：全角→半角、兼容字符统一
       （`ＡＢ（）` → `AB()`，全角空格 U+3000 → 普通空格）；
    2. 去掉**所有**空白（`\\s+`，含 NFKC 折出的普通空格）；
    3. 去掉常见分隔/修饰字符（括号、顿号、破折号、中点等）—— 这些只影响书写，
       不影响机构身份；
    4. 迭代剥离机构地域前缀（**长前缀优先**，剥到剥不动为止）；**若会剥空则保留剥前结果**
       （否则「示范新区」这种名字本身就是前缀的对象会被归一成空串，反而全撞一起）。

    刻意**不做别名词典**（如「政务服务数据管理局」↔「政务服务管理局」不互相等）：
    过度归一导致的错配无法靠歧义保护挽回 —— 它会把本不相同的机构并成一个 key。
    """
    text = unicodedata.normalize("NFKC", name or "")
    text = re.sub(r"\s+", "", text)
    text = "".join(ch for ch in text if ch not in _NAME_NOISE_CHARS)
    changed = True
    while changed:
        changed = False
        for prefix in _ORG_PREFIXES:
            if text.startswith(prefix) and len(text) > len(prefix):
                text = text[len(prefix) :]
                changed = True
                break
    return text


class _CustomerNameIndex:
    """预加载的客户名匹配索引（每批导入构建**一次**，循环内 O(1) 查表）。

    两张表：

    - `_exact`：客户名 → id 的精确快路径（与旧行为一致，确定性与性能最好）；
    - `_norm`：归一 key → id；同一 key 命中多个客户时置 `_AMBIGUOUS`。

    **歧义保护的理由**：源数据写法不统一（「星海市生态环境局」vs「示范新区生态环境局」
    归一后同为「生态环境局」），此时无法判断该行到底属于哪个客户。把合同挂到另一个
    客户名下会污染客户视图与走访/商机归集，且很难被发现；返回「未关联」只是提示补录，
    代价小得多 —— 宁可未关联，也不错关联。
    """

    __slots__ = ("_exact", "_norm")

    def __init__(self, db: Session) -> None:
        self._exact: dict[str, int] = {}
        self._norm: dict[str, int | object] = {}
        # 一次性把 id 与 name 取回内存，避免循环内逐行查库/逐行扫全表归一。
        for customer_id, customer_name in db.execute(select(Customer.id, Customer.name)).all():
            if customer_name is None:
                continue
            # 精确名本身也是一个 key：命中即走快路径。
            if customer_name not in self._exact:
                self._exact[customer_name] = customer_id
            key = normalize_customer_name(customer_name)
            if not key:
                continue
            if key not in self._norm:
                self._norm[key] = customer_id
            elif self._norm[key] is not _AMBIGUOUS and self._norm[key] != customer_id:
                self._norm[key] = _AMBIGUOUS

    def match(self, name: str) -> int | None:
        """精确优先，落空再按归一 key；歧义或未命中返回 None。"""
        exact = self._exact.get(name)
        if exact is not None:
            return exact
        key = normalize_customer_name(name)
        if not key:
            return None
        hit = self._norm.get(key)
        return hit if isinstance(hit, int) else None


def _match_customer(db: Session, name: str) -> int | None:
    """单次匹配（create/update 用）：精确优先 + 归一兜底，歧义/未命中返回 None。"""
    return _CustomerNameIndex(db).match(name)


class _ContractKeyIndex:
    """预加载的合同业务键索引（每批导入构建**一次**，循环内 O(1) 查表）。

    业务键 = `(customer_name, contract_name)`（m6 §2.2，一期一约）。旧实现每行
    都发一条 `SELECT … WHERE customer_name=? AND contract_name=?`，1349 行的
    导出就是 1349 次往返。这里一次性取回全部合同放内存，把 N 次查询压成 1 次。

    **同文件重复键**仍能生效：新建行在保存点成功 flush 后由调用方 `add` 进
    索引，后续同键行即可命中并走更新分支 —— 与旧实现"写后查询看得见本批已落库
    行"的语义一致（旧实现靠逐行查询 + flush，这里靠索引随写随更）。
    """

    __slots__ = ("_by_key",)

    def __init__(self, db: Session) -> None:
        self._by_key: dict[tuple[str, str], ExistingContract] = {}
        for row in db.execute(select(ExistingContract)).scalars():
            self._by_key[(row.customer_name, row.contract_name)] = row

    def get(self, customer_name: str, contract_name: str) -> ExistingContract | None:
        return self._by_key.get((customer_name, contract_name))

    def add(self, contract: ExistingContract) -> None:
        """新建行保存点成功落库后登记，供同文件后续同键行命中。"""
        self._by_key[(contract.customer_name, contract.contract_name)] = contract


def _check_business_key(db: Session, customer_name: str, contract_name: str, *, exclude_id: int | None = None) -> None:
    stmt = select(ExistingContract.id).where(
        ExistingContract.customer_name == customer_name,
        ExistingContract.contract_name == contract_name,
    )
    if exclude_id is not None:
        stmt = stmt.where(ExistingContract.id != exclude_id)
    hit = db.execute(stmt).scalars().first()
    if hit is not None:
        raise ConflictError(
            f"已存在同客户同名合同（id={hit}）：业务键 = 客户名 + 合同名，一期一约。"
            "如需登记新一轮合同，请编辑原行的到期日（续约）",
            field="contract_name",
        )


def _resolve_customer_id(db: Session, payload) -> int | None:
    """显式给 customer_id 时校验其存在；否则按客户名匹配。"""
    if payload.customer_id is not None:
        if db.get(Customer, payload.customer_id) is None:
            raise NotFoundError(f"客户不存在（id={payload.customer_id}）", field="customer_id")
        return payload.customer_id
    return _match_customer(db, payload.customer_name)


def _window_condition(window: str, today: date):
    """到期窗口条件 —— **一个 `and_(...)` 对象**（一个维度 = 一个键），未启用返回 None。

    刻意**不**展开成两条独立 `where()`：将来给合同加 facets 时，`query.pick`
    的 `exclude="window"` 必须能整块剔掉本维度；若拆成两条，`pick` 只能剔掉其中
    一条，剩下的半条会让「窗口」在侧栏统计里阴魂不散。

    窗口筛选是**用户视角的便捷过滤**（「N 天内到期」），刻意**不复用**到期提醒窗口：
    提醒窗口决定扫描器是否生成/归档 renewal 事件，筛选窗口只决定列表看到哪些行。
    两者数值碰巧相同，但分开定义 —— 提醒窗口调参不应悄悄改掉筛选语义
    （见 `app/enums.py` 的 CONTRACT_FILTER_DUE_* 与 RENEWAL_WINDOW_DAYS_* 两处注释）。

    未知值静默返回 None（= 不过滤，等同 all）—— 既有行为，本次迁移**不**加校验。
    """
    if window == "due30":
        return and_(
            ExistingContract.expiry_date >= today,
            ExistingContract.expiry_date
            <= today.fromordinal(today.toordinal() + CONTRACT_FILTER_DUE_SOON_DAYS),
        )
    if window == "due90":
        return and_(
            ExistingContract.expiry_date >= today,
            ExistingContract.expiry_date
            <= today.fromordinal(today.toordinal() + CONTRACT_FILTER_DUE_LATER_DAYS),
        )
    if window == "overdue":
        return ExistingContract.expiry_date < today
    return None


def _contract_conditions(
    *,
    status: str | None = None,
    window: str = "all",
    ownership: str | None = None,
    q: str | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """把台账筛选条件整理成**按名字索引的字典**（供 `query.pick` 消费）。

    字典而不是各写各的 `where()` 链，是为了与商机 / 事件三处**同形**：
    筛选口径只此一处，列表分页查询与「全选筛选结果」的全量 id 查询共用同一份，
    将来加 facets（「去掉本维度自身」）也直接复用 `query.pick`。

    值 `None` = 该维度未启用。`"all"` 是前端「全部」的显式哨兵值（查询串构造器
    不发送空串），不得退化成查 `status == 'all'` 的空集。
    """
    today = today or date.today()
    conditions: dict[str, Any] = {
        "status": (
            ExistingContract.status == status if status and status != "all" else None
        ),
        "ownership": (
            ExistingContract.ownership == ownership
            if ownership and ownership != "all"
            else None
        ),
        "window": _window_condition(window, today),
        "keyword": None,
    }
    if q:
        like = f"%{q}%"
        conditions["keyword"] = or_(
            ExistingContract.customer_name.like(like),
            ExistingContract.contract_name.like(like),
        )
    return conditions


def _build_contract_filter_stmt(
    *,
    status: str | None = None,
    window: str = "all",
    ownership: str | None = None,
    q: str | None = None,
    today: date | None = None,
):
    """构造台账筛选语句（`list_contracts` 与 `list_contract_ids` **共用**）。

    筛选口径只此一处：列表分页查询与「全选筛选结果」的全量 id 查询若各写一套，
    迟早漂移 —— 前端按 A 取 id、按 B 取 total，批量操作就会漏/多。
    """
    conditions = _contract_conditions(
        status=status, window=window, ownership=ownership, q=q, today=today
    )
    return select(ExistingContract).where(*query.pick(conditions))


def list_contracts(
    db: Session,
    *,
    status: str | None = None,
    window: str = "all",
    ownership: str | None = None,
    q: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> tuple[list[dict], int]:
    """台账列表（m6 §3.2）：默认 active + 到期日升序（最紧急在上）。

    window 取值：all / due30（30 天内到期）/ due90（90 天内到期）/ overdue（已过期）。
    ownership 取值：ours / competitor；空与 "all" 不过滤。
    """
    today = date.today()
    stmt = _build_contract_filter_stmt(
        status=status, window=window, ownership=ownership, q=q, today=today
    )

    rows, total = query.paginate(
        db,
        stmt,
        order_by=(ExistingContract.expiry_date.asc(), ExistingContract.id.asc()),
        page=page,
        page_size=page_size,
    )
    return [_to_out(r, today=today) for r in rows], total


def list_contract_ids(
    db: Session,
    *,
    status: str | None = None,
    window: str = "all",
    ownership: str | None = None,
    q: str | None = None,
) -> tuple[list[int], int]:
    """筛选结果的全量 id（**无分页**）：与 `list_contracts` 共用同一筛选语句。

    返回 `(ids, total)`，`total == len(ids)`。按 id 升序，保证结果稳定可复现。
    """
    stmt = _build_contract_filter_stmt(status=status, window=window, ownership=ownership, q=q)
    ids = list(
        db.execute(
            stmt.with_only_columns(ExistingContract.id).order_by(ExistingContract.id.asc())
        )
        .scalars()
        .all()
    )
    return ids, len(ids)


def get_contract(db: Session, contract_id: int) -> ExistingContract:
    row = db.get(ExistingContract, contract_id)
    if row is None:
        raise NotFoundError(f"存量合同不存在（id={contract_id}）")
    return row


def create_contract(db: Session, payload, *, actor: str) -> dict:
    _check_business_key(db, payload.customer_name, payload.contract_name)
    row = ExistingContract(
        customer_id=_resolve_customer_id(db, payload),
        customer_name=payload.customer_name,
        contract_name=payload.contract_name,
        project_id=payload.project_id,
        amount=payload.amount,
        signed_date=payload.signed_date,
        expiry_date=payload.expiry_date,
        ownership=payload.ownership,
        counterparty=payload.counterparty,
        owner=payload.owner,
        notes=payload.notes,
        status=ExistingContractStatus.ACTIVE.value,
    )
    db.add(row)
    db.flush()
    record_audit(
        db=db,
        actor=actor,
        action="existing_contract_create",
        entity_type="existing_contract",
        entity_id=row.id,
        after={"customer_name": row.customer_name, "contract_name": row.contract_name, "expiry_date": row.expiry_date.isoformat(), "ownership": row.ownership},
    )
    return _to_out(row)


def update_contract(db: Session, contract_id: int, payload, *, actor: str) -> dict:
    """编辑（m6 §2.4 联动规则在事务里同步完成）。

    三种变更触发归档活跃 renewal 事件：
    1. expiry_date 变更（我方续约 / 竞对合同进入新周期）—— 旧窗口事件立即归档，新窗口事件由下次扫描生成；
    2. ownership 变更（合同易主，D97：竞对被我方抢回 = 归属翻转+新到期日）—— 措辞/语义变了，旧事件不再代表现状；
    3. status → lost / archived —— 提醒使命结束。
    """
    row = get_contract(db, contract_id)
    _check_business_key(
        db, payload.customer_name, payload.contract_name, exclude_id=contract_id
    )

    before = {
        "customer_name": row.customer_name,
        "contract_name": row.contract_name,
        "expiry_date": row.expiry_date.isoformat(),
        "ownership": row.ownership,
        "status": row.status,
    }

    expiry_changed = payload.expiry_date != row.expiry_date
    ownership_changed = payload.ownership != row.ownership
    status_leaving_active = row.status == ExistingContractStatus.ACTIVE.value and payload.status != ExistingContractStatus.ACTIVE

    row.customer_id = _resolve_customer_id(db, payload)
    row.customer_name = payload.customer_name
    row.contract_name = payload.contract_name
    row.project_id = payload.project_id
    row.amount = payload.amount
    row.signed_date = payload.signed_date
    row.expiry_date = payload.expiry_date
    row.ownership = payload.ownership
    row.counterparty = payload.counterparty
    row.owner = payload.owner
    row.notes = payload.notes
    row.status = payload.status.value if hasattr(payload.status, "value") else str(payload.status)
    db.flush()

    # 变更原因合并后**只归档一次**：`_archive_event` 的幂等检查读 marks 关系，
    # 同会话内首次 add 的标记尚未落库、关系集合看不到 —— 多次调用会撞
    # `event_id+kind` UNIQUE 约束（测试翻转场景揭出）。合并后单次调用天然幂等。
    reasons: list[str] = []
    if expiry_changed:
        reasons.append("到期日已更新（续约/新周期）")
    if ownership_changed:
        reasons.append("归属已变更（易主/翻转）")
    if status_leaving_active:
        reasons.append(f"状态改为 {row.status}")
    if reasons:
        archive_contract_renewal_events(
            db, row, reason="、".join(reasons) + "，旧提醒归档"
        )

    record_audit(
        db=db,
        actor=actor,
        action="existing_contract_update",
        entity_type="existing_contract",
        entity_id=row.id,
        before=before,
        after={
            "customer_name": row.customer_name,
            "contract_name": row.contract_name,
            "expiry_date": row.expiry_date.isoformat(),
            "ownership": row.ownership,
            "status": row.status,
        },
    )
    return _to_out(row)


def import_contracts(
    db: Session,
    rows: list[dict],
    *,
    actor: str,
    unrecognized_columns: list[str] | None = None,
) -> dict:
    """存量合同批量导入（CSV / xlsx，m6 §2.2）。rows 已由 router 解析为字典（含原始行号）。

    返回 created / updated / skipped / failed / errors / unmatched_customers /
    unrecognized_columns。归属列（可选）：「我方/竞对」中英文写法兼容；
    **未填写不覆盖**（旧模板兼容——缺列 ≠ 要改回我方，否则重复导入会把竞对行洗掉），
    非空未知值则整行失败（见 `_norm_ownership_from_import`）。

    到期日/签约日按 `parse_loose_date` 宽松解析（`2024/3/15`、`2024年3月15日`、
    `20240315`、Excel 日期单元格等），解析不出即整行失败并说明收到的是什么。

    **逐行隔离 + 同文件去重**（两条缺一不可）：

    1. 同一文件里同业务键（客户名+合同名）出现多次时，第二行按既有幂等语义
       视作对第一行的更新（内容完全相同则 skipped）。新建行写入后立即 `flush`
       并登记进预加载的 `_ContractKeyIndex`，后续同键行因此能命中并走更新分支
       —— 这正是 `autoflush=False` 下同一文件重复键会撞唯一约束、整批回滚的根因。
    2. 每行的数据库写入包在 `db.begin_nested()` 保存点里：某行违反约束时只回滚
       该行并计入 failed，其余行照常入库。数据库级异常**不得**拖垮整批。
    """
    today = date.today()
    created = updated = skipped = failed = 0
    errors: list[dict] = []
    unmatched: list[str] = []
    imported_ids: list[int] = []

    # 归一索引与业务键索引都在整批开始前构建**一次**：循环内只做 O(1) 查表，
    # 不逐行扫全表归一、也不逐行发业务键查询（N+1 → 2 次查询）。
    # 本流程不创建客户，故客户索引在整个批次内保持有效；业务键索引在新建行
    # 保存点成功落库后由下方 `add` 随写随更，保证同文件重复键仍走更新分支。
    customer_index = _CustomerNameIndex(db)
    contract_index = _ContractKeyIndex(db)
    # 活跃 renewal 事件索引同样整批构建**一次**：循环内归档某合同事件时传给
    # `archive_contract_renewal_events`，避免"每行更新都全表加载一次事件"（N+1）。
    own_events_index = _load_own_events_index(db)

    for entry in rows:
        line_no = entry["line_no"]
        # ---- ① 行内校验（纯 Python，失败不触碰数据库） ----
        try:
            customer_name = (entry.get("customer_name") or "").strip()
            contract_name = (entry.get("contract_name") or "").strip()
            expiry_raw = (entry.get("expiry_date") or "").strip()
            if not customer_name or not contract_name:
                raise ValueError("客户名与合同名必填")
            if not expiry_raw:
                raise ValueError("到期日必填")
            try:
                expiry_date = parse_loose_date(expiry_raw)
            except ValueError as exc:
                raise ValueError(f"到期日{exc}") from exc

            signed_raw = (entry.get("signed_date") or "").strip()
            try:
                signed_date = parse_loose_date(signed_raw) if signed_raw else None
            except ValueError as exc:
                raise ValueError(f"签约日{exc}") from exc
            amount = (entry.get("amount") or "").strip() or None
            ownership = _norm_ownership_from_import(entry.get("ownership"))
            counterparty = (entry.get("counterparty") or "").strip() or None
            owner = (entry.get("owner") or "").strip() or None
            notes = (entry.get("notes") or "").strip() or None
        except ValueError as exc:
            failed += 1
            errors.append(
                {
                    "line": line_no,
                    "customer_name": entry.get("customer_name", ""),
                    "contract_name": entry.get("contract_name", ""),
                    "reason": str(exc),
                }
            )
            continue

        # ---- ② 数据库写入：逐行保存点隔离 ----
        # 保存点内 flush 让本行真正落到本事务，后续行的查询即可看见它
        # （同文件重复键 → 走更新分支，不再撞唯一约束）。
        try:
            with db.begin_nested():
                customer_id = customer_index.match(customer_name)
                existing = contract_index.get(customer_name, contract_name)

                if existing is None:
                    row_obj = ExistingContract(
                        customer_id=customer_id,
                        customer_name=customer_name,
                        contract_name=contract_name,
                        amount=amount,
                        signed_date=signed_date,
                        expiry_date=expiry_date,
                        ownership=ownership or ExistingContractOwnership.OURS.value,
                        counterparty=counterparty,
                        owner=owner,
                        notes=notes,
                        status=ExistingContractStatus.ACTIVE.value,
                    )
                    db.add(row_obj)
                    outcome = "created"
                else:
                    row_obj = existing
                    changed = False
                    import_reasons: list[str] = []
                    # 非空字段覆盖（承载续约与易主：新到期日/新归属必然覆盖）
                    if amount and amount != existing.amount:
                        existing.amount = amount
                        changed = True
                    if signed_date and signed_date != existing.signed_date:
                        existing.signed_date = signed_date
                        changed = True
                    if owner and owner != existing.owner:
                        existing.owner = owner
                        changed = True
                    if notes and notes != existing.notes:
                        existing.notes = notes
                        changed = True
                    if ownership is not None and ownership != existing.ownership:
                        existing.ownership = ownership
                        changed = True
                        import_reasons.append("归属")
                    if counterparty and counterparty != existing.counterparty:
                        existing.counterparty = counterparty
                        changed = True
                    if customer_id is not None and customer_id != existing.customer_id:
                        existing.customer_id = customer_id
                        changed = True
                    if expiry_date != existing.expiry_date:
                        existing.expiry_date = expiry_date
                        changed = True
                        import_reasons.append("到期日")
                    if import_reasons:
                        # 变更原因合并后单次归档（同 update_contract，避免重复 add 撞 UNIQUE）
                        archive_contract_renewal_events(
                            db,
                            existing,
                            reason=f"导入更新了{'与'.join(import_reasons)}，旧提醒归档",
                            own_events_index=own_events_index,
                        )
                    outcome = "updated" if changed else "skipped"
                db.flush()
        except SQLAlchemyError as exc:
            # 保存点已随上下文回滚该行；会话其余部分不受影响，continue 处理下一行。
            failed += 1
            detail = getattr(exc, "orig", None) or exc
            errors.append(
                {
                    "line": line_no,
                    "customer_name": entry.get("customer_name", ""),
                    "contract_name": entry.get("contract_name", ""),
                    "reason": f"数据库写入失败，该行已回滚：{detail}",
                }
            )
            continue

        # ---- ③ 计数与辅助信息只在保存点成功后登记（失败行不污染计数） ----
        if outcome == "created":
            created += 1
            imported_ids.append(row_obj.id)
            # 新建行登记进索引，供同文件后续同键行命中（走更新分支，不撞唯一约束）。
            contract_index.add(row_obj)
        elif outcome == "updated":
            updated += 1
            imported_ids.append(row_obj.id)
        else:
            skipped += 1
        if customer_id is None and customer_name not in unmatched:
            unmatched.append(customer_name)

    db.flush()
    record_audit(
        db=db,
        actor=actor,
        action="existing_contract_import",
        entity_type="existing_contract",
        after={
            "created": created,
            "updated": updated,
            "skipped": skipped,
            "failed": failed,
        },
    )
    return {
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "failed": failed,
        "errors": errors,
        "unmatched_customers": unmatched,
        "unrecognized_columns": unrecognized_columns or [],
        "today": today.isoformat(),
    }


def batch_archive_contracts(db: Session, ids: list[int], *, actor: str) -> dict:
    """批量归档存量合同（幂等，一次操作一条审计）。

    只归档、不删除：`status → archived` 即软停用（m6 §2.1），历史数据保留。

    - 去重保序（`dict.fromkeys`），一条 `WHERE id IN (…)` 查出全部；
    - 库内不存在的 id 记入 `missing`（**不报 500，也不中断其余 id**）—— 批量操作
      天然会碰到「页面上的 id 已被别处清掉」，让整批失败代价太大；
    - 已是 `archived` 的记入 `skipped`；
    - 其余置 `archived`，并同步归档该合同的活跃 renewal 事件，条数累加进
      `reminders_archived`（复用 PUT 的联动语义，不等次日扫描）。

    审计**一次操作记一条**（同 `batch_set_project_active`）：批量归档几十份合同
    写几十条审计会把审计表淹没。无任何改动时不写审计（审计是「发生过的写操作」证据）。

    骨架（去重保序 / 单条 IN 查询 / missing 容错 / skipped / 一条审计）走
    `batch.batch_apply`；差异（目标状态、归档副作用、审计 `after`）做成参数。
    """
    def _prepare():
        # 活跃 renewal 事件索引在循环**外**构建一次：旧实现每归档一份合同都调
        # `archive_contract_renewal_events` → `_find_own_events` 全表加载一次，
        # 归档 50 份 = 50 次全表扫描。索引传下去后循环内 O(1) 取用。
        return {"index": _load_own_events_index(db), "reminders": 0}

    def _change(row, ctx) -> None:
        row.status = ExistingContractStatus.ARCHIVED.value
        ctx["reminders"] += archive_contract_renewal_events(
            db, row, reason="批量归档，旧提醒归档", own_events_index=ctx["index"]
        )

    outcome = batch_apply(
        db,
        ids,
        model=ExistingContract,
        is_target=lambda row: row.status == ExistingContractStatus.ARCHIVED.value,
        change=_change,
        prepare=_prepare,
        audit_action="contracts_batch_archive",
        entity_type="existing_contract",
        actor=actor,
        audit_after=lambda changed_ids, skipped, missing, ctx: {
            "ids": changed_ids,
            "archived": len(changed_ids),
            "skipped": skipped,
            "missing": missing,
            "reminders_archived": ctx["reminders"],
        },
    )
    return {
        "archived": outcome.changed,
        "skipped": outcome.skipped,
        "missing": outcome.missing,
        "reminders_archived": outcome.ctx["reminders"],
    }


def batch_restore_contracts(db: Session, ids: list[int], *, actor: str) -> dict:
    """批量恢复存量合同（`batch_archive_contracts` 的镜像，幂等，一次操作一条审计）。

    **恢复一律置为「在履约」（`active`）—— 这是必须让用户知道的语义**：批量归档
    只记「已归档」，**不记录「归档前的状态」**；因此原本是「已丢单」（`lost`）的
    合同经此恢复后一律变成「在履约」。批量恢复**刻意不猜测**原状态（猜测等于把
    未经确认的经营结论写回台账），需要的话由用户恢复后自行重新标注。

    - 去重保序（`dict.fromkeys`），一条 `WHERE id IN (…)` 查出全部；
    - 库内不存在的 id 记入 `missing`（**不报 500，也不中断其余 id**）—— 同 archive；
    - 已是 `active` 的记入 `skipped`，幂等：重复调用同一批 → `restored=0 / skipped=N`；
    - 其余：`status → active`。

    审计**一次操作记一条**（`action="contracts_batch_restore"`，同 batch-archive）；
    无任何改动时不写审计（审计是「发生过的写操作」的证据）。

    **恢复不直接动 renewal 到期提醒**：归档时的提醒归档标记在恢复这一刻**原样保留**；
    但下次 `run_renewal_scan` 会**受控重新激活**那些「仅被系统归档、且合同已回到
    active 且在提醒窗口内」的提醒（见 `renewal_scan._reactivate_event`）—— 提醒因此
    自动回来。**人工归档的提醒不在此列**（人的显式决定粘性，不被撤销）。

    骨架走 `batch.batch_apply`（同 archive），差异只有目标状态与响应/审计字段。
    """
    outcome = batch_apply(
        db,
        ids,
        model=ExistingContract,
        is_target=lambda row: row.status == ExistingContractStatus.ACTIVE.value,
        change=lambda row, ctx: setattr(row, "status", ExistingContractStatus.ACTIVE.value),
        audit_action="contracts_batch_restore",
        entity_type="existing_contract",
        actor=actor,
        audit_after=lambda changed_ids, skipped, missing, ctx: {
            "ids": changed_ids,
            "restored": len(changed_ids),
            "skipped": skipped,
            "missing": missing,
        },
    )
    return {
        "restored": outcome.changed,
        "skipped": outcome.skipped,
        "missing": outcome.missing,
    }
