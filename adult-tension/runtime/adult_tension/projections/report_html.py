"""Self-contained offline HTML studio: undercurrent relationship graph & shareable poster.

Pure Python 3.10+ standard library, zero runtime dependencies, zero external
URLs (no http/https CDN, fonts, scripts, or images), ensuring 100% offline
privacy and untainted HTML5 Canvas high-DPI PNG export.

Views never expose raw numeric relationship scores or internal engine field
names; unrevealed hidden cards and secret intents are veiled behind a frosted
anti-spoiler mask by default.
"""

import html
import json
import math
import os
import re

from ..domain import clock as CL
from ..domain import director
from ..domain import facts as FA
from ..domain import opening
from ..domain import state as SS
from ..domain import structure as ST
from ..domain.text import quote_speaker, speaker_labels
from ..errors import INVALID_INPUT, AppError, detail
from . import label_claims

VALID_KINDS = ("graph", "poster", "all")

_SKILL_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
_WORLD_CACHE: dict[str, dict] = {}
_ASCII_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")
_SAFE_WORLD_ID_RE = re.compile(r"^[a-z0-9_]{1,80}$")

_STAGE_POETIC = {
    "stranger": "初逢未深",
    "acquainted": "点头之交",
    "familiar": "往来熟稔",
    "flirting": "眉眼暗通",
    "testing": "寸步试探",
    "intimate": "肤寸相知",
    "committed": "死生同契",
}

_RESPONSE_POETIC = {
    "refuse": "冷言推拒",
    "negotiate": "压声讲条件",
    "partial": "半推半就",
    "surface": "口是心非",
    "genuine": "卸防相迎",
}

_ORDINAL_ALIASES = (
    "某乙",
    "某丙",
    "某丁",
    "某戊",
    "某己",
    "某庚",
    "某辛",
    "某壬",
    "某癸",
)

_HONORIFIC_SUFFIXES = (
    "先生",
    "小姐",
    "夫人",
    "太太",
    "掌门",
    "长老",
    "师尊",
    "师姐",
    "师兄",
    "师妹",
    "宗主",
    "殿下",
    "大人",
    "统领",
    "指挥",
    "主管",
    "主任",
    "经理",
    "总监",
    "社长",
    "会长",
    "教授",
    "老师",
    "医生",
    "护士",
    "律师",
    "法官",
    "警官",
    "船长",
    "总",
    "姐",
    "哥",
    "叔",
    "姨",
)

# Longest-first literary metaphor lexicon for client-side one-click redaction.
_REDACTION_LEXICON = (
    # Explicit toys, restraints & alchemical/aphrodisiac props
    ("锁灵淫纹颈环", "私密器物"),
    ("子母共感锁环", "私密器物"),
    ("双修共感玉环", "私密器物"),
    ("水泵乳环", "私密器物"),
    ("合欢金铃", "私密器物"),
    ("苗银锁踝铃", "私密器物"),
    ("白玉势", "私密器物"),
    ("假阳具", "私密器物"),
    ("震动棒", "私密器物"),
    ("按摩棒", "私密器物"),
    ("贞操锁", "私密器物"),
    ("贞操带", "私密器物"),
    ("锁精环", "私密器物"),
    ("电击贴", "私密器物"),
    ("束缚带", "私密器物"),
    ("催情香", "迷魂熏香"),
    ("催情药", "迷情汤散"),
    ("跳蛋", "私密器物"),
    ("玉势", "私密器物"),
    ("缅铃", "私密器物"),
    ("拉珠", "私密器物"),
    ("入珠", "私密器物"),
    ("肛塞", "私密器物"),
    ("尾塞", "私密器物"),
    ("乳夹", "私密器物"),
    ("乳环", "私密器物"),
    ("阴环", "私密器物"),
    ("口球", "私密器物"),
    ("咬塞", "私密器物"),
    ("项圈", "颈间束饰"),
    ("皮鞭", "惩戒软鞭"),
    ("手铐", "腕间冷锁"),
    ("绳缚", "暗红缚索"),
    ("春药", "迷情之物"),
    ("媚药", "迷情之物"),
    ("淫纹", "暗红秘纹"),
    # Explicit anatomy & fluids (compound-safe, ordered longest-first)
    ("吞吐肉棒", "唇齿交缠"),
    ("鸡巴", "隐秘灼热"),
    ("肉棒", "隐秘灼热"),
    ("肉茎", "隐秘灼热"),
    ("阳具", "隐秘灼热"),
    ("阴茎", "隐秘灼热"),
    ("孽根", "隐秘灼热"),
    ("性器", "私密之处"),
    ("下体", "私密之处"),
    ("私处", "私密之处"),
    ("胯间", "衣摆暗处"),
    ("骚逼", "幽微深处"),
    ("嫩逼", "幽微深处"),
    ("贱逼", "幽微深处"),
    ("操逼", "暗室失守"),
    ("蜜穴", "幽微深处"),
    ("肉穴", "幽微深处"),
    ("花穴", "幽微深处"),
    ("嫩穴", "幽微深处"),
    ("小穴", "幽微深处"),
    ("秘穴", "幽微深处"),
    ("淫穴", "幽微深处"),
    ("后穴", "幽微深处"),
    ("菊穴", "幽微深处"),
    ("肉洞", "幽微深处"),
    ("淫洞", "幽微深处"),
    ("阴道", "幽微深处"),
    ("阴户", "幽微深处"),
    ("阴蒂", "敏锐花蕊"),
    ("花核", "敏锐花蕊"),
    ("后庭", "隐秘幽处"),
    ("乳头", "胸前朱砂"),
    ("乳尖", "胸前朱砂"),
    ("奶头", "胸前朱砂"),
    ("乳晕", "温软凝脂"),
    ("双乳", "温软怀抱"),
    ("乳房", "温软怀抱"),
    ("酥胸", "温软怀抱"),
    ("胸乳", "温软怀抱"),
    ("臀肉", "腰臀曲线"),
    ("臀缝", "腰臀暗影"),
    ("淫水", "暗潮湿意"),
    ("淫液", "暗潮湿意"),
    ("爱液", "暗潮湿意"),
    ("蜜汁", "暗潮湿意"),
    ("精液", "滚烫余韵"),
    ("浓精", "滚烫余韵"),
    ("阳精", "滚烫余韵"),
    ("白浊", "滚烫余韵"),
    ("屌", "隐秘灼热"),
    # Explicit acts, climax & undress
    ("一丝不挂", "衣衫尽褪"),
    ("痉挛泄身", "暗室失守"),
    ("褪去底裤", "衣衫半解"),
    ("口交", "唇齿交缠"),
    ("深喉", "唇齿交缠"),
    ("湿吻", "唇齿交缠"),
    ("激吻", "唇齿交缠"),
    ("狂吻", "唇齿交缠"),
    ("舔弄", "唇舌试探"),
    ("吮吸", "唇齿留痕"),
    ("抽插", "暗室失守"),
    ("顶弄", "暗室失守"),
    ("挺入", "暗室失守"),
    ("贯入", "暗室失守"),
    ("插入", "暗室失守"),
    ("猛干", "暗室失守"),
    ("操弄", "暗室失守"),
    ("肏弄", "暗室失守"),
    ("奸淫", "暗室失守"),
    ("交合", "暗室失守"),
    ("欢好", "红烛春深"),
    ("内射", "暗室失守"),
    ("射入", "暗室失守"),
    ("灌满", "暗室沉沦"),
    ("高潮", "神魂失守"),
    ("潮吹", "神魂失守"),
    ("失禁", "防线溃决"),
    ("自慰", "暗夜独乱"),
    ("指奸", "指尖越界"),
    ("亵玩", "掌中把玩"),
    ("调教", "暗室规训"),
    ("凌辱", "折辱试炼"),
    ("跪舔", "俯首折腰"),
    ("雌伏", "俯首失守"),
    ("全裸", "衣衫尽褪"),
    ("赤裸", "衣衫半解"),
    ("剥光", "褪尽罗衣"),
    ("内裤", "贴身小衣"),
    ("底裤", "贴身小衣"),
    ("亵裤", "贴身小衣"),
    ("黑丝", "暗纹长袜"),
    ("肚兜", "贴身锦衣"),
    ("肏", "暗室失守"),
)


class InvalidReportKindError(AppError, ValueError):
    """Raised when `kind` is not one of ('graph', 'poster', 'all')."""


def _esc(value) -> str:
    if value is None:
        return ""
    return html.escape(str(value), quote=True)


def _safe_json_for_script(obj) -> str:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return (
        raw.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _clean_display_text(text, fallback: str = "") -> str:
    if not text:
        return fallback
    s = str(text).strip()
    if not s:
        return fallback
    if _ASCII_TOKEN_RE.match(s):
        return fallback
    return s


def _resolve_world(state: dict, content: dict | None = None, world: dict | None = None) -> dict:
    if isinstance(world, dict) and world:
        return world
    if isinstance(content, dict) and isinstance(content.get("world"), dict):
        return content["world"]
    if isinstance(state.get("world"), dict) and state["world"]:
        return state["world"]
    state_content = state.get("content")
    if isinstance(state_content, dict) and isinstance(state_content.get("world"), dict):
        return state_content["world"]
    world_id = state.get("world_id")
    if isinstance(world_id, str) and _SAFE_WORLD_ID_RE.match(world_id) and not state.get("custom_world"):
        cached = _WORLD_CACHE.get(world_id)
        if cached is not None:
            return cached
        candidate = os.path.join(_SKILL_ROOT, "content", "worlds", world_id + ".json")
        if os.path.isfile(candidate):
            try:
                with open(candidate, "rb") as handle:
                    parsed = json.loads(handle.read().decode("utf-8"))
                if isinstance(parsed, dict):
                    _WORLD_CACHE[world_id] = parsed
                    return parsed
            except (OSError, ValueError, UnicodeDecodeError):
                return {}
    return {}


def _iter_facts(state: dict) -> list[dict]:
    raw_facts = state.get("facts")
    if raw_facts is None:
        return []
    if isinstance(raw_facts, list):
        return [f for f in raw_facts if isinstance(f, dict)]
    try:
        return list(FA.of(state).all())
    except Exception:
        if isinstance(raw_facts, dict):
            return [f for f in raw_facts.values() if isinstance(f, dict)]
        return []


def _player_knows_fact(fact: dict, player_id: str) -> bool:
    known = fact.get("known_by") or ()
    believed = fact.get("believed_by") or ()
    return player_id in known or player_id in believed


def _iter_relationships(state: dict) -> list[dict]:
    rels = state.get("relationships")
    if isinstance(rels, dict):
        return [e for _k, e in sorted(rels.items()) if isinstance(e, dict)]
    if isinstance(rels, list):
        return [e for e in rels if isinstance(e, dict)]
    return []


def _find_edge(edges: list[dict], src: str, dst: str) -> dict | None:
    for e in edges:
        if e.get("from") == src and e.get("to") == dst:
            return e
    return None


def _iter_grips(state: dict) -> list[dict]:
    raw = state.get("leverage")
    if raw is None:
        raw = state.get("leverages")
    items: list[dict] = []
    if isinstance(raw, dict):
        items = [v for _k, v in sorted(raw.items()) if isinstance(v, dict)]
    elif isinstance(raw, list):
        items = [v for v in raw if isinstance(v, dict)]
    return [lv for lv in items if lv.get("state", "active") == "active"]


def _iter_events(state: dict) -> list[dict]:
    raw = state.get("events")
    if isinstance(raw, dict):
        return [v for _k, v in sorted(raw.items()) if isinstance(v, dict)]
    if isinstance(raw, list):
        return [v for v in raw if isinstance(v, dict)]
    return []


def _warmth_phrase(score: int) -> str:
    if score <= -4:
        return "深怀戒备"
    if score <= -2:
        return "冷淡疏离"
    if score == -1:
        return "暗自提防"
    if score == 0:
        return "不动声色"
    if score <= 2:
        return "略卸心防"
    if score == 3:
        return "暗生默契"
    return "倾心相托"


def _strain_phrase(score: int) -> str:
    if score <= 0:
        return "波澜未显"
    if score == 1:
        return "暗潮微澜"
    if score == 2:
        return "气息微绷"
    if score == 3:
        return "暗流紧绷"
    if score == 4:
        return "弦绷欲断"
    return "一触即发"


def _stage_phrase(stage: str | None) -> str:
    if not stage:
        return "初逢未深"
    return _STAGE_POETIC.get(stage) or ST.STAGE_LABELS.get(stage) or "暗流相交"


def _defense_phrase(char: dict, edge_to_player: dict | None, has_grip_on_char: bool) -> str:
    status = char.get("status") or {}
    grudge = status.get("grudge_level") or char.get("grudge_level") or 0
    if isinstance(grudge, (int, float)) and grudge > 0:
        return "暗藏记恨·伺机反噬"
    intimacy = char.get("intimacy") or {}
    ctrl = intimacy.get("self_control")
    desire = intimacy.get("desire_level")
    warmth = (edge_to_player or {}).get("trust", 0)
    strain = (edge_to_player or {}).get("tension", 0)
    if has_grip_on_char and warmth <= 0:
        return "把柄受制·嘴硬失守"
    if isinstance(ctrl, int) and ctrl >= 4:
        if (isinstance(desire, int) and desire >= 3) or strain >= 3:
            return "外冷自持·暗火压抑"
        return "端方自持·防线森严"
    if isinstance(ctrl, int) and ctrl <= 2 and (strain >= 2 or warmth >= 1):
        return "防线松动·进退失据"
    if strain >= 4:
        return "呼吸交错·弦绷欲断"
    if warmth >= 3:
        return "心防渐卸·默契暗生"
    if warmth <= -2:
        return "冷眼审视·寸步不让"
    return "审时度势·进退留白"


def _turn_cn(turn_no: int) -> str:
    if isinstance(turn_no, int) and 0 <= turn_no < 100:
        return "第%s幕" % CL.cn_number(turn_no)
    return "第 %s 幕" % turn_no


def _location_label(state: dict, world: dict, loc_id: str | None) -> str:
    scene = state.get("scene") or {}
    if loc_id and loc_id == scene.get("location_id"):
        explicit = _clean_display_text(scene.get("location") or scene.get("location_name"))
        if explicit:
            return explicit
    if loc_id and world.get("locations"):
        loc = SS.location(world, loc_id)
        if loc and loc.get("name"):
            return str(loc["name"])
    return _clean_display_text(loc_id, "剧场暗处")


def _compile_single_pass_redactor(pairs: list[tuple[str, str]] | tuple[tuple[str, str], ...]):
    mapping: dict[str, str] = {}
    for src, dst in pairs:
        if src and dst and src != dst and src not in mapping:
            mapping[src] = dst
    if not mapping:
        return None, mapping
    ordered = sorted(mapping, key=lambda k: (-len(k), k))
    pattern = re.compile("|".join(re.escape(k) for k in ordered))
    return pattern, mapping


_LEXICON_RE, _LEXICON_MAP = _compile_single_pass_redactor(_REDACTION_LEXICON)


def _apply_lexicon(text: str) -> str:
    if not text or _LEXICON_RE is None:
        return text
    return _LEXICON_RE.sub(lambda m: _LEXICON_MAP[m.group(0)], text)


def _alias_for_character(char: dict, index: int, is_player: bool = False) -> tuple[str, str]:
    """Return (card_alias, inline_alias) with elegant literary anonymization."""
    if is_player:
        return "局中执棋人（某甲）", "某甲"
    tag = _ORDINAL_ALIASES[index % len(_ORDINAL_ALIASES)]
    role = _clean_display_text(char.get("public_role") or char.get("role"), "")
    # Strip character's own name fragments from role if present
    raw_name = str(char.get("name") or "").strip()
    if raw_name and raw_name in role:
        role = role.replace(raw_name, "").strip("·—- ，、")
    role = _apply_lexicon(role)
    gender = char.get("gender")
    intimacy = char.get("intimacy") or {}
    ctrl = intimacy.get("self_control")
    temper = "清冷" if (isinstance(ctrl, int) and ctrl >= 4) else ("沉敛" if (isinstance(ctrl, int) and ctrl == 3) else "神秘")
    if role and len(role) <= 8:
        short_role = role
    elif gender == "female":
        short_role = "女眷"
    elif gender == "male":
        short_role = "某先生"
    else:
        short_role = "局中客"
    if short_role in ("某先生", "局中客"):
        inline = "%s（%s）" % (short_role, tag) if index >= 1 else short_role
        card = "%s%s·%s" % (temper, short_role, tag)
    else:
        inline = "某%s" % short_role
        card = "%s%s（%s）" % (temper, short_role, tag)
    return card, inline


def _build_name_replacements(actors: list[dict]) -> list[tuple[str, str]]:
    """Build deterministic longest-first name/call/surname+honorific redaction pairs."""
    pairs: dict[str, str] = {}
    suffix_set = frozenset(_HONORIFIC_SUFFIXES)
    for actor in actors:
        inline = actor["inline_alias"]
        full = str(actor.get("name") or "").strip()
        fam = str(actor.get("family") or "").strip()
        giv = str(actor.get("given") or "").strip()
        if full:
            pairs[full] = inline
            for suf in _HONORIFIC_SUFFIXES:
                pairs.setdefault(full + suf, inline)
        call_val = str(actor.get("call") or "").strip()
        if len(call_val) >= 2 and call_val != inline and call_val not in suffix_set:
            pairs.setdefault(call_val, inline)
        title_val = str(actor.get("title") or "").strip()
        if (
            len(title_val) >= 2
            and title_val != inline
            and title_val not in suffix_set
            and ((fam and fam in title_val) or (giv and giv in title_val))
        ):
            pairs.setdefault(title_val, inline)
        if fam:
            for suf in _HONORIFIC_SUFFIXES:
                compound = fam + suf
                if len(compound) >= 2:
                    replacement = ("某" + suf) if len(suf) >= 2 else inline
                    pairs.setdefault(compound, replacement)
        if len(giv) >= 2:
            pairs.setdefault(giv, inline)
    ordered = sorted(pairs.items(), key=lambda item: (-len(item[0]), item[0]))
    return [(src, dst) for src, dst in ordered if src and src != dst]


def _collect_actors(state: dict, world: dict) -> tuple[str, list[dict]]:
    characters = state.get("characters") or {}
    player_id = state.get("player_id") or "player"
    player_raw = characters.get(player_id)
    if not isinstance(player_raw, dict):
        alt_player = state.get("player")
        if isinstance(alt_player, dict):
            player_raw = dict(alt_player, id=player_id)
        else:
            player_raw = {"id": player_id, "name": "执棋人", "public_role": "局中人", "gender": "any"}

    present_set = set((state.get("scene") or {}).get("present") or ())
    actors: list[dict] = []

    p_card_alias, p_inline_alias = _alias_for_character(player_raw, 0, is_player=True)
    actors.append(
        {
            "key": player_id,
            "slot_code": "p0",
            "is_player": True,
            "presence": "self",
            "presence_label": "局中主视角",
            "name": str(player_raw.get("name") or "执棋人"),
            "family": player_raw.get("family") or "",
            "given": player_raw.get("given") or "",
            "call": player_raw.get("call") or "",
            "title": player_raw.get("title") or "",
            "role": _clean_display_text(player_raw.get("public_role") or player_raw.get("role"), "局中当事人"),
            "card_alias": p_card_alias,
            "inline_alias": p_inline_alias,
            "raw": player_raw,
        }
    )

    # Introduced important & supporting cast
    active_cast = []
    for cid, char in characters.items():
        if cid == player_id or not isinstance(char, dict):
            continue
        tier = char.get("tier", "major")
        if tier not in ("major", "supporting"):
            continue
        active_cast.append((cid not in present_set, tier != "major", str(cid), char))
    active_cast.sort(key=lambda item: (item[0], item[1], item[2]))

    npc_idx = 0
    for is_offstage, _is_side, cid, char in active_cast:
        card_alias, inline_alias = _alias_for_character(char, npc_idx, is_player=False)
        npc_idx += 1
        actors.append(
            {
                "key": cid,
                "slot_code": "p%d" % npc_idx,
                "is_player": False,
                "presence": "away" if is_offstage else "here",
                "presence_label": "场外暗动" if is_offstage else "在场交锋",
                "name": str(char.get("name") or "神秘人物"),
                "family": char.get("family") or "",
                "given": char.get("given") or "",
                "call": char.get("call") or "",
                "title": char.get("title") or "",
                "role": _clean_display_text(char.get("public_role") or char.get("role"), "局中人物"),
                "card_alias": card_alias,
                "inline_alias": inline_alias,
                "raw": char,
            }
        )

    # Standby cast previews from world templates (if available)
    standby_map: dict = {}
    if world and isinstance(state.get("seed"), int) and player_id in characters:
        try:
            standby_map = opening.standby_previews(state, world)
        except Exception:
            standby_map = {}
    if not standby_map and isinstance(state.get("standby_cast"), list):
        for item in state["standby_cast"]:
            if isinstance(item, dict) and item.get("id"):
                standby_map[item["id"]] = item

    tpl_lookup = {t["id"]: t for t in (world.get("character_templates") or []) if isinstance(t, dict) and "id" in t}
    for sid, preview in sorted(standby_map.items()):
        if any(a["key"] == sid for a in actors):
            continue
        merged_raw = dict(tpl_lookup.get(sid) or {}, **preview)
        card_alias, inline_alias = _alias_for_character(merged_raw, npc_idx, is_player=False)
        npc_idx += 1
        actors.append(
            {
                "key": sid,
                "slot_code": "p%d" % npc_idx,
                "is_player": False,
                "presence": "await",
                "presence_label": "候场潜伏",
                "name": str(preview.get("name") or "候场人物"),
                "family": preview.get("family") or "",
                "given": preview.get("given") or "",
                "call": preview.get("call") or "",
                "title": preview.get("title") or "",
                "role": _clean_display_text(preview.get("public_role") or preview.get("role"), "待登场人物"),
                "card_alias": card_alias,
                "inline_alias": inline_alias,
                "raw": merged_raw,
            }
        )

    return player_id, actors


def _strip_leading_speaker(text: str, name: str) -> str:
    prefix = name + "："
    if text.startswith(prefix):
        return text[len(prefix) :].strip()
    return text.strip()


def _collect_hidden_and_known_for_actor(
    actor: dict,
    player_id: str,
    facts: list[dict],
    grips: list[dict],
    actor_by_key: dict[str, dict],
) -> tuple[list[str], list[str]]:
    """Return (known_clues, veiled_cards) for a non-player actor."""
    cid = actor["key"]
    raw = actor["raw"]
    name = actor["name"]
    known_clues: list[str] = []
    veiled: list[str] = []
    seen_veiled: set[str] = set()
    seen_known: set[str] = set()

    def add_veiled(label: str, body: str | None) -> None:
        cleaned = _clean_display_text(body)
        if not cleaned or "{" in cleaned or "}" in cleaned:
            return
        cleaned = _strip_leading_speaker(cleaned, name)
        entry = "%s：%s" % (label, cleaned)
        if cleaned not in seen_veiled and cleaned not in seen_known:
            seen_veiled.add(cleaned)
            veiled.append(entry)

    def add_known(body: str | None) -> None:
        cleaned = _clean_display_text(body)
        if not cleaned or "{" in cleaned or "}" in cleaned:
            return
        cleaned = _strip_leading_speaker(cleaned, name)
        if cleaned not in seen_known:
            seen_known.add(cleaned)
            known_clues.append(cleaned)

    # Check facts first so player-discovered secrets appear openly, while unknown ones stay veiled
    known_truths: set[str] = set()
    for fact in facts:
        fk = str(fact.get("key") or "")
        if fact.get("truth") is True and player_id in (fact.get("known_by") or ()):
            known_truths.add(fk)
        vis = fact.get("visibility", "private")
        text = str(fact.get("text") or "").strip()
        if not text:
            continue
        head = fk.split(".", 1)[0]
        touches_actor = head == cid or cid in (fact.get("known_by") or ()) or (name and name in text)
        if not touches_actor:
            continue
        if _player_knows_fact(fact, player_id):
            if vis == "private":
                add_known(text)
        else:
            if fk.startswith(cid + ".intent.") or "真实打算：" in text:
                intent_body = text.split("真实打算：", 1)[-1] if "真实打算：" in text else text
                add_veiled("心口不一真意", intent_body)
            elif fk == cid + ".hidden":
                add_veiled("隐藏底牌", text)
            elif fk == cid + ".exposure":
                add_veiled("致命软肋", text)
            elif vis in ("private", "inner"):
                add_veiled("未宣秘辛", text)

    # Direct card fields (if not already known to player via setup facts)
    identity = raw.get("identity") or {}
    hidden_text = identity.get("hidden_mismatch") or identity.get("hidden")
    if hidden_text and cid + ".hidden" not in known_truths:
        add_veiled("隐藏底牌", hidden_text)

    exposure_text = identity.get("exposure_risk") or identity.get("exposure")
    if exposure_text and cid + ".exposure" not in known_truths:
        add_veiled("暗藏软肋", exposure_text)

    decision = raw.get("decision") or {}
    if decision.get("true_intent"):
        add_veiled("未宣真意", decision.get("true_intent"))
    if decision.get("current_goal"):
        add_veiled("暗地所求", decision.get("current_goal"))
    if decision.get("contrast"):
        add_veiled("表里反差", decision.get("contrast"))

    voices = raw.get("voices") or {}
    if voices.get("inner"):
        add_veiled("心底潜台词", voices.get("inner"))

    # Unrevealed grips touching this actor
    fact_lookup = {f.get("id"): f for f in facts if f.get("id")}
    for grip in grips:
        holder = grip.get("holder")
        subject = grip.get("subject")
        if cid not in (holder, subject):
            continue
        bfid = grip.get("basis_fact_id")
        bfact = fact_lookup.get(bfid) if bfid else None
        basis_txt = _clean_display_text((bfact or {}).get("text") or grip.get("basis") or grip.get("basis_text"))
        player_knows_grip = bool(bfact and _player_knows_fact(bfact, player_id))
        other_id = subject if holder == cid else holder
        other_name = (actor_by_key.get(other_id) or {}).get("name") or "旁人"
        if player_knows_grip:
            if holder == cid and subject == player_id:
                add_known("正捏着你的软肋" + ("（%s）" % basis_txt if basis_txt else ""))
            elif holder == player_id and subject == cid:
                add_known("软肋正握在你手中" + ("（%s）" % basis_txt if basis_txt else ""))
            else:
                add_known("与%s之间存有暗账牵制" % other_name)
        else:
            direction = "暗中拿捏%s" % other_name if holder == cid else "暗中受制于%s" % other_name
            add_veiled("暗流牵制", direction + ("——" + basis_txt if basis_txt else ""))

    if not veiled:
        add_veiled("隐藏底牌", "此人深藏不露，眼下尚未显露破绽")

    return known_clues[:4], veiled[:5]


def _build_svg_graph(
    player_id: str,
    actors: list[dict],
    edges: list[dict],
    grips: list[dict],
    facts: list[dict],
) -> str:
    width, height = 860, 560
    cx, cy = 430.0, 280.0
    actor_by_key = {a["key"]: a for a in actors}
    fact_lookup = {f.get("id"): f for f in facts if f.get("id")}

    coords: dict[str, tuple[float, float]] = {player_id: (cx, cy)}
    others = [a for a in actors if not a["is_player"]]
    count = len(others)
    for idx, actor in enumerate(others):
        angle = -math.pi / 2.0 + (2.0 * math.pi * idx / max(1, count))
        rx = 285.0 if actor["presence"] != "await" else 325.0
        ry = 195.0 if actor["presence"] != "await" else 220.0
        x = cx + rx * math.cos(angle)
        y = cy + ry * math.sin(angle)
        coords[actor["key"]] = (round(x, 1), round(y, 1))

    svg_parts = [
        '<svg class="stage-svg" viewBox="0 0 %d %d" role="img" aria-label="人物暗流与牵制关系图谱">' % (width, height),
        "<defs>",
        '<radialGradient id="stage-glow" cx="50%" cy="50%" r="55%">',
        '<stop offset="0%" stop-color="#d4af6a" stop-opacity="0.16"/>',
        '<stop offset="60%" stop-color="#b83342" stop-opacity="0.06"/>',
        '<stop offset="100%" stop-color="#09080c" stop-opacity="0"/>',
        "</radialGradient>",
        '<marker id="crimson-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">',
        '<path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#cf3f4f"/>',
        "</marker>",
        "</defs>",
        '<rect x="0" y="0" width="%d" height="%d" fill="url(#stage-glow)"/>' % (width, height),
        '<ellipse cx="%.1f" cy="%.1f" rx="290" ry="200" fill="none" stroke="#d4af6a" stroke-opacity="0.12" stroke-dasharray="3 9"/>' % (cx, cy),
        '<ellipse cx="%.1f" cy="%.1f" rx="165" ry="115" fill="none" stroke="#d4af6a" stroke-opacity="0.08"/>' % (cx, cy),
    ]

    # Pairwise surface edges (solid gold/ivory lines)
    seen_pairs: set[tuple[str, str]] = set()
    edge_elements: list[str] = []
    label_elements: list[str] = []

    for actor in others:
        aid = actor["key"]
        pair = tuple(sorted((player_id, aid)))
        seen_pairs.add(pair)
        e_in = _find_edge(edges, aid, player_id)
        e_out = _find_edge(edges, player_id, aid)
        primary = e_in or e_out
        x1, y1 = coords[player_id]
        x2, y2 = coords[aid]
        mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        dx, dy = x2 - x1, y2 - y1
        dist = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / dist, dx / dist

        if primary is not None:
            warmth = primary.get("trust", 0)
            strain = primary.get("tension", 0)
            stage_txt = _stage_phrase(primary.get("stage"))
            stance_txt = "%s · %s" % (_warmth_phrase(warmth), stage_txt)
            stroke = "#d4af6a" if warmth >= 1 else ("#8f9bb3" if warmth < 0 else "#b5a892")
            opacity = "0.78" if actor["presence"] == "here" else "0.48"
            qx, qy = mx + nx * 16.0, my + ny * 16.0
            edge_elements.append(
                '<path class="rel-solid" data-peers="%s %s" d="M %.1f %.1f Q %.1f %.1f %.1f %.1f" fill="none" stroke="%s" stroke-width="1.8" stroke-opacity="%s"/>'
                % (_esc( actors[0]["slot_code"] ), _esc(actor["slot_code"]), x1, y1, qx, qy, x2, y2, stroke, opacity)
            )
            lx, ly = (x1 + 2.0 * qx + x2) / 4.0, (y1 + 2.0 * qy + y2) / 4.0
            pill_w = max(84, len(stance_txt) * 12 + 18)
            label_elements.append(
                '<g class="edge-badge" data-peers="%s %s" transform="translate(%.1f, %.1f)">'
                '<rect x="%.1f" y="-10" width="%d" height="20" rx="10" fill="#121017" stroke="#d4af6a" stroke-opacity="0.35"/>'
                '<text x="0" y="4" text-anchor="middle" fill="#dfd5c3" font-size="11">%s</text>'
                "</g>"
                % (_esc(actors[0]["slot_code"]), _esc(actor["slot_code"]), lx, ly, -pill_w / 2.0, pill_w, _esc(stance_txt))
            )
            if strain >= 2:
                ux, uy = mx - nx * 24.0, my - ny * 24.0
                strain_txt = "暗流：%s" % _strain_phrase(strain)
                edge_elements.append(
                    '<path class="rel-undercurrent" data-peers="%s %s" d="M %.1f %.1f Q %.1f %.1f %.1f %.1f" fill="none" stroke="#cf3f4f" stroke-width="1.5" stroke-dasharray="6 5" stroke-opacity="0.72"/>'
                    % (_esc(actors[0]["slot_code"]), _esc(actor["slot_code"]), x1, y1, ux, uy, x2, y2)
                )
                ulx, uly = (x1 + 2.0 * ux + x2) / 4.0, (y1 + 2.0 * uy + y2) / 4.0
                upill_w = max(78, len(strain_txt) * 11 + 16)
                label_elements.append(
                    '<g class="edge-badge edge-strain" data-peers="%s %s" transform="translate(%.1f, %.1f)">'
                    '<rect x="%.1f" y="-9" width="%d" height="18" rx="9" fill="#1b0f14" stroke="#cf3f4f" stroke-opacity="0.48"/>'
                    '<text x="0" y="3.5" text-anchor="middle" fill="#f0a8b0" font-size="10.5">%s</text>'
                    "</g>"
                    % (_esc(actors[0]["slot_code"]), _esc(actor["slot_code"]), ulx, uly, -upill_w / 2.0, upill_w, _esc(strain_txt))
                )
        else:
            edge_elements.append(
                '<line class="rel-await" data-peers="%s %s" x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#7d7467" stroke-width="1" stroke-dasharray="2 6" stroke-opacity="0.36"/>'
                % (_esc(actors[0]["slot_code"]), _esc(actor["slot_code"]), x1, y1, x2, y2)
            )

    # Lateral edges between non-player characters
    for edge in edges:
        src, dst = edge.get("from"), edge.get("to")
        if not src or not dst or src == player_id or dst == player_id:
            continue
        if src not in coords or dst not in coords:
            continue
        pair = tuple(sorted((src, dst)))
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        x1, y1 = coords[src]
        x2, y2 = coords[dst]
        mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        qx, qy = mx + (cx - mx) * 0.18, my + (cy - my) * 0.18
        s_code = actor_by_key[src]["slot_code"]
        d_code = actor_by_key[dst]["slot_code"]
        lat_txt = "%s·%s" % (_stage_phrase(edge.get("stage")), _warmth_phrase(edge.get("trust", 0)))
        edge_elements.append(
            '<path class="rel-solid rel-lateral" data-peers="%s %s" d="M %.1f %.1f Q %.1f %.1f %.1f %.1f" fill="none" stroke="#c2a36b" stroke-width="1.35" stroke-opacity="0.52"/>'
            % (_esc(s_code), _esc(d_code), x1, y1, qx, qy, x2, y2)
        )
        lx, ly = (x1 + 2.0 * qx + x2) / 4.0, (y1 + 2.0 * qy + y2) / 4.0
        pw = max(76, len(lat_txt) * 11 + 14)
        label_elements.append(
            '<g class="edge-badge" data-peers="%s %s" transform="translate(%.1f, %.1f)">'
            '<rect x="%.1f" y="-9" width="%d" height="18" rx="9" fill="#121017" stroke="#c2a36b" stroke-opacity="0.3"/>'
            '<text x="0" y="3.5" text-anchor="middle" fill="#cbbba0" font-size="10">%s</text>'
            "</g>"
            % (_esc(s_code), _esc(d_code), lx, ly, -pw / 2.0, pw, _esc(lat_txt))
        )

    # Active grip (crimson dashed directional arcs)
    for grip_idx, grip in enumerate(grips):
        holder = grip.get("holder")
        subject = grip.get("subject")
        if holder not in coords or subject not in coords or holder == subject:
            continue
        x1, y1 = coords[holder]
        x2, y2 = coords[subject]
        dx, dy = x2 - x1, y2 - y1
        dist = math.hypot(dx, dy) or 1.0
        ux, uy = dx / dist, dy / dist
        nx, ny = -uy, ux
        # Trim endpoints to stop cleanly at node circle rim
        sx, sy = x1 + ux * 34.0, y1 + uy * 34.0
        ex, ey = x2 - ux * 36.0, y2 - uy * 36.0
        bend = -34.0 - (grip_idx % 2) * 14.0
        qx, qy = (sx + ex) / 2.0 + nx * bend, (sy + ey) / 2.0 + ny * bend
        h_code = actor_by_key[holder]["slot_code"]
        s_code = actor_by_key[subject]["slot_code"]
        bfact = fact_lookup.get(grip.get("basis_fact_id"))
        known_grip = bool(bfact and _player_knows_fact(bfact, player_id))
        grip_label = "暗捏软肋" if known_grip else "暗流未明"
        edge_elements.append(
            '<path class="rel-grip" data-peers="%s %s" d="M %.1f %.1f Q %.1f %.1f %.1f %.1f" fill="none" stroke="#cf3f4f" stroke-width="2.1" stroke-dasharray="8 5" marker-end="url(#crimson-arrow)"/>'
            % (_esc(h_code), _esc(s_code), sx, sy, qx, qy, ex, ey)
        )
        lx, ly = (sx + 2.0 * qx + ex) / 4.0, (sy + 2.0 * qy + ey) / 4.0
        pw = max(72, len(grip_label) * 11 + 16)
        label_elements.append(
            '<g class="edge-badge edge-grip-tag" data-peers="%s %s" transform="translate(%.1f, %.1f)">'
            '<rect x="%.1f" y="-9.5" width="%d" height="19" rx="9.5" fill="#260d13" stroke="#cf3f4f" stroke-opacity="0.8"/>'
            '<text x="0" y="3.5" text-anchor="middle" fill="#ffd6dc" font-size="10.5">%s</text>'
            "</g>"
            % (_esc(h_code), _esc(s_code), lx, ly, -pw / 2.0, pw, _esc(grip_label))
        )

    svg_parts.extend(edge_elements)
    svg_parts.extend(label_elements)

    # Nodes
    for actor in actors:
        nx_pos, ny_pos = coords[actor["key"]]
        code = actor["slot_code"]
        is_p = actor["is_player"]
        pres = actor["presence"]
        r_outer = 34 if is_p else (29 if pres == "here" else 25)
        ring_color = "#e2be78" if is_p else ("#d4af6a" if pres == "here" else ("#9e8f77" if pres == "away" else "#696159"))
        fill_color = "#1e1824" if is_p else ("#16131d" if pres != "await" else "#110f16")
        dash_attr = ' stroke-dasharray="4 3"' if pres == "await" else ""
        svg_parts.append(
            '<g class="actor-node state-%s" data-slot="%s" transform="translate(%.1f, %.1f)" tabindex="0" role="button" aria-label="%s">'
            '<circle r="%d" fill="%s" stroke="%s" stroke-width="%s"%s/>'
            '<circle r="%d" fill="none" stroke="%s" stroke-opacity="0.32" stroke-width="1"/>'
            '<text y="-2" text-anchor="middle" fill="#f5ede0" font-size="%s" font-weight="600" data-orig-name="%s" data-card-alias="%s">%s</text>'
            '<text y="14" text-anchor="middle" fill="#bba98c" font-size="10" data-no-redact="1">%s</text>'
            "</g>"
            % (
                _esc(pres),
                _esc(code),
                nx_pos,
                ny_pos,
                _esc(actor["name"] + " · " + actor["role"]),
                r_outer,
                fill_color,
                ring_color,
                "2.4" if is_p else "1.7",
                dash_attr,
                r_outer + 5,
                ring_color,
                "13" if is_p else "12",
                _esc(actor["name"]),
                _esc(actor["inline_alias"]),
                _esc(actor["name"]),
                _esc(actor["presence_label"]),
            )
        )

    svg_parts.append("</svg>")
    return "\n".join(svg_parts)


def _render_epilogue_plaque(plaque) -> str:
    if not plaque:
        return ""
    heading = "终局定格铭牌"
    lines: list[str] = []
    if isinstance(plaque, str):
        lines.append(plaque)
    elif isinstance(plaque, dict):
        if plaque.get("title"):
            heading = str(plaque["title"])
        for k in ("subtitle", "summary", "verdict", "text"):
            if plaque.get(k):
                lines.append(str(plaque[k]))
        for list_key in ("verdicts", "items", "lines", "characters"):
            seq = plaque.get(list_key)
            if isinstance(seq, list):
                for item in seq:
                    if isinstance(item, str) and item.strip():
                        lines.append(item.strip())
                    elif isinstance(item, dict):
                        nm = item.get("name") or item.get("title") or ""
                        vd = item.get("verdict") or item.get("summary") or item.get("text") or ""
                        combo = ("%s：%s" % (nm, vd)).strip("：")
                        if combo:
                            lines.append(combo)
    elif isinstance(plaque, list):
        for item in plaque:
            if item:
                lines.append(str(item))
    if not lines:
        return ""
    items_html = "".join('<p class="plaque-line">%s</p>' % _esc(line) for line in lines[:6])
    return (
        '<section class="poster-block finale-plaque">'
        '<div class="plaque-crown"><span>终章铭刻</span></div>'
        '<h3 class="plaque-title">%s</h3>'
        "%s"
        "</section>" % (_esc(heading), items_html)
    )


def _collect_milestones_and_chapters(state: dict, world: dict, player_id: str, facts: list[dict]) -> list[tuple[str, str]]:
    """Return [(badge, text), ...] for key fate nodes & chapter chronicles."""
    memory = state.get("memory") or {}
    out: list[tuple[str, str]] = []
    seen: set[str] = set()

    def push(tag: str, text: str | None) -> None:
        cleaned = _clean_display_text(text)
        if not cleaned or cleaned in seen:
            return
        seen.add(cleaned)
        out.append((tag, cleaned))

    prologue = memory.get("prologue") or state.get("prologue")
    if isinstance(prologue, str):
        push("前情长卷", prologue)

    chapters = memory.get("chapters")
    if chapters is None:
        chapters = state.get("chapters")
    if isinstance(chapters, list):
        for idx, ch in enumerate(chapters[-5:], start=1):
            if isinstance(ch, dict):
                ch_no = ch.get("index") or idx
                label = "第%s章" % (CL.cn_number(ch_no) if isinstance(ch_no, int) and 0 < ch_no < 100 else ch_no)
                push(label, ch.get("summary"))
            elif isinstance(ch, str):
                push("章节纪要", ch)

    # Milestone-pinned facts known to player
    for fact in facts:
        if fact.get("milestone") and _player_knows_fact(fact, player_id) and fact.get("visibility") != "inner":
            push("命运烙印", fact.get("text"))

    # Recent micro beats (new engine capability) or recent turn summaries
    micro_beats = memory.get("recent_micro_beats")
    if micro_beats is None:
        micro_beats = state.get("recent_micro_beats")
    if isinstance(micro_beats, list):
        for beat in micro_beats[-5:]:
            if isinstance(beat, dict):
                t_no = beat.get("turn")
                tag = _turn_cn(t_no) if isinstance(t_no, int) else "近幕留痕"
                summary = beat.get("summary") or ""
                shifts = beat.get("state_shifts")
                if isinstance(shifts, list) and shifts:
                    shift_str = "；".join(str(s) for s in shifts[:2] if s)
                    summary = ("%s（%s）" % (summary, shift_str)) if summary else shift_str
                push(tag, summary)

    turns = memory.get("turns")
    if isinstance(turns, list):
        for t in turns[-5:]:
            if isinstance(t, dict):
                t_no = t.get("turn")
                tag = _turn_cn(t_no) if isinstance(t_no, int) else "幕间纪事"
                push(tag, t.get("summary"))

    # Fresh opening fallback (Turn 1 before commits)
    if not out:
        pressure = state.get("pressure")
        if isinstance(pressure, dict) and pressure.get("trigger"):
            push("入局风波", pressure.get("trigger"))
        for fact in facts:
            fk = str(fact.get("key") or "")
            if fk == "combo.meeting" or fk.startswith("tension."):
                if _player_knows_fact(fact, player_id):
                    push("初逢暗涌", fact.get("text"))
        if not out and world.get("premise"):
            push("序幕背景", world.get("premise"))

    return out[:7]


def _collect_quotes(state: dict, actors: list[dict]) -> list[tuple[str, str]]:
    """Return [(quote_text, speaker_hint), ...] for representative dialogue."""
    memory = state.get("memory") or {}
    quotes: list[tuple[str, str]] = []
    seen: set[str] = set()
    labels = speaker_labels(state.get("characters") or {})

    def add_quote(raw_q, speaker: str = "", *, labelled: bool = False) -> None:
        if isinstance(raw_q, dict):
            txt = raw_q.get("text") or raw_q.get("quote") or raw_q.get("line") or ""
            spk = raw_q.get("speaker") or raw_q.get("name") or speaker
        else:
            txt = str(raw_q or "")
            spk = speaker
        original = txt.strip() if labelled else _clean_display_text(txt)
        cleaned = original
        if labelled:
            cleaned = re.split(r"[:：]", cleaned, maxsplit=1)[1].strip()
        if len(cleaned) >= 2 and (cleaned[0], cleaned[-1]) in (("“", "”"), ("「", "」"), ('"', '"'), ("'", "'")):
            cleaned = cleaned[1:-1].strip()
        key = original if labelled else cleaned
        if not cleaned or "{" in original or "}" in original or key in seen:
            return
        seen.add(key)
        quotes.append((cleaned, _clean_display_text(spk)))

    # 1. Character-level iconic_quotes
    for actor in actors:
        if actor["is_player"]:
            continue
        iq = actor["raw"].get("iconic_quotes")
        if isinstance(iq, list):
            for q in iq:
                # An unlabelled line in an older card survives as a scene quote.
                owner = quote_speaker(labels, q)
                if owner == actor["key"]:
                    add_quote(q, actor["name"], labelled=True)
                else:
                    add_quote(q)

    # 2. Top-level or memory-level iconic_quotes
    for container in (state, memory):
        iq_list = container.get("iconic_quotes")
        if isinstance(iq_list, list):
            for q in iq_list:
                add_quote(q)

    # 3. recent_micro_beats quotes
    micro_beats = memory.get("recent_micro_beats") or state.get("recent_micro_beats")
    if isinstance(micro_beats, list):
        for beat in reversed(micro_beats):
            if isinstance(beat, dict):
                for q in beat.get("quotes") or ():
                    add_quote(q)

    # 4. memory.last_quotes & memory.turns quotes
    for q in memory.get("last_quotes") or ():
        add_quote(q)
    for t in reversed(memory.get("turns") or ()):
        if isinstance(t, dict):
            for q in t.get("quotes") or ():
                add_quote(q)

    # 5. Fresh opening fallback: scene responses or onstage surface voices
    if not quotes:
        scene = state.get("scene") or {}
        actor_by_key = {a["key"]: a for a in actors}
        for resp in scene.get("responses") or ():
            if isinstance(resp, dict) and resp.get("note"):
                who = (actor_by_key.get(resp.get("npc_id")) or {}).get("name", "")
                add_quote(resp["note"], who)
        for actor in actors:
            if actor["is_player"] or actor["presence"] == "await":
                continue
            voices = actor["raw"].get("voices") or {}
            if voices.get("surface"):
                add_quote(voices["surface"], actor["name"])
            if len(quotes) >= 3:
                break

    return quotes[:4]


def _collect_open_hooks(state: dict, world: dict, player_id: str) -> list[str]:
    memory = state.get("memory") or {}
    hooks: list[str] = []
    open_act = _clean_display_text(memory.get("open_action"))
    if open_act:
        hooks.append("眼下定格：%s" % open_act)

    clock = state.get("clock") or {"day": 1, "minute": 0}
    now_abs = CL.to_abs(clock)
    events = _iter_events(state)
    visible_events = [
        ev
        for ev in events
        if ev.get("state") == "pending"
        and ev.get("kind") in ("promise", "deadline", "opportunity")
        and player_id in (ev.get("participants") or ())
    ]
    visible_events.sort(key=lambda e: SS.event_order(e, clock))
    for ev in visible_events[:3]:
        due = ev.get("due")
        rem_txt = ""
        # A later act starts on arrival. Its original wording may also quote
        # an earlier estimate. Keep the actual deadline tied to the saved clock.
        timed_pressure = (ev.get("tier") in ("immediate", "near")
                          and (ev.get("dedupe_key") or "").startswith("pressure."))
        if isinstance(due, dict) and "day" in due and "minute" in due:
            diff = CL.to_abs(due) - now_abs
            if diff < 60:
                remaining = "余约 %d 分钟" % max(1, diff)
            elif diff < ST.MINUTES_PER_DAY:
                remaining = "余约 %d 小时" % max(1, round(diff / 60.0))
            else:
                remaining = "余约 %d 天" % max(1, round(diff / float(ST.MINUTES_PER_DAY)))
            if timed_pressure:
                remaining = "%s 到期，%s" % (CL.label(due, world.get("clock_style", "hm")), remaining)
            rem_txt = "（%s）" % remaining
        ev_title = _clean_display_text(ev.get("title"))
        ev_text = _clean_display_text(ev.get("text"))
        if timed_pressure and ev_text and (ev.get("created_turn") or 1) < state.get("turn", 1):
            ev_text = "事发时的消息：“%s”" % ev_text
        if ev_title and ev_text:
            hooks.append("%s%s：%s" % (ev_title, rem_txt, ev_text))
        elif ev_title:
            hooks.append("%s%s" % (ev_title, rem_txt))

    pressure = state.get("pressure")
    if isinstance(pressure, dict) and not open_act:
        if pressure.get("objective"):
            hooks.append("破局所迫：%s" % pressure["objective"])
        if pressure.get("choice"):
            hooks.append("两难抉择：%s" % pressure["choice"])

    if not hooks:
        loc_name = _location_label(state, world, (state.get("scene") or {}).get("location_id"))
        hooks.append("夜色与目光正汇聚于%s，下一步抉择悬而未落。" % loc_name)

    return hooks[:4]


_INLINE_CSS = """
:root {
  --bg-void: #09080c;
  --bg-stage: #121018;
  --bg-card: #17141f;
  --bg-poster: #100d15;
  --gold-bright: #e3c283;
  --gold-main: #cda660;
  --gold-dim: rgba(205, 166, 96, 0.28);
  --crimson-main: #cf3f4f;
  --crimson-soft: rgba(207, 63, 79, 0.24);
  --ink-ivory: #efe7d6;
  --ink-muted: #a99e8e;
  --ink-faint: #756b5e;
  --serif-stack: "Songti SC", "Noto Serif SC", "Source Han Serif SC", "STSong", "SimSun", Georgia, serif;
  --ui-stack: "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", system-ui, sans-serif;
}
* { box-sizing: border-box; }
html, body {
  margin: 0;
  padding: 0;
  background-color: var(--bg-void);
  color: var(--ink-ivory);
  font-family: var(--serif-stack);
  line-height: 1.68;
  -webkit-font-smoothing: antialiased;
}
.theater-shell {
  max-width: 1120px;
  margin: 0 auto;
  padding: 20px 16px 64px;
}
.topbar {
  position: sticky;
  top: 10px;
  z-index: 30;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 16px;
  margin-bottom: 24px;
  background: rgba(18, 16, 24, 0.92);
  border: 1px solid var(--gold-dim);
  border-radius: 12px;
  box-shadow: 0 14px 36px rgba(0, 0, 0, 0.65);
  backdrop-filter: blur(12px);
  font-family: var(--ui-stack);
}
.brand-mark {
  display: flex;
  align-items: baseline;
  gap: 10px;
}
.brand-kicker {
  font-size: 11px;
  letter-spacing: 0.22em;
  color: var(--gold-main);
  border: 1px solid var(--gold-dim);
  padding: 2px 7px;
  border-radius: 999px;
}
.brand-title {
  font-family: var(--serif-stack);
  font-size: 17px;
  font-weight: 700;
  color: var(--ink-ivory);
}
.tab-group, .tool-group {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.ctrl-btn {
  appearance: none;
  border: 1px solid rgba(205, 166, 96, 0.32);
  background: #1a1623;
  color: var(--ink-ivory);
  font-family: var(--ui-stack);
  font-size: 13px;
  padding: 7px 13px;
  border-radius: 8px;
  cursor: pointer;
  transition: border-color 0.18s ease, background-color 0.18s ease, color 0.18s ease, transform 0.12s ease;
}
.ctrl-btn:hover {
  border-color: var(--gold-bright);
  background: #231d2f;
}
.ctrl-btn:active {
  transform: scale(0.98);
}
.ctrl-btn.is-active {
  background: linear-gradient(135deg, #3a2d1b, #241914);
  border-color: var(--gold-bright);
  color: var(--gold-bright);
  font-weight: 600;
}
.ctrl-btn.btn-crimson.is-active {
  background: linear-gradient(135deg, #431620, #251018);
  border-color: #e46473;
  color: #ffc8cf;
}
.ctrl-btn.btn-gold {
  background: linear-gradient(135deg, #c9a159, #9b7332);
  border-color: #ebd099;
  color: #120e09;
  font-weight: 700;
}
.ctrl-btn.btn-gold:hover {
  background: linear-gradient(135deg, #dab46c, #ad8340);
}
.view-pane.is-hidden {
  display: none !important;
}
.view-pane + .view-pane {
  margin-top: 34px;
}
.section-head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 16px;
  padding-bottom: 10px;
  border-bottom: 1px solid rgba(205, 166, 96, 0.2);
}
.section-head h2 {
  margin: 0;
  font-size: 22px;
  letter-spacing: 0.06em;
  color: var(--gold-bright);
}
.section-sub {
  font-size: 13px;
  color: var(--ink-muted);
  font-family: var(--ui-stack);
}
.legend-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
  font-family: var(--ui-stack);
  font-size: 12px;
  color: var(--ink-muted);
  margin-bottom: 14px;
}
.legend-item {
  display: inline-flex;
  align-items: center;
  gap: 7px;
}
.legend-line-solid {
  width: 24px;
  height: 2px;
  background: var(--gold-main);
  display: inline-block;
}
.legend-line-dash {
  width: 24px;
  height: 0;
  border-top: 2px dashed var(--crimson-main);
  display: inline-block;
}
.graph-frame {
  background: radial-gradient(circle at 50% 45%, #191523 0%, #0d0b12 78%);
  border: 1px solid var(--gold-dim);
  border-radius: 14px;
  padding: 12px;
  overflow: hidden;
  box-shadow: inset 0 0 48px rgba(0, 0, 0, 0.7);
}
.stage-svg {
  width: 100%;
  height: auto;
  display: block;
  max-height: 580px;
}
.actor-node {
  cursor: pointer;
  transition: opacity 0.2s ease;
}
.actor-node:hover circle:first-child,
.actor-node.is-focused circle:first-child {
  stroke-width: 3px;
  filter: drop-shadow(0 0 8px rgba(227, 194, 131, 0.55));
}
.graph-dimmed .actor-node:not(.is-focused),
.graph-dimmed .rel-solid:not(.is-focused),
.graph-dimmed .rel-undercurrent:not(.is-focused),
.graph-dimmed .rel-grip:not(.is-focused),
.graph-dimmed .rel-await:not(.is-focused),
.graph-dimmed .edge-badge:not(.is-focused) {
  opacity: 0.22;
}
.dossier-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(310px, 1fr));
  gap: 16px;
  margin-top: 20px;
}
.dossier-card {
  background: linear-gradient(180deg, #181421 0%, #110e18 100%);
  border: 1px solid rgba(205, 166, 96, 0.24);
  border-radius: 12px;
  padding: 16px 18px;
  transition: border-color 0.2s ease, box-shadow 0.2s ease;
}
.dossier-card.is-highlighted {
  border-color: var(--gold-bright);
  box-shadow: 0 0 0 1px rgba(227, 194, 131, 0.35), 0 12px 28px rgba(0, 0, 0, 0.55);
}
.card-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 10px;
  margin-bottom: 8px;
}
.card-name {
  margin: 0;
  font-size: 18px;
  color: var(--ink-ivory);
}
.card-role {
  font-size: 12.5px;
  color: var(--gold-main);
  margin-top: 2px;
}
.presence-pill {
  font-family: var(--ui-stack);
  font-size: 11px;
  padding: 3px 9px;
  border-radius: 999px;
  border: 1px solid var(--gold-dim);
  color: var(--gold-bright);
  white-space: nowrap;
}
.presence-pill.state-await {
  color: var(--ink-muted);
  border-color: rgba(169, 158, 142, 0.25);
}
.qualitative-strip {
  font-size: 13px;
  color: #e6dac6;
  background: rgba(205, 166, 96, 0.08);
  border-left: 2px solid var(--gold-main);
  padding: 7px 10px;
  border-radius: 0 6px 6px 0;
  margin: 10px 0;
}
.surface-meta {
  font-size: 13px;
  color: var(--ink-muted);
  margin: 6px 0;
}
.known-clues {
  margin: 8px 0;
  padding: 8px 10px;
  background: rgba(207, 63, 79, 0.09);
  border-left: 2px solid var(--crimson-main);
  border-radius: 0 6px 6px 0;
  font-size: 12.5px;
  color: #f1cfd4;
}
.known-clues strong {
  color: #ff9aa6;
  font-weight: 600;
}
.veil-card {
  position: relative;
  margin-top: 12px;
  border: 1px dashed rgba(205, 166, 96, 0.32);
  border-radius: 9px;
  padding: 11px 12px;
  background: #100d16;
  cursor: pointer;
  overflow: hidden;
  transition: border-color 0.2s ease;
}
.veil-card:hover {
  border-color: var(--gold-bright);
}
.veil-content {
  font-size: 12.5px;
  color: #dcd1bf;
  transition: filter 0.24s ease, opacity 0.24s ease;
}
.veil-content ul {
  margin: 4px 0 0;
  padding-left: 18px;
}
.veil-content li {
  margin-bottom: 4px;
}
.veil-mask {
  display: none;
  position: absolute;
  inset: 0;
  align-items: center;
  justify-content: center;
  flex-direction: column;
  gap: 4px;
  background: repeating-linear-gradient(
    -45deg,
    rgba(17, 14, 24, 0.86),
    rgba(17, 14, 24, 0.86) 8px,
    rgba(28, 22, 36, 0.9) 8px,
    rgba(28, 22, 36, 0.9) 16px
  );
  backdrop-filter: blur(8px);
  color: var(--gold-bright);
  font-family: var(--ui-stack);
  font-size: 12.5px;
  letter-spacing: 0.08em;
  text-align: center;
  padding: 8px;
}
.veil-sub {
  font-size: 11px;
  color: var(--ink-muted);
  letter-spacing: 0.02em;
}
.fog-enabled .veil-card:not(.is-open) .veil-content {
  filter: blur(8px);
  opacity: 0.24;
  user-select: none;
}
.fog-enabled .veil-card:not(.is-open) .veil-mask {
  display: flex;
}
.veil-open-tip {
  display: block;
  font-family: var(--ui-stack);
  font-size: 11px;
  color: var(--gold-main);
  margin-bottom: 4px;
}
.fog-enabled .veil-card:not(.is-open) .veil-open-tip {
  visibility: hidden;
}

/* View 2: Shareable Vertical Long-Scroll Poster */
.poster-stage {
  display: flex;
  flex-direction: column;
  align-items: center;
}
.poster-toolbar {
  width: 100%;
  max-width: 660px;
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  margin-bottom: 14px;
  font-family: var(--ui-stack);
}
.poster-status {
  font-size: 12.5px;
  color: var(--ink-muted);
}
.poster-sheet {
  width: 100%;
  max-width: 660px;
  background: linear-gradient(180deg, #13101a 0%, #0d0b12 52%, #14101c 100%);
  color: #efe7d6;
  border: 1px solid #cda660;
  border-radius: 6px;
  padding: 28px 26px 24px;
  position: relative;
  box-shadow: 0 24px 60px rgba(0, 0, 0, 0.78);
}
.poster-inner-frame {
  border: 1px solid rgba(205, 166, 96, 0.28);
  padding: 24px 22px 20px;
  position: relative;
}
.poster-header {
  text-align: center;
  padding-bottom: 18px;
  border-bottom: 1px solid rgba(205, 166, 96, 0.3);
}
.poster-overline {
  font-size: 11.5px;
  letter-spacing: 0.28em;
  color: #cda660;
  margin-bottom: 8px;
}
.poster-world-title {
  margin: 0;
  font-size: 28px;
  line-height: 1.28;
  letter-spacing: 0.08em;
  color: #f5ead6;
}
.poster-spacetime {
  margin-top: 8px;
  font-size: 13.5px;
  color: #bfb39f;
}
.poster-Ribbon {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 14px;
  margin-top: 12px;
  font-family: var(--ui-stack);
  font-size: 12px;
  color: #e3c283;
}
.poster-Ribbon span {
  background: rgba(205, 166, 96, 0.1);
  border: 1px solid rgba(205, 166, 96, 0.26);
  padding: 3px 10px;
  border-radius: 999px;
}
.poster-block {
  margin-top: 22px;
}
.block-heading {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 0 0 12px;
  font-size: 15.5px;
  letter-spacing: 0.12em;
  color: #e3c283;
}
.block-heading::after {
  content: "";
  flex: 1;
  height: 1px;
  background: linear-gradient(90deg, rgba(205, 166, 96, 0.42), rgba(205, 166, 96, 0));
}
.finale-plaque {
  background: linear-gradient(135deg, rgba(62, 46, 22, 0.52), rgba(28, 18, 26, 0.75));
  border: 1px solid #d8b36a;
  border-radius: 8px;
  padding: 16px 18px;
  text-align: center;
}
.plaque-crown span {
  font-size: 11px;
  letter-spacing: 0.24em;
  color: #ebd099;
}
.plaque-title {
  margin: 6px 0 8px;
  font-size: 19px;
  color: #fff3db;
}
.plaque-line {
  margin: 6px 0 0;
  font-size: 13.5px;
  color: #e8dcc8;
}
.chronicle-list {
  list-style: none;
  margin: 0;
  padding: 0;
  border-left: 1px solid rgba(205, 166, 96, 0.35);
  margin-left: 7px;
}
.chronicle-item {
  position: relative;
  padding: 0 0 12px 16px;
  font-size: 13.5px;
  color: #e6dccb;
}
.chronicle-item:last-child {
  padding-bottom: 0;
}
.chronicle-item::before {
  content: "";
  position: absolute;
  left: -4.5px;
  top: 7px;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #cda660;
  box-shadow: 0 0 0 3px rgba(205, 166, 96, 0.18);
}
.chronicle-tag {
  display: inline-block;
  font-family: var(--ui-stack);
  font-size: 11px;
  color: #e3c283;
  border: 1px solid rgba(205, 166, 96, 0.32);
  padding: 1px 7px;
  border-radius: 4px;
  margin-right: 7px;
}
.verdict-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.verdict-row {
  background: rgba(255, 255, 255, 0.025);
  border: 1px solid rgba(205, 166, 96, 0.18);
  border-radius: 7px;
  padding: 10px 13px;
}
.verdict-who {
  font-size: 14.5px;
  font-weight: 700;
  color: #f3e8d4;
}
.verdict-role {
  font-size: 12px;
  font-weight: 400;
  color: #cda660;
  margin-left: 6px;
}
.verdict-line {
  margin-top: 4px;
  font-size: 13px;
  color: #cfc4b2;
}
.quote-stack {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.quote-card {
  margin: 0;
  padding: 12px 15px;
  background: linear-gradient(90deg, rgba(207, 63, 79, 0.12), rgba(24, 19, 31, 0.4));
  border-left: 3px solid #cf3f4f;
  border-radius: 0 7px 7px 0;
}
.quote-words {
  font-size: 14.5px;
  color: #f6ede0;
  font-style: normal;
}
.quote-by {
  margin-top: 5px;
  font-size: 12px;
  color: #bfa89a;
  text-align: right;
}
.hook-box {
  background: rgba(205, 166, 96, 0.07);
  border: 1px solid rgba(205, 166, 96, 0.3);
  border-radius: 7px;
  padding: 12px 14px;
}
.hook-line {
  margin: 0;
  font-size: 13.5px;
  color: #efe4cf;
}
.hook-line + .hook-line {
  margin-top: 7px;
  padding-top: 7px;
  border-top: 1px dashed rgba(205, 166, 96, 0.2);
}
.poster-footer {
  margin-top: 24px;
  padding-top: 14px;
  border-top: 1px solid rgba(205, 166, 96, 0.24);
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-family: var(--ui-stack);
  font-size: 11.5px;
  color: #968b7b;
}
.redact-seal {
  display: none;
  color: #ffc8cf;
  border: 1px solid rgba(207, 63, 79, 0.55);
  background: rgba(207, 63, 79, 0.14);
  padding: 2px 8px;
  border-radius: 4px;
}
.redacted-on .redact-seal {
  display: inline-block;
}
@media (max-width: 640px) {
  .theater-shell { padding: 12px 10px 44px; }
  .topbar { position: static; padding: 10px 12px; }
  .poster-sheet { padding: 16px 14px; }
  .poster-inner-frame { padding: 16px 14px; }
  .poster-world-title { font-size: 22px; }
  .dossier-grid { grid-template-columns: 1fr; }
}
"""


_INLINE_JS_TEMPLATE = r"""
(function() {
  "use strict";
  const CFG = __REPORT_CONFIG__;
  const root = document.getElementById("theater-root");
  const viewGraph = document.getElementById("view-graph");
  const viewPoster = document.getElementById("view-poster");
  const tabBtns = document.querySelectorAll("[data-switch-view]");
  const fogBtn = document.getElementById("btn-toggle-fog");
  const redactBtns = document.querySelectorAll("[data-toggle-redact]");
  const exportBtn = document.getElementById("btn-export-png");
  const exportHint = document.getElementById("poster-export-status");

  let activeView = CFG.initialView || "all";
  let fogEnabled = true;
  let redactEnabled = false;

  function applyView(nextView) {
    activeView = nextView;
    root.setAttribute("data-view", nextView);
    if (viewGraph) {
      viewGraph.classList.toggle("is-hidden", nextView === "poster");
    }
    if (viewPoster) {
      viewPoster.classList.toggle("is-hidden", nextView === "graph");
    }
    tabBtns.forEach(function(btn) {
      const target = btn.getAttribute("data-switch-view");
      btn.classList.toggle("is-active", target === nextView);
    });
  }

  tabBtns.forEach(function(btn) {
    btn.addEventListener("click", function() {
      applyView(btn.getAttribute("data-switch-view"));
    });
  });

  function syncFogButton() {
    if (!fogBtn) return;
    root.classList.toggle("fog-enabled", fogEnabled);
    fogBtn.classList.toggle("is-active", fogEnabled);
    fogBtn.textContent = fogEnabled ? "防剧透迷雾：已开启" : "防剧透迷雾：已全翻开";
  }

  if (fogBtn) {
    fogBtn.addEventListener("click", function() {
      fogEnabled = !fogEnabled;
      if (fogEnabled) {
        document.querySelectorAll(".veil-card.is-open").forEach(function(c) {
          c.classList.remove("is-open");
        });
      }
      syncFogButton();
    });
  }

  document.querySelectorAll(".veil-card").forEach(function(card) {
    card.addEventListener("click", function() {
      if (!fogEnabled) return;
      card.classList.toggle("is-open");
    });
  });

  // Interactive SVG node focus -> highlight connected edges & dossier card
  const svgStage = document.querySelector(".stage-svg");
  let focusedSlot = null;
  function focusSlot(slot) {
    if (!svgStage) return;
    if (focusedSlot === slot) {
      focusedSlot = null;
      svgStage.classList.remove("graph-dimmed");
      svgStage.querySelectorAll(".is-focused").forEach(function(el) { el.classList.remove("is-focused"); });
      document.querySelectorAll(".dossier-card.is-highlighted").forEach(function(el) { el.classList.remove("is-highlighted"); });
      return;
    }
    focusedSlot = slot;
    svgStage.classList.add("graph-dimmed");
    svgStage.querySelectorAll(".is-focused").forEach(function(el) { el.classList.remove("is-focused"); });
    const connectedNodes = new Set([slot]);
    svgStage.querySelectorAll("[data-peers]").forEach(function(edgeEl) {
      const peers = (edgeEl.getAttribute("data-peers") || "").split(" ");
      if (peers.indexOf(slot) >= 0) {
        edgeEl.classList.add("is-focused");
        peers.forEach(function(p) { if (p) connectedNodes.add(p); });
      }
    });
    svgStage.querySelectorAll(".actor-node").forEach(function(nodeEl) {
      if (connectedNodes.has(nodeEl.getAttribute("data-slot"))) {
        nodeEl.classList.add("is-focused");
      }
    });
    document.querySelectorAll(".dossier-card").forEach(function(cardEl) {
      const match = cardEl.getAttribute("data-card-slot") === slot;
      cardEl.classList.toggle("is-highlighted", match);
    });
  }

  document.querySelectorAll(".actor-node").forEach(function(nodeEl) {
    nodeEl.addEventListener("click", function() {
      focusSlot(nodeEl.getAttribute("data-slot"));
    });
  });

  // One-click Redaction Mode: pure TextNode replacement (100% XSS-safe & reversible)
  const originalTextMap = new WeakMap();
  const trackedNodes = [];

  function escapeRegExp(s) {
    return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  const allRules = (CFG.namePairs || []).concat(CFG.lexicon || []);
  const ruleMap = Object.create(null);
  const ruleKeys = [];
  for (let i = 0; i < allRules.length; i++) {
    const pair = allRules[i];
    if (pair && pair[0] && pair[1] && pair[0] !== pair[1] && !(pair[0] in ruleMap)) {
      ruleMap[pair[0]] = pair[1];
      ruleKeys.push(pair[0]);
    }
  }
  ruleKeys.sort(function(a, b) {
    return (b.length - a.length) || (a < b ? -1 : (a > b ? 1 : 0));
  });
  const masterRe = ruleKeys.length > 0
    ? new RegExp(ruleKeys.map(escapeRegExp).join("|"), "g")
    : null;

  function redactString(input) {
    if (!input || !masterRe) return input;
    return input.replace(masterRe, function(matched) {
      return ruleMap[matched];
    });
  }

  function collectTextNodes(container) {
    const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT, {
      acceptNode: function(node) {
        if (!node.nodeValue || !node.nodeValue.trim()) return NodeFilter.FILTER_REJECT;
        const parent = node.parentElement;
        if (!parent) return NodeFilter.FILTER_REJECT;
        const tag = parent.tagName ? parent.tagName.toLowerCase() : "";
        if (tag === "script" || tag === "style") return NodeFilter.FILTER_REJECT;
        if (parent.closest && parent.closest("[data-no-redact]")) return NodeFilter.FILTER_REJECT;
        return NodeFilter.FILTER_ACCEPT;
      }
    });
    let current;
    while ((current = walker.nextNode())) {
      if (!originalTextMap.has(current)) {
        originalTextMap.set(current, current.nodeValue);
        trackedNodes.push(current);
      }
    }
  }

  function applyRedaction(enabled) {
    redactEnabled = enabled;
    if (trackedNodes.length === 0) {
      collectTextNodes(root);
    }
    document.querySelectorAll("[data-card-alias]").forEach(function(el) {
      const orig = el.getAttribute("data-orig-name");
      const alias = el.getAttribute("data-card-alias");
      if (orig && alias) {
        el.textContent = enabled ? alias : orig;
      }
    });
    for (let i = 0; i < trackedNodes.length; i++) {
      const node = trackedNodes[i];
      const parent = node.parentElement;
      if (parent && parent.hasAttribute && parent.hasAttribute("data-card-alias")) {
        continue;
      }
      const orig = originalTextMap.get(node);
      if (typeof orig === "string") {
        node.nodeValue = enabled ? redactString(orig) : orig;
      }
    }
    root.classList.toggle("redacted-on", enabled);
    redactBtns.forEach(function(btn) {
      btn.classList.toggle("is-active", enabled);
      btn.textContent = enabled ? "体面打码：已开启（化名/隐喻）" : "一键化名与体面打码";
    });
  }

  redactBtns.forEach(function(btn) {
    btn.addEventListener("click", function() {
      applyRedaction(!redactEnabled);
    });
  });

  // Offline untainted SVG <foreignObject> + UTF-8 Base64 -> High-DPI <canvas> -> toBlob('image/png')
  function utf8ToBase64(str) {
    const bytes = new TextEncoder().encode(str);
    let binary = "";
    const step = 0x8000;
    for (let i = 0; i < bytes.length; i += step) {
      binary += String.fromCharCode.apply(null, bytes.subarray(i, i + step));
    }
    return btoa(binary);
  }

  function triggerBlobDownload(blob, filename) {
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    setTimeout(function() { URL.revokeObjectURL(url); }, 1500);
  }

  function exportPosterPng() {
    const sheet = document.getElementById("poster-sheet");
    const styleEl = document.getElementById("report-inline-css");
    if (!sheet || !styleEl) return;
    if (exportHint) exportHint.textContent = "正在离线渲染高倍率长图……";

    const rect = sheet.getBoundingClientRect();
    const width = Math.max(360, Math.ceil(rect.width || sheet.scrollWidth || 640));
    const height = Math.max(480, Math.ceil(rect.height || sheet.scrollHeight || 960));
    const scale = Math.min(3, Math.max(2, Math.ceil(window.devicePixelRatio || 2)));

    const w3Prefix = ["ht" + "tp:", "", "www.w3.org"].join("/");
    const svgNs = w3Prefix + "/2000/svg";
    const xhtmlNs = w3Prefix + "/1999/xhtml";

    const clone = sheet.cloneNode(true);
    clone.style.margin = "0";
    clone.style.maxWidth = width + "px";
    clone.style.width = width + "px";

    const wrapper = document.createElementNS(xhtmlNs, "div");
    wrapper.setAttribute("xmlns", xhtmlNs);
    if (redactEnabled) {
      wrapper.className = "redacted-on";
    }
    wrapper.style.width = width + "px";
    wrapper.style.height = height + "px";
    wrapper.style.background = "#09080c";

    const embeddedStyle = document.createElementNS(xhtmlNs, "style");
    embeddedStyle.textContent = styleEl.textContent || "";
    wrapper.appendChild(embeddedStyle);
    wrapper.appendChild(clone);

    const serializedBody = new XMLSerializer().serializeToString(wrapper);
    const svgMarkup =
      '<svg xmlns="' + svgNs + '" width="' + width + '" height="' + height + '" viewBox="0 0 ' + width + " " + height + '">' +
      '<foreignObject x="0" y="0" width="100%" height="100%">' +
      serializedBody +
      "</foreignObject></svg>";

    const dataUri = "data:image/svg+xml;base64," + utf8ToBase64(svgMarkup);
    const img = new Image();
    img.onload = function() {
      const canvas = document.createElement("canvas");
      canvas.width = width * scale;
      canvas.height = height * scale;
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = "#09080c";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.scale(scale, scale);
      ctx.drawImage(img, 0, 0, width, height);
      canvas.toBlob(function(blob) {
        if (!blob) {
          if (exportHint) exportHint.textContent = "长图生成失败，请重试。";
          return;
        }
        const suffix = redactEnabled ? "-雅称脱敏版" : "-剧场原版";
        const fname = (CFG.downloadStem || "暗流剧情战报") + suffix + ".png";
        triggerBlobDownload(blob, fname);
        if (exportHint) exportHint.textContent = "已离线生成高清 PNG 长图并触发保存。";
      }, "image/png");
    };
    img.onerror = function() {
      if (exportHint) exportHint.textContent = "浏览器离线画布渲染受阻，请切换现代浏览器重试。";
    };
    img.src = dataUri;
  }

  if (exportBtn) {
    exportBtn.addEventListener("click", exportPosterPng);
  }

  applyView(activeView);
  syncFogButton();
})();
"""


def redact_text(
    text: str,
    state: dict | None = None,
    content: dict | None = None,
    world: dict | None = None,
) -> str:
    """Apply character name anonymization and literary explicit-term redaction."""
    out = str(text or "")
    combined: list[tuple[str, str]] = []
    if isinstance(state, dict):
        world_doc = _resolve_world(state, content=content, world=world)
        _pid, actors = _collect_actors(state, world_doc)
        combined.extend(_build_name_replacements(actors))
    combined.extend(_REDACTION_LEXICON)
    pattern, mapping = _compile_single_pass_redactor(combined)
    if pattern is None:
        return out
    return pattern.sub(lambda m: mapping[m.group(0)], out)


def render_report_html(
    state: dict,
    kind: str = "all",
    title: str | None = None,
    content: dict | None = None,
    world: dict | None = None,
) -> str:
    """Render a self-contained offline dark-gold HTML studio for `state`.

    Parameters:
        state: Session state dict (supports `opening.build` states, live/saved
            states, and optional `epilogue_plaque`, `recent_micro_beats`,
            `iconic_quotes`).
        kind: `"graph"` | `"poster"` | `"all"` (initial focused view; user can
            still switch views at the top bar).
        title: Optional custom document/banner title override.
        content: Optional content snapshot (`{"world": ...}`).
        world: Optional compiled world dict.
    """
    if not isinstance(state, dict):
        raise InvalidReportKindError(
            INVALID_INPUT,
            "报告状态数据应为字典对象",
            [detail("$.state", "状态数据格式无效", None, INVALID_INPUT)],
        )
    if kind not in VALID_KINDS:
        raise InvalidReportKindError(
            INVALID_INPUT,
            "不支持的战报视图类型：%s" % (kind,),
            [detail("$.kind", "视图类型应为 graph、poster 或 all", None, INVALID_INPUT)],
        )

    world_doc = _resolve_world(state, content=content, world=world)
    world_title = _clean_display_text(
        title or world_doc.get("title") or state.get("world_title"),
        "暗流剧场纪事",
    )
    era = _clean_display_text(world_doc.get("era"), "暗夜纪年")
    region = _clean_display_text(world_doc.get("region"), "封闭剧场")
    scene = state.get("scene") or {}
    loc_name = _location_label(state, world_doc, scene.get("location_id"))
    clock = state.get("clock") or {"day": 1, "minute": 0}
    clock_style = world_doc.get("clock_style", "hm") if isinstance(world_doc, dict) else "hm"
    clock_text = CL.label(clock, clock_style) if isinstance(clock, dict) and "day" in clock and "minute" in clock else "第一天 00:00"
    turn_no = state.get("turn") if isinstance(state.get("turn"), int) else 1
    turn_text = "已历%s" % _turn_cn(turn_no)
    mode_label = "高压暗涌局" if state.get("mode") == "pressure" else "日常暗流局"

    player_id, actors = _collect_actors(state, world_doc)
    actor_by_key = {a["key"]: a for a in actors}
    edges = _iter_relationships(state)
    grips = _iter_grips(state)
    facts = label_claims(_iter_facts(state), player_id)
    fact_lookup = {f.get("id"): f for f in facts if f.get("id")}

    svg_markup = _build_svg_graph(player_id, actors, edges, grips, facts)

    # Latest scene responses by character key
    latest_resp: dict[str, dict] = {}
    for resp in scene.get("responses") or ():
        if isinstance(resp, dict) and resp.get("npc_id"):
            latest_resp[resp["npc_id"]] = resp

    # Build Character Dossier Cards (View 1) and Core Cast Verdicts (View 2)
    dossier_cards_html: list[str] = []
    verdict_rows_html: list[str] = []

    for actor in actors:
        cid = actor["key"]
        raw = actor["raw"]
        slot_code = actor["slot_code"]
        if actor["is_player"]:
            status = raw.get("status") or {}
            conds = [str(c.get("text")) for c in (status.get("conditions") or ()) if isinstance(c, dict) and c.get("text")]
            p_mood = _clean_display_text(status.get("mood"))
            p_bits = [b for b in ([p_mood] if p_mood else []) + conds if b]
            p_state_line = "、".join(p_bits) if p_bits else "神色自若，执子入局"
            baseline = _clean_display_text(raw.get("baseline") or raw.get("reputation"), "身处漩涡中心，各方目光皆系于一身。")
            dossier_cards_html.append(
                '<article class="dossier-card" data-card-slot="%s">'
                '<div class="card-top">'
                "<div>"
                '<h3 class="card-name" data-orig-name="%s" data-card-alias="%s">%s</h3>'
                '<div class="card-role">%s</div>'
                "</div>"
                '<span class="presence-pill" data-no-redact="1">%s</span>'
                "</div>"
                '<div class="qualitative-strip">主视角定位：执棋入局｜当场状态：%s</div>'
                '<p class="surface-meta">%s</p>'
                "</article>"
                % (
                    _esc(slot_code),
                    _esc(actor["name"]),
                    _esc(actor["card_alias"]),
                    _esc(actor["name"]),
                    _esc(actor["role"]),
                    _esc(actor["presence_label"]),
                    _esc(p_state_line),
                    _esc(baseline),
                )
            )
            continue

        e_to_p = _find_edge(edges, cid, player_id)
        e_from_p = _find_edge(edges, player_id, cid)
        primary_edge = e_to_p or e_from_p
        has_known_grip_on_char = any(
            g.get("holder") == player_id
            and g.get("subject") == cid
            and bool(fact_lookup.get(g.get("basis_fact_id")) and _player_knows_fact(fact_lookup[g["basis_fact_id"]], player_id))
            for g in grips
        )
        has_known_grip_on_player = any(
            g.get("holder") == cid
            and g.get("subject") == player_id
            and bool(fact_lookup.get(g.get("basis_fact_id")) and _player_knows_fact(fact_lookup[g["basis_fact_id"]], player_id))
            for g in grips
        )
        has_any_grip = any(cid in (g.get("holder"), g.get("subject")) for g in grips)

        if primary_edge is not None:
            warmth_txt = _warmth_phrase(primary_edge.get("trust", 0))
            stage_txt = _stage_phrase(primary_edge.get("stage"))
            strain_txt = _strain_phrase(primary_edge.get("tension", 0))
            stance_part = "%s·%s" % (warmth_txt, stage_txt)
        elif actor["presence"] == "await":
            stance_part = "尚未照面·暗处候场"
            strain_txt = "静候风起"
        else:
            stance_part = "初逢未深·静观其变"
            strain_txt = "波澜未显"

        if has_known_grip_on_char:
            grip_part = "软肋受制于你"
        elif has_known_grip_on_player:
            grip_part = "手握你的把柄"
        elif has_any_grip:
            grip_part = "暗流牵制未明"
        else:
            grip_part = strain_txt

        def_txt = _defense_phrase(raw, primary_edge, has_known_grip_on_char)
        qualitative_line = "表态：%s｜暗流：%s·%s" % (stance_part, grip_part, def_txt)

        status = raw.get("status") or {}
        mood = _clean_display_text(status.get("mood"))
        conds = [str(c.get("text")) for c in (status.get("conditions") or ()) if isinstance(c, dict) and c.get("text")]
        resp_info = latest_resp.get(cid)
        resp_txt = ""
        if resp_info:
            r_label = _RESPONSE_POETIC.get(resp_info.get("response"), "当场回应")
            r_note = _clean_display_text(resp_info.get("note"))
            resp_txt = "%s（%s）" % (r_label, r_note) if r_note else r_label

        surface_bits: list[str] = []
        if mood:
            surface_bits.append("神态：%s" % mood)
        if conds:
            surface_bits.append("迹象：%s" % "、".join(conds))
        if resp_txt:
            surface_bits.append("近态：%s" % resp_txt)
        if not surface_bits:
            loc_txt = _location_label(state, world_doc, status.get("location_id") or raw.get("location_id"))
            surface_bits.append("行踪：%s" % loc_txt)

        known_clues, veiled_items = _collect_hidden_and_known_for_actor(
            actor, player_id, facts, grips, actor_by_key
        )
        known_block = ""
        if known_clues:
            known_block = (
                '<div class="known-clues"><strong>已探知线索：</strong>%s</div>'
                % _esc("；".join(known_clues))
            )

        veiled_lis = "".join("<li>%s</li>" % _esc(item) for item in veiled_items)
        pill_cls = "presence-pill state-await" if actor["presence"] == "await" else "presence-pill"

        dossier_cards_html.append(
            '<article class="dossier-card" data-card-slot="%s">'
            '<div class="card-top">'
            "<div>"
            '<h3 class="card-name" data-orig-name="%s" data-card-alias="%s">%s</h3>'
            '<div class="card-role">%s</div>'
            "</div>"
            '<span class="%s" data-no-redact="1">%s</span>'
            "</div>"
            '<div class="qualitative-strip">%s</div>'
            '<p class="surface-meta">%s</p>'
            "%s"
            '<div class="veil-card" role="button" tabindex="0" aria-label="未揭底牌，点击翻开">'
            '<div class="veil-mask" data-no-redact="1">'
            "<span>未揭底牌（点击翻开）</span>"
            '<span class="veil-sub">防剧透迷雾保护中 · 单击窥探暗面</span>'
            "</div>"
            '<div class="veil-content">'
            '<span class="veil-open-tip" data-no-redact="1">底牌已翻开（再次点击合上）</span>'
            "<ul>%s</ul>"
            "</div>"
            "</div>"
            "</article>"
            % (
                _esc(slot_code),
                _esc(actor["name"]),
                _esc(actor["card_alias"]),
                _esc(actor["name"]),
                _esc(actor["role"]),
                pill_cls,
                _esc(actor["presence_label"]),
                _esc(qualitative_line),
                _esc(" ｜ ".join(surface_bits)),
                known_block,
                veiled_lis,
            )
        )

        # Poster Cast Verdict (only introduced characters, or top standby if solo)
        if actor["presence"] != "await" or len(verdict_rows_html) < 2:
            history_reason = ""
            if primary_edge and isinstance(primary_edge.get("history"), list) and primary_edge["history"]:
                last_h = primary_edge["history"][-1]
                if isinstance(last_h, dict):
                    history_reason = _clean_display_text(last_h.get("reason"))
            verdict_tail = history_reason or ("；".join(surface_bits))
            verdict_rows_html.append(
                '<div class="verdict-row">'
                '<div><span class="verdict-who" data-orig-name="%s" data-card-alias="%s">%s</span>'
                '<span class="verdict-role">· %s</span></div>'
                '<div class="verdict-line">%s。%s</div>'
                "</div>"
                % (
                    _esc(actor["name"]),
                    _esc(actor["card_alias"]),
                    _esc(actor["name"]),
                    _esc(actor["role"]),
                    _esc(qualitative_line),
                    _esc(verdict_tail),
                )
            )

    # Poster sections
    plaque_raw = state.get("epilogue_plaque")
    if plaque_raw is None:
        plaque_raw = (state.get("memory") or {}).get("epilogue_plaque")
    epilogue_html = _render_epilogue_plaque(director.visible_plaque(plaque_raw))

    milestones = _collect_milestones_and_chapters(state, world_doc, player_id, facts)
    chronicle_html = "".join(
        '<li class="chronicle-item"><span class="chronicle-tag" data-no-redact="1">%s</span>%s</li>'
        % (_esc(tag), _esc(txt))
        for tag, txt in milestones
    )

    quotes = _collect_quotes(state, actors)
    quotes_html = "".join(
        '<blockquote class="quote-card">'
        '<div class="quote-words">「%s」</div>'
        "%s"
        "</blockquote>"
        % (
            _esc(q_txt),
            ('<div class="quote-by">—— %s</div>' % _esc(q_spk)) if q_spk else "",
        )
        for q_txt, q_spk in quotes
    )
    if not quotes_html:
        quotes_html = (
            '<blockquote class="quote-card">'
            '<div class="quote-words">「夜色尚浓，真正的试探才刚刚启幕。」</div>'
            "</blockquote>"
        )

    open_hooks = _collect_open_hooks(state, world_doc, player_id)
    hooks_html = "".join('<p class="hook-line">%s</p>' % _esc(h) for h in open_hooks)

    name_pairs = _build_name_replacements(actors)
    download_stem = re.sub(r'[\\/:*?"<>|\s]+', "-", world_title).strip("-") or "暗流剧情战报"
    js_config = {
        "initialView": kind,
        "downloadStem": download_stem[:32],
        "namePairs": [[k, v] for k, v in name_pairs],
        "lexicon": [[k, v] for k, v in _REDACTION_LEXICON],
    }
    js_code = _INLINE_JS_TEMPLATE.replace("__REPORT_CONFIG__", _safe_json_for_script(js_config))

    graph_hidden = " is-hidden" if kind == "poster" else ""
    poster_hidden = " is-hidden" if kind == "graph" else ""

    doc = (
        "<!DOCTYPE html>\n"
        '<html lang="zh-CN">\n'
        "<head>\n"
        '<meta charset="utf-8"/>\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1"/>\n'
        "<title>%s · 暗流剧场纪事</title>\n"
        '<style id="report-inline-css">%s</style>\n'
        "</head>\n"
        "<body>\n"
        '<div id="theater-root" class="theater-shell fog-enabled" data-view="%s">\n'
        '  <header class="topbar">\n'
        '    <div class="brand-mark">\n'
        '      <span class="brand-kicker" data-no-redact="1">离线私藏馆</span>\n'
        '      <span class="brand-title">%s</span>\n'
        "    </div>\n"
        '    <nav class="tab-group" aria-label="视图切换">\n'
        '      <button type="button" class="ctrl-btn%s" data-switch-view="graph" data-no-redact="1">暗流关系图谱</button>\n'
        '      <button type="button" class="ctrl-btn%s" data-switch-view="poster" data-no-redact="1">长图剧情战报</button>\n'
        '      <button type="button" class="ctrl-btn%s" data-switch-view="all" data-no-redact="1">双卷同展</button>\n'
        "    </nav>\n"
        '    <div class="tool-group">\n'
        '      <button type="button" id="btn-toggle-fog" class="ctrl-btn is-active" data-no-redact="1">防剧透迷雾：已开启</button>\n'
        '      <button type="button" class="ctrl-btn btn-crimson" data-toggle-redact="1" data-no-redact="1">一键化名与体面打码</button>\n'
        "    </div>\n"
        "  </header>\n"
        "\n"
        '  <section id="view-graph" class="view-pane%s" aria-label="暗流关系图谱">\n'
        '    <div class="section-head">\n'
        "      <div>\n"
        '        <h2 data-no-redact="1">人物暗流与牵制图谱</h2>\n'
        '        <div class="section-sub">%s · %s · %s（点击节点聚焦关联边，点击毛玻璃封条单独翻开底牌）</div>\n'
        "      </div>\n"
        "    </div>\n"
        '    <div class="legend-bar" data-no-redact="1">\n'
        '      <span class="legend-item"><i class="legend-line-solid"></i>实线：明面关系表态</span>\n'
        '      <span class="legend-item"><i class="legend-line-dash"></i>绯红虚线：把柄拿捏 / 暗流张力</span>\n'
        "    </div>\n"
        '    <div class="graph-frame">\n'
        "%s\n"
        "    </div>\n"
        '    <div class="dossier-grid">\n'
        "%s\n"
        "    </div>\n"
        "  </section>\n"
        "\n"
        '  <section id="view-poster" class="view-pane%s" aria-label="长图剧情战报">\n'
        '    <div class="poster-stage">\n'
        '      <div class="poster-toolbar" data-no-redact="1">\n'
        '        <span id="poster-export-status" class="poster-status">纯本地离线合成 · 零外链不污染画布</span>\n'
        '        <div class="tool-group">\n'
        '          <button type="button" class="ctrl-btn btn-crimson" data-toggle-redact="1">一键化名与体面打码</button>\n'
        '          <button type="button" id="btn-export-png" class="ctrl-btn btn-gold">保存高清长图 (PNG)</button>\n'
        "        </div>\n"
        "      </div>\n"
        '      <article id="poster-sheet" class="poster-sheet">\n'
        '        <div class="poster-inner-frame">\n'
        '          <header class="poster-header">\n'
        '            <div class="poster-overline" data-no-redact="1">暗流剧场 · 命运长卷</div>\n'
        '            <h1 class="poster-world-title">%s</h1>\n'
        '            <div class="poster-spacetime">%s · %s · %s</div>\n'
        '            <div class="poster-Ribbon">\n'
        "              <span>%s</span>\n"
        "              <span>%s</span>\n"
        "              <span>%s</span>\n"
        "            </div>\n"
        "          </header>\n"
        "%s"
        '          <section class="poster-block">\n'
        '            <h3 class="block-heading" data-no-redact="1">关键命运节点与章节纪要</h3>\n'
        '            <ul class="chronicle-list">%s</ul>\n'
        "          </section>\n"
        '          <section class="poster-block">\n'
        '            <h3 class="block-heading" data-no-redact="1">核心人物定格判词</h3>\n'
        '            <div class="verdict-list">%s</div>\n'
        "          </section>\n"
        '          <section class="poster-block">\n'
        '            <h3 class="block-heading" data-no-redact="1">代表性交锋台词</h3>\n'
        '            <div class="quote-stack">%s</div>\n'
        "          </section>\n"
        '          <section class="poster-block">\n'
        '            <h3 class="block-heading" data-no-redact="1">当前未决钩子</h3>\n'
        '            <div class="hook-box">%s</div>\n'
        "          </section>\n"
        '          <footer class="poster-footer" data-no-redact="1">\n'
        "            <span>暗流剧场 · 本地离线私密长图</span>\n"
        '            <span class="redact-seal">雅称与文学隐喻脱敏已启用</span>\n'
        "          </footer>\n"
        "        </div>\n"
        "      </article>\n"
        "    </div>\n"
        "  </section>\n"
        "</div>\n"
        "<script>%s</script>\n"
        "</body>\n"
        "</html>\n"
    ) % (
        _esc(world_title),
        _INLINE_CSS,
        _esc(kind),
        _esc(world_title),
        " is-active" if kind == "graph" else "",
        " is-active" if kind == "poster" else "",
        " is-active" if kind == "all" else "",
        graph_hidden,
        _esc(clock_text),
        _esc(loc_name),
        _esc(turn_text),
        svg_markup,
        "\n".join(dossier_cards_html),
        poster_hidden,
        _esc(world_title),
        _esc(era),
        _esc(region),
        _esc(loc_name),
        _esc(clock_text),
        _esc(turn_text),
        _esc(mode_label),
        epilogue_html,
        chronicle_html,
        "".join(verdict_rows_html),
        quotes_html,
        hooks_html,
        js_code,
    )
    return doc
