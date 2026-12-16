"""采集契约的自描述（`PROJECT_SPEC` §3.6 / ADR-008）。

## 为什么要有这个模块

ADR-008 把工作台定位为「契约定义者 + 纯展示框架」。这个定位带来一个硬需求：
**框架必须能说清"怎么接进来"** —— 否则新部署者打开看板看到空白，只能去翻源码。

而在本模块之前，"怎么接进来"这件事的知识散落在四个地方：
PRD §2.7、SPEC §3.6、`schemas/ingest.py` 的字段注释、以及采集层的实现。
想让第三方（或 Agent）自行实现一个采集器，**没有一份完整、可机器读取的规范**。

## 字段表是**从 Pydantic 模型生成的**，不是手抄的

这是本模块最重要的设计点。手抄一份字段表 = 契约一改它就过期，
而过期的表现是**静默的**（引导文案里少了一个字段，没人会报错，直到有人照着写采集器失败）。

所以：
- **字段名、必填性、长度限制、描述** → 全部从 `schemas/ingest.py` 的模型读出
- **业务注解**（谁负责算这个字段、有什么坑）→ 补一份 `_FIELD_NOTES`，按字段名索引
- 测试断言**每个模型字段都有注解** —— 新增字段时会强制补上说明，不会漏

`_FIELD_NOTES` 而不是"全部塞进 Pydantic description"的理由：那些注解是**给对接方看的**
（如"这个字段必须由采集侧算，工作台不会替你算"），写进 description 会污染 API 文档的字段说明。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from app.enums import (
    CONTRACT_VERSION as _ENUMS_CONTRACT_VERSION,
    Confidence,
    EventType,
    IngestSlot,
    IngestStatus,
    IngestTrigger,
    SourceGroup,
)
from app.schemas.ingest import IngestEventIn, IngestRunCreate, IngestRunFinish

#: 当前契约版本。**数值来源为 `app/enums.py` 的 `CONTRACT_VERSION`**（上面已导入），
#: 此处保留同名符号以便 `services/*` 内部引用；`schemas/ingest.py` 的默认值同样引用
#: enums 的那个常量，三者同源。改动需向后兼容并记录 ADR（`PROJECT_SPEC` §3.6 契约纪律）。
#: 1.3 → 1.4（ADR-009 / D94）：`source_group` 新增保留值 `internal`，
#: 采集器提交被拒（400）。次要版本变更，旧采集器兼容（仅 warning）。
#: 1.4 → 1.5（m4 V2.2）：新增**可选**字段 `tendering_org`（招标/采购单位）与
#: `winning_org`（中标/成交/签约单位，仅 result/signing 类型界面展示）。向后兼容。
#: 1.5 → 1.6（m4c D105）：`trigger` 枚举新增 `agent`（Agent 驱动采集）；
#: 次要版本变更，旧采集器照常工作。
#: 1.6 → 1.7（ADR-010 R3/R4）：`track`（赛道）/ `chain`（片区链）转 **deprecated**
#: —— 旧采集器仍可提交，工作台**受理但忽略**（不报错、不入库）；事件的板块归属改由
#: 匹配到的项目继承（`event.project_id → project.sector_id`），无项目者标「未归类」。
#: 向后兼容（主版本仍为 1），仅记 warning。
CONTRACT_VERSION = _ENUMS_CONTRACT_VERSION

#: 工作台支持的**主版本**。契约协商只比较主版本，见 `check_version`。
SUPPORTED_MAJOR = 1

#: 完整对接规范的 HTTP 路径（**不是文件路径**，理由见 `build_agent_prompt`）。
#: 放在 `/api/ingest/` 前缀下是刻意的：Agent 已经有 `INGEST_TOKEN`，
#: 拿同一个令牌就能自取完整规范，不需要额外的凭据或文件访问权。
CONTRACT_DOC_ROUTE = "/api/ingest/contract"

#: 项目池的读取路径（**读工作台数据库**，D99/D108）。项目池是**板块经营的战略地图**，
#: 匹配基准（别名 / 地理锚点 / 主体锚点）是其**附带能力** —— 但做匹配仍必须先取它。
#: 与 `CONTRACT_DOC_ROUTE` 同理挂在 `/api/ingest/` 下，用同一个令牌。
PROJECTS_ROUTE = "/api/ingest/projects"

#: 规范文档在仓库里的相对位置（相对于仓库根）。
CONTRACT_DOC_RELATIVE = ("docs", "COLLECTOR-CONTRACT.md")


# ============================================================
# 完整规范文档（Markdown）的定位与读取
# ============================================================


def resolve_contract_doc_path() -> Path | None:
    """找 `docs/COLLECTOR-CONTRACT.md`。找不到返回 None。

    ## 为什么要按候选路径找

    后端在**不同部署形态下**的目录深度不一样：

    | 形态 | 后端所在 | 文档所在 |
    |------|---------|---------|
    | 源码直接跑 | `<repo>/backend` | `<repo>/docs/` |
    | 容器 | `/app/backend` | `/app/docs/`（需 Dockerfile COPY） |

    两者的相对关系其实一样（都是上一级的 `docs/`），所以主要候选就是它。
    另外给一个环境变量覆盖，便于把文档放到别处。

    ⚠️ **容器镜像必须包含 `docs/`** —— `deploy/Dockerfile` 里显式 COPY 了它。
    若哪天有人删掉那行，本函数会返回 None，端点给出可操作的报错（而不是 500），
    并有测试盯着（`test_contract_doc_is_deployable`）。
    """
    override = os.environ.get("CONTRACT_DOC_PATH", "").strip()
    candidates: list[Path] = [Path(override)] if override else []

    # app/services/ingest_contract.py → parents[0]=services, [1]=app, [2]=backend, [3]=仓库根
    backend_dir = Path(__file__).resolve().parents[2]
    repo_root = backend_dir.parent
    candidates += [
        repo_root.joinpath(*CONTRACT_DOC_RELATIVE),
        backend_dir.joinpath(*CONTRACT_DOC_RELATIVE),
        Path("/app").joinpath(*CONTRACT_DOC_RELATIVE),
    ]

    return next((path for path in candidates if path.is_file()), None)


def read_contract_doc() -> str:
    """读完整规范文档。**读不到时抛 `FileNotFoundError`**（由调用方转成可操作的报错）。

    不做静默降级（比如返回一段"文档不可用"的占位文本）—— 那会让 Agent 以为
    自己拿到了完整规范，照着写却缺字段，比明确失败糟得多。
    """
    path = resolve_contract_doc_path()
    if path is None:
        tried = "、".join(str(Path(__file__).resolve().parents[2].parent.joinpath(*CONTRACT_DOC_RELATIVE)))
        raise FileNotFoundError(
            f"找不到对接规范文档（{Path(*CONTRACT_DOC_RELATIVE)}）。"
            f"已尝试仓库根与容器路径（如 {tried}）。"
            "若你是在容器里运行：确认镜像包含 docs/ 目录（deploy/Dockerfile 里有 COPY docs/）。"
            "若自定义了位置：用环境变量 CONTRACT_DOC_PATH 指定。"
        )
    return path.read_text(encoding="utf-8")


# ============================================================
# 字段注解（补充 Pydantic 模型里没有的业务信息）
# ============================================================

_FIELD_NOTES: dict[str, dict[str, str]] = {
    # --- 采集批次 ---
    "slot": {
        "owner": "采集侧",
        "note": (
            "采集时段，原样存储用于批次历史分组。取值：morning=早报 / noon=午报 / "
            "evening=晚报 / ad_hoc=临时 / 补跑。**按实际运行时段选** —— "
            "固定时段跑就填对应值，拿不准或临时补跑用 ad_hoc"
        ),
    },
    "trigger": {
        "owner": "采集侧",
        "note": "scheduled=工作台内置调度器；agent=Agent 驱动采集；manual=人工手动。**请如实填写驱动方式**",
    },
    # --- 事件：必填 ---
    "title": {
        "owner": "采集侧",
        "note": "与 event_date 一起构成去重指纹。**不要为了好看改写标题** —— 改了就会被当成新事件重复入库",
    },
    "event_date": {
        "owner": "采集侧",
        "note": "事件发生/发布日期，**不是抓取时间**。补跑历史数据时填真实日期",
    },
    "collected_at": {
        "owner": "采集侧（可选）",
        "note": "采集入库时间（V1.8新增）。**可选** —— 不传时工作台自动取入库时刻。与 event_date 语义不同：event_date 是事件发生日期，collected_at 是事件进入工作台的时刻",
    },
    "source": {
        "owner": "采集侧",
        "note": "来源站点 / 渠道名（如「某政府采购网」「某交易平台」），人看的、用于溯源展示。会直接显示在看板上",
    },
    "source_group": {
        "owner": "采集侧",
        "note": "**不降级**：未知值原样保留（它只用于分组计数，不是判定字段）",
    },
    "event_type": {
        "owner": "采集侧",
        "note": "**未知值降级为 other**，不报错不丢数据。建议给出准确值 —— 类型影响展示与统计",
    },
    "confidence": {
        "owner": "采集侧（匹配的产物）",
        "note": "**未知值降级为 none**（最保守档，不会被误判为有匹配）",
    },
    "is_noise": {
        "owner": "采集侧",
        "note": "疑似误命中（如外地主体）。判 true 的事件默认不展示。**与「归档」语义不同**（归档是人的主观批注）",
    },
    # --- 事件：可选 ---
    "url": {
        "owner": "采集侧",
        "note": "原文链接。看板上有显式「查看原文」按钮。**拿不到就留空**，不要编造",
    },
    "summary": {"owner": "采集侧", "note": "要点即可（≤400 字），不要整篇搬运 —— 看板不渲染长文"},
    "project_id": {
        "owner": "采集侧（匹配的产物）",
        "note": (
            "命中项目池的 id。**不在池中时留空但事件照收**；事件板块由命中项目继承。"
            "**采集侧仍应主动匹配**：工作台只在你留空时做一层**保守兜底**"
            "（确定性纯函数、只补空、绝不覆盖），命中记于 `raw_data._workbench_auto_match`，"
            "那是兜底而非替你做的判断，不要依赖它"
        ),
    },
    "chain": {
        "owner": "采集侧",
        "note": "遗留字段（已废弃，契约 1.7）：**受理但忽略**，不入库。新采集器不必再填",
    },
    "track": {
        "owner": "采集侧",
        "note": "遗留字段（已废弃，契约 1.7）：**受理但忽略**，不入库。板块由命中项目继承，不再由 track 推导",
    },
    "street_scope": {
        "owner": "采集侧",
        "note": "按街道 / 片区标注。**取值由采集侧的区域配置决定，工作台不预设**。判不出来就省略，不要猜",
    },
    "department": {"owner": "采集侧", "note": "匹配到的新区部门，可为空"},
    "tendering_org": {
        "owner": "采集侧",
        "note": "招标/采购单位（契约1.5可选）。详情重点区展示；未提供时界面回落显示 department。从公告标题或正文提取，拿不到就留空",
    },
    "winning_org": {
        "owner": "采集侧",
        "note": "中标/成交/签约单位（契约1.5可选）。**仅 result / signing 类型在界面展示**；从结果公告/签约信息提取，拿不到就留空",
    },
    "raw_data": {
        "owner": "采集侧",
        "note": "原始记录，便于溯源。**未知枚举的原始值会被工作台追加写入 `_downgraded` 字段**（用于将来回填）",
    },
}

#: 契约里**由工作台计算**的字段。列出来是为了让对接方知道"这些你不用管"。
_WORKBENCH_COMPUTED: list[dict[str, str]] = [
    {"field": "content_hash", "note": "去重指纹 = 「标题 + 事件日期」的 SHA-256。**不要自己算也不要上报**：调用侧一次改动会把历史事件整体重插"},
    {"field": "sector_id", "note": "事件所属板块。**由工作台按命中项目继承**（`project_id → project.sector_id`）；没有匹配项目时为 NULL（未归类）。采集侧不要上报，也没有这个字段"},
    {"field": "event_count", "note": "批次实际写入条数。**以工作台库内行数为准**，上报值不一致时只记 warning"},
]


def _constraint(info: Any, attribute: str) -> Any:
    """从 Pydantic v2 的 `FieldInfo.metadata` 里取约束值（如 max_length）。

    Pydantic v2 把约束放在 metadata 列表里（`MaxLen(max_length=2000)` 这类对象），
    没有直接属性，只能扫一遍 —— 写成函数是为了不把这个细节散到各处。
    """
    for item in getattr(info, "metadata", []) or []:
        value = getattr(item, attribute, None)
        if value is not None:
            return value
    return None


def _describe_model(model: Any) -> list[dict[str, Any]]:
    """把 Pydantic 模型转成字段规范列表。

    生成的字段集**必然**与模型一致 —— 这是本模块防漂移的核心。
    """
    fields: list[dict[str, Any]] = []
    for name, info in model.model_fields.items():
        notes = _FIELD_NOTES.get(name, {})
        fields.append(
            {
                "name": name,
                "required": info.is_required(),
                "type": str(info.annotation).replace("typing.", ""),
                "max_length": _constraint(info, "max_length"),
                "min_length": _constraint(info, "min_length"),
                "description": (info.description or "").split("。")[0] or None,
                "owner": notes.get("owner", "采集侧"),
                "note": notes.get("note"),
            }
        )
    return fields


# ============================================================
# 枚举与降级规则
# ============================================================


def _enum_values(enum_cls: Any) -> list[str]:
    return [member.value for member in enum_cls]


def build_enums() -> dict[str, dict[str, Any]]:
    """枚举取值表。**从 `app.enums` 生成**，不手抄。"""
    return {
        "event_type": {
            "values": _enum_values(EventType),
            "degrade_to": EventType.OTHER.value,
            "note": "10 类。前 7 类为「机会类」（含 renewal 存量到期提醒），后 3 类为「背景类」",
            "opportunity_values": [
                EventType.INTENT.value,
                EventType.PROCUREMENT.value,
                EventType.RESULT.value,
                EventType.BUDGET.value,
                EventType.SIGNING.value,
                EventType.CONSTRUCTION.value,
                EventType.RENEWAL.value,
            ],
        },
        "confidence": {
            "values": _enum_values(Confidence),
            "degrade_to": Confidence.NONE.value,
            "note": "匹配可信度。none 是最保守档，表示未匹配",
        },
        "source_group": {
            "values": _enum_values(SourceGroup),
            "degrade_to": None,
            "note": "**不降级**：只用于分组计数，未知值原样保留",
        },
        "street_scope": {
            # ⚠️ **刻意不列取值**。
            #
            # 这个字段原先取一个街道枚举（区域特定街道名）——
            # 但那是**区域特定内容**：换个片区它就全是错的，而工作台把它写死在代码里，
            # 等于替使用方规定了"你这片区应该按什么划分"（ADR-008 之后这不该由工作台决定）。
            #
            # 事实核查也支持这么做：工作台**自己不用这个字段**做任何业务逻辑
            # （该枚举已随区域脱敏删除），字段类型是自由 `str`、
            # 不做校验。既然不校验、不使用，列出一份具体取值就只是误导。
            #
            # 真实取值由采集侧的区域知识决定（参考实现里它在
            # `pipeline/config/region/sources.json` 的 `region.streets`）。
            "values": None,
            "free_text": True,
            "degrade_to": None,
            "note": (
                "**取值由采集侧决定**（如按街道 / 片区划分），工作台原样存储、不做校验。"
                "拿不准就留空，不要猜"
            ),
        },
        "slot": {
            "values": _enum_values(IngestSlot),
            "degrade_to": None,
            "note": (
                "采集时段：morning=早报 / noon=午报 / evening=晚报 / ad_hoc=临时 / 补跑。"
                "**按实际运行时段填**，拿不准或临时补跑用 ad_hoc"
            ),
        },
        "trigger": {"values": _enum_values(IngestTrigger), "degrade_to": None, "note": "触发方式"},
        "run_status": {
            "values": _enum_values(IngestStatus),
            "degrade_to": IngestStatus.PARTIAL.value,
            "note": "未知值降级为 partial（终态）。**批次必须落到终态**，否则会永远占着「采集中」并挡住后续采集",
        },
    }


# ============================================================
# 接口与时序
# ============================================================


def build_matching() -> dict[str, Any]:
    """匹配指引：**做匹配所需的一切**（ADR-008 的一个修正）。

    ## 为什么需要这一段

    原先契约只说了"`project_id` / `confidence` 由你自己算"，却**没给算所需的输入**
    —— 项目池（有哪些项目、每个项目的别名与锚点）只能靠 Agent 碰巧能访问到仓库文件。
    实测后果：用户让 Agent 跑了一轮 127 条，只有 6 条匹配上项目 ——
    因为它手里没有项目池可对照（那 6 条多半是靠常识碰上的）。

    这与"工作台不预设采集范围"不冲突：**工作台不规定采什么，但必须提供匹配的基准**
    —— 否则就是把一件做不到的事推给对方。

    ## 项目池从数据库读（V0.3，D99/D108）

    匹配需要 `geography_anchors` / `entity_anchors` 两个锚点。V0.3 之前 `projects`
    表刻意不存锚点、接口只能读 profile 文件；M4c（D99）之后**锚点已以 JSON 列入库**，
    本接口直接**读库**。profile 文件（`projects.seed.json`）降级为
    **首启种子 + 导入导出迁移通道**（D107），不再是运行期权威源 ——
    因此采集侧拿到的始终是工作台库内那一份基准，两边一致。
    """
    return {
        "projects_endpoint": PROJECTS_ROUTE,
        "projects_note": (
            "**做匹配前必须先取**。返回完整项目池：每个项目的 aliases（别名）、"
            "geography_anchors（地理锚点）、entity_anchors（主体锚点）用于判断是否命中；"
            "命中后把项目的 `id` 填进事件的 `project_id`。"
            "项目还带 `sector`（板块）——事件板块由工作台按命中项目继承，采集侧不用管。"
            "用同一个 INGEST_TOKEN 取。"
        ),
        "why_needed": (
            "工作台**不做匹配**（它不认识你的来源），但匹配的基准由它提供 —— "
            "没有项目池就无法判断某条信息属于哪个项目"
        ),
        "method": [
            "别名命中 ×3 分，地理锚点命中 ×2 分，主体锚点命中 ×1 分，标题里出现别名 ×1 分",
            "strong：总分 ≥ 8 且「别名 / 地理 / 主体」三类信号都至少命中一次",
            "candidate：有主体锚点命中且两类信号且总分 ≥ 6；或三类信号且总分 ≥ 8",
            "none：其余情况",
        ],
        "method_caveats": [
            "判据是「信号类别齐不齐」，不只是堆分数 —— 同一个别名反复出现不等于可信",
            "命中全国性主体（如央企总部）但无任何本片区地理锚点时，应判 is_noise=true",
            "这是一套**参考规则**（采集侧参考实现所用，阈值由真实数据调出）；"
            "你可以用更好的办法，工作台只校验字段，不校验你用什么算法",
        ],
        "confidence_levels": {
            "strong": "组合证据充分（三类信号齐），可直接当商机线索看",
            "candidate": "部分命中，需要人工判断",
            "none": "未匹配。**仍然会被接收并展示**，只是没有项目归属",
        },
        "workbench_side": (
            "工作台只做一件事：按你命中并填入的 `project_id`，把项目的板块（`sector`）"
            "继承给事件。**你只负责命中项目、填 `project_id`**；命中不到就留空，"
            "事件照收，只是界面标「未归类」。"
            "⚠️ **采集侧仍应主动匹配**：工作台只在你留空（`project_id` 为空）时做一层"
            "**保守兜底** —— 确定性纯函数、只补空、绝不覆盖，命中记于 "
            "`raw_data._workbench_auto_match`。它是防漏配的安全网，不是替你完成匹配。"
        ),
    }


def build_endpoints() -> list[dict[str, str]]:
    return [
        {
            "step": "准备",
            "method": "GET",
            "path": PROJECTS_ROUTE,
            "purpose": "**做匹配前先取项目池**（读库，D99）：板块经营的战略地图，匹配基准（别名 / 地理锚点 / 主体锚点）为其附带能力",
            "returns": "项目池（含每个项目的板块 sector 与锚点）",
        },
        {
            "step": "1",
            "method": "POST",
            "path": "/api/ingest/runs",
            "purpose": "开启一个采集批次，拿到 run_id（后续两次调用都要带上它）",
            "returns": "`{run_id}`",
        },
        {
            "step": "2",
            "method": "POST",
            "path": "/api/ingest/events",
            "purpose": "批量写事件，**每批 ≤100 条**。按 content_hash 幂等去重",
            "returns": "`{received, created, skipped, failed, errors}`",
        },
        {
            "step": "3",
            "method": "POST",
            "path": "/api/ingest/runs/{run_id}/finish",
            "purpose": "结束批次，回传状态与统计计数。**必须调用** —— 不调用则批次永远停在 running",
            "returns": "批次完整记录",
        },
        {
            "step": "可选",
            "method": "PUT",
            "path": "/api/ingest/projects/{id}",
            "purpose": "单项目 upsert（D101，幂等 by id）。**Agent 日常维护项目池的通道**：新增项目或修正锚点时调用（`sector` 可选，停用仅人可操作）",
            "returns": "更新后的单个项目",
        },
        {
            "step": "部署期",
            "method": "POST",
            "path": "/api/ingest/projects",
            "purpose": "全量替换项目池（覆盖式幂等）。**已退役为种子 / 迁移工具**（D101），Agent 日常不再使用",
            "returns": "`{total, created, updated, deactivated, backfilled_events}`",
        },
        {
            "step": "清理",
            "method": "DELETE",
            "path": "/api/ingest/runs/{run_id}",
            "purpose": "删除一个批次的全部事件及批次记录。**不可逆**。用于测试清理或误采集整批回滚",
            "returns": "`{run_id, deleted_events}`",
        },
        {
            "step": "清理",
            "method": "DELETE",
            "path": "/api/ingest/events/{event_id}",
            "purpose": "删除单条事件。**不可逆**。用于精确清除误入库的无关信息",
            "returns": "`{event_id, deleted}`",
        },
    ]


def build_flow() -> list[str]:
    return [
        "开启批次：POST /api/ingest/runs → 拿到 run_id",
        "写入事件：POST /api/ingest/events（可多次，每批 ≤100 条）",
        "结束批次：POST /api/ingest/runs/{run_id}/finish —— **无论成功失败都要调**",
        "看板即可见：打开 /monitor，事件按事件日期倒序展示",
    ]


def build_disciplines() -> list[dict[str, str]]:
    return [
        {
            "title": "绝不编造",
            "detail": "标题、URL、日期、金额必须在来源页面上真实存在。宁可少报，不可假报。"
            "工作台会用内容指纹去重，但**去重挡不住编造** —— 编造的数据看起来跟真的一样。",
        },
        {
            "title": "批次必须落终态",
            "detail": "无论成功、部分失败还是完全失败，都要调 finish。"
            "漏调会让批次永远停在 running，从而挡住后续所有采集（工作台只允许一个批次在跑）。",
        },
        {
            "title": "未知枚举降级承接",
            "detail": "event_type 未知 → other，confidence 未知 → none。"
            "工作台**不会因为你送了新枚举而拒绝整批** —— 这是刻意的，为了两侧版本不同步时也不丢数据。",
        },
        {
            "title": "匹配由采集侧完成",
            "detail": "project_id / confidence / is_noise 都要你算好再提交。"
            "工作台不做匹配 —— 它不认识你的来源，也没有匹配规则。"
            "命中项目后，事件的板块归属由工作台按该项目继承，你不用管板块。"
            "工作台仅在你把 project_id 留空时做一层**保守兜底**（确定性纯函数、只补空、"
            "绝不覆盖，命中记于 raw_data._workbench_auto_match）—— 那是防漏配的安全网，"
            "**不要因为知道有它就把匹配省掉**。",
        },
        {
            "title": "重复提交是安全的",
            "detail": "同一份数据重复提交只会被跳过（响应里的 skipped 计数）。"
            "因此重试、重跑、补跑都不需要先清理数据。",
        },
        {
            "title": "来源成败都要留痕",
            "detail": "失败的来源要写进 finish 的 failed_sources。"
            "静默跳过会让「信息长期不更新」无法被发现 —— 那是本项目记录过的事故。",
        },
    ]


def build_example_events() -> dict[str, Any]:
    """一个可直接照抄的请求体示例。

    ⚠️ **刻意用中性内容，不出现任何真实区域信息**（ADR-008）。

    这个示例会被 Agent 读到并模仿。原先它写的是真实区域地名与链名
    （如具体街道名、片区链名）——
    那等于告诉 Agent"照这些填"，而换个片区它们全是错的；更糟的是它带着
    `raw_data.list_id: "agent_contribution"`（那是某个采集器实现的内部标识，
    **不是契约的一部分**），照着抄会让人以为必须传这个字段。

    现在：标题 / 来源 全部是明显的占位表述，
    且只包含契约里真实存在的字段 —— 照抄它不会踩到任何实现细节。
    板块归属不在事件载荷里（由工作台按 `project_id` 继承）。
    """
    return {
        "contract_version": CONTRACT_VERSION,
        "run_id": 1,
        "events": [
            {
                "title": "某园区二期项目开工",
                "event_date": "2026-09-12",
                "collected_at": "2026-09-12T08:15:00",
                "source": "某新闻网站",
                "source_group": "search",
                "event_type": "construction",
                "confidence": "strong",
                "url": "https://example.com/news/123",
                "summary": "项目总投资约 5 亿元，预计明年投产。",
                "project_id": "example-project",
            }
        ],
    }


# ============================================================
# 交给 Agent 的提示词（一段通用，可直接复制）
# ============================================================

#: 交给 Agent 的提示词。
#:
#: ## 为什么只有**一段**，且刻意不写"采集什么"
#:
#: 之前这里有两段（"实现采集器" / "宽搜补充"），且都塞进了具体的采集目标 ——
#: 比如"搜索 <片区> 的近期动态，关注采购/招标/开工/签约…"。两个问题：
#:
#: 1. **工作台无权规定采集什么**。"采哪些片区、关注哪些客户、盯哪些关键信息"
#:    是**使用方与 Agent 对话时要确认的事**，不是工作台能预设的。
#:    工作台写死一份清单，换个片区就得改代码，而且写死的内容与真实需求往往对不上。
#: 2. **两段提示词把"怎么交付"和"交付什么"混在了一起**。前者是工作台的职责
#:    （契约），后者不是。分开之后，这段提示词才能对任何片区、任何需求通用。
#:
#: 所以这段提示词只做一件事：**说清交付契约**，并把"采集什么"交还给对话
#: （第一步就是"先跟用户确认"，且明确写了"不要自己假定"）。
#:
#: ## 它覆盖两种起点
#:
#: - **从零实现**：自己选来源、写解析、做匹配
#: - **已有采集器或现成数据**：按契约改造数据格式再提交
#:
#: 这两种是真实使用中最常见的两个入口，写在提示词里可以让 Agent 直接分流，
#: 不必先反问"我该做什么"。
AGENT_PROMPT = """你要为一个「片区动态看板」建立数据采集能力。

## 背景
工作台只做三件事：**定义契约、接收数据、展示结果** —— 它不做任何抓取。
数据由你负责采集，并按下面的契约提交进来。

## 第一步：先跟用户确认（不要跳过）
工作台**不预设**要采集什么。以下必须由用户决定，**不要自己假定**：
  · 覆盖哪些区域 / 片区？
  · 重点关注哪类信息？（采购招标 / 项目开工 / 政策 / 企业投资 / 其他）
  · 有没有现成的采集器、数据源或历史数据可以复用？
  · 希望多久更新一次？

## 第二步：先拉项目池（匹配的基准）
匹配需要知道"有哪些项目、每个项目长什么样"。从工作台取，别自己猜：

    GET {base}{projects_path}
    （用**同一个** INGEST_TOKEN）

返回每个项目的：`aliases`（别名）、`geography_anchors`（地理锚点）、
`entity_anchors`（主体锚点）—— 这三个是判断"是否命中"的依据；
命中后把该项目的 `id` 填进事件的 `project_id`。
项目还带 `sector`（板块）：**事件板块由工作台按命中项目继承，你不用管**。

发现新项目、或要修正现有项目的锚点时，用**单项目 upsert**（幂等 by id）：

    PUT {base}/api/ingest/projects/<id>
    body: {{"id": "example-project", "name": "某项目", "aliases": ["某项目"],
            "geography_anchors": ["某地标"], "entity_anchors": ["某主体"]}}

（`sector` 可选，不填则工作台按区域默认回落；**停用项目只能在界面由人操作**）

## 第三步：按情况选一条路径
  A. **还没有采集器** → 从零实现：自己选来源、写解析、做匹配，再按契约提交
  B. **已有采集器或现成数据** → 按契约**改造数据格式**，接入提交

怎么采（脚本抓固定来源、用你的搜索能力补充、或两者结合）由你决定 ——
契约是唯一的约束，实现方式不限。

## 契约（唯一对接面）

三步接口，缺一不可：
  1) POST {base}/api/ingest/runs
     body: {{"slot": "ad_hoc", "trigger": "agent"}}                             → 返回 run_id
     （trigger 三值：agent = 你（Agent）驱动采集；scheduled = 工作台内置调度器；
       manual = 人工手动。请如实填写驱动方式 —— 批次历史据此区分）
     （slot 四值：morning = 早报；noon = 午报；evening = 晚报；ad_hoc = 临时 / 补跑。
       **按实际运行时段选** —— 固定时段跑就填对应值，拿不准或临时补跑用 ad_hoc）
  2) POST {base}/api/ingest/events
      body: {{"contract_version": "{version}", "run_id": <run_id>, "events": [...]}}   每批 ≤100 条
  3) POST {base}/api/ingest/runs/<run_id>/finish
     body: {{"status": "success"}}                                             ← 必须调用

认证：请求头 `Authorization: Bearer $INGEST_TOKEN`

**事件字段**
  必填 6 个：title, event_date(YYYY-MM-DD), source(来源站点 / 渠道名，如「某政府采购网」「某交易平台」
             —— 人看的，用于溯源展示), source_group, event_type, confidence
  可选 10 个：collected_at(ISO datetime，不填则工作台按入库时刻自动补), url, summary, project_id, street_scope, department, tendering_org(招标/采购单位), winning_org(中标/签约单位,仅 result/signing 展示), is_noise, raw_data
  （`track` 赛道 / `chain` 片区链已废弃（契约 1.7）：不必提交；旧采集器若仍提交，工作台受理但忽略）

**枚举取值**
  event_type    intent / procurement / result / budget / signing / construction / renewal / policy / enterprise / other
  confidence    strong / candidate / none
  source_group  official / procurement / intent / exchange / search
                ⚠️ internal 是工作台保留值（内部推导事件专用，契约 1.4），采集器提交会被拒

**匹配怎么判**（参考实现用的规则，可作起点；你也可以用更好的办法）：
  · 别名命中 ×3 分，地理锚点 ×2 分，主体锚点 ×1 分，标题里出现别名 ×1 分
  · strong    总分 ≥ 8 且**别名 / 地理 / 主体三类信号都至少命中一次**
  · candidate 有主体锚点命中、且两类信号、总分 ≥ 6；或三类信号且总分 ≥ 8
  · none      其余情况
  ⚠️ 判据是「信号**类别**齐不齐」而非单纯堆分数 —— 只在一个别名上反复加分会误判。
  ⚠️ 命中全国性主体（如央企总部）但**没有任何本片区地理锚点**时，判 `is_noise=true`。

**以下判断必须你自己完成** —— 工作台不认识你的来源，也没有匹配规则：
  · 命中了哪个项目 → project_id（用上面拉到的项目池；命中不到就留空）
  · 这条有多可信 → confidence
  · 是否外地主体的误命中 → is_noise
  · 属于哪类事件 → event_type
命中项目后，**事件的板块由工作台按该项目继承**（项目池里每个项目的 `sector` 即其板块）。
你只需要把 `project_id` 填对；命中不到的事件照收，界面会标「未归类」。

⚠️ **采集侧仍应主动匹配**：工作台只在你留空（`project_id` 为空）时做一层**保守兜底**
（确定性纯函数、无 LLM、只补空、绝不覆盖），命中记于 `raw_data._workbench_auto_match`。
它是防漏配的安全网，**不要因此把匹配省掉** —— 只有你了解来源与页面语境。

**纪律**
  · 绝不编造 —— 标题、URL、日期必须在来源页面上真实存在。宁可少报，不可假报
  · 批次必须落终态 —— 不管成功失败都要调 finish，否则该批次会一直卡住并挡住后续采集
  · 重复提交是安全的（幂等）—— 重试 / 重跑 / 补跑都不用先清理数据
  · 未知枚举不会导致整批被拒（工作台降级为 other / none），但请尽量给准确值
  · 提交体必须 UTF-8 编码 —— 中文若在发送前被客户端损坏（PowerShell 直接传字符串
    会按 ISO-8859-1 编码把中文变成 `?`），工作台收到什么就存什么，会出现满屏问号且无法修复

**删除接口**（测试清理 / 误采集回滚，**不可逆**）：
  DELETE {base}/api/ingest/runs/<run_id>          → 删除该批次的全部事件及批次记录
  DELETE {base}/api/ingest/events/<event_id>      → 删除单条事件
  认证同上（同一个 INGEST_TOKEN）。用于清理测试阶段误入库的无关数据，或误采集整批回滚。

**完整字段规范**（含字段长度、错误码、可运行示例）：
  GET {base}{contract_path}
  用**同一个** INGEST_TOKEN 取，返回 Markdown。下面这些是摘要，那份才是完整版。"""


def build_agent_prompt(*, base_url: str) -> str:
    """生成交给 Agent 的提示词（一段）。

    `base_url` 是工作台地址，由端点经 `services/settings.effective_public_url`
    解析后注入（库内覆盖值 > 请求上下文推断；env 仅首启种子）。

    ## 为什么引用的是 **HTTP 地址**而不是仓库里的文件路径

    原先这里写的是 `<仓库根目录>/docs/COLLECTOR-CONTRACT.md`。那句话在**四种**
    真实场景下都不成立（用户发现的问题）：

    1. **同机开发** —— `<仓库根目录>` 是个**字面占位符**，不是真路径。
       Agent 拿到这行字根本不知道去哪找，只能反过来问使用者。
    2. **容器部署** —— `deploy/Dockerfile` 只 `COPY backend/`，
       `docs/` **不在镜像里** → 文件压根不存在。
    3. **采集器单独搬走** —— `docs/` 不在 `pipeline/` 目录下 → 不存在。
    4. **Agent 在另一台机器** —— 完全够不到。

    根因是引用了一个"对方不保证能访问"的东西。而 **工作台自身的地址是唯一
    保证可达的** —— 因为 Agent 的任务就是往它 POST 数据，连不上就什么都做不了。
    所以把文档改为经 HTTP 提供（`GET /api/ingest/contract`），
    引用自然也就永远成立。

    > 顺带解决了"占位符"问题：不再需要 `repo_hint` —— 没有文件路径就不会有
    > 猜不出来的占位符。
    """
    return AGENT_PROMPT.format(
        base=base_url,
        contract_path=CONTRACT_DOC_ROUTE,
        projects_path=PROJECTS_ROUTE,
        version=CONTRACT_VERSION,
    )


# ============================================================
# 版本协商
# ============================================================


def parse_major(version: str) -> int | None:
    """取版本号的主版本。**格式不合法时返回 None**。

    合法格式：`1`、`1.1`、`1.2.3`（点分数字，至少一段）。
    非法例子：`abc`、`v1`、`1.x`、`1.`、``、`一`。

    ⚠️ 这里曾经只看第一段数字 —— `"1.x"` 会被解析成主版本 1 并被静默接受。
    那是一个**宽松到失去意义**的判定：次版本写成了 `x` 说明对端实现有问题，
    而契约协商的全部价值就是"发现不一致"。已收紧为整串格式校验。
    """
    text = (version or "").strip()
    if not text:
        return None
    parts = text.split(".")
    if not all(part.isdigit() for part in parts):
        return None
    return int(parts[0])


def check_version(version: str) -> tuple[bool, str | None]:
    """检查对端契约版本是否可接受，返回 `(是否接受, 警告)`。

    **只比较主版本**，这是刻意的折中：

    - 全量严格校验会让旧采集器**突然失效** —— 而采集器常常在另一台机器上、更新滞后。
      为了一个次版本的措辞差异就让采集停摆，代价远大于收益。
    - 但**主版本必须管**：主版本变化意味着字段语义有破坏性改动，
      静默接受会让对端按旧语义写数据，错得无声无息。

    次版本差异记 warning 不阻塞 —— 让它在批次日志里可见，但不阻断采集。
    """
    major = parse_major(version)
    if major is None:
        return False, f"契约版本无法解析：{version!r}。期望形如 `1.1`"
    if major != SUPPORTED_MAJOR:
        return (
            False,
            f"契约主版本不匹配：对端 {version}，本工作台支持 {SUPPORTED_MAJOR}.x。"
            f"主版本变化意味着字段语义有破坏性改动，拒绝受理 —— "
            f"请更新采集器，或升级工作台。",
        )
    if version != CONTRACT_VERSION:
        return True, f"契约次版本差异：对端 {version}，本工作台 {CONTRACT_VERSION}（向后兼容，继续受理）"
    return True, None


# ============================================================
# 汇总
# ============================================================


def build_spec(*, base_url: str) -> dict[str, Any]:
    """组装完整规范。端点与前端引导都从这里取，是**唯一来源**。

    签名里**既没有区域参数、也没有仓库路径参数** —— 两者都是刻意的：

    - **没有区域参数**（ADR-008）：契约与"工作台在哪个片区"无关。采集什么区域、
      关注哪些客户与信息，由**使用方与 Agent 对话时决定**，工作台不预设
      （原先提示词里硬编码了"搜索 <片区> 的近期动态，关注采购/招标/开工…"，
      那等于替使用方规定了采集范围，换个片区就全错）。
    - **没有仓库路径参数**：文档引用一律走 HTTP。原先那个 `<仓库根目录>` 占位符
      在四种真实场景下都不成立（最要紧的是容器镜像里根本没有 `docs/`），
      详见 `build_agent_prompt` 的说明。
    """
    return {
        "contract_version": CONTRACT_VERSION,
        "supported_major": SUPPORTED_MAJOR,
        "summary": (
            "工作台不做采集：它只定义契约、接收数据、展示结果。"
            "采集由外部的采集器或 Agent 完成，按下方契约提交即可在看板看到。"
        ),
        "endpoints": build_endpoints(),
        "models": {
            "run_create": _describe_model(IngestRunCreate),
            "event": _describe_model(IngestEventIn),
            "run_finish": _describe_model(IngestRunFinish),
        },
        "enums": build_enums(),
        "computed_by_workbench": _WORKBENCH_COMPUTED,
        "matching": build_matching(),
        "flow": build_flow(),
        "disciplines": build_disciplines(),
        "example_events": build_example_events(),
        "agent_prompt": build_agent_prompt(base_url=base_url),
        "docs": {
            # 只给"交付契约"这一份规范。
            #
            # 刻意**不再指向参考实现的路径**（原先有 reference_impl / agent_manual）：
            # 工作台不该引导"用某个现成实现" —— 那是使用方的选择，
            # 且采集器是可整个搬走的独立交付物，工作台旁边的路径未必存在。
            #
            # 也刻意**给 HTTP 地址而非文件路径**：文件路径在容器部署（镜像不含 docs/）、
            # 采集器单独搬走、Agent 跨机这三种情况下都不成立。详见 build_agent_prompt。
            "contract": f"{base_url}{CONTRACT_DOC_ROUTE}",
            "contract_human": f"{base_url}/api/monitor/contract.md",
            "projects": f"{base_url}{PROJECTS_ROUTE}",
        },
    }
