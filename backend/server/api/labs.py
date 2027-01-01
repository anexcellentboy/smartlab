"""实验室库 API（教师与管理员共用）。

路由放在 /api/labs 而不是 /api/teacher/labs：实验室是全校资产，管理员也要管，
学生端不会访问；共用一套接口可以让两端页面复用同一个前端组件。
"""
from __future__ import annotations

from flask import Blueprint, g, jsonify, request

from .. import services_lab as lab_svc
from ..security import teacher_admin_perm_required
from .common import body

bp = Blueprint("api_labs", __name__, url_prefix="/api/labs")


@bp.get("")
@teacher_admin_perm_required("labs")
def list_labs():
    """全校实验室一张表：不分作者，也不再有「我的 / 共享」视图。`?subject=` 按科目筛。"""
    subject = (request.args.get("subject") or "").strip()
    items = lab_svc.list_labs(g.user, subject=subject)
    return jsonify({"items": [lab_svc.lab_view(lab, g.user) for lab in items],
                    "total": len(items)})


@bp.post("")
@teacher_admin_perm_required("labs")
def create_lab():
    lab = lab_svc.create_lab(g.user, body())
    return jsonify({"lab": lab_svc.lab_view(lab, g.user),
                    "seats": lab_svc.seat_map(lab)}), 201


@bp.get("/<int:lid>")
@teacher_admin_perm_required("labs")
def get_lab(lid: int):
    lab = lab_svc.get_lab(g.user, lid)
    return jsonify({"lab": lab_svc.lab_view(lab, g.user),
                    "seats": lab_svc.seat_map(lab)})


@bp.put("/<int:lid>")
@teacher_admin_perm_required("labs")
def update_lab(lid: int):
    lab = lab_svc.update_lab(g.user, lid, body())
    return jsonify({"lab": lab_svc.lab_view(lab, g.user),
                    "seats": lab_svc.seat_map(lab)})


@bp.delete("/<int:lid>")
@teacher_admin_perm_required("labs")
def delete_lab(lid: int):
    lab_svc.delete_lab(g.user, lid)
    return jsonify({"ok": True})


