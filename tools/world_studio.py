"""Build an offline world-pack workbench from current sources. No game writes.

    python -B tools/world_studio.py [WORLD_ID_OR_PATH] [--out PATH.html] [--open]
"""

import argparse
import base64
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from functools import partial
import gzip
import json
import os
from pathlib import Path
import re
import sys
import webbrowser

sys.path.insert(0, str(Path(__file__).resolve().parent))
import review_world as rw  # noqa: E402
import preview_openings as pv  # noqa: E402
import new_world  # noqa: E402
import world_authoring as author  # noqa: E402
from adult_tension.content.store import ContentStore  # noqa: E402
from adult_tension.errors import AppError  # noqa: E402

ROOT = Path(rw.compiler.SRC).parent
TEMPLATE = Path(__file__).with_suffix(".html")
MARK = b"<!doctype html>\n<!-- adult-tension world_studio -->"
TIME = re.compile(r"倒计时|剩[^。，、！？”]{0,8}(?:分钟|秒钟)|(?:再过|不到)[零一二三四五六七八九十百半几两\d]+分钟|"
                  r"[零一二三四五六七八九十百半几两\d]+分钟内|限时(?:倒数|完成|交出)|最后期限")
HOUR = re.compile(r"^(?:清晨|凌晨|正午|午后|傍晚|黄昏|午夜|子时|黎明)|打烊[后落]|已经打烊")
PLAYER = re.compile(r"被你(?:一把|稳稳|提前|一脚|亲手|踩|拽|扶|接|拉|抱|按|掀|扣|揭)|"
                    r"(?:^|[，。！？；]|趁|当|见|在)你(?:已经|不由自主|只好|下意识|一把|顺势|伸手|俯身|凑近|接过|接住|签下|答应了|点了点头)")
REGULAR = ("daily", "pressure")


def editorial(pack, modes):
    """Prompts for a human reader. Never treat a keyword as a validator finding."""
    daily = modes["daily"]
    visible = {
        "cast_combos": {c["id"] for c in pack["cast_combos"]} - set(daily["unseen"]),
        "daily_activities": {c["id"] for c in pack["daily_activities"]} - set(daily["unseen_items"]),
        "hooks": {h["id"] for h in pack["hooks"]} - set(daily["unseen_hooks"]),
        "twists": set(daily.get("twist_options", {}).get("daily", {}).get("eligible", {})),
    }
    clues = []
    for group, ids in visible.items():
        for i, item in enumerate(pack[group]):
            if item["id"] not in ids:
                continue
            for path, text in rw.worldpack.walk_texts(item):
                if TIME.search(text):
                    clues.append(dict(path="$.%s[%d]%s" % (group, i, path[1:]), text=text, item=item["id"]))
    # Match clock references against reachable start times, including restricted
    # gender profiles. Keep remembrances and future references for human review.
    timed = []
    for i, combo in enumerate(pack["cast_combos"]):
        for key, value in (("chemistry", combo["chemistry"]), ("stakes.meeting_reason", combo["stakes"]["meeting_reason"])):
            if HOUR.search(value):
                timed.append(dict(item=combo["id"], path="$.cast_combos[%d].%s" % (i, key), text=value))
    if timed:
        clocks = defaultdict(set)
        for mode in REGULAR:
            for gender in rw.PROFILES:
                for combo, item, _, _ in rw.planned_rows(pack, mode, gender):
                    minute = item.get("start_minute")
                    if minute is None:
                        minute = pack["clock_start"]["minute"]
                    clocks[combo["id"]].add("%02d:%02d" % divmod(minute, 60))
        for row in timed:
            row["hours"] = sorted(clocks[row["item"]])
        timed = [row for row in timed if len(row["hours"]) > 1]
    agency = [dict(item=h["id"], path="$.hooks[%d].text" % i, text=h["text"])
              for i, h in enumerate(pack["hooks"]) if PLAYER.search(h["text"])]
    all_hooks = defaultdict(set)
    all_twists = set()
    for m in modes.values():
        for combo, hooks in m["all_hooks"].items():
            all_hooks[combo].update(hooks)
        for choices in m.get("twist_options", {}).values():
            all_twists.update(choices["eligible"])
    roles = [dict(id=c["id"], role=c["public_role"], goals=c["decision"]["goal_options"],
                  value=c["decision"]["core_value"], never=c["decision"]["never"],
                  responses=c["decision"]["pressure_responses"], exits=c["situation"]["exits"],
                  withdrawal=c["decision"]["withdrawal"], voices=c["voices"])
             for c in pack["character_templates"]]
    need = 1 + len(roles) + sum(not b["name"] for b in pack["background_cast"])
    return dict(time=clues, timed=timed, agency=agency, roles=roles,
                surname=max(0, need - len(pack["name_pools"]["family"])),
                single=[k for k, v in all_hooks.items() if len(v) == 1],
                unreachable=[t["id"] for t in pack["twists"] if t["id"] not in all_twists],
                twists=pack["twists"])


def describe_error(exc):
    return getattr(exc, "details", None) or [dict(path="$", reason=str(exc))]


def passages(pack):
    """Keep each passage once, including the parts omitted by short previews."""
    result = {}
    roles = {card["id"]: card["public_role"] for card in pack["character_templates"]}
    for combo in pack["cast_combos"]:
        stakes = combo["stakes"]
        lines = [("公开相遇", stakes["meeting_reason"]), ("人物关系", combo["chemistry"]),
                 ("所求", stakes["irreplaceable_goal"]), ("筹码", stakes["resource_gap"]),
                 ("限制", stakes["limit_gap"])]
        lines.extend(("交情", rel["reason"]) for rel in combo["relations"])
        result[combo["id"]] = dict(title="组合 · " + "、".join(roles[k] for k in combo["slots"]), lines=lines)
    for day in pack["daily_activities"]:
        result[day["id"]] = dict(title=day["title"], lines=[("节拍", beat) for beat in day["beats"]])
    for p in pack["pressures"]:
        lines = [("起因", p["trigger"]), ("目标", p["objective"]), ("选择", p["choice"]),
                 ("眼前", "%d 分钟 · %s" % (p["immediate"]["minutes"], p["immediate"]["text"])),
                 ("近期", "%d 分钟 · %s" % (p["near"]["deadline_minutes"], p["near"]["text"])),
                 ("远期", "%d 天 · %s → %s" % (p["far"]["due_days"], p["far"]["trigger"], p["far"]["consequence"]))]
        if p.get("leverage"):
            lines.append(("把柄", p["leverage"]["basis"]))
        lines.extend(("出路", each["option"] + " → " + each["cost"]) for each in p["exits"])
        result[p["id"]] = dict(title=p["title"], lines=lines)
    return result


def details(path, version, store, editable=False):
    # Read once so preview and editor always refer to the very same input.
    original = path.read_bytes()
    raw = rw.compiler.loads_strict(rw.compiler.decode_bytes(original, str(path)), str(path))
    display = raw if isinstance(raw, dict) else {}
    key = display.get("id", path.stem)
    plan, compiled = author.inspect_draft(raw, path.name, editor_source=original.decode("utf-8") if editable else None)
    item = dict(id=key if isinstance(key, str) else path.stem, title=str(display.get("title") or path.stem),
                status=str(display.get("status", "draft")), path=str(path.relative_to(ROOT) if path.is_relative_to(ROOT) else path),
                era=str(display.get("era", "")), region=str(display.get("region", "")),
                premise=str(display.get("premise", "")), stages=plan["stages"], errors=plan["errors"], size=plan["size"],
                refs=author.impact_index(raw, rw.reference_edges(raw)), counts={}, samples={}, notes=[], base=plan["inherited"])
    if "editor" in plan:
        item["editor"] = plan["editor"]
    if plan["sources"]:
        item["sources"] = plan["sources"]
    if plan["errors"]:
        return item
    pack, tags = compiled
    item["era"] = pack["era"]
    menu = rw.menu_info(pack)
    data = dict(world=pack, content_version=version, tags=tags)
    modes = {mode: rw.mode_report(pack, mode, data, item["errors"]) for mode in REGULAR}
    scenes = []
    reach = author.openings_by_id(pack, rw.PROFILES, rw.planned_rows, scenes=scenes)
    item.update(menu=menu, modes=modes, notes=list(rw.writing_notes(pack)), quality=editorial(pack, modes),
                places={p["id"]: p["name"] for p in pack["locations"]},
                identities={i["id"]: i["role"] for i in pack["player_identities"]},
                counts=rw.worldpack.world_stats(pack)["counts"],
                reach=reach, scenes=scenes, passages=passages(pack),
                hook_text={hook["id"]: hook["text"] for hook in pack["hooks"]})
    if path.name != pack["id"] + ".json":
        item["notes"].append("合入前把文件名改为 %s.json" % pack["id"])
    if store is not None:
        try:
            item["changes"] = rw.compare_compiled(pack, menu, store)
        except (AppError, ValueError, OSError) as exc:
            item["errors"].extend(describe_error(exc))
    if not item["errors"]:
        item["samples"] = pv.sample_matrix(pack, version, rw.PROFILES)
    return item


def summary(item):
    quality = item.get("quality", {})
    fields = item.get("changes", {}).get("fields", [])
    modes = item.get("modes", {})
    return dict(id=item["id"], title=item["title"], era=item["era"], status=item["status"],
                errors=len(item["errors"]), surname=quality.get("surname", 0),
                time=len(quality.get("time", [])), timed=len(quality.get("timed", [])),
                agency=len(quality.get("agency", [])), single=len(quality.get("single", [])),
                places=len({c["path"] for m in modes.values() for c in m["places"]}),
                unreachable=len(quality.get("unreachable", [])), changes=len(fields),
                menu=bool(item.get("changes", {}).get("menu")), notes=len(item["notes"]),
                samples=sum(len(g) for mode in item["samples"].values() for g in mode.values()))


def packed(obj):
    # Inert even if a draft contains HTML, </script> or JS line separators.
    data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.b64encode(gzip.compress(data, compresslevel=4, mtime=0)).decode("ascii")


def _read_item(path, *, version, store, editable):
    try:
        return details(path, version, store, editable=editable)
    except (AppError, ValueError, OSError) as exc:
        return dict(id=path.stem, title=path.stem, status="?", path=str(path), era="", region="", premise="",
                    errors=describe_error(exc), stages=[], refs={}, counts={}, samples={}, notes=[], base=None)


def _scan(paths, read, jobs):
    if jobs == 1:
        yield from map(read, paths)
        return
    # Keep output and duplicate-ID decisions in source order. Workers never
    # write a report or share mutable state with the parent.
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        yield from pool.map(read, paths, chunksize=3)


def build(paths, baseline=None, progress=None, *, editable=False, jobs=1):
    version = rw.compiler.read_json(str(Path(rw.compiler.SRC, "content.json")))["content_version"]
    store = ContentStore(str(baseline or rw.compiler.OUT))
    paths = list(paths)
    read = partial(_read_item, version=version, store=store, editable=editable)
    index, payload = [], []
    seen = {}
    for path, item in zip(paths, _scan(paths, read, jobs), strict=True):
        if item["id"] in seen:
            item["errors"].append(dict(path="$.id", reason="世界 ID 与 %s 重复，请按路径单独检查。" % seen[item["id"]]))
        seen[item["id"]] = path.name
        index.append(summary(item))
        payload.append(packed(item))
        if progress:
            progress(len(index))
    bases, _ = rw.compiler.load_bases()
    occupied = {p.stem for folder in (new_world.DEFAULT_DIR, new_world.DRAFT_DIR)
                for p in Path(folder).glob("*.json")}
    return dict(version=version, entries=index, payload=payload,
                occupied=sorted(occupied), reserved=new_world.RESERVED_IDS,
                bases={k: base.get("era", "") for k, base in sorted(bases.items())})


def render(bundle):
    template = TEMPLATE.read_text(encoding="utf-8")
    if template.count("/*__WORLDS__*/") != 1 or not template.startswith(MARK.decode()):
        raise ValueError("审查台模板标记不完整")
    data = json.dumps(bundle, ensure_ascii=False, separators=(",", ":"))
    return template.replace("/*__WORLDS__*/", data.replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026"))


def check_target(target):
    if target.suffix.lower() != ".html" or target.is_symlink() or target.resolve() == TEMPLATE.resolve():
        raise ValueError("请选择普通 .html 文件")
    if target.exists():
        with target.open("rb") as handle:
            if handle.read(len(MARK)) != MARK or b"const data=/*__WORLDS__*/;" in handle.read(32768):
                raise ValueError("目标不是本工具生成的审查台，已保留原文件")


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("world", nargs="?", help="世界 ID 或源稿路径。省略时检查 worlds 目录")
    parser.add_argument("--out", type=Path, help="离线 HTML 输出位置，可重新生成本工具的报告")
    parser.add_argument("--baseline", type=Path, help="改稿前的编译目录（含 index.json）。默认核对当前编译包")
    parser.add_argument("--jobs", type=int, choices=range(1, 5), help="全库检查进程数，默认最多 4 个，单包始终用 1 个")
    parser.add_argument("--open", action="store_true", help="写完后用默认浏览器打开本地报告")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        paths = ([rw.source_path(args.world).absolute()] if args.world else
                 sorted(Path(rw.compiler.SRC, "worlds").glob("*.json")))
        if not paths:
            raise ValueError("worlds 目录为空")
        name = ("world-" + paths[0].stem if args.world else "index") + ".html"
        target = args.out or (ROOT / "reports" / "tmp" / "world-studio" / name)
        check_target(target)

        def progress(done):
            if done % 30 == 0:
                print("已检查 %d/%d" % (done, len(paths)), flush=True)

        jobs = 1 if args.world else args.jobs or min(4, max(1, (os.cpu_count() or 1) - 1), 1 + len(paths) // 10)
        try:
            bundle = build(paths, args.baseline, progress, editable=bool(args.world), jobs=jobs)
        except (BrokenProcessPool, OSError) as exc:
            if jobs == 1:
                raise
            print("并行检查未完成，重新使用单进程检查全库。", exc, flush=True)
            bundle = build(paths, args.baseline, progress)
        body = render(bundle)
        check_target(target)
        rw.compiler._replace_file(target, body.encode("utf-8"))
        rows = bundle["entries"]
        failed = sum(bool(item["errors"]) for item in rows)
        print("共 %d 份源稿，%d 组预览，%d 份需修复。请打开 %s" % (
            len(rows), sum(i["samples"] for i in rows), failed, target.absolute()))
        if args.open and not webbrowser.open(target.resolve().as_uri()):
            print("浏览器没有自动打开。报告已生成，可手动打开上面的文件。")
            return 1
        return int(bool(failed))
    except (AppError, ValueError, OSError) as exc:
        print("审查台未生成", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
