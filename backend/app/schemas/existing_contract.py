"""存量合同台账（M6）的请求/响应模型。

对应 `docs/PRD/modules/m6-existing-renewal.md` §2.1 / §3 / §6。
"""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.enums import ExistingContractOwnership, ExistingContractStatus


def _norm_ownership(value: str | None) -> str:
    """归属归一化（m6 §3.3）：空/未知 → ours（旧模板兼容）；支持中英文写法。"""
    from app.enums import OWNERSHIP_HEADER_MAP

    if not value:
        return ExistingContractOwnership.OURS.value
    return OWNERSHIP_HEADER_MAP.get(value.strip(), ExistingContractOwnership.OURS.value)


class ExistingContractBase(BaseModel):
    """新建/编辑共用的载荷字段。"""

    customer_id: int | None = Field(
        default=None,
        description="客户主数据 id；未匹配客户时可置空（界面提示补录，不猜测）",
    )
    customer_name: str = Field(min_length=1, max_length=100, description="客户名（导入原始名或界面录入）")
    contract_name: str = Field(min_length=1, max_length=200, description="合同/项目名称")
    project_id: str | None = Field(
        default=None, max_length=50, description="关联项目池项目 id（可选）"
    )
    amount: str | None = Field(default=None, max_length=50, description="合同金额（仅展示）")
    signed_date: date | None = Field(default=None, description="签约日")
    expiry_date: date = Field(description="到期日 —— 提醒的计算基准，必填")
    ownership: str = Field(
        default=ExistingContractOwnership.OURS.value,
        description="归属（D96）：ours=我方（防守·续约）/ competitor=竞对（进攻·抢单）；中英文写法兼容",
    )
    counterparty: str | None = Field(
        default=None, max_length=100, description="竞对方名称（仅 competitor 行有意义）"
    )
    owner: str | None = Field(default=None, max_length=50, description="负责人（客户经理）")
    notes: str | None = Field(default=None, description="备注")

    @field_validator("ownership")
    @classmethod
    def _validate_ownership(cls, value: str) -> str:
        return _norm_ownership(value)


class ExistingContractCreate(ExistingContractBase):
    """手工新建（POST /api/contracts）。"""


class ExistingContractUpdate(ExistingContractBase):
    """编辑（PUT /api/contracts/{id}）。

    `expiry_date` 变更（续约/新周期）、`ownership` 变更（合同易主，D97）
    或 status → lost/archived 时，服务端**同步归档**该合同的全部活跃 renewal
    事件（m6 §2.4）——不等次日扫描，避免新旧窗口事件并存。
    """

    status: ExistingContractStatus = Field(
        default=ExistingContractStatus.ACTIVE,
        description="active / lost / archived；无 renewed —— 续约 = 改 expiry_date",
    )


class ExistingContractOut(ExistingContractBase):
    """台账行（列表/详情共用）。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    status: ExistingContractStatus
    remaining_days: int = Field(
        description="到期日 - 今天（正=未到期，负=已过期 N 天）；派生值，非存储字段"
    )


class ExistingContractListOut(BaseModel):
    """列表 + 分页。"""

    items: list[ExistingContractOut]
    total: int


class ExistingContractIdsOut(BaseModel):
    """筛选结果的全量 id（**无分页**）。

    供前端「全选当前筛选结果（跨页）」先在服务端取全量 id，再发起批量操作；
    查询参数与 `GET /api/contracts` 完全一致，保证两侧口径不漂移。
    """

    ids: list[int] = Field(description="符合筛选条件的全部合同 id")
    total: int = Field(description="id 总数（= len(ids)）")


class ExistingContractBatchArchiveIn(BaseModel):
    """批量归档存量合同（POST /api/contracts/batch-archive）。

    只归档、不删除：软停用（status=archived）承担停用语义（m6 §2.1）。
    """

    ids: list[int] = Field(min_length=1, description="合同 id 列表（服务端去重处理）")


class ExistingContractBatchArchiveOut(BaseModel):
    """批量归档结果。以 `id` 为单位计数，**不存在的 id 记入 `missing` 而非报错**。"""

    archived: int = Field(description="本次实际归档的条数")
    skipped: int = Field(description="已是 archived、无需变更的条数")
    missing: list[int] = Field(
        default_factory=list, description="库内不存在的合同 id（去重保序）"
    )
    reminders_archived: int = Field(
        description="随归档一并归档的到期提醒（renewal 事件）条数"
    )


class ExistingContractBatchRestoreIn(BaseModel):
    """批量恢复存量合同（POST /api/contracts/batch-restore）。

    `batch-archive` 的镜像：把 `status` 置回 `active`（在履约）。
    """

    ids: list[int] = Field(min_length=1, description="合同 id 列表（服务端去重处理）")


class ExistingContractBatchRestoreOut(BaseModel):
    """批量恢复结果。以 `id` 为单位计数，**不存在的 id 记入 `missing` 而非报错**。

    **恢复一律置为「在履约」（active）**：归档不记录原始状态，故原本「已丢单」
    （lost）的合同恢复后会变成「在履约」——需要的话由用户恢复后自行重新标注。
    """

    restored: int = Field(description="本次实际恢复的条数")
    skipped: int = Field(description="已是 active、无需变更的条数")
    missing: list[int] = Field(
        default_factory=list, description="库内不存在的合同 id（去重保序）"
    )


class ExistingContractImportRow(BaseModel):
    """CSV 导入单行（multipart 解析后的结构化行）。"""

    customer_name: str
    contract_name: str
    amount: str | None = None
    signed_date: date | None = None
    expiry_date: date
    owner: str | None = None
    notes: str | None = None


class ExistingContractImportResult(BaseModel):
    """导入结果（m6 §3.3）：四类计数 + 错误明细（不整批回滚）。"""

    created: int = Field(description="新建行数")
    updated: int = Field(description="按业务键命中并覆盖更新的行数")
    skipped: int = Field(description="与库内完全相同而跳过的行数")
    failed: int = Field(description="失败行数（见 errors）")
    errors: list[dict] = Field(
        default_factory=list,
        description="失败明细：行号 + 客户/合同名 + 原因（日期格式非法等）",
    )
    unmatched_customers: list[str] = Field(
        default_factory=list,
        description="未匹配到客户主数据的客户名（精确匹配，不猜测）；界面据此提示补录",
    )
    unrecognized_columns: list[str] = Field(
        default_factory=list,
        description="表头中模板没有、系统无法映射的列名（已忽略）；界面据此提示，避免用户以为这些列进了系统",
    )


class RenewalScanResult(BaseModel):
    """到期扫描结果（m6 §2.4 / §3.4）。

    扫描幂等：重复执行不产生重复事件；`updated` 是窗口内既有事件的剩余天数刷新。
    """

    run_id: int = Field(description="本次扫描批次 id（记录在采集批次历史里）")
    contracts_scanned: int = Field(description="参与扫描的 active 合同数")
    created: int = Field(description="新插入的 renewal 事件数")
    updated: int = Field(description="已存在事件的刷新数（剩余天数/摘要）")
    archived: int = Field(description="自动归档的 renewal 事件数（失守/窗口切换/合同变更）")
