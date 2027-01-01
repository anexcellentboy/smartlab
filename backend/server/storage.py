"""媒体与附件的存储后端：本地磁盘（默认）或外部对象存储（S3 兼容）。

产品约定：
  - 默认完全本地：录像、关键帧都落在 <数据目录>/media 下，随 data/ 一起备份；
  - 管理员可以在「系统运维 → 数据加密与存储」里打开外部存储，填 endpoint /
    bucket / 密钥即可把**新写入**的媒体直接放进去，本机不再落一份；
  - 关闭外部存储立刻回到本地，已存到外部的对象不做删除（不替管理员删数据），
    读取时按「先当前后端、后本地兜底」查找，切换过程中旧录像仍然可看。

为什么不用 boto3：本系统的存储用法只有 PUT / GET / HEAD / DELETE 四个动作，
自实现 SigV4 约一百行，省掉一个几十 MB 的依赖，便携版打包体积可控；
同时天然支持 MinIO、七牛、腾讯云 COS 等 S3 兼容服务。

密钥落盘规则：access_key / secret_key 用 crypto 加密后再写 JSON，
接口回给前端只表示「是否已设置」，绝不回传明文。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import threading
import time
from dataclasses import asdict, dataclass
from urllib.parse import parse_qsl, quote, urlparse, urlunparse

from . import crypto

log = logging.getLogger("lab.storage")

PROVIDERS = [
    {"id": "s3", "name": "S3 兼容对象存储",
     "note": "AWS S3 / MinIO / 腾讯云 COS / 七牛 / 自建网关等"},
]

_lock = threading.RLock()
_cache: dict = {}          # path -> (mtime, config)


class StorageError(RuntimeError):
    """存储后端不可用 / 写入失败。接口层转成 409 或 502 给前端。"""


@dataclass
class StorageConfig:
    enabled: bool = False          # 是否接入外部存储（管理员开关）
    provider: str = "s3"           # 目前只支持 S3 兼容
    endpoint: str = ""             # 例：http://127.0.0.1:9000 / https://oss.example.com
    bucket: str = ""
    region: str = "us-east-1"
    access_key: str = ""
    secret_key: str = ""
    prefix: str = "smartlab"       # 对象键前缀，便于同一桶里与其他系统隔离
    path_style: bool = True        # MinIO 必须开；AWS 可关（虚拟主机风格）
    verify_tls: bool = True
    timeout: float = 10.0

    def as_dict(self) -> dict:
        return asdict(self)

    def public(self) -> dict:
        d = self.as_dict()
        d.pop("access_key", None)
        d.pop("secret_key", None)
        d["access_key_set"] = bool(self.access_key)
        d["secret_key_set"] = bool(self.secret_key)
        d["configured"] = bool(self.endpoint and self.bucket)
        return d


# ---------------------------------------------------------------- 配置读写
def _data_dir() -> str:
    """与 models / crypto 同一套目录约定（显式变量 > 数据库所在目录 > 程序目录）。"""
    d = os.environ.get("LAB_DATA_DIR")
    if d:
        os.makedirs(d, exist_ok=True)
        return d
    db = os.environ.get("LAB_DB", "")
    if db:
        d = os.path.dirname(os.path.abspath(db)) or "."
        os.makedirs(d, exist_ok=True)
        return d
    from .launcher.paths import data_dir

    return data_dir()


def config_path() -> str:
    return os.path.join(_data_dir(), "storage.json")


def local_root() -> str:
    """本地媒体根目录（保持 v2 的 <数据目录>/media 布局）。"""
    root = os.path.join(_data_dir(), "media")
    os.makedirs(root, exist_ok=True)
    return root


def _normalize_endpoint(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        # 教学场景里对象存储多为内网自建（MinIO 等），没写协议时按 http 处理；
        # 用的是云端服务就显式写 https，避免「明明能连却被当成 https 超时」。
        raw = "http://" + raw
    u = urlparse(raw)
    if u.scheme not in ("http", "https") or not u.netloc:
        raise ValueError("存储地址格式不正确，例如 http://127.0.0.1:9000")
    return urlunparse((u.scheme, u.netloc, (u.path or "").rstrip("/"), "", "", ""))


def load_config() -> StorageConfig:
    p = config_path()
    try:
        mtime = os.path.getmtime(p)
    except OSError:
        return StorageConfig()
    with _lock:
        hit = _cache.get(p)
        if hit and hit[0] == mtime:
            return hit[1]
    cfg = StorageConfig()
    try:
        with open(p, "r", encoding="utf-8") as fh:
            raw = json.load(fh) or {}
        cfg.enabled = bool(raw.get("enabled"))
        cfg.provider = str(raw.get("provider") or "s3")
        cfg.endpoint = _normalize_endpoint(str(raw.get("endpoint") or ""))
        cfg.bucket = str(raw.get("bucket") or "")
        cfg.region = str(raw.get("region") or "us-east-1")
        cfg.access_key = crypto.decrypt(str(raw.get("access_key") or ""))
        cfg.secret_key = crypto.decrypt(str(raw.get("secret_key") or ""))
        cfg.prefix = str(raw.get("prefix") or "smartlab").strip("/")
        cfg.path_style = bool(raw.get("path_style", True))
        cfg.verify_tls = bool(raw.get("verify_tls", True))
        try:
            cfg.timeout = float(raw.get("timeout") or 10)
        except ValueError:
            cfg.timeout = 10.0
    except Exception as exc:               # 手改坏了不能让服务起不来
        log.warning("storage.json 读取失败（按本地存储运行）：%s", exc)
        return StorageConfig()
    with _lock:
        _cache[p] = (mtime, cfg)
    return cfg


def save_config(data: dict) -> StorageConfig:
    """保存配置。密钥缺省语义：不传 = 保持原值；显式空串 + clear_* = 清空。"""
    old = load_config()
    cfg = StorageConfig(
        enabled=bool(data.get("enabled", old.enabled)),
        provider=str(data.get("provider") or old.provider or "s3"),
        endpoint=_normalize_endpoint(str(data.get("endpoint", old.endpoint) or "")),
        bucket=str(data.get("bucket", old.bucket) or "").strip(),
        region=str(data.get("region", old.region) or "us-east-1").strip() or "us-east-1",
        access_key=old.access_key,
        secret_key=old.secret_key,
        prefix=str(data.get("prefix", old.prefix) or "").strip("/") or "smartlab",
        path_style=bool(data.get("path_style", old.path_style)),
        verify_tls=bool(data.get("verify_tls", old.verify_tls)),
        timeout=float(data.get("timeout", old.timeout) or 10),
    )
    if data.get("access_key"):
        cfg.access_key = str(data["access_key"]).strip()
    if data.get("clear_access_key"):
        cfg.access_key = ""
    if data.get("secret_key"):
        cfg.secret_key = str(data["secret_key"]).strip()
    if data.get("clear_secret_key"):
        cfg.secret_key = ""
    if cfg.provider != "s3":
        raise ValueError("目前只支持 S3 兼容对象存储")

    if cfg.enabled:
        if not cfg.endpoint:
            raise ValueError("启用外部存储前请先填写存储地址")
        if not cfg.bucket:
            raise ValueError("启用外部存储前请先填写桶名")
        if not (cfg.access_key and cfg.secret_key):
            raise ValueError("启用外部存储前请先填写 Access Key / Secret Key")
    if cfg.timeout < 1 or cfg.timeout > 120:
        raise ValueError("超时时间需在 1-120 秒之间")

    p = config_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    raw = cfg.as_dict()
    raw["access_key"] = crypto.encrypt(cfg.access_key) if cfg.access_key else ""
    raw["secret_key"] = crypto.encrypt(cfg.secret_key) if cfg.secret_key else ""
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(raw, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, p)
    with _lock:
        _cache[p] = (os.path.getmtime(p), cfg)
    log.info("媒体存储已切换为 %s（enabled=%s bucket=%s）",
             "外部对象存储" if external() else "本地磁盘", cfg.enabled, cfg.bucket or "-")
    return cfg


def external() -> bool:
    cfg = load_config()
    return bool(cfg.enabled and cfg.endpoint and cfg.bucket)


def status() -> dict:
    cfg = load_config()
    ext = external()
    return {
        "effective": "s3" if ext else "local",
        "external": ext,
        "backend": "外部对象存储（S3 兼容）" if ext else "本地磁盘",
        "local_root": local_root(),
        "bucket": cfg.bucket,
        "endpoint": cfg.endpoint,
        "prefix": cfg.prefix,
        "providers": [dict(p) for p in PROVIDERS],
        "config_path": config_path(),
    }


def public_status() -> dict:
    """接口对外版本：去掉服务器磁盘路径，页面不需要、也不该暴露这些细节。"""
    d = status()
    d.pop("local_root", None)
    d.pop("config_path", None)
    return d


# ---------------------------------------------------------------- 本地后端
def local_path(key: str) -> str | None:
    """本地模式下的物理路径；外部模式下若本机还留着老文件也返回它（读取兜底）。"""
    root = os.path.abspath(local_root())
    path = os.path.abspath(os.path.join(root, key))
    if not path.startswith(root + os.sep):
        raise StorageError("非法对象键")
    return path


# ---------------------------------------------------------------- S3 后端
def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _bucket_host(cfg: StorageConfig):
    u = urlparse(cfg.endpoint)
    if cfg.path_style:
        base = urlunparse((u.scheme, u.netloc, u.path.rstrip("/") + "/" + cfg.bucket, "", "", ""))
        host = u.netloc
    else:
        base = urlunparse((u.scheme, f"{cfg.bucket}.{u.netloc}", u.path.rstrip("/"), "", "", ""))
        host = f"{cfg.bucket}.{u.netloc}"
    return base, host


def _object_key(cfg: StorageConfig, key: str) -> str:
    key = key.lstrip("/")
    return f"{cfg.prefix}/{key}" if cfg.prefix else key


def _signed_headers(cfg: StorageConfig, method: str, url: str, body: bytes,
                    content_type: str | None) -> dict:
    u = urlparse(url)
    amz_date = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    date_stamp = amz_date[:8]
    payload_hash = _sha256_hex(body)
    headers = {
        "host": u.netloc,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    if content_type:
        headers["content-type"] = content_type
    if not cfg.path_style and cfg.bucket:
        pass                       # 虚拟主机风格时 Host 已经带桶名

    query = parse_qsl(u.query, keep_blank_values=True)
    canonical_query = "&".join(
        f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in sorted(query)
    )
    canonical_headers = "".join(f"{k}:{headers[k].strip()}\n" for k in sorted(headers))
    signed_headers = ";".join(sorted(headers))
    canonical_uri = quote(u.path or "/", safe="/-_.~")
    canonical_request = "\n".join([method, canonical_uri, canonical_query,
                                   canonical_headers, signed_headers, payload_hash])
    scope = f"{date_stamp}/{cfg.region}/s3/aws4_request"
    string_to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope,
                                _sha256_hex(canonical_request.encode("utf-8"))])

    k = _hmac(("AWS4" + cfg.secret_key).encode("utf-8"), date_stamp)
    k = _hmac(k, cfg.region)
    k = _hmac(k, "s3")
    k = _hmac(k, "aws4_request")
    signature = hmac.new(k, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    headers["Authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={cfg.access_key}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return headers


def _request(cfg: StorageConfig, method: str, url: str, body: bytes = b"",
             content_type: str | None = None, timeout: float | None = None):
    import requests

    headers = _signed_headers(cfg, method, url, body, content_type)
    return requests.request(method, url, data=body if body else None, headers=headers,
                            timeout=timeout or cfg.timeout, verify=cfg.verify_tls)


def _object_url(cfg: StorageConfig, key: str) -> str:
    base, _host = _bucket_host(cfg)
    return f"{base}/{quote(_object_key(cfg, key), safe='/-_.~')}"


def _check_cfg(cfg: StorageConfig) -> None:
    if cfg.provider != "s3":
        raise StorageError("不支持的存储类型")
    if not (cfg.endpoint and cfg.bucket):
        raise StorageError("外部存储未填写完整（地址 / 桶名）")
    if not (cfg.access_key and cfg.secret_key):
        raise StorageError("外部存储未填写访问密钥")


def test_connection(data: dict | None = None, timeout: float = 5.0) -> dict:
    """轻量探活：列一个对象（ListObjectsV2, max-keys=1）。同步返回，不抛给调用方。"""
    out = {"ok": False, "state": "unconfigured", "endpoint": "", "bucket": "",
           "latency_ms": 0, "message": ""}
    try:
        if data and (data.get("endpoint") or data.get("bucket")):
            old = load_config()
            cfg = StorageConfig(
                enabled=False,
                provider=str(data.get("provider") or old.provider or "s3"),
                endpoint=_normalize_endpoint(str(data.get("endpoint", old.endpoint) or "")),
                bucket=str(data.get("bucket", old.bucket) or "").strip(),
                region=str(data.get("region", old.region) or "us-east-1"),
                access_key=str(data.get("access_key") or old.access_key),
                secret_key=str(data.get("secret_key") or old.secret_key),
                prefix=str(data.get("prefix", old.prefix) or "smartlab").strip("/"),
                path_style=bool(data.get("path_style", old.path_style)),
                verify_tls=bool(data.get("verify_tls", old.verify_tls)),
                timeout=float(data.get("timeout", old.timeout) or 10),
            )
        else:
            cfg = load_config()
        out.update(endpoint=cfg.endpoint, bucket=cfg.bucket)
        _check_cfg(cfg)
    except Exception as exc:
        out.update(state="unconfigured", message=str(exc))
        return out

    base, _host = _bucket_host(cfg)
    url = f"{base}?list-type=2&max-keys=1"
    t0 = time.perf_counter()
    try:
        r = _request(cfg, "GET", url, timeout=timeout)
    except Exception as exc:
        out.update(state="error",
                   message=f"连不上 {cfg.endpoint}（{type(exc).__name__}），请检查地址与网络")
        return out
    out["latency_ms"] = int((time.perf_counter() - t0) * 1000)
    if r.status_code < 400:
        out.update(ok=True, state="ready", message="连接成功，桶可访问")
        return out
    if r.status_code == 403:
        out.update(state="error",
                   message="已连上服务但无权限（403）：请检查 Access Key / Secret Key 与桶策略")
    elif r.status_code == 404:
        out.update(state="error", message=f"桶 {cfg.bucket} 不存在（404）")
    else:
        body = (r.text or "")[:200]
        out.update(state="error", message=f"服务返回 HTTP {r.status_code}：{body}")
    return out


# ---------------------------------------------------------------- 统一读写
def put_bytes(key: str, data: bytes, content_type: str = "application/octet-stream") -> str:
    """写入对象。外部存储启用时严格写外部（不再本机落一份），失败即报错。"""
    if not external():
        path = local_path(key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
        return key
    cfg = load_config()
    _check_cfg(cfg)
    try:
        r = _request(cfg, "PUT", _object_url(cfg, key), data, content_type)
    except Exception as exc:
        raise StorageError(f"外部存储写入失败：{type(exc).__name__}") from exc
    if r.status_code >= 400:
        raise StorageError(f"外部存储写入失败：HTTP {r.status_code}")
    return key


def get_bytes(key: str) -> tuple[bytes, str]:
    """读取对象。外部模式找不到时回退本地（切换存储前的老文件仍可访问）。"""
    if external():
        cfg = load_config()
        _check_cfg(cfg)
        try:
            r = _request(cfg, "GET", _object_url(cfg, key))
            if r.status_code < 400:
                return r.content, r.headers.get("Content-Type", "application/octet-stream")
            if r.status_code != 404:
                raise StorageError(f"外部存储读取失败：HTTP {r.status_code}")
        except StorageError:
            raise
        except Exception as exc:
            raise StorageError(f"外部存储读取失败：{type(exc).__name__}") from exc
    path = local_path(key)
    if not os.path.isfile(path):
        raise StorageError("对象不存在")
    with open(path, "rb") as fh:
        return fh.read(), "application/octet-stream"


def exists(key: str) -> bool:
    if external():
        cfg = load_config()
        if cfg.endpoint and cfg.bucket and cfg.access_key and cfg.secret_key:
            try:
                r = _request(cfg, "HEAD", _object_url(cfg, key))
                if r.status_code < 400:
                    return True
            except Exception:
                pass
    return os.path.isfile(local_path(key))


def size(key: str) -> int:
    path = local_path(key)
    if os.path.isfile(path):
        return os.path.getsize(path)
    if external():
        cfg = load_config()
        try:
            r = _request(cfg, "HEAD", _object_url(cfg, key))
            if r.status_code < 400:
                return int(r.headers.get("Content-Length") or 0)
        except Exception:
            pass
    return 0


def delete(key: str) -> bool:
    """删除对象：外部模式下连同切换前留在本地的同名文件一起清掉。

    删除是明确的数据操作（例如删除历史实验课），本地残留也要清，
    否则「课删了、录像还在磁盘上」会变成隐私问题。
    """
    ok = False
    if external():
        cfg = load_config()
        _check_cfg(cfg)
        try:
            r = _request(cfg, "DELETE", _object_url(cfg, key))
            ok = r.status_code < 400
        except Exception:
            ok = False
    try:
        os.remove(local_path(key))
        ok = True
    except OSError:
        pass
    return ok
