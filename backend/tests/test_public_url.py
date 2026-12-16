"""对外地址：默认自动推断 + 界面可覆盖。

口径（见 `services/settings.py`）：**库里有值 > 请求上下文自动推断**；
`.env` 的 `WORKBENCH_PUBLIC_URL` 仅作**首启种子**。

这里覆盖三类风险：
1. 优先级是否正确（无覆盖走推断、有覆盖走库值、清除后回到推断）；
2. 输入校验（非法协议被拒、空值 = 清除覆盖）；
3. **反代头**是否真的能让推断出 `https` —— 这是"容器里 uvicorn 没开
   `--proxy-headers` 时 https 恒被推断成 http"那个真实缺陷的守卫。
"""

from __future__ import annotations

import pytest

from app.config import settings
from app.models import AppSettings
from app.services import settings as settings_service
from tests.conftest import TEST_PASSWORD


# ============================================================
# 优先级：无覆盖 → 推断；有覆盖 → 库值
# ============================================================


def test_get_infers_from_request_when_no_override(api) -> None:
    """无覆盖时从请求上下文推断，来源标 inferred。"""
    resp = api.get("/api/settings/public-url")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["override"] is None
    assert body["source"] == "inferred"
    assert body["effective"] == "http://testserver"


def test_put_then_get_prefers_db_override(api) -> None:
    """库里有值 > 自动推断：PUT 后再 GET 一律走库值。"""
    put = api.put("/api/settings/public-url", json={"public_url": "https://wb.example.com"})
    assert put.status_code == 200, put.text
    assert put.json() == {
        "override": "https://wb.example.com",
        "effective": "https://wb.example.com",
        "source": "db",
    }

    body = api.get("/api/settings/public-url").json()
    assert body["override"] == "https://wb.example.com"
    assert body["effective"] == "https://wb.example.com"
    assert body["source"] == "db"


def test_put_strips_trailing_slash(api) -> None:
    """归一化：尾斜杠去掉，避免拼出 `.../api/...` 之外的双斜杠地址。"""
    body = api.put(
        "/api/settings/public-url", json={"public_url": "https://wb.example.com/"}
    ).json()
    assert body["override"] == "https://wb.example.com"


# ============================================================
# 清除覆盖 → 回到自动推断
# ============================================================


def test_put_null_clears_override(api) -> None:
    api.put("/api/settings/public-url", json={"public_url": "https://wb.example.com"})
    body = api.put("/api/settings/public-url", json={"public_url": None}).json()
    assert body == {
        "override": None,
        "effective": "http://testserver",
        "source": "inferred",
    }


def test_put_blank_string_clears_override(api) -> None:
    api.put("/api/settings/public-url", json={"public_url": "https://wb.example.com"})
    body = api.put("/api/settings/public-url", json={"public_url": "   "}).json()
    assert body["override"] is None
    assert body["source"] == "inferred"


# ============================================================
# 校验
# ============================================================


@pytest.mark.parametrize(
    "bad",
    [
        "example.com",  # 缺协议头
        "ftp://example.com",  # 协议不被接受
        "http://",  # 只有协议头
        "https:///",  # 去尾斜杠后退化成 https:
    ],
)
def test_put_rejects_invalid_public_url(api, bad: str) -> None:
    resp = api.put("/api/settings/public-url", json={"public_url": bad})
    assert resp.status_code == 400, resp.text
    assert resp.json().get("field") == "public_url"


def test_put_missing_field_is_422(api) -> None:
    """不传字段是调用错误，而不是"顺手清掉覆盖" —— 清除必须显式（null / 空串）。"""
    assert api.put("/api/settings/public-url", json={}).status_code == 422


def test_get_requires_auth(client) -> None:
    assert client.get("/api/settings/public-url").status_code == 401


# ============================================================
# 写操作记审计
# ============================================================


def test_put_writes_audit(api, audit_reader) -> None:
    api.put("/api/settings/public-url", json={"public_url": "https://wb.example.com"})
    rows = [r for r in audit_reader() if r["entity_type"] == "app_settings"]
    assert rows, "设置对外地址必须留下审计记录"
    assert rows[-1]["action"] == "app_settings_update"
    assert rows[-1]["entity_id"] == "1"
    assert rows[-1]["after"] == {"public_url": "https://wb.example.com"}


# ============================================================
# 消费方：契约地址随覆盖值变化
# ============================================================


def test_contract_uses_db_override(api) -> None:
    """`GET /api/monitor/contract` 生成的地址必须用库内覆盖值（单一来源接线验证）。"""
    api.put("/api/settings/public-url", json={"public_url": "https://wb.example.com"})
    body = api.get("/api/monitor/contract").json()
    assert body["docs"]["contract"] == "https://wb.example.com/api/ingest/contract"
    assert body["docs"]["projects"] == "https://wb.example.com/api/ingest/projects"
    assert "https://wb.example.com/api/ingest/runs" in body["agent_prompt"]


# ============================================================
# 反代头：让 https 推断成立（uvicorn --proxy-headers 的行为等价物）
# ============================================================


def test_forwarded_proto_yields_https_inference(app_engine) -> None:
    """带 `X-Forwarded-Proto: https` 时，推断结果应为 https（反代终止 TLS 的场景）。

    直接套一层 uvicorn 的 `ProxyHeadersMiddleware`（等价于 CMD 里的
    `--proxy-headers --forwarded-allow-ips 127.0.0.1,::1`）：不套它时 `request.base_url`
    的协议恒为容器内见到的明文 `http`。

    ⚠️ 这里靠 `Host` 头给出主机名，而**不是** `X-Forwarded-Host` ——
    uvicorn 0.52 的 ProxyHeadersMiddleware 只采纳 `X-Forwarded-Proto` /
    `X-Forwarded-For`，**不处理 `X-Forwarded-Host`**。反代需保留原始
    `Host`（nginx 默认 `proxy_set_header Host $host`）。
    """
    from fastapi.testclient import TestClient
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    from app.main import app

    wrapped = ProxyHeadersMiddleware(app, trusted_hosts="*")
    with TestClient(wrapped, base_url="http://internal:8000") as c:
        token = c.post("/api/auth/login", json={"password": TEST_PASSWORD}).json()["access_token"]
        resp = c.get(
            "/api/settings/public-url",
            headers={
                "Authorization": f"Bearer {token}",
                "Host": "wb.example.com",
                "X-Forwarded-Proto": "https",
            },
        )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["source"] == "inferred"
    assert body["effective"] == "https://wb.example.com"


# ============================================================
# 首启种子（env → 库，仅一次）
# ============================================================


def test_seed_writes_env_value_on_first_boot(db, monkeypatch) -> None:
    monkeypatch.setattr(settings, "workbench_public_url", "http://192.0.2.10:8000/")

    assert settings_service.seed_public_url_from_env(db) is True

    row = db.get(AppSettings, 1)
    assert row is not None and row.public_url == "http://192.0.2.10:8000"
    assert settings_service.effective_public_url(db) == ("http://192.0.2.10:8000", "db")


def test_seed_does_not_resurrect_after_manual_clear(db, monkeypatch) -> None:
    """用户主动清除覆盖后（行存在、值为 None），重启不应把 env 再种回来。"""
    db.add(AppSettings(id=1, public_url=None))
    db.commit()

    monkeypatch.setattr(settings, "workbench_public_url", "http://seed.example.com")

    assert settings_service.seed_public_url_from_env(db) is False
    assert db.get(AppSettings, 1).public_url is None


def test_seed_skips_empty_env(db, monkeypatch) -> None:
    monkeypatch.setattr(settings, "workbench_public_url", "   ")
    assert settings_service.seed_public_url_from_env(db) is False
    assert db.get(AppSettings, 1) is None


def test_seed_skips_invalid_env(db, monkeypatch) -> None:
    monkeypatch.setattr(settings, "workbench_public_url", "not-a-url")
    assert settings_service.seed_public_url_from_env(db) is False
    assert db.get(AppSettings, 1) is None
