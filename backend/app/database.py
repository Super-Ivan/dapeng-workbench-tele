"""SQLite 连接与初始化。

关键点（PROJECT_SPEC §1.4、§3.2）：
1. **WAL 模式** —— 并发读写更稳，NAS 环境友好。
2. **foreign_keys=ON** —— SQLite 默认**不启用**外键约束，必须显式打开，
   否则我们的级联与完整性约束形同虚设。
3. **busy_timeout** —— 避免并发写入时立刻抛 "database is locked"。
4. **禁止跨主机共享该文件** —— 跨进程一律走 HTTP 契约（架构主线 1）。
"""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings

# --- 引擎 ---
engine = create_engine(
    settings.resolved_database_url,
    echo=False,
    future=True,
    # SQLite + 多线程（FastAPI 线程池）需要放开同线程检查
    connect_args={"check_same_thread": False},
)


@event.listens_for(engine, "connect")
def _apply_sqlite_pragmas(dbapi_connection, _connection_record) -> None:  # noqa: ANN001
    """每条新连接都要应用的 PRAGMA。"""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.execute(f"PRAGMA busy_timeout={settings.sqlite_busy_timeout_ms}")
    cursor.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


class Base(DeclarativeBase):
    """全部 ORM 模型的基类。"""


def get_db() -> Iterator[Session]:
    """FastAPI 依赖：每请求一个会话，异常回滚，结束关闭。"""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def check_database_connection() -> dict[str, str]:
    """启动探活：确认库可连、PRAGMA 已生效。

    返回诊断信息供日志打印。连不上就让异常抛出去 —— 启动期失败远好过
    服务"看起来正常"但每个请求都 500。
    """
    from sqlalchemy import text as sa_text

    with engine.connect() as conn:
        info = {
            "journal_mode": conn.execute(sa_text("PRAGMA journal_mode")).scalar_one(),
            "foreign_keys": conn.execute(sa_text("PRAGMA foreign_keys")).scalar_one(),
            "sqlite_version": conn.execute(sa_text("SELECT sqlite_version()")).scalar_one(),
            "database_url": settings.resolved_database_url,
        }
    return {k: str(v) for k, v in info.items()}
