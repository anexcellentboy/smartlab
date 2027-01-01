"""实验预习推送：教师把自己看中的实验推荐给本班学生。

为什么单独建表而不是复用「学生的实验列表」：
  实验库是全校共享池，任何教师都能看到、编辑任何实验；但学生端「我的实验」
  只列自己老师创建的实验（避免学生看到别班老师的实验）。推送表把「教师 →
  本班学生」的推荐关系显式记下来，学生端据此把被推荐的实验并进预习列表，
  于是教师可以把同事的好实验推荐给自己班，而不必先复制一份。

边界：
  - 只能推给自己的学生（User.teacher == 推送人），越权的 id 逐条跳过；
  - 同一实验对同一学生重复推送只更新留言/地点/课时间，不新增行（靠唯一索引 + upsert）；
"""
from __future__ import annotations

import re
from datetime import datetime

from .errors import BizError
from .models import Experiment, User
from .models_ext import LabRoom, Notification, PreviewPush
from .services_equipment import equipment_of, summary_text


LOCATION_MAX = 128
CLASS_TIME_MAX = 64


def _normalise_ids(raw) -> list[int]:
    ids: list[int] = []
    for item in raw or []:
        try:
            sid = int(item)
        except (TypeError, ValueError):
            continue
        if sid not in ids:
            ids.append(sid)
    return ids


_DATETIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})")


def _normalise_class_time(raw) -> str:
    """实验课时间必须带日期和时间：把前端的 `2026-11-12T14:00` 统一成可读格式。

    浏览器 datetime-local 交上来的是 ISO 形式（T 分隔）；通知与预习列表直接展示，
    所以落库前换成「2026-11-12 14:00」。历史手填文本（如「周三 第 3-4 节」）原样保留，
    避免升级后老推送显示为空。
    """
    text = (raw or "").strip()
    m = _DATETIME_RE.match(text)
    if m:
        return f"{m.group(1)} {m.group(2)}"[:CLASS_TIME_MAX]
    return text[:CLASS_TIME_MAX]


def _clean_place(location, class_time) -> tuple[str, str]:
    """地点/课时间只做去空白与截断：允许手填，不强制来自实验室库。"""
    return ((location or "").strip()[:LOCATION_MAX],
            _normalise_class_time(class_time))


def _resolve_lab(raw_lab_id, location: str) -> tuple[int | None, str, str]:
    """解析教师选的实验室 → (lab_id, 名称快照, 地点)。

    地点优先用教师填的（前端选实验室后会自动带出，仍可改）；没填才回退到
    实验室的「楼栋 + 门牌」。实验室不存在时直接报错，避免把学生引到错误地点。
    """
    try:
        lab_id = int(raw_lab_id) if raw_lab_id not in (None, "") else 0
    except (TypeError, ValueError):
        lab_id = 0
    if not lab_id:
        return None, "", location
    lab = LabRoom.get_or_none(LabRoom.id == lab_id)
    if not lab:
        raise BizError("实验室不存在，请重新选择", 404, "NOT_FOUND")
    if not location:
        location = " ".join(x for x in (lab.location, lab.code) if x)[:LOCATION_MAX]
    return lab.id, lab.name[:64], location


def _notice_body(teacher: User, e: Experiment, note: str, lab_name: str,
                 location: str, class_time: str) -> str:
    """站内通知正文：实验名称 + 实验器材 + 实验室 + 地点 + 实验课时间 + 留言。

    这些字段可能为空（教师只写了留言），空行不输出，避免通知里出现「地点：」。
    器材清单也放进来：学生要提前准备什么，光看标题是看不出来的。
    """
    lines = [f"{teacher.display_name or teacher.username} 老师推荐你先看这个实验",
             f"实验：{e.title}"]
    materials = summary_text(equipment_of(e))
    if materials:
        lines.append(f"实验器材：{materials}")
    if lab_name:
        lines.append(f"实验室：{lab_name}")
    if location:
        lines.append(f"地点：{location}")
    if class_time:
        lines.append(f"上课时间：{class_time}")
    if note:
        lines.append(f"留言：{note}")
    return "\n".join(lines)


def push_preview(teacher: User, exp_id: int, student_ids, note: str = "",
                 location: str = "", class_time: str = "",
                 lab_id=None) -> dict:
    """把实验推送给若干本班学生；返回实际推送人数与逐条跳过原因。"""
    e = Experiment.get_or_none((Experiment.id == exp_id) & Experiment.deleted_at.is_null())
    if not e:
        raise BizError("实验不存在", 404, "NOT_FOUND")

    ids = _normalise_ids(student_ids)
    if not ids:
        raise BizError("请选择要推送的学生", 400, "VALIDATION")

    note = (note or "").strip()[:200]
    location, class_time = _clean_place(location, class_time)
    lab_id, lab_name, location = _resolve_lab(lab_id, location)
    # 只允许推给「自己名下、且仍是学生角色」的账号
    allowed = {
        u.id for u in User.select().where(
            (User.id.in_(ids)) & (User.teacher == teacher) & (User.role == "student"))
    }

    now = datetime.utcnow()
    pushed: list[int] = []
    skipped: list[dict] = []
    for sid in ids:
        if sid not in allowed:
            skipped.append({"student_id": sid, "reason": "不是你的学生"})
            continue
        row = PreviewPush.get_or_none((PreviewPush.experiment == e) &
                                      (PreviewPush.student_id == sid))
        if row:
            row.teacher = teacher
            row.note = note
            row.location = location
            row.class_time = class_time
            row.lab_id = lab_id
            row.lab_name = lab_name
            row.read = False
            row.updated_at = now
            row.save()
        else:
            PreviewPush.create(experiment=e, teacher=teacher, student_id=sid,
                               note=note, location=location, class_time=class_time,
                               lab_id=lab_id, lab_name=lab_name, created_at=now)
        # 站内通知留痕：学生端将来接入通知中心时不必再补数据
        Notification.create(
            user_id=sid, kind="preview",
            title=f"实验预习：{e.title}"[:128],
            body=_notice_body(teacher, e, note, lab_name, location, class_time),
            level="info", link="/student",
        )
        pushed.append(sid)

    from .services import _audit
    _audit(teacher, "experiment.push_preview", f"experiment:{exp_id}",
           {"students": len(pushed), "note": note, "lab_id": lab_id,
            "lab_name": lab_name, "location": location, "class_time": class_time})

    return {"pushed": len(pushed), "student_ids": pushed, "skipped": skipped}


def manage_pushes(teacher: User, exp_id: int, student_ids, note: str = "",
                  location: str = "", class_time: str = "",
                  lab_id=None) -> dict:
    """把「本教师在此实验上的推送名单」整体替换为 student_ids（增删都由它决定）。

    与 push_preview 的区别：push_preview 只做追加/更新，无法撤销；本函数以
    “当前名单”为准——不在名单里的旧推送会被删除，因此既能追加也能取消，
    是教师端「更改推送名单」的实现。空名单等价于取消本教师在此实验上的全部推送。
    """
    e = Experiment.get_or_none((Experiment.id == exp_id) & Experiment.deleted_at.is_null())
    if not e:
        raise BizError("实验不存在", 404, "NOT_FOUND")

    ids = _normalise_ids(student_ids)
    # 只认「自己名下、且仍是学生」的账号；不在其中的逐条跳过
    allowed = {
        u.id for u in User.select().where(
            (User.id.in_(ids)) & (User.teacher == teacher) & (User.role == "student"))
    } if ids else set()

    note = (note or "").strip()[:200]
    location, class_time = _clean_place(location, class_time)
    lab_id, lab_name, location = _resolve_lab(lab_id, location)
    now = datetime.utcnow()

    # 先清掉“本教师 + 本实验”里已不在新名单中的推送（即取消这些学生）
    existing = list(PreviewPush.select().where(
        (PreviewPush.experiment == e) & (PreviewPush.teacher == teacher)))
    existing_ids = {r.student_id for r in existing}
    removed = 0
    for r in existing:
        if r.student_id not in allowed:
            r.delete_instance()
            removed += 1

    pushed: list[int] = []
    skipped: list[dict] = []
    for sid in ids:
        if sid not in allowed:
            skipped.append({"student_id": sid, "reason": "不是你的学生"})
            continue
        row = PreviewPush.get_or_none((PreviewPush.experiment == e) &
                                      (PreviewPush.student_id == sid))
        if row:
            row.teacher = teacher
            row.note = note
            row.location = location
            row.class_time = class_time
            row.lab_id = lab_id
            row.lab_name = lab_name
            row.read = False
            row.updated_at = now
            row.save()
        else:
            PreviewPush.create(experiment=e, teacher=teacher, student_id=sid,
                               note=note, location=location, class_time=class_time,
                               lab_id=lab_id, lab_name=lab_name, created_at=now)
            # 只对“新加进来”的学生发站内通知，重复保存不刷屏
            Notification.create(
                user_id=sid, kind="preview",
                title=f"实验预习：{e.title}"[:128],
                body=_notice_body(teacher, e, note, lab_name, location, class_time),
                level="info", link="/student",
            )
        pushed.append(sid)

    from .services import _audit
    _audit(teacher, "experiment.manage_preview_push", f"experiment:{exp_id}",
           {"students": len(pushed), "removed": removed, "note": note,
            "lab_id": lab_id, "lab_name": lab_name,
            "location": location, "class_time": class_time})

    return {"pushed": len(pushed), "removed": removed,
            "student_ids": pushed, "skipped": skipped}


def clear_pushes(teacher: User, exp_id: int) -> dict:
    """取消本教师在某实验上的全部推送（学生的预习列表里随之移除）。"""
    e = Experiment.get_or_none((Experiment.id == exp_id) & Experiment.deleted_at.is_null())
    if not e:
        raise BizError("实验不存在", 404, "NOT_FOUND")
    removed = (PreviewPush.delete().where(
        (PreviewPush.experiment == e) & (PreviewPush.teacher == teacher)).execute())
    from .services import _audit
    _audit(teacher, "experiment.clear_preview_push", f"experiment:{exp_id}",
           {"removed": removed})
    return {"removed": removed}


def cancel_on_class_start(teacher: User, exp_id: int) -> int:
    """开课后自动取消该实验的预习推送（返回取消条数）。

    开课意味该实验已进入课堂，预习推荐失去意义；只清「本教师」在此实验上的推送，
    不影响其他老师对同一共享实验的推送。这里不发站内通知（撤回不需要单独提醒）。
    """
    e = Experiment.get_or_none((Experiment.id == exp_id) & Experiment.deleted_at.is_null())
    if not e:
        return 0
    removed = (PreviewPush.delete().where(
        (PreviewPush.experiment == e) & (PreviewPush.teacher == teacher)).execute())
    if removed:
        from .services import _audit
        _audit(teacher, "experiment.auto_cancel_preview_push", f"experiment:{exp_id}",
               {"removed": removed})
    return removed


def remove_push(teacher: User, exp_id: int, student_id: int) -> dict:
    """取消对单个学生的推送（本教师 + 本实验范围内）。"""
    e = Experiment.get_or_none((Experiment.id == exp_id) & Experiment.deleted_at.is_null())
    if not e:
        raise BizError("实验不存在", 404, "NOT_FOUND")
    removed = (PreviewPush.delete().where(
        (PreviewPush.experiment == e) & (PreviewPush.teacher == teacher) &
        (PreviewPush.student_id == student_id)).execute())
    from .services import _audit
    _audit(teacher, "experiment.remove_preview_push", f"experiment:{exp_id}",
           {"student_id": student_id, "removed": removed})
    return {"removed": removed}


def pushes_of(exp_id: int, teacher: User | None = None) -> dict:
    """某实验当前被推送给了哪些学生（教师端展示/管理用）。

    teacher 非空时只返回该教师推送的记录——教师端管理自己班的推送名单，
    不应看到/误删别的老师推给自己班学生的记录。
    """
    query = (PreviewPush.select(PreviewPush, User)
             .join(User, on=PreviewPush.student)
             .where(PreviewPush.experiment == exp_id))
    if teacher is not None:
        query = query.where(PreviewPush.teacher == teacher)
    rows = query.order_by(PreviewPush.id.desc())
    items = [{
        "student_id": r.student_id,
        "student_name": r.student.display_name or r.student.username,
        "note": r.note,
        "lab_id": r.lab_id,
        "lab_name": r.lab_name,
        "location": r.location,
        "class_time": r.class_time,
        "read": r.read,
        "pushed_at": r.created_at.isoformat(),
    } for r in rows]
    return {"items": items, "total": len(items)}


def student_preview_map(student: User) -> dict[int, dict]:
    """学生的「被推送实验 → 推送信息」，供学生端列表合并与标记。"""
    rows = (PreviewPush.select(PreviewPush, User)
            .join(User, on=PreviewPush.teacher)
            .where(PreviewPush.student == student))
    out: dict[int, dict] = {}
    for r in rows:
        out[r.experiment_id] = {
            "note": r.note,
            "lab_id": r.lab_id,
            "lab_name": r.lab_name,
            "location": r.location,
            "class_time": r.class_time,
            "teacher_name": r.teacher.display_name or r.teacher.username,
            "pushed_at": r.created_at.isoformat(),
            "read": r.read,
            "from_my_teacher": r.teacher_id == student.teacher_id,
        }
    return out


def mark_read(student: User, exp_id: int) -> None:
    """学生打开过被推送的实验后标记已读（下次列表里不再高亮）。"""
    PreviewPush.update(read=True).where(
        (PreviewPush.student == student) & (PreviewPush.experiment == exp_id)).execute()
