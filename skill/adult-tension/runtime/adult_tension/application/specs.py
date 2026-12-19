"""Input specs for every command (the generated references read these)."""

from .. import schema as S
from ..domain import structure as ST

F = S.Field
SESSION_ID = S.Str(3, 40, r"s_[a-z0-9]{2,38}", "会话 ID，形如 s_1a2b3c4d")


def session_write_fields():
    return {
        "session_id": F(SESSION_ID),
        "request_id": F(S.RequestId()),
        "expected_revision": F(S.Int(1, ST.MAX_REVISION), desc="上一次返回的 revision"),
    }


def _obj(fields, name):
    return S.Obj(fields, name=name)


RECORD_MAX_TURNS = 12


def _build_commit_turn():
    from ..domain.turn import commit_fields

    return _obj(
        dict(
            session_write_fields(),
            turns=F(
                S.List(S.Obj(commit_fields(), name="回合"), 1, RECORD_MAX_TURNS),
                desc="这次记录的回合，按发生的顺序；引擎逐项应用，全有或全无",
            ),
        ),
        "commit-turn",
    )


def __getattr__(name):
    if name == "COMMIT_TURN":
        spec = _build_commit_turn()
        globals()["COMMIT_TURN"] = spec
        return spec
    raise AttributeError("module %r has no attribute %r" % (__name__, name))

LOCKS = S.Obj(
    {key: F(S.Nullable(S.Id()), required=False, default=None) for key in ("world_id", "location_id", "combo_id", "activity_id", "pressure_id", "hook_id", "identity_id")},
    name="锁定",
)
EXCLUDES = S.Obj(
    {
        "content_tags": F(
            S.List(S.Id(), max_items=20, unique=True), required=False, default=[],
            desc="开局排除标签，后续待命卡及绑定转折也受限。普通开局保留未命中标签的组合。混搭检查来源世界与全部角色卡，冲突时按原受众和模式补位，点名冲突或来源不足返回 NO_MATCH",
        ),
        "world_ids": F(S.List(S.Id(), max_items=20, unique=True), required=False, default=[]),
        "location_ids": F(S.List(S.Id(), max_items=20, unique=True), required=False, default=[]),
    },
    name="排除",
)
PLAYER = S.Obj(
    {
        "gender": F(S.Nullable(S.Enum(*ST.GENDERS)), required=False, default=None),
        "age": F(S.Nullable(S.Int(0, 120)), required=False, default=None, desc="玩家角色年龄（须 ≥ 18，低于 18 返回 SAFETY_BLOCK）"),
        "age_band": F(S.Nullable(S.List(S.Int(0, 120), 2, 2)), required=False, default=None, desc="年龄区间 [下限, 上限]（下限须 ≥ 18，低于 18 返回 SAFETY_BLOCK；下限 > 上限返回 INVALID_INPUT）"),
        "identity_hint": F(S.Nullable(S.Str(1, 20)), required=False, default=None),
        "social_position": F(S.Nullable(S.Enum(*ST.SOCIAL_POSITIONS)), required=False, default=None),
        "name": F(S.Nullable(S.Str(1, 12)), required=False, default=None),
        "title": F(S.Nullable(S.Str(1, 12)), required=False, default=None),
    },
    name="玩家设定",
)
PACE_DESC = "节奏：slow 慢热 / standard 标准 / direct 直接；只影响写法，不影响规则"
EXPLICITNESS_DESC = "尺度：subtle 含蓄 / standard 标准 / explicit 直白；只影响写法，不影响规则"
SMART_PACING_DESC = "智能松紧：开启后连续平淡时自动递暗流偶遇引子，压力模式自动接力多幕危机"
PREFERENCES = S.Obj(
    {
        "inner_view": F(S.Bool(), required=False),
        "assistant": F(S.Bool(), required=False),
        "offscreen_simulation": F(S.Bool(), required=False),
        "smart_pacing": F(S.Bool(), required=False, desc=SMART_PACING_DESC),
        "person": F(S.Enum(*ST.PERSONS), required=False),
        "pace": F(S.Enum(*ST.PACES), required=False, desc=PACE_DESC),
        "explicitness": F(S.Enum(*ST.EXPLICITNESS), required=False, desc=EXPLICITNESS_DESC),
    },
    name="偏好",
)
REMIX = S.Obj(
    {
        "mode_type": F(
            S.Enum("same_era", "liminal_mansion"),
            required=False,
            default="same_era",
            desc="same_era 同年代圈层无缝混搭 / liminal_mansion 午夜轮回欲望公馆跨时代混搭",
        ),
        "world_ids": F(S.List(S.Id(), max_items=6, unique=True), required=False, default=[], desc="指定登场角色的来源世界 ID，已点名该世界角色时不重复占位。只指定世界时可在该世界内换用符合排除条件的角色。世界不可用时返回 NOT_FOUND"),
        "character_queries": F(S.List(S.Str(1, 40), max_items=6), required=False, default=[], desc="点名同台的角色或身份关键词，完整身份或模板 ID 优先。未命中返回 NOT_FOUND，与开局条件冲突返回 NO_MATCH"),
        "count": F(S.Int(2, 4), required=False, default=3, desc="混搭抽取的核心角色人数（2..4），须容纳全部点名角色和未覆盖的指定世界"),
    },
    name="全明星混搭",
)

NEW_GAME = _obj(
    {
        "request_id": F(S.RequestId()),
        "mode": F(S.Nullable(S.Enum("daily", "pressure", "random")), required=False, default=None, desc="daily 日常 / pressure 压力 / random 玩家明确说“随便”时；replay 时可省略"),
        "audience": F(S.Enum("male", "female", "any"), required=False, default="any", desc="受众分池：male 男性向 / female 女性向 / any 不限"),
        "theme": F(
            S.Nullable(S.Id()),
            required=False,
            default=None,
            desc="按题材大类在对应受众池内随机抽选世界直接开局（见 list-worlds 的 sample_themes）；不与 locks.world_id、world_query、custom_world、my_world、remix、replay 同用",
        ),
        "seed": F(S.Nullable(S.Int(1, 999999)), required=False, default=None),
        "replay": F(S.Bool(), required=False, default=False, desc="“重开 N 号”：按本机记录的该种子开局条件复现"),
        "world_query": F(
            S.Nullable(S.Str(1, 40)),
            required=False,
            default=None,
            desc="玩家点名的世界名称或关键词（例如“港口夜班”“凡尔赛”），运行时按标题、ID、时代、地域与完整简介匹配；唯一命中即开局，多个匹配返回 NO_MATCH 附 candidates，无匹配返回 NOT_FOUND。不与 locks.world_id、custom_world、my_world、remix、replay 同用",
        ),
        "locks": F(LOCKS, required=False, default={}),
        "excludes": F(EXCLUDES, required=False, default={}),
        "player": F(PLAYER, required=False, default={}),
        "npc_gender_preference": F(S.Enum(*ST.NPC_GENDER_PREFERENCES), required=False, default="any"),
        "remix": F(
            S.Nullable(REMIX),
            required=False,
            default=None,
            desc="全明星跨界混搭开局：从现有世界抽取多位核心角色同台博弈；不与 custom_world、my_world、locks.world_id、excludes.world_ids、replay、world_query 同用",
        ),
        "custom_world": F(S.Nullable(S.Any("自定义世界包")), required=False, default=None, desc="自定义世界包（支持 extends 继承 12 时代底包及简略种子自动补全）；不与 my_world、remix、locks.world_id、excludes.world_ids、replay、world_query 同用"),
        "my_world": F(S.Nullable(S.Str(1, 60)), required=False, default=None, desc="玩家保存过的世界名（my-worlds 列出），不与 custom_world、remix、locks.world_id、excludes.world_ids、replay、world_query 同用"),
        "preferences": F(PREFERENCES, required=False, default={}),
        "include_drafts": F(S.Bool(), required=False, default=False),
    },
    "new-game",
)

PREVIEW_TIME = S.Obj(
    {
        "minutes": F(S.Int(1, ST.MAX_ADVANCE_MINUTES), required=False),
        "until": F(S.Enum("morning", "noon", "evening", "night", "next_morning"), required=False),
        "days": F(S.Int(1, 30), required=False),
    },
    name="预览推进",
    desc="与 advance_time 相同：minutes / until / days 三选一",
)

GET_CONTEXT = _obj(
    {
        "session_id": F(SESSION_ID),
        "depth": F(S.Enum("brief", "full"), required=False, default="brief", desc="brief 简要上下文（≤6 KB，必要时升级）/ full 完整上下文（≤32 KB）。必要内容放不下时两种深度均只返回 context_blocked 和恢复入口"),
        "preview_time": F(
            S.Nullable(PREVIEW_TIME),
            required=False,
            default=None,
            desc="快进预览：返回目标时钟、将到期的事件与确定性结果、必须写离屏片段的 NPC（附目标与信息集）、将到期的状态；不改变状态",
        ),
        "want_twist": F(S.Bool(), required=False, default=False, desc="玩家说“来点转折”时为 true：返回 2–3 个类别不同的转折候选"),
    },
    "get-context",
)

UNDO_TURN = _obj(session_write_fields(), "undo-turn")

SAVE_SLOT = _obj(
    dict(
        session_write_fields(),
        name=F(S.Nullable(S.Str(1, 60)), required=False, default=None),
        overwrite=F(S.Bool(), required=False, default=False),
        save_as=F(S.Bool(), required=False, default=False),
    ),
    "save-slot",
)

LOAD_SLOT = _obj({"request_id": F(S.RequestId()), "name": F(S.Str(1, 60))}, "load-slot")
DELETE_SLOT = _obj(
    dict(
        session_write_fields(),
        name=F(S.Str(1, 60)),
        confirm=F(S.Bool(), required=False, default=False, desc="玩家确认删除后才为 true"),
    ),
    "delete-slot",
)
SAVE_WORLD = _obj(
    {
        "request_id": F(S.RequestId()),
        "session_id": F(SESSION_ID, desc="用自定义世界开的这一局"),
        "name": F(S.Str(1, 60), desc="玩家起的名字"),
        "overwrite": F(S.Bool(), required=False, default=False, desc="玩家确认覆盖同名世界后才为 true"),
    },
    "save-world",
)
DELETE_WORLD = _obj(
    {
        "request_id": F(S.RequestId()),
        "name": F(S.Str(1, 60)),
        "confirm": F(S.Bool(), required=False, default=False, desc="玩家确认删除后才为 true"),
    },
    "delete-world",
)
LIST_SESSIONS = _obj({"limit": F(S.Int(1, 20), required=False, default=10)}, "list-sessions")
EXPORT_SAVE = _obj(
    {
        "session_id": F(S.Nullable(SESSION_ID), required=False, default=None, desc="导出这个会话的当前状态（与 slot 二选一，必填其一）"),
        "slot": F(S.Nullable(S.Str(1, 60)), required=False, default=None, desc="导出这个存档（与 session_id 二选一，必填其一）"),
        "path": F(S.Nullable(S.Str(1, 400)), required=False, default=None, desc="玩家明确给出的绝对路径（.json）；不给时写到数据目录的 exports/"),
        "overwrite": F(S.Bool(), required=False, default=False),
    },
    "export-save",
)
EXPORT_REPORT = _obj(
    {
        "session_id": F(S.Nullable(SESSION_ID), required=False, default=None, desc="导出当前游玩进度的关系图谱与剧情战报（与 slot 二选一，必填其一）"),
        "slot": F(S.Nullable(S.Str(1, 60)), required=False, default=None, desc="导出这个存档的关系图谱与剧情战报（与 session_id 二选一，必填其一）"),
        "kind": F(S.Enum("all", "graph", "poster"), required=False, default="all", desc="all 关系图谱+长图战报双视图 / graph 暗流关系图谱 / poster 竖版长图剧情战报"),
        "title": F(S.Nullable(S.Str(1, 80)), required=False, default=None, desc="可选自定义标题（省略时自动采用世界标题）"),
        "path": F(S.Nullable(S.Str(1, 400)), required=False, default=None, desc="玩家明确给出的绝对路径（.html）；不给时写到数据目录的 exports/"),
        "overwrite": F(S.Bool(), required=False, default=False),
    },
    "export-report",
)
IMPORT_SAVE = _obj(
    {
        "request_id": F(S.RequestId()),
        "path": F(S.Nullable(S.Str(1, 400)), required=False, default=None, desc="导出文件的路径（与 data 二选一，必填其一）"),
        "data": F(S.Nullable(S.Any("导出的 JSON 对象")), required=False, default=None, desc="玩家粘贴的导出内容（整个 JSON 对象；与 path 二选一，必填其一）"),
        "slot": F(S.Nullable(S.Str(1, 60)), required=False, default=None, desc="同时写入这个存档槽（可省略）"),
        "overwrite": F(S.Bool(), required=False, default=False, desc="存档名已被占用时，玩家确认覆盖"),
    },
    "import-save",
)


def _seen_worlds(limit=None):
    return F(
        S.List(S.Id(), max_items=limit, unique=True),
        default=[],
        desc="换一批时排除已展示的世界 ID，不能重复。上限为 256 与世界索引总数中的较大值",
    )


LIST_WORLDS = _obj(
    {
        "include_drafts": F(S.Bool(), required=False, default=False),
        "audience": F(S.Enum("male", "female", "any"), required=False, default="any", desc="受众分池：male 男性向（排除女性向男主包）/ female 女性向（优先男主与双性适配包）/ any 不限"),
        "theme": F(
            S.Nullable(S.Id()),
            required=False,
            default=None,
            desc="题材大类 ID（见 sample_themes 返回的 12 大题材），过滤该题材下的世界",
        ),
        "sample_themes": F(
            S.Nullable(S.Int(1, 10)),
            required=False,
            default=None,
            desc="按受众池抽取 N 个非空题材大类（如开局抽 5 个题材供选），返回 themes 与 can_reroll_themes",
        ),
        "exclude_themes": F(
            S.List(S.Id(), max_items=30, unique=True),
            required=False,
            default=[],
            desc="换一批重随题材时排除已展示过的题材 ID（全部排空时自动回绕）",
        ),
        "sample": F(S.Nullable(S.Int(1, 10)), required=False, default=None, desc="跨时代与地域打散抽取 N 个候选世界（如开局抽 5 个供选）"),
        "exclude_world_ids": _seen_worlds(),
        "seed": F(S.Nullable(S.Int(1, 999999)), required=False, default=None, desc="sample 抽样随机种子（省略时每次随机抽新的一批）"),
        "query": F(
            S.Nullable(S.Str(1, 40)),
            required=False,
            default=None,
            desc="玩家问某类题材、时代、地方时的关键词（例如“港口”“民国”），与 new-game 的 world_query 同一套匹配；只列出匹配的世界，最相关的在前，最多 20 个",
        ),
        "tags": F(S.List(S.Id(), max_items=10, unique=True), required=False, default=[], desc="内容标签 ID（见返回的 tag_counts），只列出同时包含全部指定标签的世界；“有超自然的”是 supernatural"),
        "exclude_tags": F(S.List(S.Id(), max_items=20, unique=True), required=False, default=[], desc="内容标签 ID，排除带有任一指定标签的世界；“不要灾难”是 disaster"),
    },
    "list-worlds",
)


def list_worlds_for_catalog(count):
    """Bind the request limit to this index without changing the shared reference spec."""
    fields = dict(LIST_WORLDS.fields, exclude_world_ids=_seen_worlds(max(256, count)))
    return _obj(fields, LIST_WORLDS.name)


GUIDE = _obj(
    {
        "session_id": F(S.Nullable(SESSION_ID), required=False, default=None, desc="正在玩的会话；不给时是还没开局的版本"),
        "topic": F(S.Enum("play", "custom_world"), required=False, default="play", desc="play 怎么玩 / custom_world 自定义世界的灵感清单"),
    },
    "guide",
)
SMOKE = _obj({"seed": F(S.Int(1, 999999), required=False, default=42), "turns": F(S.Int(2, 60), required=False, default=8)}, "smoke")
VERIFY_CONTENT = _obj(
    {
        "world": F(S.Nullable(S.Id()), required=False, default=None),
        "stats": F(S.Bool(), required=False, default=False, desc="列出数量、分布、推断受众和题材。theme_inference 为 rule 表示命中规则，fallback 表示兜底。已编译世界另列 menu 实际分类及 differs 差异标记。--file 只看文件本身"),
        "skip_diversity": F(S.Bool(), required=False, default=False),
        "file": F(S.Nullable(S.Str(1, 400)), required=False, default=None, desc="只校验这一个世界包文件（写作中的源文件或 tools/new_world.py 骨架）"),
    },
    "verify-content",
)

SET_BOUNDARY = _obj(
    dict(
        session_write_fields(),
        action=F(S.Enum("add", "remove"), desc="add 登记 / remove 撤销"),
        text=F(S.Nullable(S.Str(1, 80)), required=False, default=None, desc="玩家的原话，例如“不要涉及怀孕”（action 为 add 时必填；remove 时与 boundary_id 至少填一个）"),
        tags=F(S.List(S.Id(), max_items=6, unique=True), required=False, default=[], desc="映射到的内容标签；映射不上就留空（记为 custom，由你自己遵守）"),
        boundary_id=F(S.Nullable(S.Id()), required=False, default=None, desc="撤销时可用边界 ID（action 为 remove 时与 text 至少填一个）"),
    ),
    "set-boundary",
)

SET_SAFETY = _obj(
    dict(
        session_write_fields(),
        paused=F(S.Bool(), desc="true 暂停 / false 恢复"),
        change_scene=F(S.Bool(), required=False, default=False, desc="“换个场景”：保持暂停，换到新的非亲密场景"),
    ),
    "set-safety",
)

VOICE_CHANGE = S.Obj({"npc_id": F(S.Id()), "voice": F(S.Enum("surface", "inner"))}, name="语态")
SET_PREFERENCES = _obj(
    dict(
        session_write_fields(),
        inner_view=F(S.Bool(), required=False),
        assistant=F(S.Bool(), required=False),
        offscreen_simulation=F(S.Bool(), required=False),
        smart_pacing=F(S.Bool(), required=False, desc=SMART_PACING_DESC),
        person=F(S.Enum(*ST.PERSONS), required=False),
        npc_gender_preference=F(S.Enum(*ST.NPC_GENDER_PREFERENCES), required=False),
        pace=F(S.Enum(*ST.PACES), required=False, desc=PACE_DESC),
        explicitness=F(S.Enum(*ST.EXPLICITNESS), required=False, desc=EXPLICITNESS_DESC),
        voice=F(VOICE_CHANGE, required=False),
    ),
    "set-preferences",
)

STATUS = _obj(
    {
        "session_id": F(SESSION_ID),
        "level": F(S.Enum("brief", "detail", "debug", "boundaries", "events"), required=False, default="brief", desc="brief 六行 / detail 状态+ / debug 调试 / boundaries 边界原文 / events 待办查验"),
        "offset": F(S.Int(0, 2**31 - 1), required=False, default=0, desc="仅供 boundaries、events 分页，首条为 0，后续使用返回的 next_offset"),
    },
    "status",
)

TIMELINE = _obj(
    {
        "session_id": F(SESSION_ID, desc="当前所在的故事线 ID"),
        "action": F(
            S.Enum("list", "fork", "compare"),
            required=False,
            default="list",
            desc="list 查看故事线分支树与可回溯的命运锚点 / fork 从锚点或历史回合分叉新平行线 / compare 对比两条平行故事线",
        ),
        "request_id": F(S.Nullable(S.RequestId()), required=False, default=None, desc="action 为 fork 时必填（幂等创建平行分支，原主线完整保留）"),
        "milestone_id": F(S.Nullable(S.Id()), required=False, default=None, desc="action 为 fork 时可选：要回溯分叉的命运锚点 ID（与 turn 二选一）"),
        "turn": F(S.Nullable(S.Int(1, 1000000)), required=False, default=None, desc="action 为 fork 时可选：要回溯分叉的历史回合号（与 milestone_id 二选一）"),
        "other_session_id": F(S.Nullable(SESSION_ID), required=False, default=None, desc="action 为 compare 时可选：要对比的另一条平行故事线 ID（省略时自动选取最近的关联分支）"),
        "label": F(S.Nullable(S.Str(1, 40)), required=False, default=None, desc="action 为 fork 时可选：给新平行故事线起的简短备注"),
    },
    "timeline",
)
