"""顶级管理员：账号全生命周期、审计、死信任务、统计。

管理员分两级（migration 019）：
- 超级管理员：拥有全部管理权限，并可以创建管理员账号、配置普通管理员的权限；
- 普通管理员：只能进入被授予的管理模块，不能改动任何管理员账号（自己除外）。
"""
from __future__ import annotations

import json

from flask import Blueprint, g, jsonify, request
from peewee import IntegrityError

from .. import services as svc
from ..errors import BizError
from ..models import (AuditLog, Event, Experiment, Recording, Review, Session,
                      StudentSession, User)
from ..security import (admin_perm_required, normalize_admin_permissions,
                        revoke_user_tokens)
from .common import body, paginated, q_int, require, user_view

bp = Blueprint("api_admin", __name__, url_prefix="/api/admin")

# 账号只有三类：管理员 / 教师 / 学生。
# 实验室专用端不再需要「设备账号」：设备位置在专用端用识别码或实验室列表现场登记。
ROLES = ("admin", "teacher", "student")


def _is_super(user: User) -> bool:
    return user.role == "admin" and bool(getattr(user, "is_super", False))


def _clean_permissions(raw) -> str:
    """校验并序列化普通管理员权限；非法输入 → 400。"""
    try:
        return json.dumps(normalize_admin_permissions(raw), ensure_ascii=False)
    except ValueError as exc:
        raise BizError(str(exc), 400, "VALIDATION")


def _active_super_count() -> int:
    return User.select().where(
        (User.role == "admin") & (User.is_super == True) & (User.active == True)  # noqa: E712
    ).count()


def _keep_last_super(target: User) -> None:
    """降级 / 停用 / 删除超级管理员前调用：系统必须始终留一名启用的超管。"""
    if _is_super(target) and target.active and _active_super_count() <= 1:
        raise BizError("至少保留一个启用状态的超级管理员", 409, "CONFLICT")


@bp.get("/stats")
@admin_perm_required("accounts")
def stats():
    return jsonify({
        "teachers": User.select().where((User.role == "teacher") & (User.active == True)).count(),  # noqa: E712
        "students": User.select().where((User.role == "student") & (User.active == True)).count(),  # noqa: E712
        "admins": User.select().where((User.role == "admin") & (User.active == True)).count(),  # noqa: E712
        "experiments": Experiment.select().where(Experiment.deleted_at.is_null()).count(),
        "sessions": Session.select().count(),
        "live_sessions": Session.select().where(Session.status == "live").count(),
        "alerts": Event.select().where(Event.severity == "danger").count(),
    })


@bp.get("/users")
@admin_perm_required("accounts")
def list_users():
    page, size = q_int("page", 1, 1), q_int("size", 20, 1, 100)
    role = request.args.get("role")
    kw = (request.args.get("q") or "").strip()
    grade = (request.args.get("grade") or "").strip()
    class_name = (request.args.get("class_name") or "").strip()
    subject = (request.args.get("subject") or "").strip()
    # 历史库里的 device 账号已随「设备账号」功能下线，不再出现在账号列表里
    q = User.select().where(User.role != "device")
    if role:
        # 传了已下线 / 非法的角色：返回空名单，而不是静默忽略筛选条件
        if role not in ROLES:
            return paginated([], 0, page, size)
        q = q.where(User.role == role)
    if kw:
        q = q.where((User.username.contains(kw)) | (User.display_name.contains(kw)))
    # 教学属性筛选：空串表示不筛
    if grade:
        q = q.where(User.grade == grade)
    if class_name:
        q = q.where(User.class_name == class_name)
    if subject:
        q = q.where(User.subject == subject)
    total = q.count()
    users = list(q.order_by(User.role, User.id).paginate(page, size))
    return paginated([user_view(u) for u in users], total, page, size)


def _create_user_row(data: dict) -> User:
    """建一个账号（单个创建与批量导入共用同一套校验，避免两条路径规则漂移）。"""
    role = data.get("role")
    if role not in ROLES:
        raise BizError("角色不合法", 400, "VALIDATION")
    if role == "admin" and not _is_super(g.user):
        raise BizError("只有超级管理员可以创建管理员账号", 403, "FORBIDDEN")
    username = str(data.get("username") or "").strip()
    if not username:
        raise BizError("用户名必填", 400, "VALIDATION")
    password = str(data.get("password") or "")
    if len(password) < 8:
        raise BizError("初始密码至少 8 位", 400, "VALIDATION")
    if User.select().where(User.username == username).exists():
        raise BizError("用户名已存在", 409, "CONFLICT")
    teacher = None
    if role == "student" and data.get("teacher_id"):
        try:
            tid = int(data["teacher_id"])
        except (TypeError, ValueError):
            raise BizError("指定的教师不存在", 400, "VALIDATION")
        teacher = User.get_or_none(User.id == tid, User.role == "teacher")
        if not teacher:
            raise BizError("指定的教师不存在", 400, "VALIDATION")
    is_super = role == "admin" and bool(data.get("is_super"))
    u = User(username=username, role=role,
             display_name=str(data.get("display_name") or username).strip()[:64] or username,
             # 教学属性：学生填年级/班级，教师填科目（管理员可留空）
             grade=str(data.get("grade") or "").strip()[:32],
             class_name=str(data.get("class_name") or "").strip()[:32],
             subject=str(data.get("subject") or "").strip()[:32],
             teacher=teacher,
             # 普通管理员按传入的权限清单；超级管理员实际权限恒为全集
             is_super=is_super,
             permissions=_clean_permissions(data.get("permissions")) if role == "admin" else "[]")
    u.set_password(password)
    try:
        u.save()
    except IntegrityError:
        raise BizError("账号创建失败（用户名可能刚被占用），请刷新后重试", 409, "CONFLICT")
    _audit("user.create", f"user:{u.id}",
           {"role": role, "is_super": is_super, "permissions": u.permissions})
    return u


@bp.post("/users")
@admin_perm_required("accounts")
def create_user():
    data = body()
    require(data, "username", "password", "role")
    u = _create_user_row(data)
    return jsonify({"user": user_view(u)}), 201


@bp.post("/users/batch")
@admin_perm_required("accounts")
def batch_create_users():
    """批量新建账号。

    body: `{role, default_password?, teacher_id?, users: [{username, display_name?, password?}]}`
    - `default_password` 用于「全班同一个初始密码」的常见场景，单行可覆盖；
    - 逐条返回失败原因，重复用户名不会让整批失败。
    """
    data = body()
    rows = data.get("users") or data.get("students") or []
    if not isinstance(rows, list) or not rows:
        raise BizError("请提供账号列表", 400, "VALIDATION")
    if len(rows) > svc.MAX_BULK:
        raise BizError(f"单次最多导入 {svc.MAX_BULK} 条", 400, "VALIDATION")
    role = data.get("role") or "student"
    default_password = str(data.get("default_password") or "")
    created, failed = [], []
    for row in rows:
        if not isinstance(row, dict):
            failed.append({"username": "", "reason": "格式错误"})
            continue
        payload = {
            "role": row.get("role") or role,
            "username": row.get("username"),
            "password": row.get("password") or default_password,
            "display_name": row.get("display_name") or row.get("name"),
            "teacher_id": row.get("teacher_id") or data.get("teacher_id"),
            # 整批共用一个年级/班级/科目，单行可覆盖
            "grade": row.get("grade") or data.get("grade"),
            "class_name": row.get("class_name") or data.get("class_name"),
            "subject": row.get("subject") or data.get("subject"),
            # 仅建管理员时生效；非管理员会在 _create_user_row 里被忽略
            "permissions": row.get("permissions") or data.get("permissions"),
        }
        try:
            created.append(user_view(_create_user_row(payload)))
        except BizError as exc:
            failed.append({"username": str(row.get("username") or ""), "reason": exc.message})
    return jsonify({"created": len(created), "items": created, "failed": failed}), 201


@bp.patch("/users/<int:uid>")
@admin_perm_required("accounts")
def update_user(uid: int):
    actor = g.user
    u = User.get_or_none(User.id == uid)
    if not u:
        raise BizError("用户不存在", 404, "NOT_FOUND")
    data = body()
    super_actor = _is_super(actor)

    # 权限边界：除超级管理员外，谁都改不了别的管理员账号；
    # 普通管理员只能改自己的姓名与密码（其余字段直接拒绝，而不是静默忽略）。
    if u.role == "admin" and not super_actor:
        if u.id != actor.id:
            raise BizError("只有超级管理员可以修改管理员账号", 403, "FORBIDDEN")
        extra = set(data) - {"display_name", "password"}
        if extra:
            raise BizError("普通管理员只能修改自己的姓名与密码", 403, "FORBIDDEN")
    if "is_super" in data and not super_actor:
        raise BizError("只有超级管理员可以设置超级管理员", 403, "FORBIDDEN")
    if "permissions" in data and not super_actor:
        raise BizError("只有超级管理员可以配置管理员权限", 403, "FORBIDDEN")

    # 先算出目标状态，再统一校验，避免「改了角色才发现不能停用」
    final_role = data.get("role", u.role)
    if final_role not in ROLES:
        raise BizError("角色不合法", 400, "VALIDATION")
    if final_role == "admin" and u.role != "admin" and not super_actor:
        raise BizError("只有超级管理员可以授予管理员角色", 403, "FORBIDDEN")

    final_is_super = bool(data.get("is_super", u.is_super)) and final_role == "admin"
    if final_role == "admin" and not final_is_super:
        if "permissions" in data:
            final_permissions = _clean_permissions(data["permissions"])
        elif u.role == "admin" and not u.is_super:
            final_permissions = u.permissions or "[]"
        else:
            # 从其他角色提升成管理员：按默认权限起步
            final_permissions = _clean_permissions(None)
    else:
        final_permissions = "[]"
    final_active = bool(data.get("active", u.active))

    # 降级 / 取消超管 / 停用超管前，必须还有别的启用超管
    if _is_super(u) and (not final_is_super or not final_active):
        _keep_last_super(u)
    # 停用最后一名启用管理员（不分级别）同样不允许
    if u.role == "admin" and final_role == "admin" and not final_active and u.active:
        if User.select().where((User.role == "admin") & (User.active == True)).count() <= 1:  # noqa: E712
            raise BizError("至少保留一个启用状态的管理员", 409, "CONFLICT")

    changed = {}
    if "display_name" in data:
        u.display_name = str(data["display_name"])[:64]
        changed["display_name"] = u.display_name
    if final_role != u.role:
        u.role = final_role
        changed["role"] = u.role
    if final_role == "admin":
        if final_is_super != bool(u.is_super):
            u.is_super = final_is_super
            changed["is_super"] = final_is_super
        if not final_is_super and final_permissions != (u.permissions or "[]"):
            u.permissions = final_permissions
            changed["permissions"] = json.loads(final_permissions)
        if final_is_super:
            u.permissions = "[]"
    else:
        u.is_super = False
        u.permissions = "[]"
    if final_active != bool(u.active):
        u.active = final_active
        changed["active"] = u.active
        if not u.active:
            revoke_user_tokens(u)
    if "teacher_id" in data and u.role == "student":
        tid = data.get("teacher_id")
        u.teacher = User.get_or_none(User.id == int(tid), User.role == "teacher") if tid else None
        changed["teacher_id"] = u.teacher_id
    # 教学属性：学生改年级/班级，教师改科目
    for field in ("grade", "class_name", "subject"):
        if field in data and data[field] is not None:
            setattr(u, field, str(data[field]).strip()[:32])
            changed[field] = getattr(u, field)
    if u.role != "student" and u.teacher_id:
        # 角色从学生改成别的之后，不能再挂在某位教师名下
        u.teacher = None
        changed["teacher_id"] = None
    if data.get("password"):
        if len(str(data["password"])) < 8:
            raise BizError("密码至少 8 位", 400, "VALIDATION")
        u.set_password(str(data["password"]))
        revoke_user_tokens(u)
        changed["password"] = "reset"
    try:
        u.save()
    except IntegrityError:
        raise BizError("账号更新失败（用户名可能刚被占用），请刷新后重试", 409, "CONFLICT")
    _audit("user.update", f"user:{u.id}", changed)
    return jsonify({"user": user_view(u)})


@bp.post("/users/batch-update")
@admin_perm_required("accounts")
def batch_update_users():
    """批量更新账号：对所选 ids 应用 fields 里提供的字段（缺省不改动）。

    典型用法：勾选整班学生后统一改年级/班级、批量换老师、统一启停。
    grade/class_name/teacher_id 只对学生生效，subject 只对教师生效，active 对所有人生效。
    """
    data = body()
    ids = data.get("ids") or []
    fields = data.get("fields") or {}
    return jsonify(svc.batch_update_users(g.user, ids, fields))


@bp.delete("/users/<int:uid>")
@admin_perm_required("accounts")
def delete_user(uid: int):
    """删除（软删除）：保留历史实验与事件，账号不可登录。"""
    out = svc.disable_users(g.user, [uid])
    if out["skipped"]:
        item = out["skipped"][0]
        code = "NOT_FOUND" if item["reason"] == "账号不存在" else "CONFLICT"
        raise BizError(item["reason"], 404 if code == "NOT_FOUND" else 409, code)
    return jsonify({"ok": True})


@bp.post("/users/batch-delete")
@admin_perm_required("accounts")
def batch_delete_users():
    """批量删除账号。body: `{ids: [1,2,3]}`；不能删自己、必须留一个管理员，违规的逐条跳过。"""
    return jsonify(svc.disable_users(g.user, body().get("ids") or []))


@bp.get("/audit")
@admin_perm_required("audit")
def audit():
    page, size = q_int("page", 1, 1), q_int("size", 50, 1, 200)
    q = AuditLog.select().order_by(AuditLog.id.desc())
    total = q.count()
    items = [{
        "id": a.id, "actor": a.actor.display_name if a.actor else "system",
        "action": a.action, "target": a.target, "meta": json.loads(a.meta or "{}"),
        "created_at": a.created_at.isoformat(),
    } for a in q.paginate(page, size)]
    return paginated(items, total, page, size)


@bp.get("/jobs/dead")
@admin_perm_required("system")
def dead_jobs():
    from ..jobs import dead_letters
    return jsonify({"items": [{"id": j.id, "kind": j.kind, "attempts": j.attempts,
                               "error": j.last_error, "payload": json.loads(j.payload or "{}")}
                              for j in dead_letters()]})


@bp.post("/jobs/<int:jid>/retry")
@admin_perm_required("system")
def retry_job(jid: int):
    from ..jobs import Job
    j = Job.get_or_none(Job.id == jid, Job.status == "dead")
    if not j:
        raise BizError("任务不存在或不在死信状态", 404, "NOT_FOUND")
    j.status = "queued"
    j.attempts = 0
    j.save()
    _audit("job.retry", f"job:{jid}")
    return jsonify({"ok": True})


def _audit(action: str, target: str, meta: dict | None = None) -> None:
    AuditLog.create(actor=g.user, action=action, target=target,
                    meta=json.dumps(meta or {}, ensure_ascii=False),
                    ip=request.remote_addr or "")
