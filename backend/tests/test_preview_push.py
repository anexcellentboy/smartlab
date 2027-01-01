"""实验预习推送契约。

要守住的三件事：
  1. 教师只能推给「自己名下」的学生，越权 id 逐条跳过而不是整批失败
  2. 被推送的实验必须真的出现在学生「我的实验」里，并带推送人与留言
  3. 同一实验重复推送只更新留言，不会在学生的预习列表里出现两遍
"""
from __future__ import annotations

from datetime import datetime, timedelta

from conftest import login


def _experiment(owner, title: str = "萃取操作") -> dict:
    r = owner.post("/api/teacher/experiments", json={
        "title": title,
        "subject": "化学",
        "checkpoints": [
            {"id": "cp_1", "name": "检查分液漏斗", "criteria": "旋塞不漏液"},
            {"id": "cp_2", "name": "放气", "criteria": "倒置后打开旋塞放气"},
        ],
        "danger_rules": [{"name": "直接加热", "severity": "critical", "desc": "会爆沸"}],
    })
    assert r.status_code == 201, r.get_json()
    return r.get_json()["experiment"]


def _student_id(teacher, username: str = "student01") -> int:
    items = teacher.get("/api/teacher/students?size=200").get_json()["items"]
    hit = [s for s in items if s["username"] == username]
    assert hit, "测试账号 student01 不在本班名单里"
    return hit[0]["id"]


def _pushed_items(student, exp_id: int) -> list[dict]:
    return [i for i in student.get("/api/student/experiments").get_json()["items"]
            if i["id"] == exp_id]


def test_teacher_pushes_other_teachers_experiment_to_own_students(teacher, admin, student, app):
    """同事的实验推给本班学生后，学生能在预习列表里看到完整内容与留言。"""
    admin.post("/api/admin/users", json={"username": "teacher02", "password": "pass1234",
                                         "role": "teacher", "display_name": "李老师"})
    other = app.test_client()
    login(other, "teacher02", "pass1234")

    exp = _experiment(other)
    # 别班老师的实验，本班学生原本看不到
    assert _pushed_items(student, exp["id"]) == []

    lab = teacher.post("/api/labs", json={
        "name": "化学实验室1", "code": "302", "location": "实验楼3层",
    }).get_json()["lab"]

    sid = _student_id(teacher)
    r = teacher.post(f"/api/teacher/experiments/{exp['id']}/push-previews",
                     json={"student_ids": [sid], "note": "上课前重点看第 2 个查验点",
                           "lab_id": lab["id"], "class_time": "2026-11-12T14:00"})
    assert r.status_code == 201, r.get_json()
    assert r.get_json()["pushed"] == 1

    got = _pushed_items(student, exp["id"])
    assert len(got) == 1
    item = got[0]
    assert item["preview"]["note"] == "上课前重点看第 2 个查验点"
    # 推送里一并告诉学生「在哪间实验室、在哪上、什么时候上」
    assert item["preview"]["lab_id"] == lab["id"]
    assert item["preview"]["lab_name"] == "化学实验室1"
    # 没填地点时按实验室的「楼栋 + 门牌」回填，避免选完实验室地点还是空的
    assert item["preview"]["location"] == "实验楼3层 302"
    # 前端提交 datetime-local（T 分隔），落库与展示统一成「日期 时间」
    assert item["preview"]["class_time"] == "2026-11-12 14:00"
    assert item["preview"]["teacher_name"]
    # 推送人是本班老师（实验的作者是同事），前端据此显示「老师推送」
    assert item["preview"]["from_my_teacher"] is True
    # 预习详情需要的数据一并在列表里下发（前端打开即可看，不用再拉一次）
    assert item["description"] is not None and len(item["checkpoints"]) == 2
    assert item["danger_rules"][0]["severity"] == "critical"

    # 站内通知同样带实验名称、实验室、地点与实验课时间
    from server.models_ext import Notification
    notice = (Notification.select()
              .where((Notification.user == sid) & (Notification.kind == "preview"))
              .order_by(Notification.id.desc()).first())
    assert notice is not None
    assert exp["title"] in notice.title
    for kw in (exp["title"], "化学实验室1", "实验楼3层 302", "2026-11-12 14:00"):
        assert kw in notice.body

    # 重复推送：只更新留言与地点/时间，不产生第二条
    teacher.post(f"/api/teacher/experiments/{exp['id']}/push-previews",
                 json={"student_ids": [sid], "note": "改过的留言", "lab_id": lab["id"],
                       "location": "实验楼 401", "class_time": "2026-11-13T09:30"})
    got = _pushed_items(student, exp["id"])
    assert len(got) == 1
    assert got[0]["preview"]["note"] == "改过的留言"
    assert got[0]["preview"]["location"] == "实验楼 401"
    assert got[0]["preview"]["class_time"] == "2026-11-13 09:30"

    # 教师端能看到推送记录（谁、什么时候、什么留言、在哪间实验室上）
    rec = teacher.get(f"/api/teacher/experiments/{exp['id']}/push-previews").get_json()
    assert rec["total"] == 1 and rec["items"][0]["student_id"] == sid
    assert rec["items"][0]["lab_name"] == "化学实验室1"
    assert rec["items"][0]["location"] == "实验楼 401"
    assert rec["items"][0]["class_time"] == "2026-11-13 09:30"


def test_cannot_push_to_students_of_other_teachers(teacher, admin, student, app):
    """越权推送逐条跳过：别的老师的学生收不到，也不影响整批返回。"""
    admin.post("/api/admin/users", json={"username": "teacher03", "password": "pass1234",
                                         "role": "teacher", "display_name": "王老师"})
    outsider = app.test_client()
    login(outsider, "teacher03", "pass1234")

    exp = _experiment(outsider, "过滤操作")
    sid = _student_id(teacher)

    r = outsider.post(f"/api/teacher/experiments/{exp['id']}/push-previews",
                      json={"student_ids": [sid]})
    assert r.status_code == 201
    body = r.get_json()
    assert body["pushed"] == 0
    assert body["skipped"] and body["skipped"][0]["reason"] == "不是你的学生"
    assert _pushed_items(student, exp["id"]) == []


def test_push_requires_students(teacher, app):
    """空名单直接拒绝，避免「推送成功 0 人」这种看起来成功实际没做的结果。"""
    exp = _experiment(teacher, "空推送")
    r = teacher.post(f"/api/teacher/experiments/{exp['id']}/push-previews",
                     json={"student_ids": []})
    assert r.status_code == 400
    assert r.get_json()["error"]["code"] == "VALIDATION"


def test_class_time_keeps_legacy_text_and_normalises_datetime(teacher, student):
    """实验课时间带日期与时间：新版按 datetime-local 提交，老文本原样保留不丢。"""
    sid = _student_id(teacher)

    exp1 = _experiment(teacher, "时间格式-新版")
    teacher.post(f"/api/teacher/experiments/{exp1['id']}/push-previews",
                 json={"student_ids": [sid], "class_time": "2026-11-12T14:00"})
    assert _pushed_items(student, exp1["id"])[0]["preview"]["class_time"] == "2026-11-12 14:00"

    exp2 = _experiment(teacher, "时间格式-旧版")
    teacher.post(f"/api/teacher/experiments/{exp2['id']}/push-previews",
                 json={"student_ids": [sid], "class_time": "周三 第 3-4 节"})
    assert _pushed_items(student, exp2["id"])[0]["preview"]["class_time"] == "周三 第 3-4 节"


def test_push_rejects_unknown_lab(teacher, app):
    """选了已删除/不存在的实验室时明确报错，避免把学生引到错误地点。"""
    exp = _experiment(teacher, "无效实验室")
    sid = _student_id(teacher)
    r = teacher.post(f"/api/teacher/experiments/{exp['id']}/push-previews",
                     json={"student_ids": [sid], "lab_id": 999999})
    assert r.status_code == 404
    assert r.get_json()["error"]["code"] == "NOT_FOUND"


def test_teacher_can_change_and_cancel_push_list(teacher, admin, student, app):
    """PUT 以最终名单整体替换（可追加/撤销）；DELETE 取消全部后学生列表里不再出现。"""
    admin.post("/api/admin/users", json={"username": "teacher04", "password": "pass1234",
                                         "role": "teacher", "display_name": "陈老师"})
    other = app.test_client()
    login(other, "teacher04", "pass1234")
    exp = _experiment(other, "名单管理实验")
    eid = exp["id"]

    s1 = _student_id(teacher, "student01")
    teacher.post("/api/teacher/students", json={"username": "stu_x2", "password": "pass1234",
                                                "display_name": "钱七"})
    items = teacher.get("/api/teacher/students?size=200").get_json()["items"]
    s2 = [s for s in items if s["username"] == "stu_x2"][0]["id"]

    # 先推两人
    assert teacher.post(f"/api/teacher/experiments/{eid}/push-previews",
                        json={"student_ids": [s1, s2], "note": "n1"}).get_json()["pushed"] == 2
    assert len(_pushed_items(student, eid)) == 1  # 学生只关心落到自己头上的那条

    # PUT 只保留 s1 → s2 被撤销
    body = teacher.put(f"/api/teacher/experiments/{eid}/push-previews",
                       json={"student_ids": [s1], "note": "n2",
                             "location": "生物实验室", "class_time": "2026-11-14T15:00"}).get_json()
    assert body["pushed"] == 1 and body["removed"] == 1
    rec = teacher.get(f"/api/teacher/experiments/{eid}/push-previews").get_json()
    assert rec["total"] == 1 and rec["items"][0]["student_id"] == s1
    assert rec["items"][0]["note"] == "n2"
    assert rec["items"][0]["location"] == "生物实验室"
    assert rec["items"][0]["class_time"] == "2026-11-14 15:00"

    # DELETE 取消全部 → 学生预习列表里不再有该推荐
    assert teacher.delete(f"/api/teacher/experiments/{eid}/push-previews").get_json()["removed"] == 1
    assert _pushed_items(student, eid) == []
    assert teacher.get(f"/api/teacher/experiments/{eid}/push-previews").get_json()["total"] == 0


def test_starting_session_auto_cancels_push(teacher, admin, student, app):
    """开课后自动取消该实验对本班学生的预习推送。"""
    admin.post("/api/admin/users", json={"username": "teacher05", "password": "pass1234",
                                         "role": "teacher", "display_name": "周老师"})
    other = app.test_client()
    login(other, "teacher05", "pass1234")
    exp = _experiment(other, "开课自动取消")
    eid = exp["id"]
    sid = _student_id(teacher)

    assert teacher.post(f"/api/teacher/experiments/{eid}/push-previews",
                        json={"student_ids": [sid]}).get_json()["pushed"] == 1
    assert len(_pushed_items(student, eid)) == 1

    # 开课 → 推送自动取消
    assert teacher.post("/api/teacher/sessions", json={"experiment_id": eid}).status_code == 201
    assert teacher.get(f"/api/teacher/experiments/{eid}/push-previews").get_json()["total"] == 0
    assert _pushed_items(student, eid) == []


def test_student_cannot_push_or_read_others(teacher, student):
    """学生不能调推送接口；推送记录只按自己的学号读。"""
    exp = _experiment(teacher, "权限校验")
    assert student.post(f"/api/teacher/experiments/{exp['id']}/push-previews",
                        json={"student_ids": [1]}).status_code == 403
    # 没被推送过的实验，标记已读是幂等的空操作
    assert student.post(f"/api/student/experiments/{exp['id']}/preview-read").status_code == 200


def test_student_list_carries_grade_class_and_filters(teacher):
    """推送弹窗按年级/班级筛人：名单要带这两个字段，接口也要能精确筛选。"""
    for username, grade, class_name in (("stu_g1_1", "高一", "1班"),
                                        ("stu_g1_2", "高一", "2班"),
                                        ("stu_g2_1", "高二", "1班")):
        r = teacher.post("/api/teacher/students", json={
            "username": username, "password": "pass1234", "display_name": username,
            "grade": grade, "class_name": class_name,
        })
        assert r.status_code == 201, r.get_json()

    def usernames(**params) -> set[str]:
        r = teacher.get("/api/teacher/students", query_string={"size": 200, **params})
        assert r.status_code == 200
        return {s["username"] for s in r.get_json()["items"]}

    rows = teacher.get("/api/teacher/students", query_string={
        "size": 200, "grade": "高一", "class_name": "1班"}).get_json()["items"]
    assert [(s["grade"], s["class_name"]) for s in rows] == [("高一", "1班")]

    assert {"stu_g1_1", "stu_g1_2"} <= usernames(grade="高一")
    assert "stu_g2_1" not in usernames(grade="高一")
    assert {"stu_g1_1", "stu_g2_1"} <= usernames(class_name="1班")
    assert "stu_g1_2" not in usernames(class_name="1班")
    both = usernames(grade="高一", class_name="1班")
    assert "stu_g1_1" in both
    assert {"stu_g1_2", "stu_g2_1"}.isdisjoint(both)


def test_push_preview_syncs_booking(teacher):
    """推送里填了实验室与时间：同步出一条预约；重复保存不重复建。"""
    lab = teacher.post("/api/labs", json={
        "name": "同步预约实验室", "code": "C-101", "location": "实验楼 1 层",
    }).get_json()["lab"]
    exp = _experiment(teacher, "同步预约实验")
    sid = _student_id(teacher)
    at = (datetime.utcnow() + timedelta(hours=30)).replace(second=0, microsecond=0)
    payload = {
        "student_ids": [sid],
        "lab_id": lab["id"],
        "class_time": at.strftime("%Y-%m-%dT%H:%M"),
        "sync_booking": True,
        "scheduled_at": at.isoformat(),
    }

    r = teacher.put(f"/api/teacher/experiments/{exp['id']}/push-previews", json=payload)
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert body["pushed"] == 1
    assert body["booking"]["lab_id"] == lab["id"]
    assert body["booking"]["duration_min"] == 45
    assert body["booking"]["scheduled_at"] == at.isoformat()
    bid = body["booking"]["id"]

    # 同一份推送再保存：复用预约，预约列表里只有这一条
    again = teacher.put(f"/api/teacher/experiments/{exp['id']}/push-previews",
                        json=payload).get_json()
    assert again["booking"]["id"] == bid
    assert [b["id"] for b in teacher.get("/api/teacher/bookings").get_json()["items"]] == [bid]


def test_push_preview_booking_conflict_keeps_push(teacher):
    """预约同步失败（时段冲突）不影响推送：回 booking_error，推送照旧成功。"""
    lab = teacher.post("/api/labs", json={
        "name": "冲突实验室", "code": "C-102", "location": "实验楼 1 层",
    }).get_json()["lab"]
    exp = _experiment(teacher, "冲突同步实验")
    occupied = _experiment(teacher, "占位实验")
    sid = _student_id(teacher)
    at = (datetime.utcnow() + timedelta(hours=40)).replace(second=0, microsecond=0)

    # 先占用这个时段（同一教师、同一实验室），再试同步预约
    assert teacher.post("/api/teacher/bookings", json={
        "experiment_id": occupied["id"], "lab_id": lab["id"],
        "scheduled_at": at.isoformat(),
    }).status_code == 201

    body = teacher.put(f"/api/teacher/experiments/{exp['id']}/push-previews", json={
        "student_ids": [sid], "lab_id": lab["id"],
        "class_time": at.strftime("%Y-%m-%dT%H:%M"),
        "sync_booking": True, "scheduled_at": at.isoformat(),
    }).get_json()
    assert body["pushed"] == 1
    assert body["booking_error"] and "已被" in body["booking_error"]
    assert "booking" not in body
