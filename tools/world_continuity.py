"""Read-only editorial checks over valid world data and actual opening candidates.

These are leads for the author. A different deadline, a remembered place or a
second patrol can be intentional. Never feed the results into play or validation.
"""

from collections import defaultdict
import re

from adult_tension.domain import clock


_DURATION = re.compile(r"([零一二三四五六七八九十百千万两半0-9]+)(分钟|个?小时|个?钟头|刻钟|个?时辰|天(?=后|以后|之内|内))")
_NUMBERS = {clock.cn_number(n): n for n in range(100)}
_NUMBERS.update({"两": 2, "半": 0.5})
_NUMBERS.update({"零" + clock.cn_number(n): n for n in range(1, 10)})
_TIME = re.compile(r"(?P<period>凌晨|早上|上午|中午|下午|傍晚|晚上|夜间|夜里|晚)?"
                   r"(?:(?P<h>[零一二三四五六七八九十两\d]{1,3})(?:点|时(?!辰|间|候))"
                   r"(?:(?P<m>[零一二三四五六七八九十两\d]{1,3})分(?!钟)|(?P<part>半|一刻|三刻))?"
                   r"|(?P<hh>\d{1,2})[:：](?P<mm>\d{2}))(?!点|滴|头|心|钱|名册|燃|着|亮|火|灯|钟头|[一二三四五六七八九十零0-9])")
_ANCHOR = re.compile(r"(下播|收播|收摊|打烊|闭馆|清场|交班|封匣|通电|锁门|落锁|熄灯|换防)")
_UNFINISHED = re.compile(r"(?:把[^。？！；]{1,20}(?:接|送|带|拉|推|交)|[力量气血水]注|将|把|被|并|与|或|(?<!掺)和|在|还没|为了|以及|需要|必须)[，、：]?$")
_PERIOD = re.compile(r"破晓|拂晓|天一?亮|天明|清晨|晨光|黎明|日出|五更|天色.{0,6}泛白|正午|中午|傍晚|子夜|夜半|午夜|后半夜")
_NEXT = re.compile(r"明早|明晨|明晚|明午|(?:明天|明日|次日|翌日|后天)(?:清晨|早上|上午|中午|下午|傍晚|晚上)?")
_SECONDS = re.compile(r"(?<![点.\d])([零一二三四五六七八九十百两半\d]+)秒(?:钟)?")
_RATE = re.compile(r"每(秒|分钟)(?:滑出|滑移|下滑|下降|下沉|移动|前进|后退|爬升)?([零一二三四五六七八九十两半\d]+)(厘米|公分|米)")
_DISTANCE = re.compile(r"(?<![点.\d])([零一二三四五六七八九十两半\d]+)(厘米|公分|米)(?:的)?(?:极值|上限|红线|限位|界限)")
# Use terms for physical settings rather than IDs or world-specific rules.
_PLACE = re.compile(
    r"后甲板|停机坪|避难室|机房|甲板|舱室|主卧|卧室|套房|阳台|浴室|地窖|阁楼|暗阁|内殿|本殿|"
    r"马厩|马具间|鞍具间|更衣[室厢]|衣帽间|草料库|窄廊|回廊|酒窖|沙龙|气密室|密室|大厅|侧台|"
    r"(?<=在)[一-鿿]{1,3}暗门|"
    r"蒸馏室|温室|花架|铁梁|吊闸|廊柱|药房|钟楼|走廊|宴会厅|厨房|茶室|账房|书房|"
    r"露台|吧台|底舱|[一二三四五六七八九十]楼|[\u4e00-\u9fff]之室")
_CLOSED = re.compile(r"(?:闭馆|收摊|打烊|散场|歇业|闭店|清场)(?:以|之)?后")
_ARRIVAL = re.compile(r"(安保|警卫|保镖|守卫|卫兵|警察|巡捕|侍卫|巡查队|骑士团|搜查队|巡丁)"
                      r"(?:快|正要|马上|就要|快要|即将|就快|要).{0,6}(?:来|到|进门|闯入|赶至)")


def _number(value):
    return int(value) if value.isdecimal() else _NUMBERS.get(value)


def stated_minutes(text):
    """Surface a single countdown for comparison. Rates, bounds and compound times need context."""
    matches = list(_DURATION.finditer(text))
    if len(matches) != 1:
        return None
    match = matches[0]
    prefix = text[:match.start()]
    if prefix.endswith(("每", "每隔", "不到", "不足", "迟", "多拖", "约", "超过", "差", ".", "点",
                        "个", "之后还有", "后", "则")) or text[match.end():].startswith(("半", "的空档", "的间隙")):
        return None
    value, unit = match.groups()
    n = _number(value)
    if n is None:
        return None
    minutes = n * {"分钟": 1, "小时": 60, "钟头": 60, "刻钟": 15, "时辰": 120, "天": 1440}[unit.removeprefix("个")]
    return int(minutes) if minutes == int(minutes) else None


def _start(pack, item):
    value = item.get("start_minute")
    return pack["clock_start"]["minute"] if value is None else value


def pressure_times(pack):
    """Use the game's own clock for openings. Subsequent acts start at the current game time."""
    style = pack.get("clock_style", "hm")
    for i, item in enumerate(pack["pressures"]):
        start = {"day": 1, "minute": _start(pack, item)}
        near = item["near"]
        yield dict(id=item["id"], path="$.pressures[%d].near.text" % i,
                   start=clock.label(start, style),
                   immediate_due=clock.label(clock.add_minutes(start, item["immediate"]["minutes"]), style),
                   near_due=clock.label(clock.add_minutes(start, near["deadline_minutes"]), style),
                   far_due=clock.label(clock.add_minutes(start, item["far"]["due_days"] * 1440), style),
                   relay=dict(location_ids=item["location_ids"], immediate_minutes=item["immediate"]["minutes"],
                              near_minutes=near["deadline_minutes"], far_days=item["far"]["due_days"]),
                   deadline_minutes=near["deadline_minutes"], text=near["text"],
                   stated_minutes=stated_minutes(near["text"]))


def _fields(p):
    for key in ("title", "trigger", "objective", "choice"):
        yield key, p[key]
    for stage, key in (("immediate", "text"), ("near", "text"), ("far", "trigger")):
        yield stage + "." + key, p[stage][key]


def _hours(text):
    for match in _TIME.finditer(text):
        if text[:match.start()].endswith(("原定", "昨晚", "昨日", "昨夜", "百分之", "再近", "了", "剩", "过", "归")):
            continue
        if match[0] == "一时" and not match["m"] and text[match.end():].startswith(("失", "语塞", "之间")):
            continue
        hour = _number(match["h"] or match["hh"])
        minute = {"半": 30, "一刻": 15, "三刻": 45}.get(match["part"], _number(match["m"] or match["mm"] or "0"))
        if hour is None or hour > 23 or minute is None or minute > 59:
            continue
        period = match["period"]
        if hour == 12 and period in ("凌晨", "晚上", "晚", "夜间", "夜里"):
            hour = 0
        elif period in ("下午", "傍晚", "晚上", "晚", "中午", "夜间", "夜里") and 0 < hour < 12:
            hour += 12
        yield match, hour * 60 + minute


def _clock_heads(pack):
    """Use only unambiguous named cutoffs, e.g. 九点下播 elsewhere in the same world."""
    heads = defaultdict(set)
    for p in pack["pressures"]:
        for _, text in _fields(p):
            for match, minute in _hours(text):
                anchor = _ANCHOR.match(text, match.end())
                if anchor:
                    heads[anchor[0]].add(minute)
    return {name: next(iter(times)) for name, times in heads.items() if len(times) == 1}


def fixed_clocks(pack, pressure, sites):
    """A later act inherits the live clock. Flag possible anchors, never invent an arrival time."""
    def anchored(text):
        return any(_hours(text)) or _NEXT.search(text) or _PERIOD.search(text)

    i = pack["pressures"].index(pressure)
    for field, text in _fields(pressure):
        if anchored(text):
            yield dict(path="$.pressures[%d].%s" % (i, field), text=text)
    for j, location in enumerate(pack["locations"]):
        text = location["pressure_modifiers"].get(pressure["id"])
        if location["id"] in sites and text and anchored(text):
            yield dict(path="$.locations[%d].pressure_modifiers.%s" % (j, pressure["id"]), text=text)


def _relative_day_note(start, minutes, text):
    """Distinguish the cutoff from later consequences, e.g. 今晚封存，明早送达."""
    match = _NEXT.search(text)
    if not match or re.search(r"[，。；！？]|若|一旦|等到|直到|再|迟|赶在|撑到|留到", text[:match.start()]):
        return
    tail = text[match.end():]
    if tail.startswith(("的", "版", "起", "之后")) or re.search(r"前|届时|先|否则|若|才会|一旦|到时|就得|还要|再过", tail):
        return
    day, minute = divmod(start + minutes, 1440)
    word = match[0]
    hour = minute // 60
    if (day != (2 if word.startswith("后天") else 1)
            or (word.endswith(("早", "晨", "早上", "上午")) and not 4 <= hour < 12)
            or (word.endswith(("明午", "中午")) and not 11 <= hour < 14)
            or (word.endswith("下午") and not 12 <= hour < 19)
            or (word.endswith("傍晚") and not 16 <= hour < 20)
            or (word.endswith(("晚", "晚上")) and hour < 17)):
        return "文中写“%s”，近期节点在第%d天 %s。核对交件与后续结果是否分开。" % (word, day + 1, clock.hm(minute))


def _short_window(text, minutes):
    for m in _SECONDS.finditer(text):
        left, right = re.split(r"[。；，,！？]", text[:m.start()])[-1], text[m.end():]
        if (re.search(r"片长|时长|录音|镜头长|每隔|每$|多出|延迟|时延|频率|回放|耗时|周期|录像", left)
                or right.startswith(("的录音", "的镜头", "的延迟", "的录像", "钟的回放"))):
            continue
        seconds = _number(m[1])
        if seconds and seconds < minutes * 60 and (
                re.search(r"仅剩|只剩|还剩|倒数|读秒|倒计时|距.{0,10}仅|最后|再拖", left)
                or re.match(r"内|后|断电|归零|挑不|倒数|读秒|死线|塌陷|逼近", right)):
            return m[0]


def _travel_note(text, near):
    """A steady movement and a marked travel limit may describe the same object."""
    limit = _DISTANCE.search(near["text"])
    if not limit:
        return
    distance = _number(limit[1])
    if not distance:
        return
    for match in _RATE.finditer(text):
        clause = re.split(r"[。！？；]", text[:match.start()])[-1]
        if re.search(r"一度|瞬时|瞬间|峰值|最快|最高|曾经|此前|刚才|原先", clause):
            continue
        speed = _number(match[2])
        if not speed:
            continue
        cm = distance * (100 if limit[2] == "米" else 1)
        per_minute = speed * (100 if match[3] == "米" else 1) * (60 if match[1] == "秒" else 1)
        if per_minute * near["deadline_minutes"] > cm:
            return "按“%s”持续移动，会在近期事件前越过“%s”。核对是否同一物体、方向和持续速度。" % (
                match[0], limit[0])


def _time_notes(p, start, key, text, heads):
    near = p["near"]["deadline_minutes"]
    first = p["immediate"]["minutes"]
    target = first if key == "immediate.text" else near
    due = (start + target) % 1440
    if key in ("trigger", "immediate.text", "modifier") and "每" in text:
        motion = _travel_note(text, p["near"])
        if motion:
            yield "speed", motion
    hours = list(_hours(text))
    if key == "far.trigger":
        # The far event is a foreshadowing. Flag only apparent deadlines that precede the near event.
        if not re.search(r"明早|明晚|明日|明天|次日|翌日|后天|隔日", text):
            limits = [minute for m, minute in hours if re.match(r"\s*(?:以|之)?前", text[m.end():])]
            if re.search(r"(?:子夜|午夜|夜半)前", text):
                limits.append(0)
            if any((minute - start) % 1440 < near for minute in limits):
                yield "clock", "远期条件似乎早于近期事件（%s），请核对日期。" % clock.hm(due)
        return
    if key == "near.text":
        note = _relative_day_note(start, near, text)
        if note:
            yield "calendar", note
    if key in ("title", "trigger", "objective", "immediate.text", "near.text"):
        limit = near if key == "near.text" else first
        cue = _short_window(text, limit)
        if cue:
            yield "seconds", "核对“%s”指动作还是截止点。%s在%d分钟后，读秒不会另设事件。" % (
                cue, "近期事件" if key == "near.text" else "眼前事件", limit)
    for anchor, fixed in heads.items():
        if key == "near.text" and anchor + "前" in text and (fixed - start) % 1440 < near:
            yield "anchor", "其他段落写%s%s，近期事件在%s。核对先后。" % (clock.hm(fixed), anchor, clock.hm(due))
    # An unqualified 十一点 can be 11:00 or 23:00. Don't flag a matching evening deadline.
    def matches(m, minute):
        times = (0, first % 1440, near % 1440)
        if (minute - start) % 1440 in times:
            return True
        return (m["h"] and not m["period"] and 60 <= minute < 780 and
                (minute + 720 - start) % 1440 in times)

    for match, minute in hours:
        distance = (minute - start) % 1440
        if matches(match, minute) or re.search(r"之后|再过|过后|随后|此前|才是|等|错过|届时", text[:match.start()]):
            continue
        # Two actions can have separate clocks. Repeating the same cutoff
        # at two times still needs review even if one matches the engine.
        action = re.match(r"(?:之前|前|整)?([\u4e00-\u9fff]{2})", text[match.end():])
        if any(v == due and m != match and (not action or action[1] not in text[m.end():m.end() + 4])
               for m, v in hours):
            continue
        anchor = _ANCHOR.match(text, match.end())
        if anchor and text[anchor.end():].startswith("后"):
            wait = stated_minutes(text[anchor.end() + 1:])
            if wait is not None and distance + wait == target:
                continue
        if key in ("title", "trigger", "near.text", "immediate.text") or anchor:
            yield "clock", "核对“%s”与开局%s、眼前%s、近期%s是否为同一节点。" % (
                match[0], clock.hm(start), clock.hm((start + first) % 1440), clock.hm((start + near) % 1440))
    duration = stated_minutes(text)
    if duration is not None and duration != target and not re.search(r"每|巡廊|过半|早在|此前|事后|后[零一二三四五六七八九十两半\d]+分钟", text):
        if key in ("immediate.text", "near.text") or (key == "objective" and duration > target) or (
                duration != first and re.search(r"只剩|余下|仅剩|还剩|尚余|后|之内|倒数|倒计时|仅[零一二三四五六七八九十两半\d]", text)):
            yield "duration", "文中为%d分钟，%s为%d分钟。确认是否另有中间事件。" % (
                duration, "眼前时限" if key == "immediate.text" else "近期时限", target)
    for match in _PERIOD.finditer(text):
        # E.g. 先在两小时内封存，天亮再交接. A later consequence has no new timer.
        if duration == target and re.search(r"[。！？；，]", text[:match.start()]) and _DURATION.search(text[:match.start()]):
            continue
        word = match[0]
        if text[:match.start()].endswith(("明日", "次日", "到", "等", "距", "昨日", "原定", "撑过", "熬过")):
            continue
        if text[match.end():].startswith(("前", "后", "之前", "过后", "以后", "起")) and key != "near.text":
            continue
        lo, hi = {"正午": (11, 14), "中午": (11, 14), "傍晚": (16, 20), "午夜": (23, 1),
                  "子夜": (23, 1), "夜半": (22, 3), "后半夜": (0, 6), "五更": (3, 6)}.get(word, (4, 9))
        points = [due] if key in ("near.text", "immediate.text") else [start, due]
        if (len(points) == 1 or target < 360) and all((v // 60 - lo) % 24 >= (hi - lo) % 24 for v in points):
            yield "daylight", "文中提到“%s”，开局%s，对照时刻%s。" % (word, clock.hm(start), clock.hm(due))
            break


_LOCATION_ENDINGS = frozenset("室厅阁间房舱廊殿楼馆库台井亭堂院塔牢棚道壁圃桥巷坞场栈")
_PENDING = re.compile(r"(?:一旦|(?:许诺|答应)只要|既要)([^，。？！；：]{1,12})[。！？]?$")
_DAWN_NOW = re.compile(r"(?:^|[，。；！？])(?:天快亮了|天色(?:已|正)?泛白|晨光初现|天刚亮)(?:[，。；！？]|$)")


def _compounds(label):
    for end, char in enumerate(label, 1):
        if char in _LOCATION_ENDINGS:
            for size in range(3, min(6, end) + 1):
                token = label[end - size:end]
                if token.isalpha() and "的" not in token:
                    yield token


def location_aliases(label):
    """Locally recognizable names. Callers must disambiguate across locations."""
    return {label, *_compounds(label), *(m[0] for m in _PLACE.finditer(label))}


def _place_pattern(locations):
    """Learn short location references from this pack, including compounds like 主囚室."""
    terms = {term for loc in locations.values() for term in _compounds(loc["name"])}
    if not terms:
        return _PLACE
    names = "|".join(re.escape(k) for k in sorted(terms, key=lambda x: (-len(x), x)))
    return re.compile(names + "|" + _PLACE.pattern)


def _hanging_condition(text):
    match = _PENDING.search(text.rstrip())
    if not match:
        return False
    return not re.search(r"就|便|则|即|也|还得|才|必|又|将|难|会|得以|可|恐|皆|全|一起|再无|都|谁|"
                         r"跟着|首当其冲|立刻|立时|立遭", match[1])


_TRAP = re.compile(r"压住|死压|压死|夹住|夹死(?!吸)|卡住|卡死|咬住|咬死|死咬|卷住|缠住|锁死|困住|勾住|勾挂|勒住|砸断|反锁")
# “前夜” alone refers to the past. “交割前夜” can be the time of this scene.
_NONCURRENT = re.compile(r"上次|上回|当年|从前|昨[晚夜天日]|去年|往年|(?<![一-鿿])前夜|[在于是的从自我你他她]前夜|那[夜晚]|昔日|早已废弃|曾经|"
                         r"听说|想起|回忆|据传|传言|据说|谣传|转述|传闻|若|倘|一旦|假如|如果|要是|万一|"
                         r"生怕|唯恐|担心|以免|避免|可能|容易|防止|险些|并未|没有|在.{0,4}卡死时|^不.{1,5}住")
_COUNTDOWN = re.compile(r"倒数|倒计时|死线|读秒")
_TIMESPAN = re.compile(r"[零一二三四五六七八九十百两半数\d]+(?:分钟|秒钟?|刻钟|小时)")
_DAILY_INCIDENT = re.compile(
    r"坍塌|塌方|爆管|起火|崩塌|爆炸|爆燃|殉爆|爆裂|濒爆|跳闸|失控下滑|紧急撤离|倒灌|"
    r"卡死|抱死|咬死|死咬|挂死|坠落|重闸砸下|正[在]?破门|突发险情|卡滞|受困|强震|失速|逃命")
_CURRENT_PLACE = re.compile(r"在|困|正站|脚下|眼前|当场|此刻|这里|面前|身后|堵死|瘫|压住|封死")
# Require an action directed at this place. “风速逼近上限” says nothing
# about anyone approaching the corridor mentioned earlier in the sentence.
_ENTERING = re.compile(r"(?:逼近|撞门|破门(?:而入)?|合拢|冲进|闯入|堵在|守在|被困|反锁)(?:了|在)?$")
_BREACH = re.compile(r"^(?:门(?:扉|口|外)?)?(?:已|正|被|即将|马上|正在|有人)*(?:撞门|破门|隔断|反锁)")


def current_sentences(text):
    # The subject of a conditional or recollection often spans several commas.
    for sentence in re.split(r"[。；！？!?\n]|[，,](?=现在|如今|眼下|此刻)", text):
        if sentence and not _NONCURRENT.search(sentence):
            yield sentence


def _possible_timer(text):
    """A quota, latency or recollection can sit next to a real timer."""
    if _COUNTDOWN.search(text):
        return True
    for clause in re.split(r"[，,。；]", text):
        for match in _TIMESPAN.finditer(clause):
            before, after = clause[:match.start()], clause[match.end():]
            if re.match(r"(?:[一-鿿]{0,4}(?:延迟|延时|时延)|前(?!必须))", after):
                continue
            if "每" in before and not re.search(r"剩|只余|还[有余]|限时|必须|不到", before):
                continue
            return True
    return False


def daily_risks(text):
    """Potential active timers and incidents in fields available outside crises."""
    for sentence in current_sentences(text):
        for clause in re.split(r"[，,]", sentence):
            if re.search(r"演练|模拟|打算|差点|怕|恐会|恐将|之险|风险|有.{0,5}危险|随时|防着|会让|[遇逢].{0,3}时", clause):
                continue
            if _possible_timer(clause) and not re.search(r"片长|时长|耗时|每隔|录音长|用时|[秒分]钟?一个周期|"
                                                         r"停留|停了|只能争取|需要.{0,3}协同|维持|白费了", clause):
                yield "timer", clause
            if re.search(r"卡死时|互咬|咬死.{0,2}唇|死咬.{0,3}唇|死穴|长焦|视角|取景框|骤停.{0,4}手|"
                         r"手腕骤停|门影骤停|断电前|起火前|防爆管|后院起火|防爆燃|会.{0,3}起火", clause):
                continue
            if _DAILY_INCIDENT.search(clause) or re.search(r"夹住|绞住|被困|被反锁|卷入机|断电|骤停|突然断裂", clause):
                yield "incident", clause


def _scene_notes(text, rows, locations, roles, place_pattern, hook=False, *, shared=False, routine=False, meeting=False):
    if not rows:
        return
    text = "。".join(current_sentences(text))
    if _DAWN_NOW.search(text):
        hours = sorted({r["time"] for r in rows if not 4 <= int(r["time"][:2]) < 9})
        if hours:
            yield dict(kind="daylight", reason="文中写当下天亮，核对这些开局的时段。", hours=hours)
    # A recurring obligation or a possible later cost does not assert that
    # the premises are closed right now. Require a present-time anchor there.
    if (not routine and _CLOSED.search(text) and not re.search(r"之前|每天|每次|每回|照例|总是", text)
            and (not shared or re.search(r"此刻|眼下|现在|已经|刚刚|正是", text))):
        yield dict(kind="hours", reason="核对营业状态与当天活动。", hours=sorted({r["time"] for r in rows}))
    seen = set()
    for match in place_pattern.finditer(text):
        token = match[0]
        prefix = re.split(r"[，。；？！]", text[:match.start()])[-1]
        suffix = re.split(r"[，。；？！]", text[match.end():])[0]
        if token in seen or re.search(r"曾|约好|提起|提到|去|来自|回到|离开|重返|通往|奔向|退到|前往|"
                                      r"赶往|刚从|带出|传来|想进|躲到|说到|总找理由", prefix):
            continue
        immediate = not routine and (_ENTERING.search(prefix) or _BREACH.match(suffix))
        if shared and not (immediate or _CURRENT_PLACE.search(prefix + suffix) or _TRAP.search(prefix + suffix)):
            continue
        seen.add(token)
        missing = []
        for place in sorted({r["place"] for r in rows}):
            loc = locations[place]
            # A corridor leading to a terrace isn't itself the terrace.
            local = [part for part in re.split(r"[。；，]", loc["detail"])
                     if not re.search(r"通往|通向|连通|相邻|远眺|望见|对面", part)]
            setting = " ".join([loc["name"], *local]).replace("之客房", "之室")
            if token not in setting:
                missing.append(place)
        if missing:
            flag = dict(kind="place", reason="核对“%s”指的是当前场景还是别处。" % token,
                        places=[locations[k]["name"] for k in missing])
            if meeting and immediate:
                flag["example"] = _example(next(r for r in rows if r["place"] in missing))
            yield flag
    if hook:
        for match in _ARRIVAL.finditer(text):
            combos = sorted({r["combo"] for r in rows if any(match[1] in roles[x] for x in r["present"])})
            if combos:
                yield dict(kind="present", reason="同场已有“%s”相关人物，核对即将到场者的指代。" % match[1], combos=combos)


def _incident_terms(text):
    """Short object fragments next to an asserted mishap. Only compare linked scenes."""
    for clause in re.split(r"[，。]", "。".join(current_sentences(text))):
        if re.search(r"(?:目光|视线).{0,6}锁死|压住.{0,4}追查", clause):
            continue
        for match in _TRAP.finditer(clause):
            for part in (clause[:match.start()][-4:], clause[match.end():].lstrip("的")[:4]):
                for term in re.findall(r"(?=([一-鿿]{2}))", part):
                    if term not in ("自己", "对方", "已经", "无法", "动弹", "不能", "被人", "紧紧", "退路", "彻底"):
                        yield term


def _shared_fields(pack, *, standby=False):
    if not standby:
        for i, t in enumerate(pack["tension_engines"]):
            yield t["id"], "$.tension_engines[%d].text" % i, t["text"]
        for i, rule in enumerate(pack["rules"]):
            yield rule["id"], "$.rules[%d].text" % i, rule["text"]
        for i, c in enumerate(pack["cast_combos"]):
            yield c["id"], "$.cast_combos[%d].stakes.meeting_reason" % i, c["stakes"]["meeting_reason"]
    for i, c in enumerate(pack["character_templates"]):
        base = "$.character_templates[%d]." % i
        for key in ("limits", "obligations"):
            for j, text in enumerate(c["identity"][key]):
                yield c["id"], base + "identity.%s[%d]" % (key, j), text
        for key in ("trigger", "pressure"):
            yield c["id"], base + "situation." + key, c["situation"][key]
        for j, branch in enumerate(c["situation"]["exits"]):
            for key in ("option", "cost"):
                yield c["id"], base + "situation.exits[%d].%s" % (j, key), branch[key]


def _example(row):
    return {k: row[k] for k in ("mode", "combo", "item", "place", "identity", "gender") if k in row}


def _shared_clues(pack, by_id, locations, roles, place_pattern, pressures, *, standby=False, daily_public=None):
    """Show one reachable example per issue, not a new cross-product of conditions."""
    for item, path, text in _shared_fields(pack, standby=standby):
        meeting = path.endswith(".meeting_reason")
        rows = by_id[(item, "meeting")] if meeting else by_id[item]
        if not rows:
            continue
        if meeting or path.startswith(("$.tension_engines", "$.rules")):
            daily = next((row for row in rows if row["mode"] == "daily"), None)
            if daily and daily_public is not None:
                # Include unflagged writing too. Editors can catch a conflict without a timer keyword.
                daily_public.append(dict(item=item, path=path, text=text, example=_example(daily),
                                         scenes=sum(r["mode"] == "daily" for r in rows)))
            current = "。".join(current_sentences(text))
            # In “倒计时一旦归零” the consequence is conditional, the timer is explicit.
            if daily and (_possible_timer(current) or re.search(r"(?:倒计时|倒数)一旦", text)):
                yield dict(kind="countdown", item=item, path=path, text=text, example=_example(daily),
                           reason="日常开局也会公开这段时间描述。核对是否暗示了尚未触发的倒计时。")
            if daily and _DAILY_INCIDENT.search(current):
                yield dict(kind="daily_incident", item=item, path=path, text=text, example=_example(daily),
                           reason="日常开局也会公开这段文字。核对事故是否真的已发生，是否只适用于压力开局。")
        if ".exits[" in path:
            for match in place_pattern.finditer(text):
                if not re.search(r"(?:走进|进|进入|赶到|奔入|退往|逃到)$", text[:match.start()]):
                    continue
                there = next((r for r in rows if match[0] in locations[r["place"]]["name"]), None)
                if there:
                    yield dict(kind="reentry", item=item, path=path, text=text, example=_example(there),
                               reason="人物可能已在“%s”，复核进入此地的出路是否仍说得通。" % match[0])
        # Ordinary meeting-place checks run with the other combo fields below.
        notes = () if meeting else _scene_notes(text, rows, locations, roles, place_pattern,
                                                 shared=True, routine=".identity." in path or ".exits[" in path)
        for flag in notes:
            if flag["kind"] == "place":
                example = next(r for r in rows if locations[r["place"]]["name"] in flag["places"])
            elif flag["kind"] in ("daylight", "hours"):
                example = next(r for r in rows if r["time"] in flag["hours"])
            else:
                continue
            yield dict(flag, item=item, path=path, text=text, example=_example(example))
        terms = set(_incident_terms(text))
        if not terms:
            continue
        matches = {}
        for r in rows:
            if r["mode"] != "pressure" or r["item"] in matches:
                continue
            p = pressures[r["item"]]
            if _TRAP.search(p["trigger"]) and any(t in p[key] for key in ("title", "trigger", "choice") for t in terms):
                matches[r["item"]] = r
        if matches:
            example = next(iter(matches.values()))
            yield dict(kind="incident", item=item, path=path, text=text, pressures=list(matches),
                       example=_example(example),
                       reason="共享文字与可触发的事故涉及同一物件。核对起因、当地表现和未触发时的处境。")


def standby_clues(pack, scenes, present_clues):
    """Report risks specific to late entrances separately. A preview is not an entrance."""
    offstage = defaultdict(list)
    for row in scenes:
        for cid in row["standby"]:
            offstage[cid].append(row)
    locations = {p["id"]: p for p in pack["locations"]}
    pressures = {p["id"]: p for p in pack["pressures"]}
    known = {(c["path"], c["kind"], c["reason"]) for c in present_clues}
    return [c for c in _shared_clues(pack, offstage, locations, {}, _place_pattern(locations), pressures, standby=True)
            if (c["path"], c["kind"], c["reason"]) not in known]


def clues(pack, scenes, *, daily_public=None):
    by_id = defaultdict(list)
    for row in scenes:
        for key in (row["combo"], row["item"], *row["hooks"], *row["present"], *row["engines"]):
            by_id[key].append(row)
        if row["meeting_source"] == "stakes.meeting_reason":
            by_id[row["combo"], "meeting"].append(row)
    locations = {p["id"]: p for p in pack["locations"]}
    roles = {p["id"]: p["public_role"] for p in pack["character_templates"]}
    heads = _clock_heads(pack)
    place_pattern = _place_pattern(locations)
    for i, p in enumerate(pack["pressures"]):
        minute = _start(pack, p)
        for key, text in _fields(p):
            info = dict(path="$.pressures[%d].%s" % (i, key), item=p["id"], text=text)
            if key in ("trigger", "objective", "choice") and _UNFINISHED.search(text.rstrip()):
                yield dict(info, kind="fragment", reason="句尾可能缺字，请连着目标、选择与出路读一遍。")
            for kind, reason in _time_notes(p, minute, key, text, heads):
                note = dict(info, kind=kind, reason=reason)
                if by_id[p["id"]]:
                    row = by_id[p["id"]][0]
                    note["example"] = dict(_example(row), hook=row["hooks"][0])
                yield note
    pressures = {p["id"]: p for p in pack["pressures"]}
    yield from _shared_clues(pack, by_id, locations, roles, place_pattern, pressures, daily_public=daily_public)
    for i, loc in enumerate(pack["locations"]):
        for pid, text in loc["pressure_modifiers"].items():
            row = next((r for r in by_id[pid] if r["place"] == loc["id"]), None)
            if row is None:
                continue
            p = pressures[pid]
            for kind, reason in _time_notes(p, _start(pack, p), "modifier", text, heads):
                yield dict(path="$.locations[%d].pressure_modifiers.%s" % (i, pid),
                           item=pid, text=text, kind=kind, reason=reason,
                           example=dict(_example(row), hook=row["hooks"][0]))
    for i, c in enumerate(pack["cast_combos"]):
        fields = [("chemistry", c["chemistry"])] + [("stakes." + k, v) for k, v in c["stakes"].items()]
        for key, text in fields:
            if key == "stakes.meeting_reason" and not by_id[c["id"], "meeting"]:
                continue
            if _hanging_condition(text):
                yield dict(kind="fragment", path="$.cast_combos[%d].%s" % (i, key), item=c["id"], text=text,
                           reason="句尾有条件或承诺，请核对有没有说完。")
    for i, activity in enumerate(pack["daily_activities"]):
        rows = by_id[activity["id"]]
        if not rows:
            continue
        fields = [("title", activity["title"])]
        fields.extend(("beats[%d]" % j, beat) for j, beat in enumerate(activity["beats"]))
        for path, text in fields:
            for flag in _scene_notes(text, rows, locations, roles, place_pattern):
                yield dict(flag, path="$.daily_activities[%d].%s" % (i, path), item=activity["id"], text=text)
    for section, paths in (("cast_combos", ("stakes.meeting_reason", "chemistry")),
                           ("pressures", ("trigger",)), ("hooks", ("text",))):
        for i, item in enumerate(pack[section]):
            for path in paths:
                text = item
                for k in path.split("."):
                    text = text[k]
                rows = by_id[item["id"], "meeting"] if path == "stakes.meeting_reason" else by_id[item["id"]]
                for flag in _scene_notes(text, rows, locations, roles, place_pattern, section == "hooks",
                                         meeting=path == "stakes.meeting_reason"):
                    yield dict(flag, path="$.%s[%d].%s" % (section, i, path), item=item["id"], text=text)


def shared_prose(pack, scenes, *, include_single=False):
    """Keep the shared narrative once, with references only to roles that can actually enter."""
    by_combo = defaultdict(set)
    by_mode = defaultdict(dict)
    for scene in scenes:
        by_combo[scene["combo"]].update(scene["identities"])
        by_mode[scene["combo"]][scene["mode"]] = dict(engines=scene["engines"], meeting_source=scene["meeting_source"])
    shared, roles = {}, {}
    for c in pack["cast_combos"]:
        ids = by_combo[c["id"]]
        if not ids or (len(ids) < 2 and not include_single):
            continue
        usage = by_mode[c["id"]]
        stakes = dict(c["stakes"])
        if all(r["meeting_source"] == "location" for r in usage.values()):
            del stakes["meeting_reason"]
        engines = list(dict.fromkeys(k for r in usage.values() for k in r["engines"]))
        shared[c["id"]] = dict(identities=sorted(ids), chemistry=c["chemistry"], stakes=stakes,
                               engines=engines, by_mode=usage, present=c["slots"],
                               history=[r["reason"] for r in c["relations"]])
        for identity in pack["player_identities"]:
            if identity["id"] in ids:
                roles[identity["id"]] = dict(role=identity["role"], baseline=identity["baseline"])
    result = dict(shared=shared, roles=roles)
    if include_single:
        # --impact only. The ID lists above link scenes to each passage once.
        used = {key for group in shared.values() for key in group["engines"]}
        present = {key for group in shared.values() for key in group["present"]}
        result["tensions"] = {t["id"]: t["text"] for group in ("tension_engines", "rules")
                              for t in pack[group] if t["id"] in used}
        result["cards"] = {c["id"]: dict(limits=c["identity"]["limits"], obligations=c["identity"]["obligations"],
                                         situation=c["situation"])
                           for c in pack["character_templates"] if c["id"] in present}
    return result
