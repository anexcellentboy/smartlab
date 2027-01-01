"""通用辅助：入参解析、用户序列化、请求体读取。"""
from __future__ import annotations

from typing import Any

from flask import jsonify, request

from ..errors import BizError
from ..models import User


def body() -> dict:
    data = request.get_json(silent=True)
    if data is None:
        data = request.form.to_dict() if request.form else {}
    if not isinstance(data, dict):
        raise BizError("请求体必须是 JSON 对象", 400, "VALIDATION")
    return data


def q_int(name: str, default: int = 0, minimum: int | None = None, maximum: int | None = None) -> int:
    raw = request.args.get(name)
    try:
        val = int(raw) if raw not in (None, "") else default
    except ValueError:
        raise BizError(f"参数 {name} 必须是整数", 400, "VALIDATION")
    if minimum is not None and val < minimum:
        raise BizError(f"参数 {name} 不能小于 {minimum}", 400, "VALIDATION")
    if maximum is not None and val > maximum:
        raise BizError(f"参数 {name} 不能大于 {maximum}", 400, "VALIDATION")
    return val


def require(data: dict, *fields: str) -> None:
    missing = [f for f in fields if data.get(f) in (None, "")]
    if missing:
        raise BizError("缺少必填项: " + ", ".join(missing), 400, "VALIDATION")


def user_view(u: User, extra: dict | None = None) -> dict[str, Any]:
    from ..security import ADMIN_PERMISSIONS, admin_permission_set

    effective = admin_permission_set(u)
    data = {
        "id": u.id, "username": u.username, "role": u.role,
        "display_name": u.display_name or u.username,
        "teacher_id": u.teacher_id,
        "teacher_name": (u.teacher.display_name or u.teacher.username) if u.teacher else None,
        # 教学属性（migration 009）：学生看年级/班级，教师看科目，管理员互有留空
        "grade": getattr(u, "grade", "") or "",
        "class_name": getattr(u, "class_name", "") or "",
        "subject": getattr(u, "subject", "") or "",
        # 管理员分级（migration 019）：permissions 是「实际生效」的权限，
        # 超级管理员恒为全集；前端据此显隐导航与按钮。
        "is_super": bool(getattr(u, "is_super", False)),
        "permissions": [p for p in ADMIN_PERMISSIONS if p in effective],
        "active": u.active,
        "must_change_password": bool(getattr(u, "must_change_password", False)),
        "created_at": u.created_at.isoformat(),
    }
    if extra:
        data.update(extra)
    return data


def paginated(items: list, total: int, page: int, size: int):
    return jsonify({"items": items, "total": total, "page": page, "size": size,
                    "pages": max(1, (total + size - 1) // size)})
