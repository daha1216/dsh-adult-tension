"""Audience pool classification, diverse world sampling, and All-Star Remix synthesis.

Pure domain module: zero filesystem I/O (uses ContentStore read interface when passed)
and deterministic RNG via domain.rng. Synthesized packs are guaranteed to pass
worldpack.validate_world(custom=True).
"""

import copy
import re

from ..errors import CONTENT_ERROR, INVALID_INPUT, NO_MATCH, NOT_FOUND, AppError, detail, fail
from . import rng
from . import structure as ST


class _LazyWorldpack:
    def __init__(self):
        self._mod = None

    def __getattr__(self, attr):
        if self._mod is None:
            from . import worldpack as mod

            self._mod = mod
        return getattr(self._mod, attr)


WP = _LazyWorldpack()

AUDIENCES = ("male", "female", "any")
REMIX_MODES = ("same_era", "liminal_mansion")

THEME_CATALOG = (
    {
        "id": "chaebol_workplace",
        "title": "现代豪门与高压职场",
        "summary": "摩天顶层、游艇专机与千亿控股权交割，在上下级博弈与贴身筹码间寸寸越界。",
    },
    {
        "id": "xianmen_cultivation",
        "title": "东方仙门与双修秘境",
        "summary": "云海仙门、寒潭洞府与秘境双修，清冷道心在炉鼎契约与心魔暗涌中破戒失守。",
    },
    {
        "id": "folk_occult",
        "title": "中式民俗与深宅诡事",
        "summary": "深山宗祠、苗疆蛊坛与雨夜古庙，旧俗红烛与封山迷雾里藏着不可外道的禁忌。",
    },
    {
        "id": "taboo_undercurrent",
        "title": "屋檐背德与白日暗流",
        "summary": "深宅回廊、隔墙衣帽间与白日公堂，体面分寸之下涌动着隐秘背德与危险试探。",
    },
    {
        "id": "loop_hypnosis",
        "title": "时间循环与失神催眠",
        "summary": "零点回档列车、沉香催眠室与规则公馆，在记忆错位、深睡失神与法则强制中沉沦。",
    },
    {
        "id": "ancient_court",
        "title": "古风宫闱与朝堂诏狱",
        "summary": "紫禁深宫、诏狱暗室与边塞孤城，凤印密匣与私印交易牵动朝堂生杀与贴身拉扯。",
    },
    {
        "id": "republic_noir",
        "title": "民国乱世与租界风月",
        "summary": "十里洋场、铁甲专列与霞飞路暗房，旗袍暗扣与乱世底片锁住风月和性命。",
    },
    {
        "id": "western_gothic",
        "title": "西幻圣堂与暗夜公国",
        "summary": "哥特圣堂、黑石地牢与夜族公国，禁欲誓言在审判铁枷、血契与魅魔试炼下崩解。",
    },
    {
        "id": "tokyo_onsen",
        "title": "东京银座与神社私汤",
        "summary": "东京町屋、京都古社与封山秘汤，榻榻米薄墙与氤氲水汽里尽是欲拒还迎的暧昧。",
    },
    {
        "id": "scifi_bunker",
        "title": "赛博霓虹与绝境孤舱",
        "summary": "赛博霓虹暗堡、深空检疫站与万米潜舱，离线封控与气密门后只剩赤裸利害。",
    },
    {
        "id": "stage_salon",
        "title": "舞台艺术与私人沙龙",
        "summary": "金色大厅、江南水榭与漫展后台，聚光灯外的一墙之隔正上演失态与私密交易。",
    },
    {
        "id": "velvet_training",
        "title": "花舫俱乐部与调教养成",
        "summary": "秦淮画舫、银座天鹅绒俱乐部与暗室绳结，名册花冠与贴身训诫步步收紧防线。",
    },
)
THEME_IDS = tuple(item["id"] for item in THEME_CATALOG)
THEME_BY_ID = {item["id"]: item for item in THEME_CATALOG}

_CONTEMPORARY_ERA_MARKERS = ("当代", "现代", "198", "199", "200", "千禧", "九十年代", "八十年代")
_XIANMEN_HEAD_MARKERS = (
    "仙尊", "仙门", "仙宗", "仙山", "仙侠", "玄门", "剑宗", "剑仙",
    "合欢宗", "双修", "瑶池", "锁妖塔", "仙阙", "仙坊", "灵气复苏",
)
_SCIFI_HEAD_MARKERS = (
    "近未来", "远未来", "赛博", "末世", "核冬", "灾后", "废土",
    "量子物理", "轨道电梯", "深海万米", "跨海沉管", "极地超算", "强磁实验室",
)
_WESTERN_ERA_MARKERS = (
    "哥特", "教廷", "圣堂", "大圣堂", "修道院", "小修女", "裁判所",
    "古堡", "凡尔赛", "维多利亚", "喀尔巴阡", "巴黎大歌剧院", "巴黎大音乐厅",
    "雪封行宫长皇女", "雪线圣女",
)
_JP_HEAD_MARKERS = (
    "东京", "银座", "京都", "箱根", "伊豆", "横滨", "关东",
    "幕末", "明治", "大正", "昭和", "日本", "平安末期", "秘汤", "风吕屋",
)
_REPUBLIC_HEAD_MARKERS = ("民国", "法租界", "租界", "1928年", "1930年代", "1940年", "1941年", "通商口岸")
_ANCIENT_CN_HEAD_MARKERS = (
    "大明", "明末", "盛唐", "唐末", "开元", "贞观", "天宝", "天启",
    "宣统", "大雍", "紫禁", "长安", "秦淮", "大理寺", "诏狱", "玉门关",
    "怀远坊", "西域大漠", "南疆旧历", "河湾水乡",
)
_CHAEBOL_HEAD_MARKERS = (
    "财阀", "财团", "豪门", "女总裁", "女董事长", "女社长", "理事长", "女会长",
    "女合伙人", "中环投行", "港交所", "私人游艇", "防暴游艇", "公务机", "拍卖行",
    "秋拍", "矿洞里的鉴定师", "马术庄园", "头等舱", "超五星酒店", "港口夜班",
    "报社", "停刊号", "便利店", "三甲", "孤岛疗养院", "老温泉疗养院", "司法鉴定",
    "女刑警", "女警官", "女缉私", "压载舱", "散货轮", "LNG船", "机车改装",
    "万人大礼堂", "藏书楼", "古籍馆", "老图书厅", "千年古书院", "莫高窟",
    "击剑", "武道馆", "网球", "沙排", "花泳", "甜品主厨", "围棋", "跌打医馆",
    "火箭", "风洞", "水坝", "地热田", "矿坑", "露天煤矿", "钻井平台", "加氢塔",
    "悬挂单轨", "专列女上司", "雪国线", "重载蒸汽", "网吧包厢", "公海邮轮",
    "银座地下政商俱乐部", "警视厅", "旧书肆", "睡眠医学中心", "顶楼私人诊所",
)
_CHAEBOL_NEAR_MODERN_ALLOW = frozenset((
    "arms_dealer_heiress_yacht_standoff",
    "forensic_pathologist_autopsy_isolation",
    "frozen_border_river_contraband_hold",
))
_FOLK_BLOB_MARKERS = (
    "冥婚", "红轿", "河神娘娘", "苗疆", "蛊坛", "百蛊", "鬼市", "狐面",
    "灯会小镇", "摸金", "皇陵地宫", "流沙殿", "采参", "苏绣娘", "守陵村",
    "剑巫女", "古刹借宿", "晒画", "文渊藏书楼",
)
_TABOO_HEAD_MARKERS = (
    "继母", "长嫂", "妻妹", "人妻", "主妇", "名门媳", "少夫人", "未亡人",
    "新寡", "俏寡妇", "俏贵妇", "华族妻", "假面蜜月", "俏青梅", "退租夜的室友",
    "老街坊", "经筵屏风", "辩护席裙下", "新闻直播台", "豪门兄弟",
)
_LOOP_HEAD_MARKERS = (
    "催眠", "心理诊所", "心理师", "心理沙龙", "睡眠医学", "深睡监测",
    "零点回档", "回档列车", "定格十二分钟", "timestop", "规则公馆",
    "无限流", "试炼圣所", "欲望回廊", "神经诊所",
)
_ANCIENT_COURT_BLOB_MARKERS = (
    "诏狱", "镇抚使", "大理寺", "提刑", "女仵作", "紫禁", "冷宫", "废后",
    "文华殿", "经筵", "摘星楼", "漏刻女官", "和亲公主", "玉门关", "怀远坊",
    "女刺客", "秦淮", "风雪古刹",
)
_WESTERN_HEAD_MARKERS = (
    "圣堂", "大圣堂", "修道院", "小修女", "审判官", "女审判长", "裁判所",
    "雪线圣女", "堕纹的圣女", "女祭司", "女牧师", "女骑士", "骑士长", "重甲统领",
    "铁骑", "精灵", "魅魔", "魔王", "魔皇女", "魔族", "魔军", "迷宫",
    "深渊九十九层", "冒险者公会", "魔导", "炼金", "占星", "黑曜石庄园",
    "暗夜大公", "血族", "古堡", "恶千金", "公爵千金", "公爵夫人", "凡尔赛",
    "长皇女", "政变雪夜的皇女", "发条马戏", "蒸汽浴场", "浮空战舰", "蒸汽装甲", "弑神",
)
_SCIFI_BUNKER_EXTRA_HEAD = ("通信暗堡", "核发射井", "野战医院", "防线十四号", "极地特快", "联运快车")
_STAGE_SALON_HEAD_MARKERS = (
    "金色大厅", "大提琴", "女指挥", "钢琴千金", "音乐厅", "歌剧院", "首席舞姬",
    "唱诗班", "昆曲", "评弹", "洛神", "点茶", "汉服模特", "梳头师",
    "女影后", "女明星", "女团C位", "电台主持", "女主播", "虚拟主播", "中之人",
    "声优", "Coser", "漫展", "舞见", "女画师", "涂装师", "仙女画师",
    "周边店", "艺术季", "宋画特展", "设计师首秀", "高定车模", "发条马戏",
)
_VELVET_TRAINING_BLOB_MARKERS = (
    "画舫", "花魁", "琵琶女行首", "妈妈桑", "训诫录", "天鹅绒俱乐部", "地下总会",
    "名册除名", "绳艺教室", "三楼暗室的绳结", "女仆咖啡", "递辞呈的女仆长",
    "掌权的冷艳女管家", "蒸汽浴场", "微醺的艺伎", "项圈越权", "镀金手铐",
    "火刑颈圈", "名宠水疗", "暗拍名录",
)

_FEMALE_ORIENTED_MARKERS = (
    "男主",
    "指挥使",
    "督主",
    "厂督",
    "少帅",
    "摄政王",
    "世子",
    "权臣",
    "魔尊",
    "仙尊",
    "审判长",
    "大审判官",
    "典狱长",
    "男保镖",
    "男医生",
    "男导师",
    "执事长",
    "神父",
    "枢机",
)
_FEMALE_ORIENTED_ID_TOKENS = (
    "inquisitor",
    "guard_commander",
    "hound_collar",
    "hound_bodyguard",
    "hypnotist_tables",
    "hypnotist_mentor",
    "warlord",
    "regent",
    "duke",
    "warden_male",
)
_MALE_ORIENTED_MARKERS = (
    "女",
    "千金",
    "夫人",
    "少夫人",
    "长嫂",
    "继母",
    "妻妹",
    "小姨",
    "圣女",
    "巫女",
    "修女",
    "花魁",
    "妈妈桑",
    "魅魔",
    "艺伎",
    "青梅",
    "学姐",
    "师姐",
    "师尊",
    "王妃",
    "皇后",
    "太后",
    "公主",
    "空姐",
    "秘书",
    "店员",
    "总裁",
    "会长",
    "主席",
    "大提琴家",
    "Coser",
)

_SAFE_SURNAMES = [
    "沈", "陆", "顾", "裴", "温", "谢", "周", "林",
    "苏", "贺", "江", "许", "宋", "韩", "秦", "叶",
    "唐", "纪", "程", "孟",
]
_SAFE_GIVEN_F = [
    "清音", "知微", "疏影", "晚吟", "若汐", "南星", "云舒", "明漪",
    "怀瑾", "映雪", "昭华", "凝霜", "静姝", "令仪", "采薇", "慕予",
]
_SAFE_GIVEN_M = [
    "砚舟", "景行", "怀安", "长风", "执玉", "牧野", "沉璧", "惊鸿",
    "修远", "凌霄", "季白", "庭深", "承泽", "闻渡", "叙白", "妄言",
]
_SAFE_GIVEN_N = [
    "既白", "枕流", "观澜", "听松", "栖迟", "扶摇", "折枝", "知白",
    "归舟", "望舒", "逾明", "见微", "澄明", "清晏", "临渊", "酌月",
]
_SAFE_WEST_SURNAMES = [
    "瓦伦丁", "斯特林", "莫里亚", "克劳利", "贝尔蒙", "兰开斯特",
    "林德", "温莎", "霍桑", "阿什福德", "洛林", "海德",
]
_SAFE_WEST_F = [
    "伊芙琳", "塞西莉", "薇奥拉", "艾琳娜", "奥黛丽", "克莱尔",
    "西尔维", "莉莉安", "芙蕾雅", "卡蜜拉",
]
_SAFE_WEST_M = [
    "亚瑟", "埃德蒙", "维克多", "塞巴斯", "尤里安", "雷蒙德",
    "奥古斯", "达米安", "菲利克斯", "卢修斯",
]
_SAFE_WEST_N = [
    "诺亚", "艾伦", "罗宾", "摩根", "伊甸", "雷恩",
    "林恩", "西奥", "瓦伦", "希尔",
]


def _era_bucket(era_text):
    text = era_text or ""
    if any(k in text for k in ("当代", "现代")):
        return "contemporary"
    if any(k in text for k in ("赛博", "近未来", "远未来", "深空", "星际", "太空", "末日", "废土", "核冬", "机械", "蒸汽", "发条", "无限流", "规则公馆")):
        return "scifi"
    if any(k in text for k in ("魔法", "魔导", "深渊", "迷宫", "教廷", "圣战", "精灵", "神代", "神魔", "奇幻", "高魔", "低魔", "结界", "皇历", "哥特", "神权", "试炼塔", "夜族", "血族古堡", "裁判", "欧式暗黑", "母树", "边境要塞")):
        return "fantasy"
    if any(k in text for k in ("民国", "178", "188", "189", "191", "192", "193", "194", "195", "196", "197", "198", "199", "十九世纪", "一八八", "租界", "北洋", "幕末", "明治", "大正", "维多利亚", "近代欧洲", "北境冻土")):
        return "modern_hist"
    if any(k in text for k in ("唐", "宋", "明", "清", "汉", "秦", "大雍", "大梁", "皇朝", "王朝", "贞观", "开元", "天启", "宣统", "长安", "平安", "江户", "古代", "架空旧时", "江湖", "修真", "仙侠", "玄门", "中世纪", "十六世纪")):
        return "ancient"
    return "contemporary"


def _region_bucket(region_text):
    text = (region_text or "").strip()
    for sep in ("：", ":", "·", "，", ",", "的"):
        if sep in text:
            head = text.split(sep, 1)[0].strip()
            if head:
                return head[:8]
    return text[:8] or "unknown"


def infer_world_audience(pack_or_index_entry, store=None):
    """Infer target audience ('male' | 'female' | 'any') from a compiled pack or index entry.

    Mapping convention:
    - Lead template / world explicitly male-lead (female-oriented) -> 'female'
    - Lead template / world explicitly female-lead (male-oriented) -> 'male'
    - Lead template 'any' or neutral ensemble -> 'any'
    """
    if not isinstance(pack_or_index_entry, dict):
        return "any"
    explicit = pack_or_index_entry.get("audience")
    if explicit in AUDIENCES:
        return explicit
    lead_gender = pack_or_index_entry.get("lead_gender")
    if lead_gender == "male":
        return "female"
    if lead_gender == "female":
        return "male"
    if lead_gender == "any":
        return "any"

    templates = pack_or_index_entry.get("character_templates")
    if not isinstance(templates, list) and store is not None:
        wid = pack_or_index_entry.get("id")
        if isinstance(wid, str) and wid:
            try:
                raw = store.world_raw(wid)
                if isinstance(raw, dict):
                    if raw.get("audience") in AUDIENCES:
                        return raw["audience"]
                    templates = raw.get("character_templates")
            except AppError:
                templates = None

    if isinstance(templates, list) and templates:
        first = templates[0]
        if isinstance(first, dict):
            g = first.get("gender")
            if g == "male":
                return "female"
            if g == "female":
                return "male"
            if g == "any":
                return "any"

    wid = str(pack_or_index_entry.get("id") or "")
    title = str(pack_or_index_entry.get("title") or "")
    summary = str(pack_or_index_entry.get("summary") or "")
    lead_clause = summary.split("。", 1)[0]
    if any(tok in wid for tok in _FEMALE_ORIENTED_ID_TOKENS):
        return "female"
    if any(m in title for m in _FEMALE_ORIENTED_MARKERS) and "女" not in title:
        return "female"
    if any(m in title for m in _MALE_ORIENTED_MARKERS):
        return "male"
    if any(m in lead_clause for m in _FEMALE_ORIENTED_MARKERS) and "女" not in lead_clause[:18]:
        return "female"
    if "女" in lead_clause or any(m in lead_clause for m in ("圣女", "巫女", "千金", "少夫人", "长嫂", "继母", "花魁")):
        return "male"
    return "any"


def _theme_hint():
    return "可选题材：" + "、".join("%s（%s）" % (t["id"], t["title"]) for t in THEME_CATALOG)


def validate_theme_id(theme, path="$.theme"):
    """Validate `theme` against `THEME_CATALOG`, raising INVALID_INPUT with full hint on unknown ID."""
    if theme is None:
        return None
    if not isinstance(theme, str) or theme not in THEME_BY_ID:
        raise AppError(
            INVALID_INPUT,
            "未知题材大类：%s" % (theme,),
            [detail(path, "未知题材 ID：%s" % (theme,), _theme_hint(), INVALID_INPUT)],
        )
    return theme


def classify_world_themes(pack_or_entry, store=None):
    """Classify a world pack or index entry into >= 1 theme IDs from `THEME_CATALOG` (0 orphans)."""
    return world_theme_details(pack_or_entry, store)[0]


def world_theme_details(pack_or_entry, store=None):
    """Return (theme IDs, source). An index entry already carries the compiled result."""
    if not isinstance(pack_or_entry, dict):
        return ["chaebol_workplace"], "fallback"
    explicit = pack_or_entry.get("themes")
    if isinstance(explicit, (list, tuple)):
        valid_explicit = [t for t in explicit if t in THEME_BY_ID]
        if valid_explicit:
            return list(dict.fromkeys(valid_explicit)), "explicit"

    entry = pack_or_entry
    if store is not None and not (entry.get("title") or entry.get("summary") or entry.get("premise")):
        wid = entry.get("id")
        if isinstance(wid, str) and wid:
            try:
                raw = store.world_raw(wid)
                if isinstance(raw, dict):
                    entry = raw
            except AppError:
                pass

    wid = str(entry.get("id") or "")
    title = str(entry.get("title") or "")
    era = str(entry.get("era") or "")
    region = str(entry.get("region") or "")
    summary = str(entry.get("summary") or "")
    premise = str(entry.get("premise") or "")
    head = " | ".join((wid, title, era, region))
    blob = " | ".join((wid, title, era, region, summary, premise))
    tags = set(entry.get("content_tags") or ())
    eb = _era_bucket(era)

    is_contemporary_era = any(k in era for k in _CONTEMPORARY_ERA_MARKERS)
    is_xianmen = any(k in head for k in _XIANMEN_HEAD_MARKERS)
    is_scifi_era = (
        (eb == "scifi" and "魔导" not in era and "奇幻" not in era)
        or any(k in head for k in _SCIFI_HEAD_MARKERS)
    )
    is_western_era = (
        not is_contemporary_era
        and not is_xianmen
        and not is_scifi_era
        and (
            (eb == "fantasy" and "东方奇幻" not in era)
            or any(k in (era + " | " + title + " | " + wid) for k in _WESTERN_ERA_MARKERS)
        )
    )
    is_jp = (
        not is_scifi_era
        and not is_western_era
        and any(k in head for k in _JP_HEAD_MARKERS)
    )
    is_republic = (
        not is_contemporary_era
        and not is_scifi_era
        and not is_western_era
        and eb != "fantasy"
        and any(k in head for k in _REPUBLIC_HEAD_MARKERS)
    )
    is_ancient_cn = (
        not is_xianmen
        and not is_jp
        and not is_western_era
        and not is_contemporary_era
        and any(k in head for k in _ANCIENT_CN_HEAD_MARKERS)
    )

    matched = []
    if (
        not is_xianmen
        and not is_ancient_cn
        and not is_republic
        and not is_western_era
        and (not is_scifi_era or wid in _CHAEBOL_NEAR_MODERN_ALLOW)
        and any(k in head for k in _CHAEBOL_HEAD_MARKERS)
    ):
        matched.append("chaebol_workplace")
    if is_xianmen:
        matched.append("xianmen_cultivation")
    if not is_jp and not is_western_era and not is_scifi_era and any(k in blob for k in _FOLK_BLOB_MARKERS):
        matched.append("folk_occult")
    if "infidelity" in tags or any(k in head for k in _TABOO_HEAD_MARKERS):
        matched.append("taboo_undercurrent")
    if any(k in head for k in _LOOP_HEAD_MARKERS):
        matched.append("loop_hypnosis")
    if is_ancient_cn and any(k in blob for k in _ANCIENT_COURT_BLOB_MARKERS):
        matched.append("ancient_court")
    if is_republic:
        matched.append("republic_noir")
    if is_western_era and not any(k in head for k in ("巴黎大歌剧院", "巴黎大音乐厅")):
        matched.append("western_gothic")
    elif (
        not is_xianmen
        and not is_ancient_cn
        and not is_jp
        and not is_republic
        and not is_contemporary_era
        and any(k in head for k in _WESTERN_HEAD_MARKERS)
    ):
        matched.append("western_gothic")
    if is_jp:
        matched.append("tokyo_onsen")
    if (
        (is_scifi_era and not is_xianmen and wid not in _CHAEBOL_NEAR_MODERN_ALLOW)
        or any(k in head for k in _SCIFI_BUNKER_EXTRA_HEAD)
    ):
        matched.append("scifi_bunker")
    if eb != "fantasy" and not is_ancient_cn and any(k in head for k in _STAGE_SALON_HEAD_MARKERS):
        matched.append("stage_salon")
    if any(k in blob for k in _VELVET_TRAINING_BLOB_MARKERS):
        matched.append("velvet_training")

    if matched:
        return matched, "rule"

    # Deterministic fallback for minimal synthetic/custom entries so no world is ever an orphan.
    eb = _era_bucket(era + " " + region)
    if eb == "scifi":
        return ["scifi_bunker"], "fallback"
    if eb == "fantasy":
        return ["western_gothic"], "fallback"
    if eb == "modern_hist":
        return ["republic_noir"], "fallback"
    if eb == "ancient":
        if any(k in (era + region + title) for k in ("仙", "玄", "灵", "道")):
            return ["xianmen_cultivation"], "fallback"
        return ["ancient_court"], "fallback"
    return ["chaebol_workplace"], "fallback"


def _extract_world_items(worlds, store=None):
    if not isinstance(worlds, (list, tuple, set, dict)) and hasattr(worlds, "index") and callable(worlds.index):
        if store is None:
            store = worlds
        idx = worlds.index()
        items = list(idx.get("worlds", [])) if isinstance(idx, dict) else []
    elif isinstance(worlds, dict) and isinstance(worlds.get("worlds"), list):
        items = list(worlds["worlds"])
    else:
        items = list(worlds or [])
    valid = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        if not entry.get("id"):
            continue
        if entry.get("status") not in (None, "released", "draft", "review"):
            continue
        valid.append(entry)
    return valid, store


def filter_world_entries(entries, audience="any", theme=None, store=None, strict_female_first=False):
    """Single source of truth for `theme` + `audience` world pool filtering across all commands.

    Returns a list of `(tier, entry)` pairs:
    - `theme` narrows `entries` first; if no entry matches `theme`, returns `[]`.
    - `audience == 'male'`: keeps `male` (tier 0) + `any` (tier 1), falling back to tier 2 if empty.
    - `audience == 'female'`: keeps `female` (tier 0) + `any` (tier 1), or only tier 0 when
      `strict_female_first=True` and tier-0 worlds exist; falls back to tier 2 if empty.
    - `audience == 'any'`: keeps all entries as tier 0.
    """
    pool = list(entries or ())
    if theme is not None:
        validate_theme_id(theme)
        pool = [e for e in pool if theme in classify_world_themes(e, store=store)]
        if not pool:
            return []
    if audience == "any":
        return [(0, e) for e in pool]
    annotated = [(infer_world_audience(e, store=store), e) for e in pool]
    if audience == "male":
        tiered = [(0 if aud == "male" else 1, e) for aud, e in annotated if aud != "female"]
    elif audience == "female":
        f_only = [(0, e) for aud, e in annotated if aud == "female"]
        a_only = [(1, e) for aud, e in annotated if aud == "any"]
        if strict_female_first and f_only:
            tiered = f_only
        else:
            tiered = f_only + a_only
    else:
        raise AppError(
            INVALID_INPUT,
            "未知受众分池：%r" % (audience,),
            [detail("$.audience", "受众分池无效：%r" % (audience,), "可选：male、female、any", INVALID_INPUT)],
        )
    if not tiered:
        tiered = [(2, e) for _aud, e in annotated]
    return tiered


def sample_themes_for_audience(worlds, audience="any", count=5, exclude_themes=(), seed=None, store=None):
    """Sample up to `count` non-empty theme categories for `audience`, with automatic wrap-around."""
    if audience not in AUDIENCES:
        raise AppError(
            INVALID_INPUT,
            "未知受众分池：%r" % (audience,),
            [detail("$.audience", "受众分池无效：%r" % (audience,), "可选：male、female、any", INVALID_INPUT)],
        )
    valid_items, store = _extract_world_items(worlds, store=store)
    aud_entries = [e for _tier, e in filter_world_entries(valid_items, audience=audience, store=store)]

    world_counts = {t["id"]: 0 for t in THEME_CATALOG}
    for entry in aud_entries:
        for tid in classify_world_themes(entry, store=store):
            if tid in world_counts:
                world_counts[tid] += 1

    non_empty = [t for t in THEME_CATALOG if world_counts[t["id"]] > 0]
    eff_seed = 1 if seed is None else int(seed)
    if count <= 0 or not non_empty:
        return {"themes": [], "can_reroll": False, "wrapped": False, "total_themes": len(non_empty), "seed": eff_seed}

    excluded = set(exclude_themes or ())
    available = [t for t in non_empty if t["id"] not in excluded]
    wrapped = False
    if not available:
        available = list(non_empty)
        wrapped = True

    shuffled = rng.shuffled(eff_seed, "theme.sample", available, audience)
    picked_raw = shuffled[: min(count, len(shuffled))]
    themes_out = [
        {
            "id": t["id"],
            "title": t["title"],
            "summary": t["summary"],
            "world_count": world_counts[t["id"]],
        }
        for t in picked_raw
    ]
    can_reroll = (len(available) - len(themes_out)) > 0
    return {
        "themes": themes_out,
        "can_reroll": can_reroll,
        "wrapped": wrapped,
        "total_themes": len(non_empty),
        "seed": eff_seed,
    }


def sample_worlds_for_audience(
    worlds,
    audience="any",
    count=5,
    exclude_ids=(),
    seed=None,
    store=None,
    theme=None,
    with_meta=False,
):
    """Sample `count` diverse, non-repeating worlds across eras and regions for `audience` (and optional `theme`).

    - `audience == 'male'`: excludes `'female'` (male-lead) packs.
    - `audience == 'female'`: prioritizes `'female'` (male-lead) packs first, then `'any'` packs.
    - `audience == 'any'`: draws across the full pool.
    - When `theme` is provided (or `with_meta=True`), returns a dict with `worlds`, `can_reroll`,
      `wrapped`, and `theme_matched` (never raising NO_MATCH even when a theme has < `count` worlds,
      and automatically wrapping around when `exclude_ids` exhausts the pool).
    """
    if audience not in AUDIENCES:
        raise AppError(
            INVALID_INPUT,
            "未知受众分池：%r" % (audience,),
            [detail("$.audience", "受众分池无效：%r" % (audience,), "可选：male、female、any", INVALID_INPUT)],
        )
    validate_theme_id(theme)
    valid_items, store = _extract_world_items(worlds, store=store)

    def _finish(picked_list, can_reroll_val, wrapped_val, matched_val):
        if theme is not None or with_meta:
            out = {
                "worlds": picked_list,
                "can_reroll": can_reroll_val,
                "wrapped": wrapped_val,
                "theme_matched": matched_val,
            }
            if theme is not None:
                out["theme"] = theme
            return out
        return picked_list

    if count <= 0 or not valid_items:
        return _finish([], False, False, 0)

    aud_pool = filter_world_entries(valid_items, audience=audience, theme=theme, store=store)
    theme_matched = len(aud_pool)
    if not aud_pool:
        return _finish([], False, False, 0)

    excluded = set(exclude_ids or ())
    pool = [(tier, entry) for tier, entry in aud_pool if entry.get("id") not in excluded]
    wrapped = False
    if not pool:
        if theme is not None or with_meta:
            pool = list(aud_pool)
            wrapped = True
        else:
            return []

    eff_seed = 1 if seed is None else seed
    # Sort deterministically by id first so rng.shuffled is independent of input order.
    pool.sort(key=lambda pair: (pair[0], str(pair[1].get("id") or "")))
    tiers = {}
    for tier, entry in pool:
        tiers.setdefault(tier, []).append(entry)

    ordered_candidates = []
    for tier in sorted(tiers):
        rng_extra = (audience, tier, theme) if theme is not None else (audience, tier)
        shuffled_tier = rng.shuffled(eff_seed, "audience.sample", tiers[tier], *rng_extra)
        ordered_candidates.extend((tier, entry) for entry in shuffled_tier)

    picked = []
    used_ids = set()
    used_eras = {}
    used_regions = {}
    last_disaster = False

    target = min(count, len(ordered_candidates))
    while len(picked) < target:
        best_idx = None
        best_cost = None
        for idx, (tier, entry) in enumerate(ordered_candidates):
            wid = entry.get("id")
            if wid in used_ids:
                continue
            era_b = _era_bucket(entry.get("era"))
            reg_b = _region_bucket(entry.get("region"))
            tags = entry.get("content_tags") or []
            is_disaster = "disaster" in tags
            # Lower cost wins: keep tier priority ('female' > 'any' when female audience),
            # then maximize era & region diversity and avoid consecutive disaster packs.
            era_penalty = used_eras.get(era_b, 0) * 4
            reg_penalty = used_regions.get(reg_b, 0) * 3
            disaster_penalty = 2 if (last_disaster and is_disaster) else 0
            cost = (tier * 10, era_penalty + reg_penalty + disaster_penalty, idx)
            if best_cost is None or cost < best_cost:
                best_cost = cost
                best_idx = idx
        if best_idx is None:
            break
        _tier, chosen = ordered_candidates[best_idx]
        wid = chosen.get("id")
        used_ids.add(wid)
        eb = _era_bucket(chosen.get("era"))
        rb = _region_bucket(chosen.get("region"))
        used_eras[eb] = used_eras.get(eb, 0) + 1
        used_regions[rb] = used_regions.get(rb, 0) + 1
        last_disaster = "disaster" in (chosen.get("content_tags") or [])
        picked.append(copy.deepcopy(chosen))

    can_reroll = (len(pool) - len(picked)) > 0
    return _finish(picked, can_reroll, wrapped, theme_matched)


def _matches_query(query, world_pack, tpl):
    q = str(query or "").strip().lower()
    if not q:
        return False
    haystacks = [
        str(world_pack.get("id") or "").lower(),
        str(world_pack.get("title") or "").lower(),
        str(tpl.get("id") or "").lower(),
        str(tpl.get("public_role") or "").lower(),
        str(tpl.get("adult_context") or "").lower(),
        str((tpl.get("voices") or {}).get("surface") or "").lower(),
    ]
    return any(q in h for h in haystacks)


def _template_fits_audience(tpl, audience):
    g = tpl.get("gender", "any")
    if audience == "male":
        return g in ("female", "any")
    if audience == "female":
        return g in ("male", "any")
    return True


def _template_priority(tpl, audience):
    g = tpl.get("gender", "any")
    if audience == "male":
        return 0 if g == "female" else 1 if g == "any" else 2
    if audience == "female":
        return 0 if g == "male" else 1 if g == "any" else 2
    return 0


def _clean_slot_id(raw_id, index, used_ids):
    cleaned = re.sub(r"[^a-z0-9_]", "_", str(raw_id or "").lower()).strip("_") or ("s%d" % (index + 1))
    if cleaned == "player" or cleaned.startswith("rmx_") or cleaned in used_ids or len(cleaned) > 14:
        cleaned = ("s%d_%s" % (index + 1, cleaned))[:14].rstrip("_")
    while cleaned in used_ids or cleaned == "player" or not cleaned:
        cleaned = ("s%d_%d" % (index + 1, len(used_ids)))[:14]
    used_ids.add(cleaned)
    return cleaned


def _rebind_schedule(loc_ids, index):
    n = len(loc_ids)
    a = loc_ids[index % n]
    b = loc_ids[(index + 1) % n]
    c = loc_ids[(index + 2) % n]
    return [
        {"from": 0, "to": 480, "location_id": c},
        {"from": 480, "to": 1080, "location_id": a},
        {"from": 1080, "to": 1439, "location_id": b},
    ]


def _dedupe_template_sentences(tpl, seen_sentences, role_tag):
    """Ensure copied character_templates never collide on >=8-char sentences within one pack."""

    def scrub(node):
        if isinstance(node, str):
            parts = WP.SENTENCE_SPLIT.split(node)
            changed = False
            rebuilt = []
            for seg in parts:
                s = seg.strip()
                if len(s) >= 8 and s in seen_sentences:
                    seg = "%s（%s）" % (s, role_tag)
                    changed = True
                    seen_sentences.add(seg.strip())
                elif len(s) >= 8:
                    seen_sentences.add(s)
                rebuilt.append(seg)
            if changed:
                return "；".join(p for p in rebuilt if p.strip())[:118]
            return node
        if isinstance(node, list):
            return [scrub(x) for x in node]
        if isinstance(node, dict):
            out = {}
            for k, v in node.items():
                if k in ("id", "gender", "age_range", "desire_range", "self_control_range", "schedule", "tags"):
                    out[k] = copy.deepcopy(v)
                else:
                    out[k] = scrub(v)
            return out
        return node

    return scrub(tpl)


def _liminal_locations():
    return [
        {
            "id": "rmx_loc_hall",
            "name": "红丝绒钟摆大厅",
            "detail": "挑高穹顶悬着停摆的黄铜巨钟，长案烛火映亮四壁无门框的鎏金全身镜，水磨石地面凉意沁骨。",
            "privacy": "public",
            "visibility": "二楼回廊与镜厅台阶都能将大厅里的一举一动收进眼底",
            "witnesses": ["rmx_bg_steward", "rmx_bg_chronicler"],
            "exits": ["rmx_loc_gallery", "rmx_loc_salon", "rmx_loc_suite"],
            "affordances": ["当众对质各自来历与底牌", "借烛火核验请柬与契约残页"],
            "pressure_modifiers": {},
            "tags": [],
        },
        {
            "id": "rmx_loc_gallery",
            "name": "雾镜长廊",
            "detail": "两侧雾面落地镜随呼吸泛起水纹，丝绒帷幔半掩壁龛，脚步落在厚毯上悄无声息。",
            "privacy": "semi",
            "visibility": "帷幔遮住半身，但经过长廊拐角的人随时能听见低语",
            "witnesses": ["rmx_bg_bellkeeper"],
            "exits": ["rmx_loc_hall", "rmx_loc_salon"],
            "affordances": ["贴在帷幔死角私下交换条件", "隔着雾镜试探对方失守反应"],
            "pressure_modifiers": {},
            "tags": [],
        },
        {
            "id": "rmx_loc_salon",
            "name": "琥珀酒廊",
            "detail": "深胡桃木吧台陈列着无标玻璃瓶，壁炉余烬微红，深陷的皮质卡座正适合把话逼到死角。",
            "privacy": "semi",
            "visibility": "卡座背光昏暗，唯有端酒进出的侍者会擦桌而过",
            "witnesses": ["rmx_bg_bartender"],
            "exits": ["rmx_loc_hall", "rmx_loc_gallery", "rmx_loc_suite"],
            "affordances": ["斟酒试探对方守口如瓶的隐秘", "在卡座暗处扣住腕口立下私约"],
            "pressure_modifiers": {},
            "tags": [],
        },
        {
            "id": "rmx_loc_suite",
            "name": "暗闩契约内室",
            "detail": "双重黄铜暗闩从内落锁，四柱软榻垂着暗绛纱帐，壁龛铜盘里搁着未干的火漆印章。",
            "privacy": "private",
            "visibility": "暗闩落下后内外隔绝，门外走廊听不见半点声响",
            "witnesses": [],
            "exits": ["rmx_loc_hall", "rmx_loc_salon"],
            "affordances": ["落闩独处拆穿彼此软肋与渴求", "在火漆契书上押下贴身筹码"],
            "pressure_modifiers": {},
            "tags": [],
        },
    ]


def _host_locations(host_pack):
    """Clone and namespace host world locations while preserving connectivity and witness mapping."""
    orig_locs = host_pack.get("locations") or []
    if len(orig_locs) < 2:
        return _liminal_locations(), True
    id_map = {}
    for idx, loc in enumerate(orig_locs[:5]):
        id_map[loc["id"]] = ("rmx_loc_%d" % (idx + 1))
    kept_ids = set(id_map)
    built = []
    seen_sig = set()
    for idx, loc in enumerate(orig_locs[:5]):
        nid = id_map[loc["id"]]
        exits = [id_map[e] for e in loc.get("exits", []) if e in kept_ids and id_map[e] != nid]
        privacy = loc.get("privacy", "public" if idx == 0 else "private")
        visibility = str(loc.get("visibility") or "走廊来往之人偶尔会投来视线")
        affordances = [str(a) for a in (loc.get("affordances") or [])[:3] if str(a).strip()]
        while len(affordances) < 2:
            affordances.append("借场地掩护观察局势（%d）" % (len(affordances) + 1))
        sig = (privacy, visibility, tuple(sorted(affordances)))
        if sig in seen_sig:
            visibility = "%s（%s侧）" % (visibility[:100], loc.get("name", "内区")[:8])
        seen_sig.add((privacy, visibility, tuple(sorted(affordances))))
        built.append(
            {
                "id": nid,
                "name": str(loc.get("name") or ("交汇处%d" % (idx + 1)))[:20],
                "detail": str(loc.get("detail") or "光影交错的幽闭角落，空气里浮动着未散的气息。")[:200],
                "privacy": privacy,
                "visibility": visibility[:120],
                "witnesses": [],
                "exits": exits,
                "affordances": affordances,
                "pressure_modifiers": {},
                "tags": [],
            }
        )
    # Guarantee full bidirectional connectivity + required privacy mix (public & semi/private).
    for idx in range(len(built)):
        nxt = built[(idx + 1) % len(built)]["id"]
        prv = built[(idx - 1) % len(built)]["id"]
        for target in (nxt, prv):
            if target != built[idx]["id"] and target not in built[idx]["exits"]:
                built[idx]["exits"].append(target)
    privs = {b["privacy"] for b in built}
    if "public" not in privs:
        built[0]["privacy"] = "public"
    if not (privs & {"semi", "private"}):
        built[-1]["privacy"] = "private"
    built[0]["witnesses"] = ["rmx_bg_steward", "rmx_bg_chronicler"]
    if len(built) > 1:
        built[1]["witnesses"] = ["rmx_bg_bellkeeper"]
    if len(built) > 2:
        built[2]["witnesses"] = ["rmx_bg_bartender"]
    return built, False


def _build_relations(slots, combo_index, seed):
    """Build complete C(k+1, 2) pairwise relations for ['player'] + slots with distinct <=40-char reasons."""
    relations = []
    player_presets = [
        ("testing", {"trust": -1, "tension": 3}, {"trust": -2, "tension": 4}, "旧账与眼下利害交织，谁都不肯先松口示弱"),
        ("flirting", {"trust": 1, "tension": 3}, {"trust": 0, "tension": 3}, "表面客套寒暄，目光交错时早把试探压进呼吸里"),
        ("acquainted", {"trust": 0, "tension": 2}, {"trust": -1, "tension": 3}, "各执半截底牌同处一室，既要借力又处处提防"),
        ("familiar", {"trust": 1, "tension": 2}, {"trust": 1, "tension": 3}, "深知彼此脾性与软肋，人前寻常私下暗流难平"),
        ("testing", {"trust": -2, "tension": 4}, {"trust": -1, "tension": 4}, "忌惮对方掌中印信底牌，递茶时指节都绷得发紧"),
        ("flirting", {"trust": 0, "tension": 4}, {"trust": 0, "tension": 3}, "借故贴近试探口风，偏要在危险边缘争一口上风"),
        ("acquainted", {"trust": -1, "tension": 3}, {"trust": 0, "tension": 3}, "偏廊撞破彼此算计，只差一层窗户纸未捅破"),
        ("familiar", {"trust": 0, "tension": 3}, {"trust": -1, "tension": 4}, "记挂那桩未清私约，同席时视线总往这边落"),
    ]
    npc_presets = [
        ("testing", {"trust": -2, "tension": 4}, {"trust": -2, "tension": 4}, "立场相悖又撞破体面裂隙，寒暄里全是锋芒"),
        ("acquainted", {"trust": -1, "tension": 3}, {"trust": -1, "tension": 3}, "同时盯上局中筹码，明里维持风度暗里不让"),
        ("familiar", {"trust": 0, "tension": 3}, {"trust": -1, "tension": 4}, "旧识重逢却各为其主，谁也不肯当众露怯"),
        ("stranger", {"trust": -1, "tension": 2}, {"trust": -1, "tension": 2}, "初次同席便看穿并非善茬，言语间互探深浅"),
        ("flirting", {"trust": 0, "tension": 3}, {"trust": 0, "tension": 3}, "言语机锋暗藏拉扯，谁先失态谁便落下风"),
        ("testing", {"trust": -2, "tension": 3}, {"trust": -1, "tension": 4}, "各捏着对方忌惮的风声，视线一碰火药味暗生"),
    ]
    combo_tags = ("主席交锋", "上风博弈", "闭门独对", "偏廊私盟")
    ctag = combo_tags[combo_index % len(combo_tags)]
    for idx, slot in enumerate(slots):
        stage, ab, ba, base_reason = player_presets[(combo_index * 3 + idx + seed) % len(player_presets)]
        relations.append(
            {
                "a": "player",
                "b": slot,
                "stage": stage,
                "a_to_b": dict(ab),
                "b_to_a": dict(ba),
                "reason": "%s·第%d席：%s" % (ctag, idx + 1, base_reason),
            }
        )
    pair_idx = 0
    for i in range(len(slots)):
        for j in range(i + 1, len(slots)):
            stage, ab, ba, base_reason = npc_presets[(combo_index * 2 + pair_idx + seed) % len(npc_presets)]
            relations.append(
                {
                    "a": slots[i],
                    "b": slots[j],
                    "stage": stage,
                    "a_to_b": dict(ab),
                    "b_to_a": dict(ba),
                    "reason": "%s·对席%d：%s" % (ctag, pair_idx + 1, base_reason),
                }
            )
            pair_idx += 1
    return relations


def _collect_safe_names(source_packs, body_texts):
    joined = "\n".join(body_texts)
    is_western = bool(source_packs) and ((source_packs[0].get("name_pools") or {}).get("order") == "given_first")
    max_len = 8 if is_western else 4
    max_surname_len = 8 if is_western else 2

    def ok_token(g, limit):
        if not isinstance(g, str) or not (1 <= len(g) <= limit) or "·" in g:
            return False
        if len(g) >= 2 and g in joined:
            return False
        return True

    base_surnames = _SAFE_WEST_SURNAMES if is_western else _SAFE_SURNAMES
    base_f = _SAFE_WEST_F if is_western else _SAFE_GIVEN_F
    base_m = _SAFE_WEST_M if is_western else _SAFE_GIVEN_M
    base_n = _SAFE_WEST_N if is_western else _SAFE_GIVEN_N
    matching_packs = [
        p
        for p in source_packs
        if (((p.get("name_pools") or {}).get("order") == "given_first") == is_western)
    ]

    family = []
    for p in matching_packs:
        for s in (p.get("name_pools") or {}).get("family", []):
            if ok_token(s, max_surname_len) and s not in family and len(family) < 24:
                family.append(s)
    for s in base_surnames:
        if ok_token(s, max_surname_len) and s not in family and len(family) < 24:
            family.append(s)

    seen_given = set()
    gf, gm, gn = [], [], []
    for p in matching_packs:
        pools = p.get("name_pools") or {}
        for key, target in (("given_female", gf), ("given_male", gm), ("given_neutral", gn)):
            for g in pools.get(key, []):
                if len(target) >= 16:
                    break
                if g not in seen_given and ok_token(g, max_len):
                    seen_given.add(g)
                    target.append(g)
    for src, target in ((base_f, gf), (base_m, gm), (base_n, gn)):
        for g in src:
            if len(target) >= 16:
                break
            if g not in seen_given and ok_token(g, max_len):
                seen_given.add(g)
                target.append(g)

    if is_western:
        return {
            "family": family[:24],
            "given_female": gf[:16],
            "given_male": gm[:16],
            "given_neutral": gn[:16],
            "nickname_patterns": [{"pattern": "{given}", "gender": "any"}],
            "order": "given_first",
        }
    return {
        "family": family[:24],
        "given_female": gf[:16],
        "given_male": gm[:16],
        "given_neutral": gn[:16],
        "nickname_patterns": [
            {"pattern": "小{family}", "gender": "any"},
            {"pattern": "阿{given_last}", "gender": "any"},
        ],
        "order": "family_first",
    }


def _exact_characters(store, world_ids, queries):
    """Find exact roles and template IDs before any substring search. Only
    inspect eligible sources here. Selected packs still go through world()."""
    hits = {q: set() for q in queries if q}
    if not hits:
        return hits
    for wid in world_ids:
        raw = store.world_raw(wid)
        try:
            for tpl in raw["character_templates"]:
                for value in (tpl["public_role"], tpl["id"]):
                    key = value.strip().lower()
                    if key in hits:
                        hits[key].add((wid, tpl["id"]))
        except (KeyError, TypeError, AttributeError):
            # Let the content validator supply the file and field paths.
            store.world(wid)
            raise
    return hits


def _remix_exclusion_error(reason, conflicts=()):
    hint = "请调整点名或排除条件" if conflicts else "请调整排除条件或混搭模式"
    problems = [detail("$.excludes.content_tags", reason, hint, NO_MATCH), *conflicts]
    return AppError(NO_MATCH, reason, problems, relax=[hint])


def _refill_remix(requested, entries, get_pack, needed, audience, mode_type, excluded):
    """Retry only the random slots, using the original seeded audience order."""
    pinned = {pack["id"] for pack, _ in requested}
    same_era = mode_type == "same_era"
    anchor = _era_bucket(requested[0][0]["era"]) if same_era and requested else None
    groups = {}
    for entry in entries:
        if entry["id"] in pinned or excluded.intersection(entry.get("content_tags", ())):
            continue
        if audience != "any" and entry.get("audience") not in (audience, "any", None):
            continue
        era = _era_bucket(entry["era"]) if same_era else None
        if anchor is None or era == anchor:
            groups.setdefault(era, []).append(entry["id"])

    # Without a pinned host, take the first era that can supply the entire cast.
    # Never relax the era or borrow from outside the original pool on a retry.
    for group in groups.values():
        if len(group) + len(requested) < needed:
            continue
        pairs = list(requested)
        for wid in group:
            pack = get_pack(wid)
            if excluded.intersection(pack["content_tags"]):
                continue
            templates = pack["character_templates"]
            options = [t for t in templates if _template_fits_audience(t, audience) and not excluded.intersection(t["tags"])]
            if not options:
                continue
            tpl = min(options, key=lambda t: (_template_priority(t, audience), t != templates[0]))
            pairs.append((pack, tpl))
            if len(pairs) == needed:
                return pairs

    scope = "当前受众和年代范围内" if same_era else "当前受众范围内"
    raise _remix_exclusion_error("排除 %s 后，%s没有足够的不同世界补齐混搭阵容（含候补）" % ("、".join(sorted(excluded)), scope))


def build_remix_world(store, *args, **kwargs):
    """Build just the world pack for callers that do not plan an opening."""
    return prepare_remix(store, *args, **kwargs)[0]


def prepare_remix(store, mode_type="same_era", audience="male", world_ids=(), character_queries=(), count=3, seed=1,
                  include_drafts=False, excluded_tags=()):
    """Return a validated world and the requested slots for this opening only.

    Parameters:
    - `store`: ContentStore (providing `index()`, `world_raw(id)` / `world(id)`, `tags()`).
    - `mode_type`: `'same_era'` (seamless same-era social circle crossover) or
      `'liminal_mansion'` (cross-era midnight desire mansion crossover).
    - `audience`: `'male'` | `'female'` | `'any'`.
    - `world_ids`: optional explicit source world IDs.
    - `character_queries`: optional search terms matching world title/id or character role/id.
    - `count`: number of headline crossover leads (`2..4`). When `count == 2`, a 3rd standby
      template is bundled so `CUSTOM_MINIMUMS["character_templates"] == 3` is met while the
      headline Shura-jang combo opens with the exact 2 requested leads.
    - `seed`: deterministic integer seed.
    - `include_drafts`: allow unreleased sources for development playtests.
    - `excluded_tags`: opening exclusions for source worlds and all selected cards, including standby.
    """
    if mode_type not in REMIX_MODES:
        raise AppError(
            INVALID_INPUT,
            "不支持的混搭模式：%r" % (mode_type,),
            [detail("$.mode_type", "混搭模式无效：%r" % (mode_type,), "可选：same_era、liminal_mansion", INVALID_INPUT)],
        )
    if audience not in AUDIENCES:
        raise AppError(
            INVALID_INPUT,
            "未知受众分池：%r" % (audience,),
            [detail("$.audience", "受众分池无效：%r" % (audience,), "可选：male、female、any", INVALID_INPUT)],
        )
    if not isinstance(count, int) or isinstance(count, bool) or not (2 <= count <= 4):
        raise AppError(
            INVALID_INPUT,
            "混搭人数须在 2 到 4 之间，收到：%r" % (count,),
            [detail("$.count", "人数超出范围", "传入 2、3 或 4", INVALID_INPUT)],
        )

    eff_seed = 1 if seed is None else int(seed)
    idx_doc = store.index()
    all_entries = list(idx_doc.get("worlds", [])) if isinstance(idx_doc, dict) else []
    if not include_drafts:
        all_entries = [e for e in all_entries if e.get("status") == "released"]
    by_id = {e["id"]: e for e in all_entries if isinstance(e, dict) and e.get("id")}
    if not by_id:
        raise AppError(CONTENT_ERROR, "世界索引为空，无法合成混搭世界", [])

    tags_doc = store.tags() if hasattr(store, "tags") else {"tags": []}
    allowed_tags = {
        t["id"]
        for t in (tags_doc.get("tags") or [])
        if isinstance(t, dict) and isinstance(t.get("id"), str) and t["id"] != "custom"
    }

    loaded_packs = {}

    def get_pack(wid):
        if wid not in loaded_packs:
            loaded_packs[wid] = store.world(wid)
        return loaded_packs[wid]

    # 1. Resolve candidate worlds & character templates from explicit queries / world_ids / audience pool
    chosen_pairs = []  # list of (world_pack, template_dict)
    used_tpl_keys = set()  # (world_id, tpl_id)
    used_world_ids = set()

    problems = []
    excluded = set(excluded_tags)
    explicit_wids = []
    for i, wid in enumerate(world_ids or ()):
        if wid not in by_id:
            reason = "世界尚未发布" if any(e["id"] == wid for e in idx_doc["worlds"]) else "找不到世界"
            problems.append(detail("$.remix.world_ids[%d]" % i, "%s：%s" % (reason, wid), "请从 list-worlds 选择可用世界", NOT_FOUND))
        else:
            explicit_wids.append(wid)
    queries = [q.strip().lower() for q in (character_queries or ())]
    exact = _exact_characters(store, by_id, queries)
    reserved = {next(iter(keys)) for keys in exact.values() if len(keys) == 1}

    # Search order for queries: explicit worlds first, then audience-filtered index order
    sampled_pool = sample_worlds_for_audience(
        all_entries,
        audience=audience,
        count=min(len(all_entries), 40),
        seed=eff_seed,
        store=store,
    )
    search_wids = list(dict.fromkeys(explicit_wids + [e["id"] for e in sampled_pool] + sorted(by_id)))

    anchor_era = None
    for i, q in enumerate(queries):
        path = "$.remix.character_queries[%d]" % i
        if not q or q in queries[:i]:
            problems.append(detail(path, "点名重复" if q else "点名不能为空", "请填写不同的角色或身份关键词", INVALID_INPUT))
            continue
        # An explicit identity outranks era and fuzzy matches.
        exact_worlds = {wid for wid, _ in exact[q]}
        candidates = [w for w in search_wids if not exact_worlds or w in exact_worlds]
        if mode_type == "same_era" and anchor_era is not None:
            candidates.sort(key=lambda w: _era_bucket(by_id[w].get("era")) != anchor_era)
        for wid in candidates:
            pack = get_pack(wid)
            cands = []
            for tpl in pack["character_templates"]:
                key = (wid, tpl["id"])
                if key in used_tpl_keys:
                    continue
                # A keyword or a template ID shared across worlds must
                # leave another request's sole exact match available.
                if key in reserved and len(exact[q]) != 1:
                    continue
                if exact[q]:
                    if key not in exact[q]:
                        continue
                elif not _matches_query(q, pack, tpl):
                    continue
                cands.append(tpl)
            if cands:
                tpl = min(cands, key=lambda t: (_template_priority(t, audience), t["id"]))
                chosen_pairs.append((pack, tpl))
                used_tpl_keys.add((wid, tpl["id"]))
                used_world_ids.add(wid)
                if anchor_era is None:
                    anchor_era = _era_bucket(pack.get("era"))
                break
        else:
            if exact[q]:
                problems.append(detail(path, "多项点名指向同一角色", "请只保留其中一项", INVALID_INPUT))
            else:
                problems.append(detail(path, "没有匹配“%s”的可用角色" % character_queries[i], "请更换角色或身份关键词", NOT_FOUND))

    for wid in explicit_wids:
        if wid in used_world_ids:
            continue
        pack = get_pack(wid)
        if anchor_era is None:
            anchor_era = _era_bucket(pack.get("era"))
        templates = pack["character_templates"]
        cands = [tpl for tpl in templates if _template_fits_audience(tpl, audience)] or templates
        # Only the source was requested. A different eligible card in this
        # world is allowed, but a character resolved above must stay fixed.
        if excluded:
            cands = [t for t in cands if not excluded.intersection(t["tags"])] or cands
        tpl = min(cands, key=lambda t: (_template_priority(t, audience), t != templates[0]))
        chosen_pairs.append((pack, tpl))
        used_tpl_keys.add((wid, tpl["id"]))
        used_world_ids.add(wid)

    requested_count = len(chosen_pairs)
    if requested_count > count:
        problems.append(detail("$.remix.count", "点名需要 %d 个名额，当前人数为 %d" % (requested_count, count),
                               "请减少点名或将人数调至足够的范围（最多 4 人）", INVALID_INPUT))
    if problems:
        fail(problems)

    if excluded:
        conflicts = []
        for i, (pack, tpl) in enumerate(chosen_pairs):
            hits = excluded.intersection(pack["content_tags"] + tpl["tags"])
            if not hits:
                continue
            if i < len(queries):
                path = "$.remix.character_queries[%d]" % i
                target = "点名角色“%s”" % tpl["public_role"]
            else:
                path = "$.remix.world_ids[%d]" % explicit_wids.index(pack["id"])
                target = "指定世界《%s》或其可用角色" % pack["title"]
            reason = "%s与排除标签 %s 冲突" % (target, "、".join(sorted(hits)))
            conflicts.append(detail(path, reason, "请调整该项点名或排除条件", NO_MATCH))
        if conflicts:
            raise _remix_exclusion_error("。".join(p["reason"] for p in conflicts), conflicts)
        if "intimate" in excluded and (not allowed_tags or "intimate" in allowed_tags):
            raise _remix_exclusion_error("混搭世界固定包含被排除的标签 intimate")

    needed_templates = max(3, count)
    # Fill remaining slots from diverse worlds (same macro-era for same_era, cross-era for liminal_mansion)
    fill_entries = sample_worlds_for_audience(
        all_entries,
        audience=audience,
        count=len(all_entries),
        seed=eff_seed + 17,
        store=store,
    )
    if not fill_entries:
        fill_entries = [by_id[k] for k in sorted(by_id)]

    if anchor_era is None and fill_entries:
        anchor_era = _era_bucket(fill_entries[0].get("era"))

    for strict_era in ([True, False] if mode_type == "same_era" else [False]):
        if len(chosen_pairs) >= needed_templates:
            break
        for entry in fill_entries:
            if len(chosen_pairs) >= needed_templates:
                break
            wid = entry["id"]
            if wid in used_world_ids and len(by_id) >= needed_templates:
                continue
            if strict_era and _era_bucket(entry.get("era")) != anchor_era:
                continue
            pack = get_pack(wid)
            cands = [
                tpl
                for tpl in pack.get("character_templates", [])
                if (wid, tpl["id"]) not in used_tpl_keys and _template_fits_audience(tpl, audience)
            ]
            if not cands:
                continue
            cands.sort(key=lambda t: (_template_priority(t, audience), 0 if t == pack["character_templates"][0] else 1))
            tpl = cands[0]
            chosen_pairs.append((pack, tpl))
            used_tpl_keys.add((wid, tpl["id"]))
            used_world_ids.add(wid)

    # Fallback: draw additional distinct templates from already-chosen packs if store has <3 worlds
    if len(chosen_pairs) < needed_templates:
        for wid in sorted(by_id):
            pack = get_pack(wid)
            for tpl in pack.get("character_templates", []):
                if len(chosen_pairs) >= needed_templates:
                    break
                if (wid, tpl["id"]) not in used_tpl_keys:
                    chosen_pairs.append((pack, tpl))
                    used_tpl_keys.add((wid, tpl["id"]))

    if len(chosen_pairs) < needed_templates:
        raise AppError(CONTENT_ERROR, "可用角色模板不足，无法构建全明星混搭世界", [])

    # Avoid changing the draw (including its standby) when it already fits.
    if excluded and any(excluded.intersection(p["content_tags"] + t["tags"]) for p, t in chosen_pairs[requested_count:]):
        chosen_pairs = _refill_remix(chosen_pairs[:requested_count], fill_entries, get_pack,
                                     needed_templates, audience, mode_type, excluded)

    source_packs = [p for p, _t in chosen_pairs]
    host_pack = source_packs[0]

    # 2. Build locations & background cast
    if mode_type == "liminal_mansion":
        locations = _liminal_locations()
        era = "跨时空交叠纪元·雾锁重门之期"
        region = "夹缝轮回的欲望公馆：钟摆大厅、雾镜长廊、琥珀酒廊与暗闩内室"
        clock_label = "红月悬空之期，浓雾封门"
        clock_minute = 1260
        title = ("欲望公馆·%d星修罗场" % count)[:40]
        role_summary = "、".join(t["public_role"] for _p, t in chosen_pairs[:count])
        premise = (
            "无门牌的雾锁公馆在时空夹缝开启，不同来历的%s与入局者同受红漆请柬牵引踏入大厅；"
            "钟摆停在离场契约落定之前，谁想带走想要的筹码，就得在公馆四重门廊里亲自把旧债与私欲算清。"
            % role_summary
        )[:198]
        style_hint = "写浓雾、冷镜、火漆与呼吸逼近的幽闭质感，让跨时代身份的反差落在动作克制与话锋试探上。"
        tone = ["修罗场", "幽闭拉扯", "暗流博弈", "破防反差"]
        rules = [
            {"id": "rmx_rule_seal", "text": "未集齐火漆印信前公馆外门不开，任何私下交易都会在雾镜里留下痕迹。"},
            {"id": "rmx_rule_bell", "text": "内室暗闩一旦从里落下，外人不得强闯，但出门时衣冠异样逃不过大厅视线。"},
            {"id": "rmx_rule_wager", "text": "在琥珀酒廊立下的口头赌约与契书同等作数，违约者须交出一桩贴身把柄。"},
            {"id": "rmx_rule_truce", "text": "钟摆大厅禁动致死兵刃，一切较量只能化作筹码倾轧、言语审讯或贴身压制。"},
        ]
        customs = [
            "入席先将随身信物压在丝绒托盘一角，离席收回方算全身而退。",
            "向侍者索要无标琥珀杯，即是暗示愿赴雾镜长廊私谈。",
        ]
        forbidden_terms = []
    else:
        locations, used_fallback = _host_locations(host_pack)
        era = str(host_pack.get("era") or "同代交锋之季")[:40]
        region = str(host_pack.get("region") or "核心交汇会馆与内室")[:40]
        raw_label = (host_pack.get("clock_start") or {}).get("label")
        clock_label = raw_label if (raw_label and not WP._CLOCK_LABEL_BAN.search(raw_label)) else "阴雨将至之期，风起暗涌"
        clock_minute = int((host_pack.get("clock_start") or {}).get("minute", 1140))
        title_roles = "×".join(t["public_role"][:6] for _p, t in chosen_pairs[:count])
        title = ("同城修罗场·%s" % title_roles)[:40]
        premise = (
            "同一圈层的风浪将原本各据一方的几路人物卷入%s；"
            "明面是体面周旋的封闭聚首，暗底里账册、名分与私密把柄环环相扣，谁先露出破绽谁便受制于人。"
            % (locations[0]["name"],)
        )[:198]
        style_hint = str(host_pack.get("style_hint") or "冷峻克制地写眼神交锋与贴身试探，让体面外衣下的失控寸寸显形。")[:120]
        tone = list(dict.fromkeys((host_pack.get("tone") or ["暗流", "修罗场"])[:4]))
        rules = [
            {"id": "rmx_rule_face", "text": "明面席间讲究体面分寸，撕破脸的风声一旦传出大堂便再难收回。"},
            {"id": "rmx_rule_lock", "text": "私密内室落锁期间外人不得擅闯，但进出先后顺序会被当值耳目记在眼里。"},
            {"id": "rmx_rule_debt", "text": "谁手里握着未公开的信物或把柄，谁就能在私下议价时逼对方退让一步。"},
            {"id": "rmx_rule_circle", "text": "同圈层消息灵通，衣冠失仪或耳语过密都会在茶歇间惹来旁敲侧击。"},
        ]
        customs = [
            "席间借故离座去偏廊透气，往往是留给特定之人的私谈暗号。",
            "递交折角名帖或信物时不落全名，只在指尖交接间试探心意。",
        ]
        forbidden_terms = [] if used_fallback else list((host_pack.get("forbidden_terms") or [])[:10])

    loc_ids = [loc["id"] for loc in locations]
    pub_loc = next((loc["id"] for loc in locations if loc["privacy"] == "public"), loc_ids[0])
    priv_loc = next((loc["id"] for loc in reversed(locations) if loc["privacy"] in ("private", "semi")), loc_ids[-1])
    mid_loc = loc_ids[1 if len(loc_ids) > 1 else 0]

    def _ulocs(*ids):
        return list(dict.fromkeys(ids))

    background_cast = [
        {
            "id": "rmx_bg_steward",
            "role": "守门总管",
            "function": "witness",
            "location_ids": [pub_loc],
            "line": "{npc.name}垂手立在门廊阴影里核对出入名册，谁衣襟微乱都没逃过那双老辣眼睛。",
            "gender": "any",
            "age_range": [38, 56],
            "adult_context": "年满三十八岁的正式雇员，常年执掌门禁与宾客迎送",
            "name": None,
        },
        {
            "id": "rmx_bg_chronicler",
            "role": "传讯书记",
            "function": "messenger",
            "location_ids": [pub_loc],
            "line": "{npc.name}捧着火漆托盘穿堂递送密函，脚步轻快却从不多问半句。",
            "gender": "any",
            "age_range": [24, 36],
            "adult_context": "年满二十四岁的持证文书，专司传递封缄口信",
            "name": None,
        },
        {
            "id": "rmx_bg_bellkeeper",
            "role": "巡廊执事",
            "function": "obstacle",
            "location_ids": [mid_loc],
            "line": "{npc.name}提着黄铜钥匙串按点巡过偏廊，总在不合时宜的关头叩响门环。",
            "gender": "any",
            "age_range": [28, 45],
            "adult_context": "年满二十八岁的正式巡查执事，负责内廊门锁核验",
            "name": None,
        },
        {
            "id": "rmx_bg_bartender",
            "role": "调饮侍者",
            "function": "rumor_source",
            "location_ids": [locations[2]["id"] if len(locations) > 2 else priv_loc],
            "line": "{npc.name}低头擦拭水晶杯壁，把卡座飘出的碎语悄悄串成风声。",
            "gender": "any",
            "age_range": [23, 35],
            "adult_context": "年满二十三岁的正式驻场侍者，熟悉各路熟客忌讳",
            "name": None,
        },
    ]

    # 3. Clone, sanitize & rebind character_templates
    used_ids = {
        *(r["id"] for r in rules),
        *(loc["id"] for loc in locations),
        *(b["id"] for b in background_cast),
    }
    seen_sentences = set()
    templates = []
    for idx, (_src_pack, raw_tpl) in enumerate(chosen_pairs):
        tpl = copy.deepcopy(raw_tpl)
        slot_id = _clean_slot_id(tpl.get("id"), idx, used_ids)
        tpl["id"] = slot_id
        lo, hi = tpl.get("age_range", [22, 30])
        lo = max(18, int(lo))
        hi = max(lo, int(hi))
        tpl["age_range"] = [lo, hi]
        if tpl.get("gender") != "any" and not tpl.get("gender_reason"):
            tpl["gender_reason"] = "角色人设与人物关系锚定该性别体验"
        tpl["schedule"] = _rebind_schedule(loc_ids, idx)
        if allowed_tags:
            tpl["tags"] = [t for t in (tpl.get("tags") or []) if t in allowed_tags]
        else:
            tpl["tags"] = []
        tpl = _dedupe_template_sentences(tpl, seen_sentences, "第%d席" % (idx + 1))
        templates.append(tpl)

    slot_ids = [t["id"] for t in templates]
    lead_slots = slot_ids[:count]

    # 4. Channels, tension engines, player identities
    channels = [
        {
            "id": "rmx_ch_sealed_note",
            "text": "封缄密函专递",
            "reach": "点对点直送当事人案头，原话不漏半字",
            "fidelity": "exact",
        },
        {
            "id": "rmx_ch_whisper_wine",
            "text": "廊下茶酒耳语",
            "reach": "半日内传遍同场耳目，越传越添油加醋",
            "fidelity": "distorted",
        },
    ]
    tension_engines = [
        {
            "id": "rmx_eng_shurajang",
            "text": "多方旧怨与隐秘渴望同挤一室，偏帮任何一方都会立刻点燃另一方的醋意或反击。",
        },
        {
            "id": "rmx_eng_mask_crack",
            "text": "越是在人前端着清冷尊贵架子的人，私下被捏住软肋时越要在嘴硬与失守间剧烈撕扯。",
        },
        {
            "id": "rmx_eng_thin_wall",
            "text": "内室与大堂仅隔一道帷幔暗门，每次贴身越界都悬着被旁人撞破的窒息险情。",
        },
        {
            "id": "rmx_eng_leverage_swap",
            "text": "底牌与筹码每轮易手，昔日居高临下的审视者随时沦为不得不低头求全的一方。",
        },
    ]
    is_western_host = ((host_pack.get("name_pools") or {}).get("order") == "given_first")
    player_identities = [
        {
            "id": "rmx_id_arbiter",
            "role": "执印调停人",
            "gender": "any",
            "title_patterns": [{"pattern": "{given}特使" if is_western_host else "{family}执事", "gender": "any"}],
            "age_range": [24, 38],
            "social_position": "high",
            "baseline": "手握本局最终核验印信与放行签条，各方再心高气傲也不得不先来探口风。",
            "resources": ["最终放行核验印信", "内室独立通行暗匙"],
            "reputation": "行事滴水不漏、谁的面子都不轻易白给的掌印人",
            "risks": ["一旦偏私留痕便会被联手反噬夺印"],
        },
        {
            "id": "rmx_id_insider",
            "role": "持卷局中客",
            "gender": "any",
            "title_patterns": [{"pattern": "{given}顾问" if is_western_host else "{family}顾问", "gender": "any"}],
            "age_range": [22, 35],
            "social_position": "equal",
            "baseline": "带着半份关键底档受邀入席，与在场诸人平起平坐又各怀算计。",
            "resources": ["未公开的半份原始底档", "随时全身抽身的退路凭据"],
            "reputation": "嘴严心细、总能在死局里撬出缝隙的合作者",
            "risks": ["底档真伪一旦被提前拆穿就会沦为众矢之的"],
        },
        {
            "id": "rmx_id_debtor",
            "role": "押契破局者",
            "gender": "any",
            "title_patterns": [{"pattern": "{given}" if is_western_host else "小{family}", "gender": "any"}],
            "age_range": [20, 30],
            "social_position": "low",
            "baseline": "背着一纸未清旧契踏进修罗场，明面居于下风，暗里却撞破了大人物不为人知的失态。",
            "resources": ["无意撞破的私密把柄", "熟门熟路的暗廊捷径"],
            "reputation": "看似势单力薄、逼急了却敢掀桌的狠角色",
            "risks": ["天亮前赎不回旧契便要彻底听凭发落"],
        },
    ]

    # 5. Cast combos: Combo 0 is the headline multi-person Shura-jang (`lead_slots`),
    # followed by pair/solo combos covering all 4 power structures & standby templates.
    headline_names = "、".join("{%s.name}" % s for s in lead_slots)
    cast_combos = [
        {
            "id": "rmx_combo_allstar",
            "power_structure": "switchable",
            "player_positions": ["low", "equal", "high"],
            "identity_ids": [],
            "slots": list(lead_slots),
            "tension_engine_ids": ["rmx_eng_shurajang", "rmx_eng_mask_crack"],
            "chemistry": "%s同场对峙，明面各守体面，视线每在{player.name}身上交汇一次便暗暗绷紧一分。" % headline_names,
            "stakes": {
                "resource_gap": "放行印信、关键底档与贴身把柄分散在几人手中，独木难支",
                "limit_gap": "有人受身份规矩死死掣肘，有人却能光脚不怕穿鞋贴身逼宫",
                "meeting_reason": "一纸封缄请柬将各方同时锁进同一处交汇之地",
                "irreplaceable_goal": "在散场钟响前拿回属于自己的底牌并让宿敌先一步失守低头",
            },
            "relations": _build_relations(lead_slots, 0, eff_seed),
            "tags": [],
        },
        {
            "id": "rmx_combo_player_high",
            "power_structure": "player_high",
            "player_positions": ["high", "equal"],
            "identity_ids": [],
            "slots": [lead_slots[0], lead_slots[1]],
            "tension_engine_ids": ["rmx_eng_leverage_swap", "rmx_eng_thin_wall"],
            "chemistry": "{%s.name}与{%s.name}争相在{player.name}跟前抢占先机，却又死咬着嘴唇不肯当众服软。" % (lead_slots[0], lead_slots[1]),
            "stakes": {
                "resource_gap": "{player.name}握着裁定去留的印信，两人皆有求于此",
                "limit_gap": "两人碍于彼此在场不敢明说私情，只能暗中递眼色争宠夺势",
                "meeting_reason": "核验限期将至，两人先后叩开了同一扇门",
                "irreplaceable_goal": "压过同场对手，独得{player.name}手里的唯一签条",
            },
            "relations": _build_relations([lead_slots[0], lead_slots[1]], 1, eff_seed),
            "tags": [],
        },
        {
            "id": "rmx_combo_npc_high",
            "power_structure": "npc_high",
            "player_positions": ["low", "equal"],
            "identity_ids": [],
            "slots": [lead_slots[0]],
            "tension_engine_ids": ["rmx_eng_mask_crack"],
            "chemistry": "{%s.name}居高临下审视着{player.name}，可指尖触到旧信物时呼吸却乱了半拍。" % lead_slots[0],
            "stakes": {
                "resource_gap": "{%s.name}执掌明面话语权，{player.name}唯有靠眼力与胆识周旋" % lead_slots[0],
                "limit_gap": "{%s.name}越要维持清冷威严，越经不起私密失态被人点破" % lead_slots[0],
                "meeting_reason": "闭门清点旧账时只剩两人在内室独处",
                "irreplaceable_goal": "在对方发难前反客为主，把审讯变成贴身交易",
            },
            "relations": _build_relations([lead_slots[0]], 2, eff_seed),
            "tags": [],
        },
        {
            "id": "rmx_combo_equal_duet",
            "power_structure": "equal",
            "player_positions": ["low", "equal", "high"],
            "identity_ids": [],
            "slots": [slot_ids[-1], lead_slots[0]] if slot_ids[-1] != lead_slots[0] else [lead_slots[-1]],
            "tension_engine_ids": ["rmx_eng_thin_wall"],
            "chemistry": "{%s.name}冷眼旁观席间风波，却在转角将{player.name}拦进半明半暗的帷幔后。" % slot_ids[-1],
            "stakes": {
                "resource_gap": "双方各掌一半线索，谁甩开谁都拼不出全貌",
                "limit_gap": "隔墙有耳，必须在极短独处间隙试出真意",
                "meeting_reason": "半途撞见同一桩可疑异动而临时结盟",
                "irreplaceable_goal": "在不惊动外堂耳目的前提下敲定私密盟约",
            },
            "relations": _build_relations(
                [slot_ids[-1], lead_slots[0]] if slot_ids[-1] != lead_slots[0] else [lead_slots[-1]],
                3,
                eff_seed,
            ),
            "tags": [],
        },
    ]

    # 6. Hooks (>50% approach, covering every template slot, location_ids=[])
    hooks = []
    hook_templates = [
        ("approach", "{npc.name}借着递交封缄折页逼近半步，指尖擦过{player.name}腕侧，压低嗓音问今夜究竟打算站哪一边。"),
        ("approach", "{npc.name}反手替{player.name}掩上半开的门扇，目光锁住{player.name}领口，冷声提醒外头耳目正盯着这里。"),
        ("approach", "{npc.name}在帷幔阴影里扣住那枚信物，温热呼吸拂过{player.name}耳畔，试探着开出一桩不便外传的条件。"),
        ("observe", "{npc.name}倚在廊柱暗处端详{player.name}良久，指节轻叩杯沿，似已看穿方才的遮掩。"),
        ("approach", "{npc.name}侧身挡住去路，衣袖带起一阵冷香，似笑非笑地要{player.name}把藏在袖中的凭据亮出来。"),
    ]
    for idx, sid in enumerate(slot_ids):
        kind, text = hook_templates[idx % len(hook_templates)]
        hooks.append(
            {
                "id": "rmx_hook_%d" % (idx + 1),
                "kind": kind,
                "slot": sid,
                "location_ids": [],
                "text": text,
            }
        )
    # Guarantee approach strictly > 50%
    if sum(1 for h in hooks if h["kind"] == "approach") * 2 <= len(hooks):
        hooks.append(
            {
                "id": "rmx_hook_extra",
                "kind": "approach",
                "slot": lead_slots[0],
                "location_ids": [],
                "text": "{npc.name}在席散间隙逼至{player.name}身前，低声索要那页尚未画押的私密副卷。",
            }
        )

    # 7. Daily activities (>=3) & Pressures (>=3 for 3-act relay!) & Twists (>=4 across >=4 categories)
    daily_activities = [
        {
            "id": "rmx_act_opening_toast",
            "title": "席间暗流初会",
            "location_ids": _ulocs(pub_loc, mid_loc),
            "duration_minutes": 45,
            "beats": [
                "众人借敬酒与核对名帖互相摸底，视线屡屡在{player.name}身上交锋",
                "有人故意提起一桩旧闻试探在场反应，席间空气骤然微妙",
            ],
            "hook_ids": [],
            "start_minute": None,
            "tags": [],
        },
        {
            "id": "rmx_act_curtain_whisper",
            "title": "偏廊帷幔私语",
            "location_ids": _ulocs(mid_loc, priv_loc),
            "duration_minutes": 40,
            "beats": [
                "借离席透气的空档转入半掩帷幔后，低声交换不便公之于众的筹码",
                "廊外脚步声忽近忽远，两人被迫贴紧暗处屏息避开巡查视线",
            ],
            "hook_ids": [],
            "start_minute": None,
            "tags": [],
        },
        {
            "id": "rmx_act_inner_ledger",
            "title": "内室闭门核契",
            "location_ids": [priv_loc],
            "duration_minutes": 60,
            "beats": [
                "落下暗闩逐页核验火漆契书与信物真伪，把窗户纸捅破一半",
                "烛火摇曳间旧怨翻涌，谁也不肯先一步退开安全距离",
            ],
            "hook_ids": [],
            "start_minute": None,
            "tags": [],
        },
    ]

    pressures = [
        {
            "id": "rmx_pr_seal_audit",
            "title": "火漆印信对账局",
            "source": "institution",
            "flags": ["timed", "leverage"],
            "location_ids": _ulocs(pub_loc, priv_loc),
            "trigger": "封门核验钟声敲响，缺失的一枚副印恰好牵出{%s.name}极力掩盖的私密旧账。" % lead_slots[0],
            "objective": "在巡廊执事收走底册前敲定副印归属并堵住同场之人的嘴",
            "choice": "当众保下{%s.name}的体面换取私下贴身让步，还是借机联手旁人施压夺印" % lead_slots[0],
            "immediate": {"text": "首轮点验即将点到副印编号，在场目光齐刷刷聚拢过来", "minutes": 30},
            "near": {"text": "底册封箱前须补齐双印画押，否则滞留内室彻查到底", "deadline_minutes": 180},
            "far": {"trigger": "副印流向传入幕后东家耳中", "consequence": "败露者将被剥夺名分并听凭发落", "due_days": 3},
            "exits": [
                {"option": "拉进暗闩内室私下立契遮掩", "cost": "彼此落下同谋把柄，再难划清界限"},
                {"option": "抛出半真半假的替代凭据引开视线", "cost": "势必惊动同席另一位宿敌顺藤摸瓜"},
            ],
            "leverage": {
                "holder": "player",
                "subject": lead_slots[0],
                "basis": "{%s.name}私自调换火漆副印时遗落了一枚贴身暗扣在{player.name}掌中" % lead_slots[0],
            },
            "hook_ids": [],
            "start_minute": None,
            "tags": [],
        },
        {
            "id": "rmx_pr_whisper_leak",
            "title": "隔墙风声走漏险情",
            "source": "rumor",
            "flags": ["timed"],
            "location_ids": _ulocs(mid_loc, pub_loc),
            "trigger": "一页写有私密暗约的残笺落在偏廊托盘里，风声正顺着茶酒耳语飞快发酵。",
            "objective": "在流言传到大堂正席前截回残笺并摆平目击耳目",
            "choice": "亲自出面揽下嫌疑护住局中同伴，还是顺水推舟把祸水引向竞争者",
            "immediate": {"text": "调饮侍者已端着托盘走向大堂回廊，残笺露出一角字迹", "minutes": 25},
            "near": {"text": "下一轮席间换盏前若未平息耳语，全堂都将知晓内室私会", "deadline_minutes": 150},
            "far": {"trigger": "走样的流言坐实成公开丑闻", "consequence": "涉事之人辛苦维系的清誉一朝崩塌", "due_days": 2},
            "exits": [
                {"option": "用重金或贴身承诺买通耳目封口", "cost": "从此多了一双暗处紧盯的眼睛"},
                {"option": "当场改写残笺名目化作寻常公干", "cost": "需同场另一人配合演戏并趁机索取回报"},
            ],
            "leverage": None,
            "hook_ids": [],
            "start_minute": None,
            "tags": [],
        },
        {
            "id": "rmx_pr_final_latch",
            "title": "终幕孤筹去留抉择",
            "source": "person",
            "flags": ["timed"],
            "location_ids": _ulocs(priv_loc, pub_loc),
            "trigger": "最后一张离场放行签条浮出水面，同场诸人再无退路，齐聚内室门前讨要说法。",
            "objective": "在终局落印前定下签条归属与众人今后的捆绑秩序",
            "choice": "独揽主印将众人留在掌心慢慢清算，还是与最失控的那个人共享生路",
            "immediate": {"text": "内室铜盘里的火漆正在融化，门外已响起催促脚步", "minutes": 35},
            "near": {"text": "终场封门钟响前必须落印定局，逾期签条当场作废", "deadline_minutes": 210},
            "far": {"trigger": "签条尘埃落定后的秋后算账", "consequence": "未获签条者将彻底依附胜出一方的庇护", "due_days": 5},
            "exits": [
                {"option": "以一纸私密主从契换取共同过关", "cost": "表面风平浪静，私下彻底绑在同一条船上"},
                {"option": "当面拆穿全盘暗账迫使众人让步", "cost": "赢下全部筹码，却也攒下刻骨羞愤与暗仇"},
            ],
            "leverage": None,
            "hook_ids": [],
            "start_minute": None,
            "tags": [],
        },
    ]

    standby_or_last = slot_ids[-1]
    second_slot = lead_slots[1]
    twists = [
        {
            "id": "rmx_tw_standby_knock",
            "category": "人事",
            "requires": [standby_or_last],
            "text": "内室门环骤响，一直按兵不动的{%s.name}推门踏入，目光径直落在{player.name}尚未收好的信物上。" % standby_or_last,
        },
        {
            "id": "rmx_tw_hidden_clause",
            "category": "信息",
            "requires": [lead_slots[0]],
            "text": "烛火烘出契书夹层的密写药水字迹，原来{%s.name}打从入席起就瞒着另一重私人赌注。" % lead_slots[0],
        },
        {
            "id": "rmx_tw_rival_interrupt",
            "category": "关系",
            "requires": [second_slot],
            "text": "{%s.name}借口送还遗落披肩闯进偏廊，恰好撞见气氛暧昧紧绷的一幕，唇角冷笑却未声张。" % second_slot,
        },
        {
            "id": "rmx_tw_clock_advance",
            "category": "时限",
            "requires": ["pressure"],
            "text": "总管突然传话将封门核验提前半个时辰，原本充裕的周旋余地瞬间被压缩殆尽。",
        },
    ]

    # 8. Merge content_tags safely (preserving 'explicit' -> 'intimate' invariant)
    merged_tags = []
    for p in source_packs:
        for t in p.get("content_tags", []):
            if (not allowed_tags or t in allowed_tags) and t not in merged_tags:
                merged_tags.append(t)
    if "intimate" not in merged_tags and (not allowed_tags or "intimate" in allowed_tags):
        merged_tags.insert(0, "intimate")
    if "explicit" in merged_tags and "intimate" not in merged_tags:
        merged_tags.insert(0, "intimate")

    # Gender mix aligned with audience
    if audience == "male":
        gender_mix = {"female": 0.85, "male": 0.15, "nonbinary": 0.0}
    elif audience == "female":
        gender_mix = {"female": 0.15, "male": 0.85, "nonbinary": 0.0}
    else:
        gender_mix = {"female": 0.5, "male": 0.5, "nonbinary": 0.0}

    pack_id = ("remix_%s_%d_%d" % ("mansion" if mode_type == "liminal_mansion" else "circle", count, abs(eff_seed) % 100000))[:38]

    draft = {
        "schema_version": 1,
        "id": pack_id,
        "title": title,
        "extends": None,
        "custom": True,
        "era": era,
        "region": region,
        "premise": premise,
        "tone": tone,
        "style_hint": style_hint,
        "clock_start": {"label": clock_label, "minute": clock_minute},
        "clock_style": host_pack.get("clock_style", "hm") if mode_type == "same_era" else "hm",
        "default_person": "second",
        "default_npc_gender_mix": gender_mix,
        "stage_labels": None,
        "name_pools": {
            "family": _SAFE_SURNAMES[:16],
            "given_female": _SAFE_GIVEN_F[:12],
            "given_male": _SAFE_GIVEN_M[:12],
            "given_neutral": _SAFE_GIVEN_N[:12],
            "nickname_patterns": [{"pattern": "小{family}", "gender": "any"}],
            "order": "family_first",
        },
        "rules": rules,
        "customs": customs,
        "player_identities": player_identities,
        "locations": locations,
        "character_templates": templates,
        "background_cast": background_cast,
        "channels": channels,
        "tension_engines": tension_engines,
        "cast_combos": cast_combos,
        "daily_activities": daily_activities,
        "pressures": pressures,
        "hooks": hooks,
        "twists": twists,
        "forbidden_terms": forbidden_terms,
        "content_tags": merged_tags,
        "status": "draft",
        "notes": "All-Star Remix (%s, audience=%s, leads=%d)" % (mode_type, audience, count),
    }

    # Filter forbidden_terms so none collide with any text in the assembled pack,
    # and collect name_pools free of any >=2-char substring collision with body texts.
    all_body_texts = [txt for path, txt in WP.walk_texts(draft) if not path.startswith("$.name_pools")]
    if draft["forbidden_terms"]:
        joined_all = "\n".join(all_body_texts)
        draft["forbidden_terms"] = [term for term in draft["forbidden_terms"] if term not in joined_all]
    draft["name_pools"] = _collect_safe_names(source_packs, all_body_texts)

    validated, problems = WP.validate_world(
        draft,
        custom=True,
        tag_ids=sorted(allowed_tags) if allowed_tags else None,
    )
    if problems or validated is None:
        raise AppError(
            CONTENT_ERROR,
            "全明星混搭世界校验未通过",
            problems,
        )
    return validated, set(slot_ids[:requested_count])
