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

from . import clock as CL
from . import opening
from . import rng
from . import state as SS
from . import structure as ST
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
            event["note"] = "三幕风波落定，转入自由日后谈"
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
        "title": "《%s》三幕终局铭牌" % work["world_title"],
        "cleared_turn": turn_no,
        "acts_cleared": arc["act"],
        "summary": "连环三幕危机尽数渡过，悬顶的时限已然解除；此后昼夜流转，皆归自由日后谈。",
        "bonds": bonds,
        "characters": bonds,
    }


def _activate_pressure_act(work, world, chosen_raw, turn_no, arc, fact_coord=None, event_coord=None):
    arc["act"] += 1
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
    if has_pending_pressure or arc.get("completed"):
        return False
    if arc["act"] < MAX_PRESSURE_ACTS:
        blocked_tags = {t for b in work["safety"]["boundaries"] for t in b["tags"] if t != "custom"}
        known_chars = set(work["characters"])
        here_id = work["scene"]["location_id"]
        present_set = set(work["scene"]["present"])
        all_valid = [
            p
            for p in sorted(world.get("pressures", []), key=lambda item: item["id"])
            if p["id"] not in arc["used_ids"]
            and not (set(p.get("tags") or ()) & blocked_tags)
            and (not p.get("leverage") or {p["leverage"]["holder"], p["leverage"]["subject"]} <= known_chars)
        ]
        loc_valid = [p for p in all_valid if not p.get("location_ids") or here_id in p["location_ids"]]
        strict_valid = [
            p
            for p in loc_valid
            if not p.get("leverage") or {p["leverage"]["holder"], p["leverage"]["subject"]} <= present_set
        ]
        candidates = strict_valid or loc_valid or all_valid
        if candidates:
            chosen = rng.pick(work["seed"], "director.pressure_relay", candidates, arc["act"] + 1, t_no)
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
    counters["quiet_turns"] = 0 if high_wave else counters.get("quiet_turns", 0) + 1

    advance_pressure_arc(work, world, turn_no=ctx.turn, fact_coord=ctx.fact_coord, event_coord=ctx.event_coord)


def standby_first_twists(state, world, eligible_fn, render_fn, purpose, *coords):
    """Pick 2-3 twists from distinct categories, prioritizing standby_cast bindings."""
    pool = [t for t in sorted(world.get("twists", []), key=lambda item: item["id"]) if eligible_fn(state, t, world)]
    if not pool:
        return []
    standby_ids = set(opening.standby_previews(state, world))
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
    scopes = _scopes(state, world)
    return [render_fn(state, t, world, scopes=scopes) for t in chosen]


def build_cues(state, world):
    """1-3 compact Chinese psychological & pacing director cues for context."""
    player = state["player_id"]
    present_majors = [
        state["characters"][cid]
        for cid in state["scene"]["present"]
        if cid != player and state["characters"][cid]["tier"] == "major"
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
    if guarded:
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
    if state.get("epilogue_plaque") and relayed_in_record:
        cues.append("终局落定：三幕危机已全部打穿并生成终局铭牌，正文转入无倒计时催逼的自由日后谈。")
    elif relayed_in_record and state.get("pressure"):
        cues.append("变局接力：第%d幕压力「%s」已悄然压上台面，把新危机揉进眼前人物动作与异响中。" % (arc["act"], state["pressure"]["title"]))
    elif state["counters"].get("smart_spark_turn") == state["turn"] or (
        state["preferences"].get("smart_pacing") and state["counters"].get("quiet_turns", 0) >= SMART_PACING_QUIET_TURNS - 1
    ):
        standby = opening.standby_previews(state, world)
        sb_hint = "（可引%s突袭入场）" % next(iter(standby.values()))["name"] if standby else ""
        cues.append("智能松紧：连静数轮后暗流涌动，宜借隔墙异动、偶遇或旧账擦出新火花%s。" % sb_hint)

    if not cues:
        lead = present_majors[0]["name"] if present_majors else "在场人物"
        cues.append("叙事锚点：紧扣%s的表里反差与现场器物细节推进张力；%s。" % (lead, SLOP_BAN_CLAUSE))
    return cues[:3]


def build_plot_hooks(state, world):
    """3 real-time material hooks for end-of-turn player options ①/②/③."""
    player = state["player_id"]
    here = SS.location(world, state["scene"]["location_id"])
    present_npcs = [state["characters"][cid] for cid in state["scene"]["present"] if cid != player]

    # ① Escalate right here
    if present_npcs:
        lead = present_npcs[0]
        aff = here["affordances"][0] if here and here.get("affordances") else "贴近试探"
        hook_1 = "① 眼下顺势升温：借「%s」逼近%s，试探其底线或顺着未决动作继续施压" % (aff, lead["name"])
    else:
        aff = here["affordances"][0] if here and here.get("affordances") else "翻检暗处痕迹"
        hook_1 = "① 眼下顺势升温：留在原处「%s」，细查手头线索或静候来人" % aff

    # ② Shift scene or pull someone in
    exit_names = []
    if here:
        for ex_id in here.get("exits", ()):
            ex_loc = SS.location(world, ex_id)
            if ex_loc:
                exit_names.append((0 if ex_loc.get("privacy") == "private" else 1, ex_loc["name"]))
    exit_names.sort()
    dest = exit_names[0][1] if exit_names else "隔壁僻静处"
    standby = opening.standby_previews(state, world)
    nearby_npc = next(
        (
            c
            for cid, c in sorted(state["characters"].items())
            if cid != player and cid not in state["scene"]["present"] and c["tier"] in ("major", "supporting")
        ),
        None,
    )
    if standby:
        sb = next(iter(sorted(standby.values(), key=lambda x: x["id"])))
        pull = "或引%s（%s）入场搅动修罗场" % (sb["name"], sb["public_role"])
    elif nearby_npc:
        pull = "或找上%s当面对质" % nearby_npc["name"]
    else:
        pull = "换个隔绝耳目的环境博弈"
    hook_2 = "② 转场/拉人搞事：转去%s，%s" % (dest, pull)

    # ③ Shake up the board
    known_player_lvs = [
        lv
        for lv in SS.active_leverage(state)
        if player in (lv["holder"], lv["subject"]) and SS.knows(state, player, lv["basis_fact_id"])
    ]
    pending = sorted(
        (e for e in state["events"].values() if e["state"] == "pending"),
        key=lambda e: (CL.to_abs(e["due"]), e["id"]),
    )
    if state.get("pressure") and state["pressure"].get("choice"):
        spark = state["pressure"]["choice"]
    elif known_player_lvs:
        lv = known_player_lvs[0]
        spark = "摊开与%s之间的把柄筹码逼其表态" % (
            state["characters"][lv["subject"]]["name"] if lv["holder"] == player else state["characters"][lv["holder"]]["name"]
        )
    elif pending:
        spark = "围绕「%s」主动抢占先机" % pending[0]["title"]
    else:
        spark = "抛出隐藏秘密、放出风声或立下赌约打破平衡"
    hook_3 = "③ 掀起变局：%s" % spark

    return [hook_1, hook_2, hook_3]
