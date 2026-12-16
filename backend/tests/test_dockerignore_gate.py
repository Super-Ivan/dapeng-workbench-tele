"""`.dockerignore` 数据安全闸门测试。

**为什么值得单独一个测试文件**：`.dockerignore` 在本项目里不只是提速手段，
它是「真实政企数据不进镜像」的唯一防线（`原始参考资料/` 里的客户清单、
`backend/data/*.db`、`.env`）。而 Docker 的匹配语义很容易写错 ——
它用的是 Go `filepath.Match` 风格，**`*` 不跨 `/`**，
所以 `*.xlsx` 只排除根目录下的 xlsx，排除不到 `原始参考资料/客户清单/xxx.xlsx`。
本项目确实踩过这个坑：`*.csv` / `*.xlsx` / `data/` 三条原本都只覆盖根级，
而真实存在的目录是 `backend/data/`、真实表格在 `原始参考资料/` 下（深度 2），
即闸门当时是漏的。这类错误不会报错、不会被构建发现，只会在镜像被分发后暴露。

因此在测试里复刻 moby/patternmatcher 的算法，把「必须挡住」与「必须保留」
两份清单钉死，防止以后有人改这个文件时又把闸门改漏。

复刻依据（moby/patternmatcher）：
  * 模式编译为锚定正则，`*` → `[^/]*`，`**` → 可跨多级；
  * 匹配对象是文件路径本身**以及它的各级父目录**；
  * `!` 开头的例外在全部普通模式之后生效（后者优先）。
Docker 官方文档亦明确：`**/*.go` 排除所有层级的 .go，反证 `*.go` 只匹配根级。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCKERIGNORE = REPO_ROOT / ".dockerignore"

SEP = "/"


def _read_patterns(path: Path) -> list[str]:
    patterns: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        patterns.append(stripped)
    return patterns


def _compile_pattern(pattern: str) -> tuple[bool, re.Pattern[str]]:
    """把一条 .dockerignore 模式编译为 (是否例外, 正则)。"""
    exclusion = pattern.startswith("!")
    if exclusion:
        pattern = pattern[1:]
    # 等价于 filepath.Clean：去掉尾部斜杠、折叠重复斜杠、剥掉 "./"
    pattern = re.sub(r"/+", "/", pattern)
    pattern = pattern.rstrip("/") if pattern != "/" else pattern
    if pattern.startswith("./"):
        pattern = pattern[2:]

    reg = "^"
    i, n = 0, len(pattern)
    while i < n:
        ch = pattern[i]
        i += 1
        if ch == "*":
            if i < n and pattern[i] == "*":
                i += 1
                # `**/` 视作 `**`，把斜杠吃掉
                if i < n and pattern[i] == SEP:
                    i += 1
                if i >= n:
                    reg += ".*"
                else:
                    reg += "((.*" + re.escape(SEP) + ")|([^" + re.escape(SEP) + "]*))"
                    if pattern[i] != SEP:
                        reg += "[^" + re.escape(SEP) + "]*"
            else:
                reg += "[^" + re.escape(SEP) + "]*"
        elif ch == "?":
            reg += "[^" + re.escape(SEP) + "]"
        elif ch == ".":
            reg += r"\."
        else:
            reg += re.escape(ch)
    if len(reg) > 1:
        reg += "$"
    return exclusion, re.compile(reg)


_COMPILED = [_compile_pattern(p) for p in _read_patterns(DOCKERIGNORE)]


def is_ignored(rel_path: str) -> bool:
    """判断构建上下文内的相对路径是否会被 Docker 排除。"""
    rel_path = rel_path.replace("\\", "/")
    parent = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    parents: list[str] = []
    if parent:
        parts = parent.split("/")
        parents = ["/".join(parts[: i + 1]) for i in range(len(parts))]

    matched = False
    for exclusion, rx in _COMPILED:
        # 与 moby 一致：普通模式先跑，例外模式后跑
        if exclusion != matched:
            continue
        hit = bool(rx.match(rel_path)) or any(rx.match(p) for p in parents)
        if hit:
            matched = not exclusion
    return matched


# ============================================================
# 必须被挡住的：真实数据、凭据、运行期产物
# ============================================================

MUST_EXCLUDE = [
    # 真实政企客户数据（深度 2，正是当年漏掉的那批）
    "原始参考资料/客户清单/客户清单.xlsx",
    "原始参考资料/客户经理积分跟进/积分赛模板.xlsx",
    "原始参考资料/任意子目录/任意表格.csv",
    # 凭据
    ".env",
    # 运行期数据库（实际目录是 backend/data/，不是根级 data/）
    "backend/data/workbench.db",
    "backend/data/workbench.db-wal",
    "backend/data/workbench.db-shm",
    # 前端构建产物：由构建阶段注入，不从上下文带
    "backend/static/index.html",
    "backend/static/assets/index-abc123.js",
    # 文档、内部记忆、测试
    "docs/PROJECT_SPEC.md",
    ".workbuddy/memory/2026-09-13.md",
    "backend/tests/test_m2a_customer_sector.py",
    "backend/app/__pycache__/main.cpython-313.pyc",
]


@pytest.mark.parametrize("rel_path", MUST_EXCLUDE)
def test_sensitive_path_is_excluded(rel_path: str) -> None:
    assert is_ignored(rel_path), f"构建上下文未被排除，会进镜像层：{rel_path}"


# ============================================================
# 必须保留的：镜像运行所需
# ============================================================

MUST_INCLUDE = [
    "backend/requirements.txt",
    "backend/alembic.ini",
    "backend/alembic/env.py",
    "backend/app/main.py",
    "backend/app/scripts/seed_demo.py",
    "backend/alembic/README.md",
    # 种子数据：SEED_DEMO=true 时 entrypoint 会跑 seed_demo，缺 CSV 会 FileNotFoundError
    "backend/seeds/sectors.json",
    "backend/seeds/groups_managers.json",
    "backend/seeds/demo_visits.json",
    "backend/seeds/demo_customers.csv",
    "deploy/entrypoint.sh",
    "deploy/Dockerfile",
    "frontend/package.json",
    "frontend/package-lock.json",
    # 对接规范文档：**功能性要求** —— 工作台通过 `GET /api/ingest/contract`
    # 把它提供给采集方/Agent（文件路径在跨机、容器、采集器单独部署时都够不到，
    # 只有工作台地址保证可达）。缺了它那个端点返回 503。
    "docs/COLLECTOR-CONTRACT.md",
]


@pytest.mark.parametrize("rel_path", MUST_INCLUDE)
def test_required_path_is_kept(rel_path: str) -> None:
    assert not is_ignored(rel_path), f"镜像运行所需文件被误排除：{rel_path}"


def _walk_context(root: Path):
    """遍历构建上下文，产出 (相对目录, 子目录名, 文件名)。跳过 .git 与 node_modules。"""
    skip = {".git", "node_modules"}
    for dirpath, dirnames, filenames in root.walk():
        dirnames[:] = [d for d in dirnames if d not in skip]
        rel = dirpath.relative_to(root).as_posix()
        yield ("" if rel == "." else rel), dirnames, filenames


def test_contract_doc_survives_but_other_docs_do_not() -> None:
    """契约文档必须进镜像，**而其余 docs 仍要被挡住**。

    这是本文件里第二个「既要挡住、又要放行」的交叉点（第一个是种子 CSV）。

    ⚠️ 规则写法很讲究，**不要"顺手简化"**：

        docs/*                          ← 正确：只排除目录的**内容**
        !docs/COLLECTOR-CONTRACT.md     ← 再按文件级放行

    若改成 `docs/`（整目录排除），匹配层的结果看起来一样（本文件的 `is_ignored`
    也是 False，两个测试都会通过），但 **Docker 的实际行为不同**：
    `docs/` 会把 `docs` 目录**本身**标记为排除，遍历器遇到被排除的目录会直接剪枝
    （SkipDir），**根本不会进入该目录** —— 那条 `!` 例外永远没机会生效，
    文件最终不进镜像，端点返回 503。

    > 这也是为什么下面这条断言要**显式检查规则文本**：
    > 纯匹配层的测试分辨不出这两种写法，而它们的真实行为不一样。
    > 本机没有 Docker（无法实测构建），所以用文本断言把写法本身钉住。
    """
    patterns = _read_patterns(DOCKERIGNORE)

    # ① 行为层：目标文件放行、其余 docs 排除
    assert not is_ignored("docs/COLLECTOR-CONTRACT.md")
    assert is_ignored("docs/PROJECT_SPEC.md")
    assert is_ignored("docs/ADR/ADR-008-collector-separation.md")
    assert is_ignored("docs/PRD/modules/m4-monitor.md")

    # ② 写法层：必须是 docs/* 而不是 docs/（见 docstring 里的理由）
    assert "docs/*" in patterns, "docs 的排除规则应写成 `docs/*`（写成 `docs/` 会让例外失效）"
    assert "docs/" not in patterns, (
        "检测到整目录排除 `docs/` —— 这会让 `!docs/COLLECTOR-CONTRACT.md` 失效"
        "（Docker 会剪枝该目录，不进入），契约文档将不进镜像"
    )
    assert "!docs/COLLECTOR-CONTRACT.md" in patterns


def test_seed_csv_must_survive_because_entrypoint_reads_it() -> None:
    """种子 CSV 是唯一「既要挡住真实表格、又要放行合成表格」的交叉点。

    单独钉一个测试：`*.csv` 那条规则一旦有人改成不带 `**/` 的写法，
    或把例外删掉，SEED_DEMO=true 的容器就会在启动时直接失败。
    """
    # 合成种子：必须保留
    assert not is_ignored("backend/seeds/demo_customers.csv")
    # 例外只放开 seeds/ 目录，别处的 CSV 仍要被挡住
    assert is_ignored("原始参考资料/客户清单/客户清单.csv")
    assert is_ignored("backend/data/export.csv")


def test_no_sensitive_file_survives_in_real_context() -> None:
    """全量扫描真实构建上下文，确认没有敏感文件幸存。

    前面两组是对「假想路径」的断言；这一条扫真实文件树，
    防止有人新增了一个敏感文件却忘了更新闸门。
    """
    # 有意放行的两份，理由写在 .dockerignore 注释里
    allowed = {
        "backend/seeds/demo_customers.csv",  # 合成种子数据，entrypoint 要读
        ".env.example",                      # 模板，不含凭据
    }
    sensitive_suffix = (".db", ".db-wal", ".db-shm", ".xlsx", ".xls", ".csv", ".sqlite", ".sqlite3", ".pyc")
    sensitive_prefix = ("原始参考资料/", "资料备份/")

    leaked: list[str] = []
    for rel_dir, _dirnames, filenames in _walk_context(REPO_ROOT):
        for name in filenames:
            rel = f"{rel_dir}/{name}".lstrip("/")
            if rel in allowed:
                continue
            is_sensitive = (
                name.lower().endswith(sensitive_suffix)
                or name == ".env"
                or rel.startswith(sensitive_prefix)
                or "__pycache__" in rel
            )
            if is_sensitive and not is_ignored(rel):
                leaked.append(rel)

    assert not leaked, "以下敏感文件会进入镜像层：\n" + "\n".join(sorted(leaked))
