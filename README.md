# 政企客户经营工作台

客户上次什么时候走访？说好的跟进做了吗？哪份合同快到期了？这套工作台把客户、负责人、走访记录、商机和合同放在一起，方便政企客户经理安排每天的工作。

**v0.25.0**　·　FastAPI + SQLite　·　React + TypeScript　·　[MIT](LICENSE)

| 从哪里开始 | 能看到什么 |
| --- | --- |
| 今日工作 | 到期提醒、超期跟进、待走访客户 |
| 客户档案 | 责任人、走访历史、商机、存量合同 |
| 团队经营 | 板块动态、项目匹配、个人与小组积分 |

## 用 45 家虚构客户体验

准备 Python 3.12 和 Node.js 22+。在仓库根目录新建并激活 Python 虚拟环境，复制 [.env.example](.env.example) 为 `.env`。

```sh
cd backend
python -m pip install -r requirements.txt
python -m app.scripts.hash_password
```

按提示输入口令，将输出的哈希填入根目录 `.env` 的 `AUTH_PASSWORD_HASH`，再在 `backend` 执行：

```sh
alembic upgrade head
python -m app.scripts.seed_demo
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

另开终端进入 `frontend`，运行 `npm ci` 和 `npm run dev`，打开 [localhost:5173](http://localhost:5173)。先看今日跟进，再打开一位客户的走访记录。

## 按团队定制

- [演示数据](backend/seeds/) 全部使用合成样本。真实客户清单、导入表、备份与 `.env` 留在部署环境。
- [区域配置](backend/region/) 提供示范项目池。[合同匹配](backend/app/services/existing_contracts.py) 的地区前缀由 CONTRACT_ORG_PREFIXES 设置。可在根目录 contracts.local.env 写入 JSON 数组，格式见 [.env.example](.env.example)。缺省使用虚构前缀，空数组禁用。环境变量与主 .env 优先。精确匹配、歧义拒绝规则不变。
- [采集对接规范](docs/COLLECTOR-CONTRACT.md) 说明外部采集器如何送入动态。采集器独立部署。
- [容器部署](deploy/compose.nas.yml) 将构建后的前端交给 API 同端口托管。先核对数据卷和备份目录，再接入业务数据。

后端回归在 `backend` 安装 `requirements-dev.txt` 和 `PyYAML` 后运行 `python -m pytest -q`。前端用 `npm run build` 做类型检查和构建。
