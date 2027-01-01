# SciencePal 平台资产（agent + skill）

本目录放**可以直接上传/粘贴到 SciencePal 平台**的资产，内容由代码生成，避免三处手抄漂移。

```
sciencepal/
├── agent.smartlab_checkpoint_recommender.json   # agent 配置（system_prompt 取自代码）
├── export_assets.py                             # 生成 + 一致性校验
└── skills/smartlab-experiment-design/
    └── SKILL.md                                 # skill：五块推荐（含实验器材）的方法论与硬约束
```

## 为什么需要这一层

平台侧 agent 的 `system_prompt` 与 skill 内容存在**平台**里，改不了代码就等于改不了它；
而代码侧解析逻辑（`server/sciencepal_agent.py`）必须与它严格对齐。所以约定：

> **代码是唯一事实来源。** 平台资产一律由 `export_assets.py` 生成，改契约只改
> `server/sciencepal_agent.py`，然后重新导出、粘贴。

`export_assets.py --check` 会校验 skill 与代码的字段、硬约束是否一致，可接进 CI。

## 一键生成

```bash
cd backend
./.venv/bin/python sciencepal/export_assets.py          # 生成 + 校验
./.venv/bin/python sciencepal/export_assets.py --check  # 只校验（CI 用）
```

输出末尾会打印 `system_prompt` 的字符数与字段齐全情况。

## 上传到平台（网页控制台）

> ⚠️ **API key 无法完成这两件事**。平台对 key 的权限有硬限制，实测原文是：
>
> ```
> 403 {"detail":"API keys are limited to SDK catalogs, agent, run and sandbox endpoints"}
> ```
>
> 所以：`GET /api/agents`（列 agent）、`GET /api/agents/{id}`（看详情）、
> `GET /api/billing/available-models`（列可用模型）、
> `POST /api/agent/initiate` + `GET /api/agent-run/{id}/stream`（跑 agent）可以用 key 调，
> **创建/编辑 agent 与上传 skill 必须登录网页**。这也是本项目不做「自动同步脚本」的原因：
> 拿不到可用凭据，写个脚本只是把失败搬进代码里。
>
> 官方手册《API 与 Python SDK》也印证了这一点：全篇只有「列 agent / 列模型 / 发起运行 /
> 读流 / 查状态 / 续聊」，没有任何写入 Agent 或 skill 的接口。

1. 打开 SciencePal 控制台 → Agent → `smartlab_checkpoint_recommender`（**不要改名**，
   改名后 `SCIENCEPAL_AGENT_ID` 对不上）；
2. 把 `agent.<name>.json` 里的 **`system_prompt` 字段的值**（引号内那一段）粘贴到该 Agent 的
   system_prompt 框，`description` 填 json 里的 `description`；
   ⚠️ 不要粘整个 json 文件 —— 会变成「模型的系统提示词是一段 JSON」；
3. 关闭该 Agent 的联网搜索，并确认没有挂「自动写文件/调用外部工具」的 MCP ——
   这两类动作会把正文挤掉，返回一堆无法解析的文本（线上实测过）；
4. Skill：新建/更新 `smartlab-experiment-design`，把 `SKILL.md` 全文贴进去；
5. 保存即可生效，**不需要重启 SmartLab**（提示词每次请求随会话下发）。

## 验证

```bash
# 1) 平台侧确认 agent 的 prompt 已更新（只读，key 可用）
cd backend && ./.venv/bin/python - <<'PY'
import os, sys, requests
sys.path.insert(0, '.')
from server.launcher.config import parse_env_file
for k, v in parse_env_file('../data/.env').items():
    os.environ.setdefault(k, v)
from server import vision_client as mc
aid = mc.sp_agent_id()
a = requests.get(f"{mc.sp_base_url()}/agents/{aid}", headers=mc._sp_headers(), timeout=20).json()
print('objective' in a['system_prompt'], 'equipment' in a['system_prompt'],
      'record_template' in a['system_prompt'], len(a['system_prompt']))
PY

# 2) 业务侧：一次推荐应返回五块 + provider=sciencepal
curl -s -X POST http://127.0.0.1:5055/api/teacher/experiments/suggest-checkpoints \
  -H 'Content-Type: application/json' -b cookies.txt \
  -d '{"title":"探究影响酶活性的因素","subject":"生物"}' | python3 -m json.tool | head -20
```

期望：`"provider": "sciencepal"`，`sections` 含 `objective/procedure/equipment/checkpoints`，
`equipment` 与 `record_template` 非空（器材每项都有 `spec`/`quantity`），
`filled_by_rule` 为空（或只标注个别块）。

## 代码侧的约定：所有推荐都走 SciencePal

`server/vision_client.recommend_experiment_design()` 是**唯一**的推荐入口，链路固定为：

```
SciencePal 平台 Agent  →  本地 OpenAI 兼容模型（未配置/失败时）  →  学科规则库（infer 兜底）
```

新增任何「推荐 X」的功能都必须复用这个入口，不允许另开一条直连模型的路径 ——
否则同一份契约会出现第二份实现，格式一改就漏一边，表现为「界面静默回落到规则库」。
返回体里的 `provider`（`sciencepal` / `local_model` / `rule`）就是这条链路的可观测证据，
前端「AI 推荐实验设计」弹窗会直接显示来源。
