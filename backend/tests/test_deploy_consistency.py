"""容器编排与镜像的**静态一致性**测试。

## 为什么需要这个文件

`deploy/` 下的容器产物在本机**从未真实运行过**（没有 Docker，且 WSL 被安全策略拦截）。
在没有运行环境的前提下，静态一致性检查是能提供的最强保证 —— 它不能证明"容器能起来"，
但能挡住那一类**必然会失败、且失败原因很难从日志里看出来**的配置错误。

本项目已经踩过其中的一个：两份 compose 都把数据卷挂在 `/data`、
`DATABASE_URL` 指向 `sqlite:////data/workbench.db`，而 Dockerfile 里**只创建了
`/app/backend/data`**。Docker 挂载 named volume 到容器内不存在的路径时，会以
`root:root` 创建它 —— 容器随后以 uid 10001 运行，连 SQLite 文件都建不出来，
`entrypoint.sh` 的 `alembic upgrade head` 立刻失败，容器停在"起不来"的状态。
这个错误在 `docker build` 阶段**完全看不出来**，只有真正 `up` 才会暴露。

## 检查的五条约定

1. **挂载点必须存在且可写** —— 每个非 root 服务挂载的容器路径，
   Dockerfile 必须 `mkdir -p` 且 `chown` 到运行用户。
2. **`DATABASE_URL` 必须落在被挂载/创建的目录内** —— 否则数据写进镜像层，容器一删就丢。
3. **`VOLUME` 声明必须与 compose 的挂载点一致** —— 不一致会平白多出孤儿匿名卷。
4. **`env_file` 要么存在、要么标 `required: false`** —— 缺失时 compose 会硬失败，
   而 `.env` 是被 gitignore 的，新 clone 的人一定会撞上。
5. **CMD 的反代信任范围必须收窄到环回** —— `--forwarded-allow-ips` 一旦被改回 `*`，
   任何能直连 8000 的客户端都能伪造 `X-Forwarded-For` 绕过登录限流（见 ADR-011）。
   这里把它钉死，避免收紧后被人无声改回。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml", reason="解析 compose 需要 PyYAML")

REPO_ROOT = Path(__file__).resolve().parents[2]
DEPLOY_DIR = REPO_ROOT / "deploy"
DOCKERFILE = DEPLOY_DIR / "Dockerfile"
COMPOSE_FILES = sorted(DEPLOY_DIR.glob("compose.*.yml"))

#: 应用的运行用户 uid（Dockerfile 里 `useradd --uid 10001`）
APP_UID = 10001


def _dockerfile_text() -> str:
    return DOCKERFILE.read_text(encoding="utf-8")


def _load_compose(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _services(compose: dict) -> dict:
    return compose.get("services") or {}


def _container_paths(service: dict) -> list[str]:
    """取出该服务挂载的所有**容器内路径**。

    支持 compose 的常见写法：
      `named-volume:/data`、`/host/path:/data`、`/host/path:/data:ro`

    切分方式是「按冒号切开，取最后一段；若末段是权限选项词则退一段」。
    这样 Windows 盘符（`C:/host:/data`）也能正确取到 `/data` —— 若按"第一段是源、
    第二段是目标"硬解，遇到盘符就会错位。
    """
    options = {"ro", "rw", "z", "Z", "cached", "delegated", "consistent"}
    paths: list[str] = []
    for entry in service.get("volumes") or []:
        if not isinstance(entry, str):
            continue
        parts = [part for part in entry.split(":") if part != ""]
        if parts and parts[-1] in options:
            parts = parts[:-1]
        if len(parts) >= 2 and parts[-1].startswith("/"):
            paths.append(parts[-1])
    return paths


def _mkdired_paths(dockerfile: str) -> list[str]:
    """从 Dockerfile 里提取所有 `mkdir -p` 出来的绝对路径。

    只关心 RUN 指令里的写法，形如 `mkdir -p /a /b`。
    """
    found: list[str] = []
    for match in re.finditer(r"mkdir\s+-p\s+([^\n&|;]+)", dockerfile):
        for token in match.group(1).split():
            token = token.strip().strip('"').strip("'")
            if token.startswith("/"):
                found.append(token)
    return found


def _chowned_paths(dockerfile: str) -> list[str]:
    """从 Dockerfile 里提取 `chown ... <path>` 的目标路径（可能多个）。"""
    found: list[str] = []
    for match in re.finditer(r"chown\s+(?:-\w+\s+)*[\w:.$]+\s+([^\n&|;]+)", dockerfile):
        for token in match.group(1).split():
            token = token.strip().strip('"').strip("'")
            if token.startswith("/"):
                found.append(token)
    return found


def _is_under(path: str, parent: str) -> bool:
    """`path` 是否等于 `parent` 或在其之下。"""
    path = path.rstrip("/")
    parent = parent.rstrip("/")
    return path == parent or path.startswith(parent + "/")


# ============================================================
# 约定 1：挂载点必须被创建且可写
# ============================================================


def _writable_mount_cases() -> list[tuple[str, str]]:
    """产出 (compose 文件名, 容器挂载路径)，只覆盖**非 root 运行**的服务。

    以 root 跑的服务（开发环境的 api 服务刻意 `user: root`）不受 uid 限制，
    不需要 Dockerfile 预先授权。
    """
    cases: list[tuple[str, str]] = []
    for compose_path in COMPOSE_FILES:
        compose = _load_compose(compose_path)
        for service_name, service in _services(compose).items():
            if not isinstance(service, dict):
                continue
            if str(service.get("user", "")).strip() == "root":
                continue
            for container_path in _container_paths(service):
                # 只关心"数据落点"这类需要写的目录；源码挂载只读也能跑
                if container_path.startswith(("/app/backend/app", "/app/backend/alembic", "/app")):
                    continue
                cases.append((f"{compose_path.name}:{service_name}", container_path))
    return cases


def test_there_is_at_least_one_writable_mount_to_check() -> None:
    """防止上面的过滤条件写得太宽，导致这组测试变成永远通过的空壳。"""
    cases = _writable_mount_cases()
    assert cases, "没有解析到任何需要授权的挂载点 —— 解析逻辑可能失效了，请检查"


@pytest.mark.parametrize("service_and_path", _writable_mount_cases() or [("none", "/none")])
def test_mount_point_is_created_and_owned(service_and_path: tuple[str, str]) -> None:
    """⚠️ 这条就是那个"容器起不来"的 bug 的守卫。

    Docker 挂载卷到容器内**不存在**的目录时，会以 root 创建它；
    容器以非 root 运行就写不进去。所以挂载点必须由 Dockerfile 预先
    创建并 chown 给运行用户。
    """
    service, container_path = service_and_path
    dockerfile = _dockerfile_text()

    created = _mkdired_paths(dockerfile)
    assert container_path in created, (
        f"{service} 挂载了 {container_path}，但 Dockerfile 没有 `mkdir -p {container_path}`。\n"
        f"Docker 会以 root:root 创建该目录，而容器以 uid {APP_UID} 运行 —— "
        f"SQLite 文件建不出来，entrypoint 的 alembic 会失败，容器停在起不来的状态。"
    )

    chowned = _chowned_paths(dockerfile)
    assert any(_is_under(container_path, parent) for parent in chowned), (
        f"{service} 挂载了 {container_path}，但 Dockerfile 的 chown 没有覆盖它。\n"
        f"已 chown 的路径：{chowned}"
    )


# ============================================================
# 约定 2：DATABASE_URL 必须落在卷内
# ============================================================


def _sqlite_container_dir(url: str) -> str | None:
    """从容器内的 SQLite URL 取出它所在目录（容器内绝对路径）。

    SQLAlchemy 的 URL 形状是 `dialect://<host>/<path>`，SQLite 下 host 恒为空，于是：
      `sqlite:///foo.db`          → 相对路径 `foo.db`（落点由 CWD 决定，返回 None）
      `sqlite:////data/wb.db`     → 绝对路径 `/data/wb.db` → 目录 `/data`

    用 `partition("/")` 丢掉 host 段再判断，比数斜杠个数可靠 ——
    「三个斜杠=相对、四个斜杠=绝对」这种记忆很容易写错一位。
    """
    prefix = "sqlite://"
    if not url.startswith(prefix):
        return None
    rest = url[len(prefix) :]
    _, _, path = rest.partition("/")
    if not path.startswith("/"):
        return None
    return path.rsplit("/", 1)[0] or "/"


def test_database_url_lives_inside_a_mount() -> None:
    """数据文件必须落在挂载的卷里，否则写进镜像层、容器一删就丢。"""
    dockerfile = _dockerfile_text()
    created = _mkdired_paths(dockerfile)

    checked = 0
    for compose_path in COMPOSE_FILES:
        compose = _load_compose(compose_path)
        for service_name, service in _services(compose).items():
            if not isinstance(service, dict):
                continue
            env = service.get("environment") or {}
            if not isinstance(env, dict):
                continue
            url = str(env.get("DATABASE_URL", ""))
            if not url:
                continue

            db_dir = _sqlite_container_dir(url)
            assert db_dir, f"{compose_path.name}:{service_name} 的 DATABASE_URL 解析失败：{url}"

            mounted = _container_paths(service)
            landings = mounted + created
            assert any(_is_under(db_dir, landing) for landing in landings), (
                f"{compose_path.name}:{service_name} 的 DATABASE_URL 指向 {db_dir}，"
                f"但它既没有被挂载也没有被创建。\n"
                f"挂载点：{mounted}\n已创建：{created}"
            )
            checked += 1

    assert checked, "没有任何 compose 服务声明 DATABASE_URL —— 检查逻辑可能失效"


# ============================================================
# 约定 3：VOLUME 声明与 compose 挂载点一致
# ============================================================


def _volume_directives(dockerfile: str) -> list[str]:
    found: list[str] = []
    for match in re.finditer(r"^\s*VOLUME\s+(\[.*?\]|\S.*)$", dockerfile, re.MULTILINE):
        raw = match.group(1)
        for token in re.findall(r'"([^"]+)"', raw) or raw.split():
            token = token.strip().strip('"').strip("'")
            if token.startswith("/"):
                found.append(token)
    return found


def test_volume_directive_matches_compose_mounts() -> None:
    """Dockerfile 的 VOLUME 必须与 compose 的数据卷挂载点一致。

    不一致的后果：`VOLUME ["/app/backend/data"]` 会在每次重建容器时留下一个
    **孤儿匿名卷**（真正要持久化的 `/data` 反倒没被声明）。
    """
    declared = _volume_directives(_dockerfile_text())
    assert declared, "Dockerfile 里没有 VOLUME 声明 —— 解析失败或声明被删掉了"

    mounted: set[str] = set()
    for compose_path in COMPOSE_FILES:
        for service in _services(_load_compose(compose_path)).values():
            if isinstance(service, dict):
                mounted |= set(_container_paths(service))

    for volume in declared:
        assert volume in mounted, (
            f"Dockerfile 声明了 VOLUME {volume}，但没有任何 compose 挂载它。\n"
            f"compose 里的挂载点：{sorted(mounted)}\n"
            f"这会产生孤儿匿名卷 —— 两处必须一致。"
        )


# ============================================================
# 约定 4：env_file 不能把自己变成硬阻塞
# ============================================================


def test_env_file_missing_is_tolerated() -> None:
    """`.env` 被 gitignore，新 clone 的仓库里一定不存在。

    若 compose 直接写 `env_file: ../.env` 而无 `required: false`，
    `docker compose up` 会在解析阶段硬失败 —— 而提示信息不会告诉用户
    「先 cp .env.example .env」。要么容忍缺失、要么把模板也提交。
    """
    problems: list[str] = []
    for compose_path in COMPOSE_FILES:
        compose = _load_compose(compose_path)
        for service_name, service in _services(compose).items():
            if not isinstance(service, dict):
                continue

            # 写法一：字符串列表（无 required 可声明）
            env_file = service.get("env_file")
            if isinstance(env_file, str):
                problems.append(
                    f"{compose_path.name}:{service_name} env_file 是字符串形式，"
                    f"无法声明 required: false（缺 .env 时 compose 会硬失败）"
                )
                continue

            entries = env_file or []
            for entry in entries:
                if isinstance(entry, str):
                    problems.append(
                        f"{compose_path.name}:{service_name} env_file 项 `{entry}` 是字符串形式，"
                        f"应写成 {{path: ..., required: false}}"
                    )
                elif isinstance(entry, dict):
                    path = entry.get("path")
                    required = entry.get("required", True)
                    target = (compose_path.parent / str(path)).resolve()
                    if required and not target.exists():
                        problems.append(
                            f"{compose_path.name}:{service_name} 要求 {path} 必须存在，"
                            f"但它不存在（.env 被 gitignore，新 clone 一定没有）"
                        )

    assert not problems, "env_file 配置会阻塞新用户：\n" + "\n".join(problems)


# ============================================================
# 约定 5：CMD 的反代信任范围必须收窄到环回
# ============================================================


def _dockerfile_cmd_argv(dockerfile: str) -> list[str]:
    """取出 Dockerfile 里 CMD 的 exec 形式（JSON 数组）argv。

    只认 exec 形式 `CMD ["a", "b"]`；shell 形式 `CMD a b` 返回空列表 —— 本仓
    刻意用 exec 形式（见 Dockerfile 注释：让信任范围在 CMD 里一眼可见）。
    """
    match = re.search(r"^\s*CMD\s+(\[.*\])\s*$", dockerfile, re.MULTILINE)
    if not match:
        return []
    try:
        argv = json.loads(match.group(1))
    except json.JSONDecodeError:
        return []
    return argv if isinstance(argv, list) else []


def _forwarded_allow_ips(argv: list[str]) -> str | None:
    """从 argv 里取 `--forwarded-allow-ips` 后面跟的值（取不到返回 None）。"""
    for index, token in enumerate(argv):
        if token == "--forwarded-allow-ips" and index + 1 < len(argv):
            return argv[index + 1]
    return None


def test_uvicorn_trusts_only_loopback_forwarded_headers() -> None:
    """CMD 的 `--forwarded-allow-ips` 必须是环回白名单，且不得出现 `*`。

    这是 ADR-011 / DEPLOY-GUIDE §11.6 的安全口径的**静态守卫**：`*` 表示信任
    **任何来源**的转发头，任何能直连 8000 的客户端都能伪报 `X-Forwarded-For`，
    而 uvicorn 采纳后会用它改写 `request.client` —— 登录限流正是按
    `request.client` 计数，伪造 XFF 即可绕过。这次从 `*` 收紧到环回是一次安全
    进步，本测试防止将来有人改回 `*` 而无人察觉。
    """
    argv = _dockerfile_cmd_argv(_dockerfile_text())
    assert argv, "没解析到 Dockerfile 的 CMD（exec 形式）—— 解析失败或 CMD 被删掉了"

    allow_ips = _forwarded_allow_ips(argv)
    assert allow_ips is not None, (
        "CMD 里没有 `--forwarded-allow-ips` —— uvicorn 的反代信任范围无从断言，"
        "请确认它仍是显式传参（见 Dockerfile 注释）"
    )
    assert allow_ips == "127.0.0.1,::1", (
        f"`--forwarded-allow-ips` 应为 `127.0.0.1,::1`（只信任环回来源），"
        f"实际为 {allow_ips!r}。见 ADR-011：取 `*` 会让直连客户端伪造 XFF 绕过登录限流。"
    )
    assert "*" not in allow_ips, (
        f"`--forwarded-allow-ips` 的值域里出现了 `*`（信任任何来源），实际为 {allow_ips!r}"
    )
