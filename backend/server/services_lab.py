"""实验室与座位表服务：统一实验室库 + 每节课的选座。

分层约定同 services.py：只做业务规则与事务，不依赖 Flask 请求对象。

两个容易踩坑的地方，代码里刻意写清楚：
  1. 座位占用属于「实验课」而不是「实验室」——同一间实验室一天上多节课，
     上一节的座位不能带到下一节，所以 SeatAssignment 挂 Session。
  2. 选座必须靠数据库唯一索引兜底（见 migrations 005）。先查后写在 40 人
     同时点座位时必然有竞态，应用层的判断只能用来给出友好提示。
"""
from __future__ import annotations

import string
from datetime import datetime

from peewee import IntegrityError

from .errors import BizError
from .models import Session, StudentSession, User, db
from .models_ext import (LabRoom, SeatAssignment, dumps, loads)

MAX_ROWS = 20       # A..T，再多投屏也看不清
MAX_COLS = 20
DEFAULT_ROWS = 6
DEFAULT_COLS = 8
MAX_SUBJECTS = 8    # 一间实验室最多标 8 个科目，再多说明该拆成多间了

_SUBJECT_SEP = ",，、;；/|"


def clean_subjects(raw) -> list[str]:
    """科目多值：接受数组或「化学,生物」这种串，去空、去重、限长。

    存 JSON 数组而不是逗号串：科目名里可能出现分隔符，解析会歧义。
    """
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = [raw]
        for sep in _SUBJECT_SEP:
            parts = [chunk for part in parts for chunk in part.split(sep)]
    elif isinstance(raw, (list, tuple, set)):
        parts = [str(x) for x in raw]
    else:
        return []
    out: list[str] = []
    for p in parts:
        name = str(p).strip()[:32]
        if name and name not in out:
            out.append(name)
    return out[:MAX_SUBJECTS]


def lab_subjects(lab: LabRoom) -> list[str]:
    data = loads(lab.subjects, []) if getattr(lab, "subjects", None) else []
    return clean_subjects(data)


# ============================================================ 座位布局
def _letters(rows: int) -> list[str]:
    return list(string.ascii_uppercase[:rows])


def seat_labels(rows: int, cols: int) -> list[str]:
    return [f"{letter}{col}" for letter in _letters(rows) for col in range(1, cols + 1)]


def disabled_seats(lab: LabRoom) -> set[str]:
    data = loads(lab.layout, {}) or {}
    raw = data.get("disabled") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return set()
    return {str(x).strip().upper() for x in raw if str(x).strip()}


def seat_map(lab: LabRoom) -> list[dict]:
    """整张座位表：规则生成的坐标 + 停用标记。前端直接按下标画网格。"""
    off = disabled_seats(lab)
    out = []
    for r, letter in enumerate(_letters(lab.rows), start=1):
        for c in range(1, lab.cols + 1):
            label = f"{letter}{c}"
            out.append({"label": label, "row": r, "col": c, "disabled": label in off})
    return out


def _normalize_label(label: str) -> str:
    return str(label or "").strip().upper().replace(" ", "")


def _dim(payload: dict, key: str, current: int) -> int:
    raw = payload.get(key, current)
    label = "行数" if key == "rows" else "每行座位数"
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise BizError(f"{label}必须是整数", 400, "VALIDATION")
    limit = MAX_ROWS if key == "rows" else MAX_COLS
    if not 1 <= value <= limit:
        raise BizError(f"{label}需在 1~{limit} 之间", 400, "VALIDATION")
    return value


def _clean_disabled(raw, rows: int, cols: int) -> list[str]:
    """停用座位必须在当前网格内，否则布局里会留下看不见的幽灵座位。"""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise BizError("disabled 必须是座位号数组", 400, "VALIDATION")
    valid = set(seat_labels(rows, cols))
    out = []
    for item in raw:
        label = _normalize_label(item)
        if not label:
            continue
        if label not in valid:
            raise BizError(f"座位 {label} 不在本实验室范围内", 400, "VALIDATION")
        if label not in out:
            out.append(label)
    return out


# ============================================================ 实验室库
# 实验室（连同座位表布局）是全校共享资产：管理员和教师都能看到、都能改。
# 不做「作者只读」那套限制 —— 一间教室的座位表是客观事实，谁发现柱子位置标错了
# 都应该能改，而不是各自复制出十个版本。
def _can_edit(user: User | None) -> bool:
    return bool(user and user.role in ("teacher", "admin"))


def get_lab(user: User, lab_id: int) -> LabRoom:
    """读：实验室库是一个共享池，教师与管理员都能打开任何一间。"""
    lab = LabRoom.get_or_none(LabRoom.id == lab_id)
    if not lab:
        raise BizError("实验室不存在", 404, "NOT_FOUND")
    return lab


def _get_lab_editable(user: User, lab_id: int) -> LabRoom:
    """写：同样不做作者判断，教师与管理员都能改（路由层已按角色拦截学生）。"""
    if not _can_edit(user):
        raise BizError("无权修改实验室", 403, "FORBIDDEN")
    return get_lab(user, lab_id)


def list_labs(user: User, subject: str = "") -> list[LabRoom]:
    """实验室库只有一个视图：全校全部实验室（不分作者）。学科为空表示不筛。"""
    labs = list(LabRoom.select().order_by(LabRoom.active.desc(), LabRoom.id.desc()))
    if subject:
        labs = [lab for lab in labs if subject in lab_subjects(lab)]
    return labs


def create_lab(user: User, payload: dict) -> LabRoom:
    name = (payload.get("name") or "").strip()
    if not name:
        raise BizError("实验室名称必填", 400, "VALIDATION")
    rows = _dim(payload, "rows", DEFAULT_ROWS)
    cols = _dim(payload, "cols", DEFAULT_COLS)
    lab = LabRoom(
        name=name[:64],
        code=(payload.get("code") or "").strip()[:32],
        location=(payload.get("location") or "").strip()[:64],
        rows=rows,
        cols=cols,
        layout=dumps({"disabled": _clean_disabled(payload.get("disabled"), rows, cols)}),
        subjects=dumps(clean_subjects(payload.get("subjects") or payload.get("subject"))),
        teacher=user,
        shared=True,      # 实验室一律共享，不再提供开关
        active=bool(payload.get("active", True)),
        note=(payload.get("note") or "").strip(),
    )
    lab.save()
    _audit(user, "lab.create", f"lab:{lab.id}", {"name": lab.name, "rows": rows, "cols": cols})
    return lab


def _live_session_using(lab: LabRoom) -> bool:
    return Session.select().where((Session.lab_id == lab.id) &
                                  (Session.status == "live")).exists()


def update_lab(user: User, lab_id: int, payload: dict) -> LabRoom:
    lab = _get_lab_editable(user, lab_id)
    rows = _dim(payload, "rows", lab.rows) if ("rows" in payload or "cols" in payload) else lab.rows
    cols = _dim(payload, "cols", lab.cols) if ("rows" in payload or "cols" in payload) else lab.cols
    layout_changed = rows != lab.rows or cols != lab.cols or "disabled" in payload
    if layout_changed and _live_session_using(lab):
        # 正在上课时改布局，会让已经入座的学生落到不存在的座位上
        raise BizError("该实验室正在上课，暂不能修改座位表；下课后可再调整", 409, "CONFLICT")

    for field in ("name", "code", "location", "note"):
        if field in payload and payload[field] is not None:
            value = str(payload[field]).strip()
            if field == "name":
                if not value:
                    raise BizError("实验室名称必填", 400, "VALIDATION")
                value = value[:64]
            setattr(lab, field, value)
    lab.shared = True     # 共享是固定属性，不接受开关；顺手纠正历史遗留的「仅自己可见」
    if "subjects" in payload or "subject" in payload:
        lab.subjects = dumps(clean_subjects(payload.get("subjects") or payload.get("subject")))
    if "active" in payload and payload["active"] is not None:
        lab.active = bool(payload["active"])
    if "disabled" in payload:
        disabled = _clean_disabled(payload.get("disabled"), rows, cols)
    else:
        # 缩小行列时，落在新网格外的停用标记直接丢弃（座位已经不存在了）
        valid = set(seat_labels(rows, cols))
        disabled = sorted(label for label in disabled_seats(lab) if label in valid)
    lab.rows, lab.cols = rows, cols
    lab.layout = dumps({"disabled": disabled})
    lab.save()
    _audit(user, "lab.update", f"lab:{lab.id}", {"rows": rows, "cols": cols,
                                                 "disabled": len(disabled)})
    return lab


def delete_lab(user: User, lab_id: int) -> None:
    lab = _get_lab_editable(user, lab_id)
    if _live_session_using(lab):
        raise BizError("该实验室正在上课，不能删除", 409, "CONFLICT")
    if Session.select().where(Session.lab_id == lab.id).exists():
        # 历史课的座位记录挂在实验室上（CASCADE），删掉会连带清掉历史数据
        raise BizError("已有历史实验课使用该实验室，删除会连带清掉座位记录；请改为停用", 409, "CONFLICT")
    lab.delete_instance()
    _audit(user, "lab.delete", f"lab:{lab_id}", {"name": lab.name})


def lab_view(lab: LabRoom, viewer: User | None = None) -> dict:
    disabled = disabled_seats(lab)
    total = lab.rows * lab.cols
    return {
        "id": lab.id, "name": lab.name, "code": lab.code, "location": lab.location,
        "rows": lab.rows, "cols": lab.cols,
        "subjects": lab_subjects(lab),
        "disabled": sorted(disabled),
        "seat_total": total - len(disabled),
        "seat_count": total,
        "shared": True,          # 恒为 true；字段保留只为兼容旧客户端
        "active": bool(lab.active),
        "note": lab.note,
        "teacher_id": lab.teacher_id,
        "teacher_name": (lab.teacher.display_name or lab.teacher.username) if lab.teacher else "—",
        "is_mine": bool(viewer and lab.teacher_id == viewer.id),
        # 教师与管理员都能改座位表；学生只读（学生端只读 seat_overview 里的快照）
        "can_edit": _can_edit(viewer),
        "created_at": lab.created_at.isoformat(),
    }


def terminal_lab_view(lab: LabRoom) -> dict:
    """实验室专用端（登录前）可见的最小布局。

    专用端设备常驻实验室，学生在登录前就要先登记「实验室 + 座位」，所以这份
    数据不能要求登录。只下发画座位表所必需的字段：不含备注、创建人、科目统计，
    更不能带出任何学生信息。
    """
    disabled = disabled_seats(lab)
    return {
        "id": lab.id, "name": lab.name, "code": lab.code, "location": lab.location,
        "rows": lab.rows, "cols": lab.cols,
        "subjects": lab_subjects(lab),
        "disabled": sorted(disabled),
        "seat_total": lab.rows * lab.cols - len(disabled),
    }


def live_sessions_public(limit: int = 20) -> list[dict]:
    """「老师已经开始实验」的公开概览（专用端登录前展示）。

    只回答「现在有没有课、在哪间实验室」，不含口令、学生名单与任何判定数据；
    具体能不能加入、加入后是哪门课，要等学生登录后由学生接口下发。
    """
    rows = (Session.select().where(Session.status == "live")
            .order_by(Session.id.desc()).limit(limit))
    out = []
    for s in rows:
        lab = lab_of(s)
        out.append({
            "id": s.id, "title": s.title,
            "experiment_title": s.experiment.title,
            "teacher_name": s.teacher.display_name or s.teacher.username,
            "lab_id": s.lab_id, "lab_name": lab.name if lab else None,
            "lab_code": lab.code if lab else None,
            "started_at": s.started_at.isoformat(),
            "students": StudentSession.select().where(StudentSession.session == s).count(),
        })
    return out


# ============================================================ 实验课关联
def lab_of(session: Session) -> LabRoom | None:
    if not getattr(session, "lab_id", None):
        return None
    return LabRoom.get_or_none(LabRoom.id == session.lab_id)


def resolve_lab(user: User, lab_id) -> LabRoom | None:
    """开课时指定实验室：实验室一律共享，任何一间都能用；停用的不允许新开课。"""
    if not lab_id:
        return None
    try:
        lid = int(lab_id)
    except (TypeError, ValueError):
        raise BizError("lab_id 必须是整数", 400, "VALIDATION")
    lab = get_lab(user, lid)
    if not lab.active:
        raise BizError("该实验室已停用，不能用于新开课", 409, "CONFLICT")
    return lab


def set_session_lab(teacher: User, sid: int, lab_id) -> dict:
    s = Session.get_or_none(Session.id == sid)
    if not s or (teacher.role != "admin" and s.teacher_id != teacher.id):
        raise BizError("实验课不存在", 404, "NOT_FOUND")
    lab = resolve_lab(teacher, lab_id)
    if lab and lab.id != s.lab_id and SeatAssignment.select().where(
            SeatAssignment.session == s).exists():
        raise BizError("已有学生选座，不能更换实验室；如需更换请先清空座位", 409, "CONFLICT")
    s.lab_id = lab.id if lab else None
    s.save()
    _push_seats(s, {"action": "lab_changed", "student_id": 0})
    _audit(teacher, "session.lab", f"session:{s.id}", {"lab_id": s.lab_id})
    return {"session_id": s.id, "lab": lab_view(lab, teacher) if lab else None}


# ============================================================ 选座
def _session_or_404(sid: int) -> Session:
    s = Session.get_or_none(Session.id == sid)
    if not s:
        raise BizError("实验课不存在", 404, "NOT_FOUND")
    return s


def _require_live(s: Session) -> None:
    if s.status != "live":
        raise BizError("实验课已结束", 400, "SESSION_ENDED")


def _validate_seat(lab: LabRoom, label: str) -> dict:
    seats = {item["label"]: item for item in seat_map(lab)}
    seat = seats.get(label)
    if not seat:
        raise BizError(f"座位 {label} 不存在", 400, "VALIDATION")
    if seat["disabled"]:
        raise BizError(f"座位 {label} 已停用（柱子/水槽等），请选其他座位", 400, "VALIDATION")
    return seat


def _write_seat(s: Session, lab: LabRoom, student: User, label: str, actor: User) -> dict:
    """写座位：唯一索引兜底 + 应用层友好提示，两件事都要做。"""
    seat = _validate_seat(lab, label)
    occupant = SeatAssignment.get_or_none(SeatAssignment.session == s,
                                          SeatAssignment.seat_label == label)
    if occupant and occupant.student_id != student.id:
        other = occupant.student
        raise BizError(f"座位 {label} 已被 {other.display_name or other.username} 占用",
                       409, "SEAT_TAKEN")
    own = SeatAssignment.get_or_none(SeatAssignment.session == s,
                                     SeatAssignment.student == student)
    try:
        with db.atomic():
            if own:
                own.lab = lab
                own.seat_label = label
                own.row = seat["row"]
                own.col = seat["col"]
                own.updated_at = datetime.utcnow()
                own.save()
                row = own
            else:
                row = SeatAssignment.create(session=s, lab=lab, student=student,
                                            seat_label=label, row=seat["row"],
                                            col=seat["col"])
    except IntegrityError:
        # 40 人同时点同一排座位：后到的那条撞唯一索引，返回同一个可读提示
        raise BizError(f"座位 {label} 刚被别人选走了，请换一个", 409, "SEAT_TAKEN")
    out = {"student_id": student.id,
           "student_name": student.display_name or student.username,
           "seat_label": label, "row": seat["row"], "col": seat["col"],
           "status": row.status}
    _push_seats(s, {"action": "assign", **out, "by": "teacher" if actor.id != student.id else "student"})
    return out


def _push_seats(s: Session, extra: dict | None = None) -> None:
    from .realtime import to_session, to_teacher
    payload = {"session_id": s.id, "lab_id": s.lab_id,
               "occupied": SeatAssignment.select().where(SeatAssignment.session == s).count()}
    if extra:
        payload.update(extra)
    to_session(s.id, "session.seat", payload)
    to_teacher(s.teacher_id, "session.seat", payload)


def seat_overview(s: Session, viewer: User | None = None) -> dict:
    """一节课的座位表：每个座位 + 已入座学生 + 还没选座的学生。"""
    lab = lab_of(s)
    assigned = {a.seat_label: a for a in SeatAssignment.select().where(SeatAssignment.session == s)}
    enrolled = list(StudentSession.select(StudentSession, User).join(User).where(
        StudentSession.session == s).order_by(StudentSession.id))
    names = {row.student_id: (row.student.display_name or row.student.username) for row in enrolled}

    seats = []
    seated_ids: set[int] = set()
    if lab:
        for item in seat_map(lab):
            a = assigned.get(item["label"])
            if a:
                seated_ids.add(a.student_id)
            seats.append({**item,
                          "student_id": a.student_id if a else None,
                          "student_name": names.get(a.student_id, "") if a else "",
                          "status": a.status if a else ""})
    unseated = [{"student_id": row.student_id,
                 "name": names.get(row.student_id, ""),
                 "status": row.status}
                for row in enrolled if row.student_id not in seated_ids]
    return {
        "session_id": s.id,
        "live": s.status == "live",
        "lab": lab_view(lab, viewer) if lab else None,
        "seats": seats,
        "unseated": unseated,
        # seat_total 是「可用座位数」（不含停用座位），与实验室卡片的统计口径一致；
        # 前端「已入座 x/y」直接用，不会出现 y 把柱子/水槽也算进去的情况。
        "seat_total": sum(1 for item in seats if not item["disabled"]),
        "seat_taken": len(seated_ids),
    }


def my_seat(s: Session, student: User) -> dict | None:
    a = SeatAssignment.get_or_none(SeatAssignment.session == s,
                                   SeatAssignment.student == student)
    if not a:
        return None
    return {"seat_label": a.seat_label, "row": a.row, "col": a.col, "status": a.status}


def pick_seat(student: User, sid: int, label: str) -> dict:
    s = _session_or_404(sid)
    ss = StudentSession.get_or_none(StudentSession.session == s,
                                    StudentSession.student == student)
    if not ss:
        raise BizError("请先加入该实验课再选座", 403, "FORBIDDEN")
    _require_live(s)
    lab = lab_of(s)
    if not lab:
        raise BizError("本节课没有安排座位表，请联系老师", 409, "NO_SEAT_MAP")
    clean = _normalize_label(label)
    if not clean:
        raise BizError("请选择座位", 400, "VALIDATION")
    return _write_seat(s, lab, student, clean, student)


def _device_lab(s: Session, lab_id) -> LabRoom | None:
    """专用端登记的设备实验室必须与本节课一致，否则座位号无从谈起。"""
    lab = lab_of(s)
    if not lab or lab_id in (None, ""):
        return lab
    try:
        dev_lab = int(lab_id)
    except (TypeError, ValueError):
        raise BizError("设备位置参数不合法", 400, "VALIDATION")
    if dev_lab != lab.id:
        raise BizError(f"本节课在「{lab.name}」进行，与当前设备所在实验室不一致，请先修改设备位置",
                       409, "LAB_MISMATCH")
    return lab


def check_device_seat(s: Session, student: User, lab_id, label) -> None:
    """入课前校验设备座位：实验室一致、座位存在且没被别人占用。

    为什么要先校验再入课：座位被占时直接把学生塞进课堂，会留下一条「人在课里、
    座位却是别人的」的脏状态，教师看板与座位表都会对不上。
    """
    lab = _device_lab(s, lab_id)
    clean = _normalize_label(label)
    if not lab or not clean:
        return
    _validate_seat(lab, clean)
    occupant = SeatAssignment.get_or_none(SeatAssignment.session == s,
                                         SeatAssignment.seat_label == clean)
    if occupant and occupant.student_id != student.id:
        other = occupant.student
        raise BizError(f"座位 {clean} 已被 {other.display_name or other.username} 占用，"
                       f"请检查设备位置设置", 409, "SEAT_TAKEN")


def bind_device_seat(s: Session, student: User, lab_id, label) -> dict | None:
    """入课后把设备座位落到本节课：专用端的座位由设备位置决定，不由学生点选。

    没有排座位表的课直接返回 None —— 设备位置只在有座位表的课上才有意义。
    """
    lab = _device_lab(s, lab_id)
    clean = _normalize_label(label)
    if not lab or not clean:
        return None
    return _write_seat(s, lab, student, clean, student)


def release_seat(student: User, sid: int) -> dict:
    s = _session_or_404(sid)
    a = SeatAssignment.get_or_none(SeatAssignment.session == s,
                                   SeatAssignment.student == student)
    if not a:
        return {"ok": True, "released": False}
    label = a.seat_label
    a.delete_instance()
    _push_seats(s, {"action": "release", "student_id": student.id,
                    "student_name": student.display_name or student.username,
                    "seat_label": label})
    return {"ok": True, "released": True, "seat_label": label}


def assign_seat(teacher: User, sid: int, student_id: int, label: str) -> dict:
    """教师（或管理员）替学生安排座位：现场设备打不开时用得上。"""
    s = _session_or_404(sid)
    if teacher.role != "admin" and s.teacher_id != teacher.id:
        raise BizError("实验课不存在", 404, "NOT_FOUND")
    _require_live(s)
    lab = lab_of(s)
    if not lab:
        raise BizError("本节课没有安排座位表，请先在实验室里配置座位", 409, "NO_SEAT_MAP")
    if not StudentSession.select().where(StudentSession.session == s,
                                         StudentSession.student == student_id).exists():
        raise BizError("该学生不在本次实验课中", 404, "NOT_FOUND")
    stu = User.get_or_none(User.id == student_id)
    if not stu:
        raise BizError("学生不存在", 404, "NOT_FOUND")
    out = _write_seat(s, lab, stu, _normalize_label(label), teacher)
    _audit(teacher, "seat.assign", f"session:{s.id}:student:{student_id}",
           {"seat": out["seat_label"]})
    return out


def clear_seat(teacher: User, sid: int, student_id: int) -> dict:
    s = _session_or_404(sid)
    if teacher.role != "admin" and s.teacher_id != teacher.id:
        raise BizError("实验课不存在", 404, "NOT_FOUND")
    a = SeatAssignment.get_or_none(SeatAssignment.session == s,
                                   SeatAssignment.student == student_id)
    if not a:
        return {"ok": True, "released": False}
    label = a.seat_label
    a.delete_instance()
    _push_seats(s, {"action": "release", "student_id": student_id, "seat_label": label})
    _audit(teacher, "seat.clear", f"session:{s.id}:student:{student_id}", {"seat": label})
    return {"ok": True, "released": True, "seat_label": label}


def mark_checked_in(student: User, sid: int) -> None:
    """学生开始实验时把座位状态标为已入座，教师端能区分「约了座没来」。"""
    a = SeatAssignment.get_or_none(SeatAssignment.session_id == sid,
                                   SeatAssignment.student == student)
    if a and a.status != "checked_in":
        a.status = "checked_in"
        a.updated_at = datetime.utcnow()
        a.save()
        _push_seats(_session_or_404(sid), {"action": "checked_in",
                                           "student_id": student.id,
                                           "seat_label": a.seat_label})


# ============================================================ 审计
def _audit(actor: User | None, action: str, target: str, meta: dict | None = None) -> None:
    from .models import AuditLog
    AuditLog.create(actor=actor, action=action, target=target[:128],
                    meta=dumps(meta or {}))
