"""实验设计推荐（SciencePal Agent）的接入配置：管理员页面上就能改。

为什么要有这一层：早期版本只认 `.env` 里的 `SCIENCEPAL_*`，谁原来接了 SciencePal，
密钥过期或想换服务商都得改环境变量再重启进程 —— 而管理员手上通常只有浏览器，
教室现场的教师更做不到。所以把这组配置搬到 `data/sciencepal_api.json`：
  1. `data/sciencepal_api.json` —— 管理员在「系统运维 → AI 推荐服务商」保存，即时生效；
  2. 首次运行（还没有 json）时用 `SCIENCEPAL_*` 环境变量做种子，老部署升级后行为不变；
  3. 都没有 → 推荐走「本地模型」链路（不需要 SciencePal 账号）。

服务商只有两种，都是既有链路，不新增调用路径：
  - `sciencepal`：平台 Agent，四块内容一起产出；平台地址与 Agent ID 由部署配置
    固定（`.env` 或既有配置文件），页面**只允许更新 API Key**；
  - `local`：复用「模型 API」里配置的 OpenAI 兼容接口，页面需要填写接口地址与
    API Key（与视觉判定共用同一份接入配置，避免出现两套地址互相打架）。

「内置学科规则库」不再作为可选服务商：它只在模型调用失败/为空时由 `infer` 内部
兜底，保证教师端永远拿得到一份可改的草稿，但不再出现在页面选项里。

`sciencepal` 缺 Key 或缺 Agent ID 时不是报错，而是**回落 `local`**（设计如此，见
`docs/SciencePal_Agent.md`）。因此「配置里选的服务商」与「实际生效的链路」可能不同，
`status()["provider"]` 给的是实际生效的那个，页面据此显示徽标与提示。
"""
from __future__ import annotations

import json
import logging
import os
import threading
from dataclasses import asdict, dataclass
from typing import Optional
from urllib.parse import urlparse, urlunparse

from .. import crypto

log = logging.getLogger("lab.sciencepal")

# 官方手册给的 base；注意它不是 OpenAI 兼容形态，**不能**套用 modelapi 的 /v1 补全
DEFAULT_BASE_URL = "https://sciencepal.ai/api"
PROBE_TIMEOUT = float(os.getenv("LAB_SCIENCEPAL_PROBE_TIMEOUT", "4"))

# 页面上的「更换服务商」选项：两种接入方式，内置规则库只做内部兜底，不再可选
PROVIDERS: list[dict] = [
    {
        "id": "sciencepal",
        "name": "SciencePal 平台 Agent",
        "note": "平台地址与 Agent 由部署固定，页面只更新 API Key；一次产出四块内容",
    },
    {
        "id": "local",
        "name": "本地模型",
        "note": "填写 OpenAI 兼容接口地址与 API Key（与「模型 API」共用同一份接入配置）",
    },
]
_PROVIDER_IDS = {p["id"] for p in PROVIDERS}

_lock = threading.RLock()
_cache: dict = {}          # path -> (mtime, config)


def providers() -> list[dict]:
    return [dict(p) for p in PROVIDERS]


def config_path() -> str:
    from .paths import data_dir
    return os.path.join(data_dir(), "sciencepal_api.json")


@dataclass
class SciencePalConfig:
    provider: str = "local"    # sciencepal / local / rule
    base_url: str = DEFAULT_BASE_URL
    agent_id: str = ""         # 平台侧 Agent id（smartlab_checkpoint_recommender）
    model_id: str = ""         # 留空 = 平台自动路由
    api_key: str = ""
    timeout: float = 120.0     # Agent 出全部内容的耗时上限（秒）

    def as_dict(self) -> dict:
        return asdict(self)

    def public(self) -> dict:
        """给前端看的版本：密钥只回报「是否已设置」，绝不回传明文。"""
        d = self.as_dict()
        d.pop("api_key", None)
        d["api_key_set"] = bool(self.api_key)
        return d


def normalize_base_url(url: str) -> str:
    """规整平台地址：补协议、去尾部斜杠，**不补 /v1**。

    与 modelapi.normalize_base_url 的差别就在最后一步：SciencePal 的接口是
    `/api/agent/initiate`、`/api/agents/{id}`，硬补 `/v1` 会变成 404 —— 而管理员
    粘贴官方地址（`https://sciencepal.ai/api`）时是完全正确的，不该被判非法。
    """
    raw = (url or "").strip()
    if not raw:
        return DEFAULT_BASE_URL
    if " " in raw:
        raise ValueError("平台地址不能包含空格")
    if "://" in raw:
        if raw.split("://", 1)[0].lower() not in ("http", "https"):
            raise ValueError("只支持 http 或 https 地址")
    else:
        raw = "https://" + raw
    u = urlparse(raw)
    if not u.hostname or u.scheme not in ("http", "https"):
        raise ValueError("平台地址格式不正确，例如 https://sciencepal.ai/api")
    return urlunparse((u.scheme, u.netloc, (u.path or "").rstrip("/"), "", "", ""))


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def _seed_from_env() -> SciencePalConfig:
    """老部署的 `.env` 配置作为初始值：升级后不需要重新填一遍。"""
    cfg = SciencePalConfig()
    try:
        cfg.base_url = normalize_base_url(_env("SCIENCEPAL_BASE_URL"))
    except ValueError:
        pass
    cfg.api_key = _env("SCIENCEPAL_API_KEY")
    cfg.agent_id = _env("SCIENCEPAL_AGENT_ID")
    cfg.model_id = _env("SCIENCEPAL_MODEL_ID")
    try:
        t = float(_env("SCIENCEPAL_TIMEOUT") or cfg.timeout)
        if t > 0:
            cfg.timeout = t
    except ValueError:
        pass
    # 环境变量里 Key 与 Agent 都齐 → 老部署确实在用平台，服务商就默认 SciencePal
    cfg.provider = "sciencepal" if (cfg.api_key and cfg.agent_id) else "local"
    return cfg


def _source() -> str:
    """配置从哪来：file（页面保存过）/ env（老部署的 .env）/ default。"""
    try:
        os.path.getmtime(config_path())
        return "file"
    except OSError:
        pass
    if any(_env(k) for k in ("SCIENCEPAL_BASE_URL", "SCIENCEPAL_API_KEY",
                             "SCIENCEPAL_AGENT_ID", "SCIENCEPAL_MODEL_ID")):
        return "env"
    return "default"


def load_config() -> SciencePalConfig:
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
    try:
        with open(p, "r", encoding="utf-8") as fh:
            raw = json.load(fh) or {}
        provider = str(raw.get("provider") or "").strip().lower()
        if provider in _PROVIDER_IDS:
            cfg.provider = provider
        elif provider == "rule":
            # 旧配置里可能还存着 rule：规则库已不作为可选服务商，按本地模型处理
            cfg.provider = "local"
        if raw.get("base_url"):
            cfg.base_url = normalize_base_url(str(raw["base_url"]))
        cfg.agent_id = str(raw.get("agent_id") or "").strip()
        cfg.model_id = str(raw.get("model_id") or "").strip()
        # 落盘时是密文；历史文件里的明文也能读（decrypt 对无前缀值原样返回）
        cfg.api_key = crypto.decrypt(str(raw.get("api_key") or "")).strip()
        if raw.get("timeout"):
            cfg.timeout = float(raw["timeout"])
    except Exception as exc:                       # 手改坏了也不能让服务起不来
        log.warning("sciencepal_api.json 读取失败（使用环境变量/默认值）：%s", exc)

    with _lock:
        _cache[p] = (mtime, cfg)
    return cfg


def _save_local_endpoint(data: dict) -> None:
    """把「本地模型」的接口地址/密钥写进 `model_api.json`。

    本地模型本来就没有第二套接口：视觉判定与 AI 推荐用的是同一个 OpenAI 兼容
    服务。这里复用 modelapi 的保存逻辑，而不是在 sciencepal_api.json 里再存一份
    —— 两份地址迟早会不一致，排查时根本看不出哪一份在生效。
    """
    from . import modelapi
    cur = modelapi.load_config()
    modelapi.save_config({
        "base_url": str(data.get("base_url") or "").strip() or cur.base_url,
        "model": str(data.get("model") if data.get("model") is not None else cur.model).strip(),
        "api_key": str(data.get("api_key") or ""),      # 空串 = 保持原值
        "clear_api_key": bool(data.get("clear_api_key")),
        "timeout": data.get("timeout") or cur.timeout,
    })


def save_config(data: dict) -> SciencePalConfig:
    """保存配置：校验 → 原子落盘 → 清缓存（下次读取即生效）。

    两条链路各自的权限边界：
      - `local`：地址与 API Key 都可填，实际写入 `model_api.json`；
      - `sciencepal`：平台地址 / Agent ID / 模型 / 超时由部署配置固定，**只接受
        API Key 更新**；请求里带了其它字段也一律忽略，避免页面被改成连到
        别的平台上。
    """
    old = load_config()
    provider = str(data.get("provider") or old.provider or "local").strip().lower()
    if provider not in _PROVIDER_IDS:
        raise ValueError("服务商取值不合法")

    if provider == "local":
        _save_local_endpoint(data)

    cfg = SciencePalConfig(
        provider=provider,
        base_url=old.base_url,
        agent_id=old.agent_id,
        model_id=old.model_id,
        api_key=old.api_key,
        timeout=old.timeout,
    )
    if provider == "sciencepal":
        if "api_key" in data and data.get("api_key") not in (None, ""):
            cfg.api_key = str(data["api_key"]).strip()
        if data.get("clear_api_key"):
            cfg.api_key = ""

    if len(cfg.agent_id) > 200 or len(cfg.model_id) > 200:
        raise ValueError("Agent ID / 模型 ID 过长")
    if len(cfg.api_key) > 4096:
        raise ValueError("API Key 过长")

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
    log.info("推荐服务商已更新：provider=%s agent=%s base=%s",
             cfg.provider, cfg.agent_id or "(未填)", cfg.base_url)
    return cfg


def effective(cfg: Optional[SciencePalConfig] = None) -> dict:
    """实际生效的链路 + 一句人话说明（配置的与生效的可能不同，见模块说明）。"""
    cfg = cfg or load_config()

    if cfg.provider == "sciencepal":
        missing = [name for name, value in (("API Key", cfg.api_key),
                                            ("Agent ID", cfg.agent_id)) if not value]
        if missing:
            return {"provider": "local", "ready": False,
                    "message": f"SciencePal 缺少 {' / '.join(missing)}，推荐会回落到本地模型"}
        return {"provider": "sciencepal", "ready": True,
                "message": "推荐走 SciencePal 平台 Agent"}

    try:
        from . import modelapi
        configured = bool(modelapi.load_config().base_url)
    except Exception:
        configured = False
    if not configured:
        return {"provider": "local", "ready": False,
                "message": "未配置本地模型接口地址，AI 推荐不可用"}
    return {"provider": "local", "ready": True,
            "message": "推荐走「模型 API」里配置的 OpenAI 兼容接口"}


def enabled() -> bool:
    """SciencePal 链路是否可用（vision_client 据此决定要不要调平台）。"""
    return effective()["provider"] == "sciencepal"


def status() -> dict:
    """页面用的一份快照（不探测网络，探活在 test_connection 里显式做）。"""
    cfg = load_config()
    eff = effective(cfg)
    src = _source()
    return {
        "config": cfg.public(),
        "providers": providers(),
        # 实际生效的链路；与 config.provider 不同即表示已回落
        "provider": eff["provider"],
        "ready": eff["ready"],
        "message": eff["message"],
        "source": src,
        "env_detected": src in ("env", "default") and bool(
            _env("SCIENCEPAL_API_KEY") or _env("SCIENCEPAL_AGENT_ID")),
        "config_path": config_path(),
    }


def _probe_sciencepal(cfg: SciencePalConfig) -> dict:
    """轻量探活：`GET {base}/agents/{id}`（手册允许的只读接口，不烧运行额度）。"""
    out = {"ok": False, "state": "unreachable", "base_url": cfg.base_url,
           "latency_ms": 0, "message": ""}
    if not cfg.agent_id:
        out.update(state="unconfigured", message="未填写 Agent ID，无法测试")
        return out
    if not cfg.api_key:
        out.update(state="unconfigured", message="未填写 API Key，无法测试")
        return out
    try:
        import requests
    except Exception as exc:                        # 缺依赖时也要说清原因
        out.update(message=f"缺少 requests：{exc}")
        return out
    import time
    t0 = time.perf_counter()
    url = f"{cfg.base_url.rstrip('/')}/agents/{cfg.agent_id}"
    try:
        r = requests.get(url, headers={"Authorization": f"Bearer {cfg.api_key}"},
                         timeout=PROBE_TIMEOUT)
    except Exception as exc:
        out.update(message=f"连不上 {cfg.base_url}（{type(exc).__name__}），"
                           "请确认地址正确且能上外网")
        return out
    out["latency_ms"] = int((time.perf_counter() - t0) * 1000)
    if r.status_code == 401:
        out.update(state="unauthorized", message="API Key 无效或已过期，请重新填写")
        return out
    if r.status_code == 403:
        out.update(state="forbidden", message="API Key 无权访问该 Agent，请检查 Agent ID 与账户权限")
        return out
    if r.status_code == 404:
        out.update(state="not_found",
                   message="Agent 不存在（或该服务商不提供 Agent 查询接口），请检查 Agent ID 与平台地址")
        return out
    if r.status_code >= 400:
        out.update(message=f"接口返回 HTTP {r.status_code}：{(r.text or '')[:160]}")
        return out
    out.update(ok=True, state="ready", message="连接可用：API Key 有效、Agent 存在")
    return out


def _probe_local(data: dict) -> dict:
    """本地模型探活：复用 modelapi 的 `/models` 探测，和「模型 API」判断口径一致。"""
    from . import modelapi
    cur = modelapi.load_config()
    try:
        cfg = modelapi.ModelAPIConfig(
            base_url=modelapi.normalize_base_url(str(data.get("base_url") or cur.base_url)),
            model=str(data.get("model") if data.get("model") is not None else cur.model),
            api_key=str(data.get("api_key") or cur.api_key),
            timeout=float(data.get("timeout") or cur.timeout),
        )
    except (TypeError, ValueError) as exc:
        return {"ok": False, "state": "invalid", "base_url": "", "latency_ms": 0,
                "message": str(exc)}
    probe = modelapi.probe(cfg)
    return {"ok": probe.get("state") == "ready",
            "state": str(probe.get("state") or ""),
            "base_url": probe.get("base_url") or cfg.base_url,
            "latency_ms": int(probe.get("latency_ms") or 0),
            "message": probe.get("message") or "",
            "models": probe.get("models") or []}


def test_connection(data: Optional[dict] = None) -> dict:
    """「测试连接」：允许先试尚未保存的配置，同步返回结果。

    - 本地模型：直接探测填写的 `/models`，不保存也能先验证；
    - SciencePal：只接受新的 Key，平台地址与 Agent 用已保存的部署配置。
    """
    if data:
        old = load_config()
        provider = str(data.get("provider") or old.provider).strip().lower()
        if provider not in _PROVIDER_IDS:
            return {"ok": False, "state": "invalid", "base_url": "", "latency_ms": 0,
                    "message": "服务商取值不合法"}
        if provider == "local":
            return _probe_local(data)
        cfg = SciencePalConfig(
            provider="sciencepal",
            base_url=old.base_url,
            agent_id=old.agent_id,
            model_id=old.model_id,
            api_key=str(data.get("api_key") or old.api_key).strip(),
            timeout=old.timeout,
        )
    else:
        cfg = load_config()

    if cfg.provider != "sciencepal":
        return _probe_local({})
    probe = _probe_sciencepal(cfg)
    if not probe.get("ok"):
        probe["message"] = (probe.get("message") or "") + "（保存后仍可回落到本地模型）"
    return probe
