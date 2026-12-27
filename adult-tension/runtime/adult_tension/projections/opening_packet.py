"""Lossless field sharing for an all-star CLI opening only.

Use the original opening as the source of matching descriptive fields. The
stored receipt and normal full-context reads never use this representation.
"""

from .. import jsonio
from ..domain.state import edge_key


def _share_field(dst, key, src, source_key):
    if key in dst and source_key in src:
        value, other = dst[key], src[source_key]
        if type(value) is type(other) and value == other:
            del dst[key]


def _share(dst, src, keys):
    for key in keys:
        _share_field(dst, key, src, key)


def _share_opening(view, opening):
    view["opening_shared"] = (
        "重复项见opening，当前地点见scene，人物按id查npcs，voices.surface见surface_voice。"
        "在场摘要共用characters及其decision和to_player。"
    )
    _share(view["world"], opening["world"], ("era", "region", "premise", "tone", "style_hint", "customs"))
    _share(view["player"], opening["player"], ("social_position", "baseline", "resources", "reputation"))
    if view.get("pressure") and opening.get("pressure"):
        _share(view["pressure"], opening["pressure"], ("title", "trigger", "objective", "choice", "location_modifier"))
    scene = opening["scene"]
    for place in view["locations"]:
        if place["id"] == scene["location_id"]:
            _share(place, scene, ("detail", "affordances"))
    cards = {c["id"]: c for c in view["characters"]}
    for npc in opening["npcs"]:
        card = cards.get(npc["id"])
        if not card:
            continue
        _share(card, npc, ("call", "appearance", "adult_context"))
        voices = card.get("voices", {})
        _share_field(voices, "surface", npc, "surface_voice")
    for item in view["present_npcs"]:
        card = cards.get(item["id"])
        if not card:
            continue
        _share(item, card, ("age", "gender", "tier", "role", "voice", "can_act"))
        decision, link = card.get("decision", {}), card.get("to_player", {})
        for key, src, other in (("goal", decision, "current_goal"), ("stance", decision, "relationship_stance"),
                                ("trust_to_player", link, "trust"), ("tension", link, "tension"), ("stage", link, "stage")):
            _share_field(item, key, src, other)


def _pair_relationships(view, *, partial=False):
    """Only merge mirrors with identical histories. Both directed scores survive."""
    edges = view["relationships"]
    keys = {"from", "to", "trust", "tension", "stage", "recent"}
    if not edges or any(not isinstance(edge, dict) or edge.keys() != keys
                        or not isinstance(edge["from"], str) or not isinstance(edge["to"], str)
                        for edge in edges):
        return
    by_pair = {(e["from"], e["to"]): e for e in edges}
    if len(by_pair) != len(edges) or list(by_pair) != sorted(by_pair, key=lambda p: edge_key(*p)):
        return
    rows, directed = [], []
    for (a, b), forward in by_pair.items():
        back = by_pair.get((b, a))
        if (a == b or not back or not isinstance(forward["stage"], str)
                or forward["stage"] != back["stage"] or forward["recent"] != back["recent"]
                or not isinstance(forward["recent"], list)
                or not all(isinstance(reason, str) for reason in forward["recent"])):
            if not partial:
                return
            directed.append(forward)
            continue
        if a < b:
            rows.append([a, b, forward["trust"], forward["tension"], back["trust"], back["tension"],
                         forward["stage"], forward["recent"]])
    if not rows:
        return
    pairs = {
        "fields": ["a", "b", "a→b信任", "a→b张力", "b→a信任", "b→a张力", "共同阶段", "共同原因"],
        "rows": rows,
    }
    view["relationships"] = {"paired": pairs, "directed": directed} if directed else pairs


def _group_card_fields(view, key):
    """Keep the character list and personal identifiers readable."""
    cards = view["characters"]
    blocks = [card.get(key) for card in cards]
    if not blocks or not all(isinstance(b, dict) and b and b.keys() == blocks[0].keys() for b in blocks):
        return
    fields = list(blocks[0])
    if "character_fields" not in view:
        view["opening_shared"] += "同名数组按character_fields读。"
    view.setdefault("character_fields", {})[key] = fields
    for card, block in zip(cards, blocks):
        card[key] = [block[field] for field in fields]


def _can_share(context, opening):
    """Only share complete, uniquely identifiable opening cards.

    In a partial old receipt a missing field might mean it was intentionally
    absent, not a reference to the matching opening description.
    """
    for key, fields in (("world", ("title", "era", "region", "premise", "tone", "style_hint", "customs")),
                        ("scene", ("privacy", "visibility")),
                        ("player", ("role", "social_position", "baseline", "resources", "reputation")),
                        ("pressure", ("title", "trigger", "objective", "choice", "location_modifier"))):
        original, source = context.get(key, {}), opening.get(key, {})
        if not isinstance(original, dict) or not isinstance(source, dict):
            return False
        if any(field in source and field not in original for field in fields):
            return False
    if not isinstance(context.get("relationships"), list):
        return False
    for items in (opening.get("npcs"), context.get("characters"), context.get("present_npcs"), context.get("locations")):
        if not isinstance(items, list) or any(not isinstance(i, dict) or not isinstance(i.get("id"), str) for i in items):
            return False
        if len({i["id"] for i in items}) != len(items):
            return False
    cards = {c["id"]: c for c in context["characters"]}
    if cards.keys() != {n["id"] for n in opening["npcs"]}:
        return False
    scene = opening["scene"]
    for place in context["locations"]:
        if place["id"] == scene["location_id"] and any(k in scene and k not in place for k in ("detail", "affordances")):
            return False
    for card in cards.values():
        if (not {"call", "role", "appearance", "adult_context"} <= card.keys()
                or not all(isinstance(card.get(k), dict) for k in ("decision", "voices", "to_player"))
                or "surface" not in card["voices"]):
            return False
    return all(n["id"] in cards and {"age", "gender", "tier", "role", "voice", "can_act",
                                      "goal", "stance", "trust_to_player", "tension", "stage"} <= n.keys()
               for n in context["present_npcs"])


def alternatives(context, opening, *, named_only=False):
    """Yield successively smaller views of the same private copy.

    Never interpret ordinary world cards, custom text or non-remix receipts as
    all-star layouts. Each step keeps the original opening and template intact.
    """
    signature = opening.get("signature")
    if not isinstance(signature, str) or not signature.startswith(("remix_mansion_", "remix_circle_")):
        return
    parts = signature.split("|")
    if len(parts) != 5 or parts[2] != "rmx_combo_allstar":
        return
    # Old receipts are replayed as stored. Only project a recognized layout.
    if not {"world", "scene", "player", "npcs"} <= opening.keys() or not isinstance(opening["scene"], dict):
        return
    if "location_id" not in opening["scene"] or (named_only and not _can_share(context, opening)):
        return
    required = {"world", "scene", "player", "locations", "characters", "present_npcs", "relationships"}
    if not required <= context.keys() or "opening_shared" in context or "character_fields" in context:
        return
    view = jsonio.copy(context)
    view.pop("size_bytes")
    _share_opening(view, opening)
    if not named_only:
        yield view
    _pair_relationships(view)
    if not named_only:
        yield view
    _share(view["world"], opening["world"], ("title",))
    _share(view["scene"], opening["scene"], ("privacy", "visibility"))
    # Keep named decision and boundary fields for as long as possible.
    _share(view["player"], opening["player"], ("role",))
    people = {npc["id"]: npc for npc in opening["npcs"]}
    for card in view["characters"]:
        _share(card, people.get(card["id"], {}), ("role",))
    yield view
    if not named_only:
        yield from grouped_alternatives(view)


def grouped_alternatives(view):
    """Continue fitting a private, already-shared opening, without copying it again."""
    for key in ("identity", "situation", "decision", "intimacy"):
        _group_card_fields(view, key)
        yield view
    # If even the grouped cards are too large, shorten only the reading
    # hint before the caller considers removing spare name suggestions.
    if "character_fields" in view:
        yield dict(view, opening_shared=(
            "重复项见opening和characters，人物按id。surface见surface_voice。同名数组按character_fields读。"
        ))
