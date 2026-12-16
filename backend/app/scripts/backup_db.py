"""数据库在线备份（CLI）。

用法：
    python -m app.scripts.backup_db                 # 备份一次并做保留清理
    python -m app.scripts.backup_db --dry-run       # 只打印将做什么，不落盘
    python -m app.scripts.backup_db --dir /data/backups --keep 7

## 为什么必须用在线备份 API

数据库是 SQLite + **WAL**，是唯一事实源。WAL 模式下，已提交的事务可能**还在
`-wal` 文件里、尚未合并回主库**；直接 `cp workbench.db` 拿到的是一个**旧快照**，
丢掉最近的写入，甚至在读写并发时拿到撕裂的文件。

`sqlite3.Connection.backup()`（SQLite Online Backup API）由 SQLite 自己按页
复制一致的快照，**源库正在被写入也安全**，这正是它存在的意义。
规范要求见 `docs/PRD/system-overview.md` §6「备份：每日自动，保留最近 14 份，
使用 SQLite 在线备份 API」。

## 备份落哪

- 目录取 `BACKUP_DIR`，留空则默认**与数据库同目录下的 `backups/`**：
  容器内 `/data/workbench.db` → `/data/backups`（随数据卷持久化，可 `docker cp` 取走）；
  本机 → `backend/data/backups`。
- 文件名固定为 `workbench-YYYYMMDD-HHMMSS.db`，保留策略只认这个模式，
  不会误删目录里的其他文件。

## 保留策略

保留最近 `BACKUP_KEEP` 份（默认 14），超出的按文件名时间戳从旧到新删除。
`--keep 0` 表示全部清掉（谨慎使用）。
"""

from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.config import resolve_sqlite_database_path, settings

#: 备份文件名前缀与固定的时间戳模式 —— 保留清理只处理匹配该模式的自家文件
BACKUP_PREFIX = "workbench"
BACKUP_SUFFIX = ".db"
BACKUP_NAME_RE = re.compile(r"^workbench-\d{8}-\d{6}\.db$")


class BackupError(RuntimeError):
    """可读的备份失败原因。CLI 捕获后打印人话并返回非零退出码，不吐堆栈。"""


def timestamp_now() -> str:
    """本地时区的时间戳，形如 `20260921-033000`（与文件名其余部分拼成唯一名）。"""
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def resolve_db_path() -> Path:
    """当前配置指向的 SQLite 库文件路径；不是文件型库则抛 `BackupError`。"""
    path = resolve_sqlite_database_path(settings.resolved_database_url)
    if path is None:
        raise BackupError(
            "DATABASE_URL 不是文件型 SQLite 库，无法备份："
            f"{settings.resolved_database_url!r}"
        )
    return path


def default_backup_dir(db_path: Path) -> Path:
    """缺省备份目录：与库同目录的 `backups/`（见模块说明）。"""
    return db_path.parent / "backups"


def backup_filename(timestamp: str) -> str:
    return f"{BACKUP_PREFIX}-{timestamp}{BACKUP_SUFFIX}"


def _ensure_writable(directory: Path) -> None:
    """建目录并真的写一个探针文件 —— 只 `mkdir` 不足以证明可写。"""
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise BackupError(f"备份目录不可创建：{directory}（{exc}）") from exc

    probe = directory / ".workbench-backup-write-test"
    try:
        probe.write_bytes(b"")
    except OSError as exc:
        raise BackupError(f"备份目录不可写：{directory}（{exc}）") from exc
    finally:
        try:
            probe.unlink()
        except OSError:
            pass


def online_backup(source: Path, destination: Path) -> None:
    """用 SQLite 在线备份 API 把 `source` 的一致快照写入 `destination`。

    这是备份与恢复共用的唯一底层原语：
    - 备份：源库（WAL、运行中）→ 新文件；
    - 恢复：备份文件 → 目标库（替代裸拷贝，SQLite 自己管 WAL 与锁）。

    不修改源库：`backup()` 只读源、写目标。
    """
    src = sqlite3.connect(str(source), timeout=30)
    dst = sqlite3.connect(str(destination))
    try:
        src.backup(dst)
    except sqlite3.Error as exc:
        raise BackupError(
            f"在线备份失败（{source} → {destination}）：{exc}"
        ) from exc
    finally:
        src.close()
        dst.close()


def make_backup(source: Path, target_dir: Path, *, timestamp: str | None = None) -> Path:
    """备份 `source` 到 `target_dir/工作台-时间戳.db`，返回备份文件路径。"""
    if not source.exists():
        raise BackupError(f"数据库文件不存在：{source}")

    _ensure_writable(target_dir)
    destination = target_dir / backup_filename(timestamp or timestamp_now())
    if destination.exists():
        # 同一秒内重复执行不应覆盖已有备份：宁可报错，也不丢掉上一份快照
        raise BackupError(f"备份文件已存在，请稍后重试：{destination}")

    online_backup(source, destination)
    return destination


def prune_backups(target_dir: Path, keep: int) -> list[Path]:
    """按时间戳保留最近 `keep` 份，删除超出的；返回被删文件。

    **只匹配本脚本生成的文件名模式**（`workbench-YYYYMMDD-HHMMSS.db`），
    目录里的 `.pre-restore-*` 安全副本、`notes.txt` 之类一律不碰。
    """
    if keep < 0:
        raise BackupError(f"保留份数不能为负：{keep}")
    if not target_dir.exists():
        return []

    candidates = sorted(
        (p for p in target_dir.iterdir() if p.is_file() and BACKUP_NAME_RE.match(p.name)),
        key=lambda p: p.name,  # 时间戳固定宽度，字典序即时间序
    )
    if keep == 0:
        doomed = list(candidates)
    else:
        doomed = candidates[:-keep] if len(candidates) > keep else []

    for path in doomed:
        try:
            path.unlink()
        except OSError as exc:
            raise BackupError(f"删除旧备份失败：{path}（{exc}）") from exc
    return doomed


@dataclass(frozen=True)
class BackupResult:
    """一次备份的结果（dry-run 时 `backup_file` 为 None）。"""

    source: Path
    backup_dir: Path
    backup_file: Path | None
    size_bytes: int
    pruned: list[Path]
    keep: int
    dry_run: bool


def run_backup(
    *,
    source_path: Path | None = None,
    backup_dir: Path | None = None,
    keep: int | None = None,
    dry_run: bool = False,
    timestamp: str | None = None,
) -> BackupResult:
    """执行一次备份 + 保留清理。调度器与 CLI 共用这一个入口。"""
    source = Path(source_path) if source_path is not None else resolve_db_path()

    if backup_dir is not None:
        directory = Path(backup_dir)
    elif source_path is None:
        directory = Path(settings.resolved_backup_dir)
    else:
        directory = default_backup_dir(source)

    keep_n = settings.backup_keep if keep is None else keep
    if keep_n < 0:
        raise BackupError(f"保留份数不能为负：{keep_n}")
    if not source.exists():
        raise BackupError(f"数据库文件不存在：{source}")

    if dry_run:
        # 预览也不静默跳过校验：让使用者看到"路径对不对、库在不在"
        return BackupResult(source, directory, None, 0, [], keep_n, True)

    destination = make_backup(source, directory, timestamp=timestamp)
    pruned = prune_backups(directory, keep_n)
    return BackupResult(
        source=source,
        backup_dir=directory,
        backup_file=destination,
        size_bytes=destination.stat().st_size,
        pruned=pruned,
        keep=keep_n,
        dry_run=False,
    )


def _human_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} 字节"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.scripts.backup_db",
        description="用 SQLite 在线备份 API 备份工作台数据库（WAL 运行中亦安全）",
    )
    parser.add_argument(
        "--dir",
        dest="backup_dir",
        default=None,
        help=f"备份目录（覆盖 BACKUP_DIR；默认库同目录下 backups/，当前 {settings.resolved_backup_dir}）",
    )
    parser.add_argument(
        "--keep",
        type=int,
        default=None,
        help=f"保留最近 N 份（覆盖 BACKUP_KEEP，默认 {settings.backup_keep}）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只打印将做什么，不写文件、不删文件",
    )
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    try:
        result = run_backup(
            backup_dir=args.backup_dir,
            keep=args.keep,
            dry_run=args.dry_run,
        )
    except BackupError as exc:
        print(f"备份失败：{exc}", file=sys.stderr)
        return 1

    print(f"源库：{result.source}")
    print(f"备份目录：{result.backup_dir}")
    if result.dry_run:
        print("（预览模式：未写文件，也未清理旧备份）")
        print(f"将生成备份：{result.backup_dir / backup_filename(timestamp_now())}")
        print(f"将保留最近 {result.keep} 份")
        return 0

    assert result.backup_file is not None  # 非 dry-run 时必有
    print(f"已备份：{result.backup_file}（{_human_size(result.size_bytes)}）")
    if result.pruned:
        print(f"清理：删除 {len(result.pruned)} 份超出保留（保留最近 {result.keep} 份）")
        for path in result.pruned:
            print(f"  - {path.name}")
    else:
        print(f"保留：现有备份不超过 {result.keep} 份，无需清理")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
