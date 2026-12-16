"""认证接口（PRD m1-auth §4）。

登录是**唯一**免认证的业务接口；其余全部由 `AuthGateMiddleware` 收口。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from app.config import settings
from app.schemas.auth import IdentityResponse, LoginRequest, LoginResponse, MessageResponse
from app.security import (
    SESSION_COOKIE_NAME,
    Principal,
    client_ip,
    create_session_token,
    login_rate_limiter,
    require_user,
    verify_password,
)
from app.services.audit import record_audit

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login", response_model=LoginResponse)
def login(payload: LoginRequest, request: Request, response: Response) -> LoginResponse:
    """统一口令登录。

    顺序严格按 PRD §4.3：**先看限流，再做口令比对** —— 被限流时不做比对，
    既省算力（bcrypt 故意很慢），也让攻击者无法用响应耗时区分"口令对不对"。
    """
    ip = client_ip(request)

    if login_rate_limiter.is_blocked(ip):
        record_audit(
            actor=f"ip:{ip}", action="login_blocked", entity_type="session", after={"ip": ip}
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="尝试过于频繁，请 5 分钟后再试",
        )

    if not verify_password(payload.password, settings.auth_password_hash):
        attempts = login_rate_limiter.record_failure(ip)
        record_audit(
            actor=f"ip:{ip}",
            action="login_failure",
            entity_type="session",
            after={"ip": ip, "window_attempts": attempts},
        )
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="口令错误")

    login_rate_limiter.reset(ip)
    token, expires_at = create_session_token()
    record_audit(actor="user", action="login_success", entity_type="session", after={"ip": ip})

    # 页面导航靠 Cookie（浏览器地址栏无法附加 Authorization 头，见 security.py 模块说明）
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=int(settings.session_ttl.total_seconds()),
        httponly=True,
        samesite="lax",
        # 局域网为 HTTP 无 TLS；设 True 会导致 Cookie 发不出去、直接登不上
        secure=False,
        path="/",
    )

    return LoginResponse(access_token=token, expires_at=expires_at)


@router.post("/logout", response_model=MessageResponse)
def logout(
    response: Response,
    principal: Principal = Depends(require_user),
) -> MessageResponse:
    """注销：清除 Cookie 并留痕。

    服务端**不维护吊销列表**（无状态设计）—— 客户端丢弃凭据即失效。
    若需强制失效全部会话，改 `AUTH_PASSWORD_HASH` 重启即可（验收 7）。
    """
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    record_audit(actor=principal.name, action="logout", entity_type="session")
    return MessageResponse(detail="已注销")


@router.get("/me", response_model=IdentityResponse)
def me(request: Request) -> IdentityResponse:
    """返回当前会话身份，供前端判断登录状态。"""
    principal: Principal | None = getattr(request.state, "principal", None)
    if principal is None:
        # 正常不会走到：/api/auth/me 不在公开列表，中间件已拦。兜底防漏挂。
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="未认证：请先登录")
    return IdentityResponse(
        kind=principal.kind.value, name=principal.name, expires_at=principal.expires_at
    )
