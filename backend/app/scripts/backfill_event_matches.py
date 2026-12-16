"""对**存量**「未归类」事件跑工作台侧保守兜底匹配（CLI）。

用法：
    python -m app.scripts.backfill_event_matches            # 预览（默认 dry-run，不写库）
    python -m app.scripts.backfill_event_matches --apply    # 真的写入 project_id + 继承板块
    python -m app.scripts.backfill_event_matches --limit 50 # 只看/只处理前 50 条

## 与写入路径的关系

写入路径（`services/ingest.py::ingest_events`）已经会对**新进**的未匹配事件做兜底；
本脚本补的是**已经在库里的历史事件** —— 它们是在兜底功能上线之前写进来的，
`project_id` 为空、板块「未归类」，只看新写入永远救不回来。

两条路径共用**同一个匹配器**（`services/event_match.py`）和**同一套阈值**
（`AUTO_MATCH_MIN_SCORE` / `AUTO_MATCH_MIN_MARGIN`），结论自然一致。

## 安全设计

- **默认 dry-run**：不带 `--apply` 就只打印"将匹配几条 + 样例"，一行都不写。
  兜底匹配本身是保守的（高分 + 领先），但先看后写总比直接改库稳妥。
- **只补空**：只查 `project_id IS NULL` 的事件；已有匹配结果的一条都不碰。
- **幂等**：写入后这些事件不再是空，重复执行自然返回 0 条可匹配。
- **溯源**：写入时在 `raw_data` 落 `_workbench_auto_match`（见 event_match 模块），
  与采集侧自己的匹配结果可区分。
"""

from __future__ import annotations

import argparse
import sys

from sqlalchemy import select

from app.config import settings
from app.database import SessionLocal
from app.models.monitor import MonitorEvent, Project
from app.services.event_match import (
    MatchOutcome,
    build_anchor_index,
    match_event,
    merge_auto_match_note,
)

#: 明细样例最多打印多少条（避免一次刷屏几千行）。
SAMPLE_LIMIT = 20


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.scripts.backfill_event_matches",
        description="对存量未匹配事件跑保守兜底匹配（默认预览，加 --apply 才写库）",
    )
    parser.add_argument("--apply", action="store_true", help="真的写入（不带则只预览）")
    parser.add_argument(
        "--dry-run", action="store_true", help="只预览、不写库（默认行为，显式写出以图清晰）"
    )
    parser.add_argument("--limit", type=int, default=None, help="最多处理前 N 条空匹配事件")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    if args.apply and args.dry_run:
        parser.error("--dry-run 与 --apply 互斥，只能选其一")

    if not settings.auto_match_unmatched:
        # 明确告知而不是静默跳过：本脚本是人工显式触发的运维动作，
        # 开关（AUTO_MATCH_UNMATCHED）约束的是**自动写入路径**，不是这里。
        print("注意：AUTO_MATCH_UNMATCHED=false（自动兜底已关闭），本脚本仍按显式指令执行。")

    db = SessionLocal()
    try:
        # 锚点索引与项目板块映射各预加载一次 —— 不逐条查库。
        anchors = build_anchor_index(
            db.execute(select(Project).where(Project.is_active.is_(True))).scalars().all()
        )
        if not anchors:
            print("项目池为空或全部停用，无可用于兜底的锚点。先同步项目池后再试。")
            return 0

        project_sectors = {
            project_id: sector_id
            for project_id, sector_id in db.execute(select(Project.id, Project.sector_id)).all()
        }

        stmt = (
            select(MonitorEvent)
            .where(MonitorEvent.project_id.is_(None))
            .order_by(MonitorEvent.id)
        )
        if args.limit is not None:
            stmt = stmt.limit(max(args.limit, 0))
        events = db.execute(stmt).scalars().all()

        matched: list[tuple[MonitorEvent, MatchOutcome]] = []
        for event in events:
            outcome = match_event(
                title=event.title,
                summary=event.summary,
                anchors=anchors,
                min_score=settings.auto_match_min_score,
                min_margin=settings.auto_match_min_margin,
            )
            if outcome.project_id is not None:
                matched.append((event, outcome))

        verb = "已匹配" if args.apply else "将匹配"
        print(f"候选事件（project_id 为空）：{len(events)} 条")
        print(f"{verb}：{len(matched)} 条")
        if matched:
            print()
            for event, outcome in matched[:SAMPLE_LIMIT]:
                print(
                    f"  #{event.id} → {outcome.project_id}"
                    f"（score={outcome.score}, by={outcome.matched_by}）"
                    f" {event.title[:40]}"
                )
            if len(matched) > SAMPLE_LIMIT:
                print(f"  …… 另有 {len(matched) - SAMPLE_LIMIT} 条（用 --limit 可缩小范围）")

        if not matched:
            return 0

        if not args.apply:
            print()
            print("  以上是预览。要执行请加 --apply。")
            return 0

        for event, outcome in matched:
            assert outcome.project_id is not None  # 入列时已过滤，仅为类型收敛
            event.project_id = outcome.project_id
            # 板块随项目继承（ADR-010 R4）：与写入路径同一口径。
            event.sector_id = project_sectors.get(outcome.project_id)
            event.raw_data = merge_auto_match_note(
                event.raw_data,
                project_id=outcome.project_id,
                score=outcome.score,
                matched_by=outcome.matched_by,
            )
        db.commit()
        print()
        print(f"  已写入 {len(matched)} 条（project_id + 继承 sector_id，并记 _workbench_auto_match）")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
