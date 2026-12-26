from ..domain import facts as FA


def player_fact_text(fact, player, *, source=None, known_keys=()):
    """Label a debunked claim only once the player knows it is false."""
    text = fact.get("text") or ""
    if text and FA.belief_marker(fact, player, source=source, known_keys=known_keys) == "known_false":
        return "【已知不实】" + text
    return text


def label_claims(facts, player):
    """Label a complete list for display only, keeping stored facts untouched."""
    known = {f["key"] for f in facts if f.get("truth") and f.get("key") and player in (f.get("known_by") or ())}
    return [
        dict(f, text=player_fact_text(f, player, known_keys=known)) if f.get("truth") is False else f
        for f in facts
    ]
