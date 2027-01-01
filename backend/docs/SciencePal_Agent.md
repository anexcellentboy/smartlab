# SciencePal Agent 维护说明（实验设计推荐）

教师端「✨ 让模型推荐实验设计」走两条链路，**输出契约只有一份**：

| 链路 | 触发条件 | 提示词来源 |
|---|---|---|
| SciencePal 平台 Agent | 服务商选 `sciencepal`，且部署里配了 API Key + Agent ID（页面只更新 Key） | 平台侧 Agent 的 `system_prompt`（本文第 3 节说明如何同步） |
| 本地 OpenAI 兼容模型 | 服务商选 `local`，或未配 SciencePal / 平台调用失败 | `server/sciencepal_agent.py` 的 `local_prompt()` |
| 内置学科规则库（内部兜底） | 上面两条都失败/为空；**不是可选服务商** | `server/infer.py` 的 `_RULE_LIBRARY` / `_RULE_DESIGN` |

输出契约（五块内容 + 危险红线）定义在 **`server/sciencepal_agent.py`**：
`SYSTEM_PROMPT`、`RESULT_SCHEMA`、`build_user_prompt()`、`normalize()`、`parse_agent_text()`。
字段改名、增删块、改 JSON 结构时**只改这个文件**，然后按第 3 节把新的 `SYSTEM_PROMPT` 同步到平台。
旧做法是三处各写一份格式说明，改一处漏一处，表现为「平台端格式变了、项目端解析不到，
界面静默回落到规则库」——这种故障在日志里几乎看不出来。

## 1. 推荐内容

| 字段 | 前端去向 | 说明 |
|---|---|---|
| `objective` | 与 `description` 合并填入实验说明的「【实验目标】」段 | 一句话，可观察可评价 |
| `description` | 实验说明 | 原理 + 器材 + 注意事项 |
| `procedure` | 操作步骤 | 编号步骤，8–12 步，含「记录数据」 |
| `equipment[]` | 实验器材（备课清单） | `{id,name,spec,quantity,note}`，6–12 项，名称 + 规格/浓度 + 数量 + 准备要求；教师采纳后落库，预习推送、学生预习详情与课堂大屏都展示这一份 |
| `checkpoints[]` | 查验点 | `{id,name,desc,criteria,category}`，可被摄像头/麦克风判定 |
| `danger_rules[]` | 危险红线 | `{name,desc,severity,action}` |
| `record_template[]` | 实验数据记录表 | `{id,label,unit,type,checkpoint_id,options,ai_hint,required}`，`checkpoint_id` 必须引用上面真实存在的查验点 |

前端应用规则（`ExperimentEditor.applySuggest`）：
**重新推荐 = 直接替换**（`applySuggest`）：说明/步骤整段覆盖，器材、查验点、危险红线、
记录表整体换成这一版 —— 留两套步骤、两批查验点只会互相打架。
只做必要的 id 处理：推荐内部撞号自动重编号，记录表字段的 `checkpoint_id` 跟着改写；
未勾选的块（或模型没给出的块）保留原内容，避免把表单清空。

## 2. 配置：管理员页面优先，环境变量做种子

配好的学校直接在**系统运维 → AI 推荐服务商**里更新 SciencePal 密钥，或切换到本地模型
并填写接口地址 / API Key，保存即生效，不需要编辑文件或重启进程（接口见
`docs/API调用方法.md` 第十节）。

落盘位置 `data/sciencepal_api.json`，优先级：

1. `data/sciencepal_api.json` —— 页面上保存过就是它说了算；
2. 首次运行（还没有 json）时用下面的环境变量做种子 —— 老部署升级后行为不变；
3. 都没有 → 走「本地模型」链路（不需要 SciencePal 账号）。

```bash
SCIENCEPAL_BASE_URL=https://sciencepal.ai/api   # 默认值
SCIENCEPAL_API_KEY=...
SCIENCEPAL_AGENT_ID=...                         # 平台侧 Agent 的 id
SCIENCEPAL_MODEL_ID=                            # 留空 = 平台自动路由
SCIENCEPAL_TIMEOUT=120
```

页面上的「服务商」只有两种：`sciencepal`（平台 Agent）/ `local`（本地模型，
填写 OpenAI 兼容接口地址与 API Key，与「模型 API」共用同一份配置）。SciencePal
的平台地址与 Agent ID 由部署决定，页面**只允许更新 API Key**。

`API_KEY` 与 `AGENT_ID` 缺一即视为未启用，静默回落到本地模型 —— 这是设计如此，
不是故障。页面上的「实际生效」会直接把回落写出来；也可以看
`/api/admin/system/sciencepal-api` 的 `provider` 字段，或后端日志里有没有
`SciencePal 推荐实验设计失败` 这一行。

「内置学科规则库」不再出现在服务商选项里，只在模型不可用/结果为空时由 `infer`
内部兜底，保证教师端永远有一份可改的草稿。

## 3. 更新平台 Agent（网页控制台；API key 无写权限）

> **先看清楚**：平台对 API key 有硬限制，实测返回
> `403 {"detail":"API keys are limited to SDK catalogs, agent, run and sandbox endpoints"}`。
> 能用 key 做的只有「列 agent / 看详情 / 跑 agent」；**改 agent、传 skill 必须登录网页**。
> 因此本项目不提供自动同步脚本 —— 拿不到写凭据，写出来也只是把失败搬进代码。

平台资产（agent 配置 + skill）在 `backend/sciencepal/`，由代码生成：

```bash
cd backend
./.venv/bin/python sciencepal/export_assets.py     # 生成 agent.json 并校验 skill 一致性
```

详细步骤见 `backend/sciencepal/README.md`。下面是要点：

1. 打开 SciencePal → Agent → `smartlab_checkpoint_recommender`
   （名字在 `sciencepal_agent.AGENT_NAME`；**不要改名**，改名后 `SCIENCEPAL_AGENT_ID` 对不上）；
2. 把 `backend/sciencepal/agent.<name>.json` 里的 **`system_prompt` 字段的值**（引号内那一段）
   覆盖粘贴到 agent 的 system_prompt 输入框；`description` 填 json 里的 `description`。
   ⚠️ **别把整个 json 文件粘进去**：真出现过把
   `{ "name": ..., "system_prompt": "..." }` 整段贴进 system_prompt 框的情况，
   模型读到的是「一段 JSON」而不是提示词，白占 200+ 字符且容易被当成输出格式范例；
   判别方法：看框里首字符是不是 `{`、或跑一次 `GET /api/agents/{id}` 看
   `system_prompt` 是否以 `{"name"` 开头；
3. 关掉该 Agent 的联网搜索，并确认没有挂「自动写文件/调用外部工具」的 MCP ——
   这两类动作会把正文挤掉（线上实测：整段 1224 字符全是英文独白，一个 JSON 都没有）；
4. Skill：新建 `smartlab-experiment-design`，粘贴
   `backend/sciencepal/skills/smartlab-experiment-design/SKILL.md`；
5. 保存后不需要重启 SmartLab —— 提示词在每次请求时随会话下发。

> 平台调用方式（`vision_client.sciencepal_ask`）用的是
> `POST /agent/initiate` + `GET /agent-run/{id}/stream` + `GET /agent-run/{id}`，
> 与 OpenAI 兼容的 `/chat/completions` 是两套契约，不要混用。请求里带
> `agent_select_type=manual`（官方手册写法），否则平台会按 auto 路由挑一个通用 Agent 顶上；
> 旧的 `agent_selection_explicit=true` 仍然一起带（多余表单字段被忽略），
> 防止平台任一侧改名后静默退化为 auto 路由。

## 4. 验证

```bash
# 1) 同步接口：应返回七键（objective/description/procedure/equipment/checkpoints/danger_rules/record_template）
curl -s -X POST http://127.0.0.1:5055/api/teacher/experiments/suggest-checkpoints \
  -H 'Content-Type: application/json' -b cookies.txt \
  -d '{"title":"探究影响酶活性的因素","subject":"生物"}' | python3 -m json.tool

# 2) 流式接口：除 token 外，应依次看到 meta → design → checkpoint* → danger* → done
curl -N -X POST http://127.0.0.1:5055/api/teacher/experiments/suggest-checkpoints/stream \
  -H 'Content-Type: application/json' -b cookies.txt \
  -d '{"title":"探究影响酶活性的因素","subject":"生物"}'
```

判断「模型到底跑没跑」只看三处：

| 字段 | 含义 |
|---|---|
| `engine` | `llm` = 模型（平台或本地）给的；`rule` = 整体回落到规则库 |
| `sections` | **模型真正给出的块**（`objective/procedure/equipment/checkpoints/record_template`）；缺块不是错误 |
| `filled_by_rule` | 模型没给、由内置模板补齐的块 |
| `truncated` | 模型输出被平台截断或结构损坏，结果由抢救逻辑拼出（靠后内容可能不完整） |

线上实测（2026-11-01，平台 system_prompt 已同步新版）：

| 实验 | 查验点 | 危险红线 | 记录表 | 步骤 | 说明 | truncated |
|---|---|---|---|---|---|---|
| 探究影响酶活性的因素（生物） | 6 | 3 | 4 | 8 | 177 字 | false |
| 粗盐提纯（化学） | 8 | 4 | 6 | 12 | 261 字 | false |

内容按原定篇幅给足（说明 150–300 字、8–12 步、6–12 项器材、5–8 查验点、4–6 条记录项），
没有为了适配平台长度而压缩。万一单次输出仍被平台上限切掉（实测边界约 2400 字符），
`sciencepal_design()` 会在同一 thread 里追问缺的那一块（见第 6 节第 2 条），
缺器材时日志留一行 `SciencePal 续聊补齐 equipment（第一段 N 字符，追问 M 字符）`、
缺记录表时留 `… 补齐 record_template …`。

## 5. 常见问题

| 现象 | 原因与处理 |
|---|---|
| 推荐内容永远是通用模板 / 返回体 `engine` 恒为 `rule` | 平台与本地模型都没成功，走了内部规则兜底。看后端日志 `SciencePal 推荐实验设计失败：...`，多为 key 失效、agent_id 写错、或平台超时（`SCIENCEPAL_TIMEOUT`） |
| 日志 `SciencePal 发起运行失败：HTTP 401/403/404/422/429` | 已按手册把状态码翻成结论：401 密钥过期/撤销、403 Agent 权限、404 ID 写错、422 `SCIENCEPAL_MODEL_ID` 不在可用列表、429 额度用尽。按提示改 `.env` 即可 |
| 日志 `SciencePal 运行停在 asked` | Agent 在追问而不是作答（本项目不给追问机会）。已判失败并回落本地模型，说明平台侧提示词/skill 被改坏或走了别的 Agent |
| 日志有 `模型推荐结果为空（N 字符）` | 平台返回了文本但解析不出 JSON。通常是 Agent 的 system_prompt 没更新成新契约，或联网搜索把摘要混进正文 |
| `checkpoints` 有值但 `equipment` / `record_template` 空 | Agent 仍在用旧版提示词（只输出查验点）。按第 3 节重新同步 system_prompt。**在此之前系统不会空手而归**：`infer._fill_missing_blocks` 会用内置器材基线/记录表模板补齐缺的块，并在返回体 `filled_by_rule` 里标出来，前端提示「模型未给出的部分已用内置模板补齐」 |
| `truncated: true` 且内容只有两三块 | 平台单次输出有长度上限（实测约 2400 字符），五块内容写足了容易在中间被切断。**不需要处理**：`sciencepal_design` 会在同一 thread 续聊补缺块，仍补不上才由规则模板填（`filled_by_rule`）。**不要靠压缩字数解决** —— 那等于砍内容 |
| 日志 `SciencePal 续聊补齐 equipment（第一段 N 字符，追问 M 字符）` | 正常现象：第一段被平台上限截断，第二段只补了器材清单（器材与记录表都缺时优先补器材）。教师端看到的内容是完整的 |
| 日志 `SciencePal 续聊补齐 record_template（第一段 N 字符，追问 M 字符）` | 正常现象：第一段被平台上限截断，第二段只补了记录表。教师端看到的内容是完整的 |
| 日志 `SciencePal 首轮无正文（0 字符），重试一次新会话` | 平台偶发：会话建起来了、流也读完了，但没有正文，状态还不是 `failed`（重启后第一次请求碰上过）。已自动重开一个会话再试；两次都空才回落规则库 |
| 内容里出现 `{"`、句子被截断、整段 JSON 解析失败 | 模型在字符串值里写了未转义的花括号，把 JSON 结构弄坏了（实测样本）。`drop_noise_braces()` 在解析前就擦掉这类噪声，正常情况仍能整段解析、`truncated` 保持 false；救不回来的才走 `_salvage_agent_text` 字段级抢救 |
| 日志出现 `SciencePal 输出里没有可用 JSON（N 字符），开头片段：...` | 连字段级抢救都失败（通常是 Agent 只在输出英文思考过程、或先写文件再作答）。看片段判断：若全是英文独白，说明平台 Agent 没按契约输出，按第 3 节更新 prompt；若片段是正常中文，请保留这段片段提 issue |
| 记录表字段的 `checkpoint_id` 对不上 | 模型引用了不存在的查验点 id。`services_records.normalize_template` 不会因此报错，只会丢掉关联；前端应用时也会清空无效关联 |
| 本地模型输出被截断 | 五块内容一起产出需要更多 tokens，已把 `max_tokens` 提到 2600；自建小模型上下文不足时会截断，考虑改用只补单块的调用方式 |

## 6. 为什么解析要分好几层（不要随手简化）

平台实测行为（2026-11，`SCIENCEPAL_MODEL_ID` 留空、auto 路由）决定了单层 `json.loads` 必然失败：

1. **增量切得很碎**，正文可能从 `objective":"` 起头 —— 开头的 `{"` 单独一条事件，丢了就永远补不回来；
   对应 `_restore_missing_open_brace()`。
2. **单次输出有长度上限**（实测约 2400 字符），五块内容写足了常在中间被切断。
   处理顺序是「先补全，再抢救」，**不压字数**（压字数等于砍掉教师最需要的细节）：
   `sciencepal_design()` 发现缺块 → 同一 thread 续聊，只让模型输出缺的那一块
   （`build_continuation_prompt()`，带上已有查验点 id 好让记录表能对上）→
   `merge_sections()` 并回结果；续聊也失败，才用 `repair_truncated_json()` 救前缀。
3. **模型会往字符串值里写未转义的花括号**（实测 `"原理：{"酶活性受温度和pH影响…`），
   整段结构当场损坏；对应 `drop_noise_braces()`，解析前擦掉不属于结构的 `{"`。
4. **增量拼接可能丢字符、混进独白**，而 `stream_status=complete` 事件带的是平台自己拼好的全文；
   对应 `pick_agent_text()`：增量是全文子串时用全文，全文是增量子串时用增量，互不包含时用全文
   （旧判据 `joined[:20] in complete` 恒为真，导致丢掉开头 `{"` 的残缺增量被选中，
   于是「全文本来完整却每次都被标成 truncated」）。
5. **到这里还不行**才按字段级抢救：`_salvage_agent_text()`（按 `"键名":"值"` 的边界抠字段、
   数组逐对象抠）。

五层是递进的：能整段解析就整段解析，不行才降级，最后才按字段抢救；
多个结果之间用 `_score_blocks()` 择优（块数多者胜），避免「只捞到一个 record_template
就把更完整的结果盖掉」。这些退化都可以只靠单测验证，不需要联网：见
`tests/test_suggest_agent.py` 里以真实样本构造的用例。

`_sp_extract_text` 默认不返回 complete 全文（避免与增量重复累积），由 `sciencepal_ask`
单独收集后交给 `pick_agent_text()` 择优。

## 7. 官方手册对照（《User Guide - SciencePal · API 与 Python SDK》）

手册只讲「怎么用 key 调 Agent」，**没有任何创建/编辑 Agent 或上传 skill 的接口**，
与第 3 节的结论一致：平台资产只能网页里改。

| 手册要点 | 本项目做法 |
|---|---|
| 鉴权统一 `Authorization: Bearer <API_KEY>`，base `https://sciencepal.ai/api` | `_sp_headers()` / `SCIENCEPAL_BASE_URL`，默认值一致 |
| 专用 Agent 用 `agent_select_type=manual`，靠 **ID** 而不是名字 | 已按手册传该参数（同时保留旧 `agent_selection_explicit=true`） |
| `POST /api/agent/initiate`（每次新建会话）+ `GET /api/agent-run/{id}/stream` + `GET /api/agent-run/{id}` | `sciencepal_ask()` 完全一致；流断开时先查 run 状态再决定（本项目不重发，避免白烧额度） |
| 运行状态 `asked` = 等待用户回答，**不是完成** | 显式判失败 → 回落本地模型，不把半截文本当结果 |
| 读超时先用 `list_thread_runs` 查已有 run，再决定重发 | 只查当前 run，不重发 |
| 模型 id 必须来自 `GET /api/billing/available-models`，保留 `platform::` / `user::` 前缀 | `SCIENCEPAL_MODEL_ID` 原样透传；下面的脚本用来查可用值 |
| 报错 401/403/404/422/429 各有含义 | `_sp_raise_for_status()` 把状态码翻成中文结论写进日志 |
| SDK 0.2.2 需 Python ≥ 3.11；HTTP 是「不用 SDK 的备选」 | 本项目直接用 `requests` 走 HTTP，不引入 SDK 依赖 |
| 续聊 `POST /api/thread/{id}/messages` + `POST /api/thread/{id}/agent/start` | **已使用**：`sciencepal_followup()` 在同一 thread 里补被截断的块；不新建 thread，历史上下文不用重发 |

查可用模型（只读，key 即可）：

```bash
cd backend && set -a && source .env && set +a
curl -s -H "Authorization: Bearer $SCIENCEPAL_API_KEY" \
  https://sciencepal.ai/api/billing/available-models | python3 -c \
  'import json,sys;print("\n".join(m["id"] for m in json.load(sys.stdin)["models"] if m.get("is_available")))'
```
