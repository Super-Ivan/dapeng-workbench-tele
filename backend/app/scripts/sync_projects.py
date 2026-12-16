"""项目池同步（CLI）。

用法：
    python -m app.scripts.sync_projects            # 用区域 profile 同步
    python -m app.scripts.sync_projects --show     # 只打印当前池内状态，不写库

为什么需要一个本地脚本（`PROJECT_SPEC` §3.6 已有 `POST /api/ingest/projects` 契约）：

- **首次部署 / 本地起跑**：工作台必须能独立站起来（D18）。此时采集层可能还没接上，
  但看板就已经需要项目池来做筛选与聚合 —— profile 是工作台自给自足的起点。
- **运行时一致性**由 HTTP 契约保证：采集层每次同步都走 `sync_projects`，
  与本脚本共用**同一段代码**，不存在"两套同步逻辑"。

区域 profile 的位置由 `REGION_PROFILE_DIR` 决定，默认 `backend/region/`（见 config）。
"""

from __future__ import annotations

import argparse
import sys

from sqlalchemy import func, select

from app.config import settings
from app.database import SessionLocal
from app.models.monitor import Project
from app.services.ingest import sync_projects_from_profile


def _show(db) -> None:
    total = db.execute(select(func.count(Project.id))).scalar_one()
    active = db.execute(
        select(func.count(Project.id)).where(Project.is_active.is_(True))
    ).scalar_one()
    unmapped = db.execute(
        select(func.count(Project.id)).where(Project.sector_id.is_(None))
    ).scalar_one()
    print(
        f"  项目 {total} 个（启用 {active}）· 未归类（无板块）{unmapped} 个"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.scripts.sync_projects",
        description="用区域 profile 同步工作台项目池（覆盖式幂等）",
    )
    parser.add_argument("--show", action="store_true", help="只显示当前状态，不写库")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    print(f"区域 profile：{settings.resolved_projects_seed_file}")

    db = SessionLocal()
    try:
        if args.show:
            _show(db)
            return 0

        result = sync_projects_from_profile(db)
        db.commit()
        print(
            f"  同步完成：总计 {result.total} · 新增 {result.created} · "
            f"更新 {result.updated} · 停用 {result.deactivated}"
        )
        _show(db)
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    print()
    print("完成。项目池只读展示于 /monitor/projects。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
