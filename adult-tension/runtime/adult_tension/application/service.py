"""The single write path (D4) and the game commands.

Every state change goes through session_write() or create_write():
  1. shape validation (unknown fields, duplicates, types, ranges)
  2. BEGIN IMMEDIATE (STORAGE_BUSY when the lock cannot be taken)
  3. idempotency lookup: same request_id + same input -> stored response
  4. revision check (session writes)
  5. domain on a working copy; any error -> rollback, nothing written
  6. write state, turn log and idempotency record in the same transaction
The response (including the next context) is built before COMMIT so that the
idempotency record stores exactly what the caller received.
"""

import collections
import hashlib
import os
import re
import unicodedata
from datetime import datetime

from .. import paths
from .. import schema as S
from ..errors import (
    CONTENT_ERROR,
    IDEMPOTENCY_CONFLICT,
    INVALID_INPUT,
    INVARIANT_VIOLATION,
    NO_MATCH,
    NOT_FOUND,
    SAFETY_BLOCK,
    SLOT_CONFLICT,
    STALE_REVISION,
    STORAGE_BUSY,
    AppError,
    detail,
)
from ..jsonio import canonical, copy
from ..persistence import db, repo
from ..projections import label_claims, player_fact_text
from . import specs


class _LazyContext:
    def __init__(self):
        self._mod = None

    def __getattr__(self, attr):
        if self._mod is None:
            from ..projections import context as mod

            self._mod = mod
        return getattr(self._mod, attr)


CX = _LazyContext()

CREATE_SCOPE = "create"
RESERVED_SLOT_NAMES = paths.RESERVED_NAMES


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def new_request_id():
    return "r_" + os.urandom(6).hex()


def new_session_id(conn):
    while True:
        sid = "s_" + os.urandom(4).hex()
        if not repo.session_exists(conn, sid):
            return sid


FIRST_GAME_TIP = "第一次来？随时说“怎么玩”带你上手；想自己定故事，说“自定义世界”。"


def validate(spec, payload):
    normalized, errors = S.validate(spec, payload)
    if errors:
        raise AppError(INVALID_INPUT, "输入有 %d 处问题" % len(errors) if len(errors) > 1 else errors[0]["reason"], errors)
    return normalized


def digest_of(command, payload):
    return hashlib.sha256(canonical([command, payload]).encode("utf-8")).hexdigest()


def fault(name):
    return os.environ.get("ADULT_TENSION_FAULT") == name


def _replay(conn, scope, request_id, digest):
    cached = repo.idem_get(conn, scope, request_id)
    if cached is None:
        return None
    if cached["digest"] != digest:
        raise AppError(
            IDEMPOTENCY_CONFLICT,
            "request_id %s 已经用于另一个请求" % request_id,
            [detail("$.request_id", "同一个 request_id 带了不同的内容", "先 get-context 确认上一次是否已经生效，再决定是否用新的 request_id 补交；不能把同一回合写两次", IDEMPOTENCY_CONFLICT)],
        )
    response = cached["response"]
    response["replayed"] = True
    # A receipt can predate the hard cap or have been issued before the
    # player added boundaries. Never use it to bypass the current stop.
    sid = response.get("session_id") if scope == CREATE_SCOPE else scope
    if sid is not None:
        # Save receipts do not carry a context. Their replay must still
        # signal a stop if the session has since exceeded the limit.
        session = repo.load_session(conn, sid)
        current = _current_full(session)
        if current["depth"] == "blocked":
            return _restricted(response, current)
        parent_id = response.get("parent_session_id")
        if parent_id:
            parent_view = _current_full(repo.load_session(conn, parent_id))
            if parent_view["depth"] == "blocked":
                return _restricted(response, parent_view)
        previous = response.get("context")
        if previous is None:
            return response
        limit = CX.BRIEF_LIMIT if previous.get("depth") == "brief" else CX.FULL_LIMIT
        # Measure independently. In-budget receipts must replay unchanged,
        # including those from releases that did not send context_bytes.
        if CX.size_of(previous) > limit or "budget_overflow" in previous:
            notice = CX.blocked(session["state"])
            notice.update(reason="legacy_receipt", hint="旧回执中的上下文超限，原操作已生效。请用 get-context 取当前状态，不要重复提交。")
            return _restricted(response, notice)
    return response


def save_info(session):
    return {"current_slot": session["current_slot"], "turns_since_save": session["turns_since_save"]}


def _current_full(session):
    return CX.full(session["state"], session["content"], save_info(session))


def _restricted(response, notice):
    # Whitelist receipt fields. In particular no opening, resume, template,
    # preview, twist, turn result or partial boundary list may escape.
    keep = ("session_id", "revision", "turn", "slot", "auto_named", "receipt", "backup", "upgraded_from", "level",
            "changed", "boundary", "paused", "undone_turn", "next_request_id", "replayed")
    result = {k: response[k] for k in keep if k in response}
    result["context_blocked"] = {k: v for k, v in notice.items() if k not in ("depth", "size_bytes")}
    result["context_bytes"] = 0
    if "paused" in result:
        result["receipt"] = "已暂停" if result["paused"] else "当前没有暂停"
    # Old saves and cached receipts can include a single enormous boundary,
    # title or confirmation message. Keep identifiers for inspection, never
    # truncate the underlying records or make the stop itself unreadable.
    if CX.size_of(result) > CX.FULL_LIMIT - 2048:
        if result.get("boundary"):
            result["boundary"] = {"id": result["boundary"]["id"]}
        if result.get("slot"):
            result["slot"] = {k: v for k, v in result["slot"].items() if k in ("name", "version", "turn")}
        if "receipt" in result:
            result["receipt"] = "请查验当前状态，勿重复提交。"
    return result


def _measure_context(response):
    view = response.get("context")
    if view is not None:
        if view["depth"] == "blocked":
            return _restricted(response, view)
        response["context_bytes"] = CX.total_bytes(view)
    return response


def _require_playable(view, *, turn_index=None):
    if view["depth"] != "blocked":
        return
    message = "完整上下文超过 32 KB，叙事已停止"
    if turn_index is not None:
        message = "这次记录会使完整上下文超过 32 KB，未推进回合"
        view = dict(view, reason="proposed_record", hint="整批记录未写入。请核对当前状态，调整本次记录后再提交，不要擅改玩家边界。")
    error = AppError(SAFETY_BLOCK, message, [detail("$", message, view["hint"], SAFETY_BLOCK)],
                     **_restricted({}, view))
    if turn_index is not None:
        _at_turn(error, turn_index)
    raise error


def _durable_write(conn, write, *, turn=False):
    """Acknowledge a recorded change only after SQLite has synced it."""
    with db.durable_save(conn, turn=turn):
        result = write()
        if result["replayed"]:
            db.sync_replayed_save(conn)
        return result


def session_write(ctx, command, payload, handler):
    """Run a session-scoped write. handler(conn, session, now) -> response dict."""
    conn = ctx.db()
    return _durable_write(conn, lambda: _write_session(conn, command, payload, handler),
                          turn=command in ("commit-turn", "undo-turn"))


def _write_session(conn, command, payload, handler):
    digest = digest_of(command, payload)
    db.begin_write(conn)
    try:
        replay = _replay(conn, payload["session_id"], payload["request_id"], digest)
        if replay is not None:
            conn.execute("COMMIT")
            return replay
        session = repo.load_session(conn, payload["session_id"])
        if session["revision"] != payload["expected_revision"]:
            current = CX.brief(session["state"], session["content"], save_info(session))
            hint = current["hint"] if current["depth"] == "blocked" else "基于附带的新上下文重新判断后再提交；不要只换 revision 重放旧操作"
            raise AppError(
                STALE_REVISION,
                "局面已经变了：当前 revision 是 %d，不是 %d" % (session["revision"], payload["expected_revision"]),
                [detail("$.expected_revision", "revision 已过期", hint, STALE_REVISION)],
                current_revision=session["revision"],
                **_measure_context({"context": current}),
            )
        if command in ("commit-turn", "delete-slot") or (command == "set-safety" and (not payload["paused"] or payload["change_scene"])):
            notice = CX.full_blocker(session["state"], session["content"], save_info(session))
            if notice:
                _require_playable(notice)
        now = now_iso()
        response = _measure_context(handler(conn, session, now))
        response.setdefault("next_request_id", new_request_id())
        response["replayed"] = False
        repo.idem_put(conn, payload["session_id"], payload["request_id"], digest, response, now)
        conn.execute("COMMIT")
        return response
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def create_write(ctx, command, payload, handler):
    """Run a write that creates a session. handler(conn, now) -> response dict."""
    conn = ctx.db()
    digest = digest_of(command, payload)
    db.begin_write(conn)
    try:
        replay = _replay(conn, CREATE_SCOPE, payload["request_id"], digest)
        if replay is not None:
            conn.execute("COMMIT")
            return replay
        now = now_iso()
        response = _measure_context(handler(conn, now))
        response.setdefault("next_request_id", new_request_id())
        response["replayed"] = False
        repo.idem_put(conn, CREATE_SCOPE, payload["request_id"], digest, response, now)
        conn.execute("COMMIT")
        return response
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


# ---------------------------------------------------------------------------
# new-game


def _content_snapshot(ctx, pack):
    return {"world": pack, "tags": ctx.content().tags()["tags"], "content_version": ctx.content().index()["content_version"]}


def include_drafts(ctx, payload):
    """--include-drafts, or the development switch (Context.drafts_switch)."""
    return bool(payload.get("include_drafts")) or ctx.drafts_switch()


def _world_candidates(ctx, conditions, include_drafts, audience="any", theme=None):
    from ..domain import remix

    store = ctx.content()
    index = store.index()
    allowed = [w for w in index["worlds"] if include_drafts or w["status"] == "released"]
    excluded = set(conditions["excludes"]["world_ids"])
    locked = conditions["locks"].get("world_id")
    if locked:
        entry = next((w for w in index["worlds"] if w["id"] == locked), None)
        if entry is None:
            raise AppError(
                NOT_FOUND,
                "世界不存在：%s" % locked,
                [detail("$.locks.world_id", "世界不存在：%s" % locked, "用 list-worlds 查看可选世界", NOT_FOUND)],
            )
        if entry not in allowed:
            raise AppError(
                NOT_FOUND,
                "世界 %s 还没有发布" % locked,
                [detail("$.locks.world_id", "世界尚未发布（%s）" % entry["status"], "开发时可用 include_drafts", NOT_FOUND)],
            )
        allowed = [entry]
    else:
        excluded_tags = set(conditions["excludes"]["content_tags"])
        mode = conditions["mode"]
        allowed = [
            w
            for w in allowed
            if not (excluded_tags & set(w.get("content_tags") or ()))
            and (mode == "random" or not w.get("modes") or mode in w["modes"])
            and w["id"] not in excluded
        ]
        allowed = [
            e
            for _tier, e in remix.filter_world_entries(
                allowed,
                audience=audience,
                theme=theme,
                store=store,
                strict_female_first=(theme is None),
            )
        ]
    return sorted(w["id"] for w in allowed if w["id"] not in excluded)


def _plan_across(ctx, world_ids, seed, conditions, validate_chosen=True):
    from ..domain import opening, rng

    order = rng.shuffled(seed, "opening.world", list(world_ids))
    if len(order) == 1 and validate_chosen:
        pack = ctx.content().world(order[0])
        return pack, opening.plan(pack, seed, conditions)
    want_mixed = conditions["npc_gender_preference"] == "mixed" and not conditions["locks"].get("combo_id")
    fallback = None
    reasons = []
    for world_id in order:
        raw = ctx.content().world_raw(world_id)
        try:
            planned = opening.plan(raw, seed, conditions)
        except AppError as err:
            if err.code != NO_MATCH or len(order) == 1:
                raise
            title = raw.get("title", world_id) if isinstance(raw, dict) else world_id
            reasons.extend("%s：%s" % (title, d["reason"]) for d in err.details)
            continue
        except Exception:
            ctx.content().world(world_id)
            raise
        if want_mixed and not opening.combo_can_mix(planned[1], pack=raw):
            if fallback is None:
                fallback = (world_id, raw, planned)
            continue
        pack = ctx.content().world(world_id) if validate_chosen else raw
        return pack, planned
    if fallback is not None:
        world_id, raw, planned = fallback
        pack = ctx.content().world(world_id) if validate_chosen else raw
        return pack, planned
    raise opening.no_match(reasons or ["没有可用的世界"], conditions["locks"].get("world_id"), conditions)


MODE_ITEMS = (("daily", "daily_activities", "日常活动"), ("pressure", "pressures", "压力"))


def _custom_world(ctx, raw, conditions, *, from_library=False):
    """Validate a player-described world with the same validator (CONTENT_BIBLE 5).

    The lowered minimum "daily activities or pressures, >= 2 by mode" depends
    on the mode asked for, so it is checked here; a random mode settles on the
    one mode the world can open, if it can open only one.
    """
    from ..content.hydrator import hydrate_custom_world
    from ..domain import structure as ST
    from ..domain import worldpack

    if not isinstance(raw, dict):
        raise AppError(CONTENT_ERROR, "自定义世界应为一个 JSON 对象", [detail("$.custom_world", "应为对象", "格式见 references/custom_world.md", CONTENT_ERROR)])
    raw = hydrate_custom_world(raw)
    tag_ids = [t["id"] for t in ctx.content().tags()["tags"]]
    pack, problems = worldpack.validate_world(raw, custom=True, tag_ids=tag_ids)
    problems = [dict(p, path="$.custom_world" + p["path"][1:] if p["path"].startswith("$") else p["path"]) for p in problems]
    if raw.get("extends") is not None:
        problems.append(detail("$.custom_world.extends", "自定义世界不能引用底包", "把需要的命名池、风俗直接写进这个世界", CONTENT_ERROR))
    # A content upgrade can introduce an ID already used by a private snapshot.
    if not from_library and raw.get("id") in {w["id"] for w in ctx.content().index()["worlds"]}:
        problems.append(detail("$.custom_world.id", "与现有世界重名：%s" % raw["id"], "换一个 ID，例如加 custom_ 前缀", CONTENT_ERROR))
    need = ST.CUSTOM_MINIMUMS["mode_items"]
    counts = {mode: len(raw[key]) if isinstance(raw.get(key), list) else 0 for mode, key, _label in MODE_ITEMS}
    if conditions["mode"] == "random":
        openable = [mode for mode, _key, _label in MODE_ITEMS if counts[mode] >= need]
        if len(openable) == 1:
            conditions["mode"] = openable[0]
    else:
        for mode, key, label in MODE_ITEMS:
            if mode == conditions["mode"] and counts[mode] < need:
                problems.append(detail("$.custom_world.%s" % key, "要开%s模式，%s至少 %d 条，现有 %d 条" % ("日常" if mode == "daily" else "压力", label, need, counts[mode]), "补齐，或换一种模式开局", CONTENT_ERROR))
    if problems:
        raise AppError(
            CONTENT_ERROR,
            "自定义世界有 %d 处问题" % len(problems) if len(problems) > 1 else problems[0]["reason"],
            problems,
        )
    return pack


def seed_stream():
    while True:
        yield 1 + int.from_bytes(os.urandom(4), "big") % 999999


QUERY_NOISE = re.compile(r"[\s，。、·:：;；!！?？\"'“”‘’()（）《》【】\[\]<>—\-_/|｜]+")
QUERY_CANDIDATES = 5
LIST_QUERY_LIMIT = 20
FIRST_SENTENCE = re.compile(r"[^。！？!?]*[。！？!?]+[”’」』）)]*")


def one_line(summary):
    """A world's one-line introduction: the first sentence of its summary
    (a summary runs to several sentences; whole ones for every world would
    not fit a reply)."""
    match = FIRST_SENTENCE.match(summary)
    return match.group(0) if match else summary


def _norm_query(text):
    return QUERY_NOISE.sub("", text or "").lower()


def world_query_matches(entries, query):
    """(score, entry) for the worlds a player's name or keyword points at,
    best first. 1000: the title or ID itself; 500+: the title contains the
    query or the query the title; below: shared two-character pieces, title
    weighted over place and era over the one-line summary, kept only when at
    least half of the query's pieces are found."""
    raw = query.strip().lower()
    q = _norm_query(query)
    if q.endswith("世界") and len(q) > 2:
        q = q[:-2]
    if not q:
        return []
    grams = {q[i : i + 2] for i in range(len(q) - 1)} or {q}
    scored = []
    for entry in entries:
        title = _norm_query(entry["title"])
        if q == title or raw == entry["id"]:
            score = 1000
        elif q in title or (len(title) >= 2 and title in q) or (raw.isascii() and raw in entry["id"]):
            score = 500 + len(q)
        else:
            fields = ((title, 3), (_norm_query(entry["region"]) + _norm_query(entry["era"]), 2), (_norm_query(entry["summary"]), 1))
            found = [g for g in grams if any(g in text for text, _w in fields)]
            if len(found) * 2 < len(grams):
                continue
            score = sum(weight for g in grams for text, weight in fields if g in text)
        scored.append((score, entry))
    scored.sort(key=lambda item: (-item[0], item[1]["id"]))
    return scored


def _match_world_query(ctx, query, drafts):
    """One world: open it. Several: NO_MATCH with candidates for the player
    to choose from. None: NOT_FOUND."""
    entries = [w for w in ctx.content().index()["worlds"] if drafts or w["status"] == "released"]
    scored = world_query_matches(entries, query)
    if not scored:
        raise AppError(
            NOT_FOUND,
            "没有匹配“%s”的世界" % query,
            [detail("$.world_query", "没有匹配“%s”的世界" % query, "换个关键词，或用 list-worlds 查看全部；都没有就提议最接近的世界或自定义世界，由玩家选", NOT_FOUND)],
        )
    exact = [item for item in scored if item[0] == 1000]
    if len(exact) == 1:
        return exact[0][1]["id"]
    strong = [item for item in scored if item[0] >= 500]
    if strong:
        scored = strong
    best = scored[0]
    if len(scored) == 1 or (not strong and best[0] >= 2 * scored[1][0]):
        return best[1]["id"]
    shown = scored[:QUERY_CANDIDATES]
    candidates = [{"world_id": e["id"], "title": e["title"], "summary": one_line(e["summary"])} for _s, e in shown]
    raise AppError(
        NO_MATCH,
        "“%s”匹配到 %d 个世界" % (query, len(scored)),
        [detail("$.world_query", "匹配到的世界：%s" % "、".join(c["title"] for c in candidates), "把候选列给玩家选，选定后用 locks.world_id 开局；不替玩家选", NO_MATCH)],
        candidates=candidates,
    )


def _unknown_excluded_tags(ctx, tags, path="$.excludes.content_tags"):
    """An unknown tag would exclude nothing, so the player's "不要 X" would silently fail."""
    labels = {t["id"]: t["label"] for t in ctx.content().tags()["tags"] if t["id"] != "custom"}
    hint = "可用：" + "、".join("%s（%s）" % (tid, label) for tid, label in labels.items())
    return [
        detail("%s[%d]" % (path, i), "未知内容标签：%s" % tag, hint, INVALID_INPUT)
        for i, tag in enumerate(tags)
        if tag not in labels
    ]


def _replay_changed(restored, planned, content):
    if restored is None:
        return False
    result, combo = planned[:2]
    if restored["signature"] != result["signature"]:
        return True
    # Built-in catalogs before the daily split published every engine and
    # meeting. These are intentionally not part of the five-part signature.
    previous = restored["content_version"]
    if result["mode"] != "daily" or previous == content["content_version"]:
        return False
    if not re.fullmatch(r"[0-9]{4}\.[0-9]{2}\.[0-9]{2}\.[0-9]+", previous) or previous[:10] >= "2026.12.19":
        return False
    from ..domain import worldpack

    meeting, sources = worldpack.public_opening_sources(content["world"], combo, "daily")
    return meeting is None or [s["id"] for s in sources] != combo["tension_engine_ids"]


def new_game(ctx, payload):
    from ..domain import opening, remix

    payload = validate(specs.NEW_GAME, payload)
    paths.prune_inputs(ctx.data_dir)
    problems = []
    if payload["replay"] and payload["seed"] is None:
        problems.append(detail("$.seed", "“重开 N 号”必须给出种子编号", None, INVALID_INPUT))
    if payload["mode"] is None and not payload["replay"]:
        problems.append(detail("$.mode", "缺少模式", "先询问玩家选“1 日常 / 2 压力”；仅当玩家明确说“随便”时才传 random", INVALID_INPUT))
    custom = None
    has_my_world = payload["my_world"] is not None
    has_custom_world = payload["custom_world"] is not None
    has_remix = payload["remix"] is not None
    if has_my_world and has_custom_world:
        problems.append(detail("$.my_world", "my_world 不和 custom_world 同用", "开保存过的世界只给 my_world", INVALID_INPUT))
    if has_remix and (has_my_world or has_custom_world):
        problems.append(detail("$.remix", "remix 不和 custom_world 或 my_world 同用", "混搭开局只传 remix", INVALID_INPUT))
    if has_my_world or has_custom_world or has_remix:
        if payload["replay"]:
            if has_my_world and not has_custom_world and not has_remix:
                problems.append(detail("$.replay", "保存的自定义世界没有开局记录，不能“重开 N 号”", "带同一个 my_world 与 seed 重新开局即可复现", INVALID_INPUT))
            elif has_remix:
                problems.append(detail("$.replay", "混搭世界没有固定开局记录，不能“重开 N 号”", "带同一个 remix 与 seed 重新开局即可复现", INVALID_INPUT))
            else:
                problems.append(detail("$.replay", "自定义世界没有开局记录，不能“重开 N 号”", "带同一个 custom_world 与 seed 重新开局即可复现", INVALID_INPUT))
        if payload["locks"].get("world_id") or payload["excludes"].get("world_ids"):
            path = "$.locks.world_id" if payload["locks"].get("world_id") else "$.excludes.world_ids"
            label = "保存的自定义世界" if (has_my_world and not has_custom_world and not has_remix) else ("全明星混搭世界" if has_remix else "自定义世界")
            problems.append(detail(path, "%s不和现有世界一起锁定或排除" % label, "去掉 world_id 的锁定与排除", INVALID_INPUT))
    problems.extend(_unknown_excluded_tags(ctx, payload["excludes"].get("content_tags") or []))
    if payload["world_query"] is not None:
        clash = [
            name
            for name, given in (
                ("locks.world_id", payload["locks"].get("world_id")),
                ("custom_world", has_custom_world),
                ("my_world", has_my_world),
                ("remix", has_remix),
                ("replay", payload["replay"]),
            )
            if given
        ]
        if clash:
            problems.append(detail("$.world_query", "world_query 不和 %s 同用" % "、".join(clash), "已知世界 ID 时只用 locks.world_id", INVALID_INPUT))
    if payload["theme"] is not None:
        theme_clash = [
            name
            for name, given in (
                ("locks.world_id", payload["locks"].get("world_id")),
                ("world_query", payload["world_query"] is not None),
                ("custom_world", has_custom_world),
                ("my_world", has_my_world),
                ("remix", has_remix),
                ("replay", payload["replay"]),
            )
            if given
        ]
        if theme_clash:
            problems.append(
                detail(
                    "$.theme",
                    "theme 不和 %s 同用" % "、".join(theme_clash),
                    "按题材随机开局时不要同时指定具体世界或使用重开",
                    INVALID_INPUT,
                )
            )
        elif payload["theme"] not in remix.THEME_BY_ID:
            problems.append(detail("$.theme", "未知题材 ID：%s" % payload["theme"], remix._theme_hint(), INVALID_INPUT))
    if problems:
        raise AppError(INVALID_INPUT, problems[0]["reason"], problems)
    if payload["world_query"] is not None:
        # Resolved before the conditions are recorded, so "重开 N 号" replays the world itself.
        world_id = _match_world_query(ctx, payload["world_query"], include_drafts(ctx, payload))
        payload["locks"] = dict(payload["locks"], world_id=world_id)
    conditions = opening.normalize_conditions(payload)
    if payload["theme"] is not None:
        conditions["theme"] = payload["theme"]
    audience = payload["audience"]
    if audience != "any":
        conditions["audience"] = audience
    if audience == "female" and payload["npc_gender_preference"] == "any" and not has_custom_world and not has_my_world:
        conditions["npc_gender_preference"] = "mostly_male"
    elif audience == "male" and payload["npc_gender_preference"] == "any" and not has_custom_world and not has_my_world:
        conditions["npc_gender_preference"] = "mostly_female"
    if has_custom_world:
        custom = _custom_world(ctx, payload["custom_world"], conditions)

    def handler(conn, now):
        seed = payload["seed"]
        restored = None
        if payload["replay"]:
            restored = repo.opening_for_seed(conn, seed)
            if restored is not None:
                conditions.clear()
                conditions.update(restored["conditions"])
            elif payload["mode"] is None:
                raise AppError(
                    NOT_FOUND,
                    "本机没有 %d 号开局的记录" % seed,
                    [detail("$.seed", "找不到这个种子的开局条件", "请玩家说明模式（日常 / 压力），再用同一种子与条件重开", NOT_FOUND)],
                )
        eff_audience = conditions.get("audience") or audience
        local_custom = custom
        if has_my_world:
            # A retry is independent of later changes to the world library.
            local_custom = _custom_world(ctx, _my_world_pack(ctx, payload["my_world"]), conditions, from_library=True)
        elif has_remix:
            if seed is None:
                seed = next(seed_stream())
            rmx = payload["remix"]
            eff_aud = eff_audience if eff_audience != "any" else "male"
            rmx_raw, requested_slots = remix.prepare_remix(
                ctx.content(),
                mode_type=rmx["mode_type"],
                audience=eff_aud,
                world_ids=rmx["world_ids"],
                character_queries=rmx["character_queries"],
                excluded_tags=conditions["excludes"]["content_tags"],
                count=rmx["count"],
                seed=seed,
                include_drafts=include_drafts(ctx, payload),
            )
            local_custom = _custom_world(ctx, rmx_raw, conditions)
        if local_custom is not None:
            # A custom/remix world lives only in this game's snapshot: no history, no dedupe.
            if seed is None:
                seed = next(seed_stream())
            pack, planned = local_custom, opening.plan(local_custom, seed, conditions)
            if has_remix and not requested_slots.issubset(planned[1]["slots"]):
                # Keep a successful original draw. On a miss, re-plan with all
                # the same constraints and leave the stored world intact.
                combos = [c for c in pack["cast_combos"] if requested_slots.issubset(c["slots"])]
                try:
                    planned = opening.plan(dict(pack, cast_combos=combos), seed, conditions)
                except AppError as exc:
                    if exc.code == NO_MATCH:
                        exc.details.append(detail("$.remix", "当前开局条件无法让点名角色全部同台", "请调整点名或开局条件", NO_MATCH))
                    raise
        else:
            worlds = _world_candidates(
                ctx,
                conditions,
                include_drafts(ctx, payload),
                audience=eff_audience,
                theme=conditions.get("theme"),
            )
            if not worlds:
                raise opening.no_match(["排除之后没有可选的世界"], None, conditions)
            if seed is None:
                history = repo.opening_history(conn)
                disaster = {w["id"] for w in ctx.content().index()["worlds"] if opening.DISASTER in w["content_tags"]}
                for item in history:
                    item["disaster"] = item["world_id"] in disaster
                chosen_plan = {}

                def evaluate(candidate):
                    raw_pack, planned_cand = _plan_across(ctx, worlds, candidate, conditions, validate_chosen=False)
                    chosen_plan[candidate] = (raw_pack["id"], planned_cand)
                    return dict(planned_cand[0], disaster=opening.DISASTER in raw_pack["content_tags"])

                seed, _result = opening.choose_seed(evaluate, seed_stream(), history)
                chosen_wid, planned = chosen_plan[seed]
                pack = ctx.content().world(chosen_wid)
            else:
                pack, planned = _plan_across(ctx, worlds, seed, conditions, validate_chosen=True)
        content = _content_snapshot(ctx, pack)
        state, opening_payload = opening.instantiate(pack, seed, conditions, planned, content["content_version"])
        # Updated content can open the same seed differently; the footer, which
        # the model copies as it is, tells the player (DESIGN_DECISIONS D10).
        changed = _replay_changed(restored, planned, content)
        if changed:
            opening_payload["footer"] += "（内容已更新，和之前的 %d 号开局不同）" % seed
        if not repo.has_sessions(conn):
            # the first game on this machine: one line pointing at the play guide
            opening_payload["tip"] = FIRST_GAME_TIP
        state["session_id"] = new_session_id(conn)
        prefs = payload["preferences"]
        for key in ("inner_view", "assistant", "offscreen_simulation", "smart_pacing", "person", "pace", "explicitness"):
            if key in prefs:
                state["preferences"][key] = prefs[key]
        repo.insert_session(conn, state, content, "new_game", now)
        if not pack.get("custom"):
            repo.add_opening(conn, seed, planned[0], conditions, content["content_version"], now)
        repo.insert_turn_log(conn, state["session_id"], 1, 1, "opening", None, None, {"signature": planned[0]["signature"], "seed": seed}, None, None, now)
        return {
            "session_id": state["session_id"],
            "revision": state["revision"],
            "turn": state["turn"],
            "seed": seed,
            "conditions_restored": restored is not None,
            "replay_changed": changed,
            **_session_start(state, content, {"current_slot": None, "turns_since_save": 0}, opening_payload),
        }

    return create_write(ctx, "new-game", payload, handler)


# ---------------------------------------------------------------------------
# get-context


def get_context(ctx, payload):
    from ..domain import settlement

    payload = validate(specs.GET_CONTEXT, payload)
    preview_time = payload["preview_time"]
    if preview_time is not None:
        given = [k for k in settlement.ADVANCE_KEYS if k in preview_time]
        if len(given) != 1:
            raise AppError(
                INVALID_INPUT,
                "preview_time 里 minutes、until、days 必须且只能给一个",
                [detail("$.preview_time", "minutes、until、days 必须且只能给一个", None, INVALID_INPUT)],
            )
    with db.read_snapshot(ctx.db()) as conn:
        return _project_context(repo.load_session(conn, payload["session_id"]), payload)


def _project_context(session, payload):
    from ..domain import simulation

    preview_time = payload["preview_time"]
    state, content = session["state"], session["content"]
    out = {
        "session_id": session["session_id"],
        "revision": session["revision"],
        "turn": session["turn"],
        **CX.for_reply(state, content, save_info(session), payload["depth"]),
    }
    if out["context"]["depth"] == "blocked":
        return _measure_context(out)
    if out["context"]["depth"] == "full":
        # "继续上次" starts a conversation with a full context: it gets the template too.
        out["commit_template"] = CX.commit_template(state)
    if preview_time is not None:
        out["preview"] = simulation.preview(state, content["world"], preview_time)
        # its own key: the next ordinary turn still fills the commit_template
        out["skip_template"] = CX.skip_template(state, preview_time, out["preview"])
    if payload["want_twist"]:
        candidates, note = simulation.requested_twists(state, content["world"])
        out["twist_candidates"] = candidates
        if note:
            out["twist_note"] = note
    return _measure_context(out)


# ---------------------------------------------------------------------------
# commit-turn

DOMAIN_KEYS = (
    "action_mode",
    "player_input",
    "player_authorized",
    "acts_on",
    "operations",
    "content_tags",
    "intimate_participants",
    "summary",
    "open_action",
    "quotes",
    "chapter_summary",
    "prologue",
    "replaces_turn",
)
# A failed commit with one of these codes makes the next context full.
FAILURE_CODES = (INVALID_INPUT, INVARIANT_VIOLATION, NOT_FOUND, SAFETY_BLOCK)
SESSION_ID_RE = re.compile(r"s_[a-z0-9]{2,38}")


def choose_depth(state, results, failed_before=False):
    """DESIGN_DECISIONS defaults: full after a failed commit, after a record of
    several turns (the model wrote them from memory), on a new place, a new
    character or a new day, every 5 turns, and when a prologue is due."""
    if failed_before or len(results) > 1:
        return "full"
    result = results[0]
    if result["location_changed"] or result["new_characters"] or result["crossed_day"]:
        return "full"
    if state["requests"].get("prologue") or state["turn"] % 5 == 0:
        return "full"
    return "brief"


def _mark_failure(ctx, session_id):
    """Best effort: a busy database skips the marker, never the caller's error."""
    conn = ctx.db()
    try:
        db.begin_write(conn)
    except AppError as err:
        if err.code == STORAGE_BUSY:
            return
        raise
    try:
        repo.mark_commit_failure(conn, session_id, now_iso())
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def commit_turn(ctx, payload):
    try:
        return _commit_turn(ctx, payload)
    except AppError as err:
        sid = payload.get("session_id") if isinstance(payload, dict) else None
        if err.code in FAILURE_CODES and "context_blocked" not in err.extra and isinstance(sid, str) and SESSION_ID_RE.fullmatch(sid):
            _mark_failure(ctx, sid)
        raise


def _commit_turn(ctx, payload):
    from ..domain import turn

    payload = validate(specs.COMMIT_TURN, payload)
    commits = [{key: item.get(key, "" if key == "player_input" else None) for key in DOMAIN_KEYS} for item in payload["turns"]]
    late = ["$.turns[%d].replaces_turn" % i for i, c in enumerate(commits) if i and c["replaces_turn"] is not None]
    if late:
        problems = [detail(path, "只有第一项可以改写上一回合", "去掉它；还没记录的回合直接改写正文", INVALID_INPUT) for path in late]
        raise AppError(INVALID_INPUT, problems[0]["reason"], problems)

    def handler(conn, session, now):
        sid = session["session_id"]
        state = session["state"]
        failed_before = repo.take_commit_failure(conn, sid) is not None
        unsaved = session["turns_since_save"]
        results = []
        for index, commit in enumerate(commits):
            unsaved += 1
            # Undoing a later turn of a record goes back to where a record of
            # the turns before it would have left the game, requests included.
            undo_base = _record_end(state, session["content"]["world"], results) if results else None
            if undo_base is not None:
                # A batch must not cross a blocked state and then hide it on
                # a later turn. Check the same snapshot that undo would see.
                save = {"current_slot": session["current_slot"], "turns_since_save": unsaved - 1}
                notice = CX.full_blocker(undo_base, session["content"], save)
                if notice:
                    _require_playable(notice, turn_index=index - 1)
            try:
                state, result = _apply_turn(conn, session, state, commit, unsaved, now, undo_base, results)
            except AppError as err:
                _at_turn(err, index)
                raise
            results.append(result)
        _engine_outcomes_last(results)
        repo.trim_undo_points(conn, sid, turn.UNDO_KEEP)
        turn.close_record(state, session["content"]["world"], results)
        repo.update_session(conn, state, now, turns_since_save=unsaved)
        if fault("kill_in_commit"):
            os._exit(137)  # test hook: the process dies inside the write transaction
        depth = choose_depth(state, results, failed_before)
        save = {"current_slot": session["current_slot"], "turns_since_save": unsaved}
        projection = CX.for_reply(state, session["content"], save, depth)
        _require_playable(projection["context"], turn_index=len(commits) - 1)
        return {
            "revision": state["revision"],
            "turn": state["turn"],
            "turns": [_turn_result(result) for result in results],
            "clock": results[-1]["clock"],
            **projection,
        }

    return session_write(ctx, "commit-turn", payload, handler)


def _record_end(state, world, results):
    from ..domain import turn

    base = dict(state, requests=copy(state["requests"]), counters=copy(state["counters"]))
    turn.close_record(base, world, results)
    return base


def _char_label(state, cid):
    char = state["characters"].get(cid)
    return char["name"] if char else cid


def _milestone_inputs(state):
    """Retain only the pre-turn values used by milestone comparisons."""
    return {
        "stages": {key: edge["stage"] for key, edge in state["relationships"].items()},
        "epilogue": bool(state.get("epilogue_plaque")),
        "pending_deadline": any(e["state"] == "pending" and e["kind"] == "deadline" for e in state["events"].values()),
        "far": {eid for eid, event in state["events"].items() if event.get("tier") == "far"},
    }


def _detect_milestone(before, new_state, world, commit, result, intimate_seen):
    from ..domain import director
    from ..domain import state as SS
    from ..domain import structure as ST

    player = new_state["player_id"]
    phrases = []
    kinds = []

    participants = [
        cid
        for cid in (commit.get("intimate_participants") or ())
        if cid != player and cid in new_state["characters"]
    ]
    if participants:
        fresh = [cid for cid in participants if ("intimate:%s" % cid) not in intimate_seen]
        if fresh:
            for cid in fresh:
                tag = "intimate:%s" % cid
                intimate_seen.add(tag)
                kinds.append(tag)
            names = "、".join(_char_label(new_state, cid) for cid in fresh[:2])
            phrases.append("与%s首度亲密越界" % names)

    lev_ops = [a for a in result["applied"] if a["op"] == "leverage_set"]
    if lev_ops:
        kinds.append("leverage")
        first_lev = lev_ops[0]
        lv_obj = new_state["leverage"].get(first_lev.get("leverage_id", ""))
        holder = lv_obj["holder"] if lv_obj else first_lev.get("holder", "")
        subject = lv_obj["subject"] if lv_obj else first_lev.get("subject", "")
        if holder == player:
            phrases.append("握住%s的把柄" % _char_label(new_state, subject))
        elif subject == player:
            phrases.append("落入%s的把柄拿捏" % _char_label(new_state, holder))
        else:
            phrases.append("%s握住%s的把柄" % (_char_label(new_state, holder), _char_label(new_state, subject)))

    if result.get("twist") is not None:
        kinds.append("twist")
        twist_text = (result["twist"].get("text") or "").strip().rstrip("。！？!?；;")
        short_twist = twist_text[:16] + ("…" if len(twist_text) > 16 else "")
        phrases.append("卷入变局：%s" % (short_twist or result["twist"].get("category", "突发转折")))

    seen_pairs = set()
    for key, edge in sorted(new_state["relationships"].items()):
        old_stage = before["stages"].get(key, "stranger")
        if edge["stage"] == old_stage:
            continue
        pair = tuple(sorted((edge["from"], edge["to"])))
        if pair in seen_pairs:
            continue
        if player in (edge["from"], edge["to"]):
            seen_pairs.add(pair)
            other = edge["from"] if edge["to"] == player else edge["to"]
            kinds.append("stage")
            phrases.append("与%s关系步入「%s」" % (_char_label(new_state, other), ST.STAGE_LABELS.get(edge["stage"], edge["stage"])))

    if new_state.get("epilogue_plaque") and not before["epilogue"]:
        kinds.append("epilogue")
        phrases.append("%s危局收束·终局定格" % director.act_count(new_state["epilogue_plaque"]["acts_cleared"]))
    elif new_state["mode"] == "pressure" and result["resolved_events"]:
        still_pending_deadlines = any(
            ev["state"] == "pending" and ev["kind"] == "deadline"
            for ev in new_state["events"].values()
        )
        far_resolved = [
            ev for ev in result["resolved_events"]
            if ev["event_id"] in before["far"]
        ]
        if far_resolved or (before["pending_deadline"] and not still_pending_deadlines):
            kinds.append("act_clear")
            ev_title = (far_resolved[0] if far_resolved else result["resolved_events"][0]).get("title", "关键期限")
            phrases.append("危局节点落定：%s" % ev_title[:16])

    if not phrases:
        return None
    loc = SS.location(world, new_state["scene"]["location_id"])
    loc_name = loc["name"] if loc else ""
    head = "；".join(phrases[:2])
    title = ("%s · %s" % (head, loc_name)) if loc_name else head
    return title[:60], kinds


def _apply_turn(conn, session, state, commit, unsaved, now, undo_base=None, prior_results=()):
    """One turn of a record inside the commit transaction: domain commit, undo
    point, facts, archive, milestone snapshot and turn log."""
    from ..domain import facts as FA
    from ..domain import turn

    sid = session["session_id"]
    snapshot = None
    replacing = commit["replaces_turn"]
    prev_cache = dict(state["facts"].cache) if isinstance(state.get("facts"), repo.FactSource) else None
    if replacing is not None:
        snapshot = repo.undo_point(conn, sid, replacing)
        if replacing == state["turn"] and snapshot is not None:
            # Undo the replaced turn in this same transaction (RUNTIME_PROTOCOL 8):
            # its facts first, so the domain sees the facts from before it.
            repo.revert_turn_facts(conn, sid, replacing)
            state["facts"] = repo.FactSource(conn, sid)
            prev_cache = None
    before_state = snapshot if (replacing is not None and snapshot is not None) else state
    before = _milestone_inputs(before_state)
    seen_intimate = {
        tag
        for tag in (before_state["counters"].get("intimate_seen") or ())
        if isinstance(tag, str)
    }
    if replacing is None and undo_base is None:
        # load_session decoded the first state exclusively for this writer.
        # SQL still owns the undo point. Later turns and rewrites must keep
        # their in-memory undo bases isolated from all nested edits.
        new_state, result = turn.commit_private(state, session["content"], commit)
    else:
        new_state, result = turn.commit_turn(state, session["content"], commit, snapshot)
    replaced = result["replaced_turn"]
    if replaced is not None:
        repo.mark_turn_undone(conn, sid, replaced)
        repo.delete_archive_turn(conn, sid, replaced)
        repo.put_undo_point(conn, sid, new_state["turn"], result["undo_base"])
    elif undo_base is not None:
        repo.put_undo_point(conn, sid, new_state["turn"], undo_base)
    else:
        repo.save_undo_point_from_session(conn, sid, new_state["turn"])
    fact_view = new_state["facts"]
    repo.write_fact_changes(conn, sid, new_state["turn"], fact_view)
    for item in result["archive"]:
        repo.add_archive(conn, sid, item["kind"], new_state["turn"], item["payload"], now)
    next_facts = repo.FactSource(conn, sid)
    if prev_cache is not None and isinstance(fact_view, FA.FactView):
        merged_cache = dict(prev_cache)
        merged_cache.update(fact_view.changed)
        next_facts.cache = merged_cache
    new_state["facts"] = next_facts
    seen_intimate.update(repo.prior_intimate_tags(conn, sid, new_state["turn"]))
    detected = _detect_milestone(before, new_state, session["content"]["world"], commit, result, seen_intimate)
    if seen_intimate:
        new_state["counters"]["intimate_seen"] = sorted(seen_intimate)
    if detected is not None:
        m_title, m_kinds = detected
        closed_snap = _record_end(new_state, session["content"]["world"], list(prior_results) + [result])
        repo.add_milestone(
            conn,
            sid,
            new_state["turn"],
            result["clock"]["label"],
            m_title,
            FA.full_state(closed_snap),
            m_kinds,
            now,
        )
    repo.insert_turn_log(
        conn,
        new_state["session_id"],
        new_state["turn"],
        new_state["revision"],
        "commit",
        commit["action_mode"],
        commit["player_input"],
        {"operations": commit["operations"], "applied": result["applied"], "resolved_events": result["resolved_events"], "content_tags": commit["content_tags"]},
        commit["summary"],
        commit["open_action"],
        now,
    )
    return new_state, result


def _turn_result(result):
    out = {
        "turn": result["turn"],
        "applied": result["applied"],
        "resolved_events": result["resolved_events"],
        "simulation": result["simulation"],
        "default_time_advance": result["default_time_advance"],
    }
    for key in ("chapter", "twist", "replaced_turn"):
        if result[key] is not None:
            out[key] = result[key]
    return out


def _engine_outcomes_last(results):
    """A turn whose outcome the engine decides (a roll, an accepted twist, or a
    non-deadline event coming due) is recorded before its prose is written, so it
    can only be the last turn of a record (DATA_CONTRACTS 6.3)."""
    from ..domain import turn

    problems = []
    last = len(results) - 1
    for index, result in enumerate(results[:last]):
        decided = turn.record_end_outcomes(result)
        if decided:
            problems.append(detail(
                "$.turns[%d]" % index,
                "第 %d 项含需由引擎裁定结果的操作（%s），只能作为单次提交的最后一项" % (index + 1, "、".join(decided)),
                "请先提交至第 %d 项，根据引擎返回的结果续写正文；后续回合留到下一次提交" % (index + 1),
                INVALID_INPUT,
            ))
    if problems:
        raise AppError(INVALID_INPUT, problems[0]["reason"] if len(problems) == 1 else "记录有 %d 处问题" % len(problems), problems)


def _at_turn(err, index):
    """Point a rejected record's problems at the turn that caused them."""
    for item in err.details:
        if isinstance(item, dict) and str(item.get("path", "")).startswith("$"):
            item["path"] = "$.turns[%d]%s" % (index, item["path"][1:])
    err.message = "第 %d 项：%s" % (index + 1, err.message)


# ---------------------------------------------------------------------------
# undo-turn


def undo_turn(ctx, payload):
    from ..domain import turn

    payload = validate(specs.UNDO_TURN, payload)

    def handler(conn, session, now):
        sid = session["session_id"]
        undone = session["state"]["turn"]
        snapshot = repo.undo_point(conn, sid, undone)
        new_state, result = turn.undo(session["state"], snapshot)
        repo.revert_turn_facts(conn, sid, undone)
        new_state["facts"] = repo.FactSource(conn, sid)
        repo.delete_undo_point(conn, sid, undone)
        repo.mark_turn_undone(conn, sid, undone)
        repo.delete_archive_turn(conn, sid, undone)
        unsaved = session["turns_since_save"] + 1
        repo.update_session(conn, new_state, now, turns_since_save=unsaved)
        repo.insert_turn_log(conn, sid, new_state["turn"], new_state["revision"], "undo", None, None, {"undone_turn": undone}, None, None, now)
        return {
            "revision": new_state["revision"],
            "turn": new_state["turn"],
            "undone_turn": result["undone_turn"],
            "receipt": "已撤销第 %d 回合" % result["undone_turn"],
            **CX.for_reply(new_state, session["content"],
                           {"current_slot": session["current_slot"], "turns_since_save": unsaved}, "brief"),
        }

    return session_write(ctx, "undo-turn", payload, handler)


# ---------------------------------------------------------------------------
# save / load / list


_BIDI_OVERRIDES = frozenset("\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def normalize_slot_name(raw, path="$.name", label="存档名"):
    name = re.sub(r"\s+", "-", raw.strip(" \t\r\n\u200b\u2060\ufeff"))
    problems = []
    if not name or not any(unicodedata.category(ch)[0] not in ("C", "Z") for ch in name):
        problems.append(label + "不能为空")
    if len(name) > 40:
        problems.append(label + "最长 40 个字符")
    if re.search(r"[\\/:*?\"<>|]", name):
        problems.append(label + "不能含路径分隔符或 \\ / : * ? \" < > |")
    if any(ord(ch) < 32 or 127 <= ord(ch) <= 159 or ch in _BIDI_OVERRIDES for ch in name):
        problems.append(label + "不能含控制字符")
    if name and (name.strip(".") == "" or name.endswith(".")):
        problems.append(label + "不能只由点组成或以点结尾")
    stem_head = "".join(ch for ch in name.split(".")[0] if unicodedata.category(ch)[0] != "C").lower()
    if stem_head in RESERVED_SLOT_NAMES:
        problems.append(label + "是系统保留名：%s" % name)
    if problems:
        raise AppError(INVALID_INPUT, problems[0], [detail(path, p, "换一个名字（可以用中文）", INVALID_INPUT) for p in problems])
    return name


def _auto_slot_name(world_title, turn):
    suffix = "-第%d回合" % turn
    stripped = "".join(
        ch
        for ch in (world_title or "")
        if ch not in _BIDI_OVERRIDES and ch not in "\u200b\u200c\u2060\ufeff"
    )
    cleaned = "".join(
        "-" if (ord(ch) < 32 or 127 <= ord(ch) <= 159 or unicodedata.category(ch)[0] == "C") else ch
        for ch in stripped
    )
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "-", cleaned).strip("-.")
    if cleaned.split(".")[0].lower() in RESERVED_SLOT_NAMES:
        cleaned = cleaned.replace(".", "-")
    max_prefix = 40 - len(suffix)
    if max_prefix >= 1:
        prefix = cleaned[:max_prefix].rstrip("-.")
        if not prefix or not any(unicodedata.category(ch)[0] not in ("C", "Z") for ch in prefix):
            prefix = "存档"[:max_prefix]
        raw = prefix + suffix
    else:
        raw = ("第%d回合" % turn)[:40]
    return normalize_slot_name(raw)


def save_slot(ctx, payload):
    payload = validate(specs.SAVE_SLOT, payload)

    def handler(conn, session, now):
        state = session["state"]
        auto = False
        if payload["name"]:
            name = normalize_slot_name(payload["name"])
        elif session["current_slot"]:
            name = session["current_slot"]
        else:
            name = _auto_slot_name(state["world_title"], state["turn"])
            auto = True
        existing = repo.get_slot(conn, name)
        if existing is not None and not payload["overwrite"]:
            if name != session["current_slot"]:
                raise AppError(
                    SLOT_CONFLICT,
                    "「%s」已存在" % name,
                    [detail("$.name", "存档名已被占用", "问玩家是否覆盖；确认后带 overwrite: true 重新提交", SLOT_CONFLICT)],
                    reason="exists",
                    slot={k: existing[k] for k in ("name", "world_title", "turn", "clock_label", "saved_at")},
                )
            if existing["version"] != session["slot_version"]:
                raise AppError(
                    SLOT_CONFLICT,
                    "「%s」已在别的对话里被改动过" % name,
                    [detail("$.name", "本局的当前槽已被别处更新", "给玩家三个选项：A 读取最新 / B 另存为新名 / C 取消", SLOT_CONFLICT)],
                    reason="changed_elsewhere",
                    options=["A 读取最新", "B 另存为新名", "C 取消"],
                    slot={k: existing[k] for k in ("name", "world_title", "turn", "clock_label", "saved_at")},
                )
        version = (existing["version"] + 1) if existing else 1
        from ..domain import clock as CL

        label = CL.label(state["clock"], session["content"]["world"].get("clock_style", "hm"))
        repo.put_slot(conn, name, state["session_id"], label, state["memory"]["open_action"], version, now)
        repo.set_save_info(conn, state["session_id"], name, version, now)
        verb = "已另存为" if payload["save_as"] else "已保存到"
        result = {
            "revision": state["revision"],
            "turn": state["turn"],
            "slot": {"name": name, "version": version, "turn": state["turn"], "world_title": state["world_title"], "clock_label": label, "saved_at": now},
            "auto_named": auto,
            "receipt": "%s「%s」·第 %d 回合" % (verb, name, state["turn"]),
        }
        # The new slot name itself changes the size of the next projection.
        current = CX.full(state, session["content"], {"current_slot": name, "turns_since_save": 0})
        return _restricted(result, current) if current["depth"] == "blocked" else result

    return session_write(ctx, "save-slot", payload, handler)


def _session_start(state, content, save, opening=None, *, compact_read=False):
    out = CX.for_reply(state, content, save) if compact_read else {"context": CX.full(state, content, save)}
    view = out["context"]
    if view["depth"] != "blocked":
        out["commit_template"] = CX.commit_template(state)
        if opening is not None:
            out["opening"] = opening
        else:
            out["resume"] = _resume(state)
    return out


def _resume(state):
    turns = state["memory"]["turns"]
    chapters = state["memory"]["chapters"]
    return {
        "chapter_summary": chapters[-1]["summary"] if chapters else None,
        "prologue": state["memory"].get("prologue"),
        "recent": [t["summary"] for t in turns[-3:]],
        "last_quotes": list(state["memory"]["last_quotes"]),
        "open_action": state["memory"]["open_action"],
    }


def load_slot(ctx, payload):
    payload = validate(specs.LOAD_SLOT, payload)
    paths.prune_inputs(ctx.data_dir)
    name = normalize_slot_name(payload["name"])

    def handler(conn, now):
        slot = repo.get_slot(conn, name, with_blobs=True)
        if slot is None:
            names = [s["name"] for s in repo.list_slots(conn)]
            raise AppError(
                NOT_FOUND,
                "没有名为「%s」的存档" % name,
                [detail("$.name", "存档不存在", "现有存档：%s" % ("、".join(names[:20]) or "（无）"), NOT_FOUND)],
                available=names[:20],
            )
        state = slot["state"]
        src_sid = slot.get("session_id")
        src_origin = repo.session_origin(conn, src_sid)
        if isinstance(src_origin, str) and src_origin.startswith("fork:"):
            load_origin = src_origin
        elif isinstance(src_sid, str) and src_sid.startswith("s_"):
            load_origin = "load_slot:%s" % src_sid
        else:
            load_origin = "load_slot"
        state["session_id"] = new_session_id(conn)
        state["undo_floor"] = state["turn"]
        repo.insert_session(
            conn,
            state,
            slot["content"],
            load_origin,
            now,
            current_slot=name,
            slot_version=slot["version"],
            with_facts=False,
            raw_content=slot.get("raw_content"),
        )
        repo.copy_slot_rows(conn, name, state["session_id"], now)
        state["facts"] = repo.FactSource(conn, state["session_id"])
        repo.insert_turn_log(conn, state["session_id"], state["turn"], state["revision"], "load", None, None, {"slot": name, "version": slot["version"]}, None, None, now)
        return {
            "session_id": state["session_id"],
            "revision": state["revision"],
            "turn": state["turn"],
            "slot": {"name": name, "version": slot["version"], "saved_at": slot["saved_at"]},
            "receipt": "已读取「%s」·第 %d 回合" % (name, state["turn"]),
            **_session_start(state, slot["content"], {"current_slot": name, "turns_since_save": 0}, compact_read=True),
        }

    return create_write(ctx, "load-slot", payload, handler)


def list_slots(ctx, payload):
    slots = []
    with db.read_snapshot(ctx.db()) as conn:
        for row in repo.list_slots(conn):
            item = {k: row[k] for k in ("name", "world_title", "turn", "clock_label", "saved_at", "open_action")}
            saved = repo.get_slot(conn, row["name"], with_blobs=True)
            state = saved["state"]
            state["facts"] = repo.SlotFactSource(conn, row["name"])
            view = CX.full(state, saved["content"], {"current_slot": row["name"], "turns_since_save": 0})
            if view["depth"] == "blocked":
                item.update(open_action=None, context_blocked=True)
            slots.append(item)
    return {"slots": slots}


def delete_slot(ctx, payload):
    payload = validate(specs.DELETE_SLOT, payload)
    name = normalize_slot_name(payload["name"])
    if not payload["confirm"]:
        raise AppError(
            INVALID_INPUT,
            "删除存档需要玩家确认",
            [detail("$.confirm", "玩家还没有确认", "先问“确定删除「%s」吗？”，确认后带 confirm: true 重新提交" % name, INVALID_INPUT)],
        )

    def handler(conn, session, now):
        if repo.get_slot(conn, name) is None:
            names = [s["name"] for s in repo.list_slots(conn)]
            raise AppError(
                NOT_FOUND,
                "没有名为「%s」的存档" % name,
                [detail("$.name", "存档不存在", "现有存档：%s" % ("、".join(names[:20]) or "（无）"), NOT_FOUND)],
                available=names[:20],
            )
        repo.delete_slot(conn, name)
        return {"revision": session["revision"], "turn": session["turn"], "deleted": name, "receipt": "已删除「%s」" % name}

    return session_write(ctx, "delete-slot", payload, handler)


# ---------------------------------------------------------------------------
# sessions, export, import


def _listing_cues(conn, row):
    """Lists may identify a stopped game but cannot supply a continuation."""
    state = dict(row["state"], facts=repo.FactSource(conn, row["session_id"]))
    view = CX.full(state, repo.unpack(row["raw_content"]), save_info(row))
    if view["depth"] == "blocked":
        return {"last_summary": None, "open_action": None, "context_blocked": True}
    memory = state["memory"]
    last = memory["turns"][-1]["summary"] if memory["turns"] else (memory["chapters"][-1]["summary"] if memory["chapters"] else None)
    return {"last_summary": last, "open_action": memory["open_action"]}


def list_sessions(ctx, payload):
    from ..domain import clock as CL

    payload = validate(specs.LIST_SESSIONS, payload)
    fields = ("session_id", "world_title", "mode", "turn", "current_slot", "turns_since_save", "origin", "updated_at")
    out = []
    with db.read_snapshot(ctx.db()) as conn:
        for row in repo.list_sessions(conn, payload["limit"]):
            state = row["state"]
            item = {k: row[k] for k in fields}
            item["clock_label"] = CL.label(state["clock"], row["clock_style"])
            item["paused"] = state["safety"]["paused"]
            item.update(_listing_cues(conn, row))
            out.append(item)
    return {"sessions": out}


def _export_snapshot(conn, payload, *, with_archive):
    """Materialize the game while all tables still refer to the same turn."""
    from ..domain import facts as FA

    if payload["session_id"] is not None:
        session = repo.load_session(conn, payload["session_id"])
        state = FA.full_state(session["state"])
        content = session["content"]
        save = save_info(session)
        archive = repo.archive_items(conn, session["session_id"]) if with_archive else None
        source = {
            "kind": "session",
            "session_id": session["session_id"],
            "current_slot": session["current_slot"],
            "origin": session["origin"],
        }
    else:
        name = normalize_slot_name(payload["slot"], "$.slot")
        slot = repo.get_slot(conn, name, with_blobs=True)
        if slot is None:
            names = [s["name"] for s in repo.list_slots(conn)]
            raise AppError(NOT_FOUND, "没有名为「%s」的存档" % name, [detail("$.slot", "存档不存在", "现有存档：%s" % ("、".join(names[:20]) or "（无）"), NOT_FOUND)], available=names[:20])
        state = slot["state"]
        state["facts"] = repo.slot_facts(conn, name)
        content = slot["content"]
        save = {"current_slot": name, "turns_since_save": 0}
        archive = repo.slot_archive(conn, name) if with_archive else None
        source = {
            "kind": "slot",
            "name": name,
            "version": slot["version"],
            "session_id": slot["session_id"],
            "origin": repo.session_origin(conn, slot["session_id"]),
        }
    return state, content, save, archive, source


def export_save(ctx, payload):
    from . import transfer

    payload = validate(specs.EXPORT_SAVE, payload)
    if (payload["session_id"] is None) == (payload["slot"] is None):
        raise AppError(INVALID_INPUT, "session_id 与 slot 必须且只能给一个", [detail("$", "说明要导出哪个会话或哪个存档", None, INVALID_INPUT)])
    with db.read_snapshot(ctx.db()) as conn:
        state, content, _, archive, source = _export_snapshot(conn, payload, with_archive=True)
    doc = transfer.build(state, content, archive, source, now_iso())
    target = transfer.export_target(ctx, payload["path"], "%s-第%d回合" % (state["world_title"], state["turn"]), payload["overwrite"])
    if payload["path"] is not None and payload["overwrite"]:
        # A fresh checksum alone cannot make a malformed old snapshot
        # restorable. Check it before replacing the previous backup.
        transfer.check(doc)
    target, size = transfer.write_file(target, doc, overwrite=payload["overwrite"], numbered=payload["path"] is None)
    result = {
        "path": target,
        "bytes": size,
        "checksum": doc["checksum"],
        "format": doc["format"],
        "schema_version": doc["schema_version"],
        "turn": state["turn"],
        "receipt": "已导出到 %s" % target,
    }
    if size > transfer.MAX_IMPORT_BYTES:
        result["importable"] = False
        result["receipt"] = "已写入 %s，仅供查验。文件超过当前版本的导入上限，无法用它恢复。请用 save-slot 保存进度。" % target
    return result


def export_report(ctx, payload):
    from ..projections.report_html import render_report_html
    from . import transfer

    payload = validate(specs.EXPORT_REPORT, payload)
    if (payload["session_id"] is None) == (payload["slot"] is None):
        raise AppError(INVALID_INPUT, "session_id 与 slot 必须且只能给一个", [detail("$", "说明要导出哪个进度或哪个存档的战报", None, INVALID_INPUT)])
    with db.read_snapshot(ctx.db()) as conn:
        state, content, save, _, _ = _export_snapshot(conn, payload, with_archive=False)
    _require_playable(CX.full(state, content, save))
    kind = payload["kind"]
    suffix = {"graph": "关系图", "poster": "战报", "all": "全览战报"}[kind]
    html_text = render_report_html(state, kind=kind, title=payload["title"], content=content)
    target = transfer.export_target(
        ctx,
        payload["path"],
        "%s-%s-第%d回合" % (state["world_title"], suffix, state["turn"]),
        payload["overwrite"],
        ext=".html",
    )
    target, size = transfer.write_bytes(target, html_text.encode("utf-8"), overwrite=payload["overwrite"], numbered=payload["path"] is None)
    kind_label = {"graph": "暗流关系图谱", "poster": "剧情长图战报", "all": "暗流关系图谱与剧情战报"}[kind]
    return {
        "path": target,
        "bytes": size,
        "kind": kind,
        "turn": state["turn"],
        "world_title": state["world_title"],
        "receipt": "已导出%s到 %s（用浏览器直接打开，可切换防剧透遮罩、开启体面打码或保存高清长图）" % (kind_label, target),
    }


def import_save(ctx, payload):
    from . import transfer

    payload = validate(specs.IMPORT_SAVE, payload)
    paths.prune_inputs(ctx.data_dir)
    if (payload["path"] is None) == (payload["data"] is None):
        raise AppError(INVALID_INPUT, "path 与 data 必须且只能给一个", [detail("$", "给出导出文件的路径，或粘贴的导出内容", None, INVALID_INPUT)])
    slot_name = normalize_slot_name(payload["slot"], "$.slot") if payload["slot"] is not None else None
    # A lost import receipt must be recoverable even after the source file
    # moves. Keep file I/O outside the writer lock. On a miss create_write
    # checks the key again inside the transaction before inserting anything.
    if (payload["path"] is not None and not paths.is_inside(ctx.data_dir, ctx.skill_root)
            and db.has_receipt(paths.db_path(ctx.data_dir), CREATE_SCOPE, payload["request_id"])):
        with db.read_snapshot(ctx.db()) as conn:
            replay = _replay(conn, CREATE_SCOPE, payload["request_id"], digest_of("import-save", payload))
        if replay is not None:
            if slot_name is not None:
                return _durable_write(conn, lambda: replay)
            return replay
    doc, raw = transfer.read_source(payload)
    state, content, archive, upgraded = transfer.check(doc)

    def handler(conn, now):
        from ..domain import state as SS

        existing = None
        if slot_name is not None:
            existing = repo.get_slot(conn, slot_name)
            if existing is not None and not payload["overwrite"]:
                raise AppError(
                    SLOT_CONFLICT,
                    "「%s」已存在" % slot_name,
                    [detail("$.slot", "存档名已被占用", "问玩家是否覆盖；确认后带 overwrite: true 重新提交", SLOT_CONFLICT)],
                    reason="exists",
                    slot={k: existing[k] for k in ("name", "world_title", "turn", "clock_label", "saved_at")},
                )
        backup = transfer.backup_import(ctx, doc, raw) if upgraded else None
        doc_source = doc.get("source") if isinstance(doc.get("source"), dict) else {}
        src_origin = doc_source.get("origin")
        src_sid = doc_source.get("session_id")
        if isinstance(src_origin, str) and src_origin.startswith("fork:"):
            imp_origin = src_origin
        elif isinstance(src_sid, str) and src_sid.startswith("s_"):
            imp_origin = "import:%s" % src_sid
        else:
            imp_origin = "import"
        state["session_id"] = new_session_id(conn)
        state["undo_floor"] = state["turn"]
        repo.insert_session(conn, state, content, imp_origin, now)
        repo.restore_archive(conn, state["session_id"], archive, now)
        repo.insert_turn_log(conn, state["session_id"], state["turn"], state["revision"], "import", None, None, {"source": doc["source"], "exported_at": doc["exported_at"], "upgraded": upgraded}, None, None, now)
        slot = None
        save = {"current_slot": None, "turns_since_save": 0}
        if slot_name is not None:
            version = (existing["version"] + 1) if existing else 1
            label = SS.clock_label(state, content["world"])
            repo.put_slot(conn, slot_name, state["session_id"], label, state["memory"]["open_action"], version, now)
            repo.set_save_info(conn, state["session_id"], slot_name, version, now)
            slot = {"name": slot_name, "version": version}
            save = {"current_slot": slot_name, "turns_since_save": 0}
        return {
            "session_id": state["session_id"],
            "revision": state["revision"],
            "turn": state["turn"],
            "upgraded_from": doc["schema_version"] if upgraded else None,
            "backup": backup,
            "slot": slot,
            "receipt": "已导入「%s」·第 %d 回合" % (state["world_title"], state["turn"]),
            **_session_start(state, content, save, compact_read=True),
        }

    if slot_name is not None:
        return _durable_write(ctx.db(), lambda: create_write(ctx, "import-save", payload, handler))
    return create_write(ctx, "import-save", payload, handler)


def list_worlds(ctx, payload):
    from ..domain import remix

    store = ctx.content()
    index = store.index()
    payload = validate(specs.list_worlds_for_catalog(len(index["worlds"])), payload)
    drafts = include_drafts(ctx, payload)
    problems = _unknown_excluded_tags(ctx, payload["tags"], "$.tags") + _unknown_excluded_tags(ctx, payload["exclude_tags"], "$.exclude_tags")
    theme = payload["theme"]
    if theme is not None and theme not in remix.THEME_BY_ID:
        problems.append(detail("$.theme", "未知题材 ID：%s" % theme, remix._theme_hint(), INVALID_INPUT))
    if problems:
        raise AppError(INVALID_INPUT, problems[0]["reason"], problems)
    worlds = [w for w in index["worlds"] if drafts or w["status"] == "released"]
    out = {"content_version": index["content_version"], "total": len(worlds)}
    wanted, unwanted = set(payload["tags"]), set(payload["exclude_tags"])
    if wanted or unwanted:
        worlds = [w for w in worlds if wanted <= set(w["content_tags"]) and not unwanted & set(w["content_tags"])]

    audience = payload["audience"]
    excluded_wids = set(payload["exclude_world_ids"])
    sample_themes = payload["sample_themes"]
    eff_seed = None

    if sample_themes is not None:
        eff_seed = payload["seed"] if payload["seed"] is not None else next(seed_stream())
        t_res = remix.sample_themes_for_audience(
            worlds,
            audience=audience,
            count=sample_themes,
            exclude_themes=payload["exclude_themes"],
            seed=eff_seed,
            store=store,
        )
        out["themes"] = t_res["themes"]
        out["can_reroll_themes"] = t_res["can_reroll"]
        out["themes_wrapped"] = t_res["wrapped"]
        out["sample_seed"] = eff_seed

    tag_pool = [e for _tier, e in remix.filter_world_entries(worlds, audience=audience, theme=theme, store=store)]
    if excluded_wids and payload["sample"] is None and theme is None:
        tag_pool = [w for w in tag_pool if w["id"] not in excluded_wids]

    # what the listed worlds carry, for browsing by tag (before the query/sample cut)
    counts = collections.Counter(tag for w in tag_pool for tag in w["content_tags"])
    labels = {t["id"]: t["label"] for t in store.tags()["tags"]}
    out["tag_counts"] = [{"id": tag, "label": labels[tag], "count": n} for tag, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]

    if sample_themes is not None and payload["sample"] is None and theme is None and payload["query"] is None:
        out["worlds"] = []
        return out

    if payload["sample"] is not None:
        cand_worlds = tag_pool
        if payload["query"] is not None:
            scored = world_query_matches(cand_worlds, payload["query"])
            cand_worlds = [entry for _score, entry in scored]
            out["matched"] = len(scored)
        if eff_seed is None:
            eff_seed = payload["seed"] if payload["seed"] is not None else next(seed_stream())
        s_res = remix.sample_worlds_for_audience(
            cand_worlds,
            audience=audience,
            count=payload["sample"],
            exclude_ids=excluded_wids,
            seed=eff_seed,
            store=store,
            theme=theme,
            with_meta=True,
        )
        worlds = s_res["worlds"]
        out["sample_seed"] = eff_seed
        out["sampled"] = len(worlds)
        out["can_reroll_worlds"] = s_res["can_reroll"]
        out["worlds_wrapped"] = s_res["wrapped"]
        if theme is not None:
            out["theme"] = theme
            out["theme_title"] = remix.THEME_BY_ID[theme]["title"]
            out["theme_matched"] = s_res["theme_matched"]
            if "matched" not in out:
                out["matched"] = s_res["theme_matched"]
        elif "matched" not in out:
            out["matched"] = len(worlds)
    else:
        worlds = tag_pool
        if theme is not None:
            out["theme"] = theme
            out["theme_title"] = remix.THEME_BY_ID[theme]["title"]
            out["theme_matched"] = len(worlds)
            if excluded_wids:
                unexcl = [w for w in worlds if w["id"] not in excluded_wids]
                if worlds and not unexcl:
                    out["worlds_wrapped"] = True
                else:
                    worlds = unexcl
                    out["worlds_wrapped"] = False
            out["can_reroll_worlds"] = False
        if payload["query"] is not None:
            # matched against the whole entry (title, era, place, full summary)
            scored = world_query_matches(worlds, payload["query"])
            worlds = [entry for _score, entry in scored[:LIST_QUERY_LIMIT]]
            out["matched"] = len(scored)
        elif wanted or unwanted or excluded_wids or audience != "any" or theme is not None:
            out["matched"] = len(worlds)

    if "matched" in out and not out["matched"] and theme is None:
        out["hint"] = "没有匹配的世界：换个关键词或标签，或不带条件列出全部；都没有就提议最接近的世界或自定义世界，由玩家选"
    keys = ("id", "title", "modes", "status") if drafts else ("id", "title", "modes")
    out["worlds"] = [dict({k: w[k] for k in keys}, summary=one_line(w["summary"])) for w in worlds]
    return out


# ---------------------------------------------------------------------------
# my worlds: custom worlds the player keeps ("保存世界", "我的世界")


def _my_world_names(conn):
    return [w["name"] for w in repo.list_my_worlds(conn)]


def _no_my_world(conn, name, path="$.name"):
    names = _my_world_names(conn)
    return AppError(
        NOT_FOUND,
        "没有名为「%s」的世界" % name,
        [detail(path, "保存的世界里没有这个名字", "我的世界：%s" % ("、".join(names[:20]) or "（无）"), NOT_FOUND)],
        available=names[:20],
    )


def _my_world_pack(ctx, raw_name):
    name = normalize_slot_name(raw_name, "$.my_world", "世界名")
    found = repo.get_my_world(ctx.db(), name, with_world=True)
    if found is None:
        raise _no_my_world(ctx.db(), name, "$.my_world")
    return found["world"]


def save_world(ctx, payload):
    """Keep the custom world of a game under a name, to open it again later."""
    payload = validate(specs.SAVE_WORLD, payload)
    name = normalize_slot_name(payload["name"], label="世界名")

    def handler(conn, now):
        session = repo.load_session(conn, payload["session_id"])
        world = session["content"]["world"]
        if not world.get("custom"):
            raise AppError(
                INVALID_INPUT,
                "只有自定义世界能保存",
                [detail("$.session_id", "这一局用的是现成的世界《%s》" % world["title"], "现成的世界随时能开：开局时说出它的名字", INVALID_INPUT)],
            )
        existing = repo.get_my_world(conn, name)
        if existing is not None and not payload["overwrite"]:
            raise AppError(
                SLOT_CONFLICT,
                "「%s」已存在" % name,
                [detail("$.name", "世界名已被占用（《%s》）" % existing["title"], "问玩家是否覆盖；确认后带 overwrite: true 重新提交，或换个名字", SLOT_CONFLICT)],
                reason="exists",
                world={k: existing[k] for k in ("name", "title", "saved_at")},
            )
        repo.put_my_world(conn, name, world, now)
        return {
            "world": {"name": name, "title": world["title"], "saved_at": now},
            "receipt": "已保存世界「%s」（《%s》）。以后说“我的世界”查看，说“开局 我的世界 %s”再玩。" % (name, world["title"], name),
        }

    return create_write(ctx, "save-world", payload, handler)


def my_worlds(ctx, payload):
    worlds = repo.list_my_worlds(ctx.db())
    out = {"worlds": [dict(w, summary=one_line(w["summary"])) for w in worlds]}
    if not worlds:
        out["hint"] = "还没有保存的世界：用自定义世界开一局，再说“保存世界 名字”"
    return out


def delete_world(ctx, payload):
    payload = validate(specs.DELETE_WORLD, payload)
    name = normalize_slot_name(payload["name"], label="世界名")
    if not payload["confirm"]:
        raise AppError(
            INVALID_INPUT,
            "删除世界需要玩家确认",
            [detail("$.confirm", "玩家还没有确认", "先问“确定删除世界「%s」吗？”，确认后带 confirm: true 重新提交" % name, INVALID_INPUT)],
        )

    def handler(conn, now):
        if repo.get_my_world(conn, name) is None:
            raise _no_my_world(conn, name)
        repo.delete_my_world(conn, name)
        return {"deleted": name, "receipt": "已删除世界「%s」（用它玩过的存档不受影响）" % name}

    return create_write(ctx, "delete-world", payload, handler)


# ---------------------------------------------------------------------------
# meta commands: boundaries, pause, preferences (revision changes, turn does not)


def _meta_write(ctx, command, payload, apply):
    def handler(conn, session, now):
        new_state, result = apply(session["state"], session["content"])
        state = session["state"]
        if new_state is not None:
            repo.update_session(conn, new_state, now)
            repo.insert_turn_log(
                conn, new_state["session_id"], new_state["turn"], new_state["revision"], "meta", None, None,
                {"command": command, "input": {k: v for k, v in payload.items() if k not in ("session_id", "request_id", "expected_revision")}},
                None, None, now,
            )
            state = new_state
        response = {"revision": state["revision"], "turn": state["turn"], "changed": new_state is not None}
        response.update({k: v for k, v in result.items() if k != "changed"})
        response["context"] = CX.brief(state, session["content"], save_info(session))
        return response

    return session_write(ctx, command, payload, handler)


def set_boundary(ctx, payload):
    from ..domain import meta

    payload = validate(specs.SET_BOUNDARY, payload)
    if payload["action"] == "remove" and not (payload["boundary_id"] or payload["text"]):
        raise AppError(INVALID_INPUT, "撤销边界要给 boundary_id 或原话", [detail("$.boundary_id", "缺少要撤销的边界", None, INVALID_INPUT)])
    return _meta_write(
        ctx,
        "set-boundary",
        payload,
        lambda state, content: meta.set_boundary(state, content, payload["action"], payload["text"], payload["tags"], payload["boundary_id"]),
    )


def set_safety(ctx, payload):
    from ..domain import meta

    payload = validate(specs.SET_SAFETY, payload)
    return _meta_write(ctx, "set-safety", payload, lambda state, content: meta.set_safety(state, payload["paused"], payload["change_scene"]))


def set_preferences(ctx, payload):
    from ..domain import meta

    payload = validate(specs.SET_PREFERENCES, payload)
    changes = {k: v for k, v in payload.items() if k not in ("session_id", "request_id", "expected_revision")}
    return _meta_write(ctx, "set-preferences", payload, lambda state, content: meta.set_preferences(state, content, changes))


def status(ctx, payload):
    payload = validate(specs.STATUS, payload)
    with db.read_snapshot(ctx.db()) as conn:
        return _project_status(ctx, payload, repo.load_session(conn, payload["session_id"]))


def _project_status(ctx, payload, session):
    from ..projections import status as ST

    state, content = session["state"], session["content"]
    out = {"session_id": session["session_id"], "revision": session["revision"], "turn": session["turn"], "level": payload["level"]}
    review = payload["level"] in ("boundaries", "events")
    if payload["offset"] and not review:
        raise AppError(INVALID_INPUT, "只有查验边界和待办时可以翻页", [detail("$.offset", "请指定 boundaries 或 events", None, INVALID_INPUT)])
    full = _current_full(session)
    if full["depth"] == "blocked":
        out = _restricted(out, full)
        if not review:
            return out
    if review:
        out.update(ST.review_page(state, content, payload["level"], payload["offset"]))
        return out
    if payload["level"] == "brief":
        out["lines"] = ST.lines(state, content)
        out["text"] = "\n".join("%s %s" % ("①②③④⑤⑥"[i], line) for i, line in enumerate(out["lines"]))
    elif payload["level"] == "detail":
        out["lines"] = ST.lines(state, content)
        out["sections"] = ST.detail_sections(state, content)
    else:
        from .. import DB_SCHEMA_VERSION, SKILL_VERSION, STATE_SCHEMA_VERSION
        from ..domain import rng

        conn = ctx.db()
        sid = session["session_id"]
        storage = {
            "skill_version": SKILL_VERSION,
            "db_schema_version": DB_SCHEMA_VERSION,
            "state_schema_version": STATE_SCHEMA_VERSION,
            "rng_version": rng.RNG_VERSION,
            "content_version": content["content_version"],
            "origin": session["origin"],
            "created_at": session["created_at"],
            "updated_at": session["updated_at"],
            "save": save_info(session),
            "undo": {"floor": state["undo_floor"], "points": repo.count_rows(conn, "undo_points", sid)},
            "archive_rows": repo.count_archive(conn, sid),
            "turn_log_rows": repo.count_rows(conn, "turn_log", sid),
            "last_failed_commit_revision": repo.commit_failure(conn, sid),
            "data_dir": ctx.data_dir,
        }
        out["debug"] = ST.debug_view(state, content, save_info(session), repo.recent_turn_log(conn, sid, 5), storage)
    return out


# ---------------------------------------------------------------------------
# parallel timeline story tree (schema v4 compatible: archive milestones + origin)


def _period_word(minute):
    if minute < 360:
        return "凌晨"
    if minute < 660:
        return "上午"
    if minute < 840:
        return "正午"
    if minute < 1080:
        return "午后"
    if minute < 1260:
        return "傍晚"
    return "深夜"


def _voice_phrase(state, cid):
    entry = (state["preferences"].get("voice") or {}).get(cid)
    voice = entry.get("voice", "surface") if isinstance(entry, dict) else (entry or "surface")
    return "里层流露真意" if voice == "inner" else "表层维持分寸"


def _attitude_phrase(state, cid):
    from ..domain import state as SS
    from ..domain import structure as ST
    from ..projections import status as PST

    player = state["player_id"]
    edge = SS.edge(state, cid, player)
    voice_desc = _voice_phrase(state, cid)
    if edge is None:
        return "尚未深交（%s）" % voice_desc
    parts = [PST.trust_words(edge["trust"])]
    tension = PST.tension_words(edge["tension"])
    if tension:
        parts.append(tension)
    stage_word = ST.STAGE_LABELS.get(edge["stage"], "相识")
    return "%s，关系处于%s（%s）" % ("、".join(parts), stage_word, voice_desc)


def _known_leverages_summary(state):
    from ..domain import facts as FA
    from ..domain import state as SS

    player = state["player_id"]
    facts = FA.of(state)
    items = []
    for lv in SS.active_leverage(state):
        if not SS.knows(state, player, lv["basis_fact_id"]):
            continue
        fact = state["facts"].get(lv["basis_fact_id"])
        basis_hint = ""
        if fact and fact.get("text"):
            clean_fact = re.sub(r"[0-9]+", "", player_fact_text(fact, player, source=facts)).strip(" ，。；：")
            if clean_fact:
                basis_hint = "（因「%s」）" % clean_fact[:22]
        if lv["holder"] == player:
            items.append(("player", lv["subject"], "你握着%s的软肋%s" % (_char_label(state, lv["subject"]), basis_hint)))
        elif lv["subject"] == player:
            items.append((lv["holder"], "player", "%s攥着你的把柄%s" % (_char_label(state, lv["holder"]), basis_hint)))
        else:
            items.append((lv["holder"], lv["subject"], "%s拿捏着%s%s" % (_char_label(state, lv["holder"]), _char_label(state, lv["subject"]), basis_hint)))
    return items


_PROSE_TECH_TOKEN_RE = re.compile(
    r"(?:(?<![A-Za-z0-9_])(?:lv|f|e|b)[0-9]+(?![A-Za-z0-9_])|"
    r"(?<![A-Za-z0-9_])s_[a-z0-9]+(?![A-Za-z0-9_])|"
    r"[A-Za-z]+_[A-Za-z0-9_]+|"
    r"(?<![A-Za-z])(?:NPC|schema|trust|tension|stage|leverage|surface|inner)(?![A-Za-z]))"
)


def _strip_digits_for_prose(text):
    cleaned = _PROSE_TECH_TOKEN_RE.sub("", text or "")
    cleaned = re.sub(r"[0-9]+", "数", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _timeline_list(conn, sid):
    from ..domain import clock as CL

    root_sid, branches_raw = repo.timeline_tree(conn, sid)
    milestones = repo.list_milestones(conn, sid)
    current_row = next(b for b in branches_raw if b["session_id"] == sid)
    undo_range = repo.undo_turn_bounds(conn, sid, current_row["turn"])

    branches = []
    branch_lines = []
    for idx, b in enumerate(branches_raw, 1):
        st = b["state"]
        cues = _listing_cues(conn, b)
        c_label = CL.label(st["clock"], b["clock_style"])
        is_cur = b["session_id"] == sid
        tag = b["branch_label"] or ("主干故事线" if b["session_id"] == root_sid else "平行分支")
        branches.append(
            {
                "session_id": b["session_id"],
                "current": is_cur,
                "parent_session_id": b["parent_session_id"],
                "fork_turn": b["fork_turn"],
                "fork_milestone_id": b["fork_milestone_id"],
                "label": tag,
                "turn": b["turn"],
                "clock_label": c_label,
                **cues,
                "updated_at": b["updated_at"],
            }
        )
        prefix = "【当前所在】" if is_cur else "【平行故事线】"
        origin_note = ("（自第 %d 幕分叉）" % b["fork_turn"]) if b["fork_turn"] else ""
        stop_note = ("｜停在：%s" % cues["open_action"]) if cues["open_action"] else ""
        if cues.get("context_blocked"):
            stop_note = "｜上下文超限，已停止叙事"
        branch_lines.append("%s%s%s：%s%s" % (prefix, tag, origin_note, c_label, stop_note))

    milestone_items = [{"id": m["id"], "turn": m["turn"], "clock_label": m["clock_label"], "title": m["title"]} for m in milestones]
    anchor_lines = ["· %s（%s）" % (m["title"], m["clock_label"]) for m in milestone_items]
    if not anchor_lines:
        anchor_lines = ["· 尚未结下关键命运锚点；近期任意一步仍可直接回溯走出新分支"]

    lines = (
        ["《%s》故事线全览" % current_row["world_title"], ""]
        + ["【故事分支】"]
        + branch_lines
        + ["", "【可回溯的命运节点】"]
        + anchor_lines
    )
    return {
        "action": "list",
        "session_id": sid,
        "root_session_id": root_sid,
        "world_title": current_row["world_title"],
        "branches": branches,
        "milestones": milestone_items,
        "undo_turn_range": undo_range,
        "lines": lines,
        "text": "\n".join(lines),
        "receipt": "\n".join(lines),
    }


def _timeline_compare(conn, sid, other_sid):
    from ..domain import facts as FA
    from ..domain import state as SS

    cur_session = repo.load_session(conn, sid)
    _require_playable(_current_full(cur_session))
    if other_sid is not None:
        if other_sid == sid:
            raise AppError(INVALID_INPUT, "不能拿同一条故事线和自己对比", [detail("$.other_session_id", "与当前故事线相同", "请指定另一条平行分支，或省略该字段自动匹配最近分支", INVALID_INPUT)])
        other_session = repo.load_session(conn, other_sid)
        if other_session["world_id"] != cur_session["world_id"]:
            raise AppError(INVALID_INPUT, "两条故事线不属于同一个世界，无法直接对照", [detail("$.other_session_id", "世界不同", "请选择同一世界分叉出的平行故事线", INVALID_INPUT)])
        cur_root, _ = repo.timeline_tree(conn, sid)
        oth_root, _ = repo.timeline_tree(conn, other_sid)
        if cur_root != oth_root:
            raise AppError(INVALID_INPUT, "两条故事线并非同源分叉，无法直接对照", [detail("$.other_session_id", "并非同源平行分支", "请选择从同一主干分叉出的平行故事线", INVALID_INPUT)])
    else:
        _root_sid, branches = repo.timeline_tree(conn, sid)
        candidates = [b for b in branches if b["session_id"] != sid]
        if not candidates:
            raise AppError(
                NOT_FOUND,
                "当前故事还没有分叉出其他平行线",
                [detail("$.other_session_id", "尚无其他平行分支可对比", "先从某个命运节点走出另一条故事线，再来对比两条线的走向", NOT_FOUND)],
            )
        candidates.sort(key=lambda b: b["activity"], reverse=True)
        other_session = repo.load_session(conn, candidates[0]["session_id"])

    _require_playable(_current_full(other_session))
    cur_state = cur_session["state"]
    oth_state = other_session["state"]
    world = cur_session["content"]["world"]
    player = cur_state["player_id"]

    cur_loc = SS.location(world, cur_state["scene"]["location_id"])
    oth_loc = SS.location(world, oth_state["scene"]["location_id"])
    cur_loc_name = cur_loc["name"] if cur_loc else "当前场地"
    oth_loc_name = oth_loc["name"] if oth_loc else "另一场地"
    cur_fork = repo.parse_fork_origin(cur_session["origin"])
    oth_fork = repo.parse_fork_origin(other_session["origin"])
    cur_tag = (cur_fork["label"] if cur_fork and cur_fork["label"] else "当前故事线")
    oth_tag = (oth_fork["label"] if oth_fork and oth_fork["label"] else "平行对照线")

    scene_items = [
        "「%s」此刻在%s（%s）%s"
        % (
            _strip_digits_for_prose(cur_tag) or "当前故事线",
            cur_loc_name,
            _period_word(cur_state["clock"]["minute"]),
            ("，眼下停在：" + _strip_digits_for_prose(cur_state["memory"]["open_action"])) if cur_state["memory"].get("open_action") else "",
        ),
        "「%s」此刻在%s（%s）%s"
        % (
            _strip_digits_for_prose(oth_tag) or "平行对照线",
            oth_loc_name,
            _period_word(oth_state["clock"]["minute"]),
            ("，眼下停在：" + _strip_digits_for_prose(oth_state["memory"]["open_action"])) if oth_state["memory"].get("open_action") else "",
        ),
    ]

    all_cids = []
    for st in (cur_state, oth_state):
        for cid, ch in sorted(st["characters"].items()):
            if cid != player and ch["tier"] != "background" and cid not in all_cids:
                if cid in st["scene"]["present"] or SS.has_edge_either(st, player, cid):
                    all_cids.append(cid)

    attitude_items = []
    for cid in all_cids:
        in_cur = cid in cur_state["characters"]
        in_oth = cid in oth_state["characters"]
        name = _char_label(cur_state if in_cur else oth_state, cid)
        clean_name = _strip_digits_for_prose(name) or name
        if in_cur and in_oth:
            a_cur = _attitude_phrase(cur_state, cid)
            a_oth = _attitude_phrase(oth_state, cid)
            if a_cur == a_oth:
                attitude_items.append("%s：两条线态度一致——%s" % (clean_name, a_cur))
            else:
                attitude_items.append("%s：当前线%s；平行线则%s" % (clean_name, a_cur, a_oth))
        elif in_cur:
            attitude_items.append("%s：仅在当前线现身交集——%s；平行线尚未卷入" % (clean_name, _attitude_phrase(cur_state, cid)))
        else:
            attitude_items.append("%s：仅在平行线现身交集——%s；当前线尚未卷入" % (clean_name, _attitude_phrase(oth_state, cid)))
    if not attitude_items:
        attitude_items.append("两条线里身边人物的态度尚未拉开明显分野")

    cur_lev = _known_leverages_summary(cur_state)
    oth_lev = _known_leverages_summary(oth_state)
    cur_lev_texts = [_strip_digits_for_prose(item[2]) for item in cur_lev]
    oth_lev_texts = [_strip_digits_for_prose(item[2]) for item in oth_lev]
    leverage_items = []
    if not cur_lev_texts and not oth_lev_texts:
        leverage_items.append("两条线明面上均未结下新的把柄拿捏")
    elif cur_lev_texts == oth_lev_texts:
        leverage_items.append("两条线筹码格局相同：%s" % "；".join(cur_lev_texts))
    else:
        leverage_items.append("当前线筹码：%s" % ("；".join(cur_lev_texts) if cur_lev_texts else "暂无明面把柄"))
        leverage_items.append("平行线筹码：%s" % ("；".join(oth_lev_texts) if oth_lev_texts else "暂无明面把柄"))

    cur_facts = [
        _strip_digits_for_prose(f["text"])
        for f in label_claims(FA.of(cur_state).known_to(player), player)
        if f["origin"] != "setup" and f["visibility"] != "inner"
    ]
    oth_facts = [
        _strip_digits_for_prose(f["text"])
        for f in label_claims(FA.of(oth_state).known_to(player), player)
        if f["origin"] != "setup" and f["visibility"] != "inner"
    ]
    cur_set = set(cur_facts)
    oth_set = set(oth_facts)
    only_cur = [t for t in cur_facts if t and t not in oth_set][-5:]
    only_oth = [t for t in oth_facts if t and t not in cur_set][-5:]
    fact_items = []
    if only_cur:
        fact_items.append("当前线独有经历：%s" % "；".join(only_cur))
    if only_oth:
        fact_items.append("平行线独有经历：%s" % "；".join(only_oth))
    if not fact_items:
        fact_items.append("两条线目前已知的关键事实大体一致，尚未分道扬镳")

    sections = [
        {"title": "处境与落点", "items": scene_items},
        {"title": "人物态度与表里反差", "items": attitude_items},
        {"title": "把柄与筹码归属", "items": leverage_items},
        {"title": "关键经历分殊", "items": fact_items},
    ]
    lines = ["《%s》平行故事线对照" % (_strip_digits_for_prose(cur_session["world_title"]) or cur_session["world_title"])]
    for sec in sections:
        lines.append("")
        lines.append("【%s】" % sec["title"])
        for item in sec["items"]:
            lines.append("· %s" % item)
    text = "\n".join(lines)
    return {
        "action": "compare",
        "sections": sections,
        "lines": lines,
        "text": text,
        "receipt": text,
    }


def timeline(ctx, payload):
    payload = validate(specs.TIMELINE, payload)
    action = payload["action"]
    sid = payload["session_id"]

    if action in ("list", "compare"):
        with db.read_snapshot(ctx.db()) as conn:
            if action == "list":
                _require_playable(_current_full(repo.load_session(conn, sid)))
                return _timeline_list(conn, sid)
            return _timeline_compare(conn, sid, payload["other_session_id"])

    # action == "fork"
    if payload["request_id"] is None:
        raise AppError(INVALID_INPUT, "分叉平行故事线需要 request_id", [detail("$.request_id", "缺少 request_id", "直接用上一次返回的 next_request_id", INVALID_INPUT)])
    mid = payload["milestone_id"]
    target_turn = payload["turn"]
    if mid is None and target_turn is None:
        with db.read_snapshot(ctx.db()) as conn:
            session = repo.load_session(conn, sid)
            _require_playable(_current_full(session))
            milestones = repo.list_milestones(conn, sid)
            bounds = repo.undo_turn_bounds(conn, sid, session["turn"])
        hint_bits = []
        if milestones:
            hint_bits.append("可用命运锚点：" + "、".join("%s（第%d回合·%s）" % (m["id"], m["turn"], m["title"]) for m in milestones[-8:]))
        hint_bits.append("近期可直退分叉回合：%d..%d" % (bounds[0], bounds[1]))
        raise AppError(
            INVALID_INPUT,
            "分叉故事线需要指定命运锚点或历史回合",
            [detail("$", "milestone_id 与 turn 至少填一个", "；".join(hint_bits), INVALID_INPUT)],
        )
    if mid is not None and target_turn is not None:
        raise AppError(
            INVALID_INPUT,
            "milestone_id 与 turn 只填一个即可",
            [detail("$.turn", "不要同时传 milestone_id 和 turn", "按锚点分叉只传 milestone_id，按回合号分叉只传 turn", INVALID_INPUT)],
        )

    def handler(conn, now):
        parent = repo.load_session(conn, sid, with_content=True)
        _require_playable(_current_full(parent))
        raw_content = repo.session_raw_content(conn, sid)
        anchor_title = None
        chosen_mid = None
        if mid is not None:
            found = repo.get_milestone(conn, sid, milestone_id=mid)
            if found is None:
                milestones = repo.list_milestones(conn, sid)
                avail = "、".join("%s（第%d回合·%s）" % (m["id"], m["turn"], m["title"]) for m in milestones) or "（暂无命运锚点，可改用 turn 按近期回合分叉）"
                raise AppError(
                    NOT_FOUND,
                    "找不到命运锚点：%s" % mid,
                    [detail("$.milestone_id", "该故事线里没有这个命运锚点", "可选锚点：%s" % avail, NOT_FOUND)],
                )
            fork_state = found["state"]
            anchor_title = found["title"]
            chosen_mid = found["id"]
        else:
            fork_state, anchor_title, chosen_mid = repo.fork_snapshot_at_turn(conn, parent, target_turn)
            if fork_state is None:
                milestones = repo.list_milestones(conn, sid)
                bounds = repo.undo_turn_bounds(conn, sid, parent["turn"])
                avail_m = "、".join("%s（第%d回合·%s）" % (m["id"], m["turn"], m["title"]) for m in milestones) or "无"
                raise AppError(
                    NOT_FOUND,
                    "第 %d 回合不在近期可回溯窗口内，也没有对应的命运锚点" % target_turn,
                    [detail("$.turn", "超出近期步进保存范围", "近期可分叉回合：%d..%d；更早的命运锚点：%s" % (bounds[0], bounds[1], avail_m), NOT_FOUND)],
                )

        new_sid = new_session_id(conn)
        fork_state["session_id"] = new_sid
        fork_state["revision"] = 1
        fork_state["undo_floor"] = fork_state["turn"]
        fork_state["safety"] = copy(parent["state"]["safety"])
        parent_next_b = parent["state"]["counters"]["next"]["boundary"]
        from ..domain.state import next_boundary_number

        fork_state["counters"]["next"]["boundary"] = max(
            fork_state["counters"]["next"]["boundary"], parent_next_b, next_boundary_number(fork_state["safety"])
        )
        origin_str = repo.encode_fork_origin(sid, fork_state["turn"], chosen_mid, payload["label"])
        repo.insert_session(conn, fork_state, parent["content"], origin_str, now, raw_content=raw_content)
        repo.copy_archive_up_to(conn, sid, new_sid, fork_state["turn"], now)
        fork_state["facts"] = repo.FactSource(conn, new_sid)
        repo.insert_turn_log(
            conn,
            new_sid,
            fork_state["turn"],
            1,
            "fork",
            None,
            None,
            {"parent_session_id": sid, "fork_turn": fork_state["turn"], "milestone_id": chosen_mid, "label": payload["label"]},
            None,
            fork_state["memory"].get("open_action"),
            now,
        )
        title_note = ("「%s」" % anchor_title) if anchor_title else ""
        label_note = ("（新分支：%s）" % payload["label"]) if payload["label"] else ""
        return {
            "action": "fork",
            "session_id": new_sid,
            "parent_session_id": sid,
            "fork_turn": fork_state["turn"],
            "milestone_id": chosen_mid,
            "revision": fork_state["revision"],
            "turn": fork_state["turn"],
            "receipt": "已从第 %d 回合%s分叉出平行故事线%s，原故事线完整保留" % (fork_state["turn"], title_note, label_note),
            **_session_start(fork_state, parent["content"], {"current_slot": None, "turns_since_save": 0}),
        }

    return create_write(ctx, "timeline", payload, handler)
