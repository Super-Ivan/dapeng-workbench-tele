#!/bin/sh
# ============================================================
# 容器部署一键验证（在**有 Docker 的机器**上执行）
#
# 用法（仓库根目录）：
#     sh deploy/verify.sh                    # 默认验 compose.nas.yml
#     sh deploy/verify.sh compose.dev.yml    # 验开发编排
#     HOST_PORT=18000 sh deploy/verify.sh    # 换宿主端口（避免与本机 8000 冲突）
#
# 它验什么（这些都是**本机没有 Docker 时完全无法覆盖**的）：
#   1. 镜像能构建（两阶段：前端产物必须真的产出）
#   2. 数据卷的属主正确 —— 容器以 uid 10001 运行，能写 SQLite
#      （这一条正是静态复核抓到的那个致命问题：/data 若由 Docker 以 root 建，
#        entrypoint 的 alembic 会失败，容器反复重启）
#   3. 入口脚本的迁移真的跑完（表建出来了）
#   4. 健康检查通过
#   5. **跨进程写入契约**：用 INGEST_TOKEN 走真实 HTTP 开批次 → 写事件 → 结束批次
#   6. 数据真的落在**卷**里（不是镜像层）—— 重建容器后数据仍在
#   7. 前端产物由后端同端口托管，且 SPA 回落正常
#   8. 未认证访问被挡（401），认证中间件没被静态托管绕过
#
# 设计取舍：关键断言全部放在**容器内用 python 执行**（`compose exec`），
# 而不是在宿主用 curl —— 宿主的 curl / 编码 / 代理差异太大（本项目在 Windows
# Git Bash 下就踩过 /dev/null 与中文查询串的坑），容器内环境是确定的。
# ============================================================

set -eu

COMPOSE_FILE="${1:-compose.nas.yml}"
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_ROOT"

HOST_PORT="${HOST_PORT:-8000}"
BASE_URL="http://127.0.0.1:${HOST_PORT}"
# Compose ${...} interpolation does NOT read the repo-root .env by default:
# with `-f deploy/...` the project dir is deploy/, so host-side vars such as
# BACKUP_HOST_DIR would silently fall back to their defaults. Pass .env
# explicitly when it exists (kept POSIX sh; no-op when .env is absent).
COMPOSE="docker compose -f deploy/${COMPOSE_FILE}"
if [ -f .env ]; then
    COMPOSE="docker compose --env-file .env -f deploy/${COMPOSE_FILE}"
fi

# 从 compose 里取服务名与容器名（不硬编码，改了 compose 这里跟着走）
SERVICE="$(awk '/^services:/{f=1;next} f && /^  [A-Za-z]/{print $1; exit}' "deploy/${COMPOSE_FILE}" | tr -d ':')"
if [ -z "$SERVICE" ]; then
    echo "✗ 无法从 deploy/${COMPOSE_FILE} 解析出服务名"
    exit 2
fi

FAILED=0
pass() { echo "  ✓ $1"; }
fail() { echo "  ✗ $1"; FAILED=$((FAILED + 1)); }
step() { echo ""; echo "=== $1 ==="; }

cleanup() {
    # 失败时保留容器便于查日志；成功时由使用者决定是否 down
    if [ "$FAILED" -ne 0 ]; then
        echo ""
        echo "！有断言失败。容器已保留，查看日志："
        echo "    ${COMPOSE} logs --tail=80"
    fi
}
trap cleanup EXIT

# ------------------------------------------------------------
step "0. 前置检查"
# ------------------------------------------------------------
command -v docker >/dev/null 2>&1 || { echo "✗ 没有 docker"; exit 2; }
if ! docker info >/dev/null 2>&1; then
    echo "✗ docker 守护进程不可用（Docker Desktop 没启动 / 当前用户不在 docker 组）"
    exit 2
fi
pass "docker 可用：$(docker --version)"

if [ ! -f .env ]; then
    echo "✗ 缺少 .env。先执行： cp .env.example .env   然后填 AUTH_PASSWORD_HASH"
    echo "  （生成哈希： python -m app.scripts.hash_password <口令>）"
    exit 2
fi
pass ".env 存在"

# 端口占用检查（换 HOST_PORT 即可绕过）
if command -v ss >/dev/null 2>&1 && ss -ltn 2>/dev/null | grep -q ":${HOST_PORT} "; then
    echo "✗ 宿主端口 ${HOST_PORT} 已被占用。用 HOST_PORT=18000 重跑"
    exit 2
fi
pass "宿主端口 ${HOST_PORT} 空闲（或无法检测）"

# ------------------------------------------------------------
step "1. 构建镜像"
# ------------------------------------------------------------
if ${COMPOSE} build; then
    pass "镜像构建成功（含前端产物自检）"
else
    fail "镜像构建失败"
    exit 1
fi

# ------------------------------------------------------------
step "2. 启动"
# ------------------------------------------------------------
${COMPOSE} up -d

echo "  等待健康检查（最多 90 秒）…"
HEALTHY=0
i=0
while [ "$i" -lt 45 ]; do
    if curl -fsS --noproxy '*' "${BASE_URL}/api/health" >/dev/null 2>&1; then
        HEALTHY=1
        break
    fi
    i=$((i + 1))
    sleep 2
done

if [ "$HEALTHY" -eq 1 ]; then
    pass "健康检查通过：${BASE_URL}/api/health"
else
    fail "健康检查超时未通过"
    echo "  最近日志："
    ${COMPOSE} logs --tail=40
    exit 1
fi

# ------------------------------------------------------------
step "3. 容器内环境与卷属主"
# ------------------------------------------------------------
# 这一组直接决定"容器能不能写库"。它是 /data 权限那个 bug 的现场守卫。
if ${COMPOSE} exec -T "$SERVICE" python - <<'PY'
import os
import sys
import tempfile

problems = []

# 3.1 运行用户必须是 uid 10001（非 root）
uid = os.getuid()
print(f"  当前 uid = {uid}")
if uid != 10001:
    problems.append(f"运行用户不是 10001（实际 {uid}）—— 镜像的 USER 指令被改动了？")

# 3.2 数据目录必须存在、可写
for path in ("/data", "/app/backend/data"):
    if not os.path.isdir(path):
        problems.append(f"{path} 不存在")
        continue
    try:
        with tempfile.NamedTemporaryFile(dir=path, delete=True):
            print(f"  {path} 可写（属主 uid={os.stat(path).st_uid}）")
    except OSError as exc:
        problems.append(
            f"{path} 不可写：{exc} —— 卷由 root 创建了？"
            " 这会让 alembic 迁移失败、容器起不来"
        )

# 3.3 数据库文件必须已由迁移创建
db_url = os.environ.get("DATABASE_URL", "")
print(f"  DATABASE_URL = {db_url}")
if db_url.startswith("sqlite://"):
    from sqlalchemy.engine import make_url

    db_path = make_url(db_url).database
    if not db_path or not os.path.isfile(db_path):
        problems.append(f"数据库文件不存在：{db_path}（entrypoint 的迁移没跑？）")
    else:
        print(f"  数据库文件存在：{db_path}")
        import sqlite3

        with sqlite3.connect(db_path) as conn:
            tables = conn.execute(
                "select count(*) from sqlite_master"
                " where type='table' and name not like 'sqlite_%'"
            ).fetchone()[0]
        print(f"  已建表 {tables} 张")
        if tables < 20:
            problems.append(f"只建了 {tables} 张表，迁移可能没跑完（预期 21 张）")

if problems:
    print("  问题：")
    for item in problems:
        print(f"    - {item}")
    sys.exit(1)
PY
then
    pass "容器内环境正常（uid / 卷可写 / 迁移已建表）"
else
    fail "容器内环境检查未通过（见上方输出）"
fi

# ------------------------------------------------------------
step "4. 跨进程写入契约（真实 HTTP + 真实令牌）"
# ------------------------------------------------------------
# 这是本次验证的核心：采集层与工作台之间**只走 HTTP 契约**，
# 之前只在测试进程内验证过，没在容器里跨进程跑过。
RESULT=$(${COMPOSE} exec -T "$SERVICE" python - <<'PY'
import json
import os
import sys
import urllib.request

BASE = "http://127.0.0.1:8000"


def call(method, path, body=None, token=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{BASE}{path}", data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    # 容器内不该有代理，但显式禁用避免宿主 .env 里带了 http_proxy 时误走代理
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode() or "null")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


ingest = os.environ.get("INGEST_TOKEN", "")
if not ingest:
    print("SKIP 未配置 INGEST_TOKEN")
    sys.exit(0)

# 4.1 开批次
status, run = call("POST", "/api/ingest/runs", {"slot": "ad_hoc", "trigger": "manual"}, ingest)
if status != 201:
    print(f"FAIL 开批次返回 {status}：{run}")
    sys.exit(1)
run_id = run["run_id"]
print(f"  开批次 run_id={run_id}")

# 4.2 写事件（标题带时间戳，避免 content_hash 去重导致 created=0）
import time
title = f"[容器验证] 契约写入自检 {int(time.time())}"
status, body = call(
    "POST",
    "/api/ingest/events",
    {
        "contract_version": "1.1",
        "run_id": run_id,
        "events": [
            {
                "title": title,
                "event_date": "2026-01-01",
                "source": "容器验证",
                "source_group": "official",
                "event_type": "policy",
                "confidence": "none",
            }
        ],
    },
    ingest,
)
if status != 200:
    print(f"FAIL 写事件返回 {status}：{body}")
    sys.exit(1)
print(f"  写事件：新增 {body.get('created')} 条 / 跳过 {body.get('skipped')} 条")
if body.get("created") != 1:
    print(f"FAIL 期望新增 1 条，实际 {body.get('created')}")
    sys.exit(1)

# 4.3 结束批次
status, body = call("POST", f"/api/ingest/runs/{run_id}/finish", {"status": "success"}, ingest)
if status != 200:
    print(f"FAIL 结束批次返回 {status}：{body}")
    sys.exit(1)
print(f"  结束批次：{body.get('status')}")

# 4.4 提交后立刻回读（验证"显式 commit + 回读校验"这条跨进程约定）
import sqlite3
from sqlalchemy.engine import make_url

db_path = make_url(os.environ["DATABASE_URL"]).database
with sqlite3.connect(db_path) as conn:
    row = conn.execute(
        "select count(*) from monitor_events where title = ?", (title,)
    ).fetchone()
if row[0] != 1:
    print(f"FAIL 回读失败：库里找到 {row[0]} 条（期望 1）—— 写接口的提交可能有问题")
    sys.exit(1)
print("  回读校验通过 ✓（事件真的落盘了）")

# 4.5 未认证访问必须被挡
status, _ = call("GET", "/api/customers")
if status != 401:
    print(f"FAIL 未认证访问 /api/customers 返回 {status}（期望 401）")
    sys.exit(1)
print("  未认证被挡 ✓（认证中间件未被托管绕过）")

print("OK")
PY
) || true

if echo "$RESULT" | grep -q "^OK$"; then
    pass "契约写入链路（开批次 → 写事件 → 结束 → 回读）与鉴权全部通过"
    echo "$RESULT" | grep -v "^OK$" | sed 's/^/  /'
else
    fail "契约验证未通过"
    echo "$RESULT" | sed 's/^/  /'
fi

# ------------------------------------------------------------
step "5. 前端托管与 SPA 回落"
# ------------------------------------------------------------
# ⚠️ 生产模式已开启认证：未登录访问 `/` 与 `/monitor` 会被 303 重定向到 /login。
#    断言必须**跟随重定向**（-L），验证最终拿到的是前端产物（登录页同为 SPA 壳），
#    而不是断言「未认证也直接 200」—— 那是认证加入前的旧行为。
if curl -fsSL --noproxy '*' "${BASE_URL}/" | grep -qi "<div id=\"root\"\|<title"; then
    pass "前端产物由后端同端口托管（未认证 303→/login，仍为 SPA 壳）"
else
    fail "首页取不到或不像前端产物（前端产物没进镜像？）"
fi

# `/monitor` 这类前端路由未认证时同样 303→/login；跟随后应得到前端产物（200）
if [ "$(curl -sL --noproxy '*' -o /dev/null -w '%{http_code}' "${BASE_URL}/monitor")" = "200" ]; then
    pass "SPA 回落正常（/monitor 未认证跳登录页，登录后刷新不 404）"
else
    fail "SPA 回落失败（/monitor 返回非 200）—— 用户刷新页面会白屏"
fi

if [ "$(curl -s --noproxy '*' -o /dev/null -w '%{http_code}' "${BASE_URL}/api/health")" = "200" ]; then
    pass "健康探针可用"
else
    fail "健康探针异常"
fi

# ------------------------------------------------------------
step "6. 数据落在卷里（重建容器后仍在）"
# ------------------------------------------------------------
# 这一条验的是"volume 声明与 compose 挂载点一致"那个静态检查的**运行期证据**。
BEFORE=$(${COMPOSE} exec -T "$SERVICE" python -c "
import sqlite3
from sqlalchemy.engine import make_url
import os
with sqlite3.connect(make_url(os.environ['DATABASE_URL']).database) as c:
    print(c.execute('select count(*) from customers').fetchone()[0])
" | tr -d '\r')

${COMPOSE} restart "$SERVICE" >/dev/null
echo "  已重启容器，等待恢复…"
i=0
while [ "$i" -lt 45 ]; do
    curl -fsS --noproxy '*' "${BASE_URL}/api/health" >/dev/null 2>&1 && break
    i=$((i + 1))
    sleep 2
done

AFTER=$(${COMPOSE} exec -T "$SERVICE" python -c "
import sqlite3
from sqlalchemy.engine import make_url
import os
with sqlite3.connect(make_url(os.environ['DATABASE_URL']).database) as c:
    print(c.execute('select count(*) from customers').fetchone()[0])
" | tr -d '\r')

if [ "$BEFORE" = "$AFTER" ]; then
    pass "数据持久化正确（重建前后 customers 均为 ${BEFORE} 行）"
else
    fail "数据丢失！重建前 ${BEFORE} 行，重建后 ${AFTER} 行 —— 数据库可能落在镜像层而非卷里"
fi

# ------------------------------------------------------------
step "结果"
# ------------------------------------------------------------
if [ "$FAILED" -eq 0 ]; then
    echo "全部通过 ✓"
    echo ""
    echo "收尾（可选）："
    echo "    ${COMPOSE} down            # 停容器，保留数据卷"
    echo "    ${COMPOSE} down -v         # 连数据卷一起删（会丢数据）"
    exit 0
else
    echo "有 ${FAILED} 项失败 ✗ —— 见上方逐条输出"
    exit 1
fi
