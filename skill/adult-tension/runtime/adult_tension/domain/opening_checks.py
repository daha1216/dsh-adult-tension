"""Structural checks on generated openings and the anti-collapse gate.

check_opening() is the structural validation run on fixed seeds
(ACCEPTANCE.md section 3). diversity() simulates consecutive random
openings exactly the way new-game picks them (history-aware), and measures
the CONTENT_BIBLE.md section 4 metrics.
"""

from collections import Counter
import math

from ..errors import AppError
from . import invariants
from . import opening
from . import rng
from . import structure as ST
from . import text as TX


def check_opening(state, pack, opening_payload=None):
    """Problems (strings) with one generated opening."""
    problems = []
    world_ids = {"player"}
    world_ids |= {t["id"] for t in pack["character_templates"]}
    world_ids |= {b["id"] for b in pack["background_cast"]}
    for cid, char in state["characters"].items():
        if cid not in world_ids:
            problems.append("角色 %s 不来自本世界包" % cid)
        if not isinstance(char.get("age"), int) or char["age"] < 18:
            problems.append("角色 %s 年龄不合规" % cid)
        if not char.get("adult_context"):
            problems.append("角色 %s 缺少成年身份" % cid)
    location_ids = {loc["id"] for loc in pack["locations"]}
    if state["scene"]["location_id"] not in location_ids:
        problems.append("开局地点不在本世界包")
    present = state["scene"]["present"]
    for i, a in enumerate(present):
        for b in present[i + 1 :]:
            if "%s>%s" % (a, b) not in state["relationships"] or "%s>%s" % (b, a) not in state["relationships"]:
                problems.append("在场的 %s 与 %s 之间没有关系边" % (a, b))
    for key, edge in state["relationships"].items():
        if not edge["history"] or not edge["history"][0]["reason"]:
            problems.append("关系 %s 缺少原因" % key)
    majors = [c for c in state["characters"].values() if c["tier"] == "major"]
    families = [c["family"] for c in majors if c.get("family")]
    if len(families) != len(set(families)):
        problems.append("同一局的重要人物同姓")
    names = [c["name"] for c in majors if c.get("name")]
    if len(names) != len(set(names)):
        problems.append("同一局的重要人物重名")
    events = list(state["events"].values())
    if state["mode"] == "pressure":
        tiers = {e["tier"] for e in events}
        if tiers != {"immediate", "near", "far"}:
            problems.append("压力模式开局缺少三层事件：%s" % sorted(tiers))
        if not any(e["tier"] == "far" and e["kind"] == "foreshadow" for e in events):
            problems.append("远期层必须是伏笔")
    else:
        if any(e["kind"] in ("deadline", "chance") for e in events):
            problems.append("日常模式开局出现了倒计时或概率事件")
        elif events:
            problems.append("日常模式开局不应有预设事件")
    sources = (state, opening_payload) if opening_payload is not None else (state,)
    found_brace = False
    for source in sources:
        for value in _strings(source):
            if TX.PLACEHOLDER_RE.search(value) or TX.ANY_BRACE_RE.search(value):
                problems.append("未渲染的占位：%s" % value[:40])
                found_brace = True
                break
        if found_brace:
            break
    problems.extend(p["reason"] for p in invariants.check(state))
    return problems


def _strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)


def seed_stream(base):
    """A deterministic stand-in for the random seed source."""
    index = 0
    while True:
        yield 1 + int(rng.unit(base, "gate.stream", index) * 999999)
        index += 1


_DIVERSITY_CACHE = {}


def _cached_diversity_plan(pack, mode, conditions):
    key = (id(pack), pack.get("id"), mode)
    cached = _DIVERSITY_CACHE.get(key)
    if cached is not None and cached[0] is pack:
        return cached[1], cached[2], cached[3], cached[4]
    cond = opening.with_player_gender(pack, conditions)
    tuples, reasons = opening.plan_candidates(pack, mode, cond)
    id_candidates = opening._identity_candidates(pack, cond)
    id_by_combo = {}
    for combo in pack.get("cast_combos", ()):
        id_by_combo[combo["id"]] = [i for i in id_candidates if opening._identity_fits(i, combo)]
    if len(_DIVERSITY_CACHE) >= 64:
        _DIVERSITY_CACHE.clear()
    _DIVERSITY_CACHE[key] = (pack, cond, tuples, reasons, id_by_combo)
    return cond, tuples, reasons, id_by_combo


def diversity(pack, mode, base=1, count=20):
    """Simulate `count` consecutive random openings for one world and mode."""
    if type(count) is not int or count <= 0:
        raise ValueError("count 必须是正整数：%r" % (count,))
    conditions = opening.normalize_conditions({"mode": mode, "locks": {"world_id": pack["id"]}})
    history = []
    stream = seed_stream(base * 1000 + (1 if mode == "daily" else 2))
    results = []
    if mode in ("daily", "pressure"):
        opening._validate_player_age(conditions["player"])
        cond, tuples, reasons, id_by_combo = _cached_diversity_plan(pack, mode, conditions)
        if not tuples:
            raise opening.no_match(reasons, pack["id"], cond, world_title=pack.get("title"))

        def evaluate(seed):
            combo, item, location_id, hook = opening._choose(seed, tuples)
            identities = id_by_combo.get(combo["id"], ())
            if identities:
                identity = rng.pick(seed, "opening.identity", identities)
            else:
                identity = dict(opening._custom_identity(cond))
                if not cond["player"].get("social_position"):
                    identity["social_position"] = combo["player_positions"][0]
            res = {
                "world_id": pack["id"],
                "mode": mode,
                "combo_id": combo["id"],
                "power_structure": combo["power_structure"],
                "location_id": location_id,
                "hook_id": hook["id"],
                "hook_kind": hook["kind"],
                "identity_id": identity["id"],
                "activity_id": item["id"] if mode == "daily" else None,
                "pressure_id": item["id"] if mode == "pressure" else None,
            }
            res["signature"] = opening.signature(res)
            return res
    else:

        def evaluate(seed):
            return opening.plan(pack, seed, conditions)[0]

    for _ in range(count):
        _seed, result = opening.choose_seed(evaluate, stream, history)
        history.insert(0, dict(result))
        results.append(result)
    signatures = {r["signature"] for r in results}
    structures = Counter(r["power_structure"] for r in results)
    identities = Counter(r["identity_id"] for r in results)
    hooks = Counter(r["hook_kind"] for r in results)
    approach_share = hooks.get("approach", 0) / float(count)
    min_structure = min(structures.get(s, 0) for s in ST.POWER_STRUCTURES) / float(count)
    sig_need = max(1, math.ceil(0.6 * count))
    id_need = min(3, count)
    checks = {
        "signatures": {"value": len(signatures), "need": ">= %d" % sig_need, "pass": len(signatures) >= sig_need},
        "min_power_structure_share": {"value": round(min_structure, 3), "need": ">= 0.15", "pass": min_structure >= 0.15},
        "identities": {"value": len(identities), "need": ">= %d" % id_need, "pass": len(identities) >= id_need},
        "approach_hook_share": {"value": round(approach_share, 3), "need": ">= 0.60", "pass": approach_share >= 0.60},
    }
    return {
        "world_id": pack["id"],
        "mode": mode,
        "base": base,
        "count": count,
        "pass": all(c["pass"] for c in checks.values()),
        "checks": checks,
        "power_structures": dict(structures),
        "identities": dict(identities),
        "hook_kinds": dict(hooks),
    }


def fixed_seed_openings(pack, seeds=range(1, 11)):
    """Structural check of openings for fixed seeds in both modes."""
    failures = []
    count = 0
    for mode in ("daily", "pressure"):
        if mode == "daily" and not pack["daily_activities"]:
            continue
        if mode == "pressure" and not pack["pressures"]:
            continue
        for seed in seeds:
            conditions = opening.normalize_conditions({"mode": mode, "locks": {"world_id": pack["id"]}})
            try:
                state, payload = opening.build(pack, seed, conditions, "check")
            except AppError as err:
                failures.append({"mode": mode, "seed": seed, "problems": [err.message]})
                continue
            count += 1
            problems = check_opening(state, pack, payload)
            if problems:
                failures.append({"mode": mode, "seed": seed, "problems": problems})
    return count, failures
