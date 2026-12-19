"""Generate the code-derived reference files in <skill>/references/.

    python tools/gen_references.py            # write the files
    python tools/gen_references.py --check    # exit 1 if any file is stale

Generated files are committed; tools/validate_skill.py checks that they match
the code (SKILL_PACKAGING.md section 3). Rules live in the code and the
validators; these files only describe fields.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _runtime  # noqa: E402

GENERATED_NOTE = "<!-- 本文件由 tools/gen_references.py 生成，不要手改。 -->\n\n"
TYPE_ALIASES = (
    ("字符串，≤40 字，ASCII 小写短标识 [a-z0-9_]{1,40}", "`ID`"),
    ("字符串，≤40 字，会话 ID，形如 s_1a2b3c4d", "`SessionId`"),
    ("字符串，≤64 字，8–64 位 [A-Za-z0-9_-]；直接用上一次返回的 next_request_id", "`RequestId`"),
)
TYPE_LEGEND_COMMANDS = (
    "- 字段类型简写：`ID` = ASCII 小写短标识 `[a-z0-9_]{1,40}`（≤40 字）；"
    "`SessionId` = 会话 ID（形如 `s_1a2b3c4d`，≤40 字）；"
    "`RequestId` = 8–64 位 `[A-Za-z0-9_-]`（直接用上一次返回的 `next_request_id`）。\n"
)
TYPE_LEGEND_ID = "字段类型简写：`ID` = ASCII 小写短标识 `[a-z0-9_]{1,40}`（≤40 字）。\n\n"


def _escape(text):
    return str(text).replace("|", "\\|").replace("\n", " ")


def _compact_type(text):
    out = _escape(text)
    for verbose, short in TYPE_ALIASES:
        out = out.replace(verbose, short)
    return out


def _op_summary(desc):
    """Concise 1-line summary for the operations overview table; full detail stays under ## `<op>`."""
    depth = 0
    cut = len(desc)
    for idx, ch in enumerate(desc):
        if ch in "（(":
            depth += 1
        elif ch in "）)" and depth > 0:
            depth -= 1
        elif depth == 0 and ch in "。；":
            cut = idx
            break
    head = desc[:cut].strip()
    if head.startswith("NPC 对玩家尝试的回应："):
        return "NPC 对玩家尝试的五档回应（refuse / negotiate / partial / surface / genuine）"
    if head.startswith("新角色登场："):
        return "世界外新角色登场（明示成年、取自名字池、按层级补齐卡片；待命池角色请用 enter_scene）"
    return _escape(head)


def _default(value):
    return json.dumps(value, ensure_ascii=False)


def field_table(obj_spec, nested=None):
    """Markdown table for an Obj spec; nested object specs are collected."""
    from adult_tension import schema as S

    nested = nested if nested is not None else []
    lines = ["| 字段 | 类型 | 必填 | 说明 |\n", "|---|---|---|---|\n"]
    for name, field in obj_spec.fields.items():
        spec = field.spec
        inner = spec.inner if isinstance(spec, S.Nullable) else spec
        if isinstance(inner, S.Obj) and inner.fields:
            nested.append((name, inner))
        if isinstance(inner, S.List) and isinstance(inner.item, S.Obj) and inner.item.fields and not isinstance(inner.item, S.Tagged):
            nested.append((name + "[]", inner.item))
        if field.required:
            need = "是"
        elif field.default is not S.MISSING:
            need = "否，默认 `%s`" % _escape(_default(field.default))
        else:
            need = "否"
        lines.append("| `%s` | %s | %s | %s |\n" % (name, _compact_type(spec.doc()), need, _escape(field.desc or "")))
    return "".join(lines), nested


def render_spec(obj_spec, heading_level=3, skip_nested=()):
    text, nested = field_table(obj_spec)
    out = [text]
    seen = set(skip_nested)
    while nested:
        name, spec = nested.pop(0)
        if name in seen:
            continue
        seen.add(name)
        sub, more = field_table(spec)
        note = "%s\n\n" % spec.desc if spec.desc else ""
        out.append("\n%s `%s` 的字段\n\n%s%s" % ("#" * (heading_level + 1), name, note, sub))
        nested.extend(more)
    return "".join(out)


def render_commands():
    from adult_tension import errors
    from adult_tension.application import commands, specs

    lines = [GENERATED_NOTE, "# 命令参考\n\n"]
    lines.append("调用：`<python> \"<本 Skill 目录>/scripts/adult_tension.py\" <command> --json [--input-file \"<文件>\"] [--data-dir \"<目录>\"]`\n\n")
    lines.append("- 输入是一个 JSON 对象，来自 `--input-file \"<文件>\"`（UTF-8，可带 BOM）。需要输入的命令在没有 `--input-file` 且 stdin 不是终端时读取 stdin；可选输入只从 `--input-file` 读取（`--input-file -` 表示 stdin）。Windows 环境或 JSON 载荷含反斜杠 `\\`（如文件路径，防 `bash -c` 折叠 `\\\\`）时，一律写入 UTF-8 临时文件并用 `--input-file \"<文件>\"` 传入。\n")
    lines.append("- 任何输入都可以带 `\"encoding_check\": \"汉字\"`。值不对说明中文在传入途中被终端改坏（例如 PowerShell 5.1 的管道把中文变成 `?`），命令被拒（`INVALID_INPUT`，路径 `$.encoding_check`），改用 `--input-file \"<文件>\"` 传 UTF-8 文件。这个字段在命令处理之前去掉。\n")
    lines.append("- 输出是一个信封 `{\"ok\", \"data\", \"error\"}`，以 UTF-8 字节写到 stdout。成功与失败都附带 `next_request_id`（成功在 `data` 里，失败在 `error` 里），下一次写操作直接用它。\n")
    lines.append("- 全局参数：`--json`（输出 JSON，默认行为，保留兼容）、`--pretty`（缩进输出，含上下文、超限提示或查验页的响应过大时自动改用紧凑格式）、`--debug`、`--input-file \"<文件>\"`、`--data-dir \"<目录>\"`。\n")
    lines.append("- 写操作都带 `request_id`，会话内的写操作还带 `session_id` 与 `expected_revision`。同一 `request_id` 和同一输入重放时标记 `replayed: true`，不重复执行。当前局或旧回执超限时保留操作回执，移除叙事内容，按 `context_blocked` 处理。\n")
    lines.append("- 本机数据库中的会话内写入（含 `commit-turn`、撤销、边界、暂停和存档）以及指定 `slot` 的导入会等待 SQLite 同步。未交给引擎的正文仍只在对话中。写入或同步失败时保留原请求，按 `troubleshooting.md` 处理。\n")
    lines.append("- `context_bytes` 是同级 `context` 的紧凑 UTF-8 JSON 总字节数，包含 `size_bytes` 自身。兼容字段 `context.size_bytes` 只计去掉自身后的字节数。回执、模板、查验页和存档文件单独计算。\n")
    lines.append("- **先查 `data.context_blocked` 或 `error.context_blocked`。** 出现时没有叙事上下文，`context_bytes` 为 0。停止写正文、前情和选项，告知玩家原因。仍按 `ok` 和 `receipt` 确认存档或设定是否生效，不要重复提交。详见下方 `get-context`。\n")
    lines.append("- 开局、读档、导入（`new-game`、`load-slot`、`import-save`）与实际返回完整上下文的 `get-context`（含自动升级）另外返回 `commit_template`。模板已填好会话号，`turns` 内含单回合骨架（在场的人和最常用的操作），每个攒下的回合照它写一项。尖括号是要写的内容，`a|b` 表示选一个，用不上的操作删掉。带 `preview_time` 的 `get-context` 另外返回 `skip_template`，其中 `advance_time` 与每条必需的 `offscreen_beat` 已排好（攒下的回合要先记录，再预览）。\n")
    lines.append("- 开发开关（环境变量，由测试环境设置，玩家不需要）：`ADULT_TENSION_HOME` 指定数据目录；`ADULT_TENSION_INCLUDE_DRAFTS=1` 让未发布的世界参与开局与世界列表；`ADULT_TENSION_TRACE=<文件>` 把每次调用（参数、输入、信封、耗时）追加到该文件，供端到端评测采集。\n")
    lines.append(TYPE_LEGEND_COMMANDS + "\n")
    lines.append("## 命令一览\n\n| 命令 | 类别 | 输入 | 作用 | 专用参数 |\n|---|---|---|---|---|\n")
    input_names = {"none": "无", "optional": "可选", "required": "必填"}
    for name in sorted(commands.COMMANDS):
        cmd = commands.COMMANDS[name]
        flags = "、".join("`%s`" % flag for flag in cmd.flags) or "—"
        lines.append("| `%s` | %s | %s | %s | %s |\n" % (name, cmd.category, input_names[cmd.input], _escape(cmd.summary), flags))
    lines.append("\n## 输入字段\n")
    for name in sorted(commands.COMMANDS):
        cmd = commands.COMMANDS[name]
        if not cmd.spec:
            continue
        lines.append("\n### `%s`\n\n" % name)
        if name == "commit-turn":
            lines.append("每个回合（`turns[]`）的字段与操作列表见 `references/operations.md`。\n\n")
            lines.append(render_spec(getattr(specs, cmd.spec), skip_nested=("turns[]",)))
        else:
            lines.append(render_spec(getattr(specs, cmd.spec)))
        if name == "new-game":
            lines.append("\n普通开局按 `excludes.content_tags` 筛选世界、地点、组合、出场人物卡及活动或压力。只有待命卡命中时可用其他组合开局。混搭还会在抽取时检查候补卡。\n")
            lines.append("\n待命卡命中开局排除标签、已登记硬边界或暂停限制时，不推荐、不激活，也不能接受绑定它的转折。局中新增边界后，旧候选同样受限。撤销边界不影响开局排除。已登场人物和历史保留。接受可用转折会建立关联人物卡，入场另用 `enter_scene`。文字边界与未标注的剧情仍须自行遵守，每回合如实声明 `content_tags`。\n")
            lines.append("\n候补人物只继承符合当前玩家身份和社会位置的组合背景。没有匹配背景时，实际碰面才建立陌生关系。用待命名单里的名字，姓氏用尽时只用名。\n")
            lines.append("\n`opening.tension.meeting_reason` 和 `engines` 是本局在场人共同知道的相遇与张力。若只给出碰面地点，用当前活动和钩子展开，保留玩家选择。日常模式下，勿将 `chemistry`、人物处境或规则里的事故设想写成正在发生的危机。"
                         "`narrator_only` 中的资源差异、限制和可能目标只供构思开局，按人物各自所知写可见的试探。不要照抄、提前揭密、登记为已知事实，或替玩家设定意愿与行动。日常模式下，勿把 `limit_gap` 中的时间描述自行升级为倒计时。\n")
        if name == "export-save":
            lines.append("\n显式覆盖前先校验存档能否通过当前导入检查。文件上限与叙事上下文分开计算。超过 32 MiB 的完整 JSON 只能另存为查验副本，不能覆盖原文件。若返回 `importable: false`，明确告知玩家该副本无法导入恢复，请用 `save-slot` 保留完整进度。\n")
        if name == "import-save":
            lines.append("\n文件上限为 32 MiB。若响应丢失，用同一 `request_id` 和原输入查回执，已成功的路径导入不依赖文件仍在原处。要重新导入同一位置的新文件，使用新请求。\n")
        if name == "get-context":
            lines.append(
                "\n以返回的 `context.depth` 为准。若简要上下文无法在 6 KB 内保留玩家边界、关键事实、最近待办和在场把柄，`get-context` 会返回完整上下文和 `commit_template`。\n"
                "\n完整上下文上限是 32,768 字节。保留所有玩家边界原文。同一时间到期的事件按编号数值排序。若有 `event_titles_omitted`，较远待办仍列出 ID、类别、剩余分钟和玩家关联，用 `status` 的 `level: events` 核对完整标题。有 `prologue_merge` 时，`previous` 已含前情。\n"
                "\n若精简后仍超限，完整和简要都只返回 `context_blocked` 及必要回执。禁止按旧上下文、摘要或查验页续写。可分页核对、存档、导出存档、暂停，或按玩家明确指示调整边界、偏好或撤销回合。禁止自行删改边界。调整后再用 `get-context` 请求 `full`，取到上下文后仍遵守原暂停状态。\n"
                "\n`context_blocked.reason` 为 `proposed_record` 时，整批回合没有写入，`error.details[].path` 标出首次超限的 `$.turns[i]`。查验当前状态后再调整这次记录。为 `legacy_receipt` 时，旧操作已生效，重新查当前局即可。\n"
                "\n简要上下文的 `known_facts` 和完整上下文的 `player_facts` 中，"
                "`believed_not_true: true` 表示玩家角色仍信以为真，`known_false: true` 表示玩家角色已知这条消息为假。"
                "两个标记互斥。真事实不带这两个标记。旧档中若同一角色同时知道同键真相并留有误信记录，按已识破显示，不改原记录。"
                "知道任一条同键真相即可识破。已识破的消息保留原有 `milestone` 标记，按普通事实排序，不占关键事实的保留位置。"
                "快进预览的 `required_beats[].knows` 按各自 NPC 的认知使用相同标记。真相自动传开时，预览和结算的 `spread[].corrected` 列出被纠正的角色和假事实，仅在有纠正时返回。"
                "要确认当前认知，重新调用 `get-context`。\n"
            )
        if name == "status":
            lines.append("\n分页核对用 `level: boundaries`（按登记顺序，含 ID、原话与标签）或 `level: events`（按到期顺序）。首请求省略 `offset`。逐页读取 `items`，把 `next_offset` 作为下一页的 `offset`，为 `null` 时结束。每页最多 32 条。若 `revision` 改变，从头核对。旧档单条记录过长时返回 `oversized_index`，用 `export-save` 核对原文。\n")
            lines.append("\n调试级别的 `debug.brief_depth` 是请求简要上下文时实际返回的深度。`debug.context_bytes` 按请求分别统计 `brief` 和 `full` 返回的上下文对象的 UTF-8 JSON 字节数，包含 `size_bytes` 字段本身。\n")
        if name == "commit-turn":
            lines.append(
                "\n**一次记录**：一次 `commit-turn` 记录 `turns` 里的回合（1–%d 项，按发生的顺序）。"
                "引擎逐项应用，每项是一个回合，各自可以撤销；任何一项不合法，整次记录被拒、状态不变，错误路径以 `$.turns[i]` 开头。"
                "只有第一项可以写 `replaces_turn`；无随机掷骰的普通 `deadline` 到期可在批内顺滑结算，含 `roll`、`twist_accept` 或其他到期事件的回合只能作为 `turns` 的最后一项（须按引擎裁定结果续写正文）。"
                "上下文 `requests` 要求的章节摘要、前情写在第一项；记录中途引擎新提出的要求在记录结束时才出现，由下一次记录的第一项补上。"
                "返回 `turns`（每项的 `turn`、`applied`、`resolved_events`、`simulation`）、时钟和下一回合的上下文。单次提交多于 1 个回合时返回 `full`。单回合默认返回 `brief`，上次提交失败后、地点变化、有新角色入场/登场、跨日、出现 `requests.prologue` 或当前回合为 5 的倍数时返回 `full`。简要上下文还可能因容量不足自动升级，以 `context.depth` 为准。\n" % specs.RECORD_MAX_TURNS
            )
    lines.append("\n## 错误码\n\n| 码 | 含义 | 退出码 |\n|---|---|---|\n")
    for code, text in errors.ERROR_DESCRIPTIONS.items():
        lines.append("| `%s` | %s | %d |\n" % (code, _escape(text), errors.exit_code_for(code)))
    lines.append("\n## 退出码\n\n| 退出码 | 类别 |\n|---|---|\n")
    lines.append("| %d | 成功 |\n" % errors.EXIT_OK)
    lines.append("| %d | 输入与领域错误：按 `details` 修正后重新提交 |\n" % errors.EXIT_INPUT)
    lines.append("| %d | 环境错误：Python、数据目录、存储占用、版本 |\n" % errors.EXIT_ENVIRONMENT)
    lines.append("| %d | 内部运行异常：状态未改变，附日志路径 |\n" % errors.EXIT_INTERNAL)
    return "".join(lines)


def render_operations():
    from adult_tension import schema as S
    from adult_tension.domain import ops, structure

    lines = [GENERATED_NOTE, "# 操作参考\n\n"]
    lines.append("`commit-turn` 的 `turns[]` 每项里都有一个 `operations` 操作数组。每回合的操作按顺序应用，后面的操作看得到前面操作的效果；任何一项不合法，整次提交被拒绝、状态不变，错误列出全部问题及其 JSON 路径。NPC 拒绝玩家（`npc_response: refuse`）是合法的叙事结果，不是错误。\n\n")
    lines.append("单个回合的 `operations` 里没有 `advance_time` 时，该回合时钟默认推进 %d 分钟。单次推进上限 %d 天。\n\n" % (structure.DEFAULT_ADVANCE_MINUTES, structure.MAX_ADVANCE_MINUTES // structure.MINUTES_PER_DAY))
    lines.append(TYPE_LEGEND_ID)
    lines.append("## 每个回合的字段\n\n`commit-turn` 的 `turns` 里每一项：\n\n")
    from adult_tension.domain.turn import commit_fields

    lines.append(render_spec(S.Obj(commit_fields()), 2))
    lines.append("\n## 操作一览\n\n完整约束与字段见下文对应小节。\n\n| op | 作用 |\n|---|---|\n")
    for name in ops.SPECS:
        lines.append("| `%s` | %s |\n" % (name, _op_summary(ops.DESCRIPTIONS[name])))
    shared_card_nested = ("identity", "decision", "intimacy", "voices", "situation", "schedule[]")
    for name, spec in ops.SPECS.items():
        lines.append("\n## `%s`\n\n%s\n\n" % (name, ops.DESCRIPTIONS[name]))
        if name == "promote_character":
            lines.append(render_spec(spec, skip_nested=shared_card_nested))
            lines.append(
                "\n`identity`、`decision`、`intimacy`、`voices`、`situation`、`schedule`（含 `pressure_responses`、`exits[]`）的子字段见上文 [`introduce_character`](#introduce_character)。\n"
            )
        else:
            lines.append(render_spec(spec))
        branch = ops.HANDLERS[name][1]
        if not branch:
            lines.append("\n不能出现在 `roll` 的分支里。\n")
    lines.append("\n## 取值表\n\n")
    lines.append("- 回应光谱：%s\n" % "、".join("`%s` %s" % (k, v) for k, v in structure.RESPONSE_LABELS.items()))
    lines.append("- 关系阶段（世界可改名）：%s\n" % "、".join("`%s` %s" % (k, v) for k, v in structure.STAGE_LABELS.items()))
    lines.append("- 事件到期：%s；`chance` 由引擎掷骰得到 `hit` / `miss`\n" % "、".join("`%s` → `%s`" % (k, v) for k, v in structure.DUE_OUTCOME.items()))
    lines.append(
        "- 状况：%s（各项状况仅作角色状态记录，均不阻断当面或亲密互动）\n"
        % "、".join("`%s`" % k for k in structure.CONDITION_KINDS)
    )
    return "".join(lines)


def render_worlds(content_dir=None):
    from adult_tension.application.service import one_line
    from adult_tension.content.store import ContentStore

    store = ContentStore(content_dir or os.path.join(_runtime.SKILL_ROOT, "content"))
    index = store.index()
    lines = [GENERATED_NOTE, "# 世界列表\n\n"]
    lines.append("内容版本：`%s`。只有 `released` 的世界参与随机开局、出现在 `list-worlds` 里。" % index["content_version"])
    lines.append("玩家问某类题材时用 `list-worlds` 带 `query`，点名开局用 `new-game` 的 `world_query`，都按标题、时代、地方和完整介绍匹配。")
    lines.append("“有超自然的”“不要灾难的”这类按内容标签浏览：`list-worlds` 带 `tags` / `exclude_tags`。\n\n")
    released = [w for w in index["worlds"] if w["status"] == "released"]
    lines.append("| 内容标签 | ID | 已发布世界数 |\n|---|---|---|\n")
    for tag in store.tags()["tags"]:
        if tag.get("kind") == "custom":
            continue
        lines.append("| %s | `%s` | %d |\n" % (tag["label"], tag["id"], sum(tag["id"] in w["content_tags"] for w in released)))
    lines.append("\n")
    modes = {"daily": "日常", "pressure": "压力"}
    if released and all(list(w["modes"]) == ["daily", "pressure"] for w in released):
        lines.append("下表共 %d 个已发布（`released`）世界，均支持**日常**与**压力**两种模式。\n\n" % len(released))
        lines.append("| 世界 | ID | 一句话 |\n|---|---|---|\n")
        for world in released:
            lines.append("| %s | `%s` | %s |\n" % (world["title"], world["id"], _escape(one_line(world["summary"]))))
    else:
        lines.append("| 世界 | ID | 一句话 | 模式 | 状态 |\n|---|---|---|---|---|\n")
        for world in released:
            lines.append(
                "| %s | `%s` | %s | %s | %s |\n"
                % (world["title"], world["id"], _escape(one_line(world["summary"])), "、".join(modes[m] for m in world["modes"]), world["status"])
            )
    return "".join(lines)


CUSTOM_EXAMPLE = os.path.join(_runtime.REPO_ROOT, "content-src", "examples", "custom_world.json")


def render_custom_world(content_dir=None):
    from adult_tension.content.store import ContentStore
    from adult_tension.domain import structure as ST
    from adult_tension.domain import worldpack

    m = ST.CUSTOM_MINIMUMS
    with open(CUSTOM_EXAMPLE, "rb") as handle:
        example = handle.read().decode("utf-8").strip()
    lines = [GENERATED_NOTE, "# 自定义世界\n\n"]
    lines.append(
        "玩家要的时代或地方不在任何世界里、并且选了自定义世界时，你写一个小型世界包，放进 `new-game` 的 `custom_world` 字段提交。"
        "引擎用与正式世界相同的校验器检查它：数量下限更低，其余规则一条不降。"
        "它存在这一局的存档里（玩家说“保存世界”才另存一份）：不进世界列表，不参与开局去重，也不能“重开 N 号”（用同一个世界包和同一个种子重新开局即可复现）。\n\n"
    )
    lines.append("## 提交与修正\n\n")
    lines.append("1. 先和玩家确认：时代与地方、日常还是压力、想见到的两三个人。玩家没说的，按时代常识补齐，不要追问细节。\n")
    lines.append("2. 可写简略种子（给出 `title`、`era`、`premise`、2–3 名人物、2 个地点与 1 个钩子即可，亦可用 `\"extends\": \"base_...\"` 继承 12 套时代底包，由引擎确定性补齐缺省项并剔除撞名），或从文末示例改起写完整 JSON 对象（`\"custom\": true`，`id` 建议以 `custom_` 开头，避免与内置世界重名）。\n")
    lines.append("3. 直接调用 `new-game`（不先用 `verify-content` 预检，它是开发工具），输入 `{\"request_id\", \"mode\", \"custom_world\": {...}}`；可带 `seed`、`player`、`npc_gender_preference`、`preferences`、`excludes.content_tags`，不带 `world_query`、`my_world`、`locks.world_id`、`excludes.world_ids`、`replay`。\n")
    lines.append("4. 返回 `CONTENT_ERROR` 时，`details` 一次列出全部问题，路径以 `$.custom_world` 开头；逐条改好，换新的 `request_id` 重新提交。只有需要玩家补设定时才把问题讲给玩家。\n")
    lines.append("5. 开局后玩家说“保存世界 名字”：`save-world` 存下这一局的世界包；以后 `new-game` 带 `\"my_world\": \"名字\"`（不写 `custom_world`）再开，运行时按同样的规则重新校验。`my-worlds` 列出，`delete-world` 删除。\n\n")
    lines.append("## 数量下限\n\n| 项 | 下限 |\n|---|---|\n")
    rows = [
        ("世界规则 `rules`", m["rules"]),
        ("地点 `locations`", m["locations"]),
        ("人物模板 `character_templates`", m["character_templates"]),
        ("人物组合 `cast_combos`", m["cast_combos"]),
        ("张力引擎 `tension_engines`", m["tension_engines"]),
        ("玩家身份 `player_identities`", m["player_identities"]),
        ("钩子 `hooks`", m["hooks"]),
        ("姓 `name_pools.family`", m["family"]),
        ("名（女、男、中性名合计）", m["given_total"]),
    ]
    for label, need in rows:
        lines.append("| %s | %d |\n" % (label, need))
    lines.append("| 按要开的模式：日常活动 `daily_activities` 或压力 `pressures` | %d |\n\n" % m["mode_items"])
    lines.append(
        "要开日常模式就写够日常活动，要开压力模式就写够压力；模式是“随便”时，只写够了一种就开那一种，两种都够就随机。"
        "其余列表（风俗、背景人物、关系渠道、转折、昵称规则）可以为空；写了就按同样的规则检查。"
        "名池小的世界，同性别的名用完后引擎先用中性名，再重复；每种性别各写 4 个名最稳妥。\n\n"
    )
    lines.append(
        "## 两种开局怎样共用素材\n\n"
        "默认共用相遇理由和张力。优先写两种模式都成立的日常往来、关系和规矩。单场事故写在对应压力的 `trigger` 里。"
        "已有文字确实只适合压力开局时，才使用以下可选字段。\n\n"
        "- 在 `tension_engines[]` 标 `pressure_only: true`，引用它的组合在日常开局会跳过这条张力。"
        "若某组合因此一条也不剩，优先给它引用另一条日常张力，也可以在组合上用 `daily_tension_rule_id` 引用一条本世界公开的长期规矩。\n"
        "- 在 `cast_combos[]` 标 `meeting_pressure_only: true`，压力开局保留原相遇理由，日常只登记实际碰面地点，"
        "由选中的活动和钩子展开相遇。不要把秘密、未完成的行动或某场事故的结果提前写成共同事实。\n\n"
    )
    lines.append("## 不降低的规则\n\n")
    lines.append("- **成年**：人物模板、背景人物、玩家身份的 `age_range` 下限 ≥ 18；人物模板与背景人物写明 `adult_context`（成年身份与处境）。\n")
    lines.append(
        "- **校园与师徒意象**：%s 这类词只能出现在明示成年的语境里——同一条文字（或该人物的 `adult_context`）里要有 %s 之类的词。\n"
        % ("、".join(worldpack.MINOR_TERMS), "、".join(worldpack.ADULT_MARKERS))
    )
    lines.append(
        "- **性别可变**：`gender: \"any\"` 的人物，文本里不写“他”“她”，用 `{npc.ta}`；人物组合用 `{槽位.name}`/`{槽位.ta}`，钩子用 `{npc.*}` 或 `{槽位.*}`，转折用已写进 `requires` 的 `{模板ID.*}`。"
        "可用属性：`name`、`ta`、`family`、`given`、`call`、`role`、`title`。`{family}`、`{given}`、`{given_last}` 只用在称呼模板里。\n"
    )
    lines.append(
        "- **占位的作用域**：人物模板与背景人物用 `npc`、`player`；钩子用 `npc` 或其 `slot`、`player`；人物组合用它的槽位与 `player`；"
        "转折用已写进其 `requires` 的人物模板 ID 与 `player`；压力只有 `player`（带 `leverage` 时加上把柄双方）；日常活动只有 `player`；世界层、规则、地点、玩家身份、张力引擎、关系渠道的文字不用占位（玩家身份的称呼模板除外）。"
        "注意原样显示字段（人物模板的 `adult_context`/`public_role`/`gender_reason`、背景人物的 `adult_context`/`role`/`name`、日常活动与压力的 `title`、地点的 `name`）不做占位替换，严禁写 `{...}`。\n"
    )
    lines.append("- **引用按 ID**：地点出口、组合槽位与张力引擎、钩子槽位、活动与压力的地点都要能解析；ID 在包内唯一，`player` 是保留字。\n")
    lines.append("- **时代**：`forbidden_terms` 写本世界不该出现的词（器物、说法），校验器扫描全部文本。\n")
    lines.append(
        "- **有内容**：不写空串、“待补”“TODO”“—”或与字段名相同的文字；同一包内不写重复的整句。"
        "地点至少一个 `public`、一个 `semi` 或 `private`，任意两个地点的 `privacy`、`visibility`、`affordances` 不能完全相同。\n"
    )
    lines.append("- **压力**：五拍齐全，`near.deadline_minutes` 大于 `immediate.minutes`，出路至少两条且各有代价；带 `leverage` 标记的压力写明 `leverage` 的双方与依据，`holder` 与 `subject` 可为槽位或 `player`（双向均可拿捏），其中的非 `player` 槽位要同在某个人物组合里。\n")
    lines.append(
        "- **篇幅**：一个人物模板的全部文字合计 ≤ %d 字，一个压力 ≤ %d 字（不含 ID 与标签）——在场的人物卡与压力每回合都进上下文，太长会挤掉别人。\n"
        % (worldpack.ST.TEMPLATE_TEXT_MAX, worldpack.ST.PRESSURE_TEXT_MAX)
    )
    lines.append(
        "- **称呼**：带性别的称呼（先生、小姐、少爷、哥、姐……）只给性别已定的人：这样的称呼与绰号模板要标上 `male` 或 `female`；"
        "不限性别的玩家身份要同时有给男、女玩家的称呼；正文里不写“{player.name}先生”，用 `{player.title}` 或 `{player.call}`。"
        "绰号模板会抽给本世界任何同性别的人，所以只写人人适用的叫法（小{family}、阿{given_last}、{given}），不写职务头衔。\n"
    )
    lines.append(
        "- **人名**：人物的名字由引擎从名字池抽取，正文里不写名字池里的名字（两个字以上的名），用 `{npc.name}`、`{槽位.given}` 这类占位或身份称呼；"
        "名字池里也不放会在正文里当普通词用的名（秋水、斥候），也不放背景人物已经用掉的名。\n"
    )
    tags = [t for t in ContentStore(content_dir or os.path.join(_runtime.SKILL_ROOT, "content")).tags()["tags"] if t.get("kind") != "custom"]
    lines.append("- **标签**：`content_tags` 与各处 `tags` 只能用内容标签表里的 ID：%s（`custom` 仅用于玩家边界，不用于世界筛选与内容标签）。\n\n" % "、".join("`%s` %s" % (t["id"], t["label"]) for t in tags))
    lines.append("## 字段\n\n")
    lines.append(TYPE_LEGEND_ID)
    lines.append(render_spec(worldpack.WORLD, 2))
    lines.append("\n## 示例\n\n一个能通过校验、两种模式都能开局的最小世界：\n\n```json\n%s\n```\n" % example)
    return "".join(lines)


def generated_files(content_dir=None):
    """Map of reference file name -> expected content."""
    _runtime.use_runtime()
    return {
        "commands.md": render_commands(),
        "operations.md": render_operations(),
        "worlds.md": render_worlds(content_dir),
        "custom_world.md": render_custom_world(content_dir),
    }


def main(argv):
    check = "--check" in argv
    root = _runtime.opt_value(argv, "--stage") if "--stage" in argv else _runtime.SKILL_ROOT
    target_dir = os.path.join(root, "references")
    stale = []
    for name, content in generated_files(os.path.join(root, "content")).items():
        path = os.path.join(target_dir, name)
        current = None
        if os.path.exists(path):
            with open(path, "rb") as handle:
                current = handle.read().decode("utf-8")
        if current != content:
            stale.append(name)
            if not check:
                with open(path, "wb") as handle:
                    handle.write(content.encode("utf-8"))
    if check and stale:
        print("stale: " + ", ".join(stale))
        return 1
    print(("updated: " + ", ".join(stale)) if stale else "up to date")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
