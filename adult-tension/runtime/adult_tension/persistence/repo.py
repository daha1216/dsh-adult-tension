"""SQL for sessions, facts, turn log, undo points, idempotency, slots, history and archive.

Every function takes an open connection; transactions are owned by the
application's write path. Snapshots are compact JSON compressed with zlib.
States are upgraded to the current state schema when they are read.

A session is stored as a per-turn state blob *without* its facts, plus one
row per fact (domain/facts.py explains why). A loaded session's
state["facts"] is a FactSource that reads rows on demand. Each commit writes
only the facts it changed and journals their previous versions by turn, so
undo and rewrite can put them back. Since DB schema v3, slots use the same
split layout (per-turn blob in slots, facts in slot_facts, archive in
slot_archive); only exports hold a single complete state dict.
"""

import json
import re
import zlib

from . import INTIMATE_MILESTONE_SQL, MARKED_FACT_SQL, session_codec
from ..domain import facts as FA
from ..domain.upgrade import upgrade
from ..errors import NOT_FOUND, AppError, detail

IDEMPOTENCY_KEEP = 1000
HISTORY_KEEP = 50
MILESTONE_KEEP = 20
_CLOCK_STYLE_RE = re.compile(rb'"clock_style"\s*:\s*"([a-z_]+)"')
_FORK_ORIGIN_RE = re.compile(r"^fork:(s_[a-z0-9]{2,38})@(\d+)(?:#([a-z0-9_]+))?(?:\|(.*))?$")
_LINEAGE_ORIGIN_RE = re.compile(r"^(?:load_slot|import):(s_[a-z0-9]{2,38})$")
_CLOCK_STYLE_CACHE = {}


def pack(obj, *, level=6):
    return zlib.compress(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), level)


def hot(state):
    """The per-turn blob: the state without its facts."""
    return {k: v for k, v in state.items() if k != "facts"}


def _session_blob(state, conn=None):
    """Keep small changes to state from moving the large content blob after it.

    With a stable record length SQLite can leave identical overflow pages
    untouched. Only internal session blobs (and their direct SQL copies)
    have padding after the zlib stream. Existing readers use zlib.decompress,
    which stops at the checksum. Exported milestone streams must stay exact.
    """
    return session_codec.pack_state(conn, hot(state))


# -- facts --------------------------------------------------------------------


def _dump(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def fact_row(session_id, fact):
    knowers = "," + ",".join(fact["known_by"] + fact["believed_by"]) + ","
    spreading = 1 if fact.get("spreading") and fact["visibility"] != "inner" else 0
    return (
        session_id,
        FA.order(fact),
        fact["id"],
        fact["key"],
        fact["key"].split(".", 1)[0],
        1 if fact["truth"] else 0,
        fact["visibility"],
        fact["origin"],
        fact["turn"],
        spreading,
        knowers,
        fact["text"],
        _dump(fact),
    )


FACT_COLUMNS = "n, id, key, head, truth, visibility, origin, turn, spreading, knowers, text, data"
FACT_INSERT = "INSERT OR REPLACE INTO facts(session_id, %s) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)" % FACT_COLUMNS


def insert_facts(conn, session_id, facts):
    conn.executemany(FACT_INSERT, [fact_row(session_id, f) for f in facts])


def insert_slot_facts(conn, slot, facts):
    conn.executemany(
        "INSERT INTO slot_facts(slot, %s) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)" % FACT_COLUMNS,
        [fact_row(slot, f) for f in facts],
    )


class FactSource(FA.FactsAPI):
    """One session's facts, read from the facts table on demand."""

    query = "SELECT id, data FROM facts WHERE session_id=?"

    def __init__(self, conn, session_id):
        self.conn = conn
        self.session_id = session_id
        self.cache = {}

    def _rows(self, where, args, tail=" ORDER BY n", *, query=None):
        return list(self._iter_rows(where, args, tail, query=query))

    def _iter_rows(self, where, args, tail=" ORDER BY n", *, query=None):
        sql = (query or self.query) + where + tail
        for fid, data in self.conn.execute(sql, (self.session_id,) + tuple(args)):
            fact = self.cache.get(fid)
            if fact is None:
                fact = self.cache[fid] = json.loads(data)
            yield fact

    def get(self, fid, default=None):
        if fid in self.cache:
            return self.cache[fid]
        found = self._rows(" AND id=?", (fid,), "")
        return found[0] if found else default

    def all(self):
        return self._rows("", ())

    def by_key(self, key):
        return self._rows(" AND key=?", (key,))

    def known_to(self, cid):
        return self._rows(" AND instr(knowers, ?) > 0", ("," + cid + ",",))

    def private_truths(self, cid):
        # The caller only needs the first fact with unequal knowledge.
        # Filter using the columns maintained by fact_row, then decode lazily.
        return self._iter_rows(" AND visibility='private' AND truth=1 AND instr(knowers, ?) > 0",
                               ("," + cid + ",",))

    def milestones(self, cid):
        # fact_row writes JSON with plain field names. This prefilter is
        # deliberately loose. Check the decoded flag, even on a text match.
        # Without statistics SQLite can prefer the entire session in n
        # order to the much smaller partial index in the same order. A
        # busy upgrade can leave the index absent. Slots use another table.
        query = self.query
        if self.query == FactSource.query and self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND tbl_name='facts' AND name='facts_marked'"
        ).fetchone():
            query = "SELECT id, data FROM facts INDEXED BY facts_marked WHERE session_id=?"
        rows = self._rows(
            " AND instr(knowers, ?) > 0 AND " + MARKED_FACT_SQL,
            ("," + cid + ",",),
            query=query,
        )
        return [f for f in rows if f.get("milestone")]

    def spreading(self):
        return self._rows(" AND spreading=1", ())

    def player_ranked(self, player, present_ids, present_names, recent_turn, limit=None, exclude=()):
        # The same unboosted order as facts.rank_key, computed by SQLite so that only
        # the returned rows are decoded.
        mention, args = [], []
        if present_ids:
            mention.append("head IN (%s)" % ",".join("?" * len(present_ids)))
            args.extend(present_ids)
        for name in present_names:
            if name:
                mention.append("instr(text, ?) > 0")
                args.append(name)
        where = " AND instr(knowers, ?) > 0"
        where_args = ["," + player + ","]
        if exclude:
            where += " AND id NOT IN (%s)" % ",".join("?" * len(exclude))
            where_args.extend(exclude)
        if not mention and limit is not None:
            # Without an NPC mention boost, the recency bonus preserves the
            # turn order. Unless the prefix contains a penalized setup fact,
            # no later row can outrank it. Read just that indexed prefix.
            prefix = self._rows(where, where_args + [limit], " ORDER BY turn DESC, n LIMIT ?")
            if not any(f["origin"] == "setup" and f["key"].split(".", 1)[0] == "player" for f in prefix):
                return prefix
        tail = (
            " ORDER BY (CASE WHEN %s THEN 3 ELSE 0 END) + (CASE WHEN turn >= ? THEN 2 ELSE 0 END)"
            " - (CASE WHEN origin='setup' AND head='player' THEN 1 ELSE 0 END) DESC, turn DESC, n"
        ) % (" OR ".join(mention) or "0")
        tail_args = args + [recent_turn]
        if limit is not None:
            tail += " LIMIT ?"
            tail_args.append(limit)
        return self._rows(where, where_args + tail_args, tail)


class SlotFactSource(FactSource):
    """The same read interface on the saved copy, independent of its live session."""

    query = "SELECT id, data FROM slot_facts WHERE slot=?"


def _update_fact(conn, session_id, fact):
    """Update knowledge in place when all indexed attributes still match."""
    row = fact_row(session_id, fact)
    sid, n, fid, key, head, truth, visibility, origin, turn, spreading, knowers, text, data = row
    updated = conn.execute(
        "UPDATE facts SET knowers=?, data=? WHERE session_id=? AND id=? "
        "AND n=? AND key=? AND head=? AND truth=? AND visibility=? AND origin=? AND turn=? AND spreading=? AND text=?",
        (knowers, data, sid, fid, n, key, head, truth, visibility, origin, turn, spreading, text),
    )
    if not updated.rowcount:
        conn.execute(FACT_INSERT, row)


def write_fact_changes(conn, session_id, turn, view):
    """Store a commit's new and changed facts; journal what they were."""
    changed = view.changed_facts()
    if not changed:
        return
    for fact in changed:
        if view.before[fact["id"]] is None:
            conn.execute(FACT_INSERT, fact_row(session_id, fact))
        else:
            _update_fact(conn, session_id, fact)
    conn.executemany(
        "INSERT OR IGNORE INTO fact_journal(session_id, turn, id, before) VALUES(?,?,?,?)",
        [(session_id, turn, f["id"], None if view.before[f["id"]] is None else _dump(view.before[f["id"]])) for f in changed],
    )


def revert_turn_facts(conn, session_id, turn):
    """Put the facts back as they were before `turn` (undo, rewrite)."""
    rows = conn.execute("SELECT id, before FROM fact_journal WHERE session_id=? AND turn=?", (session_id, turn)).fetchall()
    for fid, before in rows:
        if before is None:
            conn.execute("DELETE FROM facts WHERE session_id=? AND id=?", (session_id, fid))
        else:
            _update_fact(conn, session_id, json.loads(before))
    conn.execute("DELETE FROM fact_journal WHERE session_id=? AND turn=?", (session_id, turn))


def count_facts(conn, session_id):
    return conn.execute("SELECT COUNT(*) FROM facts WHERE session_id=?", (session_id,)).fetchone()[0]


def unpack(blob):
    return json.loads(zlib.decompress(blob).decode("utf-8"))


def _clock_style_from_blob(blob):
    cache_key = (len(blob), blob[:32], blob[-16:])
    cached = _CLOCK_STYLE_CACHE.get(cache_key)
    if cached is not None:
        return cached
    head = zlib.decompressobj().decompress(blob, 8192)
    match = _CLOCK_STYLE_RE.search(head) or _CLOCK_STYLE_RE.search(zlib.decompress(blob))
    style = match.group(1).decode("ascii") if match else "hm"
    if len(_CLOCK_STYLE_CACHE) >= 256:
        _CLOCK_STYLE_CACHE.clear()
    _CLOCK_STYLE_CACHE[cache_key] = style
    return style


def _missing_session(session_id):
    return AppError(
        NOT_FOUND,
        "找不到这局游玩记录：%s" % session_id,
        [detail("$.session_id", "找不到这局游玩记录：%s" % session_id, "用 list-sessions 查看可继续的游玩记录", NOT_FOUND)],
    )


# -- sessions -----------------------------------------------------------------

SESSION_COLUMNS = (
    "session_id",
    "revision",
    "turn",
    "world_id",
    "world_title",
    "mode",
    "origin",
    "current_slot",
    "slot_version",
    "turns_since_save",
    "created_at",
    "updated_at",
)


def load_session(conn, session_id, with_content=True):
    columns = ", ".join(SESSION_COLUMNS) + ", state" + (", content" if with_content else "")
    row = conn.execute("SELECT %s FROM sessions WHERE session_id=?" % columns, (session_id,)).fetchone()
    if row is None:
        raise _missing_session(session_id)
    info = dict(zip(SESSION_COLUMNS, row[: len(SESSION_COLUMNS)]))
    info["state"] = upgrade(session_codec.load_state(conn, row[len(SESSION_COLUMNS)]))
    info["state"]["facts"] = FactSource(conn, session_id)
    if with_content:
        info["content"] = session_codec.load_content(conn, row[len(SESSION_COLUMNS) + 1])
    return info


def session_clock_style(conn, session_id):
    row = conn.execute("SELECT content FROM sessions WHERE session_id=?", (session_id,)).fetchone()
    if row is None:
        raise _missing_session(session_id)
    return _clock_style_from_blob(row[0])


def session_raw_content(conn, session_id):
    row = conn.execute("SELECT content FROM sessions WHERE session_id=?", (session_id,)).fetchone()
    if row is None:
        raise _missing_session(session_id)
    return row[0]


def session_origin(conn, session_id):
    if not session_id:
        return None
    row = conn.execute("SELECT origin FROM sessions WHERE session_id=?", (session_id,)).fetchone()
    return row[0] if row else None


def insert_session(conn, state, content, origin, now, current_slot=None, slot_version=None, with_facts=True, raw_content=None):
    """A new session from a complete state (opening, import); a load copies
    the slot's fact rows and compressed content blob directly."""
    if with_facts:
        insert_facts(conn, state["session_id"], FA.of(state).all())
    conn.execute(
        "INSERT INTO sessions(session_id, revision, turn, world_id, world_title, mode, origin, state, content, "
        "current_slot, slot_version, turns_since_save, created_at, updated_at, activity) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,(SELECT COALESCE(MAX(activity), 0) + 1 FROM sessions))",
        (
            state["session_id"],
            state["revision"],
            state["turn"],
            state["world_id"],
            state["world_title"],
            state["mode"],
            origin,
            _session_blob(state, conn),
            raw_content if raw_content is not None else pack(content),
            current_slot,
            slot_version,
            0,
            now,
            now,
        ),
    )


def update_session(conn, state, now, turns_since_save=None):
    """Write the per-turn blob; fact rows are written by write_fact_changes()."""
    touch = "activity=(SELECT COALESCE(MAX(activity), 0) + 1 FROM sessions)"
    if turns_since_save is None:
        conn.execute(
            "UPDATE sessions SET revision=?, turn=?, mode=?, state=?, updated_at=?, %s WHERE session_id=?" % touch,
            (state["revision"], state["turn"], state["mode"], _session_blob(state, conn), now, state["session_id"]),
        )
    else:
        conn.execute(
            "UPDATE sessions SET revision=?, turn=?, mode=?, state=?, updated_at=?, turns_since_save=?, %s WHERE session_id=?" % touch,
            (state["revision"], state["turn"], state["mode"], _session_blob(state, conn), now, turns_since_save, state["session_id"]),
        )


def set_save_info(conn, session_id, slot, version, now):
    conn.execute(
        "UPDATE sessions SET current_slot=?, slot_version=?, turns_since_save=0, updated_at=? WHERE session_id=?",
        (slot, version, now, session_id),
    )


def session_exists(conn, session_id):
    return conn.execute("SELECT 1 FROM sessions WHERE session_id=?", (session_id,)).fetchone() is not None


def has_sessions(conn):
    return conn.execute("SELECT 1 FROM sessions LIMIT 1").fetchone() is not None


def session_summary(conn, session_id):
    row = conn.execute("SELECT world_title, turn FROM sessions WHERE session_id=?", (session_id,)).fetchone()
    if row is None:
        raise _missing_session(session_id)
    return {"world_title": row[0], "turn": row[1]}


def list_sessions(conn, limit=10):
    """Most recently played first, with each one's per-turn state."""
    rows = conn.execute(
        "SELECT session_id, world_title, mode, turn, revision, current_slot, turns_since_save, origin, updated_at, state, content "
        "FROM sessions ORDER BY activity DESC LIMIT ?",
        (limit,),
    ).fetchall()
    keys = ("session_id", "world_title", "mode", "turn", "revision", "current_slot", "turns_since_save", "origin", "updated_at")
    styles = {}
    out = []
    for row in rows:
        item = dict(zip(keys, row[: len(keys)]))
        item["state"] = upgrade(unpack(row[len(keys)]))
        content_blob = row[len(keys) + 1]
        item["raw_content"] = content_blob
        style = styles.get(content_blob)
        if style is None:
            style = styles[content_blob] = _clock_style_from_blob(content_blob)
        item["clock_style"] = style
        out.append(item)
    return out


# -- turn log -------------------------------------------------------------------


def insert_turn_log(conn, session_id, turn, revision, kind, action_mode, player_input, payload, summary, open_action, now):
    conn.execute(
        "INSERT INTO turn_log(session_id, turn, revision, kind, action_mode, player_input, payload, summary, open_action, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (session_id, turn, revision, kind, action_mode, player_input, json.dumps(payload, ensure_ascii=False, separators=(",", ":")), summary, open_action, now),
    )


def recent_turn_log(conn, session_id, limit=5):
    rows = conn.execute(
        "SELECT turn, revision, kind, action_mode, payload, summary, undone, created_at FROM turn_log "
        "WHERE session_id=? ORDER BY id DESC LIMIT ?",
        (session_id, limit),
    ).fetchall()
    keys = ("turn", "revision", "kind", "action_mode", "payload", "summary", "undone", "created_at")
    out = []
    for row in rows:
        item = dict(zip(keys, row))
        item["payload"] = json.loads(item["payload"])
        out.append(item)
    return out


def mark_turn_undone(conn, session_id, turn):
    conn.execute("UPDATE turn_log SET undone=1 WHERE session_id=? AND turn=? AND kind='commit' AND undone=0", (session_id, turn))


SESSION_TABLES = frozenset(
    {"sessions", "turn_log", "undo_points", "archive", "slots", "facts", "fact_journal", "commit_failures"}
)


def count_rows(conn, table, session_id):
    if table not in SESSION_TABLES:
        raise ValueError("unsupported table for count_rows: %r" % (table,))
    return conn.execute("SELECT COUNT(*) FROM %s WHERE session_id=?" % table, (session_id,)).fetchone()[0]


# -- undo points ------------------------------------------------------------------
# The state before turn N is stored under (session, N). Undo and rewrite read
# it; a load starts a new session, so its undo history starts empty.


def save_undo_point_from_session(conn, session_id, turn):
    """Store the session's current (pre-commit) state blob as the point for `turn`."""
    conn.execute(
        "INSERT OR REPLACE INTO undo_points(session_id, turn, state) SELECT session_id, ?, state FROM sessions WHERE session_id=?",
        (turn, session_id),
    )


def put_undo_point(conn, session_id, turn, state):
    conn.execute("INSERT OR REPLACE INTO undo_points(session_id, turn, state) VALUES(?,?,?)", (session_id, turn, pack(hot(state))))


def undo_point(conn, session_id, turn):
    row = conn.execute("SELECT state FROM undo_points WHERE session_id=? AND turn=?", (session_id, turn)).fetchone()
    return upgrade(unpack(row[0])) if row else None


def delete_undo_point(conn, session_id, turn):
    conn.execute("DELETE FROM undo_points WHERE session_id=? AND turn=?", (session_id, turn))


def trim_undo_points(conn, session_id, keep):
    conn.execute(
        "DELETE FROM undo_points WHERE session_id=? AND turn NOT IN "
        "(SELECT turn FROM undo_points WHERE session_id=? ORDER BY turn DESC LIMIT ?)",
        (session_id, session_id, keep),
    )
    # The fact journal of a turn is only needed while its undo point exists.
    conn.execute(
        "DELETE FROM fact_journal WHERE session_id=? AND turn < "
        "(SELECT COALESCE(MIN(turn), 1000000000) FROM undo_points WHERE session_id=?)",
        (session_id, session_id),
    )


# -- commit failures ----------------------------------------------------------------
# A failed commit leaves a marker; the next successful commit returns the full
# context (DESIGN_DECISIONS defaults: "上一次提交出错").


def mark_commit_failure(conn, session_id, now):
    row = conn.execute("SELECT revision FROM sessions WHERE session_id=?", (session_id,)).fetchone()
    if row is not None:
        conn.execute("INSERT OR REPLACE INTO commit_failures(session_id, revision, failed_at) VALUES(?,?,?)", (session_id, row[0], now))


def commit_failure(conn, session_id):
    row = conn.execute("SELECT revision FROM commit_failures WHERE session_id=?", (session_id,)).fetchone()
    return row[0] if row else None


def take_commit_failure(conn, session_id):
    row = conn.execute("SELECT revision FROM commit_failures WHERE session_id=?", (session_id,)).fetchone()
    if row is None:
        return None
    conn.execute("DELETE FROM commit_failures WHERE session_id=?", (session_id,))
    return row[0]


# -- idempotency ----------------------------------------------------------------


def idem_get(conn, scope, request_id):
    row = conn.execute("SELECT digest, response FROM idempotency WHERE scope=? AND request_id=?", (scope, request_id)).fetchone()
    if row is None:
        return None
    return {"digest": row[0], "response": unpack(row[1])}


def idem_put(conn, scope, request_id, digest, response, now):
    # Note: idempotency.response is declared TEXT in v1 DDL, but SQLite dynamic
    # typing stores zlib-compressed UTF-8 JSON bytes via pack()/unpack().
    conn.execute(
        "INSERT INTO idempotency(scope, request_id, digest, response, created_at) VALUES(?,?,?,?,?)",
        (scope, request_id, digest, pack(response), now),
    )
    # Keep the newest IDEMPOTENCY_KEEP rows of the scope. The index on scope
    # (rowids in order) finds the cut-off without reading the whole scope.
    conn.execute(
        "DELETE FROM idempotency WHERE scope=? AND rowid < "
        "(SELECT rowid FROM idempotency WHERE scope=? ORDER BY rowid DESC LIMIT 1 OFFSET ?)",
        (scope, scope, IDEMPOTENCY_KEEP - 1),
    )


def idem_count(conn, scope):
    return conn.execute("SELECT COUNT(*) FROM idempotency WHERE scope=?", (scope,)).fetchone()[0]


# -- slots ------------------------------------------------------------------------

SLOT_COLUMNS = ("name", "session_id", "revision", "turn", "world_id", "world_title", "clock_label", "open_action", "version", "saved_at")


# A slot is a complete copy of a session at one revision, kept like a session:
# the per-turn blob and content in `slots`, facts in `slot_facts`, archive in
# `slot_archive`. Saving and loading copy rows inside SQLite.


def get_slot(conn, name, with_blobs=False):
    columns = ", ".join(SLOT_COLUMNS) + (", state, content" if with_blobs else "")
    row = conn.execute("SELECT %s FROM slots WHERE name=?" % columns, (name,)).fetchone()
    if row is None:
        return None
    info = dict(zip(SLOT_COLUMNS, row[: len(SLOT_COLUMNS)]))
    if with_blobs:
        info["state"] = upgrade(session_codec.load_state(conn, row[len(SLOT_COLUMNS)]))
        raw_content = row[len(SLOT_COLUMNS) + 1]
        info["raw_content"] = raw_content
        info["content"] = session_codec.load_content(conn, raw_content)
    return info


_SLOT_FACT_MATCH = " AND ".join("s.%s=f.%s" % (col, col) for col in FACT_COLUMNS.split(", "))


def put_slot(conn, name, session_id, clock_label, open_action, version, now):
    """Copy the session as it is stored now into the slot `name`."""
    if not session_exists(conn, session_id):
        raise _missing_session(session_id)
    updated = conn.execute(
        "UPDATE slots SET (session_id, revision, turn, world_id, world_title, state, content)="
        "(SELECT session_id, revision, turn, world_id, world_title, state, content FROM sessions WHERE session_id=?), "
        "clock_label=?, open_action=?, version=?, archive=?, saved_at=? WHERE name=?",
        (session_id, clock_label, open_action, version, pack([]), now, name),
    )
    if not updated.rowcount:
        conn.execute(
            "INSERT INTO slots(name, session_id, revision, turn, world_id, world_title, clock_label, open_action, version, state, content, archive, saved_at) "
            "SELECT ?, session_id, revision, turn, world_id, world_title, ?, ?, ?, state, content, ?, ? FROM sessions WHERE session_id=?",
            (name, clock_label, open_action, version, pack([]), now, session_id),
        )
    # Undo, rewrite and saves from another session can remove rows or reuse
    # identifiers. Match the complete row, including denormalized columns.
    conn.execute(
        "DELETE FROM slot_facts WHERE slot=? AND NOT EXISTS "
        "(SELECT 1 FROM facts WHERE session_id=? AND id=slot_facts.id)",
        (name, session_id),
    )
    conn.execute(
        "INSERT OR REPLACE INTO slot_facts(slot, {0}) SELECT ?1, {0} FROM facts f WHERE session_id=?2 "
        "AND NOT EXISTS (SELECT 1 FROM slot_facts s WHERE s.slot=?1 AND {1})".format(FACT_COLUMNS, _SLOT_FACT_MATCH),
        (name, session_id),
    )
    conn.execute(
        "DELETE FROM slot_archive WHERE slot=? AND NOT EXISTS "
        "(SELECT 1 FROM archive WHERE id=slot_archive.seq AND session_id=?)",
        (name, session_id),
    )
    conn.execute(
        "INSERT OR REPLACE INTO slot_archive(slot, seq, kind, turn, payload) "
        "SELECT ?1, id, kind, turn, payload FROM archive a WHERE session_id=?2 "
        "AND NOT EXISTS (SELECT 1 FROM slot_archive s WHERE s.slot=?1 AND s.seq=a.id "
        "AND s.kind=a.kind AND s.turn IS a.turn AND s.payload=a.payload)",
        (name, session_id),
    )


def copy_slot_rows(conn, name, session_id, now):
    """A load: the slot's facts and archive become the new session's."""
    conn.execute(
        "INSERT INTO facts(session_id, {0}) SELECT ?, {0} FROM slot_facts WHERE slot=?".format(FACT_COLUMNS),
        (session_id, name),
    )
    conn.execute(
        "INSERT INTO archive(session_id, kind, turn, payload, created_at) SELECT ?, kind, turn, payload, ? FROM slot_archive WHERE slot=? ORDER BY seq",
        (session_id, now, name),
    )


def slot_facts(conn, name):
    return {fid: json.loads(data) for fid, data in conn.execute("SELECT id, data FROM slot_facts WHERE slot=? ORDER BY n", (name,))}


def slot_archive(conn, name):
    rows = conn.execute("SELECT kind, turn, payload FROM slot_archive WHERE slot=? ORDER BY seq", (name,)).fetchall()
    return [{"kind": r[0], "turn": r[1], "payload": json.loads(r[2])} for r in rows]


def list_slots(conn):
    rows = conn.execute("SELECT %s FROM slots ORDER BY saved_at DESC, name" % ", ".join(SLOT_COLUMNS)).fetchall()
    return [dict(zip(SLOT_COLUMNS, row)) for row in rows]


def _drop_slot_rows(conn, name):
    conn.execute("DELETE FROM slots WHERE name=?", (name,))
    conn.execute("DELETE FROM slot_facts WHERE slot=?", (name,))
    conn.execute("DELETE FROM slot_archive WHERE slot=?", (name,))


def delete_slot(conn, name):
    """An explicit deletion: sessions whose current slot it was no longer have one."""
    _drop_slot_rows(conn, name)
    conn.execute("UPDATE sessions SET current_slot=NULL, slot_version=NULL WHERE current_slot=?", (name,))


# -- archive -----------------------------------------------------------------------


def archive_items(conn, session_id):
    rows = conn.execute("SELECT kind, turn, payload FROM archive WHERE session_id=? ORDER BY id", (session_id,)).fetchall()
    return [{"kind": r[0], "turn": r[1], "payload": json.loads(r[2])} for r in rows]


def add_archive(conn, session_id, kind, turn, payload, now):
    conn.execute(
        "INSERT INTO archive(session_id, kind, turn, payload, created_at) VALUES(?,?,?,?,?)",
        (session_id, kind, turn, json.dumps(payload, ensure_ascii=False, separators=(",", ":")), now),
    )


def delete_archive_turn(conn, session_id, turn):
    conn.execute("DELETE FROM archive WHERE session_id=? AND turn=?", (session_id, turn))


def restore_archive(conn, session_id, items, now):
    for item in items:
        add_archive(conn, session_id, item["kind"], item["turn"], item["payload"], now)


def count_archive(conn, session_id):
    return conn.execute("SELECT COUNT(*) FROM archive WHERE session_id=?", (session_id,)).fetchone()[0]


# -- parallel timeline milestones & branches (schema v4 compatible) -------------


def encode_fork_origin(parent_session_id, fork_turn, milestone_id=None, label=None):
    base = "fork:%s@%d" % (parent_session_id, fork_turn)
    if milestone_id:
        base += "#%s" % milestone_id
    if label:
        clean = re.sub(r"[\r\n|]+", " ", label).strip()[:40]
        if clean:
            base += "|%s" % clean
    return base


def parse_fork_origin(origin):
    if not isinstance(origin, str) or not origin.startswith("fork:"):
        return None
    match = _FORK_ORIGIN_RE.match(origin)
    if match is None:
        return None
    return {
        "parent_session_id": match.group(1),
        "fork_turn": int(match.group(2)),
        "milestone_id": match.group(3),
        "label": match.group(4) or None,
    }


def parse_lineage_parent(origin):
    fork_info = parse_fork_origin(origin)
    if fork_info is not None:
        return fork_info["parent_session_id"]
    if isinstance(origin, str):
        match = _LINEAGE_ORIGIN_RE.match(origin)
        if match is not None:
            return match.group(1)
    return None


def add_milestone(conn, session_id, turn, clock_label, title, full_state_dict, kinds, now, milestone_id=None):
    import base64

    mid = milestone_id or ("m_t%d" % turn)
    conn.execute("DELETE FROM archive WHERE session_id=? AND kind='milestone' AND turn=?", (session_id, turn))
    payload = {
        "id": mid,
        "turn": turn,
        "clock_label": clock_label,
        "title": title,
        "kinds": list(kinds or ()),
        "state_zlib": base64.b64encode(pack(full_state_dict)).decode("ascii"),
    }
    add_archive(conn, session_id, "milestone", turn, payload, now)
    conn.execute(
        "DELETE FROM archive WHERE session_id=? AND kind='milestone' AND id NOT IN "
        "(SELECT id FROM archive WHERE session_id=? AND kind='milestone' ORDER BY turn DESC, id DESC LIMIT ?)",
        (session_id, session_id, MILESTONE_KEEP),
    )
    return {"id": mid, "turn": turn, "clock_label": clock_label, "title": title}


def prior_intimate_tags(conn, session_id, turn):
    """Recover first-occurrence tags even when a legacy counter is incomplete."""
    rows = conn.execute(
        "SELECT turn, payload FROM archive WHERE session_id=? AND " + INTIMATE_MILESTONE_SQL,
        (session_id,),
    )
    tags = set()
    for archived_turn, raw in rows:
        item = json.loads(raw)
        if item.get("turn", archived_turn) < turn:
            tags.update(k for k in item.get("kinds") or () if isinstance(k, str) and k.startswith("intimate:"))
    return tags


def list_milestones(conn, session_id):
    rows = conn.execute(
        "SELECT turn, payload FROM archive WHERE session_id=? AND kind='milestone' ORDER BY turn ASC, id ASC",
        (session_id,),
    ).fetchall()
    out = []
    for turn, raw in rows:
        data = json.loads(raw)
        out.append(
            {
                "id": data["id"],
                "turn": data.get("turn", turn),
                "clock_label": data["clock_label"],
                "title": data["title"],
                "kinds": data.get("kinds") or [],
            }
        )
    return out


def get_milestone(conn, session_id, milestone_id=None, turn=None):
    rows = conn.execute(
        "SELECT turn, payload FROM archive WHERE session_id=? AND kind='milestone' ORDER BY id DESC",
        (session_id,),
    ).fetchall()
    for row_turn, raw in rows:
        data = json.loads(raw)
        m_turn = data.get("turn", row_turn)
        if milestone_id is not None and data.get("id") != milestone_id:
            continue
        if turn is not None and m_turn != turn:
            continue
        import base64

        state_bytes = base64.b64decode(data["state_zlib"].encode("ascii"))
        return {
            "id": data["id"],
            "turn": m_turn,
            "clock_label": data["clock_label"],
            "title": data["title"],
            "state": upgrade(unpack(state_bytes)),
        }
    return None


def undo_turn_bounds(conn, session_id, current_turn):
    row = conn.execute("SELECT MIN(turn) FROM undo_points WHERE session_id=?", (session_id,)).fetchone()
    earliest_undo = row[0] if row and row[0] is not None else None
    low = (earliest_undo - 1) if earliest_undo is not None else current_turn
    return [max(1, low), current_turn]


def fork_snapshot_at_turn(conn, parent_session, target_turn):
    """Reconstruct (complete_state_dict, title_or_none, milestone_id_or_none) at
    `target_turn` without modifying the parent session."""
    sid = parent_session["session_id"]
    milestone = get_milestone(conn, sid, turn=target_turn)
    if milestone is not None:
        return milestone["state"], milestone["title"], milestone["id"]
    current_turn = parent_session["turn"]
    if target_turn == current_turn:
        return FA.full_state(parent_session["state"]), None, None
    if target_turn < 1 or target_turn > current_turn:
        return None, None, None
    snap = undo_point(conn, sid, target_turn + 1)
    if snap is None or snap.get("turn") != target_turn:
        return None, None, None
    facts_map = dict(FA.of(parent_session["state"]).as_dict())
    journal_rows = conn.execute(
        "SELECT id, before FROM fact_journal WHERE session_id=? AND turn>? ORDER BY turn DESC",
        (sid, target_turn),
    ).fetchall()
    for fid, before in journal_rows:
        if before is None:
            facts_map.pop(fid, None)
        else:
            facts_map[fid] = json.loads(before)
    snap["facts"] = facts_map
    return snap, None, None


def copy_archive_up_to(conn, src_session_id, dst_session_id, max_turn, now):
    conn.execute(
        "INSERT INTO archive(session_id, kind, turn, payload, created_at) "
        "SELECT ?, kind, turn, payload, ? FROM archive "
        "WHERE session_id=? AND (turn IS NULL OR turn<=?) ORDER BY id ASC",
        (dst_session_id, now, src_session_id, max_turn),
    )


def timeline_tree(conn, session_id):
    """Return (root_session_id, branches_list) for the parallel story tree containing `session_id`."""
    if not session_exists(conn, session_id):
        raise _missing_session(session_id)
    meta_rows = conn.execute(
        "SELECT session_id, world_id, world_title, mode, turn, revision, origin, created_at, updated_at, activity "
        "FROM sessions ORDER BY activity ASC, rowid ASC"
    ).fetchall()
    by_id = {}
    for row in meta_rows:
        sid = row[0]
        fork_info = parse_fork_origin(row[6])
        by_id[sid] = {
            "session_id": sid,
            "world_id": row[1],
            "world_title": row[2],
            "mode": row[3],
            "turn": row[4],
            "revision": row[5],
            "origin": row[6],
            "parent_session_id": fork_info["parent_session_id"] if fork_info else None,
            "lineage_parent": parse_lineage_parent(row[6]),
            "fork_turn": fork_info["fork_turn"] if fork_info else None,
            "fork_milestone_id": fork_info["milestone_id"] if fork_info else None,
            "branch_label": fork_info["label"] if fork_info else None,
            "created_at": row[7],
            "updated_at": row[8],
            "activity": row[9],
        }

    def root_of(sid):
        cur = sid
        seen = set()
        while cur in by_id and cur not in seen:
            seen.add(cur)
            parent = by_id[cur]["lineage_parent"]
            if parent and parent in by_id:
                cur = parent
            elif parent:
                return parent
            else:
                return cur
        return cur

    target_root = root_of(session_id)
    member_ids = [sid for sid in by_id if root_of(sid) == target_root]
    styles = {}
    branches = []
    for sid in member_ids:
        state_blob, content_blob, slot, unsaved = conn.execute(
            "SELECT state, content, current_slot, turns_since_save FROM sessions WHERE session_id=?", (sid,)
        ).fetchone()
        item = dict(by_id[sid])
        item["state"] = upgrade(unpack(state_blob))
        item.update(raw_content=content_blob, current_slot=slot, turns_since_save=unsaved)
        style = styles.get(content_blob)
        if style is None:
            style = styles[content_blob] = _clock_style_from_blob(content_blob)
        item["clock_style"] = style
        branches.append(item)
    branches.sort(key=lambda b: (b["session_id"] != target_root, b["fork_turn"] or 0, b["activity"]))
    return target_root, branches


# -- opening history -----------------------------------------------------------------


def add_opening(conn, seed, result, conditions, content_version, now):
    conn.execute(
        "INSERT INTO opening_history(seed, signature, world_id, mode, power_structure, identity_id, hook_kind, conditions, content_version, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            seed,
            result["signature"],
            result["world_id"],
            result["mode"],
            result["power_structure"],
            result["identity_id"],
            result["hook_kind"],
            json.dumps(conditions, ensure_ascii=False, sort_keys=True),
            content_version,
            now,
        ),
    )
    conn.execute(
        "DELETE FROM opening_history WHERE id NOT IN (SELECT id FROM opening_history ORDER BY id DESC LIMIT ?)",
        (HISTORY_KEEP,),
    )


def opening_history(conn, limit=HISTORY_KEEP):
    rows = conn.execute(
        "SELECT seed, signature, world_id, mode, power_structure, identity_id, hook_kind, conditions, content_version "
        "FROM opening_history ORDER BY id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    keys = ("seed", "signature", "world_id", "mode", "power_structure", "identity_id", "hook_kind", "conditions", "content_version")
    out = []
    for row in rows:
        item = dict(zip(keys, row))
        item["conditions"] = json.loads(item["conditions"])
        item["combo_id"] = item["signature"].split("|")[2] if item["signature"].count("|") >= 4 else None
        out.append(item)
    return out


def opening_for_seed(conn, seed):
    """The latest recorded opening conditions, signature and catalog version."""
    row = conn.execute(
        "SELECT conditions, signature, content_version FROM opening_history WHERE seed=? ORDER BY id DESC LIMIT 1", (seed,)
    ).fetchone()
    return {"conditions": json.loads(row[0]), "signature": row[1], "content_version": row[2]} if row else None


# -- my worlds ------------------------------------------------------------------

MY_WORLD_COLUMNS = ("name", "world_id", "title", "summary", "saved_at")


def get_my_world(conn, name, with_world=False):
    columns = ", ".join(MY_WORLD_COLUMNS) + (", world" if with_world else "")
    row = conn.execute("SELECT %s FROM my_worlds WHERE name=?" % columns, (name,)).fetchone()
    if row is None:
        return None
    info = dict(zip(MY_WORLD_COLUMNS, row[: len(MY_WORLD_COLUMNS)]))
    if with_world:
        info["world"] = unpack(row[len(MY_WORLD_COLUMNS)])
    return info


def put_my_world(conn, name, world, now):
    conn.execute(
        "INSERT OR REPLACE INTO my_worlds(name, world_id, title, summary, world, saved_at) VALUES(?,?,?,?,?,?)",
        (name, world["id"], world["title"], "%s·%s：%s" % (world["era"], world["region"], world["premise"]), pack(world), now),
    )


def list_my_worlds(conn):
    rows = conn.execute("SELECT %s FROM my_worlds ORDER BY saved_at DESC, name" % ", ".join(MY_WORLD_COLUMNS)).fetchall()
    return [dict(zip(MY_WORLD_COLUMNS, row)) for row in rows]


def delete_my_world(conn, name):
    conn.execute("DELETE FROM my_worlds WHERE name=?", (name,))
