"""实时推送通道：WebSocket 房间广播 + 离线事件队列。

为什么不是纯轮询：教师端要「实时查看关键点状况」和「危险强提醒」，
轮询（v2 用的 3s /student/messages）在危险场景下延迟不可接受。
设计：
- 进程内房间表 room -> {sid: queue}
- 客户端断开后事件进入「离线队列」（有长度上限），重连时按 since 补发
- 单进程部署够用；多进程时把 broadcast 换成 Redis pub/sub 即可（接口不变）
"""
from __future__ import annotations

import json
import logging
import queue
import threading
import time
from collections import defaultdict, deque
from typing import Any, Deque, Dict, Set

log = logging.getLogger("lab.hub")

MAX_BACKLOG = 300


class Hub:
    def __init__(self) -> None:
        # 用标准库 queue.Queue：Flask 是同步栈，SSE 在独立线程里消费，
        # asyncio.Queue 的 get(timeout=) 语义不匹配（曾导致 SSE 直接断流）。
        self._rooms: Dict[str, Set[queue.Queue]] = defaultdict(set)
        self._backlog: Dict[str, Deque[dict]] = defaultdict(lambda: deque(maxlen=MAX_BACKLOG))
        self._seq: Dict[str, int] = defaultdict(int)
        self._lock = threading.Lock()

    # ---------------- 订阅 ----------------
    def subscribe(self, room: str, since: int = 0) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=500)
        with self._lock:
            self._rooms[room].add(q)
        # 补发断线期间的事件
        for ev in list(self._backlog.get(room, [])):
            if ev.get("seq", 0) > since:
                try:
                    q.put_nowait(ev)
                except queue.Full:
                    break
        return q

    def unsubscribe(self, room: str, q: queue.Queue) -> None:
        with self._lock:
            self._rooms.get(room, set()).discard(q)

    def room_size(self, room: str) -> int:
        return len(self._rooms.get(room, ()))

    # ---------------- 发布 ----------------
    def publish(self, room: str, event_type: str, data: dict[str, Any]) -> dict:
        with self._lock:
            self._seq[room] += 1
            ev = {"type": event_type, "seq": self._seq[room], "ts": int(time.time() * 1000), "data": data}
            self._backlog[room].append(ev)
            targets = list(self._rooms.get(room, ()))
        for q in targets:
            try:
                q.put_nowait(ev)
            except queue.Full:
                log.warning("hub queue full, dropping event room=%s", room)
        emit_socketio(room, event_type, data)
        return ev

    def publish_threadsafe(self, room: str, event_type: str, data: dict[str, Any]) -> None:
        """Flask 请求线程里发布；queue.Queue 本身线程安全，无需切事件循环。"""
        self.publish(room, event_type, data)


hub = Hub()

# Socket.IO 桥：init 时注册，Hub.publish 时同步投递到房间（Web 端主通道）。
# 不注册时（纯 SSE / 测试）只入 backlog，行为不变。
_socketio_bridge = None


def bind_socketio(sio) -> None:
    global _socketio_bridge
    _socketio_bridge = sio


def emit_socketio(room: str, event_type: str, data: dict) -> None:
    if _socketio_bridge is None:
        return
    try:
        _socketio_bridge.emit(event_type, data, to=room)
    except Exception as exc:  # 广播失败不能影响业务请求
        log.warning("socketio emit failed room=%s err=%s", room, exc)

# 房间命名与 Socket.IO 保持一致（ws.allowed_rooms），hub 与 WS 共用同一套房间
TEACHER_ROOM = "teacher:{tid}"
SESSION_ROOM = "session:{sid}"
STUDENT_ROOM = "student:{uid}"


def teacher_room(tid: int) -> str:
    return TEACHER_ROOM.format(tid=tid)


def session_room(sid: int) -> str:
    return SESSION_ROOM.format(sid=sid)


def student_room(uid: int) -> str:
    return STUDENT_ROOM.format(uid=uid)


def to_teacher(tid: int, event_type: str, data: dict) -> None:
    hub.publish_threadsafe(teacher_room(tid), event_type, data)


def to_session(sid: int, event_type: str, data: dict) -> None:
    hub.publish_threadsafe(session_room(sid), event_type, data)


def to_student(uid: int, event_type: str, data: dict) -> None:
    hub.publish_threadsafe(student_room(uid), event_type, data)


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)
