"""数据库备份与恢复（`app.scripts.backup_db` / `app.scripts.restore_db`）。

这个功能守的是「唯一事实源」的底线，所以测试盯的都是**最容易悄悄坏掉的点**：

1. **在线备份 API 真的带上 WAL 里尚未 checkpoint 的提交** —— 如果哪天有人
   图省事把它换成 `shutil.copy`，这条会红。这正是整套设计的理由。
2. **保留策略只删自家文件** —— 误删 `.pre-restore-*` 安全副本或用户放在同目录的
   其他文件，会造成"备份在、但退不回去"的假安全感。
3. **恢复是破坏性的，必须先留 pre-restore 副本**，且恢复后回到备份时点的状态。
4. **非法文件被拒** —— 用坏数据覆盖好库比不恢复更糟。

全程只碰 `tmp_path` 里的临时库，**不对 `workbench.db` / `dev-blank.db` 做任何
破坏性操作**；也不需要 `client` fixture，测试直接调用脚本的纯函数。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.scripts import backup_db, restore_db


# ============================================================
# 辅助
# ============================================================


def _make_source_db(path: Path, names: list[str]) -> None:
    """造一个 WAL 模式的源库，含一张 `customers` 表。"""
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            "CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT NOT NULL)"
        )
        conn.executemany(
            "INSERT INTO customers (name) VALUES (?)", [(n,) for n in names]
        )
        conn.commit()
    finally:
        conn.close()


def _table_names(path: Path) -> list[str]:
    conn = sqlite3.connect(str(path))
    try:
        return [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            )
        ]
    finally:
        conn.close()


def _row_count(path: Path) -> int:
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute("SELECT count(*) FROM customers").fetchone()[0]
    finally:
        conn.close()


def _names(path: Path) -> list[str]:
    conn = sqlite3.connect(str(path))
    try:
        return [row[0] for row in conn.execute("SELECT name FROM customers ORDER BY id")]
    finally:
        conn.close()


# ============================================================
# 在线备份：可用性与 WAL 安全性
# ============================================================


def test_online_backup_copies_schema_and_rows(tmp_path: Path) -> None:
    source = tmp_path / "workbench.db"
    _make_source_db(source, ["甲", "乙", "丙"])

    dest = backup_db.make_backup(
        source, tmp_path / "backups", timestamp="20260921-033000"
    )

    assert dest.name == "workbench-20260921-033000.db"
    assert dest.exists()
    # 备份文件必须能被独立打开，且表结构与行数与源一致
    assert _table_names(dest) == _table_names(source)
    assert _row_count(dest) == _row_count(source) == 3
    assert _names(dest) == ["甲", "乙", "丙"]


def test_online_backup_includes_uncheckpointed_wal(tmp_path: Path) -> None:
    """源库 WAL 里还有已提交但未合并的数据时，快照也必须包含它。

    这是「不能直接拷热文件」的可执行证据：用 `cp` 只会拿到主库里的旧数据。
    """
    source = tmp_path / "workbench.db"
    _make_source_db(source, ["甲"])

    # 另开一个写连接再提交一行，**故意不 checkpoint**，让数据留在 -wal 里
    writer = sqlite3.connect(str(source))
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("INSERT INTO customers (name) VALUES ('乙')")
        writer.commit()
        wal = Path(str(source) + "-wal")
        assert wal.exists() and wal.stat().st_size > 0, "前提不成立：WAL 为空"

        dest = backup_db.make_backup(
            source, tmp_path / "backups", timestamp="20260921-040000"
        )
    finally:
        writer.close()

    assert _names(dest) == ["甲", "乙"], "在线备份漏掉了 WAL 中的已提交数据"


# ============================================================
# 保留策略
# ============================================================


def test_prune_keeps_latest_n_and_spares_foreign_files(tmp_path: Path) -> None:
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    timestamps = [
        "20260101-000000",
        "20260102-000000",
        "20260103-000000",
        "20260104-000000",
        "20260105-000000",
    ]
    for ts in timestamps:
        (backup_dir / f"workbench-{ts}.db").write_bytes(b"x")

    # 非本脚本产物：恢复前安全副本、随手放的文件，都不该被保留策略碰到
    pre_restore = backup_dir / "workbench.db.pre-restore-20260101-000000"
    pre_restore.write_bytes(b"x")
    stray = backup_dir / "notes.txt"
    stray.write_bytes(b"x")

    removed = backup_db.prune_backups(backup_dir, 3)

    assert [p.name for p in removed] == [
        "workbench-20260101-000000.db",
        "workbench-20260102-000000.db",
    ]
    remaining = sorted(p.name for p in backup_dir.iterdir())
    assert remaining == [
        "notes.txt",
        "workbench-20260103-000000.db",
        "workbench-20260104-000000.db",
        "workbench-20260105-000000.db",
        "workbench.db.pre-restore-20260101-000000",
    ]


def test_run_backup_prunes_down_to_keep(tmp_path: Path) -> None:
    source = tmp_path / "workbench.db"
    _make_source_db(source, ["甲"])

    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    for ts in ["20200101-000000", "20200102-000000", "20200103-000000"]:
        (backup_dir / f"workbench-{ts}.db").write_bytes(b"old")

    result = backup_db.run_backup(
        source_path=source, backup_dir=backup_dir, keep=2, timestamp="20260921-050000"
    )

    assert result.backup_file is not None
    assert result.backup_file.name == "workbench-20260921-050000.db"
    assert result.size_bytes > 0
    assert len(result.pruned) == 2
    remaining = sorted(p.name for p in backup_dir.iterdir())
    assert remaining == [
        "workbench-20200103-000000.db",
        "workbench-20260921-050000.db",
    ]
    # 新备份本身是完整可打开的库
    assert _row_count(result.backup_file) == 1


def test_run_backup_dry_run_writes_nothing(tmp_path: Path) -> None:
    source = tmp_path / "workbench.db"
    _make_source_db(source, ["甲"])

    result = backup_db.run_backup(
        source_path=source, backup_dir=tmp_path / "backups", dry_run=True
    )

    assert result.dry_run is True
    assert result.backup_file is None
    assert not (tmp_path / "backups").exists(), "dry-run 不应创建任何文件"


def test_run_backup_missing_database_raises(tmp_path: Path) -> None:
    with pytest.raises(backup_db.BackupError):
        backup_db.run_backup(source_path=tmp_path / "nope.db", backup_dir=tmp_path / "b")


def test_backup_rejects_duplicate_same_second(tmp_path: Path) -> None:
    source = tmp_path / "workbench.db"
    _make_source_db(source, ["甲"])
    backup_dir = tmp_path / "backups"

    backup_db.make_backup(source, backup_dir, timestamp="20260921-060000")
    with pytest.raises(backup_db.BackupError):
        backup_db.make_backup(source, backup_dir, timestamp="20260921-060000")


# ============================================================
# 恢复
# ============================================================


def test_restore_returns_database_to_backup_state(tmp_path: Path) -> None:
    source = tmp_path / "workbench.db"
    _make_source_db(source, ["甲"])

    backup_file = backup_db.make_backup(
        source, tmp_path / "backups", timestamp="20260921-070000"
    )

    # 备份之后又改动了源库
    conn = sqlite3.connect(str(source))
    try:
        conn.execute("INSERT INTO customers (name) VALUES ('乙')")
        conn.commit()
    finally:
        conn.close()
    assert _names(source) == ["甲", "乙"]

    result = restore_db.run_restore(
        backup_file=backup_file,
        target_path=source,
        dry_run=False,
        timestamp="20260921-080000",
    )

    assert result.dry_run is False
    assert _names(source) == ["甲"], "恢复后没有回到备份时点的状态"


def test_restore_creates_pre_restore_copy_of_current_state(tmp_path: Path) -> None:
    source = tmp_path / "workbench.db"
    _make_source_db(source, ["甲"])
    backup_file = backup_db.make_backup(
        source, tmp_path / "backups", timestamp="20260921-070000"
    )

    conn = sqlite3.connect(str(source))
    try:
        conn.execute("INSERT INTO customers (name) VALUES ('乙')")
        conn.commit()
    finally:
        conn.close()

    result = restore_db.run_restore(
        backup_file=backup_file,
        target_path=source,
        dry_run=False,
        timestamp="20260921-080000",
    )

    pre = result.pre_restore_file
    assert pre is not None
    assert pre.name == "workbench.db.pre-restore-20260921-080000"
    assert pre.exists()
    # pre-restore 保存的是「恢复前」的状态 —— 因此仍含备份之后的改动"乙"，
    # 这正是"恢复后发现不对可以退回"的凭据
    assert _names(pre) == ["甲", "乙"]


def test_restore_dry_run_does_not_touch_target(tmp_path: Path) -> None:
    source = tmp_path / "workbench.db"
    _make_source_db(source, ["甲"])
    backup_file = backup_db.make_backup(
        source, tmp_path / "backups", timestamp="20260921-070000"
    )

    conn = sqlite3.connect(str(source))
    try:
        conn.execute("INSERT INTO customers (name) VALUES ('乙')")
        conn.commit()
    finally:
        conn.close()

    result = restore_db.run_restore(
        backup_file=backup_file, target_path=source, dry_run=True
    )

    assert result.dry_run is True
    assert result.pre_restore_file is None
    assert _names(source) == ["甲", "乙"], "预览模式改动了目标库"
    # 不应凭空产生 pre-restore 副本
    assert not list(tmp_path.glob("workbench.db.pre-restore-*"))


def test_restore_rejects_invalid_backup_file(tmp_path: Path) -> None:
    target = tmp_path / "workbench.db"
    _make_source_db(target, ["甲"])

    bogus = tmp_path / "bogus.db"
    bogus.write_text("这不是一个 SQLite 数据库", encoding="utf-8")

    assert restore_db.is_valid_sqlite(bogus) is False

    with pytest.raises(backup_db.BackupError):
        restore_db.run_restore(backup_file=bogus, target_path=target)

    # 目标库必须原封不动
    assert _names(target) == ["甲"]


def test_is_valid_sqlite_rejects_empty_file(tmp_path: Path) -> None:
    empty = tmp_path / "empty.db"
    empty.write_bytes(b"")
    assert restore_db.is_valid_sqlite(empty) is False


# ============================================================
# CLI 兜底
# ============================================================


def test_restore_cli_rejects_invalid_file_without_yes(tmp_path: Path) -> None:
    """CLI 默认 dry-run；即使给了非法文件也必须以非零码退出、不碰库。"""
    bogus = tmp_path / "bogus.db"
    bogus.write_text("not sqlite", encoding="utf-8")
    assert restore_db.main(["--file", str(bogus), "--yes"]) == 1


def test_restore_cli_dry_run_ok(tmp_path: Path) -> None:
    source = tmp_path / "workbench.db"
    _make_source_db(source, ["甲"])
    backup_file = backup_db.make_backup(
        source, tmp_path / "backups", timestamp="20260921-090000"
    )
    assert restore_db.main(["--file", str(backup_file)]) == 0


def test_backup_cli_dry_run_ok(client, tmp_path: Path) -> None:
    """CLI 走 settings 里的真实库路径；dry-run 必须成功且不留文件。"""
    backup_dir = tmp_path / "cli-backups"
    assert backup_db.main(["--dir", str(backup_dir), "--dry-run"]) == 0
    assert not backup_dir.exists()
