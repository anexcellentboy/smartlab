"""认证与授权（RBAC）。

- Web：HttpOnly + SameSite=Lax cookie 存 access（20 分钟）与 refresh（14 天），
  令牌不进 localStorage、不进 URL。
- Android：Bearer access + refresh 轮换，refresh 存 Android Keystore 加密的
  EncryptedSharedPreferences，或使用配对 API Key。
- 角色：admin（顶级管理员）/ teacher / student，逐端点校验并校验资源归属。
  实验室专用端不占角色：设备位置在页面上凭识别码或实验室列表登记，不需要登录。
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
from datetime import datetime, timedelta
from functools import wraps
from typing import Callable, Optional

import jwt
from flask import g, jsonify, request

from .models import RefreshToken, User
from .models_ext import ApiKey

JWT_SECRET = os.getenv("JWT_SECRET", "")
if not JWT_SECRET:
    # 开发环境允许随机，但重启后所有会话失效；生产必须显式配置
    JWT_SECRET = secrets.token_hex(32)
JWT_ALG = "HS256"
ACCESS_TTL = int(os.getenv("ACCESS_TTL_SECONDS", "1200"))
REFRESH_TTL_DAYS = int(os.getenv("REFRESH_TTL_DAYS", "14"))
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "0") == "1"
ACCESS_COOKIE = "lab_at"
REFRESH_COOKIE = "lab_rt"


class AuthError(Exception):
    def __init__(self, message: str = "未登录", status: int = 401, code: str = "UNAUTHORIZED"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


def _sha256(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def issue_access(user: User) -> str:
    now = datetime.utcnow()
    return jwt.encode({
        "sub": str(user.id), "role": user.role, "typ": "access",
        "iat": now, "exp": now + timedelta(seconds=ACCESS_TTL),
        "jti": secrets.token_hex(8),
    }, JWT_SECRET, algorithm=JWT_ALG)


def decode_access(token: str) -> dict:
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALG])
    except jwt.ExpiredSignatureError as exc:
        raise AuthError("登录已过期，请刷新", 401, "TOKEN_EXPIRED") from exc
    except jwt.InvalidTokenError as exc:
        raise AuthError("凭证无效", 401, "TOKEN_INVALID") from exc
    if payload.get("typ") != "access":
        raise AuthError("凭证类型错误", 401, "TOKEN_INVALID")
    return payload


def issue_refresh(user: User, device_name: str = "web") -> str:
    raw = secrets.token_urlsafe(48)
    RefreshToken.create(user=user, token_hash=_sha256(raw), device_name=device_name[:64],
                        expires_at=datetime.utcnow() + timedelta(days=REFRESH_TTL_DAYS))
    return raw


def rotate_refresh(raw: str) -> tuple[User, str]:
    """刷新令牌一次性使用：校验→吊销旧→签发新（重放检测）。"""
    tok = RefreshToken.get_or_none(RefreshToken.token_hash == _sha256(raw))
    if not tok or tok.revoked or tok.expires_at < datetime.utcnow():
        raise AuthError("刷新令牌失效，请重新登录", 401, "REFRESH_INVALID")
    user = tok.user
    if not user.active:
        raise AuthError("账号已停用", 403, "ACCOUNT_DISABLED")
    tok.revoked = True
    tok.last_used_at = datetime.utcnow()
    tok.save()
    return user, issue_refresh(user, tok.device_name or "web")


def rotate_from_header(raw: str) -> tuple[User, str]:
    """Android：refresh 令牌全量替换，语义同 rotate_refresh。"""
    return rotate_refresh(raw)


def revoke_user_tokens(user: User) -> None:
    RefreshToken.update(revoked=True).where(
        (RefreshToken.user == user) & (RefreshToken.revoked == False)  # noqa: E712
    ).execute()


# ---------------------------------------------------------------- 请求身份
def current_user() -> Optional[User]:
    if "user" in g:
        return g.user
    uid = None
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        raw = auth[7:].strip()
        if raw.startswith("lab_"):
            # 长期设备 Key（Android 端首次配对后使用）
            user = ApiKey.owner(raw)
            if user and not user.active:
                raise AuthError("账号已停用", 403, "ACCOUNT_DISABLED")
            g.user = user
            return user
        uid = decode_access(raw).get("sub")
    else:
        # 浏览器 fetch 无法直接读 HttpOnly cookie，故也支持自定义头（值同 cookie）
        token = request.cookies.get(ACCESS_COOKIE) or request.headers.get("X-Access-Token")
        if token:
            uid = decode_access(token).get("sub")
    user = User.get_or_none(User.id == int(uid)) if uid else None
    if user and not user.active:
        raise AuthError("账号已停用", 403, "ACCOUNT_DISABLED")
    g.user = user
    return user


def current_user_soft() -> Optional[User]:
    """容错版 current_user：令牌过期/非法时返回 None 而不抛错（供登出等端点使用）。"""
    try:
        return current_user()
    except AuthError:
        return None


def role_required(*roles: str) -> Callable:
    def deco(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = current_user()
            if not user:
                return jsonify({"error": "请先登录", "code": "UNAUTHORIZED"}), 401
            if user.role not in roles:
                return jsonify({"error": "无权访问该资源", "code": "FORBIDDEN"}), 403
            g.user = user
            return fn(*args, **kwargs)
        return wrapper
    return deco


# ---------------------------------------------------------------- 管理员权限
# 普通管理员能进入的管理模块。超级管理员恒拥有全部，且能给别人改这一组开关。
ADMIN_PERMISSIONS = ("accounts", "experiments", "labs", "meta", "audit", "system")
# 新建普通管理员时的默认权限：系统运维涉及端口/密钥，默认不给。
DEFAULT_ADMIN_PERMISSIONS = ("accounts", "experiments", "labs", "meta", "audit")


def admin_permission_set(user: User | None) -> set[str]:
    """账号实际拥有的管理权限；非管理员为空集。"""
    if not user or user.role != "admin":
        return set()
    if getattr(user, "is_super", False):
        return set(ADMIN_PERMISSIONS)
    try:
        items = json.loads(getattr(user, "permissions", "") or "[]")
    except (TypeError, ValueError):
        return set()
    if not isinstance(items, list):
        return set()
    return {p for p in items if isinstance(p, str) and p in ADMIN_PERMISSIONS}


def has_admin_permission(user: User | None, perm: str) -> bool:
    return perm in admin_permission_set(user)


def normalize_admin_permissions(raw) -> list[str]:
    """去重 + 白名单：接口只接受已知权限 key，顺序按 ADMIN_PERMISSIONS 固定。

    raw 为 None 表示调用方没传，按新建普通管理员的默认值处理；
    非法输入抛 ValueError，由接口层翻成 400。
    """
    if raw is None:
        return list(DEFAULT_ADMIN_PERMISSIONS)
    if not isinstance(raw, list):
        raise ValueError("权限必须是数组")
    wanted = {p for p in raw if isinstance(p, str)}
    unknown = wanted - set(ADMIN_PERMISSIONS)
    if unknown:
        raise ValueError("包含未知权限: " + ", ".join(sorted(unknown)))
    return [p for p in ADMIN_PERMISSIONS if p in wanted]


def admin_perm_required(perm: str) -> Callable:
    """仅管理员，且必须拥有 perm（超级管理员恒通过）。"""
    def deco(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = current_user()
            if not user:
                return jsonify({"error": "请先登录", "code": "UNAUTHORIZED"}), 401
            if user.role != "admin":
                return jsonify({"error": "无权访问该资源", "code": "FORBIDDEN"}), 403
            if not has_admin_permission(user, perm):
                return jsonify({"error": "当前账号没有该管理权限", "code": "FORBIDDEN"}), 403
            g.user = user
            return fn(*args, **kwargs)
        return wrapper
    return deco


def teacher_admin_perm_required(perm: str) -> Callable:
    """教师恒通过；管理员需拥有 perm（教师/管理员共用的资源接口）。"""
    def deco(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = current_user()
            if not user:
                return jsonify({"error": "请先登录", "code": "UNAUTHORIZED"}), 401
            if user.role == "admin":
                if not has_admin_permission(user, perm):
                    return jsonify({"error": "当前账号没有该管理权限", "code": "FORBIDDEN"}), 403
            elif user.role != "teacher":
                return jsonify({"error": "无权访问该资源", "code": "FORBIDDEN"}), 403
            g.user = user
            return fn(*args, **kwargs)
        return wrapper
    return deco


def set_auth_cookies(resp, access: str, refresh: str):
    resp.set_cookie(ACCESS_COOKIE, access, httponly=True, samesite="Lax",
                    secure=COOKIE_SECURE, max_age=ACCESS_TTL, path="/")
    resp.set_cookie(REFRESH_COOKIE, refresh, httponly=True, samesite="Lax",
                    secure=COOKIE_SECURE, max_age=REFRESH_TTL_DAYS * 86400,
                    path="/api/auth")
    return resp


def clear_auth_cookies(resp):
    resp.delete_cookie(ACCESS_COOKIE, path="/")
    resp.delete_cookie(REFRESH_COOKIE, path="/api/auth")
    return resp
