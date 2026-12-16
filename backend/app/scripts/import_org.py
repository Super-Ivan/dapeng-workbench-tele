"""生产成员名单导入（CLI）。

用法：
    # 1) 先试运行 —— **缺省行为，不会写入任何数据**
    python -m app.scripts.import_org --file D:/私有/客户经理名单.xlsx

    # 2) 看清报告（列映射 / 将新建的小组 / 问题行）后写入
    python -m app.scripts.import_org --file ... --apply

**为什么必须先做这一步**：客户的「客户经理」按姓名匹配 `managers` 表，
而组织维度没有维护界面。若先导入客户清单，所有客户的经理都会是空的。
正确顺序是：成员名单 → 客户清单（客户导入是幂等的，补齐成员后重跑即可挂上经理）。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from app.database import SessionLocal
from app.services.org_import import apply_report, build_report
from app.services.tabular_import import issues_by_row


def _parse_overrides(items: list[str] | None) -> dict[str, str]:
    """`--map 列名=字段` → `{列名: 字段}`（方向是「原列名 → 目标字段」）。"""
    result: dict[str, str] = {}
    for item in items or []:
        if "=" not in item:
            raise ValueError(f"--map 需要「列名=字段」的形式，收到：{item}")
        column, target = item.split("=", 1)
        column, target = column.strip(), target.strip()
        if not column or not target:
            raise ValueError(f"--map 的两侧都不能为空，收到：{item}")
        result[column] = target
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="导入成员名单（缺省试运行，加 --apply 才写库）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--file", required=True, help="成员名单路径（.xlsx 或 .csv）")
    parser.add_argument(
        "--map",
        action="append",
        metavar="列名=字段",
        help="显式指定列映射，可重复；字段可选 name（姓名）与 group_name（小组）",
    )
    parser.add_argument(
        "--apply", action="store_true", help="真正写入数据库。不加则只做试运行"
    )
    parser.add_argument(
        "--actor", default="cli:import_org", help="写进审计的操作者标识"
    )
    args = parser.parse_args(argv)

    try:
        overrides = _parse_overrides(args.map)
    except ValueError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 2

    path = Path(args.file).expanduser()
    db = SessionLocal()
    try:
        try:
            report, prepared = build_report(db, path, overrides=overrides)
        except (FileNotFoundError, ValueError, RuntimeError) as exc:
            print(f"✗ {exc}", file=sys.stderr)
            return 2

        report.issues = issues_by_row(report)

        if not args.apply:
            print(report.render())
            return 0

        # 写库后再渲染报告：否则报告里的模式与计数是写入**之前**的状态
        apply_report(db, report, prepared, actor=args.actor)
        # CLI 的会话没有请求级依赖兜底，只 flush 不 commit 会在进程退出时丢数据
        db.commit()

        print(report.render())
        return 0
    except Exception as exc:  # noqa: BLE001 - CLI 顶层兜底，避免半截堆栈
        db.rollback()
        print(f"✗ 导入失败，已回滚：{exc}", file=sys.stderr)
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
