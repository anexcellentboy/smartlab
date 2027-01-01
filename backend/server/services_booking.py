"""教师预约实验课：把「什么时候、在哪间实验室、上哪个实验」提前定下来。

为什么要这一层（而不是让教师开课时顺手写个备注）：
  1. 实验室专用端常驻教室，学生进门就能看到「接下来这间教室有什么课」，
     不必等老师开课、也不用人去每间教室贴纸条；
  2. 同一间实验室同一时段只能有一节课 —— 两个老师都排了周三下午，必须当场
     发现并换时间，而不是当天两拨学生站在同一间教室门口；
  3. 预约信息是给现场看的，所以视图里只放课程名、实验名、教师、时间，不放
     口令、学生名单与任何判定数据。

时间一律按 UTC naive 存（与 models 里其它时间字段一致），接口收 ISO 字符串：
带时区的先转 UTC，不带时区的按 UTC 解释（前端提交前用 toISOString() 转换）。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .errors import BizError
from .models import Experiment, Session, User
from .models_ext import LabBooking
from . import services_lab as lab_svc

DEFAULT_MINUTES = 45
MIN_MINUTES = 15
MAX_MINUTES = 240           # 一次预约最长 4 小时，再长就不像一节课了
MAX_DAYS_AHEAD = 365
# 已过开始时间但在宽限期内，专用端仍显示（老师可能晚几分钟开课）
GRACE_MINUTES = 15
MAX_NOTE = 200


def _parse_time(raw) -> datetime:
    """接受 ISO 字符串（带/不带时区）与 datetime；统一成 UTC naive。"""
    if isinstance(raw, datetime):
        value = raw
    else:
        text = str(raw or "").strip()
        if not text:
            raise BizError("请选择实验日期与时间", 400, "VALIDATION")
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            value = datetime.fromisoformat(text)
        except ValueError:
            raise BizError("实验时间格式不正确，例如 2026-11-06T09:30", 400, "VALIDATION")
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.replace(second=0, microsecond=0)


def _minutes(raw) -> int:
    try:
        value = int(raw or DEFAULT_MINUTES)
    except (TypeError, ValueError):
        raise BizError("时长必须是整数分钟", 400, "VALIDATION")
    if not MIN_MINUTES <= value <= MAX_MINUTES:
        raise BizError(f"时长需在 {MIN_MINUTES}-{MAX_MINUTES} 分钟之间", 400, "VALIDATION")
    return value


def _overlaps(a_start: datetime, a_min: int, b_start: datetime, b_min: int) -> bool:
    return a_start < b_start + timedelta(minutes=b_min) and b_start < a_start + timedelta(minutes=a_min)


def _conflict(*, lab_id: int, teacher_id: int, start: datetime, minutes: int,
              exclude_id: int | None = None) -> None:
    """同一实验室 / 同一教师在同一时段已经有预约时拒绝。

    实验室冲突比教师冲突更常见（同一位老师连排两节是正常的），所以两者分别给
    不同的提示：实验室冲突要换教室或换时间，教师冲突只能换时间。
    """
    q = LabBooking.select().where(LabBooking.status == "scheduled")
    if exclude_id:
        q = q.where(LabBooking.id != exclude_id)
    # 只查同一天附近，避免把一年的预约全拉进内存
    lo = start - timedelta(minutes=MAX_MINUTES)
    hi = start + timedelta(minutes=minutes + MAX_MINUTES)
    for b in q.where((LabBooking.scheduled_at >= lo) & (LabBooking.scheduled_at <= hi)):
        if not _overlaps(start, minutes, b.scheduled_at, b.duration_min or DEFAULT_MINUTES):
            continue
        when = b.scheduled_at.strftime("%m-%d %H:%M")
        if b.lab_id == lab_id:
            raise BizError(f"该实验室 {when} 已被 {_teacher_name(b.teacher)} 预约，请换个时间或实验室",
                           409, "CONFLICT")
        if b.teacher_id == teacher_id:
            raise BizError(f"你在 {when} 已有另一节预约，同一个时段只能排一节课", 409, "CONFLICT")


def _teacher_name(user: User) -> str:
    return user.display_name or user.username


def _get_experiment(experiment_id) -> Experiment:
    try:
        eid = int(experiment_id)
    except (TypeError, ValueError):
        raise BizError("请选择实验", 400, "VALIDATION")
    exp = Experiment.get_or_none((Experiment.id == eid) & Experiment.deleted_at.is_null())
    if not exp:
        raise BizError("实验不存在", 404, "NOT_FOUND")
    return exp


def create_booking(teacher: User, payload: dict) -> dict:
    """新建预约：实验可从全校共享池里任选，实验室必须是启用中的。"""
    exp = _get_experiment(payload.get("experiment_id"))
    lab = lab_svc.resolve_lab(teacher, payload.get("lab_id"))
    if not lab:
        raise BizError("请选择实验室", 400, "VALIDATION")
    start = _parse_time(payload.get("scheduled_at"))
    minutes = _minutes(payload.get("duration_min"))
    now = datetime.utcnow()
    if start < now - timedelta(minutes=GRACE_MINUTES):
        raise BizError("实验时间已经过去了，请选择将来的时间", 400, "VALIDATION")
    if start > now + timedelta(days=MAX_DAYS_AHEAD):
        raise BizError(f"最多提前 {MAX_DAYS_AHEAD} 天预约", 400, "VALIDATION")
    _conflict(lab_id=lab.id, teacher_id=teacher.id, start=start, minutes=minutes)

    note = str(payload.get("note") or "").strip()[:MAX_NOTE]
    booking = LabBooking(experiment=exp, teacher=teacher, lab=lab, scheduled_at=start,
                         duration_min=minutes, note=note)
    # 预约时可以直接把预习推给学生（教师不再单独去实验库点一次）；
    # 推送失败（例如本班还没有学生）不影响预约本身，结果由调用方回给前端提示。
    # 时间重叠没法用数据库约束表达（不是等值冲突），并发下可能两边都通过校验；
    # 学校场景一次只有几个管理员/教师在排课，这里不做额外加锁，靠冲突提示 + 人工纠正。
    booking.save()
    _audit(teacher, "booking.create", f"booking:{booking.id}",
           {"lab_id": lab.id, "at": start.isoformat(), "experiment": exp.title})
    return booking_view(booking)


def sync_booking_from_preview(teacher: User, experiment_id, lab_id, scheduled_at,
                              duration_min=None, note: str = "") -> dict:
    """预习推送时把「实验室 + 实验课时间」同步成一条预约。

    推送弹窗里填的实验室与时间，本来就是告诉学生「在哪上、什么时候上」；如果还要
    教师再去预约一次，实际结果往往是没人预约。这里按（教师, 实验, 实验室, 开始时间）
    幂等创建：反复保存同一份推送不会产生重复预约。改了时间则新建一条，旧预约保留在
    列表里由教师自行取消（避免误改他手动排的其他课）。
    """
    start = _parse_time(scheduled_at)
    if start < datetime.utcnow() - timedelta(minutes=GRACE_MINUTES):
        raise BizError("实验时间已经过去了，未创建预约", 400, "VALIDATION")
    exp = _get_experiment(experiment_id)
    lab = lab_svc.resolve_lab(teacher, lab_id)
    if not lab:
        raise BizError("未选择实验室，未创建预约", 400, "VALIDATION")

    existing = LabBooking.get_or_none(
        (LabBooking.teacher == teacher) &
        (LabBooking.experiment == exp) &
        (LabBooking.lab == lab) &
        (LabBooking.scheduled_at == start) &
        (LabBooking.status == "scheduled"))
    if existing:
        return booking_view(existing)
    return create_booking(teacher, {
        "experiment_id": exp.id,
        "lab_id": lab.id,
        "scheduled_at": start,
        "duration_min": duration_min or DEFAULT_MINUTES,
        "note": note,
    })


def _class_time(start: datetime) -> str:
    """预习推送里的上课时间交给 services_preview 归一化成「2026-11-12 14:00」。"""
    return start.strftime("%Y-%m-%dT%H:%M")


def _students_of(teacher: User) -> list[int]:
    """本班学生（用来做「全推」）：只算自己名下、仍在启用中的学生账号。"""
    return [u.id for u in User.select(User.id).where(
        (User.teacher == teacher) & (User.role == "student") & (User.active == True)  # noqa: E712
    ).order_by(User.id)]


def push_preview_for(teacher: User, booking_id: int, student_ids=None) -> dict:
    """把预约对应的实验预习推给学生（预约时顺手推 / 事后补推都走这里）。

    为什么要和预约绑在一起：学生端「预习列表」需要实验 + 实验室 + 上课时间，
    这三样预约里正好都有；让教师再去实验库找一遍、重填时间，实际结果是很多人
    干脆不推。推送成功后记下时间与人数，教师端据此显示「已推送 / 未推送」。
    """
    from . import services_preview as preview_svc

    b = LabBooking.get_or_none(LabBooking.id == booking_id)
    if not b:
        raise BizError("预约不存在", 404, "NOT_FOUND")
    if b.teacher_id != teacher.id:
        raise BizError("只能推送自己预约的实验预习", 403, "FORBIDDEN")
    if b.status == "canceled":
        raise BizError("预约已取消，不再推送预习", 409, "CONFLICT")

    ids: list[int] = []
    for item in student_ids or []:
        try:
            sid = int(item)
        except (TypeError, ValueError):
            continue
        if sid not in ids:
            ids.append(sid)
    if not ids:
        ids = _students_of(teacher)          # 不给名单就推给本班全体
    if not ids:
        return {"pushed": 0, "skipped": [], "error": "本班还没有学生，预习未推送"}

    try:
        res = preview_svc.push_preview(
            teacher, b.experiment_id, ids,
            note=b.note or "", class_time=_class_time(b.scheduled_at), lab_id=b.lab_id,
        )
    except BizError as exc:
        # 例如实验室刚被删：预约还在，只提示预习没推成功
        return {"pushed": 0, "skipped": [], "error": exc.message}

    b.preview_pushed_at = datetime.utcnow()
    b.preview_count = int(res.get("pushed") or 0)
    b.save()
    _audit(teacher, "booking.push_preview", f"booking:{b.id}",
           {"students": b.preview_count})
    return res


def cancel_booking(user: User, booking_id: int) -> dict:
    """取消预约：只有预约人（或管理员）能取消；已完成的不再改状态。"""
    b = LabBooking.get_or_none(LabBooking.id == booking_id)
    if not b:
        raise BizError("预约不存在", 404, "NOT_FOUND")
    if user.role != "admin" and b.teacher_id != user.id:
        raise BizError("只能取消自己创建的预约", 403, "FORBIDDEN")
    if b.status == "done":
        raise BizError("这节课已经上过了，不能取消", 409, "CONFLICT")
    if b.status != "canceled":
        b.status = "canceled"
        b.save()
        _audit(user, "booking.cancel", f"booking:{b.id}", {})
    return booking_view(b)


def list_bookings(user: User, include_past: bool = False, limit: int = 50) -> list[dict]:
    """教师看自己的预约，管理员看全部；默认只列「还没开始 / 正在开始」的。"""
    q = LabBooking.select().where(LabBooking.status == "scheduled")
    if user.role != "admin":
        q = q.where(LabBooking.teacher == user)
    if not include_past:
        q = q.where(LabBooking.scheduled_at >= datetime.utcnow() - timedelta(minutes=GRACE_MINUTES))
    rows = list(q.order_by(LabBooking.scheduled_at).limit(max(1, min(limit, 200))))
    return [booking_view(b) for b in rows]


def upcoming_public(lab_id=None, hours: int = 72, limit: int = 20) -> list[dict]:
    """专用端用：将来一段时间内、这间实验室的预约（登录前也可见）。

    只下发现场需要的信息（课程、实验、教师、时间、提示），不含口令与名单。
    """
    now = datetime.utcnow()
    q = LabBooking.select().where(
        (LabBooking.status == "scheduled") &
        (LabBooking.scheduled_at >= now - timedelta(minutes=GRACE_MINUTES)) &
        (LabBooking.scheduled_at <= now + timedelta(hours=max(1, min(hours, 168))))
    )
    if lab_id not in (None, ""):
        try:
            q = q.where(LabBooking.lab_id == int(lab_id))
        except (TypeError, ValueError):
            raise BizError("lab_id 必须是整数", 400, "VALIDATION")
    rows = list(q.order_by(LabBooking.scheduled_at).limit(max(1, min(limit, 50))))
    return [booking_view(b) for b in rows]


def mark_started(session: Session) -> None:
    """教师开课时把匹配的预约标记为已完成。

    匹配条件：同一教师 + 同一实验 + 同一实验室，且预约在开课时间前后 2 小时内。
    找不到就什么都不做 —— 大多数课本来就是临时开的，没有预约是正常状态。
    """
    if not getattr(session, "lab_id", None):
        return
    start = session.started_at or datetime.utcnow()
    lo = start - timedelta(hours=2)
    hi = start + timedelta(hours=2)
    rows = list(LabBooking.select().where(
        (LabBooking.status == "scheduled") &
        (LabBooking.teacher == session.teacher_id) &
        (LabBooking.experiment == session.experiment_id) &
        (LabBooking.lab_id == session.lab_id) &
        (LabBooking.scheduled_at >= lo) & (LabBooking.scheduled_at <= hi)
    ))
    for b in rows:
        b.status = "done"
        b.session_id = session.id
        b.save()


def booking_detail(booking_id: int) -> dict:
    """按 id 取一条预约的视图（推送预习后回给前端刷新用）。"""
    b = LabBooking.get_or_none(LabBooking.id == booking_id)
    if not b:
        raise BizError("预约不存在", 404, "NOT_FOUND")
    return booking_view(b)


def booking_view(b: LabBooking) -> dict:
    return {
        "id": b.id,
        "experiment_id": b.experiment_id,
        "experiment_title": b.experiment.title,
        "teacher_id": b.teacher_id,
        "teacher_name": _teacher_name(b.teacher),
        "lab_id": b.lab_id,
        "lab_name": b.lab.name,
        "lab_code": b.lab.code,
        "scheduled_at": b.scheduled_at.isoformat(),
        "duration_min": b.duration_min or DEFAULT_MINUTES,
        "status": b.status,
        "session_id": b.session_id,
        "note": b.note or "",
        # 预习推送状态：null + 0 表示还没推（教师端据此提醒「学生看不到要上的实验」）
        "preview_pushed_at": b.preview_pushed_at.isoformat() if b.preview_pushed_at else None,
        "preview_count": b.preview_count or 0,
        "created_at": b.created_at.isoformat(),
    }


def _audit(actor: User | None, action: str, target: str, meta: dict | None = None) -> None:
    import json

    from .models import AuditLog
    AuditLog.create(actor=actor, action=action, target=target[:128],
                    meta=json.dumps(meta or {}, ensure_ascii=False))
