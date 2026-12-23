"""Opening generation (RUNTIME_PROTOCOL.md section 4.4, CONTENT_BIBLE.md section 4).

An opening is a pure function of (world pack, seed, normalized conditions):
the same content version, RNG version, seed and conditions always give the
same opening. All combinations happen inside one world pack (D7).
"""

import math

from .. import STATE_SCHEMA_VERSION
from ..errors import INVALID_INPUT, NO_MATCH, SAFETY_BLOCK, AppError, detail
from . import clock as CL
from . import rng
from . import state as SS
from . import structure as ST
from . import worldpack
from .text import binding, full_name, render, render_name_pattern, split_name

LOCK_KEYS = ("world_id", "location_id", "combo_id", "activity_id", "pressure_id", "hook_id", "identity_id")
LOCK_LABELS = {
    "world_id": "世界",
    "location_id": "地点",
    "combo_id": "人物组合",
    "activity_id": "日常活动",
    "pressure_id": "压力",
    "hook_id": "钩子",
    "identity_id": "玩家身份",
}
# Consecutive random openings penalize back-to-back `disaster`-tagged worlds
# so high-peril setups do not cluster together.
DISASTER = "disaster"
HOOK_WEIGHT = {"approach": 4.0, "observe": 1.0, "request": 1.0, "accident": 1.0}
NARRATOR_GUIDANCE = "只据此构思试探，按各人所知写。别照抄、揭密或替玩家作主。日常模式不引入倒计时。"


def normalize_conditions(request):
    """The parts of a new-game request that determine the opening."""
    locks = {k: v for k, v in (request.get("locks") or {}).items() if k in LOCK_KEYS and v is not None}
    excludes = request.get("excludes") or {}
    player = {k: v for k, v in (request.get("player") or {}).items() if v not in (None, "", [])}
    return {
        "mode": request.get("mode") or "random",
        "locks": dict(sorted(locks.items())),
        "excludes": {
            "content_tags": sorted(set(excludes.get("content_tags") or [])),
            "world_ids": sorted(set(excludes.get("world_ids") or [])),
            "location_ids": sorted(set(excludes.get("location_ids") or [])),
        },
        "player": dict(sorted(player.items())),
        "npc_gender_preference": request.get("npc_gender_preference") or "any",
    }


def signature(plan):
    item = ("a:" + plan["activity_id"]) if plan.get("activity_id") else ("p:" + plan["pressure_id"])
    return "|".join((plan["world_id"], plan["location_id"], plan["combo_id"], item, plan["hook_id"]))


# ---------------------------------------------------------------------------
# Candidate filtering


def _excluded(tags, excluded):
    return bool(set(tags or ()) & excluded)


def blocked_tags(state):
    """Tags unavailable for newly selected world material, including standby cards."""
    conditions = (state.get("opening") or {}).get("conditions") or {}
    excludes = conditions.get("excludes") or {}
    tags = set(excludes.get("content_tags") or ())
    safety = state.get("safety") or {}
    for boundary in safety.get("boundaries", ()):
        tags.update(boundary.get("tags") or ())
    tags.discard("custom")  # Free-text boundaries are interpreted by the narrator.
    if safety.get("paused"):
        tags.update(ST.INTIMACY_TAGS)
        tags.update(ST.CONFLICT_TAGS)
    return tags


def standby_conflicts(state, world):
    """Only unintroduced templates are candidates. Keep existing characters and history."""
    blocked = blocked_tags(state)
    if not blocked:
        return {}
    return {
        t["id"]: hits for t in (world or {}).get("character_templates", ())
        if t["id"] not in state["characters"] and (hits := blocked.intersection(t.get("tags") or ()))
    }


_COMPOUND_SURNAMES = (
    "欧阳", "司马", "上官", "诸葛", "东方", "皇甫", "慕容", "宇文", "长孙", "司徒",
    "司空", "独孤", "南宫", "夏侯", "公孙", "太史", "端木", "百里", "东郭", "呼延",
    "尉迟", "公羊", "赫连", "澹台", "宗政", "濮阳", "公冶", "太叔", "申屠", "仲孙",
    "轩辕", "令狐", "钟离", "闾丘", "鲜于", "闻人", "西门", "完颜", "拓跋", "纳兰",
)


def _split_player_name(pools, full):
    family, given = split_name(pools, full)
    if family and given:
        return family, given
    if pools.get("order") == "given_first":
        given, sep, family = full.rpartition("·")
        if sep and given.strip() and family.strip():
            return family.strip(), given.strip()
        return "", full
    if all("\u4e00" <= ch <= "\u9fff" for ch in full):
        for surname in _COMPOUND_SURNAMES:
            if full.startswith(surname):
                if len(full) > len(surname):
                    return surname, full[len(surname) :]
                return "", full
        if 2 <= len(full) <= 3:
            return full[0], full[1:]
    return "", full


def _check_adult_age(age):
    if age < 18:
        raise AppError(
            SAFETY_BLOCK,
            "玩家角色必须是成年人",
            [detail("$.player.age", "年龄 %d 小于 18" % age, "所有角色都必须年满 18 岁", SAFETY_BLOCK)],
        )


def _validate_player_age(player_req):
    age = player_req.get("age")
    if age is not None:
        if type(age) is not int:
            raise AppError(
                INVALID_INPUT,
                "玩家角色年龄格式错误",
                [detail("$.player.age", "年龄必须是整数", "填写 ≥ 18 的整数", INVALID_INPUT)],
            )
        _check_adult_age(age)
    band = player_req.get("age_band")
    if band is not None:
        if (
            not isinstance(band, (list, tuple))
            or len(band) != 2
            or type(band[0]) is not int
            or type(band[1]) is not int
        ):
            raise AppError(
                INVALID_INPUT,
                "玩家角色年龄区间格式错误",
                [detail("$.player.age_band", "年龄区间必须是两个整数 [下限, 上限]", "请按 [下限, 上限] 填写，且下限 ≥ 18", INVALID_INPUT)],
            )
        band_lo, band_hi = band
        if band_lo > band_hi:
            raise AppError(
                INVALID_INPUT,
                "玩家角色年龄区间倒置",
                [detail("$.player.age_band", "年龄区间倒置：%d > %d" % (band_lo, band_hi), "请按 [下限, 上限] 填写，且下限 ≥ 18", INVALID_INPUT)],
            )
        if band_lo < 18:
            raise AppError(
                SAFETY_BLOCK,
                "玩家角色必须是成年人",
                [detail("$.player.age_band", "年龄区间下限 %d 小于 18" % band_lo, "所有角色都必须年满 18 岁", SAFETY_BLOCK)],
            )


def _identity_candidates(pack, conditions):
    player = conditions["player"]
    locks = conditions["locks"]
    out = []
    for identity in sorted(pack["player_identities"], key=lambda i: i["id"]):
        if locks.get("identity_id") and identity["id"] != locks["identity_id"]:
            continue
        hint = player.get("identity_hint")
        if hint and hint not in identity["role"] and identity["role"] not in hint and hint != identity["id"]:
            continue
        gender = player.get("gender")
        if gender and identity["gender"] not in ("any", gender):
            continue
        position = player.get("social_position")
        if position and identity["social_position"] != position:
            continue
        out.append(identity)
    return out


def _custom_identity(conditions):
    player = conditions["player"]
    hint = player.get("identity_hint")
    if not hint:
        return None
    return {
        "id": "custom_identity",
        "role": hint[:20],
        "gender": "any",
        "title_patterns": [] if len(hint) > 6 else [{"pattern": "{family}" + hint, "gender": "any"}],
        "age_range": [18, 80],
        "social_position": player.get("social_position", "equal"),
        "baseline": "",
        "resources": [],
        "reputation": "",
        "risks": [],
        "custom": True,
    }


def _identity_fits(identity, combo):
    if identity["social_position"] not in combo["player_positions"]:
        return False
    return not combo.get("identity_ids") or identity["id"] in combo["identity_ids"]


OPPOSITE = {"female": "male", "male": "female"}


def with_player_gender(pack, conditions):
    """The player's character is male unless the player said otherwise, or
    the world has no identity a man can take (then the identity decides).
    An identity the world has for the player's wish comes before a custom one."""
    if conditions["player"].get("gender"):
        return conditions
    male = dict(conditions, player=dict(conditions["player"], gender="male"))
    if _identity_candidates(pack, male) or not _identity_candidates(pack, conditions):
        return male
    return conditions


def npc_preference(preference, player_gender):
    """The gender rule for the opening NPCs: the player's own preference when
    they set one; otherwise the other gender of the player's character
    ("other_female" / "other_male"): an NPC whose gender the world leaves open
    takes it, a card with a fixed gender keeps its own, and a combo needs
    someone who can be of the other gender."""
    if preference != "any" or player_gender not in OPPOSITE:
        return preference
    return "other_" + OPPOSITE[player_gender]


def _player_gender(identity, given):
    """Given by the player (with_player_gender defaults it to male), else
    fixed by the identity."""
    if given:
        return given
    return identity["gender"] if identity["gender"] != "any" else "male"


def combo_can_mix(combo, templates=None, pack=None):
    """Whether a combo has >= 2 slots that can hold at least one female and one male."""
    if templates is None:
        templates = {t["id"]: t for t in pack["character_templates"]}
    slots = combo["slots"]
    if len(slots) < 2:
        return False
    can_f = [s for s in slots if templates[s]["gender"] in ("any", "female")]
    can_m = [s for s in slots if templates[s]["gender"] in ("any", "male")]
    return bool(can_f and can_m and len(set(can_f) | set(can_m)) >= 2)


def _combo_gender_ok(pack, combo, preference, templates=None):
    if templates is None:
        templates = {t["id"]: t for t in pack["character_templates"]}
    fixed = [templates[s]["gender"] for s in combo["slots"] if templates[s]["gender"] != "any"]
    n = len(combo["slots"])
    if preference == "female_only":
        return all(g == "female" for g in fixed)
    if preference == "male_only":
        return all(g == "male" for g in fixed)
    if preference in ("mostly_female", "mostly_male"):
        want = "female" if preference == "mostly_female" else "male"
        quota = max(1, math.ceil(0.6 * n))
        return n - sum(1 for g in fixed if g != want) >= quota
    if preference in ("other_female", "other_male"):
        return len(fixed) < n or preference[len("other_"):] in fixed
    return True


def plan_candidates(pack, mode, conditions):
    """All compatible (combo, item, location, hook) tuples, plus why none exist."""
    conditions = with_player_gender(pack, conditions)
    excluded = set(conditions["excludes"]["content_tags"])
    locks = conditions["locks"]
    reasons = []
    if _excluded(pack["content_tags"], excluded):
        return [], ["世界 %s 带有被排除的标签：%s" % (pack["title"], "、".join(sorted(set(pack["content_tags"]) & excluded)))]
    excluded_locations = set(conditions["excludes"]["location_ids"])
    locations = [
        loc["id"]
        for loc in pack["locations"]
        if not _excluded(loc["tags"], excluded)
        and loc["id"] not in excluded_locations
        and (not locks.get("location_id") or loc["id"] == locks["location_id"])
    ]
    if not locations:
        reasons.append("没有满足条件的地点")
    identities = _identity_candidates(pack, conditions)
    custom_identity = None if (identities or locks.get("identity_id")) else _custom_identity(conditions)
    if not identities and custom_identity is None:
        reasons.append("没有符合玩家设定（身份、性别、社会位置）的玩家身份")
    effective_gender = conditions["player"].get("gender")
    if not effective_gender and identities:
        id_genders = {i["gender"] for i in identities}
        if len(id_genders) == 1:
            only = next(iter(id_genders))
            effective_gender = only if only != "any" else "male"
    preference = npc_preference(conditions["npc_gender_preference"], effective_gender)
    templates = {t["id"]: t for t in pack["character_templates"]}
    combos = []
    for combo in sorted(pack["cast_combos"], key=lambda c: c["id"]):
        if locks.get("combo_id") and combo["id"] != locks["combo_id"]:
            continue
        if _excluded(combo["tags"], excluded):
            continue
        if not _combo_gender_ok(pack, combo, preference, templates):
            continue
        if not identities and custom_identity is None:
            continue
        if identities and not any(_identity_fits(i, combo) for i in identities):
            continue
        if not identities and custom_identity is not None and conditions["player"].get("social_position"):
            if custom_identity["social_position"] not in combo["player_positions"]:
                continue
        combos.append(combo)
    if not combos:
        reasons.append("没有满足锁定、排除、配对偏好（没设偏好时与玩家角色异性）与玩家身份的人物组合")
    if mode == "daily":
        items = [a for a in pack["daily_activities"] if not _excluded(a["tags"], excluded)]
        key = "activity_id"
    else:
        items = [p for p in pack["pressures"] if not _excluded(p["tags"], excluded)]
        key = "pressure_id"
    items = sorted(items, key=lambda i: i["id"])
    if locks.get("activity_id") and mode == "pressure":
        reasons.append("压力模式不能锁定日常活动")
        items = []
    if locks.get("pressure_id") and mode == "daily":
        reasons.append("日常模式不能锁定压力")
        items = []
    if locks.get(key):
        items = [i for i in items if i["id"] == locks[key]]
    if not items:
        reasons.append("没有满足条件的%s" % ("日常活动" if mode == "daily" else "压力"))
    hooks = sorted(pack["hooks"], key=lambda h: h["id"])
    if locks.get("hook_id"):
        hooks = [h for h in hooks if h["id"] == locks["hook_id"]]
        if not hooks:
            reasons.append("锁定的钩子不存在")
    tuples = []
    excluded_card_tags = set()
    for combo in combos:
        slots = set(combo["slots"])
        hits = {tag for slot in slots for tag in (templates[slot].get("tags") or ()) if tag in excluded} if excluded else set()
        combo_hooks = [h for h in hooks if h["slot"] in slots]
        for item in items:
            if mode == "daily":
                if not worldpack.daily_partner_present(item, slots):
                    continue
            elif not worldpack.pressure_participants(item) - {"player"} <= slots:
                continue
            item_hooks = [h for h in combo_hooks if not item["hook_ids"] or h["id"] in item["hook_ids"]]
            if not item_hooks:
                continue
            for location in item["location_ids"]:
                if location not in locations:
                    continue
                for hook in item_hooks:
                    if hook.get("location_ids") and location not in hook["location_ids"]:
                        continue
                    # A card is a reason for NO_MATCH only if the rest of the row fits.
                    if hits:
                        excluded_card_tags.update(hits)
                        continue
                    tuples.append((combo, item, location, hook))
    if preference == "mixed" and not locks.get("combo_id"):
        mixed_tuples = [t for t in tuples if combo_can_mix(t[0], templates)]
        if mixed_tuples:
            tuples = mixed_tuples
    if not tuples and excluded_card_tags:
        reasons.append("出场人物带有被排除的标签：%s" % "、".join(sorted(excluded_card_tags)))
    if not tuples and not reasons:
        reasons.append("锁定与排除条件组合起来没有可用的开局（人物组合、%s、地点与钩子互相配不上）" % ("活动" if mode == "daily" else "压力"))
    return tuples, reasons


def _choose(seed, tuples):
    """Hierarchical choice: structure, combo, item, location, hook."""
    structures = sorted({t[0]["power_structure"] for t in tuples})
    structure = rng.pick(seed, "opening.structure", structures)
    tuples = [t for t in tuples if t[0]["power_structure"] == structure]
    combo_ids = sorted({t[0]["id"] for t in tuples})
    combo_id = rng.pick(seed, "opening.combo", combo_ids)
    tuples = [t for t in tuples if t[0]["id"] == combo_id]
    item_ids = sorted({t[1]["id"] for t in tuples})
    item_id = rng.pick(seed, "opening.item", item_ids)
    tuples = [t for t in tuples if t[1]["id"] == item_id]
    location_ids = sorted({t[2] for t in tuples})
    location_id = rng.pick(seed, "opening.location", location_ids)
    tuples = [t for t in tuples if t[2] == location_id]
    hooks = sorted({t[3]["id"]: t[3] for t in tuples}.values(), key=lambda h: h["id"])
    hook = rng.weighted(seed, "opening.hook", hooks, [HOOK_WEIGHT[h["kind"]] for h in hooks])
    return tuples[0][0], tuples[0][1], location_id, hook


def resolve_mode(seed, mode):
    if mode in ("daily", "pressure"):
        return mode
    return rng.pick(seed, "opening.mode", ["daily", "pressure"])


def plan(pack, seed, conditions):
    """Choose the opening skeleton; raise NO_MATCH when constraints cannot be met."""
    _validate_player_age(conditions["player"])
    conditions = with_player_gender(pack, conditions)
    mode = resolve_mode(seed, conditions["mode"])
    tuples, reasons = plan_candidates(pack, mode, conditions)
    templates = {t["id"]: t for t in pack["character_templates"]}
    want_mixed = conditions["npc_gender_preference"] == "mixed" and not conditions["locks"].get("combo_id")
    if conditions["mode"] == "random" and (not tuples or (want_mixed and not any(combo_can_mix(t[0], templates) for t in tuples))):
        other = "pressure" if mode == "daily" else "daily"
        alt_tuples, alt_reasons = plan_candidates(pack, other, conditions)
        if not tuples and alt_tuples:
            mode, tuples, reasons = other, alt_tuples, alt_reasons
        elif tuples and alt_tuples and any(combo_can_mix(t[0], templates) for t in alt_tuples):
            mode, tuples, reasons = other, alt_tuples, alt_reasons
        elif not tuples:
            for reason in alt_reasons:
                if reason not in reasons:
                    reasons.append(reason)
    if not tuples:
        # Do not ask for unrelated exclusions to be relaxed when the locks
        # would still be impossible with every exclusion lifted.
        if conditions["locks"] and any(conditions["excludes"].values()):
            without = dict(conditions, excludes=normalize_conditions({})["excludes"])
            modes = ("daily", "pressure") if conditions["mode"] == "random" else (mode,)
            if not any(plan_candidates(pack, m, without)[0] for m in modes):
                conditions = without
        raise no_match(reasons, pack["id"], conditions, world_title=pack.get("title"))
    combo, item, location_id, hook = _choose(seed, tuples)
    identities = [i for i in _identity_candidates(pack, conditions) if _identity_fits(i, combo)]
    if identities:
        identity = rng.pick(seed, "opening.identity", identities)
    else:
        identity = dict(_custom_identity(conditions))
        if not conditions["player"].get("social_position"):
            identity["social_position"] = combo["player_positions"][0]
    result = {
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
    result["signature"] = signature(result)
    return result, combo, item, hook, identity


def no_match(reasons, world_id, conditions, world_title=None):
    relax = []
    if conditions["locks"]:
        relax.append("放宽锁定：%s" % "、".join(LOCK_LABELS.get(k, k) for k in sorted(conditions["locks"])))
    if conditions["excludes"]["content_tags"] or conditions["excludes"]["world_ids"] or conditions["excludes"]["location_ids"]:
        relax.append("减少排除条件")
    if conditions["npc_gender_preference"] not in ("any", "mixed"):
        relax.append("把配对偏好改成“不限”")
    if any(conditions["player"].get(k) for k in ("identity_hint", "gender", "social_position")):
        relax.append("放宽玩家设定（身份、性别、社会位置）")
    where = ("《%s》" % world_title) if world_title else (("世界 " + world_id + " ") if world_id else "现有世界")
    return AppError(
        NO_MATCH,
        "开局条件在%s中无法同时满足" % where,
        [detail("$.conditions", reason, None, NO_MATCH) for reason in reasons] or [detail("$.conditions", "没有可用的开局", None, NO_MATCH)],
        relax=relax,
        world_id=world_id,
    )


# ---------------------------------------------------------------------------
# Instantiation


class _Names:
    def __init__(self, pack, seed):
        pools = pack["name_pools"]
        self.pools = pools
        self.seed = seed
        self.families = rng.shuffled(seed, "names.family", sorted(pools["family"]))
        self.used_given = set()
        self.index = 0

    def reserve_family(self, family):
        if family in self.families:
            self.families.remove(family)

    def next_family(self, allow_reuse=False):
        if self.families:
            return self.families.pop(0)
        if not allow_reuse:
            return None
        self.index += 1
        return rng.pick(self.seed, "names.family.reuse", sorted(self.pools["family"]), self.index)

    def given(self, gender, key):
        pool_key = {"female": "given_female", "male": "given_male"}.get(gender, "given_neutral")
        pool = sorted(self.pools[pool_key])
        neutral = sorted(self.pools["given_neutral"])
        if gender in ("female", "male") and neutral and rng.unit(self.seed, "names.neutral", key) < 0.15:
            pool = neutral
        if not pool:
            pool = neutral or sorted(self.pools["given_female"] + self.pools["given_male"])
        # A small pool (a custom world has as few as four names) runs out:
        # an unused neutral name comes before a repeated one.
        fresh = [g for g in pool if g not in self.used_given] or [g for g in neutral if g not in self.used_given] or pool
        given = rng.pick(self.seed, "names.given", fresh, key)
        self.used_given.add(given)
        return given

    def call(self, family, given, gender, key):
        patterns = [p["pattern"] for p in self.pools["nickname_patterns"] if p["gender"] in ("any", gender)]
        if not patterns:
            return full_name(self.pools, family, given)
        return render_name_pattern(rng.pick(self.seed, "names.call", patterns, key), family, given)


def _npc_genders(pack, combo, seed, preference):
    templates = {t["id"]: t for t in pack["character_templates"]}
    slots = list(combo["slots"])
    genders = {s: templates[s]["gender"] for s in slots if templates[s]["gender"] != "any"}
    free = [s for s in rng.shuffled(seed, "opening.gender.order", sorted(s for s in slots if s not in genders))]
    mix = pack["default_npc_gender_mix"]

    def by_mix(slot):
        items = ["female", "male", "nonbinary"]
        weights = [mix["female"], mix["male"], mix["nonbinary"]]
        return rng.weighted(seed, "opening.gender", items, weights, slot)

    if preference in ("female_only", "male_only", "other_female", "other_male"):
        want = "female" if preference in ("female_only", "other_female") else "male"
        for slot in free:
            genders[slot] = want
    elif preference in ("mostly_female", "mostly_male"):
        want = "female" if preference == "mostly_female" else "male"
        quota = max(1, math.ceil(0.6 * len(slots)))
        have = sum(1 for g in genders.values() if g == want)
        for slot in free:
            if have < quota:
                genders[slot] = want
                have += 1
            else:
                genders[slot] = by_mix(slot)
    elif preference == "mixed" and len(slots) >= 2:
        for slot in free:
            genders[slot] = by_mix(slot)
        present = set(genders.values())
        for want in ("female", "male"):
            if want not in present and free:
                other_req = "male" if want == "female" else "female"
                other_count = sum(1 for g in genders.values() if g == other_req)
                candidates = [s for s in free if not (genders[s] == other_req and other_count <= 1)] or free
                genders[candidates[0 if want == "female" else -1]] = want
                present = set(genders.values())
    else:
        for slot in free:
            genders[slot] = by_mix(slot)
    return genders


def background_gender(pack, bg, seed, preference):
    if bg["gender"] != "any":
        return bg["gender"]
    if preference == "female_only":
        return "female"
    if preference == "male_only":
        return "male"
    mix = dict(pack["default_npc_gender_mix"])
    if preference == "mostly_female":
        mix = {"female": 0.8, "male": 0.2, "nonbinary": 0.0}
    elif preference == "mostly_male":
        mix = {"female": 0.2, "male": 0.8, "nonbinary": 0.0}
    items = ["female", "male", "nonbinary"]
    return rng.weighted(seed, "opening.bg_gender", items, [mix["female"], mix["male"], mix.get("nonbinary", 0.0)], bg["id"])


def _render_tree(node, scopes):
    if isinstance(node, str):
        return render(node, scopes)
    if isinstance(node, list):
        return [_render_tree(v, scopes) for v in node]
    if isinstance(node, dict):
        return {k: _render_tree(v, scopes) for k, v in node.items()}
    return node


def _build_major_card(tpl, seed, prefix, slot, own, location_id):
    tendency = tpl["intimacy_tendency"]
    return {
        "appearance": render(rng.pick(seed, "%s.appearance" % prefix, tpl["appearance_options"], slot), own),
        "identity": _render_tree(
            {
                "authority": tpl["identity"]["authority"],
                "resources": tpl["identity"]["resources"],
                "limits": tpl["identity"]["limits"],
                "obligations": tpl["identity"]["obligations"],
                "exposure_risk": tpl["identity"]["exposure"],
                "hidden_mismatch": tpl["identity"]["hidden"],
            },
            own,
        ),
        "situation": _render_tree(
            {"trigger": tpl["situation"]["trigger"], "pressure": tpl["situation"]["pressure"], "deadline": None, "exits": tpl["situation"]["exits"]},
            own,
        ),
        "decision": _render_tree(
            {
                "core_value": tpl["decision"]["core_value"],
                "current_goal": rng.pick(seed, "%s.goal" % prefix, tpl["decision"]["goal_options"], slot),
                "goal_options": tpl["decision"]["goal_options"],
                "pressure_responses": tpl["decision"]["pressure_responses"],
                "withdrawal": tpl["decision"]["withdrawal"],
                "relationship_stance": tpl["decision"]["relationship_stance"],
                "contrast": tpl["decision"]["contrast"],
                "prefers": tpl["decision"]["prefers"],
                "avoids": tpl["decision"]["avoids"],
                "never": tpl["decision"]["never"],
            },
            own,
        ),
        "intimacy": _render_tree(
            {
                "desire_level": rng.randint(seed, "%s.desire" % prefix, tendency["desire_range"][0], tendency["desire_range"][1], slot),
                "attraction_sources": tendency["attraction_sources"],
                "likes": tendency["likes"],
                "dislikes": tendency["dislikes"],
                "preconditions": tendency["preconditions"],
                "boundaries": tendency["boundaries"],
                "expression": tendency["expression"],
                "self_control": rng.randint(seed, "%s.control" % prefix, tendency["self_control_range"][0], tendency["self_control_range"][1], slot),
                "desired_position": tendency["desired_position"],
            },
            own,
        ),
        "voices": _render_tree(tpl["voices"], own),
        "schedule": [dict(s) for s in tpl["schedule"]],
        "status": {"location_id": location_id, "mood": None, "conditions": []},
    }


def instantiate(pack, seed, conditions, planned, content_version):
    """Build the initial session state (without session_id) and the opening payload."""
    _validate_player_age(conditions["player"])
    conditions = with_player_gender(pack, conditions)
    result, combo, item, hook, identity = planned
    mode = result["mode"]
    player_req = conditions["player"]
    names = _Names(pack, seed)
    preference = conditions["npc_gender_preference"]
    start_minute = item.get("start_minute")
    if start_minute is None:
        start_minute = pack["clock_start"]["minute"]
    now = {"day": 1, "minute": start_minute}

    # -- player ---------------------------------------------------------------
    gender = _player_gender(identity, player_req.get("gender"))
    age = player_req.get("age")
    if age is None:
        lo, hi = identity["age_range"]
        if player_req.get("age_band"):
            lo, hi = max(lo, player_req["age_band"][0]), min(hi, player_req["age_band"][1])
            if lo > hi:
                lo, hi = player_req["age_band"]
        age = rng.randint(seed, "player.age", lo, hi)
    _check_adult_age(age)
    if player_req.get("name"):
        full = player_req["name"]
        family, given = _split_player_name(pack["name_pools"], full)
        if family:
            names.reserve_family(family)
    else:
        family = names.next_family(allow_reuse=True)
        given = names.given(gender, "player")
        full = full_name(pack["name_pools"], family, given)
    title = player_req.get("title")
    if not title:
        patterns = [p["pattern"] for p in identity["title_patterns"] if p["gender"] in ("any", gender)]
        if not family:
            patterns = [p for p in patterns if "{family}" not in p]
        if patterns:
            title = render_name_pattern(rng.pick(seed, "player.title", patterns), family, given or full)
        title = title or full
    player = {
        "id": "player",
        "name": full,
        "family": family,
        "given": given,
        "title": title,
        "call": title,
        "tier": "major",
        "age": age,
        "gender": gender,
        "adult_context": "成年玩家角色（%d 岁），%s" % (age, identity["role"]),
        "public_role": identity["role"],
        "identity_id": identity["id"],
        "social_position": identity["social_position"],
        "baseline": identity["baseline"],
        "resources": list(identity["resources"]),
        "reputation": identity["reputation"],
        "risks": list(identity["risks"]),
        "background": [],
        "status": {"location_id": result["location_id"], "mood": None, "conditions": []},
    }
    player_scope = binding(player)
    player_scope["title"] = title

    # -- NPCs -----------------------------------------------------------------
    templates = {t["id"]: t for t in pack["character_templates"]}
    genders = _npc_genders(pack, combo, seed, npc_preference(preference, gender))
    characters = {"player": player}
    scopes = {"player": player_scope}
    for slot in combo["slots"]:
        tpl = templates[slot]
        g = genders[slot]
        fam = names.next_family(allow_reuse=True)
        giv = names.given(g, slot)
        npc = {
            "id": slot,
            "template_id": slot,
            "name": full_name(pack["name_pools"], fam, giv),
            "family": fam,
            "given": giv,
            "call": names.call(fam, giv, g, slot),
            "tier": "major",
            "age": rng.randint(seed, "npc.age", tpl["age_range"][0], tpl["age_range"][1], slot),
            "gender": g,
            "adult_context": tpl["adult_context"],
            "public_role": tpl["public_role"],
        }
        characters[slot] = npc
        scopes[slot] = binding(npc)
    for slot in combo["slots"]:
        tpl = templates[slot]
        npc = characters[slot]
        own = dict(scopes, npc=scopes[slot])
        npc.update(_build_major_card(tpl, seed, "npc", slot, own, result["location_id"]))

    # -- background cast ------------------------------------------------------
    for bg in sorted(pack["background_cast"], key=lambda b: b["id"]):
        g = background_gender(pack, bg, seed, preference)
        if bg["name"]:
            name, fam, giv = bg["name"], "", bg["name"]
        else:
            fam = names.next_family(allow_reuse=True)
            giv = names.given(g, bg["id"])
            name = full_name(pack["name_pools"], fam, giv)
        npc = {
            "id": bg["id"],
            "name": name,
            "family": fam,
            "given": giv,
            "call": names.call(fam, giv, g, bg["id"]) if fam else name,
            "tier": "background",
            "age": rng.randint(seed, "bg.age", bg["age_range"][0], bg["age_range"][1], bg["id"]),
            "gender": g,
            "adult_context": bg["adult_context"],
            "public_role": bg["role"],
            "function": bg["function"],
            "status": {"location_id": bg["location_ids"][0], "mood": None, "conditions": []},
        }
        characters[bg["id"]] = npc
        scopes[bg["id"]] = binding(npc)
        npc["line"] = render(bg["line"], dict(scopes, npc=scopes[bg["id"]]))

    # -- relationships ------------------------------------------------------------
    relationships = {}
    for rel in combo["relations"]:
        reason = render(rel["reason"], scopes)
        for src, dst, values in ((rel["a"], rel["b"], rel["a_to_b"]), (rel["b"], rel["a"], rel["b_to_a"])):
            relationships["%s>%s" % (src, dst)] = {
                "from": src,
                "to": dst,
                "trust": values["trust"],
                "tension": values["tension"],
                "stage": rel["stage"],
                "history": [{"turn": 1, "change": "init", "reason": reason}],
            }

    # -- facts ------------------------------------------------------------------
    facts = {}
    present = ["player"] + list(combo["slots"])

    def add_fact(key, text, known_by, visibility="private"):
        fid = "f%d" % (len(facts) + 1)
        facts[fid] = {
            "id": fid,
            "key": key,
            "text": text,
            "truth": True,
            "known_by": list(known_by),
            "believed_by": [],
            "visibility": visibility,
            "origin": "setup",
            "turn": 1,
            "spreading": False,
            "coord": [1, len(facts)],
        }
        return fid

    for slot in combo["slots"]:
        npc = characters[slot]
        add_fact("%s.exposure" % slot, "%s：%s" % (npc["name"], npc["identity"]["exposure_risk"]), [slot])
        add_fact("%s.hidden" % slot, "%s：%s" % (npc["name"], npc["identity"]["hidden_mismatch"]), [slot])
    add_fact("player.baseline", "%s：%s" % (player["name"], identity["baseline"]) if identity["baseline"] else "%s是%s" % (player["name"], identity["role"]), ["player"])
    for index, risk in enumerate(identity["risks"]):
        add_fact("player.risk.%d" % (index + 1), "%s：%s" % (player["name"], risk), ["player"])
    location = next(loc for loc in pack["locations"] if loc["id"] == result["location_id"])
    meeting, sources = worldpack.public_opening_sources(pack, combo, mode)
    # The activity may describe a future choice or a discovery. Only the
    # actual place is already public when the scripted meeting does not apply.
    meeting_text = render(meeting, scopes) if meeting is not None else "在%s碰面。" % location["name"]
    add_fact("combo.meeting", meeting_text, present, "public")
    engine_texts = []
    for source in sources:
        text = render(source["text"], scopes)
        engine_texts.append(text)
        add_fact("tension.%s" % source["id"], text, present, "public")

    # -- pressure: events and leverage ------------------------------------------
    events = {}
    leverage = {}
    pressure_block = None
    pr = None
    if mode == "pressure":
        pr = _render_tree(item, scopes)
        pressure_block = {
            "id": pr["id"],
            "title": pr["title"],
            "source": pr["source"],
            "trigger": pr["trigger"],
            "objective": pr["objective"],
            "choice": pr["choice"],
            "exits": pr["exits"],
            "location_modifier": next((loc["pressure_modifiers"].get(pr["id"]) for loc in pack["locations"] if loc["id"] == result["location_id"]), None),
        }
        add_fact("pressure.%s.trigger" % pr["id"], pr["trigger"], present, "public")
        tiers = (
            ("immediate", "deadline", pr["immediate"]["minutes"], pr["immediate"]["text"]),
            ("near", "deadline", pr["near"]["deadline_minutes"], pr["near"]["text"]),
            ("far", "foreshadow", pr["far"]["due_days"] * ST.MINUTES_PER_DAY, "%s（%s）" % (pr["far"]["trigger"], pr["far"]["consequence"])),
        )
        for tier, kind, minutes, text in tiers:
            eid = "e%d" % (len(events) + 1)
            events[eid] = {
                "id": eid,
                "kind": kind,
                "tier": tier,
                "title": "%s·%s" % (pr["title"], {"immediate": "眼前", "near": "近期", "far": "伏笔"}[tier]),
                "text": text,
                "participants": list(present),
                "due": CL.add_minutes(now, minutes),
                "probability": None,
                "dedupe_key": "pressure.%s.%s" % (pr["id"], tier),
                "state": "pending",
                "outcome": None,
                "created_turn": 1,
                "resolved_turn": None,
                "note": None,
                "coord": [1, len(events)],
            }
        if pr["leverage"]:
            lv = pr["leverage"]
            basis = add_fact("leverage.%s" % pr["id"], lv["basis"], [lv["holder"], lv["subject"]])
            leverage["lv1"] = {
                "id": "lv1",
                "holder": lv["holder"],
                "subject": lv["subject"],
                "basis_fact_id": basis,
                "origin": "pressure:%s" % pr["id"],
                "state": "active",
                "created_turn": 1,
                "released_turn": None,
                "release_reason": None,
            }

    person = pack["default_person"]
    preferences = {
        "inner_view": False,
        "assistant": False,
        "offscreen_simulation": True,
        "voice": {},
        "npc_gender_preference": preference,
        "person": person,
        "pace": "standard",
        "explicitness": "standard",
        "smart_pacing": bool(conditions.get("smart_pacing", False)),
    }
    state = {
        "schema_version": STATE_SCHEMA_VERSION,
        "session_id": None,
        "revision": 1,
        "turn": 1,
        "seed": seed,
        "rng_version": rng.RNG_VERSION,
        "content_version": content_version,
        "world_id": pack["id"],
        "world_title": pack["title"],
        "custom_world": bool(pack.get("custom")),
        "mode": mode,
        "opening": dict(result, conditions=conditions),
        "clock": now,
        "scene": {"id": "sc1", "location_id": result["location_id"], "present": list(present), "since": dict(now), "responses": []},
        "player_id": "player",
        "characters": characters,
        "relationships": relationships,
        "facts": facts,
        "events": events,
        "leverage": leverage,
        "pressure": pressure_block,
        "preferences": preferences,
        "safety": {"paused": False, "boundaries": []},
        "memory": {"turns": [], "chapters": [], "prologue": None, "open_action": None, "last_quotes": []},
        "counters": {
            "next": {"fact": len(facts) + 1, "event": len(events) + 1, "leverage": len(leverage) + 1, "scene": 2, "boundary": 1},
            "major_action_turn": {},
            "event_keys": {e["dedupe_key"]: 1 for e in events.values()},
            "intimacy_evidence": {},
            "twists": {"auto_offered": False, "accepted_days": [], "accepted": []},
            "last_chapter_turn": 1,
            "chapter_count": 0,
            "chapter_requested_at": None,
            "offscreen_beat_turn": {},
        },
        "requests": {"chapter_summary": False, "prologue": False, "twist_offer": None, "offscreen_beat_candidates": []},
        "undo_floor": 1,
    }

    rule = rng.pick(seed, "opening.rule", sorted(pack["rules"], key=lambda r: r["id"]))
    customs = rng.shuffled(seed, "opening.customs", list(pack["customs"]))[:2]
    hook_text = render(hook["text"], dict(scopes, npc=scopes[hook["slot"]]))
    opening = {
        "seed": seed,
        "mode": mode,
        "signature": result["signature"],
        "world": {
            "title": pack["title"],
            "era": pack["era"],
            "region": pack["region"],
            "premise": pack["premise"],
            "tone": pack["tone"],
            "style_hint": pack["style_hint"],
            "date_label": pack["clock_start"]["label"],
            "rule_in_play": rule["text"],
            "customs": customs,
        },
        "player": {
            "name": player["name"],
            "title": title,
            "age": age,
            "gender": gender,
            "role": identity["role"],
            "social_position": identity["social_position"],
            "baseline": identity["baseline"],
            "resources": identity["resources"],
            "reputation": identity["reputation"],
        },
        "npcs": [
            {
                "id": slot,
                "name": characters[slot]["name"],
                "call": characters[slot]["call"],
                "age": characters[slot]["age"],
                "gender": characters[slot]["gender"],
                "role": characters[slot]["public_role"],
                "adult_context": characters[slot]["adult_context"],
                "appearance": characters[slot]["appearance"],
                "surface_voice": characters[slot]["voices"]["surface"],
            }
            for slot in combo["slots"]
        ],
        "scene": {
            "location_id": location["id"],
            "location": location["name"],
            "detail": location["detail"],
            "privacy": location["privacy"],
            "visibility": location["visibility"],
            "affordances": location["affordances"],
            "time_label": CL.label(now, pack.get("clock_style", "hm")),
        },
        "tension": {
            "engines": engine_texts,
            "chemistry": render(combo["chemistry"], scopes),
            "meeting_reason": meeting_text,
            "narrator_only": {
                "guidance": NARRATOR_GUIDANCE,
                "resource_gap": render(combo["stakes"]["resource_gap"], scopes),
                "limit_gap": render(combo["stakes"]["limit_gap"], scopes),
                "irreplaceable_goal": render(combo["stakes"]["irreplaceable_goal"], scopes),
            },
        },
        "hook": {"kind": hook["kind"], "text": hook_text},
        "person": person,
    }
    if mode == "daily":
        opening["activity"] = {"title": item["title"], "beats": [render(b, scopes) for b in item["beats"]], "duration_minutes": item["duration_minutes"]}
    else:
        opening["pressure"] = {
            "title": pressure_block["title"],
            "trigger": pressure_block["trigger"],
            "objective": pressure_block["objective"],
            "choice": pressure_block["choice"],
            "immediate": events["e1"]["text"],
            "near": {"text": events["e2"]["text"], "due_label": CL.label(events["e2"]["due"], pack.get("clock_style", "hm"))},
            "foreshadow": pr["far"]["trigger"],
            "location_modifier": pressure_block["location_modifier"],
        }
    opening["footer"] = "【时间】%s｜【地点】%s｜回合：1｜种子：%d" % (CL.label(now, pack.get("clock_style", "hm")), location["name"], seed)
    return state, opening


def build(pack, seed, conditions, content_version):
    return instantiate(pack, seed, conditions, plan(pack, seed, conditions), content_version)


def _opening_player_name_parts(state, world):
    """Initial opening player (family, given), unaffected by mid-game player_update."""
    player = state["characters"][state["player_id"]]
    opening_info = state.get("opening") or {}
    conds = opening_info.get("conditions")
    if not isinstance(conds, dict):
        return player.get("family") or "", player.get("given") or ""
    cond_player = conds.get("player") or {}
    if cond_player.get("name"):
        return _split_player_name(world["name_pools"], cond_player["name"])
    init_names = _Names(world, state["seed"])
    ident_id = opening_info.get("identity_id")
    ident = next((i for i in world.get("player_identities", []) if i["id"] == ident_id), None)
    init_gender = _player_gender(ident, cond_player.get("gender")) if ident else player["gender"]
    return init_names.next_family(allow_reuse=True), init_names.given(init_gender, "player")


def standby_previews(state, world):
    """Deterministic identity & location previews for world character_templates
    that have not yet entered state['characters']."""
    if not world or not world.get("character_templates"):
        return {}
    templates = sorted(world["character_templates"], key=lambda t: t["id"])
    combo_id = (state.get("opening") or {}).get("combo_id")
    combo = next((c for c in world.get("cast_combos", []) if c["id"] == combo_id), None)
    if combo is not None:
        opening_slots = set(combo["slots"])
    else:
        opening_slots = {
            t["id"]
            for t in templates
            if t["id"] in state["characters"] and state["characters"][t["id"]].get("introduced_turn") is None
        }
    initial_standby = [t for t in templates if t["id"] not in opening_slots]
    missing_ids = {t["id"] for t in initial_standby if t["id"] not in state["characters"]}
    if not missing_ids:
        return {}
    seed = state["seed"]
    player_id = state["player_id"]
    player = state["characters"][player_id]
    names = _Names(world, seed)
    init_p_fam, init_p_giv = _opening_player_name_parts(state, world)
    if init_p_fam:
        names.reserve_family(init_p_fam)
    if init_p_giv:
        names.used_given.add(init_p_giv)
    bg_ids = {b["id"] for b in world.get("background_cast", [])}
    for cid in sorted(opening_slots | bg_ids):
        char = state["characters"].get(cid)
        if not char:
            continue
        if char.get("family"):
            names.reserve_family(char["family"])
        if char.get("given"):
            names.used_given.add(char["given"])
    pref = npc_preference(state["preferences"]["npc_gender_preference"], player["gender"])
    genders = _npc_genders(world, {"slots": [t["id"] for t in initial_standby]}, seed, pref)
    here = state["scene"]["location_id"]
    other_locs = [loc["id"] for loc in world.get("locations", []) if loc["id"] != here] or [here]
    minute = state["clock"]["minute"]
    midgame_fams = {
        c.get("family")
        for cid, c in state["characters"].items()
        if cid != player_id and cid not in opening_slots and c.get("tier") in ("major", "supporting") and c.get("family")
    }
    active_names = {c.get("name") for c in state["characters"].values() if c.get("name")}
    drawn = []
    for tpl in initial_standby:
        slot = tpl["id"]
        g = genders[slot]
        # Once the pool is exhausted, keep the given name. Recycling a
        # surname here makes one guest change names as another activates.
        fam = names.next_family() or ""
        giv = names.given(g, "standby." + slot)
        drawn.append((tpl, slot, g, fam, giv))
    all_taken_fams = (
        {c.get("family") for cid, c in state["characters"].items() if cid != player_id and c.get("family")}
        | ({init_p_fam} if init_p_fam else set())
        | {fam for _tpl, s, _g, fam, _giv in drawn if s in missing_ids and fam and fam not in midgame_fams}
    )
    out = {}
    for tpl, slot, g, fam, giv in drawn:
        if slot not in missing_ids:
            continue
        name = full_name(world["name_pools"], fam, giv)
        if (fam and fam in midgame_fams) or name in active_names:
            free_fams = sorted(f for f in world["name_pools"]["family"] if f not in all_taken_fams)
            fam = rng.pick(seed, "standby.family.rebind", free_fams, slot) if free_fams else ""
            all_taken_fams.add(fam)
            name = full_name(world["name_pools"], fam, giv)
            if name in active_names:
                pool_key = {"female": "given_female", "male": "given_male"}.get(g, "given_neutral")
                alt_givens = [gv for gv in sorted(world["name_pools"][pool_key] + world["name_pools"]["given_neutral"]) if full_name(world["name_pools"], fam, gv) not in active_names]
                if alt_givens:
                    giv = rng.pick(seed, "standby.given.rebind", alt_givens, slot)
                    name = full_name(world["name_pools"], fam, giv)
        active_names.add(name)
        call = names.call(fam, giv, g, "standby." + slot) if fam else giv
        loc_id = CL.schedule_location(tpl, minute) or rng.pick(seed, "standby.loc", other_locs, slot)
        out[slot] = {
            "id": slot,
            "template_id": slot,
            "name": name,
            "family": fam,
            "given": giv,
            "call": call,
            "tier": "major",
            "age": rng.randint(seed, "standby.age", tpl["age_range"][0], tpl["age_range"][1], slot),
            "gender": g,
            "adult_context": tpl["adult_context"],
            "public_role": tpl["public_role"],
            "location_id": loc_id,
        }
    # Reserve every original name before filtering. Toggling a boundary must
    # not reroll unrelated NPCs, even when two of them need a replacement name.
    for slot in standby_conflicts(state, world):
        out.pop(slot, None)
    return out


def instantiate_standby(state, world, slot, location_id=None, turn=None, fact_coord=None):
    """Materialize a standby world character_template into state['characters']
    with its full major card and setup facts."""
    if slot in state["characters"]:
        return state["characters"][slot]
    previews = standby_previews(state, world)
    if slot not in previews:
        return None
    turn_no = state["turn"] if turn is None else turn
    tpl = next(t for t in world["character_templates"] if t["id"] == slot)
    preview = previews[slot]
    seed = state["seed"]
    scopes = {cid: binding(char) for cid, char in state["characters"].items()}
    for sid, p in previews.items():
        scopes.setdefault(sid, binding(p))
    player = state["characters"][state["player_id"]]
    scopes["player"] = dict(scopes[state["player_id"]], title=player.get("title") or player.get("call") or player["name"])
    own = dict(scopes, npc=scopes[slot])
    npc = {
        "id": slot,
        "template_id": slot,
        "name": preview["name"],
        "family": preview["family"],
        "given": preview["given"],
        "call": preview["call"],
        "tier": "major",
        "age": preview["age"],
        "gender": preview["gender"],
        "adult_context": tpl["adult_context"],
        "public_role": tpl["public_role"],
        "introduced_turn": turn_no,
    }
    npc.update(_build_major_card(tpl, seed, "standby", slot, own, location_id or preview["location_id"]))
    state["characters"][slot] = npc
    for idx, (suffix, text) in enumerate((("exposure", npc["identity"]["exposure_risk"]), ("hidden", npc["identity"]["hidden_mismatch"])), start=1):
        fid = SS.next_id(state, "fact", "f")
        state["facts"][fid] = {
            "id": fid,
            "key": "%s.%s" % (slot, suffix),
            "text": "%s：%s" % (npc["name"], text),
            "truth": True,
            "known_by": [slot],
            "believed_by": [],
            "visibility": "private",
            "origin": "setup",
            "turn": turn_no,
            "spreading": False,
            "coord": fact_coord() if fact_coord else [turn_no, 900 + idx],
        }

    # Import preset relationships & chemistry from world.cast_combos so standby
    # rivals / confidants enter with established history instead of as strangers.
    player_id = state["player_id"]
    # A standby NPC can enter regardless of the opening. A preset history,
    # however, is true only for the identities and ranks its author selected.
    identity = {"id": player.get("identity_id"), "social_position": player.get("social_position")}
    blocked = blocked_tags(state)
    matching_combos = [
        c for c in world.get("cast_combos", [])
        if slot in c["slots"] and _identity_fits(identity, c)
        and not _excluded(c.get("tags"), blocked) and all(s in scopes for s in c["slots"])
    ]
    if matching_combos:
        active_set = set(state["characters"])
        unactive_slots = {
            t["id"]
            for t in world.get("character_templates", ())
            if t["id"] not in active_set
        }
        matching_combos.sort(
            key=lambda c: (
                0 if set(c["slots"]) <= active_set else 1,
                -sum(1 for s in c["slots"] if s != slot and s in active_set),
                c["id"],
            )
        )
        chemistry_added = False
        for c_idx, combo in enumerate(matching_combos):
            for rel in combo.get("relations", ()):
                a_raw, b_raw = rel["a"], rel["b"]
                if slot not in (a_raw, b_raw):
                    continue
                a_cid = player_id if a_raw == "player" else a_raw
                b_cid = player_id if b_raw == "player" else b_raw
                other_cid = b_cid if a_cid == slot else a_cid
                if other_cid not in state["characters"] or SS.has_edge_either(state, slot, other_cid):
                    continue
                if any(("{%s." % u) in rel["reason"] for u in unactive_slots):
                    continue
                reason = render(rel["reason"], scopes)
                for src, dst, values in ((a_cid, b_cid, rel["a_to_b"]), (b_cid, a_cid, rel["b_to_a"])):
                    state["relationships"]["%s>%s" % (src, dst)] = {
                        "from": src,
                        "to": dst,
                        "trust": values["trust"],
                        "tension": values["tension"],
                        "stage": rel["stage"],
                        "history": [{"turn": turn_no, "change": "init", "reason": reason}],
                    }
            if not chemistry_added and combo.get("chemistry") and set(combo["slots"]) <= active_set:
                knowers = [player_id] + [s for s in combo["slots"] if s in state["characters"]]
                knowers = list(dict.fromkeys(c for c in knowers if c in state["characters"]))
                chem_key = "combo.standby.%s" % slot
                if len(knowers) >= 2 and SS.true_fact_by_key(state, chem_key) is None:
                    chem_text = render(combo["chemistry"], scopes)
                    cfid = SS.next_id(state, "fact", "f")
                    state["facts"][cfid] = {
                        "id": cfid,
                        "key": chem_key,
                        "text": chem_text,
                        "truth": True,
                        "known_by": knowers,
                        "believed_by": [],
                        "visibility": "public",
                        "origin": "setup",
                        "turn": turn_no,
                        "spreading": False,
                        "coord": fact_coord() if fact_coord else [turn_no, 910 + c_idx],
                    }
                    chemistry_added = True
    return npc


# ---------------------------------------------------------------------------
# Random openings with recent-history dedupe


def penalty(result, history):
    """Lower is better. history: newest first, dicts with signature etc."""
    score = 0
    recent = history[:10]
    if any(h["signature"] == result["signature"] for h in recent):
        score += 1000
    if history:
        last = history[0]
        if last["power_structure"] == result["power_structure"]:
            score += 3
        if last["identity_id"] == result["identity_id"]:
            score += 2
        if last.get("combo_id") == result["combo_id"]:
            score += 2
        if last.get("disaster") and result.get("disaster"):
            score += 3
    if any(h["power_structure"] == result["power_structure"] for h in history[1:3]):
        score += 1
    if result["hook_kind"] != "approach" and any(h["hook_kind"] != "approach" for h in history[:2]):
        score += 2
    return score


def choose_seed(evaluate, seed_stream, history, max_candidates=24):
    """Pick a seed from the stream, avoiding recent signatures and repetition.

    evaluate(seed) -> plan result dict (raises AppError NO_MATCH if impossible).
    Returns (seed, result). Deterministic for a given stream and history.
    """
    best = None
    for index, seed in enumerate(seed_stream):
        if index >= max_candidates:
            break
        result = evaluate(seed)
        score = penalty(result, history)
        if best is None or score < best[0]:
            best = (score, seed, result)
        if score == 0:
            break
    return best[1], best[2]
