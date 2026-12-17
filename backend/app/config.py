"""配置管理。

设计原则（PROJECT_SPEC §1.4）：配置项与代码分离，全部经环境变量注入，
代码中不出现任何硬编码凭据或路径。

凭据清单（见 PRD m1-auth §2）：
    AUTH_PASSWORD_HASH  用户统一口令的 bcrypt 哈希（必填，缺失则拒绝启动）
    INGEST_TOKEN        爬取层服务令牌
    AGENT_TOKEN         Agent 服务令牌

口令轮换：修改 AUTH_PASSWORD_HASH 并重启 —— 会话签名密钥由该哈希派生，
因此旧会话凭据会自动失效（满足 m1-auth 验收标准 7）。
"""

from __future__ import annotations

import hashlib
import os
from datetime import timedelta
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# --- 路径基准 ---
BACKEND_DIR = Path(__file__).resolve().parent.parent  # backend/
REPO_DIR = BACKEND_DIR.parent  # 仓库根
DATA_DIR = BACKEND_DIR / "data"  # SQLite 数据文件（.gitignore 已排除任意层级 data/）
SEEDS_DIR = BACKEND_DIR / "seeds"  # 种子数据（合成，随仓库发布）
STATIC_DIR = BACKEND_DIR / "static"  # 前端构建产物注入点
REGION_DIR = BACKEND_DIR / "region"  # 区域 profile 默认位置（可被 REGION_PROFILE_DIR 覆盖）


def resolve_sqlite_database_path(database_url: str) -> Path | None:
    """从 `DATABASE_URL` 解析**文件型** SQLite 库的文件路径。

    内存库（`:memory:` / `sqlite://`）、非 SQLite 方言、空串一律返回 None ——
    调用方据此给出"这不是可备份的库"的可读提示，而不是瞎猜一个路径。

    刻意不用 SQLAlchemy 的 `make_url`：config 是依赖链最底一层，
    备份脚本与配置属性都要用它，手写解析最省事且没有额外导入负担。
    """
    url = (database_url or "").strip()
    if not url or "://" not in url:
        return None

    marker = "sqlite:///"
    if marker in url:
        rest = url.split(marker, 1)[1]
    elif url.startswith("sqlite://"):
        # 形如 `sqlite://` / `sqlite://:memory:` 的相对/内存写法
        rest = url[len("sqlite://") :]
    else:
        return None

    # 去掉 `?mode=ro` 之类的查询串；空串与内存库都不是文件
    rest = rest.split("?", 1)[0]
    if not rest or rest == ":memory:" or rest.startswith("file::memory:"):
        return None
    return Path(rest)


class Settings(BaseSettings):
    """全部运行时配置。环境变量名大小写不敏感。"""

    model_config = SettingsConfigDict(
        env_file=(REPO_DIR / "contracts.local.env", REPO_DIR / ".env", BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- 应用 ---
    app_name: str = "政企客户经营工作台"
    app_version: str = "0.25.0"  # 与 frontend/package.json 的 version 必须一致（有测试守卫，见 D131）
    environment: str = "development"  # development / production
    log_level: str = "INFO"
    region_name: str = "示范新区"  # 开源通用化：换片区只改这里与 region profile

    contract_org_prefixes: tuple[str, ...] = ('星海市示范新区', '示范新区', '南岭省', '星海市', '南岭')

    @field_validator("contract_org_prefixes")
    @classmethod
    def validated_prefixes(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(values) > 128 or any(not v or len(v) > 64 or not v.isalnum() for v in values):
            raise ValueError("机构前缀必须是 1 至 64 个汉字、字母或数字")
        return tuple(sorted(set(values), key=lambda s: (-len(s), s)))

    # --- 认证（PRD m1-auth） ---
    auth_password_hash: str = Field(
        default="",
        description="用户统一口令的 bcrypt 哈希；为空时服务拒绝启动",
    )
    session_ttl_days: int = 7
    login_rate_limit_window_seconds: int = 300
    login_rate_limit_max_failures: int = 10
    ingest_token: str = ""
    agent_token: str = ""

    # --- 数据层 ---
    database_url: str = ""
    sqlite_busy_timeout_ms: int = 5000

    # --- 调度（工作台自给自足的核心） ---
    scheduler_enabled: bool = True
    reminder_scan_hour: int = 8  # 每日扫描提醒的时刻（本地时区）
    reminder_scan_minute: int = 0
    # M6 到期扫描（m6 §4）：默认与提醒扫描同刻；独立配置便于错峰
    renewal_scan_hour: int = 8
    renewal_scan_minute: int = 0

    # --- 数据库备份（PRD system-overview §6：每日自动，保留最近 14 份） ---
    # 用 SQLite 在线备份 API（Connection.backup）快照，WAL 运行中亦安全。
    # 默认凌晨 03:30：与 08:00 的提醒 / 到期扫描错开，避开日间读写高峰。
    backup_hour: int = 3
    backup_minute: int = 30
    backup_keep: int = 14  # 保留最近 N 份，超出的旧备份由脚本清理
    backup_dir: str = Field(
        default="",
        description=(
            "备份目录（容器内建议 /data/backups，随数据卷持久化、便于 docker cp 取走）。"
            "留空则默认与数据库**同目录下的 backups/**：本机即 backend/data/backups，"
            "容器内 DATABASE_URL=/data/workbench.db 时即 /data/backups。"
        ),
    )

    # --- M4 采集执行入口 ---
    pipeline_trigger_url: str = Field(
        default="",
        description=(
            "采集执行入口 URL。按 PROJECT_SPEC §3.1「准点归 NAS」，"
            "采集由 NAS 起容器执行，工作台只负责发号与收数。"
            "留空表示本机未接采集执行器：手动采集会明确回 503，而不是假装已触发。"
        ),
    )
    region_profile_dir: str = Field(
        default="",
        description=(
            "区域 profile 目录（含 projects.seed.json）。留空则用 backend/region/。"
            "开源通用化的关键外置点：换片区只替换该目录，不改代码（D21）。"
        ),
    )

    # --- 工作台侧保守兜底匹配（ADR-008/D79 的刻意例外） ---
    # 背景：匹配归采集侧做（ADR-008），但采集侧漏配时事件会永久「未归类」且无告警。
    # 这里加一层**只补空、绝不覆盖**的确定性兜底（services/event_match.py）。
    # 默认开启；关掉即完全不跑（连锚点预加载都不做）。
    auto_match_unmatched: bool = Field(
        default=True,
        description=(
            "是否对采集侧未匹配项目（project_id 为空）的事件启用工作台兜底匹配。"
            "默认 true；设为 false 则写入路径完全不跑兜底。"
        ),
    )
    auto_match_min_score: int = Field(
        default=10,
        description=(
            "兜底匹配的最低总分（复用采集契约口径：别名×3/地理×2/主体×1/标题别名×1）。"
            "默认 10 —— 需两三独立信号叠加。**不从宽**：误关联比不关联更难发现。"
        ),
    )
    auto_match_min_margin: int = Field(
        default=3,
        description=(
            "兜底匹配要求第一名领先第二名的最小分差。默认 3 —— 领先不足即视为模棱两可，"
            "宁可不匹配（留「未归类」），也不赌一个。"
        ),
    )
    workbench_public_url: str = Field(
        default="",
        description=(
            "工作台对外地址的**仅首启种子**；对外地址在系统设置里维护。"
            "首次初始化（app_settings 表内无行）时把本值写入库；此后一律以"
            "库内值 / 请求上下文推断为准（库值 > 推断），改本项不再影响已初始化的实例。"
            "留空则不写入种子，直接按请求上下文推断。"
            "为什么要有种子：浏览器用 localhost 打开看板时，推断出的地址是"
            "http://localhost:8000，而采集器通常跑在**另一台机器**上连不上它 —— "
            "把采集器指向一个连不上的地址，是「照抄提示词却失败」的典型成因。"
        ),
    )

    # --- 派生配置 ---
    @property
    def resolved_database_url(self) -> str:
        """未显式配置时，落到 backend/data/workbench.db。"""
        if self.database_url:
            return self.database_url
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{(DATA_DIR / 'workbench.db').as_posix()}"

    @property
    def session_ttl(self) -> timedelta:
        return timedelta(days=self.session_ttl_days)

    @property
    def resolved_backup_dir(self) -> Path:
        """备份目录。

        默认**与数据库同目录下的 `backups/`**，而不是写死 `backend/data/backups`：
        生产容器的库在 `/data/workbench.db`，备份自然落在随卷持久化的 `/data/backups`，
        既能被宿主取走（`docker cp`），也不会因镜像重建而丢；
        本机开发则落到 `backend/data/backups`。用 `BACKUP_DIR` 可显式覆盖。
        """
        configured = self.backup_dir.strip()
        if configured:
            return Path(configured)
        db_path = resolve_sqlite_database_path(self.resolved_database_url)
        if db_path is not None:
            return db_path.parent / "backups"
        return DATA_DIR / "backups"

    @property
    def resolved_region_profile_dir(self) -> Path:
        """区域 profile 目录。

        刻意**不放在 `seeds/` 下**：种子数据（`seeds/`）是"演示用的合成客户与走访"，
        区域 profile 是"本片区真实生效的项目池与来源白名单"，两者的生命周期与
        保密级别都不同 —— 部署方会替换 profile 但保留演示数据用于试用。

        也刻意**不读采集层目录**（PROJECT_SPEC §3.3 写作 `pipeline/config/region/`）：
        §2.7 要求两进程零文件共享，工作台自给自足（D18）意味着它必须能独立起跑，
        因此 profile 是"双方各自配置指向同一份"，而不是"工作台去读采集层的目录"。
        运行时的一致性由 `POST /api/ingest/projects` 契约保证。
        """
        if self.region_profile_dir:
            return Path(self.region_profile_dir)
        return REGION_DIR

    @property
    def resolved_projects_seed_file(self) -> Path:
        return self.resolved_region_profile_dir / "projects.seed.json"

    @property
    def session_secret(self) -> str:
        """会话签名密钥 —— 由口令哈希派生。

        这是「改口令即让全部会话失效」的实现要点：密钥依赖 AUTH_PASSWORD_HASH，
        口令一换，历史签发的 Token 全部验签失败。
        """
        material = f"{self.auth_password_hash}::{self.app_name}::session-v1"
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    @property
    def is_production(self) -> bool:
        return self.environment.lower() in {"production", "prod"}

    def validate_runtime(self) -> None:
        """启动自检。缺失关键凭据时抛出异常，拒绝启动（m1-auth 异常场景表）。"""
        problems: list[str] = []

        if not self.auth_password_hash.strip():
            problems.append(
                "AUTH_PASSWORD_HASH 未配置，拒绝启动。"
                "生成方式：python -m app.scripts.hash_password <你的口令>"
            )
        elif not self.auth_password_hash.startswith("$2"):
            problems.append(
                "AUTH_PASSWORD_HASH 不是合法的 bcrypt 哈希（应以 $2b$ 开头）。"
                "请用 python -m app.scripts.hash_password 重新生成，不要填明文口令。"
            )

        if self.is_production:
            if not self.ingest_token.strip():
                problems.append("生产环境必须配置 INGEST_TOKEN（爬取层调用凭据）")
            if not self.agent_token.strip():
                problems.append("生产环境必须配置 AGENT_TOKEN（Agent 调用凭据）")
            if self.ingest_token and self.ingest_token == self.auth_password_hash:
                problems.append("INGEST_TOKEN 不得与用户口令相同（双轨隔离要求）")

        if problems:
            raise RuntimeError("配置校验失败：\n  - " + "\n  - ".join(problems))

    @property
    def cors_origins(self) -> list[str]:
        """开发环境放开 Vite dev server；生产同源部署无需 CORS。"""
        if self.is_production:
            return []
        return ["http://localhost:5173", "http://127.0.0.1:5173"]


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
