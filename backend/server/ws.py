"""Socket.IO 实时通道。

房间约定：
  teacher:{teacher_id}   教师端（含强提醒、学生状态推送）
  session:{session_id}   某次实验课（教师+学生）
  student:{user_id}      单个学生（下发命令：强提醒/暂停/恢复）

事件（服务端 → 客户端）：
  session.record    查验点判定更新
  session.alert     告警（sos/danger/help）
  session.alert_ack 教师已处理
  session.state     会话状态（live/paused/ended）
  session.join      学生在线上线
  command           下发给端侧的命令
  notify            站内通知
客户端 → 服务端：
  subscribe {rooms:[...]} ；接 on_connect 时按角色自动订阅所需房间
"""
from __future__ import annotations

import logging
import os

from flask import Flask, request

try:
    from flask_socketio import SocketIO, join_room, leave_room, emit
    HAS_SOCKETIO = True
except Exception:  # pragma: no cover - 未安装时降级为纯 REST + 轮询
    HAS_SOCKETIO = False
    SocketIO = None

from .security import AuthError, decode_access
from .models import User

log = logging.getLogger("lab.ws")
socketio = None


def _user_from_token(token: str | None) -> User | None:
    if not token:
        return None
    try:
        payload = decode_access(token)
    except AuthError:
        return None
    if payload.get("typ") not in (None, "access"):
        return None
    return User.get_or_none(User.id == int(payload["sub"]))


def allowed_rooms(user: User) -> list[str]:
    from .models import Session, StudentSession
    rooms = [f"user:{user.id}"]
    if user.role == "teacher":
        rooms.append(f"teacher:{user.id}")
    if user.role == "student":
        rooms.append(f"student:{user.id}")
    if user.role in ("teacher", "student"):
        q = Session.select().where(Session.status == "live")
        if user.role == "teacher":
            q = q.where(Session.teacher == user)
        else:
            ids = [ss.session_id for ss in StudentSession.select().where(StudentSession.student == user)]
            q = q.where(Session.id.in_(ids or [0]))
        rooms.extend(f"session:{s.id}" for s in q)
    if user.role == "admin":
        rooms.append("admin")
    return rooms


_ORIGINS_CACHE: dict[str, list[str]] = {}


def _allowed_origins(app: Flask) -> list[str]:
    """WS / Socket.IO 握手的来源白名单。

    局域网里教师机 IP 因环境而异，写死列表会让同源握手被拒（现象：WS 一直降级到 SSE）。
    这里放行「显式配置的来源 + 本服务自身地址」，但仍不使用通配 '*'。
    LAN_ANY_ORIGIN=1 仅在完全隔离的教室网段里临时放开。
    """
    import socket

    if os.getenv("LAN_ANY_ORIGIN", "0") == "1":
        return "*"
    if "list" in _ORIGINS_CACHE:
        return _ORIGINS_CACHE["list"]
    origins = [o.strip() for o in os.getenv(
        "CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",") if o.strip()]
    port = os.getenv("LAB_PORT", "5055")
    hosts = {"127.0.0.1", "localhost", os.getenv("LAN_HOSTNAME", socket.gethostname())}
    try:
        hosts.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    for h in hosts:
        if h:
            origins += [f"http://{h}", f"http://{h}:{port}"]
            origins += [f"https://{h}", f"https://{h}:{port}"]
    _ORIGINS_CACHE["list"] = origins
    return origins


def init_socketio(app: Flask):
    global socketio
    if not HAS_SOCKETIO:
        log.warning("flask-socketio 未安装：实时通道降级为轮询（前端自动降级）")
        return None

    socketio = SocketIO(app, cors_allowed_origins=_allowed_origins(app),
                        async_mode=os.getenv("SOCKETIO_ASYNC_MODE", "threading"),
                        logger=False, engineio_logger=False)

    # 房间命名与 hub 一致（teacher:1 / session:3 / student:5），业务侧只需发布到 hub
    from .realtime import bind_socketio
    bind_socketio(socketio)

    def _cookie_user() -> User | None:
        """Web 端：握手请求同源自动带 HttpOnly cookie，无需把令牌暴露给 JS。"""
        raw = request.cookies.get("lab_at")
        if not raw:
            return None
        try:
            payload = decode_access(raw)
        except AuthError:
            return None
        return User.get_or_none(User.id == int(payload["sub"]))

    @socketio.on("connect")
    def _connect(auth):
        token = (auth or {}).get("token") if isinstance(auth, dict) else None
        token = token or request.args.get("token")
        user = _user_from_token(token) or _cookie_user()
        if not user or not user.active:
            # false → 客户端收到 40{"message":"Connection rejected by server"}，前端据此降级 SSE
            return False
        join_room(f"user:{user.id}")
        for room in allowed_rooms(user):
            join_room(room)
        emit("ready", {"user_id": user.id, "role": user.role, "rooms": allowed_rooms(user)})

    @socketio.on("subscribe")
    def _subscribe(data):
        token = (data or {}).get("token")
        user = _user_from_token(token) or None
        rooms = (data or {}).get("rooms") or []
        allowed = set(allowed_rooms(user)) if user else set()
        for room in rooms:
            if room in allowed:
                join_room(room)
                emit("subscribed", {"room": room})

    @socketio.on("unsubscribe")
    def _unsubscribe(data):
        for room in (data or {}).get("rooms") or []:
            leave_room(room)

    @socketio.on("ping")
    def _ping():
        emit("pong", {"t": request.args.get("t")})

    return socketio
