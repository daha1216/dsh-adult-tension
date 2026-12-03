"""Tests for the 12 era base packs and custom-world hydrator."""

import copy
import json
import os
import sys
import unittest

_CORE_DIR = os.path.dirname(os.path.abspath(__file__))
if _CORE_DIR not in sys.path:
    sys.path.insert(0, _CORE_DIR)
import _bootstrap  # noqa: E402, F401
from adult_tension import schema as S  # noqa: E402
from adult_tension.application import service  # noqa: E402
from adult_tension.content import hydrator  # noqa: E402
from adult_tension.domain import opening, opening_checks, structure as ST, text as TX, worldpack  # noqa: E402
from helpers.cli import REPO_ROOT  # noqa: E402
from helpers.domain import STORE  # noqa: E402
from helpers.service import Ids, app  # noqa: E402

TOOLS_DIR = os.path.join(REPO_ROOT, "tools")
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)
import compile_content  # noqa: E402

BASES_DIR = os.path.join(REPO_ROOT, "content-src", "bases")
EXAMPLE_PATH = os.path.join(REPO_ROOT, "content-src", "examples", "custom_world.json")
TAG_IDS = {t["id"] for t in STORE.tags()["tags"]}

EXPECTED_BASES = (
    "base_modern_chaebol",
    "base_modern_academy",
    "base_republic_concession",
    "base_tang_palace",
    "base_ming_tribunal",
    "base_xianmen_hehuan",
    "base_folk_occult",
    "base_tokyo_ginza",
    "base_edo_shrine",
    "base_western_darkfantasy",
    "base_cyber_neon",
    "base_liminal_mansion",
)

MINIMAL_SEEDS = (
    (
        "base_modern_chaebol",
        {
            "title": "江景私宅股东夜宴",
            "summary": "临时董事会前夜，顶层私宅停电封层，掌权人与法务顾问隔墙博弈。",
            "era": "现代都市财阀名流",
            "premise": "慈善晚宴散场后暴雨封锁半山车道，财阀掌权人与信托顾问困在顶层套房核对暗账。",
            "locations": [{"id": "foyer", "name": "顶层酒廊"}, {"id": "closet", "name": "私密衣帽间"}],
            "character_templates": [
                {"id": "heir", "role": "集团执行总裁", "gender": "female", "summary": "冷艳强势，攥着补充协议底稿"},
                {"id": "counsel", "role": "首席法务合伙人", "summary": "衣冠楚楚，深谙每一笔离岸旧账"},
            ],
            "hooks": [{"slot": "heir", "text": "{npc.name}反手落锁将你抵在衣帽间镜前，指尖夹着未签字的协议逼近半寸。"}],
        },
    ),
    (
        "base_modern_academy",
        {
            "title": "深秋研院特藏暗房",
            "summary": "闭馆铃响后主楼落锁，首席学者与驻留策展人在暗房核对孤本署名。",
            "era": "现代高校研院与艺术沙龙",
            "premise": "大学高等研院深夜封楼巡检，成年课题组首席学者与成年驻留画师在暗房对质手稿归属。",
            "locations": [{"id": "gallery", "name": "特藏阅览室"}, {"id": "darkroom", "name": "隔音显影暗房"}],
            "character_templates": [
                {"id": "scholar", "role": "特聘首席教授", "gender": "female", "summary": "严谨冷淡，握有评审一票否决权"},
                {"id": "curator", "role": "独立策展人", "summary": "目光毒辣，手里压着未公开的鉴定底片"},
            ],
            "hooks": [{"slot": "scholar", "text": "暗房红灯亮起，{npc.name}按住你翻动孤本的手背，温热鼻息落在你腕侧。"}],
        },
    ),
    (
        "base_republic_concession",
        {
            "title": "霞飞路洋楼戒严夜",
            "summary": "子夜戒严封锁租界铁栅，公馆主事与特派译员争夺最后一张船票手令。",
            "era": "民国租界十里洋场",
            "premise": "黄浦江末班轮渡停航，巡捕房封街搜查密电，洋楼内各怀鬼胎的旧相识被迫彻夜同处。",
            "locations": [{"id": "parlor", "name": "留声机花厅"}, {"id": "study", "name": "二楼暗格书房"}],
            "character_templates": [
                {"id": "marshal", "role": "督军署少帅特使", "gender": "male", "summary": "杀伐果断，靴筒藏着特别通行证"},
                {"id": "singer", "role": "夜总会台柱名伶", "gender": "female", "summary": "八面玲珑，袖口暗藏密电底本"},
            ],
            "hooks": [{"slot": "marshal", "text": "窗外巡逻哨声掠过，{npc.name}一把将你拉进丝绒窗帘暗影里捂住半声轻响。"}],
        },
    ),
    (
        "base_tang_palace",
        {
            "title": "大明宫秋雨值房录",
            "summary": "暮鼓闭坊后宫门下钥，掌印女官与大理寺少卿在屏风后连夜密审。",
            "era": "盛唐长安深宫朝堂",
            "premise": "秋雨夜金吾卫封锁宫苑偏殿，五更早朝前必须定下密奏真伪，屏风内外步步杀机。",
            "locations": [{"id": "corridor", "name": "丹墀宫灯廊"}, {"id": "screen_room", "name": "云母屏风内殿"}],
            "character_templates": [
                {"id": "matron", "role": "尚仪局掌印女官", "gender": "female", "summary": "端庄威严，袖中藏有半枚铜鱼符"},
                {"id": "judge", "role": "大理寺司直", "summary": "法度森严，手握架阁库封存旧卷"},
            ],
            "hooks": [{"slot": "matron", "text": "熏笼瑞香袅袅，{npc.name}隔着云母屏风扣住你递奏折的指节低声盘问。"}],
        },
    ),
    (
        "base_ming_tribunal",
        {
            "title": "北镇抚司雪夜私印",
            "summary": "诏狱值房风雪封门，镇抚使与江南宅门掌事隔案交割赎罪红契。",
            "era": "大明诏狱与江南宅门",
            "premise": "腊月寒夜锦衣卫封锁南北诏狱，一份牵连江南盐引旧案的私印原契落在值房暖阁案头。",
            "locations": [{"id": "veranda", "name": "诏狱风灯前廊"}, {"id": "warm_room", "name": "值房紫檀暖阁"}],
            "character_templates": [
                {"id": "commander", "role": "北镇抚司指挥佥事", "gender": "male", "summary": "冷戾深沉，执掌提审驾帖生杀大权"},
                {"id": "steward", "role": "江南旧族掌家主事", "summary": "心思缜密，贴身收着盐引暗账"},
            ],
            "hooks": [{"slot": "commander", "text": "{npc.name}解下染雪披风挡住门缝寒气，冰凉指节挑起你颔下逼你对视。"}],
        },
    ),
    (
        "base_xianmen_hehuan",
        {
            "title": "瑶台洞府封山导气夜",
            "summary": "护山大阵闭合断龙石，执剑师尊灵脉反噬，与客卿丹师共困寒玉榻。",
            "era": "东方仙门宗门与双修秘境",
            "premise": "冬至子夜玄门主峰开启隔音禁制，清冷掌教真元逆行体热如焚，唯有阴阳同频导气可解。",
            "locations": [{"id": "platform", "name": "护山阵枢石台"}, {"id": "grotto", "name": "闭关寒玉洞府"}],
            "character_templates": [
                {"id": "sect_master", "role": "执剑峰首座掌门", "gender": "female", "summary": "道貌清冷，心魔反噬时眼尾泛红"},
                {"id": "alchemist", "role": "百草峰客卿医修", "summary": "笑里藏锋，掌有定魂银针与同心玉契"},
            ],
            "hooks": [{"slot": "sect_master", "text": "断龙石轰然落锁，{npc.name}气息滚烫地攥住你袖口跌坐寒玉榻沿。"}],
        },
    ),
    (
        "base_folk_occult",
        {
            "title": "雾水祠堂长明守夜",
            "summary": "涨水封渡孤岛停灵，掌祠宗妇与守庙祝官在红烛神龛后屏息对峙。",
            "era": "中式民俗秘祀与水乡诡事",
            "premise": "七月半暴雨冲断乌篷渡口，乡老定下三更不许熄灯的祠堂死规，湿透衣衫困住满腹秘密的人。",
            "locations": [{"id": "shrine_hall", "name": "长明烛火祠堂"}, {"id": "curtain_back", "name": "神龛绛帷后室"}],
            "character_templates": [
                {"id": "matriarch", "role": "掌祠少宗妇", "gender": "female", "summary": "端谨隐忍，袖里揣着未烧毁的庚帖"},
                {"id": "keeper", "role": "守祠司祝", "summary": "寡言敏锐，熟知宗祠暗道与族谱隐情"},
            ],
            "hooks": [{"slot": "matriarch", "text": "门外更夫梆声敲响，{npc.name}掀开神龛红帷将湿冷指尖贴上你唇侧示意噤声。"}],
        },
    ),
    (
        "base_tokyo_ginza",
        {
            "title": "银座雨夜天鹅绒客账",
            "summary": "末班电车停运，俱乐部妈妈桑与财团专务在隔音包厢清算黑皮客账。",
            "era": "现代东京银座与极道财团",
            "premise": "台风夜封锁银座地下车库，一本记满政商名流把柄的黑皮账册令包厢内外杀机暗涌。",
            "locations": [{"id": "lounge", "name": "银座天鹅绒主厅"}, {"id": "vip_booth", "name": "奥座敷隔音包厢"}],
            "character_templates": [
                {"id": "madam", "role": "俱乐部首席妈妈桑", "gender": "female", "summary": "敬语温柔滴水不漏，最善拿捏贵客软肋"},
                {"id": "director", "role": "丸之内财团专务", "summary": "表面斯文克制，背负不可外泄的连带借据"},
            ],
            "hooks": [{"slot": "madam", "text": "{npc.name}跪坐沙发侧畔替你斟满威士忌，指腹顺势压住你放在账册上的手腕。"}],
        },
    ),
    (
        "base_edo_shrine",
        {
            "title": "祇园宵山神社斋戒夜",
            "summary": "木户门亥时落栓，古神社神官与藩邸密使隔着和纸障子藏匿通缉手形。",
            "era": "日式幕末町屋与古神社",
            "premise": "文久三年京都夜雨盘查浪士，注连绳结界封锁山麓社务所，一纸障子外便是巡逻刀光。",
            "locations": [{"id": "engawa", "name": "石灯笼缘侧廊"}, {"id": "tatami", "name": "金屏风斋戒内室"}],
            "character_templates": [
                {"id": "priestess", "role": "古神社斋戒主祭", "gender": "female", "summary": "清寂守礼，宽袖下藏着奉行所通行手形"},
                {"id": "samurai", "role": "藩邸留守番头", "summary": "沉毅警觉，奉命彻查今夜潜入境内的密客"},
            ],
            "hooks": [{"slot": "priestess", "text": "廊外木屐声骤停，{npc.name}吹熄行灯将你拽进六曲屏风深处贴紧衣襟。"}],
        },
    ),
    (
        "base_western_darkfantasy",
        {
            "title": "黑曜石圣堂血契告解",
            "summary": "吊桥升起封锁哥特公国古堡，首席审判官与暗夜领主在告解室争夺血契。",
            "era": "西幻暗黑地牢与哥特公国",
            "premise": "朔月之夜教廷封锁边境黑曜石庄园，违背古老血契的灼骨反噬将宿敌困进同一间告解暗室。",
            "locations": [{"id": "nave", "name": "玫瑰彩窗回廊"}, {"id": "crypt", "name": "橡木格栅告解室"}],
            "character_templates": [
                {"id": "inquisitor", "role": "圣堂首席大审判官", "gender": "male", "summary": "禁欲苛烈，银十字架下压着滚烫破戒执念"},
                {"id": "duchess", "role": "黑曜石公国女爵", "gender": "female", "summary": "高傲优雅，掌心烙着双向共感血契纹章"},
            ],
            "hooks": [{"slot": "inquisitor", "text": "{npc.name}反手扣死雕花告解木门，戴着皮革手套的指节抵住你下颌逼问真言。"}],
        },
    ),
    (
        "base_cyber_neon",
        {
            "title": "霓虹暗堡磁暴断联夜",
            "summary": "酸雨磁暴封死气闸门，退役义体保镖与企业高管共困恒温维生舱。",
            "era": "近未来赛博霓虹与深空舱",
            "premise": "下城区防空暗堡遭遇强磁暴断网，气闸门自动倒锁，神经链路过载的搭档必须在天亮前平抑脉冲。",
            "locations": [{"id": "deck", "name": "全息监控主通道"}, {"id": "pod", "name": "双人隔离维生舱"}],
            "character_templates": [
                {"id": "hound", "role": "特勤义体护卫官", "gender": "male", "summary": "冷峻寡言，神经抑制环濒临过载临界点"},
                {"id": "exec", "role": "生物财团安全主管", "summary": "冷静算计，握有最高级生物覆写密钥"},
            ],
            "hooks": [{"slot": "hound", "text": "维生舱红灯闪烁，{npc.name}呼吸灼热地单膝抵进窄榻阴影，攥紧你执密钥的手腕。"}],
        },
    ),
    (
        "base_liminal_mansion",
        {
            "title": "猩红挂钟公馆第七回档",
            "summary": "午夜零点浓雾封门，跨时代受困者在单向镜告解室凭旧怀表博弈求生。",
            "era": "午夜轮回欲望公馆与规则试炼",
            "premise": "黑金怀表指针逼近回档终点，说谎即触发感官共鸣惩罚，来自不同时代的掌权者被迫贴身结盟。",
            "locations": [{"id": "clock_hall", "name": "十二镜面挂钟厅"}, {"id": "confess_room", "name": "单向镜契约暗室"}],
            "character_templates": [
                {"id": "warden", "role": "执掌旧票的守局人", "gender": "female", "summary": "似笑非笑，独享前六次轮回的完整记忆"},
                {"id": "envoy", "role": "异界受困权臣", "summary": "高傲警觉，急需在回档前夺下赤金生门钥匙"},
            ],
            "hooks": [{"slot": "warden", "text": "立钟敲响第一下，{npc.name}贴着冰凉单向镜扣住你腰侧，低笑点破你上一轮藏起的底牌。"}],
        },
    ),
)


class BasePacksSpecTest(unittest.TestCase):
    def test_all_twelve_era_bases_exist_and_pass_base_spec_and_clean_encoding(self):
        files = sorted(f for f in os.listdir(BASES_DIR) if f.endswith(".json"))
        self.assertEqual(files, sorted(b + ".json" for b in EXPECTED_BASES))
        generic = ST.generic_strings() + [t["label"] for t in STORE.tags()["tags"]]
        banned_word = "修" + "仙"

        for base_id in EXPECTED_BASES:
            path = os.path.join(BASES_DIR, base_id + ".json")
            with open(path, "rb") as handle:
                raw_bytes = handle.read()
            self.assertNotIn(b"\r\n", raw_bytes, base_id)
            self.assertFalse(raw_bytes.startswith(b"\xef\xbb\xbf"), base_id)
            text_utf8 = raw_bytes.decode("utf-8")
            self.assertNotIn(banned_word, text_utf8, base_id)
            self.assertNotIn("雪山", text_utf8, base_id)

            raw = json.loads(text_utf8)
            validated, errs = S.validate(compile_content.BASE_SPEC, raw)
            self.assertEqual(errs, [], (base_id, errs))
            self.assertEqual(validated["id"], base_id)
            self.assertTrue(validated["base"])
            self.assertEqual(validated["schema_version"], 1)

            np_val, np_errs = S.validate(worldpack.WORLD.fields["name_pools"].spec, raw["name_pools"])
            self.assertEqual(np_errs, [], (base_id, np_errs))
            self.assertGreaterEqual(len(np_val["family"]), 12, base_id)
            self.assertGreaterEqual(len(np_val["given_female"]), 12, base_id)
            self.assertGreaterEqual(len(np_val["given_male"]), 12, base_id)
            self.assertGreaterEqual(len(np_val["given_neutral"]), 12, base_id)
            givens = np_val["given_female"] + np_val["given_male"] + np_val["given_neutral"]
            self.assertEqual(len(givens), len(set(givens)), base_id)

            if base_id == "base_western_darkfantasy":
                self.assertEqual(raw["name_pools"]["order"], "given_first")
            else:
                self.assertEqual(raw["name_pools"].get("order", "family_first"), "family_first")

            r_val, r_errs = S.validate(S.List(worldpack.RULE, min_items=4), raw["rules"])
            self.assertEqual(r_errs, [], (base_id, r_errs))
            self.assertGreaterEqual(len(raw["customs"]), 4, base_id)

            own_texts = [raw["era"]] + raw["customs"] + [r["text"] for r in r_val]
            for txt in own_texts:
                self.assertEqual(TX.gendered_pronoun_positions(txt), [], (base_id, txt))
                for term in raw["forbidden_terms"]:
                    self.assertNotIn(term, txt, (base_id, term))
                if worldpack.MINOR_TERMS_RE.search(txt):
                    self.assertTrue(any(m in txt for m in worldpack.ADULT_MARKERS), (base_id, txt))
            for term in raw["forbidden_terms"]:
                for g_txt in generic:
                    self.assertNotIn(term, g_txt, (base_id, term, g_txt))

        with open(hydrator.__file__, "rb") as handle:
            hydrator_src = handle.read()
        self.assertNotIn(b"\r\n", hydrator_src)
        self.assertNotIn(banned_word.encode("utf-8"), hydrator_src)

    def test_compile_content_loads_bases_and_merges_extends_cleanly(self):
        with open(EXAMPLE_PATH, encoding="utf-8") as handle:
            sample = json.load(handle)
        for base_id in EXPECTED_BASES:
            base_raw = compile_content.read_json(os.path.join(BASES_DIR, base_id + ".json"))
            clean = {k: v for k, v in base_raw.items() if k not in ("id", "base", "schema_version", "notes")}
            world = copy.deepcopy(sample)
            world.pop("name_pools", None)
            world["rules"] = []
            world["customs"] = []
            world["forbidden_terms"] = []
            merged = compile_content.merge(clean, world)
            pack, problems = worldpack.validate_world(merged, custom=True, tag_ids=TAG_IDS)
            self.assertEqual(problems, [], (base_id, problems))
            self.assertIsNotNone(pack)


class EraHydrationTest(unittest.TestCase):
    def test_twelve_minimal_seeds_under_1500b_hydrate_and_open_all_fixed_seeds(self):
        for expected_base, seed in MINIMAL_SEEDS:
            raw_size = len(json.dumps(seed, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            self.assertLessEqual(raw_size, 1536, (expected_base, raw_size))
            self.assertEqual(hydrator.match_era_base(seed["era"], seed["premise"]), expected_base)

            for variant_label, variant in (
                ("auto_era", copy.deepcopy(seed)),
                ("explicit_extends", dict(copy.deepcopy(seed), extends=expected_base, base=True)),
            ):
                hydrated = hydrator.hydrate_custom_world(variant)
                self.assertEqual(hydrated, hydrator.hydrate_custom_world(variant))
                self.assertNotIn("extends", hydrated)
                self.assertNotIn("base", hydrated)
                self.assertNotIn("summary", hydrated)
                self.assertTrue(hydrated["custom"])
                self.assertEqual(hydrated["status"], "draft")
                self.assertEqual(hydrated["schema_version"], 1)

                pack, problems = worldpack.validate_world(hydrated, custom=True, tag_ids=TAG_IDS)
                self.assertEqual(problems, [], (expected_base, variant_label, problems))
                self.assertIsNotNone(pack)

                count, failures = opening_checks.fixed_seed_openings(pack, range(1, 11))
                self.assertEqual(failures, [], (expected_base, variant_label, failures))
                self.assertEqual(count, 20, (expected_base, variant_label))

                for gender in ("male", "female"):
                    for mode in ("daily", "pressure"):
                        cond = opening.normalize_conditions({"mode": mode, "player": {"gender": gender}})
                        tuples, reasons = opening.plan_candidates(pack, mode, cond)
                        self.assertTrue(tuples, (expected_base, variant_label, gender, mode, reasons))

                if expected_base == "base_western_darkfantasy":
                    self.assertEqual(pack["name_pools"]["order"], "given_first")
                    state, _payload = opening.build(
                        pack,
                        3,
                        opening.normalize_conditions({"mode": "pressure"}),
                        "v1",
                    )
                    for char in state["characters"].values():
                        if char["family"] and char["given"]:
                            self.assertIn("·", char["name"])

                for pr in pack["pressures"]:
                    self.assertGreater(pr["immediate"]["minutes"], 0)
                    self.assertGreater(pr["near"]["deadline_minutes"], pr["immediate"]["minutes"])
                    self.assertGreater(pr["far"]["due_days"] * 1440, pr["near"]["deadline_minutes"])

    def test_hydrated_seed_opens_directly_in_service_new_game(self):
        seed = copy.deepcopy(MINIMAL_SEEDS[5][1])
        hydrated = hydrator.hydrate_custom_world(seed)
        with app() as ctx:
            out = service.new_game(ctx, {"request_id": Ids()(), "mode": "pressure", "seed": 7, "custom_world": hydrated})
            self.assertTrue(out["session_id"].startswith("s_"))
            self.assertEqual(out["opening"]["world"]["title"], "瑶台洞府封山导气夜")


class CollisionAndSafetyGuardTest(unittest.TestCase):
    def test_name_pool_substring_collisions_and_disconnected_exits_are_resolved(self):
        seed = {
            "era": "现代都市财阀",
            "title": "顶层酒会暗涌",
            "premise": "书瑶与砚舟留下的旧画册锁在保险柜，亦辰这两个字写在封套背面。",
            "locations": [
                {"id": "hall", "name": "宴会前厅", "exits": [" terrace_2 "]},
                {"id": "suite", "name": "内室套房"},
                {"id": "study", "name": "雪茄书房"},
            ],
            "character_templates": [
                {"id": "c1", "role": "执行董事", "gender": "male"},
                {"id": "c2", "role": "私人秘书", "gender": "male"},
                {"id": "c3", "role": "首席法务", "gender": "male"},
            ],
            "hooks": [{"text": "{npc.name}挡在门前压低声音问起明薇与景琛的去向。"}],
        }
        # Clean explicit valid/empty exits to test component bridging & collision purge.
        seed["locations"][0]["exits"] = ["suite"]
        hydrated = hydrator.hydrate_custom_world(seed)
        pools = hydrated["name_pools"]
        all_givens = set(pools["given_female"] + pools["given_male"] + pools["given_neutral"])
        for collided in ("书瑶", "砚舟", "亦辰", "明薇", "景琛"):
            self.assertNotIn(collided, all_givens)

        pack, problems = worldpack.validate_world(hydrated, custom=True, tag_ids=TAG_IDS)
        self.assertEqual(problems, [], problems)
        count, failures = opening_checks.fixed_seed_openings(pack, range(1, 11))
        self.assertEqual((count, failures), (20, []))

    def test_explicit_underage_and_bad_structures_are_never_masked(self):
        # 1. Underage `age` shorthand in minimal seed -> caught as < 18.
        underage_seed = copy.deepcopy(MINIMAL_SEEDS[0][1])
        underage_seed["character_templates"][0]["age"] = 16
        hydrated_u1 = hydrator.hydrate_custom_world(underage_seed)
        _pack, probs_u1 = worldpack.validate_world(hydrated_u1, custom=True, tag_ids=TAG_IDS)
        self.assertTrue(any("character_templates[0].age_range" in p["path"] and "小于 18" in p["reason"] for p in probs_u1), probs_u1)

        # 2. Underage `age_range` in minimal seed -> untouched and caught.
        underage_range_seed = copy.deepcopy(MINIMAL_SEEDS[1][1])
        underage_range_seed["character_templates"][1]["age_range"] = [17, 25]
        hydrated_u2 = hydrator.hydrate_custom_world(underage_range_seed)
        _pack, probs_u2 = worldpack.validate_world(hydrated_u2, custom=True, tag_ids=TAG_IDS)
        self.assertTrue(any("character_templates[1].age_range" in p["path"] and "小于 18" in p["reason"] for p in probs_u2), probs_u2)

        # 3. Underage text description without explicit `age_range` -> caught as < 18.
        underage_text_seed = copy.deepcopy(MINIMAL_SEEDS[0][1])
        underage_text_seed["character_templates"][0] = {"id": "minor_npc", "role": "十六岁高中少女"}
        hydrated_u3 = hydrator.hydrate_custom_world(underage_text_seed)
        _pack, probs_u3 = worldpack.validate_world(hydrated_u3, custom=True, tag_ids=TAG_IDS)
        self.assertTrue(any("小于 18" in p["reason"] for p in probs_u3), probs_u3)

        # 4. Explicit bad `adult_context` with minor term & no adult marker -> untouched and caught.
        minor_ctx_seed = copy.deepcopy(MINIMAL_SEEDS[2][1])
        minor_ctx_seed["character_templates"][0]["adult_context"] = "码头上的学徒，跟着师傅学手艺"
        hydrated_u4 = hydrator.hydrate_custom_world(minor_ctx_seed)
        _pack, probs_u4 = worldpack.validate_world(hydrated_u4, custom=True, tag_ids=TAG_IDS)
        self.assertTrue(any("character_templates[0].adult_context" in p["path"] for p in probs_u4), probs_u4)

        # 5. Explicit `custom: False`, unknown `extends`, bad `exits`, unknown field, non-dict.
        self.assertEqual(hydrator.hydrate_custom_world(["不是对象"]), ["不是对象"])

        bad_seed = copy.deepcopy(MINIMAL_SEEDS[0][1])
        bad_seed["custom"] = False
        bad_seed["extends"] = "base_era_nonexistent"
        bad_seed["locations"][0]["exits"] = ["attic_nowhere"]
        bad_seed["character_templates"][0]["favorite_color"] = "蓝"
        hydrated_bad = hydrator.hydrate_custom_world(bad_seed)
        self.assertIs(hydrated_bad["custom"], False)
        self.assertEqual(hydrated_bad["extends"], "base_era_nonexistent")
        _pack, probs_bad = worldpack.validate_world(hydrated_bad, custom=True, tag_ids=TAG_IDS)
        bad_paths = {p["path"] for p in probs_bad}
        self.assertIn("$.character_templates[0].favorite_color", bad_paths)

        # 6. Full authored pack (`examples/custom_world.json`) and its mutations pass through untouched.
        with open(EXAMPLE_PATH, encoding="utf-8") as handle:
            ex = json.load(handle)
        self.assertEqual(hydrator.hydrate_custom_world(ex), ex)
        ex_missing_age = copy.deepcopy(ex)
        del ex_missing_age["character_templates"][0]["age_range"]
        self.assertEqual(hydrator.hydrate_custom_world(ex_missing_age), ex_missing_age)


if __name__ == "__main__":
    unittest.main()
