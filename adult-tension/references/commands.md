<!-- 本文件由 tools/gen_references.py 生成，不要手改。 -->

# 命令参考

调用：`<python> "<本 Skill 目录>/scripts/adult_tension.py" <command> --json [--input-file "<文件>"] [--data-dir "<目录>"]`

- 输入是一个 JSON 对象，来自 `--input-file "<文件>"`（UTF-8，可带 BOM）。需要输入的命令在没有 `--input-file` 且 stdin 不是终端时读取 stdin；可选输入只从 `--input-file` 读取（`--input-file -` 表示 stdin）。Windows 环境或 JSON 载荷含反斜杠 `\`（如文件路径，防 `bash -c` 折叠 `\\`）时，一律写入 UTF-8 临时文件并用 `--input-file "<文件>"` 传入。
- 任何输入都可以带 `"encoding_check": "汉字"`。值不对说明中文在传入途中被终端改坏（例如 PowerShell 5.1 的管道把中文变成 `?`），命令被拒（`INVALID_INPUT`，路径 `$.encoding_check`），改用 `--input-file "<文件>"` 传 UTF-8 文件。这个字段在命令处理之前去掉。
- 输出是一个信封 `{"ok", "data", "error"}`，以 UTF-8 字节写到 stdout。成功与失败都附带 `next_request_id`（成功在 `data` 里，失败在 `error` 里），下一次写操作直接用它。
- 全局参数：`--json`（输出 JSON，默认行为，保留兼容）、`--pretty`（缩进输出，含上下文、超限提示或查验页的响应过大时自动改用紧凑格式）、`--debug`、`--input-file "<文件>"`、`--data-dir "<目录>"`。
- 可选全局参数 `--context-format auto|standard|compact`。默认 `auto` 在四人混搭开局、记录和撤销时复用本条响应的重复资料。续玩或读档用 `compact` 可让 `get-context`、`load-slot`、`import-save` 也按表头读取。需要旧版结构的程序用 `standard`，超大开局仍按原有上限处理。参数写在命令行，勿放进 JSON。读法见 `flows.md` §6–7。
- 写操作都带 `request_id`，会话内的写操作还带 `session_id` 与 `expected_revision`。同一 `request_id` 和同一输入重放时标记 `replayed: true`，不重复执行。当前局或旧回执超限时保留操作回执，移除叙事内容，按 `context_blocked` 处理。
- 本机数据库中的会话内写入（含 `commit-turn`、撤销、边界、暂停和存档）以及指定 `slot` 的导入会等待 SQLite 同步。未交给引擎的正文仍只在对话中。写入或同步失败时保留原请求，按 `troubleshooting.md` 处理。
- `context_bytes` 是同级 `context` 的紧凑 UTF-8 JSON 总字节数，包含 `size_bytes` 自身。兼容字段 `context.size_bytes` 只计去掉自身后的字节数。回执、模板、查验页和存档文件单独计算。
- **先查 `data.context_blocked` 或 `error.context_blocked`。** 出现时没有叙事上下文，`context_bytes` 为 0。停止写正文、前情和选项，告知玩家原因。仍按 `ok` 和 `receipt` 确认存档或设定是否生效，不要重复提交。详见下方 `get-context`。
- 开局、读档、导入（`new-game`、`load-slot`、`import-save`）与实际返回完整上下文的 `get-context`（含自动升级）另外返回 `commit_template`。模板已填好会话号，`turns` 内含单回合骨架（在场的人和最常用的操作），每个攒下的回合照它写一项。尖括号是要写的内容，`a|b` 表示选一个，用不上的操作删掉。带 `preview_time` 的 `get-context` 另外返回 `skip_template`，其中 `advance_time` 与每条必需的 `offscreen_beat` 已排好（攒下的回合要先记录，再预览）。
- 开发开关（环境变量，由测试环境设置，玩家不需要）：`ADULT_TENSION_HOME` 指定数据目录；`ADULT_TENSION_INCLUDE_DRAFTS=1` 让未发布的世界参与开局与世界列表；`ADULT_TENSION_TRACE=<文件>` 把每次调用（参数、输入、信封、耗时）追加到该文件，供端到端评测采集。
- 字段类型简写：`ID` = ASCII 小写短标识 `[a-z0-9_]{1,40}`（≤40 字）；`SessionId` = 会话 ID（形如 `s_1a2b3c4d`，≤40 字）；`RequestId` = 8–64 位 `[A-Za-z0-9_-]`（直接用上一次返回的 `next_request_id`）。

## 命令一览

| 命令 | 类别 | 输入 | 作用 | 专用参数 |
|---|---|---|---|---|
| `commit-turn` | session_write | 必填 | 叙事回合：提交操作，返回结果与下一回合上下文 | — |
| `delete-slot` | session_write | 必填 | 删除存档（需要 confirm: true） | — |
| `delete-world` | create | 必填 | 删除保存的世界（需要 confirm: true） | — |
| `doctor` | diagnostic | 无 | 检查环境并完成首次初始化（幂等） | — |
| `export-report` | read | 必填 | 导出纯离线暗流关系图谱与一键打码长图战报（.html） | — |
| `export-save` | read | 必填 | 把会话或存档导出为文件（带完整性校验值） | — |
| `get-context` | read | 必填 | 当前上下文（brief / full）；可带快进预览 preview_time 与转折候选 want_twist | — |
| `guide` | read | 可选 | 新玩家的游玩指南（“怎么玩”）：固定文字，原样转述 | — |
| `import-save` | create | 必填 | 导入导出文件，得到一个新会话（可同时写入存档槽） | — |
| `list-sessions` | read | 可选 | 最近的会话（续玩、恢复） | — |
| `list-slots` | read | 无 | 存档列表 | — |
| `list-worlds` | read | 可选 | 世界列表、一句话介绍、支持的模式 | `--include-drafts` |
| `load-slot` | create | 必填 | 读档：创建新的会话副本，原存档不变 | — |
| `my-worlds` | read | 无 | 玩家保存的自定义世界 | — |
| `new-game` | create | 必填 | 开局 | `--include-drafts` |
| `save-slot` | session_write | 必填 | 存档（省略名字时存到当前槽或自动命名） | — |
| `save-world` | create | 必填 | 保存这一局的自定义世界，以后用 new-game 的 my_world 再开 | — |
| `set-boundary` | session_write | 必填 | 登记或撤销硬边界 | — |
| `set-preferences` | session_write | 必填 | 内心可见、叙事助手、离屏推演、智能松紧、语态、人称、配对偏好、节奏、尺度 | — |
| `set-safety` | session_write | 必填 | 暂停、恢复、换个场景 | — |
| `smoke` | dev | 可选 | 在临时数据目录用假叙述者跑一条短局 | `--seed`、`--turns` |
| `status` | read | 必填 | 状态：brief 六行 / detail 状态+ / debug 调试 / boundaries 边界原文 / events 待办查验 | — |
| `timeline` | create | 必填 | 平行时间线故事树：查看命运锚点、分叉平行新线、对比两条故事线 | — |
| `undo-turn` | session_write | 必填 | 撤销上一回合（最多退到本次读档或开局） | — |
| `verify-content` | dev | 可选 | 校验全部内容（结构、语义、时代、固定种子开局、多样性） | `--world`、`--stats`、`--skip-diversity`、`--file` |
| `version` | read | 无 | Skill、内容、存档格式、RNG 版本 | — |

## 输入字段

### `commit-turn`

每个回合（`turns[]`）的字段与操作列表见 `references/operations.md`。

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `session_id` | `SessionId` | 是 |  |
| `request_id` | `RequestId` | 是 |  |
| `expected_revision` | 整数 1..1000000000 | 是 | 上一次返回的 revision |
| `turns` | 数组（对象（回合），1–12 项） | 是 | 这次记录的回合，按发生的顺序；引擎逐项应用，全有或全无 |

**一次记录**：一次 `commit-turn` 记录 `turns` 里的回合（1–12 项，按发生的顺序）。引擎逐项应用，每项是一个回合，各自可以撤销；任何一项不合法，整次记录被拒、状态不变，错误路径以 `$.turns[i]` 开头。只有第一项可以写 `replaces_turn`；无随机掷骰的普通 `deadline` 到期可在批内顺滑结算，含 `roll`、`twist_accept` 或其他到期事件的回合只能作为 `turns` 的最后一项（须按引擎裁定结果续写正文）。上下文 `requests` 要求的章节摘要、前情写在第一项；记录中途引擎新提出的要求在记录结束时才出现，由下一次记录的第一项补上。返回 `turns`（每项的 `turn`、`applied`、`resolved_events`、`simulation`）、时钟和下一回合的上下文。单次提交多于 1 个回合时返回 `full`。单回合默认返回 `brief`，上次提交失败后、地点变化、有新角色入场/登场、跨日、出现 `requests.prologue` 或当前回合为 5 的倍数时返回 `full`。简要上下文还可能因容量不足自动升级，以 `context.depth` 为准。

### `delete-slot`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `session_id` | `SessionId` | 是 |  |
| `request_id` | `RequestId` | 是 |  |
| `expected_revision` | 整数 1..1000000000 | 是 | 上一次返回的 revision |
| `name` | 字符串，≤60 字 | 是 |  |
| `confirm` | 布尔 | 否，默认 `false` | 玩家确认删除后才为 true |

### `delete-world`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `request_id` | `RequestId` | 是 |  |
| `name` | 字符串，≤60 字 | 是 |  |
| `confirm` | 布尔 | 否，默认 `false` | 玩家确认删除后才为 true |

### `export-report`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `session_id` | `SessionId` 或 null | 否，默认 `null` | 导出当前游玩进度的关系图谱与剧情战报（与 slot 二选一，必填其一） |
| `slot` | 字符串，≤60 字 或 null | 否，默认 `null` | 导出这个存档的关系图谱与剧情战报（与 session_id 二选一，必填其一） |
| `kind` | 枚举：`all` / `graph` / `poster` | 否，默认 `"all"` | all 关系图谱+长图战报双视图 / graph 暗流关系图谱 / poster 竖版长图剧情战报 |
| `title` | 字符串，≤80 字 或 null | 否，默认 `null` | 可选自定义标题（省略时自动采用世界标题） |
| `path` | 字符串，≤400 字 或 null | 否，默认 `null` | 玩家明确给出的绝对路径（.html）；不给时写到数据目录的 exports/ |
| `overwrite` | 布尔 | 否，默认 `false` |  |

### `export-save`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `session_id` | `SessionId` 或 null | 否，默认 `null` | 导出这个会话的当前状态（与 slot 二选一，必填其一） |
| `slot` | 字符串，≤60 字 或 null | 否，默认 `null` | 导出这个存档（与 session_id 二选一，必填其一） |
| `path` | 字符串，≤400 字 或 null | 否，默认 `null` | 玩家明确给出的绝对路径（.json）；不给时写到数据目录的 exports/ |
| `overwrite` | 布尔 | 否，默认 `false` |  |

显式覆盖前先校验存档能否通过当前导入检查。文件上限与叙事上下文分开计算。超过 32 MiB 的完整 JSON 只能另存为查验副本，不能覆盖原文件。若返回 `importable: false`，明确告知玩家该副本无法导入恢复，请用 `save-slot` 保留完整进度。

### `get-context`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `session_id` | `SessionId` | 是 |  |
| `depth` | 枚举：`brief` / `full` | 否，默认 `"brief"` | brief 简要上下文（≤6 KB，必要时升级）/ full 完整上下文（≤32 KB）。必要内容放不下时两种深度均只返回 context_blocked 和恢复入口 |
| `preview_time` | 对象（预览推进） 或 null | 否，默认 `null` | 快进预览：返回目标时钟、将到期的事件与确定性结果、必须写离屏片段的 NPC（附目标与信息集）、将到期的状态；不改变状态 |
| `want_twist` | 布尔 | 否，默认 `false` | 玩家说“来点转折”时为 true：返回 2–3 个类别不同的转折候选 |

#### `preview_time` 的字段

与 advance_time 相同：minutes / until / days 三选一

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `minutes` | 整数 1..43200 | 否 |  |
| `until` | 枚举：`morning` / `noon` / `evening` / `night` / `next_morning` | 否 |  |
| `days` | 整数 1..30 | 否 |  |

以返回的 `context.depth` 为准。若简要上下文无法在 6 KB 内保留玩家边界、关键事实、最近待办和在场把柄，`get-context` 会返回完整上下文和 `commit_template`。

完整上下文上限是 32,768 字节。保留所有玩家边界原文。同一时间到期的事件按编号数值排序。若有 `event_titles_omitted`，较远待办仍列出 ID、类别、剩余分钟和玩家关联，用 `status` 的 `level: events` 核对完整标题。有 `prologue_merge` 时，`previous` 已含前情。

若精简后仍超限，完整和简要都只返回 `context_blocked` 及必要回执。禁止按旧上下文、摘要或查验页续写。可分页核对、存档、导出存档、暂停，或按玩家明确指示调整边界、偏好或撤销回合。禁止自行删改边界。调整后再用 `get-context` 请求 `full`，取到上下文后仍遵守原暂停状态。

`context_blocked.reason` 为 `proposed_record` 时，整批回合没有写入，`error.details[].path` 标出首次超限的 `$.turns[i]`。查验当前状态后再调整这次记录。为 `legacy_receipt` 时，旧操作已生效，重新查当前局即可。

简要上下文的 `known_facts` 和完整上下文的 `player_facts` 中，`believed_not_true: true` 表示玩家角色仍信以为真，`known_false: true` 表示玩家角色已知这条消息为假。两个标记互斥。真事实不带这两个标记。旧档中若同一角色同时知道同键真相并留有误信记录，按已识破显示，不改原记录。知道任一条同键真相即可识破。已识破的消息保留原有 `milestone` 标记，按普通事实排序，不占关键事实的保留位置。快进预览的 `required_beats[].knows` 按各自 NPC 的认知使用相同标记。真相自动传开时，预览和结算的 `spread[].corrected` 列出被纠正的角色和假事实，仅在有纠正时返回。要确认当前认知，重新调用 `get-context`。

### `guide`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `session_id` | `SessionId` 或 null | 否，默认 `null` | 正在玩的会话；不给时是还没开局的版本 |
| `topic` | 枚举：`play` / `custom_world` | 否，默认 `"play"` | play 怎么玩 / custom_world 自定义世界的灵感清单 |

### `import-save`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `request_id` | `RequestId` | 是 |  |
| `path` | 字符串，≤400 字 或 null | 否，默认 `null` | 导出文件的路径（与 data 二选一，必填其一） |
| `data` | 导出的 JSON 对象 或 null | 否，默认 `null` | 玩家粘贴的导出内容（整个 JSON 对象；与 path 二选一，必填其一） |
| `slot` | 字符串，≤60 字 或 null | 否，默认 `null` | 同时写入这个存档槽（可省略） |
| `overwrite` | 布尔 | 否，默认 `false` | 存档名已被占用时，玩家确认覆盖 |

文件上限为 32 MiB。若响应丢失，用同一 `request_id` 和原输入查回执，已成功的路径导入不依赖文件仍在原处。要重新导入同一位置的新文件，使用新请求。

### `list-sessions`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `limit` | 整数 1..20 | 否，默认 `10` |  |

### `list-worlds`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `include_drafts` | 布尔 | 否，默认 `false` |  |
| `audience` | 枚举：`male` / `female` / `any` | 否，默认 `"any"` | 受众分池：male 男性向（排除女性向男主包）/ female 女性向（优先男主与双性适配包）/ any 不限 |
| `theme` | `ID` 或 null | 否，默认 `null` | 题材大类 ID（见 sample_themes 返回的 12 大题材），过滤该题材下的世界 |
| `sample_themes` | 整数 1..10 或 null | 否，默认 `null` | 按受众池抽取 N 个非空题材大类（如开局抽 5 个题材供选），返回 themes 与 can_reroll_themes |
| `exclude_themes` | 数组（`ID`，0–30 项） | 否，默认 `[]` | 换一批重随题材时排除已展示过的题材 ID（全部排空时自动回绕） |
| `sample` | 整数 1..10 或 null | 否，默认 `null` | 跨时代与地域打散抽取 N 个候选世界（如开局抽 5 个供选） |
| `exclude_world_ids` | 数组（`ID`） | 否，默认 `[]` | 换一批时排除已展示的世界 ID，不能重复。上限为 256 与世界索引总数中的较大值 |
| `seed` | 整数 1..999999 或 null | 否，默认 `null` | sample 抽样随机种子（省略时每次随机抽新的一批） |
| `query` | 字符串，≤40 字 或 null | 否，默认 `null` | 玩家问某类题材、时代、地方时的关键词（例如“港口”“民国”），与 new-game 的 world_query 同一套匹配；只列出匹配的世界，最相关的在前，最多 20 个 |
| `tags` | 数组（`ID`，0–10 项） | 否，默认 `[]` | 内容标签 ID（见返回的 tag_counts），只列出同时包含全部指定标签的世界；“有超自然的”是 supernatural |
| `exclude_tags` | 数组（`ID`，0–20 项） | 否，默认 `[]` | 内容标签 ID，排除带有任一指定标签的世界；“不要灾难”是 disaster |

### `load-slot`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `request_id` | `RequestId` | 是 |  |
| `name` | 字符串，≤60 字 | 是 |  |

### `new-game`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `request_id` | `RequestId` | 是 |  |
| `mode` | 枚举：`daily` / `pressure` / `random` 或 null | 否，默认 `null` | daily 日常 / pressure 压力 / random 玩家明确说“随便”时；replay 时可省略 |
| `audience` | 枚举：`male` / `female` / `any` | 否，默认 `"any"` | 受众分池：male 男性向 / female 女性向 / any 不限 |
| `theme` | `ID` 或 null | 否，默认 `null` | 按题材大类在对应受众池内随机抽选世界直接开局（见 list-worlds 的 sample_themes）；不与 locks.world_id、world_query、custom_world、my_world、remix、replay 同用 |
| `seed` | 整数 1..999999 或 null | 否，默认 `null` |  |
| `replay` | 布尔 | 否，默认 `false` | “重开 N 号”：按本机记录的该种子开局条件复现 |
| `world_query` | 字符串，≤40 字 或 null | 否，默认 `null` | 玩家点名的世界名称或关键词（例如“港口夜班”“凡尔赛”），运行时按标题、ID、时代、地域与完整简介匹配；唯一命中即开局，多个匹配返回 NO_MATCH 附 candidates，无匹配返回 NOT_FOUND。不与 locks.world_id、custom_world、my_world、remix、replay 同用 |
| `locks` | 对象（锁定） | 否，默认 `{}` |  |
| `excludes` | 对象（排除） | 否，默认 `{}` |  |
| `player` | 对象（玩家设定） | 否，默认 `{}` |  |
| `npc_gender_preference` | 枚举：`any` / `mostly_female` / `mostly_male` / `female_only` / `male_only` / `mixed` | 否，默认 `"any"` |  |
| `remix` | 对象（全明星混搭） 或 null | 否，默认 `null` | 全明星跨界混搭开局：从现有世界抽取多位核心角色同台博弈；不与 custom_world、my_world、locks.world_id、excludes.world_ids、replay、world_query 同用 |
| `custom_world` | 自定义世界包 或 null | 否，默认 `null` | 自定义世界包（支持 extends 继承 12 时代底包及简略种子自动补全）；不与 my_world、remix、locks.world_id、excludes.world_ids、replay、world_query 同用 |
| `my_world` | 字符串，≤60 字 或 null | 否，默认 `null` | 玩家保存过的世界名（my-worlds 列出），不与 custom_world、remix、locks.world_id、excludes.world_ids、replay、world_query 同用 |
| `preferences` | 对象（偏好） | 否，默认 `{}` |  |
| `include_drafts` | 布尔 | 否，默认 `false` |  |

#### `locks` 的字段

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `world_id` | `ID` 或 null | 否，默认 `null` |  |
| `location_id` | `ID` 或 null | 否，默认 `null` |  |
| `combo_id` | `ID` 或 null | 否，默认 `null` |  |
| `activity_id` | `ID` 或 null | 否，默认 `null` |  |
| `pressure_id` | `ID` 或 null | 否，默认 `null` |  |
| `hook_id` | `ID` 或 null | 否，默认 `null` |  |
| `identity_id` | `ID` 或 null | 否，默认 `null` |  |

#### `excludes` 的字段

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `content_tags` | 数组（`ID`，0–20 项） | 否，默认 `[]` | 开局排除标签，后续待命卡及绑定转折也受限。普通开局保留未命中标签的组合。混搭检查来源世界与全部角色卡，冲突时按原受众和模式补位，点名冲突或来源不足返回 NO_MATCH |
| `world_ids` | 数组（`ID`，0–20 项） | 否，默认 `[]` |  |
| `location_ids` | 数组（`ID`，0–20 项） | 否，默认 `[]` |  |

#### `player` 的字段

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `gender` | 枚举：`female` / `male` / `nonbinary` 或 null | 否，默认 `null` |  |
| `age` | 整数 0..120 或 null | 否，默认 `null` | 玩家角色年龄（须 ≥ 18，低于 18 返回 SAFETY_BLOCK） |
| `age_band` | 数组（整数 0..120，2–2 项） 或 null | 否，默认 `null` | 年龄区间 [下限, 上限]（下限须 ≥ 18，低于 18 返回 SAFETY_BLOCK；下限 > 上限返回 INVALID_INPUT） |
| `identity_hint` | 字符串，≤20 字 或 null | 否，默认 `null` |  |
| `social_position` | 枚举：`low` / `equal` / `high` 或 null | 否，默认 `null` |  |
| `name` | 字符串，≤12 字 或 null | 否，默认 `null` |  |
| `title` | 字符串，≤12 字 或 null | 否，默认 `null` |  |

#### `remix` 的字段

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `mode_type` | 枚举：`same_era` / `liminal_mansion` | 否，默认 `"same_era"` | same_era 同年代圈层无缝混搭 / liminal_mansion 午夜轮回欲望公馆跨时代混搭 |
| `world_ids` | 数组（`ID`，0–6 项） | 否，默认 `[]` | 指定登场角色的来源世界 ID，已点名该世界角色时不重复占位。只指定世界时可在该世界内换用符合排除条件的角色。世界不可用时返回 NOT_FOUND |
| `character_queries` | 数组（字符串，≤40 字，0–6 项） | 否，默认 `[]` | 点名同台的角色或身份关键词，完整身份或模板 ID 优先。未命中返回 NOT_FOUND，与开局条件冲突返回 NO_MATCH |
| `count` | 整数 2..4 | 否，默认 `3` | 混搭抽取的核心角色人数（2..4），须容纳全部点名角色和未覆盖的指定世界 |

#### `preferences` 的字段

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `inner_view` | 布尔 | 否 |  |
| `assistant` | 布尔 | 否 |  |
| `offscreen_simulation` | 布尔 | 否 |  |
| `smart_pacing` | 布尔 | 否 | 智能松紧：开启后连续平淡时自动递暗流偶遇引子，压力模式自动接力多幕危机 |
| `person` | 枚举：`second` / `first` / `third` | 否 |  |
| `pace` | 枚举：`slow` / `standard` / `direct` | 否 | 节奏：slow 慢热 / standard 标准 / direct 直接；只影响写法，不影响规则 |
| `explicitness` | 枚举：`subtle` / `standard` / `explicit` | 否 | 尺度：subtle 含蓄 / standard 标准 / explicit 直白；只影响写法，不影响规则 |

普通开局按 `excludes.content_tags` 筛选世界、地点、组合、出场人物卡及活动或压力。只有待命卡命中时可用其他组合开局。混搭还会在抽取时检查候补卡。

待命卡命中开局排除标签、已登记硬边界或暂停限制时，不推荐、不激活，也不能接受绑定它的转折。局中新增边界后，旧候选同样受限。撤销边界不影响开局排除。已登场人物和历史保留。接受可用转折会建立关联人物卡，入场另用 `enter_scene`。文字边界与未标注的剧情仍须自行遵守，每回合如实声明 `content_tags`。

候补人物只继承符合当前玩家身份和社会位置的组合背景。没有匹配背景时，实际碰面才建立陌生关系。用待命名单里的名字，姓氏用尽时只用名。

`opening.tension.meeting_reason` 和 `engines` 是本局在场人共同知道的相遇与张力。若只给出碰面地点，用当前活动和钩子展开，保留玩家选择。日常模式下，勿将 `chemistry`、人物处境或规则里的事故设想写成正在发生的危机。`narrator_only` 中的资源差异、限制和可能目标只供构思开局，按人物各自所知写可见的试探。不要照抄、提前揭密、登记为已知事实，或替玩家设定意愿与行动。日常模式下，勿把 `limit_gap` 中的时间描述自行升级为倒计时。

### `save-slot`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `session_id` | `SessionId` | 是 |  |
| `request_id` | `RequestId` | 是 |  |
| `expected_revision` | 整数 1..1000000000 | 是 | 上一次返回的 revision |
| `name` | 字符串，≤60 字 或 null | 否，默认 `null` |  |
| `overwrite` | 布尔 | 否，默认 `false` |  |
| `save_as` | 布尔 | 否，默认 `false` |  |

### `save-world`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `request_id` | `RequestId` | 是 |  |
| `session_id` | `SessionId` | 是 | 用自定义世界开的这一局 |
| `name` | 字符串，≤60 字 | 是 | 玩家起的名字 |
| `overwrite` | 布尔 | 否，默认 `false` | 玩家确认覆盖同名世界后才为 true |

### `set-boundary`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `session_id` | `SessionId` | 是 |  |
| `request_id` | `RequestId` | 是 |  |
| `expected_revision` | 整数 1..1000000000 | 是 | 上一次返回的 revision |
| `action` | 枚举：`add` / `remove` | 是 | add 登记 / remove 撤销 |
| `text` | 字符串，≤80 字 或 null | 否，默认 `null` | 玩家的原话，例如“不要涉及怀孕”（action 为 add 时必填；remove 时与 boundary_id 至少填一个） |
| `tags` | 数组（`ID`，0–6 项） | 否，默认 `[]` | 映射到的内容标签；映射不上就留空（记为 custom，由你自己遵守） |
| `boundary_id` | `ID` 或 null | 否，默认 `null` | 撤销时可用边界 ID（action 为 remove 时与 text 至少填一个） |

### `set-preferences`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `session_id` | `SessionId` | 是 |  |
| `request_id` | `RequestId` | 是 |  |
| `expected_revision` | 整数 1..1000000000 | 是 | 上一次返回的 revision |
| `inner_view` | 布尔 | 否 |  |
| `assistant` | 布尔 | 否 |  |
| `offscreen_simulation` | 布尔 | 否 |  |
| `smart_pacing` | 布尔 | 否 | 智能松紧：开启后连续平淡时自动递暗流偶遇引子，压力模式自动接力多幕危机 |
| `person` | 枚举：`second` / `first` / `third` | 否 |  |
| `npc_gender_preference` | 枚举：`any` / `mostly_female` / `mostly_male` / `female_only` / `male_only` / `mixed` | 否 |  |
| `pace` | 枚举：`slow` / `standard` / `direct` | 否 | 节奏：slow 慢热 / standard 标准 / direct 直接；只影响写法，不影响规则 |
| `explicitness` | 枚举：`subtle` / `standard` / `explicit` | 否 | 尺度：subtle 含蓄 / standard 标准 / explicit 直白；只影响写法，不影响规则 |
| `voice` | 对象（语态） | 否 |  |

#### `voice` 的字段

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `npc_id` | `ID` | 是 |  |
| `voice` | 枚举：`surface` / `inner` | 是 |  |

### `set-safety`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `session_id` | `SessionId` | 是 |  |
| `request_id` | `RequestId` | 是 |  |
| `expected_revision` | 整数 1..1000000000 | 是 | 上一次返回的 revision |
| `paused` | 布尔 | 是 | true 暂停 / false 恢复 |
| `change_scene` | 布尔 | 否，默认 `false` | “换个场景”：保持暂停，换到新的非亲密场景 |

### `smoke`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `seed` | 整数 1..999999 | 否，默认 `42` |  |
| `turns` | 整数 2..60 | 否，默认 `8` |  |

### `status`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `session_id` | `SessionId` | 是 |  |
| `level` | 枚举：`brief` / `detail` / `debug` / `boundaries` / `events` | 否，默认 `"brief"` | brief 六行 / detail 状态+ / debug 调试 / boundaries 边界原文 / events 待办查验 |
| `offset` | 整数 0..2147483647 | 否，默认 `0` | 仅供 boundaries、events 分页，首条为 0，后续使用返回的 next_offset |

分页核对用 `level: boundaries`（按登记顺序，含 ID、原话与标签）或 `level: events`（按到期顺序）。首请求省略 `offset`。逐页读取 `items`，把 `next_offset` 作为下一页的 `offset`，为 `null` 时结束。每页最多 32 条。若 `revision` 改变，从头核对。旧档单条记录过长时返回 `oversized_index`，用 `export-save` 核对原文。

调试级别的 `debug.brief_depth` 是请求简要上下文时实际返回的深度。`debug.context_bytes` 按请求分别统计 `brief` 和 `full` 返回的上下文对象的 UTF-8 JSON 字节数，包含 `size_bytes` 字段本身。

### `timeline`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `session_id` | `SessionId` | 是 | 当前所在的故事线 ID |
| `action` | 枚举：`list` / `fork` / `compare` | 否，默认 `"list"` | list 查看故事线分支树与可回溯的命运锚点 / fork 从锚点或历史回合分叉新平行线 / compare 对比两条平行故事线 |
| `request_id` | `RequestId` 或 null | 否，默认 `null` | action 为 fork 时必填（幂等创建平行分支，原主线完整保留） |
| `milestone_id` | `ID` 或 null | 否，默认 `null` | action 为 fork 时可选：要回溯分叉的命运锚点 ID（与 turn 二选一） |
| `turn` | 整数 1..1000000 或 null | 否，默认 `null` | action 为 fork 时可选：要回溯分叉的历史回合号（与 milestone_id 二选一） |
| `other_session_id` | `SessionId` 或 null | 否，默认 `null` | action 为 compare 时可选：要对比的另一条平行故事线 ID（省略时自动选取最近的关联分支） |
| `label` | 字符串，≤40 字 或 null | 否，默认 `null` | action 为 fork 时可选：给新平行故事线起的简短备注 |

### `undo-turn`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `session_id` | `SessionId` | 是 |  |
| `request_id` | `RequestId` | 是 |  |
| `expected_revision` | 整数 1..1000000000 | 是 | 上一次返回的 revision |

### `verify-content`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `world` | `ID` 或 null | 否，默认 `null` |  |
| `stats` | 布尔 | 否，默认 `false` | 列出数量、分布、推断受众和题材。theme_inference 为 rule 表示命中规则，fallback 表示兜底。已编译世界另列 menu 实际分类及 differs 差异标记。--file 只看文件本身 |
| `skip_diversity` | 布尔 | 否，默认 `false` |  |
| `file` | 字符串，≤400 字 或 null | 否，默认 `null` | 只校验这一个世界包文件（写作中的源文件或 tools/new_world.py 骨架） |

## 错误码

| 码 | 含义 | 退出码 |
|---|---|---|
| `INVALID_INPUT` | 输入格式或字段错误 | 10 |
| `STALE_REVISION` | expected_revision 过期，错误中附当前 revision 与上下文。超限时仅附 context_blocked，停止叙事 | 10 |
| `IDEMPOTENCY_CONFLICT` | 同一 request_id 携带了不同的内容 | 10 |
| `INVARIANT_VIOLATION` | 违反叙事与状态规则（冷却、知情边界、玩家授权、变化幅度等） | 10 |
| `SAFETY_BLOCK` | 触及硬边界、暂停、全员成年（18+）底线或上下文硬上限。有 context_blocked 时按其提示停止叙事 | 10 |
| `CONTENT_ERROR` | 内容包或自定义世界校验失败 | 10 |
| `NOT_FOUND` | 会话、存档、角色、事件不存在 | 10 |
| `SLOT_CONFLICT` | 存档名或自定义世界名已被占用（exists），或本局当前槽已在别的对话里被写过（changed_elsewhere） | 10 |
| `UNSUPPORTED_VERSION` | 存档、数据库或内容版本不受支持 | 20 |
| `RUNTIME_UNSUPPORTED` | Python 版本过低或缺少 SQLite 等必要能力 | 20 |
| `DATA_DIR_UNAVAILABLE` | 数据目录不可写；附尝试过的路径与建议 | 20 |
| `STORAGE_BUSY` | 数据库被其他进程短暂占用；用同一 request_id 重试 | 20 |
| `NO_MATCH` | 开局约束在所选世界中无法满足（附冲突的约束与可放宽项），或 world_query 命中多个世界（附 candidates） | 10 |
| `MIGRATION_FAILED` | 数据库迁移失败，按错误中的 restored 与 backup 核实回滚和备份情况 | 20 |
| `INTERNAL_ERROR` | 内部运行异常；附日志路径，状态未改变 | 30 |

## 退出码

| 退出码 | 类别 |
|---|---|
| 0 | 成功 |
| 10 | 输入与领域错误：按 `details` 修正后重新提交 |
| 20 | 环境错误：Python、数据目录、存储占用、版本 |
| 30 | 内部运行异常：状态未改变，附日志路径 |
