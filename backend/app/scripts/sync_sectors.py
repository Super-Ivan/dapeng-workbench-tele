"""板块主数据初始化（CLI）。

用法：
    python -m app.scripts.sync_sectors            # 从 seeds/sectors.json 建板块
    python -m app.scripts.sync_sectors --show     # 只打印当前状态，不写库

## 为什么需要这个脚本

**板块是工作台的主数据，也是唯一的分组轴**（ADR-010 R3）：项目通过 `sector` 归入板块，
事件的板块归属由**匹配到的项目**继承（`event.project_id → project.sector_id`）。
板块表为空时，所有项目与事件都无板块可归，界面会显示满屏「未归类」——看起来像坏了，
实际是"板块还没建"。

而在本脚本之前，`sectors` 表**只能靠 `seed_demo` 建**。`seed_demo` 是演示数据脚本
（它会连客户、走访、商机一起灌进去），生产部署不该跑它 —— 于是：

    → 生产部署没有建板块的路径 → 项目与事件全部未归类

这个缺口是实测暴露的：用户让 Agent 跑了一轮 127 条动态，其中 6 条正确匹配到了项目，
**但板块仍然是空的** —— 因为 `sectors` 表是空的，项目池里的 `sector` 名匹配不到任何板块，
`project.sector_id` 只能是 NULL，事件也就继承不到板块。

## 初始化顺序（重要）

    1. 建板块      python -m app.scripts.sync_sectors     ← 本脚本
    2. 同步项目池   python -m app.scripts.sync_projects

**顺序不能反**：`sync_projects` 会用项目池里的 `sector` 名去 `sectors` 表里查 id，
表还空着的话，所有项目的 `sector_id` 都会是 NULL，界面上会列出满屏「未归类」。

## 幂等性与"不越权"

按 `name` 匹配（它是唯一键）：

- 不存在 → 创建
- 已存在 → **只更新描述 / 颜色 / 排序**（这三个是配置，脚本是权威）
- **不动 `is_active`** —— 那是人在界面上改的。脚本把已停用的板块重新激活
  等于覆盖人的决定，且是静默的。停用的板块要恢复，请去界面操作。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from sqlalchemy import func, select

from app.database import SessionLocal
from app.models.customer import Sector
from app.services.ingest import backfill_event_sectors

SEEDS_FILE = Path(__file__).resolve().parents[2] / "seeds" / "sectors.json"


def _load() -> list[dict]:
    if not SEEDS_FILE.is_file():
        raise FileNotFoundError(f"找不到板块种子文件：{SEEDS_FILE}")
    data = json.loads(SEEDS_FILE.read_text(encoding="utf-8"))
    items = data.get("sectors")
    if not isinstance(items, list) or not items:
        raise ValueError(f"板块种子文件里没有有效的 sectors 数组：{SEEDS_FILE}")
    return [item for item in items if isinstance(item, dict) and item.get("name")]


def _show(db) -> None:
    total = db.execute(select(func.count(Sector.id))).scalar_one()
    active = db.execute(
        select(func.count(Sector.id)).where(Sector.is_active.is_(True))
    ).scalar_one()
    print(f"  板块 {total} 个（启用 {active}）")
    for sector_id, name, is_active in db.execute(
        select(Sector.id, Sector.name, Sector.is_active).order_by(Sector.sort_order, Sector.id)
    ).all():
        mark = "" if is_active else "  [已停用]"
        print(f"    {sector_id:3} {name}{mark}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.scripts.sync_sectors",
        description="从种子文件初始化板块主数据（幂等，不动人工停用状态）",
    )
    parser.add_argument("--show", action="store_true", help="只显示当前状态，不写库")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    print(f"板块种子文件：{SEEDS_FILE}")

    db = SessionLocal()
    try:
        if args.show:
            _show(db)
            return 0

        items = _load()
        existing = {s.name: s for s in db.execute(select(Sector)).scalars()}

        created = updated = 0
        for item in items:
            name = str(item["name"]).strip()
            sector = existing.get(name)
            if sector is None:
                db.add(
                    Sector(
                        name=name,
                        description=item.get("description"),
                        color=item.get("color"),
                        sort_order=int(item.get("sort_order") or 0),
                    )
                )
                created += 1
                continue

            # 只更新配置类字段；`is_active` 归人管，脚本不碰
            changed = False
            for field in ("description", "color"):
                value = item.get(field)
                if value is not None and getattr(sector, field) != value:
                    setattr(sector, field, value)
                    changed = True
            order = int(item.get("sort_order") or 0)
            if sector.sort_order != order:
                sector.sort_order = order
                changed = True
            if changed:
                updated += 1

        db.commit()
        print(f"  新建 {created} 个 · 更新 {updated} 个 · 未变 {len(items) - created - updated} 个")

        # 建完板块顺手按项目校正历史事件的板块归属。
        #
        # `sector_id` 是写入时从项目继承存下的，项目板块后补上时已有事件不会自动更新。
        # 本函数按 `event.project_id → project.sector_id` 校正（无项目者置 NULL = 未归类），
        # 幂等。真实部署顺序常常是「先跑采集 → 再配板块」，不校正的话第一批数据会永久未归类。
        backfilled = backfill_event_sectors(db)
        db.commit()
        if backfilled:
            print(f"  按项目校正历史事件的板块归属：{backfilled} 条")

        print()
        _show(db)

        if created:
            print()
            print("  下一步：python -m app.scripts.sync_projects   （同步项目池，让项目带上板块归属）")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
