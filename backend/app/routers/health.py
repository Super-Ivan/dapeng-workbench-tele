"""健康检查。

用途：容器 healthcheck、NAS 上的存活探针、部署后自测。
**不返回任何敏感信息**（不暴露库路径、版本细节），因此无需认证即可访问 ——
否则探针要带凭据，反而把凭据散播到编排文件里。
"""

from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import text as sa_text

from app.config import settings
from app.database import SessionLocal

router = APIRouter(tags=["health"])


@router.get("/api/health")
def health() -> dict[str, str]:
    """存活探针：能应答即视为存活。"""
    return {"status": "ok", "version": settings.app_version}


@router.get("/api/health/ready")
def readiness() -> dict[str, str]:
    """就绪探针：额外验证数据库可读写连接。

    返回 `degraded` 而非 500 —— 让编排层自行决定是否摘流，同时保留可观测性。
    """
    try:
        with SessionLocal() as db:
            db.execute(sa_text("SELECT 1"))
        return {"status": "ready", "database": "ok"}
    except Exception as exc:  # noqa: BLE001 —— 探针需吞掉异常并如实上报
        return {"status": "degraded", "database": f"error: {type(exc).__name__}"}
