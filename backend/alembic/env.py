"""Alembic 运行环境。

两个要点：
1. 连接串从 `app.config.settings` 注入，**不写死在 alembic.ini** —— 避免
   两处配置漂移（改了 .env 却忘了改 ini，是这类项目最常见的坑）。
2. `import app.models` 是必须的：autogenerate 靠 `Base.metadata` 比对，
   不导入模型则 metadata 为空，会生成"删光所有表"的破坏性迁移。
"""

from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

# --- 让 alembic 能 import 到 app 包 ---
from app.config import settings
from app.database import Base

# 关键：注册全部模型到 Base.metadata（勿删）
import app.models  # noqa: F401

config = context.config
config.set_main_option("sqlalchemy.url", settings.resolved_database_url)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

# SQLite 不支持大多数 ALTER；开启 batch 模式让 Alembic 用"建新表+搬数据"绕过限制
render_as_batch = settings.resolved_database_url.startswith("sqlite")


def run_migrations_offline() -> None:
    """离线模式：只生成 SQL，不连库。"""
    context.configure(
        url=settings.resolved_database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=render_as_batch,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """在线模式：连库执行迁移。"""
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=render_as_batch,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
