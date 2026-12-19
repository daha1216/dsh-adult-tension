"""Scaffold a new world pack (CONTENT_BIBLE.md 8.2, step 1).

    python tools/new_world.py <id> --title 标题 --era 时代 --region 地域
                              [--premise ...] [--tone 词,词] [--draft | --dir DIR] [--force]
                              [--guided] [--base ID] [--roles ...] [--places ...] [--identities ...]

Writes <dir>/<id>.json (default content-src/worlds/) with every field present,
empty content lists and status "draft". Use --draft to
keep unfinished work out of the built-in compilation. The skeleton passes the
structural checks; `verify-content --file <path>` then fails it only for what
is still missing, item by item, until the author has written the content.
--guided defaults to content-src/drafts, wires editable rows, and keeps
unwritten text marked until the author replaces it.
"""

import argparse
import json
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _runtime  # noqa: E402

_runtime.use_runtime()
from adult_tension import schema as S  # noqa: E402
from adult_tension.domain import structure, worldpack  # noqa: E402
from adult_tension.errors import AppError  # noqa: E402

DEFAULT_DIR = os.path.join(_runtime.REPO_ROOT, "content-src", "worlds")
DRAFT_DIR = os.path.join(_runtime.REPO_ROOT, "content-src", "drafts")
# These device names remain reserved even with a .json extension.
RESERVED_IDS = ("con", "prn", "aux", "nul") + tuple(
    prefix + str(n) for prefix in ("com", "lpt") for n in range(1, 10)
)
LIST_FIELDS = (
    "rules",
    "customs",
    "player_identities",
    "locations",
    "character_templates",
    "background_cast",
    "channels",
    "tension_engines",
    "cast_combos",
    "daily_activities",
    "pressures",
    "hooks",
    "twists",
    "forbidden_terms",
    "content_tags",
)


def skeleton(world_id, title, era, region, premise=None, tone=None):
    pack = {
        "schema_version": 1,
        "id": world_id,
        "title": title,
        "extends": None,
        "era": era,
        "region": region,
        "premise": premise or "%s，%s。" % (era, region),
        "tone": tone or ["日常"],
        "style_hint": "贴合%s的器物、衣料触感与尊卑称谓，重呼吸停顿、肢体距离与表里反差，少写空泛心理总结。" % era,
        "clock_start": {"label": None, "minute": 1200},
        "clock_style": "hm",
        "default_person": "second",
        "default_npc_gender_mix": {"female": 0.5, "male": 0.5, "nonbinary": 0.0},
        "stage_labels": None,
        "name_pools": {"family": [], "given_female": [], "given_male": [], "given_neutral": [], "nickname_patterns": []},
        "status": "draft",
        "notes": "由 tools/new_world.py 生成的骨架；按 CONTENT_BIBLE.md 第 3 节补齐内容。",
    }
    for field in LIST_FIELDS:
        pack[field] = []
    return pack


def _blank(spec):
    """Follow the actual schema. Never generate publishable filler prose."""
    if isinstance(spec, S.Obj):
        return {k: _blank(f.spec) for k, f in spec.fields.items() if f.required}
    if isinstance(spec, S.List):
        return [_blank(spec.item) for _ in range(spec.min_items)]
    if isinstance(spec, S.Enum):
        return spec.values[0]
    if isinstance(spec, S.Int):
        return max(0, spec.lo or 0)
    if isinstance(spec, S.Str):
        return "待补"  # Rejected by the existing content validator.
    raise TypeError("需要为新字段设置草稿值：" + spec.doc())


def _labels(value, maximum):
    if value is None:
        return []
    labels = [x.strip() for x in re.split("[,，、]", value)]
    if not all(labels) or len(labels) > maximum or len(set(labels)) < len(labels):
        raise ValueError("名单请用逗号分隔，不能重名、留空或超过 %d 项。" % maximum)
    return labels


def guide(pack, base, roles=None, places=None, identities=None):
    """Wire one editable set of IDs. Leave plot, voices and decisions to the author."""
    roles, places, identities = _labels(roles, 8), _labels(places, 6), _labels(identities, 8)
    minimum = structure.FULL_MINIMUMS
    used = {v["id"] for v in base.get("rules", [])}

    def rows(key, prefix, size=None):
        kind = worldpack.WORLD.fields[key].spec.item
        n = 0
        for _ in range(size if size is not None else minimum[key]):
            n += 1
            while prefix + str(n) in used:
                n += 1
            value = dict(_blank(kind), id=prefix + str(n))
            used.add(value["id"])
            pack[key].append(value)
        return enumerate(pack[key])

    rows("rules", "rule_", max(0, minimum["rules"] - len(used)))
    # Base inheritance merges lists by value. Distinct placeholders survive the merge.
    missing = max(0, minimum["customs"] - len(base.get("customs", [])))
    pack["customs"] = ["待补", "待定", "TODO", "TBD"][:missing] if "customs" in base else ["待补"] * missing
    pools = pack["name_pools"]
    inherited = base.get("name_pools", {})
    name = "{given}·{family}" if inherited.get("order") == "given_first" else "{family}{given}"
    existing = {item["pattern"] for item in inherited.get("nickname_patterns", [])}
    pools["nickname_patterns"] = [{"pattern": item} for item in ("{given}", name)
                                  if item not in existing][:max(0, minimum["nickname_patterns"] - len(existing))]
    for i, row in rows("player_identities", "player_", max(4, len(identities))):
        row.update(role=identities[i] if i < len(identities) else "待补", age_range=[25, 40],
                   title_patterns=[{"pattern": name}], social_position=("low", "equal", "high", "equal")[i % 4])
    for i, row in rows("locations", "place_", max(4, len(places))):
        row.update(name=places[i] if i < len(places) else "待补", privacy=("public", "semi", "private", "private")[i % 4],
                   visibility="待补" if i < 3 else "待定", witnesses=[])
    locations = pack["locations"]
    for i, row in enumerate(locations):
        row["exits"] = [locations[j]["id"] for j in (i - 1, (i + 1) % len(locations))]
    for i, row in rows("character_templates", "cast_", max(6, len(roles))):
        row.update(public_role=roles[i] if i < len(roles) else "待补", gender="any", age_range=[25, 45],
                   schedule=[{"from": 480, "to": 1080, "location_id": locations[i % len(locations)]["id"]}])
        row["intimacy_tendency"].update(desire_range=[1, 3], self_control_range=[2, 5])
    for i, row in rows("background_cast", "extra_"):
        loc = locations[i % len(locations)]
        loc["witnesses"].append(row["id"])
        row.update(gender="any", age_range=[26, 60], location_ids=[loc["id"]],
                   function=structure.BACKGROUND_FUNCTIONS[i % len(structure.BACKGROUND_FUNCTIONS)])
    for i, row in rows("channels", "channel_"):
        row["fidelity"] = structure.CHANNEL_FIDELITY[i]
    engines = [row["id"] for _, row in rows("tension_engines", "engine_")]
    cast = [r["id"] for r in pack["character_templates"]]
    for i, row in rows("cast_combos", "combo_", 8):
        slot = cast[i % len(cast)]
        power = structure.POWER_STRUCTURES[i % 4]
        positions = {"player_high": ["high"], "npc_high": ["low"], "equal": ["equal"]}
        row.update(power_structure=power, player_positions=positions.get(power, list(structure.SOCIAL_POSITIONS)),
                   slots=[slot], tension_engine_ids=[engines[(i + i // 4) % len(engines)]])
        row["relations"][0].update(a="player", b=slot, stage=("testing", "familiar", "stranger", "flirting")[i % 4])
    for key, prefix in (("daily_activities", "day_"), ("pressures", "pressure_")):
        for i, row in rows(key, prefix):
            # Missing hook_ids already permits every matching hook.
            row["location_ids"] = [locations[i % len(locations)]["id"]]
            if key == "daily_activities":
                row["duration_minutes"] = 45
            else:
                row["source"] = structure.PRESSURE_SOURCES[i % len(structure.PRESSURE_SOURCES)]
                row["immediate"]["minutes"], row["near"]["deadline_minutes"], row["far"]["due_days"] = 15, 90, 3
    for i, row in rows("hooks", "hook_", 2 * len(cast)):
        row.update(slot=cast[i // 2], kind="request" if i % 4 == 3 else "approach",
                   location_ids=[locations[(i // 2 + i % 2) % len(locations)]["id"]])
    for i, row in rows("twists", "twist_"):
        row.update(category=structure.TWIST_CATEGORIES[i], requires=[cast[i % len(cast)]])
    pack["notes"] = "引导草稿。按分段检查替换全部占位内容，核对年龄、作息、关系、地点、期限及标签，再做日常与压力试玩。"


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("id")
    parser.add_argument("--title", required=True)
    parser.add_argument("--era", help="可沿用 --base 的时代")
    parser.add_argument("--base", help="继承时代底包 ID，按正式编译方式合并")
    parser.add_argument("--guided", action="store_true", help="自动连好人物、地点、组合与开局，默认写到独立草稿目录")
    for name, label in (("roles", "人物职业，最多 8 个"), ("places", "地点名，最多 6 个"), ("identities", "玩家身份，最多 8 个")):
        parser.add_argument("--" + name, help="引导草稿的" + label + "，逗号分隔")
    parser.add_argument("--region", required=True)
    parser.add_argument("--premise")
    parser.add_argument("--tone", help="逗号或顿号分隔的基调词")
    folder = parser.add_mutually_exclusive_group()
    folder.add_argument("--dir", help="指定输出目录，普通空骨架默认写入 content-src/worlds")
    folder.add_argument("--draft", action="store_true", help="写入 content-src/drafts，未完成的骨架不参与全库编译")
    parser.add_argument("--force", action="store_true", help="覆盖已有文件")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if len(args.id) < 2 or not args.id[0].isalpha() or not re.fullmatch(S.ID_PATTERN, args.id):
        print("世界 ID 需为 2 到 40 位小写字母、数字或下划线，以字母开头：%s" % args.id)
        return 2
    if args.id in RESERVED_IDS:
        print("世界 ID 是 Windows 保留设备名，请换一个：%s" % args.id)
        return 2
    if not args.guided and any(v is not None for v in (args.roles, args.places, args.identities)):
        parser.error("名单参数配合 --guided 使用")
    directory = args.dir or (DRAFT_DIR if args.draft or args.guided else DEFAULT_DIR)
    path = os.path.join(directory, args.id + ".json")
    target = Path(directory).resolve()
    for here, other in ((DRAFT_DIR, DEFAULT_DIR), (DEFAULT_DIR, DRAFT_DIR)):
        sibling = Path(other, args.id + ".json")
        if target == Path(here).resolve() and sibling.exists():
            print("世界 ID 已被另一目录使用：%s。请改用新 ID，或直接修改已有源稿。" % sibling)
            return 2
    if os.path.exists(path) and not args.force:
        print("文件已存在：%s（要覆盖请加 --force）" % path)
        return 2
    tone = [t.strip() for t in re.split("[,，、]", args.tone)] if args.tone is not None else None
    base = {}
    if args.base is not None:
        import compile_content as compiler
        try:
            bases, issues = compiler.load_bases(only=args.base)
        except (AppError, OSError) as exc:
            print("底包读取失败", exc)
            return 2
        if issues or args.base not in bases:
            print("无法继承底包", args.base, issues or "请核对底包的 id")
            return 2
        base = bases[args.base]
    era = args.era if args.era is not None else base.get("era")
    if not era:
        parser.error("请用 --era 说明时代，或用 --base 继承时代")
    pack = skeleton(args.id, args.title.strip(), era.strip(), args.region.strip(), args.premise, tone)
    pack["extends"] = args.base
    if args.guided:
        pack["premise"] = args.premise or "待补"
        pack["style_hint"] = "待补"
        try:
            guide(pack, base, args.roles, args.places, args.identities)
        except ValueError as exc:
            print(exc)
            return 2
    _, problems = S.validate(worldpack.WORLD, pack)
    if problems:
        for problem in problems:
            print("%s  %s" % (problem["path"], problem["reason"]))
        print("骨架字段有误，未写入文件。")
        return 2
    os.makedirs(directory, exist_ok=True)
    with open(path, "w" if args.force else "x", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(pack, ensure_ascii=False, indent=1) + "\n")
    print("已生成骨架：%s" % path)
    print('下一步请在仓库根目录运行 python -B tools/review_world.py "%s" --draft' % path)
    if target == Path(DRAFT_DIR).resolve():
        print("写完并检查通过后，再将这份草稿加入 content-src/worlds。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
