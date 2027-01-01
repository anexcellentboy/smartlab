"""实验室专用端（常驻设备）API。

设备位置由现场人工登记：从启用中的实验室列表里选一间，再点选这台设备的座位。
设备本身不是人：谁坐过来谁登录自己的学生账号。
因此「登记设备位置」「看看老师有没有开始实验」「接下来有什么课」必须在登录前可用。

下发范围刻意收得很窄：只有座位表布局、进行中的课程标题与预约时间，没有课堂口令、
学生名单、判定结果和实验室备注。真正的加入动作仍走 /api/student/*，
归属校验（是否本班、座位是否被占）一处都不少。
"""
from __future__ import annotations

from flask import Blueprint, jsonify, request

from .. import services_booking as booking_svc
from .. import services_lab as lab_svc
from ..models_ext import LabRoom

bp = Blueprint("api_terminal", __name__, url_prefix="/api/terminal")


@bp.get("/labs")
def labs():
    """可登记的实验室：只列启用的（停用的不用于开新实验课）。

    人工绑定设备位置所需的全部信息都在这里：行列与被停用的座位，
    前端据此画出座位表让现场点选，不需要识别码。
    """
    rows = list(LabRoom.select().where(LabRoom.active == True)  # noqa: E712
                .order_by(LabRoom.id))
    return jsonify({"items": [lab_svc.terminal_lab_view(lab) for lab in rows]})


@bp.get("/live")
def live():
    """当前进行中的实验课（登录前展示「老师已开始实验」）。"""
    return jsonify({"items": lab_svc.live_sessions_public()})


@bp.get("/upcoming")
def upcoming():
    """将要开始的实验课预约（专用端待机时展示）。

    `?lab_id=` 由本机登记的设备位置决定；不传则列出所有实验室的预约。
    与 `/live` 一样只给现场需要的字段：课程名、实验名、教师、时间、提示，
    不含口令、学生名单与任何判定数据。
    """
    hours = request.args.get("hours", "72")
    try:
        hours_n = int(hours)
    except (TypeError, ValueError):
        hours_n = 72
    return jsonify({"items": booking_svc.upcoming_public(request.args.get("lab_id"),
                                                         hours=hours_n)})
