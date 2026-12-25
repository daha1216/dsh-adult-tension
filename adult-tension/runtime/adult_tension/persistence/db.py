"""SQLite storage: connection, schema migrations, backups.

One database file per data directory. All state lives here (D3). Migrations
are forward-only. A complete backup precedes any migration of an existing
database. SQLite rolls failed changes back under the original writer lock.
"""

import json
import os
import sqlite3
import time
from contextlib import closing, contextmanager

from . import INTIMATE_MILESTONE_SQL, MARKED_FACT_SQL
from .session_codec import Connection
from .. import DB_SCHEMA_VERSION, MIN_SQLITE, paths
from ..errors import (
    DATA_DIR_UNAVAILABLE,
    MIGRATION_FAILED,
    RUNTIME_UNSUPPORTED,
    STORAGE_BUSY,
    UNSUPPORTED_VERSION,
    AppError,
    detail,
)

BUSY_TIMEOUT_MS = 2000


def sqlite_version_ok():
    return tuple(sqlite3.sqlite_version_info) >= MIN_SQLITE


def connect(path):
    if not sqlite_version_ok():
        raise AppError(
            RUNTIME_UNSUPPORTED,
            "SQLite 版本过低：需要 %s 或更高，当前 %s" % (".".join(map(str, MIN_SQLITE)), sqlite3.sqlite_version),
            [detail("$.sqlite", "SQLite %s" % sqlite3.sqlite_version, "换用自带较新 SQLite 的 Python 3.10+")],
        )
    conn = sqlite3.connect(path, timeout=BUSY_TIMEOUT_MS / 1000.0, isolation_level=None, factory=Connection)
    try:
        conn.execute("PRAGMA busy_timeout=%d" % BUSY_TIMEOUT_MS)
        conn.execute("PRAGMA temp_store=MEMORY")
        mode_row = conn.execute("PRAGMA journal_mode").fetchone()
        if mode_row and str(mode_row[0]).lower() == "wal":
            conn.execute("PRAGMA synchronous=NORMAL")
        else:
            conn.execute("PRAGMA synchronous=FULL")
    except sqlite3.DatabaseError as exc:
        conn.close()
        if _is_busy(exc):
            raise _busy_error(exc)
        raise
    return conn


def storage_unavailable(exc):
    """Only access and I/O failures, not malformed SQL or schema errors."""
    name = getattr(exc, "sqlite_errorname", None)
    if name:
        return name.startswith(("SQLITE_IOERR", "SQLITE_FULL", "SQLITE_CANTOPEN", "SQLITE_READONLY", "SQLITE_AUTH", "SQLITE_PERM"))
    # Python 3.10 does not expose sqlite_errorname.
    return str(exc).lower() in (
        "unable to open database file", "attempt to write a readonly database",
        "disk i/o error", "database or disk is full", "permission denied", "not authorized",
    )


def _is_busy(exc):
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def _busy_error(exc=None):
    return AppError(
        STORAGE_BUSY,
        "数据库正被其他进程占用",
        [detail("$", "存档库正被其他进程读写", "稍后用同一个 request_id 重试", STORAGE_BUSY)],
    )


def begin_write(conn):
    """Start a write transaction or report STORAGE_BUSY."""
    try:
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as exc:
        if _is_busy(exc):
            raise _busy_error(exc)
        raise


@contextmanager
def read_snapshot(conn):
    """Pin one WAL snapshot across the header, lazy facts and archive reads."""
    if conn.in_transaction:
        yield conn
        return
    # Deferred BEGIN takes no writer lock. Release the snapshot before any
    # file export or other slow I/O so checkpoints can make progress.
    conn.execute("BEGIN")
    try:
        yield conn
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")


def _sync_level(conn):
    row = conn.execute("PRAGMA main.synchronous").fetchone()
    if not row or row[0] not in (0, 1, 2, 3):
        raise sqlite3.OperationalError("cannot determine SQLite synchronous level")
    return row[0]


@contextmanager
def durable_save(conn, *, turn=False):
    """Use at least FULL until the session change and its receipt have committed.

    SQLite only permits changing synchronous outside a transaction. This
    setting is local to the connection and is restored even on failure.
    """
    try:
        previous = _sync_level(conn)
        try:
            if previous < 2:
                conn.execute("PRAGMA main.synchronous=FULL")
                if _sync_level(conn) < 2:
                    raise sqlite3.OperationalError("SQLite did not enable FULL synchronization")
            # Consecutive turns mostly rewrite the same pages. A longer
            # interval helps those writes, but bulk save/load checkpoints
            # become slower. Keep custom intervals and other page sizes.
            extend = (turn and conn.execute("PRAGMA page_size").fetchone() == (4096,)
                      and conn.execute("PRAGMA wal_autocheckpoint").fetchone() == (1000,))
            if extend:
                conn.execute("PRAGMA wal_autocheckpoint=2000")
            try:
                yield
            finally:
                if extend:
                    conn.execute("PRAGMA wal_autocheckpoint=1000")
        finally:
            if previous < 2:
                conn.execute("PRAGMA main.synchronous=%d" % previous)
    except sqlite3.DatabaseError as exc:
        if _is_busy(exc):
            raise _busy_error(exc) from exc
        # Keep unrelated SQL and constraint errors visible to the caller.
        name = getattr(exc, "sqlite_errorname", None)
        if name and not storage_unavailable(exc):
            raise
        if not name and not isinstance(exc, sqlite3.OperationalError):
            raise
        # An I/O failure during COMMIT can leave a recoverable WAL record.
        # Never claim either success or definite rollback in that case.
        raise AppError(
            DATA_DIR_UNAVAILABLE,
            "无法确认存档已安全写入，请检查磁盘后用同一个 request_id 重试",
            [detail("$.data_dir", "存档库写入或同步失败", "检查可用空间、写入权限和设备状态，保留原请求重试", DATA_DIR_UNAVAILABLE)],
        ) from exc


def sync_replayed_save(conn):
    """An empty replay transaction does not sync even under FULL.

    A process may have died after writing the WAL commit marker but before
    syncing it. Complete a checkpoint before acknowledging that receipt.
    """
    row = conn.execute("PRAGMA main.wal_checkpoint(FULL)").fetchone()
    if not row:
        raise sqlite3.OperationalError("cannot verify SQLite checkpoint")
    busy, frames, copied = row
    if busy or copied != frames:
        raise _busy_error()


def read_schema_version(conn):
    row = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
    if row is None:
        return 0
    row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    return int(row[0]) if row else 0


def has_receipt(path, scope, request_id):
    """Probe for a retry without creating or upgrading a database on bad input."""
    from pathlib import Path

    if not os.path.isfile(path):
        return False
    # Use the live WAL, never immutable=1. Open an existing database only.
    # SQLite can then clean up its own transient -wal/-shm on last close.
    uri = Path(path).as_uri() + "?mode=rw"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=BUSY_TIMEOUT_MS / 1000.0)) as reader:
            reader.execute("PRAGMA query_only=ON")
            if not reader.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='idempotency'").fetchone():
                return False
            return reader.execute("SELECT 1 FROM idempotency WHERE scope=? AND request_id=?", (scope, request_id)).fetchone() is not None
    except sqlite3.DatabaseError as exc:
        if _is_busy(exc):
            raise _busy_error(exc) from exc
        if not storage_unavailable(exc):
            raise
        raise AppError(DATA_DIR_UNAVAILABLE, "无法查验导入回执", [
            detail("$.data_dir", "无法读取存档库或日志", "检查磁盘和读取权限，保留原请求重试", DATA_DIR_UNAVAILABLE)
        ]) from exc


# ---------------------------------------------------------------------------
# Migrations. Each entry upgrades from version N-1 to N. Pre-release, version 1
# is the initial layout; every later change gets a new, tested migration.


def _exec_script(conn, script):
    # executescript() would COMMIT the surrounding transaction; run statements
    # one by one so that a migration stays atomic.
    for statement in script.split(";"):
        if statement.strip():
            conn.execute(statement)


def _migrate_to_1(conn):
    _exec_script(
        conn,
        """
        CREATE TABLE meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE sessions (
            session_id TEXT PRIMARY KEY,
            revision INTEGER NOT NULL,
            turn INTEGER NOT NULL,
            world_id TEXT NOT NULL,
            world_title TEXT NOT NULL,
            mode TEXT NOT NULL,
            origin TEXT NOT NULL,
            state BLOB NOT NULL,
            content BLOB NOT NULL,
            current_slot TEXT,
            slot_version INTEGER,
            turns_since_save INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE turn_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            turn INTEGER NOT NULL,
            revision INTEGER NOT NULL,
            kind TEXT NOT NULL,
            action_mode TEXT,
            player_input TEXT,
            payload TEXT NOT NULL,
            summary TEXT,
            open_action TEXT,
            undone INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE INDEX turn_log_session ON turn_log(session_id, id);
        CREATE TABLE undo_points (
            session_id TEXT NOT NULL,
            turn INTEGER NOT NULL,
            state BLOB NOT NULL,
            PRIMARY KEY (session_id, turn)
        );
        CREATE TABLE idempotency (
            scope TEXT NOT NULL,
            request_id TEXT NOT NULL,
            digest TEXT NOT NULL,
            response TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (scope, request_id)
        );
        CREATE TABLE archive (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            turn INTEGER,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX archive_session ON archive(session_id, id);
        CREATE TABLE slots (
            name TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            revision INTEGER NOT NULL,
            turn INTEGER NOT NULL,
            world_id TEXT NOT NULL,
            world_title TEXT NOT NULL,
            clock_label TEXT NOT NULL,
            open_action TEXT,
            version INTEGER NOT NULL,
            state BLOB NOT NULL,
            content BLOB NOT NULL,
            archive BLOB NOT NULL,
            saved_at TEXT NOT NULL
        );
        CREATE TABLE opening_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            seed INTEGER NOT NULL,
            signature TEXT NOT NULL,
            world_id TEXT NOT NULL,
            mode TEXT NOT NULL,
            power_structure TEXT NOT NULL,
            identity_id TEXT NOT NULL,
            hook_kind TEXT NOT NULL,
            conditions TEXT NOT NULL,
            content_version TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """
    )


def _migrate_to_2(conn):
    # v2:
    # - facts move out of the per-turn state blob into rows, so a commit's cost
    #   does not grow with the game (domain/facts.py); fact_journal keeps each
    #   turn's previous fact versions for undo and rewrite;
    # - remember the last failed commit per session (next context is full);
    # - index the turn log by turn (undo and rewrite look turns up) and the
    #   idempotency records by scope (trimming stays cheap at 1000 records).
    _exec_script(
        conn,
        """
        CREATE TABLE facts (
            session_id TEXT NOT NULL,
            n INTEGER NOT NULL,
            id TEXT NOT NULL,
            key TEXT NOT NULL,
            head TEXT NOT NULL,
            truth INTEGER NOT NULL,
            visibility TEXT NOT NULL,
            origin TEXT NOT NULL,
            turn INTEGER NOT NULL,
            spreading INTEGER NOT NULL,
            knowers TEXT NOT NULL,
            text TEXT NOT NULL,
            data TEXT NOT NULL,
            PRIMARY KEY (session_id, id)
        );
        CREATE INDEX facts_key ON facts(session_id, key);
        CREATE INDEX facts_spreading ON facts(session_id, spreading);
        CREATE TABLE fact_journal (
            session_id TEXT NOT NULL,
            turn INTEGER NOT NULL,
            id TEXT NOT NULL,
            before TEXT,
            PRIMARY KEY (session_id, turn, id)
        );
        CREATE TABLE commit_failures (
            session_id TEXT PRIMARY KEY,
            revision INTEGER NOT NULL,
            failed_at TEXT NOT NULL
        );
        CREATE INDEX turn_log_turn ON turn_log(session_id, turn);
        CREATE INDEX idempotency_scope ON idempotency(scope);
        """,
    )
    from . import repo
    from ..domain.upgrade import upgrade

    for session_id, blob in conn.execute("SELECT session_id, state FROM sessions").fetchall():
        state = upgrade(repo.unpack(blob))
        repo.insert_facts(conn, session_id, sorted(state.pop("facts").values(), key=lambda f: int(f["id"][1:])))
        conn.execute("UPDATE sessions SET state=? WHERE session_id=?", (repo.pack(state), session_id))
    # Schema 1 never wrote undo points; any there would predate the journal.
    conn.execute("DELETE FROM undo_points")


def _migrate_to_3(conn):
    # v3: a slot is kept like a session: its facts and archive are rows, so
    # saving and loading copy rows inside SQLite instead of decoding and
    # re-encoding everything (their cost no longer grows with the game).
    # Sessions get a write sequence for "most recently played" (timestamps
    # have one-second resolution).
    _exec_script(
        conn,
        """
        ALTER TABLE sessions ADD COLUMN activity INTEGER NOT NULL DEFAULT 0;
        CREATE INDEX sessions_activity ON sessions(activity);
        CREATE TABLE slot_facts (
            slot TEXT NOT NULL,
            n INTEGER NOT NULL,
            id TEXT NOT NULL,
            key TEXT NOT NULL,
            head TEXT NOT NULL,
            truth INTEGER NOT NULL,
            visibility TEXT NOT NULL,
            origin TEXT NOT NULL,
            turn INTEGER NOT NULL,
            spreading INTEGER NOT NULL,
            knowers TEXT NOT NULL,
            text TEXT NOT NULL,
            data TEXT NOT NULL,
            PRIMARY KEY (slot, id)
        );
        CREATE TABLE slot_archive (
            slot TEXT NOT NULL,
            seq INTEGER NOT NULL,
            kind TEXT NOT NULL,
            turn INTEGER,
            payload TEXT NOT NULL,
            PRIMARY KEY (slot, seq)
        );
        """,
    )
    from . import repo
    from ..domain.upgrade import upgrade

    for name, blob, archive in conn.execute("SELECT name, state, archive FROM slots").fetchall():
        state = upgrade(repo.unpack(blob))
        facts = state.pop("facts", None) or {}
        repo.insert_slot_facts(conn, name, sorted(facts.values(), key=lambda f: int(f["id"][1:])))
        for seq, item in enumerate(repo.unpack(archive)):
            conn.execute(
                "INSERT INTO slot_archive(slot, seq, kind, turn, payload) VALUES(?,?,?,?,?)",
                (name, seq, item["kind"], item["turn"], json.dumps(item["payload"], ensure_ascii=False, separators=(",", ":"))),
            )
        conn.execute("UPDATE slots SET state=?, archive=? WHERE name=?", (repo.pack(state), repo.pack([]), name))
    ordered = conn.execute("SELECT session_id FROM sessions ORDER BY updated_at, rowid").fetchall()
    for position, (session_id,) in enumerate(ordered, 1):
        conn.execute("UPDATE sessions SET activity=? WHERE session_id=?", (position, session_id))


def _migrate_to_4(conn):
    # v4: custom worlds the player saved ("保存世界") to open again later.
    _exec_script(
        conn,
        """
        CREATE TABLE my_worlds (
            name TEXT PRIMARY KEY,
            world_id TEXT NOT NULL,
            title TEXT NOT NULL,
            summary TEXT NOT NULL,
            world BLOB NOT NULL,
            saved_at TEXT NOT NULL
        );
        """,
    )


MIGRATIONS = {1: _migrate_to_1, 2: _migrate_to_2, 3: _migrate_to_3, 4: _migrate_to_4}

EXTRA_INDEXES = (
    ("facts_marked", "facts", "CREATE INDEX IF NOT EXISTS facts_marked ON facts(session_id, n) WHERE " + MARKED_FACT_SQL),
    ("archive_intimate", "archive", "CREATE INDEX IF NOT EXISTS archive_intimate ON archive(session_id) WHERE " + INTIMATE_MILESTONE_SQL),
    ("facts_session_n", "facts", "CREATE INDEX IF NOT EXISTS facts_session_n ON facts(session_id, n)"),
    ("facts_turn_order", "facts", "CREATE INDEX IF NOT EXISTS facts_turn_order ON facts(session_id, turn DESC, n)"),
    ("archive_turn", "archive", "CREATE INDEX IF NOT EXISTS archive_turn ON archive(session_id, turn)"),
    ("sessions_current_slot", "sessions", "CREATE INDEX IF NOT EXISTS sessions_current_slot ON sessions(current_slot) WHERE current_slot IS NOT NULL"),
    ("opening_history_seed", "opening_history", "CREATE INDEX IF NOT EXISTS opening_history_seed ON opening_history(seed, id DESC)"),
    ("opening_history_lookup", "opening_history", "CREATE INDEX IF NOT EXISTS opening_history_lookup ON opening_history(world_id, mode, seed)"),
)


def _ensure_indexes(conn):
    """Add backward-compatible v4 secondary indexes when missing (no schema bump)."""
    rows = conn.execute("SELECT type, name FROM sqlite_master WHERE type IN ('table', 'index')").fetchall()
    tables = {name for kind, name in rows if kind == "table"}
    indexes = {name for kind, name in rows if kind == "index"}
    missing = [sql for name, table, sql in EXTRA_INDEXES if table in tables and name not in indexes]
    if not missing:
        return
    if conn.in_transaction:
        for sql in missing:
            conn.execute(sql)
        return
    try:
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as exc:
        if _is_busy(exc):
            return
        raise
    try:
        for sql in missing:
            conn.execute(sql)
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _now_stamp():
    return time.strftime("%Y%m%dT%H%M%S", time.localtime())


def _db_path(conn):
    for _seq, name, path in conn.execute("PRAGMA database_list").fetchall():
        if name == "main":
            return path
    return ""


def backup(conn, backups_dir, label):
    """Publish a closed SQLite backup. A crash can only strand a private copy."""
    import tempfile

    os.makedirs(backups_dir, exist_ok=True)
    target = os.path.join(backups_dir, "adult_tension-%s-%s.db" % (label, _now_stamp()))
    # SQLite may also create a journal beside the destination. Neither an
    # empty file nor a partially copied database should look like a backup.
    with tempfile.TemporaryDirectory(dir=backups_dir, prefix=".tmp-") as temp:
        fd, pending = tempfile.mkstemp(dir=temp)
        os.close(fd)
        with closing(sqlite3.connect(pending)) as dest:
            dest.execute("PRAGMA synchronous=FULL")
            if conn.in_transaction:
                # The original connection holds BEGIN IMMEDIATE throughout.
                source_path = _db_path(conn)
                if not source_path:
                    raise sqlite3.OperationalError("in-memory backup requires an idle source")
                with closing(sqlite3.connect(source_path, timeout=BUSY_TIMEOUT_MS / 1000.0)) as src:
                    src.backup(dest)
            else:
                conn.backup(dest)
            if read_schema_version(dest) != read_schema_version(conn):
                raise sqlite3.DatabaseError("inconsistent backup schema")
        return paths.claim_file(pending, target, numbered=True)


def _fault(name):
    return os.environ.get("ADULT_TENSION_FAULT") == name


def _unsupported_schema(current):
    return AppError(
        UNSUPPORTED_VERSION,
        "数据库来自更新版本的 Skill（数据库格式 %d > %d）" % (current, DB_SCHEMA_VERSION),
        [detail("$.db.schema_version", "数据库格式 %d 比当前支持的 %d 新" % (current, DB_SCHEMA_VERSION), "升级 Skill 到更新的版本；数据库未被修改", UNSUPPORTED_VERSION)],
        found=current,
        supported=DB_SCHEMA_VERSION,
    )


def ensure_schema(conn, backups_dir):
    """Bring the database to DB_SCHEMA_VERSION. Returns a report dict."""
    current = read_schema_version(conn)
    report = {"from": current, "to": DB_SCHEMA_VERSION, "backup": None, "migrated": False}
    if current > DB_SCHEMA_VERSION:
        raise _unsupported_schema(current)
    if current == DB_SCHEMA_VERSION:
        _ensure_indexes(conn)
        try:
            cur_mode = conn.execute("PRAGMA journal_mode").fetchone()
            if cur_mode and str(cur_mode[0]).lower() not in ("wal", "memory"):
                mode_row = conn.execute("PRAGMA journal_mode=WAL").fetchone()
                if mode_row and str(mode_row[0]).lower() == "wal":
                    conn.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.OperationalError:
            pass
        return report
    backup_file = None
    if current < DB_SCHEMA_VERSION:
        try:
            mode_row = conn.execute("PRAGMA journal_mode=WAL").fetchone()
            if mode_row and str(mode_row[0]).lower() == "wal":
                conn.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.OperationalError as exc:
            if _is_busy(exc):
                raise _busy_error(exc)
            raise
    begin_write(conn)
    try:
        # Re-read inside the write lock: another process may have migrated.
        current = read_schema_version(conn)
        report["from"] = current
        if current > DB_SCHEMA_VERSION:
            raise _unsupported_schema(current)
        if current == DB_SCHEMA_VERSION:
            _ensure_indexes(conn)
            conn.execute("COMMIT")
            return report
        if current > 0:
            if not _db_path(conn):
                # In-memory databases have no cross-process contention and cannot
                # call conn.backup() while a write transaction is open on conn.
                conn.execute("ROLLBACK")
                backup_file = backup(conn, backups_dir, "schema%d" % current)
                begin_write(conn)
            else:
                backup_file = backup(conn, backups_dir, "schema%d" % current)
            report["backup"] = backup_file
        for target in range(current + 1, DB_SCHEMA_VERSION + 1):
            MIGRATIONS[target](conn)
            if _fault("migration_fail"):
                raise RuntimeError("injected migration failure")
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)", (str(target),))
        _ensure_indexes(conn)
        conn.execute("COMMIT")
    except AppError:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    except Exception as exc:
        # All migration steps, including DDL, share this transaction. Its
        # rollback restores the pre-migration snapshot. Copying the backup
        # onto the live file after unlocking can erase another writer's save.
        rolled_back = conn.in_transaction
        if rolled_back:
            conn.execute("ROLLBACK")
        restored = backup_file is not None and rolled_back
        if restored:
            msg = "存档库从第 %d 版升级到第 %d 版失败，本次升级已回滚" % (report["from"], DB_SCHEMA_VERSION)
            hint = "已保留升级前的备份。请用兼容版本重新查验存档，避免用旧备份覆盖其他窗口保存的进度"
        elif backup_file is not None or not rolled_back:
            msg = "存档库升级失败，无法确认本次升级是否已回滚"
            hint = "保留数据库、日志及已有备份，检查磁盘和权限后重新查验存档。不要直接覆盖数据库"
        elif report["from"] == 0:
            msg = "存档库初始化（第 %d 版）失败，未写入任何改动" % DB_SCHEMA_VERSION
            hint = "本次初始化未生效，没有改动任何已有进度；请检查目录权限与磁盘空间后重试，或向维护者反馈异常详情"
        else:
            msg = "存档库从第 %d 版升级到第 %d 版失败，原存档库未被修改" % (report["from"], DB_SCHEMA_VERSION)
            hint = "升级在备份前已中止，之前的游玩进度未受改动；请检查目录权限与磁盘空间后重试，或向维护者反馈异常详情"
        raise AppError(
            MIGRATION_FAILED,
            msg,
            [detail("$.db", "%s: %s" % (type(exc).__name__, exc), hint, MIGRATION_FAILED)],
            backup=backup_file,
            restored=restored,
        )
    report["migrated"] = True
    return report
