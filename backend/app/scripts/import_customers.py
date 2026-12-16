"""生产客户清单导入（CLI）。

用法：
    # 1) 先试运行 —— **这是缺省行为，不会写入任何数据**
    python -m app.scripts.import_customers --file D:/私有/客户清单.xlsx

    # 2) 看清报告（列映射 / 问题行 / 未匹配的经理）后，确认无误再写库
    python -m app.scripts.import_customers --file ... --apply

    # 3) 列名与别名表对不上时显式指定
    python -m app.scripts.import_customers --file ... --map 客户全称=name --map 编码=direct_sales_code

**为什么缺省是试运行**：这是不可逆的批量写。默认安全意味着"忘了加参数"
只会打印一份报告，而不是改坏生产库。

`--file` 指向**仓库之外**的真实清单（`原始参考资料/` 或任意私有目录），
本脚本不会把它复制进仓库，也不记录其内容 —— 只在审计里留文件路径与 SHA-256。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from app.database import SessionLocal
from app.services.customer_import import (
    apply_report,
    build_report,
    iter_issues_by_row,
)


def _parse_overrides(items: list[str] | None) -> dict[str, str]:
    """`--map 列名=字段` → `{列名: 字段}`。

    方向是「**原列名 → 目标字段**」而不是反过来：用户是拿着 Excel 在对照，
    他心里想的是"我这一列该去哪"，按这个方向写参数更自然。
    """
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
        description="导入生产客户清单（缺省试运行，加 --apply 才写库）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--file", required=True, help="客户清单路径（.xlsx 或 .csv）")
    parser.add_argument(
        "--map",
        action="append",
        metavar="列名=字段",
        help="显式指定列映射，可重复；优先级高于自动识别",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="真正写入数据库。不加这个参数只做试运行并打印报告",
    )
    parser.add_argument(
        "--actor",
        default="cli:import_customers",
        help="写进审计的操作者标识，默认 cli:import_customers",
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

        # 问题清单按行号排序 —— 用户是拿着 Excel 从上往下改的
        report.issues = list(iter_issues_by_row(report))

        if not args.apply:
            print(report.render())
            return 0

        # 写库后再渲染报告：否则报告里的模式与统计是写入**之前**的状态
        # （`applied` 还是 False，会打印"这是试运行"—— 一个说反了的结论比不打印更糟）
        apply_report(db, report, prepared, actor=args.actor)
        # 显式提交：CLI 的会话没有请求级依赖兜底，
        # 只 flush 不 commit 会在进程退出时把数据一起丢掉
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
