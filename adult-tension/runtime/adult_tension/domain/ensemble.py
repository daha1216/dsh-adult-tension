"""Read-only selection of up to three onstage ties for a four-person scene.

An edge means that a relationship exists, not that its endpoints witnessed
anything. Selection never grants knowledge, advances a clock or takes a turn.
"""

from itertools import combinations

from . import clock as CL
from . import state as SS
from . import structure as ST


def onstage(state, *, fit_world=None):
    """Background characters and people who are merely nearby do not take a seat."""
    people = [
        cid for cid in state["scene"]["present"]
        if cid != state["player_id"] and state["characters"].get(cid, {}).get("tier") in ("major", "supporting")
    ]
    if len(people) != 4:
        return people
    if fit_world is not None:
        # Reserve space using the original cast layout, so re-entry order
        # cannot change the budget. Never use seating to rank the ties.
        combo = state["opening"].get("combo_id")
        slots = next((c["slots"] for c in fit_world.get("cast_combos", ()) if c["id"] == combo), ())
        index = {cid: n for n, cid in enumerate(slots)}
        return sorted(people, key=lambda cid: (index.get(cid, len(index)), cid))
    return sorted(people)


def scene_links(state, world):
    """Keep the original order outside quartets. Break ties by stable ID."""
    people = onstage(state)
    if len(people) != 4:
        return people, None
    return people, _select(state, world, people)


def _speaker(state, world, people):
    # Only an opening hook has a known speaker. Later, use actual scene
    # responses, never a guessed name or an intention parsed from prose.
    turn = state["turn"]
    if turn == 1:
        hook_id = state["opening"].get("hook_id")
        return next((h["slot"] for h in world.get("hooks", ()) if h["id"] == hook_id), None)
    for reply in reversed(state["scene"]["responses"]):
        if reply["turn"] >= turn - 1 and reply["npc_id"] in people:
            return None if reply["response"] == "refuse" else reply["npc_id"]
    return None


def _deadlines(state, people):
    """Exclude rumours, surprise events and deadlines applying equally to everyone."""
    due = {}
    present = set(people)
    for event in state["events"].values():
        if event["state"] != "pending" or ST.DUE_OUTCOME.get(event["kind"]) != "expired":
            continue
        involved = sorted(present.intersection(event["participants"]))
        if len(involved) not in (2, 3):
            continue
        when = CL.minutes_between(state["clock"], event["due"])
        if not 0 < when <= ST.SCENE_BREAK_MINUTES:
            continue
        for pair in combinations(involved, 2):
            due[pair] = min(when, due.get(pair, when))
    return due


def _changed(edge):
    history = edge.get("history") if edge else None
    if not history or history[-1]["change"] == "init":
        return 0
    return history[-1]["turn"]


def reaction(state, world, people, pair):
    """An opinion belongs to its owner. The other person may not know about it."""
    a, b = pair
    ab = _changed(SS.edge(state, a, b))
    ba = _changed(SS.edge(state, b, a))
    first = state["counters"].get("last_batch_start_turn", state["turn"])
    if max(ab, ba) >= first and ab != ba:
        return (a, b, True) if ab > ba else (b, a, True)
    speaker = _speaker(state, world, people)
    if speaker in pair:
        return (b if speaker == a else a, speaker, False)
    return None


def _select(state, world, people):
    """Retain actual changes in either direction, then choose complementary ties."""
    turn = state["turn"]
    # A real change early in a multi-turn commit must survive to its reply.
    since = min(turn - 3, state["counters"].get("last_batch_start_turn", turn))
    focus = _speaker(state, world, people)
    due = _deadlines(state, people)
    active = {tuple(sorted((lv["holder"], lv["subject"]))) for lv in SS.active_leverage(state)}
    scores = {}
    for pair in combinations(people, 2):
        a, b = pair
        edges = [e for e in (SS.edge(state, a, b), SS.edge(state, b, a)) if e]
        if not edges:
            continue
        last = max(_changed(e) for e in edges)
        tension = max(e["tension"] for e in edges)
        difference = abs(edges[0]["trust"] - edges[-1]["trust"])
        current = last if last >= since else 0
        scores[pair] = (current, pair in active, pair in due, -due.get(pair, 0), tension, difference)

    selected = []
    covered = set()

    def priority(pair):
        recent, leverage, pending, deadline, tension, difference = scores[pair]
        # A fourth person can matter without speaking. Use coverage as
        # a tie-break only after current changes and shared obligations.
        unseen = sum(cid not in covered for cid in pair)
        return (recent, leverage, pending, deadline, not selected and focus in pair,
                unseen, tension, difference)

    while scores and len(selected) < 3:
        pair = max(scores, key=priority)
        selected.append(pair)
        covered.update(pair)
        del scores[pair]
    return selected
