"""Phase 3: migrate the real data\\watch.db to schema v2 with evidence.

Records a digest and row count of every table (read-only), lets the tracker's
own open_db() back up and migrate, then checks the backup and the migrated
database against the digests. Writes migrate-real-db.json next to this file.
"""

import hashlib
import json
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))
from watchtracker import daemon  # noqa: E402
from watchtracker.db import open_db, schema_version  # noqa: E402
from watchtracker.paths import Paths  # noqa: E402

OLD_WATCHLIST = "id, media_id, title, note, added_at, removed_at"


def snapshot(path: Path, watchlist_cols: str = "*") -> dict:
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as c:
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        out = {}
        for t in tables:
            cols = watchlist_cols if t == "watchlist" else "*"
            if t == "schema_migrations":
                cols = "version, name"
            rows = c.execute(f"SELECT {cols} FROM {t} ORDER BY 1").fetchall()
            out[t] = {"rows": len(rows), "sha256": hashlib.sha256(repr(rows).encode()).hexdigest()}
        out["_schema_version"] = c.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
        out["_integrity"] = c.execute("PRAGMA integrity_check").fetchone()[0]
    return out


def main():
    paths = Paths.default()
    report = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "db": str(paths.db), "daemon": daemon.status(paths)}
    before = snapshot(paths.db)
    report["before"] = before
    existing = set(paths.backups.glob("pre-migration-*.db"))
    conn = open_db(paths.db)                       # the tracker's own path: backup, then migrate
    report["schema_version_after"] = schema_version(conn)
    conn.close()
    new = sorted(set(paths.backups.glob("pre-migration-*.db")) - existing)
    report["backups_created"] = [str(p) for p in new]
    if new:
        b = snapshot(new[-1])
        report["backup"] = {"schema_version": b["_schema_version"], "integrity": b["_integrity"],
                            "identical_to_before": {t: b[t] == before[t] for t in before if not t.startswith("_")}}
    after = snapshot(paths.db, OLD_WATCHLIST)
    report["after"] = after
    changed = [t for t in before if not t.startswith("_") and t != "schema_migrations" and after.get(t) != before[t]]
    report["tables_changed_except_schema_migrations"] = changed
    with closing(sqlite3.connect(f"file:{paths.db}?mode=ro", uri=True)) as c:
        report["watchlist_new_columns_all_null"] = c.execute(
            "SELECT COUNT(*) FROM watchlist WHERE identity_key IS NOT NULL OR kind IS NOT NULL OR year IS NOT NULL"
            " OR found_in IS NOT NULL OR artwork_url IS NOT NULL").fetchone()[0] == 0
    out = Path(__file__).with_name("migrate-real-db.json")
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("schema_version_after", "backups_created",
                                             "tables_changed_except_schema_migrations",
                                             "watchlist_new_columns_all_null")}, indent=2))
    print("backup:", report.get("backup"))


if __name__ == "__main__":
    main()
