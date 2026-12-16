"""采集写入接口（`/api/ingest/*`，供爬取层调用）。

对应 `m4-monitor.md` §2.7 与 `PROJECT_SPEC` §3.6 —— **这是跨进程边界的唯一入口**。
访问控制：仅 `INGEST_TOKEN`（见 `security.check_access`，`/api/ingest/` 前缀只放行
INGEST 主体）。用户会话与 AGENT_TOKEN 在这里一律 403，避免"顺手用浏览器测一下"
就把采集契约写歪。

**契约纪律（§2.7）**：
- 所有写入接口幂等，重复提交不产生重复数据（由库内 UNIQUE / 部分唯一索引保证）；
- 未知枚举降级承接、不报错、不丢数据；
- 采集层不读工作台数据库，工作台不读采集层中间文件 —— 双方只经这里说话。

## ⚠️ 为什么每个写接口都显式 `db.commit()`

`get_db` 依赖已会在请求结束时 `commit()`，看起来多此一举。但那个 commit 发生在
**依赖清理阶段** —— 也就是响应体已经构建、HTTP 200 即将发出的时刻。若它在此时失败，
调用方**已经拿到 200**，而数据没有落盘：采集脚本会认为写入成功、不会重试，
数据就静默丢了。

这个风险不是假想：调试采集管道时观察到过一次「`/events` 返回 200、批次
`event_count` 记为 2，但库里 0 条、且 `sqlite_sequence` 无 id 空洞」
（即从未提交，而非提交后被删）。日志中无任何异常，无法复现，但**现象本身不可接受**。

因此在路由内显式提交，把"持久化成功"与"返回 200"绑成同一件事：
提交失败会抛出并变成 5xx，采集层据此重试。
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database import get_db
from app.errors import BusinessError
from app.models.monitor import MonitorEvent
from app.schemas.ingest import (
    IngestEventsIn,
    IngestEventsResult,
    IngestProjectIn,
    IngestProjectsIn,
    IngestProjectsResult,
    IngestRunCreate,
    IngestRunCreated,
    IngestRunFinish,
)
from app.schemas.monitor import IngestRunOut
from app.security import Principal, require_ingest
from app.services import ingest as ingest_service
from app.services import ingest_contract
from app.services import monitor as monitor_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/ingest", tags=["ingest"])


def _accept_contract(version: str) -> None:
    """契约版本协商（ADR-008 第 7 条）。

    在本次改动之前，`contract_version` 是个**死字段**：Pydantic 声明了默认值，
    全仓没有任何地方读取它。两侧版本不一致不会被发现，只会表现为"字段被静默误读"。

    **只比较主版本**（理由见 `ingest_contract.check_version`）：全量严格校验会让
    旧采集器突然失效，而采集器常常在另一台机器上、更新滞后；但主版本变化意味着
    破坏性改动，必须拒绝。

    次版本差异记 warning —— 让它在日志里可见，但不阻断采集。
    """
    ok, message = ingest_contract.check_version(version)
    if not ok:
        raise BusinessError(message or "契约版本不受支持", field="contract_version")
    if message:
        logger.warning("契约版本提示：%s", message)


@router.get("/projects")
def get_projects_for_matching(
    db: Session = Depends(get_db),
    _: Principal = Depends(require_ingest),
) -> dict:
    """**项目池**（给采集方/Agent 做匹配用）。

    ## 为什么这个端点必需（ADR-008 的一个修正）

    契约要求采集侧自己算 `project_id`（工作台不做匹配），
    但**原先没提供做匹配所需的输入** —— 项目池。后果是实测出来的：
    用户让 Agent 跑了一轮 127 条，只有 **6 条**匹配上项目，
    因为它手里没有项目池可对照（那 6 条多半是靠常识碰上的）。

    这不是"工作台该不该管采集"的问题：**工作台不规定采什么，
    但必须提供匹配的基准** —— 否则就是把一件做不到的事推给对方。

    ## 为什么取 profile 而不是 `projects` 表

    匹配依赖 `geography_anchors` / `entity_anchors` 两个锚点，而**工作台的
    `projects` 表刻意不存它们**（见 `sync_projects` 的注释：anchors 是采集层专用）。
    `projects.seed.json` 才有完整锚点，采集侧的参考实现读的也是它 ——
    这样两边拿到**同一份基准**，匹配行为才一致。

    ## 认证

    用 `INGEST_TOKEN`（与写入接口同一个令牌）—— 采集方已经有了，
    不必额外发凭据，也不需要文件访问权。

    V0.3 改为读库（D99）：锚点已入库，不再读文件。
    """
    return ingest_service.build_project_reference(db)


@router.get("/contract", response_class=PlainTextResponse)
def get_contract_doc(_: Principal = Depends(require_ingest)) -> PlainTextResponse:
    """**完整对接规范**（Markdown）。给采集方/Agent 自查用。

    ## 为什么这个端点存在（ADR-008 的一个修正）

    Agent 拿到的提示词里需要引用"完整字段规范"，原先那句写的是仓库里的文件路径
    `<仓库根目录>/docs/COLLECTOR-CONTRACT.md`。那句话在**四种真实场景下都不成立**
    （用户发现的）：

    1. **同机开发** —— `<仓库根目录>` 是字面占位符，不是真路径，Agent 不知道去哪找
    2. **容器部署** —— 镜像只 COPY `backend/`，`docs/` 根本不在里面
    3. **采集器单独搬走** —— `docs/` 不在 `pipeline/` 目录下
    4. **Agent 在另一台机器** —— 够不到

    根因是引用了一个"对方不保证能访问"的东西。而**工作台自身的地址是唯一保证
    可达的** —— Agent 的任务就是往它 POST 数据，连不上就什么都做不了。
    所以改为经 HTTP 提供，引用自然永远成立。

    ## 为什么挂在 `/api/ingest/` 下、用 INGEST 令牌

    因为**采集方已经有这个令牌了** —— 拿同一个令牌就能自取完整规范，
    不需要额外的凭据、也不需要文件访问权。这也让本端点天然只对采集方开放
    （`check_access` 对 `/api/ingest/` 前缀只放行 INGEST 主体）。

    内容里**不含任何凭据**（令牌一律写成 `$INGEST_TOKEN` 占位符），
    所以即便被同一网段的人看到也不泄露。
    """
    try:
        text = ingest_contract.read_contract_doc()
    except FileNotFoundError as exc:
        # 不静默降级成占位文本 —— 那会让 Agent 以为拿到了完整规范、照着写却缺字段。
        # 明确 503 + 可操作的原因，比"看似成功的错误结果"好。
        logger.error("对接规范文档不可用：%s", exc)
        raise BusinessError(str(exc), status_code=503) from exc

    return PlainTextResponse(text, media_type="text/markdown; charset=utf-8")


@router.post("/runs", response_model=IngestRunCreated, status_code=201)
def start_run(
    payload: IngestRunCreate,
    db: Session = Depends(get_db),
    _: Principal = Depends(require_ingest),
) -> IngestRunCreated:
    """开启采集批次，返回 `run_id`。

    后续 `POST /events` 与 `POST /runs/{id}/finish` 都要带上它。
    这里**不拦「已有批次在跑」**：定时采集由采集层自行调度，工作台侧的互斥只作用于
    手动采集入口（§4.1）—— 在契约层加互斥会让采集层的重试拿不到 run_id。
    """
    run = ingest_service.start_run(db, slot=payload.slot, trigger=payload.trigger)
    run_id = run.id
    db.commit()  # 见模块文档：成功响应必须等于已落盘
    return IngestRunCreated(run_id=run_id)


@router.post("/events", response_model=IngestEventsResult)
def ingest_events(
    payload: IngestEventsIn,
    db: Session = Depends(get_db),
    _: Principal = Depends(require_ingest),
) -> IngestEventsResult:
    """批量写入事件（每批 ≤100），按内容指纹幂等去重（§4.2）。

    幂等靠 `monitor_events.content_hash` 的 UNIQUE 约束，不靠"先查后插" ——
    爬取层重试是常态，先查后插在并发下必然重复入库。
    """
    _accept_contract(payload.contract_version)
    result = ingest_service.ingest_events(db, run_id=payload.run_id, items=payload.events)
    db.commit()

    # 回读校验：提交后再数一次库内实际行数。
    # 这一步是**对"提交是否真的生效"的独立确认** —— 若返回 200 却没有数据，
    # 采集层会认为成功而不重试，损失是静默的。宁可在这里发现并报错，也不要静默丢数据。
    if result.created:
        actual = int(
            db.execute(
                select(func.count(MonitorEvent.id)).where(MonitorEvent.run_id == payload.run_id)
            ).scalar_one()
        )
        if actual < result.created:
            logger.error(
                "写入校验失败：批次 %s 报告新增 %d 条，但库内该批次仅 %d 条",
                payload.run_id,
                result.created,
                actual,
            )
            raise RuntimeError(
                f"写入校验失败：报告新增 {result.created} 条，库内实际 {actual} 条。"
                "请重试；若持续出现请检查数据库磁盘空间与写入权限。"
            )
    return result


@router.post("/runs/{run_id}/finish", response_model=IngestRunOut)
def finish_run(
    run_id: int,
    payload: IngestRunFinish,
    db: Session = Depends(get_db),
    _: Principal = Depends(require_ingest),
) -> IngestRunOut:
    """结束批次并回传统计（§2.3）。

    `event_count` 以工作台库内实际行数为准；采集层上报值不一致时只记 warning。
    批次产出事件时会顺带投递一份日报短摘要任务（幂等，见 `services/tasks.py`）。

    **批次必须落到终态**：一条停在 `running` 的批次会挡住工作台后续所有手动采集
    （并发上限为 1），并让新鲜度判定永远异常。因此这里也显式提交。
    """
    run = ingest_service.finish_run(db, run_id, payload)
    db.commit()
    return monitor_service.run_to_out(run)


@router.post("/projects", response_model=IngestProjectsResult)
def sync_projects(
    payload: IngestProjectsIn,
    db: Session = Depends(get_db),
    _: Principal = Depends(require_ingest),
) -> IngestProjectsResult:
    """全量同步项目池（覆盖式幂等）。

    V0.3 起退役为**部署期种子工具**（D101）：Agent 日常用 `PUT /projects/{id}`
    做单项目 upsert，不再走全量替换。本端点仅供种子脚本与迁移用。
    """
    _accept_contract(payload.contract_version)
    result = ingest_service.sync_projects(db, payload.projects)
    db.commit()
    return result


@router.put("/projects/{project_id}")
def upsert_project(
    project_id: str,
    payload: IngestProjectIn,
    db: Session = Depends(get_db),
    _: Principal = Depends(require_ingest),
) -> dict:
    """单项目 upsert（D101，Agent 自助入库）。

    幂等 by id：同 id 再提交 = 覆盖更新。Agent 可反复修正锚点。
    `sector` 可选（项目所属板块）；`chain` / `track` 为契约 1.7 遗留字段，受理但忽略。
    停用只能由人在界面执行（本端点永远 `is_active=True`）。
    """
    if payload.id != project_id:
        raise BusinessError("路径 id 与请求体 id 不一致", field="id")
    result = ingest_service.upsert_project(db, payload)
    db.commit()
    return result


# ============================================================
# 删除（测试清理 / 误采集回滚）
# ============================================================


@router.delete("/runs/{run_id}")
def delete_run(
    run_id: int,
    db: Session = Depends(get_db),
    _: Principal = Depends(require_ingest),
) -> dict:
    """删除一个批次的全部事件及批次记录。

    用途：测试阶段整批清理、误采集整批回滚。**不可逆**。
    需 INGEST_TOKEN —— 与写入接口同一凭据，不额外加门槛。
    """
    deleted = ingest_service.delete_run_events(db, run_id)
    db.commit()
    return {"run_id": run_id, "deleted_events": deleted}


@router.delete("/events/{event_id}")
def delete_single_event(
    event_id: int,
    db: Session = Depends(get_db),
    _: Principal = Depends(require_ingest),
) -> dict:
    """删除单条事件。

    用途：精确清除误入库的单条无关信息。**不可逆**。
    需 INGEST_TOKEN。
    """
    ingest_service.delete_event(db, event_id)
    db.commit()
    return {"event_id": event_id, "deleted": True}
