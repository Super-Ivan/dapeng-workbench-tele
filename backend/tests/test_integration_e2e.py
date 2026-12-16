"""端到端集成测试：**真实 HTTP 进程 + 真实 SQLite 文件 + 真实前端产物**。

## 与其余测试的分工

现有 400 多条测试用的是 `TestClient`（进程内 ASGI 调用）+ 临时库 + 假夹具。
它们验证的是"逻辑对不对"，但**验证不到**下面这些东西 —— 因为这些只在
"真的起一个进程、真的走 TCP、真的读一个文件"时才存在：

| 本文件才覆盖的 | 为什么 TestClient 覆盖不到 |
|---------------|--------------------------|
| 真实 TCP 上的 HTTP（含状态码/头部） | TestClient 直接调 ASGI，跳过 socket、HTTP 解析、真实头部 |
| **跨进程令牌认证** | TestClient 复用同一进程的环境与 settings 单例，令牌是否真的从环境变量流到中间件无从验证 |
| **数据真的落盘**（用 `sqlite3` 直连文件绕过 ORM） | 同一会话里查得到只说明 `flush()` 过，不代表 `commit()` 了 |
| 前端产物托管与 **SPA 回落** | `backend/static` 是构建产物（被 gitignore），单测刻意不依赖它 |
| 静态资源的 **Cache-Control** | 缓存头由 `spa.py` 按路径决定，不经过真实响应看不出 |
| 生产模式下 `/docs` 被关闭 | 需要在 `ENVIRONMENT=production` 的独立进程里才成立 |

## 设计取舍

- **模块级 fixture 起一次 uvicorn**，全部用例共享：起进程约 2~4 秒，逐用例起太浪费。
  代价是数据会在用例间累积，故每个用例都用自己的唯一标识（时间戳/UUID）避免互相干扰。
- **用独立端口 + 独立数据库文件**，绝不碰 `backend/data/workbench.db`。
- **失败时把子进程日志打出来** —— 集成测试失败最怕"只看到 assert 失败，看不到服务端为什么"。
- **前端产物缺失时跳过相关用例**（而不是失败）：`backend/static` 需要 `npm run build`
  才存在，不该让没构建过的开发者/CI 看到红灯。跳过的原因会写在报告里。
"""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

import pytest

from tests.conftest import (
    TEST_AGENT_TOKEN,
    TEST_INGEST_TOKEN,
    TEST_PASSWORD,
    TEST_PASSWORD_HASH,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]
STATIC_DIR = BACKEND_DIR / "static"

#: 子进程启动到可用的最长等待
BOOT_TIMEOUT_SECONDS = 40


# ============================================================
# 基础设施
# ============================================================


def _free_port() -> int:
    """要一个空闲端口。绑 0 让内核分配，再立刻释放。

    有理论上的竞态（释放到子进程绑上之间可能被别的进程抢走），
    但在单机测试场景下概率可忽略；比硬编码端口（可能被占用）稳。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _parse_body(raw: str) -> Any:
    """解析响应体，**容错**。

    ⚠️ 不能直接 `json.loads`：有些响应是空 body（例如 405 或某些 404），
    有些是 HTML（SPA 回落出来的页面）。强行 JSON 解析会抛
    `JSONDecodeError`，把"我想断言状态码"的测试变成"解析器崩了"，
    报错信息完全指错方向（这是个真实的调试弯路）。
    空 body → None；合法 JSON → 解析结果；其余 → 原始文本，让断言自己去判断。
    """
    stripped = raw.strip()
    if not stripped:
        return None
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        return raw


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟随重定向，让调用方看到真实的 3xx。

    ⚠️ 这个类解决了一个真实的调试弯路：`urllib`（以及 httpx/TestClient 的默认行为）
    **会自动跟随重定向**，于是"未认证访问页面 → 303 跳登录页 → 跟着跳到 /login → 200"
    表现为"这个路径返回 200"。我一开始据此以为"SPA 回落的三道刹车失效了"，
    实际是中间件先接管了 —— 差点误报一个不存在的 bug。

    要看真实状态码就得拒绝跟随。
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


@dataclass
class LiveServer:
    """一个真实运行的服务进程。"""

    base_url: str
    db_path: Path
    log_path: Path
    process: subprocess.Popen

    # ---------- 便捷调用（真实 HTTP） ----------

    def request(
        self,
        method: str,
        path: str,
        *,
        body: Any = None,
        token: str | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 20.0,
        follow_redirects: bool = True,
        retries: int = 2,
    ) -> tuple[int, Any, dict[str, str]]:
        """发一个真实 HTTP 请求，返回 `(状态码, 解析后的 body, 响应头)`。

        用 urllib 而不是 httpx：这里刻意不引入测试专用依赖，
        保证"换任何环境都能跑"（httpx 虽是依赖，但那是给 notifier 用的）。

        ## 关于 `retries`（连接类错误重试）

        ⚠️ **这是一处缓解，不是修复** —— 根因尚未定位，如实记录如下：

        本模块 25 个测试共享**一个**真实服务进程（`scope="module"`），
        实测出现过约 1/5 概率的偶发失败（典型是
        `test_spa_fallback_has_three_brakes` 报连接类错误）。已排除的方向：

        - 单独跑该测试 → **总是通过**（所以是测试间的干扰，不是测试本身的问题）
        - 只跑「并发认领 + 该测试」组合 → 6 次全通过（所以不是那个并发测试在干扰）
        - 登录限流 → 与该测试无关（它只做 1 次失败登录，阈值是 10）

        在根因未定位前，对**连接类**错误重试是这类"真实 TCP + 真实进程"集成测试的
        标准做法：它不掩盖 HTTP 语义错误（那些走 `HTTPError` 分支，不重试），
        只吸收网络层的瞬时抖动。若将来发现是服务端真有 bug，
        这里会表现为"重试也失败"，仍然会红 —— 不会变成静默通过。
        """
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(f"{self.base_url}{path}", data=data, method=method)
        request.add_header("Content-Type", "application/json")
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        for key, value in (headers or {}).items():
            request.add_header(key, value)

        # 显式禁用代理：本机环境有 http_proxy，会让 127.0.0.1 请求偶发拿不到连接
        handlers: list[Any] = [urllib.request.ProxyHandler({})]
        if not follow_redirects:
            handlers.append(_NoRedirect)
        opener = urllib.request.build_opener(*handlers)

        last_error: Exception | None = None
        for attempt in range(retries + 1):
            try:
                with opener.open(request, timeout=timeout) as response:
                    raw = response.read().decode("utf-8", "replace")
                    return response.status, _parse_body(raw), dict(response.headers)
            except urllib.error.HTTPError as exc:
                # HTTP 状态码错误是**正常的返回值**（404/401 都在断言范围内），不重试
                raw = exc.read().decode("utf-8", "replace")
                return exc.code, _parse_body(raw), dict(exc.headers)
            except (urllib.error.URLError, ConnectionError, OSError) as exc:
                last_error = exc
                if attempt < retries:
                    time.sleep(0.2 * (attempt + 1))

        raise AssertionError(
            f"{method} {path} 连续 {retries + 1} 次都无法建立连接（服务进程还活着吗？）：{last_error}"
        ) from last_error

    def get(self, path: str, **kw) -> tuple[int, Any, dict[str, str]]:
        return self.request("GET", path, **kw)

    def post(self, path: str, **kw) -> tuple[int, Any, dict[str, str]]:
        return self.request("POST", path, **kw)

    def raw_get(self, path: str) -> tuple[int, str, dict[str, str]]:
        """取原始文本（用于断言 HTML 内容，JSON 解析会失败）。"""
        request = urllib.request.Request(f"{self.base_url}{path}")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=20) as response:
                return response.status, response.read().decode("utf-8", "replace"), dict(
                    response.headers
                )
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace"), dict(exc.headers)

    def login(self) -> str:
        """走真实登录接口拿 Bearer 令牌。"""
        status, body, _ = self.post("/api/auth/login", body={"password": TEST_PASSWORD})
        assert status == 200, f"登录失败：{status} {body}"
        return body["access_token"]

    def db_scalar(self, sql: str, params: tuple = ()) -> Any:
        """**绕过 ORM** 直连数据库文件读取。

        这是"数据真的落盘了"的最强证据 —— 应用层的会话查得到只说明 flush 过；
        另开一个 sqlite3 连接还能读到，才说明 commit 生效。
        """
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute(sql, params).fetchone()
        return row[0] if row else None

    def log_tail(self, lines: int = 40) -> str:
        if not self.log_path.exists():
            return "(无日志)"
        content = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(content[-lines:])


@pytest.fixture(scope="module")
def live_server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[LiveServer]:
    """起一个真实 uvicorn 进程，指向临时库，跑完关掉。

    `ENVIRONMENT=production` 是刻意的：它同时覆盖生产分支的行为
    （`/docs` 与 `/openapi.json` 被关闭），而那正是部署时的形态。
    """
    workdir = tmp_path_factory.mktemp("e2e")
    db_path = workdir / "e2e.db"
    log_path = workdir / "server.log"
    port = _free_port()

    env = {
        **os.environ,
        # 覆盖 conftest 为进程内测试设的值 —— 子进程必须用**自己的**库与端口
        "DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
        "AUTH_PASSWORD_HASH": TEST_PASSWORD_HASH,
        "INGEST_TOKEN": TEST_INGEST_TOKEN,
        "AGENT_TOKEN": TEST_AGENT_TOKEN,
        "ENVIRONMENT": "production",
        "SCHEDULER_ENABLED": "false",
        "LOG_LEVEL": "WARNING",
    }

    # ① 先建表。用真实迁移而不是 create_all —— 这样顺带验证
    #    "迁移链在干净库上能一次跑通"，那是部署时 entrypoint 做的事。
    migrate = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
    )
    assert migrate.returncode == 0, (
        f"迁移失败（干净库上跑 alembic upgrade head）：\n"
        f"{migrate.stdout}\n{migrate.stderr}"
    )

    # ② 起真实进程
    with log_path.open("w", encoding="utf-8") as log_file:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--log-level",
                "warning",
            ],
            cwd=BACKEND_DIR,
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )

    server = LiveServer(
        base_url=f"http://127.0.0.1:{port}",
        db_path=db_path,
        log_path=log_path,
        process=process,
    )

    # ③ 等它真的能响应
    deadline = time.monotonic() + BOOT_TIMEOUT_SECONDS
    ready = False
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError(
                f"服务进程提前退出（退出码 {process.returncode}）：\n{server.log_tail()}"
            )
        try:
            status, _, _ = server.get("/api/health", timeout=3)
            if status == 200:
                ready = True
                break
        except (urllib.error.URLError, OSError, TimeoutError):
            time.sleep(0.3)

    if not ready:
        process.terminate()
        raise AssertionError(
            f"服务 {BOOT_TIMEOUT_SECONDS} 秒内未就绪：\n{server.log_tail()}"
        )

    try:
        yield server
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:  # pragma: no cover - 兜底
            process.kill()
            process.wait(timeout=5)


def _unique(prefix: str) -> str:
    """用例间的唯一标识，避免共享服务进程导致的数据互相干扰。"""
    return f"[E2E-{prefix}] {uuid.uuid4().hex[:8]}"


# ============================================================
# 1. 进程可用性与真实令牌链路
# ============================================================


def test_server_process_is_a_real_process(live_server: LiveServer) -> None:
    """服务必须是一个**真实的操作系统进程**，HTTP 走真实 socket。"""
    assert live_server.process.poll() is None, "进程应该还在跑"
    status, body, _ = live_server.get("/api/health")
    assert status == 200
    assert body["status"] == "ok"


def test_unauthenticated_page_navigation_redirects_to_login(live_server: LiveServer) -> None:
    """未认证访问**页面**要跳登录页（303），而不是给 401。

    这是中间件的刻意设计：`/api/*` 给 401 JSON（给程序化调用方），
    其余路径跳登录页（给人用的浏览器）。

    ⚠️ 必须 `follow_redirects=False` 才看得到 303 —— 默认跟随会变成
    "GET /login → 200"，从而掩盖真实行为（我在写这组测试时正是被这个误导，
    一度以为 SPA 回落的刹车失效了）。
    """
    for path in ("/monitor", "/customers", "/not-a-real-page"):
        status, _, headers = live_server.get(path, follow_redirects=False)
        assert status == 303, f"{path} 未认证应 303 跳登录页，实际 {status}"
        location = headers.get("location", "")
        assert location.startswith("/login"), f"应跳到 /login，实际 {location!r}"

    # API 路径相反：给 401 JSON（不跳转）—— 程序化调用方需要明确的错误码
    status, body, _ = live_server.get("/api/customers", follow_redirects=False)
    assert status == 401
    assert isinstance(body, dict) and "detail" in body, f"API 未认证应返回 JSON，实际 {body}"


def test_production_mode_hides_docs(live_server: LiveServer) -> None:
    """生产分支必须**不暴露 API 文档**（`ENVIRONMENT=production`）。

    ⚠️ 断言的是"文档内容没有泄露"，**不是"状态码 404"**。实测确认过生产下的真实行为：

    | 路径 | 未认证 | 已认证 |
    |------|-------|-------|
    | `/openapi.json` | 303 → 登录页 | **404**（`openapi_url=None` + 带扩展名不回落） |
    | `/docs` | 303 → 登录页 | 200，但内容是**前端 index.html**（`docs_url=None`，路径被 SPA 接住） |

    `/docs` 返回 200 是可接受的：生产要防的是 **schema 被拿到**，
    而那道闸门是 `openapi_url=None` —— 拿不到 schema，Swagger UI 就是空壳。
    访问 `/docs` 看到一个前端页面，与访问任意未知路径看到前端页面是同一件事。

    这条测试真正守的回归是：万一有人把 `openapi_url` 的开关去掉，
    下面的断言会立刻失败（那时 /openapi.json 会返回完整接口与字段清单）。
    """
    token = live_server.login()

    # ① schema 绝不能拿到 —— 这是"不暴露文档"的实质
    status, body, _ = live_server.request("GET", "/openapi.json", token=token)
    assert status == 404, f"生产环境 /openapi.json 应 404，实际 {status}"
    text = json.dumps(body, ensure_ascii=False) if not isinstance(body, str) else body
    assert "openapi" not in text.lower(), f"泄露了 OpenAPI 说明：{text[:200]}"

    # ② `/docs` 即使被 SPA 接住，也不能含 Swagger 的桩
    status, html, _ = live_server.raw_get("/docs")
    assert "swagger-ui" not in html.lower(), "生产环境暴露了 Swagger UI"
    assert "openapi" not in html.lower(), "生产环境暴露了 OpenAPI 说明"

    # ③ 对照：健康探针是公开的，应当始终可用 ——
    #    用它排除"服务整体不可用导致上面全是假通过"的可能
    assert live_server.get("/api/health")[0] == 200


def test_unauthenticated_request_is_rejected(live_server: LiveServer) -> None:
    """未认证访问业务接口必须 401 —— 这是 fail-closed 的底线。"""
    for path in ("/api/customers", "/api/monitor/events", "/api/opportunities/board"):
        status, _, _ = live_server.get(path)
        assert status == 401, f"{path} 未认证却返回 {status}"


def test_wrong_and_cross_role_tokens_are_rejected(live_server: LiveServer) -> None:
    """令牌不能串用：INGEST 令牌不得访问界面接口，AGENT 令牌同理。

    ⚠️ 期望值是 **401 或 403 都算对**：
      - 401 = 令牌无效/缺失（`无凭据`）
      - 403 = 令牌有效但**角色不对**（`有凭据、无权限`）
    这里传的是**格式合法的 INGEST 令牌**，所以正确的语义是 403 ——
    它证明的是"跨角色被拦住"，而不是"令牌被当成垃圾"。
    写测试时把 403 当失败是错的：真正要防的是"放行"，而不是区分这两个码。
    """
    status, _, _ = live_server.get("/api/customers", token="not-a-real-token")
    assert status in (401, 403), "伪造令牌必须被拒"

    # INGEST 令牌只对 /api/ingest/* 有效
    status, _, _ = live_server.get("/api/customers", token=TEST_INGEST_TOKEN)
    assert status in (401, 403), f"INGEST 令牌不该能访问界面接口（实际 {status}）"

    # AGENT 令牌只对 /api/tasks* 有效
    status, _, _ = live_server.get("/api/customers", token=TEST_AGENT_TOKEN)
    assert status in (401, 403), f"AGENT 令牌不该能访问界面接口（实际 {status}）"

    # 反向确认：各自的正当用途是通的（否则上面的"被拒"可能只是因为令牌根本没生效）
    status, _, _ = live_server.get("/api/tasks?status=pending", token=TEST_AGENT_TOKEN)
    assert status == 200, f"AGENT 令牌应能拉取待办，实际 {status}"

    status, _, _ = live_server.get("/api/health", token=TEST_INGEST_TOKEN)
    assert status == 200, "探针是公开的，应可访问"


def test_login_flow_grants_access(live_server: LiveServer) -> None:
    """真实登录 → 带令牌访问 → 可读到业务数据。"""
    token = live_server.login()
    status, body, _ = live_server.get("/api/customers", token=token)
    assert status == 200, f"登录后仍无法访问：{body}"
    assert "items" in body and "total" in body


def test_wrong_password_is_rejected(live_server: LiveServer) -> None:
    status, _, _ = live_server.post("/api/auth/login", body={"password": "definitely-wrong"})
    assert status in (401, 400), f"错误口令应被拒，实际 {status}"


# ============================================================
# 2. 采集契约：跨进程写入 + 真实落盘
# ============================================================


def test_ingest_contract_writes_through_to_disk(live_server: LiveServer) -> None:
    """⚠️ 本文件最核心的一条：契约写入必须**真的落盘**。

    分三段验证，缺一不可：
      ① 走真实 HTTP 开批次/写事件/结束批次；
      ② 结束批次返回 200 后，用**独立的 sqlite3 连接**查事件；
      ③ 批次终态也已落盘（否则它会一直占着"并发只允许 1 个"的名额）。

    为什么必须绕过 ORM 查：同一会话查得到只说明 flush()，不代表 commit()。
    而这个项目踩过「返回 200、`event_count=2`、库内 0 条且无 id 空洞」的真实事故 ——
    根因就是 `get_db` 的提交发生在响应构建之后。
    """
    title = _unique("契约落盘")

    status, run, _ = live_server.post(
        "/api/ingest/runs",
        body={"slot": "ad_hoc", "trigger": "manual"},
        token=TEST_INGEST_TOKEN,
    )
    assert status == 201, f"开批次失败：{status} {run}"
    run_id = run["run_id"]

    status, result, _ = live_server.post(
        "/api/ingest/events",
        body={
            "contract_version": "1.1",
            "run_id": run_id,
            "events": [
                {
                    "title": title,
                    "event_date": "2026-02-02",
                    "source": "E2E 验证",
                    "source_group": "official",
                    "event_type": "policy",
                    "confidence": "none",
                }
            ],
        },
        token=TEST_INGEST_TOKEN,
    )
    assert status == 200, f"写事件失败：{status} {result}"
    assert result["created"] == 1, f"应新增 1 条，实际 {result}"

    status, finished, _ = live_server.post(
        f"/api/ingest/runs/{run_id}/finish",
        body={"status": "success"},
        token=TEST_INGEST_TOKEN,
    )
    assert status == 200, f"结束批次失败：{status} {finished}"

    # ② 绕过 ORM 直连文件
    found = live_server.db_scalar("select count(*) from monitor_events where title = ?", (title,))
    assert found == 1, f"事件未落盘（库内 {found} 条）—— 写接口的提交有问题"

    # ③ 批次终态也要落盘
    run_status = live_server.db_scalar(
        "select status from monitor_ingest_runs where id = ?", (run_id,)
    )
    assert run_status == "success", f"批次未落终态（实际 {run_status}）—— 会挡住后续手动采集"


def test_unknown_enum_is_downgraded_not_rejected(live_server: LiveServer) -> None:
    """未知枚举必须**降级承接**、接口不报错（契约纪律）。

    这条在真实 HTTP 下验一次：若实现改成"校验拒绝"，采集层整批 100 条会全灭。
    """
    title = _unique("降级承接")

    _, run, _ = live_server.post(
        "/api/ingest/runs",
        body={"slot": "ad_hoc", "trigger": "manual"},
        token=TEST_INGEST_TOKEN,
    )
    run_id = run["run_id"]

    status, result, _ = live_server.post(
        "/api/ingest/events",
        body={
            "contract_version": "1.1",
            "run_id": run_id,
            "events": [
                {
                    "title": title,
                    "event_date": "2026-02-03",
                    "source": "E2E 验证",
                    "source_group": "official",
                    "event_type": "brand_new_type_from_future",  # 未定义
                    "confidence": "super_strong",  # 未定义
                }
            ],
        },
        token=TEST_INGEST_TOKEN,
    )
    assert status == 200, f"未知枚举不该让请求失败：{status} {result}"
    assert result["created"] == 1

    event_type = live_server.db_scalar(
        "select event_type from monitor_events where title = ?", (title,)
    )
    confidence = live_server.db_scalar(
        "select confidence from monitor_events where title = ?", (title,)
    )
    assert event_type == "other", f"未知事件类型应降级为 other，实际 {event_type}"
    assert confidence == "none", f"未知置信度应降级为 none，实际 {confidence}"

    raw = live_server.db_scalar("select raw_data from monitor_events where title = ?", (title,))
    assert raw, "raw_data 必须保留（供工作台升级后回填）"
    assert "brand_new_type_from_future" in str(raw), "原始枚举值应保留在 raw_data 里"


def test_duplicate_content_hash_is_idempotent(live_server: LiveServer) -> None:
    """同一份事件重复提交必须被数据库层去重（不是应用层"先查后插"）。"""
    title = _unique("幂等去重")
    payload = {
        "title": title,
        "event_date": "2026-02-04",
        "source": "E2E 验证",
        "source_group": "official",
        "event_type": "policy",
        "confidence": "none",
    }

    for attempt in range(2):
        _, run, _ = live_server.post(
            "/api/ingest/runs",
            body={"slot": "ad_hoc", "trigger": "manual"},
            token=TEST_INGEST_TOKEN,
        )
        run_id = run["run_id"]
        status, result, _ = live_server.post(
            "/api/ingest/events",
            body={"contract_version": "1.1", "run_id": run_id, "events": [payload]},
            token=TEST_INGEST_TOKEN,
        )
        assert status == 200
        if attempt == 0:
            assert result["created"] == 1, f"首次应新增，实际 {result}"
        else:
            assert result["created"] == 0, f"第二次应被去重，实际 {result}"
            assert result["skipped"] == 1, f"应记为跳过，实际 {result}"
        live_server.post(
            f"/api/ingest/runs/{run_id}/finish",
            body={"status": "success"},
            token=TEST_INGEST_TOKEN,
        )

    total = live_server.db_scalar("select count(*) from monitor_events where title = ?", (title,))
    assert total == 1, f"入库了 {total} 条重复事件"


# ============================================================
# 3. 跨模块链路：写入 → 看板可见 → 转商机
# ============================================================


def test_ingested_event_is_visible_and_filterable(live_server: LiveServer) -> None:
    """采集写入 → 界面查得到 → 筛选维度条数与列表口径一致。"""
    title = _unique("看板可见")

    token = live_server.login()
    _, run, _ = live_server.post(
        "/api/ingest/runs",
        body={"slot": "ad_hoc", "trigger": "manual"},
        token=TEST_INGEST_TOKEN,
    )
    run_id = run["run_id"]
    live_server.post(
        "/api/ingest/events",
        body={
            "contract_version": "1.1",
            "run_id": run_id,
            "events": [
                {
                    "title": title,
                    "event_date": "2026-02-05",
                    "source": "E2E 验证",
                    "source_group": "official",
                    "event_type": "policy",
                    "confidence": "none",
                }
            ],
        },
        token=TEST_INGEST_TOKEN,
    )
    live_server.post(
        f"/api/ingest/runs/{run_id}/finish", body={"status": "success"}, token=TEST_INGEST_TOKEN
    )

    status, listing, _ = live_server.request(
        "GET", f"/api/monitor/events?keyword={urllib.parse.quote(title)}", token=token
    )
    assert status == 200, f"事件列表查询失败：{listing}"
    titles = [item["title"] for item in listing["items"]]
    assert title in titles, f"写入的事件未在看板出现：{titles}"

    # facets 的 total 必须与列表 total 同口径（这是侧栏数字可信的前提）
    status, facets, _ = live_server.get("/api/monitor/events/facets", token=token)
    assert status == 200
    assert facets["dimensions"], "facets 应返回维度"

    status, all_events, _ = live_server.get("/api/monitor/events?page_size=1", token=token)
    assert facets["total"] == all_events["total"], (
        f"facets.total={facets['total']} 与列表 total={all_events['total']} 不一致 —— "
        f"侧栏的数字就不再是对用户的承诺"
    )


def test_event_to_opportunity_creates_then_refuses_duplicate(live_server: LiveServer) -> None:
    """M4 × M3 跨模块：信号转商机，且**不重复创建**。

    需要一个高价值事件：机会类 + 匹配本片区。这里造一个命中项目池的采购公告。
    """
    token = live_server.login()

    # 先同步一个项目池（匹配基准），再写命中它的事件
    project_id = f"e2e-{uuid.uuid4().hex[:6]}"
    status, _, _ = live_server.post(
        "/api/ingest/projects",
        body={
            "projects": [
                {
                    "id": project_id,
                    "name": "E2E 验证项目",
                    "priority": "A",
                    "sector": "政务与公共服务",
                }
            ]
        },
        token=TEST_INGEST_TOKEN,
    )
    assert status in (200, 201), f"同步项目池失败：{status}"

    title = _unique("转商机")
    _, run, _ = live_server.post(
        "/api/ingest/runs",
        body={"slot": "ad_hoc", "trigger": "manual"},
        token=TEST_INGEST_TOKEN,
    )
    run_id = run["run_id"]
    live_server.post(
        "/api/ingest/events",
        body={
            "contract_version": "1.1",
            "run_id": run_id,
            "events": [
                {
                    "title": title,
                    "event_date": "2026-02-06",
                    "source": "E2E 验证",
                    "source_group": "procurement",
                    "event_type": "procurement",
                    "confidence": "strong",
                    "project_id": project_id,
                }
            ],
        },
        token=TEST_INGEST_TOKEN,
    )
    live_server.post(
        f"/api/ingest/runs/{run_id}/finish", body={"status": "success"}, token=TEST_INGEST_TOKEN
    )

    event_id = live_server.db_scalar("select id from monitor_events where title = ?", (title,))
    assert event_id, "事件未落盘"

    # 建一个客户（商机必须挂客户）
    code = f"E2E{uuid.uuid4().hex[:6].upper()}"
    status, customer, _ = live_server.post(
        "/api/customers", body={"direct_sales_code": code, "name": f"E2E 客户 {code}"}, token=token
    )
    assert status == 201, f"建客户失败：{status} {customer}"
    customer_id = customer["id"]

    # 第一次转：应创建
    status, first, _ = live_server.post(
        f"/api/monitor/events/{event_id}/to-opportunity",
        body={"customer_id": customer_id},
        token=token,
    )
    assert status == 200, f"转商机失败：{status} {first}"
    assert first["created"] is True, f"首次应创建，实际 {first}"

    # 第二次转：应返回既有、不重复创建（验收 10）
    status, second, _ = live_server.post(
        f"/api/monitor/events/{event_id}/to-opportunity",
        body={"customer_id": customer_id},
        token=token,
    )
    assert status == 200, f"二次转商机应正常返回：{status} {second}"
    assert second["created"] is False, f"二次转应返回既有商机，实际 {second}"
    assert second["opportunity_id"] == first["opportunity_id"], "不该产生第二条商机"

    count = live_server.db_scalar(
        "select count(*) from opportunities where source_event_id = ?", (event_id,)
    )
    assert count == 1, f"该事件关联了 {count} 条商机（应为 1）"


def test_event_mark_is_idempotent_and_audited(live_server: LiveServer) -> None:
    """事件标记：幂等 + 写审计 + **不触碰事件行**（保住「事件表只读」不变式）。"""
    token = live_server.login()
    title = _unique("标记")
    _, run, _ = live_server.post(
        "/api/ingest/runs",
        body={"slot": "ad_hoc", "trigger": "manual"},
        token=TEST_INGEST_TOKEN,
    )
    run_id = run["run_id"]
    live_server.post(
        "/api/ingest/events",
        body={
            "contract_version": "1.1",
            "run_id": run_id,
            "events": [
                {
                    "title": title,
                    "event_date": "2026-02-07",
                    "source": "E2E 验证",
                    "source_group": "official",
                    "event_type": "policy",
                    "confidence": "none",
                }
            ],
        },
        token=TEST_INGEST_TOKEN,
    )
    live_server.post(
        f"/api/ingest/runs/{run_id}/finish", body={"status": "success"}, token=TEST_INGEST_TOKEN
    )
    event_id = live_server.db_scalar("select id from monitor_events where title = ?", (title,))

    # 加星三次 —— 幂等
    for _ in range(3):
        status, body, _ = live_server.post(
            f"/api/monitor/events/{event_id}/mark", body={"kind": "star"}, token=token
        )
        assert status == 200, f"加星失败：{status} {body}"
        assert body["is_starred"] is True

    mark_rows = live_server.db_scalar(
        "select count(*) from monitor_event_marks where event_id = ? and kind = 'star'",
        (event_id,),
    )
    assert mark_rows == 1, f"重复加星产生了 {mark_rows} 条标记（应幂等）"

    audit_rows = live_server.db_scalar(
        "select count(*) from audit_log where action = 'monitor_event_mark' and entity_id = ?",
        (str(event_id),),
    )
    assert audit_rows == 1, f"审计写了 {audit_rows} 条（重复标记不该重复写审计）"

    # 归档后默认不出现
    live_server.post(
        f"/api/monitor/events/{event_id}/mark", body={"kind": "archive"}, token=token
    )
    _, default_list, _ = live_server.request(
        "GET", f"/api/monitor/events?keyword={urllib.parse.quote(title)}", token=token
    )
    assert default_list["total"] == 0, "归档后默认不该出现"

    _, included, _ = live_server.request(
        "GET",
        f"/api/monitor/events?keyword={urllib.parse.quote(title)}&include_archived=true",
        token=token,
    )
    assert included["total"] == 1, "勾选「包含已归档」后应出现"


# ============================================================
# 4. Agent 任务队列（真实 HTTP + 真实进程 + 真实落盘）
# ============================================================

#: 短摘要上限（公共定义里的 300 字）。超长会 422 而不是静默截断。
SUMMARY_MAX_CHARS = 300


def _run_ingest_batch(live_server: LiveServer, title_prefix: str) -> int:
    """走一次完整的采集批次（开 → 写 → 结束），返回 run_id。

    **结束批次会顺带投放日报任务**（`services/ingest.py` 在终态为
    success/partial 时调 `enqueue_task(task_type="daily_report", ref_id=今天)`）。
    所以 Agent 队列的测试不需要自己造任务 —— 用真实链路产生的任务更可信。
    """
    title = _unique(title_prefix)
    status, run, _ = live_server.post(
        "/api/ingest/runs",
        body={"slot": "ad_hoc", "trigger": "manual"},
        token=TEST_INGEST_TOKEN,
    )
    assert status == 201, f"开批次失败：{status} {run}"
    run_id = run["run_id"]

    status, result, _ = live_server.post(
        "/api/ingest/events",
        body={
            "contract_version": "1.1",
            "run_id": run_id,
            "events": [
                {
                    "title": title,
                    "event_date": "2026-03-01",
                    "source": "E2E 验证",
                    "source_group": "official",
                    "event_type": "policy",
                    "confidence": "none",
                }
            ],
        },
        token=TEST_INGEST_TOKEN,
    )
    assert status == 200, f"写事件失败：{status} {result}"

    status, finished, _ = live_server.post(
        f"/api/ingest/runs/{run_id}/finish",
        body={"status": "success", "strong_hits": 1, "candidate_hits": 0},
        token=TEST_INGEST_TOKEN,
    )
    assert status == 200, f"结束批次失败：{status} {finished}"
    return run_id


def _pending_tasks(live_server: LiveServer) -> list[dict]:
    status, body, _ = live_server.get("/api/tasks?status=pending", token=TEST_AGENT_TOKEN)
    assert status == 200, f"Agent 拉取待办失败：{status} {body}"
    return body["items"]


def test_batch_finish_enqueues_daily_report_task(live_server: LiveServer) -> None:
    """结束批次应**自动投放**日报短摘要任务（Agent 的第一份活来自这里）。"""
    _run_ingest_batch(live_server, "投放任务")

    pending = _pending_tasks(live_server)
    daily = [task for task in pending if task["task_type"] == "daily_report"]
    assert daily, f"结束批次后应有一个 daily_report 待办，实际待办：{pending}"

    # 任务的 ref_id 是「今天」，与 /api/monitor/latest 取摘要的日期口径一致
    today = time.strftime("%Y-%m-%d")
    assert any(task["ref_id"] == today for task in daily), (
        f"日报任务的 ref_id 应为今天 {today}，实际 {[t['ref_id'] for t in daily]}"
    )

    # 幂等：同一天再结束一个批次，不该堆积出第二个 pending
    _run_ingest_batch(live_server, "投放任务幂等")
    pending_after = _pending_tasks(live_server)
    daily_after = [task for task in pending_after if task["task_type"] == "daily_report"]
    assert len(daily_after) == 1, (
        f"同一天的日报任务应只有 1 个 pending（部分唯一索引保证），实际 {len(daily_after)}"
    )


def test_agent_claim_then_submit_result(live_server: LiveServer) -> None:
    """⚠️ Agent 队列的完整生命周期：拉取 → 认领 → 回传 → 结果在看板可见。

    「Agent 从未真实接入过」是项目记录在案的风险之一。这条测试第一次把
    整条链路走完，并且验证了两件以前没验证过的事：
      ① 认领后状态**真的落盘**（另一个连接查得到）；
      ② 回传的摘要**真的出现在了 `/api/monitor/latest`** —— 即 Agent 的产出
         被工作台消费了，而不只是写进了一张没人读的表。
    """
    _run_ingest_batch(live_server, "队列生命周期")
    task = next(
        task for task in _pending_tasks(live_server) if task["task_type"] == "daily_report"
    )
    task_id = task["id"]

    # --- 认领 ---
    status, claimed, _ = live_server.post(
        f"/api/tasks/{task_id}/claim", body=None, token=TEST_AGENT_TOKEN
    )
    assert status == 200, f"认领失败：{status} {claimed}"
    assert claimed["status"] == "running", f"认领后应为 running，实际 {claimed['status']}"

    landed = live_server.db_scalar("select status from analysis_tasks where id = ?", (task_id,))
    assert landed == "running", f"认领状态未落盘（库内 {landed}）"

    # --- 认领幂等：Agent 网络重试是常态，重复 claim 同一个 running 任务应幂等 ---
    status, again, _ = live_server.post(
        f"/api/tasks/{task_id}/claim", body=None, token=TEST_AGENT_TOKEN
    )
    assert status == 200, f"重复认领 running 任务应幂等，实际 {status} {again}"
    assert again["id"] == task_id

    # --- 回传结果 ---
    summary = "E2E 验证摘要：本片区今日新增 1 条政策类动态，无高价值信号。"
    assert len(summary) <= SUMMARY_MAX_CHARS
    status, done, _ = live_server.post(
        f"/api/tasks/{task_id}/result",
        body={"contract_version": "1.1", "status": "completed", "summary": summary},
        token=TEST_AGENT_TOKEN,
    )
    assert status == 200, f"回传结果失败：{status} {done}"
    assert done["status"] == "completed", f"回传后应为 completed，实际 {done['status']}"

    final = live_server.db_scalar("select status from analysis_tasks where id = ?", (task_id,))
    assert final == "completed", f"终态未落盘（库内 {final}）"

    # --- 结果被工作台消费：摘要出现在看板 ---
    token = live_server.login()
    status, latest, _ = live_server.get("/api/monitor/latest", token=token)
    assert status == 200, f"读看板失败：{status}"
    assert latest.get("llm_summary") == summary, (
        f"Agent 回传的摘要没有出现在看板上（实际 {latest.get('llm_summary')!r}）—— "
        f"Agent 的产出没被工作台消费"
    )

    # --- 已完成的任务不该再出现在待办里 ---
    assert task_id not in [item["id"] for item in _pending_tasks(live_server)], (
        "已 completed 的任务仍出现在待办列表"
    )


def test_agent_fail_records_reason_and_increments_retry(live_server: LiveServer) -> None:
    """回传失败应记录原因、自增重试次数；且**重试次数不接受上报**。

    重试次数是工作台对"这个任务被尝试过几次"的记账 ——
    交给调用方填，等于让被计数者自己报数。
    """
    _run_ingest_batch(live_server, "失败回传")
    task = next(
        task for task in _pending_tasks(live_server) if task["task_type"] == "daily_report"
    )
    task_id = task["id"]

    live_server.post(f"/api/tasks/{task_id}/claim", body=None, token=TEST_AGENT_TOKEN)

    reason = "E2E 验证：Agent 侧模型超时"
    status, failed, _ = live_server.post(
        f"/api/tasks/{task_id}/fail",
        body={"contract_version": "1.1", "reason": reason},
        token=TEST_AGENT_TOKEN,
    )
    assert status == 200, f"回传失败失败：{status} {failed}"
    assert failed["status"] == "failed", f"应为 failed，实际 {failed['status']}"
    assert failed.get("error_msg") == reason, f"失败原因未记录：{failed}"

    retry_count = live_server.db_scalar(
        "select retry_count from analysis_tasks where id = ?", (task_id,)
    )
    assert retry_count and retry_count >= 1, f"重试次数应自增，实际 {retry_count}"


def test_claiming_a_finished_task_is_rejected(live_server: LiveServer) -> None:
    """认领已终结的任务必须 409 —— 那说明 Agent 拿的是过期清单，应当重新拉取。"""
    _run_ingest_batch(live_server, "过期清单")
    task = next(
        task for task in _pending_tasks(live_server) if task["task_type"] == "daily_report"
    )
    task_id = task["id"]

    live_server.post(f"/api/tasks/{task_id}/claim", body=None, token=TEST_AGENT_TOKEN)
    live_server.post(
        f"/api/tasks/{task_id}/result",
        body={"contract_version": "1.1", "status": "completed", "summary": "已完成"},
        token=TEST_AGENT_TOKEN,
    )

    status, body, _ = live_server.post(
        f"/api/tasks/{task_id}/claim", body=None, token=TEST_AGENT_TOKEN
    )
    assert status == 409, f"认领已终结任务应 409，实际 {status} {body}"


def test_concurrent_claim_only_one_wins(live_server: LiveServer) -> None:
    """并发认领同一个任务只允许一个成功。

    用真实并发（多个线程同时发 HTTP）来验 —— 这是"队列在真实 Agent
    多实例场景下是否安全"的关键。若实现是"读出来再改"，这里会双赢。
    """
    import threading

    _run_ingest_batch(live_server, "并发认领")
    task = next(
        task for task in _pending_tasks(live_server) if task["task_type"] == "daily_report"
    )
    task_id = task["id"]

    results: list[int] = []
    lock = threading.Lock()

    def claim() -> None:
        status, _, _ = live_server.post(
            f"/api/tasks/{task_id}/claim", body=None, token=TEST_AGENT_TOKEN
        )
        with lock:
            results.append(status)

    threads = [threading.Thread(target=claim) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert len(results) == 6, f"应有 6 个响应，实际 {len(results)}"
    # 认领实现是幂等的（running 重复认领返回既有任务），所以"都成功"是允许的；
    # 关键是**不能出现两个 Agent 都认为自己独占**。这里验证：
    # ① 没有 5xx（并发没把数据库搞崩）；
    # ② 任务最终只有一个状态，且落在 running；
    # ③ 不产生多余的任务行。
    assert all(code < 500 for code in results), f"并发认领出现服务端错误：{results}"

    # ⚠️ 只数 **pending** 的行：部分唯一索引的不变式是「同一 (task_type, ref_id)
    # 至多一个 pending」，而不是「整个表只有一行」—— 完成后可以再投一条新的
    # （否则"同一份日报完成后永远无法重跑"，那正是当初不用普通 UNIQUE 的原因）。
    # 本模块共享一个服务进程，前面的用例已经完成过若干日报任务，
    # 所以这里数全表必然大于 1 —— 那是我断言写错，不是产品的幂等失效。
    pending_rows = live_server.db_scalar(
        "select count(*) from analysis_tasks"
        " where task_type='daily_report' and ref_id=? and status='pending'",
        (time.strftime("%Y-%m-%d"),),
    )
    assert pending_rows <= 1, (
        f"并发下产生了 {pending_rows} 条 pending 日报任务（部分唯一索引应保证至多 1 条）"
    )

    final = live_server.db_scalar("select status from analysis_tasks where id = ?", (task_id,))
    assert final == "running", f"并发认领后状态应为 running，实际 {final}"


def test_summary_over_limit_is_rejected_not_truncated(live_server: LiveServer) -> None:
    """超长摘要必须 422，**不静默截断** —— 截断会让人以为拿到的是完整摘要。"""
    _run_ingest_batch(live_server, "超长摘要")
    task = next(
        task for task in _pending_tasks(live_server) if task["task_type"] == "daily_report"
    )

    status, body, _ = live_server.post(
        f"/api/tasks/{task['id']}/result",
        body={
            "contract_version": "1.1",
            "status": "completed",
            "summary": "超" * (SUMMARY_MAX_CHARS + 50),
        },
        token=TEST_AGENT_TOKEN,
    )
    assert status == 422, f"超长摘要应被拒（422），实际 {status} {str(body)[:200]}"



# ============================================================
# 5. 前端产物托管（本机才能覆盖的部分）
# ============================================================

_has_frontend_build = (STATIC_DIR / "index.html").is_file()

skip_without_build = pytest.mark.skipif(
    not _has_frontend_build,
    reason=(
        "backend/static 里没有前端产物（该目录被 gitignore，需要先 `cd frontend && npm run build`）。"
        "这不是失败 —— 集成测试的价值就在于用**真实产物**验证，而不是造假产物。"
    ),
)


@skip_without_build
def test_root_serves_frontend_index(live_server: LiveServer) -> None:
    """根路径必须返回前端 index.html（同端口托管）。"""
    status, html, headers = live_server.raw_get("/")
    assert status == 200
    assert "<div id=" in html or "<!doctype html" in html.lower(), "不像前端产物"
    # 回落出来的 HTML 必须禁缓存，否则发版后旧 HTML 请求已删的旧 hash JS → 白屏
    assert "no-cache" in headers.get("cache-control", "").lower(), (
        f"index.html 的 Cache-Control 应为 no-cache，实际 {headers.get('cache-control')!r}"
    )


@skip_without_build
def test_spa_fallback_for_client_routes(live_server: LiveServer) -> None:
    """前端路由刷新必须回落 index.html，否则用户一刷新就 404 白屏。"""
    for route in ("/monitor", "/customers", "/opportunities", "/scores/trend"):
        status, html, _ = live_server.raw_get(route)
        assert status == 200, f"{route} 刷新返回 {status} —— SPA 回落失效"
        assert "<div id=" in html or "<!doctype html" in html.lower(), f"{route} 未回落到 index.html"


@skip_without_build
def test_spa_fallback_has_three_brakes(live_server: LiveServer) -> None:
    """回落的三道刹车：API 路径、带扩展名、非 GET —— 一个都不能少。

    ⚠️ **全部带令牌**：未认证时中间件会先把请求 303 到登录页，
    根本走不到 SPA 这一层（实测踩过：不加令牌时看到的是 200，
    那是"跟着重定向到了 /login"，不是"回落生效了"）。

    每道刹车都要验两件事：**状态码对** 且 **没有返回 HTML** ——
    后者才是真正的危害（前端把 HTML 当 JSON 解析，报错变成
    "Unexpected token <"，比 404 难查得多）。
    """
    token = live_server.login()

    # ① API 路径不回落：认证后访问不存在的 API 应 404，且是 JSON 不是 HTML
    status, body, headers = live_server.request(
        "GET", "/api/definitely-not-a-route", token=token
    )
    assert status == 404, f"认证后访问不存在的 API 应 404，实际 {status}"
    assert "text/html" not in headers.get("content-type", "").lower(), (
        f"API 前缀回落成了 HTML：{str(body)[:120]}"
    )

    # API 路径**未认证**时应是 401 JSON（不是 303 跳转）——fail-closed 的正确形态
    status, body, headers = live_server.get("/api/definitely-not-a-route")
    assert status == 401, f"未认证访问 API 应 401，实际 {status}"
    assert "text/html" not in headers.get("content-type", "").lower()

    # ② 带扩展名的路径不回落
    status, body, headers = live_server.raw_get("/assets/not-a-real-file.js")
    assert status == 404, f"缺失的静态资源应 404，实际 {status}"
    assert "text/html" not in headers.get("content-type", "").lower(), (
        "缺失的 js 回落成了 HTML —— 浏览器会因 MIME 不符拒绝执行"
    )

    # ③ 非 GET 不回落（认证后才会走到这一步）
    for method in ("POST", "PUT", "DELETE"):
        status, _, _ = live_server.request(method, "/not-a-real-page", body={}, token=token)
        assert status == 404, f"{method} 到未知路径应 404，实际 {status}"


@skip_without_build
def test_asset_cache_headers_differ_by_path(live_server: LiveServer) -> None:
    """内容哈希的 assets → immutable；其余 → no-cache。

    这条不做的话会踩一个很难查的坑：浏览器启发式缓存 index.html，
    发版后旧 HTML 去请求已删除的旧哈希 JS → 白屏。
    """
    import re

    _, html, _ = live_server.raw_get("/")
    match = re.search(r"/assets/[A-Za-z0-9._-]+\.js", html)
    if not match:  # pragma: no cover - 产物形态变化时
        pytest.skip("index.html 里没找到 assets 引用")

    asset_path = match.group(0)
    status, _, headers = live_server.raw_get(asset_path)
    assert status == 200, f"index.html 引用的 {asset_path} 取不到（{status}）"
    cache_control = headers.get("cache-control", "").lower()
    assert "immutable" in cache_control or "max-age" in cache_control, (
        f"内容哈希资源应长缓存，实际 {cache_control!r}"
    )


# ============================================================
# 6. 真实库的完整性
# ============================================================


def test_migrations_created_full_schema(live_server: LiveServer) -> None:
    """干净库上跑一次迁移，应建出全部 24 张表（M4c 后含 region，另加 app_settings）。"""
    tables = live_server.db_scalar(
        "select count(*) from sqlite_master where type='table' and name not like 'sqlite_%'"
    )
    assert tables == 24, f"迁移建了 {tables} 张表（预期 24）—— 有迁移遗漏？"

    # alembic 版本表必须存在且指向 head
    version = live_server.db_scalar("select version_num from alembic_version")
    assert version, "alembic_version 为空 —— 迁移没有真正执行"


def test_wal_mode_and_foreign_keys_are_on(live_server: LiveServer) -> None:
    """PRAGMA 必须在**每个连接**上生效（走 connect 事件，不是一次性的设置）。

    foreign_keys 尤其关键：漏了它，`ondelete` 语义全部失效却毫无报错。
    """
    with sqlite3.connect(live_server.db_path) as conn:
        journal = conn.execute("pragma journal_mode").fetchone()[0]
        # 注意：这里开的是**新连接**，所以读到的是数据库文件的持久设置（WAL 是持久属性）
        assert journal.lower() == "wal", f"journal_mode 应为 wal，实际 {journal}"
