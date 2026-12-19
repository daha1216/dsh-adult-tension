"""Read-only review of prose that can share an opening. Never used to plan play."""

from collections import Counter, defaultdict
from dataclasses import dataclass
import re

from adult_tension.domain import worldpack
from world_continuity import current_sentences, daily_risks, location_aliases


LABELS = {
    "place": "现场是否写在别处",
    "return": "已在目的地还要进入",
    "timer": "日常是否提前读秒",
    "incident": "日常是否宣告事故",
    "repeat": "同场近似表达",
    "fragment": "同场共用片段",
}
_SHORT = re.compile(r"暗室|暗房|密室|泵房|卧房|机房|阁楼|暖阁|窄廊|连廊|通廊|回廊|长廊|宿舍|栈桥|阳台|"
                    r"套房|通道|暗道|包厢|门厅|教室|地窖|后台|舱室|书房|厨房|客厅|大厅|诊室|病房|车厢|仓库|"
                    r"沙龙|玄关|楼梯间|暗渠|值班室|后厨|茶室|琴房|整备室|内舱|衣帽间|更衣室|配餐间|"
                    r"军械库|侧窟|观景窗|化妆室|化妆间|蒸馏室|药房")
_HERE = re.compile(r"(?:在|困于|立于|站在|锁在|堵在|挤在|守在|共处|同处|逼进|按在|缩在|拖进|反锁|被困|"
                   r"困在|推开|拉上|拉开|踢上|推死|锁死|躲在|贴在|躲进|闯进|倒在|踏进|挡住|拦在|堵进|"
                   r"堵|挡|漫过)(?:了|的|这间|这条|这座|狭窄的|昏暗的)?$")
_ROOM = re.compile(r"^(?:内|里|门口|的门|的墙|门被|门锁|门板|墙角|角落|地上|窗边|中央|深处|尽头|地板|门前|灯下|"
                   r"地面|暗角|门边|插销|落锁|漆黑|紧闭|炉火|窗帘|只开|仅亮|躲避|灯光|帘|拦住)")
_REMOTE = re.compile(r"来自|通往|通向|隔着|隔壁|隔岸|对面|听见|传来|来电|看见|望向|看向|望见|远处|屏幕|画面|"
                     r"监控里|从.+看到|脚步声|传出|可闻|路过|打算|准备|约在|约好|约你|离开|赶往|前往|退往|"
                     r"回到|奔向|只要|原定|指着|每晚|以往|那一晚|上回|看向|远端|隔窗|拟在|站外|之后|随后")
_ENTER = re.compile(r"(?:退回|退进|退入|赶往|钻进|跑进|进入|冲进|退到|回到|逃往|转去|躲进|走进|去往|赶到|转至|"
                    r"转入|带去|奔向|换到|退往|藏进|躲入|进到|去|进)(?:了|那间|那座|那条|旁边的|隔壁的)?$")
_PRIMARY = {"daily.first", "pressure.trigger", "pressure.immediate", "hook", "meeting", "tension", "rule"}
_CARD = {"card.trigger", "card.pressure"}
_ROUTES = {"pressure.choice", "pressure.exit.option", "card.exit.option"}
_MIN = 12


@dataclass(frozen=True)
class Field:
    path: str
    kind: str
    text: str
    cases: frozenset


def _exposure(pack, rows):
    """Use the real public-source selector, including hidden meetings and rule fallbacks."""
    combos = {c["id"]: c for c in pack["cast_combos"]}
    by_id = defaultdict(set)
    sources = {}
    for i, (mode, combo_id, item, place, hook) in enumerate(rows):
        combo = combos[combo_id]
        for key in (combo_id, item, place, hook, *combo["slots"]):
            by_id[key].add(i)
        if mode == "pressure":
            by_id[place, item].add(i)
        if (mode, combo_id) not in sources:
            sources[mode, combo_id] = worldpack.public_opening_sources(pack, combo, mode)
        meeting, engines = sources[mode, combo_id]
        if meeting is not None:
            by_id["meeting", combo_id].add(i)
        for engine in engines:
            by_id[engine["id"]].add(i)
    return by_id


def _lines(group, obj):
    """Yield path suffix, purpose, original text and any more specific selection key."""
    key = obj["id"]
    if group == "locations":
        for field in ("detail", "visibility"):
            yield field, "scene." + field, obj[field], key
        for item, text in obj["pressure_modifiers"].items():
            yield "pressure_modifiers." + item, "pressure.modifier", text, (key, item)
    elif group == "daily_activities":
        yield "title", "daily.title", obj["title"], key
        for i, text in enumerate(obj["beats"]):
            yield f"beats[{i}]", "daily.later" if i else "daily.first", text, key
    elif group == "cast_combos":
        yield "chemistry", "chemistry", obj["chemistry"], key
        for field, text in obj["stakes"].items():
            if field == "meeting_reason":
                yield "stakes." + field, "meeting", text, ("meeting", key)
            else:
                yield "stakes." + field, "narrator." + field, text, key
    elif group in ("hooks", "rules", "tension_engines"):
        kind = {"hooks": "hook", "rules": "rule", "tension_engines": "tension"}[group]
        yield "text", kind, obj["text"], key
    elif group in ("character_templates", "pressures"):
        if group == "character_templates":
            for field in ("limits", "obligations"):
                for i, text in enumerate(obj["identity"][field]):
                    yield f"identity.{field}[{i}]", "card." + field, text, key
            for i, text in enumerate(obj["decision"]["goal_options"]):
                yield f"decision.goal_options[{i}]", "card.goal_option", text, key
            base, kind, fields, node = "situation.", "card.", ("trigger", "pressure"), obj["situation"]
        else:
            for field in ("immediate", "near"):
                yield field + ".text", "pressure." + field, obj[field]["text"], key
            base, kind, fields, node = "", "pressure.", ("title", "trigger", "objective", "choice"), obj
        for field in fields:
            yield base + field, kind + field, node[field], key
        for i, branch in enumerate(node["exits"]):
            for field in ("option", "cost"):
                if field in branch:
                    yield f"{base}exits[{i}].{field}", kind + "exit." + field, branch[field], key


def _fields(pack, rows):
    exposure = {k: frozenset(v) for k, v in _exposure(pack, rows).items()}
    groups = ("locations", "daily_activities", "pressures", "cast_combos", "tension_engines",
              "rules", "hooks", "character_templates")
    for group in groups:
        for index, obj in enumerate(pack[group]):
            for path, kind, text, key in _lines(group, obj):
                if exposure.get(key):
                    yield Field(f"$.{group}[{index}].{path}", kind, text, exposure[key])


def _places(locations):
    names = {v for loc in locations.values() for v in location_aliases(loc["name"]) if len(v) > 1}
    names.update(word for loc in locations.values() for word in _SHORT.findall(loc["name"]))
    # Count a short name in every label, including larger compounds. Never guess between two sites.
    terms = {}
    for name in names:
        matches = [k for k, loc in locations.items() if name in loc["name"]]
        if len(matches) == 1:
            terms[name] = matches[0]
    pattern = re.compile("|".join(re.escape(n) for n in sorted(terms, key=lambda n: (-len(n), n))) or r"(?!)")
    local = {k: " ".join(part for part in re.split(r"[。；，]", loc["detail"])
                          if not re.search(r"通往|通向|连通|相邻|远眺|望见|对面|隔着|直达|隔壁", part))
             for k, loc in locations.items()}
    return terms, pattern, local


def _location_checks(field, rows, terms, pattern, local):
    route = field.kind in _ROUTES
    title = field.kind == "daily.title"
    if not route and not title and field.kind not in _PRIMARY | _CARD:
        return
    seen = set()
    # A condition in quoted dialogue need not qualify the action before it.
    narration = re.sub(r"[：:](?=[“‘「\"'])", "。", field.text)
    for sentence in current_sentences(narration):
        for hit in pattern.finditer(sentence):
            word, target = hit[0], terms[hit[0]]
            if target in seen:
                continue
            left = sentence[:hit.start()].split("，")[-1]
            right = sentence[hit.end():].split("，")[0]
            if route:
                if not _ENTER.search(left) or re.search(r"(?:叫|送|喊|请|领|催|放|搬|抬|押|塞|带|运|拖|迎|递|滑|切|锁)进$", left):
                    continue
                if re.search(r"请.{0,7}进$|送去$|喝令.+退回$|应下.+后|散场后|出井后", left):
                    continue
                if right.startswith(("偏厅", "内室", "专线", "检修口", "配电箱")):
                    continue
                kind = "return"
                indices = [j for j in field.cases if rows[j][3] == target]
            else:
                # A title can name the setting without a verb ("沙龙盯盘").
                # A source or a destination alone doesn't place the player there.
                if title and (re.search(r"(?:从|给|向|去|送到|送往|回|巡过|取自|带往)$", left)
                              or right.startswith(("的", "后", "取来", "带来", "送来"))):
                    continue
                if _REMOTE.search(left + right) or not (_HERE.search(left) or _ROOM.match(right)
                                                        or (title and not left)):
                    continue
                if right.startswith(("门外", "之外")) or left.endswith(("藏", "藏在", "存放在", "原先在")):
                    continue
                kind = "place"
                indices = [j for j in field.cases if rows[j][3] != target and word not in local[rows[j][3]]]
            seen.add(target)
            if indices:
                yield kind, indices, dict(cue=word, target=target)


def _repeat_checks(fields):
    # Keep token boundaries, but never count the length of an ID as repeated prose.
    lines = {}
    pairs = {}
    windows = defaultdict(list)
    for i, field in enumerate(fields):
        text = re.sub(r"[^A-Za-z0-9一-鿿□]", "", re.sub(r"\{[^{}]*\}", "□", field.text))
        positions = [j for j, char in enumerate(text) if char != "□"]
        if len(positions) < _MIN:
            continue
        lines[i] = text
        shared = dict.fromkeys(text[a:b + 1] for a, b in zip(positions, positions[_MIN - 1:]))
        for window in shared:
            for j in windows[window]:
                if not field.cases.isdisjoint(fields[j].cases):
                    pairs.setdefault((j, i), {"cue": window})
            windows[window].append(i)
    # The compiler's similarity helper skips identical input. Those pairs
    # necessarily share a window, including when only punctuation differed.
    for (i, j), detail in pairs.items():
        if lines[i] == lines[j]:
            detail["similarity"] = 1.0
    for i, j, score in worldpack.near_duplicates(lines.items(), threshold=0.60, min_len=_MIN):
        if not fields[i].cases.isdisjoint(fields[j].cases):
            pairs.setdefault((i, j), {})["similarity"] = score
    for (i, j), detail in sorted(pairs.items()):
        a, b = fields[i], fields[j]
        yield "repeat" if "similarity" in detail else "fragment", a, a.cases & b.cases, dict(
            second=b.path, second_kind=b.kind, second_text=b.text, **detail)


def _example(pack, row, profile):
    mode, combo, item, place, hook = row
    gender, identity = profile
    locks = dict(world_id=pack["id"], combo_id=combo, identity_id=identity, location_id=place, hook_id=hook)
    locks["activity_id" if mode == "daily" else "pressure_id"] = item
    return dict(mode=mode, seed=17, locks=locks, player={"gender": gender}, npc_gender_preference="any")


def _background_lines(pack, rows, plan):
    """An optional character cue can be available even when its speaker is elsewhere."""
    local = {}
    for row in rows:
        if row[0] == "daily":
            local.setdefault(row[3], row)
    if not local:
        return
    fallback = next(iter(local.values()))
    for i, person in enumerate(pack["background_cast"]):
        place = person["location_ids"][0]
        row = local.get(place, fallback)
        yield dict(path=f"$.background_cast[{i}].line", id=person["id"], role=person["role"],
                   text=person["line"], location_id=place, example=_example(pack, row, plan[row]))


def _shared_meetings(pack, fields, rows, plan):
    """Index actual public meetings independently of any place-name heuristic."""
    for field in fields:
        if field.kind != "meeting":
            continue
        by_place = defaultdict(list)
        for i in field.cases:
            by_place[rows[i][3]].append(i)
        if len(by_place) < 2:
            continue
        locations = {}
        for place, indices in sorted(by_place.items()):
            row = rows[min(indices)]
            locations[place] = dict(cases=len(indices), example=_example(pack, row, plan[row]))
        yield dict(path=field.path, text=field.text, locations=locations)


def review(pack, profiles, planned_rows):
    """Keep the first valid identity for each hook, not one identity for the entire scene."""
    plan = {}
    for mode in ("daily", "pressure"):
        for gender in profiles:
            for identity in pack["player_identities"]:
                for combo, item, place, hook in planned_rows(pack, mode, gender, identity["id"]):
                    key = mode, combo["id"], item["id"], place, hook["id"]
                    plan.setdefault(key, (gender, identity["id"]))
    rows = sorted(plan)
    locations = {loc["id"]: loc for loc in pack["locations"]}
    places = _places(locations)
    fields = list(_fields(pack, rows))
    findings = []

    def note(group, field, indices, details):
        row = rows[min(indices)]
        findings.append(dict(group=group, path=field.path, kind=field.kind, text=field.text,
                             cases=len(indices), places=sorted({rows[i][3] for i in indices}),
                             daily=sum(rows[i][0] == "daily" for i in indices),
                             example=_example(pack, row, plan[row]), **details))

    for field in fields:
        for group, indices, details in _location_checks(field, rows, *places):
            note(group, field, indices, details)
        if field.kind in _CARD | {"hook", "meeting", "rule", "tension", "narrator.limit_gap"}:
            everyday = [j for j in field.cases if rows[j][0] == "daily"]
            if everyday:
                for group, cue in dict(daily_risks(field.text)).items():
                    if group == "timer" and field.kind == "hook" and not re.search(
                            r"倒计时|倒数|读秒|死线|剩|只余|不到|还[有要]|[时秒分钟刻]后|限时|必须|只有", cue):
                        continue
                    note(group, field, everyday, dict(cue=cue))
    for group, field, indices, details in _repeat_checks(fields):
        note(group, field, indices, details)
    counts = Counter(f["group"] for f in findings)
    return dict(world=pack["id"], title=pack["title"], status=pack["status"],
                scenes=len({r[:4] for r in rows}), hook_cases=len(rows), fields=len(fields),
                location_names={k: loc["name"] for k, loc in locations.items()}, labels=LABELS,
                shared_meetings=list(_shared_meetings(pack, fields, rows, plan)),
                background_lines=list(_background_lines(pack, rows, plan)),
                counts={k: counts[k] for k in LABELS}, findings=findings, errors=[],
                scope="只提示可能同场的源稿，备选目标可能未选中。线索不等于剧情错误或玩家实际看到的内容。")


def display(report):
    print("《%(title)s》%(scenes)d 个场景，含钩子 %(hook_cases)d 组。" % report, report["scope"])
    for key, label in LABELS.items():
        print(label, report["counts"][key])
        for item in report["findings"]:
            if item["group"] != key:
                continue
            places = "、".join(report["location_names"][k] for k in item["places"])
            print("  %s  %d 组  %s  %s" % (item["path"], item["cases"], places, item["text"]))
            if "second" in item:
                print("  ", item["second"], item["second_text"])
    if report["background_lines"]:
        print("背景人物描写 %d 条，异地也可能进入完整上下文，可在 --json 的 background_lines 核对。" % len(report["background_lines"]))
    if report["shared_meetings"]:
        print("多地点共用相遇 %d 条，可在 --json 的 shared_meetings 逐地核对。" % len(report["shared_meetings"]))
    if report["findings"]:
        print("可带 --json 获取每条线索的复现条件。")
