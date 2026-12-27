"""Context projections for the model (DATA_CONTRACTS.md section 7).

Pure functions of (state, content, save info). The brief context trims lists
in a fixed order and upgrades to full when essential information exceeds
6 KB (UTF-8 JSON). If the full context cannot fit in 32 KB, both depths
return only a recovery notice. The full projection degrades
detail step by step (_full_steps), least relevant first, and never drops a
section the contract names: every major or supporting NPC keeps at least a
summary card, every pending event and active leverage, every world rule and
location, the latest chapter and a name pool to draw new names from. Only a
game that piled up leverage, after every other step, has the leverage that
touches no one on stage cut and counted (leverage_omitted).
"""

import json

from ..domain import clock as CL
from ..domain import director
from ..domain import ensemble
from ..domain import facts as FA
from ..domain import opening
from ..domain import simulation
from ..domain import state as SS
from ..domain import structure as ST
from ..domain import worldpack
from ..domain.text import binding, placeholders, quote_speaker, render, speaker_labels
from ..domain.turn import chapter_start
from . import player_fact_text

BRIEF_LIMIT = 6 * 1024
FULL_LIMIT = 32 * 1024
# size_bytes is added after fitting; its own bytes count toward the limit.
SIZE_FIELD_RESERVE = 24
LIMITS = {"due_soon": 10, "known_facts": 8, "recent": 3, "nearby": 5, "fact_keys": 16}

_EXPOSURE_KEYWORDS = (
    "衣", "裙", "衫", "领", "扣", "破损", "凌乱", "不整", "撕", "湿",
    "吻痕", "红痕", "红印", "咬痕", "齿印", "印记", "锁骨", "腕间",
    "器具", "跳蛋", "微震", "暗扣", "束缚", "受缚", "项圈", "尾巴", "腿环",
)


def size_of(obj):
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def total_bytes(context):
    """Include the final member without serializing the projection again."""
    base = context["size_bytes"]
    return base + len(',"size_bytes":') + len(str(base))


def blocked(state):
    """No narrative data. The application exposes this outside context."""
    notice = {
        "depth": "blocked",
        "limit_bytes": FULL_LIMIT,
        "boundary_count": len(state["safety"]["boundaries"]),
        "pending_count": sum(e["state"] == "pending" for e in state["events"].values()),
        "paused": state["safety"]["paused"],
        "actions": ["status", "save-slot", "export-save", "set-boundary", "set-safety", "set-preferences", "undo-turn"],
        "hint": "完整上下文超过 32 KB，停止叙事。用 status 的 boundaries 或 events 分页查验，可存档、导出或暂停。仅按玩家明确要求调整，之后用 get-context 重新检查。",
    }
    notice["size_bytes"] = size_of(notice)
    return notice


def _exceeds_minimum(state):
    """Skip narrative projection when the mandatory data alone cannot fit."""
    boundaries = state["safety"]["boundaries"]
    if boundaries and size_of([b["text"] for b in boundaries]) >= FULL_LIMIT:
        return True
    # Even an empty id and kind and a one-digit deadline need these bytes.
    per_event = len('{"id":"","kind":"","in_minutes":0}')
    events = state["events"]
    return len(events) * per_event >= FULL_LIMIT and sum(
        e["state"] == "pending" for e in events.values()
    ) * per_event >= FULL_LIMIT


def _clock(state, world):
    return {"day": state["clock"]["day"], "minute": state["clock"]["minute"], "label": CL.label(state["clock"], world.get("clock_style", "hm"))}


def _npc_brief(state, world, cid):
    char = state["characters"][cid]
    player = state["player_id"]
    to_player = SS.edge(state, cid, player) or {}
    entry = {
        "id": cid,
        "name": char["name"],
        "age": char["age"],
        "gender": char["gender"],
        "tier": char["tier"],
        "role": char["public_role"],
        "mood": char["status"]["mood"],
        "voice": _voice(state, cid),
        "can_act": SS.can_act(state, cid),
        "trust_to_player": to_player.get("trust", 0),
        "tension": to_player.get("tension", 0),
        "stage": SS.stage_label(world, to_player.get("stage", "stranger")),
    }
    if char["status"]["conditions"]:
        entry["conditions"] = [c["text"] for c in char["status"]["conditions"]]
    decision = char.get("decision")
    if decision:
        if "current_goal" in decision:
            entry["goal"] = decision["current_goal"]
        if "relationship_stance" in decision:
            entry["stance"] = decision["relationship_stance"]
    if char["tier"] == "background":
        entry["line"] = char.get("line")
    return entry


def _ranked_facts(state, limit, marked=None):
    player = state["player_id"]
    present_ids = sorted(set(state["scene"]["present"]) - {player})
    present_names = [state["characters"][c]["name"] for c in present_ids]
    return FA.ranked_for_context(state, player, present_ids, present_names, state["turn"] - FA.RECENT_TURNS, limit, marked=marked)


def player_facts(state, limit=None, *, ranked=None):
    """Format the player-visible prefix of the same ranking used by fact_keys."""
    player = state["player_id"]
    if ranked is None:
        ranked = _ranked_facts(state, limit)
    source = FA.of(state)
    out = []
    for fact in ranked[:limit]:
        item = {"id": fact["id"], "text": fact["text"], "visibility": fact["visibility"]}
        marker = FA.belief_marker(fact, player, source=source)
        if marker:
            item[marker] = True
        if fact.get("milestone"):
            item["milestone"] = True
        out.append(item)
    return out


def _active_fact_keys(ranked, limit=LIMITS["fact_keys"]):
    """Active true fact keys so the model avoids colliding with existing keys."""
    keys = []
    seen = set()
    for f in ranked[: limit * 2]:
        if f.get("truth") and f["key"] not in seen and not f["key"].startswith(("player.", "tension.", "combo.")):
            seen.add(f["key"])
            keys.append(f["key"])
            if len(keys) >= limit:
                break
    return keys


def _scene_witnesses(state, location):
    if not location:
        return []
    out = []
    for wid in location.get("witnesses") or ():
        ch = state["characters"].get(wid)
        if ch:
            out.append({"id": wid, "name": ch["name"], "role": ch["public_role"]})
        else:
            out.append({"id": wid})
    return out


def _exposure_cue(state, location, witnesses, nearby):
    """Light up an exposure cue when someone on stage carries disheveled attire,
    hickeys/marks, or concealed devices into semi/public view or around onlookers."""
    privacy = location["privacy"] if location else "private"
    present = state["scene"]["present"]
    has_onlookers = privacy in ("public", "semi") or bool(witnesses) or bool(nearby) or len(present) >= 3
    if not has_onlookers:
        return None
    flagged = []
    player = state["player_id"]
    for cid in present:
        ch = state["characters"].get(cid)
        if not ch:
            continue
        who = "你（%s）" % ch["name"] if cid == player else ch["name"]
        hits = [
            c["text"]
            for c in ch["status"].get("conditions") or ()
            if c["kind"] == "drunk" or any(kw in c["text"] for kw in _EXPOSURE_KEYWORDS)
        ]
        if hits:
            flagged.append("%s身上的「%s」" % (who, "、".join(hits[:2])))
    if not flagged:
        return None
    watcher = (
        "、".join(w.get("name") or w["id"] for w in witnesses[:2])
        if witnesses
        else ("同场旁人" if len(present) >= 3 else "周围视线")
    )
    return "破绽暴露警报：%s在%s极易被%s察觉，写遮掩失措、强装镇定或旁人狐疑打量的紧绷感。" % (
        "与".join(flagged[:2]),
        location["name"] if location else "此处",
        watcher,
    )


def _four_tie(state, world, a, b, labels):
    """Compact core plus optional complete, direction-specific reasons."""
    ea, eb = SS.edge(state, a, b), SS.edge(state, b, a)
    if not ea:
        a, b, ea, eb = b, a, eb, ea
    left = ea["history"][-1] if ea.get("history") else None
    right = eb["history"][-1] if eb and eb.get("history") else None

    # A standby character can arrive and change an opinion on the same turn.
    def order(item):
        return (item["turn"], item["change"] != "init") if item else (-1, False)

    if order(right) > order(left):
        a, b, ea, eb, left, right = b, a, eb, ea, right, left
    na, nb = labels[a], labels[b]
    phase = SS.stage_label(world, ea["stage"])
    same_turn = order(left) == order(right)
    if eb:
        if ea["stage"] != eb["stage"]:
            phase += "/" + SS.stage_label(world, eb["stage"])
        # The arrow identifies whose reason follows. Scores always read
        # left-to-right, then right-to-left when a reverse edge exists.
        arrow = "→" if left and not same_turn else "↔"
        core = "%s%s%s：%s 信任%d/%d 张力%d/%d" % (
            na, arrow, nb, phase, ea["trust"], eb["trust"], ea["tension"], eb["tension"])
    else:
        core = "%s→%s：%s 信任%d 张力%d" % (na, nb, phase, ea["trust"], ea["tension"])
    if not left:
        return core, ""
    reason = left["reason"]
    if not same_turn:
        return core, "，" + reason
    if reason == right["reason"]:
        if left["change"] == right["change"] == "init" and state["opening"].get("combo_id") == "rmx_combo_allstar":
            prefix, sep, text = reason.partition("：")
            if sep and prefix.startswith("主席交锋·对席") and text:
                reason = text
        return core, "，" + reason
    return core, "。%s→%s：%s。%s→%s：%s" % (na, nb, reason, nb, na, right["reason"])


def _cast_labels(state, people):
    """A name is only shorthand for a unique person in this scene."""
    if len(people) != 4:
        return {cid: state["characters"][cid]["name"] for cid in people}
    names = [state["characters"][c]["name"] for c in state["scene"]["present"]]
    labels = {}
    for cid in people:
        name = state["characters"][cid]["name"]
        labels[cid] = name if names.count(name) == 1 else "%s(%s)" % (name, cid)
    return labels


def _ranked_ties(state, world, labels, pairs, room):
    """Fit complete reasons in priority order, with no truncated claims."""
    entries = [_four_tie(state, world, a, b, labels) for a, b in pairs]
    lines = [core for core, _ in entries]
    remaining = room - size_of(lines)
    if remaining < 0:
        return None
    for i, (_, reason) in enumerate(entries):
        cost = size_of(reason) - 2  # append inside the existing string
        if cost <= remaining:
            lines[i] += reason
            remaining -= cost
    return lines


def _refocus(context, state, world):
    """Replace only the outgoing hints, after all depth and trimming decisions."""
    if context["depth"] == "blocked" or len(state["scene"]["present"]) < 5:
        return
    links = ensemble.scene_links(state, world)
    people, pairs = links
    if pairs is None:
        return
    original = context.get("director_cue", [])
    current = context.get("cross_currents", [])
    slots = min(len(current), len(pairs))
    # Any knowledge cue follows the ties, and has a separate budget.
    limit = size_of(original) + size_of(current[:slots])
    cues = director.build_cues(state, world, links=links)[:len(original)] if original else []
    labels = _cast_labels(state, people)
    for choice in (cues, original):
        room = limit - size_of(choice)
        lines = _ranked_ties(state, world, labels, pairs[:slots], room)
        if lines is None:
            continue
        if slots:
            context["cross_currents"] = lines + current[slots:]
        if choice:
            context["director_cue"] = choice
        # Only list values changed. Keys and separators cost the same.
        context["size_bytes"] -= room - size_of(lines)
        return
    # Exceptionally long names or asymmetric legacy stages can prevent a
    # full trio. Keep the highest-ranked complete ties and the knowledge cue.
    room = size_of(current[:slots])
    for count in range(slots - 1, -1, -1):
        lines = _ranked_ties(state, world, labels, pairs[:count], room)
        if lines is not None:
            replacement = lines + current[slots:]
            context["cross_currents"] = replacement
            context["size_bytes"] -= size_of(current) - size_of(replacement)
            return


def _basic_ties(state, world, present_ms, labels):
    """Default summary and the upper bound for optional four-person hints."""
    lines = []
    for i in range(len(present_ms)):
        for j in range(i + 1, len(present_ms)):
            a, b = present_ms[i], present_ms[j]
            ea = SS.edge(state, a, b)
            eb = SS.edge(state, b, a)
            if not ea and not eb:
                continue
            ref = ea or eb
            na, nb = labels[a], labels[b]
            stage_lbl = SS.stage_label(world, ref["stage"])
            t_ab = ea["trust"] if ea else 0
            t_ba = eb["trust"] if eb else 0
            ten = max(ea["tension"] if ea else 0, eb["tension"] if eb else 0)
            reason = (ref["history"][-1]["reason"] if ref.get("history") else "")[:26]
            lines.append(
                "%s↔%s：%s（信任 %+d/%+d，张力 %d%s）"
                % (na, nb, stage_lbl, t_ab, t_ba, ten, ("；%s" % reason) if reason else "")
            )
            if len(lines) >= 3:
                break
        if len(lines) >= 3:
            break

    return lines


def _cross_currents(state, world, *, for_fit=False):
    """Reserve the original hint envelope so changing focus cannot evict facts."""
    player = state["player_id"]
    present_ms = ensemble.onstage(state, fit_world=world)
    if len(present_ms) < 2:
        return []
    labels = _cast_labels(state, present_ms)
    lines = _basic_ties(state, world, present_ms, labels)
    if not for_fit and len(present_ms) == 4:
        _, pairs = ensemble.scene_links(state, world)
        lines = _ranked_ties(state, world, labels, pairs, size_of(lines)) or lines
    # Keep the independent knowledge cue in stable cast order, including
    # when only two of several uninformed people can be named.
    # Secret / leverage asymmetry among onstage cast
    onstage_all = [player] + present_ms
    for lv in SS.active_leverage(state):
        holders_here = {lv["holder"], lv["subject"]} & set(onstage_all)
        if len(holders_here) >= 2:
            unaware = [
                labels[c]
                for c in present_ms
                if c not in (lv["holder"], lv["subject"]) and not SS.knows(state, c, lv["basis_fact_id"])
            ]
            if unaware:
                h_name = "你" if lv["holder"] == player else labels[lv["holder"]]
                s_name = "你" if lv["subject"] == player else labels[lv["subject"]]
                lines.append("暗流知情差：%s拿捏%s的把柄仍在生效，同场的%s尚不知内情" % (h_name, s_name, "、".join(unaware[:2])))
                break
    else:
        for f in FA.of(state).private_truths(player):
            knowers_ms = [c for c in present_ms if SS.knows(state, c, f["id"])]
            unaware_ms = [c for c in present_ms if not SS.knows(state, c, f["id"])]
            if knowers_ms and unaware_ms:
                k_name = labels[knowers_ms[0]]
                u_name = labels[unaware_ms[0]]
                lines.append("秘密知情差：你与%s共知「%s」，同场的%s蒙在鼓里" % (k_name, f["text"][:22], u_name))
                break
    return lines[:4]


def pending_events(state, world, limit=None, *, offset=0):
    pending = [e for e in state["events"].values() if e["state"] == "pending"]
    pending.sort(key=SS.event_order)
    now = CL.to_abs(state["clock"])
    out = []
    for event in pending[offset:offset + limit] if limit is not None else pending:
        item = {
            "id": event["id"],
            "kind": event["kind"],
            "title": event["title"],
            "in_minutes": CL.to_abs(event["due"]) - now,
            "due_label": CL.label(event["due"], world.get("clock_style", "hm")),
        }
        if SS.player_involved(state, event):
            item["involves_player"] = True
        out.append(item)
    return out


def _leverage(state, only_present=False):
    """Active leverage touching someone on stage, then (unless only_present)
    the rest: the brief list is the head of the full one."""
    present = set(state["scene"]["present"])
    facts = FA.of(state)
    out, rest = [], []
    for lv in SS.active_leverage(state):
        item = {"id": lv["id"], "holder": lv["holder"], "subject": lv["subject"], "basis_fact_id": lv["basis_fact_id"]}
        fact = facts.get(lv["basis_fact_id"])
        if fact and fact.get("text"):
            item["basis"] = player_fact_text(fact, state["player_id"], source=facts)
        if lv.get("origin"):
            item["origin"] = lv["origin"]
        if {lv["holder"], lv["subject"]} & present:
            out.append(item)
        elif not only_present:
            rest.append(item)
    return out + rest


def _voice(state, cid):
    value = state["preferences"]["voice"].get(cid)
    if isinstance(value, dict):
        return value.get("voice", "surface")
    return value or "surface"


def _header(state, content, save=None, depth="brief", *, guard=False):
    world = content["world"]
    player = state["player_id"]
    pchar = state["characters"][player]
    scene = state["scene"]
    location = SS.location(world, scene["location_id"])
    present_npcs = [_npc_brief(state, world, cid) for cid in scene["present"] if cid != player]
    nearby = [
        {"id": cid, "name": char["name"], "role": char["public_role"]}
        for cid, char in sorted(state["characters"].items())
        if cid not in scene["present"] and char["status"]["location_id"] == scene["location_id"]
    ][: LIMITS["nearby"]]
    witnesses = _scene_witnesses(state, location)
    scene_block = {
        "id": scene["id"],
        "location_id": scene["location_id"],
        "location": location["name"] if location else scene["location_id"],
        "privacy": location["privacy"] if location else None,
        "visibility": location["visibility"] if location else None,
        "witnesses": witnesses,
        "present": list(scene["present"]),
    }
    exp_cue = None if guard else _exposure_cue(state, location, witnesses, nearby)
    if exp_cue:
        scene_block["exposure_cue"] = exp_cue
    player_block = {
        "name": pchar["name"],
        "title": pchar["title"],
        "age": pchar["age"],
        "gender": pchar["gender"],
        "role": pchar["public_role"],
    }
    if pchar["status"].get("mood"):
        player_block["mood"] = pchar["status"]["mood"]
    if pchar["status"].get("conditions"):
        player_block["conditions"] = [c["text"] for c in pchar["status"]["conditions"]]
    context = {
        "depth": depth,
        "session_id": state["session_id"],
        "revision": state["revision"],
        "turn": state["turn"],
        "mode": state["mode"],
        "clock": _clock(state, world),
        "scene": scene_block,
        "player": player_block,
        "present_npcs": present_npcs,
        "nearby": nearby,
        "recent": [t["summary"] for t in state["memory"]["turns"][-LIMITS["recent"] :]],
        "last_quotes": list(state["memory"]["last_quotes"]),
        "open_action": state["memory"]["open_action"],
        "scene_responses": [{"npc_id": r["npc_id"], "response": r["response"]} for r in scene["responses"][-3:]],
        "safety": {
            "paused": state["safety"]["paused"],
            "boundaries": [b["text"] for b in state["safety"]["boundaries"]],
        },
        "preferences": {
            "inner_view": state["preferences"]["inner_view"],
            "assistant": state["preferences"]["assistant"],
            "offscreen_simulation": state["preferences"]["offscreen_simulation"],
            "person": state["preferences"]["person"],
            "npc_gender_preference": state["preferences"]["npc_gender_preference"],
        },
        "save": save or {"current_slot": None, "turns_since_save": 0},
        "requests": dict(state["requests"], twist_offer=simulation.current_twist_offer(state, world)),
    }
    cross = None if guard else _cross_currents(state, world, for_fit=True)
    if cross:
        context["cross_currents"] = cross
    dir_cues = director.build_cues(state, world, for_fit=True)
    if dir_cues:
        context["director_cue"] = dir_cues
    if guard:
        # These extras are removed before the roster bound. Only the
        # protected prefix of player facts contributes to that bound.
        ranked = _ranked_facts(state, PLAYER_FACTS_FLOORS[1])
        standby = None
    else:
        marked = FA.of(state).milestones(player) if state["turn"] > FA.FLASHBACK_MIN_GAP else None
        fb_cue = FA.flashback_cue(state, world, marked=marked)
        if fb_cue:
            context["flashback_cue"] = fb_cue
        ranked = _ranked_facts(state, max(LIMITS["fact_keys"] * 2, 30), marked)
        standby = opening.standby_previews(state, world)
        context["plot_hooks"] = director.build_plot_hooks(state, world, ranked=ranked, standby=standby)
        f_keys = _active_fact_keys(ranked)
        if f_keys:
            context["fact_keys"] = f_keys
        if state.get("epilogue_plaque"):
            context["epilogue_plaque"] = director.visible_plaque(state["epilogue_plaque"])
    # Style preferences appear only when the player changed them: absent means standard.
    for key in ("pace", "explicitness"):
        if state["preferences"][key] != "standard":
            context["preferences"][key] = state["preferences"][key]
    if state["preferences"].get("smart_pacing"):
        context["preferences"]["smart_pacing"] = True
    return context, ranked, standby


def _brief_fact_floor(visible, ranked, turn):
    """Keep the active pinned prefix and at least one fact when available."""
    if not visible:
        return 0
    pinned = sum(1 for f in visible[:FA.BRIEF_MILESTONE_FLOOR] if f.get("milestone") and not f.get("known_false"))
    # If the pins are all old, keep the next fact too when it brings news
    # from this turn. Both depths still use exactly the same order.
    if (0 < pinned < len(visible) and ranked[pinned]["truth"] and ranked[pinned]["turn"] == turn
            and all(f["turn"] < turn - FA.RECENT_TURNS for f in ranked[:pinned])):
        return pinned + 1
    return max(1, pinned)


def for_reply(state, content, save, depth="full"):
    """Keep a dropped set of directions with this reply, never the session.

    The adapter can use space recovered by sharing fields. Write receipts must
    retain the same candidates for retries, including after later turns.
    """
    project = full if depth == "full" else brief
    if state["turn"] <= 1 or not state["preferences"]["assistant"] or state["safety"]["paused"]:
        return {"context": project(state, content, save)}
    extras = {}
    view = project(state, content, save, deferred=extras)
    return {"context": view, **extras}


def _defer_directions(deferred, view, hooks):
    """Only retain the original director output for an opted-in, playable turn."""
    if (deferred is not None and view["depth"] in ("brief", "full")
            and hooks and hooks != view.get("plot_hooks")):
        deferred["deferred_plot_hooks"] = hooks


def brief(state, content, save=None, *, deferred=None):
    if _exceeds_minimum(state):
        return blocked(state)
    world = content["world"]
    header, ranked, standby = _header(state, content, save, "brief")
    # Keep the shared header intact for a possible upgrade. Copy only the
    # sections changed by brief, and let _fit shorten lists by replacement.
    context = dict(header, safety=dict(header["safety"]))
    # Old plaques carry the same portraits under two names. Keep both in
    # saves and full views, and keep distinct legacy fields even in brief.
    plaque = context.get("epilogue_plaque")
    if plaque and "bonds" in plaque and "characters" in plaque and plaque["characters"] == plaque["bonds"]:
        context["epilogue_plaque"] = {k: v for k, v in plaque.items() if k != "characters"}
    context["due_soon"] = pending_events(state, world, LIMITS["due_soon"])
    context["known_facts"] = player_facts(state, LIMITS["known_facts"], ranked=ranked)
    context["safety"]["leverage"] = _leverage(state, only_present=True)
    chapters = state["memory"]["chapters"]
    if chapters and len(context["recent"]) < LIMITS["recent"]:
        # Right after a chapter closes its turns are archived; the chapter
        # summary keeps the thread until new turn summaries accumulate.
        context["last_chapter"] = chapters[-1]["summary"]
    keep_direction = director.between_acts(state)
    _fit(
        context,
        BRIEF_LIMIT,
        ("fact_keys", "plot_hooks", "known_facts", "due_soon", "nearby", "cross_currents", "director_cue", "scene_responses", "recent", "last_quotes"),
        fact_floor=_brief_fact_floor(context["known_facts"], ranked, state["turn"]),
        cue_floor=int(keep_direction),
    )
    limit = BRIEF_LIMIT - SIZE_FIELD_RESERVE
    if context["size_bytes"] > limit:
        context.pop("size_bytes", None)
        for opt_key in ("fact_keys", "plot_hooks", "flashback_cue", "cross_currents", "director_cue", "epilogue_plaque"):
            if keep_direction and opt_key == "director_cue":
                continue
            if size_of(context) > limit:
                context.pop(opt_key, None)
        if size_of(context) > limit:
            context["scene"] = dict(header["scene"])
            context["scene"].pop("exposure_cue", None)
            context["scene"].pop("visibility", None)
            context["scene"]["witnesses"] = []
        context["present_npcs"] = [dict(npc) for npc in header["present_npcs"]]
        for npc in reversed(context["present_npcs"]):
            if size_of(context) <= limit:
                break
            for key in ("stance", "goal", "line"):
                if size_of(context) > limit:
                    npc.pop(key, None)
        context["size_bytes"] = size_of(context)
        if context["size_bytes"] > limit:
            return _full_from_header(state, content, header, ranked, standby, deferred=deferred)
    # A short list can hide an unrepresentable full schedule. Check both
    # depths from the same header, isolating the sections full may modify.
    check = dict(header, player=dict(header["player"]))
    result = _full_from_header(state, content, check, ranked, standby, guard=True) or context
    _refocus(result, state, world)
    if result["depth"] == "brief":
        for key in ("last_quotes", "recent", "scene_responses"):
            _keep_recent(result, key, header[key])
    _defer_directions(deferred, result, header.get("plot_hooks"))
    return result


def _card(state, world, char, labels, *, guard=False):
    cid = char["id"]
    card = {
        "id": cid,
        "name": char["name"],
        "call": char.get("call"),
        "age": char["age"],
        "gender": char["gender"],
        "tier": char["tier"],
        "role": char["public_role"],
        "adult_context": char["adult_context"],
        "location_id": char["status"]["location_id"],
        "present": cid in state["scene"]["present"],
        "can_act": SS.can_act(state, cid),
        "voice": _voice(state, cid),
    }
    if guard:
        _add_player_link(card, state, world)
        roster = _roster_line(card)
        if not card["present"]:
            return roster
        # At the core step every present card is either a roster line
        # or the one remaining core. Count both sets of fields for each
        # person, using the longer "roster" label, without ranking them.
        for key in ("decision", "intimacy", "situation"):
            if char.get(key):
                card[key] = char[key]
        return {**_card_core(card), **roster}
    for key in ("appearance", "voices"):
        if char.get(key):
            card[key] = char[key]
    if char.get("identity"):
        card["identity"] = char["identity"]
    if char.get("situation"):
        card["situation"] = char["situation"]
    if char.get("decision"):
        d = char["decision"]
        card["decision"] = {
            k: d[k]
            for k in ("core_value", "current_goal", "pressure_responses", "withdrawal", "relationship_stance", "contrast", "prefers", "avoids", "never")
            if k in d
        }
    if char.get("intimacy"):
        card["intimacy"] = char["intimacy"]
    if char.get("iconic_quotes"):
        # Older saves inferred a speaker from seating order. Check the attribution
        # without rewriting the saved card, its history or the original receipts.
        attributed = [q for q in char["iconic_quotes"] if quote_speaker(labels, q) == cid]
        if attributed:
            card["iconic_quotes"] = attributed
    _add_player_link(card, state, world)
    return card


def _add_player_link(card, state, world):
    edge = SS.edge(state, card["id"], state["player_id"])
    if edge:
        card["to_player"] = {"trust": edge["trust"], "tension": edge["tension"], "stage": SS.stage_label(world, edge["stage"])}


def full(state, content, save=None, *, deferred=None):
    if _exceeds_minimum(state):
        return blocked(state)
    context, ranked, standby = _header(state, content, save, "full")
    return _full_from_header(state, content, context, ranked, standby, deferred=deferred)


def full_blocker(state, content, save=None):
    """Return the recovery notice, or None. Never expose a partial view."""
    if _exceeds_minimum(state):
        return blocked(state)
    context, ranked, standby = _header(state, content, save, "full", guard=True)
    return _full_from_header(state, content, context, ranked, standby, guard=True)


def _scene_ideas(state, world, hooks, events):
    """Local material first. A suggested change of scene never moves anyone."""
    if state["safety"]["paused"] or director.free_text_boundary(state) or director.just_refused(state):
        return []
    if any(e.get("involves_player") and ST.DUE_OUTCOME.get(e["kind"]) == "expired"
           and 0 < e["in_minutes"] <= ST.DEFAULT_ADVANCE_MINUTES for e in events):
        # A pending choice may vanish on the very next ordinary action.
        return []
    blocked = opening.blocked_tags(state)
    locations = director.available_locations(state, world, blocked)
    here = locations.get(state["scene"]["location_id"])
    if not here:
        return []
    # Only people already present can appear in a first beat. In particular a
    # standby preview is not an entrance and must not bind an absent character.
    scopes = {cid: binding(state["characters"][cid]) for cid in state["scene"]["present"]
              if cid == state["player_id"] or not director.passive(state["characters"][cid])}
    scopes["player"] = scopes[state["player_id"]]
    now = state["clock"]["minute"]
    candidates = []
    local_count = 0
    current_local = False
    for a in world["daily_activities"]:
        if (a["id"] == state["opening"].get("activity_id") or not a.get("beats")
                or not worldpack.daily_partner_present(a, scopes)
                or not blocked.isdisjoint(a.get("tags") or ())):
            continue
        local = here["id"] in a["location_ids"]
        if local:
            place = here
        else:
            exits = (locations[k] for k in here["exits"] if k in locations and k in a["location_ids"])
            place = max(exits, key=lambda loc: loc["privacy"] == "private", default=None)
            if not place:
                continue
        beat = a["beats"][0]
        if any(scope not in scopes for scope, _ in placeholders(beat)):
            continue
        # An opening time is a reference for staging, not a new scheduled event.
        start = a.get("start_minute")
        if start is None:
            start = world["clock_start"]["minute"]
        later = (now - start) % ST.MINUTES_PER_DAY >= a["duration_minutes"]
        label = "本地" if local else "转去%s后" % place["name"]
        if later:
            label += "·另择时段 %s" % CL.hm(start)
        if local:
            local_count += 1
            current_local |= not later
        key = (not local, later, place["privacy"] != "private", (start - now) % ST.MINUTES_PER_DAY, a["id"])
        candidates.append((key, "%s·%s：%s" % (label, a["title"], render(beat, scopes))))

    candidates.sort()
    ideas = [line for _, line in candidates]
    if not current_local and local_count < 6 and not state["memory"]["open_action"]:
        # No local beat fits this moment. Offer an actual alternative on site.
        actions = here["affordances"]
        first = hooks[0] if hooks else ""
        quoted = first.partition("「")[2].partition("」")[0] if first.startswith(("① 从「", "① 顺着「", "① 看看「")) else ""
        # Prefer an exact match. A shorter action can itself be a substring
        # of another action. A shared fragment is conclusive only if unique.
        used = quoted
        if quoted and quoted not in actions:
            sources = [a for a in actions if quoted in a]
            if len(sources) == 1:
                used = sources[0]
        other = next((a for a in actions if a != used), None)
        if other:
            ideas.insert(0, "本地可选·" + other)
    return ideas[:6]


def _full_from_header(state, content, context, ranked, standby, *, guard=False, deferred=None):
    context["depth"] = "full"
    world = content["world"]
    player = state["player_id"]
    pchar = state["characters"][player]
    context["player"].update(
        {
            "social_position": pchar.get("social_position"),
            "baseline": pchar.get("baseline"),
            "resources": pchar.get("resources"),
            "reputation": pchar.get("reputation"),
            "risks": pchar.get("risks"),
            "background": pchar.get("background"),
        }
    )
    context["world"] = {
        "title": world["title"],
        "era": world["era"],
        "region": world["region"],
        "premise": world["premise"],
        "tone": world["tone"],
        "style_hint": world["style_hint"],
        "rules": [r["text"] for r in world["rules"]],
        "customs": list(world["customs"]),
        "channels": [{"id": ch["id"], "text": ch["text"], "fidelity": ch["fidelity"]} for ch in world.get("channels", [])],
    }
    if world.get("stage_labels"):
        context["world"]["stage_labels"] = world["stage_labels"]
    context["locations"] = [
        {"id": loc["id"], "name": loc["name"], "privacy": loc["privacy"], "detail": loc["detail"], "affordances": loc["affordances"], "exits": loc["exits"]}
        for loc in world["locations"]
    ]
    majors = [c for c in state["characters"].values() if c["id"] != player and c["tier"] in ("major", "supporting")]
    majors.sort(key=lambda c: (c["id"] not in state["scene"]["present"], c["id"]))
    labels = speaker_labels(state["characters"]) if not guard and any(c.get("iconic_quotes") for c in majors) else {}
    context["characters"] = [_card(state, world, c, labels, guard=guard) for c in majors]
    if standby and not guard:
        context["standby_cast"] = [
            {"id": sid, "name": p["name"], "age": p["age"], "gender": p["gender"], "role": p["public_role"], "location_id": p["location_id"]}
            for sid, p in sorted(standby.items())
        ]
    context["background"] = [
        {"id": c["id"], "name": c["name"], "role": c["public_role"], "line": c.get("line"), "location_id": c["status"]["location_id"]}
        for c in sorted(state["characters"].values(), key=lambda c: c["id"])
        if c["tier"] == "background"
    ]
    relevant = {player} | {c["id"] for c in majors}
    # At the npc_edges step only player links remain. Count even those
    # already dropped by edges_elsewhere, and their full recent history.
    edges = state["relationships"]
    context["relationships"] = [
        {
            "from": e["from"],
            "to": e["to"],
            "trust": e["trust"],
            "tension": e["tension"],
            "stage": SS.stage_label(world, e["stage"]),
            "recent": [h["reason"] for h in e["history"][-2:]],
        }
        for key, e in (edges.items() if guard else sorted(edges.items()))
        if e["from"] in relevant and e["to"] in relevant and (not guard or player in (e["from"], e["to"]))
    ]
    # The brief lists (known_facts, due_soon, safety.leverage, last_chapter)
    # are never added to _header, so full builds only the full lists once.
    limit = PLAYER_FACTS_FLOORS[1] if guard else 30
    context["player_facts"] = player_facts(state, limit, ranked=ranked)
    context["events"] = pending_events(state, world)
    if not guard and world.get("daily_activities"):
        context["world"]["scene_ideas"] = _scene_ideas(state, world, context.get("plot_hooks"), context["events"])
    context["leverage_all"] = _leverage(state)
    if state.get("pressure"):
        context["pressure"] = state["pressure"]
    context["chapters"] = [c["summary"] for c in state["memory"]["chapters"][-3:]]
    if not guard and state["memory"].get("recent_micro_beats"):
        context["recent_micro_beats"] = list(state["memory"]["recent_micro_beats"])
    if state["memory"].get("prologue"):
        context["prologue"] = state["memory"]["prologue"]
    if state["requests"].get("prologue"):
        context["prologue_merge"] = simulation.prologue_source(state)
    context["tags"] = [t["id"] for t in content["tags"]]
    pools = world["name_pools"]
    used = {c.get("family") for c in state["characters"].values()}
    context["name_pool"] = {
        "family_unused": [f for f in pools["family"] if f not in used][:12],
        "given_female": pools["given_female"][:12],
        "given_male": pools["given_male"][:12],
        "given_neutral": pools["given_neutral"][:8],
    }
    if pools.get("order") == "given_first":
        context["name_pool"]["order"] = "名在前、姓在后，中间用“·”"
    if guard:
        if _fits_with_roster(context):
            return None
        # Near the limit, decide using exactly the normal full view.
        check = full(state, content, context.get("save"))
        return check if check["depth"] == "blocked" else None
    hooks = context.get("plot_hooks")
    _fit_full(context, state)
    _refocus(context, state, world)
    beats = state["memory"].get("recent_micro_beats")
    if (context["depth"] == "full" and beats and beats[-1]["turn"] == state["turn"]
            and context.get("open_action") and beats[-1]["open_action"] == context["open_action"]):
        _keep_recent(context, "recent_micro_beats", beats)
    _defer_directions(deferred, context, hooks)
    return context


def fit_opening_names(view, excess):
    """Reclaim only spare name suggestions for a large new-game envelope.

    Keep the first choice in every nonempty list. Never change the normal
    full view, the world's pool or a name already used by a character.
    """
    pool = dict(view["name_pool"])
    saved = 0
    while saved < excess:
        key = max(NAME_POOL_FLOOR, key=lambda k: len(pool[k]))
        names = pool[key]
        if len(names) < 2:
            return view  # Removing all spare names would still not help.
        saved += size_of(names[-1]) + 1  # entry and its preceding comma
        pool[key] = names[:-1]
    return dict(view, name_pool=pool, size_bytes=view["size_bytes"] - saved)


def _short_opening_help(data, first_game_tip):
    """Offer shorter built-in instructions without touching the stored receipt."""
    card = data["opening"]
    shorter = dict(card)
    if card.get("tip") == first_game_tip:
        shorter["tip"] = "可说“怎么玩”或“自定义世界”。"
    tension = card.get("tension", {})
    notes = tension.get("narrator_only", {})
    if notes.get("guidance") == opening.NARRATOR_GUIDANCE:
        guidance = "按各人所知试探，勿照抄、泄密或替玩家作主。"
        if card.get("mode") == "daily":
            guidance += "日常无倒计时。"
        shorter["tension"] = dict(tension, narrator_only=dict(notes, guidance=guidance))
    yield "opening", shorter

    # Cached openings can still carry longer prose from an earlier version.
    # Fill known protocol fields and shorten only exact sample placeholders.
    # The operation list, choices, actor IDs and authored text stay intact.
    if not all(key in data for key in ("commit_template", "next_request_id", "revision")):
        return
    hints = {
        "<上一次返回的 next_request_id>": data["next_request_id"],
        "<上一次返回的 revision>": data["revision"],
        "<玩家原话>": "<原话>",
        "<回应≤80字，surface另填true_intent>": "<≤80字，surface填true_intent>",
        "<NPC自主行动>": "<自主行动>",
        "<小写点分键，如 clue.letter>": "<小写点分键>",
        "<-2..2整数，不变删本条>": "<-2..2整数，0删>",
        "<停在哪个未决动作>": "<未决动作>",
        "<最后一句或未完动作>": "<末句或动作>",
        "<重要原话≤80字，无则删>": "<原话≤80字，可删>",
        "<姓名：原话≤80字，可删>": "<姓名：原话≤80字>",
    }

    def compact(value):
        if isinstance(value, dict):
            return {k: compact(v) for k, v in value.items()}
        if isinstance(value, list):
            return [compact(v) for v in value]
        return hints.get(value, value)

    yield "commit_template", compact(data["commit_template"])


def fit_opening(data, excess, first_game_tip):
    """Return only the changes needed to fit the full new-game envelope."""
    view = data["context"]
    compact = fit_opening_names(view, excess)
    if compact is not view:
        return dict(context=compact, context_bytes=total_bytes(compact))
    limit = total_bytes(view) - excess
    changes = {}
    for key, replacement in _short_opening_help(data, first_game_tip):
        saved = size_of(data[key]) - size_of(replacement)
        if saved <= 0:
            continue
        changes[key] = replacement
        excess -= saved
        if excess <= 0:
            return changes
        compact = fit_opening_names(view, excess)
        if compact is not view:
            return dict(changes, context=compact, context_bytes=total_bytes(compact))
    # Only a still-oversized all-star opening needs a shared representation.
    # Count it against the original envelope, not the shortened help above.
    from .opening_packet import alternatives

    shared = None
    for smaller in alternatives(view, data["opening"]):
        shared = dict(smaller, size_bytes=size_of(smaller))
        if total_bytes(shared) <= limit:
            return dict(context=shared, context_bytes=total_bytes(shared))
    if shared is not None:
        compact = fit_opening_names(shared, total_bytes(shared) - limit)
        if compact is not shared:
            return dict(context=compact, context_bytes=total_bytes(compact))
    # Never truncate arbitrary authored content or report a failed creation
    # for a session which has already been committed.
    return {}


# -- commit template -----------------------------------------------------------


def commit_template(state):
    """A commit-turn input to fill in, returned when a session starts (new
    game, load, import): the session filled in, the person on stage first,
    and the operations most turns need, so the first turn needs no reading
    of operations.md. Angle brackets mark what to write; "a|b" means pick
    one. It sits beside the context and does not count toward its budget."""
    player = state["player_id"]
    present = [cid for cid in state["scene"]["present"] if cid != player]
    npc = present[0] if present else "<npc_id>"
    return _template(
        state,
        {
            # The sample acts on an NPC, so keep "attempt" as the first choice.
            "action_mode": "|".join(sorted(ST.ACTION_MODES, key=lambda mode: mode != "attempt")),
            "player_input": "<玩家原话>",
            "player_authorized": False,
            "acts_on": [npc],
            "operations": [
                {"op": "npc_response", "npc_id": npc, "response": "refuse|negotiate|partial|surface|genuine", "note": "<回应≤80字，surface另填true_intent>"},
                {"op": "npc_action", "npc_id": npc, "action": "<NPC自主行动>"},
                {"op": "add_fact", "key": "<小写点分键，如 clue.letter>", "text": "<新线索>", "visibility": "public", "origin": "observed"},
                {"op": "relationship", "from": npc, "to": player, "trust_delta": "<-2..2整数，不变删本条>", "reason": "<缘由>"},
            ],
        },
    )


def skip_template(state, spec, preview):
    """The commit for a fast-forward, returned as skip_template beside
    get-context's preview: the time skip as previewed first, then one
    offscreen beat for each NPC the preview requires. A continue turn: the
    player only asked for time to pass."""
    player = state["player_id"]
    operations = [dict({"op": "advance_time"}, **spec)]
    for beat in preview["required_beats"]:
        cid = beat["npc_id"]
        operations.append(
            {
                "op": "offscreen_beat",
                "npc_id": cid,
                "summary": "<这段离屏一句话，≤120 字>",
                "operations": [{"op": "npc_action", "npc_id": cid, "action": "<按该角色的 goal 与 knows 写行动>"}],
            }
        )
    present = [cid for cid in state["scene"]["present"] if cid != player]
    if present:
        operations.append({"op": "npc_action", "npc_id": present[0], "action": "<在场的人这段时间后在做什么；用不上就删掉>"})
    return _template(state, {"action_mode": "continue", "player_input": "<玩家原话>", "acts_on": [], "operations": operations})


def _template(state, body):
    """A record (DATA_CONTRACTS 6.3) holding one turn: the model copies the
    turn once for each turn it has kept back."""
    turn = dict(body)
    turn["content_tags"] = []
    turn["summary"] = "<第三人称摘要>"
    turn["open_action"] = "<最后一句或未完动作>"
    turn["quotes"] = ["<姓名：原话≤80字，可删>"]
    # what the engine asks of the first turn of the next record (the requests
    # a time skip raises come with the context the skip returns)
    if state["requests"].get("chapter_summary"):
        # the chapter closes where the request came, not where the model
        # gets round to writing it
        turn["chapter_summary"] = "<第 %d–%d 回合的第三人称摘要，不含后续事件，≤300 字>" % (chapter_start(state), state["turn"])
    if state["requests"].get("prologue"):
        turn["prologue"] = "<完整上下文 prologue_merge 合并成的前情，≤300 字>"
    return {
        "session_id": state["session_id"],
        "request_id": "<上一次返回的 next_request_id>",
        "expected_revision": "<上一次返回的 revision>",
        "encoding_check": "汉字",
        "turns": [turn],
    }


# -- full-context budget -------------------------------------------------------

CARD_SUMMARY_KEYS = ("id", "name", "call", "age", "gender", "tier", "role", "adult_context", "location_id", "present", "can_act", "voice", "to_player")
ROSTER_KEYS = ("id", "name", "tier", "role", "adult_context", "location_id", "present", "to_player")
ROSTER_PRESENT_KEYS = ("age", "gender", "can_act", "voice")
ROSTER_CLIP = 24
NAME_POOL_FLOOR = {"family_unused": 6, "given_female": 4, "given_male": 4, "given_neutral": 3}
PLAYER_FACTS_FLOORS = (16, 8)
CUSTOMS_FLOOR = 2


def _card_summary(card):
    """An absent NPC: who, where, how they stand with the player, what they
    want and will never do, and their boundaries."""
    out = {k: card[k] for k in CARD_SUMMARY_KEYS if k in card}
    decision = {k: v for k, v in (card.get("decision") or {}).items() if k in ("core_value", "current_goal", "relationship_stance", "withdrawal", "never")}
    if decision:
        out["decision"] = decision
    intimacy = {k: v for k, v in (card.get("intimacy") or {}).items() if k in ("boundaries", "preconditions")}
    if intimacy:
        out["intimacy"] = intimacy
    out["detail"] = "summary"
    return out


def _card_compact(card):
    """A present NPC under budget pressure: keeps appearance and voices, plus
    decision with pressure responses, situation, intimacy numbers and boundaries."""
    out = dict(card)
    if "identity" in out:
        out["identity"] = {k: v for k, v in out["identity"].items() if k in ("authority", "resources", "exposure_risk", "hidden_mismatch")}
    if "decision" in out:
        out["decision"] = {k: v for k, v in out["decision"].items() if k not in ("prefers", "avoids", "contrast", "withdrawal")}
    if "intimacy" in out:
        out["intimacy"] = {k: v for k, v in out["intimacy"].items() if k not in ("dislikes", "attraction_sources")}
    out["detail"] = "compact"
    return out


def _card_core(card):
    """A person on stage in the tightest budget: a summary card plus pressure
    responses, what they will never do, boundaries and the present situation."""
    if card.get("detail") == "roster":
        return card
    out = _card_summary(card)
    decision = card.get("decision") or {}
    if "pressure_responses" in decision:
        out.setdefault("decision", {})["pressure_responses"] = decision["pressure_responses"]
    situation = card.get("situation") or {}
    if situation.get("trigger"):
        out["situation"] = {"trigger": situation["trigger"]}
    out["detail"] = "core"
    return out


def _roster_line(card):
    keys = ROSTER_KEYS + (ROSTER_PRESENT_KEYS if card.get("present") else ())
    return dict({k: card[k] for k in keys if k in card}, detail="roster")


def _roster_clipped(card):
    """The last resort for a crowd of long cards: a roster line whose role and
    adult context are cut to their opening words."""
    if card.get("detail") not in ("roster", "core"):
        return card
    out = _roster_line(card)
    for key in ("role", "adult_context"):
        if isinstance(out.get(key), str) and len(out[key]) > ROSTER_CLIP:
            out[key] = out[key][:ROSTER_CLIP] + "…"
    return out


def _card_order(context, state, present):
    """Cards to shrink, least relevant first: anyone who has not just
    responded in this scene, supporting before major, those no pending event
    involves, then the weakest tie to the player."""
    in_events = set()
    for event in state["events"].values():
        if event["state"] == "pending":
            in_events.update(event["participants"])
    responded = {r["npc_id"] for r in state["scene"]["responses"][-3:]}

    def key(card):
        tie = card.get("to_player") or {}
        return (
            card["id"] in responded,
            card["tier"] == "major",
            card["id"] in in_events,
            abs(tie.get("trust", 0)) + tie.get("tension", 0),
            card["id"],
        )

    return [c["id"] for c in sorted(context["characters"], key=key) if bool(c.get("present")) == present]


def _full_steps(context, state):
    """Apply one step per iteration, yielding bytes saved by the affected fields.

    The large constant sections (all safety text, deadlines and the merge
    source) need not be serialized for every card or list item removed.
    """
    here = state["scene"]["location_id"]
    nearby = set()
    for loc in context["locations"]:
        if loc["id"] == here:
            nearby = set(loc.get("exits", []))

    def change(step, *keys):
        def measure():
            # Each top-level member has an ASCII name, quotes, colon and comma.
            return sum(len(k) + 4 + size_of(context[k]) for k in keys if k in context)
        before = measure()
        step()
        return before - measure()

    def pop_to(key, floor, holder=None):
        target = context if holder is None else context[holder]
        items = target.get(key)
        while isinstance(items, list) and len(items) > floor:
            yield size_of(items.pop()) + bool(items)

    def background_lines():
        for item in context["background"]:
            if item.get("location_id") != here:
                item.pop("line", None)

    def background_elsewhere():
        context["background"] = [b for b in context["background"] if b.get("location_id") == here]

    def far_locations(keep):
        def step():
            for loc in context["locations"]:
                if loc["id"] not in keep:
                    loc.pop("detail", None)
                    loc.pop("affordances", None)
        return step

    def one_reason():
        for edge in context["relationships"]:
            edge["recent"] = edge["recent"][-1:]

    def drop_nearby():
        # Who is next door is also in characters and background (location_id)
        # and in the locations' exits.
        context.pop("nearby", None)

    def background_sample_lines():
        for item in context["background"]:
            item.pop("line", None)

    def reasons_offstage():
        onstage = set(state["scene"]["present"])
        for edge in context["relationships"]:
            if not ({edge["from"], edge["to"]} & (onstage - {state["player_id"]})):
                edge.pop("recent", None)

    def present_npcs_carded():
        # Everyone on stage with a card already has name, role, voice, stance
        # and standing with the player there; the brief line keeps what the
        # card lacks (mood, conditions).
        carded = {c["id"] for c in context["characters"]}
        context["present_npcs"] = [
            {k: v for k, v in npc.items() if k in ("id", "mood", "conditions")} if npc["id"] in carded else npc
            for npc in context["present_npcs"]
        ]

    def leverage_offstage():
        # Who holds whom stays; what it rests on matters once one of them is here.
        onstage = set(state["scene"]["present"])
        for lv in context["leverage_all"]:
            if not ({lv["holder"], lv["subject"]} & onstage):
                lv.pop("basis_fact_id", None)
                lv.pop("basis", None)
                lv.pop("origin", None)

    def leverage_cut():
        onstage = set(state["scene"]["present"])
        items = context["leverage_all"]
        cut = 0
        note_size = 0
        while items and not ({items[-1]["holder"], items[-1]["subject"]} & onstage):
            saved = size_of(items.pop()) + bool(items)
            cut += 1
            context["leverage_omitted"] = {"count": cut, "hint": "另有 %d 条不涉及在场者的生效把柄没列出；需要时用 status（level: debug）看 state.leverage" % cut}
            previous = note_size
            note_size = len(',"leverage_omitted":') + size_of(context["leverage_omitted"])
            yield saved + previous - note_size

    def leverage_onstage_compact():
        for lv in reversed(context["leverage_all"]):
            if isinstance(lv.get("basis"), str) and len(lv["basis"]) > ROSTER_CLIP:
                before = size_of(lv["basis"])
                lv["basis"] = lv["basis"][:ROSTER_CLIP] + "…"
                yield before - size_of(lv["basis"])

    def npc_edges():
        player = state["player_id"]
        context["relationships"] = [e for e in context["relationships"] if player in (e["from"], e["to"])]

    def edges_elsewhere():
        onstage = set(state["scene"]["present"])
        context["relationships"] = [e for e in context["relationships"] if e["from"] in onstage or e["to"] in onstage]

    def older_chapters():
        context["chapters"] = context["chapters"][-1:]

    def small_name_pool():
        pool = context["name_pool"]
        for key, floor in NAME_POOL_FLOOR.items():
            pool[key] = pool[key][:floor]

    indexes = {card["id"]: i for i, card in enumerate(context["characters"])}

    def shrink_cards(ids, shrink):
        for cid in ids:
            i = indexes[cid]
            old = context["characters"][i]
            new = shrink(old)
            context["characters"][i] = new
            yield size_of(old) - size_of(new)

    def drop_standby_and_ideas():
        context.get("world", {}).pop("scene_ideas", None)
        context.pop("standby_cast", None)

    def trim_director_extras():
        context.pop("fact_keys", None)
        context.pop("plot_hooks", None)
        context.pop("flashback_cue", None)
        context.pop("epilogue_plaque", None)

    def drop_micro_beats_and_cues():
        context.pop("recent_micro_beats", None)
        context.pop("cross_currents", None)
        if isinstance(context.get("director_cue"), list) and len(context["director_cue"]) > 1:
            context["director_cue"] = context["director_cue"][:1]
        context.get("scene", {}).pop("exposure_cue", None)

    # Far from the scene.
    yield from pop_to("scene_ideas", 2, holder="world")
    yield from pop_to("recent_micro_beats", 4)
    yield from pop_to("fact_keys", 6)
    yield change(background_lines, "background")
    yield change(far_locations({here} | nearby), "locations")
    yield change(drop_standby_and_ideas, "world", "standby_cast")
    yield change(trim_director_extras, "fact_keys", "plot_hooks", "flashback_cue", "epilogue_plaque")
    away = _card_order(context, state, False)
    yield from shrink_cards(away, _card_summary)
    yield change(background_elsewhere, "background")
    yield change(one_reason, "relationships")
    yield from pop_to("player_facts", PLAYER_FACTS_FLOORS[0])
    yield change(older_chapters, "chapters")
    yield change(drop_micro_beats_and_cues, "recent_micro_beats", "cross_currents", "director_cue", "scene")
    yield change(small_name_pool, "name_pool")
    yield from pop_to("customs", CUSTOMS_FLOOR, holder="world")
    yield from pop_to("player_facts", PLAYER_FACTS_FLOORS[1])
    yield change(far_locations({here}), "locations")
    # Absent people shrink to a roster line, then what the cards on stage
    # can do without goes: edges between absent people, nearby places,
    # sample lines, edges between NPCs, reasons off stage. Only then do the
    # people on stage lose flavour.
    yield from shrink_cards(away, _roster_line)
    yield change(edges_elsewhere, "relationships")
    yield change(drop_nearby, "nearby")
    yield change(background_sample_lines, "background")
    yield change(npc_edges, "relationships")
    yield change(reasons_offstage, "relationships")
    yield change(leverage_offstage, "leverage_all")
    yield change(present_npcs_carded, "present_npcs")
    present = _card_order(context, state, True)
    yield from shrink_cards(present, _card_compact)
    # A crowded scene: everyone on stage but the most relevant person keeps
    # a summary, then a roster line.
    crowd = present[:-1]
    for shrink in (_card_summary, _roster_line):
        yield from shrink_cards(crowd, shrink)
    # Still too big (long world texts and many important people): the remaining
    # person on stage drops to a core card — decision with pressure responses,
    # boundaries, and their stance and mood.
    yield from shrink_cards(present, _card_core)
    # A crowd of long cards in a world of long texts: roster lines keep only
    # the opening words of role and adult context, absent people first; the
    # most relevant person on stage keeps a core card.
    yield from shrink_cards(away, _roster_clipped)
    yield from shrink_cards(crowd, _roster_clipped)
    # A game that piled up leverage: what touches no one on stage is cut from
    # the end, and the cut is counted (status lists it all). Whatever touches
    # someone on stage always stays.
    yield from leverage_cut()
    yield from leverage_onstage_compact()


def _trim_list(items, floor, size, limit):
    """Remove a suffix, accounting for each UTF-8 value and its comma."""
    while len(items) > floor and size > limit:
        size -= size_of(items.pop()) + bool(items)
    return size


def _fit_event_titles(context, keep, limit):
    """Keep the longest prefix that fits, counting the lookup hint as well."""
    original = size_of(context)
    if original <= limit:
        return True
    events = context["events"]
    note = {"count": 0, "hint": "较远待办的完整标题用 status（level: events）按到期顺序分页查阅"}
    overhead = len(',"event_titles_omitted":') + size_of(note) - 1  # count's digits vary
    size = original + overhead
    count = 0
    for item in reversed(events[keep:]):
        count += 1
        size -= len(',"title":') + size_of(item["title"])
        if size + len(str(count)) <= limit:
            break
    fits = size + len(str(count)) <= limit
    if fits:
        for item in events[-count:]:
            del item["title"]
        context["event_titles_omitted"] = dict(note, count=count)
    return fits


def _compact_full(context, state):
    """Last resorts for many concurrent deadlines and long custom boundaries.

    Work only on projected objects. The state, including the merge source,
    must survive this projection unchanged.
    """
    limit = FULL_LIMIT - len(',"size_bytes":') - len(str(FULL_LIMIT))
    if "prologue_merge" in context:
        context.pop("prologue", None)  # already present as prologue_merge.previous
    for card in context["characters"]:
        card.pop("to_player", None)  # repeated in relationships
    # The first cue may be the only remaining way to find a deferred act.
    keep_direction = director.between_acts(state)
    if not keep_direction:
        context.pop("director_cue", None)
    events = context["events"]
    for item in events[LIMITS["due_soon"]:]:
        item.pop("due_label", None)  # still exact via clock and in_minutes
    if size_of(context) <= limit:
        return

    for item in context["leverage_all"]:
        item.pop("origin", None)
    for key in ("channels", "stage_labels", "customs", "style_hint", "tone"):
        context["world"].pop(key, None)
    for loc in context["locations"]:
        loc.pop("detail", None)
        loc.pop("affordances", None)
        if loc["id"] != state["scene"]["location_id"]:
            loc.pop("exits", None)
    # Preserve the nearest titles. Every entry keeps its id, exact deadline,
    # kind and player involvement. Only the projected list loses detail.
    if _fit_event_titles(context, LIMITS["due_soon"], limit):
        return

    for item in context["leverage_all"]:
        item.pop("basis", None)  # holder, subject and basis_fact_id stay
    for key in ("baseline", "background", "reputation", "resources", "risks", "social_position"):
        context["player"].pop(key, None)
    context["world"].pop("premise", None)
    context["scene"]["witnesses"] = [{"id": w["id"]} for w in context["scene"]["witnesses"]]
    if _fit_event_titles(context, LIMITS["due_soon"], limit):
        return

    # Keep the protected milestone prefix plus the first fresh fact.
    facts = context["player_facts"]
    _trim_list(facts, FA.BRIEF_MILESTONE_FLOOR + 1, size_of(context), limit)
    if size_of(context) <= limit:
        return
    if "pressure" in context:
        context["pressure"] = {k: v for k, v in context["pressure"].items() if k in ("id", "title", "objective", "choice")}
    for edge in context["relationships"]:
        if not edge.get("recent"):
            edge.pop("recent", None)
    for item in context["locations"]:
        if item["id"] != state["scene"]["location_id"]:
            item.pop("privacy", None)
    if _fit_event_titles(context, 1, limit):
        return

    # Even the nearest event remains readable. In a very large crowd
    # shorten roster descriptions, with explicit ages for absent adults.
    for event in events[1:]:
        event.pop("due_label", None)
    for card in context["characters"]:
        if card.get("detail") != "roster":
            continue
        card["age"] = state["characters"][card["id"]]["age"]
        for key in ("role", "adult_context"):
            if len(card[key]) > 12:
                card[key] = card[key][:12] + "…"
    if not _fit_event_titles(context, 1, limit) and keep_direction:
        # A hint must never make otherwise playable mandatory data block.
        context.pop("director_cue", None)
        _fit_event_titles(context, 1, limit)


def _fits_with_roster(context):
    """Conservative byte bound after _card_core in _full_steps, for guards only.

    Count roster lines for absent cards, both possible shapes for present
    ones, the second fact floor and player links only. The optional header
    fields below are gone by then. Count original bytes for all other cuts,
    including all events, leverage, boundaries, rules and merge sources.
    When this overestimate cannot establish a fit, use full() unchanged.
    """
    for key in ("fact_keys", "plot_hooks", "flashback_cue", "epilogue_plaque", "cross_currents", "nearby"):
        context.pop(key, None)
    return size_of(context) <= FULL_LIMIT - SIZE_FIELD_RESERVE


def _refill_full(context, room, hooks, ideas, standby):
    """Use spare bytes only for hints already allowed in this projection."""
    world = context["world"]
    initial = room
    for owner, key, value in ((context, "plot_hooks", hooks),
                              (world, "scene_ideas", ideas[:1]),
                              (context, "standby_cast", standby)):
        if not value or key in owner:
            continue
        # Both objects already contain other members. Replace the braces
        # of a single-member object with one leading comma.
        cost = size_of({key: value}) - 1
        if cost <= room:
            owner[key] = value
            room -= cost
    kept = world.get("scene_ideas")
    if kept:
        for idea in ideas[len(kept):]:
            cost = 1 + size_of(idea)
            if cost > room:
                break
            kept.append(idea)
            room -= cost
    return room < initial


def _keep_recent(view, key, source):
    """Fit a chronological suffix without displacing facts, cues or people.

    The general fit sizes lists from the front. Keep its byte allocation
    for full views, which also travel with a template and sometimes a
    resume. Brief views may use the room left after all other fields fit.
    """
    kept = view.get(key)
    if kept is None or len(kept) == len(source):
        return
    old_size = room = size_of(kept)
    if view["depth"] == "brief":
        room += BRIEF_LIMIT - SIZE_FIELD_RESERVE - view["size_bytes"]
    used = 2  # list brackets
    tail = []
    for item in reversed(source):
        cost = size_of(item) + bool(tail)
        if used + cost > room:
            break
        used += cost
        tail.append(item)
    # An earlier answer alone could contradict the actual last reply.
    # The current stop and the full save's excerpts remain intact.
    view[key] = tail[::-1]
    view["size_bytes"] += used - old_size


def _fit_full(context, state):
    size = size_of(context)
    limit = FULL_LIMIT - SIZE_FIELD_RESERVE
    if size > limit:
        # The first turn also travels with the opening and a commit template.
        # Keep its projection unchanged, including on a retry or a fresh read.
        refill = state["turn"] > 1
        if refill:
            # _full_steps shortens the idea list in place, but drops each
            # of the other two groups whole. Never rerun the director here.
            hooks = context.get("plot_hooks")
            ideas = context["world"].get("scene_ideas", [])[:]
            standby = context.get("standby_cast")
        for saved in _full_steps(context, state):
            size -= saved
            if size <= limit:
                break
        size = size_of(context)
        if size > limit:
            _compact_full(context, state)
            size = size_of(context)
        if refill and size < limit and _refill_full(context, limit - size, hooks, ideas, standby):
            # Independently check the final result at the serialization boundary.
            size = size_of(context)
    context["size_bytes"] = size
    if total_bytes(context) > FULL_LIMIT:
        context.clear()
        context.update(blocked(state))


def _fit(context, limit, order, *, fact_floor=0, cue_floor=0):
    """Trim lists in the given order until the context fits."""
    limit -= SIZE_FIELD_RESERVE
    size = size_of(context)
    for key in order:
        if size <= limit:
            break
        items = context.get(key)
        if isinstance(items, list) and items:
            floor = fact_floor if key == "known_facts" else int(key == "due_soon")
            if key == "director_cue":
                floor = cue_floor
            context[key] = list(items)
            size = _trim_list(context[key], floor, size, limit)
    context["size_bytes"] = size
