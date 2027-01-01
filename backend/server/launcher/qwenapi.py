"""Qwen 专用模型接入配置：实时查验与推荐查验点各用各的模型。

为什么要单独一层：`model_api.json` 是「通用 OpenAI 兼容接口」，被实时判定、
问 AI、复盘、记录表识别共用；而 `sciencepal_api.json` 的 `local` 分支还会把
地址反向写回 `model_api.json`。如果直接把 Qwen 模型名写进那份共用配置，
改「AI 推荐查验点」就会连带把「AI 实时查验」的模型换掉，反之亦然。

所以这里用 `data/qwen_api.json` 把两条链路彻底分开：
  - realtime_*  → 只服务 AI 实时查验，默认 qwen3.8-omni-flash-realtime
  - recommend_* → 只服务 AI 推荐查验点，默认 qwen3.8-flash
两者共用同一把百炼 API Key 与同一个 OpenAI 兼容地址，但模型名、超时、
传输方式、请求参数互不干扰；任何一条没配好都只回落自己原来的链路，
不会把另一条拖下水。

配置来源（优先级从高到低）：
  1. data/qwen_api.json —— 管理员在「系统运维 → Qwen 专用模型」保存，改完即时生效
  2. 首次运行（还没有 json）时用 QWEN_* 环境变量做种子
  3. 内置默认值（模型名固定，但 Key 为空 = 不启用，老部署行为完全不变）

`enabled=True` 但没有 API Key 时视为未启用：这样内置两款模型名可以直接摆在页面上，
填完 Key 就生效，又不会让还没接百炼的部署突然把所有推理切到云端。
"""
from __future__ import annotations

import copy
import json
import logging
import os
import threading
from dataclasses import asdict, dataclass
from typing import Optional

from .. import crypto
from . import modelapi

log = logging.getLogger("lab.qwenapi")

# 两个功能各自的专用模型：名字写死在默认值里，页面上仍可改成同系列其它版本
REALTIME_MODEL = "qwen3.8-omni-flash-realtime"
RECOMMEND_MODEL = "qwen3.8-flash"

# 百炼 OpenAI 兼容地址；Realtime WebSocket 是原生端点，不走 /v1
DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_WS_URL = "wss://dashscope.aliyuncs.com/api-ws/v1/realtime"

# 实时查验的两种传输（第一项是默认）：
#   realtime_ws —— 官方 Realtime API 的 WebSocket 长会话，按「课堂+学生」复用连接（默认）
#   chat_stream —— 兼容模式的 /chat/completions SSE，一帧一次请求（回落用）
TRANSPORTS = ("realtime_ws", "chat_stream")

PROBE_TIMEOUT = float(os.getenv("LAB_QWEN_PROBE_TIMEOUT", "4"))


def config_path() -> str:
    from .paths import data_dir
    return os.path.join(data_dir(), "qwen_api.json")


def transports() -> list[dict]:
    return [
        {"id": "realtime_ws", "name": "Realtime API · WebSocket（默认）",
         "note": "官方 wss 实时会话，按课堂+学生复用长连接；需要安装 websocket-client，缺依赖时回落 SSE"},
        {"id": "chat_stream", "name": "兼容模式 · SSE 流式",
         "note": "走 /chat/completions，一帧一次请求；与现有推理队列、增量推送完全兼容"},
    ]


@dataclass
class QwenConfig:
    enabled: bool = True
    base_url: str = DEFAULT_BASE_URL
    api_key: str = ""

    # ---- AI 实时查验专用（默认模型 + Realtime 部署）----
    realtime_model: str = REALTIME_MODEL
    realtime_transport: str = "realtime_ws"
    realtime_ws_url: str = DEFAULT_WS_URL
    realtime_timeout: float = 20.0
    realtime_max_tokens: int = 600
    realtime_temperature: float = 0.1
    # Realtime 长连接按「课堂+学生」复用：一节课只握一次手，后续帧直接追加。
    # 复用关掉时退回每帧一个短会话，便于和旧行为做 A/B 对比。
    realtime_reuse_session: bool = True
    realtime_session_idle_s: float = 90.0
    realtime_max_sessions: int = 40
    realtime_turn_timeout: float = 12.0
    # 采集侧参数：由查验链路统一下发，保证帧大小与 Qwen 的时延/成本匹配
    realtime_frame_interval_ms: int = 1500
    realtime_jpeg_quality: float = 0.6
    realtime_max_frame_edge: int = 448
    # Qwen3 偶尔带 <think>…</think> 或 markdown 代码块，解析前先剥掉
    realtime_strip_thinking: bool = True

    # ---- AI 推荐查验点专用 ----
    recommend_model: str = RECOMMEND_MODEL
    recommend_timeout: float = 90.0
    recommend_max_tokens: int = 2600
    recommend_temperature: float = 0.3
    # Qwen3 系列的混合思考：推荐要的是一份结构化 JSON，思考过程只会挤占输出
    recommend_enable_thinking: bool = False
    recommend_json_mode: bool = True

    def as_dict(self) -> dict:
        return asdict(self)

    def public(self) -> dict:
        """给前端看的版本：密钥只回报「是否已设置」，绝不回传明文。"""
        d = self.as_dict()
        d.pop("api_key", None)
        d["api_key_set"] = bool(self.api_key)
        return d


_lock = threading.RLock()
_cache: dict = {}          # path -> (mtime, config)


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _bool_env(name: str, default: bool) -> bool:
    raw = _env(name).lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _float_env(name: str, default: float) -> float:
    try:
        v = float(_env(name) or default)
        return v if v > 0 else default
    except (TypeError, ValueError):
        return default


def _int_env(name: str, default: int) -> int:
    try:
        v = int(_env(name) or default)
        return v if v > 0 else default
    except (TypeError, ValueError):
        return default


def _seed_from_env() -> QwenConfig:
    """首次运行的种子：老部署只加几个 QWEN_* 就能启用，不用先点页面。"""
    cfg = QwenConfig()
    try:
        cfg.base_url = modelapi.normalize_base_url(_env("QWEN_BASE_URL", DEFAULT_BASE_URL))
    except ValueError:
        pass
    cfg.api_key = _env("QWEN_API_KEY")
    cfg.enabled = _bool_env("QWEN_ENABLED", True)

    cfg.realtime_model = _env("QWEN_REALTIME_MODEL", REALTIME_MODEL)
    transport = _env("QWEN_REALTIME_TRANSPORT", cfg.realtime_transport)
    cfg.realtime_transport = transport if transport in TRANSPORTS else cfg.realtime_transport
    cfg.realtime_ws_url = _env("QWEN_REALTIME_WS_URL", DEFAULT_WS_URL)
    cfg.realtime_timeout = _float_env("QWEN_REALTIME_TIMEOUT", cfg.realtime_timeout)
    cfg.realtime_max_tokens = _int_env("QWEN_REALTIME_MAX_TOKENS", cfg.realtime_max_tokens)
    cfg.realtime_temperature = _float_env("QWEN_REALTIME_TEMPERATURE", cfg.realtime_temperature)
    cfg.realtime_reuse_session = _bool_env("QWEN_REALTIME_REUSE_SESSION", True)
    cfg.realtime_strip_thinking = _bool_env("QWEN_REALTIME_STRIP_THINKING", True)
    cfg.realtime_session_idle_s = _float_env("QWEN_REALTIME_SESSION_IDLE_S",
                                             cfg.realtime_session_idle_s)
    cfg.realtime_max_sessions = _int_env("QWEN_REALTIME_MAX_SESSIONS",
                                         cfg.realtime_max_sessions)
    cfg.realtime_turn_timeout = _float_env("QWEN_REALTIME_TURN_TIMEOUT",
                                           cfg.realtime_turn_timeout)
    cfg.realtime_frame_interval_ms = _int_env("QWEN_REALTIME_FRAME_INTERVAL_MS",
                                              cfg.realtime_frame_interval_ms)
    cfg.realtime_jpeg_quality = _float_env("QWEN_REALTIME_JPEG_QUALITY",
                                           cfg.realtime_jpeg_quality)
    cfg.realtime_max_frame_edge = _int_env("QWEN_REALTIME_MAX_FRAME_EDGE",
                                           cfg.realtime_max_frame_edge)

    cfg.recommend_model = _env("QWEN_RECOMMEND_MODEL", RECOMMEND_MODEL)
    cfg.recommend_timeout = _float_env("QWEN_RECOMMEND_TIMEOUT", cfg.recommend_timeout)
    cfg.recommend_max_tokens = _int_env("QWEN_RECOMMEND_MAX_TOKENS", cfg.recommend_max_tokens)
    cfg.recommend_temperature = _float_env("QWEN_RECOMMEND_TEMPERATURE", cfg.recommend_temperature)
    cfg.recommend_enable_thinking = _bool_env("QWEN_RECOMMEND_ENABLE_THINKING", False)
    cfg.recommend_json_mode = _bool_env("QWEN_RECOMMEND_JSON_MODE", True)
    return cfg


def load_config() -> QwenConfig:
    """读配置（带 mtime 缓存）。文件不存在时按环境变量种子返回，不落盘。"""
    p = config_path()
    try:
        mtime = os.path.getmtime(p)
    except OSError:
        return _seed_from_env()

    with _lock:
        hit = _cache.get(p)
        if hit and hit[0] == mtime:
            return hit[1]

    cfg = _seed_from_env()
    bool_fields = ("enabled", "recommend_enable_thinking", "recommend_json_mode",
                   "realtime_reuse_session", "realtime_strip_thinking")
    float_fields = ("realtime_timeout", "realtime_temperature", "recommend_timeout",
                    "recommend_temperature", "realtime_session_idle_s",
                    "realtime_turn_timeout", "realtime_jpeg_quality")
    int_fields = ("realtime_max_tokens", "recommend_max_tokens",
                  "realtime_max_sessions", "realtime_frame_interval_ms",
                  "realtime_max_frame_edge")
    try:
        with open(p, "r", encoding="utf-8") as fh:
            raw = json.load(fh) or {}
        if raw.get("base_url"):
            cfg.base_url = modelapi.normalize_base_url(str(raw["base_url"]))
        # 落盘时是密文；历史文件里的明文也能读（decrypt 对无前缀值原样返回）
        cfg.api_key = crypto.decrypt(str(raw.get("api_key") or "")).strip()
        for name in bool_fields:
            if name in raw:
                setattr(cfg, name, bool(raw[name]))
        for name in float_fields:
            if raw.get(name):
                setattr(cfg, name, float(raw[name]))
        for name in int_fields:
            if raw.get(name):
                setattr(cfg, name, int(raw[name]))
        for name in ("realtime_model", "realtime_transport", "realtime_ws_url",
                     "recommend_model"):
            if raw.get(name):
                setattr(cfg, name, str(raw[name]).strip())
        if cfg.realtime_transport not in TRANSPORTS:
            cfg.realtime_transport = TRANSPORTS[0]
    except Exception as exc:                       # 手改坏了也不能让服务起不来
        log.warning("qwen_api.json 读取失败（使用环境变量/默认值）：%s", exc)

    with _lock:
        _cache[p] = (mtime, cfg)
    return cfg


def realtime_ready(cfg: Optional[QwenConfig] = None) -> bool:
    """AI 实时查验的 Qwen 专用链路是否可用（只看实时段，不看通用模型 API）。"""
    cfg = cfg or load_config()
    return bool(cfg.enabled and cfg.api_key and cfg.realtime_model and cfg.base_url)


def recommend_ready(cfg: Optional[QwenConfig] = None) -> bool:
    """AI 推荐查验点的 Qwen 专用链路是否可用（只看推荐段）。"""
    cfg = cfg or load_config()
    return bool(cfg.enabled and cfg.api_key and cfg.recommend_model and cfg.base_url)


def save_config(data: dict) -> QwenConfig:
    """保存配置：校验 → 原子落盘 → 清缓存（下次调用即生效）。

    `api_key` 缺省语义与其它接入配置一致：不带字段 = 保持原值；
    显式传空字符串不清空（避免误触），要清空请传 `clear_api_key=true`。
    """
    old = load_config()
    cfg = QwenConfig(
        enabled=bool(data.get("enabled", old.enabled)),
        base_url=modelapi.normalize_base_url(str(data.get("base_url") or old.base_url)),
        api_key=old.api_key,
        realtime_model=str(data.get("realtime_model") or old.realtime_model).strip(),
        realtime_transport=str(data.get("realtime_transport") or old.realtime_transport).strip(),
        realtime_ws_url=str(data.get("realtime_ws_url") or old.realtime_ws_url).strip(),
        realtime_timeout=float(data.get("realtime_timeout") or old.realtime_timeout),
        realtime_max_tokens=int(data.get("realtime_max_tokens") or old.realtime_max_tokens),
        realtime_temperature=float(data.get("realtime_temperature") or old.realtime_temperature),
        realtime_reuse_session=bool(data.get("realtime_reuse_session",
                                             old.realtime_reuse_session)),
        realtime_strip_thinking=bool(data.get("realtime_strip_thinking",
                                              old.realtime_strip_thinking)),
        realtime_session_idle_s=float(data.get("realtime_session_idle_s")
                                      or old.realtime_session_idle_s),
        realtime_max_sessions=int(data.get("realtime_max_sessions")
                                  or old.realtime_max_sessions),
        realtime_turn_timeout=float(data.get("realtime_turn_timeout")
                                    or old.realtime_turn_timeout),
        realtime_frame_interval_ms=int(data.get("realtime_frame_interval_ms")
                                       or old.realtime_frame_interval_ms),
        realtime_jpeg_quality=float(data.get("realtime_jpeg_quality")
                                    or old.realtime_jpeg_quality),
        realtime_max_frame_edge=int(data.get("realtime_max_frame_edge")
                                    or old.realtime_max_frame_edge),
        recommend_model=str(data.get("recommend_model") or old.recommend_model).strip(),
        recommend_timeout=float(data.get("recommend_timeout") or old.recommend_timeout),
        recommend_max_tokens=int(data.get("recommend_max_tokens") or old.recommend_max_tokens),
        recommend_temperature=float(data.get("recommend_temperature") or old.recommend_temperature),
        recommend_enable_thinking=bool(data.get("recommend_enable_thinking",
                                               old.recommend_enable_thinking)),
        recommend_json_mode=bool(data.get("recommend_json_mode", old.recommend_json_mode)),
    )
    if "api_key" in data and data.get("api_key") not in (None, ""):
        cfg.api_key = str(data["api_key"]).strip()
    if data.get("clear_api_key"):
        cfg.api_key = ""

    if cfg.realtime_transport not in TRANSPORTS:
        raise ValueError("实时查验的传输方式只能是 chat_stream 或 realtime_ws")
    if not cfg.realtime_model or len(cfg.realtime_model) > 200:
        raise ValueError("请填写实时查验的专用模型名")
    if not cfg.recommend_model or len(cfg.recommend_model) > 200:
        raise ValueError("请填写推荐查验点的专用模型名")
    if len(cfg.api_key) > 4096:
        raise ValueError("API Key 过长")
    for name, value in (("实时查验超时", cfg.realtime_timeout),
                        ("推荐超时", cfg.recommend_timeout)):
        if not 1 <= value <= 600:
            raise ValueError(f"{name}需在 1-600 秒之间")
    for name, value in (("实时查验 max_tokens", cfg.realtime_max_tokens),
                        ("推荐 max_tokens", cfg.recommend_max_tokens)):
        if not 1 <= value <= 32768:
            raise ValueError(f"{name}需在 1-32768 之间")
    if not cfg.realtime_ws_url.startswith(("ws://", "wss://")):
        raise ValueError("Realtime WebSocket 地址需以 ws:// 或 wss:// 开头")
    if not 100 <= cfg.realtime_frame_interval_ms <= 10000:
        raise ValueError("抽帧间隔需在 100-10000 毫秒之间")
    if not 0.1 <= cfg.realtime_jpeg_quality <= 1.0:
        raise ValueError("JPEG 质量需在 0.1-1.0 之间")
    if not 128 <= cfg.realtime_max_frame_edge <= 1920:
        raise ValueError("画面长边需在 128-1920 像素之间")
    if not 5 <= cfg.realtime_session_idle_s <= 600:
        raise ValueError("会话空闲回收需在 5-600 秒之间")
    if not 1 <= cfg.realtime_max_sessions <= 200:
        raise ValueError("最大会话数需在 1-200 之间")
    if not 1 <= cfg.realtime_turn_timeout <= 120:
        raise ValueError("单轮判定超时需在 1-120 秒之间")

    p = config_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    raw = cfg.as_dict()
    raw["api_key"] = crypto.encrypt(cfg.api_key) if cfg.api_key else ""
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(raw, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, p)                              # 原子写：断电不留半个 JSON
    with _lock:
        _cache[p] = (os.path.getmtime(p), cfg)
    log.info("Qwen 专用模型已更新：realtime=%s(%s) recommend=%s",
             cfg.realtime_model, cfg.realtime_transport, cfg.recommend_model)
    return cfg


def status() -> dict:
    """页面用的一份快照：两条链路各自的生效状态分开显示，互不掩盖。"""
    cfg = load_config()
    rt = realtime_ready(cfg)
    rc = recommend_ready(cfg)
    if not cfg.api_key:
        note = "尚未填写百炼 API Key：实时查验与推荐仍走原有链路"
    elif not cfg.enabled:
        note = "专用适配已关闭：实时查验与推荐仍走原有链路"
    else:
        note = ("实时查验走 %s，推荐查验点走 %s" %
                (cfg.realtime_model, cfg.recommend_model))
    return {
        "config": cfg.public(),
        "transports": transports(),
        "realtime_ready": rt,
        "recommend_ready": rc,
        "realtime_model": cfg.realtime_model,
        "recommend_model": cfg.recommend_model,
        # 内置默认项：页面「恢复默认」按钮与部署文档都读这一份，避免各处手写模型名
        "defaults": {
            "realtime_model": REALTIME_MODEL,
            "recommend_model": RECOMMEND_MODEL,
            "base_url": DEFAULT_BASE_URL,
            "realtime_ws_url": DEFAULT_WS_URL,
            "realtime_transport": TRANSPORTS[0],
            "realtime_frame_interval_ms": QwenConfig().realtime_frame_interval_ms,
            "realtime_jpeg_quality": QwenConfig().realtime_jpeg_quality,
            "realtime_max_frame_edge": QwenConfig().realtime_max_frame_edge,
        },
        "message": note,
        "config_path": config_path(),
    }


def _build_from_data(data: dict, old: QwenConfig) -> QwenConfig:
    """「测试连接」用的临时配置：不落盘，也不改缓存。"""
    cfg = copy.deepcopy(old)
    cfg.enabled = bool(data.get("enabled", cfg.enabled))
    cfg.base_url = modelapi.normalize_base_url(str(data.get("base_url") or cfg.base_url))
    if data.get("api_key"):
        cfg.api_key = str(data["api_key"]).strip()
    if data.get("realtime_model"):
        cfg.realtime_model = str(data["realtime_model"]).strip()
    if data.get("recommend_model"):
        cfg.recommend_model = str(data["recommend_model"]).strip()
    if data.get("realtime_transport"):
        cfg.realtime_transport = str(data["realtime_transport"]).strip()
    return cfg


def test_connection(data: Optional[dict] = None) -> dict:
    """「测试连接」：探测 `/models`，并分别报告两条链路是否具备启用条件。

    WebSocket 传输额外检查 `websocket-client` 是否装好：没装时明确告诉管理员，
    避免页面上显示「已连接」但真正验帧时才失败。
    """
    old = load_config()
    cfg = _build_from_data(data or {}, old)
    out = {"ok": False, "state": "unconfigured", "base_url": cfg.base_url,
           "latency_ms": 0, "message": "", "models": [],
           "realtime_ready": False, "recommend_ready": False, "ws_dependency": None}
    if not cfg.api_key:
        out["message"] = "请先填写百炼 API Key"
        return out
    import time
    t0 = time.perf_counter()
    try:
        probe = modelapi.probe(
            modelapi.ModelAPIConfig(base_url=cfg.base_url, model="",
                                    api_key=cfg.api_key, timeout=cfg.recommend_timeout),
            timeout=PROBE_TIMEOUT,
        )
    except Exception as exc:
        out.update(state="unreachable", message=f"探活失败：{exc}")
        return out
    out["latency_ms"] = int((time.perf_counter() - t0) * 1000)
    out["models"] = probe.get("models") or []
    out["state"] = str(probe.get("state") or "unreachable")
    out["ok"] = out["state"] == "ready"
    out["message"] = probe.get("message") or ""

    ws_ok = True
    if cfg.realtime_transport == "realtime_ws":
        try:
            import websocket  # noqa: F401
        except Exception:
            ws_ok = False
        out["ws_dependency"] = ws_ok
        if not ws_ok:
            out["message"] = (out["message"] +
                              "；缺少 websocket-client，实时查验会自动回落到 SSE 流式").strip("；")

    out["realtime_ready"] = realtime_ready(cfg) and (ws_ok or cfg.realtime_transport != "realtime_ws")
    out["recommend_ready"] = recommend_ready(cfg)
    return out
