"""FastAPI 应用入口。

部署形态（ADR-002）：**单容器、单端口** —— FastAPI 既提供 /api/* 业务接口，
也在同端口托管前端构建产物，因此不存在跨域与第二个 Web 服务。

启动自检（config.validate_runtime）在 lifespan 内执行：口令未配置或格式不对时
**拒绝启动**，避免"起来了但谁都登不上"这种更难排查的状态。
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import STATIC_DIR, settings
from app.database import SessionLocal, check_database_connection
from app.errors import BusinessError
from app.routers import (
    auth,
    contracts,
    customers,
    dashboard,
    follow_ups,
    health,
    ingest,
    monitor,
    opportunities,
    org,
    score,
    sectors,
    settings as settings_router,
    tasks,
    visits,
)
from app.scheduler import shutdown_scheduler, start_scheduler
from app.services import settings as settings_service
from app.security import AuthGateMiddleware
from app.spa import SPAStaticFiles

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # --- 启动 ---
    settings.validate_runtime()

    logging.basicConfig(level=settings.log_level.upper())
    db_info = check_database_connection()
    logger.info(
        "%s v%s 启动（环境=%s，片区=%s）",
        settings.app_name,
        settings.app_version,
        settings.environment,
        settings.region_name,
    )
    logger.info(
        "数据库就绪：%s（journal_mode=%s，foreign_keys=%s，SQLite %s）",
        db_info["database_url"],
        db_info["journal_mode"],
        db_info["foreign_keys"],
        db_info["sqlite_version"],
    )

    # 对外地址：env 仅作**首启种子**（表内无行时写入），此后以库/推断为准。
    # 刻意不因种子失败而拒绝启动 —— 地址是展示性配置，可在系统设置里随时手工维护。
    try:
        with SessionLocal() as seed_db:
            settings_service.seed_public_url_from_env(seed_db)
    except Exception:  # noqa: BLE001 —— 种子失败不应连累启动（如库尚未迁移）
        logger.exception("对外地址首启种子写入失败；不影响启动，可在系统设置里手工维护")

    if settings.scheduler_enabled:
        start_scheduler()

    yield

    # --- 关闭 ---
    shutdown_scheduler()
    logger.info("服务停止")


def create_app() -> FastAPI:
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        lifespan=lifespan,
        # 生产环境不暴露交互式文档
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None,
        openapi_url=None if settings.is_production else "/openapi.json",
    )

    # --- 中间件顺序有讲究 ---
    # Starlette 后添加者更靠外。认证闸门先加、CORS 后加，
    # 于是 CORS 在外层先处理预检请求，不会被认证拦下（OPTIONS 不带凭据）。
    app.add_middleware(AuthGateMiddleware)
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    # --- 业务异常 → JSON ---
    # 服务层抛 BusinessError（带可选 field），在此统一转成响应体。
    # `field` 让前端能把错误挂到具体表单字段上，而不是只在页面顶部弹一条不知指哪儿的提示。
    @app.exception_handler(BusinessError)
    async def _business_error_handler(_request: Request, exc: BusinessError) -> JSONResponse:
        payload: dict[str, object] = {"detail": exc.detail}
        if exc.field:
            payload["field"] = exc.field
        return JSONResponse(status_code=exc.status_code, content=payload)

    # --- API 路由 ---
    app.include_router(health.router)  # 探针，公开
    app.include_router(auth.router)  # 登录，公开；logout/me 需认证
    app.include_router(org.router)  # 组织维度（小组/经理下拉）
    app.include_router(sectors.router)  # 板块管理
    app.include_router(customers.router)  # 客户主数据
    app.include_router(visits.router)  # 走访记录
    app.include_router(follow_ups.router)  # 跟进事项
    app.include_router(opportunities.router)  # 商机（M3）
    app.include_router(dashboard.router)  # 首页驾驶舱
    app.include_router(score.router)  # 积分跟进（M5）
    app.include_router(tasks.router)  # 任务：提醒批次（M2b）+ 分析任务队列（M4）
    app.include_router(monitor.router)  # 片区动态（M4，界面侧）
    app.include_router(ingest.router)  # 采集写入契约（M4，仅 INGEST_TOKEN）
    app.include_router(contracts.router)  # 存量合同台账（M6）
    app.include_router(settings_router.router)  # 工作台级设置（对外地址）

    # --- 前端静态资源（同端口托管）---
    # 必须最后挂载："/" 的挂载会吞掉未匹配路径，注册顺序决定了 API 优先。
    # 用 SPAStaticFiles 而非裸 StaticFiles：后者不会把 /customers 这类
    # 前端路由回落到 index.html，用户一刷新页面就白屏（见 app/spa.py）。
    if STATIC_DIR.is_dir():
        app.mount("/", SPAStaticFiles(directory=STATIC_DIR, html=True), name="static")
    else:
        logger.info("未发现前端构建产物目录 %s，跳过静态托管（开发环境由 Vite 提供）", STATIC_DIR)

    return app


app = create_app()
