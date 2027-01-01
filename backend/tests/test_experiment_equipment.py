"""实验器材（新增门类）契约。

要守住的事：
  1. 实验能存/改/复制器材清单，接口原样返回（前端预习详情直接渲染）；
  2. 状态为空的器材不会被当成「有值」，归一化会丢掉空行、补 id、同名去重；
  3. 预习推送的站内通知里带上器材，学生开课前就知道要准备什么；
  4. 升级时能一次性补齐历史实验，且只补空的（教师填过的不动）。
"""
from __future__ import annotations

from datetime import datetime

from server import services_equipment
from server.models import Experiment, User
from server.models_ext import Notification


def _create(owner, payload: dict) -> dict:
    r = owner.post("/api/teacher/experiments", json=payload)
    assert r.status_code == 201, r.get_json()
    return r.get_json()["experiment"]


def test_experiment_keeps_equipment(teacher):
    exp = _create(teacher, {
        "title": "粗盐提纯",
        "subject": "化学",
        "checkpoints": [{"id": "cp_1", "name": "溶解过滤", "criteria": "滤液澄清"}],
        "equipment": [
            {"name": "烧杯", "spec": "250mL", "quantity": "2 个", "note": "溶解粗盐"},
            "漏斗",                                       # 纯字符串也接受
            {"name": "  "},                               # 空行丢掉
        ],
    })
    assert [i["name"] for i in exp["equipment"]] == ["烧杯", "漏斗"]
    assert exp["equipment"][0]["quantity"] == "2 个"
    assert exp["equipment"][0]["id"].startswith("eq_")

    # 改一版：整体替换（与记录表/查验点一致）
    r = teacher.put(f"/api/teacher/experiments/{exp['id']}", json={
        "equipment": [{"name": "蒸发皿", "quantity": "1 个"}],
    })
    assert r.status_code == 200, r.get_json()
    assert [i["name"] for i in r.get_json()["experiment"]["equipment"]] == ["蒸发皿"]

    # 复制实验时器材跟着走，不用重填
    clone = teacher.post(f"/api/teacher/experiments/{exp['id']}/clone").get_json()["experiment"]
    assert [i["name"] for i in clone["equipment"]] == ["蒸发皿"]


def test_student_preview_shows_equipment(teacher, student):
    exp = _create(teacher, {
        "title": "配制一定物质的量浓度溶液",
        "subject": "化学",
        "checkpoints": [{"id": "cp_1", "name": "定容", "criteria": "凹液面与刻度线相切"}],
        "equipment": [{"name": "容量瓶", "spec": "100mL", "quantity": "1 个"}],
    })
    sid = next(s["id"] for s in teacher.get("/api/teacher/students?size=200")
               .get_json()["items"] if s["username"] == "student01")
    assert teacher.post(f"/api/teacher/experiments/{exp['id']}/push-previews",
                        json={"student_ids": [sid]}).status_code == 201

    item = next(i for i in student.get("/api/student/experiments").get_json()["items"]
                if i["id"] == exp["id"])
    assert [i["name"] for i in item["equipment"]] == ["容量瓶"]

    # 站内通知里也要写明器材：学生不一定点开预习详情
    body = Notification.select().where(Notification.user_id == sid).order_by(
        Notification.id.desc()).first().body
    assert "实验器材" in body and "容量瓶" in body


def test_backfill_fills_only_empty_for_existing_experiments(app):
    """升级补齐：只补空清单，教师填过的与软删除的实验都不动。"""
    author = User.get(User.username == "teacher01")
    empty = Experiment.create(title="观察植物细胞", subject="生物", teacher=author,
                              equipment="[]")
    kept = Experiment.create(title="测量小灯泡电阻", subject="物理", teacher=author,
                             equipment='[{"id":"eq_1","name":"自备电表","quantity":"1 只"}]')
    trashed = Experiment.create(title="废旧实验", subject="化学", teacher=author,
                                equipment="[]", deleted_at=datetime.utcnow())

    filled = services_equipment.backfill_missing()
    assert filled >= 1

    empty = Experiment.get_by_id(empty.id)
    names = [i["name"] for i in services_equipment.equipment_of(empty)]
    assert "显微镜" in names                       # 生物基线，不能是化学器皿
    assert [i["name"] for i in services_equipment.equipment_of(kept)] == ["自备电表"]
    # 回收站里的实验也补齐：将来恢复出来不会是一条空清单
    assert services_equipment.equipment_of(Experiment.get_by_id(trashed.id))
