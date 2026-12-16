"""采集契约服务（M4 跨进程写入面）。

对应 `m4-monitor.md` §2.7 / §4.1 / §4.2 / §4.5 与 `PROJECT_SPEC` §3.6、§3.7。
**这是整条链路的接缝**：采集层只经此写入，工作台在此保证幂等、降级与派生字段。

## 六处关键判断

1. **幂等靠数据库，不靠"先查后插"**。`monitor_events.content_hash` 上有 UNIQUE 约束，
   应用层的批量预查**只用于让「跳过 M 条」计数准确**。理由：爬取层重试是常态，
   先查后插在"两个请求同时进来"时必然漏网。因此写入用逐条 SAVEPOINT，
   由 UNIQUE 兜底 —— 冲突时如实计为「跳过」，而不是让整批失败。

2. **未知枚举降级，绝不让整批失败**（§4.2）。`event_type` → `other`，
   `confidence` → `none`。降级只针对这两个**判定字段**；`source_group` / `slot`
   是展示与分组字段，原样保留（塞进错误的桶比留着原值更糟）。

3. **V2.0 移除了 `is_high_value`**。自动判定不够准确，改为由人工用 star / archive
   标记来管理。写入侧不再计算该字段，读取侧也不再返回。

4. **事件板块完全由匹配到的项目继承**（ADR-010 R4）。`event.project_id → project.sector_id`；
   **没有匹配项目的事件标「未归类」（`sector_id = NULL`）**，不再有「赛道 → 板块」映射反推，
   也不存 `chain`/`track`（契约 1.7 起为遗留字段：受理但忽略）。宁可少归类，不要误归类。
   **例外（工作台侧保守兜底，ADR-008/D79）**：采集侧留空 `project_id` 时，工作台做一层
   **确定性纯函数**兜底（`services/event_match.py`，无 LLM、不联网），判据「高分 + 领先」，
   **只补空、绝不覆盖**；命中的项目同样继承板块，并在 `raw_data._workbench_auto_match` 留痕。
   开关 `AUTO_MATCH_UNMATCHED`（默认开）。存量事件可用
   `python -m app.scripts.backfill_event_matches`（默认 dry-run）回填。

5. **`event_count` 以库内行数为准**。§2.3 定义它是「实际写入工作台的事件数」，
   只有工作台有第一手数据。采集层若上报了不一致的值，记 warning 但不采信 ——
   否则看板上的数字会和它下方的事件列表对不上。

6. **批次超时由本层兜底**（§6：超过 30 分钟未结束 → 标记失败）。没有这一步，
   一次崩溃的采集会让批次永远停在 `running`，从而永久挡住后续所有采集
   （§7 规定同时只允许 1 个批次）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import date, timedelta
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError


def exc_message(exc: BaseException) -> str:
    """IntegrityError 的底层约束消息（约束名/类型在 driver 消息里，不在上层描述里）。

    上层 `str(exc)` 只有 "UNIQUE constraint failed" 这类笼统文案，分不清是
    content_hash 撞了还是别的列撞了 —— 而 skip/failed 的判定恰恰依赖这个区分。
    """
    return str(getattr(exc, "orig", exc))[:300]
from sqlalchemy.orm import Session

from app.config import settings
from app.enums import (
    INGEST_TERMINAL_STATUSES,
    Confidence,
    EventType,
    IngestStatus,
    RENEWAL_SOURCE_GROUP_INTERNAL,
    THRESHOLD_INGEST_TIMEOUT_MINUTES,
)
from app.errors import BusinessError, ConflictError, NotFoundError
from app.models.customer import Sector
from app.models.mixins import now
from app.models.monitor import MonitorEvent, MonitorIngestRun, Project, Region
from app.schemas.ingest import (
    IngestEventIn,
    IngestEventsResult,
    IngestProjectsResult,
    IngestRunFinish,
)
from app.services import tasks as task_service
from app.services.event_match import (
    build_anchor_index,
    match_event,
    merge_auto_match_note,
)

logger = logging.getLogger(__name__)

#: 一次触发请求的等待上限。采集执行器只负责"起容器"，应答应当极快；
#: 把超时压短是为了不把请求线程拖住 —— 真正的采集进度靠轮询批次状态。
_TRIGGER_TIMEOUT_SECONDS = 10.0

#: 契约 1.4 保留值（ADR-009 / D94）：`internal` 声明"此事件由工作台内部推导"，
#: 仅 `services/renewal_scan.py` 可写；采集器提交该值在 `ingest_events` 被拒（400）。
RESERVED_SOURCE_GROUP = RENEWAL_SOURCE_GROUP_INTERNAL


# ============================================================
# 指纹与枚举降级（纯函数，便于单测）
# ============================================================


def compute_content_hash(title: str, event_date: date) -> str:
    """内容指纹 = 「标题 + 事件日期」的 SHA-256（§2.1）。

    标题先做空白归一：来源站点常把同一个标题在换行/全角空格上写得不一样，
    不归一就会出现"同一件事入库两条"。**只归一空白**，不动标点与大小写 ——
    更激进的归一（去标点、转小写）会把「一期」「二期」这类真正不同的公告合并掉。
    """
    normalized = re.sub(r"\s+", "", title or "")
    material = f"{normalized}|{event_date.isoformat()}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def normalize_event_type(value: str) -> str:
    """未知事件类型 → `other`（§4.2）。不报错、不丢数据。"""
    return value if value in {item.value for item in EventType} else EventType.OTHER.value


def normalize_confidence(value: str) -> str:
    """未知置信度 → `none`（§4.2）。`none` 是最保守的档：不会被误当高价值。"""
    return value if value in {item.value for item in Confidence} else Confidence.NONE.value


#: 降级信息在 `raw_data` 里的键名。加前缀 `_` 是为了与采集层自己的字段区分开 ——
#: 这个名字是**工作台写入的**，不是采集层给的，运维看原始记录时一眼能认出。
DOWNGRADE_KEY = "_downgraded"


def collect_downgrades(item: "IngestEventIn") -> dict[str, str]:
    """找出这条事件里**被降级掉**的原始枚举值，返回 `{字段: 原始值}`。

    ## 为什么必须有这个函数（一个真实的缺口）

    §4.2 的原文是：「未知枚举降级为 other/none，**保留 `raw_data`**，
    待工作台升级后回填」。这条机制的全部意义就是"先接住、后回填"。

    但 `raw_data` 在契约里是**采集层可选上报**的字段（`default=None`）。
    如果采集层没传它，降级掉的原始值就**永久丢失** —— 工作台升级后
    想回填也无从下手，因为库里只剩一个 `other`，看不出原本是什么。

    所以工作台要自己把这个信息记下来：**降级是我做的，账就该我记**。
    修这一处之前，集成测试真的抓到了这个缺口（`raw_data` 是 null）。
    """
    downgrades: dict[str, str] = {}
    if item.event_type not in {member.value for member in EventType}:
        downgrades["event_type"] = item.event_type
    if item.confidence not in {member.value for member in Confidence}:
        downgrades["confidence"] = item.confidence
    return downgrades


def merge_downgrade_notes(
    raw_data: dict | None, downgrades: dict[str, str]
) -> dict | None:
    """把降级信息并进 `raw_data`。

    三条刻意的约束：
    - **不覆盖采集层的同名字段**：`setdefault` 语义 —— 采集层自己给的 `raw_data`
      是更一手的事实，工作台只在它没提供该键时补上。
    - **没有降级就原样返回**：不为了"统一格式"给每条事件都塞一个空字典，
      否则 `raw_data` 会从"有用的溯源信息"退化成"每条都有点东西"的噪声。
    - **保留采集层原有的其它键**：深拷贝后合并，不丢数据。
    """
    if not downgrades:
        return raw_data
    merged = dict(raw_data or {})
    existing = merged.get(DOWNGRADE_KEY)
    if isinstance(existing, dict):
        # 已有降级记录（理论上不会，防御性处理）：保留更早的，补上新的
        for key, value in downgrades.items():
            existing.setdefault(key, value)
    else:
        merged[DOWNGRADE_KEY] = downgrades
    return merged


# ============================================================
# 区域 profile
# ============================================================


def load_profile_projects() -> list[dict[str, Any]]:
    """读取区域 profile 的项目清单（`projects.seed.json`）。

    文件缺失或损坏时返回空列表并记 warning：**采集不该因为 profile 读不到而失败**。
    代价是所有项目都拿不到板块归属，界面会显式标注，这是可见的降级。
    """
    path = settings.resolved_projects_seed_file
    if not path.is_file():
        logger.warning("区域 profile 不存在：%s（项目板块归属将为空）", path)
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("区域 profile 无法解析：%s（%s）", path, exc)
        return []
    projects = data.get("projects")
    if not isinstance(projects, list):
        logger.warning("区域 profile 缺少 projects 数组：%s", path)
        return []
    return [item for item in projects if isinstance(item, dict)]


# ============================================================
# 批次
# ============================================================


def sweep_timed_out_runs(db: Session) -> int:
    """把超时未结束的批次标记为失败（§6，30 分钟）。

    必须做：`running` 的批次会挡住「并发只允许 1 个」的判定，一次崩溃的采集
    会让手动采集永久不可用。这里把不可见的故障变成一条可见的失败记录。
    """
    deadline = now() - timedelta(minutes=THRESHOLD_INGEST_TIMEOUT_MINUTES)
    runs = (
        db.execute(
            select(MonitorIngestRun).where(
                MonitorIngestRun.status == IngestStatus.RUNNING.value,
                MonitorIngestRun.started_at < deadline,
            )
        )
        .scalars()
        .all()
    )
    for run in runs:
        run.status = IngestStatus.FAILED.value
        run.finished_at = now()
        run.is_timeout = True
        run.error_msg = (
            f"采集超时：超过 {THRESHOLD_INGEST_TIMEOUT_MINUTES} 分钟未结束，已自动标记失败"
        )
    if runs:
        logger.warning("已将 %d 个超时批次标记为失败", len(runs))
        db.flush()
    return len(runs)


def find_running_run(db: Session) -> MonitorIngestRun | None:
    """当前正在运行的批次（先清超时，再查）。"""
    sweep_timed_out_runs(db)
    return (
        db.execute(
            select(MonitorIngestRun)
            .where(MonitorIngestRun.status == IngestStatus.RUNNING.value)
            .order_by(MonitorIngestRun.id.desc())
        )
        .scalars()
        .first()
    )


def start_run(db: Session, *, slot: str, trigger: str) -> MonitorIngestRun:
    """开启一个采集批次。

    刻意**不在这里拦「已有批次在跑」**：定时采集由采集层自行开批次（§2.7），
    那是它的调度职责；工作台侧的互斥只作用于**手动采集**入口（§4.1）。
    把互斥做进这里，会让采集层的重试路径变成 409 而拿不到 run_id。
    """
    run = MonitorIngestRun(
        slot=slot,
        trigger=trigger,
        started_at=now(),
        status=IngestStatus.RUNNING.value,
    )
    db.add(run)
    db.flush()
    logger.info("采集批次已开启：run_id=%s slot=%s trigger=%s", run.id, slot, trigger)
    return run


def get_run(db: Session, run_id: int) -> MonitorIngestRun:
    run = db.get(MonitorIngestRun, run_id)
    if run is None:
        raise NotFoundError("采集批次不存在", field="run_id")
    return run


def _count_events(db: Session, run_id: int) -> int:
    return int(
        db.execute(
            select(func.count(MonitorEvent.id)).where(MonitorEvent.run_id == run_id)
        ).scalar_one()
    )


# ============================================================
# 事件写入（§4.2 去重流程）
# ============================================================


def ingest_events(db: Session, *, run_id: int, items: list[IngestEventIn]) -> IngestEventsResult:
    """批量写入事件，按内容指纹幂等去重（§4.2）。

    返回「新增 N / 跳过 M / 失败 K」，三者分开报 —— 合并成一个「未写入」
    会让人分不清是幂等生效还是真出错。
    """
    run = get_run(db, run_id)
    if run.status in {status.value for status in INGEST_TERMINAL_STATUSES}:
        # 不拒绝：契约要求写入接口幂等，重试可能晚于 finish 到达。
        # 但这是异常时序，必须留痕（否则统计与事件会对不上而无人察觉）。
        logger.warning(
            "向已结束的批次写入事件：run_id=%s status=%s（仍按幂等处理）", run.id, run.status
        )

    # 契约 1.4（ADR-009 / D94）：`source_group=internal` 是保留值 ——
    # 它声明"此事件由工作台内部推导"（存量到期提醒等），采集器伪造它 = 伪造溯源，
    # 且 scheduler 的幂等更新/归档以该值圈定自己的事件，可伪造则会误伤他方事件。
    # 请求级拒绝而非逐条 failed：伪造溯源是整批可疑，不是个别笔误。
    forged_indexes = [
        str(i) for i, item in enumerate(items) if item.source_group == RESERVED_SOURCE_GROUP
    ]
    if forged_indexes:
        raise BusinessError(
            "source_group=internal 是工作台保留值（仅内部推导事件可用，契约 1.4 / ADR-009），"
            "采集器不得提交。请改用公开渠道值：official / procurement / intent / exchange / search。"
            f"涉及事件下标：{', '.join(forged_indexes)}",
            field="source_group",
        )

    project_sectors: dict[str, int | None] = {
        project_id: sector_id
        for project_id, sector_id in db.execute(select(Project.id, Project.sector_id)).all()
    }

    # 兜底匹配的锚点索引：**每批只预加载一次**（见 services/event_match.py）。
    # 放进逐事件循环里查库会让一个 100 条的批次多出 100 次查询，且毫无必要 ——
    # 项目池在一批写入期间不会变。开关关闭时连这次查询都不做。
    match_index = (
        build_anchor_index(
            db.execute(select(Project).where(Project.is_active.is_(True))).scalars().all()
        )
        if settings.auto_match_unmatched
        else []
    )

    # 先解析与算指纹（纯计算，不进库），并批量预查已存在的指纹。
    # prepared 的第五项是**被降级掉的原始枚举值** —— 见 collect_downgrades 的说明：
    # 降级是工作台做的，账就得工作台记，否则"升级后回填"这条路根本走不通。
    prepared: list[tuple[IngestEventIn, str, str, str, dict[str, str]]] = []
    for item in items:
        event_type = normalize_event_type(item.event_type)
        confidence = normalize_confidence(item.confidence)
        prepared.append(
            (
                item,
                event_type,
                confidence,
                compute_content_hash(item.title, item.event_date),
                collect_downgrades(item),
            )
        )

    hashes = {entry[3] for entry in prepared}
    existing: set[str] = set()
    if hashes:
        existing = set(
            db.execute(
                select(MonitorEvent.content_hash).where(MonitorEvent.content_hash.in_(hashes))
            ).scalars()
        )

    created = 0
    skipped = 0
    errors: list[dict[str, Any]] = []

    for index, (item, event_type, confidence, content_hash, downgrades) in enumerate(prepared):
        if content_hash in existing:
            skipped += 1
            continue

        project_id = item.project_id
        if project_id is not None and project_id not in project_sectors:
            # 项目池里没有它：置空但不丢事件。事件照常受理，只是没有项目归属，
            # 板块随之「未归类」—— 不猜测、不硬塞。
            logger.warning(
                "事件引用的项目不在项目池中，project_id 置空：%s（标题：%s）", project_id, item.title
            )
            project_id = None

        # 工作台侧保守兜底匹配（ADR-008/D79 的刻意例外，见 services/event_match.py）：
        # **只补空** —— 仅当采集侧没给出（或给出的项目不在池中而置空）时才尝试；
        # 绝不覆盖采集侧已有的匹配结果。命中判据是「高分 + 领先」，宁可不匹配。
        auto_matched = None
        if project_id is None and match_index:
            auto_matched = match_event(
                title=item.title,
                summary=item.summary,
                anchors=match_index,
                min_score=settings.auto_match_min_score,
                min_margin=settings.auto_match_min_margin,
            )
            if auto_matched.project_id is not None:
                project_id = auto_matched.project_id
                logger.info(
                    "工作台兜底匹配命中：%s（score=%s, by=%s，标题：%s）",
                    project_id,
                    auto_matched.score,
                    auto_matched.matched_by,
                    item.title,
                )

        # 板块只由匹配到的项目继承（ADR-010 R4）：没有项目就没有板块（未归类）。
        # `chain` / `track` 是契约 1.7 的遗留字段，受理但忽略、不入库。
        sector_id = project_sectors.get(project_id) if project_id is not None else None

        # 采集层给的 raw_data 原样保留；若本条的枚举被降级过，把原始值补进去 ——
        # 否则工作台升级后无处回填（§4.2 的回填机制依赖这个信息）。
        # 若本条是兜底匹配补上的，再记一条 `_workbench_auto_match`，
        # 让"采集侧匹配"与"工作台兜底"事后可区分（这是可溯源的关键）。
        raw_data = merge_downgrade_notes(item.raw_data, downgrades)
        if auto_matched is not None and auto_matched.project_id is not None:
            raw_data = merge_auto_match_note(
                raw_data,
                project_id=auto_matched.project_id,
                score=auto_matched.score,
                matched_by=auto_matched.matched_by,
            )

        event = MonitorEvent(
            run_id=run.id,
            event_date=item.event_date,
            collected_at=item.collected_at or now(),
            title=item.title,
            summary=item.summary,
            source=item.source,
            source_group=item.source_group,
            url=item.url,
            event_type=event_type,
            project_id=project_id,
            sector_id=sector_id,
            customer_id=None,  # 采集层不认识工作台客户，补关联是 §4.6 的人工动作
            street_scope=item.street_scope,
            department=item.department,
            # 招标/中标单位（V2.2，契约1.5）：纯展示字段，可空、不参与指纹与筛选
            tendering_org=item.tendering_org,
            winning_org=item.winning_org,
            confidence=confidence,
            is_noise=item.is_noise,
            # 采集层给的 raw_data 原样保留；降级信息与兜底匹配溯源见上方构造处
            raw_data=raw_data,
            content_hash=content_hash,
        )
        try:
            # SAVEPOINT：让"这一条撞 UNIQUE"只回滚这一条，不影响本批其余事件。
            with db.begin_nested():
                db.add(event)
        except IntegrityError as exc:
            # **只有 `content_hash` 的 UNIQUE 冲突才算"重复跳过"**。
            #
            # ⚠️ 这里曾把一切 IntegrityError 都计成 skipped —— 一个真实事故因此被掩盖：
            # V2.0 移除了 `is_high_value` 字段但 DB 列（NOT NULL）残留，新事件插入
            # 撞的是 **NOT NULL 约束**，却被报成「内容指纹冲突 · 跳过重复」，
            # 写入静默失败数日无人察觉（e2e 全量回归揪出）。约束类型必须分开：
            # UNIQUE(content_hash) = 幂等生效，如实 skip；其他约束 = 真错误，进 errors。
            message = exc_message(exc)
            if "content_hash" in message and "UNIQUE" in message.upper():
                skipped += 1
                logger.info("内容指纹冲突，跳过重复事件：%s", item.title)
                continue
            errors.append({"index": index, "title": item.title, "error": message})
            logger.error("事件写入撞非指纹约束（如实计为失败）：%s —— %s", item.title, message)
            continue
        except Exception as exc:  # noqa: BLE001 —— 单条失败不能拖垮整批
            errors.append({"index": index, "title": item.title, "error": str(exc)})
            logger.exception("事件写入失败：%s", item.title)
            continue

        existing.add(content_hash)
        created += 1

    # 事件数按库内实际行数记账（见模块文档第 5 条）
    run.event_count = _count_events(db, run.id)
    db.flush()

    logger.info(
        "批次 %s 事件写入：收到 %d / 新增 %d / 跳过 %d / 失败 %d",
        run.id,
        len(items),
        created,
        skipped,
        len(errors),
    )
    return IngestEventsResult(
        run_id=run.id,
        received=len(items),
        created=created,
        skipped=skipped,
        failed=len(errors),
        errors=errors,
    )


def finish_run(db: Session, run_id: int, payload: IngestRunFinish) -> MonitorIngestRun:
    """结束批次（§2.7）。幂等：重复调用以最后一次为准。"""
    run = get_run(db, run_id)

    valid_statuses = {status.value for status in IngestStatus}
    if payload.status in valid_statuses:
        status = payload.status
    else:
        # 批次必须落到终态，否则会永远显示「采集中」并挡住后续采集。
        # 未知值取 partial 而非 failed：事件可能已经写进来了，报 failed 会误导排查方向。
        logger.warning("未知批次状态 %r，降级为 partial（run_id=%s）", payload.status, run.id)
        status = IngestStatus.PARTIAL.value

    run.status = status
    run.finished_at = now()
    run.source_counts = payload.source_counts
    run.merged_count = payload.merged_count
    run.strong_hits = payload.strong_hits
    run.candidate_hits = payload.candidate_hits
    run.noise_blocked = payload.noise_blocked
    run.source_count = payload.source_count
    run.failed_sources = payload.failed_sources
    run.error_msg = payload.error_msg

    actual_events = _count_events(db, run.id)
    if payload.event_count is not None and payload.event_count != actual_events:
        logger.warning(
            "批次 %s 上报事件数 %s 与库内实际 %s 不一致，以库内为准",
            run.id,
            payload.event_count,
            actual_events,
        )
    run.event_count = actual_events
    db.flush()

    # 产出了事件就投递一份日报短摘要任务（§2.6 / §3.8）。
    # 幂等由 analysis_tasks 的部分唯一索引保证：同一天重复投递不会堆积。
    if status in {IngestStatus.SUCCESS.value, IngestStatus.PARTIAL.value}:
        task_service.enqueue_task(
            db,
            task_type="daily_report",
            ref_id=now().date().isoformat(),
            payload={
                "run_id": run.id,
                "event_count": actual_events,
                "strong_hits": run.strong_hits,
                "candidate_hits": run.candidate_hits,
                "source_counts": run.source_counts,
            },
            priority="medium",
        )

    return run


# ============================================================
# 项目池同步（覆盖式幂等）
# ============================================================


def sync_projects(db: Session, items: list[Any]) -> IngestProjectsResult:
    """全量同步项目池（`PROJECT_SPEC` §3.6 v0.5）。

    清单里没有的项目**停用而非删除**：历史事件的 `project_id` 外键指向它们，
    删除会把历史的项目关联一并抹掉（约束是 SET NULL，但那等于悄悄改写历史）。
    """
    if not items:
        # 空清单通常是上游出错的信号。此时停用全部项目代价极大且难恢复，
        # 因此只记 warning、不动数据 —— 宁可保留旧池，也不要被一次空推送清空。
        logger.warning("项目池同步收到空清单，已忽略（不停用任何项目）")
        return IngestProjectsResult(total=0, created=0, updated=0, deactivated=0)

    sectors = {
        name: sector_id for name, sector_id in db.execute(select(Sector.name, Sector.id)).all()
    }
    profile_sector = {
        str(item.get("id")): str(item.get("sector") or "").strip()
        for item in load_profile_projects()
    }

    existing = {project.id: project for project in db.execute(select(Project)).scalars()}
    incoming_ids: set[str] = set()
    created = updated = 0
    stamp = now()

    for item in items:
        incoming_ids.add(item.id)

        # 板块由 `sector` 表达（项目池的「分组轴」）；`chain` / `track` 是遗留字段，忽略。
        sector_name = (item.sector or "").strip() or profile_sector.get(item.id, "")
        sector_id = sectors.get(sector_name)

        project = existing.get(item.id)
        if project is None:
            project = Project(
                id=item.id,
                name=item.name,
                aliases=item.aliases,
                priority=item.priority,
                sector_id=sector_id,
                geography_anchors=item.geography_anchors,
                entity_anchors=item.entity_anchors,
                stage=getattr(item, 'stage', None),
                description=getattr(item, 'description', None),
                is_active=True,
                synced_at=stamp,
            )
            db.add(project)
            existing[item.id] = project
            created += 1
            continue

        project.name = item.name
        project.aliases = item.aliases
        project.priority = item.priority
        project.sector_id = sector_id
        project.geography_anchors = item.geography_anchors
        project.entity_anchors = item.entity_anchors
        # stage/description 只在 Agent 提供时更新（人工编辑走界面端点，不经此路径）
        if getattr(item, 'stage', None) is not None:
            project.stage = item.stage
        if getattr(item, 'description', None) is not None:
            project.description = item.description
        # 重新出现即视为重新启用（采集层是项目池的权威源）
        project.is_active = True
        project.synced_at = stamp
        updated += 1

    deactivated = 0
    for project_id, project in existing.items():
        if project_id not in incoming_ids and project.is_active:
            project.is_active = False
            deactivated += 1

    db.flush()

    # 项目池变了 → 项目的板块归属可能也变了 → 按项目重算历史事件的板块。
    #
    # 为什么放在这里（而不是要求人记得跑一个回填命令）：`sector_id` 是**写入时按项目继承
    # 存下**的，项目板块后补上时，**已入库的事件不会自动更新** —— 它们会停在「未归类」。
    # 而真实部署顺序恰恰是「先跑采集（此时项目还没归板块）→ 再补板块/项目池」。
    #
    # 回填是幂等的：有项目则取项目 sector_id，无项目则置 NULL（未归类）。
    backfilled = backfill_event_sectors(db)

    logger.info(
        "项目池同步：新增 %d / 更新 %d / 停用 %d / 回填事件板块 %d",
        created,
        updated,
        deactivated,
        backfilled,
    )
    return IngestProjectsResult(
        total=len(items),
        created=created,
        updated=updated,
        deactivated=deactivated,
        backfilled_events=backfilled,
    )


def backfill_event_sectors(db: Session) -> int:
    """按匹配项目校正历史事件的板块归属，返回实际更新条数。

    ## 唯一真源

    `sector_id` 是**写入时从项目继承**存下的冗余副本，唯一真源是
    `project.sector_id`。因此回填的口径就是这一条不变式：

    - 事件有 `project_id` → `event.sector_id = project.sector_id`
    - 事件没有 `project_id` → `event.sector_id = NULL`（「未归类」）

    ## 为什么需要它

    事件写入时按当时的项目板块落值；项目板块后补上、或项目改挂板块时，
    **已入库的事件不会自动更新**。真实部署的常见顺序是：

        先跑采集（此时项目还没归板块）→ 后来才配板块 / 同步项目池

    没有回填的话，那批事件会**永久**显示「未归类」。`create_project` /
    `update_project` / `sync_projects` 都会顺带调用本函数。

    ## 幂等

    逐条比较目标值与当前值，只有不一致才写。重复调用第二次返回 0。
    """
    project_sectors: dict[str, int | None] = {
        project_id: sector_id
        for project_id, sector_id in db.execute(select(Project.id, Project.sector_id)).all()
    }

    updated = 0
    for event in db.execute(select(MonitorEvent)).scalars().all():
        target = project_sectors.get(event.project_id) if event.project_id else None
        if event.sector_id != target:
            event.sector_id = target
            updated += 1

    if updated:
        db.flush()
        logger.info("按项目回填事件板块：%d 条", updated)
    return updated


def sync_projects_from_profile(db: Session) -> IngestProjectsResult:
    """用本地区域 profile 同步项目池（种子脚本 / 首次部署用）。

    与 HTTP 契约走**同一个** `sync_projects`，只是数据来自本地配置文件 ——
    §2.7 要求两进程零文件共享，但工作台自身必须能独立起跑（D18），
    所以本地 profile 是它自给自足的起点，运行时再由契约保持两边一致。
    """
    from app.schemas.ingest import IngestProjectIn

    items = [IngestProjectIn.model_validate(item) for item in load_profile_projects()]
    return sync_projects(db, items)


def build_project_reference(db: Session) -> dict[str, Any]:
    """组装给采集方做匹配用的项目池（`GET /api/ingest/projects`）。

    V0.3 改为**读库**（D99）：锚点已入库，不再读文件。
    projects 表 + region 表 = 完整的匹配基准。

    ⚠️ 同一份锚点也会被工作台侧的**保守兜底**复用（`services/event_match.py`）：
    仅当采集侧把 `project_id` 留空时，才用它做确定性兜底（只补空、绝不覆盖）。
    这份响应本身仍是给**采集侧主动匹配**用的基准 —— 兜底不是"采集侧可以不做匹配"的理由。
    """
    sectors = [
        {"id": sector_id, "name": name}
        for sector_id, name in db.execute(select(Sector.id, Sector.name).order_by(Sector.id)).all()
    ]
    sector_by_id = {item["id"]: item["name"] for item in sectors}

    # 从 region 表读区域名（fallback 到 .env 的 REGION_NAME）
    region_row = db.execute(select(Region).where(Region.id == 1)).scalars().first()
    region_name = region_row.name if region_row else settings.region_name

    projects: list[dict[str, Any]] = []
    for proj in db.execute(
        select(Project).where(Project.is_active.is_(True)).order_by(Project.priority, Project.name)
    ).scalars():
        sector_name = sector_by_id.get(proj.sector_id) if proj.sector_id else None
        projects.append(
            {
                "id": proj.id,
                "name": proj.name,
                "aliases": proj.aliases or [],
                "priority": proj.priority,
                "sector": sector_name,
                "geography_anchors": proj.geography_anchors or [],
                "entity_anchors": proj.entity_anchors or [],
                "stage": proj.stage,
            }
        )

    return {
        "region": region_name,
        "project_count": len(projects),
        "sector_count": len(sectors),
        "sectors": sectors,
        "projects": projects,
        "usage": (
            "用 aliases / geography_anchors / entity_anchors 判断某条信息命中哪个项目；"
            "命中后把该项目的 `id` 填进事件的 `project_id`。**不要自己填板块** —— "
            "事件的板块由工作台按命中项目继承（本响应里的 `sector` 只是让你知道项目落在哪个板块）。"
        ),
    }


def upsert_project(db: Session, item: "IngestProjectIn") -> dict[str, Any]:
    """单项目 upsert（D101，`PUT /api/ingest/projects/{id}`）。

    幂等 by id：同 id 再提交 = 覆盖更新（Agent 可反复修正锚点）。
    不做停用（那是全量同步的语义）。`sector` 可选：提供则解析为项目板块归属。
    `chain` / `track` 是契约 1.7 遗留字段，受理但忽略。

    返回 {"action": "created"|"updated", "id": ...}。
    """
    sectors = {
        name: sector_id for name, sector_id in db.execute(select(Sector.name, Sector.id)).all()
    }
    sector_name = (item.sector or "").strip()
    sector_id = sectors.get(sector_name) if sector_name else None

    existing = db.execute(select(Project).where(Project.id == item.id)).scalars().first()
    stamp = now()

    if existing is None:
        project = Project(
            id=item.id,
            name=item.name,
            aliases=item.aliases,
            priority=item.priority,
            sector_id=sector_id,
            geography_anchors=item.geography_anchors,
            entity_anchors=item.entity_anchors,
            stage=getattr(item, "stage", None),
            description=getattr(item, "description", None),
            is_active=True,
            synced_at=stamp,
        )
        db.add(project)
        db.flush()
        action = "created"
    else:
        existing.name = item.name
        existing.aliases = item.aliases
        existing.priority = item.priority
        existing.sector_id = sector_id
        existing.geography_anchors = item.geography_anchors
        existing.entity_anchors = item.entity_anchors
        existing.is_active = True
        existing.synced_at = stamp
        if getattr(item, "stage", None) is not None:
            existing.stage = item.stage
        if getattr(item, "description", None) is not None:
            existing.description = item.description
        db.flush()
        action = "updated"

    backfill_event_sectors(db)
    return {"action": action, "id": item.id}


# ============================================================
# 删除（测试清理 / 误采集回滚）
# ============================================================


def delete_run_events(db: Session, run_id: int) -> int:
    """删除一个批次的全部事件及批次记录本身，返回删除的事件条数。

    用途：测试阶段整批清理、误采集整批回滚。
    **不可逆** —— 与"事件永不删除"的原则不冲突：那条原则约束的是**正常运行时**
    （归档替代删除），而本接口是**运维手段**，需要 INGEST_TOKEN 才能调。
    """
    run = get_run(db, run_id)
    count = int(
        db.execute(
            select(func.count(MonitorEvent.id)).where(MonitorEvent.run_id == run_id)
        ).scalar_one()
    )
    # 先删事件，再删批次（批次有事件引用，但无 FK CASCADE，需手动）
    db.execute(
        MonitorEvent.__table__.delete().where(MonitorEvent.run_id == run_id)
    )
    db.execute(
        MonitorIngestRun.__table__.delete().where(MonitorIngestRun.id == run_id)
    )
    db.flush()
    logger.info("删除批次 %s 及其 %d 条事件", run_id, count)
    return count


def delete_event(db: Session, event_id: int) -> bool:
    """删除单条事件，返回是否删除成功。

    用途：精确清除误入库的单条无关信息。
    """
    event = db.get(MonitorEvent, event_id)
    if event is None:
        raise NotFoundError("事件不存在", field="event_id")
    db.delete(event)
    db.flush()
    logger.info("删除事件 %s（标题：%s）", event_id, event.title)
    return True


# ============================================================
# 手动采集触发（§4.1）
# ============================================================


def trigger_pipeline(*, run_id: int, slot: str) -> None:
    """把「该采集了」的通知送到采集执行入口。

    按 `PROJECT_SPEC` §3.1「准点归 NAS」，采集由 NAS 起容器执行，工作台只发号与收数。
    因此未配置入口时**明确报 503**，而不是假装已触发 —— 假装触发会让界面显示
    「采集中…」然后永远等不到数据，比直接失败难排查得多。
    """
    url = settings.pipeline_trigger_url.strip()
    if not url:
        raise BusinessError(
            "未配置采集执行入口（PIPELINE_TRIGGER_URL）。"
            "采集由 NAS 起容器执行，工作台只负责发号与收数；"
            "本机未接执行器时无法发起手动采集。",
            status_code=503,
        )

    headers = {"Content-Type": "application/json"}
    if settings.ingest_token:
        headers["Authorization"] = f"Bearer {settings.ingest_token}"
    body = {"contract_version": "1.1", "run_id": run_id, "slot": slot}

    try:
        response = httpx.post(url, json=body, headers=headers, timeout=_TRIGGER_TIMEOUT_SECONDS)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise BusinessError(
            f"采集执行入口调用失败：{exc}。请稍后重试。",
            status_code=502,
        ) from exc


def request_manual_run(db: Session, *, slot: str) -> MonitorIngestRun:
    """手动采集：先判互斥，再创建批次，最后通知采集执行器。

    顺序有讲究（§4.1）：**先判互斥再检查入口**。互斥是业务状态，用户看到
    「已有采集任务正在运行」比看到「未配置入口」更贴近他的实际操作；
    而先检查入口会让「未配置」把「正在运行」这个更准确的事实盖住。

    **通知失败时不留下任何批次记录**（不写"失败批次"）。理由有二：
    ① 批次是「一次采集任务的执行记录」，通知都没送出去就什么都没执行，
       记一条 `failed` 等于把「没跑」说成「跑失败了」，违反不编造数据的原则；
    ② 那条 `failed` 会被算作「最近一次采集全部来源失败」，让看板无端变红。
    因此这里依赖请求级事务：异常抛出后 `get_db` 会整体回滚，预创建的批次一并消失，
    「不残留 running 批次」的保证由回滚天然给出，无需手工收尾。
    """
    running = find_running_run(db)
    if running is not None:
        raise ConflictError(
            f"已有采集任务正在运行（批次 #{running.id}，开始于 "
            f"{running.started_at:%Y-%m-%d %H:%M}），请等待其完成"
        )

    run = start_run(db, slot=slot, trigger="manual")
    trigger_pipeline(run_id=run.id, slot=slot)
    return run


def get_pipeline_status(db: Session, run_id: int) -> MonitorIngestRun:
    """查询采集进度（先清超时，避免一个卡死的批次永远显示「采集中」）。"""
    sweep_timed_out_runs(db)
    return get_run(db, run_id)


def is_terminal(run: MonitorIngestRun) -> bool:
    return run.status in {status.value for status in INGEST_TERMINAL_STATUSES}
