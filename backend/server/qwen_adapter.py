"""Qwen 两款专用模型的请求/响应适配层。

放在 `vision_client` 之外的原因：通用客户端只负责「任意 OpenAI 兼容服务」，
而这两款模型各有自己的请求契约，混进去会让 `chat_text` 越改越像厂商分支：

  - qwen3.8-omni-flash-realtime（AI 实时查验专用）
      · 全模态模型，兼容模式必须显式声明 modalities=["text"]，否则会连带生成音频；
      · 流式请求带 stream_options（百炼流式要求）；
      · 支持两种传输：兼容模式 SSE、官方 Realtime API 的 WebSocket 短会话；
      · content 可能返回字符串，也可能返回 [{"type":"text","text":...}] 数组。

  - qwen3.8-flash（AI 推荐查验点专用）
      · 走标准 /chat/completions，但强制 JSON 输出（response_format）并关闭混合思考；
      · 推荐结果是一份较大的结构化 JSON，所以单独给超时与 max_tokens。

本模块只做「一个模型调用」：不碰提示词、不碰解析、不碰配置持久化。
提示词仍由 vision_client / sciencepal_agent 定义，结果仍由各自的宽容解析处理。
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import Any, Callable, Dict, Iterator, List, Optional

import requests

from .launcher import qwenapi

log = logging.getLogger("lab.qwen")


class QwenStreamUnsupported(RuntimeError):
    """服务端不接受 stream=true：上层据此降级为一次性调用。"""


class QwenUnavailable(RuntimeError):
    """专用链路不可用（如缺 WebSocket 依赖）：上层据此回落原有链路。"""


# 全双工实时语音/多模态会话：官方 Realtime API 的事件名在不同版本里有别名，
# 这里全部认，避免换一个模型版本就收不到增量。
_WS_DELTA_EVENTS = ("response.output_text.delta", "response.text.delta",
                    "response.audio_transcript.delta")
_WS_DONE_EVENTS = ("response.done", "response.completed", "response.output_text.done")
_WS_TIMEOUT = 4.0

# Qwen Omni Realtime 专用的查验系统提示词。
# 与通用 SAFETY_SYSTEM 的区别：Realtime 是长会话，必须在 instructions 里明确
# 「只看最新一帧、忽略历史」，否则同一连接上累积的画面会让判定越来越偏；
# 同时去掉 @agent 前缀（那是 SciencePal 平台的东西，与模型无关）。
QWEN_CHECK_SYSTEM = (
    "你是实验室 AI 安全助教，负责根据摄像头画面实时核对学生操作。\n"
    "每次只依据【最新的一帧】判定，忽略本会话里之前的画面与回答。\n"
    "逐条对照查验点给出 pass（正确）/fail（明显错误）/warn（看不清或有风险）；"
    "发现危险操作立即示警，多次无法改正时提示呼叫老师。\n"
    "只输出一个 JSON 对象，不要输出思考过程、解释文字或 markdown 代码块：\n"
    '{"verdicts":[{"checkpoint_id":"cp_1","verdict":"pass","reason":"","advice":"不超过12字"}],'
    '"danger":false,"danger_level":"low|medium|high|critical","danger_msg":"",'
    '"call_teacher":false,"summary":"一句话"}'
)


def clean_model_text(text: str, strip_thinking: bool = True) -> str:
    """Qwen 输出清洗：剥掉 <think> 思考段与 markdown 代码块，保留 JSON 正文。

    Qwen3 系列偶尔在正文前吐 `<think>…</think>`，或把 JSON 包进 ```json 围栏；
    通用解析只做「截取首个花括号」，遇到带围栏的思考文本会拿到空结果。
    """
    s = text or ""
    if strip_thinking:
        s = re.sub(r"<think>.*?</think>", "", s, flags=re.S | re.I)
        s = re.sub(r"</?think>", "", s, flags=re.I)
    s = re.sub(r"^\s*```(?:json)?|```\s*$", "", s, flags=re.M).strip()
    return s


def headers(cfg: Optional[qwenapi.QwenConfig] = None) -> Dict[str, str]:
    cfg = cfg or qwenapi.load_config()
    h = {"Content-Type": "application/json"}
    if cfg.api_key:
        h["Authorization"] = f"Bearer {cfg.api_key}"
    return h


def chat_url(cfg: Optional[qwenapi.QwenConfig] = None) -> str:
    cfg = cfg or qwenapi.load_config()
    return f"{cfg.base_url.rstrip('/')}/chat/completions"


def extract_content(content: Any) -> str:
    """兼容 content 为字符串 / 多模态数组 / None 三种形态。

    Qwen-Omni 的非流式响应常见 `[{"type":"text","text":"..."}]`；
    若同时给了音频，数组里还会有 audio 段，这里只取文本，避免把 base64 当结论。
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
                elif isinstance(text, dict) and isinstance(text.get("value"), str):
                    parts.append(text["value"])
        return "".join(parts)
    if isinstance(content, dict) and isinstance(content.get("text"), str):
        return content["text"]
    return ""


def extract_delta(delta: Any) -> str:
    """从 SSE 的 delta 里取正文：忽略 reasoning_content（思考过程不是判定结果）。"""
    if delta is None:
        return ""
    if isinstance(delta, str):
        return delta
    if isinstance(delta, dict):
        return extract_content(delta.get("content")) or extract_content(delta.get("text"))
    if isinstance(delta, list):
        return "".join(extract_content(x) for x in delta)
    return ""


def iter_sse(resp: requests.Response) -> Iterator[str]:
    """逐行解析 SSE，产出文本增量；兼容 content 为数组的 Omni 分片。"""
    with resp:
        if resp.status_code >= 400:
            body = ""
            try:
                body = resp.text[:200]
            except Exception:
                pass
            raise QwenStreamUnsupported(f"HTTP {resp.status_code}: {body}")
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
                delta = (chunk.get("choices") or [{}])[0].get("delta") or {}
            except (AttributeError, IndexError, TypeError):
                delta = {}
            text = extract_delta(delta)
            if text:
                yield text


def _post(payload: dict, cfg: qwenapi.QwenConfig, stream: bool,
          timeout: float) -> requests.Response:
    try:
        return requests.post(chat_url(cfg), headers=headers(cfg), json=payload,
                             timeout=(qwenapi.PROBE_TIMEOUT, timeout), stream=stream)
    except requests.RequestException as exc:
        raise QwenUnavailable(f"connect failed: {exc}") from exc


def _chat(payload: dict, cfg: qwenapi.QwenConfig, stream: bool, timeout: float,
          on_delta: Optional[Callable[[str], None]] = None) -> str:
    """一次 /chat/completions 调用，返回拼好的正文；流式时逐段回调 on_delta。"""
    resp = _post(payload, cfg, stream, timeout)
    if not stream:
        with resp:
            if resp.status_code >= 400:
                raise QwenUnavailable(f"HTTP {resp.status_code}: {(resp.text or '')[:200]}")
            data = resp.json()
            try:
                return extract_content(data["choices"][0]["message"]["content"])
            except (KeyError, IndexError, TypeError) as exc:
                raise QwenUnavailable(f"响应缺少 message.content：{exc}") from exc

    parts: List[str] = []
    for piece in iter_sse(resp):
        parts.append(piece)
        if on_delta:
            try:
                on_delta(piece)
            except Exception:
                pass        # 推给前端失败绝不能中断模型调用
    return "".join(parts)


# ---------------------------------------------------------------------------
# AI 实时查验专用：qwen3.8-omni-flash-realtime
# ---------------------------------------------------------------------------
def realtime_payload(image_b64: str, prompt: str, system: Optional[str],
                     cfg: qwenapi.QwenConfig, stream: bool = True) -> dict:
    """构造 Omni Realtime 的视觉判定请求。

    `modalities=["text"]` 是关键：不声明时全模态模型会试图输出音频，
    判定接口拿到的就不是那份 JSON 结论了。
    """
    content: List[Dict[str, Any]] = [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}},
    ]
    messages: List[Dict[str, Any]] = [{"role": "user", "content": content}]
    if system:
        messages.insert(0, {"role": "system", "content": system})
    payload: Dict[str, Any] = {
        "model": cfg.realtime_model,
        "messages": messages,
        "modalities": ["text"],
        "max_tokens": cfg.realtime_max_tokens,
        "temperature": cfg.realtime_temperature,
        "stream": stream,
    }
    if stream:
        payload["stream_options"] = {"include_usage": True}
    return payload


def realtime_chat(image_b64: str, prompt: str, system: Optional[str],
                  cfg: Optional[qwenapi.QwenConfig] = None, stream: bool = True,
                  on_delta: Optional[Callable[[str], None]] = None) -> str:
    """兼容模式（SSE / 一次性）的实时查验调用。"""
    cfg = cfg or qwenapi.load_config()
    payload = realtime_payload(image_b64, prompt, system, cfg, stream=stream)
    return _chat(payload, cfg, stream, cfg.realtime_timeout, on_delta)


def _ws_send(ws: Any, event: dict) -> None:
    ws.send(json.dumps(event, ensure_ascii=False))


def _ws_delta(ev: dict) -> str:
    """把各种 delta 事件统一成一段文本。"""
    if ev.get("type") not in _WS_DELTA_EVENTS:
        return ""
    delta = ev.get("delta")
    if isinstance(delta, str):
        return delta
    if isinstance(delta, dict):
        return extract_content(delta.get("text") or delta.get("content"))
    return ""


class RealtimeSession:
    """一个「课堂 + 学生」复用的 Qwen Realtime 长连接。

    每帧重新握手在 40 人班级里是明显浪费：TLS + 鉴权 + session.update 每次
    都要几百毫秒。复用后只有首帧付这个代价，后续帧直接追加一个
    conversation.item 并请求一次 response。
    """

    def __init__(self, cfg: qwenapi.QwenConfig, instructions: str):
        self.cfg = cfg
        self.instructions = instructions
        self.lock = threading.RLock()
        self.last_used = time.time()
        self.ws: Any = None
        self._open()

    def _open(self) -> None:
        try:
            import websocket
        except Exception as exc:
            raise QwenUnavailable(f"缺少 websocket-client：{exc}") from exc
        url = f"{self.cfg.realtime_ws_url.rstrip('/')}?model={self.cfg.realtime_model}"
        ws_headers = [f"Authorization: Bearer {self.cfg.api_key}"]
        try:
            self.ws = websocket.create_connection(
                url, header=ws_headers,
                timeout=min(_WS_TIMEOUT, self.cfg.realtime_timeout))
            self.ws.settimeout(min(self.cfg.realtime_turn_timeout, 20.0))
        except Exception as exc:
            raise QwenUnavailable(f"Realtime 会话建立失败：{exc}") from exc
        _ws_send(self.ws, {"type": "session.update", "session": {
            "modalities": ["text"],
            "instructions": self.instructions,
            "turn_detection": None,
        }})

    def close(self) -> None:
        try:
            if self.ws:
                self.ws.close()
        except Exception:
            pass
        self.ws = None

    def _round(self, image_b64: str, prompt: str,
               on_delta: Optional[Callable[[str], None]]) -> str:
        _ws_send(self.ws, {"type": "conversation.item.create", "item": {
            "type": "message", "role": "user",
            "content": [
                {"type": "input_text", "text": prompt},
                {"type": "input_image",
                 "image_url": f"data:image/jpeg;base64,{image_b64}"},
            ],
        }})
        _ws_send(self.ws, {"type": "response.create", "response": {
            "modalities": ["text"], "instructions": self.instructions,
        }})
        parts: List[str] = []
        while True:
            try:
                raw = self.ws.recv()
            except Exception as exc:      # 单轮超时/断流：已收到的增量照常交给解析
                log.warning("Qwen Realtime 单轮结束：%s", exc)
                break
            if not raw:
                break                    # 空帧通常表示对端已关闭，别在这里空转
            try:
                ev = json.loads(raw)
            except Exception:
                continue
            if not isinstance(ev, dict):
                continue
            etype = str(ev.get("type") or "")
            if etype == "error":
                raise QwenUnavailable(f"Realtime 返回错误：{str(ev.get('error'))[:200]}")
            piece = _ws_delta(ev)
            if piece:
                parts.append(piece)
                if on_delta:
                    try:
                        on_delta(piece)
                    except Exception:
                        pass
            if etype in _WS_DONE_EVENTS:
                break
        return "".join(parts)

    def check(self, image_b64: str, prompt: str,
              on_delta: Optional[Callable[[str], None]]) -> str:
        """一轮判定；连接断开时重建一次再试，仍失败就交给上层回落 SSE。"""
        with self.lock:
            self.last_used = time.time()
            try:
                return self._round(image_b64, prompt, on_delta)
            except QwenUnavailable:
                self.close()
                self._open()
                return self._round(image_b64, prompt, on_delta)


_SESSION_LOCK = threading.RLock()
_SESSIONS: Dict[str, RealtimeSession] = {}


def _reap_sessions(cfg: qwenapi.QwenConfig) -> None:
    """惰性回收：关掉空闲过久的连接，并在超过上限时淘汰最久未用的。"""
    now = time.time()
    for key in [k for k, s in _SESSIONS.items()
                if now - s.last_used > cfg.realtime_session_idle_s]:
        _SESSIONS.pop(key).close()
    while len(_SESSIONS) > cfg.realtime_max_sessions:
        oldest = min(_SESSIONS, key=lambda k: _SESSIONS[k].last_used)
        _SESSIONS.pop(oldest).close()


def _get_session(key: str, cfg: qwenapi.QwenConfig,
                 instructions: str) -> RealtimeSession:
    with _SESSION_LOCK:
        _reap_sessions(cfg)
        sess = _SESSIONS.get(key)
        # 模型名或提示词变了就重建，避免旧连接还挂在旧模型/旧规则上
        if sess and (sess.cfg.realtime_model != cfg.realtime_model
                     or sess.instructions != instructions):
            _SESSIONS.pop(key).close()
            sess = None
        if not sess:
            sess = RealtimeSession(cfg, instructions)
            _SESSIONS[key] = sess
        return sess


def close_sessions() -> None:
    """配置变更或服务退出时清空连接池。"""
    with _SESSION_LOCK:
        for sess in _SESSIONS.values():
            sess.close()
        _SESSIONS.clear()


def realtime_ws_check(image_b64: str, prompt: str, system: Optional[str],
                      cfg: Optional[qwenapi.QwenConfig] = None,
                      on_delta: Optional[Callable[[str], None]] = None,
                      session_key: str = "") -> str:
    """官方 Realtime API：默认按 session_key 复用长连接；无 key 时每帧短会话。

    `websocket-client` 是可选依赖，没装时抛 QwenUnavailable 让上层回落 SSE。
    """
    cfg = cfg or qwenapi.load_config()
    instructions = ((system or QWEN_CHECK_SYSTEM) +
                    "\n只依据最新一帧判定，忽略历史对话；只输出判定 JSON。")
    if session_key and cfg.realtime_reuse_session:
        try:
            return _get_session(session_key, cfg, instructions).check(
                image_b64, prompt, on_delta)
        except Exception as exc:
            log.warning("Qwen Realtime 复用会话失败，改用一次性会话：%s", exc)
    sess = RealtimeSession(cfg, instructions)
    try:
        return sess.check(image_b64, prompt, on_delta)
    finally:
        sess.close()


def realtime_check(image_b64: str, prompt: str, system: Optional[str],
                   cfg: Optional[qwenapi.QwenConfig] = None, stream: bool = True,
                   on_delta: Optional[Callable[[str], None]] = None,
                   session_key: str = "") -> str:
    """AI 实时查验的唯一专用入口：按配置选择 WebSocket 或兼容模式 SSE。"""
    cfg = cfg or qwenapi.load_config()
    if cfg.realtime_transport == "realtime_ws":
        return realtime_ws_check(image_b64, prompt, system, cfg, on_delta,
                                 session_key=session_key)
    return realtime_chat(image_b64, prompt, system, cfg, stream, on_delta)


# ---------------------------------------------------------------------------
# AI 推荐查验点专用：qwen3.8-flash
# ---------------------------------------------------------------------------
def recommend_payload(prompt: str, cfg: qwenapi.QwenConfig, stream: bool = False) -> dict:
    """构造 Flash 的推荐请求：结构化 JSON + 关闭混合思考。

    `response_format` 是 Qwen 的 JSON mode（百炼兼容模式支持）；提示词里
    `sciencepal_agent` 已写了「只输出 JSON」，满足 JSON mode 的前置要求。
    `enable_thinking=False` 让 Qwen3 跳过思考段，直接产出那份七键结果，
    否则思考文本会挤掉 record_template 等末尾字段。
    """
    payload: Dict[str, Any] = {
        "model": cfg.recommend_model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": cfg.recommend_max_tokens,
        "temperature": cfg.recommend_temperature,
        "enable_thinking": bool(cfg.recommend_enable_thinking),
        "stream": stream,
    }
    if cfg.recommend_json_mode and not stream:
        # 流式 JSON mode 在部分百炼版本里会返回 400，只给一次性调用开启
        payload["response_format"] = {"type": "json_object"}
    if stream:
        payload["stream_options"] = {"include_usage": True}
    return payload


def recommend_chat(prompt: str, cfg: Optional[qwenapi.QwenConfig] = None,
                   stream: bool = False,
                   on_delta: Optional[Callable[[str], None]] = None) -> str:
    """AI 推荐查验点的唯一专用入口。"""
    cfg = cfg or qwenapi.load_config()
    payload = recommend_payload(prompt, cfg, stream=stream)
    return _chat(payload, cfg, stream, cfg.recommend_timeout, on_delta)
