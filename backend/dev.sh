#!/usr/bin/env sh
#
# 本地开发启动（后端 + 已构建的前端静态产物）
#
# 用法：
#   sh dev.sh                起演示库（backend/data/workbench.db，含完整演示数据）
#   sh dev.sh empty          起空库（有板块+项目池、无业务数据 → 验证「空状态引导」）
#   sh dev.sh blank          起真空库（只建表、不灌任何种子 → 「刚部署」的真实状态）
#   sh dev.sh blank 8002     显式指定端口（任意模式都可跟端口）
#
# 默认端口：演示库 8000 / 「空库」与「真空库」都是 8001（后两者端口相同，二选一跑）
#
# ── 三种模式的区别（同一个脚本，三份数据）──────────────────────────
#   data  = 完整演示数据（后端默认库 workbench.db，各模块都有合成数据）
#   empty = 有板块 + 项目池，无业务数据（看得出"骨架在了、还没干活"）
#   blank = 仅 alembic 建表的真空库（板块、项目池都不灌 —— 刚部署的真实样子）
#
# ── 为什么值得有一个脚本 ────────────────────────────────────────────
# 起服务的环境变量组合不算简单，尤其"空库 / 真空库"这种形态：要指向另一个数据库
# 文件、关掉调度器、还要确保那个库已经建过表。手敲容易漏项，而漏了的表现是
# "看起来起来了但数据不对"——排查成本远高于写这几十行。
#
# ── Python 解释器的查找顺序 ────────────────────────────────────────
#   1. 环境变量 PYTHON
#   2. .env 里的 DEV_PYTHON（**本机特定路径写这里** —— .env 不入库）
#   3. .venv/Scripts/python.exe（Windows）/ .venv/bin/python（Unix）
#   4. PATH 里的 python3 / python
#
# 给第 2 条一个例子（路径不要加引号、不要有空格）：
#   DEV_PYTHON=C:/Users/example/envs/myproject/Scripts/python.exe
#
# ── 为什么不提供 .bat / .ps1 ──────────────────────────────────────
# 本仓库路径可能含中文（如 Windows 下的中文目录名），而 .bat / .ps1 在非 UTF-8
# 代码页下会把路径读成乱码。Git Bash / WSL / Linux 下用本脚本最稳。

set -eu

BACKEND_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="$(cd "$BACKEND_DIR/.." && pwd)"

# ── 参数 ────────────────────────────────────────────────────────────
MODE="${1:-data}"
PORT="${2:-}"

case "$MODE" in
    empty) DEFAULT_PORT=8001 ;;
    blank) DEFAULT_PORT=8001 ;;
    data)  DEFAULT_PORT=8000 ;;
    -h|--help|help)
        # 按内容截取（而不是按行号）—— 行号会随头部注释的增删漂移
        sed -n '/^# 用法：/,/^# 默认端口/p' "$0" | sed 's/^# \{0,1\}//'
        exit 0
        ;;
    *)
        echo "未知模式：$MODE（可选：data / empty / blank）" >&2
        exit 2
        ;;
esac
PORT="${PORT:-$DEFAULT_PORT}"

# ── 找 Python ───────────────────────────────────────────────────────
read_dev_python() {
    [ -f "$ROOT_DIR/.env" ] || return 0
    grep '^DEV_PYTHON=' "$ROOT_DIR/.env" 2>/dev/null | head -1 | cut -d= -f2-
}

PY="${PYTHON:-}"
[ -n "$PY" ] || PY="$(read_dev_python || true)"

if [ -z "$PY" ]; then
    # 用 if 而不是 `[ -x ] && { ... }` —— 后者在 `set -e` 下，当文件不存在时
    # 整个 AND 列表返回非 0，会直接终止脚本（POSIX sh 的经典陷阱）
    for candidate in \
        "$ROOT_DIR/.venv/Scripts/python.exe" \
        "$ROOT_DIR/.venv/bin/python" \
        "$BACKEND_DIR/.venv/Scripts/python.exe" \
        "$BACKEND_DIR/.venv/bin/python"
    do
        if [ -x "$candidate" ]; then
            PY="$candidate"
            break
        fi
    done
fi

if [ -z "$PY" ]; then
    PY="$(command -v python3 || command -v python || true)"
fi

if [ -z "$PY" ]; then
    echo "找不到 Python 解释器。" >&2
    echo "请设置环境变量 PYTHON，或在 .env 里写一行 DEV_PYTHON=<python 路径>（不要加引号）。" >&2
    exit 3
fi

# ── 路径格式转换 ────────────────────────────────────────────────────
#
# ⚠️ 这一步在 Git Bash / MSYS 下是**必需的**，不是洁癖：
# shell 眼里的路径是 `/d/foo/bar`（MSYS 风格），而 Python / SQLAlchemy
# **不认识这种格式** —— 拿它当 SQLite 路径会得到
# `sqlite3.OperationalError: unable to open database file`，
# 而报错信息完全不提路径格式问题（实测踩过）。
#
# `cygpath -m` 输出 Windows 风格但用正斜杠（`D:/foo/bar`）—— 正斜杠版
# 在 shell、URL、Python 里都不用转义，是最省事的形态。
# 非 MSYS 环境（Linux / macOS）没有 cygpath，原样返回。
to_native_path() {
    if command -v cygpath >/dev/null 2>&1; then
        cygpath -m "$1"
    else
        printf '%s' "$1"
    fi
}

# ── 端口占用检测 ────────────────────────────────────────────────────
# 用 Python 自己检测（比 netstat 可移植：Linux 上 netstat 可能没装）
if "$PY" -c "import socket,sys
s = socket.socket(); s.settimeout(0.5)
sys.exit(0 if s.connect_ex(('127.0.0.1', $PORT)) == 0 else 1)" 2>/dev/null; then
    echo "端口 $PORT 已被占用。" >&2
    echo "要么改用别的端口：sh dev.sh $MODE <端口>" >&2
    echo "要么先停掉旧进程（Windows: netstat -ano | findstr :$PORT 找到 PID 后 taskkill /PID <PID> /F）" >&2
    exit 4
fi

# ── 独立库（empty / blank）：指向独立数据库文件，并确保表已建 ────────
#
# empty 与 blank 的差别**只在建表之后是否补基础主数据**：
#   empty → 补板块 + 项目池（否则命中项目的事件全落「未归类」，看起来像坏了）
#   blank → 什么都不补（这才是「刚部署」：板块表空、项目池空，每页显示「怎么开始」）
if [ "$MODE" = "empty" ] || [ "$MODE" = "blank" ]; then
    # 各模式指向自己的库文件，互不覆盖
    if [ "$MODE" = "blank" ]; then
        DB_FILE="$BACKEND_DIR/data/dev-blank.db"
    else
        DB_FILE="$BACKEND_DIR/data/dev-empty.db"
    fi

    # 两个变量是刻意的：shell 的文件操作（mkdir / [ -f ]）用 MSYS 路径最自然，
    # 而 DATABASE_URL 必须用 Windows 风格路径（见 to_native_path 的说明）
    mkdir -p "$BACKEND_DIR/data"
    export DATABASE_URL="sqlite:///$(to_native_path "$DB_FILE")"
    # 关掉调度器：这个实例是拿来看界面的，不该在后台跑定时任务
    export SCHEDULER_ENABLED=false

    # 表不存在就建（首次运行会走到这里）
    if [ ! -f "$DB_FILE" ]; then
        echo "库不存在，正在初始化表结构…"
        # 不静默 alembic 的输出：建表要几秒，让它显示进度比干等着好
        if ! (cd "$BACKEND_DIR" && "$PY" -m alembic upgrade head); then
            echo "初始化失败。常见原因：DATABASE_URL 指向的目录不可写，或路径格式不被识别。" >&2
            echo "数据库 URL：$DATABASE_URL" >&2
            exit 5
        fi

        # 只有 empty 补**基础主数据**（板块 + 项目池）。
        #
        # 为什么：只建表的话 `sectors` 是空的，项目池项目也就没有板块归属，
        # 于是命中项目的事件全部落进「未归类」，看起来像坏了 —— 实际是主数据没配。
        # （ADR-010 起板块是唯一分组轴，事件板块由匹配项目继承，不再有「赛道映射」。）
        # 顺序不能反：先板块、后项目池（项目池要用板块名去查 id）。
        #
        # 注意这不影响"空状态"：空状态判断的是**事件数**，而这两步不产生事件。
        #
        # blank 刻意跳过这两步：板块与项目池都不灌，保留 alembic 建表后的原始空表。
        # 那正是 3.150 首次部署、什么都还没配的样子（每页显示「怎么开始」引导）。
        if [ "$MODE" = "empty" ]; then
            echo "正在初始化基础主数据（板块 / 项目池）…"
            (cd "$BACKEND_DIR" \
                && "$PY" -m app.scripts.sync_sectors >/dev/null \
                && "$PY" -m app.scripts.sync_projects >/dev/null) || {
                echo "基础主数据初始化失败。可手工重试：" >&2
                echo "  python -m app.scripts.sync_sectors && python -m app.scripts.sync_projects" >&2
                exit 6
            }
        fi

        echo "已创建：$(to_native_path "$DB_FILE")"
    fi

    if [ "$MODE" = "blank" ]; then
        echo "模式：真空库（仅建表、无任何种子 → 每页显示「怎么开始」引导）"
    else
        echo "模式：空库（事件数应为 0 → 会显示空状态引导）"
    fi
    echo "数据库：$DATABASE_URL"
else
    echo "模式：演示库（后端自己解析路径，通常是 backend/data/workbench.db）"
fi

echo "地址：http://127.0.0.1:$PORT"
echo "按 Ctrl+C 停止。"
echo

cd "$BACKEND_DIR"
exec "$PY" -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT"
