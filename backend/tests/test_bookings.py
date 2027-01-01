"""教师预约实验课的契约。

要守住的事：
  1. 只能约将来的时间；
  2. 同一间实验室同一时段不能有两节课（两个老师都排周三下午要当场发现）；
  3. 同一位老师同一时段也只能排一节（人不能同时在两间教室）；
  4. 专用端只看得到「这间实验室」的预约，且不含口令与名单；
  5. 真正开课后匹配的预约要自动结束，避免专用端一直提示「即将开始」。
"""
from __future__ import annotations

from datetime import datetime, timedelta

from conftest import login


def _lab(teacher, name="化学实验室 A", code="A-305"):
    r = teacher.post("/api/labs", json={
        "name": name, "code": code, "location": "实验楼 3 层",
        "rows": 2, "cols": 3, "disabled": [], "shared": True,
    })
    assert r.status_code == 201, r.get_json()
    return r.get_json()["lab"]


def _exp(teacher, title="酸碱滴定"):
    r = teacher.post("/api/teacher/experiments", json={
        "title": title,
        "subject": "chemistry",
        "checkpoints": [{"id": "cp_1", "name": "戴护目镜", "criteria": "全程佩戴"}],
    })
    assert r.status_code == 201, r.get_json()
    return r.get_json()["experiment"]


def _at(hours: int) -> str:
    """将来 N 小时（UTC naive ISO，与前端 toISOString 去掉 Z 的写法等价）。"""
    return (datetime.utcnow() + timedelta(hours=hours)).replace(
        second=0, microsecond=0).isoformat()


def _book(client, exp_id, lab_id, hours=24, minutes=45, **over):
    payload = {"experiment_id": exp_id, "lab_id": lab_id,
               "scheduled_at": _at(hours), "duration_min": minutes}
    payload.update(over)
    return client.post("/api/teacher/bookings", json=payload)


def test_create_and_list(teacher):
    lab = _lab(teacher)
    exp = _exp(teacher)
    r = _book(teacher, exp["id"], lab["id"])
    assert r.status_code == 201, r.get_json()
    b = r.get_json()["booking"]
    assert b["experiment_title"] == exp["title"]
    assert b["lab_name"] == lab["name"] and b["lab_code"] == lab["code"]
    assert b["status"] == "scheduled"

    items = teacher.get("/api/teacher/bookings").get_json()["items"]
    assert [i["id"] for i in items] == [b["id"]]


def test_past_time_rejected(teacher):
    lab = _lab(teacher)
    exp = _exp(teacher)
    r = teacher.post("/api/teacher/bookings", json={
        "experiment_id": exp["id"], "lab_id": lab["id"],
        "scheduled_at": (datetime.utcnow() - timedelta(hours=3)).isoformat(),
    })
    assert r.status_code == 400
    assert "将来" in r.get_json()["error"]["message"]


def test_lab_and_teacher_conflicts(teacher, admin):
    lab_a = _lab(teacher)
    lab_b = _lab(teacher, name="物理实验室 B", code="B-201")
    exp = _exp(teacher)

    assert _book(teacher, exp["id"], lab_a["id"]).status_code == 201

    # 同一教师同一时段（哪怕换教室）也要挡住
    r = _book(teacher, exp["id"], lab_b["id"], hours=24)
    assert r.status_code == 409
    assert "已有另一节预约" in r.get_json()["error"]["message"]

    # 换一位老师、同一间实验室同一时段 → 实验室冲突
    admin.post("/api/admin/users", json={
        "username": "teacher02", "password": "teacher123", "role": "teacher"})
    other = admin.application.test_client()
    login(other, "teacher02", "teacher123")
    r = _book(other, exp["id"], lab_a["id"], hours=24)
    assert r.status_code == 409
    assert "该实验室" in r.get_json()["error"]["message"]

    # 错开时间就能约上
    assert _book(other, exp["id"], lab_a["id"], hours=26).status_code == 201


def test_cancel_permissions(teacher, admin):
    lab = _lab(teacher)
    exp = _exp(teacher)
    bid = _book(teacher, exp["id"], lab["id"]).get_json()["booking"]["id"]

    admin.post("/api/admin/users", json={
        "username": "teacher02", "password": "teacher123", "role": "teacher"})
    other = admin.application.test_client()
    login(other, "teacher02", "teacher123")
    assert other.delete(f"/api/teacher/bookings/{bid}").status_code == 403

    assert teacher.delete(f"/api/teacher/bookings/{bid}").status_code == 200
    # 取消后不再出现在「即将开始」里
    assert teacher.get("/api/teacher/bookings").get_json()["items"] == []


def test_terminal_upcoming_is_scoped_and_public(app, teacher):
    lab = _lab(teacher)
    other_lab = _lab(teacher, name="物理实验室 B", code="B-201")
    exp = _exp(teacher)
    bid = _book(teacher, exp["id"], lab["id"]).get_json()["booking"]["id"]

    pub = app.test_client()                        # 未登录也要能看到（待机画面）
    items = pub.get(f"/api/terminal/upcoming?lab_id={lab['id']}").get_json()["items"]
    assert [i["id"] for i in items] == [bid]
    assert "passcode" not in items[0]

    assert pub.get(f"/api/terminal/upcoming?lab_id={other_lab['id']}").get_json()["items"] == []
    assert len(pub.get("/api/terminal/upcoming").get_json()["items"]) == 1


def test_starting_class_marks_booking_done(teacher, app):
    from server.models_ext import LabBooking

    lab = _lab(teacher)
    exp = _exp(teacher)
    # 预约「现在」（开课时间 ±2 小时内才会被匹配）
    now = datetime.utcnow().replace(second=0, microsecond=0)
    bid = teacher.post("/api/teacher/bookings", json={
        "experiment_id": exp["id"], "lab_id": lab["id"],
        "scheduled_at": now.isoformat(),
    }).get_json()["booking"]["id"]

    r = teacher.post("/api/teacher/sessions", json={"experiment_id": exp["id"], "lab_id": lab["id"]})
    assert r.status_code == 201, r.get_json()

    b = LabBooking.get_by_id(bid)
    assert b.status == "done"
    assert b.session_id == r.get_json()["session"]["id"]
    assert teacher.get("/api/teacher/bookings").get_json()["items"] == []


def test_booking_can_push_preview_in_one_step(teacher):
    """预约时顺手推送预习：一步完成，学生端立刻能看到「要上什么实验、什么时候」。"""
    from server.models_ext import PreviewPush

    lab = _lab(teacher)
    exp = _exp(teacher)
    r = _book(teacher, exp["id"], lab["id"], hours=30, push_preview=True)
    assert r.status_code == 201, r.get_json()
    body = r.get_json()
    assert body["preview"]["pushed"] >= 1          # student01 属于 teacher01
    b = body["booking"]
    assert b["preview_count"] == body["preview"]["pushed"]
    assert b["preview_pushed_at"]

    rows = list(PreviewPush.select().where(PreviewPush.experiment == exp["id"]))
    assert rows and rows[0].lab_id == lab["id"]
    # 上课时间写成学生端可读的「YYYY-MM-DD HH:mm」，与前端 datetime-local 一致
    assert rows[0].class_time == datetime.fromisoformat(b["scheduled_at"]).strftime(
        "%Y-%m-%d %H:%M")


def test_push_preview_later_and_idempotent(teacher):
    """已有预约可以补推（列表里「未推送预习」的一键处理），重复推不产生重复行。"""
    from server.models_ext import PreviewPush

    lab = _lab(teacher)
    exp = _exp(teacher)
    b = _book(teacher, exp["id"], lab["id"], hours=31).get_json()["booking"]
    assert b["preview_pushed_at"] is None and b["preview_count"] == 0

    r = teacher.post(f"/api/teacher/bookings/{b['id']}/push-preview", json={})
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["preview"]["pushed"] >= 1
    assert r.get_json()["booking"]["preview_count"] >= 1

    before = PreviewPush.select().count()
    assert teacher.post(f"/api/teacher/bookings/{b['id']}/push-preview", json={}).status_code == 200
    assert PreviewPush.select().count() == before


def test_push_preview_requires_owner(teacher, admin):
    lab = _lab(teacher)
    exp = _exp(teacher)
    bid = _book(teacher, exp["id"], lab["id"], hours=32).get_json()["booking"]["id"]

    admin.post("/api/admin/users", json={
        "username": "teacher02", "password": "teacher123", "role": "teacher"})
    other = admin.application.test_client()
    login(other, "teacher02", "teacher123")
    r = other.post(f"/api/teacher/bookings/{bid}/push-preview", json={})
    assert r.status_code == 403


def test_push_preview_without_students_reports_error(teacher, admin):
    """没有学生的老师也能预约，但推送要给出可读原因，而不是 500。"""
    admin.post("/api/admin/users", json={
        "username": "teacher02", "password": "teacher123", "role": "teacher"})
    other = admin.application.test_client()
    login(other, "teacher02", "teacher123")
    lab = _lab(other)
    exp = _exp(other)
    r = _book(other, exp["id"], lab["id"], hours=33, push_preview=True)
    assert r.status_code == 201, r.get_json()
    assert r.get_json()["preview"]["error"] == "本班还没有学生，预习未推送"
    assert r.get_json()["booking"]["preview_pushed_at"] is None
