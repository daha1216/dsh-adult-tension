"""Runtime narrative rhythm and psychological director.

Pure helpers over (state, world) with zero I/O or non-deterministic imports:
- Anti-puppet & anti-slop cues when high self-control or low-trust characters
  are under leverage, pressure, or intimacy;
- Shame hysteresis (2-3 turns of post-intimacy rebound when trust < 2) and
  hidden grudge tracking under non-consensual or coercive pressure;
- Multi-act pressure relay (Acts 1 -> 2 -> 3 -> epilogue_plaque & free
  afterstory) plus smart_pacing quiet-streak sparks;
- Real-time 3-tier plot_hooks for end-of-turn choices.
"""

import re

from . import clock as CL
from . import ensemble
from . import opening
from . import rng
from . import state as SS
from . import structure as ST
from . import worldpack
from .text import binding, render

BANNED_SLOP = ("生理性泪水", "扇形统计图眼神", "理智的弦崩断", "女人你在玩火")
SLOP_BAN_CLAUSE = "严禁使用“%s”等油腻套话" % "/".join(BANNED_SLOP)
COERCION_TAGS = frozenset(("coercion_theme", "humiliation", "violence", "bodily_harm"))
PASSIVE_CONDITIONS = frozenset(("asleep", "unconscious"))
TWIST_RELAY_COOLDOWN = 6
SMART_PACING_QUIET_TURNS = 5
MAX_PRESSURE_ACTS = 3


def _render_tree(node, scopes):
    if isinstance(node, str):
        return render(node, scopes)
    if isinstance(node, list):
        return [_render_tree(v, scopes) for v in node]
    if isinstance(node, dict):
        return {k: _render_tree(v, scopes) for k, v in node.items()}
    return node


def _scopes(state, world):
    scopes = {cid: binding(char) for cid, char in state["characters"].items()}
    if world:
        for sid, preview in opening.standby_previews(state, world).items():
            scopes.setdefault(sid, binding(preview))
    pchar = state["characters"][state["player_id"]]
    scopes["player"] = dict(binding(pchar), title=pchar.get("title") or pchar.get("call") or pchar["name"])
    return scopes


def _bond_portrait(state, char, player):
    cid = char["id"]
    edge = SS.edge(state, cid, player) or {}
    trust = edge.get("trust", 0)
    tension = edge.get("tension", 0)
    grudge = char["status"].get("grudge_level", 0)
    if grudge >= 2:
        tone = "表面风平浪静，心底仍记着一笔没清算的暗账"
    elif trust >= 3 and tension >= 3:
        tone = "彼此知根知底，哪怕眼神交锋也带着心照不宣的炽热"
    elif trust >= 2:
        tone = "防线早已为你留了一道门，不必再拿客套话试探"
    elif trust <= -2:
        tone = "戒心高悬，往后每一步交集仍是带刺的博弈"
    else:
        tone = "拉扯未尽，话留三分，余下的故事才刚要揭开"
    stance = (char.get("decision") or {}).get("relationship_stance")
    return "%s（%s）" % (tone, stance) if stance else tone


def act_count(number):
    if type(number) is not int or number < 1:
        return "本次"
    return "%s幕" % ("两" if number == 2 else CL.cn_number(number))


def _ending_summary(number):
    return "%s危机已告一段落，悬顶的时限已解除。此后昼夜流转，皆归自由日后谈。" % act_count(number)


def visible_plaque(plaque):
    """Correct only the old built-in three-act wording, never rewrite the saved ending."""
    if not isinstance(plaque, dict):
        return plaque
    number = plaque.get("acts_cleared")
    if (type(number) is int and number in (1, 2)
            and plaque.get("summary") == "连环三幕危机尽数渡过，悬顶的时限已然解除；此后昼夜流转，皆归自由日后谈。"):
        result = dict(plaque, summary=_ending_summary(number))
        title = result.get("title")
        if isinstance(title, str) and title.endswith("》三幕终局铭牌"):
            result["title"] = title.removesuffix("三幕终局铭牌") + act_count(number) + "终局铭牌"
        return result
    return plaque


def _complete_pressure_epilogue(work, arc, turn_no):
    player = work["player_id"]
    arc["completed"] = True
    arc["relayed_turn"] = turn_no
    work["pressure"] = None
    work["mode"] = "daily"
    for event in work["events"].values():
        if event["state"] == "pending" and event["kind"] in ("deadline", "chance"):
            event["state"] = "cancelled"
            event["outcome"] = "cancelled_by_story"
            event["resolved_turn"] = turn_no
            event["note"] = "%s风波落定，转入自由日后谈" % act_count(arc["act"])
    bonds = []
    for cid, char in sorted(work["characters"].items()):
        if cid == player or char["tier"] != "major":
            continue
        if cid not in work["scene"]["present"] and not SS.has_edge_either(work, player, cid):
            continue
        edge = SS.edge(work, cid, player) or {}
        stage_word = ST.STAGE_LABELS.get(edge.get("stage", "stranger"), "陌生")
        verdict_text = _bond_portrait(work, char, player)
        bonds.append(
            {
                "name": char["name"],
                "role": char["public_role"],
                "stage": stage_word,
                "portrait": verdict_text,
                "verdict": "%s · %s" % (stage_word, verdict_text),
            }
        )
    work["epilogue_plaque"] = {
        "title": "《%s》%s终局铭牌" % (work["world_title"], act_count(arc["act"])),
        "cleared_turn": turn_no,
        "acts_cleared": arc["act"],
        "summary": _ending_summary(arc["act"]),
        "bonds": bonds,
        "characters": bonds,
    }


def _activate_pressure_act(work, world, chosen_raw, turn_no, arc, fact_coord=None, event_coord=None):
    arc["act"] = SS.increment(arc["act"], "counters.pressure_arc.act")
    arc["used_ids"].append(chosen_raw["id"])
    arc["relayed_turn"] = turn_no
    scopes = _scopes(work, world)
    pr = _render_tree(chosen_raw, scopes)
    here_id = work["scene"]["location_id"]
    loc_mod = next((loc["pressure_modifiers"].get(pr["id"]) for loc in world.get("locations", []) if loc["id"] == here_id), None)
    work["pressure"] = {
        "id": pr["id"],
        "title": pr["title"],
        "source": pr["source"],
        "trigger": pr["trigger"],
        "objective": pr["objective"],
        "choice": pr["choice"],
        "exits": pr["exits"],
        "location_modifier": loc_mod,
    }
    present = list(work["scene"]["present"])
    trig_base = "pressure.%s.trigger" % pr["id"]
    trig_key = trig_base if SS.true_fact_by_key(work, trig_base) is None else "%s.act%d" % (trig_base, arc["act"])
    if isinstance(work.get("facts"), dict) or hasattr(work.get("facts"), "__setitem__"):
        fid = SS.next_id(work, "fact", "f")
        work["facts"][fid] = {
            "id": fid,
            "key": trig_key,
            "text": pr["trigger"],
            "truth": True,
            "known_by": list(present),
            "believed_by": [],
            "visibility": "public",
            "origin": "setup",
            "turn": turn_no,
            "spreading": False,
            "coord": fact_coord() if fact_coord else [turn_no, 800 + arc["act"]],
            "milestone": True,
            "location_id": here_id,
        }
        work["memory"].setdefault("milestone_fact_ids", []).append(fid)
    now = work["clock"]
    tiers = (
        ("immediate", "deadline", pr["immediate"]["minutes"], pr["immediate"]["text"]),
        ("near", "deadline", pr["near"]["deadline_minutes"], pr["near"]["text"]),
        ("far", "foreshadow", pr["far"]["due_days"] * ST.MINUTES_PER_DAY, "%s（%s）" % (pr["far"]["trigger"], pr["far"]["consequence"])),
    )
    ev_keys = work["counters"].setdefault("event_keys", {})
    for idx, (tier, kind, minutes, text) in enumerate(tiers, start=1):
        base_dkey = "pressure.%s.%s" % (pr["id"], tier)
        used = ev_keys.get(base_dkey, 0)
        ev_keys[base_dkey] = used + 1
        dkey = "%s#%d" % (base_dkey, used + 1) if used else base_dkey
        eid = SS.next_id(work, "event", "e")
        work["events"][eid] = {
            "id": eid,
            "kind": kind,
            "tier": tier,
            "title": "%s·%s" % (pr["title"], {"immediate": "眼前", "near": "近期", "far": "伏笔"}[tier]),
            "text": text,
            "participants": list(present),
            "due": CL.add_minutes(now, max(1, minutes)),
            "probability": None,
            "dedupe_key": dkey,
            "state": "pending",
            "outcome": None,
            "created_turn": turn_no,
            "resolved_turn": None,
            "note": None,
            "coord": event_coord() if event_coord else [turn_no, 800 + arc["act"] * 10 + idx],
        }
    lv = pr.get("leverage")
    if (
        lv
        and (isinstance(work.get("facts"), dict) or hasattr(work.get("facts"), "__setitem__"))
        and lv["holder"] in work["characters"]
        and lv["subject"] in work["characters"]
        and lv["holder"] != lv["subject"]
    ):
        already = any(
            x["state"] == "active" and x["holder"] == lv["holder"] and x["subject"] == lv["subject"]
            for x in work["leverage"].values()
        )
        if not already:
            lv_base = "leverage.%s" % pr["id"]
            lv_key = lv_base if SS.true_fact_by_key(work, lv_base) is None else "%s.act%d" % (lv_base, arc["act"])
            bfid = SS.next_id(work, "fact", "f")
            lv_in_scene = lv["holder"] in present and lv["subject"] in present
            work["facts"][bfid] = {
                "id": bfid,
                "key": lv_key,
                "text": lv["basis"],
                "truth": True,
                "known_by": [lv["holder"], lv["subject"]],
                "believed_by": [],
                "visibility": "private",
                "origin": "setup",
                "turn": turn_no,
                "spreading": False,
                "coord": fact_coord() if fact_coord else [turn_no, 850 + arc["act"]],
                "location_id": here_id if lv_in_scene else None,
            }
            lid = SS.next_id(work, "leverage", "lv")
            work["leverage"][lid] = {
                "id": lid,
                "holder": lv["holder"],
                "subject": lv["subject"],
                "basis_fact_id": bfid,
                "origin": "pressure:%s" % pr["id"],
                "state": "active",
                "created_turn": turn_no,
                "released_turn": None,
                "release_reason": None,
            }


def _relay_choice(state, world, arc, turn):
    """Recreate a deferred choice from its original turn, including the roster at that turn.

    During the gap the game remains in pressure mode with no active pressure.
    Neither the old pressure nor a future trigger is a current event. The seed,
    used IDs and relay turn already survive undo, export and chapter archival.
    """
    waiting = state.get("pressure") is None
    when = arc.get("relayed_turn", 0) if waiting else turn
    blocked = opening.blocked_tags(state)
    locations = available_locations(state, world, blocked)
    here = state["scene"]["location_id"]
    present = set(state["scene"]["present"])
    known = {cid for cid, char in state["characters"].items()
             if not waiting or (char.get("introduced_turn") or 0) <= when}
    choices = []
    for p in sorted(world.get("pressures", ()), key=lambda item: item["id"]):
        if p["id"] in arc["used_ids"] or blocked.intersection(p.get("tags") or ()):
            continue
        required = worldpack.pressure_participants(p)
        if not required <= known or any(_blocked_actor(state, world, c, blocked) for c in required):
            continue
        places = [lid for lid in (p.get("location_ids") or locations) if lid in locations]
        if places:
            choices.append((p, places, sorted(required - present)))
    if not choices:
        return None
    # Prefer a playable local act once. Travelling via another possible scene
    # or introducing a new character must not silently shuffle the announced lead.
    ready = [] if waiting else [row for row in choices if here in row[1] and not row[2]]
    return rng.pick(state["seed"], "director.pressure_relay", ready or choices, arc["act"] + 1, when)


def between_acts(state):
    if state["mode"] != "pressure" or state.get("pressure"):
        return False
    arc = state["counters"].get("pressure_arc") or {}
    return bool(arc.get("used_ids")) and not arc.get("completed")


def pressure_lead(state, world):
    """A public direction only. The pressure title, problem and leverage may all be secrets."""
    if not between_acts(state) or state["safety"]["paused"] or free_text_boundary(state):
        return None
    arc = state["counters"]["pressure_arc"]
    choice = _relay_choice(state, world, arc, state["turn"])
    if not choice:
        return None
    _, places, missing = choice
    if state["scene"]["location_id"] not in places:
        return "去「%s」查一条线索" % SS.location(world, places[0])["name"]
    if missing:
        player = state["player_id"]
        if all(SS.has_edge_either(state, player, cid) for cid in missing):
            return "等%s到场，再核对线索" % "、".join(state["characters"][cid]["name"] for cid in missing)
        return "等相关的人到场，再核对线索"
    return "留意现场的新线索"


def advance_pressure_arc(work, world, turn_no=None, fact_coord=None, event_coord=None):
    """If in pressure mode and all current pressure.* events have cleared,
    relay the next unused pressure act (Acts 2 -> 3) or write epilogue_plaque."""
    if work.get("mode") != "pressure" or work.get("epilogue_plaque") is not None:
        return False
    t_no = work["turn"] if turn_no is None else turn_no
    counters = work["counters"]
    init_used = [work["pressure"]["id"]] if work.get("pressure") else []
    arc = counters.setdefault(
        "pressure_arc",
        {"act": 1, "used_ids": init_used, "completed": False, "last_twist_turn": 0, "relayed_turn": 0},
    )
    if work.get("pressure") and work["pressure"]["id"] not in arc["used_ids"]:
        arc["used_ids"].append(work["pressure"]["id"])
    has_pending_pressure = any(
        e["state"] == "pending" and e["dedupe_key"].startswith("pressure.")
        for e in work["events"].values()
    )
    if has_pending_pressure or arc.get("completed") or work["safety"]["paused"]:
        return False
    if arc["act"] < MAX_PRESSURE_ACTS:
        choice = _relay_choice(work, world, arc, t_no)
        if choice:
            chosen, places, missing = choice
            if work["scene"]["location_id"] not in places or missing:
                if work.get("pressure"):
                    work["pressure"] = None
                    arc["relayed_turn"] = t_no
                return False
            _activate_pressure_act(work, world, chosen, t_no, arc, fact_coord=fact_coord, event_coord=event_coord)
            counters["quiet_turns"] = 0
            return True
    _complete_pressure_epilogue(work, arc, t_no)
    return True


def record_turn_dynamics(work, world, commit, ctx):
    """Update shame hysteresis, hidden grudge, quiet streak, and multi-act pressure relay."""
    player = work["player_id"]
    intimate_set = set(commit["intimate_participants"])
    tags = set(commit["content_tags"])
    is_intimate_turn = bool(intimate_set or (tags & set(ST.STRUCTURAL_INTIMACY_TAGS)))
    coercive_tag = bool(tags & COERCION_TAGS)
    acts_on = set(commit["acts_on"] or ())

    for cid, char in work["characters"].items():
        if cid == player or char["tier"] != "major":
            continue
        status = char["status"]
        in_intimacy = cid in intimate_set or (is_intimate_turn and cid in work["scene"]["present"] and (cid in acts_on or len(work["scene"]["present"]) == 2))
        if in_intimacy:
            status["shame_aftermath"] = 3
            resps = ctx.responses.get(cid, [])
            edge = SS.edge(work, cid, player) or {}
            trust = edge.get("trust", 0)
            player_holds_lv = any(
                lv["state"] == "active" and lv["holder"] == player and lv["subject"] == cid
                for lv in work["leverage"].values()
            )
            incap = any(c["kind"] in PASSIVE_CONDITIONS for c in status["conditions"])
            if (
                "refuse" in resps
                or ("surface" in resps and trust <= 0)
                or coercive_tag
                or incap
                or (player_holds_lv and trust <= 0)
            ):
                status["grudge_level"] = min(5, status.get("grudge_level", 0) + 1)
        else:
            rem = status.get("shame_aftermath", 0)
            if rem > 0:
                if rem - 1 > 0:
                    status["shame_aftermath"] = rem - 1
                else:
                    status.pop("shame_aftermath", None)
            if any(a["op"] == "leverage_set" and a["holder"] == player and a["subject"] == cid for a in ctx.applied):
                edge = SS.edge(work, cid, player) or {}
                if edge.get("trust", 0) <= 0 or coercive_tag:
                    status["grudge_level"] = min(5, status.get("grudge_level", 0) + 1)
            elif "genuine" in ctx.responses.get(cid, ()) and status.get("grudge_level", 0) > 0:
                g = status["grudge_level"] - 1
                if g > 0:
                    status["grudge_level"] = g
                else:
                    status.pop("grudge_level", None)

    counters = work["counters"]
    high_wave = bool(
        is_intimate_turn
        or ctx.stage_pairs
        or ctx.accepted_twist
        or ctx.new_characters
        or ctx.resolved_events
        or any(a["op"] in ("leverage_set", "leverage_release", "enter_scene") for a in ctx.applied)
    )
    counters["quiet_turns"] = 0 if high_wave else SS.increment(counters.get("quiet_turns", 0), "counters.quiet_turns")

    advance_pressure_arc(work, world, turn_no=ctx.turn, fact_coord=ctx.fact_coord, event_coord=ctx.event_coord)


def standby_first_twists(state, world, pool, render_fn, purpose, *coords):
    """Pick 2-3 twists from distinct categories, prioritizing standby_cast bindings."""
    if not pool:
        return []
    scopes = _scopes(state, world)
    standby_ids = scopes.keys() - state["characters"].keys()
    sb_pool = [t for t in pool if set(t["requires"]) & standby_ids]
    rest_pool = [t for t in pool if not (set(t["requires"]) & standby_ids)]
    ordered = rng.shuffled(state["seed"], purpose + ".sb", sb_pool, *coords) + rng.shuffled(state["seed"], purpose, rest_pool, *coords)
    chosen = []
    categories = set()
    for twist in ordered:
        if twist["category"] in categories:
            continue
        chosen.append(twist)
        categories.add(twist["category"])
        if len(chosen) == 3:
            break
    return [render_fn(state, t, world, scopes=scopes) for t in chosen]


def _interaction(state, world, people, pairs, blocked):
    """An optional reaction, never an assigned action or a transfer of knowledge."""
    if not pairs or just_refused(state) or between_acts(state):
        return ""
    a, b = pairs[0]
    chars = state["characters"]
    if any(passive(chars[c]) or _blocked_actor(state, world, c, blocked) for c in (a, b)):
        return ""
    event = _next_deadline(state)
    if event and CL.minutes_between(state["clock"], event["due"]) <= ST.DEFAULT_ADVANCE_MINUTES:
        return ""
    reply = ensemble.reaction(state, world, people, pairs[0])
    if not reply:
        return "先接未决动作，让相关的人彼此影响，旁人可沉默。"
    actor, other, changed = reply
    if not SS.can_act(state, actor) or any(
        chars[c]["name"] == chars[x]["name"] for c in (a, b)
        for x in state["scene"]["present"] if x != c
    ):
        return ""
    names = chars[actor]["name"], chars[other]["name"]
    if changed:
        return "看%s对%s的变化，旁人未必知情。" % names
    # The responder's own attitude matters. Tension alone is not affinity,
    # and silence remains an option even in a close relationship.
    edge = SS.edge(state, actor, other)
    if edge and edge["trust"] < 0:
        return "点名优先。看%s会否试探%s，也可不接话。" % names
    if edge and edge["trust"] > 0:
        return "点名优先。看%s愿否帮%s留余地，不代答。" % names
    if edge and edge["tension"] >= 3:
        return "看%s会否回应%s，别把紧张当亲近。" % names
    return "先接眼前事，看%s会否回应%s，旁人可沉默。" % names


def build_cues(state, world, *, links=None, for_fit=False):
    """1-3 compact Chinese psychological & pacing director cues for context."""
    if state["safety"]["paused"]:
        return ["暂停中，只写中性日常，等玩家明确恢复。"]
    if free_text_boundary(state):
        return ["逐条核对玩家的界线，只写界线内的中性观察，保留玩家的选择。"]
    blocked = opening.blocked_tags(state)
    if (blocked.intersection(ST.INTIMACY_TAGS + ST.CONFLICT_TAGS)
            or state.get("pressure") and _blocked_pressure(world, state["pressure"]["id"], blocked)):
        lead = pressure_lead(state, world)
        return ["遵守已登记的界线，从在场人物的目标和可见变化推进，不替玩家作决定。"
                + ("下一幕尚未开始，可以%s。" % lead if lead else "")]
    player = state["player_id"]
    if for_fit:
        people, pairs = ensemble.onstage(state, fit_world=world), None
    else:
        people, pairs = links if links is not None else ensemble.scene_links(state, world)
    if pairs is not None:
        # Attend to the relevant people first, without changing the cast order in state.
        people = list(dict.fromkeys([cid for pair in pairs for cid in pair] + people))
    interaction = _interaction(state, world, people, pairs, blocked)
    present_majors = [
        state["characters"][cid]
        for cid in people
        if cid != player and state["characters"][cid]["tier"] == "major"
        and not passive(state["characters"][cid])
    ]
    cues = []
    active_lvs = SS.active_leverage(state)

    # 1. Anti-puppet & anti-slop anchor
    guarded = []
    for char in present_majors:
        cid = char["id"]
        sc = (char.get("intimacy") or {}).get("self_control", 2)
        edge = SS.edge(state, cid, player) or {}
        trust = edge.get("trust", 0)
        tension = edge.get("tension", 0)
        under_lv = any(cid in (lv["holder"], lv["subject"]) for lv in active_lvs)
        recent_resp = any(r["npc_id"] == cid for r in state["scene"]["responses"][-2:])
        if (sc >= 3 or trust <= 0) and (under_lv or tension >= 2 or recent_resp or char["status"].get("shame_aftermath")):
            guarded.append(char["name"])
    if just_refused(state):
        cues.append("防顺从木偶：尊重刚才的拒绝，留出退路，不把拒绝写成同意。%s。" % SLOP_BAN_CLAUSE)
    elif guarded and pairs is not None:
        guidance = interaction or "不强求接话，别替人表态。"
        cues.append("防顺从木偶：守住立场，表里有别。" + guidance + SLOP_BAN_CLAUSE + "。")
    elif guarded:
        names = "、".join(guarded[:2])
        cues.append(
            "防顺从木偶：%s自持极重或心存戒备，受压/亲密中须写出嘴硬冷斥保体面与身体溃防的撕裂拉扯，切忌秒变顺从；%s。"
            % (names, SLOP_BAN_CLAUSE)
        )

    # 2. Shame hysteresis & hidden grudge counter-bite
    rebound_parts = []
    for char in present_majors:
        cid = char["id"]
        edge = SS.edge(state, cid, player) or {}
        trust = edge.get("trust", 0)
        aftermath = char["status"].get("shame_aftermath", 0)
        grudge = char["status"].get("grudge_level", 0)
        if aftermath > 0 and trust < 2:
            rebound_parts.append("%s正处事后羞愤回弹期（余波%d轮），理智回笼后拢衣冷脸、重划界线" % (char["name"], aftermath))
        if grudge >= 1:
            rebound_parts.append("%s心底压着暗仇，表面或暂隐忍，实则盯紧破绽伺机反咬" % char["name"])
    if rebound_parts:
        cues.append("余波与暗刺：" + "；".join(rebound_parts[:2]) + "。")

    # 3. Pacing / multi-act relay / smart_pacing / epilogue cue
    arc = state["counters"].get("pressure_arc") or {}
    batch_start = state["counters"].get("last_batch_start_turn", state["turn"])
    relayed_in_record = batch_start <= arc.get("relayed_turn", 0) <= state["turn"]
    lead = pressure_lead(state, world)
    if lead:
        cues.insert(0, "下一幕尚未开始。可以%s。由玩家决定是否转场，别提前写出危机或倒计时。" % lead)
    elif state.get("epilogue_plaque") and relayed_in_record:
        number = state["epilogue_plaque"].get("acts_cleared", arc.get("act"))
        cues.append("终局落定：%s危机已收束，正文转入自由日后谈。" % act_count(number))
    elif relayed_in_record and state.get("pressure"):
        cues.append("变局接力：第%d幕「%s」从现场起算。按当前事件余时写，别重报开局时刻或重演已过的节点。" % (
            arc["act"], state["pressure"]["title"]))
    elif state["counters"].get("smart_spark_turn") == state["turn"] or (
        state["preferences"].get("smart_pacing") and state["counters"].get("quiet_turns", 0) >= SMART_PACING_QUIET_TURNS - 1
    ):
        cues.append("智能松紧：可借已知旧事或现场变化打开话题，待命者尚未到场。")

    if not cues and pairs is not None:
        if all(passive(state["characters"][cid]) for cid in people):
            return ["四人暂时无法回应，只写现场可观察的变化。"]
        return [(interaction or "按各人所知与立场回应，旁人可沉默。") + SLOP_BAN_CLAUSE + "。"]
    if not cues:
        lead = present_majors[0]["name"] if present_majors else "在场人物"
        cues.append("叙事锚点：紧扣%s的表里反差与现场器物细节推进张力；%s。" % (lead, SLOP_BAN_CLAUSE))
    return cues[:3]


def available_locations(state, world, blocked):
    """The map stays intact. Only new suggestions respect these exclusions."""
    excludes = (state["opening"].get("conditions") or {}).get("excludes") or {}
    excluded = set(excludes.get("location_ids") or ())
    return {loc["id"]: loc for loc in world["locations"]
            if loc["id"] not in excluded and blocked.isdisjoint(loc.get("tags") or ())}


def free_text_boundary(state):
    return any(not b.get("tags") or "custom" in b["tags"] for b in state["safety"]["boundaries"])


def just_refused(state):
    return any(r["turn"] == state["turn"] and r["response"] == "refuse"
               for r in state["scene"]["responses"])


def passive(char):
    return any(c["kind"] in PASSIVE_CONDITIONS for c in char["status"]["conditions"])


# Only quote material both sides actually mention. A word in a warning, a
# hypothetical, a location label or an obsolete object isn't a new lead.
_WORDS = re.compile(r"[^\W_]{2,}")
_DENIAL = re.compile(r"拒绝|回绝|婉拒|谢绝|推辞|推拒|不肯|不准|不许|不让|不同意|不答应|不愿意|拒不")
_PUT_AWAY = r"锁起|锁进(?!来)|(?<![门柜箱])锁上"
# “别开脸” is an observation. “别开门”, “别在灯下” and “别过来” are still warnings.
_NEGATIVE = re.compile(r"没[有去能再看动见说开插碰拿放]|并非|并不|不是|不曾|不再|不要|不能|不可|"
                       r"(?<![分告区特辨识性级])别(?![人庄院墅针处样致的馆]|到耳后|着(?!急|凉|火|慌|忙|手|迷|陆|重)|"
                       r"[过开](?:(?:通红|微红|红透|绯红|冷)的?)?(?:脸|头|耳根|耳廓|视线|目光))|"
                       r"未[曾能见有经]|从未|禁止|切勿|销毁|烧毁|焚毁|毁掉|不复存在|假如|如果|万一")
_WEAK = frozenset("的人 说的 没有 等着 只是 一个 一只 一把 一下 一点 时候 刚才 已经 自己 对方 "
                  "什么 这里 那里 那个 这个 还有 里面 旁边 前面 下面 身边 眼前 手里 身上 声音 "
                  "名字 低声 说话 走到 伸手 起来 出来 放下 回头 把手 钥匙 值班 桥头 底舱 "
                  "今夜 半截 轻轻 低语 之际 面前 对面 隔壁 贴身 贴耳 贴近 反锁 核对 避开 颤抖 "
                  "发颤 湿透 滚烫 微颤 稳住 下来 转身 褪下 亮出 交出 取出 递出 打开 拧开 解开 "
                  "压住 按住 压下 挡住 挑开 翻看 说出 剩下 瞧见 凑近 安全 同步 最后 未开封 未拆 "
                  "低声说 抬头 半蹲 逾期 贴紧".split())
# Split common transitions first so that “刚才我的” does not create a
# spurious “才我”. Keep nouns that are weak leads but real refusal targets.
_REFUSAL_FILLER = (r"这里|那里|刚才|这会儿|今天(?:早上|上午|下午|晚上)?|现在|眼下|眼前|对方|自己|"
                   r"身上|身边|旁边|面前|低声说|未开封|[我你他她]?手里(?=[这那的])|"
                   r"[这那](?:件|回)?事|的事|[我你他她]们")
_REFUSAL_WEAK = (_WEAK - {"把手", "钥匙", "值班", "桥头", "底舱", "名字", "声音"}) | {
    "身后", "里的", "其实", "一直", "仍然", "听到", "看到",
}
_QUANTITY = re.compile(r"(?:[这那每几一两二三四五六七八九十半\d][个枚张支件副杯只封把条块句本遍盏段碗盒双根处层片份次颗眼行]"
                       r"|[一两二三四五六七八九十百\d]+(?:公分|厘米|毫米|分钟|秒|公斤)|^(?:分钟|小时|公分|厘米|毫米|公斤))$")
_VERB_END = re.compile(r"[走拉踩盖披掩关合裹放挂穿压推扣踏锁][上下]|[按抓挡卡握拉抵捏稳扶]住|[推拉解揭翻挑掀扯打]开")
_VERB_START = re.compile(r"(?:遮住|挡住|[掩遮擦掠嗅搜托按替搁删裂看紧低])$")
_MEASURE = re.compile(r"[这那哪每几一两二三四五六七八九十半\d][只层台张枚件块条支]")
_UNSEEN = re.compile(r"藏|隐|暗格|暗屉|暗门|暗道|秘密|看不见|不为人知|柜内|柜里|箱内|箱里")
_FIXTURE = re.compile(r"[\u4e00-\u9fff]{0,5}(?:灯|灯笼|凳|椅|镜|桌|窗|门|帘|书架|格栅|栏杆|立柱|石柱|火盆|壁炉|屏风|玻璃)$")
# A leading player salutation can be omitted. Never interpolate a name or
# join fragments on opposite sides of a placeholder into a new quotation.
# Use the re module cache for matches needed only on demand.
_LINE = (r"：(?:“(?:\{player\.(?:title|name)\}，)?([^“”「」{}\n]{3,22})”|"
         r"(?:\{player\.(?:title|name)\}，)?([^“”‘’「」{}：\n]{2,21}[？?])$)")
_GESTURE = (r"^\{(?!player\.)\w+\.name\}((?:摘下|举起|拿出|收起|递来|掏出|捧着|握住|摊开|展开)"
            r"([一-鿿]{2,6}?))(?:低语|低声说|轻声说)?[，。；：]")
_OBJECT_PREFIX = (r"压在|放在|隔着|举起|拿起|拿出|取出|递出|借着|背对|背靠|背抵|坐在|坐进|"
                  r"闩上|升起|放下|扣死|拨弄|核对|撑开|戴上|反栓|甩开|反锁|轻叩|误吸|"
                  r"摘下|搜出|切暗|拎|晃(?=船身)|落(?=门[栓闩])|用(?!品|具|户)(?=[一-鿿]{2})|"
                  r"[将拿按扣翻拉贴](?!钮|键|链|身|环|带)(?=[一-鿿]{2})|[一-鿿]的")
# A common run can straddle a word boundary, e.g. 敲响… / 叩响…
# and 水柜阴暗处 / 水柜阴影. Only shorten it, never infer the next word.
_JOIN_LEFT = (r"[敲叩]响|[挤逼]入|[插抵]死|[滚发]烫|[红紫深浅蓝黑白绿]色|"
              r"[拽拖]进|[勾撬掀]开|[撬动]过|[锤震]回|[露交]出|[共体]感|[哪那一]首|[肩颈]后|[肩背]带")
_JOIN_RIGHT = (r"发[烫颤]|阴[暗影]|暗[房匣门格屉]|写[着的了几]|水[汽雾]|躲[近风]|"
               r"照[住明]|系[带绳]|密[信函]|底[表稿]|贴[你腰近向]|上[来去]|皮[扣带甲]|扣[紧稳]")
_POSITION = r"斜插|[左右]偏|[一两二三四五六七八九十\d]+步外|(?:最高|最后)一[池排]"
_COUNT_ONLY = r"[一两二三四五六七八九十百千万亿\d]+(?:年[前后]?|页|点|米)?"
_NON_OBJECT = frozenset("发抖 过弯 泡涨 盖好章 提词 听诊 掌心 脉门 团里 屋里 帐内 身后 影里 怀里 指尖 胸口 "
                        "手腕 后腰 锁骨 脚踝 腕骨 耳廓 腰胯 后背 腰间 甜笑 屈膝 咬唇 贴胸 伸臂 呼吸 "
                        "插死 拉严 拦住 关掉 修好 颤动 震颤 结霜 浸透 半湿 紧湿 冻僵 发烫 熄灭 闪烁 落栓 "
                        "红肿 冰凉 汗湿 湿热 录卡 门铁 图上 换角 对街 隔门 单膝跪 起立质证 稳重心 借敬献 "
                        "推过 奉上 换人 试探 盗抄 一处是错 肩背 烫红肩背 一格 "
                        "落锁 卡死 盖章 定格 稳住重心 压低声音 各户 闲人 东西 一卷 一尊 内侧 应急 恒温 手动 备用 "
                        "一起 一个人 几点 出去 看见 递给 撤回 多出 未加密 刚出舱 侧身贴着墙 下压 反扣 挨近 擦肩 "
                        "紧贴 褪开 抹去 泄去 溅湿 滑落 炸断 加长 伪造 篡改 伪造火化 纯金自毁 见不得光 自毁 "
                        "压制 舒筋 素白 绯色 平滑 特价 防磁 防潮 沉眠 资敌 暗示 墨绿".split())
_UNRESOLVED = re.compile(r"还没(?:看|听|辨|认|弄清)")


def _positive_parts(text):
    for match in _WORDS.finditer(text):
        # “夹板后边有什么还没看见” leaves the board visible, unlike “没有夹板”.
        part = _UNRESOLVED.split(match[0], maxsplit=1)[0]
        if not _NEGATIVE.search(part) and not _DENIAL.search(part):
            yield part


def _pairs(text):
    return {part[i:i + 2] for part in _positive_parts(text) for i in range(len(part) - 1)} - _WEAK


def _quote_span(part, start, end):
    """Trim incomplete words, using only the phrase already visible to the player."""
    pair = part[start - 1:start + 1]
    if start and (_VERB_END.fullmatch(pair) or _MEASURE.fullmatch(pair)):
        start += 1
    token = part[start:end].lstrip("在把从向到与的着了").rstrip("的着了与和或及并而")
    overlap = len(token)
    # “典籍遮住” vs “典籍遮挡” establishes the book, not a completed action.
    if end < len(part):
        if (token.endswith("写") and part[end] in "的着") or (token.endswith("罩") and part[end] in "住死严"):
            token = token[:-1]
        else:
            token = _VERB_START.sub("", token)
    return token, overlap


def _opening_subject(token, part, start, end):
    """A follow-up may echo an action. An opening clue needs a subject for 从…查起."""
    if start and token.startswith(part[start]) and re.fullmatch(_JOIN_LEFT, part[start - 1:start + 1]):
        token = token[1:]
    if token and token[-1] == part[end - 1] and re.fullmatch(_JOIN_RIGHT, part[end - 1:end + 1]):
        token = token[:-1]
    elif token.endswith("写") and part[end - 1] == "着":
        token = token[:-1]
    # Both texts can start the same action on an object, e.g. 扳手抵住…
    if _VERB_END.fullmatch(token[-2:]):
        token = token[:-2]
    prefix = _VERB_END.match(token) or re.match(_OBJECT_PREFIX, token)
    if prefix:
        token = token[prefix.end():]
        if prefix[0] == "坐在":
            token = token.removesuffix("上")
    if (token in _NON_OBJECT or re.match(_POSITION, token) or re.fullmatch(_COUNT_ONLY, token)
            or re.fullmatch(r"[一二四八\d]K", token)
            or token.endswith(("的更衣", "的手", "雪湿", "烫红", "超长", "低声", "嗓音", "的眼震"))):
        return ""
    return token


def _common_runs(part, other, *, opening_object=False):
    """Only maximal contiguous matches. Neither string may span punctuation."""
    for i in range(len(part) - 1):
        if part[i:i + 2] not in other or (i and part[i - 1:i + 2] in other):
            continue
        end = i + 2
        while end < len(part) and part[i:end + 1] in other:
            end += 1
        token, overlap = _quote_span(part, i, end)
        if opening_object:
            subject = _opening_subject(token, part, i, end)
            if subject != token:
                # Keep a one-character boundary match as evidence. A whole
                # action prefix should not outrank a more specific noun.
                overlap = len(token) if len(token) == len(subject) + 1 else len(subject)
                token = subject
        if (2 <= len(token) <= 16 and token not in _WEAK and not _QUANTITY.search(token)
                and not token.endswith(("在", "向", "从", "到", "一", "两", "将", "拿", "递", "是", "有"))):
            yield token, overlap


def _shared_detail(action, choices, *, setting=(), opening_object=False):
    """Match only already visible text, never complete a fragment from a possible action."""
    parts = tuple(_positive_parts(action))
    # Preserve the match strength even when the quote ends before a verb.
    matches = ((token, overlap) for c in choices for other in _positive_parts(c) for part in parts
               for token, overlap in _common_runs(part, other, opening_object=opening_object)
               if not any(token.removesuffix("的门") in name for name in setting))
    return max(matches, key=lambda m: m[1], default=(None, 0))[0]


def _visible_fixture(here):
    """An environmental fallback must be a visible fixture, never a proposed action or its prize."""
    for part in _positive_parts(here.get("detail", "")):
        if _UNSEEN.search(part):
            continue
        detail = _shared_detail(part, here["affordances"])
        if (detail and _FIXTURE.fullmatch(detail) and not re.search(r"开|关|靠|推|扯|拉|锁|借|掀|旁|上|下|出|入", detail)):
            return detail
    return None


def _aliases(char):
    return [s for s in (char["name"], char.get("given"), char.get("call")) if s and len(s) >= 2]


def _refusal_pairs(note):
    # Ignore complete filler pairs. Do not delete individual characters:
    # removing 他 from 吉他 or splitting 手里剑 at 手里 loses the object.
    for part in _WORDS.findall(re.sub(_REFUSAL_FILLER, " ", note)):
        for i in range(len(part) - 1):
            pair = part[i:i + 2]
            if (pair in _REFUSAL_WEAK or _QUANTITY.fullmatch(pair)
                    or (pair[0] in "我你他她" and pair[1] in "的把说问看不")):
                continue
            yield pair


def _public_clues(state, world, ranked, blocked, refused):
    """Resolve eligibility before ranking, so the order of facts cannot undo a refusal."""
    present = set(state["scene"]["present"]) | {state["player_id"]}
    pressure = state.get("pressure")
    hide_trigger = pressure and _blocked_pressure(world, pressure["id"], blocked)
    # A location label can contain a profession. It supplies no evidence
    # about a person, even when the whole label is a public meeting fact.
    location_only = state["turn"] == 1 and state["mode"] == "daily" and any(
        c["id"] == state["opening"]["combo_id"] and worldpack.meeting_template(c, "daily") is None
        for c in world.get("cast_combos", ())
    )
    public = [f["text"] for f in ranked
              if f["turn"] == state["turn"] and f["truth"] and f["visibility"] == "public"
              and present.issubset(f["known_by"]) and not f.get("key", "").startswith("tension.")
              and not (location_only and f.get("key") == "combo.meeting" and f.get("origin") == "setup")
              and blocked.isdisjoint(f.get("tags", ()))
              and not (hide_trigger and f.get("key", "").startswith("pressure."))]
    excluded = set()
    # Putting a thing away matters after an explicit refusal. A lock on a
    # door or a box by itself says nothing about anyone declining a request.
    def declined(text):
        return _DENIAL.search(text) or (refused and re.search(_PUT_AWAY, text))
    if refused:
        # A short response note may omit the object named in a separate observation.
        # Keep an object before a comma in the same refusal (“账本的事，她不答应”).
        notes = [sentence for t in public for sentence in re.split(r"[。！？!?；;\n]", t)
                 if declined(sentence) or _NEGATIVE.search(sentence)]
        for response in state["scene"]["responses"]:
            if response["turn"] == state["turn"] and response["response"] == "refuse":
                notes.append(response.get("note") or "")
                excluded.update(_aliases(state["characters"][response["npc_id"]]))
        for note in notes:
            excluded.update(_refusal_pairs(note))
    return [t for t in public if not declined(t) and not _NEGATIVE.search(t)
            and not any(word in t for word in excluded)]


def _opening_cue(text, here):
    if _DENIAL.search(text):
        return None
    if not _NEGATIVE.search(text):
        local = _visible_fixture(here)
        if local:
            return "① 看看「%s」附近有什么动静" % local
    line = re.search(_LINE, text)
    if line:
        words = line[1] or line[2]
        # “要不要” is a question. Keep warnings outside the quote in force.
        checked = text
        if words.endswith(("？", "?")):
            question = words.replace("要不要", "要").replace("能不能", "能")
            group = 1 if line[1] else 2
            checked = text[:line.start(group)] + question + text[line.end(group):]
        if not _NEGATIVE.search(checked) and not re.search(r"若|没|勿|莫|只要", words):
            return "① 想想「%s」这句话的用意" % words
    # A later warning need not erase a separate, completed first gesture.
    gesture = re.match(_GESTURE, text)
    if (gesture and not _NEGATIVE.search(gesture[1]) and not _UNSEEN.search(gesture[1])
            and not re.search(r"[若假时未没不]|一旦|之前|的话|似乎|失败", gesture[1])
            and gesture[2][-2:] not in text[gesture.end():]):
        return "① 想想对方为什么" + gesture[1]
    return None


def _local_hook(state, here, action, public, refused, opener, setting):
    if not here:
        return "① 先确认眼前可以做什么"
    # open_action is narrator text. Quote only current public observations, never
    # private notes, a belief or the outcome of a proposed action.
    if action:
        current = ((text.rstrip("。"), _shared_detail(action, [text], setting=setting))
                   for text in public if len(text) <= 60)
        clue, detail = max(current, key=lambda pair: len(pair[1] or ""), default=("", None))
        if detail:
            return ("① 尊重拒绝，另查" if refused else "① 接着核对") + "「%s」" % clue
    if refused:
        return "① 尊重拒绝，先观察现场的变化"
    choices = here.get("affordances") or ()
    detail = _shared_detail(action or (opener or {}).get("text", ""), choices, setting=setting,
                            opening_object=bool(opener))
    if detail:
        return ("① 从「%s」查起" if opener else "① 顺着「%s」核实眼前的情况") % detail
    if opener:
        return _opening_cue(opener["text"], here) or {
            "approach": "① 先在%s观察对方的举动",
            "observe": "① 先听听%s周围的动静",
            "request": "① 先看看%s有什么能帮上忙",
            "accident": "① 先看清%s的状况，再决定是否出手",
        }[opener["kind"]] % here["name"]
    active = []
    for cid in state["scene"]["present"]:
        char = state["characters"][cid]
        if cid == state["player_id"] or passive(char):
            continue
        if any(n in part for part in _positive_parts(action) for n in _aliases(char)):
            return "① 留意%s的反应，再决定要不要追问" % char["name"]
        active.append(char["name"])
    turns = state["memory"]["turns"]
    if active and turns and turns[-1].get("mode") == "wait":
        return "① 留在%s，看看%s如何回应" % (here["name"], active[0] if len(active) == 1 else "在场的人")
    return "① 顺着最新的未决动作，先核实眼前的细节"


def _shift_hook(here, locations, standby, focus, public):
    exits = [locations[lid] for lid in (here or {}).get("exits", ()) if lid in locations]
    dest = max(exits, key=lambda loc: (len(focus & _pairs(loc["name"])), loc["privacy"] == "private"), default=None)
    options = ["转去" + dest["name"]] if dest else []
    # Match a public occupation, never a name, a stray environmental word
    # or a profession present only in an unconfirmed narrator prompt.
    if public and here and here["id"] in locations:
        for c in standby.values():
            if c["location_id"] not in locations:
                continue
            role = c["public_role"]
            detail = _shared_detail(role, public)
            if (detail and role.endswith(detail) and c["name"] not in detail
                    and (detail == role or len(detail) >= 3)
                    and detail.endswith(("师", "员", "官", "长", "手", "医", "士", "工", "商", "探", "警", "掌柜"))):
                options.append("打听「%s」的线索（待命）" % detail)
                break
    return "② " + ("，或".join(options) if options else "先确认可去的地方")


def _next_deadline(state):
    # A pending secret, rumor or chance roll isn't a player-facing deadline.
    return min((e for e in state["events"].values()
                 if e["state"] == "pending" and ST.DUE_OUTCOME.get(e["kind"]) == "expired"
                 and SS.player_involved(state, e) and CL.compare(e["due"], state["clock"]) > 0),
                key=SS.event_order, default=None)


def _blocked_pressure(world, pid, blocked):
    return bool(blocked) and any(p["id"] == pid and blocked.intersection(p.get("tags", ()))
                                 for p in world["pressures"])


def _stakes_hook(state, world, blocked, refused, opener):
    player = state["player_id"]
    event = _next_deadline(state)
    if event:
        minutes = CL.minutes_between(state["clock"], event["due"])
        pressure = state.get("pressure")
        same_pressure = pressure and event["dedupe_key"].startswith("pressure.%s." % pressure["id"])
        if same_pressure and _blocked_pressure(world, pressure["id"], blocked):
            return "③ 还剩%d分钟，先确认怎样在界线内收尾" % minutes
        if minutes <= ST.DEFAULT_ADVANCE_MINUTES:
            option = "另想出路" if refused else "先决定眼下怎么应对"
            return "③「%s」还剩%d分钟，%s" % (event["title"], minutes, option)
        if same_pressure and not refused and event["created_turn"] == state["turn"]:
            return "③ " + pressure["choice"]
    if not refused and "coercion_theme" not in blocked:
        for lv in SS.active_leverage(state):
            if player not in (lv["holder"], lv["subject"]):
                continue
            basis = state["facts"].get(lv["basis_fact_id"])
            origin = lv.get("origin", "")
            if origin.startswith("pressure:") and _blocked_pressure(world, origin.partition(":")[2], blocked):
                continue
            if (basis and basis["truth"] and player in basis["known_by"]
                    and blocked.isdisjoint(basis.get("tags", ()))):
                other = lv["subject"] if lv["holder"] == player else lv["holder"]
                if not _blocked_actor(state, world, other, blocked):
                    return "③ 考虑如何应对与%s之间的把柄筹码" % state["characters"][other]["name"]
    if event:
        return "③ 在「%s」到期前争取更多时间" % event["title"]
    if refused:
        return "③ 暂且搁下这件事"
    # Only the opening hook identifies who is acting in a fresh daily scene.
    # Later turns may have moved on, even if the same people are still here.
    if opener and state["opening"]["mode"] == "daily" and opener["slot"] in state["scene"]["present"]:
        actor = state["characters"][opener["slot"]]
        if not passive(actor):
            return {
                "approach": "③ 反问%s有何打算",
                "observe": "③ 听听%s的说法",
                "request": "③ 请%s先说清缘由",
                "accident": "③ 问%s要不要帮忙",
            }[opener["kind"]] % actor["name"]
    return "③ 试着提出新条件，保留决定权"


def _blocked_actor(state, world, cid, blocked):
    if not blocked:
        return False
    template = state["characters"][cid].get("template_id") or cid
    return any(t["id"] == template and blocked.intersection(t.get("tags", ()))
               for t in world["character_templates"])


def build_plot_hooks(state, world, *, ranked=(), standby=None):
    """Read-only directions. The narrator adapts them to any newer, uncommitted action."""
    if state["safety"]["paused"]:
        return ["① 静待片刻", "② 换个清静的地方", "③ 先处理别的日常事务"]
    if free_text_boundary(state):
        last = "③ 换个不触及界线的话题"
        event = _next_deadline(state)
        if event:
            left = CL.minutes_between(state["clock"], event["due"])
            if left <= ST.DEFAULT_ADVANCE_MINUTES:
                last = "③ 还剩%d分钟，先确认怎样在界线内收尾" % left
        return ["① 在界线内观察现场", "② 先确认可去的地方", last]
    blocked = opening.blocked_tags(state)
    locations = available_locations(state, world, blocked)
    here = locations.get(state["scene"]["location_id"])
    raw_here = here or SS.location(world, state["scene"]["location_id"])
    action = state["memory"]["open_action"] or ""
    opener = None
    if not action and state["turn"] == 1:
        hook_id = state["opening"]["hook_id"]
        opener = next((h for h in world.get("hooks", ()) if h["id"] == hook_id), None)
        if opener and (not here or opener["slot"] not in state["scene"]["present"]
                       or _blocked_actor(state, world, opener["slot"], blocked)
                       or not blocked.isdisjoint(opener.get("tags", ()))
                       or passive(state["characters"][opener["slot"]])):
            opener = None
    focus = _pairs(opener["text"] if opener else action)
    refused = just_refused(state)
    if standby is None:
        standby = opening.standby_previews(state, world)
    public = _public_clues(state, world, ranked, blocked, refused)
    setting = ((here or {}).get("name", ""), world["title"])
    lead = pressure_lead(state, world)
    return [_local_hook(state, here, action, public, refused, opener, setting),
            "② " + lead if lead else _shift_hook(raw_here, locations, standby, focus, public),
            _stakes_hook(state, world, blocked, refused, opener)]
