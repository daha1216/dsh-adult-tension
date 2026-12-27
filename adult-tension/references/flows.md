# 扩展流程与风格偏好

`SKILL.md` 只放触发条件和要点；用到下面这些流程时再读对应一节。

**所有流程先检查 `data.context_blocked` 和 `error.context_blocked`。** 一旦出现，停止叙事，不凭历史回执或压缩摘要续写。告知玩家可以查验、保存或调整，按 `references/commands.md` 的 `get-context` 与 `status` 处理。不得擅自删除边界。恢复完整上下文后仍遵守暂停状态。

## 1. 快进与离屏片段

- 快进只在玩家要求时预览：`get-context` 带 `preview_time`（`until`: `morning`/`noon`/`evening`/`night`/`next_morning`，或 `days`、`minutes`，只给一个）。只预览一次，照返回的 `skip_template` 记录（时间与必需的离屏片段已排好）；途中分开的人必须在 `advance_time` **之后**再 `exit_scene`（勿放其前，以免触发未预览的必需离屏片段）。
- 正文写清到期事件的结果，不替玩家决定做什么、去哪、见谁。
- `offscreen_beat`：只写这个不在场 NPC 自己的行动、状态、去向、NPC 之间的关系与消息，依据他的目标与所知（预览的 `goal`、`knows`），不碰玩家角色。
- 玩家“继续”时，可以为 `requests.offscreen_beat_candidates` 里的 NPC 插一段简短离屏片段。
- 跨度 ≥ 60 分钟或跨日时，被点名的 NPC 必须有离屏片段。离屏推演关闭时（`preferences.offscreen_simulation` 为 false）不写。

## 2. 转折

- 触发与展示：上下文出现 `requests.twist_offer` 时，在正文之后用一句话列出候选：“① …… ② ……，或说你想要的”；玩家主动说“来点转折”（`get-context` 带 `"want_twist": true`）时，直接用一句话列出候选（不写正文；若返回候选为空，按 `twist_note` 如实告知）。
- 玩家选定后记录 `twist_accept`：给 `twist_id`，或玩家口述的 `category` + `text`；`result`/`attempt` 模式带 `player_authorized: true`。若选定的转折带入原本不在场的角色（含 `standby_cast` 待命角色），同一回合用 `enter_scene` 让其入场，勿用 `introduce_character`。
- 每个游戏日最多一次；玩家不理会就照常继续。

## 3. 撤销、改写、追溯

完整规则与记法见 `narrative.md` §2（未记录回合直接改写正文；已记录回合用 `undo-turn`，或在首项带 `"replaces_turn": 该回合号` 重判档位；“其实……”用 `action_mode: "rewrite"` 补玩家私密追溯事实，冲突时请玩家换个说法）。

## 4. 读档、继续上次、导出导入

- **分消息的宿主只在最终答复里交付本回合。** 普通回合先写好正文。无需记录就直接发。攒满四回合时，先留好本回合的稿子，合并记录成功后一次发出本回合正文和一个页脚，提示开启时再附选项。别把剧情或页脚发进过程消息，也别只在最终答复补一个页脚。需要引擎先判定时仍等结果再写。遇到阻断、暂停或记录失败，按对应规则处理，不把草稿当作已发生的事。
- 读档续玩和新开局都按同一方法记录。普通回合先定稿，合并记录前逐回合从最后一句往前核对。谁在等谁回答、什么动作被叫停，都要记到 `open_action`。有追问、拒绝或改口，`summary` 写到它产生的结果，`quotes` 按先后摘录，最后一条留给结尾的关键原话。认得说话人才署名。无对白就记未完的动作，已经收尾就如实写，不另造悬念。记录成功后，正文在记下的地方收住。需要引擎先判定的回合按返回结果落笔。
- 续接先看 `resume.open_action` 或当前 `context.open_action`。摘要和原话是辅助，简要视图可能只含部分摘录。问话还悬着就把回答留给被问的人，不代玩家作答，不猜漏记的台词。暂停、换场、拒绝和新边界优先，停点已清空就不重提旧问题。
- 长局续玩时，推荐在 `get-context`、`load-slot`、`import-save` 命令后加 `--context-format compact`，读法见 §7。对话压缩后仍须用 `get-context` 请求 `"depth": "full"`。一次响应就能读全，无须拼接旧消息或补调一次。
- 会话、存档或分支列表中某项有 `"context_blocked": true` 时，只用名称、回合和时间帮玩家辨认这一项。选中后可打开查验、保存或调整。不要用其他副本的摘要替它续写。
- 读档时，玩家给了名称就直接调用 `load-slot`，传入 `request_id` 和 `name`。没给名称才先调用 `list-slots`。仅在拿到 `context` 和 `resume` 后，把读档回执、两三句前情、从未决动作前一刻接续的正文和一个页脚放在同一条最终答复里，不重放开局。纯存档只给回执。
- 继续上次时，先用 `list-sessions` 找到目标会话。只有一个就选它，多个就列出让玩家选。没有未完的局时提示开局或读档。用 `get-context` 带 `"depth": "full"` 查验，通过后再接续。暂停中说“恢复”时先问玩家是解除当前暂停、继续其他未完的局，还是读取存档。
- 删除存档：先问“确定删除「名称」吗？”，确认后 `delete-slot` 带 `"confirm": true`（属会话内写操作，须在当前会话上下文中执行，带 `session_id` 与 `expected_revision`）。
- 导出用 `export-save`，把返回的实际文件路径告诉玩家。同名的自动导出会另加编号。若返回 `importable: false`，说明文件仅供查验，不能用来恢复，用 `save-slot` 保留进度。导入用 `import-save`，可传文件路径或玩家粘贴的内容。先确认导入结果，取到完整上下文后才能接续。
- 存档冲突（`SLOT_CONFLICT`）、导入被拒：照 `troubleshooting.md` 的“存档冲突”处理。
- 对话压缩（如 `/compact`）后恢复：严禁凭压缩摘要猜测人设、边界或 `revision`。先用 `list-sessions` 找回 `session_id`（若已丢失），再调 `get-context` 带 `"depth": "full"` 拉取 ≤ 32 KB 完整快照与 `commit_template`。对比返回的 `turn` 与上文可见的最后页脚回合号：若有压缩前攒下未交且上文仍可见的回合，先按序 `commit-turn` 补齐；若早先细节已被压缩隐去，则直接以引擎 `context` 当前回合与事实为准往下接续，绝不凭印象补造未记录的承诺、亲密或事实。

## 5. 风格偏好

上下文的 `preferences.pace`（节奏）与 `preferences.explicitness`（尺度）；没有出现就是“标准”。描写尺度只在 `narrative.md` §7 定义，偏好只决定在那个范围里往哪一端伸缩（§7.4 第 2 条）。

| 偏好 | 取值 | 写法 |
|---|---|---|
| 节奏 | `slow` 慢热 | 多写铺垫、试探和停顿，每个回合推进得少 |
| | `standard` 标准 | 默认 |
| | `direct` 直接 | 少铺垫，尽快把冲突和选择摆到玩家面前 |
| 尺度 | `subtle` 含蓄 | 收敛克制：重眼神、衣料摩挲与呼吸停顿，点到即止，不写露骨器官细节 |
| | `standard` 标准 | 成年情色默认档：体温、喘息、敏感带触感与肢体交缠具体可感，随情节自然推进，不拉灯回避 |
| | `explicit` 直白 | 高张力直白档：正面写透肉体交合、生理失控、器具刺激、体液声响与口嫌体正直细节，直白粗粝用词贴合语态 |

只影响写法，不影响规则：硬边界、暂停、按拍推进、NPC 的人设反应都照旧。玩家这一回合的明确要求优先于偏好。

## 6. 混搭开局的共享字段

只在 `new-game` 的 `context.opening_shared` 出现时，把本次返回的 `opening` 和 `context` 合看。已有字段优先，不把省去的重复项理解成空值。开局卡和提交模板仍按原方法用。

- 世界、玩家、压力的重复描述见 `opening` 对应部分。现场的隐私、可见性和当前地点细节见 `opening.scene`，地点按 `location_id` 对应。
- 人物按 `id` 对应 `opening.npcs` 与 `context.characters`。称呼、身份、外貌、成年背景和表层语气见开局卡，其中 `surface_voice` 对应 `voices.surface`。在场摘要共用人物卡的基本资料、`decision.current_goal`、`decision.relationship_stance` 和 `to_player` 中的信任、张力、阶段。保留个人视角和已知范围。
- 若有 `character_fields`，只把其中列出的同名人物卡数组按列名顺序配对。读清每个人的 `decision.never` 和 `intimacy.boundaries`。若 `relationships` 有 `fields`，按列名读每行的两向信任与张力，双方共用阶段和最近原因。
- 需要普通对象的程序可以用当前会话的 `get-context` 选择 `full`，得到当前回合的独立投影。重试旧开局拿到的是当时的回执，不能用后来回合的投影拼接。

## 7. 回合和读档中的表格

`commit-turn` 和 `undo-turn` 会自动合并重复资料。每张表都只用本条消息。按 `fields` 的顺序读 `rows`，`shared` 里的值适用于该表每一行。普通对象和列表照常读。这些都是输出格式，提交时仍按原模板写。

- `known_facts` 或 `player_facts` 只代表玩家角色所知。逐行看 `visibility` 和 `flags`。同一行的 `known_false` 表示已知不实，`believed_not_true` 表示误信，`milestone` 标记重要事实。不可把角色误信当真，或让其他人自动获知私密信息。
- `relationships` 可用单表，或把双向共用记录放在 `paired`、其余放在 `directed`。两张都要看。按箭头或 `from` 到 `to` 分清谁信任谁。共用阶段和最近原因时，两个方向的分值依然独立。
- `recent_micro_beats` 按回合顺序保留地点、原话、变化与未决动作。有 `present_shared` 时按人物 `id` 查本次 `characters`，同名不能代替 ID。在场摘要已写出的值优先，其他资料按提示看人物卡的 `decision` 和 `to_player`。
- 开启叙事助手后，紧凑响应有余量时会补回本回合的三条 `plot_hooks`。有 `cast_ref` 时，按 `id` 在本条 `characters` 和 `background` 中查 `nearby` 与 `scene.witnesses` 的姓名、身份。两张名单各自保留，附近的人未必目击现场。
- 只有看到 `relationships.by_name: true` 时，关系表前两列才用人物卡上的唯一姓名，`player` 仍指玩家角色。写入操作时从本条 `characters` 取对应 `id`，不要把姓名当作 ID。
- 简要响应中，若已知事实的 `text` 写着 `{"见":"safety.leverage.basis","id":"lv1"}`，就在本条 `safety.leverage` 找 `id` 为 `lv1` 的记录。其 `basis_fact_id` 应与该行事实 ID 一致，`basis` 即原文。可见范围仍以事实行的 `visibility` 为准。不要从别的回合或别人的视角补写。
- 程序若依赖原版 JSON，可在命令行用 `--context-format standard`。用原请求号和原输入重读同一次写入回执不会再次推进。开局超限时仍可能使用 §6 的共享方式。默认的 `get-context` 保留独立的普通对象。

## 8. 四位主要或次要人物同场

- 先接玩家点名的人和没做完的事。看 `cross_currents` 里谁刚影响了谁，再用各人的目标、退路与所知决定接话、协商、掩护或沉默。有人需要先处理自己的事时，允许另外两人把话说完。别让四个人挨个表态。
- 姓名间的 `→` 指出这次是谁对谁改变态度，或仅有这个方向的记录。`↔` 表示两边都有记录。信任和张力用斜线分隔时，先读左对右，再读右对左。方向不同的原因按各自的箭头读。同名时括号内的 ID 仅供区分，正文按身份称呼。摘要没列出某一对，仍可查同一份完整视图里的 `relationships`。
- 一人替另一人守密，受益者可以愿意回报，也可以更谨慎。知道这件事的人才可据此行动，旁人只能回应他们确实看见或听见的部分。紧张不等于亲近，试探不代表同意。导演提示只供参考，已发生的回应、拒绝、暂停、边界和玩家当前选择优先。重大行动仍查 `can_act`，未记录的本批动作也要算入冷却。
