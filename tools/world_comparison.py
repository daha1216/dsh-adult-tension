"""Contrast the decisions and consequences of different worlds. Editorial leads only."""

from collections import Counter
import math
import re


def _sections(pack):
    cast = pack["character_templates"]
    pressures = pack["pressures"]
    return {
        "rules": [r["text"] for r in pack["rules"]] + pack["customs"],
        "motives": [v for c in cast for v in [c["decision"]["core_value"], *c["decision"]["goal_options"]]],
        "means": [v for c in cast for v in [c["identity"]["authority"], *c["identity"]["resources"],
                                              *c["identity"]["limits"]]],
        "choices": [v for p in pressures for v in [p["objective"], p["choice"], *[x["option"] for x in p["exits"]]]],
        "consequences": [v for p in pressures for v in [p["far"]["trigger"], p["far"]["consequence"],
                                                        *[x["cost"] for x in p["exits"]]]],
        "daily": [v for a in pack["daily_activities"] for v in [a["title"], *a["beats"]]],
    }


def _without_labels(pack):
    names = [pack["title"], pack["region"]]
    names.extend(r["name"] for r in pack["locations"])
    names.extend(c["public_role"] for c in pack["character_templates"])
    names.extend(c["role"] for c in pack["player_identities"])
    names.extend(t for c in pack["background_cast"] for t in (c["role"], c["name"]))
    labels = sorted({v for v in names if v and len(v) > 1}, key=lambda text: (-len(text), text))
    return re.compile("|".join([r"\{[^{}]*\}", *map(re.escape, labels)]))


def _phrases(texts, labels):
    # Keep names, punctuation and field boundaries from creating new word pairs.
    pairs = set()
    for text in texts:
        for part in re.findall(r"[一-鿿]+", labels.sub(" ", text)):
            pairs.update(part[i:i + 2] for i in range(len(part) - 1))
    return pairs


def profile(pack):
    labels = _without_labels(pack)
    return {key: _phrases(values, labels) for key, values in _sections(pack).items()}


def similarities(profiles):
    """Yield weighted Dice by section. Common expressions carry less weight."""
    counts = {k: Counter() for k in next(iter(profiles.values()), {})}
    for record in profiles.values():
        for k, words in record.items():
            counts[k].update(words)
    weights = {k: {x: 1 + math.log((1 + len(profiles)) / (1 + n)) for x, n in c.items()}
               for k, c in counts.items()}
    totals = {(wid, k): math.fsum(weights[k][x] for x in terms)
              for wid, record in profiles.items() for k, terms in record.items()}

    def compare(a, b):
        scores = {}
        for k, terms in profiles[a].items():
            denom = totals[a, k] + totals[b, k]
            if denom:
                common = math.fsum(weights[k][x] for x in terms & profiles[b][k])
                scores[k] = round(2 * common / denom, 5)
        return scores

    return compare


def neighbors(pack, others, limit=3):
    """Find comparable released worlds, never treat a relative rank as a defect."""
    source = pack["id"]
    profiles = {source: profile(pack)}
    titles = {}
    for other in others:
        key = other["id"]
        if key != source and other["status"] == "released":
            profiles[key] = profile(other)
            titles[key] = other["title"]
    compare = similarities(profiles)
    result = []
    for key, title in titles.items():
        scores = compare(source, key)
        if any(scores.values()):
            score = round(sum(scores.values()) / len(scores), 5)
            result.append(dict(world=key, title=title, score=score, sections=scores))
    return sorted(result, key=lambda x: (-x["score"], x["world"]))[:limit]
