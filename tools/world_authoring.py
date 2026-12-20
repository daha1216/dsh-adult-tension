"""Read-only author aids. Staging never overrides a validator decision."""

from collections import defaultdict
import json
import re

import compile_content as compiler
from adult_tension import schema as S
from adult_tension.domain import structure, worldpack
from adult_tension.errors import AppError

PHASES = (
    ("世界与命名", ("rules", "customs", "family", "given_female", "given_male", "given_neutral", "nickname_patterns"),
     "把地点、时代和规矩写成会改变角色选择的事实。先挑一个合适的底包，再补名字。"),
    ("人物与场所", ("locations", "player_identities", "character_templates", "background_cast", "channels"),
     "写清人物目标和底线。人物的限制、义务与困境在别处或待命入场时也要成立。地点动作要能查出不同线索或改变处境。"),
    ("相遇与关系", ("tension_engines", "cast_combos"),
     "相遇原因和共享张力会成为在场人都知道的事实。优先写长期矛盾，单场事故写在压力里。用 --continuity --json 的 daily_public 核对日常。"
     "已有事故只适合压力开局时，张力可标 pressure_only，组合的相遇可标 meeting_pressure_only。"),
    ("日常与压力", ("daily_activities", "pressures", "hooks"),
     "日常第一拍能独立展开。压力只写一次事故起因，地点补充只写当地差异。先写至少两条代价不同的出路，再用短问句留给玩家决定。"),
    ("转折与续玩", ("twists",),
     "看看玩家拒绝、等待或跨日后还有什么可做。绑定人物时也检查待命卡和排除条件。"),
)
POOLS = frozenset(("family", "given_female", "given_male", "given_neutral", "nickname_patterns"))
PHASE_OF = {field: i for i, (_, keys, _) in enumerate(PHASES) for field in keys}
TARGETS = {"locations": 4, "cast_combos": 8, "hooks": 12}
LABELS = dict(zip((key for _, keys, _ in PHASES for key in keys),
                  "规则 风俗 姓氏 女性名 男性名 中性名 昵称 地点 玩家身份 主要人物 背景人物 消息渠道 张力引擎 人物组合 日常活动 压力 开局钩子 转折".split()))
OWNER = re.compile(r"^\$\.(\w+)\[(\d+)\]")
HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")


def _phase(path):
    head = path.removeprefix("$.").removeprefix("name_pools.")
    return PHASE_OF.get(re.split(r"[.\[]", head)[0], 0)


def _field(path):
    spec, hint = worldpack.WORLD, ""
    for part in re.findall(r"\w+", path):
        if isinstance(spec, S.Nullable):
            spec = spec.inner
        if isinstance(spec, S.List) and part.isdecimal():
            spec = spec.item
        elif isinstance(spec, S.Map):
            spec = spec.value
        elif isinstance(spec, S.Obj) and part in spec.fields:
            field = spec.fields[part]
            spec, hint = field.spec, field.desc or hint
        else:
            return None, ""
    return (spec.inner if isinstance(spec, S.Nullable) else spec), hint


def writing_hint(path):
    """Reuse field descriptions so the guide follows changes to the world schema."""
    return _field(path)[1]


def _strings(value, path="$"):
    if isinstance(value, dict):
        for key, child in value.items():
            yield from _strings(child, path + "." + key)
    elif isinstance(value, list):
        for i, child in enumerate(value):
            yield from _strings(child, "%s[%d]" % (path, i))
    elif isinstance(value, str):
        yield path, value


def find_text(raw, term):
    """Search the editable JSON values, including unfinished, unlinked prose."""
    if not term.strip():
        raise ValueError("请提供要查找的原文。")
    return [dict(path=path, text=text, count=text.count(term))
            for path, text in _strings(raw) if term in text]


def decision_cards(pack):
    """Compare a person's options and means without choosing a goal for them."""
    for i, card in enumerate(pack["character_templates"]):
        d, who, scene = card["decision"], card["identity"], card["situation"]
        yield dict(id=card["id"], path="$.character_templates[%d]" % i, role=card["public_role"],
                   goals=d["goal_options"], value=d["core_value"], never=d["never"],
                   responses=d["pressure_responses"], withdrawal=d["withdrawal"], voices=card["voices"],
                   authority=who["authority"], resources=who["resources"], limits=who["limits"],
                   obligations=who["obligations"], trigger=scene["trigger"], pressure=scene["pressure"],
                   exits=scene["exits"])


def writing_questions(raw):
    """Non-blocking prompts, also usable while individual draft fields are missing."""
    def rows(obj, key):
        values = obj.get(key) if isinstance(obj, dict) else None
        return values if isinstance(values, list) else []

    def clean(text):
        return re.sub(r"[\s。，、？！…！!?]", "", text) if isinstance(text, str) else ""

    def note(kind, path, value, reason):
        return dict(kind=kind, path=path, item=item.get("id"), text=value if isinstance(value, str) else "",
                    reason=reason)

    choices = {}
    for group in ("character_templates", "pressures"):
        for i, item in enumerate(rows(raw, group)):
            if not isinstance(item, dict):
                continue
            base = "$.%s[%d]." % (group, i)
            branch = item
            if group == "character_templates":
                decision = item.get("decision")
                for j, goal in enumerate(rows(decision, "goal_options")):
                    if re.fullmatch(r"(?:听从|服从|配合|帮助|等|等待)(?:你|玩家)(?:决定|选择|安排|下令|行动|指示)?|完成任务|达成目标|见机行事", clean(goal)):
                        yield note("motive", base + "decision.goal_options[%d]" % j, goal,
                                   "玩家拒绝或不回应时，这个人还想保住什么，能动用什么资源？")
                branch = item.get("situation")
                base += "situation."
            else:
                choice = item.get("choice")
                key = clean(choice)
                if key and (key in choices or key in ("你怎么办", "你怎么选", "怎么办", "你会怎么做")):
                    reference = "与%s用同一句问法。" % choices[key] if key in choices else ""
                    yield note("choice", base + "choice", choice,
                               reference + "核对本场独有的手段、受影响的人和放弃的机会。")
                choices.setdefault(key, base + "choice")
            costs = {}
            for j, exit_row in enumerate(rows(branch, "exits")):
                if not isinstance(exit_row, dict):
                    continue
                cost = exit_row.get("cost")
                key = clean(cost)
                path = base + "exits[%d].cost" % j
                if key and (key in costs or re.fullmatch(r"(?:有人|某人|需要|要|可能)?(?:承担后果|付出代价|承担风险|有风险|损失惨重|后果自负)", key)):
                    reference = "与%s使用相同代价。" % costs[key] if key in costs else ""
                    yield note("cost", path, cost, reference + "谁付出什么，下一次见面能查到什么变化？")
                costs.setdefault(key, path)


def writing_size(pack, pending=()):
    """CONTENT_BIBLE §3.1 estimates for authors, separate from UTF-8 context limits."""
    result = {"total": 0, "character_templates": {}, "pressures": {}}
    for path, value in _strings(pack):
        if path in pending:
            continue
        count = len(HAN.findall(value))
        result["total"] += count
        group = OWNER.match(path)
        if group and group[1] in ("character_templates", "pressures"):
            rows = result[group[1]]
            rows[group[0]] = rows.get(group[0], 0) + count
    return result


def _source_paths(raw, expanded, problems):
    """Locate child rows before schema defaults are applied. Inherited lists
    merge by value, so several local rows may share one validation path."""
    rows = {}

    def visit(local, merged, prefix):
        for key, other in merged.items():
            path = prefix + "." + key
            value = local.get(key)
            if value is other:
                continue
            if isinstance(other, dict):
                visit(value or {}, other, path)
            elif isinstance(other, list) and value != other:
                for i in range(len(other)):
                    rows["%s[%d]" % (path, i)] = []
                for i, row in enumerate(value or ()):
                    rows["%s[%d]" % (path, other.index(row))].append("%s[%d]" % (path, i))

    visit(raw, expanded, "$")
    result = {}
    paths = dict.fromkeys(p for p, _ in _strings(expanded))
    paths.update((e["path"], None) for e in problems if "world" not in e)
    for path in paths:
        row = re.match(r"^\$(?:\.\w+)+\[\d+\]", path)
        if row and row[0] in rows:
            local = [p + path[row.end():] for p in rows[row[0]]]
            if local != [path]:
                result[path] = local
    return result


def _can_edit(effective, sources):
    """Only recover schema errors caused by the length of editable strings."""
    _, errors = S.validate(worldpack.WORLD, effective)
    if not errors:
        return True
    texts = dict(_strings(effective))
    for error in errors:
        path = error["path"]
        spec, _ = _field(path)
        if not isinstance(spec, S.Str) or spec.pattern or path not in texts:
            return False
        if error not in S.validate(spec, texts[path], path)[1]:
            return False
    # walk_texts assumes correctly shaped containers. Only walk after checking
    # every error, and never offer to fix a field owned solely by the base.
    allowed = dict(worldpack.walk_texts(effective))
    return all(e["path"] in allowed and sources.get(e["path"]) != [] for e in errors)


def text_editor(raw, source, sources=None):
    """Pair local prose with its original JSON token. Export keeps every other byte.

    Inherited fields must never be written back to a child. Walk the source, not
    the normalized or expanded world. Never expose keys, IDs or enums for editing.
    """
    allowed = dict(worldpack.walk_texts(raw))
    expanded = {local: path for path, paths in (sources or {}).items() for local in paths}
    # The compiler has already parsed strict JSON and rejected duplicate keys.
    # Python preserves source object order, including when an ID looks numeric.
    tokens = (m for m in re.finditer(r'"(?:[^"\\]|\\.)*"(\s*:)?', source) if not m[1])
    fields, end = [], 0
    for path, text in _strings(raw):
        token = next(tokens, None)
        if token is None or json.loads(token[0]) != text:
            raise ValueError("源稿在读取过程中发生变化，请重新生成工作台")
        if path not in allowed:
            continue
        spec, hint = _field(path)
        if not isinstance(spec, S.Str) or spec.pattern:
            continue
        group = OWNER.match(path)
        owner = ""
        if group:
            row = raw[group[1]][int(group[2])]
            if isinstance(row, dict):
                owner = row.get("id", "")
        fields.append(dict(path=path, section=_phase(path), owner=owner, tip=hint,
                           limit=spec.max_len, minimum=spec.min_len,
                           before=source[end:token.start()], token=token[0]))
        if path in expanded:
            fields[-1]["expanded"] = expanded[path]
        end = token.end()
    if next(tokens, None) is not None:
        raise ValueError("源稿内容与编辑字段不一致，请重新生成工作台")
    return dict(fields=fields, tail=source[end:], blanks=sorted(worldpack.PLACEHOLDER_JUNK))


def inspect_draft(raw, name, *, editor_source=None):
    """Validate once. Return the effective pack for further checks only on success."""
    effective = raw if isinstance(raw, dict) else {}
    parent = effective.get("extends")
    problems, compiled = [], None
    expanded = None
    if isinstance(parent, str) and parent:
        bases, errors = compiler.load_bases(only=parent)
        if not errors:
            expanded, _ = compiler.expand_world(raw, bases, name)
            if expanded is not None:
                effective = expanded
    try:
        compiled = compiler.validate_source(expanded if expanded is not None else raw, name)
        effective = compiled[0]
    except AppError as exc:
        problems = exc.details or [dict(path="$", reason=exc.message)]
    sources = _source_paths(raw, expanded, problems) if expanded is not None else {}
    quotas = []
    for title, keys, hint in PHASES:
        sections = []
        for key in keys:
            obj = effective.get("name_pools") if key in POOLS else effective
            values = obj.get(key) if isinstance(obj, dict) else None
            floor = structure.FULL_MINIMUMS[key]
            sections.append(dict(key=key, label=LABELS[key], count=len(values) if isinstance(values, list) else 0,
                                 minimum=floor, target=TARGETS.get(key, floor)))
        quotas.append(dict(title=title, hint=hint, fields=sections, pending=[], prompts={}, issues=[]))
    # The schema can stop before semantic validation. Still count unwritten
    # fields in half-written rows, without interpreting malformed rows as valid.
    pending = {p: None for p, v in _strings(effective)
               if p != "$.notes" and v.strip() in worldpack.PLACEHOLDER_JUNK} if problems else {}
    for path in pending:
        stage = quotas[_phase(path)]
        stage["pending"].append(path)
        key = re.sub(r"\[\d+\]", "[]", path)
        if key not in stage["prompts"]:
            stage["prompts"][key] = writing_hint(path)
    for issue in problems:
        path = issue.get("path", "$")
        if path not in pending or "占位式内容" not in issue.get("reason", ""):
            quotas[_phase(path)]["issues"].append(issue)
    plan = dict(stages=quotas, inherited=parent, pending=len(pending), errors=problems, sources=sources,
                questions=list(writing_questions(effective)),
                size=writing_size(effective, pending), ready_for_preview=not problems)
    if editor_source is not None and (compiled or _can_edit(effective, sources)):
        plan["editor"] = text_editor(raw, editor_source, sources)
    return plan, compiled


def draft_plan(raw, name):
    return inspect_draft(raw, name)[0]


def display_plan(plan):
    def location(path):
        local = plan["sources"].get(path)
        if local is None:
            return path
        return path + ("（源稿 " + "、".join(local) + "）" if local else "（底包）")

    print("草稿分段检查　待写 %d 处。数量包含底包，按展开后的 JSON 路径定位。" % plan["pending"])
    size = plan["size"]
    print("约 %d 汉字（含备注，待写项不计），最长人物卡 %d/1800，最长压力 %d/450。" % (
        size["total"], max(size["character_templates"].values(), default=0), max(size["pressures"].values(), default=0)))
    for i, row in enumerate(plan["stages"], 1):
        counts = "　".join("%s %d/%d" % (f["label"], f["count"], f["target"]) for f in row["fields"])
        print("%d. %s　%s" % (i, row["title"], counts))
        print("   " + row["hint"])
        for problem in row["issues"][:6]:
            print("  ", problem.get("world", ""), location(problem["path"]), problem["reason"], problem.get("hint") or "")
        if len(row["issues"]) > 6:
            print("   另有 %d 项，--json 可查完整路径。" % (len(row["issues"]) - 6))
        if row["pending"]:
            print("   待写 %d 处，从 %s 开始。" % (len(row["pending"]), location(row["pending"][0])))
            hint = writing_hint(row["pending"][0])
            if hint:
                print("   " + hint)
    for prompt in plan["questions"]:
        print("  构思提示", location(prompt["path"]), prompt["reason"])
    print("分母为创作目标。源稿校验通过，可做开局预览。" if plan["ready_for_preview"] else
          "分母为创作目标。源稿未通过，修复后重查。--json 保留全部问题。")


def field_changes(previous, current):
    """Match entities by stable ID. A moved row should not look like rewritten dialogue."""
    def walk(a, b, path, owner=None):
        if a == b:
            return
        if isinstance(a, dict) and isinstance(b, dict):
            for key in sorted(a.keys() | b.keys()):
                yield from walk(a.get(key), b.get(key), path + "." + key, owner)
        elif isinstance(a, list) and isinstance(b, list):
            if all(isinstance(x, dict) and "id" in x for group in (a, b) for x in group):
                old, new = ({x["id"]: x for x in group} for group in (a, b))
                if [k for k in old if k in new] != [k for k in new if k in old]:
                    yield dict(path=path, kind="order", old=list(old), new=list(new), owner=owner)
                for i, item in enumerate(b):
                    key = item["id"]
                    yield from walk(old.get(key), item, "%s[%d]" % (path, i), key)
                for i, item in enumerate(a):
                    if item["id"] not in new:
                        yield from walk(item, None, "%s[%d]" % (path, i), item["id"])
            else:
                for i in range(max(len(a), len(b))):
                    yield from walk(a[i] if i < len(a) else None, b[i] if i < len(b) else None,
                                    "%s[%d]" % (path, i), owner)
        else:
            yield dict(path=path, kind="add" if a is None else "remove" if b is None else "edit",
                       old=a, new=b, owner=owner)
    yield from walk(previous, current, "$")


def openings_by_id(pack, profiles, planned_rows, *, scenes=None):
    """Count actual compatible openings, never multiply by graph paths.

    Identity locks are evaluated separately since the runtime can change its
    default gender when just one identity is available.
    """
    result = defaultdict(dict)
    uses = {}
    for mode in ("daily", "pressure"):
        if not pack["daily_activities" if mode == "daily" else "pressures"]:
            continue
        public = {}
        for combo in pack["cast_combos"]:
            meeting, sources = worldpack.public_opening_sources(pack, combo, mode)
            public[combo["id"]] = dict(engines=[s["id"] for s in sources],
                                       meeting_source="location" if meeting is None else "stakes.meeting_reason")
        for gender in profiles:
            def add(key, count):
                counters = result[key].setdefault(mode, {})
                profile = gender or "default"
                counters[profile] = counters.get(profile, 0) + count

            for combo, item, place, hook in planned_rows(pack, mode, gender):
                # Preserve source order across separate worker processes.
                keys = (combo["id"], item["id"], place, hook["id"], *combo["slots"], *public[combo["id"]]["engines"])
                for key in dict.fromkeys(keys):
                    add(key, 1)
            for identity in pack["player_identities"]:
                locked = planned_rows(pack, mode, gender, identity["id"])
                if locked:
                    add(identity["id"], len(locked))
                if scenes is None:
                    continue
                # A role can be unavailable in the default profile. Keep
                # actual item/place pairs instead of crossing independent sets.
                for combo, item, place, hook in locked:
                    key = (mode, combo["id"], item["id"], place)
                    if key not in uses:
                        minute = item.get("start_minute")
                        if minute is None:
                            minute = pack["clock_start"]["minute"]
                        # Keep one witnessed pair alongside the aggregate lists.
                        # A default profile with no identity lock can miss this row.
                        uses[key] = dict(mode=mode, combo=combo["id"], item=item["id"], place=place,
                                         gender=gender, identity=identity["id"],
                                         time="%02d:%02d" % divmod(minute, 60), identities=[], hooks=[],
                                         present=combo["slots"], standby=[c["id"] for c in pack["character_templates"]
                                                                          if c["id"] not in combo["slots"]],
                                         **public[combo["id"]])
                    for field, value in (("identities", identity["id"]), ("hooks", hook["id"])):
                        if value not in uses[key][field]:
                            uses[key][field].append(value)
    if scenes is not None:
        scenes.extend(uses.values())
    return dict(result)


def impact_index(raw, edges):
    """Keep links local: a two-way exit must not imply a rewrite of the entire map."""
    result = {}

    def entry(key):
        return result.setdefault(key, dict(definitions=[], references=[], linked=[]))

    if not isinstance(raw, dict):
        return {}
    for group, items in raw.items():
        if not isinstance(items, list):
            continue
        for i, item in enumerate(items):
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                entry(item["id"])["definitions"].append("$.%s[%d]" % (group, i))
    for key, path in edges:
        record = entry(key)
        record["references"].append(path)
        hit = OWNER.match(path)
        group = raw.get(hit[1]) if hit else None
        if isinstance(group, list) and len(hit[2]) < 10 and int(hit[2]) < len(group) and isinstance(group[int(hit[2])], dict):
            owner = group[int(hit[2])].get("id")
            if isinstance(owner, str) and owner not in record["linked"]:
                record["linked"].append(owner)
    return result
