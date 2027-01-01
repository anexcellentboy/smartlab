"""账号信息更新自测：教师改本班学生年级/班级/姓名、管理员改账号全字段。

对应需求：账号管理需提供信息更新方式（学生/教师的年级班级等）。
后端接口：
  - PATCH /api/teacher/students/<id>   （教师，仅本班学生）
  - PATCH /api/admin/users/<id>        （管理员，全字段）
两者都已在本次需求中实现/已存在，这里做端到端校验。
"""
from __future__ import annotations


def _create_student(teacher, username="stu_x", name="乙", grade="", class_name=""):
    r = teacher.post("/api/teacher/students", json={
        "username": username, "password": "pass12345",
        "display_name": name, "grade": grade, "class_name": class_name,
    })
    assert r.status_code == 201, r.get_json()
    return r.get_json()["student"]


def test_teacher_update_student_grade_class_name(teacher):
    stu = _create_student(teacher, "stu_grade", "乙", "", "")
    sid = stu["id"]
    # 改年级/班级/姓名
    r = teacher.patch(f"/api/teacher/students/{sid}", json={
        "display_name": "乙改", "grade": "高一", "class_name": "3班",
    })
    assert r.status_code == 200, r.get_json()
    body = r.get_json()["student"]
    assert body["display_name"] == "乙改"
    assert body["grade"] == "高一"
    assert body["class_name"] == "3班"

    # 列表里也应同步看到新归属
    listing = teacher.get("/api/teacher/students").get_json()
    match = next((s for s in listing["items"] if s["id"] == sid), None)
    assert match and match["grade"] == "高一" and match["class_name"] == "3班"


def test_teacher_cannot_update_missing_student(teacher):
    r = teacher.patch("/api/teacher/students/999999", json={"grade": "高一"})
    assert r.status_code == 404


def test_admin_update_user_fields(admin):
    # 取一个已存在的学生账号
    users = admin.get("/api/admin/users?role=student").get_json()
    assert users["total"] >= 1
    stu = users["items"][0]
    uid = stu["id"]

    r = admin.patch(f"/api/admin/users/{uid}", json={
        "display_name": "改名测试", "grade": "高二", "class_name": "5班", "subject": "化学",
    })
    assert r.status_code == 200, r.get_json()
    body = r.get_json()["user"]
    assert body["display_name"] == "改名测试"
    assert body["grade"] == "高二"
    assert body["class_name"] == "5班"

    # 改角色为教师并赋科目；学生字段留空仍应成功
    r2 = admin.patch(f"/api/admin/users/{uid}", json={"role": "teacher", "subject": "物理"})
    assert r2.status_code == 200, r2.get_json()
    assert r2.get_json()["user"]["role"] == "teacher"
    assert r2.get_json()["user"]["subject"] == "物理"


def test_admin_update_missing_user(admin):
    r = admin.patch("/api/admin/users/999999", json={"grade": "高一"})
    assert r.status_code == 404


def test_student_cannot_update_others(student):
    # 学生不应能调用教师/管理员的信息更新接口
    r = student.patch("/api/teacher/students/1", json={"grade": "高一"})
    assert r.status_code in (401, 403)
    r2 = student.patch("/api/admin/users/1", json={"grade": "高一"})
    assert r2.status_code in (401, 403)


def test_admin_assign_teacher(admin):
    t = admin.post("/api/admin/users", json={"username": "tch_a", "password": "pass12345",
                                            "role": "teacher", "display_name": "师甲"}).get_json()["user"]
    s = admin.post("/api/admin/users", json={"username": "stu_a", "password": "pass12345",
                                            "role": "student", "display_name": "生甲"}).get_json()["user"]
    r = admin.patch(f"/api/admin/users/{s['id']}", json={"teacher_id": t["id"]})
    assert r.status_code == 200, r.get_json()
    body = r.get_json()["user"]
    assert body["teacher_id"] == t["id"]
    assert body["teacher_name"] == "师甲"
    # 清空老师（null 不应报错）
    r2 = admin.patch(f"/api/admin/users/{s['id']}", json={"teacher_id": None})
    assert r2.status_code == 200, r2.get_json()
    assert r2.get_json()["user"]["teacher_id"] is None


def test_admin_batch_update_users(admin):
    t = admin.post("/api/admin/users", json={"username": "tch_b", "password": "pass12345",
                                            "role": "teacher", "display_name": "师乙"}).get_json()["user"]
    s1 = admin.post("/api/admin/users", json={"username": "stu_b1", "password": "pass12345",
                                             "role": "student", "display_name": "生乙1", "grade": "高一"}).get_json()["user"]
    s2 = admin.post("/api/admin/users", json={"username": "stu_b2", "password": "pass12345",
                                             "role": "student", "display_name": "生乙2", "grade": "高一"}).get_json()["user"]
    r = admin.post("/api/admin/users/batch-update", json={
        "ids": [s1["id"], s2["id"]],
        "fields": {"grade": "高二", "teacher_id": t["id"]},
    })
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["updated_count"] == 2
    for uname in ("stu_b1", "stu_b2"):
        u = admin.get(f"/api/admin/users?q={uname}").get_json()["items"][0]
        assert u["grade"] == "高二", u
        assert u["teacher_id"] == t["id"], u
        assert u["teacher_name"] == "师乙", u


def test_admin_batch_update_validations(admin):
    # 空 ids 应报错
    r = admin.post("/api/admin/users/batch-update", json={"ids": [], "fields": {"grade": "X"}})
    assert r.status_code == 400
    # subject 只作用于教师：给学生传 subject 不应生效
    s = admin.post("/api/admin/users", json={"username": "stu_b3", "password": "pass12345",
                                            "role": "student", "display_name": "生乙3"}).get_json()["user"]
    r2 = admin.post("/api/admin/users/batch-update", json={
        "ids": [s["id"]], "fields": {"subject": "物理"},
    })
    assert r2.status_code == 200, r2.get_json()
    assert r2.get_json()["updated_count"] == 0  # 无适用字段变更，计入跳过
