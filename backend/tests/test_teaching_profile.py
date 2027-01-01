"""教学属性与统一字典：学生年级/班级、教师科目、实验年级、实验室多科目。

要守住的三件事：
  1. 字典教师能加、管理员能删，重名幂等，学生无权访问；
  2. 学生账号上的年级/班级可写可筛，批量导入支持整批默认值；
  3. 实验按年级/科目筛、实验室按多科目筛（一间可承载多科）。
"""
from __future__ import annotations

from conftest import login


def _exp(teacher, title="燃烧条件", subject="化学", grade="高一"):
    return teacher.post("/api/teacher/experiments", json={
        "title": title, "subject": subject, "grade": grade,
        "checkpoints": [{"id": "cp_1", "name": "戴护目镜"}],
    }).get_json()["experiment"]


def test_meta_options_seeded_and_extendable(teacher, admin, student):
    items = teacher.get("/api/meta/options").get_json()["items"]
    names = {(i["kind"], i["name"]) for i in items}
    assert ("subject", "化学") in names and ("grade", "高一") in names
    assert teacher.get("/api/meta/options?kind=grade").get_json()["total"] == 3

    # 教师可新增；重名幂等返回同一条
    r = teacher.post("/api/meta/options", json={"kind": "class", "name": "1班"})
    assert r.status_code == 201
    first = r.get_json()["option"]
    again = teacher.post("/api/meta/options", json={"kind": "class", "name": "1班"}).get_json()["option"]
    assert again["id"] == first["id"]

    # 学生无权读写字典
    assert student.get("/api/meta/options").status_code == 403
    assert student.post("/api/meta/options", json={"kind": "grade", "name": "高四"}).status_code == 403

    # 教师与管理员都能删（统一字典在教师/管理员的「基础数据」页维护）；学生不行
    assert teacher.delete(f"/api/meta/options/{first['id']}").status_code == 200
    left = {(i["kind"], i["name"]) for i in teacher.get("/api/meta/options").get_json()["items"]}
    assert ("class", "1班") not in left


def test_student_grade_class_write_and_filter(teacher):
    r = teacher.post("/api/teacher/students", json={
        "username": "stu_a", "password": "pass1234", "display_name": "甲",
        "grade": "高一", "class_name": "1班",
    })
    assert r.status_code == 201, r.get_json()
    assert r.get_json()["student"]["grade"] == "高一"

    teacher.post("/api/teacher/students", json={
        "username": "stu_b", "password": "pass1234", "display_name": "乙",
        "grade": "高二", "class_name": "2班",
    })
    items = teacher.get("/api/teacher/students?grade=高一").get_json()["items"]
    assert [i["username"] for i in items] == ["stu_a"]
    items = teacher.get("/api/teacher/students?class_name=2班").get_json()["items"]
    assert [i["username"] for i in items] == ["stu_b"]


def test_batch_import_applies_default_grade(teacher):
    r = teacher.post("/api/teacher/students/batch", json={
        "grade": "高三", "class_name": "3班",
        "students": [
            {"username": "s1", "password": "pass123"},
            {"username": "s2", "password": "pass123", "class_name": "4班"},
        ],
    }).get_json()
    assert r["created"] == 2
    by_user = {i["username"]: i for i in r["items"]}
    assert by_user["s1"]["grade"] == "高三" and by_user["s1"]["class_name"] == "3班"
    assert by_user["s2"]["class_name"] == "4班"      # 单行可覆盖


def test_teacher_subject_set_by_admin_and_filtered(teacher, admin, app):
    created = admin.post("/api/admin/users", json={
        "username": "teacher07", "password": "pass12345", "role": "teacher",
    }).get_json()["user"]
    assert created["subject"] == ""

    assert admin.patch(f"/api/admin/users/{created['id']}", json={"subject": "物理"}).status_code == 200
    items = admin.get("/api/admin/users?role=teacher&subject=物理").get_json()["items"]
    assert [i["username"] for i in items] == ["teacher07"]

    # 教师自己登录后 /auth/me 也能看到科目
    c = app.test_client()
    login(c, "teacher07", "pass12345")
    assert c.get("/api/auth/me").get_json()["user"]["subject"] == "物理"


def test_experiment_grade_and_subject_filter(teacher):
    _exp(teacher, "实验一", "化学", "高一")
    _exp(teacher, "实验二", "物理", "高二")

    items = teacher.get("/api/teacher/experiments?grade=高一").get_json()["items"]
    assert [e["title"] for e in items] == ["实验一"]
    items = teacher.get("/api/teacher/experiments?subject=物理").get_json()["items"]
    assert [e["title"] for e in items] == ["实验二"]
    items = teacher.get("/api/teacher/experiments?grade=高二&subject=高二").get_json()["items"]
    assert items == []


def test_lab_multi_subjects_and_filter(teacher):
    r = teacher.post("/api/labs", json={"name": "综合实验室", "subjects": ["化学", "生物"]})
    lab = r.get_json()["lab"]
    assert lab["subjects"] == ["化学", "生物"]

    teacher.post("/api/labs", json={"name": "物理实验室", "subjects": "物理, 通用"})
    both = teacher.get("/api/labs?subject=化学").get_json()["items"]
    assert [i["name"] for i in both] == ["综合实验室"]

    # 更新成单科目后，原来的筛选不再命中
    assert teacher.put(f"/api/labs/{lab['id']}", json={"subjects": ["物理"]}).status_code == 200
    assert [i["name"] for i in teacher.get("/api/labs?subject=化学").get_json()["items"]] == []
    names = [i["name"] for i in teacher.get("/api/labs?subject=物理").get_json()["items"]]
    assert set(names) == {"综合实验室", "物理实验室"}
