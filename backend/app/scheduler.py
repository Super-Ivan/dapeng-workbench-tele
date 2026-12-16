"""内置调度器（APScheduler）。

**为什么必须有它**：`PROJECT_SPEC` 把"工作台自给自足"列为硬要求 —— Agent 不接入时，
提醒也要照常发出。因此提醒扫描挂在工作台自己的进程内，不依赖外部 cron 或 Agent。

单进程部署（ADR-002 单容器）下不存在多副本重复调度的问题，故无需分布式锁；
若日后横向扩展，这里是**第一个**要加分布式互斥的地方（已在下方注明）。
"""

from __future__ import annotations

import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.config import settings
from app.database import SessionLocal
from app.scripts.backup_db import run_backup
from app.services.reminders import run_reminder_batch
from app.services.renewal_scan import run_renewal_scan

logger = logging.getLogger(__name__)

REMINDER_JOB_ID = "daily-reminder-scan"
RENEWAL_SCAN_JOB_ID = "daily-renewal-scan"
DB_BACKUP_JOB_ID = "daily-db-backup"

_scheduler: BackgroundScheduler | None = None


def _run_reminder_job() -> None:
    """调度任务入口。

    自建会话并自行提交/回滚：调度不经过 FastAPI 的 `get_db` 依赖，
    拿不到那个"每请求一事务"的包装，必须自己管 —— 否则任务异常会静默留下半截数据。
    """
    with SessionLocal() as db:
        try:
            result = run_reminder_batch(db)
            db.commit()
            logger.info(
                "定时提醒完成：候选 %d 条，新记录 %d 条，推送对象 %d 人",
                result.candidates,
                result.recorded,
                result.owners,
            )
        except Exception:  # noqa: BLE001 —— 任务失败不能把调度器整个带崩
            db.rollback()
            logger.exception("定时提醒批次失败，已回滚")


def _run_renewal_job() -> None:
    """M6 到期扫描入口（ADR-009：工作台自产 renewal 事件）。

    与提醒扫描同样的会话/事务纪律；扫描本身幂等（hash 去重 + 归档幂等），
    服务重启补跑安全（misfire_grace_time 兜底）。
    """
    with SessionLocal() as db:
        try:
            result = run_renewal_scan(db, trigger="scheduled")
            db.commit()
            logger.info(
                "到期扫描完成：扫描合同 %d 份，新事件 %d 条，刷新 %d 条，归档 %d 条",
                result.contracts_scanned,
                result.created,
                result.updated,
                result.archived,
            )
        except Exception:  # noqa: BLE001 —— 任务失败不能把调度器整个带崩
            db.rollback()
            logger.exception("到期扫描批次失败，已回滚")


def _run_backup_job() -> None:
    """每日数据库备份（PRD system-overview §6）。

    用 SQLite 在线备份 API 快照当前库，WAL 运行中亦安全；随后按保留策略
    清理旧备份。与业务批次不同，这里不碰 ORM 会话 —— 备份是文件级操作，
    拿数据库连接反而会多占 WAL 锁。

    失败只记录日志，不抛出：备份坏掉不该把调度器（以及提醒扫描）一起拖下水。
    """
    try:
        result = run_backup()
    except Exception:  # noqa: BLE001 —— 备份失败不能把调度器整个带崩
        logger.exception("数据库备份失败")
        return
    logger.info(
        "数据库备份完成：%s（%d 字节），清理 %d 份旧备份（保留最近 %d 份）",
        result.backup_file,
        result.size_bytes,
        len(result.pruned),
        result.keep,
    )


def start_scheduler() -> BackgroundScheduler | None:
    """启动调度器；未启用时返回 None（开发环境常关掉，避免测试被后台任务干扰）。"""
    global _scheduler
    if not settings.scheduler_enabled:
        logger.info("调度器未启用（SCHEDULER_ENABLED=false）")
        return None
    if _scheduler is not None:
        return _scheduler

    scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
    scheduler.add_job(
        _run_reminder_job,
        trigger=CronTrigger(
            hour=settings.reminder_scan_hour,
            minute=settings.reminder_scan_minute,
        ),
        id=REMINDER_JOB_ID,
        name="每日提醒扫描",
        # 服务重启错过触发点时补跑一次：提醒"晚到"比"不到"好，且批次本身幂等
        misfire_grace_time=3600,
        coalesce=True,
        max_instances=1,
        replace_existing=True,
    )
    # M6 到期扫描（m6 §4）：与提醒扫描同刻独立成 job —— 失败互不拖累，
    # 日志/监控各自可查。幂等保证补跑与重跑安全。
    scheduler.add_job(
        _run_renewal_job,
        trigger=CronTrigger(
            hour=settings.renewal_scan_hour,
            minute=settings.renewal_scan_minute,
        ),
        id=RENEWAL_SCAN_JOB_ID,
        name="M6 到期扫描",
        misfire_grace_time=3600,
        coalesce=True,
        max_instances=1,
        replace_existing=True,
    )
    # 每日备份（PRD system-overview §6）：默认 03:30，与 08:00 的扫描错峰。
    # 独立成 job：备份失败不该影响提醒/到期扫描，反之亦然。
    scheduler.add_job(
        _run_backup_job,
        trigger=CronTrigger(
            hour=settings.backup_hour,
            minute=settings.backup_minute,
        ),
        id=DB_BACKUP_JOB_ID,
        name="每日数据库备份",
        # 服务整晚停机后补跑一次：备晚了远好过当天没有备份
        misfire_grace_time=3600,
        coalesce=True,
        max_instances=1,
        replace_existing=True,
    )
    scheduler.start()
    _scheduler = scheduler
    logger.info(
        "调度器已启动：每日 %02d:%02d 扫描提醒、%02d:%02d 到期扫描、%02d:%02d 数据库备份（时区 Asia/Shanghai）",
        settings.reminder_scan_hour,
        settings.reminder_scan_minute,
        settings.renewal_scan_hour,
        settings.renewal_scan_minute,
        settings.backup_hour,
        settings.backup_minute,
    )
    return scheduler


def shutdown_scheduler() -> None:
    global _scheduler
    if _scheduler is None:
        return
    # wait=False：不等正在跑的批次结束，避免关停被长任务拖住（批次幂等，半截数据由事务回滚兜住）
    _scheduler.shutdown(wait=False)
    _scheduler = None
    logger.info("调度器已停止")
