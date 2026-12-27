"""Read helpers over the session state dict. No mutation except id allocation."""

import hashlib
import unicodedata

from ..errors import INVARIANT_VIOLATION, AppError, detail
from ..jsonio import canonical
from . import clock as CL
from . import facts as FA
from . import structure as ST

# Per-session identity: a loaded copy of a game differs only in these.
SESSION_FIELDS = ("session_id", "undo_floor")


def digest(state):
    """Digest of the game itself: same seed, content and commands, same digest."""
    clean = {k: v for k, v in FA.full_state(state).items() if k not in SESSION_FIELDS}
    return hashlib.sha256(canonical(clean).encode("utf-8")).hexdigest()


def counter_number(digits):
    """Parse the canonical positive suffix used by IDs and repeated event keys."""
    if not (0 < len(digits) <= 19 and digits[0] != "0" and digits.isascii() and digits.isdigit()):
        return None
    number = int(digits)
    return number if number < 2**63 else None


def visible_boundary(text):
    return bool(text) and any(unicodedata.category(ch)[0] not in ("C", "Z") for ch in text)


def next_boundary_number(safety):
    """Older local sessions can have a stale counter after a fork."""
    return 1 + max((counter_number(b["id"][1:]) or 0 for b in safety["boundaries"]
                    if b["id"].startswith("b")), default=0)


def increment(value, field, limit=2**63 - 1):
    """Never persist a counter that the save reader cannot represent."""
    if value >= limit:
        reason = "存档计数已达上限：%s" % field
        raise AppError(INVARIANT_VIOLATION, reason, [
            detail("$.state." + field, reason, "未写入本次变更。请保留原档并核对来源。", INVARIANT_VIOLATION)
        ])
    return value + 1


def next_id(state, kind, prefix):
    counters = state["counters"]["next"]
    value = counters[kind]
    counters[kind] = increment(value, "counters.next." + kind)
    return "%s%d" % (prefix, value)


def character(state, cid):
    return state["characters"].get(cid)


def present(state):
    return state["scene"]["present"]


def is_present(state, cid):
    return cid in state["scene"]["present"]


def edge_key(a, b):
    return "%s>%s" % (a, b)


def edge(state, a, b):
    return state["relationships"].get(edge_key(a, b))


def has_edge_either(state, a, b):
    return edge_key(a, b) in state["relationships"] or edge_key(b, a) in state["relationships"]


def knows(state, cid, fid):
    fact = state["facts"].get(fid)
    return fact is not None and (cid in fact["known_by"] or cid in fact["believed_by"])


def true_fact_by_key(state, key):
    return next((fact for fact in FA.of(state).by_key(key) if fact["truth"]), None)


def stage_index(stage):
    return ST.STAGES.index(stage)


def stage_label(world, stage):
    labels = world.get("stage_labels") or {}
    return labels.get(stage) or ST.STAGE_LABELS[stage]


def clock_label(state, world):
    return CL.label(state["clock"], world.get("clock_style", "hm"))


def location(world, lid):
    for loc in world["locations"]:
        if loc["id"] == lid:
            return loc
    return None


def can_act(state, cid, turn=None):
    """Whether a significant autonomous action is off cooldown for the next turn."""
    turn = state["turn"] + 1 if turn is None else turn
    last = state["counters"]["major_action_turn"].get(cid)
    return last is None or turn - last >= ST.COOLDOWN_TURNS


def player_involved(state, event):
    return state["player_id"] in event["participants"]


def event_order(event, fallback_clock=None):
    """Same deadline, same numeric creation order in previews and settlement."""
    eid = event.get("id")
    number = counter_number(eid[1:]) if isinstance(eid, str) else None
    return CL.to_abs(event.get("due") or fallback_clock), number or 0


def active_leverage(state):
    return [lv for lv in state["leverage"].values() if lv["state"] == "active"]
