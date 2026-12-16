"""认证与访问控制（对应 PRD m1-auth）。

双轨机制：
- **用户会话**：登录后签发的 JWT，密钥由 `AUTH_PASSWORD_HASH` 派生 ——
  改口令即全部会话失效（验收 7），无需额外的吊销表。
- **服务令牌**：`INGEST_TOKEN` / `AGENT_TOKEN`，不透明字符串，常量时间比对。

## 为什么会话凭据有两种携带方式

PRD 原文只写了 `Authorization: Bearer`。但纯 Bearer + 前端 localStorage 方案
有一个绕不过去的洞：**浏览器地址栏导航（如直接访问 `/customers`）无法附加自定义头**。
那样一来，已登录用户刷新页面也会被判定未登录。

因此实际实现为：
- **页面导航** → 走 `HttpOnly` Cookie（`wb_session`），浏览器自动携带；
- **API 调用** → 走 `Authorization: Bearer`（前端显式附加，也是对外契约的正式形态）。

两者都是同一个 JWT，校验逻辑完全一致；Cookie 只是为页面导航补的载体。
Cookie 设 `HttpOnly + SameSite=Lax`；局域网为 HTTP 无 TLS，故 `Secure=False`
（设 True 会导致 Cookie 根本发不出去，直接登不上）。
"""

from __future__ import annotations

import hmac
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from urllib.parse import quote, urlsplit

import bcrypt
import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import settings

logger = logging.getLogger(__name__)

#: 会话 Cookie 名
SESSION_COOKIE_NAME = "wb_session"
#: JWT 签名算法（对称，单机部署无需非对称密钥管理）
SESSION_ALGORITHM = "HS256"

#: 会改变服务端状态的写方法。GET/HEAD/OPTIONS 不改状态，一律不做 CSRF 校验。
WRITE_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})


# ============================================================
# 身份主体
# ============================================================


class PrincipalKind(StrEnum):
    """请求方类型。

    刻意**不放进 `app/enums.py`** —— 那里是与公共定义 §3 一一对应的**业务**枚举，
    会在前端与文档中成对出现。本枚举纯属实现细节，不对外暴露。
    """

    USER = "user"
    INGEST = "ingest"
    AGENT = "agent"


@dataclass(frozen=True)
class Principal:
    """通过校验后的请求方。"""

    kind: PrincipalKind
    name: str  # 审计 actor 标识
    expires_at: datetime | None = None


# ============================================================
# 公开路径（唯一免认证入口，其余一律 fail-closed）
# ============================================================

#: 精确匹配的公开路径
PUBLIC_EXACT_PATHS: frozenset[str] = frozenset({"/login", "/api/auth/login"})

#: 前缀匹配的公开路径。
#: `/assets/` 与 favicon 是登录页自身要加载的静态资源 —— 若它们也要求认证，
#: 登录页会白屏，形成"必须登录才能登录"的死锁。
#: 规则：**登录页需要加载的任何资源都必须列在这里**。前端换图标文件名时
#: （如 vite.svg → favicon.svg）必须同步改这里，否则图标会静默 401。
PUBLIC_PREFIX_PATHS: tuple[str, ...] = (
    "/api/health",
    "/assets/",
    "/favicon.ico",
    "/favicon.svg",
)


def is_public_path(path: str) -> bool:
    if path in PUBLIC_EXACT_PATHS:
        return True
    return any(path.startswith(prefix) for prefix in PUBLIC_PREFIX_PATHS)


# ============================================================
# 口令哈希
# ============================================================

#: bcrypt 只取前 72 字节，超出部分会被静默截断 —— 显式拒绝，避免"设了长口令却不生效"
BCRYPT_MAX_BYTES = 72


def hash_password(plain: str) -> str:
    """生成 bcrypt 哈希。供 CLI 脚本（`python -m app.scripts.hash_password`）调用。"""
    raw = plain.encode("utf-8")
    if not plain:
        raise ValueError("口令不得为空。")
    if len(raw) > BCRYPT_MAX_BYTES:
        raise ValueError(
            f"口令 UTF-8 编码后长 {len(raw)} 字节，超过 bcrypt 上限 {BCRYPT_MAX_BYTES} 字节，"
            "多出的部分不会生效。请换一个短一些的口令。"
        )
    return bcrypt.hashpw(raw, bcrypt.gensalt()).decode("ascii")


def verify_password(plain: str, hashed: str) -> bool:
    """校验口令。哈希不合法时返回 False 而非抛异常 —— 凭据问题不应变成 500。"""
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("ascii"))
    except (ValueError, TypeError):
        return False


# ============================================================
# 会话令牌
# ============================================================


def create_session_token() -> tuple[str, datetime]:
    """签发会话凭据，返回 (token, 过期时间)。"""
    issued_at = datetime.now()
    expires_at = issued_at + settings.session_ttl
    payload = {
        "sub": "user",
        "typ": "session",
        "iat": int(issued_at.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(payload, settings.session_secret, algorithm=SESSION_ALGORITHM)
    return token, expires_at


def decode_session_token(token: str) -> dict | None:
    """校验并解出载荷；无效/过期/签名不符一律返回 None。"""
    try:
        return jwt.decode(token, settings.session_secret, algorithms=[SESSION_ALGORITHM])
    except jwt.PyJWTError:
        return None


def _extract_credential(request: Request) -> str | None:
    """按 优先 Header、兜底 Cookie 的顺序取凭据。"""
    header = request.headers.get("authorization")
    if header and header.lower().startswith("bearer "):
        token = header[7:].strip()
        if token:
            return token
    cookie = request.cookies.get(SESSION_COOKIE_NAME)
    return cookie or None


def resolve_principal(request: Request) -> Principal | None:
    """识别请求方；无法识别时返回 None（由调用方决定 401 还是跳转）。

    顺序有讲究：先比服务令牌（纯字符串比对，快且无需解签），再解 JWT。
    """
    token = _extract_credential(request)
    if not token:
        return None

    # 服务令牌。空值不参与比对 —— 否则"未配置令牌"会变成"任意空令牌可通行"
    if settings.ingest_token and hmac.compare_digest(token, settings.ingest_token):
        return Principal(PrincipalKind.INGEST, "ingest-pipeline")
    if settings.agent_token and hmac.compare_digest(token, settings.agent_token):
        return Principal(PrincipalKind.AGENT, "agent")

    payload = decode_session_token(token)
    if payload is None:
        return None

    expires_at = None
    if "exp" in payload:
        expires_at = datetime.fromtimestamp(payload["exp"])
    return Principal(PrincipalKind.USER, str(payload.get("sub", "user")), expires_at=expires_at)


# ============================================================
# 登录速率限制（同 IP，内存态）
# ============================================================

#: 内存中最多跟踪多少个来源 IP，防止被扫描时无限增长
_MAX_TRACKED_IPS = 2048


class LoginRateLimiter:
    """滑动窗口失败计数器。

    刻意只用内存：单容器单进程部署，重启即清空是可以接受的；
    为此引入一张表或 Redis 属于过度设计（本项目明确不做分布式）。
    """

    def __init__(self, window_seconds: int, max_failures: int) -> None:
        self.window_seconds = window_seconds
        self.max_failures = max_failures
        self._lock = threading.Lock()
        self._failures: dict[str, deque[float]] = {}

    def _prune(self, key: str, now: float) -> deque[float]:
        bucket = self._failures.get(key)
        if bucket is None:
            bucket = deque()
            self._failures[key] = bucket
        cutoff = now - self.window_seconds
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        return bucket

    def _evict_if_needed(self) -> None:
        if len(self._failures) <= _MAX_TRACKED_IPS:
            return
        # 丢弃已空的最旧条目；仍超限则整体清空（宁可放宽一时，也不能无界增长）
        for key in [k for k, v in self._failures.items() if not v]:
            del self._failures[key]
        if len(self._failures) > _MAX_TRACKED_IPS:
            logger.warning("登录失败计数超上限，整体重置（疑似扫描）")
            self._failures.clear()

    def is_blocked(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            bucket = self._prune(key, now)
            return len(bucket) >= self.max_failures

    def record_failure(self, key: str) -> int:
        """记一次失败，返回窗口内累计失败次数。"""
        now = time.monotonic()
        with self._lock:
            bucket = self._prune(key, now)
            bucket.append(now)
            self._evict_if_needed()
            return len(bucket)

    def reset(self, key: str) -> None:
        """登录成功后清零 —— 避免历史失败拖累后续正常使用。"""
        with self._lock:
            self._failures.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._failures.clear()


login_rate_limiter = LoginRateLimiter(
    window_seconds=settings.login_rate_limit_window_seconds,
    max_failures=settings.login_rate_limit_max_failures,
)


def client_ip(request: Request) -> str:
    """来源 IP。

    刻意**不读 `X-Forwarded-For`**：本项目直连局域网、前面没有受信代理，
    该头可被伪造，用它做限流等于把限流交给攻击者。
    """
    return request.client.host if request.client else "unknown"


# ============================================================
# CSRF 防护：带会话 Cookie 的写请求做 Origin 校验
# ============================================================
# 背景：会话既走 `HttpOnly` Cookie（页面导航）也走 Bearer（API）。Cookie 会被
# 浏览器**自动携带**，于是存在跨站请求伪造（CSRF）面；SameSite=Lax 已挡住
# 大多数场景，但伪造的同站顶层导航/POST 仍可能带上 Cookie，因此再叠一层
# Origin 校验。设计取舍与"为什么不引入 CSRF 令牌"见 `docs/ADR/ADR-011`。


def _origin_of(value: str) -> str | None:
    """把 URL / Origin 归一成 `scheme://host[:port]`（丢弃路径与尾斜杠）。

    Origin 头的合法形状本就是 `scheme://host[:port]`；用同一套解析同时处理
    Origin 与 URL，比较才不会被路径、尾斜杠这类形态差异干扰。解析不出
    scheme 或 netloc 时返回 None（如字面量 `null`）—— 调用方据此拒绝。

    归一还要抹平两类**形态差异**，否则同一个源会被拆成两个字符串、比不相等，
    进而把本应放行的写请求误判成跨站 403：

    - **host 大小写**：`https://X` 与 `https://x` 是同一个 origin；
    - **默认端口**：`https://x:443` 与 `https://x` 是同一个 origin —— `:80` / `:443`
      分别是 http / https 的默认端口，写与不写等价。运维把"对外地址"填成带显式
      默认端口的形态并不稀奇，若不抹平，浏览器 `Origin`（隐式端口）就对不上，
      **公网上的写请求会全量 403**。

    非默认端口**保留**（`https://x:8443` ≠ `https://x`）。归一只做「消除同源的
    无意义写法差异」，方向**只会更宽松地判等、绝不放宽跨源**：它不会让两个本就
    不同的源被误判成同一个。

    畸形 authority（非法/越界端口如 `:bad` / `:99999`、括号不配对的 IPv6）使归一
    失败时返回 None —— 调用方据此把来源当不可信拒绝（403），而不是让解析异常
    穿透闸门把响应炸成 500。
    """
    try:
        parts = urlsplit(value.strip())
        if not parts.scheme or not parts.netloc:
            return None
        scheme = parts.scheme.lower()
        host = parts.hostname  # urlsplit 已把 host 归一小写；IPv6 会去掉方括号
        if not host:
            return None
        port = parts.port
    except ValueError:
        # urlsplit 的 `.hostname` / `.port` 是**惰性属性**（urlsplit 自身对不配对
        # 的 IPv6 方括号也会抛）：authority 畸形到这里才暴露。归一失败一律返回
        # None，方向只会更保守（畸形 → 拒绝），绝不会放宽任何跨源判定。
        return None
    if ":" in host:  # IPv6 字面量：重建时要补回方括号
        host = f"[{host}]"
    if port is None or (scheme, port) in (("http", 80), ("https", 443)):
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def _configured_public_origin(request: Request) -> str | None:
    """已配置的对外地址的 origin，取不到时返回 None。

    复用 `services.settings.effective_public_url` 的**唯一口径**
    （库内覆盖 > 请求上下文推断），不在中间件里另拼一套。
    刻意吞掉异常：库不可读时按"无配置"处理（写请求将 fail-closed），
    而不是把中间件炸成 500。
    """
    from app.database import SessionLocal
    from app.services.settings import effective_public_url

    try:
        with SessionLocal() as db:
            url, _ = effective_public_url(db, request)
    except Exception:  # noqa: BLE001 —— 库不可读不该让闸门抛异常
        logger.exception("读取对外地址失败，Origin 校验按无配置处理")
        return None
    return _origin_of(url) if url else None


def check_origin(request: Request) -> Response | None:
    """CSRF 防护：仅对**带会话 Cookie 的写请求**做 Origin 校验。

    返回 None 表示放行，否则返回 403 响应。触发条件两条**必须同时满足**：
    方法 ∈ {POST, PUT, PATCH, DELETE} **且** 携带会话 Cookie —— 任一不满足即
    放行（GET/HEAD 不改状态；API-Key 请求不带 Cookie，攻击者无法借受害浏览器
    携带它，天然免疫 CSRF）。

    放行集合（满足任一）：
      (a) 无 `Origin` 头 —— 非浏览器发起（curl / 采集脚本）；
      (b) Origin 的 scheme+host 与**请求自身**一致 —— 局域网直连；
      (c) Origin 的 scheme+host 与**已配置的 public_url** 一致 —— 公网经
          Cloudflare 隧道：此时 `request.base_url` 常被改写为源站地址
          （`http://127.0.0.1:8000/`），浏览器 Origin 却是公网域名，
          没有这一支，公网的写请求会被**全量 403**。

    其余一律 403，并记一条**普通日志**（网络层拒绝，不写审计表）。
    """
    if request.method not in WRITE_METHODS:
        return None
    if not request.cookies.get(SESSION_COOKIE_NAME):
        return None

    origin = request.headers.get("origin")
    if not origin:  # (a)
        return None

    origin_norm = _origin_of(origin)
    if origin_norm is None:
        # 如 `Origin: null`（沙箱 iframe / 部分重定向）—— 不可信，拒绝
        logger.warning("拒绝写请求：Origin 无法解析（%r）", origin)
        return _forbidden("请求来源不合法")

    request_norm = _origin_of(str(request.base_url))
    if request_norm is not None and origin_norm == request_norm:  # (b)
        return None

    if origin_norm == _configured_public_origin(request):  # (c)
        return None

    logger.warning(
        "拒绝跨站写请求：method=%s path=%s origin=%r 请求自身=%r",
        request.method,
        request.url.path,
        origin,
        request_norm,
    )
    return _forbidden("跨站请求被拒绝")


# ============================================================
# 访问控制矩阵（m1-auth §5.2）
# ============================================================


def _under(path: str, prefix: str) -> bool:
    """路径是否落在某个前缀下，**裸路径也算命中**。

    `/api/tasks`（无尾斜杠）与 `/api/tasks/{id}/claim` 必须同权：前者是 Agent
    「拉取待办」的主入口（`GET /api/tasks?status=pending`）。若只匹配 `/api/tasks/`，
    裸路径会掉进下面的默认分支被 403 —— Agent 一条任务都拿不到，而且报的是
    「服务令牌无权访问」，与「路径写错了」长得一模一样，极难排查。
    """
    return path == prefix.rstrip("/") or path.startswith(prefix)


def check_access(principal: Principal, path: str) -> Response | None:
    """返回 None 表示放行；否则返回拒绝响应。"""
    if _under(path, "/api/ingest/"):
        if principal.kind is PrincipalKind.INGEST:
            return None
        return _forbidden("令牌无权访问该接口")

    if _under(path, "/api/tasks/"):
        if principal.kind in {PrincipalKind.USER, PrincipalKind.AGENT}:
            return None
        return _forbidden("令牌无权访问该接口")

    if principal.kind is PrincipalKind.USER:
        return None
    return _forbidden("服务令牌无权访问该接口")


def _unauthorized(request: Request) -> Response:
    """未认证：API 给 401 JSON，页面导航跳登录页。"""
    if request.url.path.startswith("/api/"):
        return JSONResponse(
            {"detail": "未认证：请先登录"},
            status_code=status.HTTP_401_UNAUTHORIZED,
            headers={"WWW-Authenticate": "Bearer"},
        )
    next_param = quote(request.url.path, safe="")
    return RedirectResponse(url=f"/login?next={next_param}", status_code=status.HTTP_303_SEE_OTHER)


def _forbidden(detail: str) -> Response:
    return JSONResponse({"detail": detail}, status_code=status.HTTP_403_FORBIDDEN)


class AuthGateMiddleware(BaseHTTPMiddleware):
    """全局认证闸门。

    在中间件层统一收口，而不是逐个路由挂依赖 —— 这样**新增路由默认受保护**，
    漏挂依赖的后果是"拒绝"，而不是"静默放行"。安全默认值必须站在拒绝一侧。
    """

    async def dispatch(self, request: Request, call_next):  # noqa: ANN001, ANN201
        # 预检请求不带凭据，交给 CORS 中间件处理
        if request.method == "OPTIONS" or is_public_path(request.url.path):
            return await call_next(request)

        # CSRF：带会话 Cookie 的写请求先做 Origin 校验（见 check_origin）。
        # 放线程池里跑 —— 取值要走一次库读，避免阻塞事件循环。
        origin_denial = await run_in_threadpool(check_origin, request)
        if origin_denial is not None:
            return origin_denial

        principal = resolve_principal(request)
        if principal is None:
            return _unauthorized(request)

        denial = check_access(principal, request.url.path)
        if denial is not None:
            return denial

        # 供路由层依赖读取，避免重复解析与重复解签
        request.state.principal = principal
        return await call_next(request)


# ============================================================
# 路由依赖
# ============================================================


def get_principal(request: Request) -> Principal:
    """取当前请求方。

    中间件已保证非公开路径必有主体；这里的兜底是为了防止**中间件忘挂**时
    变成静默放行 —— 缺主体一律当未认证处理。
    """
    principal = getattr(request.state, "principal", None)
    if principal is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="未认证：请先登录",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return principal


def require_user(principal: Principal = Depends(get_principal)) -> Principal:
    if principal.kind is not PrincipalKind.USER:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="服务令牌无权访问该接口")
    return principal


def require_ingest(principal: Principal = Depends(get_principal)) -> Principal:
    if principal.kind is not PrincipalKind.INGEST:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="令牌无权访问该接口")
    return principal


def require_agent(principal: Principal = Depends(get_principal)) -> Principal:
    if principal.kind not in {PrincipalKind.AGENT, PrincipalKind.USER}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="令牌无权访问该接口")
    return principal
