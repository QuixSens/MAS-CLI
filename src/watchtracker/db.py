"""SQLite access: connection settings, migrations, transactions, integrity.

Settings and why:
  * WAL journal: readers (CLI commands) never block the ingester and vice
    versa; a crash mid-transaction leaves the previous state intact.
  * synchronous=FULL: every COMMIT is fsync'd to the WAL before it returns, so
    a committed checkpoint survives an OS crash or power loss, not just a
    process crash. At ~1 commit/s this costs a few milliseconds per commit
    (measured by `watch doctor` / the performance tests).
  * foreign_keys=ON, busy_timeout=30 s: referential integrity, and writers wait
    for each other instead of failing.
  * Explicit BEGIN IMMEDIATE transactions: the write lock is taken up front, so
    two writers serialize rather than deadlock on lock upgrade.
"""

from __future__ import annotations

import contextlib
import re
import sqlite3
import time
from pathlib import Path

MIGRATIONS_DIR = Path(__file__).with_name("migrations")


def now_ms() -> int:
    return int(time.time() * 1000)


def connect(path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    if readonly:
        uri = path.resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=30, isolation_level=None)
    else:
        conn = sqlite3.connect(str(path), timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    if not readonly:
        mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        if str(mode).lower() != "wal":
            raise sqlite3.OperationalError(f"could not enable WAL (got {mode})")
        conn.execute("PRAGMA synchronous=FULL")
    return conn


@contextlib.contextmanager
def transaction(conn: sqlite3.Connection):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def _migration_files() -> list[tuple[int, str, Path]]:
    out = []
    for p in sorted(MIGRATIONS_DIR.glob("*.sql")):
        m = re.match(r"(\d+)_(.+)\.sql$", p.name)
        if m:
            out.append((int(m.group(1)), m.group(2), p))
    return out


def schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
    ).fetchone()
    if row is None:
        return 0
    v = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
    return int(v or 0)


def latest_version() -> int:
    files = _migration_files()
    return files[-1][0] if files else 0


def migrate(conn: sqlite3.Connection) -> list[int]:
    """Apply pending migrations, each atomically (DDL is transactional in
    SQLite, so a failure leaves the schema exactly as it was)."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at INTEGER NOT NULL)"
    )
    applied = []
    current = schema_version(conn)
    pending = [f for f in _migration_files() if f[0] > current]
    if pending and current > 0:
        backup_before_migration(conn, current, pending[-1][0])
    for version, name, path in pending:
        sql = path.read_text(encoding="utf-8")
        conn.execute("BEGIN IMMEDIATE")
        try:
            # Re-check under the write lock: another process may have migrated.
            if schema_version(conn) >= version:
                conn.execute("ROLLBACK")
                continue
            for stmt in _split_sql(sql):
                conn.execute(stmt)
            conn.execute(
                "INSERT INTO schema_migrations(version, name, applied_at) VALUES (?,?,?)",
                (version, name, now_ms()),
            )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        applied.append(version)
    return applied


def backup_before_migration(conn: sqlite3.Connection, current: int, target: int) -> Path | None:
    """Copy an existing database before its schema changes: SQLite's online
    backup API (consistent even while another process writes) into
    <db folder>\\backups\\pre-migration-v<from>-v<to>-<time>.db, integrity-checked.
    In-memory databases have nothing to keep. If the copy cannot be made, the
    migration does not run."""
    main = next((r[2] for r in conn.execute("PRAGMA database_list") if r[1] == "main"), "")
    if not main:
        return None
    folder = Path(main).parent / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"pre-migration-v{current}-v{target}-{time.strftime('%Y%m%d-%H%M%S')}.db"
    if dest.exists():
        dest = dest.with_name(f"{dest.stem}-{now_ms() % 100000}{dest.suffix}")
    copy = sqlite3.connect(str(dest))
    try:
        conn.backup(copy)
        copy.execute("PRAGMA journal_mode=DELETE")
        check = copy.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        copy.close()
    if check != "ok":
        raise sqlite3.DatabaseError(f"pre-migration backup {dest} failed its integrity check ({check}); "
                                    "the database was not migrated")
    return dest


def _split_sql(script: str) -> list[str]:
    """Split a migration into statements (no triggers, so ';' at end of line
    outside comments is a statement boundary)."""
    lines = []
    for line in script.splitlines():
        stripped = line.strip()
        if stripped.startswith("--"):
            continue
        lines.append(line)
    text = "\n".join(lines)
    stmts, buf = [], []
    for part in text.split(";"):
        buf.append(part)
        candidate = ";".join(buf).strip()
        if sqlite3.complete_statement(candidate + ";"):
            if candidate:
                stmts.append(candidate)
            buf = []
    tail = ";".join(buf).strip()
    if tail:
        stmts.append(tail)
    return stmts


def open_db(path: Path) -> sqlite3.Connection:
    conn = connect(path)
    applied = migrate(conn)
    link_works(conn, full=3 in applied)
    return conn


def link_works(conn: sqlite3.Connection, *, full: bool = False) -> None:
    """Give every film / show record its canonical work (schema v3, watchtracker.works). Right after
    the v3 migration every record is linked; afterwards only records some writer left unlinked, and
    the write lock is taken only when there are any."""
    from . import works
    if schema_version(conn) < 3:
        return
    if not full and conn.execute(f"SELECT 1 FROM media WHERE work_id IS NULL AND {works.ELIGIBLE} LIMIT 1").fetchone() is None:
        return
    with transaction(conn):
        works.sync_all(conn) if full else works.sync(conn)


def integrity_report(conn: sqlite3.Connection) -> dict:
    ic = [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()]
    fk = [dict(r) for r in conn.execute("PRAGMA foreign_key_check").fetchall()]
    return {
        "integrity_check": ic,
        "ok": ic == ["ok"] and not fk,
        "foreign_key_violations": fk,
        "schema_version": schema_version(conn),
        "latest_version": latest_version(),
        "journal_mode": conn.execute("PRAGMA journal_mode").fetchone()[0],
        "synchronous": conn.execute("PRAGMA synchronous").fetchone()[0],
    }


def kv_get(conn: sqlite3.Connection, key: str, default=None):
    row = conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def kv_set(conn: sqlite3.Connection, key: str, value) -> None:
    conn.execute(
        "INSERT INTO kv(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, None if value is None else str(value)),
    )
