"""Operations the model submits (DATA_CONTRACTS.md section 6.1).

Each operation has a shape spec (used for validation and for the generated
references/operations.md) and a handler. A handler first collects every
problem for its operation; only when there are none does it change the
working copy. Operations apply in order; later ones see earlier effects.
"""

from .. import schema as S
from ..errors import INVARIANT_VIOLATION, NOT_FOUND, SAFETY_BLOCK, detail
from . import clock as CL
from . import facts as FA
from . import opening
from . import rng
from . import settlement
from . import simulation
from . import state as SS
from . import structure as ST
from .text import split_name

F = S.Field
FACT_KEY = S.Str(1, 80, r"[a-z0-9_]+(\.[a-z0-9_#]+){0,5}", "点分的 ASCII 小写键，例如 lin_wan.secret.press")
DEDUPE_KEY = S.Str(1, 80, r"[a-z0-9_]+(\.[a-z0-9_]+){0,5}", "点分的 ASCII 小写键（不含 #），例如 harbor.shift.handover")
CLOCK = S.Obj({"day": F(S.Int(1, 100000)), "minute": F(S.Int(0, 1439))}, name="游戏时钟")
CONDITION = S.Obj(
    {
        "kind": F(S.Enum(*ST.CONDITION_KINDS)),
        "text": F(S.Str(1, 40)),
        "minutes": F(S.Nullable(S.Int(1, ST.MAX_ADVANCE_MINUTES)), required=False, default=None),
    },
    name="状况",
)


def _op(name, fields, desc):
    spec = {"op": F(S.Enum(name))}
    spec.update(fields)
    return S.Obj(spec, desc=desc, name=name)


SPECS = {}
DESCRIPTIONS = {}
HANDLERS = {}


def register(name, fields, desc, branch=True):
    def wrap(func):
        SPECS[name] = _op(name, fields, desc)
        DESCRIPTIONS[name] = desc
        HANDLERS[name] = (func, branch)
        return func

    return wrap


class TurnContext:
    """Mutable bookkeeping for one commit, over a working copy of the state."""

    def __init__(self, state, world, commit, hooks=None):
        self.state = state
        self.world = world
        self.commit = commit
        self.mode = commit["action_mode"]
        self.authorized = commit["player_authorized"]
        self.turn = SS.increment(state["turn"], "turn")
        self.errors = []
        self.applied = []
        self.resolved_events = []
        self.settlements = []
        self.roll_index = 0
        self.responses = {}
        self.actors = set()
        self.observable = False
        self.time_ops = 0
        self.trust_start = {}
        self.stage_pairs = set()
        self.player_moved = False
        self.new_characters = []
        self.hooks = hooks or {}
        self.in_beat = None
        self.moved = {}
        self.card_ops = {}
        self.fact_index = 0
        self.event_index = 0
        self.beats = []
        self.beat_npcs = set()
        self.beats_after_time = set()  # beats written after this commit's time skip
        self.required_beats = []
        self.beat_candidates = set(state["requests"].get("offscreen_beat_candidates") or [])
        self.accepted_twist = None
        # Ids reserved by the world pack: never reused for new characters.
        self.world_ids = {t["id"] for t in world.get("character_templates", [])} | {b["id"] for b in world.get("background_cast", [])}

    def fact_coord(self):
        self.fact_index += 1
        return [self.turn, self.fact_index]

    def event_coord(self):
        self.event_index += 1
        return [self.turn, self.event_index]

    def error(self, path, reason, hint=None, code=INVARIANT_VIOLATION):
        self.errors.append(detail(path, reason, hint, code))

    def name(self, cid):
        char = self.state["characters"].get(cid)
        return char["name"] if char else cid

    def frozen(self):
        return not self.state["preferences"]["offscreen_simulation"]


def _is_standby(ctx, cid):
    return cid not in ctx.state["characters"] and any(t["id"] == cid for t in ctx.world.get("character_templates", []))


def _standby_block(ctx, cid, path):
    tags = opening.standby_conflicts(ctx.state, ctx.world).get(cid)
    if not tags:
        return None
    safety = check_safety_tags(ctx.state, tags)
    if safety:
        return dict(safety[0], path=path)
    return detail(path, "待命角色 %s 命中开局排除标签：%s" % (cid, "、".join(sorted(tags))),
                  "改用当前上下文中允许的人物或转折", INVARIANT_VIOLATION)


def _activate_standby(ctx, cid):
    if cid not in ctx.state["characters"]:
        if opening.instantiate_standby(ctx.state, ctx.world, cid, turn=ctx.turn, fact_coord=ctx.fact_coord) is not None:
            ctx.new_characters.append(cid)
            return True
    return False


def _need_character(ctx, cid, path, errs, npc=False, allow_standby=False):
    if cid not in ctx.state["characters"]:
        if block := _standby_block(ctx, cid, path):
            errs.append(block)
            return False
        if _is_standby(ctx, cid):
            if allow_standby:
                return True
            errs.append(detail(path, "角色尚未登场激活：%s" % cid, "该角色在待命阵容 standby_cast 中，请先用 enter_scene 让其登场激活", NOT_FOUND))
            return False
        else:
            errs.append(detail(path, "角色不存在：%s" % cid, "用上下文里列出的角色 ID；新角色先 introduce_character", NOT_FOUND))
            return False
    if npc and cid == ctx.state["player_id"]:
        errs.append(detail(path, "这里需要 NPC，不能是玩家角色", None, INVARIANT_VIOLATION))
        return False
    return True


def _basis(ctx, npc_id, fact_ids, path, errs):
    for index, fid in enumerate(fact_ids):
        if fid not in ctx.state["facts"]:
            errs.append(detail("%s[%d]" % (path, index), "事实不存在：%s" % fid, None, NOT_FOUND))
        elif not SS.knows(ctx.state, npc_id, fid):
            errs.append(
                detail(
                    "%s[%d]" % (path, index),
                    "%s 不知道事实 %s，不能以它为依据" % (ctx.name(npc_id), fid),
                    "NPC 只能依据自己知道或误信的事实行动；先让信息以合理途径传到对方",
                    INVARIANT_VIOLATION,
                )
            )


def _absent_actor_ok(ctx, npc_id, path, errs):
    if not SS.is_present(ctx.state, npc_id) and ctx.frozen() and ctx.in_beat is None:
        errs.append(detail(path, "离屏推演已冻结，不在场的 %s 不能行动" % ctx.name(npc_id), "等玩家打开离屏推演，或让对方先登场", INVARIANT_VIOLATION))
        return False
    return True


def _flush(ctx, errs):
    if errs:
        ctx.errors.extend(errs)
        return False
    return True


# ---------------------------------------------------------------------------
# time


@register(
    "advance_time",
    {
        "minutes": F(S.Int(1, ST.MAX_ADVANCE_MINUTES), required=False),
        "until": F(S.Enum("morning", "noon", "evening", "night", "next_morning"), required=False),
        "days": F(S.Int(1, 30), required=False),
    },
    "推进游戏时钟：minutes / until / days 三选一；触发到期事件与状态到期结算。没有此操作时时钟默认推进 3 分钟",
    branch=False,
)
def op_advance_time(ctx, op, path):
    errs = []
    given = [k for k in ("minutes", "until", "days") if k in op]
    if len(given) != 1:
        errs.append(detail(path, "minutes、until、days 必须且只能给一个", None, INVARIANT_VIOLATION))
    ctx.time_ops += 1
    if ctx.time_ops > 1:
        errs.append(detail(path, "一个回合最多一个 advance_time", "把两段时间合并成一次推进", INVARIANT_VIOLATION))
    if not errs:
        minutes = settlement.minutes_for(ctx.state["clock"], op)
        target_abs = CL.to_abs(CL.add_minutes(ctx.state["clock"], minutes))
        for ev in ctx.state["events"].values():
            if ev["state"] == "pending" and ev["created_turn"] == ctx.turn and CL.to_abs(ev["due"]) <= target_abs:
                errs.append(
                    detail(
                        path,
                        "本回合新建的事件 %s（%s）不能在同一回合的时间推进中直接过期" % (ev["id"], ev["title"]),
                        "把 advance_time 放在 event_create 之前，或延长事件的到期时间",
                        INVARIANT_VIOLATION,
                    )
                )
    if not _flush(ctx, errs):
        return
    advance(ctx, minutes)


def advance(ctx, minutes, default=False):
    report = settlement.advance(ctx.state, minutes, ctx.turn, ctx.hooks)
    report["default"] = default
    offscreen = report.get("offscreen") or {}
    if offscreen.get("required"):
        offscreen_newcomers = any(cid not in ctx.state["scene"]["present"] for cid in ctx.new_characters)
        # Someone introduced or promoted in this commit has no skipped time to
        # account for, wherever the skip sits in the operation list.
        offscreen["required"] = [npc for npc in offscreen["required"] if npc not in ctx.new_characters]
        # Default +3m micro-crossing midnight only requests next-turn chapter_summary
        # via crossed_day without rejecting for absent NPCs' long-span offscreen_beat.
        if default and minutes < ST.SCENE_BREAK_MINUTES and not offscreen_newcomers:
            offscreen["required"] = []
    report["preview"] = simulation.preview_payload(ctx.state, ctx.world, report)
    for npc in offscreen.get("required", []):
        if npc not in ctx.required_beats:
            ctx.required_beats.append(npc)
    ctx.beat_candidates |= set(offscreen.get("required", [])) | set(offscreen.get("candidates", []))
    ctx.settlements.append(report)
    ctx.resolved_events.extend(report["resolved_events"])
    # a skip long enough to start a new scene is itself a change the player sees: a fast-forward
    # is advance_time plus the beats asked for, and none are asked when the world is frozen
    # or everyone is here (RUNTIME_PROTOCOL 6.4)
    if report["scene"]:
        ctx.observable = True
    ctx.applied.append(
        {
            "op": "advance_time",
            "minutes": minutes,
            "default": default,
            "clock": dict(ctx.state["clock"]),
            "label": SS.clock_label(ctx.state, ctx.world),
            "new_scene": bool(report["scene"]),
        }
    )
    return report


# ---------------------------------------------------------------------------
# scene


@register(
    "move",
    {"character_id": F(S.Id()), "location_id": F(S.Id())},
    "角色移动到地点。玩家移动需要 result/attempt 模式并带 player_authorized；玩家换地点即换场景",
)
def op_move(ctx, op, path):
    errs = []
    cid, lid = op["character_id"], op["location_id"]
    if not _need_character(ctx, cid, path + ".character_id", errs):
        return _flush(ctx, errs)
    if SS.location(ctx.world, lid) is None:
        errs.append(detail(path + ".location_id", "地点不在本局快照中：%s" % lid, "用上下文地点列表里的 ID", NOT_FOUND))
    is_player = cid == ctx.state["player_id"]
    if is_player:
        if ctx.mode not in ("result", "attempt") or not ctx.authorized:
            errs.append(detail(path, "玩家角色的移动只能出现在 result/attempt 模式并带 player_authorized: true", "继续/等待回合里玩家角色不移动", INVARIANT_VIOLATION))
        if lid == ctx.state["scene"]["location_id"]:
            errs.append(detail(path + ".location_id", "玩家已经在这里", None, INVARIANT_VIOLATION))
    else:
        _absent_actor_ok(ctx, cid, path, errs)
    if not _flush(ctx, errs):
        return
    char = ctx.state["characters"][cid]
    was_loc = char["status"]["location_id"]
    char["status"]["location_id"] = lid
    scene = ctx.state["scene"]
    was_present = cid in scene["present"]
    if is_player:
        scene["location_id"] = lid
        # NPCs who went ahead to the same place earlier in this commit are there.
        scene["present"] = [ctx.state["player_id"]] + [n for n, where in ctx.moved.items() if where == lid]
        settlement.new_scene(ctx.state, "location")
        ctx.player_moved = True
    else:
        if ctx.in_beat is None:
            ctx.moved[cid] = lid
            if lid == scene["location_id"]:
                if cid not in scene["present"]:
                    scene["present"].append(cid)
            elif cid in scene["present"]:
                scene["present"].remove(cid)
        ctx.actors.add(cid)
        if lid != was_loc or (cid in scene["present"]) != was_present:
            ctx.observable = True
    ctx.applied.append({"op": "move", "character_id": cid, "location_id": lid})


@register("enter_scene", {"character_id": F(S.Id())}, "角色登场，加入当前场景（已在世界 standby_cast 中的待命角色直接 enter_scene 即可自动激活完整人物卡，勿误调 introduce_character）")
def op_enter_scene(ctx, op, path):
    errs = []
    cid = op["character_id"]
    if _need_character(ctx, cid, path + ".character_id", errs, npc=True, allow_standby=True) and SS.is_present(ctx.state, cid):
        errs.append(detail(path + ".character_id", "%s 已经在场" % ctx.name(cid), None, INVARIANT_VIOLATION))
    if not _flush(ctx, errs):
        return
    if cid not in ctx.state["characters"] and not _activate_standby(ctx, cid):
        ctx.error(path + ".character_id", "待命角色当前不可用", "从完整上下文的 standby_cast 中选择")
        return
    ctx.state["scene"]["present"].append(cid)
    ctx.state["characters"][cid]["status"]["location_id"] = ctx.state["scene"]["location_id"]
    # A template without a matching backstory can still speak to the player.
    # Only an actual meeting creates this link, never an offstage activation.
    player = ctx.state["player_id"]
    if ctx.state["characters"][cid].get("template_id") and not SS.has_edge_either(ctx.state, cid, player):
        for a, b in ((player, cid), (cid, player)):
            ctx.state["relationships"][SS.edge_key(a, b)] = {
                "from": a, "to": b, "trust": 0, "tension": 0, "stage": "stranger",
                "history": [{"turn": ctx.turn, "change": "init", "reason": "两人在这里碰面。"}],
            }
    ctx.moved.pop(cid, None)
    ctx.observable = True
    ctx.applied.append({"op": "enter_scene", "character_id": cid})


@register(
    "exit_scene",
    {"character_id": F(S.Id()), "to_location_id": F(S.Nullable(S.Id()), required=False, default=None)},
    "角色离场；可写去向地点。玩家角色用 move",
)
def op_exit_scene(ctx, op, path):
    errs = []
    cid = op["character_id"]
    if _need_character(ctx, cid, path + ".character_id", errs, npc=True) and not SS.is_present(ctx.state, cid):
        errs.append(detail(path + ".character_id", "%s 不在场" % ctx.name(cid), None, INVARIANT_VIOLATION))
    target = op["to_location_id"]
    if target is not None and SS.location(ctx.world, target) is None:
        errs.append(detail(path + ".to_location_id", "地点不在本局快照中：%s" % target, None, NOT_FOUND))
    if not _flush(ctx, errs):
        return
    ctx.state["scene"]["present"].remove(cid)
    if target is not None:
        ctx.state["characters"][cid]["status"]["location_id"] = target
    ctx.moved.pop(cid, None)
    ctx.observable = True
    ctx.applied.append({"op": "exit_scene", "character_id": cid, "to_location_id": target})


# ---------------------------------------------------------------------------
# NPC


@register(
    "npc_response",
    {
        "npc_id": F(S.Id()),
        "response": F(S.Enum(*ST.RESPONSES)),
        "note": F(S.Str(1, 80)),
        "basis_fact_ids": F(S.List(S.Id(), max_items=8, unique=True), required=False, default=[]),
        "true_intent": F(S.Nullable(S.Str(1, 120)), required=False, default=None),
    },
    "NPC 对玩家尝试的回应：refuse 拒绝 / negotiate 协商 / partial 有限配合（半推半就、身体失守或受制达成实质妥协，可推进亲近进程） / surface 表面配合（口头敷衍虚与委蛇，或口嫌体正直嘴硬未真阻拦且不推进亲近进程；必须写 true_intent） / genuine 真诚配合",
)
def op_npc_response(ctx, op, path):
    errs = []
    npc = op["npc_id"]
    if _need_character(ctx, npc, path + ".npc_id", errs, npc=True):
        if not SS.is_present(ctx.state, npc):
            errs.append(detail(path + ".npc_id", "%s 不在场，不能当面回应" % ctx.name(npc), "先 enter_scene", INVARIANT_VIOLATION))
        _basis(ctx, npc, op["basis_fact_ids"], path + ".basis_fact_ids", errs)
    if op["response"] == "surface" and not op["true_intent"]:
        errs.append(detail(path + ".true_intent", "表面配合必须写明真实意图", "true_intent 会记为只有本人知道的事实", INVARIANT_VIOLATION))
    if op["response"] != "surface" and op["true_intent"]:
        errs.append(detail(path + ".true_intent", "只有 surface 回应需要 true_intent", None, INVARIANT_VIOLATION))
    if not _flush(ctx, errs):
        return
    entry = {"op": "npc_response", "npc_id": npc, "response": op["response"]}
    if op["response"] == "surface":
        coord = ctx.fact_coord()
        base_key = "%s.intent.t%d" % (npc, ctx.turn)
        key = base_key if SS.true_fact_by_key(ctx.state, base_key) is None else "%s_%d" % (base_key, coord[1])
        fid = SS.next_id(ctx.state, "fact", "f")
        ctx.state["facts"][fid] = {
            "id": fid,
            "key": key,
            "text": "%s的真实打算：%s" % (ctx.name(npc), op["true_intent"]),
            "truth": True,
            "known_by": [npc],
            "believed_by": [],
            "visibility": "private",
            "origin": "offscreen" if ctx.in_beat else "observed",
            "turn": ctx.turn,
            "spreading": False,
            "coord": coord,
        }
        entry["intent_fact_id"] = fid
    ctx.responses.setdefault(npc, []).append(op["response"])
    ctx.actors.add(npc)
    ctx.observable = True
    responses = ctx.state["scene"]["responses"]
    responses.append({"turn": ctx.turn, "npc_id": npc, "response": op["response"], "note": op["note"]})
    del responses[:-6]
    ctx.applied.append(entry)


@register(
    "npc_action",
    {
        "npc_id": F(S.Id()),
        "action": F(S.Str(1, 120)),
        "significant": F(S.Bool(), required=False, default=False),
        "kind": F(S.Nullable(S.Enum("approach", "reveal", "trade", "leave", "confess", "provoke", "other")), required=False, default=None),
        "target_id": F(S.Nullable(S.Id()), required=False, default=None),
        "basis_fact_ids": F(S.List(S.Id(), max_items=8, unique=True), required=False, default=[]),
    },
    "NPC 自主行动。significant: true 的重大行动（主动接近、揭发、交易、离开、表白、挑衅等）受冷却限制；依据事实必须在其信息集中",
)
def op_npc_action(ctx, op, path):
    errs = []
    npc = op["npc_id"]
    if _need_character(ctx, npc, path + ".npc_id", errs, npc=True):
        _absent_actor_ok(ctx, npc, path, errs)
        _basis(ctx, npc, op["basis_fact_ids"], path + ".basis_fact_ids", errs)
        if op["significant"] and not SS.can_act(ctx.state, npc, ctx.turn):
            last = ctx.state["counters"]["major_action_turn"][npc]
            errs.append(
                detail(
                    path + ".significant",
                    "%s 在冷却中：第 %d 回合刚有过重大行动" % (ctx.name(npc), last),
                    "第 %d 回合起才能再有重大行动；这回合写成非重大行动，或让能行动的人出手" % (last + ST.COOLDOWN_TURNS),
                    INVARIANT_VIOLATION,
                )
            )
    if op["target_id"] is not None:
        _need_character(ctx, op["target_id"], path + ".target_id", errs)
    if not _flush(ctx, errs):
        return
    if op["significant"]:
        ctx.state["counters"]["major_action_turn"][npc] = ctx.turn
    ctx.actors.add(npc)
    ctx.observable = True
    ctx.applied.append({"op": "npc_action", "npc_id": npc, "significant": op["significant"], "kind": op["kind"]})


def _other_condition_prefix(text):
    s = (text or "").strip()
    for sep in ("：", ":", "·", "—", "-"):
        pos = s.find(sep)
        if 0 < pos <= 6:
            return s[:pos].strip()
    return s[:2]


@register(
    "npc_state",
    {
        "npc_id": F(S.Nullable(S.Id()), required=False, default=None, desc="目标角色 ID（亦支持传 player 记录玩家自身状态；与 character_id 二选一）"),
        "character_id": F(S.Nullable(S.Id()), required=False, default=None, desc="目标角色 ID 别名（可传 NPC 或 player）"),
        "mood": F(S.Nullable(S.Str(1, 20)), required=False, default=None),
        "add_conditions": F(S.List(CONDITION, max_items=4), required=False, default=[]),
        "remove_conditions": F(S.List(S.Enum(*ST.CONDITION_KINDS), max_items=7, unique=True), required=False, default=[]),
    },
    "更新角色（NPC 或 player）的情绪与状况（醉意、睡眠、受伤、外出或衣冠/吻痕/随身器具等 other 持续态）；常规同 kind 状况会覆盖旧记录，other 按短前缀去重最多并存 4 条；minutes 表示多久后自动消退",
)
def op_npc_state(ctx, op, path):
    errs = []
    raw_npc = op.get("npc_id")
    raw_char = op.get("character_id")
    if raw_npc and raw_char and raw_npc != raw_char:
        errs.append(detail(path + ".character_id", "npc_id 与 character_id 不一致", "只填其中一个，或保持一致", INVARIANT_VIOLATION))
    target = raw_npc or raw_char
    field_path = path + (".character_id" if (raw_char and not raw_npc) else ".npc_id")
    if not target:
        errs.append(detail(path + ".npc_id", "缺少目标角色 ID", "填写 npc_id 或 character_id（可为 NPC 或 player）", INVARIANT_VIOLATION))
    elif _need_character(ctx, target, field_path, errs, npc=False):
        if target != ctx.state["player_id"]:
            _absent_actor_ok(ctx, target, path, errs)
    if op["mood"] is None and not op["add_conditions"] and not op["remove_conditions"]:
        errs.append(detail(path, "没有任何变化", "至少给 mood、add_conditions、remove_conditions 之一", INVARIANT_VIOLATION))
    if not _flush(ctx, errs):
        return
    status = ctx.state["characters"][target]["status"]
    old_mood = status["mood"]
    old_conditions = list(status["conditions"])
    if op["mood"] is not None:
        status["mood"] = op["mood"]
    removed = set(op["remove_conditions"])
    status["conditions"] = [c for c in status["conditions"] if c["kind"] not in removed]
    for cond in op["add_conditions"]:
        until = CL.add_minutes(ctx.state["clock"], cond["minutes"]) if cond["minutes"] else None
        entry = {"kind": cond["kind"], "text": cond["text"], "until": until, "since_turn": ctx.turn}
        if cond["kind"] == "other":
            prefix = _other_condition_prefix(cond["text"])
            status["conditions"] = [
                c for c in status["conditions"] if not (c["kind"] == "other" and _other_condition_prefix(c["text"]) == prefix)
            ]
            status["conditions"].append(entry)
            others = [idx for idx, c in enumerate(status["conditions"]) if c["kind"] == "other"]
            while len(others) > 4:
                del status["conditions"][others.pop(0)]
                others = [idx for idx, c in enumerate(status["conditions"]) if c["kind"] == "other"]
        else:
            status["conditions"] = [c for c in status["conditions"] if c["kind"] != cond["kind"]]
            status["conditions"].append(entry)
    if status["mood"] != old_mood or status["conditions"] != old_conditions:
        ctx.observable = True
    ctx.applied.append({"op": "npc_state", "npc_id": target, "mood": status["mood"], "conditions": [c["kind"] for c in status["conditions"]]})


# ---------------------------------------------------------------------------
# knowledge


def _suggest_fact_key(state, raw_key):
    stem = raw_key
    for sep in (".v", "_v"):
        head, found, tail = raw_key.rpartition(sep)
        if found and head and tail.isdigit():
            stem = head
            break
    use_dot = stem.count(".") < 5 and len(stem) <= 74
    for idx in range(2, 100):
        cand = ("%s.v%d" % (stem, idx)) if use_dot else ("%s_v%d" % (stem[:74], idx))
        if SS.true_fact_by_key(state, cand) is None and not FA.of(state).by_key(cand):
            return cand
    return "%s_new" % stem[:72]


def _check_believers(ctx, op, path, errs):
    informed = FA.truth_knowers(FA.of(ctx.state).by_key(op["key"]))
    for index, cid in enumerate(op["believed_by"]):
        if cid in informed:
            errs.append(detail(
                "%s.believed_by[%d]" % (path, index),
                "%s 已知道同键真相，不能再记为误信者" % ctx.name(cid),
                "只列真正相信这条消息的人。若是另一件事，请另用事实键",
                INVARIANT_VIOLATION,
            ))


@register(
    "add_fact",
    {
        "key": F(FACT_KEY),
        "text": F(S.Str(1, 120)),
        "truth": F(S.Bool(), required=False, default=True),
        "known_by": F(S.List(S.Id(), max_items=20, unique=True), required=False, default=[]),
        "believed_by": F(S.List(S.Id(), max_items=20, unique=True), required=False, default=[]),
        "visibility": F(S.Enum(*ST.FACT_VISIBILITY)),
        "origin": F(S.Enum(*ST.MODEL_FACT_ORIGINS)),
        "spread": F(S.Bool(), required=False, default=False),
        "milestone": F(S.Bool(), required=False, default=False, desc="关键转折。简要上下文优先保留玩家已知的真相和仍然误信的消息中最相关的 3 条标记记录。已识破的消息保留历史标记，按普通事实排序"),
    },
    "记录一条事实。public 在场者自动知道，private 仅指定角色知情，inner 是内心，只属于一个 NPC 且永不传播。假消息用 truth: false，believed_by 写误信者，known_by 写知道消息不实的人。已知同键真相者不能再列入误信者。记录真相时，只为得知真相的人纠正同键误信，变化列在 corrected。正文里新写出、之后要继承的细节都要用它记下",
)
def op_add_fact(ctx, op, path):
    errs = []
    state = ctx.state
    for field in ("known_by", "believed_by"):
        for index, cid in enumerate(op[field]):
            if _need_character(ctx, cid, "%s.%s[%d]" % (path, field, index), errs):
                if not SS.is_present(state, cid) and ctx.in_beat is None:
                    errs.append(
                        detail(
                            "%s.%s[%d]" % (path, field, index),
                            "%s 不在场，不能在这一幕里得知这件事" % ctx.name(cid),
                            "消息要传到不在场的人，等离屏推演或以后当面告知",
                            INVARIANT_VIOLATION,
                        )
                    )
                elif ctx.in_beat is not None and SS.is_present(state, cid):
                    errs.append(
                        detail(
                            "%s.%s[%d]" % (path, field, index),
                            "%s 当前在台前场景中，离屏片段不能直接向其写入事实" % ctx.name(cid),
                            "在场角色只能通过台前互动或后续离屏扩散得知消息",
                            INVARIANT_VIOLATION,
                        )
                    )
    if ctx.in_beat is not None and op["visibility"] == "public":
        errs.append(
            detail(
                path + ".visibility",
                "离屏片段不能登记 public 事实（public 会自动归入台前在场者）",
                "离屏片段用 visibility: private（写明 known_by / believed_by）或 inner",
                INVARIANT_VIOLATION,
            )
        )
    if op["truth"] and op["believed_by"]:
        errs.append(detail(path + ".believed_by", "真事实用 known_by；believed_by 只用于 truth: false 的误信", None, INVARIANT_VIOLATION))
    if not op["truth"] and not op["believed_by"]:
        errs.append(detail(path + ".believed_by", "假事实（误信）必须写明谁相信它", None, INVARIANT_VIOLATION))
    elif not op["truth"]:
        _check_believers(ctx, op, path, errs)
    if not op["truth"] and op["visibility"] == "public":
        errs.append(
            detail(
                path + ".visibility",
                "假事实（误信）不能用 public，只能用 private",
                "假事实用 visibility: private，在 believed_by 写明误信者、known_by 写明知情者（可留空）",
                INVARIANT_VIOLATION,
            )
        )
    overlap = [cid for cid in op["believed_by"] if cid in op["known_by"]]
    if overlap:
        errs.append(
            detail(
                path + ".believed_by",
                "%s 不能同时在 known_by 与 believed_by 里" % "、".join(ctx.name(cid) for cid in overlap),
                "知道这是假消息的人写进 known_by，误信它的人写进 believed_by，两者不能重叠",
                INVARIANT_VIOLATION,
            )
        )
    if op["visibility"] == "inner":
        knowers = op["known_by"]
        if len(knowers) != 1 or knowers[0] == state["player_id"] or not op["truth"] or op["believed_by"] or op["spread"]:
            errs.append(detail(path, "内心事实只能属于一个 NPC 本人，必须为真，且永不传播", None, INVARIANT_VIOLATION))
    elif op["visibility"] == "private" and not op["known_by"] and not op["believed_by"]:
        errs.append(detail(path + ".known_by", "私密事实至少要有一个知情人", None, INVARIANT_VIOLATION))
    retcon = op["origin"] == "retcon"
    if retcon and (ctx.mode != "rewrite" or ctx.in_beat is not None):
        errs.append(detail(path + ".origin", "追溯事实只能在玩家说“其实……”的改写回合登记", "action_mode 用 rewrite，并带 player_authorized", INVARIANT_VIOLATION))
    elif retcon:
        # NARRATIVE_RULES 2: a retcon never adds knowledge, liking or consent to an NPC.
        if not op["truth"] or op["believed_by"] or op["spread"] or op["visibility"] != "private" or op["known_by"] != [state["player_id"]]:
            errs.append(
                detail(
                    path,
                    "追溯事实只补充玩家角色自己知道的真事：truth 为 true、visibility 为 private、known_by 只写玩家角色、不传播",
                    "追溯不能给 NPC 追加知情、好感或同意；NPC 要知道，得在之后的回合里当面得知",
                    INVARIANT_VIOLATION,
                )
            )
        clash = next(iter(FA.of(state).by_key(op["key"])), None)
        if clash is not None:
            errs.append(
                detail(
                    path + ".key",
                    "追溯与已记录的事实冲突：%s（%s）" % (clash["id"], clash["text"][:40]),
                    "已经成立的事实不能被追溯改写；换一个不矛盾的补充，或请玩家换个说法",
                    INVARIANT_VIOLATION,
                )
            )
    elif ctx.mode == "rewrite" and ctx.in_beat is None:
        errs.append(detail(path + ".origin", "“其实……”回合里的新事实都是追溯：origin 用 retcon", None, INVARIANT_VIOLATION))
    same_key = []
    if op["truth"] and not retcon:
        same_key = FA.of(state).by_key(op["key"])
        existing = next((f for f in same_key if f["truth"]), None)
        if existing is not None:
            suggested_key = _suggest_fact_key(state, op["key"])
            errs.append(
                detail(
                    path + ".key",
                    "同键的真事实已存在（%s：%s）" % (existing["id"], existing["text"][:30]),
                    "有人新得知这件事用 reveal_fact；情况有变化就换一个新键（可直接改用：%s）" % suggested_key,
                    INVARIANT_VIOLATION,
                )
            )
    if not _flush(ctx, errs):
        return
    known = list(op["known_by"])
    if op["visibility"] == "public" and ctx.in_beat is None:
        for cid in state["scene"]["present"]:
            if cid not in known:
                known.append(cid)
    fid = SS.next_id(state, "fact", "f")
    fact_entry = {
        "id": fid,
        "key": op["key"],
        "text": op["text"],
        "truth": op["truth"],
        "known_by": known,
        "believed_by": list(op["believed_by"]),
        "visibility": op["visibility"],
        "origin": "offscreen" if ctx.in_beat else op["origin"],
        "turn": ctx.turn,
        "spreading": bool(op["spread"]),
        "coord": ctx.fact_coord(),
    }
    if ctx.in_beat is None:
        fact_entry["location_id"] = state["scene"]["location_id"]
    if op.get("milestone"):
        fact_entry["milestone"] = True
    state["facts"][fid] = fact_entry
    ctx.observable = True
    applied = {"op": "add_fact", "fact_id": fid, "key": op["key"], "origin": fact_entry["origin"], "known_by": known}
    if same_key:
        corrected = FA.correct_beliefs(state, same_key, known)
        if corrected:
            applied["corrected"] = corrected
    ctx.applied.append(applied)


# ---------------------------------------------------------------------------
# relationships


@register(
    "relationship",
    {
        "from": F(S.Id()),
        "to": F(S.Id()),
        "trust_delta": F(S.Int(-ST.MAX_TRUST_DELTA, ST.MAX_TRUST_DELTA), required=False, default=0),
        "tension_delta": F(S.Int(-5, 5), required=False, default=0),
        "stage_advance": F(S.Bool(), required=False, default=False),
        "stage_retreat_to": F(S.Nullable(S.Enum(*ST.STAGES)), required=False, default=None),
        "reason": F(S.Str(1, 80)),
    },
    "有向关系变化（from 对 to）：信任 -5..5（一个回合净变化 ≤2）、张力 0..5、亲近进程前进一个阶段或后退（阶段变化会自动同步到双向关系边）。涉及玩家时，前进需同回合玩家行动（result/attempt）+ 对方 partial/genuine 回应（半推半就、身体失守或受制达成实质妥协应记为 partial）；两名 NPC 之间前进需双方本回合均有行动或回应。原因必填",
)
def op_relationship(ctx, op, path):
    errs = []
    state = ctx.state
    a, b = op["from"], op["to"]
    ok_a = _need_character(ctx, a, path + ".from", errs)
    ok_b = _need_character(ctx, b, path + ".to", errs)
    if ok_a and ok_b and a == b:
        errs.append(detail(path, "关系的两端不能是同一个人", None, INVARIANT_VIOLATION))
    if not (ok_a and ok_b) or a == b:
        return _flush(ctx, errs)
    key = SS.edge_key(a, b)
    current = state["relationships"].get(key)
    reverse = state["relationships"].get(SS.edge_key(b, a))
    if not SS.has_edge_either(state, a, b) and not (SS.is_present(state, a) and SS.is_present(state, b)) and ctx.in_beat is None:
        errs.append(detail(path, "%s 与 %s 还没有实际接触过，关系要在两人同场时建立" % (ctx.name(a), ctx.name(b)), None, INVARIANT_VIOLATION))
    if ctx.in_beat is not None:
        if SS.is_present(state, a):
            errs.append(detail(path + ".from", "%s 当前在台前场景中，离屏片段不能改写其对别人的态度" % ctx.name(a), "离屏片段只能记录离屏角色自己的态度变化", INVARIANT_VIOLATION))
        if (op["stage_advance"] or op["stage_retreat_to"] is not None) and (SS.is_present(state, a) or SS.is_present(state, b)):
            errs.append(detail(path, "离屏片段不能与台前在场角色变更亲近阶段", "亲近阶段变化需要双方在同一场景互动", INVARIANT_VIOLATION))
    if op["trust_delta"] == 0 and op["tension_delta"] == 0 and not op["stage_advance"] and op["stage_retreat_to"] is None:
        errs.append(detail(path, "关系没有任何变化", None, INVARIANT_VIOLATION))
    if op["stage_advance"] and op["stage_retreat_to"] is not None:
        errs.append(detail(path, "不能同时前进与后退", None, INVARIANT_VIOLATION))
    player = state["player_id"]
    if a == player and (op["trust_delta"] or op["tension_delta"]) and ctx.mode not in ("result", "attempt"):
        errs.append(detail(path, "玩家角色对别人的态度只随玩家自己的行动变化", "不替玩家下情绪结论", INVARIANT_VIOLATION))
    trust = current["trust"] if current else 0
    tension = current["tension"] if current else 0
    stage = current["stage"] if current else (reverse["stage"] if reverse else "stranger")
    start = ctx.trust_start.setdefault(key, trust)
    raw_trust = trust + op["trust_delta"]
    if abs(raw_trust - start) > ST.MAX_TRUST_DELTA:
        errs.append(detail(path + ".trust_delta", "一个回合里信任净变化不能超过 %d" % ST.MAX_TRUST_DELTA, None, INVARIANT_VIOLATION))
    new_trust = max(ST.TRUST_RANGE[0], min(ST.TRUST_RANGE[1], raw_trust))
    new_tension = max(ST.TENSION_RANGE[0], min(ST.TENSION_RANGE[1], tension + op["tension_delta"]))
    pair = frozenset((a, b))
    new_stage = stage
    evidence = None
    if op["stage_advance"]:
        index = SS.stage_index(stage)
        if index + 1 >= len(ST.STAGES):
            errs.append(detail(path + ".stage_advance", "已经是最后一个阶段", None, INVARIANT_VIOLATION))
        elif pair in ctx.stage_pairs:
            errs.append(detail(path + ".stage_advance", "同一回合里这对关系只能前进一个阶段", None, INVARIANT_VIOLATION))
        else:
            new_stage = ST.STAGES[index + 1]
            evidence = _stage_evidence(ctx, a, b, path, errs)
    if op["stage_retreat_to"] is not None:
        if SS.stage_index(op["stage_retreat_to"]) >= SS.stage_index(stage):
            errs.append(detail(path + ".stage_retreat_to", "后退的目标必须低于当前阶段（%s）" % stage, None, INVARIANT_VIOLATION))
        else:
            new_stage = op["stage_retreat_to"]
    if not _flush(ctx, errs):
        return
    if current is None:
        current = {"from": a, "to": b, "trust": 0, "tension": 0, "stage": stage, "history": []}
        state["relationships"][key] = current
    changes = []
    if op["trust_delta"]:
        current["trust"] = new_trust
        changes.append("trust%+d" % op["trust_delta"])
    if op["tension_delta"]:
        current["tension"] = new_tension
        changes.append("tension%+d" % op["tension_delta"])
    if new_stage != stage:
        changes.append("stage:%s" % new_stage)
        ctx.stage_pairs.add(pair)
        # The stage is the pair's shared history: keep both directions in step.
        current["stage"] = new_stage
        other = state["relationships"].get(SS.edge_key(b, a))
        if other is None:
            other = {"from": b, "to": a, "trust": 0, "tension": 0, "stage": new_stage, "history": []}
            state["relationships"][SS.edge_key(b, a)] = other
        other["stage"] = new_stage
        other["history"].append({"turn": ctx.turn, "change": "stage:%s" % new_stage, "reason": op["reason"]})
        del other["history"][:-12]
    record = {"turn": ctx.turn, "change": ",".join(changes), "reason": op["reason"]}
    if evidence:
        record["evidence"] = evidence
    current["history"].append(record)
    del current["history"][:-12]
    ctx.observable = True
    ctx.applied.append({"op": "relationship", "from": a, "to": b, "trust": current["trust"], "tension": current["tension"], "stage": current["stage"]})


def _stage_evidence(ctx, a, b, path, errs):
    player = ctx.state["player_id"]
    if player in (a, b):
        npc = b if a == player else a
        if ctx.mode not in ("result", "attempt"):
            errs.append(detail(path + ".stage_advance", "亲近进程前进需要玩家本回合的行动（result/attempt）", None, INVARIANT_VIOLATION))
            return None
        cooperative = [r for r in ctx.responses.get(npc, []) if r in ST.COOPERATIVE_RESPONSES]
        if not cooperative:
            errs.append(
                detail(
                    path + ".stage_advance",
                    "亲近进程前进需要同一回合里 %s 的 partial 或 genuine 回应" % ctx.name(npc),
                    "先写 npc_response；若对方已半推半就、身体失守或受制达成实质妥协，回应应记为 partial；仅口头敷衍或嘴硬未真阻拦且不进阶时记 surface",
                    INVARIANT_VIOLATION,
                )
            )
            return None
        return {"player_action_turn": ctx.turn, "npc_response": cooperative[-1]}
    if SS.is_present(ctx.state, a) != SS.is_present(ctx.state, b):
        errs.append(detail(path + ".stage_advance", "两名 NPC 一人在场一人不在场，不能跨场景推进亲近进程", "亲近进程前进需要双方同在台前或同在离屏", INVARIANT_VIOLATION))
        return None
    if a not in ctx.actors or b not in ctx.actors:
        errs.append(detail(path + ".stage_advance", "两名 NPC 之间的亲近进程前进需要双方本回合都有行动或回应", None, INVARIANT_VIOLATION))
        return None
    return {"npc_actions_turn": ctx.turn}


# ---------------------------------------------------------------------------
# events


@register(
    "event_create",
    {
        "kind": F(S.Enum(*ST.EVENT_KINDS)),
        "title": F(S.Str(1, 40)),
        "text": F(S.Nullable(S.Str(1, 120)), required=False, default=None),
        "tier": F(S.Nullable(S.Enum(*ST.EVENT_TIERS)), required=False, default=None),
        "participants": F(S.List(S.Id(), 1, 12, unique=True)),
        "due": F(CLOCK, required=False, desc="到期时刻（与 in_minutes 二选一；未传 advance_time 时须晚于默认推进 3 分钟后）"),
        "in_minutes": F(S.Int(1, 400 * ST.MINUTES_PER_DAY), required=False, desc="距现在的分钟数（与 due 二选一；未传 advance_time 时须 > 3）"),
        "probability": F(S.Nullable(S.Num(0, 1, lo_open=True, hi_open=True)), required=False, default=None),
        "dedupe_key": F(DEDUPE_KEY),
        "repeat": F(S.Bool(), required=False, default=False),
    },
    "创建事件（约定、截止、风声、机会、伏笔、概率事件）。due 与 in_minutes 二选一且必须晚于现在（未传 advance_time 时须晚于默认推进的 3 分钟后）；chance 必须带 probability，到期由引擎掷骰；涉及玩家的承诺需要 player_authorized；dedupe_key 与未结束事件不能重复",
)
def op_event_create(ctx, op, path):
    errs = []
    state = ctx.state
    for index, cid in enumerate(op["participants"]):
        _need_character(ctx, cid, "%s.participants[%d]" % (path, index), errs)
    given = [k for k in ("due", "in_minutes") if k in op]
    due = None
    if len(given) != 1:
        errs.append(detail(path, "due 与 in_minutes 必须且只能给一个", None, INVARIANT_VIOLATION))
    else:
        due = op["due"] if "due" in op else CL.add_minutes(state["clock"], op["in_minutes"])
        if CL.to_abs(due) <= CL.to_abs(state["clock"]):
            errs.append(detail(path + ".due", "到期时间必须晚于现在（%s）" % SS.clock_label(state, ctx.world), None, INVARIANT_VIOLATION))
        elif ctx.time_ops == 0 and not any(isinstance(o, dict) and o.get("op") == "advance_time" for o in ctx.commit["operations"]):
            settled_clock = CL.add_minutes(state["clock"], ST.DEFAULT_ADVANCE_MINUTES)
            if CL.to_abs(due) <= CL.to_abs(settled_clock):
                field_suffix = ".due" if "due" in op else ".in_minutes"
                errs.append(
                    detail(
                        path + field_suffix,
                        "到期时间必须晚于本回合默认推进 %d 分钟后的时间（%s），否则当回合即过期"
                        % (ST.DEFAULT_ADVANCE_MINUTES, CL.label(settled_clock, ctx.world.get("clock_style", "hm"))),
                        "把时限设在 %d 分钟以上，或显式写出更短的 advance_time" % ST.DEFAULT_ADVANCE_MINUTES,
                        INVARIANT_VIOLATION,
                    )
                )
    if op["kind"] == "chance" and op["probability"] is None:
        errs.append(detail(path + ".probability", "概率事件必须带 probability", "结果由引擎在到期时掷骰", INVARIANT_VIOLATION))
    if op["kind"] != "chance" and op["probability"] is not None:
        errs.append(detail(path + ".probability", "只有 chance 事件带 probability", None, INVARIANT_VIOLATION))
    if state["mode"] == "daily" and op["kind"] in ("deadline", "chance"):
        errs.append(detail(path + ".kind", "日常模式没有倒计时与概率事件", "用 promise、opportunity、rumor 或 foreshadow", INVARIANT_VIOLATION))
    player = state["player_id"]
    if op["kind"] == "promise" and player in op["participants"] and ctx.in_beat is None:
        if ctx.mode not in ("result", "attempt") or not ctx.authorized:
            errs.append(detail(path, "涉及玩家角色的承诺只能在玩家本人答应时成立（result/attempt + player_authorized）", None, INVARIANT_VIOLATION))
    if ctx.in_beat is not None and player in op["participants"]:
        errs.append(detail(path + ".participants", "离屏片段不能创建涉及玩家角色的事件", None, INVARIANT_VIOLATION))
    key = op["dedupe_key"]
    used = state["counters"].setdefault("event_keys", {}).get(key, 0)
    if any(e["state"] == "pending" and e["dedupe_key"].split("#")[0] == key for e in state["events"].values()):
        errs.append(detail(path + ".dedupe_key", "已有同一去重键的未结束事件：%s" % key, "推进或结束那个事件，而不是再建一个", INVARIANT_VIOLATION))
    if not _flush(ctx, errs):
        return
    count = SS.increment(used, "counters.event_keys." + key)
    state["counters"]["event_keys"][key] = count
    if used:
        key = "%s#%d" % (key, count)
    tier = op["tier"]
    if tier is None:
        minutes = CL.minutes_between(state["clock"], due)
        tier = "immediate" if minutes <= 60 else ("near" if minutes <= 2 * ST.MINUTES_PER_DAY else "far")
    eid = SS.next_id(state, "event", "e")
    state["events"][eid] = {
        "id": eid,
        "kind": op["kind"],
        "tier": tier,
        "title": op["title"],
        "text": op["text"],
        "participants": list(op["participants"]),
        "due": due,
        "probability": op["probability"],
        "dedupe_key": key,
        "state": "pending",
        "outcome": None,
        "created_turn": ctx.turn,
        "resolved_turn": None,
        "note": None,
        "coord": ctx.event_coord(),
    }
    ctx.observable = True
    ctx.applied.append({"op": "event_create", "event_id": eid, "kind": op["kind"], "due": due})


def _pending_event(ctx, eid, path, errs):
    event = ctx.state["events"].get(eid)
    if event is None:
        if _archived(ctx.state, eid):
            errs.append(detail(path, "事件 %s 已归档或已撤销，不可再修改" % eid, None, INVARIANT_VIOLATION))
        else:
            errs.append(detail(path, "事件不存在：%s" % eid, None, NOT_FOUND))
        return None
    if event["state"] != "pending":
        errs.append(detail(path, "事件 %s 已经结束（%s），终态不可修改" % (eid, event["outcome"]), None, INVARIANT_VIOLATION))
        return None
    return event


def _archived(state, eid):
    """Event ids are never reused: a past id missing from the state was archived or undone."""
    number = eid[1:] if eid.startswith("e") else ""
    return number.isdigit() and 0 < int(number) < state["counters"]["next"]["event"]


def _player_deal_guard(ctx, event, path, errs):
    player = ctx.state["player_id"]
    if player not in event["participants"]:
        return
    if ctx.in_beat is not None:
        errs.append(detail(path, "离屏片段不能兑现或取消涉及玩家角色的事件", None, INVARIANT_VIOLATION))
    elif event["kind"] == "promise" and (ctx.mode not in ("result", "attempt") or not ctx.authorized):
        errs.append(detail(path, "涉及玩家角色的承诺，其兑现与取消要由玩家本人决定（result/attempt + player_authorized）", None, INVARIANT_VIOLATION))


@register(
    "event_resolve",
    {"event_id": F(S.Id()), "outcome": F(S.Enum("fulfilled", "surfaced")), "note": F(S.Str(1, 80))},
    "在到期前结束事件：约定、截止、机会用 fulfilled（兑现）；伏笔、风声用 surfaced（提前浮出）。概率事件只能由引擎到期掷骰",
)
def op_event_resolve(ctx, op, path):
    errs = []
    event = _pending_event(ctx, op["event_id"], path + ".event_id", errs)
    if event is not None:
        allowed = ST.MANUAL_OUTCOMES[event["kind"]]
        if op["outcome"] not in allowed:
            if not allowed:
                errs.append(detail(path + ".outcome", "概率事件的结果只能由引擎在到期时掷骰", None, INVARIANT_VIOLATION))
            else:
                errs.append(detail(path + ".outcome", "%s 事件只能以 %s 结束" % (event["kind"], "/".join(allowed)), None, INVARIANT_VIOLATION))
        _player_deal_guard(ctx, event, path, errs)
    if not _flush(ctx, errs):
        return
    event["state"] = "resolved"
    event["outcome"] = op["outcome"]
    event["resolved_turn"] = ctx.turn
    event["note"] = op["note"]
    ctx.observable = True
    ctx.applied.append({"op": "event_resolve", "event_id": event["id"], "outcome": op["outcome"]})


@register("event_cancel", {"event_id": F(S.Id()), "reason": F(S.Str(1, 80))}, "因剧情取消未结束的事件（outcome: cancelled_by_story）")
def op_event_cancel(ctx, op, path):
    errs = []
    event = _pending_event(ctx, op["event_id"], path + ".event_id", errs)
    if event is not None:
        _player_deal_guard(ctx, event, path, errs)
    if not _flush(ctx, errs):
        return
    event["state"] = "cancelled"
    event["outcome"] = "cancelled_by_story"
    event["resolved_turn"] = ctx.turn
    event["note"] = op["reason"]
    ctx.observable = True
    ctx.applied.append({"op": "event_cancel", "event_id": event["id"]})


# ---------------------------------------------------------------------------
# roll


def branch_spec():
    variants = {name: SPECS[name] for name, (_f, allowed) in HANDLERS.items() if allowed}
    return S.List(S.Tagged("op", variants, "分支操作"), max_items=8)


@register(
    "roll",
    {
        "purpose": F(S.Str(1, 60)),
        "probability": F(S.Num(0, 1, lo_open=True, hi_open=True)),
        "on_success": F(S.List(S.Any("分支操作"), max_items=8), required=False, default=[]),
        "on_failure": F(S.List(S.Any("分支操作"), max_items=8), required=False, default=[]),
    },
    "即时概率：引擎确定性掷骰后执行 on_success 或 on_failure（分支内不能出现 roll、advance_time、introduce_character、promote_character、offscreen_beat、twist_accept）。结果以返回的 applied 为准",
    branch=False,
)
def op_roll(ctx, op, path):
    errs = []
    branches = {}
    spec = branch_spec()
    for key in ("on_success", "on_failure"):
        normalized, problems = S.validate(spec, op[key], "%s.%s" % (path, key))
        errs.extend(problems)
        branches[key] = normalized
    if not _flush(ctx, errs):
        return
    value = rng.unit(ctx.state["seed"], "roll", ctx.turn, ctx.roll_index)
    ctx.roll_index += 1
    success = value < op["probability"]
    ctx.observable = True
    ctx.applied.append({"op": "roll", "purpose": op["purpose"], "probability": op["probability"], "result": "success" if success else "failure"})
    key = "on_success" if success else "on_failure"
    for index, sub in enumerate(branches[key]):
        apply_op(ctx, sub, "%s.%s[%d]" % (path, key, index))


# ---------------------------------------------------------------------------
# player


@register(
    "player_update",
    {
        "name": F(S.Nullable(S.Str(1, 12)), required=False, default=None),
        "title": F(S.Nullable(S.Str(1, 12)), required=False, default=None),
        "add_background": F(S.Nullable(S.Str(1, 120)), required=False, default=None),
        "add_resources": F(S.List(S.Str(1, 60), max_items=4), required=False, default=[]),
        "add_risks": F(S.List(S.Str(1, 60), max_items=4), required=False, default=[]),
    },
    "玩家角色的姓名、称谓、背景、资源与风险。只能在 result 或 rewrite（“其实……”）模式、并带 player_authorized",
)
def op_player_update(ctx, op, path):
    errs = []
    if ctx.mode not in ("result", "rewrite") or not ctx.authorized:
        errs.append(detail(path, "玩家角色设定只能按玩家本人的话修改（result/rewrite + player_authorized）", None, INVARIANT_VIOLATION))
    if not any([op["name"], op["title"], op["add_background"], op["add_resources"], op["add_risks"]]):
        errs.append(detail(path, "没有任何变化", None, INVARIANT_VIOLATION))
    if op["name"]:
        player_id = ctx.state["player_id"]
        standby = opening.standby_previews(ctx.state, ctx.world)
        if any(cid != player_id and c["name"] == op["name"] for cid, c in ctx.state["characters"].items()):
            errs.append(detail(path + ".name", "本局已经有人叫“%s”" % op["name"], "换一个名字", INVARIANT_VIOLATION))
        elif any(p["name"] == op["name"] for p in standby.values()):
            errs.append(detail(path + ".name", "本局待命角色里已经有人叫“%s”" % op["name"], "换一个名字", INVARIANT_VIOLATION))
    if not _flush(ctx, errs):
        return
    player = ctx.state["characters"][ctx.state["player_id"]]
    if op["name"]:
        family, given = split_name(ctx.world["name_pools"], op["name"])
        family = family or ""
        player["name"] = op["name"]
        player["family"] = family
        player["given"] = given if family else op["name"]
    if op["title"]:
        player["title"] = op["title"]
        player["call"] = op["title"]
    if op["add_background"]:
        player["background"].append(op["add_background"])
    player["resources"].extend(op["add_resources"])
    player["risks"].extend(op["add_risks"])
    ctx.observable = True
    ctx.applied.append({"op": "player_update", "name": player["name"], "title": player["title"]})


# ---------------------------------------------------------------------------


def op_spec():
    return S.Tagged("op", dict(SPECS), "操作")


def apply_op(ctx, op, path):
    handler, _branch = HANDLERS[op["op"]]
    handler(ctx, op, path)


def check_safety_tags(state, tags):
    """Hard boundaries and pause, for a set of content tags. Returns details."""
    problems = []
    for boundary in state["safety"]["boundaries"]:
        clash = sorted(set(boundary["tags"]) & set(tags) - {"custom"})
        if clash:
            problems.append(
                detail(
                    "$.content_tags",
                    "与玩家登记的边界冲突：%s" % boundary["text"],
                    "换一个不涉及 %s 的写法；硬边界不能被折算成剧情代价" % "、".join(clash),
                    SAFETY_BLOCK,
                )
            )
    if state["safety"]["paused"]:
        blocked = sorted(set(tags) & (set(ST.INTIMACY_TAGS) | set(ST.CONFLICT_TAGS)))
        if blocked:
            problems.append(
                detail(
                    "$.content_tags",
                    "玩家已暂停，亲密与冲突内容都不能继续：%s" % "、".join(blocked),
                    "回到中性叙述；等玩家明确恢复",
                    SAFETY_BLOCK,
                )
            )
    return problems


# People, knowledge, leverage, offscreen and twist operations register themselves on import.
from . import ops_people  # noqa: E402,F401
from . import ops_time  # noqa: E402,F401
