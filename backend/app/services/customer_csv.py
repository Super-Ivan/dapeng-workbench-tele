"""客户 CSV 导入/模板（HTTP 通道）。

## 为什么单开一个模块而不是改 `customer_import.py`

`customer_import` 是**生产导入通道的 CLI 实现**，它有三条刻意的设计（缺省 dry-run、
报告渲染、`xlsx` 可选依赖），且返回值是给人读的 `ImportReport`。HTTP 通道要的
不是一份报告，而是一个**逐行结果对象**（created/updated/skipped/failed + 错误行），
并且必须能就着请求内存里的字节流解析（CLI 读的是仓库外的文件路径）。

把两者塞进同一个函数会让 CLI 的干跑/报告逻辑与 HTTP 的行级结果互相迁就。
因此这里复用 `customer_import` 的**列别名表、字段权属与真值集合**（那才是真正
共享的知识），另写解析与写库；CLI 一行未动。

## 与 CLI 的三处有意差异（都是"谁在用"决定的）

1. **未匹配的客户经理 = 该行失败**。CLI 是批量灌真实 CRM 清单、新入职经理尚未
   入组织表属正常，所以它置空并警告；而 HTTP 导入由人当场操作、能立刻看到错误行，
   报错比静默置空更可发现。两侧的 `unmatched_managers` 都照实返回。
2. **未匹配的板块 = 该行失败**，并列出未匹配板块名 —— 板块是导入方主动指定的归属，
   写不进去必须让人知道。
3. **`重点客户` 只增不减**（与 CLI 一致）：清单写「否」不会把已有标记或 CRM 标记取消。

## 幂等

业务键 = `direct_sales_code`：存在则更新**非空**字段，不存在则新建；重复导入同一
份文件第二次起 `created=0, updated=0, skipped=N`。板块列同理：空单元格 = 未提供，
不触碰既有归属。
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.customer import Customer, CustomerSector, Sector
from app.models.org import Manager
from app.services import customers as customer_service
from app.services.audit import record_audit
from app.services.customer_import import (
    _DIRECT_FIELDS,
    _FALSY,
    _TRUTHY,
    FIELD_ALIASES,
)
from app.services.tabular_import import (
    cell,
    is_blank_row,
    normalize_cell,
    resolve_mapping,
)

# ============================================================
# 模板与列映射
# ============================================================

#: 模板列顺序 —— 模板 / 导入两处必须一致。
TEMPLATE_COLUMNS: tuple[str, ...] = (
    "直营码",
    "客户名",
    "板块",
    "客户经理",
    "区县",
    "服务中心",
    "重点客户",
    "联系人",
    "电话",
    "地址",
    "备注",
)

#: 目标字段 → 可识别列名。在 CLI 的别名表上补两处：
#: - `直营码`（模板用词，CLI 认的是「直销编码」）；
#: - `sector_names`（本通道独有的多值列，板块按名解析）。
IMPORT_ALIASES: dict[str, tuple[str, ...]] = {
    **FIELD_ALIASES,
    "direct_sales_code": FIELD_ALIASES["direct_sales_code"] + ("直营码", "客户编码"),
    "sector_names": ("sector_names", "板块", "板块名", "所属板块"),
}

#: 多值单元格分隔符（与项目池导入同一宽容口径）：`|` / 顿号 / 半角逗号 / 全角逗号。
_MULTI_SEP_RE = re.compile(r"[|、,，]")

#: Excel 直开 CSV 必须带 BOM，否则中文列名乱码。
_BOM = "\ufeff"

#: 模板正文（表头 + 1 行示例，示例不引用真实地名 / 机构名）。
_TEMPLATE_BODY = (
    ",".join(TEMPLATE_COLUMNS)
    + "\n"
    + "示例编码,示例客户,海洋经济|文旅升级,示例经理,示例新区局,示例服务中心,是,示例联系人,13800000000,示例地址,示例备注\n"
)


def get_import_template() -> str:
    """客户导入模板（UTF-8 with BOM，表头 + 1 行示例）。"""
    return _BOM + _TEMPLATE_BODY


# ============================================================
# 解析
# ============================================================


def _decode(raw: bytes | str) -> str:
    """解码上传内容：UTF-8（含 BOM）优先，失败回落 GBK（Excel 默认另存编码）。"""
    if isinstance(raw, str):
        return raw
    for encoding in ("utf-8-sig", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def split_sector_names(value: str | None) -> list[str]:
    """把板块单元格拆成板块名列表（保序、去空项、不去重）。

    全空返回 `[]`（= 未提供）。调用点另用「单元格是否有内容」判断是否执行同步 ——
    空单元格不能变成"把客户移出所有板块"。
    """
    raw = (value or "").strip()
    if not raw:
        return []
    return [part.strip() for part in _MULTI_SEP_RE.split(raw) if part.strip()]


def _empty_result(*, error: str | None = None) -> dict[str, Any]:
    """表头级失败的空结果（唯一会「整批拒绝」的情况）。"""
    result: dict[str, Any] = {
        "created": 0,
        "updated": 0,
        "skipped": 0,
        "failed": 0,
        "errors": [],
        "unmatched_sectors": [],
        "unmatched_managers": [],
    }
    if error is not None:
        result["failed"] = 1
        result["errors"] = [{"row": 1, "reason": error}]
    return result


# ============================================================
# 写库
# ============================================================


def _sync_customer_sectors(
    db: Session, customer: Customer, target_sector_ids: list[int]
) -> None:
    """把客户的板块归属同步为 `target_sector_ids`，第一个设为主归属。

    ## 为什么是"替换"而不是"合并"

    `板块` 是一列：这一列填了内容，语义就是"这位客户的归属是这些"。若改成只加不删，
    改了归属的客户会越导越多板块，且没有别的入口把它清回来 —— 与"空单元格不动既有值"
    配合后，替换语义才让这一列可预期（空 = 不碰，非空 = 就是这个集合）。

    ## 主归属不变式的写法

    部分唯一索引 `WHERE is_primary=1` 不允许两个 true 同时存在，所以顺序是：
    先全部置 false → flush → 删除多余的 → flush → 补齐缺失的 → flush →
    再把第一个置 true。每一步都让库看到合法状态，而不是靠一个事务里的"瞬间一致"。
    """
    links = {
        link.sector_id: link
        for link in db.execute(
            select(CustomerSector).where(CustomerSector.customer_id == customer.id)
        )
        .scalars()
        .all()
    }

    for link in links.values():
        if link.is_primary:
            link.is_primary = False
    db.flush()

    target = set(target_sector_ids)
    for sector_id, link in list(links.items()):
        if sector_id not in target:
            db.delete(link)
    db.flush()

    for sector_id in target_sector_ids:
        if sector_id not in links:
            db.add(
                CustomerSector(
                    customer_id=customer.id, sector_id=sector_id, is_primary=False
                )
            )
    db.flush()

    if target_sector_ids:
        refreshed = {
            link.sector_id: link
            for link in db.execute(
                select(CustomerSector).where(CustomerSector.customer_id == customer.id)
            )
            .scalars()
            .all()
        }
        primary = refreshed.get(target_sector_ids[0])
        if primary is not None:
            primary.is_primary = True
    db.flush()

    # 防御性修复：把不变式拉回合法状态（正常流程到不了这里）
    customer_service.ensure_primary_invariant(db, customer.id)


def _current_sectors(db: Session, customer_id: int) -> tuple[set[int], int | None]:
    """当前归属的 `(sector_id 集合, 主归属 sector_id)`。"""
    links = (
        db.execute(
            select(CustomerSector).where(CustomerSector.customer_id == customer_id)
        )
        .scalars()
        .all()
    )
    return (
        {link.sector_id for link in links},
        next((link.sector_id for link in links if link.is_primary), None),
    )


def import_customers_csv(
    db: Session, content: bytes | str, *, actor: str = "user"
) -> dict[str, Any]:
    """解析并写库（幂等 upsert by `direct_sales_code`，逐行结果不整批回滚）。

    返回 `{created, updated, skipped, failed, errors[{row, reason}],
    unmatched_sectors[], unmatched_managers[]}`，行号为**物理行号**（表头=1）。
    """
    text = _decode(content)
    if not text.strip():
        return _empty_result(error="空文件或缺少表头")

    parsed = list(csv.reader(io.StringIO(text)))
    if not parsed:
        return _empty_result(error="空文件或缺少表头")

    header = parsed[0]
    mapping, _unrecognized = resolve_mapping(header, IMPORT_ALIASES)
    missing = [
        label
        for target, label in (("direct_sales_code", "直营码"), ("name", "客户名"))
        if target not in mapping
    ]
    if missing:
        return _empty_result(error=f"表头缺少必填列：{'、'.join(missing)}")

    manager_ids = {
        name: manager_id
        for manager_id, name in db.execute(select(Manager.id, Manager.name)).all()
    }
    # 只认**启用**的板块：软删除的板块若还能被导入命中，等于绕过"软删除"的语义
    sector_ids = {
        name: sector_id
        for sector_id, name in db.execute(
            select(Sector.id, Sector.name).where(Sector.is_active.is_(True))
        ).all()
    }
    existing = {
        customer.direct_sales_code: customer
        for customer in db.execute(select(Customer)).scalars().all()
    }

    created = updated = skipped = failed = 0
    errors: list[dict[str, Any]] = []
    unmatched_sectors: set[str] = set()
    unmatched_managers: set[str] = set()
    seen_codes: dict[str, int] = {}

    sector_column_present = "sector_names" in mapping
    manager_column_present = "manager_name" in mapping
    key_column_present = "is_key_customer" in mapping

    for offset, raw_row in enumerate(parsed[1:]):
        row_no = offset + 2  # 表头是第 1 行，数据从第 2 行起

        if is_blank_row(raw_row):
            skipped += 1
            continue

        # 列数多于表头 → 多半是逗号没加引号导致错位，报出来而不是悄悄丢列；
        # 少于表头则宽容（末尾可选列留空是常态），缺的按空值处理。
        if len(raw_row) > len(header):
            failed += 1
            errors.append(
                {
                    "row": row_no,
                    "reason": (
                        f"列数多于表头（表头 {len(header)} 列，本行 {len(raw_row)} 列），"
                        "请检查是否有未加引号的逗号"
                    ),
                }
            )
            continue

        code = cell(raw_row, mapping, "direct_sales_code")
        name = cell(raw_row, mapping, "name")
        if not code:
            failed += 1
            errors.append({"row": row_no, "reason": "缺少直营码，无法作为客户唯一标识"})
            continue
        if not name:
            failed += 1
            errors.append({"row": row_no, "reason": "缺少客户名", "code": code})
            continue
        if code in seen_codes:
            failed += 1
            errors.append(
                {
                    "row": row_no,
                    "reason": f"直营码 {code} 在本文件中重复（已在第 {seen_codes[code]} 行出现）",
                    "code": code,
                }
            )
            continue

        # ---- 客户经理：按姓名解析；未匹配 = 该行失败 ----
        manager_id: int | None = None
        if manager_column_present:
            manager_name = cell(raw_row, mapping, "manager_name")
            if manager_name:
                manager_id = manager_ids.get(manager_name)
                if manager_id is None:
                    unmatched_managers.add(manager_name)
                    failed += 1
                    errors.append(
                        {
                            "row": row_no,
                            "reason": f"客户经理「{manager_name}」不在组织表中",
                            "code": code,
                        }
                    )
                    continue

        # ---- 板块：多值、按板块名解析；任一未匹配 = 该行失败 ----
        target_sector_ids: list[int] = []
        sector_cell = cell(raw_row, mapping, "sector_names") if sector_column_present else ""
        row_unmatched_sectors: list[str] = []
        for sector_name in split_sector_names(sector_cell):
            sector_id = sector_ids.get(sector_name)
            if sector_id is None:
                row_unmatched_sectors.append(sector_name)
            else:
                target_sector_ids.append(sector_id)
        if row_unmatched_sectors:
            unmatched_sectors.update(row_unmatched_sectors)
            failed += 1
            errors.append(
                {
                    "row": row_no,
                    "reason": (
                        f"板块不存在：{'、'.join(row_unmatched_sectors)}"
                        "（请先在板块设置中创建）"
                    ),
                    "code": code,
                }
            )
            continue

        # ---- 重点客户：接受 是/否/true/false/1/0（大小写不敏感） ----
        key_flag: bool | None = None
        if key_column_present:
            raw_key = cell(raw_row, mapping, "is_key_customer").lower()
            if raw_key:
                if raw_key in _TRUTHY:
                    key_flag = True
                elif raw_key in _FALSY:
                    key_flag = False
                else:
                    failed += 1
                    errors.append(
                        {
                            "row": row_no,
                            "reason": (
                                f"「重点客户」取值无法识别：{raw_key!r}（请用 是/否 或 1/0）"
                            ),
                            "code": code,
                        }
                    )
                    continue

        seen_codes[code] = row_no

        values: dict[str, Any] = {
            target: (normalize_cell(cell(raw_row, mapping, target)) or None)
            for target in _DIRECT_FIELDS
            if target in mapping
        }

        current = existing.get(code)
        changed = False
        if current is None:
            current = Customer(
                direct_sales_code=code,
                manager_id=manager_id,
                data_source="crm_import",
                is_key_customer=False,
                **values,
            )
            db.add(current)
            db.flush()
            existing[code] = current
            created += 1
            is_new = True
            before_sector_ids: set[int] = set()
            before_primary: int | None = None
        else:
            is_new = False
            # 空单元格 = 未提供，不把工作台上手工补的字段洗掉
            for key, value in values.items():
                if value is not None and getattr(current, key, None) != value:
                    setattr(current, key, value)
                    changed = True
            if manager_id is not None and current.manager_id != manager_id:
                current.manager_id = manager_id
                changed = True
            before_sector_ids, before_primary = _current_sectors(db, current.id)

        # ---- 重点客户：只增不减（上游标了是就记上；标了否不取消已有标记） ----
        if key_flag and not current.is_key_customer:
            current.is_key_customer = True
            changed = True
        if key_flag:
            source = current.key_customer_source or ""
            if "crm" not in source:
                current.key_customer_source = "both" if "local" in source else "crm"
                changed = True

        # ---- 板块：单元格有内容才同步；空 = 不触碰既有归属 ----
        if sector_column_present and sector_cell:
            after_ids = set(target_sector_ids)
            after_primary = target_sector_ids[0] if target_sector_ids else None
            if (before_sector_ids, before_primary) != (after_ids, after_primary):
                changed = True
            _sync_customer_sectors(db, current, target_sector_ids)

        db.flush()

        if not is_new:
            if changed:
                updated += 1
            else:
                skipped += 1

    digest = hashlib.sha256(
        content if isinstance(content, bytes) else content.encode("utf-8")
    ).hexdigest()
    record_audit(
        db=db,
        actor=actor,
        action="customer_import",
        entity_type="customer_import",
        entity_id=digest[:16],
        after={
            "channel": "http",
            "content_sha256": digest,
            "total_rows": len(parsed) - 1,
            "created": created,
            "updated": updated,
            "skipped": skipped,
            "failed": failed,
            "unmatched_sectors": sorted(unmatched_sectors),
            "unmatched_managers": sorted(unmatched_managers),
        },
    )

    return {
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "failed": failed,
        "errors": errors,
        "unmatched_sectors": sorted(unmatched_sectors),
        "unmatched_managers": sorted(unmatched_managers),
    }
