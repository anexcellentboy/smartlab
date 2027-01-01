"""模型 API 接入配置与探活（本地部署或云端都可以）。

形态变更：本系统不再自己拉起推理引擎子进程（旧的 engine.py 已移除），
而是「接入一个已经在跑的 OpenAI 兼容服务」——本机的 Ollama / LM Studio /
llama.cpp server，或云端的 OpenAI / 阿里云百炼 / 智谱 / 任意自建网关，都只是
一个地址 + 模型名 +（可选）密钥，代码里不含任何厂商判断。

配置来源（优先级从高到低）：
  1. data/model_api.json  —— 管理员在「系统运维」页面图形化填写，保存即生效
  2. 首次运行（还没有 json）时用 VISION_* 环境变量 / data/.env 里的值做种子
  3. 内置默认值
之所以「文件优先于环境变量」：页面保存的值如果被 .env 里的旧值盖掉，
用户会看到「保存成功但状态没变」，这是最难排查的一类问题。

已保存的配置会同步写回 os.environ（VISION_BASE_URL / VISION_MODEL / VISION_API_KEY /
VISION_TIMEOUT），这样任何仍用 os.getenv 读这三项的老代码都能看到最新值。

探活策略：
  /v1/models 是最轻量的可用性证明，顺便能拿到模型列表给页面做下拉选择。
  status() 默认**不阻塞**：返回上一次结果，过期后起后台线程刷新
  （页面每 3 秒轮询一次，若每次都同步等 2 秒超时，整个面板会被拖住）。
  需要确定性结果的地方（「测试连接」接口）显式走 test_connection()。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass, asdict
from typing import Optional
from urllib.parse import urlparse, urlunparse

from .. import crypto

log = logging.getLogger("lab.modelapi")

# 默认值只做一个「本机 Ollama」的起点；换成云端的地址在页面上改即可。
DEFAULT_BASE_URL = "http://127.0.0.1:11434/v1"
PROBE_TIMEOUT = float(os.getenv("LAB_MODEL_API_PROBE_TIMEOUT", "2"))
PROBE_TTL = float(os.getenv("LAB_MODEL_API_PROBE_TTL", "10"))

# 页面上的「一键填入」预设：只提供地址与是否要密钥，不做厂商适配代码。
# 本地与云端同列，因为对系统来说它们只是不同的 base_url。
PRESETS: list[dict] = [
    {
        "name": "通义千问 Qwen（默认）",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "needs_key": True,
        "model": "qwen3.8-omni-flash-realtime",
        "note": "默认项：AI 实时查验用 qwen3.8-omni-flash-realtime（Realtime 部署），"
                "AI 推荐查验点用 qwen3.8-flash；百炼控制台申请 API Key",
    },
    {"name": "Ollama（本机）", "base_url": "http://127.0.0.1:11434/v1", "needs_key": False},
    {"name": "LM Studio（本机）", "base_url": "http://127.0.0.1:1234/v1", "needs_key": False},
    {"name": "llama.cpp server（本机）", "base_url": "http://127.0.0.1:8080/v1", "needs_key": False},
    {
        "name": "DeepSeek",
        "base_url": "https://api.deepseek.com/v1",
        "needs_key": True,
        "model": "deepseek-chat",
        "note": "平台申请 API Key；模型名填 deepseek-chat（推理增强用 deepseek-reasoner）",
    },
    {"name": "OpenAI", "base_url": "https://api.openai.com/v1", "needs_key": True},
    {"name": "智谱 GLM", "base_url": "https://open.bigmodel.cn/api/paas/v4", "needs_key": True},
]


def presets() -> list[dict]:
    return [dict(p) for p in PRESETS]


def config_path() -> str:
    from .paths import data_dir
    return os.path.join(data_dir(), "model_api.json")


@dataclass
class ModelAPIConfig:
    base_url: str = DEFAULT_BASE_URL
    model: str = ""            # 留空 = 用接口上报的第一个模型
    api_key: str = ""          # 本机服务多数不需要；云端/网关基本都要
    timeout: float = 60.0      # 单次推理超时（秒）

    def as_dict(self) -> dict:
        return asdict(self)

    def public(self) -> dict:
        """给前端看的版本：密钥只回报「是否已设置」，绝不回传明文。"""
        d = self.as_dict()
        d.pop("api_key", None)
        d["api_key_set"] = bool(self.api_key)
        return d


def normalize_base_url(url: str) -> str:
    """把用户随手输入的地址规整成 `http(s)://host:port/v1`。

    页面上老师大概率只填 `127.0.0.1:11434`，所以补协议、补 /v1，去掉尾部斜杠。
    不合法（含空格、无法解析）时抛 ValueError，由接口层回 400。
    """
    raw = (url or "").strip()
    if not raw:
        raise ValueError("接口地址不能为空")
    if " " in raw:
        raise ValueError("接口地址不能包含空格")
    if "://" in raw:
        # 写了协议就必须是 http(s)：否则 ftp://x 会被补成 http://ftp://x 并「看起来合法」
        if raw.split("://", 1)[0].lower() not in ("http", "https"):
            raise ValueError("只支持 http 或 https 地址")
    else:
        raw = "http://" + raw
    u = urlparse(raw)
    if not u.hostname or (u.scheme not in ("http", "https")):
        raise ValueError("接口地址格式不正确，例如 http://127.0.0.1:11434/v1")
    path = (u.path or "").rstrip("/")
    if not path:
        path = "/v1"
    return urlunparse((u.scheme, u.netloc, path, "", "", ""))


def _seed_from_env() -> ModelAPIConfig:
    """首次运行（没有配置文件）时，用 .env / 环境变量里的旧配置作为初始值。"""
    cfg = ModelAPIConfig()
    env_url = os.getenv("VISION_BASE_URL", "").strip()
    if env_url:
        try:
            cfg.base_url = normalize_base_url(env_url)
        except ValueError:
            pass
    cfg.model = os.getenv("VISION_MODEL", "").strip()
    cfg.api_key = os.getenv("VISION_API_KEY", "").strip()
    try:
        t = float(os.getenv("VISION_TIMEOUT", "") or cfg.timeout)
        if t > 0:
            cfg.timeout = t
    except ValueError:
        pass
    return cfg


_lock = threading.RLock()
_cache: dict = {}          # path -> (mtime, config)
_probe: dict = {"state": "unknown", "base_url": "", "models": [], "message": "",
                "latency_ms": 0, "checked_at": 0.0}
_probing = False


def load_config() -> ModelAPIConfig:
    """读配置（带 mtime 缓存）。文件不存在时按环境变量种子返回，不落盘。

    不在这里写文件：读写分离，避免「只是查看一下状态」就在用户数据目录里
    凭空生成一份和自己 .env 不一致的配置。
    """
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
        if raw.get("base_url"):
            cfg.base_url = normalize_base_url(str(raw["base_url"]))
        cfg.model = str(raw.get("model") or "")
        # 落盘时是密文；历史文件里的明文也能读（decrypt 对无前缀值原样返回）
        cfg.api_key = crypto.decrypt(str(raw.get("api_key") or ""))
        if raw.get("timeout"):
            cfg.timeout = float(raw["timeout"])
    except Exception as exc:                       # 手改坏了也不能让服务起不来
        log.warning("model_api.json 读取失败（使用环境变量/默认值）：%s", exc)
    with _lock:
        _cache[p] = (mtime, cfg)
    _apply_env(cfg)
    return cfg


def save_config(data: dict) -> ModelAPIConfig:
    """保存配置：校验 → 原子落盘 → 同步环境变量 → 立即重新探活。

    api_key 缺省语义：请求里不带 api_key 字段 = 保持原值；
    显式传空字符串 = 清空；传 clear_api_key=true 也等于清空。
    """
    old = load_config()
    cfg = ModelAPIConfig(
        base_url=normalize_base_url(str(data.get("base_url", ""))),
        model=str(data.get("model") or "").strip(),
        api_key=old.api_key,
        timeout=float(data.get("timeout") or old.timeout or 60),
    )
    if "api_key" in data and data.get("api_key") not in (None, ""):
        cfg.api_key = str(data["api_key"]).strip()
    if data.get("clear_api_key"):
        cfg.api_key = ""
    if not (1 <= cfg.timeout <= 600):
        raise ValueError("超时时间需在 1-600 秒之间")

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
    _apply_env(cfg)
    status(force=True)                              # 换地址后立刻给出新的可用性
    log.info("model api 已更新：%s model=%s", cfg.base_url, cfg.model or "(自动)")
    return cfg


def _apply_env(cfg: ModelAPIConfig) -> None:
    """把生效配置写回环境变量，保证 os.getenv("VISION_*") 的读者看到最新值。"""
    os.environ["VISION_BASE_URL"] = cfg.base_url
    os.environ["VISION_MODEL"] = cfg.model
    os.environ["VISION_API_KEY"] = cfg.api_key
    os.environ["VISION_TIMEOUT"] = str(int(cfg.timeout))


# --------------------------------------------------------------------------
# 探活
# --------------------------------------------------------------------------
def _headers(cfg: ModelAPIConfig) -> dict:
    return {"Authorization": f"Bearer {cfg.api_key}"} if cfg.api_key else {}


def probe(cfg: Optional[ModelAPIConfig] = None, timeout: float = 0) -> dict:
    """同步探测：GET {base_url}/models。任何异常都转成可读状态，不抛给调用方。"""
    cfg = cfg or load_config()
    out = {"state": "unreachable", "base_url": cfg.base_url, "model": cfg.model,
           "models": [], "message": "", "latency_ms": 0, "checked_at": time.time()}
    if not cfg.base_url:
        out.update(state="unconfigured", message="尚未配置模型 API 地址")
        return out
    try:
        import requests
    except Exception as exc:                        # 缺依赖时也要说清原因
        out.update(state="unreachable", message=f"缺少 requests：{exc}")
        return out
    t0 = time.perf_counter()
    try:
        r = requests.get(f"{cfg.base_url}/models", headers=_headers(cfg),
                         timeout=timeout or PROBE_TIMEOUT)
    except Exception as exc:
        out.update(message=f"连不上 {cfg.base_url}（{type(exc).__name__}），"
                           "请确认服务已启动 / 云地址与外网可通")
        return out
    out["latency_ms"] = int((time.perf_counter() - t0) * 1000)
    if r.status_code >= 400:
        out.update(message=f"接口返回 HTTP {r.status_code}，请检查地址与 API Key")
        return out
    try:
        models = [str(m.get("id")) for m in (r.json().get("data") or []) if m.get("id")]
    except Exception:
        models = []
    out.update(state="ready", models=models,
               message=(f"接口可用，已发现 {len(models)} 个模型" if models
                        else "接口可用（未上报模型列表，可直接手填模型名）"))
    return out


def status(force: bool = False) -> dict:
    """当前可用性快照。

    force=False 时永不阻塞：结果过期就起一个后台线程刷新，本次仍返回旧快照。
    页面每 3 秒轮询一次，这里绝不能同步等网络超时。
    """
    cfg = load_config()
    global _probing
    now = time.time()
    with _lock:
        snap = dict(_probe)
        stale = force or (now - float(snap.get("checked_at") or 0)) > PROBE_TTL
        if snap.get("base_url") and snap["base_url"] != cfg.base_url:
            stale = True                        # 地址刚改过，旧结果没有参考价值
        should_spawn = stale and not _probing
        if force:
            _probing = True
    if force:
        snap = probe(cfg)
        with _lock:
            _probe.clear()
            _probe.update(snap)
            _probing = False
        return dict(snap)

    if should_spawn:
        _probing = True

        def run() -> None:
            global _probing
            try:
                res = probe(cfg)
                with _lock:
                    _probe.clear()
                    _probe.update(res)
            finally:
                _probing = False

        threading.Thread(target=run, name="modelapi-probe", daemon=True).start()
    # 还没探过时也要把「配到哪」告诉页面，否则首次打开只看到一片空
    snap["base_url"] = snap.get("base_url") or cfg.base_url
    snap["model"] = cfg.model or snap.get("model", "")
    snap["configured"] = bool(cfg.base_url)
    return snap


def resolved_model(cfg: Optional[ModelAPIConfig] = None) -> str:
    """实际请求要用的模型名：配置里写了就用它，否则取接口上报的第一个模型。

    缓存里还没有模型列表时同步探一次（2 秒超时）：否则首帧会带着空 model
    发出去，多数服务会回 400，看起来就像「模型没配对」。
    """
    cfg = cfg or load_config()
    if cfg.model:
        return cfg.model
    with _lock:
        models = list(_probe.get("models") or [])
    if not models:
        models = list(status(force=True).get("models") or [])
    return models[0] if models else ""


def test_connection(data: Optional[dict] = None) -> dict:
    """页面上「测试连接」用：可以先试尚未保存的地址，同步返回结果。"""
    if data and data.get("base_url"):
        cfg = ModelAPIConfig(
            base_url=normalize_base_url(str(data["base_url"])),
            model=str(data.get("model") or ""),
            api_key=str(data.get("api_key") or load_config().api_key),
            timeout=float(data.get("timeout") or load_config().timeout),
        )
    else:
        cfg = load_config()
    return probe(cfg)
