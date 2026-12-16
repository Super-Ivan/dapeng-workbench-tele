#!/bin/sh
# ============================================================
# 容器入口：先迁移建表，再起服务。
#
# 为什么把迁移放在入口而不是要求人工执行：
# NAS 上的容器会自动重启（`restart: unless-stopped`），升级镜像后若忘了迁移，
# 服务会带着旧表结构起来 —— 症状是「某些接口 500、某些正常」，比直接起不来更难查。
# 放在入口里，迁移与启动是原子的：迁移失败就不启动，容器停在失败状态显式报错。
# ============================================================
set -e

echo "[entrypoint] 工作目录：$(pwd)"

# 1) 数据库迁移（幂等：已是最新版本时不做事）
#    alembic.ini 的 script_location 是相对路径，必须在 backend/ 下执行
echo "[entrypoint] 执行数据库迁移…"
alembic upgrade head
echo "[entrypoint] 迁移完成"

# 2) 可选：导入演示数据。
#    设置 SEED_DEMO=true 时导入（幂等，重复执行只跳过）。
#    放在环境变量开关后面，避免生产环境被误触发。
if [ "${SEED_DEMO}" = "true" ]; then
    echo "[entrypoint] SEED_DEMO=true，导入演示数据…"
    python -m app.scripts.seed_demo
fi

# 2b) 首次部署补齐「积分维度」主数据（**只在为空时**执行，幂等）。
#     积分维度是种子驱动的（backend/seeds/score_metrics.json），而生产把 SEED_DEMO 设为 false，
#     所以全新部署不会自动有维度 —— 症状是「积分跟进 → 录入积分」页有表头与保存按钮、
#     却一行可填控件都没有，且不报错（排查成本高）。
#     只在为空时跑：维度定义是只读主数据，但该种子同时写「全局默认目标值」，
#     每次重启都跑会把用户在界面上改过的默认值覆盖回去。
if [ "${SEED_DEMO}" != "true" ]; then
    if python - <<'PY'
import sys

from sqlalchemy import select

from app.database import SessionLocal
from app.models.score import ScoreMetric

db = SessionLocal()
try:
    empty = db.execute(select(ScoreMetric).limit(1)).scalars().first() is None
finally:
    db.close()
# 空 -> 退出码 0（触发补种）；已有 -> 1（跳过）
sys.exit(0 if empty else 1)
PY
    then
        echo "[entrypoint] 积分维度为空，补种一次（仅维度定义与全局默认目标值）…"
        python -m app.scripts.seed_demo --only scores
    else
        echo "[entrypoint] 积分维度已存在，跳过补种"
    fi
fi

# 3) 备份目录可写性检查（**非致命**：只提示，绝不阻止启动）。
#    compose.nas.yml 把宿主目录挂到 /backups 并设 BACKUP_DIR=/backups，让每日备份
#    落在**数据卷之外**。但若该宿主目录由 Docker 以 root 创建（或属主不是 uid 10001），
#    容器写不进去，备份会**静默失败** —— 等到真要恢复时才发现没有可用备份。
#    所以这里提前把问题喊出来。
#
#    刻意不 `exit`：备份不可写不该让工作台起不来（没有备份也照常可用），
#    但必须让人在 `docker logs` 里看得见。本进程以 uid 10001 运行，**无权** chown，
#    只能检测 + 提示；属主要由部署者在宿主机上修正。
if [ -n "${BACKUP_DIR}" ]; then
    if [ -d "${BACKUP_DIR}" ] && [ -w "${BACKUP_DIR}" ]; then
        echo "[entrypoint] 备份目录可写：${BACKUP_DIR}（卷外备份已就绪）"
    else
        echo "[entrypoint] ⚠️  警告：备份目录不存在或不可写：${BACKUP_DIR}"
        echo "[entrypoint]     每日自动备份会失败。请在宿主机用 root/sudo 执行："
        echo "[entrypoint]         mkdir -p <BACKUP_HOST_DIR> && chown 10001:10001 <BACKUP_HOST_DIR>"
        echo "[entrypoint]     当前进程 uid=$(id -u)，无权自行修正属主；继续启动，不影响服务。"
    fi
fi

# 4) 交棒给主进程。
#    用 exec 让 uvicorn 成为 PID 1，这样 docker stop 的 SIGTERM 能直达它，
#    服务才能优雅关闭（APScheduler 需要在 shutdown 钩子里收尾）。
echo "[entrypoint] 启动服务：$*"
exec "$@"
