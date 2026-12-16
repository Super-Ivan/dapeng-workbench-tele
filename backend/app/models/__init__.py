"""ORM 模型统一出口。

**必须在此处 import 全部模型**，否则 `Base.metadata` 收集不到对应表，
Alembic autogenerate 会漏表、`create_all` 会静默少建表。
新增模型后请同步登记到本文件与 `backend/alembic/env.py`。
"""

from __future__ import annotations

from app.database import Base
from app.models.audit import AuditLog
from app.models.customer import Customer, CustomerSector, Sector
from app.models.existing_contract import ExistingContract
from app.models.monitor import MonitorEvent, MonitorEventMark, MonitorIngestRun, Project
from app.models.opportunity import Opportunity, OpportunityStageLog
from app.models.org import Group, Manager
from app.models.score import ScoreItem, ScoreMetric, ScoreTarget, ScoreWeekly
from app.models.settings import AppSettings
from app.models.task import AnalysisTask
from app.models.visit import FollowUp, ReminderLog, Visit

__all__ = [
    "Base",
    # 组织
    "Group",
    "Manager",
    # 板块与客户
    "Sector",
    "Customer",
    "CustomerSector",
    # 走访与跟进
    "Visit",
    "FollowUp",
    "ReminderLog",
    # 商机
    "Opportunity",
    "OpportunityStageLog",
    # 片区动态（M4）
    "Project",
    "MonitorIngestRun",
    "MonitorEvent",
    "MonitorEventMark",
    # 分析任务队列（M4 契约引入，M2/M3 BEIK 共用）
    "AnalysisTask",
    # 存量合同台账（M6）
    "ExistingContract",
    # 积分跟进（M5）
    "ScoreMetric",
    "ScoreTarget",
    "ScoreWeekly",
    "ScoreItem",
    # 工作台级设置（单行表）
    "AppSettings",
    # 审计
    "AuditLog",
]
