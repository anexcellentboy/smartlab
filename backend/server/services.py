"""服务层：业务规则与编排，不依赖 Flask 请求/响应对象。

分层约定：
  controller(routes)  → 只解析入参、调用服务、格式化响应
  service(本模块)     → 业务规则、事务、跨表编排、实时推送
  repository          → 直接用 Peewee 的 select/update，不做业务判断
控制器抛 BizError，由 errors.py 统一转成规范错误结构。
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta

from peewee import IntegrityError

from .errors import BizError
from .models import (Event, Experiment, Recording, Review, Session,
                     StudentSession, User, db)
from .models_ext import TeacherNote, dumps, loads
from .organizations import teachers_students
# 器材清单的归一化与读取集中在一个小模块里：推荐链路、预习推送、迁移补齐共用同一套规则
from .services_equipment import equipment_of, normalize_equipment


# ============================================================ 学生管理
def add_student(teacher: User, username: str, password: str, display_name: str = "",
                grade: str = "", class_name: str = "") -> User:
    username = (username or "").strip()
    if not username or len(password or "") < 6:
        raise BizError("用户名必填，密码至少 6 位", 400, "VALIDATION")
    if User.select().where(User.username == username).exists():
        raise BizError("用户名已存在", 409, "CONFLICT")
    u = User(username=username, role="student", display_name=(display_name or username).strip(),
             teacher=teacher,
             grade=(grade or "").strip()[:32], class_name=(class_name or "").strip()[:32])
    u.set_password(password)
    u.save()
    # 同步到组织（若教师有组织）
    from .organizations import Org, OrgMember
    org = Org.select().where(Org.owner == teacher).first()
    if org:
        OrgMember.get_or_create(org=org, user=u, defaults={"role": "student"})
    _audit(teacher, "student.create", f"user:{u.id}", {"username": username})
    return u


# 邀请码（create_invite / consume_invite）已随 Android 端一并下线。
# 它唯一的消费入口是 /api/devices/pair（学生端 App 扫码配对），
# 而该形态已删除；教师端改用「添加学生」直接建号。
# Invite 表保留在 models_ext 中不删，只为兼容已有数据库（迁移只做增量，不删表）。

def set_student_active(teacher: User, student_id: int, active: bool) -> User:
    u = User.get_or_none(User.id == student_id, User.role == "student")
    if not u:
        raise BizError("学生不存在", 404, "NOT_FOUND")
    if teacher.role != "admin" and u.id not in {s.id for s in teachers_students(teacher)}:
        raise BizError("该学生不在你的班级中", 403, "FORBIDDEN")
    u.active = active
    u.save()
    _audit(teacher, "student.toggle", f"user:{u.id}", {"active": active})
    return u


def update_student(teacher: User, student_id: int, display_name: str | None = None,
                   grade: str | None = None, class_name: str | None = None,
                   active: bool | None = None) -> User:
    """教师编辑本班学生资料：改年级/班级/姓名/启停。

    改口令仍归管理员（最小权限）。年级/班级更新后，教师端列表与筛选、学生端的
    「年级·班级」归属同步生效；与账号创建共用同一套字段约束（≤32 字）。
    """
    u = User.get_or_none(User.id == student_id, User.role == "student")
    if not u:
        raise BizError("学生不存在", 404, "NOT_FOUND")
    if teacher.role != "admin" and u.id not in {s.id for s in teachers_students(teacher)}:
        raise BizError("该学生不在你的班级中", 403, "FORBIDDEN")
    changed: dict = {}
    if display_name is not None:
        name = str(display_name).strip()[:64]
        if name:
            u.display_name = name
            changed["display_name"] = name
    if grade is not None:
        u.grade = str(grade).strip()[:32]
        changed["grade"] = u.grade
    if class_name is not None:
        u.class_name = str(class_name).strip()[:32]
        changed["class_name"] = u.class_name
    if active is not None and bool(active) != bool(u.active):
        u.active = bool(active)
        changed["active"] = u.active
        if not u.active:
            from .security import revoke_user_tokens
            revoke_user_tokens(u)
    if not changed:
        return u
    u.save()
    _audit(teacher, "student.update", f"user:{u.id}", changed)
    return u


MAX_BULK = 200      # 批量导入/删除的上限：再多就该走导入文件而不是在浏览器里勾选


def _manageable_student_ids(teacher: User) -> set[int]:
    """教师可管理的账号 id：自己名下（多教师模式为本组织）的学生，**含已停用的**。

    不能直接复用 teachers_students()：它只返回启用中的学生，而批量删除恰恰要能
    处理已经停用的账号（重复导入、清理旧号），否则这些号既删不掉也看不见。
    """
    from .organizations import OrgMember, multi_teacher_infer
    org_ids = [m.org_id for m in OrgMember.select().where(OrgMember.user == teacher)] \
        if multi_teacher_infer() else []
    if org_ids:
        member_ids = {m.user_id for m in OrgMember.select().where(
            (OrgMember.org.in_(org_ids)) & (OrgMember.role == "student"))}
        if not member_ids:
            return set()
        return {u.id for u in User.select().where(
            (User.id.in_(member_ids)) & (User.role == "student"))}
    return {u.id for u in User.select().where(
        (User.role == "student") & (User.teacher == teacher))}


def disable_users(actor: User, ids, note: str = "") -> dict:
    """批量删除账号（软删除）：账号不可登录，历史实验/事件/复盘全部保留。

    为什么是软删除：User 被 Session/Event/StudentSession 以 CASCADE 引用，
    真删会把一整学期的课堂、录像、复盘一起带走。所谓「删除账号」在教学系统里
    等价于「停用 + 移出名册」，历史数据必须留着。

    权限：
      - 管理员：任意账号，但不能删自己，且必须留下至少一个启用的管理员；
      - 教师：只限自己班的学生（已停用的也算，方便清理）。
    重复调用是幂等的：已停用的账号会再次出现在 disabled 里，不会报错。
    """
    from .security import revoke_user_tokens
    if not isinstance(ids, list) or not ids:
        raise BizError("请选择要删除的账号", 400, "VALIDATION")
    if len(ids) > MAX_BULK:
        raise BizError(f"单次最多删除 {MAX_BULK} 个账号", 400, "VALIDATION")
    clean: list[int] = []
    for raw in ids:
        try:
            uid = int(raw)
        except (TypeError, ValueError):
            raise BizError("账号 id 必须是整数", 400, "VALIDATION")
        if uid not in clean:
            clean.append(uid)

    allowed = None if actor.role == "admin" else _manageable_student_ids(actor)
    disabled: list[dict] = []
    skipped: list[dict] = []
    for uid in clean:
        u = User.get_or_none(User.id == uid)
        if not u:
            skipped.append({"id": uid, "username": "", "reason": "账号不存在"})
            continue
        if u.id == actor.id:
            skipped.append({"id": uid, "username": u.username, "reason": "不能删除自己的账号"})
            continue
        if allowed is not None and uid not in allowed:
            skipped.append({"id": uid, "username": u.username, "reason": "不在你的班级中"})
            continue
        if u.role == "admin" and not (actor.role == "admin" and getattr(actor, "is_super", False)):
            skipped.append({"id": uid, "username": u.username,
                            "reason": "只有超级管理员可以删除管理员账号"})
            continue
        if u.role == "admin" and getattr(u, "is_super", False) and u.active and User.select().where(
                (User.role == "admin") & (User.is_super == True) & (User.active == True)).count() <= 1:  # noqa: E712
            skipped.append({"id": uid, "username": u.username, "reason": "至少保留一个启用的超级管理员"})
            continue
        if u.role == "admin" and u.active and User.select().where(
                (User.role == "admin") & (User.active == True)).count() <= 1:  # noqa: E712
            skipped.append({"id": uid, "username": u.username, "reason": "至少保留一个启用的管理员"})
            continue
        if u.active:
            u.active = False
            u.save()
            revoke_user_tokens(u)
        disabled.append({"id": u.id, "username": u.username,
                         "name": u.display_name or u.username})
        _audit(actor, "user.delete", f"user:{u.id}",
               {"bulk": len(clean) > 1, "note": note})
    return {"disabled": disabled, "disabled_count": len(disabled), "skipped": skipped}


def batch_update_users(actor: User, ids, fields: dict) -> dict:
    """批量更新账号资料：按所选 ids 应用 fields 里提供的字段（缺省即不改动）。

    用途：管理员给整班学生统一改年级/班级、批量换老师、统一启停等。
    权限与单条更新一致：管理员可改任意账号（除最后一名启用管理员外）；
    教师只限本班学生。teacher_id / grade / class_name 仅作用于学生，subject 仅作用于教师。
    """
    if not isinstance(ids, list) or not ids:
        raise BizError("请选择要更新的账号", 400, "VALIDATION")
    if len(ids) > MAX_BULK:
        raise BizError(f"单次最多更新 {MAX_BULK} 个账号", 400, "VALIDATION")
    clean: list[int] = []
    for raw in ids:
        try:
            uid = int(raw)
        except (TypeError, ValueError):
            raise BizError("账号 id 必须是整数", 400, "VALIDATION")
        if uid not in clean:
            clean.append(uid)

    # 只取白名单字段，避免前端误传/注入无关字段
    allowed_fields = ("grade", "class_name", "teacher_id", "subject", "active")
    patch = {k: fields[k] for k in allowed_fields if k in fields and fields[k] is not None}

    allowed = None if actor.role == "admin" else _manageable_student_ids(actor)
    updated: list[dict] = []
    skipped: list[dict] = []
    for uid in clean:
        u = User.get_or_none(User.id == uid)
        if not u:
            skipped.append({"id": uid, "username": "", "reason": "账号不存在"})
            continue
        if allowed is not None and uid not in allowed:
            skipped.append({"id": uid, "username": u.username, "reason": "不在你的班级中"})
            continue
        if u.role == "admin" and not (actor.role == "admin" and getattr(actor, "is_super", False)):
            skipped.append({"id": uid, "username": u.username,
                            "reason": "只有超级管理员可以修改管理员账号"})
            continue
        # 不能停用最后一名启用的超级管理员 / 管理员
        if patch.get("active") is False and u.role == "admin":
            if getattr(u, "is_super", False) and User.select().where(
                    (User.role == "admin") & (User.is_super == True) & (User.active == True)).count() <= 1:  # noqa: E712
                skipped.append({"id": uid, "username": u.username,
                                "reason": "至少保留一个启用的超级管理员"})
                continue
            if User.select().where(
                    (User.role == "admin") & (User.active == True)).count() <= 1:  # noqa: E712
                skipped.append({"id": uid, "username": u.username, "reason": "至少保留一个启用的管理员"})
                continue
        changed: dict = {}
        if "grade" in patch and u.role == "student":
            u.grade = str(patch["grade"]).strip()[:32]
            changed["grade"] = u.grade
        if "class_name" in patch and u.role == "student":
            u.class_name = str(patch["class_name"]).strip()[:32]
            changed["class_name"] = u.class_name
        if "subject" in patch and u.role == "teacher":
            u.subject = str(patch["subject"]).strip()[:32]
            changed["subject"] = u.subject
        if "teacher_id" in patch and u.role == "student":
            tid = patch["teacher_id"]
            u.teacher = User.get_or_none(User.id == int(tid), User.role == "teacher") if tid else None
            changed["teacher_id"] = u.teacher_id
        if "active" in patch and bool(patch["active"]) != bool(u.active):
            u.active = bool(patch["active"])
            changed["active"] = u.active
            if not u.active:
                from .security import revoke_user_tokens
                revoke_user_tokens(u)
        if not changed:
            skipped.append({"id": uid, "username": u.username,
                            "reason": "无变化（字段不适用或值相同）"})
            continue
        try:
            u.save()
        except IntegrityError:
            skipped.append({"id": uid, "username": u.username,
                            "reason": "账号更新失败（唯一约束冲突），请刷新后重试"})
            continue
        updated.append({"id": u.id, "username": u.username,
                       "name": u.display_name or u.username, "changed": changed})
        _audit(actor, "user.update", f"user:{u.id}", {"bulk": True, **changed})
    return {"updated": updated, "updated_count": len(updated), "skipped": skipped}


# ============================================================ 实验与查验点
def _normalize_points(points: list[dict]) -> list[dict]:
    out = []
    for i, c in enumerate(points or [], start=1):
        cid = str(c.get("id") or f"cp_{i}").strip()
        if not cid.startswith("cp_"):
            cid = f"cp_{cid}"
        out.append({
            "id": cid,
            "name": str(c.get("name") or c.get("title") or f"查验点{i}")[:40],
            "desc": str(c.get("desc") or c.get("expected") or "")[:300],
            "criteria": str(c.get("criteria") or "")[:200],
            "category": str(c.get("category") or "操作"),
            "danger": str(c.get("danger") or c.get("danger_level") or "low"),
            "advice": str(c.get("advice") or c.get("hint") or "")[:40],
            "source": c.get("source") or "manual",
        })
    return out


def create_experiment(teacher: User, payload: dict) -> Experiment:
    title = (payload.get("title") or "").strip()
    if not title:
        raise BizError("实验标题必填", 400, "VALIDATION")
    e = Experiment(
        title=title[:128],
        subject=(payload.get("subject") or "").strip()[:64],
        grade=(payload.get("grade") or "").strip()[:32],
        description=(payload.get("description") or "").strip(),
        procedure=(payload.get("procedure") or "").strip(),
        teacher=teacher,
        shared=True,      # 实验库不提供「不共享」：管理员与教师建的实验一律进同一个共享池
    )
    if payload.get("checkpoints"):
        e.checkpoints = dumps(_normalize_points(payload["checkpoints"]))
        e.danger_rules = dumps(payload.get("danger_rules") or [])
    if payload.get("record_template") is not None:
        from .services_records import normalize_template
        e.record_template = dumps(normalize_template(payload.get("record_template")))
    if payload.get("equipment") is not None:
        e.equipment = dumps(normalize_equipment(payload.get("equipment")))
    e.save()
    from .experiment_guard import touch
    touch()
    return e


def update_experiment(teacher: User, exp_id: int, payload: dict) -> Experiment:
    e = _get_experiment_editable(teacher, exp_id)
    for field in ("title", "subject", "grade", "description", "procedure"):
        if field in payload and payload[field] is not None:
            setattr(e, field, str(payload[field])[:32] if field == "grade" else str(payload[field]))
    # 共享是实验库的固定属性，不接受开关；顺手把历史遗留的「仅自己可见」纠正回来
    e.shared = True
    if payload.get("checkpoints") is not None:
        e.checkpoints = dumps(_normalize_points(payload["checkpoints"]))
    if payload.get("danger_rules") is not None:
        e.danger_rules = dumps(payload["danger_rules"])
    if payload.get("record_template") is not None:
        from .services_records import normalize_template
        e.record_template = dumps(normalize_template(payload["record_template"]))
    if payload.get("equipment") is not None:
        e.equipment = dumps(normalize_equipment(payload["equipment"]))
    e.save()
    # 人人可改之后，必须能查到「谁改过哪条实验」，出问题才追得回
    _audit(teacher, "experiment.update", f"experiment:{exp_id}", {"title": e.title})
    from .experiment_guard import touch
    touch()
    return e


def can_view_experiment(user: User, e: Experiment) -> bool:
    """可见性：实验库是一个共享池，列表里出现的实验谁都能看。

    老库里可能还留着 shared=0 的历史数据，这里不再据此拦截 —— 可见性以列表为准，
    写权限另由 _get_experiment_owned 把关。
    """
    return True


def _get_experiment(teacher: User, exp_id: int) -> Experiment:
    """读 / 用权限。共享实验可以「拿来看、拿来开课」，这是统一实验库的前提。

    已软删除的实验按「不存在」处理，只能从回收站恢复（见 restore_experiment）。
    """
    e = Experiment.get_or_none((Experiment.id == exp_id) & Experiment.deleted_at.is_null())
    if not e:
        raise BizError("实验不存在", 404, "NOT_FOUND")
    if not can_view_experiment(teacher, e):
        raise BizError("无权访问该实验", 403, "FORBIDDEN")
    return e


def _get_experiment_editable(teacher: User, exp_id: int) -> Experiment:
    """写权限（编辑查验点/红线/说明）。

    实验库是全校共享资产：**任何教师都能直接编辑任何实验**，与作者是谁无关。
    这样同事之间互相补充查验点、修订判定标准都不需要先复制一份；
    代价是存在互相覆盖的可能，所以每次编辑都会写审计日志（见 update 调用方）。
    """
    e = _get_experiment(teacher, exp_id)
    if teacher.role not in ("admin", "teacher"):
        raise BizError("无权修改该实验", 403, "FORBIDDEN")
    return e


def _get_experiment_owned(teacher: User, exp_id: int) -> Experiment:
    """删除权限。实验库统一共享、权限一致：**任何教师与管理员都能删除，与作者无关**。

    学生越权由路由层 role_required 拦截；这里仅按角色兜底。
    """
    e = _get_experiment(teacher, exp_id)
    if teacher.role not in ("admin", "teacher"):
        raise BizError("无权删除该实验", 403, "FORBIDDEN")
    return e


def list_experiments(teacher: User, grade: str = "", subject: str = "") -> list[Experiment]:
    """统一实验库列表：只有「全校共享池」这一个视图。

    不再按作者过滤 —— 管理员与教师建的实验都进同一个池子，谁都能看到、都能开课。
    是否归属自己（is_mine）只影响「编辑/删除」按钮，不影响列表可见性。
    grade / subject 是页面上的筛选条件（空串表示不筛）。
    """
    # 自愈入口：实验表被外部清空时，从快照/回收站自动写回，不必等重启。
    # 放在读路径上，教师一打开实验库就能恢复（删除来源排查期间尤其重要）。
    from .experiment_guard import heal_if_empty
    heal_if_empty()

    q = Experiment.select().where(Experiment.deleted_at.is_null())
    if grade:
        q = q.where(Experiment.grade == grade)
    if subject:
        q = q.where(Experiment.subject == subject)
    return list(q.order_by(Experiment.id.desc()))


def delete_experiment(teacher: User, exp_id: int) -> None:
    """删除实验。任何教师与管理员都能删（与作者无关），但保留两道数据安全闸门：

      1. 正在上课的不删（学生还在看板里）；
      2. 会误删「其他教师」历史课堂的不删 —— Session.experiment 是 CASCADE，
         删实验会把别人的课堂/事件/录像一起带走。以「删除者本人」为准：删自己用过的可以，
         删别人用过的会被拦。
    """
    e = _get_experiment_owned(teacher, exp_id)
    if Session.select().where(Session.experiment == e, Session.status == "live").exists():
        raise BizError("该实验正在上课中，不能删除", 409, "CONFLICT")
    if Session.select().where((Session.experiment == e) &
                              (Session.teacher != teacher)).exists():
        raise BizError("已有其他教师用该实验开过课，删除会连带清掉他们的历史数据；"
                       "请保留该实验，或新建一个实验替代", 409, "CONFLICT")
    # 软删除：行保留、历史课堂保留，回收站可恢复。即使有人绕过应用层物理删除，
    # 020 迁移建的 BEFORE DELETE 触发器也会把整行写进 experiment_trash（双保险）。
    e.deleted_at = datetime.utcnow()
    e.save(only=[Experiment.deleted_at])
    _audit(teacher, "experiment.delete", f"experiment:{exp_id}",
           {"title": e.title, "soft": True})


def restore_experiment(teacher: User, exp_id: int) -> Experiment:
    """从回收站恢复实验：先找软删除行，再退回物理删除兜底表。"""
    if teacher.role not in ("admin", "teacher"):
        raise BizError("无权恢复该实验", 403, "FORBIDDEN")
    e = Experiment.get_or_none(Experiment.id == exp_id)
    if e is None:
        from .experiment_guard import restore_from_trash
        e = restore_from_trash(exp_id)
    if e is None:
        raise BizError("实验不存在或已被彻底清除", 404, "NOT_FOUND")
    if getattr(e, "deleted_at", None) is not None:
        e.deleted_at = None
        e.save(only=[Experiment.deleted_at])
    _audit(teacher, "experiment.restore", f"experiment:{exp_id}", {"title": e.title})
    from .experiment_guard import touch
    touch()
    return e


def list_experiment_trash(teacher: User) -> list[dict]:
    """回收站：软删除的实验 + 物理删除兜底保存的实验，按删除时间倒序。"""
    if teacher.role not in ("admin", "teacher"):
        raise BizError("无权查看回收站", 403, "FORBIDDEN")
    from .experiment_guard import trash_items
    return trash_items()


def clone_experiment(teacher: User, exp_id: int) -> Experiment:
    """把（自己的或共享的）实验复制一份到自己名下，便于二次修改。

    实验库里的实验一律共享，副本也不例外：复制出来的副本同样对其他教师可见、可开课。
    """
    src = _get_experiment(teacher, exp_id)
    e = Experiment(
        title=f"{src.title}（副本）"[:128],
        subject=src.subject,
        grade=getattr(src, "grade", "") or "",
        description=src.description,
        procedure=src.procedure,
        danger_rules=src.danger_rules,
        checkpoints=src.checkpoints,
        record_template=getattr(src, "record_template", "[]") or "[]",
        equipment=getattr(src, "equipment", "[]") or "[]",
        teacher=teacher,
        shared=True,
    )
    e.save()
    _audit(teacher, "experiment.clone", f"experiment:{e.id}", {"from": src.id})
    from .experiment_guard import touch
    touch()
    return e


def experiment_view(e: Experiment, with_points: bool = True,
                    viewer: User | None = None) -> dict:
    """实验对外视图。

    viewer 决定 is_mine / can_edit / can_delete：
      - 实验是全校共享资产，任何教师与管理员都能编辑（can_edit）；
      - 删除权限与编辑一致：任何教师与管理员都能删除（can_delete），不区分作者。
        （真正的数据安全闸门在 delete_experiment 里：上课中/会误删他人历史则拦下。）
    前端据此决定按钮显隐，不再自己比对 teacher_id。
    """
    data = {
        "id": e.id, "title": e.title, "subject": e.subject,
        "grade": getattr(e, "grade", "") or "",
        "description": e.description, "procedure": e.procedure,
        "teacher_id": e.teacher_id,
        "teacher_name": e.teacher.display_name or e.teacher.username,
        "shared": bool(getattr(e, "shared", True)),
        "is_mine": bool(viewer and e.teacher_id == viewer.id),
        "can_edit": bool(viewer and viewer.role in ("admin", "teacher")),
        "can_delete": bool(viewer and viewer.role in ("admin", "teacher")),
        "created_at": e.created_at.isoformat(),
    }
    if with_points:
        data["checkpoints"] = loads(e.checkpoints, [])
        data["danger_rules"] = loads(e.danger_rules, [])
        # 实验器材清单：编辑器用它回填，预习详情 / 教室大屏直接展示
        data["equipment"] = equipment_of(e)
        # 实验数据记录表的字段定义：编辑器用它回填，学生端据此渲染填写面板
        from .services_records import template_of
        data["record_template"] = template_of(e)
    return data


def normalize_suggestion(rec: dict) -> dict:
    """把模型/规则库的推荐结果收敛成前端可直接回填的形状。

    五块内容一次给出：`objective`（目标）、`description`（说明）、`procedure`（步骤）、
    `equipment`（实验器材）、`checkpoints`（查验点）、`record_template`（实验数据记录表）。
    记录表与器材用与实验编辑同一套归一化，保证 AI 推荐的字段能原样存进实验。
    """
    from .sciencepal_agent import sections_present
    from .services_records import normalize_template
    out = dict(rec or {})
    out["objective"] = str(out.get("objective") or "").strip()
    out["description"] = str(out.get("description") or "").strip()
    out["procedure"] = str(out.get("procedure") or "").strip()
    out["equipment"] = normalize_equipment(out.get("equipment") or [])
    out["checkpoints"] = _normalize_points(out.get("checkpoints") or [])
    out["record_template"] = normalize_template(out.get("record_template") or [])
    out["danger_rules"] = out.get("danger_rules") or []
    # 哪几块是规则库补齐的（平台 Agent 尚未同步新提示词时会用到），前端据此提示来源
    filled = [str(x) for x in (out.get("filled_by_rule") or [])]
    out["filled_by_rule"] = filled
    # sections 表示「模型真正给出的块」：被规则补齐的不算，否则前端无法区分来源
    out["sections"] = [s for s in sections_present(out) if s not in filled]
    # 平台输出被截断（结果由截断修复抢救出来）：前端提示靠后内容可能不完整
    out["truncated"] = bool(out.get("truncated"))
    # 推荐来源：sciencepal（平台 Agent）/ local_model（本地模型兜底）/ rule（规则库）
    out["provider"] = str(out.get("provider") or ("rule" if out.get("engine") == "rule" else ""))
    return out


def suggest_checkpoints(title: str, subject: str, description: str, procedure: str) -> dict:
    """AI 推荐实验设计：目标/说明、操作步骤、实验器材、查验点 + 危险红线、数据记录表。"""
    from .infer import recommend_checkpoints
    if not (title or "").strip():
        raise BizError("请先填写实验标题", 400, "VALIDATION")
    rec = recommend_checkpoints(title, subject, description, procedure)
    return normalize_suggestion(rec)


# ============================================================ 实验课（session）
def create_session(teacher: User, experiment_id: int, title: str = "",
                   lab_id=None, ai_auto_check: bool = True) -> dict:
    """开课。

    ai_auto_check 是开课选项：这节课要不要 AI 实时查验。默认开启；
    关掉后学生端只录像/采集，送检接口一律拒收（只做人工巡查）。
    """
    e = _get_experiment(teacher, experiment_id)
    if not loads(e.checkpoints, []):
        raise BizError("该实验还没有查验点，请先补充或使用 AI 推荐", 400, "VALIDATION")
    import random
    import string

    from . import services_lab as lab_svc
    lab = lab_svc.resolve_lab(teacher, lab_id)   # 选错/停用的实验室在开课前就拦住
    s = Session(experiment=e, teacher=teacher, title=(title or e.title)[:128],
                passcode="".join(random.choices(string.digits, k=6)),
                lab_id=lab.id if lab else None,
                ai_auto_check=bool(ai_auto_check))
    s.save()
    # 开课即进入课堂：自动取消该实验对本班学生的预习推送（只清本教师的，不影响他人）
    from . import services_preview as preview_svc
    preview_svc.cancel_on_class_start(teacher, e.id)
    # 有预约就顺手结掉：专用端不该在课已经上了之后还提示「即将开始」
    from . import services_booking as booking_svc
    try:
        booking_svc.mark_started(s)
    except Exception:
        pass                                  # 预约只是提示，不能让开课失败
    return session_view(s, include_code=True)


def _session_lab(s: Session):
    """本节的实验室与座位统计（列表页只需要这两个数，不拉整张座位表）。"""
    if not getattr(s, "lab_id", None):
        return None, 0, 0
    from .models_ext import LabRoom, SeatAssignment
    from .services_lab import disabled_seats
    lab = LabRoom.get_or_none(LabRoom.id == s.lab_id)
    if not lab:
        return None, 0, 0
    total = lab.rows * lab.cols - len(disabled_seats(lab))
    taken = SeatAssignment.select().where(SeatAssignment.session == s).count()
    return lab, total, taken


def session_view(s: Session, include_code: bool = False) -> dict:
    lab, seat_total, seats_taken = _session_lab(s)
    data = {
        "id": s.id, "title": s.title, "status": s.status, "experiment_id": s.experiment_id,
        "experiment_title": s.experiment.title, "teacher_id": s.teacher_id,
        "started_at": s.started_at.isoformat(), "ended_at": s.ended_at.isoformat() if s.ended_at else None,
        "students": StudentSession.select().where(StudentSession.session == s).count(),
        # 座位表：lab_id 为空表示这节课没有排座位（学生加入后不选座）
        "lab_id": s.lab_id, "lab_name": lab.name if lab else None,
        "lab_code": lab.code if lab else None,
        "seat_total": seat_total, "seats_taken": seats_taken,
        # 开课时选定的 AI 实时查验开关（教师看板、学生端提示都以它为准）
        "ai_auto_check": bool(getattr(s, "ai_auto_check", True)),
    }
    if include_code:
        data["passcode"] = s.passcode
        data["join_url"] = f"/student/join?session={s.id}"
    return data


def end_session(teacher: User, sid: int) -> None:
    s = Session.get_or_none(Session.id == sid, Session.teacher == teacher)
    if not s:
        raise BizError("实验课不存在", 404, "NOT_FOUND")
    with db.atomic():
        s.status = "ended"
        s.ended_at = datetime.utcnow()
        s.save()
        StudentSession.update(status="done", ended_at=datetime.utcnow()).where(
            StudentSession.session == s).execute()
        Event.create(session=s, student=teacher, student_id_ext=0, kind="system", severity="info",
                     content="教师结束了本次实验课")
    # 下课即封存实验档案：学生已经回不去控制台，草稿再留着也没人能补，直接转「待批阅」
    from .services_records import seal_drafts
    seal_drafts(s)
    from .realtime import to_session
    to_session(s.id, "session.state", {"session_id": s.id, "status": "ended"})


def session_board(teacher: User, sid: int) -> dict:
    """教师端实时看板：每个学生在各查验点的最新状态 + 事件流 + 待处理告警。"""
    s = Session.get_or_none(Session.id == sid)
    if not s or (teacher.role != "admin" and s.teacher_id != teacher.id):
        raise BizError("实验课不存在", 404, "NOT_FOUND")
    points = loads(s.experiment.checkpoints, [])
    entries = list(StudentSession.select().where(StudentSession.session == s))
    from .models_ext import CommandQueue, SeatAssignment
    from .services_lab import seat_overview
    seat_by_student = {a.student_id: a.seat_label for a in
                       SeatAssignment.select().where(SeatAssignment.session == s)}
    board = []
    for ss in entries:
        st = ss.student
        cps = ss.get_cp()
        pending_cmds = CommandQueue.select().where(
            (CommandQueue.session == s) & (CommandQueue.student == st)
            & (CommandQueue.status == "pending")).count()
        board.append({
            "student_id": st.id, "name": st.display_name or st.username,
            "status": ss.status, "checkpoints": cps,
            # 座位号给教师看板用：出了状况可以直接喊「B3 那位同学停一下」
            "seat_label": seat_by_student.get(st.id, ""),
            "alert_count": ss.alert_count, "danger_count": ss.danger_alert_count,
            "call_state": getattr(ss, "call_state", "none"),
            "online": bool(ss.last_heartbeat and
                           (datetime.utcnow() - ss.last_heartbeat) < timedelta(seconds=30)),
            "last_heartbeat": ss.last_heartbeat.isoformat() if ss.last_heartbeat else None,
            "pending_commands": pending_cmds,
            "progress": {
                "total": len(points),
                "pass": sum(1 for v in cps.values() if v == "pass"),
                "fail": sum(1 for v in cps.values() if v == "fail"),
                "warn": sum(1 for v in cps.values() if v == "warn"),
            },
        })
    events = [{
        "id": ev.id, "student_id": ev.student_id, "kind": ev.kind, "severity": ev.severity,
        "content": ev.content, "created_at": ev.created_at.isoformat(), "data": loads(ev.data),
    } for ev in Event.select().where(Event.session == s).order_by(Event.id.desc()).limit(80)]
    return {"session": session_view(s, include_code=True),
            "checkpoints": points, "danger_rules": loads(s.experiment.danger_rules, []),
            "students": board, "events": events,
            # 看板上的座位图：教师按座位找学生、或替设备故障的学生补排座位
            "seats": seat_overview(s, teacher)}


# ============================================================ 查验记录与告警
def submit_record(student: User, sid: int, rec: dict) -> dict:
    """学生端（或端侧模型）上报一次查验结果。幂等：同 client_event_id 不重复入库。"""
    ss = _student_session(student, sid)
    s = ss.session
    if s.status != "live":
        raise BizError("实验课已结束", 400, "SESSION_ENDED")
    if not getattr(s, "ai_auto_check", True):
        # 本课开课时关闭了 AI 实时查验：端侧判定同样不收，避免看板混入自动判定
        raise BizError("本节课未开启 AI 实时查验，请按老师要求人工操作", 409, "AI_DISABLED")
    cp_id = str(rec.get("checkpoint_id") or "")
    points = {c.get("id") for c in loads(s.experiment.checkpoints, [])}
    if cp_id not in points:
        raise BizError("查验点不存在", 400, "VALIDATION")
    status = str(rec.get("verdict") or "warn").lower()
    if status not in ("pass", "fail", "warn", "unknown"):
        raise BizError("判定值不合法", 400, "VALIDATION")
    key = str(rec.get("client_event_id") or "")[:64]
    if not key:
        raise BizError("缺少 client_event_id", 400, "VALIDATION")
    if Event.select().where((Event.session == s) & (Event.dedup_key == key)).exists():
        return {"ok": True, "duplicate": True, "checkpoint_status": ss.get_cp()}
    severity = "danger" if status == "fail" and rec.get("danger") else ("warn" if status != "pass" else "info")
    kind = {"pass": "checkpoint_pass", "fail": "checkpoint_fail"}.get(status, "checkpoint_warn")
    with db.atomic():
        Event.create(session=s, student=student, student_id_ext=student.id, kind=kind, severity=severity,
                     content=f"[{cp_id}] {(rec.get('reason') or rec.get('advice') or '')[:300]}",
                     data=dumps({"cp_id": cp_id, "advice": rec.get("advice", "")[:80],
                                 "confidence": rec.get("confidence"), "engine": rec.get("engine", "")}),
                     dedup_key=key)
        if ss.get_cp().get(cp_id) != status:
            ss.set_cp(cp_id, status)
        if severity != "info":
            ss.alert_count = (ss.alert_count or 0) + 1
            ss.save()
        if severity == "danger":
            ss.danger_alert_count = (ss.danger_alert_count or 0) + 1
            ss.save()
    from .realtime import to_session, to_teacher
    payload = {"session_id": s.id, "student_id": student.id, "student_name": student.display_name,
               "checkpoint_id": cp_id, "verdict": status, "severity": severity,
               "reason": rec.get("reason", ""), "advice": rec.get("advice", ""),
               "ts": datetime.utcnow().isoformat() + "Z"}
    to_session(s.id, "session.record", payload)
    to_teacher(s.teacher_id, "session.record", payload)
    return {"ok": True, "checkpoint_status": ss.get_cp()}


def raise_alert(student: User, sid: int, kind: str, message: str = "", cp_id: str = "") -> dict:
    """学生呼叫老师(sos) / 危险强提醒(danger) / 求助(help)。教师端即时推送 + 站内通知。"""
    if kind not in ("sos", "danger", "help"):
        raise BizError("告警类型不合法", 400, "VALIDATION")
    ss = _student_session(student, sid)
    s = ss.session
    severity = "danger" if kind in ("sos", "danger") else "warn"
    default = {"sos": "需要老师帮助", "danger": "检测到危险操作，请立即停止", "help": "有问题想请教"}[kind]
    content = (message or default)[:300]
    with db.atomic():
        ev = Event.create(session=s, student=student, kind=
                          "danger_alert" if kind == "danger" else "call_teacher",
                          severity=severity, content=content,
                          data=dumps({"alert_kind": kind, "cp_id": cp_id, "open": True}))
        ss.call_state = kind
        ss.save()
    from .models_ext import Notification
    from .realtime import to_session, to_student, to_teacher
    Notification.create(user=s.teacher, kind=f"alert_{kind}",
                        title=f"{student.display_name or student.username}：{content[:20]}",
                        body=content, level=severity, link=f"/teacher/sessions/{s.id}")
    payload = {"event_id": ev.id, "session_id": s.id, "student_id": student.id,
               "student_name": student.display_name or student.username,
               "kind": kind, "severity": severity, "message": content,
               "checkpoint_id": cp_id, "ts": datetime.utcnow().isoformat() + "Z",
               "status": "open"}
    to_teacher(s.teacher_id, "session.alert", payload)
    to_session(s.id, "session.alert", payload)
    to_student(student.id, "command", {"kind": "ack_alert", "event_id": ev.id})
    return payload


def ack_alert(teacher: User, event_id: int, note: str = "") -> dict:
    """教师现场处理完学生告警：结案该学生**当前**的全部活跃告警。

    只在事件的 data 里记「已处理」，事件本身仍然留在时间线供复盘；id 更大的
    新事件属于处理完之后的新情况，会重新出现在看板上。
    """
    ev = Event.get_or_none(Event.id == event_id)
    if not ev:
        raise BizError("告警不存在", 404, "NOT_FOUND")
    s = ev.session
    if teacher.role != "admin" and s.teacher_id != teacher.id:
        raise BizError("无权处理该告警", 403, "FORBIDDEN")
    note = note or ""
    now = datetime.utcnow().isoformat()
    stamp = {"open": False, "acked_by": teacher.id, "acked_at": now, "note": note[:200]}
    event_ids: list[int] = []
    with db.atomic():
        # 一个学生可能同时「呼叫老师 + 被 AI 判危险」并留下多条异常判定，
        # 教师点一次「已处理」是现场处置完这个人，不能点掉一条又弹下一条。
        # 只取看板事件窗口同样大的最近 80 条，更早的事件本来就不会上板。
        pending = (Event.select().where(
            (Event.session == s) & (Event.student == ev.student)
            & (Event.severity != "info") & (Event.id <= ev.id)
        ).order_by(Event.id.desc()).limit(80))
        for item in pending:
            data = loads(item.data)
            if not isinstance(data, dict):
                data = {}
            if data.get("open") is False:
                continue
            data.update(stamp)
            item.data = dumps(data)
            item.save()
            event_ids.append(item.id)
        StudentSession.update(call_state="none").where(
            (StudentSession.session == s) & (StudentSession.student == ev.student)).execute()
    # 重复确认（或事件此前已结案）时也要把 event_id 带给前端，避免红框卡住
    if ev.id not in event_ids:
        event_ids.append(ev.id)
    from .realtime import to_session, to_student, to_teacher
    payload = {"event_id": ev.id, "event_ids": event_ids,
               "acked_by": teacher.display_name or teacher.username,
               "note": note, "acked_at": now, "session_id": s.id, "student_id": ev.student_id}
    # 教师房间也要发：其它标签页 / 其它教师端的全局强提醒得一起消失
    to_teacher(s.teacher_id, "session.alert_ack", payload)
    to_session(s.id, "session.alert_ack", payload)
    to_student(ev.student_id, "command", {"kind": "alert_acked", "teacher": payload["acked_by"],
                                          "note": note})
    return payload


def send_command(teacher: User, sid: int, student_id: int, kind: str, payload: dict) -> dict:
    """教师 → 学生端命令：强提醒、暂停、恢复、推送新查验点。"""
    if kind not in ("teacher_alert", "pause", "resume", "reload_checkpoints", "speak"):
        raise BizError("命令类型不合法", 400, "VALIDATION")
    s = Session.get_or_none(Session.id == sid)
    if not s or (teacher.role != "admin" and s.teacher_id != teacher.id):
        raise BizError("实验课不存在", 404, "NOT_FOUND")
    from .models_ext import CommandQueue
    cmd = CommandQueue.create(session=s, student=student_id, kind=kind, payload=dumps(payload))
    if kind == "teacher_alert":
        Event.create(session=s, student=teacher, student_id_ext=student_id, kind="teacher_alert",
                     severity="warn", content=payload.get("message", "教师提醒")[:300])
    from .realtime import to_session, to_student
    out = {"id": cmd.id, "kind": kind, "payload": payload, "status": "pending"}
    to_student(student_id, "command", out)
    to_session(s.id, "session.command", {**out, "student_id": student_id})
    return out


def _student_session(student: User, sid: int) -> StudentSession:
    ss = StudentSession.get_or_none(StudentSession.session_id == sid,
                                    StudentSession.student == student)
    if not ss:
        raise BizError("未加入该实验课", 403, "FORBIDDEN")
    return ss


# ============================================================ 复盘
def build_review(student: User, sid: int) -> dict:
    ss = _student_session(student, sid)
    s = ss.session
    rev = Review.get_or_none(Review.session == s, Review.student == student)
    if rev:
        return review_view(rev)
    enqueue_review(s.id, student.id)   # 与教师端补生成共用同一套幂等逻辑
    return {"status": "pending", "message": "复盘生成中，请稍后刷新"}


def review_view(rev: Review) -> dict:
    return {"id": rev.id, "session_id": rev.session_id, "content": rev.content,
            "score": rev.score, "lessons": loads(rev.lessons, []),
            "created_at": rev.created_at.isoformat()}


def teacher_notes(sid: int, student_id: int) -> list[dict]:
    return [{"id": n.id, "checkpoint_id": n.checkpoint_id, "content": n.content,
             "author": n.author.display_name if n.author else "",
             "created_at": n.created_at.isoformat()}
            for n in TeacherNote.select().where(
                (TeacherNote.session == sid) & (TeacherNote.student == student_id))]


def add_teacher_note(teacher: User, sid: int, student_id: int, cp_id: str, content: str) -> dict:
    n = TeacherNote.create(session=sid, student=student_id, checkpoint_id=cp_id,
                           content=content[:500], author=teacher)
    return {"id": n.id}


# ------------------------------------------------------------ 复盘管理
_REVIEW_COUNTERS = {
    "checkpoint_pass": "pass",
    "checkpoint_fail": "fail",
    "checkpoint_warn": "warn",
    "danger_alert": "danger",
    "call_teacher": "help",
}

_EMPTY_COUNTERS = {"pass": 0, "fail": 0, "warn": 0, "danger": 0, "help": 0}

REVIEW_STATUS_TEXT = {"ready": "已生成", "generating": "生成中", "missing": "未生成"}


def review_session(teacher: User, sid: int) -> Session:
    """取本课并校验归属：非管理员只能看自己的实验课。"""
    s = Session.get_or_none(Session.id == sid)
    if not s or (teacher.role != "admin" and s.teacher_id != teacher.id):
        raise BizError("实验课不存在", 404, "NOT_FOUND")
    return s


def delete_session(teacher: User, sid: int) -> dict:
    """删除一节历史实验课（复盘与录像模块里的“删除历史实验”）。

    - 归属校验同复盘：教师只能删自己的课，管理员可删任意；
    - 正在进行的课不许删（先结束），避免学生还在看板时数据被抽走；
    - 数据库里学生关联/事件/录像/复盘/抽帧/座位都是 CASCADE，删 Session 一并清掉；
    - 磁盘上的录像与抽帧文件手动清理（尽力而为，删不掉不影响数据库删除）。
    """
    s = review_session(teacher, sid)
    if s.status == "live":
        raise BizError("这节课还在进行中，请先结束再删除", 409, "CONFLICT")
    title = s.title

    from . import storage
    from .models_ext import Frame
    rec_files = list(Recording.select().where(Recording.session == s))
    keys = [f"recordings/{r.filename}" for r in rec_files]
    keys += [f"frames/{f.filename}"
             for f in Frame.select().where(Frame.session == s) if f.filename]

    with db.atomic():
        s.delete_instance()   # 级联清 students/events/recordings/reviews/frames/seats

    removed = 0
    for key in keys:
        if storage.delete(key):
            removed += 1

    _audit(teacher, "session.delete", f"session:{sid}",
           {"title": title, "recordings": len(rec_files), "files_removed": removed})
    return {"deleted": True, "recordings": len(rec_files), "files_removed": removed}


def _review_jobs(sid: int) -> dict[int, str]:
    """本课排队/执行中的复盘任务：student_id → job.status。"""
    from .jobs import Job
    out: dict[int, str] = {}
    for job in Job.select().where(Job.kind == "generate_review",
                                  Job.status.in_(["queued", "running"])).order_by(Job.id):
        payload = loads(job.payload, {})
        try:
            if int(payload.get("session_id", -1)) == sid:
                out[int(payload.get("student_id", 0))] = job.status
        except (TypeError, ValueError):
            continue
    return out


def enqueue_review(sid: int, student_id: int) -> None:
    """幂等入队；已有历史任务（done/dead）时重新激活。

    为什么要激活而不是再入队：`Review` 与 Job 都按 (session, student) 幂等，
    但教师手动「重新生成」需要复用同一个键，否则队列里会堆积同名任务却都被
    唯一索引挡掉，表现为点了没反应。
    """
    from .jobs import Job, enqueue
    key = f"review:{sid}:{student_id}"
    job = Job.get_or_none(Job.idempotency_key == key)
    if not job:
        enqueue("generate_review", {"session_id": sid, "student_id": student_id},
                idempotency_key=key)
        return
    if job.status in ("queued", "running"):
        return
    job.status = "queued"
    job.attempts = 0
    job.run_after = datetime.utcnow()
    job.last_error = ""
    job.finished_at = None
    job.save()


def review_roster(teacher: User, sid: int, *, status: str = "", q: str = "",
                  sort: str = "name") -> dict:
    """复盘管理名册：每个加入过本课的学生一行，含过程统计与复盘状态。

    为什么按 StudentSession 而非事件流：全程没触发事件的学生同样要复盘，
    旧页面从事件里反推学生名单，会把「沉默的学生」漏掉，教师根本发现不了
    谁没有复盘。
    """
    s = review_session(teacher, sid)
    reviews = {r.student_id: r for r in Review.select().where(Review.session == s)}
    notes: dict[int, int] = {}
    for n in TeacherNote.select().where(TeacherNote.session == s):
        notes[n.student_id] = notes.get(n.student_id, 0) + 1
    counters: dict[int, dict[str, int]] = {}
    for ev in Event.select().where(Event.session == s):
        c = counters.setdefault(ev.student_id, dict(_EMPTY_COUNTERS))
        key = _REVIEW_COUNTERS.get(ev.kind)
        if key:
            c[key] += 1
    jobs = _review_jobs(sid)
    # 实验档案（过程数据记录）：名册上要能看出谁交了、谁还没填、谁已批阅
    from .models_ext import ExperimentRecord
    from .services_records import STATUS_TEXT as RECORD_STATUS_TEXT
    records = {r.student_id: r for r in
               ExperimentRecord.select().where(ExperimentRecord.session == s)}

    all_items = []
    rows = (StudentSession.select(StudentSession, User).join(User)
            .where(StudentSession.session == s).order_by(StudentSession.id))
    for row in rows:
        st = row.student
        rev = reviews.get(st.id)
        state = "ready" if rev else ("generating" if st.id in jobs else "missing")
        rec = records.get(st.id)
        all_items.append({
            "student_id": st.id,
            "username": st.username,
            "name": st.display_name or st.username,
            "joined_at": row.joined_at.isoformat(),
            "status": row.status,
            "review_status": state,
            "score": rev.score if rev else None,
            "review_id": rev.id if rev else None,
            "review_at": rev.created_at.isoformat() if rev else None,
            "lessons": loads(rev.lessons, []) if rev else [],
            "notes_count": notes.get(st.id, 0),
            "events": counters.get(st.id, dict(_EMPTY_COUNTERS)),
            # 实验档案：status 为空串表示学生还没建立档案
            "record_status": rec.status if rec else "",
            "record_status_text": RECORD_STATUS_TEXT.get(rec.status, "") if rec else "未建立",
            "record_score": rec.score if rec else None,
        })

    ready = [i for i in all_items if i["review_status"] == "ready"]
    scores = [i["score"] for i in ready if i["score"] is not None]
    summary = {
        "students": len(all_items),
        "ready": len(ready),
        "generating": sum(1 for i in all_items if i["review_status"] == "generating"),
        "missing": sum(1 for i in all_items if i["review_status"] == "missing"),
        "avg_score": round(sum(scores) / len(scores), 1) if scores else None,
        "fail_total": sum(i["events"]["fail"] for i in all_items),
        "danger_total": sum(i["events"]["danger"] for i in all_items),
        # 实验档案交批情况：submitted=待批阅，reviewed=已批阅
        "record_submitted": sum(1 for i in all_items if i["record_status"] == "submitted"),
        "record_reviewed": sum(1 for i in all_items if i["record_status"] == "reviewed"),
        "record_missing": sum(1 for i in all_items if not i["record_status"]),
    }

    items = all_items
    kw = (q or "").strip().lower()
    if kw:
        items = [i for i in items if kw in i["name"].lower() or kw in i["username"].lower()]
    if status in REVIEW_STATUS_TEXT:
        items = [i for i in items if i["review_status"] == status]
    orders = {
        "name": lambda i: (i["name"], i["student_id"]),
        "score": lambda i: (i["score"] is None, -(i["score"] or 0), i["name"]),
        "score_asc": lambda i: (i["score"] is None, i["score"] or 0, i["name"]),
        "risk": lambda i: (-(i["events"]["danger"] * 10 + i["events"]["fail"]), i["name"]),
    }
    items.sort(key=orders.get(sort, orders["name"]))

    return {"session": session_view(s), "summary": summary, "items": items}


def generate_session_reviews(teacher: User, sid: int, student_ids: list | None = None) -> dict:
    """批量补生成复盘。不传 student_ids 时对全班未生成的学生入队。"""
    s = review_session(teacher, sid)
    enrolled = {row.student_id for row in StudentSession.select().where(StudentSession.session == s)}
    if student_ids:
        try:
            targets = [int(x) for x in student_ids if int(x) in enrolled]
        except (TypeError, ValueError):
            raise BizError("student_ids 必须是学生 id 数组", 400, "VALIDATION")
        if not targets:
            raise BizError("所选学生不在本次实验课中", 400, "VALIDATION")
    else:
        targets = sorted(enrolled)

    done = {r.student_id for r in Review.select().where(Review.session == s)}
    queued = 0
    for stid in targets:
        if stid in done:
            continue
        enqueue_review(s.id, stid)
        queued += 1
    if queued:
        _audit(teacher, "review.generate", f"session:{s.id}", {"students": queued})
    return {"queued": queued, "skipped": len(targets) - queued, "total": len(targets)}


def regenerate_review(teacher: User, sid: int, student_id: int) -> dict:
    """删掉旧复盘并重新排队（教师改完批注后想让点评进入复盘时用）。"""
    s = review_session(teacher, sid)
    if not StudentSession.select().where(StudentSession.session == s,
                                         StudentSession.student == student_id).exists():
        raise BizError("学生不在本次实验课中", 404, "NOT_FOUND")
    with db.atomic():
        Review.delete().where(Review.session == s, Review.student == student_id).execute()
        StudentSession.update(review_json="{}").where(
            StudentSession.session == s, StudentSession.student == student_id).execute()
    # 先撤掉旧任务再入队：否则「正在跑」的旧任务会先落一版旧内容，新点评进不去
    _cancel_review_job(s.id, student_id)
    enqueue_review(s.id, student_id)
    _audit(teacher, "review.regenerate", f"session:{s.id}:student:{student_id}", {})
    return {"ok": True, "status": "queued"}


def _cancel_review_job(sid: int, student_id: int) -> None:
    """撤掉排队/执行中的复盘任务。

    只删 Review 不撤任务是不够的：worker 手里的任务仍会把报告写回来，
    教师看到的是「删了又自己长出来」。删掉 Job 行后，`generate_review`
    落库前会复查任务是否还在，从而真正取消。
    """
    from .jobs import Job
    Job.delete().where(Job.idempotency_key == f"review:{sid}:{student_id}").execute()


def _enrolled_students(s: Session, student_ids) -> list[int]:
    """只保留本课学生，杜绝跨课删/生成。"""
    enrolled = {row.student_id for row in StudentSession.select().where(StudentSession.session == s)}
    try:
        return [int(x) for x in student_ids if int(x) in enrolled]
    except (TypeError, ValueError):
        raise BizError("student_ids 必须是学生 id 数组", 400, "VALIDATION")


def _delete_reviews(s: Session, student_ids: list[int]) -> int:
    """删报告 + 清摘要 + 撤任务；教师点评（TeacherNote）刻意保留。"""
    with db.atomic():
        deleted = Review.delete().where(
            Review.session == s, Review.student.in_(student_ids)).execute()
        StudentSession.update(review_json="{}").where(
            StudentSession.session == s, StudentSession.student.in_(student_ids)).execute()
    for stid in student_ids:
        _cancel_review_job(s.id, stid)
    return deleted


def delete_review(teacher: User, sid: int, student_id: int) -> dict:
    """删除单个学生的复盘（学生端回到「未生成」，可再补生成）。"""
    s = review_session(teacher, sid)
    targets = _enrolled_students(s, [student_id])
    if not targets:
        raise BizError("学生不在本次实验课中", 404, "NOT_FOUND")
    deleted = _delete_reviews(s, targets)
    if deleted:
        _audit(teacher, "review.delete", f"session:{s.id}:student:{targets[0]}", {})
    return {"ok": True, "deleted": bool(deleted), "student_id": targets[0]}


def delete_session_reviews(teacher: User, sid: int, student_ids: list) -> dict:
    """批量删除复盘。返回值区分「真删了」和「本来就没有」。"""
    s = review_session(teacher, sid)
    if not isinstance(student_ids, list) or not student_ids:
        raise BizError("请提供要删除的 student_ids", 400, "VALIDATION")
    targets = _enrolled_students(s, student_ids)
    if not targets:
        raise BizError("所选学生不在本次实验课中", 400, "VALIDATION")
    deleted = _delete_reviews(s, targets)
    if deleted:
        _audit(teacher, "review.delete", f"session:{s.id}",
               {"students": len(targets), "deleted": deleted})
    return {"deleted": deleted, "skipped": len(targets) - deleted, "total": len(targets)}


def review_export(teacher: User, sid: int) -> tuple[list[str], list[list]]:
    """整班复盘成绩表（CSV 用）：一行一个学生，含过程计数与要点。"""
    data = review_roster(teacher, sid)
    notes: dict[int, list[str]] = {}
    for n in TeacherNote.select().where(TeacherNote.session == sid).order_by(TeacherNote.id):
        notes.setdefault(n.student_id, []).append(n.content)
    from .models_ext import ExperimentRecord
    from .services_records import STATUS_TEXT as RECORD_STATUS_TEXT
    from .services_records import template_of
    template = template_of(review_session(teacher, sid).experiment)
    records = {r.student_id: r for r in
               ExperimentRecord.select().where(ExperimentRecord.session == sid)}
    header = ["姓名", "账号", "得分", "通过", "错误", "存疑", "危险告警", "呼叫老师",
              "档案状态", "档案得分", "实验数据记录", "教师批阅",
              "复盘状态", "复盘生成时间", "教师点评", "经验教训"]
    rows = []
    for i in data["items"]:
        ev = i["events"]
        rec = records.get(i["student_id"])
        values = {r.get("field_id"): r.get("value") for r in loads(rec.rows, [])} if rec else {}
        record_text = "；".join(
            f"{f['label']}={values.get(f['id']) or '—'}{f['unit']}"
            for f in template
        ) if template and rec else ""
        rows.append([
            i["name"], i["username"], "" if i["score"] is None else i["score"],
            ev["pass"], ev["fail"], ev["warn"], ev["danger"], ev["help"],
            (RECORD_STATUS_TEXT.get(rec.status, rec.status) if rec else "未建立"),
            "" if not rec or rec.score is None else rec.score,
            record_text,
            (rec.comment if rec else ""),
            REVIEW_STATUS_TEXT[i["review_status"]], i["review_at"] or "",
            "；".join(notes.get(i["student_id"], [])), "；".join(i["lessons"]),
        ])
    return header, rows


# ============================================================ 审计
def _audit(actor: User | None, action: str, target: str, meta: dict | None = None) -> None:
    from .models import AuditLog
    AuditLog.create(actor=actor, action=action, target=target[:128],
                    meta=json.dumps(meta or {}, ensure_ascii=False))
