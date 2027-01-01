"""视觉理解客户端封装（OpenAI 兼容接口，可对接任意本地/远程视觉模型服务）

不必关心后端具体是什么推理框架或哪个模型：只要它暴露 OpenAI 兼容的
/chat/completions，能接受 image_url(base64) 就能用。

  - 视觉理解: 图片 base64 + 文本 -> 检查实验操作
  - 文本对话: 生成提醒/复盘
  - 流式: SSE 逐字输出
  - 多帧批处理: 多帧一次请求

服务地址、模型名与密钥**每次调用时现取**，来自 launcher/modelapi.py 的配置
（管理员在「系统运维」页面图形化填写）——所以改完地址不需要重启服务。
不在这里缓存成模块常量：那样页面保存后要重启才生效，用户一定会以为没保存成功。
画面判定只输出文字结论；本系统不做语音合成，告警由前端提示音 + 屏幕文字呈现。
"""
import base64
import json
import logging
import os
import re
import uuid
from dataclasses import replace as _dc_replace
from typing import Any, Callable, Dict, Iterator, List, Optional

import requests

from . import qwen_adapter
from .launcher import qwenapi

# 实验设计推荐的结果契约（输出哪些字段、怎么表述）统一由 sciencepal_agent 定义：
#   - 平台 Agent 的 system_prompt = sciencepal_agent.SYSTEM_PROMPT（原样粘贴到平台）
#   - 本地模型的回落提示词 = sciencepal_agent.local_prompt()（同一份 schema）
# 两边共用一份定义，改格式不会漏改另一种调用路径。
from .sciencepal_agent import build_continuation_prompt as _build_continuation_prompt
from .sciencepal_agent import build_user_prompt as _build_user_prompt
from .sciencepal_agent import local_prompt as _local_prompt
from .sciencepal_agent import merge_sections as _merge_sections
from .sciencepal_agent import normalize as _normalize_recommendation
from .sciencepal_agent import parse_agent_text as _parse_agent_text

log = logging.getLogger("lab.vision")

# 首字超时：流式的价值就是早看到东西，8 秒还没吐第一个字，后面来了意义也不大
FIRST_TOKEN_TIMEOUT = float(os.getenv("LAB_STREAM_FIRST_TOKEN_TIMEOUT", "8"))
# 全双工实时语音(如需)走官方 Realtime API(WebSocket), 见 docs/API调用方法.md


def target():
    """当前生效的模型 API 配置（base_url / model / api_key / timeout）。"""
    from .launcher import modelapi
    return modelapi.load_config()


def base_url() -> str:
    return target().base_url


def model_id() -> str:
    """实际请求用的模型名：配置为空时自动取接口上报的第一个模型。"""
    from .launcher import modelapi
    return modelapi.resolved_model(target())


def api_key() -> str:
    return target().api_key


def timeout() -> float:
    return target().timeout


class StreamUnsupported(RuntimeError):
    """引擎不支持 stream=true（返回 400/404/501 或首字节前就断开）。

    单独定义异常而不是复用 requests.HTTPError，是因为上层需要靠它决定
    「降级成非流式重试」还是「如实报错」——两者处理方式完全不同。
    """


def _headers():
    key = api_key()
    h = {"Content-Type": "application/json"}
    # 本地服务（Ollama / LM Studio / llama.cpp）通常不需要鉴权，此时别硬塞一个
    # 假 token：部分网关会因此判定鉴权失败。
    if key:
        h["Authorization"] = f"Bearer {key}"
    return h


def chat_text(messages: List[Dict], max_tokens: int = 1024, temperature: float = 0.7,
              stream: bool = False, model: str = "", extra: Optional[dict] = None) -> str:
    """OpenAI 兼容 /v1/chat/completions 文本调用。stream=True 返回 SSE 文本生成器。"""
    payload = {
        "model": model or model_id(),
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": stream,
    }
    if extra:
        payload.update(extra)
    if stream:
        return _stream_chat(payload)
    resp = requests.post(f"{base_url()}/chat/completions", headers=_headers(),
                         json=payload, timeout=timeout())
    resp.raise_for_status()
    data = resp.json()
    return data["choices"][0]["message"]["content"]


def _stream_chat(payload: dict) -> Iterator[str]:
    """发起流式请求并逐行产出增量文本。

    注意这是**生成器本身**，不是「返回生成器的函数」：requests 的响应流必须
    在 `with resp` 尚未退出时读取。若把内层生成器 return 出去、等 `with` 退出
    后再迭代，连接已被关闭，iter_lines 立刻结束 —— 表现为「不报错但一个字都没有」。
    """
    try:
        resp = requests.post(f"{base_url()}/chat/completions", headers=_headers(),
                             json=payload, timeout=(FIRST_TOKEN_TIMEOUT, timeout()),
                             stream=True)
    except requests.RequestException as exc:
        # 连不上：可能是引擎没起，交给上层按「服务不可用」处理，不算 stream 不支持
        raise RuntimeError(f"connect failed: {exc}") from exc

    with resp:
        if resp.status_code >= 400:
            body = ""
            try:
                body = resp.text[:200]
            except Exception:
                pass
            # 4xx/5xx 一律按「不支持流式」处理，让上层降级重试一次；
            # 真的连不通会在上面的 RequestException 分支被拦下。
            raise StreamUnsupported(f"HTTP {resp.status_code}: {body}")

        for line in resp.iter_lines(decode_unicode=True):
            if not line or not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except Exception:
                continue
            try:
                delta = chunk["choices"][0].get("delta") or {}
                text = delta.get("content") or ""
            except (KeyError, IndexError, TypeError):
                text = ""
            if text:
                yield text


def chat_vision(image_b64: str, prompt: str, max_tokens: int = 1024,
                temperature: float = 0.2, model: str = "",
                system: Optional[str] = None) -> str:
    """视觉检查: 图片(base64 data URL) + 文本提示词。"""
    content: List[Dict[str, Any]] = [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}},
    ]
    messages: List[Dict[str, Any]] = [{"role": "user", "content": content}]
    if system:
        messages.insert(0, {"role": "system", "content": system})
    return chat_text(messages, max_tokens=max_tokens, temperature=temperature, model=model)


# ---------------------------------------------------------------------------
# 实验安全助手：系统提示词 (检查点查验 + 危险动作识别)
# ---------------------------------------------------------------------------
SAFETY_SYSTEM = (
    "@smartlab_checkpoint_recommender 你是实验室 AI 安全助教「小钢炮」，负责在化学/物理/生物实验过程中实时观察学生操作。\n"
    "你的职责：\n"
    "1. 严格对照「查验点」逐条核对学生操作是否正确；\n"
    "2. 发现错误时用简洁中文指出错误点并给出正确做法；\n"
    "3. 识别任何危险操作(未戴护目镜、违规加热、试剂混错、靠近危险源等)，立即用最醒目方式示警；\n"
    "4. 学生多次无法改正时，提示其呼叫老师。\n"
    "输出格式要求：必须只输出 JSON，不要输出任何其他文字。格式：\n"
    '{"verdicts":[{"checkpoint_id":"cp_xxx","verdict":"pass|fail|warn","reason":"...","advice":"..."}],'
    '"danger":false,"danger_level":"low|medium|high|critical","danger_msg":"...",'
    '"call_teacher":false,"summary":"一句话总结当前状况"}'
)

CHECKPOINT_PROMPT = (
    "以下是本实验的查验点清单：\n{checkpoints}\n"
    "以下是当前实验画面(摄像头捕获的单帧)。请根据画面判断每个查验点的执行情况：\n"
    "- pass: 正确执行或画面中该步骤已合规完成\n"
    "- fail: 明显错误执行\n"
    "- warn: 无法确认/有风险但未到错误\n"
    "同时判断是否存在危险操作(danger 及 danger_level)。若学生反复出错无法自行纠正，call_teacher 置 true。\n"
    "只输出 JSON。"
)

DANGER_RULES_PROMPT = (
    "以下为本实验的危险红线(必须零容忍)：\n{rules}\n"
    "结合当前画面判断是否触发危险红线；触发的 severity 记为 critical/high，并给出最简短的危险示警语。"
)


def build_checkpoint_prompt(checkpoints: List[dict], danger_rules: List[dict]) -> str:
    cp_text = "\n".join(
        f"- [{c.get('id','cp')}] {c.get('name','')}: {c.get('desc','')} "
        f"(合格标准: {c.get('criteria','未注明')})" for c in checkpoints
    ) or "(本实验未配置查验点，请自行观察操作规范性)"
    rules_text = "\n".join(
        f"- {r.get('name','')}: {r.get('desc','')} [严重度:{r.get('severity','')}]" for r in danger_rules
    ) or "(未配置)"
    return (CHECKPOINT_PROMPT.format(checkpoints=cp_text) + "\n\n" +
            DANGER_RULES_PROMPT.format(rules=rules_text))


def parse_verdict_json(text: str) -> dict:
    """宽容解析模型输出的 JSON(去掉 ``` 包裹与杂讯)"""
    text = text.strip()
    text = re.sub(r"^```(json)?|```$", "", text, flags=re.MULTILINE).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                pass
    return {"verdicts": [], "danger": False, "danger_level": "low",
            "danger_msg": "", "call_teacher": False, "summary": "模型输出无法解析"}


# ---------------------------------------------------------------------------
# Qwen 专用适配：两条链路各自一个模型，互不占用配置
#
#   AI 实时查验   -> qwen3.8-omni-flash-realtime（全模态 / 低时延流式）
#   AI 推荐查验点 -> qwen3.8-flash（JSON mode / 关闭混合思考）
#
# 之所以不直接改 chat_text：那份是「任意 OpenAI 兼容服务」的通用客户端，
# 加了 modalities / enable_thinking / Realtime WebSocket 之后，本机 Ollama、
# LM Studio 这些接口反而会被多余的字段打挂。专用参数只走 qwen_adapter。
#
# 两个入口都只在「配置就绪」时启用；没填百炼 Key 时全部返回 False，
# 原有链路（通用模型 / SciencePal / 规则库）一行都不用改，老部署行为不变。
# ---------------------------------------------------------------------------
# 查验专用提示词放在 qwen_adapter（Realtime 的 session.instructions 要同一份），
# 这里做个别名，infer 仍只依赖 vision_client 这一个客户端门面。
QWEN_CHECK_SYSTEM = qwen_adapter.QWEN_CHECK_SYSTEM


def qwen_realtime_available() -> bool:
    """AI 实时查验是否已切到 qwen3.8-omni-flash-realtime 专用链路。"""
    try:
        return qwenapi.realtime_ready()
    except Exception as exc:
        log.warning("读取 Qwen 实时查验配置失败，回落到通用模型：%s", exc)
        return False


def qwen_recommend_available() -> bool:
    """AI 推荐查验点是否已切到 qwen3.8-flash 专用链路。"""
    try:
        return qwenapi.recommend_ready()
    except Exception as exc:
        log.warning("读取 Qwen 推荐配置失败，回落到原有推荐链路：%s", exc)
        return False


def qwen_realtime_check(image_b64: str, prompt: str, system: Optional[str] = None,
                        max_tokens: int = 0, temperature: float = -1,
                        stream: bool = True,
                        on_delta: Optional[Callable[[str], None]] = None,
                        session_key: str = "") -> str:
    """AI 实时查验的专用调用：按配置走 Realtime WebSocket 或兼容模式 SSE。

    `max_tokens` / `temperature` 允许 infer 按当前调用覆盖配置默认值，
    但用 dataclasses.replace 生成副本，不改缓存里的配置对象。
    流式不被服务端接受时转成通用 `StreamUnsupported`，复用 infer 的降级分支。
    """
    cfg = qwenapi.load_config()
    overrides: Dict[str, Any] = {}
    if max_tokens > 0:
        overrides["realtime_max_tokens"] = max_tokens
    if temperature >= 0:
        overrides["realtime_temperature"] = temperature
    if overrides:
        cfg = _dc_replace(cfg, **overrides)
    try:
        return qwen_adapter.realtime_check(image_b64, prompt, system, cfg,
                                           stream=stream, on_delta=on_delta,
                                           session_key=session_key)
    except qwen_adapter.QwenStreamUnsupported as exc:
        raise StreamUnsupported(str(exc)) from exc


def qwen_recommend(prompt: str, stream: bool = False,
                   on_delta: Optional[Callable[[str], None]] = None) -> str:
    """AI 推荐查验点的专用调用（qwen3.8-flash）。"""
    try:
        return qwen_adapter.recommend_chat(prompt, stream=stream, on_delta=on_delta)
    except qwen_adapter.QwenStreamUnsupported as exc:
        raise StreamUnsupported(str(exc)) from exc


# ---------------------------------------------------------------------------
# 实验设计推荐 (教师发布实验时, AI 一次给出目标/说明、步骤、查验点、数据记录表)
# 结果契约见模块顶部导入的 sciencepal_agent
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# SciencePal Agent（可选的「查验点推荐」提供方）
#
# 为什么不复用 chat_text：SciencePal 是 Agent 平台，走的是
#   POST /agent/initiate -> GET /agent-run/{id}/stream(SSE)
# 而不是 OpenAI 兼容的 /chat/completions。两套契约混在一起，后面换哪个都改不动。
# 只有「推荐查验点」走这条链路；实时画面判定仍然走本地模型 API 那套。
#
# 平台侧已建好专用 Agent（smartlab_checkpoint_recommender），角色与输出 JSON
# schema 都写在它的 system_prompt 里。所以这里只传实验信息，不再把一大段格式
# 说明塞进 prompt —— 两处各写一份规则，改一边忘一边就会出现「平台端格式变了、
# 项目端解析不到」这种最难查的不一致。回落路径（本地模型）仍用 RECOMMEND_PROMPT。
# ---------------------------------------------------------------------------
def _sp_config():
    """当前生效的推荐接入配置（launcher/sciencepalapi.py）。

    每次调用现取、不缓存成模块常量：管理员在「系统运维」页面改完密钥或换服务商，
    下一次推荐就要用新值 —— 缓存了就必须重启，用户一定会以为没保存成功。
    """
    from .launcher import sciencepalapi
    return sciencepalapi.load_config()


def sp_base_url() -> str:
    return _sp_config().base_url.rstrip("/")


def sp_api_key() -> str:
    return _sp_config().api_key


def sp_agent_id() -> str:
    return _sp_config().agent_id


def sp_model_id() -> str:
    """留空 = 平台自动路由。"""
    return _sp_config().model_id


def sp_timeout() -> int:
    try:
        return int(_sp_config().timeout)
    except (TypeError, ValueError):
        return 120


def sciencepal_enabled() -> bool:
    """服务商选了 SciencePal 且 key 与 agent_id 都配上才算启用。

    少一个就静默回落到 OpenAI 兼容路径（设计如此，不是故障）；
    页面上的「实际生效链路」会把这个回落直接写出来。
    """
    from .launcher import sciencepalapi
    return sciencepalapi.enabled()


def _sp_headers() -> dict:
    key = sp_api_key()
    return {"Authorization": f"Bearer {key}"} if key else {}


def _sp_extract_text(ev: dict, allow_complete: bool = False) -> str:
    """从一条 SSE 事件里取出「给教师看的文本增量」。

    事件把增量包在 content 里，而 content 本身又是一段 JSON，其中：
      - status / tool_call_chunk：流程状态与工具调用参数，拼进去就是噪声；
      - role != assistant：工具（如 search_skills）的返回结果；
      - reasoning_content：模型思考过程，不该出现在界面上。
    这几类必须过滤，否则最终文本前面糊一堆 JSON，parse_verdict_json 直接解析失败。

    另需过滤 metadata.stream_status == "complete" 的事件：它携带的是 chunk 增量
    拼接后的完整全文（并非增量），一并累积会让最终文本重复，流式路径还会把
    全文重播一遍给教师端。只保留 chunk 增量即可。
    """
    if not ev.get("is_llm_message"):
        return ""
    try:
        meta = json.loads(ev.get("metadata") or "{}")
    except (ValueError, TypeError):
        meta = {}
    # complete 事件携带的是「chunk 增量拼接后的完整全文」，与增量一起累积会重复。
    # 但增量切分本身可能丢字符（线上实测：首个 `{"` 整段丢失，累积文本从 objective
    # 才开始），所以这份全文不能扔 —— 由调用方单独收集，最后择优使用。
    if meta.get("stream_status") == "complete" and not allow_complete:
        return ""
    raw = ev.get("content") or ""
    if not raw:
        return ""
    try:
        obj = json.loads(raw)
    except (ValueError, TypeError):
        return raw                       # 非结构化增量，原样透传
    if not isinstance(obj, dict):
        return ""
    # 先判断「这是不是包装结构」。模型自己输出的结果 JSON（{"objective":...,"checkpoints":...}）
    # 也能被 json.loads 解析成功，但它的 content 是 None —— 老实现会把这一条当成包装
    # 结构处理并返回空串，于是累积文本从中间开始（实测表现为全文以 objective": 开头，
    # 缺了开头的 {"），后续解析只能全盘失败。不是包装就原样透传。
    if not ({"role", "content", "metadata", "is_llm_message"} & set(obj.keys())):
        return raw
    if obj.get("role") not in (None, "assistant"):
        return ""
    if obj.get("status_type") or obj.get("tool_calls") or obj.get("reasoning_content"):
        return ""
    return obj.get("content") or ""


def sciencepal_ask(prompt: str, on_delta: Optional[Callable[[str], None]] = None) -> str:
    """跑一次 Agent（新会话），返回拼接后的完整文本。"""
    return sciencepal_run(prompt, on_delta)[1]


def sciencepal_run(prompt: str,
                   on_delta: Optional[Callable[[str], None]] = None) -> tuple[str, str]:
    """新建会话跑一次 Agent，返回 `(thread_id, 完整文本)`。

    thread_id 必须留下来：平台单次输出上限约 2400 字符，四块内容写足了必然超，
    超了就在中间截断。与其压字数砍内容，不如用官方手册里的续聊接口在同一个 thread 里
    再要一次缺的那一块（见 `sciencepal_followup`）—— 历史上下文都在，第二次只产出一个小
    对象，长度压力消失。

    参数与状态取值按官方手册《API 与 Python SDK》：
      - `POST /api/agent/initiate` 指定专用 Agent 用 `agent_select_type=manual`；
      - 每个 `/agent/initiate` 都新建会话；
      - 流断开不等于任务结束，必须以 `/api/agent-run/{id}` 的 status 为准。
    用流式读取而不是「initiate 完再查结果」：Agent 会先调工具再作答，
    一次性查询拿不到中间态；而且教师端要的是「正在写第 3 个查验点」的渐进感。
    """
    form = {
        "agent_id": sp_agent_id(),
        "prompt": prompt,
        "stream": "true",
        # 只给 agent_id 不够：平台默认按 auto 路由，可能挑一个通用 Agent 顶上，
        # 我们建好的专用 Agent 就被绕过了。手册里的写法是 agent_select_type=manual；
        # agent_selection_explicit 是早期实测可用的旧键，一起带上对平台无害（多余的表单
        # 字段会被忽略），避免任一侧改名后静默退化成 auto 路由。
        "agent_select_type": "manual",
        "agent_selection_explicit": "true",
        # 关掉联网搜索：查验点设计靠学科常识足够，联网既慢，检索摘要还会混进正文。
        "web_search_on": "false",
    }
    model_id = sp_model_id()
    if model_id:
        form["model_name"] = model_id
    base = sp_base_url()
    timeout = sp_timeout()
    resp = requests.post(f"{base}/agent/initiate", headers=_sp_headers(),
                         data=form, timeout=timeout)
    _sp_raise_for_status(resp, "发起运行")
    info = resp.json()
    run_id = info.get("agent_run_id") or info.get("run_id")
    if not run_id:
        raise RuntimeError(f"SciencePal 未返回 agent_run_id：{info}")
    return info.get("thread_id") or "", _sp_consume(run_id, on_delta)


def sciencepal_followup(thread_id: str, content: str,
                        on_delta: Optional[Callable[[str], None]] = None) -> str:
    """在已有会话里追加一条用户消息并跑下一轮（手册的续聊流程）。

    `POST /api/thread/{id}/messages` → `POST /api/thread/{id}/agent/start` → 读新 run 的流。
    只保存回答、不新建会话：`initiate` 会新开 thread，历史没了，补记录表时就得重新把
    整套实验信息再喂一遍。
    """
    base = sp_base_url()
    timeout = sp_timeout()
    message_id = str(uuid.uuid4())
    resp = requests.post(f"{base}/thread/{thread_id}/messages", headers=_sp_headers(),
                         json={"message_id": message_id, "content": content},
                         timeout=timeout)
    _sp_raise_for_status(resp, "提交追问")
    payload: dict = {}
    model_id = sp_model_id()
    if model_id:
        payload["model_name"] = model_id
    resp = requests.post(f"{base}/thread/{thread_id}/agent/start", headers=_sp_headers(),
                         json=payload, timeout=timeout)
    _sp_raise_for_status(resp, "启动追问运行")
    try:
        info = resp.json() or {}
    except ValueError:
        info = {}
    run_id = info.get("agent_run_id") or info.get("run_id")
    if not run_id:
        raise RuntimeError(f"SciencePal 续聊未返回 agent_run_id：{info}")
    return _sp_consume(run_id, on_delta)


def _sp_consume(run_id: str,
                on_delta: Optional[Callable[[str], None]] = None) -> str:
    """读完一个 run 的 SSE 流、校验运行状态，返回择优后的正文。"""
    base = sp_base_url()
    timeout = sp_timeout()
    parts: List[str] = []
    complete_text = ""                      # 平台拼好的全文（增量切分可能丢字符）
    started = False                         # 是否已进入正文（见到第一个 {）
    stream_error: Optional[Exception] = None
    try:
        with requests.get(f"{base}/agent-run/{run_id}/stream", headers=_sp_headers(),
                          stream=True, timeout=(10, timeout + 180)) as stream:
            _sp_raise_for_status(stream, "读取流式响应")
            for line in stream.iter_lines(decode_unicode=True):
                if not line or not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    ev = json.loads(payload)
                except ValueError:
                    continue
                if _sp_is_complete(ev):
                    complete_text = _sp_extract_text(ev, allow_complete=True) or complete_text
                piece = _sp_extract_text(ev)
                if not piece:
                    continue
                parts.append(piece)
                if not on_delta:
                    continue
                # Agent 会把「我先想想、要不要查 skill」这类内心独白当正文吐出来，
                # 原样推给教师端就是一屏英文噪声。所以在见到第一个 { 之前一律不推，
                # 之后正常渐进。完整文本仍然照常累积，解析用全文，不受这里影响。
                if not started:
                    if "{" not in piece:
                        continue
                    started = True
                    piece = piece[piece.index("{"):]
                try:
                    on_delta(piece)
                except Exception:
                    pass                    # 推给前端失败绝不能中断推理
    except Exception as e:
        # 手册：流式读取超时/断开时先查已有 run，再决定是否重发。
        # 这里不重发（重发会新建会话、白烧一次额度），而是继续查状态：
        # run 可能已经跑完，已收到的增量仍然可用。
        if not (parts or complete_text):
            raise
        stream_error = e
        log.warning("SciencePal 流式读取中断，改为查询运行状态：%s", e)

    status = requests.get(f"{base}/agent-run/{run_id}", headers=_sp_headers(),
                          timeout=30).json()
    state = status.get("status")
    if status.get("error") or state in ("failed", "stopped"):
        raise RuntimeError(f"SciencePal 运行失败：{status.get('error') or state}")
    if state == "asked":
        # 手册：asked = 等待用户回答，不是任务完成。本项目不给追问机会（提示词里已把
        # 实验信息给全），拿到 asked 只可能是 Agent 跑偏，直接判失败交给本地模型兜底，
        # 否则会把半截文本当成结果推给教师。
        raise RuntimeError("SciencePal 运行停在 asked（Agent 在追问而非作答），改由本地模型兜底")
    text = pick_agent_text(parts, complete_text)
    if stream_error and not text:
        raise stream_error
    return text


def _sp_raise_for_status(resp: Any, action: str) -> None:
    """把 HTTP 状态码翻译成可操作的中文提示（对应手册「常见错误」一节）。

    原来的 `raise_for_status()` 只留一句 `429 Client Error`，教师端看不出该找谁；
    这里补上「谁的配置该改」，日志里直接能看到结论。
    """
    code = getattr(resp, "status_code", 200)
    if code < 400:
        return
    hint = {
        401: "API 密钥缺失/已过期/已撤销，在「系统运维 → AI 推荐服务商」里更新 API Key",
        403: "密钥无权访问该 Agent 或接口，检查 Agent ID 与账户权限",
        404: "Agent 或接口不存在，检查 Agent ID 与平台地址",
        405: "接口不支持该方法，多为后端版本过旧（缺少对应端点）",
        422: "请求参数不被接受，常见原因是模型 ID 不在该平台的可用模型列表里",
        429: "账户额度用尽，稍后重试或检查 SciencePal 用量",
    }.get(code, "")
    body = (getattr(resp, "text", "") or "")[:300]
    raise RuntimeError(f"SciencePal {action}失败：HTTP {code}"
                       + (f"（{hint}）" if hint else "") + f" {body}".rstrip())


def _sp_is_complete(ev: dict) -> bool:
    try:
        meta = json.loads(ev.get("metadata") or "{}")
    except (ValueError, TypeError):
        return False
    return meta.get("stream_status") == "complete"


def pick_agent_text(chunks: List[str], complete: str) -> str:
    """在「增量拼接」与「平台 complete 全文」之间择优。

    平台把增量切得很碎，实测出现过首个 `{"` 整段丢失（累积文本从 objective 才开始），
    这种 JSON 无论怎么补都不可靠；complete 事件里的全文是平台自己拼好的，更完整。
    反过来，个别引擎只给增量、不给 complete，那就用增量。
    """
    joined = "".join(chunks)
    if not complete:
        return joined
    if not joined:
        return complete
    # 旧的判据 `joined[:20] in complete` 恒为真（增量只是全文的一段），于是丢掉开头 `{"`
    # 的残缺增量也会被选中 —— 表现为「明明全文完整，却每次都被标成 truncated、说明里的
    # 引号还要靠字段抢救」。改成看包含关系：
    #   增量是全文的连续子串 → 用全文（平台拼的，含被增量切丢的字符）；
    #   全文是增量的子串     → 用增量（个别引擎的 complete 只是前缀）；
    #   互不包含（增量混进了独白/工具文本或被切乱）→ 用全文：它是平台按消息拼的，
    #   唯一可能的缺憾是少尾部增量，而那种情况上面第二条已经覆盖。
    if joined in complete:
        return complete
    if complete in joined:
        return joined
    return complete


def _recommend_prompt(title: str, subject: str, description: str, procedure: str) -> str:
    """回落路径（本地 OpenAI 兼容模型）用：角色 + 结果契约 + 实验信息一起给。"""
    return _local_prompt(title, subject, description, procedure)


def _sp_recommend_prompt(title: str, subject: str, description: str, procedure: str) -> str:
    """SciencePal 用：只给实验信息与教师已写内容，角色与 JSON 格式由 Agent 的 system_prompt 定义。"""
    return _build_user_prompt(title, subject, description, procedure)


def _sp_parse(text: str) -> dict:
    """从 Agent 输出里取出结构化推荐结果（实现在 sciencepal_agent.parse_agent_text）。

    注意判定条件不再是「必须有 checkpoints」：新契约允许模型只补数据记录表或
    步骤（教师已有查验点时），按老条件会把这类正确输出误判为失败，白跑一次。
    """
    return _parse_agent_text(text)


# 一次推荐的目标块：缺任何一块教师都得自己补，所以缺了就追问
DESIGN_BLOCKS = ("objective", "description", "procedure", "equipment",
                 "checkpoints", "record_template")


def has_design(rec: dict) -> bool:
    """这次推荐是否给出了可用内容。

    判定口径刻意不看单个块：模型可能只补了实验器材（教师已有查验点）、只补了
    记录表、或只给了步骤，这些都算成功。按老口径（必须有 checkpoints）会把它们
    误判为失败，白跑一次还回落规则库。
    """
    return bool(rec) and any(rec.get(k) for k in
                             ("checkpoints", "record_template", "procedure", "equipment"))


def sciencepal_design(title: str, subject: str = "", description: str = "",
                      procedure: str = "",
                      on_delta: Optional[Callable[[str], None]] = None) -> tuple[dict, int]:
    """SciencePal 路径的完整推荐：跑一轮，缺块用**续聊**补齐，返回 `(结果, 文本长度)`。

    为什么要两轮而不是压字数：平台单次输出上限实测约 2400 字符，写足了必然超，
    超了就在 `equipment` / `record_template` 附近被切断。压字数等于砍内容（说明写不全、
    步骤少两步、器材漏掉安全装备、查验点漏掉结果类），教师最需要的恰恰是这些细节。
    续聊复用同一 thread：第二段只产出一个小对象，长度压力消失，内容也不用缩水。

    只在真缺块时才追问（多数情况平台一次就给全），失败不抛错 —— 追问失败只是回到
    「缺块由规则模板补齐」的老行为，不该让整次推荐作废。
    """
    prompt = _sp_recommend_prompt(title, subject, description, procedure)
    thread_id, text = sciencepal_run(prompt, on_delta)
    total = len(text)
    if not text.strip():
        # 实测过一次「整轮 0 字符」：会话建起来了、流也读完了，但平台没吐任何正文，
        # 状态还不是 failed（重启后第一次请求就碰上了）。这时立刻回落规则库太亏 ——
        # 重开一个会话再试一次，代价是一轮额度，收益是教师拿到的不是模板套话。
        log.warning("SciencePal 首轮无正文（0 字符），重试一次新会话")
        thread_id, text = sciencepal_run(prompt, on_delta)
        total += len(text)
    rec = _sp_parse(text)

    missing = [k for k in DESIGN_BLOCKS if not rec.get(k)]
    # 截断时最后一块可能只解析出残片（比如 2 条记录项），也算缺
    if rec.get("_truncated") and len(rec.get("record_template") or []) < 3:
        if "record_template" not in missing:
            missing.append("record_template")
    if missing and thread_id:
        # 一次只追一块：第二段越短越不容易再被截断。
        # 器材与记录表是列表型、最容易落在末尾被切掉的两块，优先追；
        # 两者都缺时按契约顺序先追器材（越靠前的块被截断影响越大），
        # 其余缺块交给 infer._fill_missing_blocks 用内置模板补。
        target = next((k for k in DESIGN_BLOCKS
                       if k in missing and k in ("equipment", "record_template")),
                      missing[0])
        try:
            extra = sciencepal_followup(
                thread_id,
                _build_continuation_prompt(title, subject, target, rec.get("checkpoints")),
            )
            total += len(extra)
            patch = _sp_parse(extra)
            if patch.get(target):
                rec = _merge_sections(rec, patch, [target])
                rec["_truncated"] = any(not rec.get(k) for k in DESIGN_BLOCKS)
                log.info("SciencePal 续聊补齐 %s（第一段 %s 字符，追问 %s 字符）",
                         target, len(text), len(extra))
            else:
                log.warning("SciencePal 续聊没给出 %s，缺块由规则模板补齐", target)
        except Exception as e:
            log.warning("SciencePal 续聊补齐 %s 失败，缺块由规则模板补齐：%s", target, e)
    return rec, total


def _log_empty_agent_output(text: str = "", text_len: int = 0) -> None:
    """Agent 返回了内容却解析不出 JSON 时，把开头片段写进日志。

    线上最常见的是「Agent 先调工具/写文件，正文全是英文思考过程」，
    光看「结果为空（N 字符）」根本判断不出该改 prompt 还是改解析，所以留片段。
    `text_len` 用于只拿到长度、正文已被丢弃的调用点（sciencepal_design）。
    """
    snippet = " ".join((text or "")[:200].split())
    log.warning("SciencePal 输出里没有可用 JSON（%s 字符），开头片段：%s",
                text_len or len(text or ""), snippet or "-")


def _finish(rec: dict, engine: str = "llm", text_len: int = 0,
            provider: str = "") -> dict:
    """把模型输出收敛成统一结构；空结果留一行日志，便于定位「为什么回落规则库」。

    `provider` 记录这次到底是谁给的（sciencepal / local_model / rule）：
    教师端要能看出「推荐来自 SciencePal 还是本地兜底」，只看 engine 分不清。
    """
    out = _normalize_recommendation(rec)
    if engine:
        out["engine"] = engine
    if provider:
        out["provider"] = provider
    if not has_design(out):
        log.warning("%s 推荐结果为空（%s 字符），上层将回落到规则库：%s",
                    provider or "模型", text_len, out.get("error") or "-")
    return out


def recommend_provider() -> str:
    """实际生效的推荐链路：`qwen_flash` / `sciencepal` / `local`。

    qwen3.8-flash 是「AI 推荐查验点」的专用适配，优先级最高；
    内置规则库不再是可选服务商，只在模型失败/为空时由 `infer` 内部兜底。
    """
    if qwen_recommend_available():
        return "qwen_flash"
    from .launcher import sciencepalapi
    return sciencepalapi.effective()["provider"]


def recommend_experiment_design(title: str, subject: str, description: str,
                               procedure: str, model: str = "") -> dict:
    """**所有实验设计推荐的唯一入口**（查验点、目标/说明、步骤、器材、记录表同一次给出）。

    链路：qwen3.8-flash（推荐专用）→ SciencePal 平台 Agent → 本地 OpenAI 兼容模型
    → 规则库（由 infer 兜底）。任何新增的「推荐 X」都必须走这里，不要再另开
    一条直连模型的路径 —— 否则同一份契约会出现第二份实现，格式一改就漏。

    专用模型只读 `qwen_api.json` 的 recommend_* 段，与实时查验用的
    realtime_* 段完全隔离：改推荐模型不会影响画面判定。
    """
    prompt = _recommend_prompt(title, subject, description, procedure)
    if qwen_recommend_available():
        try:
            out = qwen_recommend(prompt, stream=False)
            rec = _sp_parse(out)
            if has_design(_normalize_recommendation(rec)):
                return _finish(rec, "llm", len(out), provider="qwen_flash")
            log.warning("qwen3.8-flash 推荐没有可用内容，尝试原有推荐链路")
        except Exception as e:
            log.warning("qwen3.8-flash 推荐实验设计失败，尝试原有推荐链路：%s", e)
    if sciencepal_enabled():
        try:
            rec, text_len = sciencepal_design(title, subject, description, procedure)
            if not has_design(rec):
                _log_empty_agent_output("", text_len)
            out = _finish(rec, "llm", text_len, provider="sciencepal")
            if has_design(out):
                return out
            log.warning("SciencePal 未给出可用内容，尝试本地模型兜底")
        except Exception as e:
            log.warning("SciencePal 推荐实验设计失败，尝试本地模型兜底：%s", e)
    else:
        log.warning("未启用 SciencePal（服务商不是平台，或缺 API Key / Agent ID），"
                    "推荐改由本地模型提供")
    try:
        # 五块内容一起产出（含器材清单），2.4k tokens 才够，旧值 1200 会截断
        out = chat_text([{"role": "user", "content": prompt}],
                        max_tokens=2600, temperature=0.3, model=model)
        return _finish(_sp_parse(out), "llm", len(out), provider="local_model")
    except Exception as e:
        return _finish({"error": str(e)}, provider="local_model")


# 旧名字保留：调用方（infer、脚本）不必因为改名而改动
recommend_checkpoints = recommend_experiment_design


def recommend_checkpoints_stream(title: str, subject: str, description: str,
                                procedure: str, on_delta: Optional[Callable[[str], None]] = None,
                                model: str = "") -> dict:
    """流式推荐实验设计：边生成边把文本交出去，结束后解析成结构化结果。

    教师端看到的应该是「AI 正在写第 3 个查验点」这种渐进感，
    而不是转圈几十秒后一次性蹦出全文。五块内容一起产出后文本更长，
    流式的价值比只推荐查验点时更明显。

    qwen3.8-flash 优先：部分百炼版本不支持流式 JSON mode，这时不改服务商，
    先用同一个专用模型改成一次性调用；只有专用链路整体失败才回落原链路。
    """
    prompt = _recommend_prompt(title, subject, description, procedure)
    if qwen_recommend_available():
        try:
            try:
                text = qwen_recommend(prompt, stream=True, on_delta=on_delta)
            except StreamUnsupported as e:
                log.warning("qwen3.8-flash 不支持流式推荐，改用一次性调用：%s", e)
                text = qwen_recommend(prompt, stream=False)
            rec = _sp_parse(text)
            out = _finish(rec, "llm", len(text), provider="qwen_flash")
            if has_design(out):
                return out
            log.warning("qwen3.8-flash 流式推荐没有可用内容，尝试原有推荐链路")
        except Exception as e:
            log.warning("qwen3.8-flash 流式推荐失败，尝试原有推荐链路：%s", e)
    if sciencepal_enabled():
        try:
            rec, text_len = sciencepal_design(title, subject, description, procedure,
                                              on_delta=on_delta)
            if not has_design(rec):
                _log_empty_agent_output("", text_len)
            out = _finish(rec, "llm", text_len, provider="sciencepal")
            if has_design(out):
                return out
            log.warning("SciencePal 未给出可用内容，尝试本地模型兜底")
        except Exception as e:
            log.warning("SciencePal 推荐实验设计失败，尝试本地模型兜底：%s", e)
    try:
        gen = chat_text([{"role": "user", "content": prompt}],
                        max_tokens=2600, temperature=0.3, stream=True, model=model)
        parts: List[str] = []
        for piece in gen:                   # type: ignore[union-attr]
            parts.append(piece)
            if on_delta:
                try:
                    on_delta(piece)
                except Exception:
                    pass
        text = "".join(parts)
        return _finish(_sp_parse(text), "llm", len(text), provider="local_model")
    except StreamUnsupported:
        rec = recommend_checkpoints(title, subject, description, procedure, model=model)
        rec["nostream"] = True
        return rec
    except Exception as e:
        return _finish({"error": str(e)}, provider="local_model")


# ---------------------------------------------------------------------------
# 复盘生成
# ---------------------------------------------------------------------------
REVIEW_PROMPT = (
    "你是实验教学复盘专家。根据以下学生的实验过程事件记录，生成一份复盘报告(中文)。\n"
    "报告结构：\n"
    "1. 总体评价(含建议得分 0-100)\n"
    "2. 做得好的地方\n"
    "3. 出现的问题与原因分析\n"
    "4. 每个查验点的达成情况\n"
    "5. 安全表现(是否触发危险红线)\n"
    "6. 经验教训(3-6条, 供学生后续改进)\n"
    "事件记录如下：\n{events}\n"
    "请用 Markdown 输出。"
)


def generate_review(events_text: str, model: str = "") -> str:
    return chat_text([{"role": "user", "content": REVIEW_PROMPT.format(events=events_text)}],
                     max_tokens=1600, temperature=0.4, model=model)


# ---------------------------------------------------------------------------
# 实验数据记录表：AI 识别填写
#
# 与「查验点判定」是两件事：判定回答「这一步做得对不对」，记录表回答「这一步
# 测到了什么数」。所以单独一套提示词，也只要求模型给出字段值，不掺 verdict。
# ---------------------------------------------------------------------------
RECORD_FILL_PROMPT = (
    "你是实验室数据记录助手。下面是本次实验「实验数据记录表」的字段清单：\n{fields}\n"
    "请根据当前摄像头画面（仪器读数、仪表数值、颜色/现象等）填写你能确定的值。\n"
    "要求：\n"
    "- 只填画面里确实看得到、读得出的项；看不清的字段直接省略，绝对不要编造；\n"
    "- 单位按字段给定，不要把单位写进 value；纯数值字段只输出数字；\n"
    "- 每个值附一句 reason，说明你从哪里读到的。\n"
    '只输出 JSON，格式：{{"values":[{{"field_id":"rf_1","value":"62.5",'
    '"confidence":0.9,"reason":"温度计读数"}}]}}'
)


def fill_record_fields(fields: List[dict], image_b64: str, model: str = "") -> dict:
    """让视觉模型按字段清单从画面里读数。

    返回 `{"values": [...], "error": "..."}`。模型不可用/输出无法解析时返回空列表
    并在 error 里说明 —— 学生端据此提示「AI 没读出来，请自己填」，而不是静默失败。
    """
    text = "\n".join(
        f"- [{f.get('id')}] {f.get('label')}"
        + (f"（单位 {f.get('unit')}）" if f.get("unit") else "")
        + (f"，类型 {f.get('type')}" if f.get("type") else "")
        + (f"，提示：{f.get('ai_hint')}" if f.get("ai_hint") else "")
        for f in fields
    ) or "(本实验没有配置数据记录字段)"
    try:
        out = chat_vision(image_b64, RECORD_FILL_PROMPT.format(fields=text),
                          max_tokens=900, temperature=0.1, model=model)
    except Exception as exc:
        log.warning("记录表 AI 识别调用失败：%s", exc)
        return {"values": [], "error": str(exc)}
    parsed = parse_verdict_json(out)
    values = parsed.get("values")
    return {"values": values if isinstance(values, list) else [], "error": ""}


def _b64(path_or_bytes) -> str:
    if isinstance(path_or_bytes, bytes):
        return base64.b64encode(path_or_bytes).decode("ascii")
    with open(path_or_bytes, "rb") as f:
        return base64.b64encode(f.read()).decode("ascii")


# ---------------------------------------------------------------------------
# 视频帧批处理 (10fps 视频分析)
# ---------------------------------------------------------------------------
def chat_video_frames(frame_b64s: List[str], prompt: str, max_tokens: int = 1200,
                      temperature: float = 0.1, model: str = "",
                      system: Optional[str] = None) -> str:
    """一次请求传入多帧(视频帧序列, 每帧 base64 JPEG) + 文本, 让模型按时间轴分析。

    适用: 实验视频查验。支持 video_url 的视觉模型可直接传视频;
    对实时摄像头场景, 把最近 N 帧作为图像序列传入等效(模型支持多图输入)。
    """
    content: List[Dict[str, Any]] = [
        {"type": "text", "text": prompt},
    ]
    for i, b64 in enumerate(frame_b64s[:16]):  # 最多16帧防超时
        content.append({"type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
    messages: List[Dict[str, Any]] = [{"role": "user", "content": content}]
    if system:
        messages.insert(0, {"role": "system", "content": system})
    return chat_text(messages, max_tokens=max_tokens, temperature=temperature, model=model)


def chat_vision_stream(image_b64: str, prompt: str, max_tokens: int = 900,
                       temperature: float = 0.1, model: str = "",
                       system: Optional[str] = None,
                       on_delta: Optional[Callable[[str], None]] = None) -> str:
    """视觉流式：图片 + 文本，逐段回调并返回完整文本。

    与 chat_vision 的区别只在「过程可见」：边生成边通过 on_delta 把增量交出去，
    最终仍返回拼接后的完整字符串，方便直接复用同一套 JSON 解析。
    引擎不支持 stream 时抛 StreamUnsupported，由调用方决定降级还是报错。
    """
    content: List[Dict[str, Any]] = [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}},
    ]
    messages: List[Dict[str, Any]] = [{"role": "user", "content": content}]
    if system:
        messages.insert(0, {"role": "system", "content": system})

    gen = chat_text(messages, max_tokens=max_tokens, temperature=temperature,
                    stream=True, model=model)
    parts: List[str] = []
    for piece in gen:                       # type: ignore[union-attr]
        parts.append(piece)
        if on_delta:
            try:
                on_delta(piece)
            except Exception:
                # 回调（推给前端）失败绝不能中断推理本身
                pass
    return "".join(parts)


def ping() -> bool:
    """探测模型服务是否可用（与页面上的状态徽标同一判定口径）。"""
    from .launcher import modelapi
    return modelapi.probe()["state"] == "ready"
