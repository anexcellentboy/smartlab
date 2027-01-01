"""实验室与座位表契约。

要守住的三件事：
  1. 实验室是全校资产：教师与管理员都能看到、都能改；学生一个都看不到
  2. 座位占用只属于「这一节课」，同一座位被两个人抢必须 409，不能靠前端自觉
  3. 排了座位的课，学生加入后必须能看到座位表并选座；没排座位的课要给出可读提示
"""
from __future__ import annotations

from conftest import login


def _lab(teacher, **over):
    payload = {"name": "化学实验室 A", "code": "A-305", "location": "实验楼 3 层",
               "rows": 3, "cols": 4, "disabled": ["A1"], "shared": True}
    payload.update(over)
    r = teacher.post("/api/labs", json=payload)
    assert r.status_code == 201, r.get_json()
    return r.get_json()["lab"]


def _open_session(teacher, lab_id):
    exp = teacher.post("/api/teacher/experiments", json={
        "title": "酸碱滴定",
        "subject": "chemistry",
        "checkpoints": [{"id": "cp_1", "name": "戴护目镜", "criteria": "全程佩戴"}],
    }).get_json()["experiment"]
    return teacher.post("/api/teacher/sessions",
                        json={"experiment_id": exp["id"], "lab_id": lab_id}).get_json()["session"]


def _session_with_lab(teacher, student, lab_id):
    exp = teacher.post("/api/teacher/experiments", json={
        "title": "酸碱滴定",
        "subject": "chemistry",
        "checkpoints": [{"id": "cp_1", "name": "戴护目镜", "criteria": "全程佩戴"}],
    }).get_json()["experiment"]
    ses = teacher.post("/api/teacher/sessions",
                       json={"experiment_id": exp["id"], "lab_id": lab_id}).get_json()["session"]
    student.post(f"/api/student/sessions/{ses['id']}/join",
                 json={"passcode": ses["passcode"]})
    return exp, ses


def test_lab_crud_permissions(teacher, student, admin):
    lab = _lab(teacher)
    assert lab["seat_total"] == 3 * 4 - 1        # A1 停用
    assert lab["can_edit"] is True and lab["is_mine"] is True

    # 学生完全看不到实验室库
    assert student.get("/api/labs").status_code == 403
    assert student.post("/api/labs", json={"name": "x"}).status_code == 403

    # 管理员能看到并修改任何实验室
    items = admin.get("/api/labs").get_json()["items"]
    assert [i["id"] for i in items] == [lab["id"]]
    r = admin.put(f"/api/labs/{lab['id']}", json={"name": "化学实验室 A（改）", "rows": 2})
    assert r.status_code == 200
    assert r.get_json()["lab"]["name"] == "化学实验室 A（改）"
    assert r.get_json()["lab"]["rows"] == 2
    assert r.get_json()["lab"]["seat_total"] == 2 * 4 - 1        # A1 仍在，C/D 行随缩行消失


def test_disabled_seat_rejected(teacher):
    lab = _lab(teacher)
    # A1 被停用，不能凭空占一个不存在的座位
    r = teacher.post("/api/labs", json={"name": "x", "rows": 2, "cols": 2, "disabled": ["Z9"]})
    assert r.status_code == 400


def test_session_carries_lab_and_student_picks_seat(teacher, student):
    lab = _lab(teacher)
    _, ses = _session_with_lab(teacher, student, lab["id"])
    assert ses["lab_id"] == lab["id"] and ses["seat_total"] == 11

    overview = student.get(f"/api/student/sessions/{ses['id']}/seats").get_json()
    assert overview["lab"]["id"] == lab["id"]
    assert len(overview["seats"]) == 12
    assert "A1" in [s["label"] for s in overview["seats"] if s["disabled"]]

    r = student.post(f"/api/student/sessions/{ses['id']}/seats", json={"seat_label": "b2"})
    assert r.status_code == 201
    assert r.get_json()["seat"]["seat_label"] == "B2"

    # 选过的座位再次选择是「换座」，不是重复占座
    again = student.post(f"/api/student/sessions/{ses['id']}/seats", json={"seat_label": "C3"})
    assert again.status_code == 201
    assert student.get(f"/api/student/sessions/{ses['id']}/seats").get_json()["my_seat"]["seat_label"] == "C3"

    # 停用座位不可选
    assert student.post(f"/api/student/sessions/{ses['id']}/seats",
                        json={"seat_label": "A1"}).status_code == 400

    # 教师看板能看到座位号
    board = teacher.get(f"/api/teacher/sessions/{ses['id']}/board").get_json()
    assert board["students"][0]["seat_label"] == "C3"
    assert board["seats"]["seat_taken"] == 1


def test_seat_conflict_between_students(teacher, student):
    lab = _lab(teacher)
    _, ses = _session_with_lab(teacher, student, lab["id"])
    student.post(f"/api/student/sessions/{ses['id']}/seats", json={"seat_label": "B2"})

    teacher.post("/api/teacher/students", json={"username": "stu_lab2", "password": "pass1234",
                                                "display_name": "王五"})
    other = teacher.application.test_client()
    login(other, "stu_lab2", "pass1234")
    other.post(f"/api/student/sessions/{ses['id']}/join", json={"passcode": ses["passcode"]})

    r = other.post(f"/api/student/sessions/{ses['id']}/seats", json={"seat_label": "B2"})
    assert r.status_code == 409
    assert r.get_json()["error"]["code"] == "SEAT_TAKEN"

    assert other.post(f"/api/student/sessions/{ses['id']}/seats",
                      json={"seat_label": "B3"}).status_code == 201


def test_teacher_can_assign_and_clear_seat(teacher, student):
    lab = _lab(teacher)
    _, ses = _session_with_lab(teacher, student, lab["id"])
    stid = teacher.get(f"/api/teacher/sessions/{ses['id']}/board").get_json()["students"][0]["student_id"]

    r = teacher.post(f"/api/teacher/sessions/{ses['id']}/seats",
                     json={"student_id": stid, "seat_label": "C4"})
    assert r.status_code == 201
    assert r.get_json()["seat"]["seat_label"] == "C4"
    assert teacher.get(f"/api/teacher/sessions/{ses['id']}/seats").get_json()["seat_taken"] == 1

    assert teacher.delete(f"/api/teacher/sessions/{ses['id']}/seats/{stid}").status_code == 200
    assert teacher.get(f"/api/teacher/sessions/{ses['id']}/seats").get_json()["seat_taken"] == 0

    # 学生没加入的课不能选座（防止用别人的课刷座位）
    assert student.get("/api/student/sessions/9999/seats").status_code == 403


def test_session_without_lab_has_no_seat_map(teacher, student, live_session):
    teacher_c, student_c, _, sid = live_session
    overview = student_c.get(f"/api/student/sessions/{sid}/seats").get_json()
    assert overview["lab"] is None and overview["seats"] == []
    r = student_c.post(f"/api/student/sessions/{sid}/seats", json={"seat_label": "A2"})
    assert r.status_code == 409
    assert r.get_json()["error"]["code"] == "NO_SEAT_MAP"


def test_lab_is_shared_and_editable_by_any_teacher(teacher, admin, app):
    """实验室连同座位表是全校资产：别的教师能看见、也能直接改，不必先复制。"""
    admin.post("/api/admin/users", json={"username": "teacher02", "password": "pass1234",
                                         "role": "teacher", "display_name": "李老师"})
    other = app.test_client()
    login(other, "teacher02", "pass1234")

    mine = _lab(teacher)
    seen = [i for i in other.get("/api/labs").get_json()["items"] if i["id"] == mine["id"]]
    assert seen and seen[0]["can_edit"] is True and seen[0]["is_mine"] is False

    r = other.put(f"/api/labs/{mine['id']}", json={"name": "化学实验室 A（改）", "rows": 2})
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["lab"]["rows"] == 2

    # 管理员同样可改，权限不再区分作者
    assert admin.put(f"/api/labs/{mine['id']}", json={"cols": 3}).status_code == 200

    # 「共享开关」「复制到自己名下」两个入口已随统一共享取消（路由不存在 → 404/405）
    assert other.patch(f"/api/labs/{mine['id']}/share", json={"shared": False}).status_code in (404, 405)
    assert other.post(f"/api/labs/{mine['id']}/clone").status_code in (404, 405)


def test_experiment_is_editable_by_any_teacher(teacher, admin, app):
    """实验库对全校教师共享：别的教师能直接改、直接删，权限与作者一致。"""
    admin.post("/api/admin/users", json={"username": "teacher03", "password": "pass1234",
                                         "role": "teacher", "display_name": "王老师"})
    other = app.test_client()
    login(other, "teacher03", "pass1234")

    exp = teacher.post("/api/teacher/experiments", json={
        "title": "蒸馏", "subject": "chemistry",
        "checkpoints": [{"id": "cp_1", "name": "加沸石", "criteria": "加热前加入"}],
    }).get_json()["experiment"]

    seen = [i for i in other.get("/api/teacher/experiments").get_json()["items"]
            if i["id"] == exp["id"]]
    assert seen
    assert seen[0]["can_edit"] is True and seen[0]["is_mine"] is False
    assert seen[0]["can_delete"] is True

    r = other.put(f"/api/teacher/experiments/{exp['id']}", json={
        "title": "蒸馏（同事修订）",
        "checkpoints": [{"id": "cp_1", "name": "加沸石", "criteria": "加热前加入"},
                        {"id": "cp_2", "name": "检查冷凝水", "criteria": "下进上出"}],
    })
    assert r.status_code == 200, r.get_json()
    body = r.get_json()["experiment"]
    assert body["title"] == "蒸馏（同事修订）" and body["can_edit"] is True
    assert len(body["checkpoints"]) == 2

    # 作者刷新后看到的是同事的修改（同一份共享资产，不产生副本）
    assert teacher.get(f"/api/teacher/experiments/{exp['id']}").get_json()["experiment"]["title"] == "蒸馏（同事修订）"

    # 删除权限对全校教师一致：非作者也能删除
    assert other.delete(f"/api/teacher/experiments/{exp['id']}").status_code == 200
    assert other.get(f"/api/teacher/experiments/{exp['id']}").status_code == 404


def test_teacher_can_edit_experiment_created_by_admin(teacher, admin):
    """管理员建的实验同样在共享池里：教师能直接改、直接删（权限一致）。"""
    exp = admin.post("/api/teacher/experiments", json={
        "title": "管理员维护的示范实验", "subject": "化学",
        "checkpoints": [{"id": "cp_1", "name": "清洗仪器", "criteria": "三次"}],
    }).get_json()["experiment"]
    assert exp["can_edit"] is True

    seen = [i for i in teacher.get("/api/teacher/experiments").get_json()["items"]
            if i["id"] == exp["id"]]
    assert seen
    assert seen[0]["can_edit"] is True and seen[0]["is_mine"] is False
    assert seen[0]["can_delete"] is True

    r = teacher.put(f"/api/teacher/experiments/{exp['id']}", json={
        "title": "管理员维护的示范实验（教师修订）",
        "checkpoints": [{"id": "cp_1", "name": "清洗仪器", "criteria": "三次"},
                        {"id": "cp_2", "name": "检查气密性", "criteria": "手握试管"}],
    })
    assert r.status_code == 200, r.get_json()
    body = r.get_json()["experiment"]
    assert body["title"] == "管理员维护的示范实验（教师修订）"
    assert len(body["checkpoints"]) == 2
    # 作者没变：编辑不会把实验「过户」到教师名下
    assert body["is_mine"] is False

    # 删除权限一致：教师也能删除管理员建的实验
    assert teacher.delete(f"/api/teacher/experiments/{exp['id']}").status_code == 200


def test_admin_can_manage_experiment_library(teacher, admin, student):
    """实验库对管理员开放；实验一律共享，复制出来的副本也是共享的。"""
    exp = teacher.post("/api/teacher/experiments", json={
        "title": "蒸馏", "subject": "chemistry",
        "checkpoints": [{"id": "cp_1", "name": "加沸石", "criteria": "加热前加入"}],
    }).get_json()["experiment"]
    assert exp["shared"] is True

    copied = teacher.post(f"/api/teacher/experiments/{exp['id']}/clone").get_json()["experiment"]
    assert copied["shared"] is True

    items = admin.get("/api/teacher/experiments").get_json()["items"]
    mine = [i for i in items if i["id"] == exp["id"]]
    assert mine and mine[0]["can_edit"] is True

    r = admin.put(f"/api/teacher/experiments/{exp['id']}", json={"title": "蒸馏（管理员修订）"})
    assert r.status_code == 200
    assert r.get_json()["experiment"]["title"] == "蒸馏（管理员修订）"

    # 学生永远进不了实验库 / 实验室库
    assert student.get("/api/teacher/experiments").status_code == 403
    assert student.get("/api/labs").status_code == 403


# ---------------------------------------------------------------- 实验室专用端（常驻设备）
def test_terminal_labs_public_minimal(teacher, client):
    """设备位置要在登录前登记：实验室列表公开，但只给画座位表的最小字段。"""
    lab = _lab(teacher, note="内部备注：钥匙在讲台抽屉")

    r = client.get("/api/terminal/labs")
    assert r.status_code == 200
    item = next(i for i in r.get_json()["items"] if i["id"] == lab["id"])
    assert item["name"] == "化学实验室 A"
    assert item["rows"] == 3 and item["cols"] == 4
    assert item["seat_total"] == 3 * 4 - 1
    assert "A1" in item["disabled"]
    # 不含备注、创建人、学生信息之类的内部字段
    assert "note" not in item and "teacher_name" not in item and "teacher_id" not in item

    # 停用的实验室不再出现在专用端（不能用于新开课，也不该被登记）
    teacher.put(f"/api/labs/{lab['id']}", json={"active": False})
    assert client.get("/api/terminal/labs").get_json()["items"] == []


def test_terminal_live_public(teacher, student, client):
    """登录前只知道「老师开始了」，拿不到口令与学生名单。"""
    lab = _lab(teacher)
    _, ses = _session_with_lab(teacher, student, lab["id"])

    r = client.get("/api/terminal/live")
    assert r.status_code == 200
    item = next(i for i in r.get_json()["items"] if i["id"] == ses["id"])
    assert item["experiment_title"] == "酸碱滴定"
    assert item["lab_id"] == lab["id"] and item["students"] == 1
    assert "passcode" not in item and "join_url" not in item


def test_terminal_device_seat_bound_on_join(teacher, student):
    """专用端加入即占座：座位来自设备位置，不需要学生再点一次。"""
    lab = _lab(teacher)
    ses = _open_session(teacher, lab["id"])

    r = student.post(f"/api/student/sessions/{ses['id']}/join",
                     json={"lab_id": lab["id"], "seat_label": "b2", "device_name": "实验室专用端"})
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["seat"]["seat_label"] == "B2"

    overview = student.get(f"/api/student/sessions/{ses['id']}/seats").get_json()
    assert overview["my_seat"]["seat_label"] == "B2"
    # 教师看板同步看到座位
    board = teacher.get(f"/api/teacher/sessions/{ses['id']}/board").get_json()
    assert board["students"][0]["seat_label"] == "B2"


def test_terminal_lab_mismatch_rejects_before_join(teacher, student):
    """设备所在的实验室与本节课不一致：先改设备位置，而不是先入课。"""
    lab = _lab(teacher)
    other = _lab(teacher, name="物理实验室", code="B-101")
    ses = _open_session(teacher, lab["id"])

    r = student.post(f"/api/student/sessions/{ses['id']}/join",
                     json={"lab_id": other["id"], "seat_label": "B2"})
    assert r.status_code == 409
    assert r.get_json()["error"]["code"] == "LAB_MISMATCH"
    # 没有留下「已入课」的半成品状态
    assert student.get(f"/api/student/sessions/{ses['id']}/seats").status_code == 403


def test_terminal_seat_taken_rejects_before_join(teacher, student, app):
    """两台设备登记了同一个座位：后加入的必须 409，且不能先进课堂。"""
    lab = _lab(teacher)
    ses = _open_session(teacher, lab["id"])
    assert student.post(f"/api/student/sessions/{ses['id']}/join",
                        json={"lab_id": lab["id"], "seat_label": "B2"}).status_code == 200

    teacher.post("/api/teacher/students", json={"username": "stu_terminal",
                                                "password": "pass1234", "display_name": "赵六"})
    other = app.test_client()
    login(other, "stu_terminal", "pass1234")

    r = other.post(f"/api/student/sessions/{ses['id']}/join",
                   json={"lab_id": lab["id"], "seat_label": "B2"})
    assert r.status_code == 409
    assert r.get_json()["error"]["code"] == "SEAT_TAKEN"
    assert other.get(f"/api/student/sessions/{ses['id']}/seats").status_code == 403

    # 改登记座位后即可加入
    assert other.post(f"/api/student/sessions/{ses['id']}/join",
                      json={"lab_id": lab["id"], "seat_label": "B3"}).status_code == 200
