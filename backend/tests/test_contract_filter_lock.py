"""合同台账筛选的**行为锁定**测试（P2 相位护栏）。

目的：把 `_build_contract_filter_stmt` 现有的筛选语义逐条钉死，使得把它迁到
`services/query.pick + _contract_conditions` 的机械重构**不敢**顺手改行为。

刻意覆盖这些「看起来没差、改了就坏」的点：

- 窗口边界：`due30` / `due90` 是**闭区间**（含今天与第 N 天）；`overdue` 严格 `< today`。
- `window` 未知值 → **静默当全部**（既有行为，本次锁定，不"顺手"加校验）。
- `status="all"` 是「全部」的哨兵（不得退化成查 `status == 'all'` 的空集）；`status=None` 不过滤。
- `ownership="all"` / `None` 不过滤。
- 排序 `(expiry_date asc, id asc)`，且数据里**有到期日相同的并列行**。
- `list_contracts` 与 `list_contract_ids` **共用同一筛选语句**：id 集合必须一致。
- `total` 与分页无关。

全部直调 service 层，不经过 HTTP。

## 时间固定与跨午夜抖动（S3）

被测的 `list_contracts` / `list_contract_ids` 在**调用时**各自重取 `date.today()`
（`existing_contracts.py`），**无法注入 `today`**；而本文件的 `TODAY = date.today()`
是**导入时**取值。若"导入"与"调用"之间恰好跨过午夜（概率极低但真实），窗口边界会
差一天 —— 这是最难排查的一类 flaky。影响面：所有走 `list_contracts` / `_ids` 的
**行为断言**（数据按导入时的 `TODAY` 造、边界按调用时的 `today` 判）。

因此：**能固定的地方一律固定** —— 直接调纯函数（`_contract_conditions` /
`_window_condition`）的断言显式传 `today=TODAY`，把时间钉死；走
`list_contracts` / `list_contract_ids` 的断言无法注入 `today`，只能保持现状并接受
这一残余风险（不改业务代码、不扩大范围）。
"""

from __future__ import annotations

from datetime import date, timedelta

from app.models import ExistingContract
from app.services import query
from app.services.existing_contracts import (
    _contract_conditions,
    list_contract_ids,
    list_contracts,
)

TODAY = date.today()

#: 到期日相对今天的偏移：覆盖 due30 / due90 两个窗口边界的两侧。
OFFSETS = (-1, 0, 1, 30, 31, 90, 91)
STATUSES = ("active", "lost", "archived")
OWNERSHIPS = ("ours", "competitor")


def _seed_matrix(db) -> dict[tuple[int, str, str], int]:
    """造全量交叉：7 个到期日 × 3 状态 × 2 归属 = 42 行（每个到期日 6 行 → 必有并列）。"""
    rows: dict[tuple[int, str, str], ExistingContract] = {}
    for offset in OFFSETS:
        for status in STATUSES:
            for ownership in OWNERSHIPS:
                row = ExistingContract(
                    customer_name=f"客户-{offset}-{status}-{ownership}",
                    contract_name=f"合同-{offset}-{status}-{ownership}",
                    expiry_date=TODAY + timedelta(days=offset),
                    status=status,
                    ownership=ownership,
                )
                db.add(row)
                rows[(offset, status, ownership)] = row
    db.flush()
    return {key: row.id for key, row in rows.items()}


def _ids(db, **kwargs) -> list[int]:
    return list_contract_ids(db, **kwargs)[0]


def _subset(mapping, predicate) -> set[int]:
    return {rid for key, rid in mapping.items() if predicate(*key)}


# ============================================================
# window：边界闭区间 + 未知值静默当全部
# ============================================================


def test_window_due30_includes_both_boundaries(db):
    ids = _seed_matrix(db)
    assert set(_ids(db, window="due30")) == _subset(ids, lambda o, s, w: 0 <= o <= 30)


def test_window_due90_includes_both_boundaries(db):
    ids = _seed_matrix(db)
    assert set(_ids(db, window="due90")) == _subset(ids, lambda o, s, w: 0 <= o <= 90)


def test_window_overdue_is_strictly_before_today(db):
    ids = _seed_matrix(db)
    assert set(_ids(db, window="overdue")) == _subset(ids, lambda o, s, w: o < 0)


def test_window_all_returns_everything(db):
    ids = _seed_matrix(db)
    assert set(_ids(db, window="all")) == set(ids.values())


def test_window_unknown_value_is_silently_all(db):
    """锁定既有行为：未知 window 不报错、等同 all（本次**不**加校验）。"""
    ids = _seed_matrix(db)
    assert set(_ids(db, window="definitely-not-a-window")) == set(ids.values())


# ============================================================
# status：哨兵 all / None 都不过滤
# ============================================================


def test_status_sentinel_all_is_not_an_empty_set(db):
    ids = _seed_matrix(db)
    got = set(_ids(db, status="all"))
    assert got == set(ids.values())
    assert got  # 明确不是空集


def test_status_none_does_not_filter(db):
    ids = _seed_matrix(db)
    assert set(_ids(db, status=None)) == set(ids.values())


def test_status_value_filters(db):
    ids = _seed_matrix(db)
    assert set(_ids(db, status="active")) == _subset(ids, lambda o, s, w: s == "active")
    assert set(_ids(db, status="lost")) == _subset(ids, lambda o, s, w: s == "lost")
    assert set(_ids(db, status="archived")) == _subset(ids, lambda o, s, w: s == "archived")


# ============================================================
# ownership：哨兵 all / None 都不过滤
# ============================================================


def test_ownership_sentinel_all_does_not_filter(db):
    ids = _seed_matrix(db)
    assert set(_ids(db, ownership="all")) == set(ids.values())


def test_ownership_none_does_not_filter(db):
    ids = _seed_matrix(db)
    assert set(_ids(db, ownership=None)) == set(ids.values())


def test_ownership_value_filters(db):
    ids = _seed_matrix(db)
    assert set(_ids(db, ownership="ours")) == _subset(ids, lambda o, s, w: w == "ours")
    assert set(_ids(db, ownership="competitor")) == _subset(
        ids, lambda o, s, w: w == "competitor"
    )


# ============================================================
# q：命中客户名-only / 合同名-only / both / neither
# ============================================================


def _seed_q(db) -> dict[str, int]:
    specs = {
        "customer_only": ("KWXYZ客户", "普通合同"),
        "contract_only": ("普通客户", "KWXYZ合同"),
        "both": ("KWXYZ客户", "KWXYZ合同"),
        "neither": ("普通客户", "普通合同"),
    }
    rows: dict[str, ExistingContract] = {}
    for key, (customer_name, contract_name) in specs.items():
        row = ExistingContract(
            customer_name=customer_name,
            contract_name=contract_name,
            expiry_date=TODAY,
            status="active",
            ownership="ours",
        )
        db.add(row)
        rows[key] = row
    db.flush()
    return {key: row.id for key, row in rows.items()}


def test_q_matches_customer_only_contract_only_and_both(db):
    ids = _seed_q(db)
    assert set(_ids(db, q="KWXYZ")) == {ids["customer_only"], ids["contract_only"], ids["both"]}


def test_q_neither_matches_empty(db):
    _seed_q(db)
    assert _ids(db, q="不存在的关键词") == []


def test_q_none_does_not_filter(db):
    ids = _seed_q(db)
    assert set(_ids(db, q=None)) == set(ids.values())


# ============================================================
# 排序、list_contracts / list_contract_ids 同源、total
# ============================================================


def test_sort_is_expiry_then_id(db):
    """含到期日相同的并列行，`(expiry_date, id)` 必须严格等于该排序结果。"""
    _seed_matrix(db)
    rows, _ = list_contracts(db, page_size=999)
    pairs = [(row["expiry_date"], row["id"]) for row in rows]
    assert pairs == sorted(pairs)
    # 并列确实存在：同一到期日不止一行
    assert len({d for d, _ in pairs}) < len(pairs)


def test_list_contracts_and_list_contract_ids_share_filter(db):
    _seed_matrix(db)
    rows, _ = list_contracts(db, window="due90", status="active", page_size=999)
    contracts_ids = {row["id"] for row in rows}
    assert contracts_ids == set(_ids(db, window="due90", status="active"))


def test_cross_dimension_and_matches_exact_set(db):
    """跨维度 **AND** 的精确结果集（S5）。

    `status="active"` ∧ `window="due30"` ∧ `ownership="ours"` 必须**恰好**命中
    到期偏移 {0, 1, 30} 的 active/ours 三行。

    为何单列这一条：上面那条"两函数同源"只验集合**相等**，不验集合**正确** ——
    把 `window` 与 `status` 之间的 AND 改成 OR 时，两函数仍同源、集合仍相等，
    但集合**是错的**，那条测试照样绿。这里用**手工算好的精确 id 集合**堵住这个洞。

    矩阵造数天然具备区分力：存在「满足 A 不满足 B」的行（如 offset=0/lost/ours
    只在窗口内、不在 active 内；offset=31/active/ours 只在 active 内、不在窗口内），
    OR 会把它们并进来，使集合不再相等。
    """
    ids = _seed_matrix(db)
    expected = {
        ids[(0, "active", "ours")],
        ids[(1, "active", "ours")],
        ids[(30, "active", "ours")],
    }
    kwargs = {"status": "active", "window": "due30", "ownership": "ours"}

    # 正向：集合**精确等于**手工集合（不是条数相等）
    rows, total = list_contracts(db, page_size=999, **kwargs)
    assert {row["id"] for row in rows} == expected
    assert set(_ids(db, **kwargs)) == expected
    assert total == len(expected)

    # 负向：每条只满足部分条件的行都必须被 AND 排除
    outside = {
        ids[(0, "lost", "ours")],  # 在窗口内、ours，但 status != active
        ids[(0, "active", "competitor")],  # active、在窗口内，但 ownership != ours
        ids[(31, "active", "ours")],  # active、ours，但 offset=31 在 due30 之外
        ids[(-1, "active", "ours")],  # active、ours，但已过期（不在 due30）
    }
    assert {row["id"] for row in rows}.isdisjoint(outside)
    assert set(_ids(db, **kwargs)).isdisjoint(outside)


def test_total_is_len_of_full_id_list_and_page_independent(db):
    ids = _seed_matrix(db)
    full_ids = _ids(db)
    _, total = list_contracts(db, page_size=999)
    assert total == len(full_ids) == len(ids)

    _, total_page2 = list_contracts(db, page=2, page_size=10)
    assert total_page2 == total


# ============================================================
# 结构断言：一个维度 = 一个键（M3 —— 行为测试抓不到的约定）
# ============================================================


def test_conditions_have_exactly_the_four_expected_keys():
    """键集合精确 —— 把 `window` 拆成 `window` + `window_end` 即失败。

    拆维度在**行为上暂时等价**（两条条件都还在、结果集不变），任何行为测试都抓不到；
    它只在将来给合同加 facets（`query.pick(..., exclude="window")`）时才暴露为
    「侧栏数字与列表对不上」。故只能用结构断言锁。
    """
    conds = _contract_conditions(
        status="active", window="due30", ownership="ours", q="x", today=TODAY
    )
    assert set(conds.keys()) == {"status", "ownership", "window", "keyword"}


def test_window_is_a_single_condition_object_not_a_sequence():
    """`window` 的值必须是**单个**条件对象，不是 list / tuple。

    若把它装成 `[cond1, cond2]`，行为仍等价，但 `query.pick` 会把整个列表当成
    一个元素、`exclude="window"` 整块剔掉——正是要防的「一个维度拆成多条」。
    """
    conds = _contract_conditions(window="due30", today=TODAY)
    assert conds["window"] is not None
    assert not isinstance(conds["window"], (list, tuple))


def test_exclude_removes_window_dimension_as_a_whole():
    """`exclude="window"` 必须**整块**剔掉本维度。"""
    conds = _contract_conditions(
        status="active", window="due30", ownership="ours", q="x", today=TODAY
    )
    # 简报给定等式
    assert len(query.pick(conds, exclude="window")) == len(query.pick(conds)) - 1
    # 更强的等式：剔掉 window 后剩下的恰是其余三个维度（若 window 被拆成两个键，
    # 会多出 `window_end`，此断言失败）
    assert query.pick(conds, exclude="window") == [
        conds["status"],
        conds["ownership"],
        conds["keyword"],
    ]
