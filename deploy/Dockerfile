# ============================================================
# 政企客户经营工作台 —— 单容器镜像
#
# 形态（ADR-002）：**单容器、单端口**。前端在构建阶段产出静态文件，
# 运行阶段由 FastAPI 在同端口托管，因此只有一个进程、一个端口要暴露。
#
# 构建上下文是**仓库根目录**（不是 deploy/），因为要同时拿到 frontend/ 与 backend/：
#     docker build -f deploy/Dockerfile -t workbench .
#
# 两阶段构建的意义不只是瘦身：运行镜像里不出现 node_modules 与源码构建工具，
# 攻击面与体积都显著更小。
# ============================================================


# ------------------------------------------------------------
# 阶段 1：构建前端
# ------------------------------------------------------------
FROM node:22-slim AS frontend-builder

WORKDIR /build/frontend

# 先只拷依赖清单再装 —— 源码改动不会让这层缓存失效，重复构建快很多
COPY frontend/package.json frontend/package-lock.json ./

# 用 ci 而非 install：严格按 lock 文件安装，构建可复现。
# 注意不要加 --omit=dev —— vite/tsc/typescript 都在 devDependencies，
# 装不到就构建不出来。
RUN npm ci

COPY frontend/ ./

# 前端展示名（页面标题 / 品牌区 / 侧栏 / 登录页）。构建期注入：Vite 会把
# `VITE_*` 前缀的 process.env 变量内联进产物。留空 → 前端回落通用默认名
# （config.ts 的兜底），开源部署无需配置。
#
# 位置刻意放在 `npm ci` 之后：该 ARG 只影响本阶段 `npm run build` 的打包结果，
# 改动它不应让上面的依赖安装层缓存失效（否则每次换名字都重装一遍 node_modules）。
ARG VITE_APP_NAME

# vite.config.ts 里 outDir 指向 ../backend/static，所以要让上级目录存在
RUN mkdir -p /build/backend/static && npm run build

# 自检：构建产物必须真的产出，否则运行阶段会静默地"前端 404"。
# 放进镜像构建期而不是靠人事后检查 —— 失败要失败在构建阶段。
RUN test -f /build/backend/static/index.html \
    || (echo "前端构建产物缺失：/build/backend/static/index.html" && exit 1)


# ------------------------------------------------------------
# 阶段 2：运行
# ------------------------------------------------------------
FROM python:3.13-slim AS runtime

# PYTHONUNBUFFERED：uvicorn 日志实时刷出，否则 docker logs 看不到即时输出
# PYTHONDONTWRITEBYTECODE：容器内不必留 .pyc
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Shanghai

WORKDIR /app/backend

# 依赖单独成层，改代码不必重装依赖。
# 换国内镜像可加速：--build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ARG PIP_INDEX_URL=""
COPY backend/requirements.txt ./
RUN if [ -n "$PIP_INDEX_URL" ]; then \
        pip install --no-cache-dir -i "$PIP_INDEX_URL" -r requirements.txt; \
    else \
        pip install --no-cache-dir -r requirements.txt; \
    fi

# 后端源码（.dockerignore 已排除 data/ 与 static/）
COPY backend/ ./

# 前端构建产物注入点（app/config.py 的 STATIC_DIR）
COPY --from=frontend-builder /build/backend/static ./static

# 对接规范文档（`docs/COLLECTOR-CONTRACT.md`）
#
# ⚠️ **这一行是功能性的，不是"顺手带上文档"**：工作台通过
# `GET /api/ingest/contract` 把这份规范提供给采集方/Agent —— 因为文件路径
# 在跨机、采集器单独部署等情况下都够不到，只有工作台自身的地址保证可达。
# 缺了它，那个端点会返回 503，Agent 拿不到完整的字段规范与示例。
#
# 目标路径刻意放在 `/app/docs/`：与源码布局一致（后端在 /app/backend，
# 文档在 /app/docs），这样 `resolve_contract_doc_path()` 的"上一级 docs/"候选
# 在源码运行与容器运行两种形态下是同一个相对关系。
COPY docs/ /app/docs/

# 迁移与种子脚本
COPY deploy/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

# 非 root 运行。数据目录需要可写（SQLite 文件落在卷里），
# 且 uid 固定为 10001，便于 NAS 上对宿主目录授权。
#
# ⚠️ **必须同时创建 `/data`**，这是静态复核时抓到的一个致命问题：
#    两份 compose 都把数据卷挂在 `/data`、并把 `DATABASE_URL` 指向
#    `sqlite:////data/workbench.db`。而 Docker 挂载 named volume 到容器内
#    **不存在**的路径时，会以 **root:root** 创建该目录 —— 容器随后以
#    uid 10001 运行，连 SQLite 文件都建不出来，`entrypoint.sh` 里的
#    `alembic upgrade head` 直接失败（`set -e`），容器停在起不来的状态。
#    症状是「docker logs 里一句 alembic 的权限错误，容器反复重启」。
#    （`/app/backend/data` 保留下来是给"不用卷直接 docker run"的场景做回落，
#      那里对应 config.py 的默认 DATABASE_URL。）
#
# ⚠️ **`/backups` 也必须在镜像里先建好**：compose.nas.yml 把宿主的卷外备份目录
#    bind mount 到这里，并把 `BACKUP_DIR` 指向它。同一类问题：容器内路径不存在时
#    Docker 会以 root 创建挂载点，uid 10001 写不进去，每日备份**静默失败**。
#    （宿主机那一侧的目录属主仍需部署者 `chown 10001:10001`，见 compose 注释。）
RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin app \
    && mkdir -p /app/backend/data /data /backups \
    && chown -R app:app /app /data /backups
USER app

# 对外只暴露一个端口 —— FastAPI 同端口提供 /api/* 与前端页面
EXPOSE 8000

# 卷声明必须与 compose 的挂载点一致（`/data`）。原先声明的是
# `/app/backend/data`，与 compose 对不上，会平白多出一个匿名卷（每次重建容器
# 都可能留下孤儿卷），而真正要持久化的 `/data` 反倒没被声明。
VOLUME ["/data"]

# 健康检查打 /api/health（公开探针，不需要凭据）
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status==200 else 1)"

# 入口脚本：先迁移建表，再起服务（见 deploy/entrypoint.sh）
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]

# ------------------------------------------------------------
# uvicorn 参数：信任反代的 X-Forwarded-*（信任范围收窄到环回）
# ------------------------------------------------------------
# ⚠️ `--proxy-headers` 是**功能性必需**，不是调优开关：
#   工作台默认按请求上下文自动推断对外地址（`request.base_url`）。当 TLS 在反代
#   终止（NAS 上常见：反代持有证书，容器内是明文 HTTP）时，若不信任
#   `X-Forwarded-Proto`，推断出的协议恒为 **http** —— 生成的 Agent 提示词 /
#   契约地址里就都是 http，采集器会拿着一个错协议去连。开启后，
#   反代传来的 `X-Forwarded-Proto` 被采纳，`https://...` 才能被正确推断。
#
#   ⚠️ 主机名**不是**来自 `X-Forwarded-Host`：uvicorn 0.52 的 ProxyHeadersMiddleware
#   只处理 `X-Forwarded-Proto` / `X-Forwarded-For`，不读 `X-Forwarded-Host`。
#   主机名仍取自请求的 `Host` 头 —— 反代需保留原始 Host
#   （nginx 默认 `proxy_set_header Host $host` 即可）。
#   `--forwarded-allow-ips` 管的是"信任谁的 X-Forwarded-*"，两个头一视同仁。
#
# `--forwarded-allow-ips 127.0.0.1,::1`：只信任**环回**来源的转发头。
#
#   依据（生产拓扑见 ADR-002）：
#   · 公网入口经 **Cloudflare Tunnel**：隧道容器 `cf-tunnel` 以 `--network host`
#     运行，从 `127.0.0.1:8000` 连入本容器。真实客户端 IP 由隧道写入
#     `X-Forwarded-For`，而这些连接的**直接来源是环回** —— 因此信任环回即可
#     让 uvicorn 采纳该 XFF、正确还原真实客户端 IP，**不会丢 IP**。
#   · 局域网（如 `192.0.2.10:8000`）直连的客户端**本就不该被信任**：它们
#     直接连到 uvicorn，前面没有受信代理，任何转发头都可能被伪造。
#
#   ⚠️ 为什么不再用 `*`（本次收紧的原因）：`*` 表示信任**任何来源**的转发头。
#   于是任何能直连 8000 的客户端都能伪报 `X-Forwarded-For`，而 uvicorn 采纳后会
#   用它改写 `request.client` —— 而**登录限流正是按 `request.client` 计数**
#   （见 `app/security.py` 的 `client_ip`），伪造 XFF 即可绕过限流。
#   收窄到环回后，只有环回来源（隧道容器）的 XFF 被采纳，直连客户端无法伪造。
#   （`X-Forwarded-Proto` 的伪造面也一并收窄。）
#
#   前提与风险：本容器的 8000 端口只应由隧道/环回或可信内网访问。若确实要把
#   端口暴露给某个具体反代，请把本参数改为该反代地址（uvicorn 支持逗号分隔，
#   如 `--forwarded-allow-ips 172.18.0.2`），或在反代上启用 client cert / mTLS。
#
#   注：此处**显式传参**会覆盖 uvicorn 的 `FORWARDED_ALLOW_IPS` 环境变量
#   （未传参时它才读该 env、默认 127.0.0.1）。选显式传参是为了让信任范围在
#   CMD 里一眼可见；若要让它可由 compose 按环境覆盖，可改为
#   `ENV FORWARDED_ALLOW_IPS=127.0.0.1,::1` 并删掉本参数。
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1,::1"]
