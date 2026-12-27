"""Full validation of a complete session state (import, debug view).

Everything the runtime reads without a default must be present and of the
right type; unknown fields are refused; every reference must resolve; the
global invariants must hold. Returns every problem with its JSON path.
"""

import re

from .. import STATE_SCHEMA_VERSION
from ..errors import INVALID_INPUT, detail
from ..schema import ID_PATTERN
from . import cards as C
from . import clock as CL
from . import invariants
from . import structure as ST
from .state import counter_number, visible_boundary

ID_PREFIXES = {"fact": "f", "event": "e", "leverage": "lv", "boundary": "b"}


def _valid_id(value, kind):
    prefix = ID_PREFIXES[kind]
    return isinstance(value, str) and value.startswith(prefix) and counter_number(value[len(prefix):]) is not None


def _integer(value):
    # Stored integers must fit SQLite's signed 64-bit INTEGER columns.
    return type(value) is int and -(2**63) <= value < 2**63

# field -> type check; required keys first, optional keys second
INT, STR, BOOL, LIST, DICT = "int", "str", "bool", "list", "dict"
TYPES = {
    INT: _integer,
    STR: lambda v: isinstance(v, str),
    BOOL: lambda v: isinstance(v, bool),
    LIST: lambda v: isinstance(v, list),
    DICT: lambda v: isinstance(v, dict),
    "num": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "str?": lambda v: v is None or isinstance(v, str),
    "int?": lambda v: v is None or _integer(v),
    "dict?": lambda v: v is None or isinstance(v, dict),
    "list?": lambda v: v is None or isinstance(v, list),
    "num?": lambda v: v is None or (isinstance(v, (int, float)) and not isinstance(v, bool)),
    "any": lambda v: True,
}
TYPE_NAMES = {INT: "64 位有符号整数", STR: "字符串", BOOL: "布尔", LIST: "数组", DICT: "对象", "num": "数字"}

TOP = (
    {
        "schema_version": INT, "session_id": "str?", "revision": INT, "turn": INT, "seed": INT, "rng_version": INT,
        "content_version": STR, "world_id": STR, "world_title": STR, "custom_world": BOOL, "mode": STR, "opening": DICT,
        "clock": DICT, "scene": DICT, "player_id": STR, "characters": DICT, "relationships": DICT, "facts": DICT,
        "events": DICT, "leverage": DICT, "pressure": "dict?", "preferences": DICT, "safety": DICT, "memory": DICT,
        "counters": DICT, "requests": DICT, "undo_floor": INT,
    },
    {"epilogue_plaque": "dict?"},
)
CLOCK = ({"day": INT, "minute": INT}, {})
SCENE = ({"id": STR, "location_id": STR, "present": LIST, "since": DICT, "responses": LIST}, {})
RESPONSE = ({"turn": INT, "npc_id": STR, "response": STR, "note": STR}, {})
CHARACTER = (
    {"id": STR, "name": STR, "age": INT, "gender": STR, "tier": STR, "adult_context": STR, "public_role": STR, "status": DICT},
    {
        "family": "str?", "given": "str?", "call": "str?", "title": "str?", "appearance": "str?", "background": "list?",
        "baseline": "str?", "decision": "dict?", "function": "str?", "identity": "dict?", "identity_id": "str?",
        "intimacy": "dict?", "line": "str?", "reputation": "str?", "resources": "list?", "risks": "list?", "schedule": "list?",
        "situation": "dict?", "social_position": "str?", "template_id": "str?", "voices": "dict?", "kin_of": "str?",
        "introduced_turn": "int?", "promoted_turn": "int?", "iconic_quotes": "list?",
    },
)
IDENTITY_CARD = (
    {"authority": STR, "resources": LIST, "limits": LIST, "exposure_risk": STR, "hidden_mismatch": STR},
    {"obligations": LIST},
)
DECISION_CARD = (
    {"core_value": STR, "current_goal": STR},
    {
        "goal_options": LIST,
        "pressure_responses": DICT,
        "withdrawal": STR,
        "relationship_stance": STR,
        "contrast": STR,
        "prefers": LIST,
        "avoids": LIST,
        "never": LIST,
    },
)
PRESSURE_RESPONSES_CARD = ({"low": STR, "mid": STR, "high": STR, "breaking": STR}, {})
INTIMACY_CARD = (
    {
        "desire_level": INT,
        "attraction_sources": LIST,
        "likes": LIST,
        "dislikes": LIST,
        "preconditions": LIST,
        "boundaries": LIST,
        "expression": STR,
        "self_control": INT,
        "desired_position": STR,
    },
    {},
)
VOICES_CARD = ({"surface": STR, "inner": STR}, {})
SITUATION_CARD = ({"trigger": STR, "pressure": STR, "exits": LIST}, {"deadline": "dict?"})
EXIT_CARD = ({"option": STR, "cost": STR}, {})
PRESSURE = (
    {"id": STR, "title": STR, "source": STR, "trigger": STR, "objective": STR, "choice": STR, "exits": LIST},
    {"location_modifier": "str?"},
)
PRESSURE_ARC = ({"act": INT, "used_ids": LIST}, {"completed": BOOL, "last_twist_turn": INT, "relayed_turn": INT})
TWIST_ENTRY = ({"category": STR, "text": STR, "day": INT, "turn": INT}, {"twist_id": "str?", "id": "str?"})
SCHEDULE_SLOT = ({"from": INT, "to": INT, "location_id": STR}, {})
STATUS = ({"location_id": "str?", "mood": "str?", "conditions": LIST}, {"grudge_level": INT, "shame_aftermath": INT})
CONDITION = ({"kind": STR, "text": STR, "until": "dict?"}, {"since_turn": "int?"})
FACT = (
    {"id": STR, "key": STR, "text": STR, "truth": BOOL, "known_by": LIST, "believed_by": LIST, "visibility": STR, "origin": STR, "turn": INT, "spreading": BOOL, "coord": LIST},
    {"spread_hops": INT, "source_fact_id": "str?", "channel_id": "str?", "milestone": BOOL, "location_id": "str?"},
)
EVENT = (
    {
        "id": STR, "kind": STR, "tier": STR, "title": STR, "text": "str?", "participants": LIST, "due": DICT, "probability": "num?",
        "dedupe_key": STR, "state": STR, "outcome": "str?", "created_turn": INT, "resolved_turn": "int?", "note": "str?", "coord": LIST,
    },
    {},
)
EDGE = ({"from": STR, "to": STR, "trust": INT, "tension": INT, "stage": STR, "history": LIST}, {})
HISTORY = ({"turn": INT, "change": STR, "reason": STR}, {"evidence": DICT})
LEVERAGE = (
    {"id": STR, "holder": STR, "subject": STR, "basis_fact_id": STR, "origin": STR, "state": STR, "created_turn": INT, "released_turn": "int?", "release_reason": "str?"},
    {},
)
PREFERENCES = (
    {"inner_view": BOOL, "assistant": BOOL, "offscreen_simulation": BOOL, "voice": DICT, "npc_gender_preference": STR, "person": STR, "pace": STR, "explicitness": STR},
    {"smart_pacing": BOOL},
)
VOICE = ({"voice": STR, "cause": STR, "since_turn": INT, "trigger": "str?"}, {"via": STR})
SAFETY = ({"paused": BOOL, "boundaries": LIST}, {})
BOUNDARY = ({"id": STR, "text": STR, "tags": LIST, "created_turn": INT}, {})
MEMORY = (
    {"turns": LIST, "chapters": LIST, "prologue": "str?", "open_action": "str?", "last_quotes": LIST},
    {"recent_micro_beats": LIST, "milestone_fact_ids": LIST},
)
MICRO_BEAT = (
    {"turn": INT, "clock": STR, "location": STR, "summary": STR, "quotes": LIST, "state_shifts": LIST, "open_action": STR},
    {},
)
MEMORY_TURN = ({"turn": INT, "day": INT, "mode": STR, "summary": STR, "open_action": STR, "quotes": LIST}, {"offscreen": LIST})
CHAPTER = ({"index": INT, "from_turn": INT, "to_turn": INT, "day": INT, "summary": STR}, {})
# chapter_requested_at is initialized to None in opening.py and unused at runtime;
# kept here for legacy snapshot and export compatibility.
COUNTERS = (
    {
        "next": DICT, "major_action_turn": DICT, "event_keys": DICT, "intimacy_evidence": DICT, "twists": DICT,
        "last_chapter_turn": INT, "chapter_count": INT, "chapter_requested_at": "int?", "offscreen_beat_turn": DICT,
    },
    {"pressure_arc": DICT, "quiet_turns": INT, "smart_spark_turn": INT, "intimate_seen": LIST, "last_batch_start_turn": INT},
)
NEXT = ({"fact": INT, "event": INT, "leverage": INT, "scene": INT, "boundary": INT}, {})
TWISTS = ({"auto_offered": BOOL, "accepted_days": LIST, "accepted": LIST}, {})
REQUESTS = ({"chapter_summary": BOOL, "prologue": BOOL, "twist_offer": "list?", "offscreen_beat_candidates": LIST}, {})
ARCHIVE_KINDS = ("turn", "event", "chapter", "prologue", "milestone")
MILESTONE = ({"id": STR, "clock_label": STR, "title": STR, "state_zlib": STR}, {"turn": INT, "kinds": LIST})


class _Checker:
    def __init__(self):
        self.problems = []

    def bad(self, path, reason, hint=None):
        self.problems.append(detail(path, reason, hint, INVALID_INPUT))

    def shape(self, value, spec, path):
        """Check one object against (required, optional); return it if usable."""
        if not isinstance(value, dict):
            self.bad(path, "应为对象")
            return None
        required, optional = spec
        ok = True
        for key, kind in required.items():
            if key not in value:
                self.bad("%s.%s" % (path, key), "缺少字段")
                ok = False
            elif not TYPES[kind](value[key]):
                self.bad("%s.%s" % (path, key), "类型不对，应为%s" % TYPE_NAMES.get(kind.rstrip("?"), kind))
                ok = False
        for key, kind in optional.items():
            if key in value and not TYPES[kind](value[key]):
                self.bad("%s.%s" % (path, key), "类型不对，应为%s" % TYPE_NAMES.get(kind.rstrip("?"), kind))
                ok = False
        for key in value:
            if key not in required and key not in optional:
                self.bad("%s.%s" % (path, key), "未知字段")
                ok = False
        return value if ok else None

    def each(self, items, spec, path):
        out = []
        for index, item in enumerate(items):
            checked = self.shape(item, spec, "%s[%d]" % (path, index))
            if checked is not None:
                out.append((index, checked))
        return out

    def ids(self, values, known, path, what="角色"):
        if not isinstance(values, list):
            self.bad(path, "应为数组")
            return
        for index, cid in enumerate(values):
            if not isinstance(cid, str):
                self.bad("%s[%d]" % (path, index), "类型不对，应为字符串")
            elif cid not in known:
                self.bad("%s[%d]" % (path, index), "%s不存在：%s" % (what, cid))

    def str_list(self, values, path):
        if not isinstance(values, list):
            self.bad(path, "应为数组")
            return
        for index, item in enumerate(values):
            if not isinstance(item, str):
                self.bad("%s[%d]" % (path, index), "类型不对，应为字符串")

    def coord(self, value, path):
        if not isinstance(value, list) or len(value) != 2 or not TYPES[INT](value[0]) or not TYPES[INT](value[1]):
            self.bad(path, "随机坐标应为两个整数的数组")

    def int_map(self, value, path):
        if not isinstance(value, dict):
            self.bad(path, "应为对象")
            return
        for key, item in value.items():
            if not isinstance(key, str) or not TYPES[INT](item):
                self.bad("%s.%s" % (path, key), "类型不对，应为整数")

    def clock(self, value, path):
        clock = self.shape(value, CLOCK, path)
        if clock is not None and not (clock["day"] >= 1 and 0 <= clock["minute"] < ST.MINUTES_PER_DAY):
            self.bad(path, "时钟越界")


def check_state(state, world=None, tag_ids=None):
    """Every problem of a complete state (facts as a dict). `world` is the
    content snapshot's world pack, for location references."""
    c = _Checker()
    if c.shape(state, TOP, "$") is None:
        if not isinstance(state, dict):
            return c.problems
    if not TYPES[INT](state.get("schema_version")) or state["schema_version"] != STATE_SCHEMA_VERSION:
        c.bad("$.schema_version", "状态格式应为 %d" % STATE_SCHEMA_VERSION)
    for key in ("revision", "turn", "undo_floor"):
        if TYPES[INT](state.get(key)) and state[key] < 1:
            c.bad("$." + key, "必须 ≥ 1")
    if TYPES[INT](state.get("revision")) and state["revision"] > ST.MAX_REVISION:
        c.bad("$.revision", "超过 expected_revision 可使用的范围")
    if TYPES[INT](state.get("undo_floor")) and TYPES[INT](state.get("turn")) and state["undo_floor"] > state["turn"]:
        c.bad("$.undo_floor", "不能晚于当前回合")
    if state.get("mode") not in ("daily", "pressure"):
        c.bad("$.mode", "模式只能是 daily 或 pressure")
    c.clock(state.get("clock"), "$.clock")
    locations = None
    if world is not None:
        raw = world.get("locations") if isinstance(world, dict) else None
        if not isinstance(raw, list):
            c.bad("$.world.locations", "应为地点数组")
        elif all(isinstance(loc, dict) and isinstance(loc.get("id"), str) for loc in raw):
            locations = {loc["id"] for loc in raw}
        else:
            for i, loc in enumerate(raw):
                if not isinstance(loc, dict) or not isinstance(loc.get("id"), str):
                    c.bad("$.world.locations[%d].id" % i, "应为地点 ID")

    characters = state.get("characters") if isinstance(state.get("characters"), dict) else {}
    known = set(characters)
    player = state.get("player_id")
    player_known = isinstance(player, str) and player in known
    for cid, char in characters.items():
        path = "$.characters.%s" % cid
        if isinstance(char, dict):
            safety = invariants.underage_problem(cid, char.get("age"), "$")
            if safety:
                c.problems.append(safety)
        char = c.shape(char, CHARACTER, path)
        if char is None:
            continue
        if char["id"] != cid:
            c.bad(path + ".id", "ID 与键不一致")
        if char["tier"] not in ST.TIERS:
            c.bad(path + ".tier", "层级非法")
        if char["gender"] not in ST.GENDERS:
            c.bad(path + ".gender", "性别非法")
        status = c.shape(char["status"], STATUS, path + ".status")
        if status is not None:
            if locations is not None and status["location_id"] is not None and status["location_id"] not in locations:
                c.bad(path + ".status.location_id", "地点不在内容快照中：%s" % status["location_id"])
            for index, cond in c.each(status["conditions"], CONDITION, path + ".status.conditions"):
                cpath = "%s.status.conditions[%d]" % (path, index)
                if cond["kind"] not in ST.CONDITION_KINDS:
                    c.bad(cpath + ".kind", "状况类型非法")
                if cond["until"] is not None:
                    c.clock(cond["until"], cpath + ".until")
        if char.get("schedule") is not None:
            for index, slot in c.each(char["schedule"], SCHEDULE_SLOT, path + ".schedule"):
                spath = "%s.schedule[%d]" % (path, index)
                if not (0 <= slot["from"] < ST.MINUTES_PER_DAY):
                    c.bad(spath + ".from", "日程开始分钟越界")
                if not (0 <= slot["to"] < ST.MINUTES_PER_DAY):
                    c.bad(spath + ".to", "日程结束分钟越界")
                if locations is not None and slot["location_id"] not in locations:
                    c.bad(spath + ".location_id", "地点不在内容快照中：%s" % slot["location_id"])
        if "kin_of" in char and char["kin_of"] is not None and char["kin_of"] not in known:
            c.bad(path + ".kin_of", "角色不存在：%s" % char["kin_of"])
        for lkey in ("resources", "risks", "background", "iconic_quotes"):
            if char.get(lkey) is not None:
                c.str_list(char[lkey], "%s.%s" % (path, lkey))
        if player_known and cid != player and char["tier"] in ST.TIERS:
            for missing in C.missing_for_tier(char["tier"], char):
                c.bad("%s.%s" % (path, missing), "%s 层级的角色缺少 %s" % (char["tier"], missing))
        if char.get("identity") is not None:
            ident = c.shape(char["identity"], IDENTITY_CARD, path + ".identity")
            if ident is not None:
                for lkey in ("resources", "limits", "obligations"):
                    if lkey in ident:
                        c.str_list(ident[lkey], "%s.identity.%s" % (path, lkey))
        if char.get("decision") is not None:
            dec = c.shape(char["decision"], DECISION_CARD, path + ".decision")
            if dec is not None:
                if "pressure_responses" in dec:
                    c.shape(dec["pressure_responses"], PRESSURE_RESPONSES_CARD, path + ".decision.pressure_responses")
                for lkey in ("goal_options", "prefers", "avoids", "never"):
                    if lkey in dec:
                        c.str_list(dec[lkey], "%s.decision.%s" % (path, lkey))
        if char.get("intimacy") is not None:
            intim = c.shape(char["intimacy"], INTIMACY_CARD, path + ".intimacy")
            if intim is not None:
                for nkey in ("desire_level", "self_control"):
                    if not (0 <= intim[nkey] <= 5):
                        c.bad("%s.intimacy.%s" % (path, nkey), "数值超出 0..5 范围")
                for lkey in C.INTIMACY_LISTS:
                    c.str_list(intim[lkey], "%s.intimacy.%s" % (path, lkey))
        if char.get("voices") is not None:
            c.shape(char["voices"], VOICES_CARD, path + ".voices")
        if char.get("situation") is not None:
            sit = c.shape(char["situation"], SITUATION_CARD, path + ".situation")
            if sit is not None:
                c.each(sit["exits"], EXIT_CARD, path + ".situation.exits")
                if sit.get("deadline") is not None:
                    c.clock(sit["deadline"], path + ".situation.deadline")
    if isinstance(state.get("player_id"), str) and state["player_id"] not in known:
        c.bad("$.player_id", "玩家角色不存在")

    scene = c.shape(state.get("scene"), SCENE, "$.scene")
    if scene is not None:
        c.ids(scene["present"], known, "$.scene.present")
        c.clock(scene["since"], "$.scene.since")
        if locations is not None and scene["location_id"] not in locations:
            c.bad("$.scene.location_id", "地点不在内容快照中：%s" % scene["location_id"])
        for index, response in c.each(scene["responses"], RESPONSE, "$.scene.responses"):
            if response["response"] not in ST.RESPONSES:
                c.bad("$.scene.responses[%d].response" % index, "回应类型非法")

    facts = state.get("facts") if isinstance(state.get("facts"), dict) else {}
    for fid, fact in facts.items():
        path = "$.facts.%s" % fid
        if not _valid_id(fid, "fact"):
            c.bad(path, "事实 ID 格式非法，应为 f 加正整数（如 f1）")
        fact = c.shape(fact, FACT, path)
        if fact is None:
            continue
        if fact["id"] != fid:
            c.bad(path + ".id", "ID 与键不一致")
        if fact["visibility"] not in ST.FACT_VISIBILITY:
            c.bad(path + ".visibility", "可见度非法")
        if fact["origin"] not in ST.FACT_ORIGINS:
            c.bad(path + ".origin", "来源非法")
        c.ids(fact["known_by"], known, path + ".known_by")
        c.ids(fact["believed_by"], known, path + ".believed_by")
        c.coord(fact["coord"], path + ".coord")
        if fact.get("source_fact_id") is not None and fact["source_fact_id"] not in facts:
            c.bad(path + ".source_fact_id", "事实不存在：%s" % fact["source_fact_id"])

    events = state.get("events") if isinstance(state.get("events"), dict) else {}
    for eid, event in events.items():
        path = "$.events.%s" % eid
        if not _valid_id(eid, "event"):
            c.bad(path, "事件 ID 格式非法，应为 e 加正整数（如 e1）")
        event = c.shape(event, EVENT, path)
        if event is None:
            continue
        if event["id"] != eid:
            c.bad(path + ".id", "ID 与键不一致")
        base, sep, suffix = event["dedupe_key"].partition("#")
        if not base or (sep and counter_number(suffix) is None):
            c.bad(path + ".dedupe_key", "事件去重键应为非空键，重复次数须为 # 加正整数")
        if event["kind"] not in ST.EVENT_KINDS:
            c.bad(path + ".kind", "事件类型非法")
        if event["tier"] not in ST.EVENT_TIERS:
            c.bad(path + ".tier", "事件层级非法")
        if event["state"] not in ST.EVENT_STATES:
            c.bad(path + ".state", "事件状态非法")
        if event["kind"] == "chance":
            prob = event["probability"]
            if prob is None or not (0 < prob < 1):
                c.bad(path + ".probability", "概率事件的 probability 必须在 (0, 1) 之间")
        elif event["probability"] is not None:
            c.bad(path + ".probability", "只有 chance 事件带 probability")
        c.ids(event["participants"], known, path + ".participants")
        c.clock(event["due"], path + ".due")
        c.coord(event["coord"], path + ".coord")

    relationships = state.get("relationships") if isinstance(state.get("relationships"), dict) else {}
    for key, edge in relationships.items():
        path = "$.relationships.%s" % key
        edge = c.shape(edge, EDGE, path)
        if edge is None:
            continue
        if key != "%s>%s" % (edge["from"], edge["to"]):
            c.bad(path, "关系键与端点不一致")
        c.ids([edge["from"], edge["to"]], known, path + ".ends")
        if edge["stage"] not in ST.STAGES:
            c.bad(path + ".stage", "阶段非法")
        c.each(edge["history"], HISTORY, path + ".history")

    leverage = state.get("leverage") if isinstance(state.get("leverage"), dict) else {}
    for lid, lv in leverage.items():
        path = "$.leverage.%s" % lid
        if not _valid_id(lid, "leverage"):
            c.bad(path, "把柄 ID 格式非法，应为 lv 加正整数（如 lv1）")
        lv = c.shape(lv, LEVERAGE, path)
        if lv is None:
            continue
        if lv["id"] != lid:
            c.bad(path + ".id", "ID 与键不一致")
        if lv["state"] not in ("active", "released"):
            c.bad(path + ".state", "把柄状态非法")
        c.ids([lv["holder"], lv["subject"]], known, path + ".parties")
        if lv["basis_fact_id"] not in facts:
            c.bad(path + ".basis_fact_id", "事实不存在：%s" % lv["basis_fact_id"])

    if state.get("pressure") is not None:
        pressure = c.shape(state["pressure"], PRESSURE, "$.pressure")
        if pressure is not None:
            c.each(pressure["exits"], EXIT_CARD, "$.pressure.exits")
    prefs = c.shape(state.get("preferences"), PREFERENCES, "$.preferences")
    if prefs is not None:
        if prefs["person"] not in ST.PERSONS:
            c.bad("$.preferences.person", "人称设置非法")
        if prefs["pace"] not in ST.PACES:
            c.bad("$.preferences.pace", "节奏设置非法")
        if prefs["explicitness"] not in ST.EXPLICITNESS:
            c.bad("$.preferences.explicitness", "尺度设置非法")
        if prefs["npc_gender_preference"] not in ST.NPC_GENDER_PREFERENCES:
            c.bad("$.preferences.npc_gender_preference", "配对偏好非法")
        for npc, entry in prefs["voice"].items():
            vpath = "$.preferences.voice.%s" % npc
            if npc not in known:
                c.bad(vpath, "角色不存在：%s" % npc)
            ventry = c.shape(entry, VOICE, vpath)
            if ventry is not None:
                if ventry["voice"] not in ("surface", "inner"):
                    c.bad(vpath + ".voice", "语态非法")
                if ventry["cause"] not in ("player_request", "npc_self", "revert"):
                    c.bad(vpath + ".cause", "语态切换原因非法")
                if ventry["trigger"] is not None and ventry["trigger"] not in ("alone", "drunk", "breakdown", "exposed"):
                    c.bad(vpath + ".trigger", "语态触发因素非法")
    safety = c.shape(state.get("safety"), SAFETY, "$.safety")
    boundary_ids = set()
    if safety is not None:
        for index, bnd in c.each(safety["boundaries"], BOUNDARY, "$.safety.boundaries"):
            path = "$.safety.boundaries[%d]" % index
            bid = bnd["id"]
            if not _valid_id(bid, "boundary") or bid in boundary_ids:
                c.bad(path + ".id", "边界 ID 非法或重复，应为 b 加正整数")
            boundary_ids.add(bid)
            if not visible_boundary(bnd["text"]):
                c.bad(path + ".text", "边界需要保留玩家原话")
            c.str_list(bnd["tags"], path + ".tags")
            if not bnd["tags"]:
                c.bad(path + ".tags", "边界至少需要一个标签，无对应标签时用 custom")
            if tag_ids is not None:
                for j, tag in enumerate(bnd["tags"]):
                    if isinstance(tag, str) and tag not in tag_ids:
                        c.bad("%s.tags[%d]" % (path, j), "边界标签不在内容快照中")
    memory = c.shape(state.get("memory"), MEMORY, "$.memory")
    if memory is not None:
        c.str_list(memory["last_quotes"], "$.memory.last_quotes")
        for index, mturn in c.each(memory["turns"], MEMORY_TURN, "$.memory.turns"):
            c.str_list(mturn["quotes"], "$.memory.turns[%d].quotes" % index)
        c.each(memory["chapters"], CHAPTER, "$.memory.chapters")
        if "recent_micro_beats" in memory:
            for index, mb in c.each(memory["recent_micro_beats"], MICRO_BEAT, "$.memory.recent_micro_beats"):
                c.str_list(mb["quotes"], "$.memory.recent_micro_beats[%d].quotes" % index)
                c.str_list(mb["state_shifts"], "$.memory.recent_micro_beats[%d].state_shifts" % index)
        if "milestone_fact_ids" in memory:
            c.str_list(memory["milestone_fact_ids"], "$.memory.milestone_fact_ids")
    counters = c.shape(state.get("counters"), COUNTERS, "$.counters")
    if counters is not None:
        nxt = c.shape(counters["next"], NEXT, "$.counters.next")
        tw = c.shape(counters["twists"], TWISTS, "$.counters.twists")
        if tw is not None:
            for index, day_val in enumerate(tw["accepted_days"]):
                if not TYPES[INT](day_val):
                    c.bad("$.counters.twists.accepted_days[%d]" % index, "类型不对，应为整数")
            c.each(tw["accepted"], TWIST_ENTRY, "$.counters.twists.accepted")
        c.int_map(counters["major_action_turn"], "$.counters.major_action_turn")
        c.int_map(counters["offscreen_beat_turn"], "$.counters.offscreen_beat_turn")
        c.int_map(counters["event_keys"], "$.counters.event_keys")
        if "pressure_arc" in counters:
            arc = c.shape(counters["pressure_arc"], PRESSURE_ARC, "$.counters.pressure_arc")
            if arc is not None:
                c.str_list(arc["used_ids"], "$.counters.pressure_arc.used_ids")
        if "intimate_seen" in counters:
            c.str_list(counters["intimate_seen"], "$.counters.intimate_seen")
        for npc_k, bucket in counters["intimacy_evidence"].items():
            bpath = "$.counters.intimacy_evidence.%s" % npc_k
            if not isinstance(bucket, dict):
                c.bad(bpath, "应为对象")
                continue
            for ev_key, ev_turns in bucket.items():
                if not isinstance(ev_turns, list) or not all(TYPES[INT](t) for t in ev_turns):
                    c.bad("%s.%s" % (bpath, ev_key), "应为整数数组")
        if nxt is not None:
            for kind in NEXT[0]:
                if nxt[kind] < 1:
                    c.bad("$.counters.next.%s" % kind, "ID 计数必须 ≥ 1")
            for kind, table in (("fact", facts), ("event", events), ("leverage", leverage), ("boundary", boundary_ids)):
                prefix = ID_PREFIXES[kind]
                used = [
                    int(i[len(prefix) :])
                    for i in table
                    if _valid_id(i, kind)
                ]
                if used and max(used) >= nxt[kind]:
                    c.bad("$.counters.next.%s" % kind, "ID 计数小于或等于已用的 ID")
    requests = c.shape(state.get("requests"), REQUESTS, "$.requests")
    if requests is not None:
        c.ids(requests["offscreen_beat_candidates"], known, "$.requests.offscreen_beat_candidates")
    if not c.problems:
        # the global invariants read everything above; only run them on a sound shape
        for problem in invariants.check(state, prefix="$"):
            c.problems.append(problem)
        now = CL.to_abs(state["clock"])
        if CL.to_abs(state["scene"]["since"]) > now:
            c.bad("$.scene.since", "场景开始时间晚于现在")
    return c.problems


def check_archive(items, current_turn=None):
    c = _Checker()
    if not isinstance(items, list):
        c.bad("$.archive", "应为数组")
        return c.problems
    seen = set()
    seen_turns = set()
    for index, item in enumerate(items):
        path = "$.archive[%d]" % index
        item = c.shape(item, ({"kind": STR, "turn": "int?", "payload": DICT}, {}), path)
        if item is None:
            continue
        if item["kind"] not in ARCHIVE_KINDS:
            c.bad(path + ".kind", "归档类型非法")
        if item["kind"] != "milestone":
            continue
        turn = item["turn"]
        if turn is None or turn < 1 or (TYPES[INT](current_turn) and turn > current_turn):
            c.bad(path + ".turn", "命运锚点不在已游玩的回合内")
        elif turn in seen_turns:
            c.bad(path + ".turn", "同一回合只能有一个命运锚点")
        seen_turns.add(turn)
        payload = item["payload"]
        c.shape(payload, MILESTONE, path + ".payload")
        mid = payload.get("id")
        if isinstance(mid, str):
            if not re.fullmatch(ID_PATTERN, mid) or mid in seen:
                c.bad(path + ".payload.id", "命运锚点 ID 非法或重复")
            seen.add(mid)
        if _integer(payload.get("turn")) and payload["turn"] != turn:
            c.bad(path + ".payload.turn", "与归档回合不一致")
        if isinstance(payload.get("kinds"), list):
            c.str_list(payload["kinds"], path + ".payload.kinds")
    return c.problems
