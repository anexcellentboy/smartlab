"""数字人指导接入（可选）：形象、话术与渲染服务的配置。

学生端接口形态固定（`POST /api/student/sessions/<sid>/digital-guide`），形象来源有两种：
  - `builtin`（默认）：形象由前端内置 SVG 渲染并做口型/表情，话术复用「模型 API」
    的 `/chat/completions`，朗读复用「语音 API」的 TTS / 浏览器朗读。零新增依赖，
    没配任何外部服务也能指导实验。
  - `external`：话术仍由本系统结合实验上下文生成，再交给第三方数字人渲染服务，
    由它返回 `video_url` / `audio_url` / `visemes`。学校已采购数字人平台时
    只需在「系统运维 → 数字人」里填地址，不必改学生端。

配置落在 `data/digital_human_api.json`（页面保存优先，保存即生效，无需重启）；
`api_key` 用 crypto 加密存储，`public()` 只回传「是否已设置」。
"""
from __future__ import annotations

import json
import logging
import os
import threading
from dataclasses import asdict, dataclass
from typing import Optional

from .. import crypto

log = logging.getLogger("lab.digitalhumanapi")

# 页面「测试连接」要马上有结果，探活单独用短超时
PROBE_TIMEOUT = float(os.getenv("LAB_DIGITAL_HUMAN_PROBE_TIMEOUT", "3"))

DEFAULT_RENDER_PATH = "/v1/digital-human/render"
DEFAULT_HEALTH_PATH = "/v1/digital-human/health"

AVATAR_PRESETS = [
    {"id": "teacher", "name": "实验指导教师", "note": "内置形象：白大褂 + 护目镜"},
    {"id": "robot", "name": "实验室机器人", "note": "内置形象：科技感，适合小学段"},
]

PROVIDERS = [
    {"id": "builtin", "name": "内置形象", "note": "话术用模型 API，朗读用语音 API / 浏览器"},
    {"id": "external", "name": "外部数字人服务", "note": "话术由本系统生成，形象与音视频由渲染服务返回"},
]

_lock = threading.RLock()
_cache: dict = {}          # path -> (mtime, config)


def config_path() -> str:
    from .paths import data_dir
    return os.path.join(data_dir(), "digital_human_api.json")


@dataclass
class DigitalHumanConfig:
    enabled: bool = True       # 学生端是否出现数字人指导
    name: str = "小钢炮"        # 与现场 AI 助教同一个人设
    avatar: str = "teacher"    # 内置形象 id（external 时仍作为渲染失败后的兜底）
    provider: str = "builtin"  # builtin / external
    base_url: str = ""         # external 必填；builtin 不使用
    api_key: str = ""          # external 的鉴权密钥（加密落盘）
    avatar_id: str = ""        # external 平台上的形象 id
    render_path: str = DEFAULT_RENDER_PATH
    guide_model: str = ""      # 留空 = 复用「模型 API」的模型名
    proactive: bool = True     # 查验失败 / 危险时自动讲解
    speak: bool = True         # 讲解是否朗读（关掉只剩字幕）
    timeout: float = 20.0      # 话术生成与外部渲染的超时（秒）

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


def _seed_from_env() -> DigitalHumanConfig:
    """首次运行（还没有 json）时，用 .env 里的旧配置作为初始值。"""
    cfg = DigitalHumanConfig()
    cfg.enabled = _truthy(os.getenv("DIGITAL_HUMAN_ENABLED"), True)
    cfg.name = os.getenv("DIGITAL_HUMAN_NAME", "").strip() or cfg.name
    cfg.avatar = os.getenv("DIGITAL_HUMAN_AVATAR", "").strip() or cfg.avatar
    cfg.provider = os.getenv("DIGITAL_HUMAN_PROVIDER", "").strip() or cfg.provider
    cfg.base_url = os.getenv("DIGITAL_HUMAN_BASE_URL", "").strip()
    cfg.avatar_id = os.getenv("DIGITAL_HUMAN_AVATAR_ID", "").strip()
    cfg.guide_model = os.getenv("DIGITAL_HUMAN_GUIDE_MODEL", "").strip()
    cfg.proactive = _truthy(os.getenv("DIGITAL_HUMAN_PROACTIVE"), True)
    cfg.speak = _truthy(os.getenv("DIGITAL_HUMAN_SPEAK"), True)
    try:
        t = float(os.getenv("DIGITAL_HUMAN_TIMEOUT", "") or cfg.timeout)
        if t > 0:
            cfg.timeout = t
    except ValueError:
        pass
    return cfg


def load_config() -> DigitalHumanConfig:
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
        cfg.name = str(raw.get("name") or cfg.name).strip()
        cfg.avatar = str(raw.get("avatar") or cfg.avatar).strip()
        cfg.provider = str(raw.get("provider") or cfg.provider).strip()
        cfg.base_url = str(raw.get("base_url") or "").strip()
        cfg.api_key = crypto.decrypt(str(raw.get("api_key") or "")).strip()
        cfg.avatar_id = str(raw.get("avatar_id") or "").strip()
        cfg.render_path = str(raw.get("render_path") or DEFAULT_RENDER_PATH).strip()
        cfg.guide_model = str(raw.get("guide_model") or "").strip()
        cfg.proactive = _truthy(raw.get("proactive"), True)
        cfg.speak = _truthy(raw.get("speak"), True)
        if raw.get("timeout"):
            cfg.timeout = float(raw["timeout"])
    except Exception as exc:                       # 手改坏了也不能让服务起不来
        log.warning("digital_human_api.json 读取失败（使用环境变量/默认值）：%s", exc)

    with _lock:
        _cache[p] = (mtime, cfg)
    return cfg


def _normalize_external(url: str) -> str:
    """外部服务地址只补协议、去尾斜杠。

    不能复用 modelapi.normalize_base_url：那个函数会给裸地址自动补 `/v1`
    （OpenAI 兼容网关的习惯），而数字人服务的路径由 render_path 自己定义，
    补了就会拼出 `/v1/v1/...` 这种谁也调不通的地址。
    """
    from urllib.parse import urlparse

    raw = (url or "").strip()
    if not raw:
        raise ValueError("接口地址不能为空")
    if " " in raw:
        raise ValueError("接口地址不能包含空格")
    if "://" not in raw:
        raw = "http://" + raw
    u = urlparse(raw)
    if not u.hostname or u.scheme not in ("http", "https"):
        raise ValueError("接口地址格式不正确，例如 http://127.0.0.1:9000")
    return raw.rstrip("/")


def _from_data(data: dict, old: DigitalHumanConfig) -> DigitalHumanConfig:
    cfg = DigitalHumanConfig(
        enabled=_truthy(data.get("enabled"), True),
        name=str(data.get("name") or old.name).strip(),
        avatar=str(data.get("avatar") or old.avatar).strip(),
        provider=str(data.get("provider") or old.provider).strip(),
        base_url="",
        api_key=old.api_key,
        avatar_id=str(data.get("avatar_id") or "").strip(),
        render_path=str(data.get("render_path") or DEFAULT_RENDER_PATH).strip(),
        guide_model=str(data.get("guide_model") or "").strip(),
        proactive=_truthy(data.get("proactive"), True),
        speak=_truthy(data.get("speak"), True),
        timeout=float(data.get("timeout") or old.timeout or 20),
    )
    raw_url = str(data.get("base_url") or "").strip()
    if raw_url:
        cfg.base_url = _normalize_external(raw_url)
    if "api_key" in data and data.get("api_key") not in (None, ""):
        cfg.api_key = str(data["api_key"]).strip()
    if data.get("clear_api_key"):
        cfg.api_key = ""

    if not (1 <= len(cfg.name) <= 24):
        raise ValueError("数字人名称需在 1-24 字之间")
    if cfg.avatar not in [p["id"] for p in AVATAR_PRESETS]:
        raise ValueError("形象预设不存在")
    if cfg.provider not in [p["id"] for p in PROVIDERS]:
        raise ValueError("形象来源只能是 builtin 或 external")
    if not (2 <= cfg.timeout <= 120):
        raise ValueError("超时时间需在 2-120 秒之间")
    if not cfg.render_path.startswith("/"):
        raise ValueError("渲染接口路径需以 / 开头")
    if len(cfg.render_path) > 128 or len(cfg.avatar_id) > 96 or len(cfg.guide_model) > 96:
        raise ValueError("接口路径 / 形象 id / 模型名过长")
    if cfg.provider == "external" and not cfg.base_url:
        raise ValueError("外部数字人服务需要填写接口地址")
    return cfg


def save_config(data: dict) -> DigitalHumanConfig:
    """保存配置：校验 → 原子落盘。`api_key` 缺省语义与 audioapi 一致。"""
    cfg = _from_data(data, load_config())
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
    log.info("digital human 已更新：enabled=%s provider=%s avatar=%s",
             cfg.enabled, cfg.provider, cfg.avatar)
    return cfg


def spec(cfg: Optional[DigitalHumanConfig] = None) -> dict:
    """随 /brief 下发给学生端的能力声明（只含渲染必需字段，不含任何密钥/地址）。"""
    c = cfg or load_config()
    return {
        "enabled": c.enabled,
        "name": c.name,
        "avatar": c.avatar,
        "provider": c.provider,
        "proactive": c.proactive,
        "speak": c.speak,
    }


def status() -> dict:
    """页面用的一份快照（不探测网络，探活在 test_connection 里显式做）。"""
    cfg = load_config()
    if cfg.provider == "external":
        base_url, ready = cfg.base_url, bool(cfg.base_url)
        message = "外部数字人渲染服务" if ready else "未填写外部服务地址，已回落内置形象"
    else:
        from . import modelapi
        base_url = modelapi.load_config().base_url
        ready = bool(base_url)
        message = "内置形象 · 话术复用模型 API" + (
            "" if ready else "（模型 API 未配置，将使用规则兜底话术）")
    return {
        "config": cfg.public(),
        "spec": spec(cfg),
        "provider": cfg.provider,
        "base_url": base_url,
        "ready": ready,
        "message": message,
        "avatar_presets": AVATAR_PRESETS,
        "providers": PROVIDERS,
        "config_path": config_path(),
    }


def test_connection(data: Optional[dict] = None) -> dict:
    """「测试连接」：允许先试尚未保存的配置，同步返回结果。"""
    cfg = _from_data(data, load_config()) if data else load_config()
    if not cfg.enabled:
        return {"ok": True, "state": "disabled", "message": "数字人指导已关闭，学生端不显示该面板"}
    if cfg.provider == "builtin":
        from . import modelapi
        base = modelapi.load_config().base_url
        return {"ok": True, "state": "builtin", "base_url": base,
                "message": ("内置形象可用；话术由模型 API 生成，朗读由语音 API / 浏览器负责"
                            if base else "内置形象可用；模型 API 未配置，将使用规则兜底话术")}

    try:
        import requests
    except Exception as exc:
        return {"ok": False, "state": "unreachable", "base_url": cfg.base_url,
                "message": f"缺少 requests：{exc}"}
    headers = {"Authorization": f"Bearer {cfg.api_key}"} if cfg.api_key else {}
    health = cfg.base_url.rstrip("/") + DEFAULT_HEALTH_PATH
    try:
        r = requests.get(health, headers=headers, timeout=PROBE_TIMEOUT)
    except Exception as exc:
        return {"ok": False, "state": "unreachable", "base_url": cfg.base_url,
                "message": f"连不上 {cfg.base_url}（{type(exc).__name__}），请确认数字人服务已启动"}
    if r.status_code >= 400:
        return {"ok": False, "state": "unreachable", "base_url": cfg.base_url,
                "message": f"健康检查 {DEFAULT_HEALTH_PATH} 返回 HTTP {r.status_code}，请检查地址与 API Key"}
    return {"ok": True, "state": "ready", "base_url": cfg.base_url,
            "message": f"数字人服务可用（{DEFAULT_HEALTH_PATH} HTTP {r.status_code}）"}
