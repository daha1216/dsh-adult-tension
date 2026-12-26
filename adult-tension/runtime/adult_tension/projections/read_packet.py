"""Self-contained CLI views, built only from the already authorized projection.

No lookup in history, state or the database. A table always carries its own
column names. Keep the human-facing choices, character cards and safety
objects named. Unrecognized layouts pass through intact.
"""

from . import context as cx
from . import opening_packet as opening

_FACT_KEYS = {"id", "text", "visibility"}
_FLAGS = ("milestone", "known_false", "believed_not_true")
_FACT_FIELDS = _FACT_KEYS.union(_FLAGS)
_EDGE = ("from", "to", "trust", "tension", "stage", "recent")
_BEAT = ("turn", "clock", "location", "summary", "quotes", "state_shifts", "open_action")
_EDGE_KEYS = frozenset(_EDGE)
_BEAT_KEYS = frozenset(_BEAT)
_LINKS = (("goal", "decision", "current_goal"), ("stance", "decision", "relationship_stance"),
          ("trust_to_player", "to_player", "trust"), ("tension", "to_player", "tension"),
          ("stage", "to_player", "stage"))


def _table(items, fields, common=()):
    """Elide a column only when it has the same value on every row."""
    shared = {}
    for key in common:
        value = items[0][key]
        if (isinstance(value, str) or value == []) and all(item[key] == value for item in items[1:]):
            shared[key] = value
    columns = [k for k in fields if k not in shared]
    result = {"shared": shared} if shared else {}
    result.update(fields=columns, rows=[[item[k] for k in columns] for item in items])
    return result


def _facts(items):
    # Keep truth markers on the relevant row, never in shared metadata.
    if any(not isinstance(f, dict) or not _FACT_KEYS <= f.keys() <= _FACT_FIELDS for f in items):
        return items
    fields = ["id", "visibility", "text"]
    if any(len(f) > len(_FACT_KEYS) for f in items):
        fields.append("flags")
        items = [dict(f, flags={k: f[k] for k in _FLAGS if k in f}) for f in items]
    return _table(items, fields, ("visibility",))


def _relationships(items):
    if any(not isinstance(e, dict) or e.keys() != _EDGE_KEYS for e in items):
        return items
    part = {"relationships": items}
    opening._pair_relationships(part, partial=True)
    paired = part["relationships"]
    if paired is items:
        return _table(items, _EDGE)
    if "directed" in paired:
        if len(paired["paired"]["rows"]) < 2:
            return _table(items, _EDGE)
        paired["directed"] = _table(paired["directed"], _EDGE)
    return paired


def _beats(items):
    if any(not isinstance(b, dict) or b.keys() != _BEAT_KEYS for b in items):
        return items
    return _table(items, _BEAT, ("location", "summary", "quotes", "state_shifts", "open_action"))


def _share_present(view):
    """Keep names, current voice, mood and ability to act at the scene."""
    people = view.get("present_npcs")
    cards = view.get("characters")
    if not isinstance(people, list) or not people or not isinstance(cards, list) or "present_shared" in view:
        return
    if any(not isinstance(c, dict) or not isinstance(c.get("id"), str) for c in cards + people):
        return
    by_id = {c["id"]: c for c in cards}
    if len(by_id) != len(cards):
        return
    brief = []
    for person in people:
        card = by_id.get(person["id"])
        if not card:
            return
        item = dict(person)
        for key in ("age", "gender", "tier", "role"):
            if key in card and key not in item:
                return
            opening._share_field(item, key, card, key)
        for key, section, source in _LINKS:
            block = card.get(section, {})
            if not isinstance(block, dict) or (source in block and key not in item):
                return
            opening._share_field(item, key, block, source)
        brief.append(item)
    hint = "在场摘要缺项按id见characters，目标和立场见decision，信任、张力和阶段见to_player。"
    saved = cx.size_of(people) - cx.size_of(brief) - (cx.size_of({"present_shared": hint}) - 1)
    if saved > 0:
        view.update(present_npcs=brief, present_shared=hint)
        return saved


def _long_view(context):
    # Copy the top level only. Tables replace whole lists without mutating
    # their contents, which may also be referenced by a replayed receipt.
    view = dict(context)
    saved = 0
    if view["depth"] == "full":
        saved = _share_present(view) or 0
    for key, minimum, pack in (("known_facts", 5, _facts), ("player_facts", 5, _facts),
                               ("relationships", 4, _relationships), ("recent_micro_beats", 3, _beats)):
        items = context.get(key)
        if isinstance(items, list) and len(items) >= minimum:
            table = pack(items)
            if table is not items:
                delta = cx.size_of(items) - cx.size_of(table)
                if delta > 0:
                    view[key] = table
                    saved += delta
    if not saved:
        return None
    # Replaced values keep the same top-level keys. Charge the hint with
    # its separating comma, then let total_bytes account for digit changes.
    view["size_bytes"] -= saved
    return view


def compact(body):
    """Return a replacement only if it leaves the original receipt intact."""
    view = body.get("context")
    if (not isinstance(view, dict) or view.get("depth") not in ("full", "brief")
            or type(view.get("size_bytes")) is not int or type(body.get("context_bytes")) is not int
            or cx.total_bytes(view) != body["context_bytes"]):
        return None
    if "opening" in body:
        start = body["opening"]
        if (not isinstance(start, dict) or not isinstance(start.get("npcs"), list) or len(start["npcs"]) != 4
                or "name_pool" not in view or view["depth"] != "full"):
            return None
        smaller = next(opening.alternatives(view, start, named_only=True), None)
        if smaller is not None:
            smaller["size_bytes"] = cx.size_of(smaller)
    else:
        smaller = _long_view(view)
    if smaller is None:
        return None
    total = cx.total_bytes(smaller)
    if total >= body["context_bytes"]:
        return None
    return {"context": smaller, "context_bytes": total}


def _share_observers(view):
    """Use only complete, identical public labels in this same response."""
    scene = view.get("scene", {})
    if not isinstance(scene, dict):
        return None
    nearby, witnesses = view.get("nearby"), scene.get("witnesses")
    if "cast_ref" in view or not isinstance(nearby, list) or not isinstance(witnesses, list):
        return None
    people = {}
    for group in ("characters", "background"):
        if not isinstance(view.get(group, []), list):
            return None
        for person in view.get(group, []):
            if not isinstance(person, dict):
                return None
            cid = person.get("id")
            if not isinstance(cid, str) or cid in people:
                return None
            people[cid] = person
    if not nearby and not witnesses:
        return None
    for label in nearby + witnesses:
        if not isinstance(label, dict) or label.keys() != {"id", "name", "role"}:
            return None
        if not all(isinstance(value, str) for value in label.values()):
            return None
        source = people.get(label["id"])
        if not source or label["name"] != source.get("name") or label["role"] != source.get("role"):
            return None
    return dict(view, cast_ref="按id查人物表", nearby=[{"id": p["id"]} for p in nearby],
                scene=dict(scene, witnesses=[{"id": p["id"]} for p in witnesses]))


def _share_basis(view):
    """A visible, unmarked fact can point to its exact text in this same reply."""
    facts = view.get("known_facts")
    leverage = view["safety"].get("leverage")
    if not isinstance(facts, dict) or not isinstance(leverage, list) or not leverage:
        return None
    fields = facts.get("fields")
    if not isinstance(fields, list) or not isinstance(facts.get("rows"), list):
        return None
    if "id" not in fields or "text" not in fields:
        return None
    fid, text = fields.index("id"), fields.index("text")
    flags = fields.index("flags") if "flags" in fields else None
    by_fact, seen = {}, set()
    for item in leverage:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"] or item["id"] in seen:
            return None
        seen.add(item["id"])
        key = item.get("basis_fact_id")
        if isinstance(key, str):
            by_fact[key] = item if key not in by_fact else None
    rows = list(facts["rows"])
    changed = False
    known = set()
    for i, row in enumerate(rows):
        if (not isinstance(row, list) or len(row) != len(fields) or not isinstance(row[fid], str)
                or not row[fid] or row[fid] in known):
            return None
        known.add(row[fid])
        if flags is not None and row[flags]:
            continue
        source = by_fact.get(row[fid])
        if not source or not isinstance(row[text], str) or row[text] != source.get("basis"):
            continue
        ref = {"见": "safety.leverage.basis", "id": source["id"]}
        if cx.size_of(ref) < cx.size_of(row[text]):
            rows[i] = list(row)
            rows[i][text] = ref
            changed = True
    return dict(view, known_facts=dict(facts, rows=rows)) if changed else None


def _label_links(view):
    """Last resort for a crowded full reply. Only relabel endpoints in tables.

    Every ID remains on its own character card. No ambiguity, abbreviation,
    changes to operations, or references to anyone outside this response.
    """
    links = view.get("relationships")
    if not isinstance(links, dict) or links.keys() not in ({"paired", "directed"}, {"fields", "rows"}):
        return None
    from unicodedata import normalize

    names = {"player": "player"}
    taken = {"player"}
    player = view.get("player", {}).get("name")
    if not isinstance(player, str):
        return None
    taken.add(normalize("NFKC", player).strip().casefold())
    for block in ("characters", "background", "standby_cast"):
        if not isinstance(view.get(block, []), list):
            return None
        for person in view.get(block, []):
            if not isinstance(person, dict):
                return None
            name, cid = person.get("name"), person.get("id")
            if not isinstance(name, str) or not name.strip() or not name.isprintable() or not isinstance(cid, str):
                return None
            label = normalize("NFKC", name).strip().casefold()
            if label in taken or cid in names:
                return None
            taken.add(label)
            if block == "characters":
                names[cid] = name
    if any(normalize("NFKC", cid).casefold() in taken for cid in names if cid != "player"):
        return None
    labeled = {"by_name": True}
    for key in (("paired", "directed") if "paired" in links else (None,)):
        table = links[key] if key else links
        if not isinstance(table, dict) or not isinstance(table.get("rows"), list):
            return None
        fields = table.get("fields")
        if not isinstance(fields, list) or fields[:2] not in (["from", "to"], ["a", "b"]):
            return None
        rows = []
        for row in table["rows"]:
            if not isinstance(row, list) or len(row) != len(fields):
                return None
            a, b = row[:2]
            if not isinstance(a, str) or not isinstance(b, str) or a not in names or b not in names:
                return None
            rows.append([names[a], names[b], *row[2:]])
        if key:
            labeled[key] = dict(table, rows=rows)
        else:
            labeled.update(table, rows=rows)
    return dict(view, relationships=labeled)


def _direction_views(view, hooks):
    """Try the direct refill first. Never pool a person's actions or stance."""
    trial = dict(view, plot_hooks=hooks)
    yield trial
    shared = _share_observers(trial) if view["depth"] == "full" else _share_basis(trial)
    if shared:
        yield shared
    if view["depth"] == "full":
        labeled = _label_links(trial)
        if labeled:
            yield labeled


def refill_directions(packet, hooks, room):
    """Restore a complete group within the compact reply's actual byte budget."""
    view = packet["context"]
    prefix = view.get("plot_hooks", [])
    if (view["depth"] not in ("full", "brief") or view.get("turn", 0) <= 1
            or view.get("preferences", {}).get("assistant") is not True
            or view.get("safety", {}).get("paused") is not False
            or not isinstance(hooks, list) or len(hooks) != 3
            or not all(isinstance(h, str) and h for h in hooks)
            or not isinstance(prefix, list) or len(prefix) >= 3 or prefix != hooks[:len(prefix)]):
        return packet
    before = packet["context_bytes"]
    limit = cx.BRIEF_LIMIT if view["depth"] == "brief" else cx.FULL_LIMIT
    for trial in _direction_views(view, hooks):
        trial.pop("size_bytes", None)
        trial["size_bytes"] = cx.size_of(trial)
        total = cx.total_bytes(trial)
        # Include the digits in the sibling context_bytes, even at 9999/10000.
        if total <= limit and total - before + len(str(total)) - len(str(before)) <= room:
            return {"context": trial, "context_bytes": total}
    return packet


def fit_groups(packet, excess):
    """An exceptionally large opening still needs the existing column layout."""
    limit = packet["context_bytes"] - excess
    view = packet["context"]
    del view["size_bytes"]
    for candidate in opening.grouped_alternatives(view):
        sized = dict(candidate, size_bytes=cx.size_of(candidate))
        total = cx.total_bytes(sized)
        if total <= limit:
            return {"context": sized, "context_bytes": total}
    return None
