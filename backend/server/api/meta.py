"""统一字典 API：年级 / 班级 / 科目。

教师和管理员都能读、新增、重命名、删除（统一管理页）。值本身是字符串，
删除不影响历史数据；重命名会同步替换历史业务数据里引用的旧字符串。
"""
from __future__ import annotations

from flask import Blueprint, g, jsonify, request

from .. import services_meta as meta_svc
from ..security import teacher_admin_perm_required
from .common import body

bp = Blueprint("api_meta", __name__, url_prefix="/api/meta")


@bp.get("/options")
@teacher_admin_perm_required("meta")
def list_options():
    """`?kind=grade|class|subject`；不传则返回三本字典的全部选项。"""
    kind = (request.args.get("kind") or "").strip()
    items = meta_svc.list_options(kind)
    return jsonify({"items": items, "total": len(items)})


@bp.post("/options")
@teacher_admin_perm_required("meta")
def add_option():
    """新增选项 `{kind, name}`；重名直接返回已有项（幂等）。"""
    data = body()
    item = meta_svc.add_option(g.user, str(data.get("kind") or ""), str(data.get("name") or ""))
    return jsonify({"option": item}), 201


@bp.put("/options/<int:oid>")
@teacher_admin_perm_required("meta")
def rename_option(oid: int):
    """重命名选项 `{name}`；同步替换历史业务数据里引用的旧字符串。"""
    data = body()
    option = meta_svc.rename_option(g.user, oid, str(data.get("name") or ""))
    return jsonify({"option": option})


@bp.delete("/options/<int:oid>")
@teacher_admin_perm_required("meta")
def delete_option(oid: int):
    meta_svc.delete_option(g.user, oid)
    return jsonify({"ok": True})
