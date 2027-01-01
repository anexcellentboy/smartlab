"""录制：Android / 浏览器分片上传 → 服务端按 seq 排序合并 → 下载回放。

设计：
- 分片 5s 一段（可调），每片带 seq，幂等：同 seq 重传覆盖不重复
- 上传后写 Recording 记录（v2 表）；全部片段到齐可合并为单文件
- 文件存放在 <数据目录>/media/ 下（便携版：数据统一放 data/，随目录搬走）
  早期版本写死在 server/static 里，打包后那是只读的 _internal，写不进去
"""
from __future__ import annotations

import hashlib
import io
import os
import uuid
from datetime import datetime

from flask import Blueprint, Response, g, jsonify, request, send_file

from .. import storage
from ..errors import BizError
from ..models import Recording, Session, StudentSession
from ..security import role_required
from .common import body, q_int

bp = Blueprint("api_media", __name__, url_prefix="/api/media")

# 录像与抽帧都落在 <数据目录>/media 下；管理员开启外部存储后，新文件写到
# 对象存储，本机不再落一份。读写统一走 storage 层，本模块不关心文件在哪。
REC_DIR = os.path.join(storage.local_root(), "recordings")
FRAME_DIR = os.path.join(storage.local_root(), "frames")
os.makedirs(REC_DIR, exist_ok=True)
os.makedirs(FRAME_DIR, exist_ok=True)
MAX_CHUNK = int(os.getenv("MAX_CHUNK_MB", "16")) * 1024 * 1024


def _send_object(key: str, mimetype: str, missing: str = "文件不存在"):
    """统一的文件响应：本地有就直接 send_file（支持 Range），否则从存储后端取。"""
    path = storage.local_path(key)
    if os.path.isfile(path):
        return send_file(path, mimetype=mimetype, conditional=True)
    try:
        data, ctype = storage.get_bytes(key)
    except storage.StorageError:
        raise BizError(missing, 404, "NOT_FOUND")
    return send_file(io.BytesIO(data), mimetype=mimetype or ctype, conditional=True)


def _check_member(sid: int, user) -> Session:
    s = Session.get_or_none(Session.id == sid)
    if not s:
        raise BizError("实验课不存在", 404, "NOT_FOUND")
    if user.role == "admin" or s.teacher_id == user.id:
        return s
    if user.role == "student" and StudentSession.select().where(
            (StudentSession.session == s) & (StudentSession.student == user)).exists():
        return s
    raise BizError("无权访问该实验录像", 403, "FORBIDDEN")


@bp.post("/sessions/<int:sid>/chunks")
@role_required("student", "teacher")
def upload_chunk(sid: int):
    """multipart: file=分片, 表单字段 seq / kind / final / duration_ms"""
    s = _check_member(sid, g.user)
    f = request.files.get("file")
    if not f:
        raise BizError("缺少文件", 400, "VALIDATION")
    try:
        seq = int(request.form.get("seq", "-1"))
    except ValueError:
        raise BizError("seq 必须为整数", 400, "VALIDATION")
    if seq < 0 or seq > 100000:
        raise BizError("seq 越界", 400, "VALIDATION")
    kind = (request.form.get("kind") or "video")[:16]
    blob = f.read()
    if len(blob) > MAX_CHUNK:
        raise BizError("分片过大", 413, "PAYLOAD_TOO_LARGE")
    digest = hashlib.sha256(blob).hexdigest()
    name = f"s{sid}_u{g.user.id}_k{kind}_n{seq:05d}.webm"
    try:
        storage.put_bytes(f"recordings/{name}", blob, f.mimetype or "video/webm")
    except storage.StorageError as exc:
        raise BizError(f"录像保存失败：{exc}", 503, "STORAGE_UNAVAILABLE")
    existing = Recording.get_or_none(Recording.session == s, Recording.student == g.user,
                                     Recording.filename == name)
    if existing:
        existing.size = len(blob)
        existing.uploaded_at = datetime.utcnow()
        existing.save()
        rec = existing
    else:
        rec = Recording.create(session=s, student=g.user, filename=name,
                               mime=f.mimetype or "video/webm", size=len(blob),
                               duration=(int(request.form.get("duration_ms") or 0) / 1000.0))
    return jsonify({"chunk": {"id": rec.id, "seq": seq, "sha256": digest, "size": len(blob)}}), 201


@bp.get("/recordings/<int:rid>")
@role_required("student", "teacher", "admin")
def get_recording(rid: int):
    r = Recording.get_or_none(Recording.id == rid)
    if not r:
        raise BizError("录像不存在", 404, "NOT_FOUND")
    _check_member(r.session_id, g.user)
    return _send_object(f"recordings/{r.filename}", r.mime or "video/webm", "录像文件缺失")


@bp.get("/sessions/<int:sid>/recordings")
@role_required("student", "teacher", "admin")
def list_recordings(sid: int):
    _check_member(sid, g.user)
    q = Recording.select().where(Recording.session == sid)
    if g.user.role == "student":
        q = q.where(Recording.student == g.user)
    return jsonify({"items": [{"id": r.id, "student_id": r.student_id,
                               "student_name": r.student.display_name,
                               "seq": int(r.filename.split("_n")[-1].split(".")[0] or 0),
                               "size": r.size, "duration": r.duration,
                               "url": f"/api/media/recordings/{r.id}",
                               "uploaded_at": r.uploaded_at.isoformat()} for r in q]})


@bp.get("/frames/<path:name>")
@role_required("student", "teacher", "admin")
def get_frame(name: str):
    # 防目录穿越
    if "/" in name or "\\" in name or ".." in name:
        raise BizError("非法文件名", 400, "VALIDATION")
    return _send_object(f"frames/{name}", "image/jpeg", "帧不存在")
