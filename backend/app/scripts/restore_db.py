"""数据库恢复（CLI）—— 从一份在线备份还原回目标库。

用法：
    python -m app.scripts.restore_db --file /data/backups/workbench-20260921-033000.db
        # 缺省只做校验 + 预览（dry-run），不动库
    python -m app.scripts.restore_db --file ... --yes
        # 确认执行：先自动留一份当前库的 pre-restore 副本，再恢复

## 这是破坏性操作，所以设计成"默认不执行"

恢复会用备份**整库覆盖**当前库：恢复之后，备份时间点之后的客户、走访、商机、
合同等改动**全部消失**。因此：

1. **默认 dry-run**：不带 `--yes` 只校验并打印计划，一行都不写。
2. **先留后路**：执行恢复前，先把当前库用在线备份 API 复制一份为
   `<库名>.pre-restore-YYYYMMDD-HHMMSS`（同目录）。恢复后若发现不对，
   用这个副本可以原样退回。
3. **校验来源**：恢复前对备份文件跑 `PRAGMA integrity_check`，
   损坏/非 SQLite 文件直接拒绝，绝不用坏数据覆盖好库。

## 为什么不用 `cp` 覆盖

目标库长期跑在 **WAL** 模式，旁边常有 `-wal` / `-shm`。裸拷贝文件会：
- 留下与新主库不匹配的旧 `-wal`，下次打开可能**把旧页重新盖回去**；
- 忽略其他连接持有的锁，得到撕裂状态。

改用 `sqlite3.Connection.backup()` 写回（与备份同一原语），由 SQLite 处理
WAL 与加锁；完成后 checkpoint，确保后续进程打开看到的是恢复后的内容。

> ⚠️ 生产上执行恢复前**必须先停写**：停掉工作台容器（或至少停止写入），
> 避免恢复过程中仍有连接在写同一个库。步骤见 `docs/DEPLOY-GUIDE.md`「备份与恢复」。
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path

from app.scripts.backup_db import (
    BackupError,
    online_backup,
    resolve_db_path,
    timestamp_now,
)

#: pre-restore 安全副本的后缀模式，便于与常规备份区分、且不被保留策略清理
PRE_RESTORE_MARK = ".pre-restore-"


def is_valid_sqlite(path: Path) -> bool:
    """`PRAGMA integrity_check` 通过才算合法 SQLite 库。

    空文件、文本文件、被截断的库都会在这里被拦下 —— 它们绝不允许覆盖生产库。
    """
    if not path.is_file() or path.stat().st_size == 0:
        return False
    try:
        conn = sqlite3.connect(str(path))
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return False
    return bool(row) and row[0] == "ok"


def pre_restore_name(target: Path, timestamp: str) -> str:
    """`<库名>.pre-restore-YYYYMMDD-HHMMSS`（与目标库同目录）。"""
    return f"{target.name}{PRE_RESTORE_MARK}{timestamp}"


def make_pre_restore_backup(target: Path, *, timestamp: str | None = None) -> Path | None:
    """恢复前把当前库另存一份。目标库不存在（首次建库式恢复）时返回 None。"""
    if not target.exists():
        return None
    destination = target.parent / pre_restore_name(target, timestamp or timestamp_now())
    if destination.exists():
        raise BackupError(f"pre-restore 副本已存在，请稍后重试：{destination}")
    online_backup(target, destination)
    return destination


def _checkpoint(target: Path) -> None:
    """把 WAL 折叠回主库。非 WAL 库会返回空结果，忽略即可。"""
    try:
        conn = sqlite3.connect(str(target), timeout=30)
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        # checkpoint 失败不影响已写入的数据，交给随后的 integrity_check 判定
        pass


@dataclass(frozen=True)
class RestoreResult:
    """一次恢复的结果（dry-run 时未做任何写入）。"""

    backup_file: Path
    target: Path
    pre_restore_file: Path | None
    dry_run: bool


def run_restore(
    *,
    backup_file: Path | str,
    target_path: Path | None = None,
    dry_run: bool = True,
    timestamp: str | None = None,
) -> RestoreResult:
    """校验备份并（在非 dry-run 时）恢复回目标库。调度器与 CLI 共用。"""
    backup = Path(backup_file)
    target = Path(target_path) if target_path is not None else resolve_db_path()

    if not backup.is_file():
        raise BackupError(f"备份文件不存在：{backup}")
    if target.exists() and target.resolve() == backup.resolve():
        raise BackupError("备份文件与目标库是同一个文件，无需恢复")
    if not is_valid_sqlite(backup):
        raise BackupError(
            f"不是合法的 SQLite 库（integrity_check 未通过）：{backup}"
        )

    if dry_run:
        # 预览只到校验为止：不建 pre-restore、不写目标库
        return RestoreResult(
            backup_file=backup, target=target, pre_restore_file=None, dry_run=True
        )

    if not target.parent.exists():
        raise BackupError(f"目标库所在目录不存在：{target.parent}")

    pre_restore = make_pre_restore_backup(target, timestamp=timestamp)
    online_backup(backup, target)
    _checkpoint(target)

    if not is_valid_sqlite(target):
        # 理论到不了这里；真到了说明写坏了，把 pre-restore 路径一起报出来
        hint = f"，可用 {pre_restore} 退回" if pre_restore else ""
        raise BackupError(f"恢复后完整性校验未通过：{target}{hint}")

    return RestoreResult(
        backup_file=backup,
        target=target,
        pre_restore_file=pre_restore,
        dry_run=False,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.scripts.restore_db",
        description="从在线备份恢复工作台数据库（默认预览，加 --yes 才执行）",
    )
    parser.add_argument("--file", required=True, help="要恢复的备份文件路径")
    parser.add_argument(
        "--yes",
        action="store_true",
        help="确认执行恢复（不带则只校验并预览；恢复会覆盖当前库）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="显式预览（等价于不带 --yes；两者同时给出时以预览为准）",
    )
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    effective_dry_run = args.dry_run or not args.yes

    try:
        target = resolve_db_path()
        result = run_restore(
            backup_file=args.file,
            target_path=target,
            dry_run=effective_dry_run,
        )
    except BackupError as exc:
        print(f"恢复失败：{exc}", file=sys.stderr)
        return 1

    print(f"备份来源：{result.backup_file}")
    print(f"目标库：{result.target}")

    if result.dry_run:
        print("（预览模式：备份文件合法，未改动数据库）")
        print(f"将先备份当前库为：{result.target.parent / pre_restore_name(result.target, timestamp_now())}")
        print("确认执行请加 --yes —— 恢复会覆盖当前库，备份时间点之后的改动将丢失。")
        return 0

    print(f"pre-restore 副本：{result.pre_restore_file}")
    print("已恢复，完整性校验通过。")
    print("[注意] 若目标库正在被服务写入，请重启服务使连接看到恢复后的数据。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
