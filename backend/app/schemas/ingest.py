"""跨进程采集契约的请求/响应模型（`/api/ingest/*`）。

对应 `m4-monitor.md` §2.7 与 `PROJECT_SPEC` §3.6（契约 1.5，V2.2 新增 tendering_org / winning_org）。
**这是采集层与工作台之间唯一的耦合面**，改动前请先读契约章节。

**四处刻意的取舍**：

1. **枚举字段一律声明为 `str`，不在 Pydantic 层校验**。§4.2 要求「未知枚举降级承接、
   不报错、不丢数据」。若这里用 `EventType` 校验，采集层新增一个类型就会让**整批 100 条**
   以 422 全灭 —— 恰好是契约纪律明令禁止的结果。降级逻辑因此放在服务层逐条处理
   （见 `services/ingest.py`）。

2. **`content_hash` 不在请求模型里**。§2.1 定义它「工作台计算」。指纹必须跨重启稳定、
   且与库内既有行一致；若允许上报方自定义，调用侧一次改动就会把历史事件整体重插一遍。
   Pydantic 默认忽略未声明字段，故采集层多带它也不会报错，只是不被采用。

3. **`event_count` 保留在 finish 载荷里，但不采信**。§2.3 定义它是「本次实际写入工作台的
   事件数」—— 这件事只有工作台有第一手数据。收到不一致的值时记 warning，最终以库内行数
   为准。保留该字段是为了不破坏契约形状（采集层仍可照发）。

4. **`source_group` 不做降级**。它不是判定字段，只用于分组与计数；原样保留比硬塞进一个
   错误的桶更诚实（§4.2 只点名 `event_type` / `confidence` 需要降级）。

**关于字段长度**：模型里的 `max_length` 是给采集层看的护栏，不是存储限制 ——
SQLite 不强制 VARCHAR 宽度，写长了不会报错。因此这里只在明显异常的地方设护栏
（如标题 2000 字），不按表结构逐个卡死：**一批事件因为一个字段多几个字被整批拒绝，
比存下一个略长的标题糟糕得多。**
"""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, Field

from app.enums import CONTRACT_VERSION

# ============================================================
# 批次开关
# ============================================================


class IngestRunCreate(BaseModel):
    """开启采集批次（`POST /api/ingest/runs`）。"""

    slot: str = Field(default="morning", description="morning / noon / evening / ad_hoc，原样存储")
    trigger: str = Field(
        default="scheduled",
        description=(
            "scheduled（工作台内置调度器）/ agent（Agent 驱动采集）/ manual（人工手动），"
            "原样存储。请如实填写驱动方式 —— 批次历史据此区分"
        ),
    )


class IngestRunCreated(BaseModel):
    """批次已开启。只回 id —— 采集层拿到它后续所有写入都要带上。"""

    run_id: int


# ============================================================
# 事件批量写入
# ============================================================


class IngestEventIn(BaseModel):
    """单条事件载荷（§2.7）。

    **V2.0 移除了 `is_high_value`**：自动判定不够准确，改为由人工用 star / archive
    标记来管理。工作台不再计算或存储该字段。
    """

    title: str = Field(min_length=1, max_length=2000, description="事件标题，去重指纹的组成部分")
    event_date: date = Field(description="事件发生/发布日期，去重指纹的组成部分")
    collected_at: datetime | None = Field(
        default=None,
        description="采集入库时间（V1.8可选）。不传则由工作台取入库时刻。与event_date语义不同"
    )
    source: str = Field(min_length=1, max_length=200, description="来源站点名（如「新区政府采购」）")
    source_group: str = Field(
        min_length=1,
        max_length=50,
        description=(
            "来源分组：official / procurement / intent / exchange / search。"
            "未知值原样保留。⚠️ internal 是保留值（仅工作台内部推导事件可用，契约 1.4 / ADR-009），"
            "采集器提交会被拒（400）"
        ),
    )
    event_type: str = Field(
        min_length=1,
        max_length=50,
        description="9 类之一。**未知值降级为 other**（不报错、不丢数据）",
    )
    confidence: str = Field(
        min_length=1,
        max_length=50,
        description="strong / candidate / none。**未知值降级为 none**",
    )
    is_noise: bool = Field(default=False, description="疑似误命中（如外地主体），默认不展示")
    url: str | None = Field(default=None, max_length=2000, description="原文链接")
    summary: str | None = Field(default=None, description="摘要，可为空；工作台不渲染长文")
    project_id: str | None = Field(
        default=None,
        max_length=100,
        description="命中的项目池项目 id。**不在池中时置空但不丢事件**",
    )
    chain: str | None = Field(
        default=None,
        max_length=100,
        description="遗留字段（已废弃，契约 1.6→1.7）：受理但**忽略**，不入库。新采集器不必再算",
    )
    track: str | None = Field(
        default=None,
        max_length=100,
        description="遗留字段（已废弃，契约 1.6→1.7）：受理但**忽略**，不入库。事件板块由命中项目继承",
    )
    street_scope: str | None = Field(
        default=None,
        max_length=50,
        description=(
            "按街道 / 片区标注。**取值由采集侧的区域配置决定，工作台不预设、不校验**"
            "（原先这里写的是某些具体街道名 —— 那是区域特定内容，换个片区就全错）"
        ),
    )
    department: str | None = Field(default=None, max_length=100, description="匹配到的新区部门")
    tendering_org: str | None = Field(
        default=None,
        max_length=200,
        description=(
            "招标/采购单位（V2.2，契约1.5新增，可选）。详情重点区展示；"
            "未提供时界面回落显示 department（历史数据兼容）"
        ),
    )
    winning_org: str | None = Field(
        default=None,
        max_length=200,
        description=(
            "中标/成交/签约单位（V2.2，契约1.5新增，可选）。"
            "仅 result / signing 类型在界面展示（卡片与详情）；其他类型即使有值也不展示"
        ),
    )
    raw_data: dict | None = Field(default=None, description="采集层原始记录，便于溯源与未知枚举回填")


class IngestEventsIn(BaseModel):
    """批量写入事件（`POST /api/ingest/events`）。

    每批 ≤100 条（§2.7）。超限直接 422：这不是「降级承接」的场景，
    而是调用方该分片却没分片 —— 静默接受会让单请求事务无限膨胀。
    """

    contract_version: str = Field(default=CONTRACT_VERSION, description="契约版本，变更需向后兼容并记录 ADR")
    run_id: int = Field(description="目标批次 id，由 POST /api/ingest/runs 返回")
    events: list[IngestEventIn] = Field(min_length=1, max_length=100)


class IngestEventsResult(BaseModel):
    """批次写入结果（§4.2 的「新增 N 条 / 跳过 M 条 / 失败 K 条」）。

    `skipped` 是重复跳过；`failed` 是逐条写入失败（含失败原因），
    两者必须分开报 —— 把它们合并成一个「未写入」会让人分不清是幂等生效还是真出错。
    """

    run_id: int
    received: int = Field(description="本批提交条数")
    created: int = Field(description="实际新增条数")
    skipped: int = Field(description="因内容指纹重复而跳过")
    failed: int = Field(default=0, description="写入失败条数（见 errors）")
    errors: list[dict] = Field(default_factory=list, description="失败明细：下标 + 标题 + 原因")


# ============================================================
# 批次结束
# ============================================================


class IngestRunFinish(BaseModel):
    """结束批次并回传统计（`POST /api/ingest/runs/{id}/finish`，§2.3）。

    `status` 未知时服务层降级为 `partial`（终态，且不清空已写入的事件），
    而不是拒绝 —— 批次必须落到一个终态，否则会永远显示「采集中」并挡住后续采集。
    """

    status: str = Field(description="success / partial / failed；未知值降级为 partial")
    source_counts: dict[str, int] | None = Field(
        default=None, description="各来源分组原始条数，如 {official: 20, procurement: 33}"
    )
    merged_count: int | None = Field(default=None, ge=0, description="归一化处理后的合并事件数")
    strong_hits: int | None = Field(default=None, ge=0, description="confidence=strong 的事件数")
    candidate_hits: int | None = Field(default=None, ge=0, description="confidence=candidate 的事件数")
    noise_blocked: int | None = Field(default=None, ge=0, description="被判定为噪音而拦截的事件数")
    source_count: int | None = Field(default=None, ge=0, description="本次参与采集的来源数")
    event_count: int | None = Field(
        default=None,
        ge=0,
        description="采集层上报的写入条数；**工作台以自身库内行数为准**，不一致时记 warning",
    )
    failed_sources: list[dict] | None = Field(default=None, description="失败来源清单：来源名 + 错误摘要")
    error_msg: str | None = Field(default=None, description="批次级失败原因摘要")


# ============================================================
# 项目池同步
# ============================================================


class IngestProjectIn(BaseModel):
    """单个项目（`POST /api/ingest/projects`，`PROJECT_SPEC` §3.6 v0.5）。

    `sector` 是**板块归属的直接载体**：提供则解析为项目所属板块；不传时工作台
    回落到自己的区域 profile 取值。**赛道（`track`）/ 片区链（`chain`）已废弃**
    （ADR-010 R3），转为可选遗留字段：旧采集器仍可提交，工作台受理但忽略。
    """

    id: str = Field(min_length=1, max_length=50, description="项目标识（如 wangmuxu），跨进程稳定业务键")
    name: str = Field(min_length=1, max_length=200)
    priority: str = Field(min_length=1, max_length=10, description="A / B / C")
    chain: str | None = Field(
        default=None,
        max_length=100,
        description="遗留字段（已废弃）：受理但忽略，不入库",
    )
    track: str | None = Field(
        default=None,
        max_length=100,
        description="遗留字段（已废弃）：受理但忽略，不入库。板块由 `sector` 表达",
    )
    aliases: list[str] | None = Field(default=None, description="别名列表，供采集层匹配用")
    sector: str | None = Field(default=None, max_length=100, description="项目所属板块名（可选）；缺失则回落 profile")
    geography_anchors: list[str] | None = Field(default=None, description="地理锚点")
    entity_anchors: list[str] | None = Field(default=None, description="主体锚点")
    stage: str | None = Field(
        default=None,
        max_length=20,
        description="项目阶段: planning/filing/construction/completed/operation（V0.3，D110）",
    )
    description: str | None = Field(default=None, description="项目简述（V0.3，D108）")


class IngestProjectsIn(BaseModel):
    """全量同步项目池（**覆盖式幂等**）。

    语义是「这份清单就是当前的项目池」：清单里没有的项目会被**停用**
    （`is_active=False`，不删除 —— 历史事件的 `project_id` 外键指向它们，
    删除会把历史记录的关联抹掉）。
    """

    contract_version: str = Field(default=CONTRACT_VERSION)
    projects: list[IngestProjectIn] = Field(default_factory=list)


class IngestProjectsResult(BaseModel):
    total: int = Field(description="本次提交的项目数")
    created: int
    updated: int
    deactivated: int = Field(description="因不在本次清单中而被停用的项目数")
    backfilled_events: int = Field(
        default=0,
        description=(
            "本次同步顺带**按项目回填**了板块的历史事件数。"
            "事件 `sector_id` 继承自匹配到的项目，所以项目板块后补上时已有数据不会自动更新 —— "
            "而真实部署顺序常常是「先跑采集（项目还没板块）→ 再补板块」。"
            "回填把事件板块校正为「有项目则取项目 sector_id，无项目则 NULL（未归类）」。"
            "若此数 > 0，说明有一批历史事件刚刚才归到板块上"
        ),
    )
