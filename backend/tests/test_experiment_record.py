"""实验档案与实验数据记录表的契约。

要守住的事：
  1. 记录表是实验的一部分：教师建实验/编辑查验点时定义字段，字段可挂在查验点上；
  2. 学生的档案一课一份（重复保存是覆盖草稿，不会插出第二份），只能填模板里有的字段；
  3. 提交后锁定、教师批阅（打分/退回），退回后学生才能改；
  4. 实验结束（学生结束或教师下课）时草稿自动转「待批阅」，复盘里带上数据记录；
  5. AI 识别填写只返回建议值，不落库。
"""
from __future__ import annotations

from conftest import login

TEMPLATE = [
    {"id": "rf_temp", "label": "反应温度", "unit": "℃", "type": "number",
     "checkpoint_id": "cp_1", "ai_hint": "温度计读数", "required": True},
    {"id": "rf_phen", "label": "溶液颜色", "unit": "", "type": "text", "required": False},
]


def _experiment(teacher, template=TEMPLATE, **over):
    payload = {
        "title": "钠与水反应",
        "subject": "化学",
        "checkpoints": [{"id": "cp_1", "name": "取用钠块", "criteria": "用镊子取"}],
        "record_template": template,
    }
    payload.update(over)
    r = teacher.post("/api/teacher/experiments", json=payload)
    assert r.status_code == 201, r.get_json()
    return r.get_json()["experiment"]


def _open_session(teacher, student, exp_id):
    ses = teacher.post("/api/teacher/sessions", json={"experiment_id": exp_id}).get_json()["session"]
    student.post(f"/api/student/sessions/{ses['id']}/join", json={"passcode": ses["passcode"]})
    return ses


def test_template_is_saved_with_experiment(teacher):
    exp = _experiment(teacher)
    template = exp["record_template"]
    assert [f["label"] for f in template] == ["反应温度", "溶液颜色"]
    assert template[0]["checkpoint_id"] == "cp_1"
    assert template[0]["type"] == "number" and template[0]["unit"] == "℃"
    assert template[0]["required"] is True and template[1]["required"] is False

    # 编辑实验时同步维护记录表（空行被丢弃，缺 id 自动补号）
    r = teacher.put(f"/api/teacher/experiments/{exp['id']}", json={
        "record_template": [{"label": "  "}, {"label": "反应温度", "unit": "℃"},
                            {"label": "产物检验", "type": "select", "options": ["爆鸣声", "无变化"]}],
    })
    assert r.status_code == 200, r.get_json()
    fields = r.get_json()["experiment"]["record_template"]
    assert [f["label"] for f in fields] == ["反应温度", "产物检验"]
    assert all(f["id"].startswith("rf_") for f in fields)
    assert fields[1]["options"] == ["爆鸣声", "无变化"]


def test_student_builds_and_submits_record(teacher, student):
    exp = _experiment(teacher)
    sid = _open_session(teacher, student, exp["id"])["id"]

    got = student.get(f"/api/student/sessions/{sid}/record").get_json()
    assert got["has_template"] is True and got["record"] is None and got["editable"] is True

    # 第一次保存 = 建立档案
    r = student.post(f"/api/student/sessions/{sid}/record", json={
        "rows": [{"field_id": "rf_temp", "value": "38"}, {"field_id": "rf_unknown", "value": "x"}],
        "notes": "钠块熔成小球，浮在水面",
    })
    assert r.status_code == 200, r.get_json()
    rec = r.get_json()["record"]
    assert rec["status"] == "draft"
    values = {row["field_id"]: row["value"] for row in rec["rows"]}
    assert values["rf_temp"] == "38"
    assert "rf_unknown" not in values          # 模板外的字段被丢弃
    assert values["rf_phen"] == ""             # 模板里没填的字段会补空行

    # 反复保存不会插出第二份
    again = student.post(f"/api/student/sessions/{sid}/record",
                        json={"rows": [{"field_id": "rf_temp", "value": "41"}]}).get_json()
    assert again["record"]["id"] == rec["id"]
    assert {r["field_id"]: r["value"] for r in again["record"]["rows"]}["rf_temp"] == "41"

    # 必填项缺了不能提交
    r = student.post(f"/api/student/sessions/{sid}/record", json={"rows": []})
    assert r.status_code == 200
    bad = student.post(f"/api/student/sessions/{sid}/record/submit")
    assert bad.status_code == 400 and bad.get_json()["error"]["code"] == "VALIDATION"

    student.post(f"/api/student/sessions/{sid}/record",
                 json={"rows": [{"field_id": "rf_temp", "value": "41"}]})
    ok = student.post(f"/api/student/sessions/{sid}/record/submit")
    assert ok.status_code == 200, ok.get_json()
    assert ok.get_json()["record"]["status"] == "submitted"
    assert ok.get_json()["record"]["submitted_at"]

    # 已提交 -> 学生不能再改
    locked = student.post(f"/api/student/sessions/{sid}/record",
                          json={"rows": [{"field_id": "rf_temp", "value": "99"}]})
    assert locked.status_code == 409
    assert locked.get_json()["error"]["code"] == "RECORD_LOCKED"


def test_teacher_reviews_and_returns_record(teacher, student):
    exp = _experiment(teacher)
    sid = _open_session(teacher, student, exp["id"])["id"]
    student.post(f"/api/student/sessions/{sid}/record",
                 json={"rows": [{"field_id": "rf_temp", "value": "41"}], "notes": "有爆鸣声"})
    student.post(f"/api/student/sessions/{sid}/record/submit")

    roster = teacher.get(f"/api/teacher/sessions/{sid}/records").get_json()
    assert roster["summary"]["submitted"] == 1
    item = roster["items"][0]
    assert item["status"] == "submitted" and item["status_text"] == "待批阅"
    assert item["filled"] == 1 and item["total"] == 2
    stid = item["student_id"]

    detail = teacher.get(f"/api/teacher/sessions/{sid}/records/{stid}").get_json()
    assert detail["record"]["notes"] == "有爆鸣声"

    r = teacher.post(f"/api/teacher/sessions/{sid}/records/{stid}/review",
                     json={"score": 92, "comment": "数值记录准确，现象描述到位", "action": "approve"})
    assert r.status_code == 200, r.get_json()
    reviewed = r.get_json()["record"]
    assert reviewed["status"] == "reviewed" and reviewed["score"] == 92
    assert reviewed["comment"].startswith("数值记录准确")

    # 学生端复盘接口能看到批阅结果
    stu = student.get(f"/api/student/sessions/{sid}/review").get_json()
    assert stu["record"]["score"] == 92 and stu["record"]["status"] == "reviewed"

    # 分数越界要拦
    assert teacher.post(f"/api/teacher/sessions/{sid}/records/{stid}/review",
                        json={"score": 120}).status_code == 400

    # 退回后学生可以继续补填
    back = teacher.post(f"/api/teacher/sessions/{sid}/records/{stid}/review",
                        json={"comment": "补上温度单位换算", "action": "return"})
    assert back.status_code == 200
    assert back.get_json()["record"]["status"] == "returned"
    fixed = student.post(f"/api/student/sessions/{sid}/record",
                         json={"rows": [{"field_id": "rf_temp", "value": "314.15"}]})
    assert fixed.status_code == 200
    assert fixed.get_json()["record"]["status"] == "returned"   # 保存不改变状态，等学生再提交


def test_cannot_review_draft(teacher, student):
    exp = _experiment(teacher)
    sid = _open_session(teacher, student, exp["id"])["id"]
    student.post(f"/api/student/sessions/{sid}/record",
                 json={"rows": [{"field_id": "rf_temp", "value": "41"}]})
    board = teacher.get(f"/api/teacher/sessions/{sid}/board").get_json()
    stid = board["students"][0]["student_id"]
    r = teacher.post(f"/api/teacher/sessions/{sid}/records/{stid}/review", json={"score": 80})
    assert r.status_code == 409
    assert r.get_json()["error"]["code"] == "RECORD_NOT_SUBMITTED"


def test_ai_fill_returns_suggestions_without_saving(teacher, student):
    exp = _experiment(teacher)
    sid = _open_session(teacher, student, exp["id"])["id"]
    r = student.post(f"/api/student/sessions/{sid}/record/ai-fill",
                     json={"image": "ZmFrZQ=="})       # conftest 固定 INFER_MODE=mock
    assert r.status_code == 200, r.get_json()
    values = {v["field_id"]: v["value"] for v in r.get_json()["values"]}
    assert set(values) == {"rf_temp", "rf_phen"} and values["rf_temp"]

    # 只给建议，不落库
    assert student.get(f"/api/student/sessions/{sid}/record").get_json()["record"] is None

    # 没画面不能识别
    assert student.post(f"/api/student/sessions/{sid}/record/ai-fill",
                        json={}).status_code == 400


def test_seal_drafts_on_session_end_and_review_block(teacher, student):
    exp = _experiment(teacher)
    sid = _open_session(teacher, student, exp["id"])["id"]
    student.post(f"/api/student/sessions/{sid}/record",
                 json={"rows": [{"field_id": "rf_temp", "value": "41"}]})

    # 老师下课：学生已经回不去控制台，草稿自动封存成「待批阅」
    assert teacher.post(f"/api/teacher/sessions/{sid}/end").status_code == 200
    roster = teacher.get(f"/api/teacher/sessions/{sid}/records").get_json()
    assert roster["items"][0]["status"] == "submitted"

    # 复盘正文里带「实验数据记录」一节
    from server.models import Session, User
    from server.services_records import review_block
    s = Session.get_by_id(sid)
    st = User.get(User.username == "student01")
    md, lessons = review_block(s, st)
    assert "## 实验数据记录" in md and "反应温度" in md and "41" in md
    assert lessons == []            # 数据齐全且已提交，不产生额外教训


def test_record_isolation_between_students(teacher, student, app):
    exp = _experiment(teacher)
    sid = _open_session(teacher, student, exp["id"])["id"]
    student.post(f"/api/student/sessions/{sid}/record",
                 json={"rows": [{"field_id": "rf_temp", "value": "41"}]})

    teacher.post("/api/teacher/students", json={"username": "stu_rec2", "password": "pass1234",
                                               "display_name": "赵六"})
    other = app.test_client()
    login(other, "stu_rec2", "pass1234")
    other.post(f"/api/student/sessions/{sid}/join", json={"passcode": ""})
    assert other.get(f"/api/student/sessions/{sid}/record").get_json()["record"] is None

    # 没加入这节课的学生看不到别人档案（教师接口按学号取，学生接口只认自己）
    stranger = app.test_client()
    login(stranger, "stu_rec2", "pass1234")
    assert stranger.get("/api/student/sessions/9999/record").status_code == 403
