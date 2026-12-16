"""审计留痕服务。

## 为什么要区分「带会话」与「不带会话」两种写法

审计的持久化要求与业务事务**并不总是一致**，必须分开处理：

- **业务写入**（建客户、改走访、删板块……）：审计应随业务事务一起成功或一起回滚。
  若业务写失败却留下一条"创建了客户"的审计，日志就在说谎。此时调用方传入 `db`，
  审计进入**同一个事务**（由请求依赖统一提交）。

- **认证/拒绝类事件**（登录失败、登录被限流、注销、越权）：这些事件的请求往往以
  401/403 结束，**没有**业务事务可依附，而且恰恰最需要留痕。此时不传 `db`，
  审计走独立会话并立即提交。

## 一个必须记住的坑

早期版本对**所有**调用都开独立会话。在 SQLite 下这会死锁：调用方的会话已经持有写锁
（刚 `flush()` 过），独立连接来抢写锁只能等到 `busy_timeout` 超时；而调用方又在等
`record_audit` 返回后才提交 —— 两边互等，审计必然写失败（且在 SQLite 里是稳定复现的）。
症状特别隐蔽：写入成功、审计静默丢失（异常被兜底吞掉，只在日志里留一行 ERROR）。
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from enum import Enum
from typing import Any

from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.audit import AuditLog

logger = logging.getLogger(__name__)


def _jsonable(value: Any) -> Any:
    """把审计值转换成 JSON 可序列化的形态。

    调用方很自然会写出 `before={"est_close_date": opp.est_close_date}` —— 拿到的是
    `date` 对象，而 `AuditLog.before_json` / `after_json` 是原生 JSON 列，`json.dumps`
    遇到日期会抛 `TypeError`。更麻烦的是**两种路径表现不一致**：

    - 带 `db`（业务写入）：在 `flush()` 处当场炸掉整个请求；
    - 不带 `db`（认证/拒绝类）：异常被兜底吞掉，审计静默丢失、只留一行 ERROR 日志。

    与其要求每个调用方都记得「日期要手动 `isoformat()`」，不如在这里统一兜住 ——
    审计是旁路能力，不该有能力让主业务失败。
    """
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(v) for v in value]
    # 兜底：宁可把一个陌生类型存成字符串，也不要让业务请求因为写审计而失败
    return str(value)


def record_audit(
    *,
    actor: str,
    action: str,
    entity_type: str,
    entity_id: str | int | None = None,
    before: Any = None,
    after: Any = None,
    db: Session | None = None,
) -> None:
    """写一条审计记录。

    `db` 给了就**加入该会话的事务**（不自行提交）；没给就开独立会话立即提交。
    见模块说明 —— 这不是风格选择，是正确性要求。

    独立会话路径下的任何异常都被吞掉并记为 ERROR：审计失败不能连累正常请求，
    但必须在日志里看得见（否则就成了"静默丢失证据"）。

    `before` / `after` 会先过一遍 `_jsonable()`（日期、枚举等统一降级为 JSON 原生类型）。
    """
    entry = AuditLog(
        actor=actor,
        action=action,
        entity_type=entity_type,
        entity_id=None if entity_id is None else str(entity_id),
        before_json=_jsonable(before),
        after_json=_jsonable(after),
    )

    if db is not None:
        db.add(entry)
        return

    try:
        with SessionLocal() as session:
            session.add(entry)
            session.commit()
    except Exception:  # noqa: BLE001 —— 刻意兜底，见 docstring
        logger.exception(
            "审计写入失败：actor=%s action=%s entity=%s#%s", actor, action, entity_type, entity_id
        )
