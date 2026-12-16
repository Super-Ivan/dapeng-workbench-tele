"""工作台级设置的读写（目前两项：对外地址、新手引导「已看过」标记）。

## 对外地址的唯一口径

    「库里有值」 > 「请求上下文自动推断」

- **库里有值**（`app_settings.public_url` 非空）→ 用它，`source="db"`。
  值是界面/接口维护的，代表"人明确指定过对外地址"，优先级最高。
- **库里无值** → 从请求上下文推断 `str(request.base_url).rstrip("/")`，
  `source="inferred"`。这条路径**依赖 uvicorn 的 proxy headers**：
  反代终止 TLS 后，若不信任 `X-Forwarded-Proto`，推断出的协议是 `http` 而非 `https`
  （见 `deploy/Dockerfile` 的 CMD）。

`.env` 的 `WORKBENCH_PUBLIC_URL` **不再优先**，退化为**仅首启种子**：
首次初始化（表内无行）时写入库，之后一律以库/推断为准（见 `seed_public_url_from_env`）。

## 为什么把这里做成"单一来源函数"

原先地址取值散落在路由里（`routers/monitor.py` 的 `settings.workbench_public_url or
request.base_url`），一旦出现第二处调用就必须复制这段优先级逻辑。
`effective_public_url` 是**唯一**的解析入口，调用方只管拿 `(url, source)`。
"""

from __future__ import annotations

import logging

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.errors import BusinessError
from app.models.mixins import now
from app.models.settings import AppSettings
from app.schemas.settings import OnboardingStateOut, PublicUrlOut, PublicUrlSource
from app.services.audit import record_audit

logger = logging.getLogger(__name__)

#: 单行表固定主键（与 models.AppSettings / 迁移一致）
_SINGLETON_ID = 1

_ALLOWED_SCHEMES = ("http://", "https://")


def _row(db: Session) -> AppSettings | None:
    return db.execute(select(AppSettings).where(AppSettings.id == _SINGLETON_ID)).scalars().first()


def get_override(db: Session) -> str | None:
    """当前库内覆盖值；无覆盖返回 None。"""
    row = _row(db)
    return row.public_url if row is not None else None


def effective_public_url(
    db: Session, request: Request | None = None
) -> tuple[str, PublicUrlSource]:
    """解析最终生效的对外地址，返回 `(url, source)`。

    `source` 取值：`"db"`（库内覆盖） / `"inferred"`（请求上下文推断）。
    无 `request` 且无覆盖时返回 `("", "inferred")` —— 调用方通常在请求上下文中，
    这是给脱离请求的测试/脚本用的兜底，不会拼出一个假地址。
    """
    override = get_override(db)
    if override:
        return override, "db"
    if request is not None:
        return str(request.base_url).rstrip("/"), "inferred"
    return "", "inferred"


def public_url_state(db: Session, request: Request | None = None) -> PublicUrlOut:
    """给接口用的聚合视图：覆盖值 + 最终生效值 + 来源。"""
    override = get_override(db)
    effective, source = effective_public_url(db, request)
    return PublicUrlOut(override=override, effective=effective, source=source)


def _normalize_public_url(value: str | None) -> str | None:
    """校验并归一化用户输入。空 → None（清除覆盖）；非空 → 去尾斜杠的 http(s) 地址。

    校验刻意宽松（只认协议头 + 去尾斜杠），不解析主机、不强制端口：
    局域网地址可能带端口，也可能就是一个内部主机名，工作台无权替部署方规定形状。
    """
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    # 先去掉尾斜杠再判协议：`https://example.com/` → `https://example.com`；
    # 而 `http://` 这种"只有协议头"的输入会退化成 `http:`，在下一步被拒。
    text = text.rstrip("/")
    if not text.startswith(_ALLOWED_SCHEMES):
        raise BusinessError(
            "对外地址必须以 http:// 或 https:// 开头",
            field="public_url",
        )
    if len(text) > 200:
        raise BusinessError("对外地址过长（最多 200 字符）", field="public_url")
    return text


def update_public_url(db: Session, value: str | None, *, actor: str = "user") -> None:
    """设置 / 清除对外地址覆盖。**传空或 None 表示清除覆盖**（回到自动推断）。

    写审计：`before` / `after` 各带 `public_url`，清除时 `after` 为 None。
    调用方（接口）随后用 `public_url_state` 取最终生效值（清除后要按请求上下文重算）。
    """
    normalized = _normalize_public_url(value)

    row = _row(db)
    before = row.public_url if row is not None else None

    if row is None:
        row = AppSettings(id=_SINGLETON_ID, public_url=normalized)
        db.add(row)
    else:
        row.public_url = normalized
    db.flush()

    record_audit(
        db=db,
        actor=actor,
        action="app_settings_update",
        entity_type="app_settings",
        entity_id=_SINGLETON_ID,
        before={"public_url": before},
        after={"public_url": normalized},
    )


def onboarding_state(db: Session) -> OnboardingStateOut:
    """新手引导「已看过」标记的当前状态（无行 / 未设置 → `seen_at=None`）。"""
    row = _row(db)
    seen_at = row.onboarding_seen_at if row is not None else None
    return OnboardingStateOut(seen_at=seen_at)


def update_onboarding_seen(db: Session, seen: bool, *, actor: str = "user") -> None:
    """设置 / 清除新手引导「已看过」标记。

    - `seen=True` → 写入**当前时间**（时间口径与项目其它时间戳一致，
      统一取 `app.models.mixins.now()`）。
    - `seen=False` → 置回 `None`，供「重新显示引导」使用。

    这个标记与 `public_url` 共享同一行，但**互不影响**：写这里只动
    `onboarding_seen_at` 一列，不改对外地址的取值口径。

    写审计：沿用 `public_url` 的既有 action（`app_settings_update`），
    `before` / `after` 各带 `onboarding_seen_at`，清除时为 None。
    """
    row = _row(db)
    before = row.onboarding_seen_at if row is not None else None
    after = now() if seen else None

    if row is None:
        # 从未看过且只是"清除"：清除是空操作，不必为它凭空建一行
        # （建行会让 `seed_public_url_from_env` 的存在性判据提前失效）。
        if seen:
            db.add(AppSettings(id=_SINGLETON_ID, onboarding_seen_at=after))
            db.flush()
    else:
        row.onboarding_seen_at = after
        db.flush()

    record_audit(
        db=db,
        actor=actor,
        action="app_settings_update",
        entity_type="app_settings",
        entity_id=_SINGLETON_ID,
        before={"onboarding_seen_at": before},
        after={"onboarding_seen_at": after},
    )


def seed_public_url_from_env(db: Session) -> bool:
    """首启种子：**仅当表内没有任何行**时，把 env 的 `WORKBENCH_PUBLIC_URL` 写入库。

    为什么只在"表内无行"时做，而不是"覆盖值为空"时：
    后者会在用户**主动清除覆盖**之后的每次重启又把它种回来 —— 清除动作形同虚设。
    因此判据是行的存在性：一旦有过设置行，env 就永远不再参与。

    返回是否真的写入。env 为空、行已存在、env 值非法时都不写入（非法值只记 warning，
    不因一个可选种子让服务起不来）。
    """
    env_value = (settings.workbench_public_url or "").strip()
    if not env_value:
        return False
    if _row(db) is not None:
        return False

    try:
        normalized = _normalize_public_url(env_value)
    except BusinessError as exc:
        logger.warning("WORKBENCH_PUBLIC_URL 不是合法地址，跳过首启种子：%s（%s）", env_value, exc.detail)
        return False

    db.add(AppSettings(id=_SINGLETON_ID, public_url=normalized))
    db.commit()
    logger.info("已用 WORKBENCH_PUBLIC_URL 写入对外地址首启种子：%s", normalized)
    return True
