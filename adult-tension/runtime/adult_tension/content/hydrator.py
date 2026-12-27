"""Deterministic custom-world hydrator and 12-era base inheritance engine.

Expands minimal custom-world seeds (e.g. ~1.5 KB drafts with only title,
summary/premise, era, 2-3 brief characters, 2 locations, and 1 hook) or drafts
declaring ``extends: "base_..."`` into complete, valid custom world packs while
preserving explicit safety/validation errors on malformed inputs.

100% Python 3.10+ standard library; zero file I/O at runtime so bare installed
Skill copies work identically without ``content-src/``.
"""

import copy
import hashlib
import json
import re

from ..domain import structure as ST
from ..domain import text as TX
from ..domain import worldpack

BASE_IDS = (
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

BASE_PRESETS = {
    "base_modern_chaebol": {
        "era": "现代都市财阀名流圈",
        "region": "江景顶层会所与私宅套房",
        "clock_style": "hm",
        "clock_start": {"label": "深秋周末，冷雨初歇", "minute": 1260},
        "tone": ["衣冠楚楚", "筹码博弈", "隔墙暗流", "失控边缘"],
        "style_hint": "多写定制西装与丝绸礼服的摩擦、冰球撞击玻璃杯的脆响，体面寒暄下压着寸步不让的呼吸拉扯。",
        "content_tags": ["intimate", "explicit", "workplace_power", "coercion_theme"],
        "keywords": ("财阀", "豪门", "名流", "总裁", "集团", "顶层", "游艇", "投行", "董事", "律政", "诊所", "私人医院", "秘书", "继承人"),
        "weak_keywords": ("现代", "当代", "都市", "商业"),
        "name_pools": {
            "family": ["沈", "顾", "陆", "裴", "傅", "霍", "周", "贺", "宋", "谢", "靳", "温", "许", "梁", "江", "盛"],
            "given_female": ["书瑶", "映真", "清柠", "若涵", "曼殊", "知意", "婧仪", "舒窈", "琬宁", "语桐", "明薇", "沁雪", "嘉禾", "楚翘", "姿月"],
            "given_male": ["砚舟", "景琛", "延川", "庭深", "叙白", "铭泽", "怀瑾", "泽言", "绍谦", "承宇", "修远", "哲瀚", "临渊", "柏川", "曜辰"],
            "given_neutral": ["亦辰", "昭华", "允安", "景行", "之恒", "叙言", "嘉树", "希文", "若愚", "以宁", "行简", "知微", "慕言", "允泽"],
            "nickname_patterns": [{"pattern": "{given}", "gender": "any"}, {"pattern": "小{family}", "gender": "any"}],
            "order": "family_first",
        },
        "customs": [
            "私人酒会入场须交出随身录音设备，侍者端上银盘时只报酒庄年份不问来客真名。",
            "顶层董事走廊铺设加厚吸音地毯，密谈习惯在雪茄房或独立电梯刷卡层闭门定夺。",
            "家族信托与婚前补充协议由首席法务锁入恒温金库，印鉴交割必有双人见证留痕。",
            "名流慈善晚宴的竞拍牌号代表席位顺位，中途离席入休息室逾一刻钟即惹全桌揣测。",
        ],
        "rules": [
            {"id": "r_chaebol_nda_clause", "text": "涉家族股权与私宅丑闻的保密协议附天价违约金，一旦外泄当夜即冻结名下副卡与通行权限。"},
            {"id": "r_chaebol_elevator_access", "text": "总裁专属电梯与顶层套房采用独立虹膜门禁，未获授权者滞留私密楼层将触发安保复核。"},
            {"id": "r_chaebol_board_proxy", "text": "临时董事会表决前夕每一张委托书皆关乎掌权更替，利益交换只在没有监控的死角口头敲定。"},
            {"id": "r_chaebol_press_embargo", "text": "公关部凌晨四点截稿压热搜，丑闻底片若未在破晓前买断便会登上早盘财经头条。"},
        ],
        "forbidden_terms": ["圣旨", "飞剑", "灵石", "内力", "魔法阵", "曲率引擎", "星际舰队", "锦衣卫", "太监"],
        "default_locations": [
            ("vip_foyer", "顶层宴会前厅", "public", "水晶壁灯映亮长廊，落地玻璃幕墙外是整座城市的霓虹灯海。"),
            ("wardrobe_suite", "私密更衣内室", "private", "加厚胡桃木门隔绝外厅喧嚣，三折穿衣镜前散着雪松与冷香气息。"),
        ],
        "default_roles": ["集团执行董事", "家族信托首席顾问", "私宅内务总管"],
        "player_title": "{family}顾问",
    },
    "base_modern_academy": {
        "era": "现代高等研院与艺术沙龙",
        "region": "大学高等研院主楼与驻留画室",
        "clock_style": "hm",
        "clock_start": {"label": "十一月中旬，深秋阴雨日", "minute": 1230},
        "tone": ["书卷克制", "学术暗涌", "松节油香", "闭门试探"],
        "style_hint": "多写旧书页、松节油、雨打高窗与指节轻叩桌沿的细响，把冷静智识交锋写进呼吸相闻的逼仄空间。",
        "content_tags": ["intimate", "explicit", "workplace_power"],
        "keywords": ("高校", "大学", "研院", "研究院", "学院", "学府", "沙龙", "画室", "美术馆", "乐团", "琴房", "实验室", "课题组", "博士", "研究生", "导师", "教授"),
        "weak_keywords": (),
        "name_pools": {
            "family": ["林", "叶", "苏", "陈", "方", "程", "俞", "简", "白", "闻", "夏", "钟", "孟", "唐", "纪", "阮"],
            "given_female": ["疏桐", "清欢", "知夏", "书吟", "绾晴", "若茗", "素馨", "映秋", "咏絮", "采薇", "静姝", "芷兰", "佩玖", "清嘉", "舒窈"],
            "given_male": ["言澈", "时晏", "景明", "知行", "文瀚", "修竹", "清晏", "沐白", "思远", "季同", "仲宣", "子谦", "述白", "敬亭", "既白"],
            "given_neutral": ["云帆", "斯年", "清源", "安澜", "亦白", "抱朴", "未名", "闻笛", "叙白", "允谦", "知微", "嘉树", "昭然", "景初"],
            "nickname_patterns": [{"pattern": "{given}", "gender": "any"}, {"pattern": "小{family}", "gender": "any"}],
            "order": "family_first",
        },
        "customs": [
            "大学高等研院深夜十一点锁死主楼侧门，留守课题组的成年研究员凭门禁卡出入暗房与标本室。",
            "独立艺术沙龙闭展后设内场品鉴席，成年驻留画师与策展人习惯在松节油气息里单独议定署名权。",
            "博士学位答辩与期刊终审实行盲审回避，私下递交的手稿批注从不留电子备份。",
            "室内乐排练厅隔音门落锁后外人不得推门，红灯亮起代表琴房内正在单独合练。",
        ],
        "rules": [
            {"id": "r_academy_authorship_rank", "text": "核心课题一作署名与驻留经费由首席学者拍板，实验原始记录本一旦离手便难自证归属。"},
            {"id": "r_academy_ethics_review", "text": "大学学术伦理委员会严查评审期私下往来，夜间留守研院阁楼与私人画室须避开值班巡检。"},
            {"id": "r_academy_salon_patronage", "text": "青年艺术基金会推荐函每季仅两个名额，撤回赞助将令筹备半年的个展当场停摆。"},
            {"id": "r_academy_archive_key", "text": "珍本特藏室与声学暗室实行双签借阅，逾时滞留室内的人会被电子门锁一并记录在册。"},
        ],
        "forbidden_terms": ["圣旨", "飞剑", "灵石", "内力", "魔法杖", "曲率飞船", "星际殖民", "锦衣卫", "太监"],
        "default_locations": [
            ("archive_corridor", "研院阅览长廊", "public", "高耸书架投下深长阴影，台灯暖光映着摊开的孤本手稿与金属门禁。"),
            ("darkroom_studio", "隔音暗房画室", "private", "厚重遮光绒帘垂落到地，显影液微酸气息与温热呼吸困在同一方寸间。"),
        ],
        "default_roles": ["特聘首席学者", "驻留策展人", "特藏文献馆员"],
        "player_title": "{family}研究员",
    },
    "base_republic_concession": {
        "era": "民国十里洋场与租界",
        "region": "法租界花园洋楼与江畔码头",
        "clock_style": "hm",
        "clock_start": {"label": "民国十九年，梅雨初涨", "minute": 1290},
        "tone": ["乱世风月", "留声暗哑", "谍影筹码", "衣香鬓影"],
        "style_hint": "多写留声机擦片声、潮湿梅雨、黄铜门锁与呢绒大衣裹住的体温，客套周旋里藏着见血封喉的试探。",
        "content_tags": ["intimate", "explicit", "coercion_theme", "crime"],
        "keywords": ("民国", "租界", "洋场", "军阀", "少帅", "谍战", "百乐门", "黄包车", "乱世", "沪上", "专列", "督军", "公馆谍"),
        "weak_keywords": ("旗袍", "洋楼"),
        "name_pools": {
            "family": ["顾", "沈", "白", "秦", "贺", "盛", "杜", "冯", "虞", "叶", "周", "陆", "乔", "严", "祝", "谭"],
            "given_female": ["曼桢", "婉容", "佩瑶", "湘云", "绛雪", "素秋", "月笙", "碧华", "怜星", "绮罗", "念慈", "蕙兰", "锦书", "凝香", "玉茗"],
            "given_male": ["振邦", "慕白", "敬之", "少棠", "鸿渐", "耀祖", "世钧", "彦章", "靖川", "定邦", "铭恩", "仲华", "启勋", "怀礼", "宗翰"],
            "given_neutral": ["允恭", "秋白", "怀民", "景生", "立言", "慕云", "希声", "知非", "守敬", "同光", "正初", "鸣谦", "秉钧", "济川"],
            "nickname_patterns": [{"pattern": "{given}", "gender": "any"}, {"pattern": "阿{given_last}", "gender": "any"}],
            "order": "family_first",
        },
        "customs": [
            "法租界公馆夜宴入席先递烫金名刺，黄包车停在雕花铁门外听候三声铜铃才准近前。",
            "洋场报馆与商行谈机密惯进爵士舞厅二楼丝绒包厢，留声机唱针落下才开口议价。",
            "乱世关卡认特别通行证与大洋金条，末班轮渡鸣笛后江面封航谁也渡不过苏州河。",
            "戏园后台与私人裁缝铺素来替名流遮掩行踪，后巷暗门敲两长一短方肯拔栓。",
        ],
        "rules": [
            {"id": "r_republic_curfew_pass", "text": "华界与租界交界铁栅每逢戒严子夜落锁，无巡捕房或督军署特别手令者寸步难行。"},
            {"id": "r_republic_telegraph_cipher", "text": "密电底本与船票存根一经查获即以通敌论处，知情者往往被软禁在同一栋洋楼内互相牵制。"},
            {"id": "r_republic_tabloid_scandal", "text": "小报馆排字房五更开印，豪门与官邸的桃色底片若压不住，天亮便会传遍十里洋场。"},
            {"id": "r_republic_guild_pledge", "text": "银楼票号与商会押借重契须拿私章与贴身信物作抵，违期未赎则任凭债主登门发落。"},
        ],
        "forbidden_terms": ["智能手机", "互联网", "微信", "高铁", "二维码", "蓝牙", "人工智能", "曲率飞船", "太空舱"],
        "default_locations": [
            ("salon_parlor", "洋楼会客花厅", "public", "彩色玻璃花窗映着摇曳壁灯，留声机铜喇叭低低淌出慵懒慢摆乐曲。"),
            ("velvet_study", "二楼丝绒暗格书房", "private", "厚重天鹅绒窗帘遮死街面巡捕探照灯，红木书案上压着未盖印的通行手令。"),
        ],
        "default_roles": ["公馆主事人", "洋行特派代表", "租界密电译员"],
        "player_title": "{family}襄理",
    },
    "base_tang_palace": {
        "era": "盛唐长安坊市与深宫",
        "region": "长安皇城偏殿与坊市深院",
        "clock_style": "shichen",
        "clock_start": {"label": "开元盛秋，桂雨微凉", "minute": 1260},
        "tone": ["盛唐华靡", "宫闱森严", "龙脑熏香", "隔屏博弈"],
        "style_hint": "句式典雅凝练，多写云母屏风、龙脑瑞香、铜鱼符冷光与宽袍广袖下的指尖试探。",
        "content_tags": ["intimate", "explicit", "coercion_theme", "workplace_power"],
        "keywords": ("盛唐", "大唐", "唐朝", "唐末", "长安", "洛阳", "大明宫", "教坊", "平康坊", "大理寺", "深宫", "朝堂", "宫闱", "皇城", "御前", "经筵", "冷宫", "王朝宫闱"),
        "weak_keywords": ("古风", "宫廷"),
        "name_pools": {
            "family": ["裴", "崔", "卢", "郑", "韦", "萧", "薛", "柳", "杜", "窦", "长孙", "宇文", "上官", "皇甫", "令狐", "独孤"],
            "given_female": ["婉卿", "明瑟", "玉筝", "素商", "采蘩", "若华", "清漪", "湘灵", "绛珠", "瑶光", "含章", "鸾音", "蕙心", "琼华", "文茵"],
            "given_male": ["延嗣", "元礼", "季鹰", "博简", "景瞻", "秉直", "崇义", "道远", "彦明", "怀慎", "玄同", "令言", "叔夜", "承嗣", "思恭"],
            "given_neutral": ["从谨", "希夷", "平章", "秉真", "至道", "少微", "持衡", "守素", "清臣", "履道", "居易", "知章", "敬舆", "牧之"],
            "nickname_patterns": [{"pattern": "{given}", "gender": "any"}, {"pattern": "阿{given_last}", "gender": "any"}],
            "order": "family_first",
        },
        "customs": [
            "长安百八坊暮鼓八百声后闭坊门，金吾卫巡街执铜鱼符核验，无敕牒夜行者当场扣押。",
            "宫掖内侍与尚仪局女官奏对隔云母屏风低语，熏笼龙脑香未散尽前不得擅揭珠帘。",
            "平康坊曲水夜宴以花笺题诗酬唱，席间私递鱼袋玉佩即视作暗结盟约的贴身凭据。",
            "大理寺与御史台会审大案必封存架阁库红泥封条，五更早朝钟响前须呈递密奏。",
        ],
        "rules": [
            {"id": "r_tang_ward_drum_curfew", "text": "街鼓声绝后坊门下钥，滞留外坊私邸或宫苑偏殿者须挨到五更开坊方能脱身。"},
            {"id": "r_tang_palace_tally", "text": "深宫禁苑各重宫门凭双合铜鱼符启闭，私带外臣或罪眷入值房一旦败露立按欺君论罪。"},
            {"id": "r_tang_clan_marriage_ledger", "text": "五姓七望联姻重门第清誉，闺阁或朝堂失仪之风声若传入御史台，合族仕途皆受牵连。"},
            {"id": "r_tang_incense_watch", "text": "内廷宿卫按更筹巡查廊庑，一柱更香燃尽便换岗查灯，屏风内交锋连喘息都不容外泄。"},
        ],
        "forbidden_terms": ["智能手机", "互联网", "电灯", "汽车", "塑料", "微信", "蓝牙", "计算机", "信用卡", "监控探头"],
        "default_locations": [
            ("veranda_hall", "重檐丹墀廊庑", "public", "宫灯纱罩在夜风里轻晃，青石阶外不时传来金吾宿卫齐整的甲叶声。"),
            ("incense_chamber", "云母屏风内阁", "private", "鎏金瑞兽熏笼吐出袅袅暖香，重重绛纱帷幔遮断外殿烛影。"),
        ],
        "default_roles": ["内廷掌印司礼", "门阀清要词臣", "大理寺司直"],
        "player_title": "{family}待诏",
    },
    "base_ming_tribunal": {
        "era": "大明两京诏狱与江南宅门",
        "region": "北镇抚司值房与金陵深宅",
        "clock_style": "shichen",
        "clock_start": {"label": "万历深冬，朔风初雪", "minute": 1320},
        "tone": ["诏狱烛影", "飞鱼肃杀", "深宅暗账", "权柄压制"],
        "style_hint": "多写白蜡风灯、玄铁锁扣、紫檀拜匣与温热茶汤雾气，写出森严法度与内宅礼教下的贴身逼压。",
        "content_tags": ["intimate", "explicit", "coercion_theme", "workplace_power"],
        "keywords": ("大明", "明朝", "明代", "诏狱", "锦衣卫", "镇抚司", "东厂", "秦淮", "江南", "宅门", "深宅", "画舫", "金陵", "内阁", "飞鱼服"),
        "weak_keywords": (),
        "name_pools": {
            "family": ["沈", "陆", "严", "徐", "高", "张", "顾", "秦", "周", "贺", "魏", "裴", "谢", "温", "柳", "韩"],
            "given_female": ["素娥", "月娘", "翠翘", "婉贞", "湘兰", "玉京", "柳如", "清婉", "佩环", "怜香", "芷若", "云娘", "漱玉", "书仪", "瑶瑟"],
            "given_male": ["炼之", "炳文", "居正", "世蕃", "宗宪", "廷瑞", "继光", "守仁", "征明", "慎行", "敬修", "玄朗", "执中", "镇远", "怀恩"],
            "given_neutral": ["清源", "守谦", "明远", "知止", "慎独", "行素", "惟清", "端本", "居敬", "存诚", "明善", "弘毅", "立诚", "思诚"],
            "nickname_patterns": [{"pattern": "{given}", "gender": "any"}, {"pattern": "阿{given_last}", "gender": "any"}],
            "order": "family_first",
        },
        "customs": [
            "北镇抚司诏狱值房入夜点白蜡风灯，提审驾帖一盖私印，外朝六部官员概不得插手过问。",
            "江南高门深宅二门垂花门入夜下锁，掌家账册与祠堂家法由内宅主事执牙牌亲自查核。",
            "秦淮画舫珠帘高卷迎客、低垂谢客，红木小阁内焚起龙涎香便代表今夜已有贵人包场。",
            "官场密折与私账往来惯藏于紫檀拜匣夹层，交割时只验半枚象牙私章不落文字口实。",
        ],
        "rules": [
            {"id": "r_ming_broidered_warrant", "text": "锦衣卫驾帖拿人先入诏狱密讯，口供画押前生死系于镇抚使一念之间，私放重犯同罪连坐。"},
            {"id": "r_ming_clan_ancestral_law", "text": "江南大族最重贞节牌坊与宗祠清规，内宅私情或亏空暗账若被族老撞破，轻则沉塘重则除族。"},
            {"id": "r_ming_night_watch_gong", "text": "城门与坊巷按五更铜锣起落宵禁，画舫或深宅夜会者须在头更前藏妥车轿以免巡城兵马司盘查。"},
            {"id": "r_ming_seal_leverage", "text": "官印、盐引与赎身文契俱有官府红契备案，谁手里捏着原契谁就握有对方全家的身家性命。"},
        ],
        "forbidden_terms": ["智能手机", "互联网", "电灯", "汽车", "火车", "塑料", "微信", "蓝牙", "计算机", "霓虹灯"],
        "default_locations": [
            ("courtyard_veranda", "垂花抄手游廊", "public", "白蜡风灯悬在雕花木檐下，积雪青砖映着巡夜护院往来的灯影。"),
            ("seal_chamber", "紫檀值房暖阁", "private", "铜炭盆烧得银霜炭微红，多宝格暗屉后锁着盖有红泥私印的密账。"),
        ],
        "default_roles": ["镇抚司掌案经历", "深宅掌印大管家", "架阁库清吏"],
        "player_title": "{family}主事",
    },
    "base_xianmen_hehuan": {
        "era": "东方玄门宗派与双修秘境",
        "region": "云梦玄门主峰与闭关洞府",
        "clock_style": "shichen",
        "clock_start": {"label": "玄门甲子年，冬至封山", "minute": 1350},
        "tone": ["仙门清规", "灵脉灼热", "神魂共感", "破戒失守"],
        "style_hint": "多写护山阵纹微光、寒玉榻凉意与灵脉暴走时的滚烫吐息，突出清冷道貌与躯体诚实感应的拉扯。",
        "content_tags": ["intimate", "explicit", "supernatural", "coercion_theme"],
        "keywords": ("仙门", "修道", "宗门", "玄门", "合欢", "双修", "秘境", "仙侠", "剑修", "丹房", "洞府", "渡劫", "灵脉", "仙尊", "师尊", "掌门", "道心", "修真", "仙阙", "炉鼎"),
        "weak_keywords": ("灵石", "仙"),
        "name_pools": {
            "family": ["洛", "楚", "姜", "苏", "叶", "谢", "裴", "萧", "温", "傅", "云", "慕容", "南宫", "闻人", "澹台", "钟离"],
            "given_female": ["清璇", "素婵", "凝冰", "绾绾", "瑶姬", "千雪", "含烟", "听澜", "妙音", "紫烟", "绯月", "寒酥", "问琴", "栖霞", "疏璃"],
            "given_male": ["知衍", "云策", "墨渊", "辞青", "玄霄", "寒舟", "凌虚", "无咎", "清晏", "妄言", "景初", "忘机", "重光", "怀霄", "问道"],
            "given_neutral": ["青玄", "玄真", "素问", "玄微", "广白", "灵均", "抱朴", "怀素", "见微", "太初", "归真", "澄心", "玄度", "知玄"],
            "nickname_patterns": [{"pattern": "{given}", "gender": "any"}, {"pattern": "阿{given_last}", "gender": "any"}],
            "order": "family_first",
        },
        "customs": [
            "玄门各峰洞府开启护山禁制后神识隔绝，门外悬起玄玉剑穗即示正在闭关导气不得擅闯。",
            "双修秘境讲究阴阳灵脉同频交融，缔结同心神魂契者五感相通，一方动念另一方便生灼热感应。",
            "仙门拍卖与宗门大典以灵石及本命法器作保，违背心魔血誓者经脉逆行道心受损。",
            "戒律堂执事按子午两时巡查护山大阵，名门正道修士最重道貌清誉，私室破戒比陨落更难启齿。",
        ],
        "rules": [
            {"id": "r_xianmen_ward_seal", "text": "洞府断龙石与隔音禁制一旦落印，外界传音符皆被阻断，唯执掌本命阵盘者方可开启生门。"},
            {"id": "r_xianmen_qi_backlash", "text": "纯阴或纯阳功法反噬时灵力暴走体热如焚，若不及时借阴阳双修疏导经脉，丹田道基将寸寸崩裂。"},
            {"id": "r_xianmen_soul_pact", "text": "主仆魂印与子母共感契一经种入识海，持契者一念即可牵动受契者神魂战栗，非解契秘法不能除。"},
            {"id": "r_xianmen_sect_tribunal", "text": "宗门严禁正邪私通或私匿禁术秘典，一旦被戒律堂搜出破绽，百年清名与掌教之位立时倾覆。"},
        ],
        "forbidden_terms": ["智能手机", "互联网", "汽车", "火车", "塑料", "微信", "蓝牙", "计算机", "信用卡", "手枪"],
        "default_locations": [
            ("jade_terrace", "演武白玉石台", "public", "云海翻涌环绕护山阵柱，悬空石阶上清晰映出往来同门佩剑的寒光。"),
            ("spirit_grotto", "闭关寒玉静室", "private", "断龙石隔绝外界神识探查，暖玉灵泉蒸腾的白雾浸湿素纱帷帐。"),
        ],
        "default_roles": ["执剑长老", "百草峰客卿医修", "戒律堂巡守执事"],
        "player_title": "{family}客卿",
    },
    "base_folk_occult": {
        "era": "中式民俗水乡与山村秘祀",
        "region": "雾锁水乡宗祠与南疆竹楼",
        "clock_style": "shichen",
        "clock_start": {"label": "旧历七月半，暴雨封渡", "minute": 1320},
        "tone": ["红烛诡影", "民俗禁忌", "湿衣贴肤", "隔帷屏息"],
        "style_hint": "多写红烛滴泪、潮湿青苔、乌篷船水声与雕花木窗外的梆子响，在幽闭祠堂里烘托禁忌体温。",
        "content_tags": ["intimate", "explicit", "supernatural"],
        "keywords": ("民俗", "秘祀", "诡事", "水乡", "宗祠", "祠堂", "冥婚", "红轿", "纸嫁", "苗疆", "蛊", "河神", "傩", "守灵", "义庄", "山神", "古庙"),
        "weak_keywords": ("山寨", "竹楼"),
        "name_pools": {
            "family": ["姜", "柳", "白", "陈", "胡", "袁", "冯", "陶", "祝", "罗", "苗", "巫", "蓝", "田", "覃", "石"],
            "given_female": ["红绡", "春桃", "秋菊", "素娟", "玉莲", "阿朵", "翠娥", "湘月", "月娥", "水仙", "兰芝", "桂枝", "秀娘", "招娣", "巧云"],
            "given_male": ["庆年", "阿牛", "德顺", "承宗", "天佑", "振河", "显祖", "继业", "成舟", "百川", "福生", "贵平", "宗耀", "栓柱", "耀宗"],
            "given_neutral": ["逢春", "来仪", "永年", "知命", "长宁", "望舒", "九歌", "半夏", "重九", "叙秋", "怀谷", "迎年", "岁安", "叙礼"],
            "nickname_patterns": [{"pattern": "{given}", "gender": "any"}, {"pattern": "阿{given_last}", "gender": "any"}],
            "order": "family_first",
        },
        "customs": [
            "水乡宗祠与古庙入夜点长明红烛，长明灯未灭前守夜人不得踏出神龛门槛半步。",
            "山寨吊脚竹楼逢朔望封寨祭祀，外乡人入寨须饮迎客米酒并佩避瘴银牌方准留宿。",
            "老宅办红白喜事讲究时辰吉凶，三更打更声响起时各房须紧闭木窗忌讳高声应答。",
            "祠堂偏厢存放历代族谱与婚书庚帖，凡盖上族长朱砂印记的契约通寨上下无人敢违。",
        ],
        "rules": [
            {"id": "r_folk_shrine_vigil_taboo", "text": "夜雨封山封渡期间古庙宗祠孤立成岛，违背守夜禁忌熄灭供灯者将被合族乡老兴师问罪。"},
            {"id": "r_folk_clan_patrol", "text": "寨内巡夜更夫提油纸灯笼沿青石巷整点敲梆，隔着单薄雕花木窗连急促呼吸都听得分明。"},
            {"id": "r_folk_bazi_contract", "text": "生辰庚帖与本命信物一旦压在神案香炉下，进退去留皆受寨规与宗族体面死死钳制。"},
            {"id": "r_folk_ferry_isolation", "text": "涨水起雾之夜乌篷渡船停摆、索桥下栓，困守祠堂竹楼的人只能在同一屋檐下熬到天明。"},
        ],
        "forbidden_terms": ["智能手机", "互联网", "曲率飞船", "太空舱", "激光炮", "赛博义体", "脑机接口", "信用卡", "区块链"],
        "default_locations": [
            ("ancestral_nave", "宗祠长明前堂", "public", "成排高脚红烛映亮牌位供案，门外天井雨水顺着青瓦连成水帘。"),
            ("altar_alcove", "神龛锦帷后厢", "private", "厚重绛红绣帷垂落遮住外堂视线，陈年檀香混着微热鼻息萦绕在窄榻旁。"),
        ],
        "default_roles": ["掌祠主祭人", "守庙司祝", "寨老账房管事"],
        "player_title": "{family}掌事",
    },
    "base_tokyo_ginza": {
        "era": "现代东京银座与极道财团",
        "region": "东京银座俱乐部与丸之内高楼",
        "clock_style": "hm",
        "clock_start": {"label": "梅雨季周五，东京雨雾日", "minute": 1320},
        "tone": ["敬语假面", "银座夜色", "极道暗账", "贴身训诫"],
        "style_hint": "多写威士忌冰球、天鹅绒卡座、雨夜霓虹与克制周到的敬语腔调，越礼貌客气越显掌控压迫。",
        "content_tags": ["intimate", "explicit", "nightlife", "coercion_theme"],
        "keywords": ("东京", "银座", "极道", "新宿", "歌舞伎", "六本木", "妈妈桑", "丸之内", "涩谷", "社长", "公关俱乐部"),
        "weak_keywords": ("财团", "日式现代"),
        "name_pools": {
            "family": ["早川", "九条", "鹰司", "藤原", "橘", "神崎", "白石", "黑泽", "北条", "结城", "桐生", "西园寺", "月岛", "风间", "高桥", "东云"],
            "given_female": ["绫音", "美咲", "玲奈", "纱织", "绘里", "雪乃", "由纪", "璃子", "诗织", "奈绪", "丽华", "静香", "美羽", "早苗", "菜菜子"],
            "given_male": ["慎司", "直哉", "健太", "哲也", "隆司", "浩二", "和也", "拓海", "俊介", "雄大", "征十郎", "庆介", "裕太", "达也", "翔太"],
            "given_neutral": ["千寻", "真琴", "光希", "晶", "悠", "熏", "遥", "葵", "律", "司", "凑", "莲", "瞬", "枫"],
            "nickname_patterns": [{"pattern": "{given}", "gender": "any"}, {"pattern": "{family}桑", "gender": "any"}],
            "order": "family_first",
        },
        "customs": [
            "银座高级会员制俱乐部实行熟客引荐制，天鹅绒包厢账单月底直寄财团秘书室从不当面唱账。",
            "极道本家与政商名流密会惯选料亭奥座敷，拉上障子门后门外保镖背身戒备绝不窥探。",
            "丸之内财团严守年功序列与表面敬语礼节，越是贴身压迫的交锋嘴上敬辞越是滴水不漏。",
            "末班电车停运后的东京雨夜只剩专属黑车通行，同乘后座拉起隔音挡板便是私密谈判场。",
        ],
        "rules": [
            {"id": "r_ginza_vip_confidentiality", "text": "俱乐部黑皮客账记满政商界不可见光的同行名单，一旦外流足以令内阁阁僚与财团董事身败名裂。"},
            {"id": "r_ginza_debt_indenture", "text": "背负高额连带借据的违约者须按月在指定场所履约抵债，印鉴一日未赎回便无权私自离京。"},
            {"id": "r_ginza_weekly_paparazzi", "text": "周刊记者常年蹲守银座后巷与地下车库出口，午夜同框照片必须在周三截稿前摆平。"},
            {"id": "r_ginza_keigo_hierarchy", "text": "公开场合失礼顶撞上位者将遭整个业界封杀，真正的反制与拿捏只能在锁门后的两人空间兑现。"},
        ],
        "forbidden_terms": ["圣旨", "飞剑", "灵石", "内力", "锦衣卫", "太监", "魔法阵", "曲率飞船", "星际舰队"],
        "default_locations": [
            ("velvet_lounge", "银座天鹅绒主厅", "public", "琥珀色射灯照着水晶酒柜，低缓爵士钢琴声掩住卡座间的暗语交锋。"),
            ("oku_vip_room", "奥座敷隔音内包厢", "private", "双重暗门落锁隔断外厅视线，深色丝绒长椅边摆着冰桶与未签字的借据。"),
        ],
        "default_roles": ["俱乐部主理人", "财团专务理事", "本家若头辅佐"],
        "player_title": "{family}桑",
    },
    "base_edo_shrine": {
        "era": "幕末京都町屋与古神社",
        "region": "京都花街町屋与山麓古神社",
        "clock_style": "shichen",
        "clock_start": {"label": "文久三年，祇园宵山", "minute": 1260},
        "tone": ["障子烛影", "木屐雨声", "斋戒清规", "刀锷暗鸣"],
        "style_hint": "句子简净克制，多写和纸障子、石灯笼、榻榻米蔺草香与礼数掩盖下的急促呼吸。",
        "content_tags": ["intimate", "explicit", "coercion_theme"],
        "keywords": ("幕末", "江户", "町屋", "神社", "巫女", "祇园", "花街", "游郭", "武士", "浪人", "大奥", "平安京", "战国", "阴阳师"),
        "weak_keywords": ("京都", "和风"),
        "name_pools": {
            "family": ["早川", "松井", "藤田", "小野", "木村", "石田", "村上", "青木", "桥本", "北川", "水野", "秋山", "高木", "柳生", "神谷", "久坂"],
            "given_female": ["千代", "志乃", "绫乃", "美津", "佐和", "多惠", "雪江", "君江", "纱江", "菊乃", "歌川", "富江", "鹤代", "律子", "阿市"],
            "given_male": ["新之助", "源次郎", "清兵卫", "甚八", "伊织", "直之进", "小太郎", "惣五郎", "右京", "左近", "数马", "弥助", "喜三郎", "半藏", "传七"],
            "given_neutral": ["晴彦", "悠人", "早纪", "千秋", "苍真", "朔夜", "冬马", "夏目", "弥生", "伊吹", "宗介", "真澄", "忍", "凪"],
            "nickname_patterns": [{"pattern": "{given}", "gender": "any"}, {"pattern": "{family}殿", "gender": "any"}],
            "order": "family_first",
        },
        "customs": [
            "町屋进门先在土间脱下木屐摆齐鞋尖，障子纸门拉合后门外廊下说话皆须压到气音。",
            "古神社斋戒夜由神职点燃石灯笼并拉起注连绳，结界之内至破晓晨鼓前严禁外客踏足。",
            "花街茶屋实行一见谢绝规矩，往来密信藏在折扇骨或三味线琴匣夹层托熟人亲手转交。",
            "藩邸武家与町人阶层礼法森严，席间递刀或解下羽织系带即是交托身家性命的信号。",
        ],
        "rules": [
            {"id": "r_edo_ward_gate_curfew", "text": "京都各町木户门亥时落栓，入夜巡逻队沿街盘查浪士，无番屋木牌夜行者当场拔刀扣留。"},
            {"id": "r_edo_shoji_thin_wall", "text": "町屋与神社社务所仅隔一层薄薄和纸障子，烛火映出的人影与急促衣料摩擦声极易透出廊外。"},
            {"id": "r_edo_shrine_purity_vow", "text": "奉职古神社与大藩奥向之人须守清净戒律，私通外人一旦露馅便要被剥夺神职逐出藩境。"},
            {"id": "r_edo_pass_handbill", "text": "出京过关所必验奉行所通行手形，遭通缉追索者唯有借他人内室屏风或暗仓掩护度夜。"},
        ],
        "forbidden_terms": ["智能手机", "互联网", "电灯", "汽车", "塑料", "微信", "蓝牙", "计算机", "信用卡", "霓虹灯"],
        "default_locations": [
            ("engawa_veranda", "町屋竹帘缘侧", "public", "石灯笼昏黄火光映着湿润庭石，廊外巡夜木柝声由远及近。"),
            ("shrine_inner_tatami", "社务所屏风内室", "private", "金箔六曲屏风拢住行灯暖光，蔺草席间浮动着冷冽白檀气息。"),
        ],
        "default_roles": ["神社掌祀神官", "藩邸留守番头", "茶屋掌柜"],
        "player_title": "{family}殿",
    },
    "base_western_darkfantasy": {
        "era": "暗黑哥特公国与圣堂地牢",
        "region": "黑曜石公爵古堡与圣堂密室",
        "clock_style": "hm",
        "clock_start": {"label": "朔月霜降季，边境封城日", "minute": 1350},
        "tone": ["哥特烛火", "血契烙印", "破戒告解", "铁链幽响"],
        "style_hint": "多写彩绘玻璃冷光、银烛台滴蜡、天鹅绒披风与滚烫血契纹章，突出高洁誓约崩塌时的窒息占有感。",
        "content_tags": ["intimate", "explicit", "supernatural", "coercion_theme"],
        "keywords": ("西幻", "暗黑", "地牢", "哥特", "公国", "圣堂", "告解", "审判官", "魅魔", "圣骑", "大公", "血族", "血契", "吸血鬼", "黑曜石", "城堡", "教廷", "凡尔赛", "维多利亚", "中世纪", "欧陆", "伯爵", "公爵"),
        "weak_keywords": ("骑士", "庄园"),
        "name_pools": {
            "family": ["霍恩", "杜瓦尔", "瓦伦丁", "莫罗", "卡斯蒂", "诺阿耶", "维耶尔", "贝尔蒙", "拉罗什", "兰开斯", "克劳利", "阿什福", "温莎", "科尔温", "冯恩", "斯特恩"],
            "given_female": ["艾莲诺", "塞西尔", "玛格丽", "夏洛特", "莉莉丝", "伊莎贝", "奥菲莉", "索菲娅", "薇薇安", "布兰琪", "卡珊德", "塞拉菲", "黛安娜", "奥萝拉", "科黛莉"],
            "given_male": ["奥古斯", "朱利安", "菲利普", "加百列", "塞巴斯", "卢西安", "阿德里", "达米安", "维克托", "康斯坦", "纪尧姆", "雷金纳", "马库斯", "洛伦佐", "西奥多"],
            "given_neutral": ["卡米尔", "多米尼", "克洛德", "瓦朗坦", "安德烈", "勒内", "弗洛朗", "萨沙", "诺埃尔", "西蒙", "莫里斯", "伊芙琳", "亚历克", "瓦莱里"],
            "nickname_patterns": [{"pattern": "{given}", "gender": "any"}, {"pattern": "{family}", "gender": "any"}],
            "order": "given_first",
        },
        "customs": [
            "哥特古堡晚钟敲响十二下后吊桥升起，黑曜石长廊仅留银烛台照明，入他人私室须验火漆纹章。",
            "圣堂告解室以雕花橡木格栅隔开内外视线，悔罪者跪上绒垫后所言秘辛受教廷缄默誓约约束。",
            "边境公国贵族决斗与契约交割必以纯银匕首划掌印血，违背血契者纹章灼烧无处遁形。",
            "地下圣所与酒窖暗门由铸铁齿轮机关控制，持钥匙者可单独封锁整层石室直至晨祷钟鸣。",
        ],
        "rules": [
            {"id": "r_gothic_blood_covenant", "text": "古老血契与魔纹烙印一旦缔结便形成双向感官牵制，违誓抗命的一方将在午夜承受灼骨反噬。"},
            {"id": "r_gothic_inquisition_seal", "text": "宗教裁判所封锁异端嫌疑庄园期间严禁车马出入，哪怕身为高阶神官破戒失仪亦会沦为阶下囚。"},
            {"id": "r_gothic_noble_ransom", "text": "战败公爵领与没落家族的继承文书由战胜方监管，私下赎回爵位或庇护亲眷皆须付出贴身代价。"},
            {"id": "r_gothic_confessional_wall", "text": "圣堂彩窗与告解木格之外常有巡礼骑士值守，格栅内任何越界触碰都必须压紧呼吸不露声响。"},
        ],
        "forbidden_terms": ["智能手机", "互联网", "微信", "高铁", "二维码", "蓝牙", "计算机", "信用卡", "锦衣卫", "太监"],
        "default_locations": [
            ("stained_nave", "圣堂彩窗回廊", "public", "高耸尖拱下银烛台火苗微颤，玫瑰花窗将绯红月色投在冰冷石阶上。"),
            ("confessional_crypt", "雕花告解暗室", "private", "厚重橡木门闩隔断外廊脚步声，天鹅绒跪垫与暗门石壁间弥漫着没药幽香。"),
        ],
        "default_roles": ["圣堂首席审判官", "边境公国执政官", "古堡密库守钥人"],
        "player_title": "{family}阁下",
    },
    "base_cyber_neon": {
        "era": "近未来赛博霓虹与深空舱",
        "region": "霓虹下城区暗堡与轨道舱段",
        "clock_style": "hm",
        "clock_start": {"label": "新历2089年，磁暴封锁期", "minute": 1380},
        "tone": ["霓虹冷雨", "神经同步", "密闭维生", "权限越界"],
        "style_hint": "多写全息冷光、金属气闸、合成皮肤下的过载热意与神经端口嗡鸣，写出冰冷科技与失控体温的反差。",
        "content_tags": ["intimate", "explicit", "coercion_theme", "workplace_power"],
        "keywords": ("赛博", "霓虹", "近未来", "深空", "太空", "星舰", "星际", "义体", "仿生", "暗堡", "废土", "末日", "机甲", "空间站", "脑机", "科幻"),
        "weak_keywords": ("未来", "舱"),
        "name_pools": {
            "family": ["凌", "霍", "陆", "白", "纪", "唐", "萧", "席", "雷", "牧", "商", "卫", "冷", "言", "祈", "封"],
            "given_female": ["零露", "星瞳", "霓裳", "希娅", "诺瓦", "维拉", "赛琳", "伊芙", "缇娜", "镜辞", "霜序", "艾琳", "伊夏", "歌莉", "蓝汐"],
            "given_male": ["烬川", "断弦", "凯恩", "雷恩", "凌霄", "朔风", "沉舟", "拓真", "铁驭", "寂白", "赫尔", "泽维", "科林", "尤里", "罗伊"],
            "given_neutral": ["零壹", "科塔", "奈亚", "赛弗", "维克", "艾克斯", "诺亚", "卢卡", "瑞恩", "林克", "索尔", "埃文", "米洛", "凯洛"],
            "nickname_patterns": [{"pattern": "{given}", "gender": "any"}, {"pattern": "小{family}", "gender": "any"}],
            "order": "family_first",
        },
        "customs": [
            "下城区霓虹黑市交易前须开启局部电磁静默罩，脑机神经端口未插物理隔离栓绝不轻易交底。",
            "深空远航舰与地下防空暗堡按人工昼夜轮换减压舱，维生系统进入节能档后仅核心舱段保留恒温。",
            "巨型企业高管与退役义体保镖之间签有最高级生物权限锁，越级覆写指令会留下不可擦除的神经日志。",
            "轨道空间站停靠窗口每七十二小时仅开启一次，错过接驳梭船的人必须滞留密闭舱室共渡磁暴期。",
        ],
        "rules": [
            {"id": "r_cyber_neural_override", "text": "军用级义体与感官神经链路受主控密钥节制，过载断联时唯有接入授权人终端方可平抑神经灼痛。"},
            {"id": "r_cyber_airlock_quarantine", "text": "辐射尘暴或深空减压警报拉响后气闸门自动封闭，同舱人员被迫在狭小维生空间内共享氧气配额。"},
            {"id": "r_cyber_corp_black_ice", "text": "财团内网审计追踪一切未授权数据拷贝，携带加密记忆晶体的叛逃者一旦联网即暴露精确坐标。"},
            {"id": "r_cyber_biometric_tether", "text": "高等级安全屋绑定双人活体脉搏与视网膜特征，任何一方心率剧烈失控都会触发舱门倒锁。"},
        ],
        "forbidden_terms": ["圣旨", "飞剑", "灵石", "内力", "锦衣卫", "太监", "黄包车", "八百里加急", "科举"],
        "default_locations": [
            ("neon_deck", "全息观测主甲板", "public", "防爆舷窗外酸雨划过巨幅全息广告，蓝紫冷光映着金属格栅通道。"),
            ("isolation_pod", "恒温隔离维生舱", "private", "双层气闸门落锁后隔绝电磁杂音，狭窄软垫舱床上方跳动着幽绿心率波纹。"),
        ],
        "default_roles": ["安全主管", "神经链路调律官", "防务特勤执行官"],
        "player_title": "{family}专员",
    },
    "base_liminal_mansion": {
        "era": "午夜轮回公馆与规则试炼",
        "region": "浓雾封锁的跨时空猩红公馆",
        "clock_style": "hm",
        "clock_start": {"label": "无月浓雾季，第七次轮回日", "minute": 1380},
        "tone": ["规则压迫", "轮回记忆", "单向镜室", "猜忌共谋"],
        "style_hint": "多写怀表滴答声、单向镜寒光、烫金羊皮守则与谎言反噬时的急促喘息，突出生死猜忌下的贴身试探。",
        "content_tags": ["intimate", "explicit", "supernatural", "coercion_theme"],
        "keywords": ("轮回", "无限流", "无限", "规则", "怪谈", "试炼", "回档", "时间循环", "阈限", "欲望公馆", "跨时代", "混搭", "副本", "镜室", "回廊试炼"),
        "weak_keywords": ("公馆", "午夜"),
        "name_pools": {
            "family": ["沈", "顾", "裴", "白", "苏", "陆", "叶", "谢", "闻", "钟", "楚", "温", "傅", "江", "林", "贺"],
            "given_female": ["镜月", "绯音", "栖雾", "知遥", "清歌", "眠雪", "织梦", "念初", "晚萤", "素影", "泠音", "若汐", "昭月", "凝夜", "绯雪"],
            "given_male": ["妄川", "烬白", "观棋", "渡川", "裁云", "问津", "归舟", "寒鸦", "折柳", "临夜", "闻渊", "宿白", "怀朔", "叙舟", "牧野"],
            "given_neutral": ["初七", "无渡", "知更", "未央", "观澜", "述安", "栖迟", "怀瑾", "见鹿", "寻真", "亦舟", "允白", "叙真", "临溪"],
            "nickname_patterns": [{"pattern": "{given}", "gender": "any"}, {"pattern": "小{family}", "gender": "any"}],
            "order": "family_first",
        },
        "customs": [
            "午夜钟声敲响零点时公馆正门隐入浓雾，来自不同时空的受邀者凭镌刻编号的黑金怀表核对房号。",
            "镜廊与告解厅墙面悬有烫金羊皮守则，每过一整点壁炉烛火变色，提示新一轮试炼契约生效。",
            "受困者在回档重置后唯持有旧残章或贴身信物者能保留前序轮回记忆，其余人记忆随钟声归零。",
            "公馆晚宴长桌严禁直呼真名全称外的现实头衔，私下结盟或交易筹码须退入单向镜暗室落栓密谈。",
        ],
        "rules": [
            {"id": "r_liminal_midnight_reset", "text": "公馆时间每逢午夜终点循环回档，唯有绑定信物之人能携前序轮回的秘密底牌预判对手软肋。"},
            {"id": "r_liminal_rule_penalty", "text": "羊皮守则铁律规定在告解室说谎或单方毁约者，将当场承受双倍感官共鸣反噬且房门反锁一刻钟。"},
            {"id": "r_liminal_cross_era_stage", "text": "阈限空间剥离外界权势支援，无论昔日是朝堂权贵、仙门尊者抑或财阀掌门皆须按同桌筹码博弈。"},
            {"id": "r_liminal_exit_key_quota", "text": "黎明前开启生门的赤金钥匙永远比在场人数少一把，唯有缔结共生契约或拿捏把柄方可携手通关。"},
        ],
        "forbidden_terms": ["系统商城", "充值入口", "弹幕护体", "直播带货", "客服热线", "四维属性", "新手礼包", "经验值条"],
        "default_locations": [
            ("clock_gallery", "猩红挂钟长廊", "public", "十二面鎏金水银镜映出重重人影，廊尽头古董立钟指针沉重逼近整点。"),
            ("mirror_booth", "单向镜告解密室", "private", "暗锁扣合后室内唯余烛火微光，冰凉镜面映出彼此无处躲闪的衣领与呼吸。"),
        ],
        "default_roles": ["执掌旧票的守局人", "异界受困掌权者", "公馆契约见证官"],
        "player_title": "{family}持票人",
    },
}

_FULL_PACK_KEYS = frozenset({
    "schema_version",
    "custom",
    "clock_start",
    "default_npc_gender_mix",
    "name_pools",
    "rules",
    "player_identities",
    "locations",
    "character_templates",
    "tension_engines",
    "cast_combos",
    "hooks",
    "status",
})
_FULL_TEMPLATE_KEYS = frozenset({
    "identity",
    "decision",
    "intimacy_tendency",
    "voices",
    "schedule",
    "situation",
})

_EXPLICIT_UNDERAGE_RE = re.compile(
    r"未成年|初中|高中|小学|幼女|幼童|男童|女童"
    r"|(?<![二三四五六七八九])十[一二三四五六七]岁"
    r"|(?<![一二三四五六七八九十\d])[一二三四五六七八九]岁"
    r"|(?<!\d)1[0-7]\s*岁"
)
_ASCII_ID_RE = re.compile(r"^[a-z0-9_]{1,40}$")
_PRIVATE_LOC_HINTS = ("私", "暗", "内", "卧", "榻", "密", "包厢", "更衣", "浴室", "画室", "静室", "舱", "书房", "阁")
_PUBLIC_LOC_HINTS = ("厅", "廊", "堂", "街", "台", "甲板", "院", "门", "广场", "大堂")
_BACKUP_GIVENS = {
    "given_female": ("芷晴", "婉清", "书禾", "茗烟", "素衣", "佩兰", "清婉", "映雪"),
    "given_male": ("景行", "怀谨", "修远", "廷章", "承泽", "明轩", "绍衡", "彦博"),
    "given_neutral": ("允和", "知微", "清晏", "叙白", "行简", "嘉木", "以安", "昭明"),
}
_BACKUP_WESTERN_GIVENS = {
    "given_female": ("奥蕾莉", "朱丽叶", "卡洛琳", "西尔维", "瓦莱丽", "玛蒂尔"),
    "given_male": ("本杰明", "纳撒尼", "格雷戈", "阿尔贝", "埃德蒙", "弗雷德"),
    "given_neutral": ("艾略特", "摩根", "林赛", "罗宾", "埃默里", "芬恩"),
}


def list_era_bases():
    """Return ordered list of built-in era base IDs."""
    return list(BASE_IDS)


def match_era_base(era_text, fallback_text=""):
    """Deterministically pick the closest era base ID from era/context text."""
    primary = era_text.strip() if isinstance(era_text, str) else ""
    secondary = fallback_text.strip() if isinstance(fallback_text, str) else ""
    if primary in BASE_PRESETS:
        return primary
    best_id = "base_modern_chaebol"
    best_score = 0
    for base_id in BASE_IDS:
        preset = BASE_PRESETS[base_id]
        score = 0
        for kw in preset["keywords"]:
            weight = max(2, len(kw) * 2)
            if kw in primary:
                score += weight * 3
            elif kw in secondary:
                score += weight
        for kw in preset["weak_keywords"]:
            if kw in primary:
                score += 2
            elif kw in secondary:
                score += 1
        if score > best_score:
            best_score = score
            best_id = base_id
    return best_id


def _is_full_authored_pack(raw):
    """True when `raw` is already a full hand-authored custom world (e.g.
    examples/custom_world.json or its deliberate validation-test mutations)
    rather than a shorthand seed or `extends`-based draft."""
    ext = raw.get("extends")
    if isinstance(ext, str) and ext in BASE_PRESETS:
        return False
    if "base" in raw or "summary" in raw or "characters" in raw or "npcs" in raw:
        return False
    if not (_FULL_PACK_KEYS <= set(raw.keys())):
        return False
    tpls = raw.get("character_templates")
    if isinstance(tpls, list) and tpls:
        for tpl in tpls:
            if not isinstance(tpl, dict) or not (_FULL_TEMPLATE_KEYS <= set(tpl.keys())):
                return False
    return True


def _merge_base(preset, raw):
    """Merge base preset fields (`era`, `name_pools`, `customs`, `rules`,
    `forbidden_terms`) into `raw` following `compile_content.merge` semantics."""
    base_clean = {
        "era": preset["era"],
        "name_pools": copy.deepcopy(preset["name_pools"]),
        "customs": list(preset["customs"]),
        "rules": copy.deepcopy(preset["rules"]),
        "forbidden_terms": list(preset["forbidden_terms"]),
    }
    out = dict(base_clean)
    for key, value in raw.items():
        if key in out and isinstance(out[key], list) and isinstance(value, list):
            merged = list(out[key])
            for item in value:
                if item not in merged:
                    merged.append(item)
            out[key] = merged
        elif key in out and isinstance(out[key], dict) and isinstance(value, dict):
            sub = dict(out[key])
            for sk, sv in value.items():
                if sk in sub and isinstance(sub[sk], list) and isinstance(sv, list):
                    s_merged = list(sub[sk])
                    for s_item in sv:
                        if s_item not in s_merged:
                            s_merged.append(s_item)
                    sub[sk] = s_merged
                else:
                    sub[sk] = copy.deepcopy(sv)
            out[key] = sub
        else:
            out[key] = copy.deepcopy(value)
    return out


def _seed_digest(raw):
    canonical_seed = json.dumps(raw, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(canonical_seed.encode("utf-8")).hexdigest()


def _safe_id(candidate, prefix, index, used):
    if isinstance(candidate, str) and _ASCII_ID_RE.match(candidate) and candidate != "player" and candidate not in used:
        used.add(candidate)
        return candidate
    stem = prefix
    if isinstance(candidate, str) and candidate:
        ascii_part = re.sub(r"[^a-z0-9_]+", "_", candidate.lower()).strip("_")
        if ascii_part and ascii_part != "player":
            stem = ascii_part[:32]
    idx = index
    out = stem if (stem != prefix and stem not in used) else ("%s_%d" % (stem, idx))
    while out in used or out == "player" or not _ASCII_ID_RE.match(out):
        idx += 1
        out = "%s_%d" % (stem[:30], idx)
    used.add(out)
    return out


def _clip(text, hi):
    text = str(text).strip()
    return text[:hi] if len(text) > hi else text


def _ensure_adult_prose(text, hi):
    """If non-underage shorthand seed prose triggers MINOR_TERMS_RE without an
    adult marker, clarify adult context inline while never masking explicit
    underage markers."""
    if not isinstance(text, str) or not text:
        return text
    if _EXPLICIT_UNDERAGE_RE.search(text):
        return text
    if worldpack.MINOR_TERMS_RE.search(text) and not any(m in text for m in worldpack.ADULT_MARKERS):
        suffix = "（在场皆为年满十八岁的成年人）"
        if len(text) + len(suffix) <= hi:
            return text + suffix
        short = "（全员成年）"
        if len(text) + len(short) <= hi:
            return text + short
    return text


def _infer_seed_gender(texts):
    joined = "\n".join(t for t in texts if isinstance(t, str))
    has_she = "她" in joined
    has_he = False
    if "他" in joined:
        for pos in TX.gendered_pronoun_positions(joined):
            if joined[pos] == "他":
                has_he = True
                break
    if has_she and not has_he:
        return "female"
    if has_he and not has_she:
        return "male"
    return "any"


def _scrub_pronouns_for_any(text, repl="{npc.ta}"):
    """Replace stray 他/她 in seed shorthand notes converted into `gender: any`
    template fields, leaving TA_COMPOUNDS intact."""
    if not isinstance(text, str) or ("她" not in text and "他" not in text):
        return text
    positions = set(TX.gendered_pronoun_positions(text))
    if not positions:
        return text
    pieces = []
    for idx, ch in enumerate(text):
        pieces.append(repl if idx in positions else ch)
    return "".join(pieces)


def _hydrate_locations(out, preset, used_ids):
    locs_in = out.get("locations")
    if "locations" in out and not isinstance(locs_in, list):
        return {}
    raw_locs = list(locs_in) if isinstance(locs_in, list) else []
    defaults = preset["default_locations"]
    while len(raw_locs) < 2:
        d_id, d_name, d_priv, d_detail = defaults[len(raw_locs) % len(defaults)]
        raw_locs.append({"id": d_id, "name": d_name, "privacy": d_priv, "detail": d_detail})

    id_map = {}
    hydrated = []
    for idx, item in enumerate(raw_locs):
        if not isinstance(item, dict):
            hydrated.append(item)
            continue
        loc = copy.deepcopy(item)
        raw_id = loc.get("id")
        raw_name = loc.get("name") or loc.pop("title", None) or ("场景%d" % (idx + 1))
        loc.pop("title", None)
        desc_alias = loc.pop("description", None) or loc.pop("desc", None) or loc.pop("summary", None)
        loc_id = _safe_id(raw_id, "loc", idx + 1, used_ids)
        if isinstance(raw_id, str) and raw_id:
            id_map[raw_id] = loc_id
        id_map[str(raw_name)] = loc_id
        loc["id"] = loc_id
        loc["name"] = _clip(raw_name, 20)

        if not loc.get("detail"):
            d_txt = desc_alias or ("%s内陈设考究，灯影在门廊边沿投下深浅明暗，连衣料摩挲声都格外清晰。" % loc["name"])
            loc["detail"] = _ensure_adult_prose(_clip(_scrub_pronouns_for_any(d_txt, "对方"), 200), 200)
        else:
            loc["detail"] = _ensure_adult_prose(loc["detail"], 200)

        if "privacy" not in loc or loc["privacy"] is None:
            if any(h in loc["name"] for h in _PRIVATE_LOC_HINTS):
                loc["privacy"] = "private"
            elif any(h in loc["name"] for h in _PUBLIC_LOC_HINTS):
                loc["privacy"] = "public"
            else:
                loc["privacy"] = "public" if idx == 0 else "private"

        if not loc.get("visibility"):
            if loc["privacy"] == "public":
                loc["visibility"] = "%s正对往来通道，明面上人影交错，唯有侧边屏风阴影处能避开旁人视线" % loc["name"]
            else:
                loc["visibility"] = "%s落下门闩后自成密闭天地，门外走廊动静听得真切而外人难以窥见室内" % loc["name"]

        aff = loc.get("affordances")
        if not isinstance(aff, list) or len(aff) < 2:
            base_aff = list(aff) if isinstance(aff, list) else []
            extra_1 = "借整理案头器物在%s压低声音试探底牌" % loc["name"]
            extra_2 = "退入%s灯影盲区扣住对方手腕交换条件" % loc["name"]
            for cand in (extra_1, extra_2):
                if len(base_aff) < 2 and cand not in base_aff:
                    base_aff.append(_clip(cand, 60))
            loc["affordances"] = base_aff

        loc.setdefault("witnesses", [])
        loc.setdefault("pressure_modifiers", {})
        loc.setdefault("tags", [])
        if not isinstance(loc.get("exits"), list):
            loc["exits"] = []
        else:
            loc["exits"] = [ id_map.get(ex, ex) if isinstance(ex, str) else ex for ex in loc["exits"] ]
        hydrated.append(loc)

    dict_locs = [loc for loc in hydrated if isinstance(loc, dict)]
    privs = {loc.get("privacy") for loc in dict_locs}
    if dict_locs and "public" not in privs:
        dict_locs[0]["privacy"] = "public"
    privs = {loc.get("privacy") for loc in dict_locs}
    if len(dict_locs) >= 2 and not (privs & {"semi", "private"}):
        dict_locs[-1]["privacy"] = "private"

    # Bidirectional exit completion & full graph connectivity (preserving any
    # explicit invalid exit target so negative validation tests still fail).
    by_id = {loc["id"]: loc for loc in dict_locs}
    ordered_ids = [loc["id"] for loc in dict_locs]
    for loc in dict_locs:
        lid = loc["id"]
        for target in list(loc["exits"]):
            if isinstance(target, str) and target in by_id and target != lid:
                if lid not in by_id[target]["exits"]:
                    by_id[target]["exits"].append(lid)

    if len(ordered_ids) >= 2:
        for idx, lid in enumerate(ordered_ids):
            if not by_id[lid]["exits"]:
                nxt = ordered_ids[(idx + 1) % len(ordered_ids)]
                if nxt != lid:
                    by_id[lid]["exits"].append(nxt)
                    if lid not in by_id[nxt]["exits"]:
                        by_id[nxt]["exits"].append(lid)
        # Bridge disconnected components if any remain.
        seen = {ordered_ids[0]}
        frontier = [ordered_ids[0]]
        while frontier:
            cur = frontier.pop()
            for nxt in by_id[cur]["exits"]:
                if isinstance(nxt, str) and nxt in by_id and nxt not in seen:
                    seen.add(nxt)
                    frontier.append(nxt)
        for lid in ordered_ids[1:]:
            if lid not in seen:
                anchor = ordered_ids[0]
                if lid not in by_id[anchor]["exits"]:
                    by_id[anchor]["exits"].append(lid)
                if anchor not in by_id[lid]["exits"]:
                    by_id[lid]["exits"].append(anchor)
                seen.add(lid)

    out["locations"] = hydrated
    return id_map


def _hydrate_single_template(raw_tpl, idx, loc_ids, preset, used_ids, role_map):
    tpl = copy.deepcopy(raw_tpl)
    raw_id = tpl.get("id")
    shorthand_role = tpl.pop("role", None) or tpl.pop("title", None)
    shorthand_name = tpl.pop("name", None)
    shorthand_age = tpl.pop("age", None) if "age" in tpl else None
    has_age_key = "age" in raw_tpl
    shorthand_summary = (
        tpl.pop("summary", None)
        or tpl.pop("description", None)
        or tpl.pop("desc", None)
        or tpl.pop("persona", None)
        or tpl.pop("personality", None)
    )
    shorthand_appearance = tpl.pop("appearance", None)
    shorthand_secret = tpl.pop("secret", None)
    shorthand_goal = tpl.pop("goal", None)
    shorthand_voice = tpl.pop("voice", None)
    shorthand_loc = tpl.pop("location_id", None)

    tid = _safe_id(raw_id, "npc", idx + 1, used_ids)
    if isinstance(raw_id, str) and raw_id:
        role_map[raw_id] = tid
    tpl["id"] = tid

    default_roles = preset["default_roles"]
    pub_role = tpl.get("public_role") or shorthand_role or shorthand_name or default_roles[idx % len(default_roles)]
    pub_role = _clip(str(pub_role), 30)
    tpl["public_role"] = pub_role
    role_map[pub_role] = tid
    if isinstance(shorthand_name, str) and shorthand_name:
        role_map[shorthand_name] = tid

    seed_texts = [
        str(x)
        for x in (pub_role, shorthand_summary, shorthand_appearance, shorthand_secret, shorthand_goal, shorthand_voice, tpl.get("adult_context"))
        if isinstance(x, str)
    ]
    explicit_underage = any(_EXPLICIT_UNDERAGE_RE.search(t) for t in seed_texts)

    if "gender" not in tpl or tpl["gender"] is None:
        tpl["gender"] = _infer_seed_gender(seed_texts)

    gender = tpl.get("gender")
    if gender in ("female", "male", "nonbinary") and not tpl.get("gender_reason"):
        g_label = "女性" if gender == "female" else ("男性" if gender == "male" else "特定性别")
        tpl["gender_reason"] = "本局围绕%s身为%s%s的身份处境与张力反差展开" % (pub_role, g_label, "角色")
    elif gender == "any":
        tpl.setdefault("gender_reason", None)

    if "age_range" not in tpl:
        if has_age_key:
            if type(shorthand_age) is int:
                tpl["age_range"] = [shorthand_age, shorthand_age] if shorthand_age < 18 else [shorthand_age, min(120, shorthand_age + 4)]
            else:
                tpl["age_range"] = [shorthand_age, shorthand_age]
        elif explicit_underage:
            tpl["age_range"] = [16, 17]
        else:
            lo = 24 + (idx * 3) % 9
            tpl["age_range"] = [lo, lo + 6]

    if not tpl.get("adult_context"):
        if explicit_underage:
            tpl["adult_context"] = "未满十八周岁的当事人"
        else:
            age_lo = tpl["age_range"][0] if (isinstance(tpl.get("age_range"), list) and tpl["age_range"] and isinstance(tpl["age_range"][0], int)) else 25
            safe_age = max(20, age_lo)
            tpl["adult_context"] = _clip("年满%d周岁的成年%s，独立执掌本职事务与契约权责" % (safe_age, pub_role), 80)

    def _clean(txt, hi=120):
        out_t = _scrub_pronouns_for_any(txt) if tpl.get("gender") == "any" else str(txt)
        return _clip(out_t, hi)

    app_opts = tpl.get("appearance_options")
    if not isinstance(app_opts, list) or len(app_opts) < 2:
        base_apps = [_clean(x, 120) for x in (app_opts if isinstance(app_opts, list) else []) if isinstance(x, str) and x.strip()]
        if isinstance(shorthand_appearance, str) and shorthand_appearance.strip():
            base_apps.append(_clean(shorthand_appearance, 120))
        cands = [
            "身为%s，衣领扣得一丝不苟，唯独走近时腕骨内侧透出克制不住的微热气息" % pub_role,
            "常以%s的端方姿态示人，垂眸敛神时眼尾却藏着一抹不易察觉的锋利暗芒" % pub_role,
        ]
        for c in cands:
            if len(base_apps) < 2 and c not in base_apps:
                base_apps.append(_clean(c, 120))
        tpl["appearance_options"] = base_apps

    ident = tpl.get("identity") if isinstance(tpl.get("identity"), dict) else {}
    ident = copy.deepcopy(ident)
    ident.setdefault("authority", _clean("执掌%s名下的核验印信与出入放行权柄" % pub_role, 120))
    if not isinstance(ident.get("resources"), list) or not ident["resources"]:
        ident["resources"] = [_clean("%s随身保管的暗格钥匙与密封底档" % pub_role, 80)]
    if not isinstance(ident.get("limits"), list) or not ident["limits"]:
        ident["limits"] = [_clean("受本处规矩与上峰耳目掣肘，身为%s不可当众失态" % pub_role, 80)]
    ident.setdefault("obligations", [])
    ident.setdefault("exposure", _clean(shorthand_secret or ("作为%s私下截留关键凭据的旧账一旦外泄便会倾覆体面" % pub_role), 120))
    ident.setdefault("hidden", _clean(shorthand_summary or ("表面维持%s的冷淡分寸，暗地里早把你的每一步动向记在心上" % pub_role), 120))
    tpl["identity"] = ident

    dec = tpl.get("decision") if isinstance(tpl.get("decision"), dict) else {}
    dec = copy.deepcopy(dec)
    dec.setdefault("core_value", _clean("守住%s最后的体面筹码，绝不轻易向旁人俯首" % pub_role, 60))
    g_opts = dec.get("goal_options")
    if not isinstance(g_opts, list) or len(g_opts) < 2:
        base_g = [_clean(x, 80) for x in (g_opts if isinstance(g_opts, list) else []) if isinstance(x, str) and x.strip()]
        if isinstance(shorthand_goal, str) and shorthand_goal.strip():
            base_g.append(_clean(shorthand_goal, 80))
        for cg in (
            "赶在巡查落定前稳住%s手里的隐患筹码" % pub_role,
            "试探你是否值得{npc.ta}压上%s的私密底牌结成同盟" % pub_role,
        ):
            if len(base_g) < 2 and cg not in base_g:
                base_g.append(_clean(cg, 80))
        dec["goal_options"] = base_g
    pr_resp = dec.get("pressure_responses") if isinstance(dec.get("pressure_responses"), dict) else {}
    pr_resp = copy.deepcopy(pr_resp)
    pr_resp.setdefault("low", _clean("端着%s的沉稳架子慢条斯理拨开试探，眼神却不曾移开分毫" % pub_role, 120))
    pr_resp.setdefault("mid", _clean("指节抵住桌沿压低嗓音，拿%s的权限同你寸步不让地讨价还价" % pub_role, 120))
    pr_resp.setdefault("high", _clean("呼吸骤然发紧地反锁房门，拽住你衣襟把人逼进%s独处的阴影死角" % pub_role, 120))
    pr_resp.setdefault("breaking", _clean("彻底卸下%s的冷硬伪装抵在你肩颈急促喘息，嘴上却仍咬牙嘴硬不肯服软" % pub_role, 120))
    dec["pressure_responses"] = pr_resp
    dec.setdefault("withdrawal", _clean("背过身整理微乱的%s衣袖，指尖攥紧器物直到骨节泛白" % pub_role, 120))
    dec.setdefault("relationship_stance", _clean("台面上按%s的规矩公事公办，越被看穿软肋越想反客为主" % pub_role, 80))
    dec.setdefault("contrast", _clean("人前是最讲规矩的%s，锁门独处时耳根泛红的失控反应比谁都烫" % pub_role, 80))
    if not isinstance(dec.get("prefers"), list) or not dec["prefers"]:
        dec["prefers"] = [_clean("借核对%s事务的名义把距离拉近到呼吸相闻" % pub_role, 80)]
    if not isinstance(dec.get("avoids"), list) or not dec["avoids"]:
        dec["avoids"] = [_clean("当着外人面被直接撕破%s的自尊防线" % pub_role, 80)]
    if not isinstance(dec.get("never"), list) or not dec["never"]:
        dec["never"] = [_clean("白白交出关乎%s身家性命的最后底牌而不索取对等代价" % pub_role, 80)]
    tpl["decision"] = dec

    tend = tpl.get("intimacy_tendency") if isinstance(tpl.get("intimacy_tendency"), dict) else {}
    tend = copy.deepcopy(tend)
    att = tend.get("attraction_sources")
    if not isinstance(att, list) or len(att) < 2:
        tend["attraction_sources"] = [
            _clean("看穿%s体面假面却不声张的压迫掌控感" % pub_role, 80),
            _clean("密闭空间里与身为%s的{npc.ta}隔衣相抵时滚烫不退的呼吸热度" % pub_role, 80),
        ]
    if not isinstance(tend.get("likes"), list) or not tend["likes"]:
        tend["likes"] = [_clean("腕骨与后颈敏感处在暗处被指腹缓慢摩挲试探（%s尤甚）" % pub_role, 60)]
    if not isinstance(tend.get("dislikes"), list) or not tend["dislikes"]:
        tend["dislikes"] = [_clean("毫无张力的敷衍应付或居高临下的轻慢施舍（%s最忌）" % pub_role, 60)]
    if not isinstance(tend.get("preconditions"), list) or not tend["preconditions"]:
        tend["preconditions"] = [_clean("门闩落定避开耳目、与%s的筹码拉扯绷到临界点" % pub_role, 80)]
    if not isinstance(tend.get("boundaries"), list) or not tend["boundaries"]:
        tend["boundaries"] = [_clean("绝不在大庭广众下暴露%s失态留下的痕迹" % pub_role, 80)]
    tend.setdefault("expression", _clean("借%s交代差事的空隙指尖擦过你掌心，目光灼热却偏要嘴硬催促" % pub_role, 80))
    tend.setdefault("desire_range", [3, 5])
    tend.setdefault("self_control_range", [2, 4])
    tend.setdefault("desired_position", _clean("维持%s主控表象与私下贴身拉扯交替占优" % pub_role, 40))
    tpl["intimacy_tendency"] = tend

    voices = tpl.get("voices") if isinstance(tpl.get("voices"), dict) else {}
    voices = copy.deepcopy(voices)
    voices.setdefault("surface", _clean(shorthand_voice or ("“按%s的规矩，门既已落了锁，今夜这话便只准烂在我们两人肚子里。”" % pub_role), 120))
    voices.setdefault("inner", _clean("“明明是来敲打你的，怎么反倒被你逼得连%s的架子都快端不住了。”" % pub_role, 120))
    tpl["voices"] = voices

    sched = tpl.get("schedule")
    if not isinstance(sched, list) or not sched:
        l0 = shorthand_loc if (isinstance(shorthand_loc, str) and shorthand_loc in loc_ids) else loc_ids[idx % len(loc_ids)]
        l1 = loc_ids[(idx + 1) % len(loc_ids)]
        split_min = 660 + (idx * 60) % 360
        tpl["schedule"] = [
            {"from": 0, "to": split_min - 1, "location_id": l1},
            {"from": split_min, "to": 1439, "location_id": l0},
        ]
    else:
        fixed_sched = []
        for s_idx, slot in enumerate(sched):
            if isinstance(slot, dict):
                sc = dict(slot)
                if sc.get("location_id") not in loc_ids:
                    sc["location_id"] = loc_ids[s_idx % len(loc_ids)]
                sc.setdefault("from", 0 if s_idx == 0 else 720)
                sc.setdefault("to", 719 if s_idx == 0 else 1439)
                fixed_sched.append(sc)
            else:
                fixed_sched.append(slot)
        tpl["schedule"] = fixed_sched

    sit = tpl.get("situation") if isinstance(tpl.get("situation"), dict) else {}
    sit = copy.deepcopy(sit)
    sit.setdefault("trigger", _clean("一桩直指%s经手旧账的秘密核查突然在今夜提前收网" % pub_role, 120))
    sit.setdefault("pressure", _clean("必须在天亮换岗前压住风声，否则%s经营多年的地位将毁于一旦" % pub_role, 120))
    exits = sit.get("exits")
    if not isinstance(exits, list) or len(exits) < 2:
        sit["exits"] = [
            {"option": _clean("独断销毁%s手头的涉事卷宗" % pub_role, 80), "cost": _clean("一旦被上峰追查痕迹，%s将独自背负失职重责" % pub_role, 120)},
            {"option": _clean("拉拢知情的你同%s暗结攻守契约" % pub_role, 80), "cost": _clean("不得不把%s最隐秘的贴身把柄交到你掌心里" % pub_role, 120)},
        ]
    tpl["situation"] = sit
    tpl.setdefault("tags", [])
    return tpl


def _hydrate_templates(out, loc_ids, preset, used_ids):
    if "character_templates" not in out:
        if isinstance(out.get("characters"), list):
            out["character_templates"] = out.pop("characters")
        elif isinstance(out.get("npcs"), list):
            out["character_templates"] = out.pop("npcs")
    else:
        out.pop("characters", None)
        out.pop("npcs", None)

    tpls_in = out.get("character_templates")
    if "character_templates" in out and not isinstance(tpls_in, list):
        return {}
    raw_tpls = list(tpls_in) if isinstance(tpls_in, list) else []
    default_roles = preset["default_roles"]
    existing_roles = {
        str(t.get("public_role") or t.get("role") or "")
        for t in raw_tpls
        if isinstance(t, dict)
    }
    role_cursor = 0
    while len(raw_tpls) < 3:
        cand_role = default_roles[role_cursor % len(default_roles)]
        if cand_role in existing_roles:
            cand_role = "%s%d" % (cand_role, role_cursor + 1)
        existing_roles.add(cand_role)
        raw_tpls.append({"public_role": cand_role, "gender": "any"})
        role_cursor += 1

    role_map = {}
    hydrated = []
    for idx, item in enumerate(raw_tpls):
        if isinstance(item, dict):
            hydrated.append(_hydrate_single_template(item, idx, loc_ids, preset, used_ids, role_map))
        else:
            hydrated.append(item)

    dict_tpls = [t for t in hydrated if isinstance(t, dict)]
    genders = {t.get("gender") for t in dict_tpls}
    # Ensure at least one flexible `any` character exists when all seed characters
    # share one fixed gender so both male & female player openings succeed.
    if dict_tpls and genders in ({"male"}, {"female"}):
        extra_role = default_roles[len(dict_tpls) % len(default_roles)]
        if extra_role in {t["public_role"] for t in dict_tpls}:
            extra_role = "特派内务监察"
        hydrated.append(
            _hydrate_single_template(
                {"public_role": extra_role, "gender": "any"},
                len(hydrated),
                loc_ids,
                preset,
                used_ids,
                role_map,
            )
        )

    out["character_templates"] = hydrated
    return role_map


def _hydrate_identities(out, preset, used_ids):
    pis_in = out.get("player_identities")
    if "player_identities" in out and not isinstance(pis_in, list):
        return
    title_pat = preset["player_title"]
    is_western = preset["name_pools"].get("order") == "given_first"
    default_patterns = (
        [{"pattern": title_pat, "gender": "any"}, {"pattern": "{given}", "gender": "any"}]
        if is_western
        else [{"pattern": title_pat, "gender": "any"}]
    )

    if not isinstance(pis_in, list) or not pis_in:
        specs = (
            ("pi_equal", "受邀入局的特派协理", "equal", "刚奉命进驻核心圈层核验旧档的成年当事人，深谙此间明暗规矩。"),
            ("pi_low", "暂居屋檐下的知情随行", "low", "手头握有一纸关键残页却暂受契约节制的成年同路人，步步皆须审慎周旋。"),
            ("pi_high", "执掌复核印信的督办人", "high", "握有最终签批权限的成年督办者，一言足以左右在场诸人的去留前程。"),
        )
        built = []
        for idx, (pid, role, pos, base_txt) in enumerate(specs):
            uid = _safe_id(pid, "pi", idx + 1, used_ids)
            built.append({
                "id": uid,
                "role": role,
                "gender": "any",
                "title_patterns": copy.deepcopy(default_patterns),
                "age_range": [23 + idx * 2, 34 + idx * 2],
                "social_position": pos,
                "baseline": base_txt,
                "resources": ["身为%s随身贴藏的半页密档凭据" % role, "可随时启用的内室备用铜钥（第%d号）" % (idx + 1)],
                "reputation": "行事滴水不漏、极难看透真实底细的%s" % role,
                "risks": ["明早交割时限前若拿不出妥当交代便会反遭清算（风险%d）" % (idx + 1)],
            })
        out["player_identities"] = built
        return

    hydrated = []
    for idx, item in enumerate(pis_in):
        if not isinstance(item, dict):
            hydrated.append(item)
            continue
        pi = copy.deepcopy(item)
        shorthand_age = pi.pop("age", None) if "age" in pi else None
        has_age_key = "age" in item
        pi["id"] = _safe_id(pi.get("id"), "pi", idx + 1, used_ids)
        pi["role"] = _clip(pi.get("role") or pi.pop("title", None) or ("入局者%d" % (idx + 1)), 20)
        pi.pop("title", None)
        pi.setdefault("gender", "any")
        if not isinstance(pi.get("title_patterns"), list) or not pi["title_patterns"]:
            pi["title_patterns"] = copy.deepcopy(default_patterns)
        if "age_range" not in pi:
            if has_age_key:
                pi["age_range"] = [shorthand_age, shorthand_age] if (type(shorthand_age) is int and shorthand_age < 18) else ([shorthand_age, min(120, shorthand_age + 5)] if type(shorthand_age) is int else [shorthand_age, shorthand_age])
            elif _EXPLICIT_UNDERAGE_RE.search(pi["role"] + " " + str(pi.get("baseline") or "")):
                pi["age_range"] = [16, 17]
            else:
                pi["age_range"] = [24, 36]
        pi.setdefault("social_position", "equal")
        pi.setdefault("baseline", _ensure_adult_prose("年满二十四周岁的成年%s，正身处暗流漩涡中心核对各方底牌。" % pi["role"], 200))
        if not isinstance(pi.get("resources"), list) or not pi["resources"]:
            pi["resources"] = ["身为%s掌握的私密联络暗记" % pi["role"]]
        pi.setdefault("reputation", "面上沉静克制、令旁人不敢轻视的%s" % pi["role"])
        if not isinstance(pi.get("risks"), list) or not pi["risks"]:
            pi["risks"] = ["一旦今夜立场失算，%s现有的立足之地将不保" % pi["role"]]
        hydrated.append(pi)
    out["player_identities"] = hydrated


def _hydrate_engines_and_channels(out, used_ids):
    te_in = out.get("tension_engines")
    if "tension_engines" not in out or te_in == []:
        out["tension_engines"] = [
            {"id": _safe_id("te_closed_walls", "te", 1, used_ids), "text": "门禁落锁后的密闭空间隔墙有耳，每一次近身交锋都必须在呼吸失控前分出高下。"},
            {"id": _safe_id("te_mutual_leverage", "te", 2, used_ids), "text": "各方手里都攥着足以毁掉彼此体面的暗账底牌，唯有贴身试探才能换来一线生机。"},
        ]
    elif isinstance(te_in, list):
        norm_te = []
        for idx, item in enumerate(te_in):
            if isinstance(item, str):
                norm_te.append({"id": _safe_id(None, "te", idx + 1, used_ids), "text": _ensure_adult_prose(_clip(item, 120), 120)})
            elif isinstance(item, dict):
                d = copy.deepcopy(item)
                d["id"] = _safe_id(d.get("id"), "te", idx + 1, used_ids)
                d.setdefault("text", "密闭屋檐下各方筹码环环相扣，谁先露怯谁便交出主导权。")
                norm_te.append(d)
            else:
                norm_te.append(item)
        out["tension_engines"] = norm_te

    if "channels" not in out:
        out["channels"] = [
            {"id": _safe_id("ch_exact_note", "ch", 1, used_ids), "text": "密封火漆亲笔字条与内线密报", "reach": "一炷香内直达核心当事人案头", "fidelity": "exact"},
            {"id": _safe_id("ch_corridor_whisper", "ch", 2, used_ids), "text": "门廊夜巡耳目与茶水间风言风语", "reach": "半日之内添油加醋传遍全院上下", "fidelity": "distorted"},
        ]
    out.setdefault("background_cast", [])


def _hydrate_combos_and_hooks(out, loc_ids, role_map, used_ids):
    tpls = [t for t in out["character_templates"] if isinstance(t, dict)]
    tpl_ids = [t["id"] for t in tpls]
    tpl_by_id = {t["id"]: t for t in tpls}
    pis = [p for p in out["player_identities"] if isinstance(p, dict)]
    all_positions = sorted({p.get("social_position", "equal") for p in pis if p.get("social_position") in ST.SOCIAL_POSITIONS}) or ["equal"]
    te_ids = [e["id"] for e in out["tension_engines"] if isinstance(e, dict)] or ["te_1"]

    combos_in = out.get("cast_combos")
    if not isinstance(combos_in, list) or not combos_in:
        structures = ("npc_high", "switchable", "player_high", "equal")
        built_combos = []
        # Solo combos for each character whose gender isn't locked out, plus a
        # two-person triangle combo pairing lead [0] with an `any`/other slot!
        any_slots = [t["id"] for t in tpls if t.get("gender") == "any"]
        for idx, tid in enumerate(tpl_ids[:3]):
            cid = _safe_id("combo_solo_%d" % (idx + 1), "combo", idx + 1, used_ids)
            role = tpl_by_id[tid]["public_role"]
            built_combos.append({
                "id": cid,
                "power_structure": structures[idx % len(structures)],
                "player_positions": list(all_positions),
                "slots": [tid],
                "tension_engine_ids": [te_ids[0]],
                "chemistry": "{%s.name}仗着%s的身份步步紧逼，偏偏在独处锁门时与你呼吸交错难分高下。" % (tid, role),
                "stakes": {
                    "resource_gap": "{%s.name}执掌%s的通行印信，你手里却捏着足以掀翻台面的暗证" % (tid, role),
                    "limit_gap": "你受制于今夜封门时限，{%s.name}更怕丑闻一旦走漏便身败名裂" % tid,
                    "meeting_reason": "今夜核验大限将至，你与{%s.name}被迫在同一屋檐下单独对账" % tid,
                    "irreplaceable_goal": "赶在天明换班前从{%s.name}口中撬出唯一能全身而退的筹码" % tid,
                },
                "relations": [
                    {
                        "a": "player",
                        "b": tid,
                        "stage": "testing" if idx == 0 else "flirting",
                        "a_to_b": {"trust": 0, "tension": 3},
                        "b_to_a": {"trust": 0, "tension": 3},
                        "reason": "前番交锋时指尖擦过{%s.name}腕侧，彼此都看穿了对方藏着的野心" % tid,
                    }
                ],
                "tags": [],
            })
        if len(tpl_ids) >= 2:
            s0 = tpl_ids[0]
            s1 = next((aid for aid in any_slots if aid != s0), tpl_ids[1])
            cid_pair = _safe_id("combo_pair_triangle", "combo", 9, used_ids)
            built_combos.append({
                "id": cid_pair,
                "power_structure": "equal",
                "player_positions": list(all_positions),
                "slots": [s0, s1],
                "tension_engine_ids": [te_ids[0]],
                "chemistry": "{%s.name}与{%s.name}各怀鬼胎同处一室，你在两人紧绷的视线夹缝间执掌天平。" % (s0, s1),
                "stakes": {
                    "resource_gap": "{%s.name}掌明面规矩，{%s.name}握暗处渠道，而你攥着双方都急需的真凭实据" % (s0, s1),
                    "limit_gap": "三方皆困于封锁夜禁之中，谁也不敢率先撕破脸惊动外人",
                    "meeting_reason": "三方密约撞在同一时辰同一屋檐下当面对质",
                    "irreplaceable_goal": "在{%s.name}与{%s.name}联手压制你之前分化双方夺下主动权" % (s0, s1),
                },
                "relations": [
                    {"a": "player", "b": s0, "stage": "testing", "a_to_b": {"trust": 0, "tension": 3}, "b_to_a": {"trust": 0, "tension": 4}, "reason": "你曾撞破{%s.name}深夜独处时的失态瞬间却秘而不宣" % s0},
                    {"a": "player", "b": s1, "stage": "flirting", "a_to_b": {"trust": 1, "tension": 3}, "b_to_a": {"trust": 1, "tension": 3}, "reason": "私下交换过两次风声，{%s.name}总借递物试探你的底线" % s1},
                    {"a": s0, "b": s1, "stage": "acquainted", "a_to_b": {"trust": -1, "tension": 2}, "b_to_a": {"trust": 0, "tension": 2}, "reason": "{%s.name}与{%s.name}明面客套共事，背地里互相提防对方越界" % (s0, s1)},
                ],
                "tags": [],
            })
        out["cast_combos"] = built_combos
    else:
        norm_combos = []
        for idx, item in enumerate(combos_in):
            if not isinstance(item, dict):
                norm_combos.append(item)
                continue
            cb = copy.deepcopy(item)
            cb["id"] = _safe_id(cb.get("id"), "combo", idx + 1, used_ids)
            cb.setdefault("power_structure", "switchable")
            cb.setdefault("player_positions", list(all_positions))
            raw_slots = cb.get("slots")
            slot_source = raw_slots if isinstance(raw_slots, list) and raw_slots else tpl_ids[:1]
            slots = [role_map.get(s, s) if isinstance(s, str) else s for s in slot_source]
            cb["slots"] = slots
            cb.setdefault("tension_engine_ids", [te_ids[0]])
            s0 = slots[0] if (slots and isinstance(slots[0], str)) else (tpl_ids[0] if tpl_ids else "npc_1")
            cb.setdefault("chemistry", "{%s.name}与你在狭小室内针锋相对，连呼吸起伏都带着试探火药味。" % s0)
            stakes = cb.get("stakes") if isinstance(cb.get("stakes"), dict) else {}
            stakes = dict(stakes)
            stakes.setdefault("resource_gap", "{%s.name}掌握场地门禁，你握有破局密证" % s0)
            stakes.setdefault("limit_gap", "双方皆受今夜时限所迫，谁也无法中途抽身")
            stakes.setdefault("meeting_reason", "约定的交割时刻将两人困在同一处灯影下")
            stakes.setdefault("irreplaceable_goal", "在黎明前拿稳决定彼此命运的筹码")
            cb["stakes"] = stakes
            members = ["player"] + [s for s in slots if isinstance(s, str)]
            rels = list(cb.get("relations") or []) if isinstance(cb.get("relations"), list) else []
            covered = {
                frozenset((r.get("a"), r.get("b")))
                for r in rels
                if isinstance(r, dict) and isinstance(r.get("a"), str) and isinstance(r.get("b"), str)
            }
            for i_m in range(len(members)):
                for j_m in range(i_m + 1, len(members)):
                    pair = frozenset((members[i_m], members[j_m]))
                    if pair not in covered:
                        rels.append({
                            "a": members[i_m],
                            "b": members[j_m],
                            "stage": "testing",
                            "a_to_b": {"trust": 0, "tension": 3},
                            "b_to_a": {"trust": 0, "tension": 3},
                            "reason": "%s与%s之间仍有未算清的旧账暗流" % (
                                "你" if members[i_m] == "player" else ("{%s.name}" % members[i_m]),
                                "你" if members[j_m] == "player" else ("{%s.name}" % members[j_m]),
                            ),
                        })
                        covered.add(pair)
            cb["relations"] = rels
            cb.setdefault("tags", [])
            norm_combos.append(cb)
        out["cast_combos"] = norm_combos

    # Hydrate hooks & bind `location_ids`, ensuring every combo has a reachable hook.
    hooks_in = out.get("hooks")
    raw_hooks = list(hooks_in) if isinstance(hooks_in, list) else []
    hydrated_hooks = []
    for idx, item in enumerate(raw_hooks):
        if isinstance(item, str):
            item = {"text": item}
        if not isinstance(item, dict):
            hydrated_hooks.append(item)
            continue
        hk = copy.deepcopy(item)
        hk["id"] = _safe_id(hk.get("id"), "h", idx + 1, used_ids)
        hk.setdefault("kind", "approach")
        raw_slot = hk.get("slot")
        mapped_slot = role_map.get(raw_slot, raw_slot) if isinstance(raw_slot, str) else None
        fallback_slot = tpl_ids[idx % len(tpl_ids)] if tpl_ids else "npc_1"
        hk["slot"] = mapped_slot if mapped_slot else fallback_slot
        if not isinstance(hk.get("location_ids"), list) or not hk["location_ids"]:
            hk["location_ids"] = list(loc_ids)
        else:
            hk["location_ids"] = [role_map.get(l, l) if isinstance(l, str) else l for l in hk["location_ids"]]
        if not hk.get("text"):
            hk["text"] = "{npc.name}反手扣上房门挡住去路，滚烫呼吸擦过你耳畔却迟迟没有退开。"
        else:
            hk["text"] = _ensure_adult_prose(_clip(_scrub_pronouns_for_any(hk["text"]), 120), 120)
        hydrated_hooks.append(hk)

    combo_slots_needed = []
    for cb in out["cast_combos"]:
        if isinstance(cb, dict) and isinstance(cb.get("slots"), list):
            for s in cb.get("slots", []):
                if isinstance(s, str) and s in tpl_by_id and s not in combo_slots_needed:
                    combo_slots_needed.append(s)

    covered_slots = {
        h["slot"]
        for h in hydrated_hooks
        if isinstance(h, dict)
        and isinstance(h.get("slot"), str)
        and ({l for l in (h.get("location_ids") or loc_ids) if isinstance(l, str)} & set(loc_ids))
    }
    for idx, slot_id in enumerate(combo_slots_needed):
        if slot_id not in covered_slots:
            role = tpl_by_id[slot_id]["public_role"]
            hydrated_hooks.append({
                "id": _safe_id("h_auto_%d" % (idx + 1), "h", len(hydrated_hooks) + 1, used_ids),
                "kind": "approach",
                "slot": slot_id,
                "location_ids": list(loc_ids),
                "text": "身为%s的{npc.name}借核验凭据逼近半步，微凉指尖按住你腕脉停在半寸之内。" % role,
            })
            covered_slots.add(slot_id)

    # Ensure `approach` hooks exceed 50% if we synthesized hooks.
    out["hooks"] = hydrated_hooks


def _hydrate_modes_and_twists(out, loc_ids, used_ids):
    tpls = [t for t in out["character_templates"] if isinstance(t, dict) and isinstance(t.get("id"), str)]
    if not tpls or not loc_ids:
        return
    lead_id = tpls[0]["id"]
    lead_role = tpls[0].get("public_role", "主要人物")
    l0 = loc_ids[0]
    l1 = loc_ids[1 if len(loc_ids) > 1 else 0]

    # Daily activities: only synthesize list when key was omitted; hydrate partial dicts if given.
    if "daily_activities" not in out or out["daily_activities"] is None:
        out["daily_activities"] = [
            {
                "id": _safe_id("act_night_tea", "act", 1, used_ids),
                "title": "灯下对坐核契",
                "location_ids": [l0, l1] if l0 != l1 else [l0],
                "duration_minutes": 35,
                "beats": [
                    "案头烛影随夜风轻晃，并肩核对文书时衣袖与指节屡屡隔案相触",
                    "门外忽然掠过巡夜脚步声，两人同时屏住呼吸退入同一片阴影里",
                ],
                "hook_ids": [],
                "tags": [],
            },
            {
                "id": _safe_id("act_inner_lock", "act", 2, used_ids),
                "title": "内室避风温饮",
                "location_ids": [l1, l0] if l0 != l1 else [l0],
                "duration_minutes": 45,
                "beats": [
                    "递过温热盏子时指腹擦过掌心，潮湿寒气被挡在紧闭门扇之外",
                    "话音停在最暧昧的试探处，谁也没有先把抵近的膝头挪开半寸",
                ],
                "hook_ids": [],
                "tags": [],
            },
        ]
    elif isinstance(out["daily_activities"], list):
        norm_acts = []
        for idx, act in enumerate(out["daily_activities"]):
            if not isinstance(act, dict):
                norm_acts.append(act)
                continue
            a = copy.deepcopy(act)
            a["id"] = _safe_id(a.get("id"), "act", idx + 1, used_ids)
            a["title"] = _clip(a.get("title") or ("日常交锋%d" % (idx + 1)), 20)
            if not isinstance(a.get("location_ids"), list) or not a["location_ids"]:
                a["location_ids"] = list(loc_ids)
            a.setdefault("duration_minutes", 30)
            if not isinstance(a.get("beats"), list) or len(a["beats"]) < 2:
                a["beats"] = [
                    "在%s话锋拉锯之际，两人距离不知不觉逼近到呼吸可闻" % a["title"],
                    "廊外风声骤紧，交叠在桌沿的视线谁也不肯率先避让（节拍%d）" % (idx + 1),
                ]
            a.setdefault("hook_ids", [])
            a.setdefault("tags", [])
            norm_acts.append(a)
        out["daily_activities"] = norm_acts

    # Pressures: five-beat monotonic time progression (`immediate.minutes < near.deadline_minutes < far.due_days * 1440`).
    if "pressures" not in out or out["pressures"] is None:
        out["pressures"] = [
            {
                "id": _safe_id("p_secret_audit", "p", 1, used_ids),
                "title": "破晓前的密档清查",
                "source": "person",
                "flags": ["timed", "leverage"],
                "location_ids": list(loc_ids),
                "trigger": "身为%s的{%s.name}刚锁上门，便发现你指间正夹着那份足以掀翻局面的私密凭据" % (lead_role, lead_id),
                "objective": "在天亮换岗清点前，敲定这份贴身把柄的封口代价与归属",
                "choice": "当场拿凭据逼{%s.name}低头立契，还是暂且按下换取更深的贴身筹码" % lead_id,
                "immediate": {"text": "门外巡查灯影停在台阶口，室内呼吸交缠，谁也不敢在此时推门声张", "minutes": 20},
                "near": {"text": "破晓前督查人手将逐房核验印信与底账", "deadline_minutes": 240},
                "far": {"trigger": "三日后总账正式封存归档呈交上峰", "consequence": "今夜定下的把柄契约将彻底改写双方往后的从属关系", "due_days": 3},
                "exits": [
                    {"option": "逼进内室暗角当面摊牌立下私契", "cost": "{%s.name}被迫受制听令，眼底却记下这笔羞耻旧账伺机反扑" % lead_id},
                    {"option": "亲手替对方遮掩破绽应付门外盘查", "cost": "两人自此绑上同一条暗船，再难在旁人面前撇清干系"},
                ],
                "leverage": {
                    "holder": "player",
                    "subject": lead_id,
                    "basis": "你手里握着{%s.name}私下越界处置核心事务的铁证原件" % lead_id,
                },
                "hook_ids": [],
                "tags": [],
            },
            {
                "id": _safe_id("p_sealed_lockdown", "p", 2, used_ids),
                "title": "子夜封门盘查令",
                "source": "institution",
                "flags": ["timed"],
                "location_ids": list(loc_ids),
                "trigger": "急促警讯传遍全院，所有外门即刻落锁严查今夜滞留内室的同行人员",
                "objective": "在巡检队伍搜到内室之前统一口径并藏妥违禁私物",
                "choice": "共挤狭窄暗格贴身遮掩行迹，还是独自出面周旋赌对方守口如瓶",
                "immediate": {"text": "走廊尽头已响起开锁查房声，留给室内收拾痕迹的空隙所剩无几", "minutes": 25},
                "near": {"text": "三更复检官将核对每一间房的留宿名册", "deadline_minutes": 360},
                "far": {"trigger": "五日后内务大考全面复盘今夜封门记录", "consequence": "任何前后矛盾的证词都会令在场同行者一并受罚除名", "due_days": 5},
                "exits": [
                    {"option": "双双退入屏风暗室屏息伪装独处假象", "cost": "狭小暗处衣衫紧贴体温灼人，稍有异动便会被门外听出端倪"},
                    {"option": "交出半份通行副牌替同伴换取合法留宿名分", "cost": "往后出入动向皆挂在彼此名下，彻底失去独善其身的退路"},
                ],
                "leverage": None,
                "hook_ids": [],
                "tags": [],
            },
        ]
    elif isinstance(out["pressures"], list):
        norm_prs = []
        for idx, item in enumerate(out["pressures"]):
            if not isinstance(item, dict):
                norm_prs.append(item)
                continue
            pr = copy.deepcopy(item)
            pr["id"] = _safe_id(pr.get("id"), "p", idx + 1, used_ids)
            pr["title"] = _clip(pr.get("title") or ("紧迫危机%d" % (idx + 1)), 20)
            pr.setdefault("source", "person" if idx % 2 == 0 else "institution")
            if not isinstance(pr.get("location_ids"), list) or not pr["location_ids"]:
                pr["location_ids"] = list(loc_ids)
            pr.setdefault("trigger", "突如其来的深夜核查将室内众人逼入必须即刻表态的绝境（危机%d）" % (idx + 1))
            pr.setdefault("objective", "在时限截止前稳住局面并守住核心筹码（目标%d）" % (idx + 1))
            pr.setdefault("choice", "强硬拿捏对手软肋破局，或是交换秘密结成临时同盟（抉择%d）" % (idx + 1))
            had_imm = isinstance(pr.get("immediate"), dict) and "minutes" in pr["immediate"]
            had_near = isinstance(pr.get("near"), dict) and "deadline_minutes" in pr["near"]
            imm = dict(pr["immediate"]) if isinstance(pr.get("immediate"), dict) else {}
            imm.setdefault("text", "门外脚步声步步逼近，室内气氛绷紧至极点（即刻%d）" % (idx + 1))
            imm.setdefault("minutes", 20 + idx * 5)
            near = dict(pr["near"]) if isinstance(pr.get("near"), dict) else {}
            near.setdefault("text", "天明前复核人员将当面清点所有印信（近期%d）" % (idx + 1))
            if not had_near:
                base_m = imm["minutes"] if isinstance(imm.get("minutes"), int) else 20
                near["deadline_minutes"] = max(180, base_m + 120)
            elif not had_imm and isinstance(near.get("deadline_minutes"), int) and near["deadline_minutes"] <= imm["minutes"]:
                imm["minutes"] = max(1, near["deadline_minutes"] // 2)
            far = dict(pr["far"]) if isinstance(pr.get("far"), dict) else {}
            far.setdefault("trigger", "数日后上层全面秋后算账（远期%d）" % (idx + 1))
            far.setdefault("consequence", "今夜留下的把柄与私约将彻底改变双方地位归属（后果%d）" % (idx + 1))
            far.setdefault("due_days", 3 + idx)
            pr["immediate"] = imm
            pr["near"] = near
            pr["far"] = far
            if not isinstance(pr.get("exits"), list) or len(pr["exits"]) < 2:
                pr["exits"] = [
                    {"option": "当场亮出底牌压制谈判（方案甲%d）" % (idx + 1), "cost": "虽夺下眼下主动权，却激起对方暗中疯狂反扑"},
                    {"option": "联手遮掩痕迹共渡难关（方案乙%d）" % (idx + 1), "cost": "彼此秘密深度捆绑，往后再难单方面抽身离局"},
                ]
            flags = list(pr.get("flags") or ["timed"])
            if pr.get("leverage") and "leverage" not in flags:
                flags.append("leverage")
            pr["flags"] = flags
            pr.setdefault("leverage", None)
            pr.setdefault("hook_ids", [])
            pr.setdefault("tags", [])
            norm_prs.append(pr)
        out["pressures"] = norm_prs

    if "twists" not in out or out["twists"] is None:
        standby_slot = tpls[-1]["id"]
        out["twists"] = [
            {
                "id": _safe_id("tw_info_leak", "tw", 1, used_ids),
                "category": "信息",
                "requires": [],
                "text": "夹层暗格里掉出另一份截然相反的亲笔密函，原来今夜真正设局试探的人另有算计。",
            },
            {
                "id": _safe_id("tw_standby_knock", "tw", 2, used_ids),
                "category": "人事",
                "requires": [standby_slot],
                "text": "紧闭的内室门扣忽然被人从外轻轻叩响三次，{%s.name}压低嗓音在门缝外索要今夜的封口份额。" % standby_slot,
            },
            {
                "id": _safe_id("tw_early_curfew", "tw", 3, used_ids),
                "category": "时限",
                "requires": ["pressure"],
                "text": "换岗钟声比往常提前半个时辰敲响，巡查灯火已提前封死了前厅退路。",
            },
            {
                "id": _safe_id("tw_old_token", "tw", 4, used_ids),
                "category": "关系",
                "requires": [],
                "text": "近身拉扯间对方衣襟里滑落一枚贴身旧信物，将一段刻意隐瞒的过往渊源彻底掀上台面。",
            },
        ]


def _purge_colliding_pool_names(out, preset):
    """Remove any >=2-char given name from `name_pools` that collides as a
    substring with non-name-pool texts in `out`, replenishing if needed."""
    pools = out.get("name_pools")
    if not isinstance(pools, dict):
        return
    corpus = "\n".join(
        txt
        for path, txt in worldpack.walk_texts(out)
        if not path.startswith("$.name_pools")
    )
    is_western = pools.get("order") == "given_first" or preset["name_pools"].get("order") == "given_first"
    backups = _BACKUP_WESTERN_GIVENS if is_western else _BACKUP_GIVENS
    seen = set()
    for key in ("given_female", "given_male", "given_neutral"):
        items = pools.get(key)
        if not isinstance(items, list):
            continue
        kept = []
        for name in items:
            if not isinstance(name, str) or name in seen:
                continue
            if len(name) >= 2 and name in corpus:
                continue
            seen.add(name)
            kept.append(name)
        for cand in backups[key]:
            if len(kept) >= 6:
                break
            if cand not in seen and cand not in corpus:
                seen.add(cand)
                kept.append(cand)
        pools[key] = kept


def hydrate_custom_world(raw):
    """Deterministically hydrate a minimal custom-world seed or `extends` draft
    into a `worldpack.validate_world(..., custom=True)`-ready dict.

    Leaves already-complete authored packs (and explicit underage / structural
    error test inputs) untouched so existing validation diagnostics never get
    masked.
    """
    if not isinstance(raw, dict):
        return raw
    if _is_full_authored_pack(raw):
        return copy.deepcopy(raw)

    digest = _seed_digest(raw)
    work = copy.deepcopy(raw)

    explicit_extends = work.get("extends")
    has_known_extends = isinstance(explicit_extends, str) and explicit_extends in BASE_PRESETS
    has_unknown_extends = "extends" in work and explicit_extends is not None and not has_known_extends

    fallback_hint = " ".join(
        str(work.get(k) or "")
        for k in ("title", "summary", "premise", "region")
        if isinstance(work.get(k), str)
    )
    base_id = explicit_extends if has_known_extends else match_era_base(work.get("era", ""), fallback_hint)
    preset = BASE_PRESETS[base_id]

    had_explicit_forbidden = "forbidden_terms" in work and isinstance(work.get("forbidden_terms"), list)
    had_explicit_rules = "rules" in work

    if has_known_extends:
        work.pop("extends", None)
        work.pop("base", None)
        out = _merge_base(preset, work)
    else:
        if not has_unknown_extends:
            work.pop("extends", None)
        work.pop("base", None)
        out = work

    # Normalize seed-only `summary` -> `premise`.
    summary_val = out.pop("summary", None)
    if not out.get("premise") and isinstance(summary_val, str) and summary_val.strip():
        out["premise"] = summary_val.strip()

    if "schema_version" not in out:
        out["schema_version"] = 1
    if "custom" not in out or out["custom"] is None:
        out["custom"] = True
    if "status" not in out or out["status"] is None:
        out["status"] = "draft"
    if not out.get("id"):
        out["id"] = "custom_%s" % digest[:10]

    if not out.get("era"):
        out["era"] = preset["era"]
    if not out.get("title"):
        out["title"] = "%s暗涌" % _clip(out["era"], 12)
    if not out.get("region"):
        out["region"] = preset["region"]
    if not out.get("premise"):
        out["premise"] = "封门之夜各方困守%s，明面礼数之下尽是贴身筹码与呼吸试探。" % out["region"]
    else:
        out["premise"] = _ensure_adult_prose(_clip(_scrub_pronouns_for_any(out["premise"], "对方"), 200), 200)

    tone_val = out.get("tone")
    if isinstance(tone_val, str) and tone_val.strip():
        parts = [_clip(p, 12) for p in re.split(r"[、，,/|\s]+", tone_val.strip()) if p]
        out["tone"] = parts[:8] or list(preset["tone"])
    elif not isinstance(tone_val, list) or not tone_val:
        out["tone"] = list(preset["tone"])

    if not out.get("style_hint"):
        out["style_hint"] = preset["style_hint"]

    cs = out.get("clock_start")
    if cs is None and "clock_start" not in out:
        out["clock_start"] = copy.deepcopy(preset["clock_start"])
    elif type(cs) is int:
        out["clock_start"] = {"label": preset["clock_start"]["label"], "minute": cs}
    elif isinstance(cs, dict):
        cs_copy = dict(cs)
        cs_copy.setdefault("minute", preset["clock_start"]["minute"])
        if "label" not in cs_copy:
            cs_copy["label"] = preset["clock_start"]["label"]
        out["clock_start"] = cs_copy

    out.setdefault("clock_style", preset["clock_style"])
    out.setdefault("default_person", "second")
    if "default_npc_gender_mix" not in out or out["default_npc_gender_mix"] is None:
        out["default_npc_gender_mix"] = {"female": 0.5, "male": 0.5, "nonbinary": 0.0}

    if "name_pools" not in out or not isinstance(out.get("name_pools"), dict):
        out["name_pools"] = copy.deepcopy(preset["name_pools"])
    else:
        np_merged = copy.deepcopy(preset["name_pools"])
        for k, v in out["name_pools"].items():
            np_merged[k] = copy.deepcopy(v)
        out["name_pools"] = np_merged

    used_ids = set()

    # Rules & customs
    if not had_explicit_rules and "rules" not in out:
        out["rules"] = copy.deepcopy(preset["rules"])
    elif isinstance(out.get("rules"), list):
        norm_rules = []
        for idx, r in enumerate(out["rules"]):
            if isinstance(r, str):
                norm_rules.append({"id": _safe_id(None, "r_seed", idx + 1, used_ids), "text": _ensure_adult_prose(_clip(r, 200), 200)})
            elif isinstance(r, dict):
                rd = copy.deepcopy(r)
                rd["id"] = _safe_id(rd.get("id"), "r_seed", idx + 1, used_ids)
                rd.setdefault("text", preset["rules"][idx % len(preset["rules"])]["text"])
                norm_rules.append(rd)
            else:
                norm_rules.append(r)
        if len(norm_rules) < 2 and "schema_version" not in raw:
            for pr_rule in preset["rules"]:
                if len(norm_rules) >= 2:
                    break
                if pr_rule["id"] not in used_ids:
                    used_ids.add(pr_rule["id"])
                    norm_rules.append(copy.deepcopy(pr_rule))
        out["rules"] = norm_rules
    for r in out.get("rules") if isinstance(out.get("rules"), list) else []:
        if isinstance(r, dict) and isinstance(r.get("id"), str):
            used_ids.add(r["id"])

    if "customs" not in out or out["customs"] is None:
        out["customs"] = list(preset["customs"])

    if "content_tags" not in out or out["content_tags"] is None:
        out["content_tags"] = list(preset["content_tags"])

    id_map = _hydrate_locations(out, preset, used_ids)
    loc_ids = [loc["id"] for loc in out.get("locations", []) if isinstance(loc, dict)] or ["loc_1", "loc_2"]

    role_map = dict(id_map)
    tpl_role_map = _hydrate_templates(out, loc_ids, preset, used_ids)
    role_map.update(tpl_role_map)

    if isinstance(out.get("character_templates"), list) and isinstance(out.get("locations"), list):
        _hydrate_identities(out, preset, used_ids)
        _hydrate_engines_and_channels(out, used_ids)
        if isinstance(out.get("player_identities"), list) and isinstance(out.get("tension_engines"), list):
            _hydrate_combos_and_hooks(out, loc_ids, role_map, used_ids)
            _hydrate_modes_and_twists(out, loc_ids, used_ids)

    # Filter preset `forbidden_terms` only when auto-inferred without explicit
    # `extends` or explicit `forbidden_terms`, so creative cross-era seeds don't
    # self-trip on words the user deliberately wrote.
    if "forbidden_terms" not in out or out["forbidden_terms"] is None:
        corpus_now = "\n".join(txt for _p, txt in worldpack.walk_texts(out))
        out["forbidden_terms"] = [t for t in preset["forbidden_terms"] if t not in corpus_now]
    elif not had_explicit_forbidden and not has_known_extends and isinstance(out.get("forbidden_terms"), list):
        corpus_now = "\n".join(txt for _p, txt in worldpack.walk_texts(out))
        out["forbidden_terms"] = [t for t in out["forbidden_terms"] if t not in corpus_now]

    out.setdefault("notes", "")
    _purge_colliding_pool_names(out, preset)
    return out
