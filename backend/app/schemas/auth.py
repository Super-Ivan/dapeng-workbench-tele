"""认证接口的请求/响应模型。"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    password: str = Field(min_length=1, max_length=200, description="团队统一口令")


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_at: datetime


class IdentityResponse(BaseModel):
    """当前会话身份。前端用于判断是否已登录、以及展示登录者标签。"""

    kind: str
    name: str
    expires_at: datetime | None = None


class MessageResponse(BaseModel):
    detail: str
