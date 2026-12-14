"""Back up or restore a local SQLite database into a new file."""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path


def copy_database(source: Path, destination: Path) -> None:
    """Use SQLite's online backup, including committed data still in the WAL."""
    uri = source.resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as original:
        if not original.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='work_orders'"
        ).fetchone():
            raise ValueError("源文件中没有 ForgePilot 工单表")
        # Exclusive creation protects both an existing backup and the live database.
        destination.touch(exist_ok=False)
        try:
            with closing(sqlite3.connect(destination)) as copied:
                original.backup(copied)
                if copied.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("副本未通过 SQLite 完整性检查")
        except Exception:
            destination.unlink(missing_ok=True)
            raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    copy_database(args.source, args.destination)
    print("SQLite 副本已写入新文件，完整性检查通过。")
