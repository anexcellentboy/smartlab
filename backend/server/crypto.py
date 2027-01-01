"""敏感数据加密存储（AES-256-GCM 字段级加密）。

为什么做字段级而不是整库加密：
  SQLite 整库加密（SQLCipher）要换驱动，打包体积与跨平台成本都高，而且一旦
  密钥丢失整库直接打不开。字段级加密让「实验数据 / 过程记录 / 凭据」这些
  真正的敏感内容以密文落盘，标题、时间、外键等检索必需的结构保持明文，
  系统原有查询与索引全部可用。

密钥：
  1. 环境变量 LAB_DATA_KEY（32 字节，base64 或 hex）——容器 / 多机部署用；
  2. 否则 <数据目录>/lab.key（首次启动自动生成，权限 0600）。
     文件与数据库同目录，备份 data/ 时一起带走；丢了就解不开，必须一并备份。

密文格式：`enc:v1:<base64(nonce || ciphertext || tag)>`
  - 带版本前缀，后续换算法可以新旧并存；
  - 无前缀的值按明文原样返回，历史库不需要停机改造（由迁移逐行加密）；
  - 解密失败时返回原值而不是抛错：宁可让一条脏数据可见，也不能让整个
    页面 / 启动流程因为一条记录打不开。

密码不在这里处理：账号密码用 bcrypt 单向哈希（models.User.set_password），
不可逆、不可解密，这是密码存储的正确做法。
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import os
import secrets
import threading

from peewee import TextField

log = logging.getLogger("lab.crypto")

PREFIX = "enc:v1:"
ENV_KEY = "LAB_DATA_KEY"
KEY_FILENAME = "lab.key"
ALGORITHM = "AES-256-GCM"

_lock = threading.RLock()
_cached_key: bytes | None = None
_cached_source = ""
_cached_key_id = ""
_cached_field_key: bytes | None = None


# ---------------------------------------------------------------- 密钥定位
def _data_dir() -> str:
    """与 models._db_path 保持同一套目录约定（显式变量 > 数据库所在目录 > 程序目录）。"""
    d = os.environ.get("LAB_DATA_DIR")
    if d:
        os.makedirs(d, exist_ok=True)
        return d
    db = os.environ.get("LAB_DB", "")
    if db:
        d = os.path.dirname(os.path.abspath(db)) or "."
        os.makedirs(d, exist_ok=True)
        return d
    try:
        from .launcher.paths import data_dir as _d
        d = _d()
    except Exception:
        d = os.getcwd()
    os.makedirs(d, exist_ok=True)
    return d


def key_path() -> str:
    return os.path.join(_data_dir(), KEY_FILENAME)


def _parse_env_key(raw: str) -> bytes:
    raw = raw.strip()
    candidates = []
    try:
        candidates.append(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
    except (binascii.Error, ValueError):
        pass
    try:
        candidates.append(bytes.fromhex(raw))
    except ValueError:
        pass
    candidates.append(raw.encode("utf-8"))
    for c in candidates:
        if len(c) == 32:
            return c
    raise ValueError(f"{ENV_KEY} 必须是 32 字节密钥（base64 或 64 位 hex）")


def _read_or_create_key_file() -> bytes:
    """原子创建：多进程同时首启时只有一个能建成，其余读它写好的那份。"""
    path = key_path()
    try:
        with open(path, "rb") as fh:
            data = fh.read().strip()
        if data:
            return _parse_env_key(data.decode("utf-8", "ignore"))
    except FileNotFoundError:
        pass

    raw = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        # 另一个线程/进程刚建好，直接读它
        with open(path, "rb") as fh:
            return _parse_env_key(fh.read().decode("utf-8", "ignore").strip())
    try:
        os.write(fd, raw.encode("ascii"))
    finally:
        os.close(fd)
    try:
        os.chmod(path, 0o600)          # Windows 上无实际作用，但不影响运行
    except OSError:
        pass
    log.info("已生成数据加密密钥 %s（请与 data/ 一起备份）", path)
    return _parse_env_key(raw)


def master_key() -> bytes:
    global _cached_key, _cached_source, _cached_key_id
    with _lock:
        if _cached_key is not None:
            return _cached_key
        env = os.getenv(ENV_KEY, "").strip()
        if env:
            key, source = _parse_env_key(env), "env"
        else:
            key, source = _read_or_create_key_file(), "file"
        _cached_key = key
        _cached_source = source
        _cached_key_id = hashlib.sha256(key).hexdigest()[:12]
        return key


def reset_cache() -> None:
    """测试或密钥切换后调用。"""
    global _cached_key, _cached_source, _cached_key_id, _cached_field_key
    with _lock:
        _cached_key = None
        _cached_source = ""
        _cached_key_id = ""
        _cached_field_key = None


def _field_key() -> bytes:
    """由主密钥派生字段加密子密钥：将来增加「备份加密」等用途时互不干扰。"""
    global _cached_field_key
    with _lock:
        if _cached_field_key is not None:
            return _cached_field_key
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF

        key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                   info=b"smartlab/field-encryption/v1").derive(master_key())
        _cached_field_key = key
        return key


def _aes():
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    return AESGCM(_field_key())


# ---------------------------------------------------------------- 加解密
def is_encrypted(value) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def encrypt(text) -> str:
    """明文 → 密文。空值不加密（省空间，且空串没有可保护的内容）。"""
    if text is None:
        return ""
    raw = str(text)
    if not raw:
        return ""
    if is_encrypted(raw):              # 防止重复加密（迁移 / 重复保存时）
        return raw
    nonce = secrets.token_bytes(12)
    ct = _aes().encrypt(nonce, raw.encode("utf-8"), None)
    return PREFIX + base64.urlsafe_b64encode(nonce + ct).decode("ascii")


def decrypt(token) -> str:
    """密文 → 明文。无前缀按明文处理；解密失败返回原值（不阻断读取）。"""
    if token is None:
        return ""
    raw = str(token)
    if not raw or not raw.startswith(PREFIX):
        return raw
    try:
        blob = base64.urlsafe_b64decode(raw[len(PREFIX):].encode("ascii"))
        if len(blob) <= 12:
            raise ValueError("密文长度异常")
        return _aes().decrypt(blob[:12], blob[12:], None).decode("utf-8")
    except Exception as exc:            # 密钥不匹配 / 数据被截断
        log.warning("字段解密失败（按原值返回，长度=%s）：%s", len(raw), type(exc).__name__)
        return raw


def encrypt_optional(value) -> str | None:
    """允许 NULL 的列用：None 保持 None，其余走 encrypt。"""
    if value is None:
        return None
    return encrypt(value)


def decrypt_optional(value) -> str | None:
    if value is None:
        return None
    return decrypt(value)


# ---------------------------------------------------------------- 状态
def key_status() -> dict:
    """给管理员页面的密钥状态：不返回密钥本身，也不返回服务器路径，只给来源与短指纹。"""
    try:
        master_key()
    except Exception as exc:
        return {"available": False, "source": "", "key_id": "",
                "algorithm": ALGORITHM, "prefix": PREFIX,
                "message": f"密钥不可用：{exc}"}
    return {
        "available": True,
        "source": _cached_source,
        "key_id": _cached_key_id,
        "algorithm": ALGORITHM,
        "prefix": PREFIX,
        "message": "密钥来自环境变量" if _cached_source == "env"
                   else "密钥来自数据目录下的 lab.key（请与 data/ 一起备份）",
    }


class EncryptedTextField(TextField):
    """Peewee 字段：写入自动加密，读出自动解密，业务代码完全无感。"""

    def db_value(self, value):
        if value is None:
            return None
        return encrypt(value)

    def python_value(self, value):
        if value is None:
            return None
        return decrypt(value)
