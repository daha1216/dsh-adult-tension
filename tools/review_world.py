"""检查一个内置世界的源文件或独立草稿，不调用模型、不开局写档。"""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _runtime  # noqa: E402

_runtime.use_runtime()
import compile_content as compiler  # noqa: E402
import preview_openings  # noqa: E402
import world_authoring as author  # noqa: E402
import world_comparison  # noqa: E402
import world_continuity as continuity_checks  # noqa: E402
import world_scenes  # noqa: E402
from world_continuity import pressure_times  # noqa: E402
from adult_tension import schema as S  # noqa: E402
from adult_tension.application.verify import GATE_BASES  # noqa: E402
from adult_tension.content.store import ContentStore  # noqa: E402
from adult_tension.domain import opening, opening_checks, remix, simulation, structure, worldpack  # noqa: E402
from adult_tension.errors import AppError, CONTENT_ERROR  # noqa: E402
from adult_tension.projections import context  # noqa: E402

# A default player may fall back to another gender for a locked identity.
PROFILES = (None, "male", "female", "nonbinary")
REFERENCE_FIELDS = frozenset({
    "extends", "witnesses", "exits", "location_id", "location_ids", "identity_ids", "slots", "slot",
    "tension_engine_ids", "daily_tension_rule_id", "a", "b", "hook_ids", "holder", "subject", "requires", "tags", "content_tags",
})


def source_path(name):
    if not re.fullmatch(S.ID_PATTERN, name):
        return Path(name)
    paths = [Path(compiler.SRC, folder, name + ".json") for folder in ("worlds", "drafts")]
    if all(p.is_file() for p in paths):
        raise ValueError("正式目录和草稿目录都有 %s，请指定完整文件路径。" % name)
    return paths[1] if paths[1].is_file() else paths[0]


def reference_edges(value, path="$", field=None):
    """Index every explicit ID or placeholder once, including dangling references."""
    if isinstance(value, dict):
        for key, item in value.items():
            sub = path + "." + key
            if field == "pressure_modifiers":
                yield key, sub
            yield from reference_edges(item, sub, None if field == "pressure_modifiers" else key)
    elif isinstance(value, list):
        for i, item in enumerate(value):
            yield from reference_edges(item, "%s[%d]" % (path, i), field)
    elif isinstance(value, str):
        if field in REFERENCE_FIELDS:
            yield value, path
        for token in dict.fromkeys(re.findall(r"\{([a-z0-9_]{1,40})[.}]", value)):
            yield token, path


def references(value, target, path="$", field=None):
    """Find source paths even while the writer is repairing a dangling ID."""
    yield from dict.fromkeys(p for key, p in reference_edges(value, path, field) if key == target)


def object_trail(source, *, term=None, owners=None, paths=()):
    """Surface possible aliases next to the original passages. Never resolve ownership from text."""
    def passages():
        for path, text in author._strings(source):
            if owners is None or path in paths:
                yield path, text
                continue
            match = author.OWNER.match(path)
            if match and isinstance(source, dict):
                group = source.get(match[1])
                if isinstance(group, list) and int(match[2]) < len(group):
                    item = group[int(match[2])]
                    if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"] in owners:
                        yield path, text

    return list(world_scenes.prop_mentions(passages(), term))


def show_objects(report):
    if report.get("objects"):
        print("物件线索，别称、位置与持有者需结合上下文核对。")
    for entry in report.get("objects", ()):
        print("  ", entry["path"], entry["word"], "、".join(entry["actions"]) or "提及",
              "待核" if entry["uncertain"] else "", entry["text"])


def story_outline(pack):
    """Keep original alternatives and prerequisites for the author. No particular run is implied."""
    return dict(
        id=pack["id"], title=pack["title"], status=pack["status"], premise=pack["premise"], tone=pack["tone"],
        player_roles=[p["role"] for p in pack["player_identities"]],
        cast={c["id"]: dict(role=c["public_role"], goals=c["decision"]["goal_options"],
                            value=c["decision"]["core_value"], resources=c["identity"]["resources"])
              for c in pack["character_templates"]},
        daily=[a["title"] for a in pack["daily_activities"]],
        pressures=[dict(id=p["id"], title=p["title"], choice=p["choice"], exits=p["exits"]) for p in pack["pressures"]],
        twists=[dict(text=t["text"], requires=t["requires"]) for t in pack["twists"]],
        errors=[],
    )


def relay_examples(pack, scenes):
    """One reproducible next-act hypothesis per reachable opening pressure."""
    version = compiler.read_json(str(Path(compiler.SRC, "content.json")))["content_version"]
    by_id = {p["id"]: p for p in pack["pressures"]}
    visited = set()
    for row in scenes:
        if row["mode"] != "pressure" or row["item"] in visited:
            continue
        visited.add(row["item"])
        example = dict(continuity_checks._example(row), hook=row["hooks"][0])
        request = world_scenes._example(pack, ("pressure", row["combo"], row["item"], row["place"], example["hook"]),
                                        (row["gender"], row["identity"]))
        seed = request.pop("seed")
        state, _ = opening.build(pack, seed, opening.normalize_conditions(request), version)
        relay = preview_openings.relay_preview(state, pack)
        if relay["kind"] != "ending":
            p = by_id[relay["next_id"]]
            relay["clock_fields"] = list(continuity_checks.fixed_clocks(pack, p, relay["sites"]))
        yield dict(relay, seed=seed, example=example)


def continuity(pack, *, scenes=None):
    if scenes is None:
        scenes = []
        author.openings_by_id(pack, PROFILES, planned_rows, scenes=scenes)
    daily_public = []
    clues = list(continuity_checks.clues(pack, scenes, daily_public=daily_public))
    return dict(id=pack["id"], title=pack["title"], pressure_times=list(pressure_times(pack)),
                relays=list(relay_examples(pack, scenes)), decisions=list(author.decision_cards(pack)),
                questions=list(author.writing_questions(pack)),
                clues=clues, daily_public=daily_public, standby_clues=continuity_checks.standby_clues(pack, scenes, clues),
                **continuity_checks.shared_prose(pack, scenes), errors=[])


def display_clues(report):
    for clue in report["clues"]:
        print("  ", clue["path"], clue["reason"], clue["text"])
        for key, label in (("places", "地点"), ("hours", "时刻"), ("combos", "组合"), ("pressures", "压力")):
            if key in clue:
                print("    ", label, "、".join(clue[key]))
        if "example" in clue:
            row = clue["example"]
            args = ["--" + ("location" if k == "place" else k) + " " + v for k, v in row.items() if v]
            args.extend(("--start 17", "--seeds 1"))
            print("     示例", " ".join(args))
    if report.get("standby_clues"):
        print("另查待命人物入场后才可能遇到的问题")
        display_clues({"clues": report["standby_clues"]})


def display_shared(report):
    for key, text in report.get("tensions", {}).items():
        print("张力来源", key, text)
    for key, card in report.get("cards", {}).items():
        print("人物", key, report["labels"][key], "限制", "、".join(card["limits"]), "义务", "、".join(card["obligations"]))
        situation = card["situation"]
        print("   处境", situation["trigger"], situation["pressure"])
        for row in situation["exits"]:
            print("   个人出路", row["option"], "代价", row["cost"])
    for key, group in report["shared"].items():
        print("组合", key)
        print("   在场", "、".join(group["present"]))
        for mode, usage in group["by_mode"].items():
            meeting = "按实际地点碰面" if usage["meeting_source"] == "location" else group["stakes"]["meeting_reason"]
            print("  ", "日常" if mode == "daily" else "压力", "共同知道的张力", "、".join(usage["engines"]), "相遇", meeting)
        for role_id in group["identities"]:
            role = report["roles"][role_id]
            print("  ", role["role"], role["baseline"])
        print("   关系", group["chemistry"])
        for key, label in (("resource_gap", "资源"), ("limit_gap", "限制"),
                           ("irreplaceable_goal", "目标")):
            print("  ", label, group["stakes"][key])
        for text in group["history"]:
            print("   经历", text)


def _scene_pressures(pack, scenes):
    """Keep the prose once per pressure, with only the locations reachable by the query."""
    places = defaultdict(set)
    for scene in scenes:
        if scene["mode"] == "pressure":
            places[scene["item"]].add(scene["place"])
    times = {row["id"]: row for row in pressure_times(pack)}
    result = {}
    for p in pack["pressures"]:
        pid = p["id"]
        if pid in places:
            entry = {key: p[key] for key in ("title", "trigger", "objective", "choice", "immediate", "near", "far", "exits")}
            entry["times"] = times[pid]
            entry["modifiers"] = {loc["id"]: loc["pressure_modifiers"][pid] for loc in pack["locations"]
                                  if loc["id"] in places[pid] and pid in loc["pressure_modifiers"]}
            result[pid] = entry
    return result


def impact(raw, name, key):
    index = author.impact_index(raw, reference_edges(raw))
    result = dict(target=key, **index.get(key, dict(definitions=[], references=[], linked=[])),
                  openings=None, scenes=[], activities={}, pressures={}, errors=[])
    try:
        pack, _ = compiler.validate_source(raw, name)
    except AppError as exc:
        result["errors"] = exc.details or [dict(path="$", reason=exc.message)]
    else:
        scenes = []
        result["openings"] = author.openings_by_id(pack, PROFILES, planned_rows, scenes=scenes).get(key, {})
        result["scenes"] = [s for s in scenes if key in (s["combo"], s["item"], s["place"], *s["present"],
                                                         *s["engines"], *s["hooks"], *s["identities"])]
        if result["scenes"]:
            hooks = {h for row in result["scenes"] for h in row["hooks"]}
            activities = {row["item"] for row in result["scenes"] if row["mode"] == "daily"}
            result["activities"] = {a["id"]: dict(title=a["title"], beats=a["beats"])
                                    for a in pack["daily_activities"] if a["id"] in activities}
            result["pressures"] = _scene_pressures(pack, result["scenes"])
            result["hook_texts"] = {h["id"]: h["text"] for h in pack["hooks"] if h["id"] in hooks}
            result.update(continuity_checks.shared_prose(pack, result["scenes"], include_single=True))
            visible = hooks | {k for s in result["scenes"] for k in (s["combo"], s["item"])}
            visible.update(result["cards"])
            visible.update(result["tensions"])
            visible.update(s["place"] for s in result["scenes"])
            result["objects"] = object_trail(pack, owners=visible)
            result["clues"] = [c for c in continuity_checks.clues(pack, result["scenes"]) if c["item"] in visible]
            result["standby_clues"] = continuity_checks.standby_clues(pack, result["scenes"], result["clues"])
            result["labels"] = {row["id"]: row[field] for group, field in (
                ("player_identities", "role"), ("locations", "name"), ("character_templates", "public_role"),
                ("daily_activities", "title"), ("pressures", "title")) for row in pack[group]}
    if key not in index and not result["openings"]:
        result["errors"].append(dict(path="$", reason="源稿未找到此 ID 或引用：" + key))
    return result


def display_impact(report):
    print("查询", report["target"], "　定义", "、".join(report["definitions"]) or "本文件没有定义")
    print("直接关联", "、".join(report["linked"]) or "无")
    for path in report["references"]:
        print("  ", path)
    if report["openings"] is None:
        print("草稿尚未通过，未推算开局。--draft 查看问题。")
    else:
        print("涉及的开局候选，按玩家条件分列。身份按指定身份计算，不含候补登场。")
        for mode, counts in report["openings"].items():
            print("  ", mode, counts)
        if not report["openings"]:
            print("没有对应的直接开局候选，局中影响请核对上面的引用。")
        if report["scenes"]:
            names = report["labels"]
            print("同一段文案出现的场景（按指定身份合并四种玩家条件，配对不限）")
            for row in report["scenes"]:
                print("  ", "日常" if row["mode"] == "daily" else "压力", row["time"], names[row["place"]],
                      names[row["item"]], row["combo"])
                for field, label in (("identities", "玩家"), ("present", "在场"), ("standby", "待命")):
                    print("    ", label, "、".join(names[i] for i in row[field]) or "无")
                print("     开场线索", "、".join(row["hooks"]))
            for ident, text in report["hook_texts"].items():
                print("  ", ident, text)
            for aid, activity in report["activities"].items():
                print("日常", aid, activity["title"])
                for beat in activity["beats"]:
                    print("  ", beat)
            for pid, p in report["pressures"].items():
                print("压力", pid, p["title"], p["trigger"])
                print("  目标", p["objective"], "选择", p["choice"])
                for tier in ("immediate", "near"):
                    print("  ", p["times"][tier + "_due"], p[tier]["text"])
                print("  远期", p["times"]["far_due"], p["far"]["trigger"], p["far"]["consequence"])
                for place, text in p["modifiers"].items():
                    print("  ", names[place], text)
                for exit_row in p["exits"]:
                    print("  出路", exit_row["option"], "代价", exit_row["cost"])
            display_shared(report)
            display_clues(report)
            show_objects(report)
    if report["errors"]:
        print(report["errors"][0]["reason"])


def compact(value, spec, removed, path="$"):
    """Remove explicit schema defaults only, retaining overrides of inherited values."""
    if isinstance(spec, S.Nullable) and value is not None:
        return compact(value, spec.inner, removed, path)
    if isinstance(spec, S.Obj):
        result = {}
        for key, item in value.items():
            field = spec.fields[key]
            sub = path + "." + key
            if value.get("extends") and key in compiler.BASE_SPEC.fields:
                result[key] = item
            elif type(item) is type(field.default) and item == field.default:
                removed.append(sub)
            else:
                result[key] = compact(item, field.spec, removed, sub)
        return result
    if isinstance(spec, S.List):
        return [compact(v, spec.item, removed, "%s[%d]" % (path, i)) for i, v in enumerate(value)]
    if isinstance(spec, S.Map):
        return {k: compact(v, spec.value, removed, path + "." + k) for k, v in value.items()}
    return value


def exact_copies(pack):
    """Supplement the compiler's near-duplicate check. Shared phrases need editorial review."""
    texts = defaultdict(list)
    for path, text in worldpack.walk_texts(pack):
        if len(text) >= 16 and ".name_pools" not in path and ".title_patterns" not in path:
            texts[text].append(path)
    folder = Path(compiler.OUT, "worlds")
    if not folder.is_dir():
        raise ValueError("缺少已编译的 worlds 目录，无法对照原文。")
    for file in sorted(folder.glob("*.json")):
        if file.stem == pack["id"]:
            continue
        for other, text in worldpack.walk_texts(compiler.read_json(str(file))):
            if text in texts and ".name_pools" not in other and ".title_patterns" not in other:
                for path in texts[text]:
                    yield dict(path=path, world=file.stem, other=other, length=len(text))


def menu_info(pack):
    menu, problems = compiler.read_menu()
    if problems:
        raise AppError(CONTENT_ERROR, "菜单配置有误", problems)
    override = menu.get(pack["id"], {})
    themes, method = remix.world_theme_details(pack)
    cards = pack["character_templates"]
    rotated = remix.infer_world_audience(dict(pack, character_templates=cards[1:] + cards[:1]))
    audience = remix.infer_world_audience(pack)
    return dict(inferred_audience=audience, inferred_themes=themes, method=method, override=override,
                audience=override.get("audience", audience), themes=override.get("themes", themes),
                rotated_audience=override.get("audience", rotated))


def writing_notes(pack):
    """Quantitative prompts for CONTENT_BIBLE §3.1, separate from compatibility requirements."""
    combos, locations, hooks = pack["cast_combos"], pack["locations"], pack["hooks"]
    powers = Counter(c["power_structure"] for c in combos)
    stages = [r["stage"] for c in combos for r in c["relations"]]
    counts = worldpack.world_stats(pack)["counts"]
    # A player, each template and every randomly named background character
    # draw from the same pool. This is a writing tip, not a new schema minimum.
    needed = 1 + len(pack["character_templates"]) + sum(not b["name"] for b in pack["background_cast"])
    available = len(pack["name_pools"]["family"])
    if available < needed:
        yield ("$.name_pools.family 有 %d 个姓。若希望玩家、全部人物模板和随机取名的背景人物都有独立姓氏，"
               "可再补 %d 个。姓用尽时，待命角色只用名。") % (available, needed - available)
    for key, low, high in (("character_templates", 6, 8), ("locations", 4, 6), ("cast_combos", 8, 10),
                           ("hooks", 12, 18), ("twists", 6, 8)):
        if not low <= counts[key] <= high:
            yield "$.%s 有 %d 项，创作范围 %d–%d" % (key, counts[key], low, high)
    if len(pack["premise"]) > 150:
        yield "$.premise 超过 150 字"
    if sum(loc["privacy"] == "private" for loc in locations) < 2:
        yield "$.locations 私密地点少于 2 处"
    for i, loc in enumerate(locations):
        if len(loc["name"]) > 10:
            yield "$.locations[%d].name 超过 10 字" % i
    if any(powers[k] < 2 for k in structure.POWER_STRUCTURES):
        yield "$.cast_combos 每种权力结构至少 2 组"
    if sum(len(c["slots"]) == 1 for c in combos) < 0.8 * len(combos):
        yield "$.cast_combos 单人组合不足 80%"
    if sum(s in ("familiar", "flirting", "testing", "intimate") for s in stages) * 2 <= len(stages):
        yield "$.cast_combos 约定的四种初始关系阶段未过半"
    for key in ("daily_activities", "pressures"):
        if counts[key] < 6 or any(x["hook_ids"] for x in pack[key]):
            yield "$.%s 应至少 6 条，hook_ids 留空" % key
    if any(not h["location_ids"] for h in hooks):
        yield "$.hooks 有未绑定地点的钩子"
    if sum(h["kind"] == "approach" for h in hooks) * 2 <= len(hooks):
        yield "$.hooks 主动靠近类未过半"
    if len({t["category"] for t in pack["twists"]}) < 5:
        yield "$.twists 不足 5 类"
    used = {key for c in combos for key in c["tension_engine_ids"]}
    for i, engine in enumerate(pack["tension_engines"]):
        if engine["id"] not in used:
            yield "$.tension_engines[%d] 没有组合引用 %s" % (i, engine["id"])


def planned_rows(pack, mode, gender, identity=None, preference="any"):
    cond = opening.normalize_conditions({"mode": mode, "player": {"gender": gender}, "locks": {"identity_id": identity},
                                         "npc_gender_preference": preference})
    rows, _ = opening.plan_candidates(pack, mode, cond)
    return rows


def scene_review(pack):
    return world_scenes.review(pack, PROFILES, planned_rows)


def candidates(pack, mode, gender=None):
    hooks, places = defaultdict(set), defaultdict(set)
    items = set()
    for combo, item, loc, hook in planned_rows(pack, mode, gender):
        hooks[combo["id"]].add(hook["id"])
        places[combo["id"]].add(loc)
        items.add(item["id"])
    return hooks, places, items


def twist_options(pack, mode, profiles, version):
    """Measure initial eligibility and real choice count for each reachable pressure."""
    if not profiles:
        return {}
    result = {}
    # Daily activities never appear in twist requirements. Pressure IDs do.
    for key in sorted(profiles) if mode == "pressure" else ["daily"]:
        item = key if mode == "pressure" else next(iter(sorted(profiles)))
        gender = profiles[item]
        locks = {"pressure_id": item} if mode == "pressure" else {"activity_id": item}
        cond = opening.normalize_conditions({"mode": mode, "locks": locks, "player": {"gender": gender}})
        state, _ = opening.build(pack, 1, cond, version)
        eligible = simulation.eligible_twists(state, pack)
        choices, _ = simulation.requested_twists(state, pack)
        result[key] = {"eligible": {t["id"]: t["category"] for t in eligible}, "choices": len(choices)}
    return result


def _twist_changes(previous, pack, version):
    def options(world, mode):
        profiles = {}
        for gender in PROFILES:
            for _, item, _, _ in planned_rows(world, mode, gender):
                profiles.setdefault(item["id"], gender)
        return twist_options(world, mode, profiles, version)

    for mode in ("daily", "pressure"):
        before, after = options(previous, mode), options(pack, mode)
        for key in sorted(before.keys() | after.keys()):
            old, new = before.get(key), after.get(key)
            if old == new:
                continue
            a, b = (old or {}).get("eligible", {}), (new or {}).get("eligible", {})
            yield dict(mode=mode, pressure_id=key if mode == "pressure" else None,
                       old=old, new=new, lost=sorted(a.keys() - b.keys()), added=sorted(b.keys() - a.keys()))


def _preference_changes(previous, pack):
    def rows(world, mode, gender, preference):
        return {(c["id"], i["id"], loc, h["id"])
                for c, i, loc, h in planned_rows(world, mode, gender, preference=preference)}

    for mode in ("daily", "pressure"):
        for gender in PROFILES:
            for preference in structure.NPC_GENDER_PREFERENCES:
                if preference == "any":  # Already covered in the detailed candidate comparison.
                    continue
                old, new = (rows(world, mode, gender, preference) for world in (previous, pack))
                if old != new:
                    a, b = {row[0] for row in old}, {row[0] for row in new}
                    yield dict(mode=mode, gender=gender or "default", preference=preference,
                               lost=len(old - new), added=len(new - old),
                               lost_combos=sorted(a - b), added_combos=sorted(b - a))


def _tag_changes(previous, pack):
    def assigned(world):
        yield ("world", world["id"]), sorted(world["content_tags"])
        for group in ("character_templates", "cast_combos", "locations", "daily_activities", "pressures"):
            for row in world[group]:
                yield (group, row["id"]), sorted(row.get("tags") or ())

    before, after = dict(assigned(previous)), dict(assigned(pack))
    for group, key in sorted(before.keys() | after.keys()):
        a, b = before.get((group, key), []), after.get((group, key), [])
        if a != b:
            yield dict(group=group, id=key, old=a, new=b)


def _standby_changes(previous, pack):
    def roles(world):
        pool = {t["id"] for t in world["character_templates"]}
        return {c["id"]: pool.difference(c["slots"]) for c in world["cast_combos"]}

    before, after = roles(previous), roles(pack)
    for key in sorted(before.keys() & after.keys()):
        a, b = before[key], after[key]
        if a != b:
            yield dict(combo=key, lost=sorted(a - b), added=sorted(b - a))


def _requirement_changes(previous, pack):
    # Rebinding a twist can change the cards it activates even when every
    # opening still has exactly the same choice IDs.
    old = {t["id"]: sorted(t["requires"]) for t in previous["twists"]}
    for twist in sorted(pack["twists"], key=lambda t: t["id"]):
        key, new = twist["id"], sorted(twist["requires"])
        if key in old and old[key] != new:
            yield dict(id=key, old=old[key], new=new)


def editorial_alerts(pack, *, review=None):
    """Separate author evidence from hard validation, with stable owners across row moves."""
    if review is None:
        review = continuity(pack)
    scenes = scene_review(pack)
    for clue in review["clues"] + review["standby_clues"] + review["questions"]:
        yield dict(clue, source="continuity")
    for relay in review["relays"]:
        for field in relay.get("clock_fields", ()):
            yield dict(field, source="relay", kind="fixed_clock", item=relay["next_id"],
                       first=relay["first"], example=relay["example"], seed=relay["seed"],
                       reason="从%s接幕，按实际开幕时间起算。核对固定时刻能否沿用。" % relay["first"])
    for item in scenes["findings"]:
        yield dict(item, source="scenes", reason=scenes["labels"][item["group"]])


def _alert_map(pack):
    def stable(path):
        match = author.OWNER.match(path)
        if not match:
            return path
        owner = pack[match[1]][int(match[2])].get("id")
        return match[1] + "." + owner + path[match.end():] if owner else path

    result = {}
    for row in editorial_alerts(pack):
        key = (row["source"], row.get("group", row["kind"]), stable(row["path"]),
               stable(row.get("second", "")), row.get("target", ""), row.get("first", ""))
        result.setdefault(key, []).append(row)
    return result


def _alert_changes(previous, pack):
    before, after = _alert_map(previous), _alert_map(pack)
    for key in sorted(before.keys() | after.keys()):
        a, b = before.get(key, []), after.get(key, [])
        if a != b:
            yield dict(kind="added" if not a else "removed" if not b else "changed", owner_path=key[2],
                       before=a, after=b)


def compare_compiled(pack, menu, store=None):
    """Compare actual choices before compiling, keeping distinct player conditions separate."""
    if store is None:
        store = ContentStore(compiler.OUT)
    index = store.index()
    entry = next((row for row in index["worlds"] if row["id"] == pack["id"]), None)
    result = {"version": index["content_version"], "exists": entry is not None}
    if entry is None:
        return result
    previous = store.world(pack["id"])
    if previous["id"] != pack["id"]:
        raise ValueError("编译结果与索引 ID 不一致，无法对比")

    def options(world):
        return {(mode, gender or "default", combo["id"], item["id"], loc, hook["id"])
                for mode in ("daily", "pressure") for gender in PROFILES
                for combo, item, loc, hook in planned_rows(world, mode, gender)}

    def identity_combos(world):
        pairs, counts = set(), {}
        for identity in world["player_identities"]:
            for mode in ("daily", "pressure"):
                for gender in PROFILES:
                    key = mode, gender or "default", identity["id"]
                    rows = planned_rows(world, mode, gender, identity["id"])
                    counts[key] = len(rows)
                    pairs.update((*key, combo["id"]) for combo, *_ in rows)
        return pairs, counts

    def describe(keys, columns=("mode", "gender", "combo", "item", "location", "hook")):
        return [dict(zip(columns, row)) for row in sorted(keys)]

    before, after = options(previous), options(pack)
    old_pairs, old_counts = identity_combos(previous)
    new_pairs, new_counts = identity_combos(pack)
    identity_counts = []
    for key in sorted(old_counts.keys() | new_counts.keys()):
        old, new = old_counts.get(key, 0), new_counts.get(key, 0)
        if old != new:
            identity_counts.append(dict(mode=key[0], gender=key[1], identity=key[2], old=old, new=new))
    pair_fields = ("mode", "gender", "identity", "combo")
    removed = {}
    for key, rows in previous.items():
        if isinstance(rows, list) and rows and isinstance(rows[0], dict) and "id" in rows[0]:
            missing = {row["id"] for row in rows} - {row["id"] for row in pack[key]}
            if missing:
                removed[key] = sorted(missing)
    changes = {}
    for key, current in compiler.menu_entry(pack, menu["override"]).items():
        if entry.get(key) != current:
            changes[key] = {"old": entry.get(key), "new": current}
    result.update(lost=describe(before - after), added=describe(after - before), removed_ids=removed, menu=changes,
                  fields=list(author.field_changes(previous, pack)),
                  lost_identity_combos=describe(old_pairs - new_pairs, pair_fields),
                  added_identity_combos=describe(new_pairs - old_pairs, pair_fields),
                  identity_counts=identity_counts, twist_changes=list(_twist_changes(previous, pack, result["version"])),
                  preference_changes=list(_preference_changes(previous, pack)), tag_changes=list(_tag_changes(previous, pack)),
                  standby_changes=list(_standby_changes(previous, pack)),
                  requirement_changes=list(_requirement_changes(previous, pack)))
    result["alert_changes"] = list(_alert_changes(previous, pack)) if result["fields"] else []
    return result


def scene_notes(pack, places, mode):
    """Spot explicit place names in prose reused across locations, including memories and destinations."""
    names = {loc["id"]: loc["name"] for loc in pack["locations"]}
    for i, combo in enumerate(pack["cast_combos"]):
        if not places.get(combo["id"]):
            continue
        meeting = worldpack.meeting_template(combo, mode)
        for field, text in (("stakes.meeting_reason", meeting), ("chemistry", combo["chemistry"])):
            if text is None:
                continue
            for loc, name in names.items():
                others = places.get(combo["id"], set()) - {loc}
                if len(name) >= 2 and name in text and others:
                    yield dict(path="$.cast_combos[%d].%s" % (i, field), combo=combo["id"],
                               text=text, written=name, other={k: names[k] for k in sorted(others)})


def hook_limits(pack, mode, choices):
    """Explain which existing hook restrictions an author can review."""
    items = pack["daily_activities" if mode == "daily" else "pressures"]
    for combo in pack["cast_combos"]:
        active = choices.get(combo["id"], set())
        if len(active) != 1:
            continue
        alternatives = [h for h in pack["hooks"] if h["slot"] in combo["slots"] and h["id"] not in active]
        if not alternatives:
            reason = "出场人物只写了一条钩子"
        elif not any(not h["location_ids"] or set(h["location_ids"]).intersection(item["location_ids"])
                     for h in alternatives for item in items):
            reason = "其他钩子的地点与本模式没有交集"
        else:
            reason = "核对活动或压力的 hook_ids、地点与把柄涉及的人物"
        yield dict(combo=combo["id"], hook=next(iter(active)), reason=reason)


def mode_report(pack, mode, data, errors):
    hooks, places, items = candidates(pack, mode)
    all_hooks = {k: set(v) for k, v in hooks.items()}
    # One reachable player profile per item suffices: twist eligibility checks
    # mode, pressure ID and the full cast, including standby templates.
    profiles = dict.fromkeys(items)
    extra_items, extra_combos = {}, {}
    for gender in PROFILES[1:]:
        other, other_places, other_items = candidates(pack, mode, gender)
        extra_items[gender] = sorted(other_items - profiles.keys())
        extra_combos[gender] = {k: sorted(other[k]) for k in sorted(other.keys() - all_hooks.keys())}
        for key in extra_items[gender]:
            profiles[key] = gender
        for key, choices in other.items():
            all_hooks.setdefault(key, set()).update(choices)
            places[key].update(other_places[key])
    pool = pack["pressures" if mode == "pressure" else "daily_activities"]
    used_hooks = set().union(*all_hooks.values())
    report = {
        "hooks": {k: sorted(v) for k, v in hooks.items()},
        "all_hooks": {k: sorted(v) for k, v in all_hooks.items()},
        **{gender + "_extra": extra_combos[gender] for gender in PROFILES[1:]},
        "extra_items": extra_items,
        "unseen": [c["id"] for c in pack["cast_combos"] if c["id"] not in all_hooks],
        "unseen_items": [item["id"] for item in pool if item["id"] not in profiles],
        "unseen_hooks": [h["id"] for h in pack["hooks"] if h["id"] not in used_hooks],
        "places": list(scene_notes(pack, places, mode)),
        "limited": list(hook_limits(pack, mode, all_hooks)),
    }
    if not items:
        errors.append(dict(path=mode, reason="默认条件无可用开局，请核对身份、组合、地点及钩子"))
        return report

    report["twist_options"] = twist_options(pack, mode, profiles, data["content_version"])
    twists = {key: row["choices"] for key, row in report["twist_options"].items()}
    report["twists"] = twists
    report["twist_min"] = min(twists.values())

    sizes = Counter()
    upgrades = 0
    cond = opening.normalize_conditions({"mode": mode, "locks": {"world_id": pack["id"]}})
    for seed in range(1, 11):
        state, payload = opening.build(pack, seed, cond, data["content_version"])
        state["session_id"] = "s_01234567"
        for message in opening_checks.check_opening(state, pack, payload):
            errors.append(dict(path="%s[%d]" % (mode, seed), reason=message))
        for requested, view in (("brief", context.brief(state, data)), ("full", context.full(state, data))):
            depth = view["depth"]
            size = context.size_of(view)
            limit = context.BRIEF_LIMIT if depth == "brief" else context.FULL_LIMIT
            if depth == "blocked" or size > limit:
                errors.append(dict(path="%s[%d].%s" % (mode, seed, requested), reason="叙事上下文超限或阻断"))
            elif depth != requested:
                upgrades += 1
            sizes[depth] = max(sizes[depth], size)
    report.update(max_bytes=dict(sizes), brief_upgrades=upgrades, fixed=10, diversity=[])
    for base in GATE_BASES:
        result = opening_checks.diversity(pack, mode, base)
        report["diversity"].append(result["checks"])
        for key, check in result["checks"].items():
            if not check["pass"]:
                errors.append(dict(path="%s.base%d.%s" % (mode, base, key), reason="%s，要求 %s" % (check["value"], check["need"])))
    return report


def review(raw, name, copies=False, compact_to=None, compare=False):
    dest = Path(compact_to) if compact_to is not None else None
    destination_issue = None
    if dest is not None:
        if dest.exists() or dest.is_symlink():
            destination_issue = "目标已存在，未写入或覆盖。请换一个新文件名。"
        elif not dest.parent.is_dir():
            destination_issue = "目标目录不存在或不是目录，未写入副本。"
    pack, tags = compiler.validate_source(raw, name)
    removed = []
    short = compact(raw, worldpack.WORLD, removed)
    version = compiler.read_json(str(Path(compiler.SRC, "content.json")))["content_version"]
    data = {"world": pack, "tags": tags, "content_version": version}
    errors = []
    modes = {mode: mode_report(pack, mode, data, errors) for mode in ("daily", "pressure")}
    size = author.writing_size(pack)
    han = size["total"]
    report = dict(id=pack["id"], title=pack["title"], status=pack["status"], han=han, defaults=removed,
                  counts=worldpack.world_stats(pack)["counts"], menu=menu_info(pack), modes=modes,
                  pressure_times=list(pressure_times(pack)), notes=list(writing_notes(pack)), errors=errors)
    for row in report["pressure_times"]:
        if row["stated_minutes"] is not None and row["stated_minutes"] != row["deadline_minutes"]:
            report["notes"].append(
                "%(path)s 请核对「%(text)s」中的 %(stated_minutes)d 分钟是否指同一事件。"
                "开局 %(start)s，近期事件在 %(deadline_minutes)d 分钟后到期（%(near_due)s）。" % row)
    if name != pack["id"] + ".json":
        report["notes"].append("加入正式目录时文件名应为 %s.json" % pack["id"])
    if not 9500 <= han <= 11500:
        report["notes"].append("含备注约 %d 汉字，新写范围 9500–11500，精炼重构范围 9000–12000" % han)
    for group, limit in (("character_templates", 1800), ("pressures", 450)):
        for path, count in size[group].items():
            if count > limit:
                report["notes"].append("%s 约 %d 汉字，创作上限 %d" % (path, count, limit))
    if copies:
        report["copies"] = list(exact_copies(pack))
        store = ContentStore(compiler.OUT)
        others = (store.world(w["id"]) for w in store.index()["worlds"]
                  if w["status"] == "released" and w["id"] != pack["id"])
        report["story_neighbors"] = world_comparison.neighbors(pack, others)
    if compare:
        report["comparison"] = compare_compiled(pack, report["menu"])
        scenes = []
        author.openings_by_id(pack, PROFILES, planned_rows, scenes=scenes)
        report["clues"] = list(continuity_checks.clues(pack, scenes))
    if dest is not None:
        if destination_issue or errors:
            errors.append(dict(path="--compact-to", target=str(dest),
                               reason=destination_issue or "单包检查未通过，未写入副本。"))
        else:
            try:
                restored, _ = compiler.validate_source(short, name)
                if compiler.dump(restored) != compiler.dump(pack):
                    raise ValueError("省略默认字段后编译结果不同。")
                with dest.open("x", encoding="utf-8", newline="\n") as handle:
                    handle.write(json.dumps(short, ensure_ascii=False, indent=2) + "\n")
            except (AppError, ValueError, OSError) as err:
                errors.append(dict(path="--compact-to", target=str(dest), reason="未写入等价副本。%s" % err))
            else:
                report["compact_to"] = str(dest)
    return report


def display_comparison(diff):
    if not diff["exists"]:
        print("版本 %s 的编译索引没有同 ID 世界，暂无改稿基线。" % diff["version"])
        return
    print("对照已编译版本 %s，按模式和玩家条件分别统计，开局候选减少 %d 项，新增 %d 项。" % (
        diff["version"], len(diff["lost"]), len(diff["added"])))
    if diff["fields"]:
        print("  归一化后 %d 处字段或顺序变化，--json 可看全部新旧值。" % len(diff["fields"]))
        for row in diff["fields"][:8]:
            print("  ", row["kind"], row["path"], row["owner"] or "")
    if diff.get("alert_changes"):
        print("  审稿提示变化 %d 组，--json 的 alert_changes 可看复现条件。请逐条核实。" % len(diff["alert_changes"]))
        for change in diff["alert_changes"][:8]:
            print("  ", change["kind"], change["owner_path"], (change["after"] or change["before"])[0]["reason"])
    for key, ids in diff["removed_ids"].items():
        print("  已移除", key, ", ".join(ids))
    for key, change in diff["menu"].items():
        print("  菜单", key, change["old"], "→", change["new"])
    for row in diff["lost"][:5]:
        print("  减少 %(mode)s %(gender)s　组合 %(combo)s　活动或压力 %(item)s　地点 %(location)s　钩子 %(hook)s" % row)
    lost, added = diff["lost_identity_combos"], diff["added_identity_combos"]
    if lost or added:
        print("  指定玩家身份与人物组合的配对减少 %d 项，新增 %d 项。" % (len(lost), len(added)))
        for row in lost[:5]:
            print("  减少 %(mode)s %(gender)s　身份 %(identity)s　组合 %(combo)s" % row)
    for row in diff["identity_counts"][:6]:
        print("  %(mode)s %(gender)s　锁定身份 %(identity)s 的候选 %(old)d → %(new)d" % row)
    for row in diff["requirement_changes"]:
        print("  转折 %s 的前提 %s → %s" % (
            row["id"], ", ".join(row["old"]) or "不限", ", ".join(row["new"]) or "不限"))

    def count(value):
        return "%d/%d" % (len(value["eligible"]), value["choices"]) if value is not None else "无可用开局"

    for row in diff["twist_changes"]:
        print("  %s 转折合格数/展示数 %s → %s，失去 %s，新增 %s" % (
            row["pressure_id"] or "daily", count(row["old"]), count(row["new"]),
            ", ".join(row["lost"]) or "无", ", ".join(row["added"]) or "无"))
        old, new = (r["eligible"] if r else {} for r in (row["old"], row["new"]))
        for tid in sorted(old.keys() & new.keys()):
            if old[tid] != new[tid]:
                print("    %s 类别 %s → %s" % (tid, old[tid], new[tid]))
    for key, label in (("preference_changes", "配对偏好下的候选"), ("tag_changes", "标签"),
                       ("standby_changes", "组合待命名单")):
        rows = diff[key]
        if rows:
            print("  %s变化 %d 项，首项" % (label, len(rows)), rows[0])
    if len(diff["lost"]) > 5 or len(lost) > 5 or added or diff["added"] or any(
            diff[key] for key in ("identity_counts", "twist_changes", "preference_changes", "tag_changes", "standby_changes")):
        print("  --json 可查看完整差异。")


def display(report):
    if "references" in report:
        print("源文件引用匹配 %d 处" % len(report["references"]))
        for path in report["references"]:
            print(path)
        show_objects(report)
        return
    if "menu" in report:
        print("《%s》 %s  %s  约 %d 汉字，可省默认项 %d" % (
            report["title"], report["id"], report["status"], report["han"], len(report["defaults"])))
        menu = report["menu"]
        print("菜单受众 %s，题材 %s，推断方式 %s，菜单覆盖 %s" % (
            menu["audience"], ", ".join(menu["themes"]), menu["method"], menu["override"] or "无"))
        if menu["audience"] != menu["rotated_audience"]:
            print("  首卡移到末尾将改变受众为 %s，可在 content-src/menu.json 固定受众。" % menu["rotated_audience"])
        if "comparison" in report:
            display_comparison(report["comparison"])
            display_clues(report)
        places = set()
        for mode, row in report["modes"].items():
            if "fixed" in row:
                print("%s  固定开局 %d，多样性 %d 组，转折最少 %d 项，上下文峰值（字节）%s，简要升级 %d 次" % (
                    mode, row["fixed"], len(row["diversity"]), row["twist_min"], row["max_bytes"], row["brief_upgrades"]))
                if row["twist_min"] < 2:
                    print("  转折不足两项", [k for k, n in row["twists"].items() if n < 2])
            for gender in PROFILES[1:]:
                if row[gender + "_extra"]:
                    print("  --gender %s 另可选组合" % gender, ", ".join(row[gender + "_extra"]))
                if row["extra_items"][gender]:
                    print("  --gender %s 另可选活动或压力" % gender, ", ".join(row["extra_items"][gender]))
            for key, label in (("unseen", "组合"), ("unseen_items", "活动或压力"), ("unseen_hooks", "钩子")):
                if row[key]:
                    print("  %s 四组玩家条件均未命中%s" % (mode, label), ", ".join(row[key]))
            for lead in row["limited"]:
                print("  %(combo)s 只可选 %(hook)s。%(reason)s" % lead)
            for lead in row["places"]:
                key = (lead["path"], lead["written"], tuple(lead["other"]))
                if key not in places:
                    places.add(key)
                    print("  复核地点 %s %s　%s  也可能在 %s" % (
                        lead["path"], lead["combo"], lead["text"], "、".join(lead["other"].values())))
        for note in report["notes"]:
            print("创作提示", note)
        for match in report.get("copies", []):
            print("原文相同 %(path)s 与 %(world)s %(other)s，%(length)d 字符" % match)
        if "copies" in report:
            print("与其他已编译世界逐字相同的长文本匹配 %d 处" % len(report["copies"]))
        if report.get("story_neighbors"):
            print("可对读的正式世界。以下按六类素材的用词相似度排序，不能据此判定重复。")
            for other in report["story_neighbors"]:
                print("  《%s》%s  %.3f" % (other["title"], other["world"], other["score"]))
                print("    python -B tools/review_world.py %s --story" % other["world"])
        if "compact_to" in report:
            print("已写入等价副本", report["compact_to"])
    for error in report["errors"]:
        print("问题", error.get("world", ""), error["path"], error["reason"], error.get("hint") or "")
    print("单包检查未通过" if report["errors"] else "单包检查通过。发布前仍需全库校验与真实试玩。")


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("world", help="世界 ID 或源文件路径")
    query = parser.add_mutually_exclusive_group()
    query.add_argument("--refs", help="只列出本文件内的 ID 和占位符引用匹配，允许未完成的草稿")
    query.add_argument("--find", metavar="TEXT", help="按原文查本文件的所有字符串值，含未关联的正文和草稿")
    query.add_argument("--impact", help="查定义、引用和开局。地点、在场人物、张力来源、组合、身份、活动、压力与钩子附实际场景")
    query.add_argument("--continuity", action="store_true", help="核对时间、地点、人物处境、共同事实和共享经历，线索供作者判断")
    query.add_argument("--scenes", action="store_true", help="按可达开局复核异地动作、人物处境及同场近似表达，附复现条件")
    query.add_argument("--draft", action="store_true", help="按写作阶段整理问题与缺口，未通过时仍返回非零")
    query.add_argument("--story", action="store_true", help="从有效源稿提取供 AI 总结方向的精简 JSON，含备选目标和条件转折")
    parser.add_argument("--copies", action="store_true", help="对照已编译世界，查至少 16 字符的相同原文，另按规则、人物和取舍等找对读样本")
    parser.add_argument("--compare", action="store_true", help="编译前对照同 ID 世界的字段、顺序、开局、身份、配对偏好、待命卡、标签、转折和菜单变化")
    parser.add_argument("--compact-to", metavar="PATH", help="省略默认值，核对等价后另写一个新文件")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if (args.story or args.continuity or args.scenes or args.draft or
            args.refs is not None or args.impact is not None or args.find is not None):
        if args.compact_to is not None or args.copies or args.compare:
            parser.error("--story、--continuity、--scenes、--draft、--refs、--impact、--find 都需单独使用，可带 --json")
        if any(v is not None and not re.fullmatch(S.ID_PATTERN, v) for v in (args.refs, args.impact)):
            parser.error("--refs 或 --impact 需提供一个合法 ID")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        path = source_path(args.world)
        raw = compiler.read_json(str(path))
        if args.draft:
            report = author.draft_plan(raw, path.name)
        elif args.story or args.continuity or args.scenes:
            pack, _ = compiler.validate_source(raw, path.name)
            if args.scenes:
                report = scene_review(pack)
            else:
                report = story_outline(pack) if args.story else continuity(pack)
        elif args.impact:
            report = impact(raw, path.name, args.impact)
        elif args.refs:
            paths = list(references(raw, args.refs))
            report = dict(references=paths, objects=object_trail(raw, owners={args.refs}, paths=set(paths)), errors=[])
        elif args.find is not None:
            report = dict(term=args.find, matches=author.find_text(raw, args.find),
                          objects=object_trail(raw, term=args.find), errors=[])
        else:
            report = review(raw, path.name, args.copies, args.compact_to, args.compare)
    except AppError as err:
        report = {"errors": err.details or [dict(path="$", reason=err.message)]}
    except (ValueError, OSError) as err:
        report = {"errors": [dict(path="$", reason=str(err))]}
    if args.compact_to is not None and "modes" not in report and report["errors"]:
        report["errors"].append(dict(path="--compact-to", target=args.compact_to, reason="单包检查未通过，未写入副本。"))
    if args.story:
        print(json.dumps(report, ensure_ascii=False, separators=(",", ":")))
    elif args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif "matches" in report:
        print("本文件有 %d 个字段含原文“%s”" % (len(report["matches"]), report["term"]))
        for m in report["matches"]:
            print("  ", m["path"], "×%d" % m["count"], m["text"])
        show_objects(report)
    elif "stages" in report:
        author.display_plan(report)
    elif args.scenes and "findings" in report:
        world_scenes.display(report)
    elif "target" in report:
        display_impact(report)
    elif "shared" in report:
        print("《%s》%d 条连续性线索，%d 组多身份文案。请核对语境。" %
              (report["title"], len(report["clues"]), len(report["shared"])))
        print("开局 → 眼前事件 → 近期时限 → 远期伏笔")
        for row in report["pressure_times"]:
            print(row["id"], row["start"], "→", row["immediate_due"], "→", row["near_due"], "→", row["far_due"])
        print("接幕试算按下一回合在原地收束，异地等抵达后才开始计时。固定时刻请与实际起算点对照。")
        for row in report["relays"]:
            print("  ", row["first"], "→", row.get("next_id", "一幕终局"), row.get("starts", ""),
                  row.get("near_due", ""), "、".join(row.get("sites", ())))
            for field in row.get("clock_fields", ()):
                print("    ", field["path"], field["text"])
        for question in report["questions"]:
            print("  构思提示", question["path"], question["reason"])
        display_clues(report)
        display_shared(report)
    else:
        display(report)
    return int(bool(report["errors"]))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
