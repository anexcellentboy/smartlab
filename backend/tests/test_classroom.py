"""教室专用端（班级大屏）契约。

要守住的三件事：
  1. 登录前可用：班级大屏没有账号，`/api/classroom/*` 不许要求登录
  2. 本班任务 = 本班老师的实验 + 已推送给本班学生的实验，预习详情一并下发
     （学生打开预习能看到什么，大屏就能看到什么）
  3. 按年级 + 班级隔离，且不下发学生姓名与课堂口令 —— 大屏挂在教室里，谁都能看
"""
from __future__ import annotations

GRADE = "高一"
CLASS_NAME = "3班"


def _move_student(teacher, username: str = "student01",
                  grade: str = GRADE, class_name: str = CLASS_NAME) -> int:
    """把学生划到某个年级/班级：两者都是账号上的字符串，没有独立的班级表。"""
    items = teacher.get("/api/teacher/students?size=200").get_json()["items"]
    sid = [s for s in items if s["username"] == username][0]["id"]
    r = teacher.patch(f"/api/teacher/students/{sid}",
                      json={"grade": grade, "class_name": class_name})
    assert r.status_code == 200, r.get_json()
    return sid


def _experiment(owner, title: str = "配制一定浓度的溶液") -> dict:
    r = owner.post("/api/teacher/experiments", json={
        "title": title,
        "subject": "化学",
        "description": "用容量瓶配制 0.1 mol/L 的氯化钠溶液。",
        "procedure": "1. 计算 2. 称量 3. 溶解 4. 转移 5. 定容",
        "checkpoints": [
            {"id": "cp_1", "name": "容量瓶检漏", "criteria": "加水倒置不漏"},
            {"id": "cp_2", "name": "定容读数", "criteria": "凹液面与刻度线相切"},
        ],
        "danger_rules": [{"name": "直接加热容量瓶", "severity": "critical", "desc": "会炸裂"}],
    })
    assert r.status_code == 201, r.get_json()
    return r.get_json()["experiment"]


def _tasks(screen, class_name: str = CLASS_NAME, grade: str = "") -> dict:
    q = {"class_name": class_name}
    if grade:
        q["grade"] = grade
    r = screen.get("/api/classroom/tasks", query_string=q)
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def test_classroom_is_usable_without_login(app, teacher):
    """班级大屏不需要账号：年级、班级列表与任务都能匿名拿到。"""
    screen = app.test_client()
    assert screen.get("/api/auth/me").status_code == 401

    _move_student(teacher)
    exp = _experiment(teacher)

    data = screen.get("/api/classroom/classes").get_json()
    assert {"grade": GRADE, "name": CLASS_NAME, "students": 1} in [
        {"grade": i["grade"], "name": i["name"], "students": i["students"]} for i in data["items"]
    ], data["items"]
    assert GRADE in data["grades"], "年级选择的数据来源"

    body = _tasks(screen, grade=GRADE)
    assert body["grade"] == GRADE and body["class_name"] == CLASS_NAME
    assert body["students"] == 1
    assert [i["experiment"]["id"] for i in body["items"]] == [exp["id"]]
    # 老师建好、还没推送预习：任务照样出现在大屏上，但没有推送信息
    assert body["items"][0]["preview"] is None


def test_classroom_scopes_same_class_name_by_grade(app, teacher):
    """不同年级可能有同名班级：选了年级就必须只统计、只下发那一个年级。"""
    screen = app.test_client()
    _move_student(teacher, "student01", grade="高一", class_name=CLASS_NAME)
    r = teacher.post("/api/teacher/students", json={
        "username": "stu_g2", "password": "pass1234", "display_name": "王五",
        "grade": "高二", "class_name": CLASS_NAME,
    })
    assert r.status_code == 201, r.get_json()

    data = screen.get("/api/classroom/classes").get_json()
    rows = {(i["grade"], i["name"]): i["students"] for i in data["items"]}
    assert rows[(GRADE, CLASS_NAME)] == 1 and rows[("高二", CLASS_NAME)] == 1
    assert {"高一", "高二"} <= set(data["grades"])

    g1 = _tasks(screen, grade="高一")
    g2 = _tasks(screen, grade="高二")
    assert (g1["grade"], g1["students"]) == ("高一", 1)
    assert (g2["grade"], g2["students"]) == ("高二", 1)
    # 不传年级 = 该班所有年级，人数合并
    both = _tasks(screen)
    assert both["grade"] == "" and both["students"] == 2


def test_classroom_task_carries_preview_detail(app, teacher):
    """推送预习后，大屏要能显示留言、时间与完整预习内容。"""
    screen = app.test_client()
    sid = _move_student(teacher)
    exp = _experiment(teacher)

    r = teacher.post(f"/api/teacher/experiments/{exp['id']}/push-previews",
                     json={"student_ids": [sid], "note": "课前先把前两步看一遍",
                           "location": "实验楼 305", "class_time": "2026-11-20T14:00"})
    assert r.status_code == 201, r.get_json()

    item = _tasks(screen, grade=GRADE)["items"][0]
    preview = item["preview"]
    assert preview["note"] == "课前先把前两步看一遍"
    assert preview["location"] == "实验楼 305"
    assert preview["class_time"] == "2026-11-20 14:00"
    assert preview["teacher_name"]
    assert preview["students"] == 1 and preview["read"] == 0
    # 预习详情（简介/步骤/查验点/红线）与学生在「我的实验」里看到的一致
    detail = item["experiment"]
    assert detail["description"] and detail["procedure"]
    assert len(detail["checkpoints"]) == 2
    assert detail["danger_rules"][0]["severity"] == "critical"


def test_classroom_is_scoped_to_one_class_and_hides_private_fields(app, teacher):
    """别的班拿不到任务；进行中的课出现，但不带口令与学生姓名。"""
    screen = app.test_client()
    _move_student(teacher)
    exp = _experiment(teacher)
    ses = teacher.post("/api/teacher/sessions", json={"experiment_id": exp["id"]}).get_json()["session"]

    body = _tasks(screen, grade=GRADE)
    assert body["live"] and body["live"][0]["id"] == ses["id"]
    assert body["items"][0]["live_session"]["id"] == ses["id"]
    assert "passcode" not in body["live"][0]

    raw = screen.get("/api/classroom/tasks",
                     query_string={"class_name": CLASS_NAME, "grade": GRADE}).get_data(as_text=True)
    assert "李明" not in raw, "大屏不下发学生姓名"
    assert ses["passcode"] not in raw, "大屏不下发课堂口令"

    other = _tasks(screen, class_name="别的班")
    assert other["items"] == [] and other["live"] == [] and other["students"] == 0


def test_grade_list_is_ordered_by_stage_and_number(app, teacher):
    """年级按「学段 + 序号」排：初一、初二、初三、高一、高二、高三。

    直接按字符串排会得到「初一、初三、初二」（三的码位比二小），
    只按序号排又会把高一（1）排到初二（2）前面。
    """
    names = ["高三", "初二", "高一", "初一", "初三", "高二"]
    for i, grade in enumerate(names):
        r = teacher.post("/api/teacher/students", json={
            "username": f"stu_order{i}", "password": "pass1234",
            "display_name": f"排序{i}", "grade": grade, "class_name": "1班"})
        assert r.status_code == 201, r.get_json()

    data = app.test_client().get("/api/classroom/classes").get_json()
    expected = ["初一", "初二", "初三", "高一", "高二", "高三"]
    assert [g for g in data["grades"] if g in names] == expected, data["grades"]
    # 班级列表按同样的顺序分组（这里 6 个年级都有同名的「1班」）
    assert [i["grade"] for i in data["items"] if i["grade"] in names] == expected, data["items"]


def test_classroom_requires_class_name(app):
    """不传班级就是 400：大屏必须先选班级，不能默默返回全校任务。"""
    r = app.test_client().get("/api/classroom/tasks")
    assert r.status_code == 400
    assert r.get_json()["error"]["code"] == "VALIDATION"
