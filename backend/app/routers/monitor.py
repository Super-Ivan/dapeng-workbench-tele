"""片区动态接口（`/api/monitor/*`，供界面使用）。

对应 `PROJECT_SPEC` §3.5「监控模块」与 `m4-monitor.md` §3.2 / §4.1 / §4.3 / §4.6。
访问控制：默认仅用户会话（`require_user`）。采集层走 `/api/ingest/*`，两条路互不重叠。

**两处有意的偏离，需要同步文档（见任务 #23）**：

1. **`/batches` 与 `/quality-trend` 合并为 `/status`**。规格里它们是三个接口，
   但采集状态页把概览、来源覆盖、批次历史、质量趋势放在同一屏、且都以"最近批次"
   为锚点。拆开请求会出现「趋势图已更新、批次表还是旧的」这类半新半旧的画面。
   `/status` 的响应体包含原先两个接口的全部数据。

2. **新增 `/pipeline/status/{run_id}` 之外的状态查询**。手动采集返回的是**预创建的
   `run_id`**（不再是规格里的 `task_id`），前端轮询这个 id 即可；理由见
   `schemas/monitor.py::PipelineRunAccepted`。
"""

from __future__ import annotations

from datetime import date
import logging

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.enums import PAGE_SIZE_DEFAULT, PAGE_SIZE_MAX_HEAVY
from app.errors import BusinessError
from app.schemas.common import Page
from app.schemas.monitor import (
    EventFacetsOut,
    EventToOpportunityOut,
    EventToOpportunityRequest,
    IngestContractOut,
    IngestStatusOut,
    LinkCustomerRequest,
    LinkProjectRequest,
    LinkSectorRequest,
    MarkRequest,
    MonitorEventDetail,
    MonitorEventListItem,
    MonitorSummary,
    PipelineRunAccepted,
    PipelineRunRequest,
    PipelineStatusOut,
    ProjectBatchActiveIn,
    ProjectBatchActiveOut,
    ProjectCreateIn,
    ProjectDetailOut,
    ProjectEditIn,
    ProjectListOut,
    RegionEditIn,
    RegionOut,
)
from app.security import Principal, require_user
from app.services import ingest as ingest_service
from app.services import ingest_contract
from app.services import monitor as monitor_service
from app.services import settings as settings_service
from app.services import tabular_import as tabular

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/monitor", tags=["monitor"])


# ============================================================
# 摘要 / 看板
# ============================================================


@router.get("/latest", response_model=MonitorSummary)
def get_latest(
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> MonitorSummary:
    """看板主页一次取全：新鲜度 + 统计卡片 + 最近批次口径 + 可选 LLM 短摘要。

    `/latest` 这个名字沿用 `PROJECT_SPEC` §3.5；返回的是"当前状态"而非仅"最新批次"。
    """
    return monitor_service.get_summary(db)


@router.get("/events", response_model=Page[MonitorEventListItem])
def list_events(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=PAGE_SIZE_DEFAULT, ge=1, le=PAGE_SIZE_MAX_HEAVY),
    sector_ids: list[int] | None = Query(default=None, description="多选，命中任一即匹配（OR）"),
    sector_unmapped: bool = Query(default=False, description="筛选未归类的事件（sector_id IS NULL，无匹配项目）"),
    customer_id: int | None = Query(default=None),
    project_id: str | None = Query(default=None, description="项目池项目 id（如 wangmuxu）"),
    street: str | None = Query(default=None, description="街道范围"),
    department: str | None = Query(default=None, description="所属部门"),
    event_types: list[str] | None = Query(default=None, description="多选，10 类之一"),
    exclude_event_types: list[str] | None = Query(
        default=None,
        description=(
            "要**排除**的事件类型，多选（同级可重复 query list）。"
            "与 `event_types` 同时给出时，表示「在 event_types 结果里再排除这些类型」；"
            "只给本参数则从全部类型中排除。"
            "用途：把「合同到期提醒」（`renewal`）这类非新闻型内部事件从主事件流拆出 —— "
            "它的 event_date 是合同的未来到期日，在按事件时间倒序下永远排在最前，"
            "会把真正的片区动态挤出首屏；看板改为单独请求该类型、单独分区展示。"
            "排除集包含全部所选类型（或全部类型）时返回空结果，不报错"
        ),
    ),
    confidence: str | None = Query(default=None, description="strong / candidate / none"),
    starred: bool = Query(
        default=False, description="仅看已加星事件（§3.3 的「已加星」开关）"
    ),
    include_noise: bool = Query(
        default=False,
        description="是否包含噪音事件。默认**不展示**（§5.2）—— 误命中的外地公告不该混在片区动态里",
    ),
    include_archived: bool = Query(
        default=False,
        description=(
            "是否包含已归档事件。默认**不展示**（§4.7）—— 归档是人的主观批注「已处理」；"
            "开启后归档事件显示并标注「已归档」"
        ),
    ),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    collected_from: date | None = Query(default=None, description="采集时间起始日期（V1.8）"),
    collected_to: date | None = Query(default=None, description="采集时间结束日期（V1.8）"),
    keyword: str | None = Query(default=None, description="标题模糊匹配"),
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> Page[MonitorEventListItem]:
    """事件列表（多维筛选，§3.2）。

    ⚠️ 本路由必须排在 `/events/{event_id}` **之前**声明，否则 `"facets"` 会被当成
    整数解析而返回 422（商机路由里踩过同一个坑）。
    """
    return monitor_service.list_events(
        db,
        page=page,
        page_size=page_size,
        sector_ids=sector_ids,
        sector_unmapped=sector_unmapped,
        customer_id=customer_id,
        project_id=project_id,
        street=street,
        department=department,
        event_types=event_types,
        exclude_event_types=exclude_event_types,
        confidence=confidence,
        starred=starred,
        include_noise=include_noise,
        include_archived=include_archived,
        date_from=date_from,
        date_to=date_to,
        collected_from=collected_from,
        collected_to=collected_to,
        keyword=keyword,
    )


@router.get("/events/facets", response_model=EventFacetsOut)
def get_event_facets(
    sector_ids: list[int] | None = Query(default=None),
    sector_unmapped: bool = Query(default=False, description="筛选未归类的事件（sector_id IS NULL）"),
    customer_id: int | None = Query(default=None),
    project_id: str | None = Query(default=None),
    street: str | None = Query(default=None),
    department: str | None = Query(default=None),
    event_types: list[str] | None = Query(default=None),
    exclude_event_types: list[str] | None = Query(
        default=None,
        description=(
            "要**排除**的事件类型，多选，语义与 `/events` 完全一致。"
            "必须和列表用同一份参数：主事件流排除「合同到期提醒」（`renewal`）后，"
            "侧栏的 total 与各类型计数也要同步排除，否则会出现「侧栏说 N 条、列表只显示 N-x」"
        ),
    ),
    confidence: str | None = Query(default=None),
    starred: bool = Query(default=False),
    include_noise: bool = Query(default=False),
    include_archived: bool = Query(default=False),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    collected_from: date | None = Query(default=None, description="采集时间起始日期（V1.8）"),
    collected_to: date | None = Query(default=None, description="采集时间结束日期（V1.8）"),
    keyword: str | None = Query(default=None),
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> EventFacetsOut:
    """侧栏筛选选项的条数（§3.3）。

    入参与 `/events` **保持一致**：侧栏显示的数字必须就是点下去会得到的条数，
    两处参数集不同就会出现"侧栏说 12 条、列表只有 9 条"。
    """
    return monitor_service.get_event_facets(
        db,
        sector_ids=sector_ids,
        sector_unmapped=sector_unmapped,
        customer_id=customer_id,
        project_id=project_id,
        street=street,
        department=department,
        event_types=event_types,
        exclude_event_types=exclude_event_types,
        confidence=confidence,
        starred=starred,
        include_noise=include_noise,
        include_archived=include_archived,
        date_from=date_from,
        date_to=date_to,
        collected_from=collected_from,
        collected_to=collected_to,
        keyword=keyword,
    )


@router.get("/contract.md", response_class=PlainTextResponse)
def get_contract_doc_for_human(_: Principal = Depends(require_user)) -> PlainTextResponse:
    """完整对接规范（Markdown），**给登录用户看的**。

    与 `/api/ingest/contract`（给采集方，用 INGEST 令牌）读的是**同一份文件**，
    只是认证方式不同：

    | 端点 | 认证 | 给谁 |
    |------|------|------|
    | `/api/ingest/contract` | `INGEST_TOKEN` | 采集器 / Agent |
    | `/api/monitor/contract.md` | 登录会话 | 人（在界面上想细看规范时） |

    为什么要给人也开一个：界面空状态里给出了契约规范的地址，而那个人是
    **登录用户、手里没有 INGEST 令牌** —— 若只给 `/api/ingest/` 那个地址，
    他点开会得到 403，看起来像"文档不让看"。

    为什么是 Markdown 原文而不是渲染成页面：这份文档的价值在于**可复制**
    （里面的示例代码、提示词都要被拿走用）。渲染成 HTML 反而妨碍复制。
    """
    try:
        text = ingest_contract.read_contract_doc()
    except FileNotFoundError as exc:
        logger.error("对接规范文档不可用：%s", exc)
        raise BusinessError(str(exc), status_code=503) from exc

    return PlainTextResponse(text, media_type="text/markdown; charset=utf-8")


@router.get("/contract", response_model=IngestContractOut)
def get_ingest_contract(
    request: Request,
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> IngestContractOut:
    """采集契约的完整规范（ADR-008）。

    工作台的定位是「契约定义者 + 纯展示框架」，所以它必须能说清"怎么把数据接进来"。
    看板空状态的引导内容与给 Agent 的提示词**全部从这里取**，前端不硬编码 ——
    硬编码的契约说明会**静默过期**（加了个字段、文案没跟上，没人会报错，
    直到有人照着写采集器才发现对不上）。

    地址的口径：**库内覆盖值（系统设置）> 请求上下文自动推断**，
    由 `services/settings.effective_public_url` 统一解析（唯一来源）。
    推断这条路径依赖 uvicorn 的 proxy headers —— 反代终止 TLS 时，
    不信任 `X-Forwarded-Proto` 会把 https 推断成 http（见 deploy/Dockerfile）。
    """
    base_url, _source = settings_service.effective_public_url(db, request)
    return IngestContractOut(**ingest_contract.build_spec(base_url=base_url))


@router.get("/projects", response_model=ProjectListOut)
def list_projects(
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> ProjectListOut:
    """项目池（只读，§3.2，ADR-010）。

    返回扁平 `items` + 按**板块**折叠的 `sectors`（项目数）。`chain` / `track`
    已废弃，不再返回。
    """
    return monitor_service.list_projects(db)


@router.get("/projects/template", response_class=PlainTextResponse)
def get_projects_template(
    _: Principal = Depends(require_user),
) -> PlainTextResponse:
    """项目池导入模板（CSV，UTF-8 BOM，表头 + 1 行示例）。

    模板是静态的，**不要求池内已有任何项目**。
    """
    return PlainTextResponse(
        monitor_service.get_project_csv_template(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=projects-template.csv"},
    )


@router.get("/projects/export", response_class=PlainTextResponse)
def export_projects(
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> PlainTextResponse:
    """导出当前项目池为 CSV（与模板、导入同列同序；Excel 直开不乱码）。"""
    return PlainTextResponse(
        monitor_service.export_projects_csv(db),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=projects.csv"},
    )


@router.post("/projects/import")
async def import_projects(
    file: UploadFile = File(description="CSV 文件（UTF-8 或 GBK，表头见模板）"),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> dict:
    """CSV 导入项目池（**逐行幂等 upsert**，业务键=项目名）。

    校验失败的行只报该行、其余行照常入库（不整批回滚），返回
    `created / updated / skipped / failed / errors[{row, name, reason}]`。
    """
    # 中文 Windows 版 Excel 另存的「CSV」默认是 GBK：显式 UTF-8 → GBK 回落，
    # 两种都失败才报错（不再用 errors="replace" 把乱码静默入库）。同合同导入。
    try:
        raw = tabular.decode_csv_bytes(await file.read())
    except ValueError as exc:
        raise BusinessError(
            "无法解码 CSV：已尝试 UTF-8 与 GBK，请另存为 UTF-8 后重试"
        ) from exc
    result = monitor_service.import_projects_csv(db, raw, actor=principal.name)
    db.commit()
    return result


@router.get("/projects/backup", response_model=None)
def backup_projects(
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> dict:
    """JSON 备份项目池 + 区域设置（**备份/迁移**次级通道，含项目 `id`）。"""
    return monitor_service.backup_projects(db)


@router.post("/projects/restore")
def restore_projects(
    payload: dict,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> dict:
    """从 JSON 备份**全量恢复**项目池（覆盖式替换，即原 `import` 语义）。"""
    result = monitor_service.restore_projects(db, payload, actor=principal.name)
    db.commit()
    return result


@router.get("/projects/{project_id}", response_model=ProjectDetailOut)
def get_project_detail(
    project_id: str,
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> ProjectDetailOut:
    """项目详情聚合视图（V0.3 §3.3）。"""
    return monitor_service.get_project_detail(db, project_id)


@router.post("/projects", response_model=ProjectDetailOut, status_code=201)
def create_project(
    payload: ProjectCreateIn,
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> ProjectDetailOut:
    """新增项目（D100 编辑器）。id 由系统从项目名自动生成，无需人工填。"""
    monitor_service.create_project(db, payload)
    db.commit()
    return monitor_service.get_project_detail(db, payload.id)


@router.put("/projects/{project_id}", response_model=ProjectDetailOut)
def update_project(
    project_id: str,
    payload: ProjectEditIn,
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> ProjectDetailOut:
    """编辑项目（D100 编辑器）。"""
    monitor_service.update_project(db, project_id, payload)
    db.commit()
    return monitor_service.get_project_detail(db, project_id)


@router.post("/projects/{project_id}/toggle-active")
def toggle_project_active(
    project_id: str,
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> dict:
    """停用/启用项目（停用≠删除）。"""
    result = monitor_service.toggle_project_active(db, project_id)
    db.commit()
    return result


@router.post("/projects/batch-active", response_model=ProjectBatchActiveOut)
def batch_set_project_active(
    payload: ProjectBatchActiveIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> ProjectBatchActiveOut:
    """批量启用/停用项目（幂等，一次操作一条审计）。

    这是「批量停用只能改库」这条绕过路径的正式入口：不存在的 id 记入 `missing`，
    不中断其余 id、也不返回 500。停用 ≠ 删除，历史事件的项目关联保留。
    """
    result = monitor_service.batch_set_project_active(
        db, payload.ids, payload.is_active, actor=principal.name
    )
    db.commit()
    return ProjectBatchActiveOut(**result)


@router.get("/region", response_model=RegionOut)
def get_region(
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> RegionOut:
    """区域设置（名称+街道白名单）。"""
    return monitor_service.get_region(db)


@router.put("/region", response_model=RegionOut)
def update_region(
    payload: RegionEditIn,
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> RegionOut:
    """编辑区域设置。"""
    monitor_service.update_region(db, payload)
    db.commit()
    return monitor_service.get_region(db)


@router.get("/status", response_model=IngestStatusOut)
def get_status(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=PAGE_SIZE_DEFAULT, ge=1, le=PAGE_SIZE_MAX_HEAVY, description="批次历史每页条数"),
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> IngestStatusOut:
    """采集状态页一次取全（概览 / 来源覆盖 / 批次历史 / 质量趋势）。

    「最近一次批次失败」会直接反映在 `freshness` 里（红色横幅），
    不受"距上次成功多久"影响 —— 失败是事实，必须立刻可见（验收 2）。
    """
    return monitor_service.get_ingest_status(db, page=page, page_size=page_size)


# ============================================================
# 事件详情 / 补关联客户 / 转商机
# ============================================================


@router.get("/events/{event_id}", response_model=MonitorEventDetail)
def get_event(
    event_id: int,
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> MonitorEventDetail:
    """事件详情：含原始数据、已转商机与「可否转商机」的判定结果。

    不可转的原因由后端给（`convert_blocked_reason`），前端直接展示 ——
    前端自己拼文案就等于把约束规则复制一份，早晚与后端漂移。
    """
    return monitor_service.get_event_detail(db, event_id)


@router.post("/events/{event_id}/link-customer", response_model=MonitorEventDetail)
def link_customer(
    event_id: int,
    payload: LinkCustomerRequest,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> MonitorEventDetail:
    """补关联客户（§4.6）—— 事件表上允许工作台写入的三个字段之一，写审计日志。

    传 `customer_id: null` 表示解除关联（误关联同样要能改回来）。
    """
    result = monitor_service.link_customer(
        db, event_id, payload.customer_id, actor=principal.name
    )
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return result


@router.post("/events/{event_id}/link-project", response_model=MonitorEventDetail)
def link_project(
    event_id: int,
    payload: LinkProjectRequest,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> MonitorEventDetail:
    """人工关联项目（对采集匹配结果的人工修正，写审计）。

    设为某项目 → 事件 `sector_id` 由该项目**继承**（ADR-010 R4）；
    传 `null` → 解除项目并把 `sector_id` 置 `null`（回到「未归类」）。
    项目不存在 → 404（`field=project_id`）。
    """
    result = monitor_service.link_project(
        db, event_id, payload.project_id, actor=principal.name
    )
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return result


@router.post("/events/{event_id}/link-sector", response_model=MonitorEventDetail)
def link_sector(
    event_id: int,
    payload: LinkSectorRequest,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> MonitorEventDetail:
    """人工直接标注板块（供「无项目但想归板块」的动态，写审计）。

    **项目优先**：事件已关联项目时返回 409（板块由项目继承，直接标注会被
    项目板块回填覆盖，等于无效操作），前端此时不应给出该入口。
    板块不存在 → 404（`field=sector_id`）。
    """
    result = monitor_service.link_sector(
        db, event_id, payload.sector_id, actor=principal.name
    )
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return result


# ============================================================
# 事件标记（加星 / 归档，§4.7）
# ============================================================


@router.post("/events/{event_id}/mark", response_model=MonitorEventDetail)
def add_mark(
    event_id: int,
    payload: MarkRequest,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> MonitorEventDetail:
    """加星 / 归档（§4.7）。**幂等**：重复标记不产生第二条记录、不重复写审计。

    与 `link-customer` 一样，这是工作台侧对**事件**的写入，但**只动独立表
    `monitor_event_marks`**，不碰事件表字段 —— 事件字段与三处人工关联修正
    （`customer_id` / `project_id` / `sector_id`）之外的采集字段仍严格只读
    （m4 §2.1 / D63）。

    ⚠️ 归档**不改变采集统计口径**（D65）：批次的 `event_count`、质量趋势的分项计数
    一律不受影响。否则"把看不顺眼的归档掉"就能把采集质量数字改好看。
    """
    result = monitor_service.add_mark(
        db, event_id, payload.kind, note=payload.note, actor=principal.name
    )
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return result


@router.delete("/events/{event_id}/mark/{kind}", response_model=MonitorEventDetail)
def remove_mark(
    event_id: int,
    kind: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> MonitorEventDetail:
    """取消标记（§4.7）。取消 = 删掉标记行，历史由审计日志留存。

    事件本身**永不删除**（M4 §7），归档只是"默认不展示"，随时可撤销。
    """
    result = monitor_service.remove_mark(db, event_id, kind, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return result


@router.post("/events/{event_id}/to-opportunity", response_model=EventToOpportunityOut)
def to_opportunity(
    event_id: int,
    payload: EventToOpportunityRequest,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> EventToOpportunityOut:
    """信号转商机（§4.3，M4 核心增量）。

    **已转过则返回既有商机、不重复创建**（验收 10）：响应里 `created=false`
    且 `message` 已含商机名，前端直接提示并跳转。
    仅高价值且非噪音的事件可转（验收 9/11），否则 400 且说明原因。
    """
    result = monitor_service.convert_to_opportunity(db, event_id, payload, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return result


# ============================================================
# 手动采集（§4.1）
# ============================================================


@router.post("/pipeline/run", response_model=PipelineRunAccepted, status_code=202)
def run_pipeline(
    payload: PipelineRunRequest,
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> PipelineRunAccepted:
    """手动触发采集（异步）。

    顺序（§4.1）：先判**是否已有批次在跑**（→409），再检查采集执行入口是否配置
    （未配置 →503，明确失败而不是假装已触发），最后预创建批次并通知执行器。
    """
    run = ingest_service.request_manual_run(db, slot=payload.slot)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return PipelineRunAccepted(
        run_id=run.id,
        slot=run.slot,
        status=run.status,
        message="已触发采集，请轮询进度（前端每 3 秒查询一次）",
    )


@router.get("/pipeline/status/{run_id}", response_model=PipelineStatusOut)
def pipeline_status(
    run_id: int,
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> PipelineStatusOut:
    """采集进度（前端每 3 秒轮询）。

    内部会先清理超时批次（>30 分钟标记失败），因此这里的 `is_terminal` 一定会在
    有限时间内为真 —— 不会出现"永远在采集中"的假象。
    """
    run = ingest_service.get_pipeline_status(db, run_id)
    terminal = ingest_service.is_terminal(run)
    if run.status == "running":
        message = "采集中…"
    elif run.status == "success":
        message = f"采集完成，新增 {run.event_count or 0} 条事件"
    elif run.status == "partial":
        message = "采集部分成功（部分来源失败），已写入可用数据"
    else:
        message = run.error_msg or "采集失败"
    return PipelineStatusOut(
        run_id=run.id,
        status=run.status,
        started_at=run.started_at,
        finished_at=run.finished_at,
        event_count=run.event_count,
        error_msg=run.error_msg,
        is_terminal=terminal,
        message=message,
    )
