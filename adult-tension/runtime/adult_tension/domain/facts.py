"""The session's facts: read on demand, written copy-on-write.

Facts are never deleted (RUNTIME_PROTOCOL 7), so they are the one part of a
game that grows with its length. To keep a commit's cost independent of the
game's length they are not part of the per-turn state blob: storage keeps
them as rows and puts a *source* in state["facts"]; a commit reads through a
FactView and records its changes there. A plain dict of facts is also a
valid state["facts"] (openings, slots, tests, in-memory play).

Every source answers the same questions (FactsAPI):
    get(fid)                 one fact or None
    by_key(key)              facts with that key
    known_to(cid)            facts cid knows or (mis)believes
    milestones(cid)          marked facts visible to cid, including beliefs
    spreading()              facts still spreading (never inner ones)
    player_ranked(...)       the player's facts, most relevant first
    all()                    every fact
Lists are ordered by creation (the number in the id). Facts handed out are
read-only; a commit changes a fact only through FactView.edit().
"""

from ..jsonio import copy

RECENT_TURNS = 5
BRIEF_MILESTONE_FLOOR = 3
FULL_MILESTONE_FLOOR = 10
FLASHBACK_MIN_GAP = 10


def order(fact):
    return int(fact["id"][1:])


def knows(fact, cid):
    return cid in fact["known_by"] or cid in fact["believed_by"]


def truth_knowers(same_key):
    # Activating a standby character can add a second truth under an existing key.
    return {cid for fact in same_key if fact["truth"] for cid in fact["known_by"]}


def belief_marker(fact, cid, *, source=None, known_keys=()):
    """Resolve old contradictory records without rewriting the save.

    A short view can omit the truth, so look it up by key. A complete
    view can supply the character's known true keys in one pass instead.
    """
    if fact.get("truth") is not False:
        return None
    if cid in (fact.get("known_by") or ()):
        return "known_false"
    if cid not in (fact.get("believed_by") or ()):
        return None
    if source is not None:
        informed = cid in truth_knowers(source.by_key(fact["key"]))
    else:
        informed = fact.get("key") in known_keys
    return "known_false" if informed else "believed_not_true"


def correct_beliefs(state, same_key, informed):
    """Record who learned a claim was false, without informing other believers."""
    corrected = []
    for cid in dict.fromkeys(informed):
        for claim in same_key:
            if not claim["truth"] and cid in claim["believed_by"]:
                fact = edit(state, claim["id"])
                # A legacy list can repeat a recipient, and same_key can
                # still point at the pre-edit copy in a FactView.
                if cid not in fact["believed_by"]:
                    continue
                fact["believed_by"] = [other for other in fact["believed_by"] if other != cid]
                if cid not in fact["known_by"]:
                    fact["known_by"].append(cid)
                corrected.append({"character_id": cid, "false_fact_id": fact["id"]})
    return corrected


def receive(state, fact, targets):
    """Apply a face-to-face or simulated transmission to an editable fact."""
    same_key = of(state).by_key(fact["key"])
    if fact["truth"]:
        fact["known_by"].extend(targets)
        return correct_beliefs(state, same_key, targets)
    # Hearing a mistaken account after the truth does not undo the truth.
    informed = truth_knowers(same_key)
    for cid in targets:
        fact["known_by" if cid in informed else "believed_by"].append(cid)
    return []


def _base_player_score(fact, present_ids, present_names, recent_turn):
    """Base relevance shared with SQLite FactSource.player_ranked."""
    head = fact["key"].split(".", 1)[0]
    score = 0
    if head in present_ids or any(name and name in fact["text"] for name in present_names):
        score += 3
    if fact["turn"] >= recent_turn:
        score += 2
    if fact["origin"] == "setup" and head == "player":
        score -= 1
    return score


def rank_key(present_ids, present_names, recent_turn, *, boosted=()):
    def key(fact):
        score = _base_player_score(fact, present_ids, present_names, recent_turn)
        if fact["id"] in boosted:
            score += 5
        return -score, -fact["turn"], order(fact)

    return key


def ranked_for_context(state, player, present_ids, present_names, recent_turn, limit=None, *, marked=None):
    """Rank player-known facts while pinning core milestones so 60-300 turn runs
    never crowd out key turning points:
    - brief (limit=8): guarantees at least 3 milestones when available
    - full (limit=30, floor=16): guarantees at least 10 milestones within top 16
    - strict prefix invariant: ranked_for_context(..., 8) == ranked_for_context(..., 30)[:8]
    """
    source = of(state)
    complete = limit is None or isinstance(source, (DictSource, FactView))
    if complete:
        known = source.known_to(player)
    else:
        # Only milestones can move ahead of the base prefix. The optional
        # memory index omits beliefs and can be absent from imported saves.
        cap = max(16, limit)
        known = source.player_ranked(player, present_ids, present_names, recent_turn, cap)
        if len(known) == cap:
            if marked is None:
                marked = source.milestones(player)
            seen = {f["id"] for f in known}
            known.extend(f for f in marked if f["id"] not in seen)
    # Keep debunked claims in the history but give them neither the boost
    # nor a reserved slot. The truth can be outside the selected SQL prefix.
    true_keys = {f["key"] for f in known if f["truth"]} if complete else ()
    active = {
        f["id"] for f in known if f.get("milestone")
        and belief_marker(f, player, source=None if complete else source, known_keys=true_keys) != "known_false"
    }
    ranked = sorted(known, key=rank_key(present_ids, present_names, recent_turn, boosted=active))
    milestones = [f for f in ranked if f["id"] in active]
    if not milestones:
        return ranked[:limit] if limit is not None else ranked

    # The byte budget may shorten the brief to fewer than eight records.
    # Pin its milestones at the front of BOTH views. Reserve space in the
    # first 16 for the rest, retaining natural order within each group.
    master = milestones[:BRIEF_MILESTONE_FLOOR]
    pinned = {f["id"] for f in master}
    required = {f["id"] for f in milestones[:FULL_MILESTONE_FLOOR]}
    spare = 16 - len(required)
    tail = []
    for f in ranked:
        fid = f["id"]
        if fid in pinned:
            continue
        if fid in required:
            master.append(f)
        elif spare:
            master.append(f)
            spare -= 1
        else:
            tail.append(f)
    master.extend(tail)
    return master[:limit] if limit is not None else master


def flashback_cue(state, world=None, *, marked=None):
    """Generate 1 Proustian sensory flashback cue when revisiting the location of,
    or re-encountering / re-mentioning a character or token tied to, a milestone
    fact from >= 10 turns ago."""
    turn_no = state.get("turn", 1)
    if turn_no <= FLASHBACK_MIN_GAP:
        return None
    player = state["player_id"]
    here = state["scene"]["location_id"]
    present_npcs = [cid for cid in state["scene"]["present"] if cid != player]
    present_names = [state["characters"][cid]["name"] for cid in present_npcs if cid in state["characters"]]

    recent_blob_parts = [state["memory"].get("open_action") or ""]
    recent_blob_parts.extend(state["memory"].get("last_quotes") or [])
    if state["memory"].get("turns"):
        recent_blob_parts.append(state["memory"]["turns"][-1].get("summary") or "")
    recent_blob = " ".join(p for p in recent_blob_parts if p)

    if marked is None:
        marked = of(state).milestones(player)
    old_milestones = [
        f
        for f in marked
        if f["truth"] and (turn_no - f["turn"]) >= FLASHBACK_MIN_GAP
    ]
    if not old_milestones:
        return None
    old_milestones.sort(key=lambda f: (-f["turn"], order(f)))

    loc_name = here
    if world:
        for loc in world.get("locations", []):
            if loc["id"] == here:
                loc_name = loc["name"]
                break

    for f in old_milestones:
        snippet = f["text"][:36]
        if f.get("location_id") and f["location_id"] == here:
            return "感官闪回：重返%s，熟稔的光影与气息骤然勾回第 %d 回合烙印——「%s」，身体记忆比口头防线更早发紧。" % (loc_name, f["turn"], snippet)
        head = f["key"].split(".", 1)[0]
        if head in present_npcs or any(nm and nm in f["text"] for nm in present_names):
            return "感官闪回：眼前人的呼吸与视线忽地叠上旧日烙印——「%s」，昔日失守的余温仍在暗处发烫。" % snippet
        # Check non-present character names or >=2-char key tokens mentioned in recent text
        if recent_blob:
            for cid, ch in state["characters"].items():
                if cid != player and ch.get("name") and ch["name"] in f["text"] and ch["name"] in recent_blob:
                    return "感官闪回：话音刚触及旧事，那段刻骨记忆便翻涌上来——「%s」。" % snippet
    return None


class FactsAPI:
    """Mapping sugar over get() and all(), shared by every source."""

    def milestones(self, cid):
        return [f for f in self.known_to(cid) if f.get("milestone")]

    def private_truths(self, cid):
        """Private, true facts known to this character, in creation order."""
        return (f for f in self.known_to(cid) if f["visibility"] == "private" and f.get("truth"))

    def __getitem__(self, fid):
        fact = self.get(fid)
        if fact is None:
            raise KeyError(fid)
        return fact

    def __contains__(self, fid):
        return self.get(fid) is not None

    def values(self):
        return self.all()

    def items(self):
        return [(f["id"], f) for f in self.all()]

    def keys(self):
        return [f["id"] for f in self.all()]

    def __iter__(self):
        return iter(self.keys())

    def __len__(self):
        return len(self.all())

    def as_dict(self):
        return {f["id"]: f for f in self.all()}


class DictSource(FactsAPI):
    """Facts held in a plain dict, answered by scanning."""

    def __init__(self, facts):
        self.facts = facts

    def get(self, fid, default=None):
        return self.facts.get(fid, default)

    def all(self):
        return sorted(self.facts.values(), key=order)

    def by_key(self, key):
        return sorted((f for f in self.facts.values() if f["key"] == key), key=order)

    def known_to(self, cid):
        return sorted((f for f in self.facts.values() if knows(f, cid)), key=order)

    def spreading(self):
        return sorted((f for f in self.facts.values() if f.get("spreading") and f["visibility"] != "inner"), key=order)

    def player_ranked(self, player, present_ids, present_names, recent_turn, limit=None, exclude=()):
        found = [f for f in self.facts.values() if knows(f, player) and f["id"] not in exclude]
        found.sort(key=rank_key(present_ids, present_names, recent_turn))
        return found[:limit] if limit is not None else found


def of(state):
    """The FactsAPI for a state's facts, whatever holds them."""
    facts = state["facts"]
    return DictSource(facts) if isinstance(facts, dict) else facts


class FactView(FactsAPI):
    """One commit's copy-on-write view over a source.

    New facts and edited copies live in `changed`; the source is never
    touched. `before` keeps the original of every edited fact (None for new
    ones) so storage can journal the turn for undo.
    """

    def __init__(self, source):
        self.source = DictSource(source) if isinstance(source, dict) else source
        self.changed = {}
        self.before = {}

    def get(self, fid, default=None):
        if fid in self.changed:
            return self.changed[fid]
        fact = self.source.get(fid)
        return default if fact is None else fact

    def __setitem__(self, fid, fact):
        if self.get(fid) is not None:
            raise KeyError("fact id reused: %s" % fid)
        self.changed[fid] = fact
        self.before[fid] = None

    def edit(self, fid):
        """A mutable copy of an existing fact, recorded as changed."""
        if fid not in self.changed:
            original = self.source.get(fid)
            if original is None:
                raise KeyError(fid)
            self.before[fid] = original
            self.changed[fid] = copy(original)
        return self.changed[fid]

    def _merge(self, found, keep):
        out = {f["id"]: f for f in found if f["id"] not in self.changed}
        for fid, fact in self.changed.items():
            if keep(fact):
                out[fid] = fact
        return sorted(out.values(), key=order)

    def all(self):
        return self._merge(self.source.all(), lambda f: True)

    def by_key(self, key):
        return self._merge(self.source.by_key(key), lambda f: f["key"] == key)

    def known_to(self, cid):
        return self._merge(self.source.known_to(cid), lambda f: knows(f, cid))

    def spreading(self):
        return self._merge(self.source.spreading(), lambda f: f.get("spreading") and f["visibility"] != "inner")

    def player_ranked(self, player, present_ids, present_names, recent_turn, limit=None, exclude=()):
        skip = set(exclude) | set(self.changed)
        wanted = None if limit is None else limit + len(self.changed)
        found = self.source.player_ranked(player, present_ids, present_names, recent_turn, wanted, tuple(sorted(skip)))
        found += [f for fid, f in self.changed.items() if knows(f, player) and fid not in exclude]
        found.sort(key=rank_key(present_ids, present_names, recent_turn))
        return found[:limit] if limit is not None else found

    def changed_facts(self):
        return [self.changed[fid] for fid in sorted(self.changed, key=lambda i: int(i[1:]))]

    def settle(self):
        """End of a commit: a dict source becomes a plain dict again; storage
        sources stay a view so the application can write the changes."""
        if isinstance(self.source, DictSource):
            merged = dict(self.source.facts)
            merged.update(self.changed)
            return {fid: merged[fid] for fid in sorted(merged, key=lambda i: int(i[1:]))}
        return self


def edit(state, fid):
    """A fact to change: the view's copy during a commit; a plain dict state
    (owned by the caller) is changed in place."""
    facts = state["facts"]
    return facts[fid] if isinstance(facts, dict) else facts.edit(fid)


def working_copy(state):
    """A copy of the state for one commit: the rest is deep-copied, the facts
    are viewed copy-on-write."""
    work = copy({k: v for k, v in state.items() if k != "facts"})
    work["facts"] = FactView(state["facts"])
    return work


def full_state(state):
    """The state with its facts as a plain dict (for slots, exports, digests)."""
    out = {k: v for k, v in state.items() if k != "facts"}
    out["facts"] = of(state).as_dict()
    return out
