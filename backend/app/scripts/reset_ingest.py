"""清空采集产物，让库回到「刚初始化、还没采过」的状态（CLI）。

用法：
    python -m app.scripts.reset_ingest              # 预览：只列将要删什么，不动库
    python -m app.scripts.reset_ingest --yes        # 执行（默认范围：采集产物）
    python -m app.scripts.reset_ingest --all --yes  # 连审计日志、分析任务一起清
    python -m app.scripts.reset_ingest --wipe --yes # 连主数据（板块/项目池）一起清

## 为什么需要这个脚本

调试采集链路时，「让 Agent 重跑一遍看效果」是最常见的动作。
但事件是按 `content_hash` 去重的 —— **旧数据不清，重跑就什么都不会进来**，
看到的是上一次的结果，很容易误判成「这次的改动没生效」。

手工删表的问题是要记住删除顺序（marks → events → runs），
还要记得 `analysis_tasks` 是批次结束时派生出来的、不删会留下孤儿任务。
脚本把这些固定下来。

## 默认删什么、保留什么

**默认删（采集产物）**：
    monitor_event_marks → monitor_events → monitor_ingest_runs → analysis_tasks

**默认保留（主数据与业务数据）**：
    sectors（板块）· projects（项目池）· customers / visits / follow_ups /
    opportunities / scores_* —— 这些是配置或人工录入的，跟采集无关，
    清掉等于让人重新配一遍板块、重新导一次客户。

`--all` 额外清 `audit_log`（登录审计 —— 反复调试时会攒下一堆无用记录）。
`--wipe` 在上面基础上再清主数据，让库回到「只有表结构」的纯空状态，
适合演示空状态引导，或重来一遍完整初始化。

## 安全设计

**默认 dry-run**：不带 `--yes` 就只打印将要删除的条数，一行都不删。
删除是不可逆的（SQLite 没有回收站），默认预览比默认执行安全得多。
"""

from __future__ import annotations

import argparse
import sys

from sqlalchemy import delete, func, select

from app.database import SessionLocal
from app.models.audit import AuditLog
from app.models.customer import Sector
from app.models.monitor import MonitorEvent, MonitorEventMark, MonitorIngestRun, Project
from app.models.task import AnalysisTask

#: 默认清除范围（按外键依赖顺序排列：先删引用方，再删被引用方）
DEFAULT_SCOPE: list[tuple[str, object]] = [
    ("monitor_event_marks", MonitorEventMark),
    ("monitor_events", MonitorEvent),
    ("monitor_ingest_runs", MonitorIngestRun),
    ("analysis_tasks", AnalysisTask),
]

#: `--all` 追加：这些不是采集产物，但反复调试时会攒下噪声
EXTRA_SCOPE: list[tuple[str, object]] = [
    ("audit_log", AuditLog),
]

#: `--wipe` 追加：主数据。清完需要重跑 sync_sectors → sync_projects
MASTER_SCOPE: list[tuple[str, object]] = [
    ("projects", Project),
    ("sectors", Sector),
]


def _count(db, model) -> int:
    return db.execute(select(func.count()).select_from(model)).scalar_one()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.scripts.reset_ingest",
        description="清空采集产物（默认预览，加 --yes 才真的删）",
    )
    parser.add_argument("--yes", action="store_true", help="真的执行删除（不带则只预览）")
    parser.add_argument("--all", action="store_true", help="连带清审计日志")
    parser.add_argument("--wipe", action="store_true", help="连带清主数据（板块/项目池）")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    scope = list(DEFAULT_SCOPE)
    if args.all:
        scope += EXTRA_SCOPE
    if args.wipe:
        scope += EXTRA_SCOPE + MASTER_SCOPE

    db = SessionLocal()
    try:
        print(f"范围：{len(scope)} 张表{'（预览，未删除）' if not args.yes else ''}")
        print()

        # 先数一遍 —— 全空时直接退出，不给"删除了 0 条"这种虚惊
        counts: list[tuple[str, object, int]] = [(name, model, _count(db, model)) for name, model in scope]

        for name, _model, n in counts:
            print(f"  {name:24} {n:>6} 条")

        total = sum(n for _n, _m, n in counts)
        print()
        print(f"  合计 {total} 条")

        if total == 0:
            print()
            print("  没有需要清的数据。")
            return 0

        if not args.yes:
            print()
            print("  以上是预览。要执行请加 --yes（删除不可恢复）。")
            print("  例：python -m app.scripts.reset_ingest --yes")
            return 0

        for name, model, n in counts:
            if n:
                db.execute(delete(model))
        db.commit()

        # SQLite 的 delete 不会回收文件空间，计数器也不一定回落。
        # 清完看不见"文件变小"，别误判成没删掉 —— 用行数确认。
        left = sum(_count(db, model) for _name, model, _n in counts)
        print()
        print(f"  已清空。剩余 {left} 条" + ("  ← 非 0，检查一下" if left else ""))

        if args.wipe:
            print()
            print("  已清到纯空状态。重新初始化：")
            print("    python -m app.scripts.sync_sectors")
            print("    python -m app.scripts.sync_projects")
        return 0 if left == 0 else 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
