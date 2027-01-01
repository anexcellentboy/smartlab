"""认证：登录 / 刷新 / 登出 / 当前用户 / 修改密码。

令牌策略：
- access + refresh 都放 HttpOnly cookie，JS 不可读
- refresh 一次性轮换，重放即失效

> 历史上曾为原生客户端（Android）在响应体额外返回令牌。该形态已下线，只保留
> 浏览器一种客户端，令牌一律走 cookie —— 少一条分支，就少一处「令牌可能进日志
> 或被前端脚本读到」的入口。
"""
from __future__ import annotations

from flask import Blueprint, g, jsonify, request

from ..errors import BizError
from ..models import User
from ..security import (clear_auth_cookies, current_user, current_user_soft, issue_access,
                        issue_refresh, revoke_user_tokens, role_required, rotate_refresh,
                        set_auth_cookies)
from .common import body, require, user_view

bp = Blueprint("api_auth", __name__, url_prefix="/api/auth")

_LOCK_WINDOW = {}


def _device_name() -> str:
    """刷新令牌上记录来源设备，便于「我的登录设备」排查。

    只用于审计展示，不参与授权判断。
    """
    return request.headers.get("X-Device-Name", request.user_agent.string or "web")[:64]


def _throttle(username: str) -> None:
    """登录失败节流：同用户名 5 分钟内连续失败 8 次即冷却（内存级，单进程足够）。"""
    import time
    now = time.time()
    rec = _LOCK_WINDOW.get(username)
    if rec and rec[1] > now and rec[0] >= 8:
        raise BizError("尝试次数过多，请 5 分钟后再试", 429, "RATE_LIMITED")


def _fail(username: str) -> None:
    import time
    cnt, until = _LOCK_WINDOW.get(username, (0, 0))
    _LOCK_WINDOW[username] = (cnt + 1, time.time() + 300)


@bp.post("/login")
def login():
    data = body()
    require(data, "username", "password")
    username = str(data["username"]).strip()
    _throttle(username)
    u = User.get_or_none(User.username == username)
    if not u or not u.check_password(str(data["password"])):
        _fail(username)
        raise BizError("用户名或密码错误", 401, "UNAUTHORIZED")
    if not u.active:
        raise BizError("账号已停用，请联系管理员", 403, "FORBIDDEN")
    access = issue_access(u)
    refresh = issue_refresh(u, device_name=_device_name())
    g.uid = u.id
    resp = jsonify({"user": user_view(u), "token_type": "Bearer"})
    set_auth_cookies(resp, access, refresh)
    return resp


@bp.post("/refresh")
def refresh():
    """刷新令牌一次性轮换。令牌只走 cookie，不接受 URL 查询参数（不进日志与浏览器历史）。"""
    auth = request.headers.get("Authorization", "")
    # 显式 Bearer 优先：换新令牌时不会把旧 cookie 一起覆盖/绕过
    raw = auth[7:].strip() if auth.startswith("Bearer ") else request.cookies.get("lab_rt")
    if not raw and request.is_json:
        # 兼容显式 JSON 传参（第三方 SDK），仍拒绝 URL 查询参数
        raw = (request.get_json(silent=True) or {}).get("refresh_token") or ""
    if not raw:
        raise BizError("缺少刷新令牌", 401, "REFRESH_INVALID")
    u, new_refresh = rotate_refresh(raw)
    access = issue_access(u)
    g.uid = u.id
    resp = jsonify({"user": user_view(u)})
    set_auth_cookies(resp, access, new_refresh)
    return resp


@bp.post("/logout")
def logout():
    """退出登录。

    默认吊销该账号的全部刷新令牌（换手机/换浏览器都失效）。`scope=device` 只清
    本机 Cookie，留给实验室专用端这类公用设备：换学生登录时不能把学生自己手机
    上的登录一起踢下线。
    """
    # 登出必须能容忍过期/无令牌：否则清理 cookie 也会失败
    u = current_user_soft()
    only_device = str(body().get("scope") or request.args.get("scope") or "") == "device"
    if u and not only_device:
        revoke_user_tokens(u)
    resp = jsonify({"ok": True})
    return clear_auth_cookies(resp)


@bp.get("/me")
@role_required("admin", "teacher", "student")
def me():
    return jsonify({"user": user_view(g.user)})


@bp.post("/password")
@role_required("admin", "teacher", "student")
def change_password():
    data = body()
    require(data, "old_password", "new_password")
    u = g.user
    if not u.check_password(str(data["old_password"])):
        raise BizError("原密码不正确", 400, "VALIDATION")
    if len(str(data["new_password"])) < 8:
        raise BizError("新密码至少 8 位", 400, "VALIDATION")
    if str(data["new_password"]) == str(data["old_password"]):
        raise BizError("新密码不能与原密码相同", 400, "VALIDATION")
    u.set_password(str(data["new_password"]))
    u.save()
    # 改密后吊销全部旧刷新令牌：其它设备必须重新登录
    revoke_user_tokens(u)
    return clear_auth_cookies(jsonify({"ok": True, "message": "密码已更新，请重新登录"}))
