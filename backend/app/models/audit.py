"""审计日志。

对应 PROJECT_SPEC §3.4.2 `audit_log` 与系统总览的「审计追溯」要求。

设计取舍：本表**只增不改**（无 `updated_at`），存 JSON 前后值以便回溯；
它只作**审计证据**，不承担业务视图职责 —— 需要可索引业务语义的时间线
（如商机阶段、客户走访），各自建专表（`opportunity_stage_logs` / `visits`），
不要从 JSON 里反解（PROJECT_SPEC §3.4.2 有专门说明）。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.mixins import now


class AuditLog(Base):
    """操作留痕。

    M2 覆盖的写入动作：登录成功/失败、客户增改/导入、板块增删改/归类、
    走访与跟进事项的增改删、提醒批次汇总。查询入口仅登录用户可见。
    """

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor: Mapped[str] = mapped_column(
        String(50), nullable=False, index=True, comment="操作者标识；M2 为统一口令登录下的会话标签"
    )
    action: Mapped[str] = mapped_column(
        String(50), nullable=False, index=True, comment="动作，如 create/update/delete/import/login"
    )
    entity_type: Mapped[str] = mapped_column(
        String(50), nullable=False, index=True, comment="实体类型，如 customer/visit/follow_up"
    )
    entity_id: Mapped[str | None] = mapped_column(
        String(50), nullable=True, comment="实体主键（统一存字符串，兼容 TEXT 主键表）"
    )
    before_json: Mapped[dict | list | None] = mapped_column(
        JSON, nullable=True, comment="变更前值；新增类动作为 NULL"
    )
    after_json: Mapped[dict | list | None] = mapped_column(
        JSON, nullable=True, comment="变更后值；删除类动作为 NULL"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=now, nullable=False, index=True
    )

    def __repr__(self) -> str:
        return f"<AuditLog {self.action} {self.entity_type}#{self.entity_id} by {self.actor}>"
