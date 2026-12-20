"""Print opening structures for a few seeds (CONTENT_BIBLE.md 8.2, step 5).

    python tools/preview_openings.py (--world ID | --file PATH) --mode daily|pressure
                                     [--seeds 5] [--start 1] [--combo ID] [--hook ID]
                                     [--location ID] [--item ID] [--identity ID] [--gender GENDER] [--json]

No model, no database: the same planning and instantiation as `new-game`
with that seed, that mode and the world locked, so an author sees at once
whether the combinations hold together. --file previews a source pack that
is not compiled yet.
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _runtime  # noqa: E402

_runtime.use_runtime()

from adult_tension.content.store import ContentStore  # noqa: E402
from adult_tension.domain import clock, director, opening, structure  # noqa: E402
from adult_tension.errors import AppError  # noqa: E402


def load_pack(world_id, path):
    if path is None:
        store = ContentStore(os.path.join(_runtime.SKILL_ROOT, "content"))
        return store.world(world_id), store.index()["content_version"]
    import compile_content as compiler

    pack, _tags = compiler.validate_source(compiler.read_json(path), os.path.basename(path), custom=None)
    return pack, compiler.read_json(os.path.join(compiler.SRC, "content.json"))["content_version"]


def relay_preview(state, pack):
    """Author-only counterfactual. A pending lead has no due time."""
    here = state["scene"]["location_id"]
    arc = dict(act=1, used_ids=[state["pressure"]["id"]])
    choice = director._relay_choice(state, pack, arc, state["turn"] + 1)
    result = dict(assumption="假设下一回合在原地结清本幕，人物和边界不变。实际接幕随行动变化。",
                  from_location=here, first=state["pressure"]["id"])
    if not choice:
        return dict(result, kind="ending", acts=1)
    item, sites, missing = choice
    result.update(next_id=item["id"], sites=sites, missing=missing,
                  immediate_minutes=item["immediate"]["minutes"], near_minutes=item["near"]["deadline_minutes"])
    if here not in sites or missing:
        return dict(result, kind="lead", starts="抵达允许地点且所需人物在场后起算")
    minutes = structure.DEFAULT_ADVANCE_MINUTES
    start = clock.add_minutes(state["clock"], minutes)
    due = clock.add_minutes(start, result["near_minutes"])
    style = pack.get("clock_style", "hm")
    return dict(result, kind="local", elapsed_minutes=minutes,
                starts=clock.label(start, style), near_due=clock.label(due, style))


def preview(pack, content_version, mode, seed, *, combo=None, hook=None, location=None, item=None, identity=None, gender=None):
    # new-game locks a pack world by id; a custom world comes alone, with no lock.
    locks = {} if pack.get("custom") else {"world_id": pack["id"]}
    locks.update(combo_id=combo, hook_id=hook, location_id=location, identity_id=identity)
    locks["activity_id" if mode == "daily" else "pressure_id"] = item
    conditions = opening.normalize_conditions({"mode": mode, "locks": locks, "player": {"gender": gender}})
    state, payload = opening.build(pack, seed, conditions, content_version)
    out = {
        "seed": seed,
        "signature": payload["signature"],
        "identity_id": state["opening"]["identity_id"],
        "location_id": state["opening"]["location_id"],
        "combo_id": state["opening"]["combo_id"],
        "hook_id": state["opening"]["hook_id"],
        "item_id": state["opening"]["activity_id" if mode == "daily" else "pressure_id"],
        "time": payload["scene"]["time_label"],
        "rule": payload["world"]["rule_in_play"],
        "player_gender": payload["player"]["gender"],
        "location": payload["scene"]["location"],
        "player": "%s（%s，%d 岁，%s）" % (payload["player"]["name"], payload["player"]["role"], payload["player"]["age"], payload["player"]["social_position"]),
        "npcs": ["%s（%s，%d 岁，%s）" % (n["name"], n["role"], n["age"], n["gender"]) for n in payload["npcs"]],
        "chemistry": payload["tension"]["chemistry"],
        "meeting_reason": payload["tension"]["meeting_reason"],
        "engines": payload["tension"]["engines"],
        "narrator_only": payload["tension"]["narrator_only"],
        "hook": "%s：%s" % (payload["hook"]["kind"], payload["hook"]["text"]),
    }
    if mode == "daily":
        out["activity"] = payload["activity"]["title"]
        out["beats"] = payload["activity"]["beats"]
    else:
        out["trigger"] = payload["pressure"]["trigger"]
        out["due"] = payload["pressure"]["near"]["due_label"]
        out["relay_preview"] = relay_preview(state, pack)
        out["pressure"] = "%s（%s；%s）" % (payload["pressure"]["title"], payload["pressure"]["immediate"], payload["pressure"]["near"]["text"])
    return out


def sample_matrix(pack, version, profiles, seeds=5, start=1):
    """Real openings, then fill missing identity/place pairs using explicit locks.

    Fixed seeds and targeted previews are labelled separately. Keep impossible
    choices empty; never substitute a different gender or identity.
    """
    result = {}
    for mode in ("daily", "pressure"):
        result[mode] = {}
        for gender in profiles:
            sample = []
            key = gender or "default"
            result[mode][key] = sample

            def rows(identity=None):
                cond = opening.normalize_conditions(dict(mode=mode, player=dict(gender=gender),
                                                         locks=dict(identity_id=identity)))
                return opening.plan_candidates(pack, mode, cond)[0]

            if rows():
                for seed in range(start, start + seeds):
                    sample.append(preview(pack, version, mode, seed, gender=gender))
            covered = {(s["identity_id"], s["location_id"]) for s in sample}
            for identity in pack["player_identities"]:
                ident = identity["id"]
                for place in sorted({row[2] for row in rows(ident)}):
                    if (ident, place) in covered:
                        continue
                    row = preview(pack, version, mode, start, gender=gender, identity=ident, location=place)
                    sample.append(dict(row, targeted=True))
    return result


POS_CN = {"low": "下位", "equal": "对等", "high": "上位"}
GENDER_CN = {"female": "女", "male": "男", "nonbinary": "非二元"}
HOOK_CN = {"approach": "主动靠近", "observe": "暗中观察", "request": "提出请求", "accident": "突发状况"}


def _humanize_tail(text, table):
    for k, v in table.items():
        suffix = "，%s）" % k
        if text.endswith(suffix):
            return text[: -len(suffix)] + ("，%s）" % v)
    return text


def _humanize_head(text, table):
    for k, v in table.items():
        prefix = "%s：" % k
        if text.startswith(prefix):
            return ("%s：" % v) + text[len(prefix) :]
    return text


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--world", help="已编译的世界 ID。给出 --file 时以源文件为准")
    parser.add_argument("--mode", choices=("daily", "pressure"), help="单模式预览。--matrix 同时覆盖两种模式")
    parser.add_argument("--matrix", action="store_true", help="一次预览两模式、四组玩家条件及可用的身份和地点组合")
    parser.add_argument("--seeds", type=int, default=5)
    parser.add_argument("--start", type=int, default=1)
    parser.add_argument("--file")
    parser.add_argument("--combo", help="只看这个人物组合")
    parser.add_argument("--hook", help="只看这个钩子")
    parser.add_argument("--location", help="只看这个地点")
    parser.add_argument("--item", help="锁定日常活动或压力 ID，按模式决定")
    parser.add_argument("--identity", help="锁定玩家身份 ID")
    parser.add_argument("--gender", choices=("male", "female", "nonbinary"), help="玩家角色性别")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.matrix:
        if any((args.mode, args.gender, args.combo, args.hook, args.location, args.item, args.identity)):
            parser.error("--matrix 已包含多种条件。精确锁定请改用 --mode")
    elif not args.mode:
        parser.error("请指定 --mode 或使用 --matrix")
    if not args.file and not args.world:
        parser.error("请指定 --world 或 --file")
    if args.seeds < 1 or args.start < 1 or args.start + args.seeds - 1 > 999999:
        parser.error("至少预览 1 次，种子范围为 1 到 999999")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        pack, version = load_pack(args.world, args.file)
        if args.matrix:
            matrix = sample_matrix(pack, version, (None, "male", "female", "nonbinary"), args.seeds, args.start)
            if args.json:
                print(json.dumps(matrix, ensure_ascii=False, indent=1))
            else:
                for mode, groups in matrix.items():
                    for key, sample in groups.items():
                        print("%s %s　%d 组预览" % (mode, GENDER_CN.get(key, "默认"), len(sample)))
                        for row in sample:
                            print("  %s %d　%s　%s　%s　%s" % ("定点" if row.get("targeted") else "种子", row["seed"],
                                  row["time"], row["player"], row["location"], row["hook"]))
            return 0
        rows = [
            preview(pack, version, args.mode, seed, combo=args.combo, hook=args.hook, location=args.location,
                    item=args.item, identity=args.identity, gender=args.gender)
            for seed in range(args.start, args.start + args.seeds)
        ]
    except OSError as err:
        print("无法读取文件：%s" % err)
        return 1
    except AppError as err:
        print("%s：%s" % (err.code, err.message))
        for d in err.details[:20]:
            print("  %s：%s" % (d.get("path"), d.get("reason")))
        return 1
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return 0
    for row in rows:
        print("种子 %d  %s" % (row["seed"], row["signature"]))
        print("  时间　%s" % row["time"])
        print("  规则　%s" % row["rule"])
        print("  地点：%s" % row["location"])
        print("  玩家：%s  %s" % (_humanize_tail(row["player"], POS_CN), row["identity_id"]))
        print("  人物：%s" % "；".join(_humanize_tail(n, GENDER_CN) for n in row["npcs"]))
        print("  %s：%s" % ("活动" if args.mode == "daily" else "压力", row.get("activity") or row.get("pressure")))
        if args.mode == "daily":
            print("  节拍　%s" % " / ".join(row["beats"]))
        else:
            print("  起因　%s　近期时限 %s" % (row["trigger"], row["due"]))
            after = row["relay_preview"]
            print("  接幕试算", after["assumption"])
            if after["kind"] == "ending":
                print("  预计一幕收束。")
            elif after["kind"] == "lead":
                print("  先给线索", "、".join(after["sites"]), after["starts"])
            else:
                print("  原地接幕　默认推进%d分钟，%s开始，近期节点%s。" %
                      (after["elapsed_minutes"], after["starts"], after["near_due"]))
        print("  相遇：%s" % row["meeting_reason"])
        print("  共同知道的张力", "、".join(row["engines"]))
        print("  关系：%s" % row["chemistry"])
        notes = row["narrator_only"]
        print("  仅供构思　资源差异 %s　限制 %s　可能目标 %s" % (notes["resource_gap"], notes["limit_gap"], notes["irreplaceable_goal"]))
        print("  钩子：%s" % _humanize_head(row["hook"], HOOK_CN))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
