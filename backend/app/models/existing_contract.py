"""合同台账（M6）：到期雷达台账，含我方与竞对两类合同。

字段与设计依据：`docs/PRD/modules/m6-existing-renewal.md` §2.1（V1.1）；架构决策 ADR-009。

**为什么是新表而不是复用 `projects`**（D93）：`projects` 是采集匹配的基准
（外部项目主数据）；本表是合同台账（内部经营资产）。主体身份、生命周期、
消费方三者都不同，混用会让两类语义互相污染。

**为什么竞对合同也进本表**（D96）：两类合同的提醒本质都是「到期日驱动的
确定性倒计时」，窗口机制 / 扫描调度 / 导入路径 90% 同构；差异只在一个
归属维度（`ownership`）与文案分化。另建模块只剩代码重复与两处清单漏看风险。

**为什么没有物理删除**：全局审计要求留痕；误删可恢复成本必须低。停用走
`status = archived`（软停用）。

**续约 / 易主语义**（D97）：无 `renewed` 状态 —— 我方续约 = 更新 `expiry_date`；
竞对合同被我方抢回 = **编辑翻转**（`ownership` 改 ours + 到期日改新周期），
不建新行。台账只回答"当前有效合同归谁、什么时候到期"，不承载历史版本
（那是审计日志的事，m6 §0.3 明确后移）。
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Optional

from sqlalchemy import Date, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.enums import ExistingContractOwnership, ExistingContractStatus
from app.models.mixins import TimestampMixin

if TYPE_CHECKING:
    from app.models.customer import Customer
    from app.models.monitor import Project


class ExistingContract(Base, TimestampMixin):
    """合同台账 —— 每份当前有效合同一行（归属：我方 / 竞对）。"""

    __tablename__ = "existing_contracts"
    __table_args__ = (
        # 业务键（D93/m6 §2.2）：一期一约假设下客户内合同名唯一。
        # 导入幂等 upsert 以此定位目标行；UNIQUE 兜底并发导入不产生重复行。
        UniqueConstraint("customer_name", "contract_name", name="uq_existing_contracts_business_key"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    customer_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("customers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment=(
            "客户主数据关联；导入时按客户名匹配，未匹配置空并在界面提示补录"
            "（同「未匹配不猜测」先例）"
        ),
    )
    customer_name: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        comment="导入原始客户名；匹配成功后界面显示以 customers 表为准，此列供追溯与再次匹配",
    )
    contract_name: Mapped[str] = mapped_column(String(200), nullable=False, comment="合同/项目名称")
    project_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="关联项目池（可选）；关联后自产 renewal 事件的板块由该项目继承（sector_id）",
    )
    amount: Mapped[Optional[str]] = mapped_column(
        String(50), nullable=True, comment="合同金额（阶段一只展示，不参与计算）"
    )
    signed_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True, comment="签约日")
    expiry_date: Mapped[date] = mapped_column(
        Date,
        nullable=False,
        index=True,
        comment="到期日 —— 一切提醒的计算基准",
    )
    ownership: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default=ExistingContractOwnership.OURS.value,
        server_default=ExistingContractOwnership.OURS.value,
        comment="归属（D96）：ours=我方合同（防守·续约提醒）/ competitor=竞对合同（进攻·抢单提醒）",
    )
    counterparty: Mapped[Optional[str]] = mapped_column(
        String(100),
        nullable=True,
        comment="竞对方名称（仅 competitor 行有意义；事件与界面展示）",
    )
    owner: Mapped[Optional[str]] = mapped_column(String(50), nullable=True, comment="负责人（客户经理）")
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default=ExistingContractStatus.ACTIVE.value,
        index=True,
        comment="active（在册）/ lost（失去经营意义：我方行=已丢单 / 竞对行=竞对已续约机会关闭，D98）/ archived（停用）",
    )
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True, comment="备注")

    customer: Mapped[Optional["Customer"]] = relationship()
    project: Mapped[Optional["Project"]] = relationship()

    @property
    def is_active(self) -> bool:
        return self.status == ExistingContractStatus.ACTIVE.value

    def __repr__(self) -> str:
        return f"<ExistingContract {self.id} {self.customer_name!r} {self.contract_name!r} {self.expiry_date}>"
