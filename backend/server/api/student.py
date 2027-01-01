"""学生端 API：加入实验、端侧提示词下发、判定上报、抽取帧证据、告警、命令回执、复盘、语音问答、数字人指导。"""
from __future__ import annotations

import base64
import io
import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timedelta

from flask import Blueprint, g, jsonify, request, send_file

from .. import services as svc
from .. import services_preview as preview_svc
from .. import storage
from ..errors import BizError
from ..models import (Event, Experiment, Recording, Review, Session,
                      StudentSession, User)
from ..security import role_required
from .common import body, q_int, require, user_view

log = logging.getLogger("lab.api.student")

bp = Blueprint("api_student", __name__, url_prefix="/api/student")

# 语音问答节奏闸：模型一次要跑 1~5 秒，学生连点会把队列塞满、也烧钱
ASK_MIN_INTERVAL = float(os.getenv("ASK_MIN_INTERVAL_S", "2"))
_ask_lock = threading.Lock()
_ask_last: dict[tuple[int, int], float] = {}

# 服务端合成节奏闸：40 人同班时一条告警会让 40 个浏览器同时来取音频，
# 1.2 秒间隔既听不出延迟，也不会把音频服务的并发打满。
TTS_MIN_INTERVAL = float(os.getenv("TTS_MIN_INTERVAL_S", "1.2"))
_tts_lock = threading.Lock()
_tts_last: dict[int, float] = {}

# 数字人指导节奏闸：一条讲解要跑一次模型（external 时还要再跑一次渲染），
# 自动触发（查验失败/危险）与学生连点步骤按钮叠加时最容易把服务打满。
GUIDE_MIN_INTERVAL = float(os.getenv("DIGITAL_GUIDE_MIN_INTERVAL_S", "1.5"))
_guide_lock = threading.Lock()
_guide_last: dict[tuple[int, int], float] = {}


def _session_for(student: User, sid: int) -> StudentSession:
    ss = StudentSession.get_or_none(StudentSession.session_id == sid, StudentSession.student == student)
    if not ss:
        raise BizError("未加入该实验课", 403, "FORBIDDEN")
    return ss


def _voice_spec() -> dict:
    """语音能力声明（可选能力，配置在「系统运维 → 语音 API」）。

    asr: server / browser / off；tts: server / browser / none。
    前端据此决定：麦克风走服务端还是浏览器、朗读用服务端音频还是浏览器语音、
    以及是否渲染「问 AI」入口。
    """
    try:
        from ..launcher import audioapi
        cfg = audioapi.load_config()
        return {"enabled": cfg.enabled,
                "asr": audioapi.asr_mode(cfg),
                "tts": audioapi.tts_mode(cfg)}
    except Exception:                              # 配置坏了也不能让 brief 500
        return {"enabled": False, "asr": "off", "tts": "none"}


def _voice_disabled() -> bool:
    try:
        from ..launcher import audioapi
        return not audioapi.load_config().enabled
    except Exception:
        return False


def _digital_human_spec() -> dict:
    """数字人能力声明（可选能力，配置在「系统运维 → 数字人」）。

    只下发渲染必需的开关与形象 id，绝不下发外部服务地址与密钥；
    配置坏了也不能让 brief 500 —— 学生端按「未开启」静默隐藏面板即可。
    """
    try:
        from ..launcher import digitalhumanapi
        return digitalhumanapi.spec()
    except Exception:
        return {"enabled": False, "name": "", "avatar": "teacher",
                "provider": "builtin", "proactive": False, "speak": False}


def _audio_model(kind: str) -> str:
    """`tts` / `asr` 的模型名（供老客户端兼容字段使用）。"""
    try:
        from ..launcher import audioapi
        cfg = audioapi.load_config()
        return cfg.tts_model if kind == "tts" else cfg.asr_model
    except Exception:
        return ""


# 提问附带的画面帧上限：再多也只是拖慢模型，看操作趋势 4~6 帧足够
MAX_ASK_FRAMES = 6
# 单帧 base64 字符数上限（约 900KB 图像）；超出视为异常入参直接丢弃
MAX_ASK_FRAME_CHARS = 1_200_000


def _ask_frames(payload: dict) -> list:
    """取出提问附带的画面帧（学生端采集缓冲里的 base64 data URL 列表）。

    两种入参形态：JSON 请求直接是数组；multipart 上传录音时是 JSON 字符串字段。
    解析失败/超限只做忽略或截断 —— 画面是锦上添花，不能因为它让整条提问 400。
    """
    raw = payload.get("frames")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return []
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        if not isinstance(item, str):
            continue
        s = item.strip()
        if not s or len(s) > MAX_ASK_FRAME_CHARS:
            continue
        out.append(s)
    return out[:MAX_ASK_FRAMES]


def _ask_gate(user_id: int, sid: int) -> None:
    """同一学生同一节课的提问最小间隔（语音问答一次要跑数秒）。"""
    key = (user_id, sid)
    now = time.monotonic()
    with _ask_lock:
        # 顺手清掉过期键，避免长期运行后字典无限增长
        if len(_ask_last) > 512:
            for k in [k for k, ts in _ask_last.items() if now - ts > 60]:
                _ask_last.pop(k, None)
        # 用 None 而不是 0 作为「没问过」：monotonic 的起点不保证大于间隔，
        # 在部分环境（容器/刚启动）里会小于 2 秒，首次提问会被误判成太频繁。
        last = _ask_last.get(key)
        if last is not None and now - last < ASK_MIN_INTERVAL:
            raise BizError("提问太频繁，请稍后再试", 429, "RATE_LIMITED")
        _ask_last[key] = now


def _tts_gate(user_id: int) -> None:
    """同一学生两次合成的最小间隔：告警连发时不要把音频服务打成重试风暴。"""
    now = time.monotonic()
    with _tts_lock:
        if len(_tts_last) > 1024:
            for k in [k for k, ts in _tts_last.items() if now - ts > 60]:
                _tts_last.pop(k, None)
        last = _tts_last.get(user_id)
        if last is not None and now - last < TTS_MIN_INTERVAL:
            raise BizError("朗读请求太频繁", 429, "RATE_LIMITED")
        _tts_last[user_id] = now


def _guide_gate(user_id: int, sid: int) -> None:
    """同一学生同一节课两条讲解的最小间隔（自动触发 + 手动点步骤共用一个闸）。"""
    key = (user_id, sid)
    now = time.monotonic()
    with _guide_lock:
        if len(_guide_last) > 512:
            for k in [k for k, ts in _guide_last.items() if now - ts > 60]:
                _guide_last.pop(k, None)
        last = _guide_last.get(key)
        if last is not None and now - last < GUIDE_MIN_INTERVAL:
            raise BizError("讲解太频繁，请稍后再试", 429, "RATE_LIMITED")
        _guide_last[key] = now


def _adaptive_interval(base_ms: int) -> int:
    """按队列实测吞吐把上传间隔放宽到「算得过来」的节奏。

    思路：容量是一条等式，不是拍脑袋的数字。
        需要的帧率 = 在线人数 ÷ 上传间隔
        能提供的帧率 = 实测 fps（见 infer_queue.snapshot）
    若需要的 > 能提供的，说明这批帧注定有一部分白传（会被拒/被顶替）。
    与其让一部分学生一直被丢（体感「AI 不理我」、公平性也差），
    不如把间隔调到刚好够所有人轮流被判定：新间隔 = 人数 ÷ fps。

    边界：
      - 只在压力明显过剩时上调（>1.15 倍），避免抖动；
      - 上限 MAX_INTERVAL_MS，否则机器太弱时学生会等到失去耐心；
      - 队列空/没有历史数据时保持 base，不做任何猜测。
    """
    max_ms = int(os.getenv("UPLOAD_INTERVAL_MAX_MS", "4000"))
    try:
        from ..infer_queue import queue as _q
        snap = _q().snapshot()
    except Exception:
        return base_ms
    fps = snap.get("fps") or 0
    inflight = (snap.get("computing") or 0) + (snap.get("queued") or 0)
    if fps <= 0 or inflight <= 0:
        return base_ms
    online = max(inflight, 1)
    needed = online / fps * 1000            # 让这批人各判一次需要的间隔
    if needed <= base_ms * 1.15:
        return base_ms
    return int(min(max_ms, max(base_ms, needed)))


@bp.get("/experiments")
@role_required("student")
def my_experiments():
    """学生可见实验 = 本班老师的实验 + 老师推送给我的实验。

    v2 无 publish 字段，老师创建的实验即视为已发布；实验库全校共享后，
    老师还可以把同事的实验推荐给自己班（见 services_preview），
    被推荐的实验会并进这份列表，并带 `preview` 字段说明是谁推荐的、留了什么话。
    """
    previews = preview_svc.student_preview_map(g.user)
    if not g.user.teacher_id and not previews:
        return jsonify({"items": []})

    own = list(Experiment.select().where(
        (Experiment.teacher == g.user.teacher_id) & Experiment.deleted_at.is_null())) \
        if g.user.teacher_id else []
    own_ids = {e.id for e in own}
    missing = [eid for eid in previews if eid not in own_ids]
    extra = list(Experiment.select().where(
        Experiment.id.in_(missing) & Experiment.deleted_at.is_null())) if missing else []
    # 新实验在前；被推荐的实验不会因为不是自己老师建的而沉底
    exps = sorted(own + extra, key=lambda e: e.id, reverse=True)

    # 「进行中」只认本班老师开的课：被推荐的实验若正好别班在上的，学生也不该看到入口
    live = {s.experiment_id: s for s in Session.select().where(
        Session.status == "live",
        Session.teacher == g.user.teacher_id,
        Session.experiment.in_([e.id for e in exps]))} if exps else {}
    items = []
    for e in exps:
        item = svc.experiment_view(e, viewer=g.user)
        item["live_session"] = svc.session_view(live[e.id], include_code=False) if e.id in live else None
        item["preview"] = previews.get(e.id)
        items.append(item)
    return jsonify({"items": items})


@bp.post("/experiments/<int:eid>/preview-read")
@role_required("student")
def preview_read(eid: int):
    """学生打开预习详情后标记已读（只影响自己那一条，不碰别人的推送）。"""
    preview_svc.mark_read(g.user, eid)
    return jsonify({"ok": True})


@bp.get("/sessions/live")
@role_required("student")
def live_sessions():
    """局域网内当前可加入的实验课（对应教师的 live 会话）。"""
    tid = g.user.teacher_id
    if not tid:
        return jsonify({"items": []})
    items = [svc.session_view(s) for s in Session.select().where(Session.teacher == tid,
                                                                 Session.status == "live")]
    return jsonify({"items": items})


@bp.post("/sessions/<int:sid>/join")
@role_required("student")
def join(sid: int):
    """加入实验课。

    `seat_label` + `lab_id` 是实验室专用端（常驻设备）带上的设备位置：座位由
    设备决定，入课时一并占座。普通浏览器不传这两个字段，流程与以前完全一致。
    """
    data = body()
    s = Session.get_or_none(Session.id == sid, Session.status == "live")
    if not s:
        raise BizError("实验课不存在或已结束", 404, "NOT_FOUND")
    if s.teacher_id != g.user.teacher_id:
        raise BizError("该实验课不属于你的班级", 403, "FORBIDDEN")
    if data.get("passcode") and s.passcode and str(data["passcode"]) != s.passcode:
        raise BizError("课堂口令错误", 403, "FORBIDDEN")
    from .. import services_lab as lab_svc
    # 先校验设备座位再入课：座位已被别人占用时，不该先留下一条「课里有人、座位上没人」的记录
    lab_svc.check_device_seat(s, g.user, data.get("lab_id"), data.get("seat_label"))
    ss, created = StudentSession.get_or_create(
        session=s, student=g.user, defaults={"status": "idle"})
    if not created and ss.status == "done":
        ss.status = "idle"
    if data.get("device_name") or data.get("device_model"):
        ss.device_name = str(data.get("device_name", ""))[:64]
        ss.device_model = str(data.get("device_model", ""))[:64]
    ss.save()
    seat = lab_svc.bind_device_seat(s, g.user, data.get("lab_id"), data.get("seat_label"))
    from ..realtime import to_session
    to_session(s.id, "session.join", {"student_id": g.user.id,
                                      "name": g.user.display_name or g.user.username})
    return jsonify({"session": svc.session_view(s), "student_session_id": ss.id,
                    "seat": seat})


@bp.get("/sessions/<int:sid>/brief")
@role_required("student")
def brief(sid: int):
    """采集端所需的一切。

    两种形态下发的"指令"不同，这是本系统最重要的架构分界：
      - server（默认）：学生端**不加载模型**，只按 tvfps 抽帧 → POST /frames/infer；
        模型在服务器上跑，判定经 WS 的 infer.result 推回。
      - local_edge：学生端本地加载模型，服务端下发 prompt + checkpoint_schema，端侧判定。
    """
    ss = _session_for(g.user, sid)
    s = ss.session
    e = s.experiment
    points = json.loads(e.checkpoints or "[]")
    danger = json.loads(e.danger_rules or "[]")
    from ..infer import build_edge_prompt, INFER_MODE
    done = ss.get_cp()
    focus = [c["id"] for c in points if done.get(c.get("id")) != "pass"][:3]
    mode = INFER_MODE
    voice = _voice_spec()
    value_side = {
        "infer_mode": mode,
        # 本节课是否开启 AI 实时查验（开课选项，不是实验属性）。
        # 关闭时学生端照常录像/采集，但不再送检，服务端也会拒收（见 frames/infer）。
        "ai_auto_check": bool(getattr(s, "ai_auto_check", True)),
        # 是否需要在学生设备上加载模型
        "edge_model_required": mode == "local_edge" and bool(getattr(s, "ai_auto_check", True)),
        "vision_model": os.getenv("VISION_MODEL", ""),
        # 服务端 TTS 模型名（未配置时为空；老客户端用它判断「有没有服务端合成」）
        "tts_model": _audio_model("tts") if voice["tts"] == "server" else "",
        # 可选的语音能力：识别/朗读走服务端还是浏览器，是否整体开启
        "voice": voice,
        # 可选的数字人指导：enabled=false 时学生端整块面板不渲染
        "digital_human": _digital_human_spec(),
        "tvfps": float(os.getenv("CAPTURE_FPS", "10")),      # 0.1s 抽帧
        # 服务端模式下学生端的送检节流：局域网上传一帧 ~40KB，1.5s 一次足够
        "upload_interval_ms": int(os.getenv("UPLOAD_INTERVAL_MS", "1500")),
        "l2_interval_ms": int(os.getenv("L2_INTERVAL_MS", "800")),
        "max_image_slice": 1,
        "focus_ids": focus,
        "checkpoint_schema": points,
        "danger_rules": danger,
    }
    if mode == "local_edge":
        value_side["prompt"] = build_edge_prompt(points, danger, focus)
        value_side["system"] = "你是实验室安全助教，只输出 JSON。"
    else:
        # 服务端推理不需要端侧提示词：不下发，避免误以为端上要跑模型
        value_side["prompt"] = ""
        value_side["system"] = ""
        # 上传间隔按当前队列压力自适应。
        # 为什么不在后端硬丢帧：CPU 机型（如 i5-13500H）算力只够每秒判 8~16 帧，
        # 40 人 × 1.5 秒 = 26.7 帧/秒 必然有一部分帧被丢。硬丢的结果是
        # 「一部分人一直在被判、另一部分人几乎轮不到」——学生体感和公平性都差。
        # 让所有人一起放慢到算得过来的节奏，每个人都能拿到判定，只是刷新慢一点，
        # 这才是「一个班」场景下正确的取舍。
        value_side["upload_interval_ms"] = _adaptive_interval(value_side["upload_interval_ms"])
    from .. import services_lab as lab_svc
    return jsonify({
        "session": svc.session_view(s),
        "experiment": svc.experiment_view(e, viewer=g.user),
        "edge": value_side,
        "student": user_view(g.user),
        # 已选座位（含座位号），未选座时为 null，控制台据此显示「座位 B3」
        "seat": lab_svc.my_seat(s, g.user),
    })


# ------------------------------------------------------------------ 座位表（学生侧）
@bp.get("/sessions/<int:sid>/seats")
@role_required("student")
def seats(sid: int):
    """加入实验后才能看座位表：未加入的学生不该知道谁坐在哪。"""
    from .. import services_lab as lab_svc
    ss = _session_for(g.user, sid)
    data = lab_svc.seat_overview(ss.session, g.user)
    data["my_seat"] = lab_svc.my_seat(ss.session, g.user)
    return jsonify(data)


@bp.post("/sessions/<int:sid>/seats")
@role_required("student")
def pick_seat(sid: int):
    """学生选座。同一座位被抢会返回 409 SEAT_TAKEN，前端刷新座位表即可。"""
    from .. import services_lab as lab_svc
    data = body()
    require(data, "seat_label")
    return jsonify({"seat": lab_svc.pick_seat(g.user, sid, data["seat_label"])}), 201


@bp.delete("/sessions/<int:sid>/seats")
@role_required("student")
def release_seat(sid: int):
    from .. import services_lab as lab_svc
    return jsonify(lab_svc.release_seat(g.user, sid))


@bp.post("/sessions/<int:sid>/start")
@role_required("student")
def start(sid: int):
    ss = _session_for(g.user, sid)
    if ss.session.status != "live":
        raise BizError("实验课已结束", 400, "SESSION_ENDED")
    ss.status = "running"
    ss.last_heartbeat = datetime.utcnow()
    ss.save()
    from .. import services_lab as lab_svc
    lab_svc.mark_checked_in(g.user, sid)   # 座位状态 reserved → checked_in，教师端能看出谁还没到
    Event.create(session=ss.session, student=g.user, student_id_ext=g.user.id, kind="system", severity="info", content="学生开始实验")
    from ..realtime import to_session
    to_session(sid, "session.state", {"session_id": sid, "student_id": g.user.id, "status": "running"})
    return jsonify({"ok": True})


@bp.post("/sessions/<int:sid>/heartbeat")
@role_required("student")
def heartbeat(sid: int):
    ss = _session_for(g.user, sid)
    ss.last_heartbeat = datetime.utcnow()
    ss.save()
    g.user.last_seen_at = datetime.utcnow()
    g.user.save()
    from ..realtime import to_session
    to_session(sid, "session.heartbeat", {"student_id": g.user.id,
                                          "ts": ss.last_heartbeat.isoformat() + "Z"})
    return jsonify({"ok": True, "server_time": datetime.utcnow().isoformat() + "Z"})


@bp.post("/sessions/<int:sid>/records")
@role_required("student")
def post_record(sid: int):
    data = body()
    require(data, "checkpoint_id", "verdict", "client_event_id")
    return jsonify(svc.submit_record(g.user, sid, data))


@bp.post("/sessions/<int:sid>/records/batch")
@role_required("student")
def post_records(sid: int):
    rows = body().get("records") or []
    if not isinstance(rows, list) or len(rows) > 50:
        raise BizError("单次最多上报 50 条", 400, "VALIDATION")
    results = []
    for rec in rows:
        try:
            results.append(svc.submit_record(g.user, sid, rec))
        except BizError as exc:
            results.append({"ok": False, "code": exc.code, "message": exc.message,
                            "client_event_id": rec.get("client_event_id")})
    return jsonify({"results": results})


# ------------------------------------------------------------------ 实验档案（数据记录）
@bp.get("/sessions/<int:sid>/record")
@role_required("student")
def my_experiment_record(sid: int):
    """自己的实验档案：模板 + 已填内容（还没建立时 record 为 null）。"""
    from .. import services_records as rec_svc
    return jsonify(rec_svc.my_record(g.user, sid))


@bp.post("/sessions/<int:sid>/record")
@role_required("student")
def save_experiment_record(sid: int):
    """建立 / 保存实验档案草稿（自主填写与 AI 识别回填后确认都走这里）。"""
    from .. import services_records as rec_svc
    return jsonify(rec_svc.save_record(g.user, sid, body()))


@bp.post("/sessions/<int:sid>/record/submit")
@role_required("student")
def submit_experiment_record(sid: int):
    """提交给老师批阅：提交后学生不能再改，直到老师退回。"""
    from .. import services_records as rec_svc
    return jsonify(rec_svc.submit_record_sheet(g.user, sid))


@bp.post("/sessions/<int:sid>/record/ai-fill")
@role_required("student")
def ai_fill_experiment_record(sid: int):
    """AI 识别填写：传一帧画面，读回记录表各项的建议值（不落库，学生确认后再保存）。"""
    from .. import services_records as rec_svc
    data = body()
    raw = str(data.get("image") or "")
    if "," in raw:
        raw = raw.split(",", 1)[1]
    if len(raw) > 2_000_000:
        raise BizError("画面数据过大，请降低分辨率后重试", 413, "PAYLOAD_TOO_LARGE")
    return jsonify(rec_svc.ai_fill(g.user, sid, raw))


@bp.post("/sessions/<int:sid>/frames")
@role_required("student")
def upload_frame(sid: int):
    """上传关键帧证据（异常/危险时）。JPG 最高 1.5MB。"""
    ss = _session_for(g.user, sid)
    data = body()
    raw = data.get("image") or ""
    if "," in raw:
        raw = raw.split(",", 1)[1]
    try:
        blob = base64.b64decode(raw, validate=True)
    except Exception:
        raise BizError("图片数据不合法", 400, "VALIDATION")
    if len(blob) > 1_500_000:
        raise BizError("图片不能超过 1.5MB", 413, "PAYLOAD_TOO_LARGE")
    from ..models_ext import Frame
    name = f"{sid}_{g.user.id}_{uuid.uuid4().hex[:10]}.jpg"
    try:
        storage.put_bytes(f"frames/{name}", blob, "image/jpeg")
    except storage.StorageError as exc:
        raise BizError(f"关键帧保存失败：{exc}", 503, "STORAGE_UNAVAILABLE")
    fr = Frame.create(session=ss.session, student=g.user, ts_ms=int(data.get("ts_ms") or 0),
                      checkpoint_id=str(data.get("checkpoint_id") or "")[:32],
                      verdict=str(data.get("verdict") or "")[:16], filename=name)
    return jsonify({"frame": {"id": fr.id, "url": f"/api/media/frames/{name}"}}), 201


@bp.post("/sessions/<int:sid>/frames/infer")
@role_required("student")
def infer_frame(sid: int):
    """服务端推理形态：上传一帧抽帧画面，模型在服务器上判定。

    立即返回 accepted（不等模型），判定结果经 WebSocket `infer.result` 推回。
    为什么要异步：一次视觉推理 300ms–2s（CPU 更慢），同步等会把学生端抽帧线程全堵死。
    """
    ss = _session_for(g.user, sid)
    if not getattr(ss.session, "ai_auto_check", True):
        # 开课时关掉了 AI 实时查验：不排队、不算力浪费，直接告诉端上别再送
        raise BizError("本节课未开启 AI 实时查验，请按老师要求人工操作", 409, "AI_DISABLED")
    data = body()
    raw = str(data.get("image") or "")
    if "," in raw:
        raw = raw.split(",", 1)[1]
    if not raw:
        raise BizError("缺少画面数据", 400, "VALIDATION")
    from .. import infer_queue
    out = infer_queue.queue().submit(g.user, ss.session_id, raw, int(data.get("ts_ms") or 0))
    out["server_time_ms"] = int(datetime.utcnow().timestamp() * 1000)
    return jsonify(out), 202 if out.get("accepted") else 200


@bp.post("/sessions/<int:sid>/alerts")
@role_required("student")
def alert(sid: int):
    data = body()
    require(data, "kind")
    out = svc.raise_alert(g.user, sid, data["kind"], data.get("message", ""),
                          data.get("checkpoint_id", ""))
    return jsonify({"alert": out}), 201


@bp.post("/sessions/<int:sid>/ask")
@role_required("student")
def ask(sid: int):
    """现场提问：音频先转文字，再结合本实验的查验点/危险红线/当前进度回答。

    两种入参：
      - multipart（字段名 audio）：服务端 ASR，需要管理员在「语音 API」里填识别模型；
      - JSON {"question": "..."}：直接回答（浏览器识别成功、或学生打字）。
    同步返回：问答一次 1~5 秒，学生要的是「马上听到」，不值得再做一套异步推送。
    """
    ss = _session_for(g.user, sid)
    if _voice_disabled():
        raise BizError("本节课未开启语音交互，请直接询问老师", 409, "VOICE_DISABLED")
    _ask_gate(g.user.id, sid)

    audio = request.files.get("audio")
    payload = body()
    # 学生端采集缓冲里的最近几帧：让模型看到「刚才在做什么」，只发当前一帧看不出过程
    frames = _ask_frames(payload)
    via = "text"
    if audio is not None:
        from ..audio_client import MAX_AUDIO_BYTES, asr_enabled, transcribe
        if not asr_enabled():
            raise BizError("服务端语音识别未启用，请改用文字提问", 503,
                           "ASR_UNAVAILABLE")
        blob = audio.read()
        if not blob:
            raise BizError("录音为空，请重新说一次", 400, "VALIDATION")
        if len(blob) > MAX_AUDIO_BYTES:
            raise BizError("录音过长，请控制在 15 秒内", 413, "PAYLOAD_TOO_LARGE")
        try:
            question = transcribe(blob, filename=audio.filename or "ask.webm")
        except Exception as exc:
            log.warning("语音识别失败 sid=%s student=%s: %s", sid, g.user.id, exc)
            raise BizError("语音识别失败，请再说一次或改用文字提问", 503, "ASR_UNAVAILABLE")
        via = "server_asr"
    else:
        question = str(payload.get("question") or "")

    question = question.strip()[:300]
    if not question:
        raise BizError("没有识别到内容，请再说一次", 400, "VALIDATION")

    e = ss.session.experiment
    points = json.loads(e.checkpoints or "[]")
    dangers = json.loads(e.danger_rules or "[]")
    done = ss.get_cp()
    progress = "、".join(
        f"{c.get('name') or c.get('id')}={'已合格' if done.get(c.get('id')) == 'pass' else '待完成'}"
        for c in points
    ) or "尚未开始"
    context = {
        "title": e.title, "subject": e.subject, "description": e.description,
        "procedure": e.procedure, "checkpoints": points, "danger_rules": dangers,
        "progress": progress,
    }

    from ..audio_client import answer_question
    try:
        answer = answer_question(question, context, frames=frames)
    except Exception as exc:
        log.warning("问答模型调用失败 sid=%s student=%s: %s", sid, g.user.id, exc)
        raise BizError("AI 暂时回答不了，请稍后再问或呼叫老师", 502, "MODEL_ERROR")
    if not answer:
        raise BizError("AI 没有给出回答，请换个说法再问", 502, "MODEL_ERROR")
    return jsonify({"question": question, "answer": answer, "via": via,
                    "frames": len(frames)})


@bp.post("/tts")
@role_required("student", "teacher")
def tts():
    """可选的服务端语音合成：返回音频字节，前端直接播放。

    未配置合成模型时回 409 TTS_UNAVAILABLE —— 前端据此退回浏览器朗读；
    「没配 TTS」绝不能变成「告警没声音」。
    """
    from ..audio_client import synthesize, tts_mode
    if tts_mode() != "server":
        raise BizError("未配置服务端语音合成，将使用浏览器朗读", 409, "TTS_UNAVAILABLE")
    text = str(body().get("text") or "").strip()[:200]
    if not text:
        raise BizError("缺少朗读内容", 400, "VALIDATION")
    _tts_gate(g.user.id)
    try:
        audio = synthesize(text)
    except Exception as exc:
        log.warning("语音合成失败 user=%s: %s", g.user.id, exc)
        raise BizError("语音合成失败，将改用浏览器朗读", 502, "TTS_ERROR")
    resp = send_file(io.BytesIO(audio), mimetype="audio/mpeg",
                     download_name="tts.mp3", max_age=0)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.post("/sessions/<int:sid>/digital-guide")
@role_required("student")
def digital_guide(sid: int):
    """数字人现场指导：结合实验步骤 / 查验点 / 危险红线 / 本人进度生成一条讲解。

    trigger:
      - `start`            进入控制台时的开场与第一步
      - `step`             学生点了某一步 / 上一步 / 下一步
      - `checkpoint_fail`  AI 查验不合格时自动纠正（可带 checkpoint_id、verdict）
      - `danger`           危险告警时立即制止
      - `question`        学生在数字人面板里提问（message）

    返回 `guide`（文字/情绪/手势/步骤号）+ `avatar`（外部渲染地址或内置形象标记）
    + `steps`（可点的步骤列表）。话术模型与外部渲染服务任一不可用都会自动降级，
    学生端始终拿得到一条能上屏、能朗读的指导。
    """
    from ..digital_human_client import (build_context, generate_guide, render_guide,
                                       split_steps)
    from ..launcher import digitalhumanapi

    cfg = digitalhumanapi.load_config()
    if not cfg.enabled:
        raise BizError("本节课未开启数字人指导", 409, "DIGITAL_HUMAN_DISABLED")
    ss = _session_for(g.user, sid)
    _guide_gate(g.user.id, sid)

    data = body()
    trigger = str(data.get("trigger") or "step").strip().lower()
    if trigger not in ("start", "step", "checkpoint_fail", "danger", "question"):
        trigger = "step"
    message = str(data.get("message") or "")[:200]
    checkpoint_id = str(data.get("checkpoint_id") or "")[:64]
    verdict = str(data.get("verdict") or "")[:16]

    e = ss.session.experiment
    points = json.loads(e.checkpoints or "[]")
    dangers = json.loads(e.danger_rules or "[]")
    done = ss.get_cp()
    steps = split_steps(e.procedure)
    try:
        step_index = int(data.get("step_index") or 0)
    except (TypeError, ValueError):
        step_index = 0
    step_index = max(0, min(step_index, len(steps) - 1))
    progress = "、".join(
        f"{c.get('name') or c.get('id')}={'已合格' if done.get(c.get('id')) == 'pass' else '待完成'}"
        for c in points
    ) or "尚未开始"

    # 自动触发时把「哪个查验点没过」写进 message，规则兜底话术也要点名
    if trigger == "checkpoint_fail" and checkpoint_id and not message:
        message = next((str(c.get("name") or c.get("id")) for c in points
                        if c.get("id") == checkpoint_id), checkpoint_id)

    context = build_context(
        title=e.title, subject=e.subject, description=e.description,
        steps=steps, checkpoints=points, danger_rules=dangers, progress=progress,
        done=done, trigger=trigger, step_index=step_index, message=message, verdict=verdict,
    )
    guide = generate_guide(context, cfg)
    avatar = render_guide(guide, cfg, session_id=sid, student_id=g.user.id)
    return jsonify({
        "guide": guide,
        "avatar": avatar,
        "spec": digitalhumanapi.spec(cfg),
        "steps": steps,
        "step_index": guide.get("step_index", step_index),
        "progress": {"done": sum(1 for c in points if done.get(c.get("id")) == "pass"),
                     "total": len(points), "status": done},
        "trigger": trigger,
    })


@bp.get("/sessions/<int:sid>/commands")
@role_required("student")
def pull_commands(sid: int):
    """WS 不可用时的轮询兜底：拉取未回执命令并标记 delivered。"""
    _session_for(g.user, sid)
    from ..models_ext import CommandQueue
    rows = list(CommandQueue.select().where(
        (CommandQueue.session == sid) & (CommandQueue.student == g.user)
        & (CommandQueue.status.in_(["pending", "delivered"]))).order_by(CommandQueue.id))
    out = []
    for c in rows:
        out.append({"id": c.id, "kind": c.kind, "payload": json.loads(c.payload or "{}")})
        if c.status == "pending":
            c.status = "delivered"
            c.save()
    return jsonify({"items": out})


@bp.post("/commands/<int:cid>/ack")
@role_required("student")
def ack_command(cid: int):
    from ..models_ext import CommandQueue
    c = CommandQueue.get_or_none(CommandQueue.id == cid, CommandQueue.student == g.user)
    if not c:
        raise BizError("命令不存在", 404, "NOT_FOUND")
    c.status = "acked"
    c.acked_at = datetime.utcnow()
    c.save()
    from ..realtime import to_session
    to_session(c.session_id, "session.command_ack", {"command_id": cid, "student_id": g.user.id})
    return jsonify({"ok": True})


@bp.post("/sessions/<int:sid>/end")
@role_required("student")
def end(sid: int):
    ss = _session_for(g.user, sid)
    ss.status = "done"
    ss.ended_at = datetime.utcnow()
    ss.call_state = "none"
    ss.save()
    Event.create(session=ss.session, student=g.user, student_id_ext=g.user.id, kind="system", severity="info", content="学生结束实验")
    # 结束即封存实验档案（有内容才转「待批阅」），复盘生成随后会把它写进报告
    from ..services_records import seal_drafts
    seal_drafts(ss.session, g.user.id)
    from ..jobs import enqueue
    enqueue("generate_review", {"session_id": ss.session_id, "student_id": g.user.id},
            idempotency_key=f"review:{ss.session_id}:{g.user.id}")
    from ..realtime import to_session
    to_session(sid, "session.state", {"session_id": sid, "student_id": g.user.id, "status": "done"})
    return jsonify({"ok": True, "review_status": "pending"})


@bp.get("/sessions/<int:sid>/review")
@role_required("student")
def review(sid: int):
    ss = _session_for(g.user, sid)
    from ..services_records import student_review_extra
    r = Review.get_or_none(Review.session == ss.session, Review.student == g.user)
    if not r:
        return jsonify({"status": "pending", "message": "复盘生成中，请稍后刷新",
                        "record": student_review_extra(g.user, sid)})
    return jsonify({"status": "ready", "review": svc.review_view(r),
                    "notes": svc.teacher_notes(sid, g.user.id),
                    # 复盘里的「实验数据记录」一节 + 教师批阅结果
                    "record": student_review_extra(g.user, sid)})


@bp.get("/history")
@role_required("student")
def history():
    rows = (StudentSession.select().where(StudentSession.student == g.user)
            .order_by(StudentSession.id.desc()).limit(30))
    items = []
    for ss in rows:
        r = Review.get_or_none(Review.session == ss.session, Review.student == g.user)
        items.append({"session": svc.session_view(ss.session), "status": ss.status,
                      "score": r.score if r else None,
                      "review_ready": bool(r),
                      "joined_at": ss.joined_at.isoformat()})
    return jsonify({"items": items})
