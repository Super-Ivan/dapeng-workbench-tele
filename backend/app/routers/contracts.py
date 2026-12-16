"""合同台账接口（M6，m6-existing-renewal.md V1.1 §6）。

八个端点，全部会话认证：
- GET    /api/contracts                列表 + 筛选（归属/状态/窗口/客户搜索）+ 分页
- GET    /api/contracts/ids            筛选结果的全量 id（无分页，供跨页全选）
- POST   /api/contracts                手工新建
- POST   /api/contracts/batch-archive  批量归档（软停用，幂等，一次操作一条审计）
- POST   /api/contracts/batch-restore  批量恢复（batch-archive 的镜像，一律置 active）
- PUT    /api/contracts/{id}           编辑（到期日/归属/状态变更联动归档旧提醒）
- POST   /api/contracts/import         CSV 批量导入（multipart）
- GET    /api/contracts/import-template 模板下载
- POST   /api/contracts/scan           手动触发到期扫描（开发/演示/补跑）

无物理删除接口 —— 软停用（status=archived）承担（m6 §2.1）。
"""

from __future__ import annotations

import csv
import io
from collections.abc import Sequence

from fastapi import APIRouter, Depends, File, Query, UploadFile
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.enums import PAGE_SIZE_DEFAULT_CONTRACTS, PAGE_SIZE_MAX_STANDARD
from app.errors import BusinessError
from app.schemas.existing_contract import (
    ExistingContractBatchArchiveIn,
    ExistingContractBatchArchiveOut,
    ExistingContractBatchRestoreIn,
    ExistingContractBatchRestoreOut,
    ExistingContractCreate,
    ExistingContractIdsOut,
    ExistingContractImportResult,
    ExistingContractListOut,
    ExistingContractOut,
    ExistingContractUpdate,
    RenewalScanResult,
)
from app.security import Principal, require_user
from app.services import existing_contracts as contract_service
from app.services import tabular_import as tabular
from app.services.renewal_scan import run_renewal_scan

router = APIRouter(prefix="/api/contracts", tags=["contracts"])

#: CSV 模板表头（m6 V1.1 §3.3）。到期日必填，YYYY-MM-DD；归属可填 我方/竞对，缺省我方。
_IMPORT_COLUMNS = ["customer_name", "contract_name", "ownership", "counterparty", "amount", "signed_date", "expiry_date", "owner", "notes"]

#: 表头中文名 → 字段名映射（模板用中文表头，对维护者更友好）。
_IMPORT_HEADER_MAP = {
    "客户名": "customer_name",
    "合同名": "contract_name",
    "归属": "ownership",
    "竞对方": "counterparty",
    "金额": "amount",
    "签约日": "signed_date",
    "到期日": "expiry_date",
    "负责人": "owner",
    "备注": "notes",
}

#: Excel 工作簿后缀（.xlsm 与 .xlsx 同为 OOXML 容器，openpyxl 直接可读）。
_XLSX_SUFFIXES = (".xlsx", ".xlsm")


def _unrecognized_columns(fieldnames: Sequence[str]) -> list[str]:
    """表头里模板没有的列：不中止导入，但如实返回（供界面提示，见模板约定）。"""
    return [
        (name or "").strip()
        for name in fieldnames
        if (name or "").strip() and (name or "").strip() not in _IMPORT_HEADER_MAP
    ]


def _rows_from_cells(fieldnames: list[str], data_rows: list[tuple[int, list[str]]]) -> list[dict]:
    """xlsx 的 `(行号, 单元格列表)` → 与 CSV 路径同形的 `{字段: 值}` 行字典。

    `line_no` 用 Excel 行号（表头第 1 行，数据从第 2 行起），与 CSV 路径一致；
    单元格已由 `read_xlsx_bytes` 归一为字符串（空 → `""`）。
    """
    rows: list[dict] = []
    for line_no, cells in data_rows:
        row: dict = {"line_no": line_no}
        for index, name in enumerate(fieldnames):
            key_clean = (name or "").strip()
            field = _IMPORT_HEADER_MAP.get(key_clean, key_clean)
            row[field] = cells[index] if index < len(cells) else ""
        rows.append(row)
    return rows


_IMPORT_TEMPLATE = (
    "\uFEFF客户名,合同名,归属,竞对方,金额,签约日,到期日,负责人,备注\n"
    "示例客户,XX视频门禁运维合同,我方,,50万,2025-07-01,2027-06-30,张三,临期提醒\n"
    "示例客户,XX专线服务合同,竞对,某运营商,30万,2025-01-01,2026-10-15,李四,竞对到期提醒抢单\n"
)


@router.get("", response_model=ExistingContractListOut)
def list_contracts(
    status: str | None = Query(default="active", description="active / lost / archived / all（全部）"),
    window: str = Query(default="all", description="all / due30 / due90 / overdue"),
    ownership: str | None = Query(
        default=None, description="ours（我方）/ competitor（竞对）；不传 = 全部归属"
    ),
    q: str | None = Query(default=None, description="客户名/合同名模糊搜索"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=PAGE_SIZE_DEFAULT_CONTRACTS, ge=1, le=PAGE_SIZE_MAX_STANDARD),
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> ExistingContractListOut:
    items, total = contract_service.list_contracts(
        db, status=status, window=window, ownership=ownership, q=q, page=page, page_size=page_size
    )
    return ExistingContractListOut(
        items=[ExistingContractOut.model_validate(i) for i in items],
        total=total,
    )


@router.get("/ids", response_model=ExistingContractIdsOut)
def list_contract_ids(
    status: str | None = Query(default="active", description="active / lost / archived / all（全部）"),
    window: str = Query(default="all", description="all / due30 / due90 / overdue"),
    ownership: str | None = Query(
        default=None, description="ours（我方）/ competitor（竞对）；不传 = 全部归属"
    ),
    q: str | None = Query(default=None, description="客户名/合同名模糊搜索"),
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> ExistingContractIdsOut:
    """筛选结果的全量 id（**无分页**）：供前端「全选当前筛选结果（跨页）」取 id。

    查询参数与 `GET /api/contracts` 完全一致，服务端共用同一筛选语句 —— 两侧口径
    不可能漂移。注：无 `GET /api/contracts/{id}` 路由，`/ids` 与既有路径无歧义。
    """
    ids, total = contract_service.list_contract_ids(
        db, status=status, window=window, ownership=ownership, q=q
    )
    return ExistingContractIdsOut(ids=ids, total=total)


@router.post("", response_model=ExistingContractOut, status_code=201)
def create_contract(
    payload: ExistingContractCreate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> ExistingContractOut:
    contract = contract_service.create_contract(db, payload, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return ExistingContractOut.model_validate(contract)


@router.put("/{contract_id}", response_model=ExistingContractOut)
def update_contract(
    contract_id: int,
    payload: ExistingContractUpdate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> ExistingContractOut:
    contract = contract_service.update_contract(db, contract_id, payload, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return ExistingContractOut.model_validate(contract)


@router.post("/batch-archive", response_model=ExistingContractBatchArchiveOut)
def batch_archive_contracts(
    payload: ExistingContractBatchArchiveIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> ExistingContractBatchArchiveOut:
    """批量归档（软停用，幂等，一次操作一条审计）。

    只归档、不删除；不存在的 id 记入 `missing`，不中断其余 id、也不返回 500。
    同步归档各合同的活跃到期提醒，条数见 `reminders_archived`。
    """
    result = contract_service.batch_archive_contracts(db, payload.ids, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return ExistingContractBatchArchiveOut(**result)


@router.post("/batch-restore", response_model=ExistingContractBatchRestoreOut)
def batch_restore_contracts(
    payload: ExistingContractBatchRestoreIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> ExistingContractBatchRestoreOut:
    """批量恢复（`batch-archive` 的镜像，幂等，一次操作一条审计）。

    **一律恢复为「在履约」（active）** —— 归档不记录原状态，故原本「已丢单」的
    合同恢复后会变成「在履约」；需要的话请恢复后自行重新标注。
    不存在的 id 记入 `missing`，不中断其余 id、也不返回 500。
    """
    result = contract_service.batch_restore_contracts(db, payload.ids, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return ExistingContractBatchRestoreOut(**result)


@router.post("/import", response_model=ExistingContractImportResult)
async def import_contracts(
    file: UploadFile = File(description="CSV 或 xlsx 文件（CSV 支持 UTF-8 / GBK；xlsx 取第一个工作表；表头见模板）"),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> ExistingContractImportResult:
    """合同批量导入（CSV / xlsx，幂等 upsert，错误逐条返回不整批回滚，m6 §2.2/§3.3）。

    `.xlsx`/`.xlsm` 按**第一个工作表**解析（openpyxl）；`.csv` 走 UTF-8/GBK
    解码。两条路径在 router 里统一成同一套 `{字段: 值}` 行结构后交给 service，
    故列映射、必填校验、逐行错误、幂等语义完全一致。识别兼顾扩展名与内容
    （zip 魔数），避免上传时丢了后缀把 Excel 当 CSV 解码。
    """
    raw_bytes = await file.read()
    filename = (file.filename or "").lower()
    is_xlsx = filename.endswith(_XLSX_SUFFIXES) or tabular.looks_like_xlsx(raw_bytes)

    if is_xlsx:
        try:
            fieldnames, data_rows = tabular.read_xlsx_bytes(raw_bytes)
        except RuntimeError as exc:  # 缺 openpyxl：原文已是安装指引
            raise BusinessError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - 损坏工作簿等一律转可读业务错误
            raise BusinessError(f"无法解析 Excel 文件：{exc}") from exc
        if not fieldnames:
            return ExistingContractImportResult(
                created=0, updated=0, skipped=0, failed=1,
                errors=[{"line": 1, "reason": "空文件或缺少表头"}],
            )
        unrecognized_columns = _unrecognized_columns(fieldnames)
        rows = _rows_from_cells(fieldnames, data_rows)
    else:
        # 先试 UTF-8（带 BOM），失败再回落 GBK —— 中文 Windows 版 Excel 的「CSV」
        # 默认就是 GBK。以前用 errors="replace" 会把 GBK 静默解成乱码（客户名全乱、
        # 全部「未匹配」甚至把乱码名入库），这里改为显式回落后失败才报错（同客户导入骨架）。
        try:
            text = tabular.decode_csv_bytes(raw_bytes)
        except ValueError as exc:
            raise BusinessError(
                "无法解码 CSV：已尝试 UTF-8 与 GBK，请另存为 UTF-8 后重试"
            ) from exc

        reader = csv.DictReader(io.StringIO(text))
        if reader.fieldnames is None:
            return ExistingContractImportResult(
                created=0, updated=0, skipped=0, failed=1,
                errors=[{"line": 1, "reason": "空文件或缺少表头"}],
            )
        unrecognized_columns = _unrecognized_columns(reader.fieldnames)
        rows = []
        for index, raw_row in enumerate(reader, start=2):  # 数据从第 2 行起（第 1 行是表头）
            row: dict = {"line_no": index}
            for key, value in raw_row.items():
                key_clean = (key or "").strip()
                field = _IMPORT_HEADER_MAP.get(key_clean, key_clean)
                row[field] = value
            rows.append(row)

    result = contract_service.import_contracts(
        db,
        rows,
        actor=principal.name,
        unrecognized_columns=unrecognized_columns,
    )
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return ExistingContractImportResult(
        created=result["created"],
        updated=result["updated"],
        skipped=result["skipped"],
        failed=result["failed"],
        errors=result["errors"],
        unmatched_customers=result["unmatched_customers"],
        unrecognized_columns=result["unrecognized_columns"],
    )


@router.get("/import-template", response_class=PlainTextResponse)
def download_import_template(
    _: Principal = Depends(require_user),
) -> PlainTextResponse:
    """模板下载（BOM + 中文表头，Excel 另存 CSV 可直接对齐）。"""
    return PlainTextResponse(
        _IMPORT_TEMPLATE,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=contracts-template.csv"},
    )


@router.post("/scan", response_model=RenewalScanResult)
def trigger_scan(
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> RenewalScanResult:
    """手动触发到期扫描（m6 §3.4）：导入后立即看效果 / 演示 / 补跑。

    扫描幂等 —— 重复触发安全。这是工作台自身功能，不受 D82（外部执行器）限制。
    """
    result = run_renewal_scan(db, trigger="manual")
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return RenewalScanResult(
        run_id=result.run_id,
        contracts_scanned=result.contracts_scanned,
        created=result.created,
        updated=result.updated,
        archived=result.archived,
    )
