"""音频 API 接入（可选）：识别（ASR）与合成（TTS）走服务端，还是留在浏览器。

为什么要「可选」而不是直接写死一种：
  教室环境差异太大 —— 有 GPU/有外网的机房希望统一识别与音色；隔离网段、老旧平板
  或没装中文语音包的机器上，浏览器自带朗读反而更稳（离线、零依赖、无音频文件）。
  所以把「用不用服务端音频 API」交给管理员在「系统运维」页面决定：
    - 识别模型留空 → 学生端用浏览器识别（不支持时退回打字）；
    - 合成模型留空 → 告警与回答用浏览器朗读；
    - 填了模型名 → 走 OpenAI 兼容的 `/audio/transcriptions`、`/audio/speech`。

配置来源（与 modelapi 一致，页面保存优先，避免「保存成功但状态没变」）：
  1. `data/audio_api.json` —— 管理员页面保存，改完即时生效，无需重启；
  2. 首次运行时用 `ASR_MODEL` / `TTS_MODEL` / `TTS_VOICE` 环境变量做种子；
  3. 空 → 完全使用浏览器能力。

`base_url` / `api_key` 留空时复用模型 API 的地址与密钥：多数网关就是同一个地址、
同一把钥匙，少填两项就少两处出错。只有音频服务单独部署（如本地 faster-whisper
server）时才需要另填。
"""
from __future__ import annotations

import json
import logging
import os
import threading
from dataclasses import asdict, dataclass
from typing import Optional

from .. import crypto

log = logging.getLogger("lab.audioapi")

# 测试连接用：短超时，页面点一下要马上有结果
PROBE_TIMEOUT = float(os.getenv("LAB_AUDIO_API_PROBE_TIMEOUT", "3"))

_lock = threading.RLock()
_cache: dict = {}          # path -> (mtime, config)


def config_path() -> str:
    from .paths import data_dir
    return os.path.join(data_dir(), "audio_api.json")


@dataclass
class AudioAPIConfig:
    enabled: bool = True       # 语音交互总开关（朗读 + 提问）；关掉只剩文字告警
    asr_model: str = ""        # 留空 = 浏览器识别
    tts_model: str = ""        # 留空 = 浏览器朗读
    base_url: str = ""         # 留空 = 复用模型 API 地址
    api_key: str = ""          # 留空 = 复用模型 API 密钥
    asr_language: str = "zh"
    tts_voice: str = "alloy"
    timeout: float = 30.0      # 单次识别/合成超时（秒）

    def as_dict(self) -> dict:
        return asdict(self)

    def public(self) -> dict:
        """给前端看的版本：密钥只回报是否已设置，绝不回传明文。"""
        d = self.as_dict()
        d.pop("api_key", None)
        d["api_key_set"] = bool(self.api_key)
        return d


def _truthy(v, default: bool = True) -> bool:
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def _seed_from_env() -> AudioAPIConfig:
    """首次运行（还没有 json）时，用环境变量里的旧配置作为初始值。"""
    cfg = AudioAPIConfig()
    cfg.asr_model = os.getenv("ASR_MODEL", "").strip()
    cfg.tts_model = os.getenv("TTS_MODEL", "").strip()
    cfg.tts_voice = os.getenv("TTS_VOICE", "").strip() or cfg.tts_voice
    try:
        t = float(os.getenv("AUDIO_TIMEOUT", "") or cfg.timeout)
        if t > 0:
            cfg.timeout = t
    except ValueError:
        pass
    return cfg


def load_config() -> AudioAPIConfig:
    """读配置（带 mtime 缓存）；文件不存在时按环境变量种子返回，不落盘。"""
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
    try:
        with open(p, "r", encoding="utf-8") as fh:
            raw = json.load(fh) or {}
        cfg.enabled = _truthy(raw.get("enabled"), True)
        cfg.asr_model = str(raw.get("asr_model") or "").strip()
        cfg.tts_model = str(raw.get("tts_model") or "").strip()
        cfg.base_url = str(raw.get("base_url") or "").strip()
        cfg.api_key = crypto.decrypt(str(raw.get("api_key") or "")).strip()
        cfg.asr_language = str(raw.get("asr_language") or cfg.asr_language).strip()
        cfg.tts_voice = str(raw.get("tts_voice") or cfg.tts_voice).strip()
        if raw.get("timeout"):
            cfg.timeout = float(raw["timeout"])
    except Exception as exc:                       # 手改坏了也不能让服务起不来
        log.warning("audio_api.json 读取失败（使用环境变量/默认值）：%s", exc)

    with _lock:
        _cache[p] = (mtime, cfg)
    return cfg


def save_config(data: dict) -> AudioAPIConfig:
    """保存配置：校验 → 原子落盘。

    api_key 缺省语义与 modelapi 一致：不带 = 保持原值；传空 = 清空；
    另外 `clear_api_key=true` 也等于清空（页面上的「清除」按钮）。
    """
    from .modelapi import normalize_base_url

    old = load_config()
    cfg = AudioAPIConfig(
        enabled=_truthy(data.get("enabled"), True),
        asr_model=str(data.get("asr_model") or "").strip(),
        tts_model=str(data.get("tts_model") or "").strip(),
        base_url="",
        api_key=old.api_key,
        asr_language=str(data.get("asr_language") or old.asr_language or "zh").strip(),
        tts_voice=str(data.get("tts_voice") or old.tts_voice or "alloy").strip(),
        timeout=float(data.get("timeout") or old.timeout or 30),
    )
    raw_url = str(data.get("base_url") or "").strip()
    if raw_url:
        cfg.base_url = normalize_base_url(raw_url)
    if "api_key" in data and data.get("api_key") not in (None, ""):
        cfg.api_key = str(data["api_key"]).strip()
    if data.get("clear_api_key"):
        cfg.api_key = ""

    if not (1 <= cfg.timeout <= 300):
        raise ValueError("超时时间需在 1-300 秒之间")
    if len(cfg.asr_language) > 16 or len(cfg.tts_voice) > 64:
        raise ValueError("识别语言 / 音色名称过长")
    if cfg.enabled and not (cfg.asr_model or cfg.tts_model):
        # 允许保存：等于「开启语音交互，但全部用浏览器能力」，这是默认形态
        pass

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
    log.info("audio api 已更新：enabled=%s asr=%s tts=%s base=%s",
             cfg.enabled, cfg.asr_model or "(browser)",
             cfg.tts_model or "(browser)", cfg.base_url or "(model api)")
    return cfg


def asr_mode(cfg: Optional[AudioAPIConfig] = None) -> str:
    """`server` / `browser` / `off` —— 前端据此决定麦克风走哪条路。"""
    cfg = cfg or load_config()
    if not cfg.enabled:
        return "off"
    return "server" if cfg.asr_model else "browser"


def tts_mode(cfg: Optional[AudioAPIConfig] = None) -> str:
    """`server` / `browser` / `none` —— `none` 表示语音交互整体关闭。"""
    cfg = cfg or load_config()
    if not cfg.enabled:
        return "none"
    return "server" if cfg.tts_model else "browser"


def resolve(cfg: Optional[AudioAPIConfig] = None) -> dict:
    """实际请求要用的地址 / 密钥 / 超时：自填优先，否则复用模型 API。"""
    cfg = cfg or load_config()
    if cfg.base_url:
        return {"base_url": cfg.base_url, "api_key": cfg.api_key,
                "timeout": cfg.timeout, "reused": False}
    from . import modelapi
    m = modelapi.load_config()
    return {"base_url": m.base_url, "api_key": cfg.api_key or m.api_key,
            "timeout": cfg.timeout, "reused": True}


def status() -> dict:
    """页面用的一份快照（不探测网络，探活在 test_connection 里显式做）。"""
    cfg = load_config()
    eff = resolve(cfg)
    return {
        "config": cfg.public(),
        "asr_mode": asr_mode(cfg),
        "tts_mode": tts_mode(cfg),
        "base_url": eff["base_url"],
        "using_model_api": eff["reused"],
        "api_key_set": bool(eff["api_key"]),
    }


def _probe_models(base_url: str, api_key: str, timeout: float) -> dict:
    try:
        import requests
    except Exception as exc:                        # 缺依赖时也要说清原因
        return {"state": "unreachable", "models": [], "message": f"缺少 requests：{exc}"}
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        r = requests.get(f"{base_url}/models", headers=headers, timeout=timeout)
    except Exception as exc:
        return {"state": "unreachable", "models": [],
                "message": f"连不上 {base_url}（{type(exc).__name__}），请确认音频服务已启动"}
    if r.status_code >= 400:
        return {"state": "unreachable", "models": [],
                "message": f"接口返回 HTTP {r.status_code}，请检查地址与 API Key"}
    try:
        models = [str(m.get("id")) for m in (r.json().get("data") or []) if m.get("id")]
    except Exception:
        models = []
    return {"state": "ready", "models": models,
            "message": "接口可用" + (f"，已发现 {len(models)} 个模型" if models else "")}


def _probe_tts(cfg: AudioAPIConfig, base_url: str, api_key: str) -> dict:
    """有合成模型时真发一句「测试」：只看能否拿到音频字节。

    这一步会消耗一次极小的合成额度，但比让管理员回教室听一次「没声音」划算。
    """
    if not cfg.tts_model:
        return {"ok": None, "message": "未配置合成模型，使用浏览器朗读"}
    try:
        import requests
    except Exception as exc:
        return {"ok": False, "message": f"缺少 requests：{exc}"}
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    body = {"model": cfg.tts_model, "input": "语音测试",
            "voice": cfg.tts_voice or "alloy", "response_format": "mp3"}
    try:
        r = requests.post(f"{base_url}/audio/speech", headers=headers, json=body, timeout=20)
    except Exception as exc:
        return {"ok": False, "message": f"合成失败：{type(exc).__name__}"}
    if r.status_code >= 400:
        return {"ok": False, "message": f"合成接口 HTTP {r.status_code}：{r.text[:160]}"}
    if not r.content:
        return {"ok": False, "message": "合成接口返回空音频"}
    return {"ok": True, "message": f"合成可用（{len(r.content)} 字节）"}


def test_connection(data: Optional[dict] = None) -> dict:
    """「测试连接」：允许先试尚未保存的配置，同步返回结果。"""
    from .modelapi import normalize_base_url

    if data:
        cfg = AudioAPIConfig(
            enabled=_truthy(data.get("enabled"), True),
            asr_model=str(data.get("asr_model") or "").strip(),
            tts_model=str(data.get("tts_model") or "").strip(),
            base_url="",
            api_key=str(data.get("api_key") or load_config().api_key),
            asr_language=str(data.get("asr_language") or "zh"),
            tts_voice=str(data.get("tts_voice") or "alloy"),
            timeout=float(data.get("timeout") or load_config().timeout or 30),
        )
        raw_url = str(data.get("base_url") or "").strip()
        if raw_url:
            cfg.base_url = normalize_base_url(raw_url)
    else:
        cfg = load_config()

    eff = resolve(cfg)
    if not cfg.enabled:
        return {"ok": True, "state": "disabled", "base_url": eff["base_url"],
                "asr_mode": "off", "tts_mode": "none",
                "message": "语音交互已关闭，学生端只显示文字告警"}
    if not (cfg.asr_model or cfg.tts_model):
        return {"ok": True, "state": "browser", "base_url": "",
                "asr_mode": "browser", "tts_mode": "browser",
                "message": "未填写音频模型：将使用浏览器识别与浏览器朗读（无需服务端音频服务）"}

    probe = _probe_models(eff["base_url"], eff["api_key"], PROBE_TIMEOUT) if eff["base_url"] else {
        "state": "unreachable", "models": [], "message": "模型 API 地址为空，无法测试"}
    tts = _probe_tts(cfg, eff["base_url"], eff["api_key"]) if probe["state"] == "ready" else {
        "ok": None, "message": "接口不可用，跳过合成测试"}
    ok = probe["state"] == "ready" and tts.get("ok") is not False
    msg = probe["message"]
    if cfg.tts_model:
        msg += "；" + str(tts.get("message") or "")
    return {"ok": ok, "state": probe["state"], "base_url": eff["base_url"],
            "models": probe.get("models") or [], "message": msg,
            "tts": tts, "asr_mode": asr_mode(cfg), "tts_mode": tts_mode(cfg)}
