"""`status` views: six plain lines, 状态+ sections, and the debug view.

Plain-language views never show field names or relationship numbers, and
状态+ lists only what the player character knows. Relationship stages use the
plain words (陌生、认识……): a world's own stage names are flavor for the
narrator, often action phrases, and read wrong in a receipt.
"""

from ..domain import clock as CL
from ..domain import director
from ..domain import facts as FA
from ..domain import meta
from ..domain import state as SS
from ..domain import structure as ST
from . import context as CX
from . import label_claims

PREFERENCE_WORDS = {"inner_view": "内心可见", "assistant": "叙事助手", "offscreen_simulation": "离屏推演"}
# Foreshadows, rumors and chance rolls are the engine's business, not the player's to-do list.
PLAYER_VISIBLE_KINDS = ("promise", "deadline", "opportunity")


def _player_events(state):
    return sorted(
        (e for e in state["events"].values() if e["state"] == "pending" and e["kind"] in PLAYER_VISIBLE_KINDS and SS.player_involved(state, e)),
        key=SS.event_order,
    )


def trust_words(value):
    if value <= -3:
        return "很不信任你"
    if value <= -1:
        return "对你有些提防"
    if value == 0:
        return "对你还在观望"
    if value <= 2:
        return "愿意信你几分"
    return "很信任你"


def tension_words(value):
    if value <= 0:
        return None
    if value <= 2:
        return "气氛微绷"
    if value <= 4:
        return "张力紧绷"
    return "气氛一触即发"


def remaining(minutes):
    if minutes < 60:
        return "还有约 %d 分钟" % max(1, minutes)
    if minutes < ST.MINUTES_PER_DAY:
        return "还有约 %d 小时" % round(minutes / 60.0)
    return "还有约 %d 天" % round(minutes / float(ST.MINUTES_PER_DAY))


def _name(state, cid):
    return state["characters"][cid]["name"] if cid in state["characters"] else cid


def lines(state, content):
    world = content["world"]
    player = state["player_id"]
    scene = state["scene"]
    location = SS.location(world, scene["location_id"])
    loc_name = location["name"] if location else scene["location_id"]
    out = ["%s · %s" % (CL.label(state["clock"], world.get("clock_style", "hm")), loc_name)]
    present = [c for c in scene["present"] if c != player]
    people = []
    for cid in present:
        char = state["characters"][cid]
        bits = [char["public_role"]]
        if char["status"]["mood"]:
            bits.append(char["status"]["mood"])
        bits.extend(c["text"] for c in char["status"]["conditions"])
        people.append("%s（%s）" % (char["name"], "，".join(bits)))
    out.append("在场：%s" % ("、".join(people) if people else "只有你自己"))
    relations = []
    for cid in present:
        edge = SS.edge(state, cid, player)
        if edge is None:
            relations.append("%s和你还没有打过交道" % _name(state, cid))
            continue
        words = [trust_words(edge["trust"])]
        tension = tension_words(edge["tension"])
        if tension:
            words.append(tension)
        relations.append("%s%s（%s）" % (_name(state, cid), "，".join(words), ST.STAGE_LABELS[edge["stage"]]))
    out.append("关系：%s" % ("；".join(relations) if relations else "身边没有人"))
    now = CL.to_abs(state["clock"])
    todo = ["%s（%s）" % (e["title"], remaining(CL.to_abs(e["due"]) - now)) for e in _player_events(state)[:3]]
    for lv in SS.active_leverage(state):
        if not SS.knows(state, player, lv["basis_fact_id"]):
            continue
        if lv["subject"] == player:
            todo.append("%s手里有你的把柄" % _name(state, lv["holder"]))
        elif lv["holder"] == player:
            todo.append("你握着%s的把柄" % _name(state, lv["subject"]))
    out.append("压力与待办：%s" % ("；".join(todo) if todo else "眼下没有压着的事"))
    boundaries = [b["text"] for b in state["safety"]["boundaries"]]
    pause = "已暂停（说“继续”恢复，或说“换个场景”）" if state["safety"]["paused"] else "未暂停"
    out.append("边界与暂停：%s；%s" % ("、".join(boundaries) if boundaries else "没有登记边界", pause))
    options = []
    if state["memory"]["open_action"]:
        options.append("眼下停在：%s" % state["memory"]["open_action"])
    lead = director.pressure_lead(state, world)
    if lead:
        options.append(lead)
    if location:
        if location["affordances"]:
            options.append("现场条件：%s" % "、".join(location["affordances"][:3]))
        exits = [SS.location(world, e)["name"] for e in location["exits"] if SS.location(world, e)]
        if exits:
            options.append("也可以去%s" % "、".join(exits))
    out.append("现在可以做什么：%s" % ("；".join(options) if options else "直接打字说出你的动作或台词"))
    return out


def _peer_trust_words(value):
    if value <= -3:
        return "彼此敌意很深"
    if value <= -1:
        return "暗存戒心"
    if value == 0:
        return "谨慎观望"
    if value <= 2:
        return "尚算融洽"
    return "交情颇深"


def _undercurrent_items(state):
    player = state["player_id"]
    present_npcs = [c for c in state["scene"]["present"] if c != player]
    items = []
    seen_pairs = set()
    for key, edge in sorted(state["relationships"].items()):
        a, b = edge["from"], edge["to"]
        if player in (a, b) or a not in state["characters"] or b not in state["characters"]:
            continue
        pair = frozenset((a, b))
        if pair in seen_pairs:
            continue
        # Only surface NPC-NPC undercurrents among people present or already connected to the player
        if not ({a, b} & set(present_npcs)) and not (SS.has_edge_either(state, player, a) and SS.has_edge_either(state, player, b)):
            continue
        seen_pairs.add(pair)
        rev = SS.edge(state, b, a)
        min_trust = min(edge["trust"], rev["trust"] if rev else edge["trust"])
        max_ten = max(edge["tension"], rev["tension"] if rev else edge["tension"])
        bits = [_peer_trust_words(min_trust)]
        ten_word = tension_words(max_ten)
        if ten_word:
            bits.append(ten_word)
        items.append("%s与%s（%s）：%s" % (_name(state, a), _name(state, b), ST.STAGE_LABELS[edge["stage"]], "，".join(bits)))

    for lv in SS.active_leverage(state):
        if not SS.knows(state, player, lv["basis_fact_id"]):
            continue
        if lv["holder"] == player:
            items.append("你手里攥着%s的软肋，对方不得不有所顾忌" % _name(state, lv["subject"]))
        elif lv["subject"] == player:
            items.append("%s正拿捏着你的把柄，行事需留心分寸" % _name(state, lv["holder"]))
        else:
            items.append("%s正握着%s的把柄，两人之间暗流涌动" % (_name(state, lv["holder"]), _name(state, lv["subject"])))

    p_conds = [c["text"] for c in state["characters"][player]["status"].get("conditions") or ()]
    if p_conds:
        items.append("你眼下的状态：%s" % "、".join(p_conds))
    return items or ["眼下身边人之间尚未挑明额外的横生枝节"]


def _ears_and_wind_items(state, world, known):
    player = state["player_id"]
    scene = state["scene"]
    location = SS.location(world, scene["location_id"])
    items = []
    if location:
        privacy_words = {
            "public": "众目睽睽的公开场所",
            "semi": "半掩耳目的过渡角落",
            "private": "关得上门的私密之处",
        }.get(location["privacy"], "眼下所在之处")
        items.append("当前处境：%s——%s" % (privacy_words, location["visibility"]))
        witness_names = [
            "%s（%s）" % (state["characters"][wid]["name"], state["characters"][wid]["public_role"])
            for wid in (location.get("witnesses") or ())
            if wid in state["characters"]
        ]
        if witness_names:
            items.append("附近常驻耳目：%s" % "、".join(witness_names))
    nearby_people = [
        "%s（%s）" % (ch["name"], ch["public_role"])
        for cid, ch in sorted(state["characters"].items())
        if cid not in scene["present"] and ch["status"]["location_id"] == scene["location_id"]
    ]
    if nearby_people:
        items.append("同在一处却未凑近的人：%s" % "、".join(nearby_people[:4]))
    for ch in world.get("channels") or ():
        way = "原话直传" if ch["fidelity"] == "exact" else "口耳相传易走样"
        items.append("风声路径：%s（%s，%s）" % (ch["text"], way, ch["reach"]))
    rumors = [f["text"] for f in known if f.get("origin") == "rumor"]
    for r_text in rumors[-3:]:
        items.append("已入耳的风声：%s" % r_text)
    return items or ["四周暂时清静，没有格外的耳目与风声"]


def detail_sections(state, content):
    world = content["world"]
    player = state["player_id"]
    sections = []
    changes = []
    for key, edge in sorted(state["relationships"].items()):
        if edge["to"] != player or edge["from"] not in state["characters"]:
            continue
        reasons = [h["reason"] for h in edge["history"][-2:]]
        if reasons:
            changes.append("%s（%s）：%s" % (_name(state, edge["from"]), ST.STAGE_LABELS[edge["stage"]], "；".join(reasons)))
    sections.append({"title": "关系变化的原因", "items": changes or ["还没有值得一提的变化"]})
    sections.append({"title": "暗流与身边人关系", "items": _undercurrent_items(state)})
    known = label_claims(FA.of(state).known_to(player), player)
    sections.append({"title": "隔墙耳目与风声", "items": _ears_and_wind_items(state, world, known)})
    deadlines = []
    for event in _player_events(state):
        deadlines.append("%s：%s前" % (event["title"], CL.label(event["due"], world.get("clock_style", "hm"))))
    sections.append({"title": "承诺与期限", "items": deadlines or ["没有未了的约定或期限"]})
    secrets = [f["text"] for f in known if f["visibility"] == "private"]
    sections.append({"title": "你知道的秘密", "items": secrets[-12:] or ["还没有"]})
    people = []
    for char in sorted(state["characters"].values(), key=lambda c: (c["id"] not in state["scene"]["present"], c["id"])):
        if char["id"] == player or char["tier"] == "background":
            continue
        if not SS.has_edge_either(state, player, char["id"]) and char["id"] not in state["scene"]["present"]:
            continue
        text = "%s，%d 岁，%s" % (char["name"], char["age"], char["public_role"])
        if char.get("appearance"):
            text += "。%s" % char["appearance"]
        people.append(text)
    sections.append({"title": "人物", "items": people or ["身边没有熟人"]})
    movers = [char["name"] for cid, char in sorted(state["characters"].items()) if cid in state["scene"]["present"] and cid != player and char["tier"] != "background" and SS.can_act(state, cid)]
    sections.append({"title": "谁可能主动出手", "items": movers or ["眼下没有人会主动出手"]})
    lead = director.pressure_lead(state, world)
    if lead:
        sections.append({"title": "下一幕的线索", "items": [lead + "。目前没有开启新的倒计时。"]})
    if state.get("epilogue_plaque"):
        plaque = director.visible_plaque(state["epilogue_plaque"])
        p_items = [plaque.get("summary") or "风波落定，关系铭刻成章。"]
        for bond in plaque.get("bonds") or ():
            verdict = bond.get("portrait") or bond.get("verdict") or ""
            p_items.append("%s（%s）：%s" % (bond["name"], bond["role"], verdict))
        sections.append({"title": "终局铭牌", "items": p_items})
    prefs = state["preferences"]
    settings = (
        ["%s：%s" % (label, "开" if prefs[key] else "关") for key, label in PREFERENCE_WORDS.items()]
        + (["智能松紧：开"] if prefs.get("smart_pacing") else [])
        + ["人称：%s" % {"second": "第二人称", "first": "第一人称", "third": "第三人称"}[prefs["person"]]]
        + [
            "配对偏好：%s" % meta.PREFERENCE_LABELS[prefs["npc_gender_preference"]],
            "节奏：%s" % meta.PACE_LABELS[prefs["pace"]],
            "尺度：%s" % meta.EXPLICITNESS_LABELS[prefs["explicitness"]],
        ]
    )
    voices = []
    for cid, entry in sorted(prefs.get("voice", {}).items()):
        if cid not in state["characters"]:
            continue
        voice = entry.get("voice", "surface") if isinstance(entry, dict) else (entry or "surface")
        if voice != "surface":
            voices.append("%s（%s）" % (_name(state, cid), "里层语态" if voice == "inner" else voice))
    if voices:
        settings.append("角色语态：%s" % "、".join(voices))
    sections.append({"title": "设置", "items": settings})
    return sections


DEBUG_RECENT_FACTS = 20


def review_page(state, content, level, offset):
    """Paginate boundary records and the pending schedule, never story text."""
    if level == "boundaries":
        total = len(state["safety"]["boundaries"])
        records = state["safety"]["boundaries"][offset:offset + 32]
    else:
        total = sum(e["state"] == "pending" for e in state["events"].values())
        records = CX.pending_events(state, content["world"], 32, offset=offset)
    items = []
    used = 0
    for row in records:
        used += CX.size_of(row) + 1
        # Leave space for the recovery notice, page fields and CLI envelope.
        if used > CX.FULL_LIMIT - 2048:
            if not items:
                return {"total": total, "offset": offset, "items": [], "next_offset": offset + 1 if offset + 1 < total else None,
                        "oversized_index": offset, "oversized_id": row["id"] if len(row["id"]) <= 40 else None,
                        "hint": "这一条记录过长，请用 export-save 核对原文"}
            break
        items.append(row)
    after = offset + len(items)
    return {"total": total, "offset": offset, "items": items, "next_offset": after if after < total else None}


def debug_view(state, content, save, recent, storage=None):
    """调试：结构化状态、最近提交、上下文体积、校验信息 (PRODUCT_SPEC 4.4).

    The per-turn state is shown whole; facts (never deleted, so unbounded) as
    counts plus the most recent ones. `storage` comes from the application.
    """
    from ..domain import state_check

    complete = FA.full_state(state)
    brief = CX.brief(complete, content, save)
    brief_bytes = CX.size_of(brief)
    full_bytes = brief_bytes if brief["depth"] == "full" else CX.size_of(CX.full(complete, content, save))
    facts = list(complete["facts"].values())
    facts.sort(key=FA.order)
    return {
        "revision": state["revision"],
        "turn": state["turn"],
        "digest": SS.digest(state),
        "state": {k: v for k, v in state.items() if k != "facts"},
        "facts": {
            "count": len(facts),
            "spreading": [f["id"] for f in facts if f.get("spreading")],
            "recent": facts[-DEBUG_RECENT_FACTS:],
        },
        "storage": storage or {},
        "recent_commits": recent,
        "brief_depth": brief["depth"],
        "context_bytes": {"brief": brief_bytes, "full": full_bytes},
        "state_problems": state_check.check_state(complete, content["world"], {tag["id"] for tag in content["tags"]}),
    }
