"""WebSocket 之外的第二通道：SSE 事件流（用于教师端看板兜底、浏览器不支持 ws 时）。

同一套后端事件 → SSE 推送，前端可按需选择传输方式。
"""
from __future__ import annotations

import json
import queue
import time

from flask import Blueprint, Response, g, request, stream_with_context

from ..errors import BizError
from ..models import Session
from ..realtime import hub, session_room, teacher_room
from ..security import role_required

bp = Blueprint("api_ws", __name__, url_prefix="/api/stream")


@bp.get("/teacher")
@role_required("teacher", "admin")
def teacher_stream():
    since = int(request.args.get("since") or 0)
    room = teacher_room(g.user.id)
    return _sse(room, since)


@bp.get("/sessions/<int:sid>")
@role_required("teacher", "student", "admin")
def session_stream(sid: int):
    s = Session.get_or_none(Session.id == sid)
    if not s:
        raise BizError("实验课不存在", 404, "NOT_FOUND")
    if g.user.role == "student" and s.teacher_id != g.user.teacher_id:
        raise BizError("无权订阅", 403, "FORBIDDEN")
    if g.user.role == "teacher" and s.teacher_id != g.user.id:
        raise BizError("无权订阅", 403, "FORBIDDEN")
    since = int(request.args.get("since") or 0)
    return _sse(session_room(sid), since)


def _sse(room: str, since: int) -> Response:
    q = hub.subscribe(room, since=since)

    def gen():
        yield "retry: 3000\n\n"
        yield f"event: ready\ndata: {json.dumps({'room': room})}\n\n"
        last_beat = time.time()
        try:
            while True:
                try:
                    ev = q.get(timeout=15)
                    yield f"event: {ev['type']}\ndata: {json.dumps({'seq': ev['seq'], 'ts': ev['ts'], 'data': ev['data']}, ensure_ascii=False)}\n\n"
                except queue.Empty:
                    yield ": ping\n\n"
                if time.time() - last_beat > 20:
                    last_beat = time.time()
                    yield ": keepalive\n\n"
        finally:
            hub.unsubscribe(room, q)

    return Response(stream_with_context(gen()), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no",
                             "Connection": "keep-alive"})
