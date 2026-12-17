"""测试夹具。

两个要点：

1. **环境变量必须在导入任何 app 模块之前设置**。`app.config.settings` 是导入期
   创建的模块级单例，数据库引擎、限流器也都随之定型 —— 等到 fixture 里再改就晚了。
   因此本文件顶部先做环境注入，然后才 import app。
2. **不碰 `backend/data/workbench.db`**，测试库放在临时目录，跑完即弃；
   也不依赖开发者的 `.env`（否则新人/CI 跑测试前还得先配口令）。
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator
from pathlib import Path

# --- 必须在 import app 之前 ---
TEST_PASSWORD = "test-password-12345"
#: 真实 bcrypt 哈希（rounds=4 加速测试；生产用默认 12 轮）
TEST_PASSWORD_HASH = "$2b$04$/QIZgM0DJb9fgzUIb0E9beUE36LsepIY1t9tTUAOArZc8ZJCBj56G"
TEST_INGEST_TOKEN = "test-ingest-token"
TEST_AGENT_TOKEN = "test-agent-token"

_TMP_DIR = Path(tempfile.mkdtemp(prefix="workbench-test-"))

os.environ["AUTH_PASSWORD_HASH"] = TEST_PASSWORD_HASH
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP_DIR / 'test.db').as_posix()}"
os.environ["INGEST_TOKEN"] = TEST_INGEST_TOKEN
os.environ["AGENT_TOKEN"] = TEST_AGENT_TOKEN
os.environ["ENVIRONMENT"] = "development"
os.environ["SCHEDULER_ENABLED"] = "false"
os.environ["CONTRACT_ORG_PREFIXES"] = '["星海市示范新区", "示范新区", "南岭省", "星海市", "南岭"]'
# 对外地址种子置空：导入期 config 会读仓库根 .env（若开发者本地填了
# WORKBENCH_PUBLIC_URL），会让"无覆盖 → 自动推断"的测试出现非预期覆盖值。
os.environ["WORKBENCH_PUBLIC_URL"] = ""
os.environ["LOGIN_RATE_LIMIT_WINDOW_SECONDS"] = "300"
os.environ["LOGIN_RATE_LIMIT_MAX_FAILURES"] = "10"

# --- 以下 import 依赖上面的环境变量 ---
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, event  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.models import Base  # noqa: E402,F401 —— 触发全部模型注册


# ============================================================
# 纯模型测试用：独立内存库
# ============================================================


@pytest.fixture
def db() -> Iterator[Session]:
    """内存库 + 全表建好 + PRAGMA 与生产一致。

    StaticPool 是必须的：内存 SQLite 每个连接是**独立的库**，
    不共用连接的话 `create_all` 建的表在下一个连接里就不见了。
    """
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_connection, _record):  # noqa: ANN001
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, future=True)
    session = factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


# ============================================================
# 接口测试用：真实应用 + 临时文件库
# ============================================================


@pytest.fixture
def app_engine() -> Iterator[object]:
    """应用自己的引擎所指的临时库，建表后交给测试。"""
    from app.database import engine

    Base.metadata.create_all(engine)
    try:
        yield engine
    finally:
        Base.metadata.drop_all(engine)


@pytest.fixture
def client(app_engine) -> Iterator[TestClient]:
    """带完整中间件栈与 lifespan 的测试客户端。"""
    from app.main import app
    from app.security import login_rate_limiter

    login_rate_limiter.clear()
    # with 块会执行 lifespan（启动自检 + 数据库探活），顺带覆盖启动路径
    with TestClient(app) as c:
        yield c
    login_rate_limiter.clear()


@pytest.fixture
def audit_reader(app_engine):
    """返回一个**函数**，调用时才去读审计表。

    刻意做成工厂而不是直接返回列表：fixture 在测试体执行**之前**就求值了，
    直接返回列表等于在请求发生前拍快照，永远是空的 —— 这是个很容易踩的坑。
    """

    def _read() -> list[dict]:
        from app.database import SessionLocal
        from app.models import AuditLog

        with SessionLocal() as db:
            rows = db.query(AuditLog).order_by(AuditLog.id).all()
            # 在会话内物化成 dict：返回 ORM 实例的话，会话关闭后访问属性会
            # 触发 DetachedInstanceError，测试会以莫名其妙的方式挂掉
            return [
                {
                    "actor": r.actor,
                    "action": r.action,
                    "entity_type": r.entity_type,
                    "entity_id": r.entity_id,
                    "after": r.after_json,
                }
                for r in rows
            ]

    return _read


# ============================================================
# M2：组织/板块种子 + 已登录客户端
# ============================================================

#: 初始 7 个板块（公共定义 §4），顺序即 sort_order
SEED_SECTORS = (
    "能源与能源贸易",
    "大健康·生物医药",
    "文旅升级",
    "海洋经济",
    "区重点引进",
    "低空经济",
    "政务与公共服务",
)


@pytest.fixture
def seed_org(app_engine) -> dict[str, object]:
    """建一个小组、两名经理、7 个板块。返回各种 id，便于测试直取。"""
    from app.database import SessionLocal
    from app.models import Group, Manager, Sector

    with SessionLocal() as db:
        group = Group(name="政企一组", sort_order=1)
        db.add(group)
        db.flush()
        managers = [
            Manager(name="张三", group_id=group.id, sort_order=1),
            Manager(name="李四", group_id=group.id, sort_order=2),
        ]
        db.add_all(managers)
        sectors = [
            Sector(name=name, sort_order=(index + 1) * 10)
            for index, name in enumerate(SEED_SECTORS)
        ]
        db.add_all(sectors)
        db.commit()
        return {
            "group_id": group.id,
            "manager_ids": [m.id for m in managers],
            "manager_names": [m.name for m in managers],
            "sector_ids": [s.id for s in sectors],
            "sector_names": list(SEED_SECTORS),
        }


@pytest.fixture
def api(client):
    """已登录的小客户端：`api.get/post/...` 自动带 Bearer 头。

    刻意走后端登录接口拿真凭据，而不是手搓一个 token —— 顺带覆盖登录链路，
    也保证认证相关的改动不会悄悄绕过这里。
    """

    class _Api:
        def __init__(self, test_client, headers):
            self._client = test_client
            self._headers = headers

        def request(self, method: str, url: str, **kwargs):
            headers = {**(kwargs.pop("headers", None) or {}), **self._headers}
            return self._client.request(method, url, headers=headers, **kwargs)

        def get(self, url, **kw):
            return self.request("GET", url, **kw)

        def post(self, url, **kw):
            return self.request("POST", url, **kw)

        def put(self, url, **kw):
            return self.request("PUT", url, **kw)

        def patch(self, url, **kw):
            return self.request("PATCH", url, **kw)

        def delete(self, url, **kw):
            return self.request("DELETE", url, **kw)

    resp = client.post("/api/auth/login", json={"password": TEST_PASSWORD})
    assert resp.status_code == 200, resp.text
    token = resp.json()["access_token"]
    return _Api(client, {"Authorization": f"Bearer {token}"})


@pytest.fixture
def db_session(app_engine):
    """直连应用的临时库，供测试直接造数据/断言（绕过接口时用）。"""
    from app.database import SessionLocal

    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
