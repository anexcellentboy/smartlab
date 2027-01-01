"""教师端 API：学生管理（含邀请码）、实验与查验点、实验课看板、告警、命令、录制、复盘。"""
from __future__ import annotations

import json
import queue
import threading
from typing import Any

from flask import Blueprint, g, jsonify, request, Response

from .. import services as svc
from .. import services_preview as preview_svc
from .. import vision_client as mc
from ..errors import BizError
from ..models import Event, Experiment, Recording, Review, Session, StudentSession, User
from ..organizations import teachers_students
from ..security import role_required, teacher_admin_perm_required
from .common import body, paginated, q_int, require, user_view

bp = Blueprint("api_teacher", __name__, url_prefix="/api/teacher")


# ------------------------------------------------------------------ 学生
@bp.get("/students")
@role_required("teacher")
def list_students():
    page, size = q_int("page", 1, 1), q_int("size", 50, 1, 200)
    students = teachers_students(g.user)
    kw = (request.args.get("q") or "").strip().lower()
    if kw:
        students = [s for s in students if kw in s.username.lower() or kw in (s.display_name or "").lower()]
    # 班级/年级筛选：学生账号上的字段，空串表示不筛
    grade = (request.args.get("grade") or "").strip()
    class_name = (request.args.get("class_name") or "").strip()
    if grade:
        students = [s for s in students if (s.grade or "") == grade]
    if class_name:
        students = [s for s in students if (s.class_name or "") == class_name]
    total = len(students)
    students = students[(page - 1) * size: page * size]
    items = []
    for s in students:
        items.append(user_view(s, {
            "online": bool(s.last_seen_at and True) if hasattr(s, "last_seen_at") else False,
            "running_session": StudentSession.select().where(
                (StudentSession.student == s) & (StudentSession.status == "running")).count(),
        }))
    return paginated(items, total, page, size)


@bp.post("/students")
@role_required("teacher")
def create_student():
    data = body()
    require(data, "username", "password")
    u = svc.add_student(g.user, data["username"], data["password"], data.get("display_name", ""),
                        grade=data.get("grade", ""), class_name=data.get("class_name", ""))
    return jsonify({"student": user_view(u)}), 201


@bp.post("/students/batch")
@role_required("teacher")
def batch_students():
    """批量添加学生：每行一条，逐条返回失败原因（不因个别重复而整批失败）。

    返回里 `created` 是**条数**，明细在 `items`：前端要用它显示「成功 N 个」。
    """
    data = body()
    rows = data.get("students") or data.get("users") or []
    if not isinstance(rows, list) or not rows:
        raise BizError("请提供学生列表", 400, "VALIDATION")
    if len(rows) > svc.MAX_BULK:
        raise BizError(f"单次最多导入 {svc.MAX_BULK} 条", 400, "VALIDATION")
    created, failed = [], []
    for row in rows:
        if not isinstance(row, dict):
            failed.append({"username": "", "reason": "格式错误"})
            continue
        try:
            u = svc.add_student(
                g.user, row.get("username", ""), row.get("password", ""),
                row.get("display_name", ""),
                # 整批可以共用同一个年级/班级（一次导入一个班），单行也可覆盖
                grade=str(row.get("grade") or data.get("grade") or ""),
                class_name=str(row.get("class_name") or data.get("class_name") or ""),
            )
            created.append(user_view(u))
        except BizError as exc:
            failed.append({"username": str(row.get("username") or ""), "reason": exc.message})
    return jsonify({"created": len(created), "items": created, "failed": failed}), 201


@bp.patch("/students/<int:sid>")
@role_required("teacher")
def update_student_ep(sid: int):
    """教师编辑本班学生：改年级/班级/姓名/启停。改口令仍归管理员，避免教师越权重置口令。

    只传要改的字段即可（其余保持原值）；`active` 缺省表示不改状态。
    """
    data = body()
    u = svc.update_student(
        g.user, sid,
        display_name=data.get("display_name"),
        grade=data.get("grade"),
        class_name=data.get("class_name"),
        active=data.get("active") if "active" in data else None,
    )
    return jsonify({"student": user_view(u)})


@bp.delete("/students/<int:sid>")
@role_required("teacher")
def delete_student(sid: int):
    """删除（软删除）本班学生：账号不可登录，历史实验与复盘保留。"""
    out = svc.disable_users(g.user, [sid])
    if out["skipped"]:
        item = out["skipped"][0]
        code = "NOT_FOUND" if item["reason"] == "账号不存在" else "CONFLICT"
        raise BizError(item["reason"], 404 if code == "NOT_FOUND" else 409, code)
    return jsonify({"ok": True})


@bp.post("/students/batch-delete")
@role_required("teacher")
def batch_delete_students():
    """批量删除本班学生。body: `{ids: [1,2,3]}`；非本班/不存在的账号逐条跳过不报错。"""
    return jsonify(svc.disable_users(g.user, body().get("ids") or []))


# 邀请码接口已随 Android 端下线（唯一消费方 /api/devices/pair 已删除）。

# ------------------------------------------------------------------ 实验
# 实验库对「教师 + 管理员」同时开放：管理员负责全校实验库的清理与维护，
# 服务层的 is_mine / can_edit 已经按角色算好，前端据此决定按钮显隐。
@bp.get("/experiments")
@teacher_admin_perm_required("experiments")
def list_experiments():
    """统一实验库：一次返回全校共享池里的全部实验（不区分作者）。

    管理员与教师建的实验同属一个池子，任何教师都能直接拿来开课；
    只有作者/管理员能改，前端据 is_mine / can_edit 决定按钮。
    """
    grade = (request.args.get("grade") or "").strip()
    subject = (request.args.get("subject") or "").strip()
    exps = svc.list_experiments(g.user, grade=grade, subject=subject)
    return jsonify({"items": [svc.experiment_view(e, viewer=g.user) for e in exps],
                    "total": len(exps)})


@bp.post("/experiments")
@teacher_admin_perm_required("experiments")
def create_experiment():
    e = svc.create_experiment(g.user, body())
    return jsonify({"experiment": svc.experiment_view(e, viewer=g.user)}), 201


@bp.get("/experiments/<int:eid>")
@teacher_admin_perm_required("experiments")
def get_experiment(eid: int):
    """共享实验也能看详情——教师要先看清楚查验点，才敢拿去上课。"""
    e = Experiment.get_or_none((Experiment.id == eid) & Experiment.deleted_at.is_null())
    if not e or not svc.can_view_experiment(g.user, e):
        raise BizError("实验不存在", 404, "NOT_FOUND")
    return jsonify({"experiment": svc.experiment_view(e, viewer=g.user)})


@bp.put("/experiments/<int:eid>")
@teacher_admin_perm_required("experiments")
def update_experiment(eid: int):
    e = svc.update_experiment(g.user, eid, body())
    return jsonify({"experiment": svc.experiment_view(e, viewer=g.user)})


@bp.delete("/experiments/<int:eid>")
@teacher_admin_perm_required("experiments")
def delete_experiment(eid: int):
    svc.delete_experiment(g.user, eid)
    return jsonify({"ok": True})


@bp.get("/experiments/trash")
@teacher_admin_perm_required("experiments")
def list_experiment_trash():
    """回收站：软删除的实验 + 被物理删除时兜底保存的实验，用于误删找回。"""
    items = svc.list_experiment_trash(g.user)
    return jsonify({"items": items, "total": len(items)})


@bp.post("/experiments/<int:eid>/restore")
@teacher_admin_perm_required("experiments")
def restore_experiment(eid: int):
    """从回收站恢复一条实验（保留原 id、作者与全部查验点）。"""
    e = svc.restore_experiment(g.user, eid)
    return jsonify({"experiment": svc.experiment_view(e, viewer=g.user)})


@bp.post("/experiments/<int:eid>/clone")
@teacher_admin_perm_required("experiments")
def clone_experiment(eid: int):
    """把共享实验复制一份到自己名下，之后随便改，不影响原作者。"""
    e = svc.clone_experiment(g.user, eid)
    return jsonify({"experiment": svc.experiment_view(e, viewer=g.user)}), 201


@bp.get("/experiments/<int:eid>/push-previews")
@role_required("teacher")
def list_preview_pushes(eid: int):
    """某实验已推送给了哪些学生（只列当前教师推送的记录，供管理名单用）。"""
    return jsonify(preview_svc.pushes_of(eid, teacher=g.user))


@bp.post("/experiments/<int:eid>/push-previews")
@role_required("teacher")
def push_previews(eid: int):
    """把实验推送到本班学生的预习列表（追加/更新，不改动已有名单）。

    body: `{student_ids: [1,2], note: "上课前先看第 2 个查验点",
           lab_id: 3, location: "实验楼 302", class_time: "周三 第 3-4 节"}`。
    `lab_id`/`location`/`class_time` 会写进推送记录与站内通知（实验名称、实验室名
    也一并下发），学生预习列表里就能看到「在哪上、什么时候上」。
    只能推给自己的学生，越权的 id 逐条跳过并在 skipped 里给出原因。
    """
    data = body()
    return jsonify(preview_svc.push_preview(g.user, eid,
                                            data.get("student_ids") or [],
                                            data.get("note", ""),
                                            data.get("location", ""),
                                            data.get("class_time", ""),
                                            data.get("lab_id"))), 201


@bp.put("/experiments/<int:eid>/push-previews")
@role_required("teacher")
def manage_preview_pushes(eid: int):
    """更改推送名单：以 `student_ids` 为“最终名单”整体替换。

    body: `{student_ids: [1,3], note: "...", lab_id: 3,
           location: "...", class_time: "...", sync_booking?: true,
           scheduled_at?: "2026-11-12T06:00:00.000Z"}`。
    名单里没有的旧推送会被撤销，因此既能追加也能取消；`student_ids` 为空
    等价于取消本教师在此实验上的全部推送。

    `sync_booking=true` 时，按 `lab_id` + `scheduled_at`（UTC）同步一条实验预约
    （实验室/时间相同则复用）；预约冲突或时间已过只回 `booking_error`，推送照旧生效。
    """
    data = body()
    res = preview_svc.manage_pushes(g.user, eid,
                                    data.get("student_ids") or [],
                                    data.get("note", ""),
                                    data.get("location", ""),
                                    data.get("class_time", ""),
                                    data.get("lab_id"))
    # 填了实验室与实验课时间：顺手把「在哪上、什么时候上」落成一条预约，
    # 省得教师再去预约一次。预约失败不影响推送本身，原因回给前端提示。
    if data.get("sync_booking") and res.get("student_ids"):
        from .. import services_booking as booking_svc
        try:
            res["booking"] = booking_svc.sync_booking_from_preview(
                g.user, eid, data.get("lab_id"), data.get("scheduled_at"))
        except BizError as exc:
            res["booking_error"] = exc.message
    return jsonify(res)


@bp.delete("/experiments/<int:eid>/push-previews")
@role_required("teacher")
def clear_preview_pushes(eid: int):
    """取消推送：清空本教师在此实验上的全部推送。"""
    return jsonify(preview_svc.clear_pushes(g.user, eid))


@bp.delete("/experiments/<int:eid>/push-previews/<int:sid>")
@role_required("teacher")
def remove_preview_push(eid: int, sid: int):
    """取消对单个学生的推送。"""
    return jsonify(preview_svc.remove_push(g.user, eid, sid))


@bp.post("/experiments/suggest-checkpoints")
@teacher_admin_perm_required("experiments")
def suggest_checkpoints():
    """大模型主动推荐关键查验点（教师可编辑后保存）。"""
    data = body()
    return jsonify(svc.suggest_checkpoints(data.get("title", ""), data.get("subject", ""),
                                           data.get("description", ""), data.get("procedure", "")))


@bp.post("/experiments/suggest-checkpoints/stream")
@teacher_admin_perm_required("experiments")
def suggest_stream():
    """SSE 流式推荐查验点。

    真正的流式：模型每吐一段就 `event: token` 推一次原始文本（前端可显示"正在生成"），
    生成结束后再推 `event: checkpoint` 逐条结构化结果，最后 `event: done`。
    引擎不支持 stream 时自动降级为一次性生成，事件序列保持一致，前端无需分支。
    """
    data = body()
    title = data.get("title", "")
    if not (title or "").strip():
        raise BizError("请先填写实验标题", 400, "VALIDATION")

    q: "queue.Queue[tuple[str, Any]]" = queue.Queue()

    def on_delta(piece: str) -> None:
        q.put(("token", piece))

    def worker() -> None:
        try:
            rec = mc.recommend_checkpoints_stream(
                title, data.get("subject", ""), data.get("description", ""),
                data.get("procedure", ""), on_delta=on_delta)
            if not mc.has_design(rec):
                # 模型链路没给出内容（含管理员把服务商选成「内置规则库」）：
                # 用规则库补一份，别让教师的推荐弹窗空着
                from ..infer import rule_suggestion
                rec = rule_suggestion(title, data.get("subject", ""),
                                      data.get("description", ""), data.get("procedure", ""))
            q.put(("done", svc.normalize_suggestion(rec)))
        except Exception as exc:                    # 任何异常都要让前端收到，不能干等
            q.put(("error", str(exc)))

    threading.Thread(target=worker, daemon=True).start()

    def gen():
        while True:
            try:
                kind, payload = q.get(timeout=60)
            except queue.Empty:
                yield "event: error\ndata: " + json.dumps({"message": "生成超时"}, ensure_ascii=False) + "\n\n"
                return
            if kind == "token":
                yield "event: token\ndata: " + json.dumps({"text": payload}, ensure_ascii=False) + "\n\n"
                continue
            if kind == "error":
                yield "event: error\ndata: " + json.dumps({"message": payload}, ensure_ascii=False) + "\n\n"
                return
            rec = payload or {}
            yield "event: meta\ndata: " + json.dumps(
                {"engine": rec.get("engine"), "nostream": bool(rec.get("nostream")),
                 # 本次实际产出哪几块：objective/procedure/equipment/checkpoints/record_template
                 "sections": rec.get("sections") or []},
                ensure_ascii=False) + "\n\n"
            # 目标/说明、步骤、器材清单、数据记录表是成块给出的，一次推完；查验点逐条推
            yield "event: design\ndata: " + json.dumps(
                {"objective": rec.get("objective") or "",
                 "description": rec.get("description") or "",
                 "procedure": rec.get("procedure") or "",
                 "equipment": rec.get("equipment") or [],
                 "record_template": rec.get("record_template") or []},
                ensure_ascii=False) + "\n\n"
            for i, cp in enumerate(rec.get("checkpoints") or [], 1):
                yield "event: checkpoint\ndata: " + json.dumps(
                    {"index": i, **cp}, ensure_ascii=False) + "\n\n"
            for r in rec.get("danger_rules") or []:
                yield "event: danger\ndata: " + json.dumps(r, ensure_ascii=False) + "\n\n"
            yield "event: done\ndata: {}\n\n"
            return

    return Response(gen(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ------------------------------------------------------------------ 实验课
@bp.get("/sessions")
@role_required("teacher")
def list_sessions():
    q = Session.select().where(Session.teacher == g.user).order_by(Session.id.desc()).limit(50)
    return jsonify({"items": [svc.session_view(s, include_code=s.status == "live") for s in q]})


@bp.post("/sessions")
@role_required("teacher")
def create_session():
    """开课。

    - lab_id：可选；带上实验室后，学生加入即出现座位表供其选座。
    - ai_auto_check：可选，默认 true；这节课是否开启 AI 实时查验（开课选项，与实验无关）。
    """
    data = body()
    require(data, "experiment_id")
    return jsonify({"session": svc.create_session(g.user, int(data["experiment_id"]),
                                                  data.get("title", ""),
                                                  data.get("lab_id"),
                                                  ai_auto_check=bool(data.get("ai_auto_check", True)))}), 201


# ------------------------------------------------------------------ 预约实验课
@bp.get("/bookings")
@teacher_admin_perm_required("labs")
def list_bookings():
    """我的预约（管理员看全部）。body/query: `include_past=1` 连最近的已开始一起列。"""
    from .. import services_booking as booking_svc
    include_past = str(request.args.get("include_past") or "") in ("1", "true", "yes")
    return jsonify({"items": booking_svc.list_bookings(g.user, include_past=include_past)})


@bp.post("/bookings")
@teacher_admin_perm_required("labs")
def create_booking():
    """预约实验课：`{experiment_id, lab_id, scheduled_at, duration_min?, note?, push_preview?, student_ids?}`。

    `scheduled_at` 是 ISO 时间（前端提交前用 toISOString 转成 UTC）；同一实验室或
    同一教师在同一时段已有预约时返回 409，提示换时间或换实验室。

    `push_preview=true` 时顺手把实验预习推给本班学生（`student_ids` 缺省=全班），
    返回体多一个 `preview: {pushed, skipped, error?}`。推送失败不影响预约本身。
    """
    from .. import services_booking as booking_svc
    data = body()
    require(data, "experiment_id", "lab_id", "scheduled_at")
    booking = booking_svc.create_booking(g.user, data)
    resp = {"booking": booking}
    if data.get("push_preview"):
        resp["preview"] = booking_svc.push_preview_for(g.user, booking["id"],
                                                       data.get("student_ids"))
        resp["booking"] = booking_svc.booking_detail(booking["id"])
    return jsonify(resp), 201


@bp.post("/bookings/<int:bid>/push-preview")
@teacher_admin_perm_required("labs")
def push_booking_preview(bid: int):
    """补推实验预习（预约列表里「未推送预习」的一键处理）。

    推送没成功（例如本班还没有学生）也返回 200：`preview.error` 说明原因，
    预约本身不受影响，前端就地提示即可。
    """
    from .. import services_booking as booking_svc
    data = body()
    res = booking_svc.push_preview_for(g.user, bid, data.get("student_ids"))
    return jsonify({"preview": res, "booking": booking_svc.booking_detail(bid)})


@bp.delete("/bookings/<int:bid>")
@teacher_admin_perm_required("labs")
def cancel_booking(bid: int):
    """取消预约：只有预约人（或管理员）能取消。"""
    from .. import services_booking as booking_svc
    return jsonify({"booking": booking_svc.cancel_booking(g.user, bid)})


# ------------------------------------------------------------------ 座位表（教师侧）
@bp.get("/sessions/<int:sid>/seats")
@teacher_admin_perm_required("labs")
def session_seats(sid: int):
    """本节座位表：每个座位坐了谁 + 还没选座的学生。"""
    from .. import services_lab as lab_svc
    s = svc.review_session(g.user, sid)
    return jsonify(lab_svc.seat_overview(s, g.user))


@bp.post("/sessions/<int:sid>/seats")
@teacher_admin_perm_required("labs")
def assign_seat(sid: int):
    """教师替学生排座：`{student_id, seat_label}`（现场设备打不开时用）。"""
    from .. import services_lab as lab_svc
    data = body()
    require(data, "student_id", "seat_label")
    return jsonify({"seat": lab_svc.assign_seat(g.user, sid, int(data["student_id"]),
                                                data["seat_label"])}), 201


@bp.delete("/sessions/<int:sid>/seats/<int:student_id>")
@teacher_admin_perm_required("labs")
def clear_seat(sid: int, student_id: int):
    from .. import services_lab as lab_svc
    return jsonify(lab_svc.clear_seat(g.user, sid, student_id))


@bp.patch("/sessions/<int:sid>/lab")
@teacher_admin_perm_required("labs")
def set_session_lab(sid: int):
    """课上换实验室（还没人选座时才允许）。body: `{lab_id: 3}` 或 `{lab_id: null}`。"""
    from .. import services_lab as lab_svc
    data = body()
    return jsonify(lab_svc.set_session_lab(g.user, sid, data.get("lab_id")))


@bp.post("/sessions/<int:sid>/end")
@role_required("teacher")
def end_session(sid: int):
    svc.end_session(g.user, sid)
    return jsonify({"ok": True})


@bp.delete("/sessions/<int:sid>")
@teacher_admin_perm_required("labs")
def delete_session(sid: int):
    """删除一节历史实验课（复盘与录像模块用）。进行中的课会 409，请先结束。"""
    return jsonify(svc.delete_session(g.user, sid))


@bp.get("/sessions/<int:sid>/board")
@role_required("teacher")
def board(sid: int):
    """教师端轮询兜底（WS 不可用时）。"""
    return jsonify(svc.session_board(g.user, sid))


@bp.post("/sessions/<int:sid>/commands")
@role_required("teacher")
def command(sid: int):
    data = body()
    require(data, "student_id", "kind")
    out = svc.send_command(g.user, sid, int(data["student_id"]), data["kind"],
                           data.get("payload") or {"message": data.get("message", "")})
    return jsonify({"command": out}), 201


@bp.post("/sessions/<int:sid>/alerts/<int:event_id>/ack")
@role_required("teacher")
def ack(sid: int, event_id: int):
    data = body()
    return jsonify({"alert": svc.ack_alert(g.user, event_id, data.get("note", ""))})


@bp.get("/sessions/<int:sid>/timeline")
@role_required("teacher")
def timeline(sid: int):
    """实验时间线：事件 + 截图证据，用于复盘回放。"""
    s = Session.get_or_none(Session.id == sid)
    if not s or (s.teacher_id != g.user.id and g.user.role != "admin"):
        raise BizError("实验课不存在", 404, "NOT_FOUND")
    from ..models_ext import Frame
    events = Event.select().where(Event.session == s).order_by(Event.id)
    frames = {f.id: f for f in Frame.select().where(Frame.session == s)}
    items = [{
        "id": ev.id, "student_id": ev.student_id_ext or ev.student_id,
        "student_name": (ev.student.display_name if ev.student else ""),
        "kind": ev.kind, "severity": ev.severity, "content": ev.content,
        "created_at": ev.created_at.isoformat(),
        "data": json.loads(ev.data or "{}"),
    } for ev in events]
    recs = [{"id": r.id, "student_id": r.student_id, "filename": r.filename, "mime": r.mime,
             "size": r.size, "url": f"/api/media/recordings/{r.id}"}
            for r in Recording.select().where(Recording.session == s)]
    return jsonify({"events": items, "recordings": recs, "frames_count": len(frames)})


@bp.get("/reviews")
@role_required("teacher")
def list_reviews():
    q = Review.select().join(Session).order_by(Review.id.desc())
    if g.user.role != "admin":
        q = q.where(Session.teacher == g.user)
    return jsonify({"items": [svc.review_view(r) for r in q.limit(50)]})


@bp.get("/sessions/<int:sid>/reviews")
@role_required("teacher")
def session_reviews(sid: int):
    """复盘管理名册：每个学生的复盘状态、得分、过程统计，可按状态/关键词筛选。"""
    return jsonify(svc.review_roster(
        g.user, sid,
        status=(request.args.get("status") or "").strip(),
        q=request.args.get("q") or "",
        sort=(request.args.get("sort") or "name").strip(),
    ))


@bp.post("/sessions/<int:sid>/reviews/generate")
@role_required("teacher")
def generate_reviews(sid: int):
    """批量补生成复盘；body 可带 student_ids，缺省为全班未生成的学生。"""
    data = body()
    ids = data.get("student_ids")
    if ids is not None and not isinstance(ids, list):
        raise BizError("student_ids 必须是数组", 400, "VALIDATION")
    return jsonify(svc.generate_session_reviews(g.user, sid, ids))


@bp.get("/sessions/<int:sid>/reviews.csv")
@role_required("teacher")
def export_reviews(sid: int):
    """导出整班复盘成绩表（带 BOM，Excel 直接打开不乱码）。"""
    import csv
    import io
    header, rows = svc.review_export(g.user, sid)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(header)
    writer.writerows(rows)
    return Response(
        "\ufeff" + buf.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="reviews-session-{sid}.csv"'},
    )


@bp.post("/reviews/<int:session_id>/<int:student_id>/regenerate")
@role_required("teacher")
def regenerate_review(session_id: int, student_id: int):
    """重新生成某个学生的复盘（用于把新补的教师点评写进报告）。"""
    return jsonify(svc.regenerate_review(g.user, session_id, student_id))


@bp.delete("/reviews/<int:session_id>/<int:student_id>")
@role_required("teacher")
def delete_review(session_id: int, student_id: int):
    """删除单个学生的复盘；教师点评保留，可再补生成。"""
    return jsonify(svc.delete_review(g.user, session_id, student_id))


@bp.post("/sessions/<int:sid>/reviews/delete")
@role_required("teacher")
def delete_session_reviews(sid: int):
    """批量删除复盘：`{student_ids:[...]}`，未生成过的计入 skipped。"""
    data = body()
    return jsonify(svc.delete_session_reviews(g.user, sid, data.get("student_ids")))


@bp.get("/reviews/<int:session_id>/<int:student_id>")
@role_required("teacher")
def review_detail(session_id: int, student_id: int):
    r = Review.get_or_none(Review.session == session_id, Review.student_id == student_id)
    if not r:
        raise BizError("复盘尚未生成", 404, "NOT_FOUND")
    return jsonify({"review": svc.review_view(r),
                    "notes": svc.teacher_notes(session_id, student_id)})


@bp.post("/reviews/<int:session_id>/<int:student_id>/notes")
@role_required("teacher")
def add_note(session_id: int, student_id: int):
    data = body()
    require(data, "content")
    return jsonify({"note": svc.add_teacher_note(g.user, session_id, student_id,
                                                data.get("checkpoint_id", ""), data["content"])}), 201


# ------------------------------------------------------------------ 实验档案（批阅）
@bp.get("/sessions/<int:sid>/records")
@teacher_admin_perm_required("experiments")
def session_records(sid: int):
    """实验档案名册：谁建了档、填了几项、有没有提交、批阅了没有。"""
    from .. import services_records as rec_svc
    return jsonify(rec_svc.roster(g.user, sid))


@bp.get("/sessions/<int:sid>/records/<int:student_id>")
@teacher_admin_perm_required("experiments")
def session_record_detail(sid: int, student_id: int):
    """单个学生的实验档案详情（批阅弹窗用）。"""
    from .. import services_records as rec_svc
    return jsonify(rec_svc.detail(g.user, sid, student_id))


@bp.post("/sessions/<int:sid>/records/<int:student_id>/review")
@teacher_admin_perm_required("experiments")
def review_session_record(sid: int, student_id: int):
    """批阅实验档案：`{score, comment, action: approve|return}`。"""
    from .. import services_records as rec_svc
    data = body()
    out = rec_svc.review(g.user, sid, student_id, score=data.get("score"),
                         comment=data.get("comment", ""),
                         action=str(data.get("action") or "approve"))
    return jsonify(out)


@bp.get("/notifications")
@role_required("teacher")
def notifications():
    from ..models_ext import Notification
    q = Notification.select().where(Notification.user == g.user).order_by(Notification.id.desc()).limit(50)
    return jsonify({"items": [{"id": n.id, "kind": n.kind, "title": n.title, "body": n.body,
                               "level": n.level, "link": n.link, "read": n.read,
                               "created_at": n.created_at.isoformat()} for n in q],
                    "unread": Notification.select().where(
                        (Notification.user == g.user) & (Notification.read == False)).count()})  # noqa: E712


@bp.post("/notifications/read")
@role_required("teacher")
def read_notifications():
    from ..models_ext import Notification
    Notification.update(read=True).where(Notification.user == g.user).execute()
    return jsonify({"ok": True})
