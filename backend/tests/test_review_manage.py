"""复盘管理的契约：名册、批量补生成、重新生成、导出。

要守住的三件事：
  1. 没产生事件的学生也必须出现在名册里（旧页面只从事件流推断名单，会漏人）
  2. 手动「重新生成」要绕过 Job 的唯一键，否则点一次没反应、再点还是没反应
  3. 导出的 CSV 带 BOM，Excel 直接打开不乱码
"""
from __future__ import annotations

from conftest import login


def test_roster_lists_enrolled_students_without_events(live_session):
    teacher, _, _, sid = live_session
    body = teacher.get(f"/api/teacher/sessions/{sid}/reviews").get_json()
    assert body["summary"]["students"] == 1
    assert body["summary"]["ready"] == 0
    assert body["summary"]["missing"] == 1
    assert body["summary"]["avg_score"] is None
    assert [i["review_status"] for i in body["items"]] == ["missing"]


def test_batch_generate_then_ready_and_export(live_session):
    from server.jobs import run_once

    teacher, _, _, sid = live_session
    queued = teacher.post(f"/api/teacher/sessions/{sid}/reviews/generate", json={}).get_json()
    assert queued["queued"] == 1
    assert queued["skipped"] == 0

    generating = teacher.get(f"/api/teacher/sessions/{sid}/reviews").get_json()
    assert generating["items"][0]["review_status"] == "generating"

    assert run_once() >= 1
    ready = teacher.get(f"/api/teacher/sessions/{sid}/reviews?status=ready").get_json()
    assert len(ready["items"]) == 1
    assert 0 <= ready["items"][0]["score"] <= 100
    assert ready["items"][0]["review_at"]

    # 再点一次批量生成：已有复盘的学生应被跳过，不重复计分
    again = teacher.post(f"/api/teacher/sessions/{sid}/reviews/generate", json={}).get_json()
    assert again == {"queued": 0, "skipped": 1, "total": 1}

    csv_r = teacher.get(f"/api/teacher/sessions/{sid}/reviews.csv")
    assert csv_r.status_code == 200
    text = csv_r.data.decode("utf-8-sig")
    assert "经验教训" in text and "student01" in text


def test_regenerate_requeues_same_student(live_session):
    from server.jobs import run_once

    teacher, _, _, sid = live_session
    teacher.post(f"/api/teacher/sessions/{sid}/reviews/generate", json={})
    run_once()
    sid_student = teacher.get(f"/api/teacher/sessions/{sid}/reviews").get_json()["items"][0]
    assert sid_student["review_status"] == "ready"

    r = teacher.post(f"/api/teacher/reviews/{sid}/{sid_student['student_id']}/regenerate")
    assert r.status_code == 200
    assert r.get_json()["status"] == "queued"

    after = teacher.get(f"/api/teacher/sessions/{sid}/reviews").get_json()
    assert after["items"][0]["review_status"] == "generating"

    assert run_once() >= 1
    final = teacher.get(f"/api/teacher/sessions/{sid}/reviews").get_json()
    assert final["items"][0]["review_status"] == "ready"


def test_student_cannot_read_teacher_roster(live_session):
    _, student, _, sid = live_session
    assert student.get(f"/api/teacher/sessions/{sid}/reviews").status_code == 403
    assert student.post(f"/api/teacher/sessions/{sid}/reviews/generate", json={}).status_code == 403
    assert student.delete(f"/api/teacher/reviews/{sid}/3").status_code == 403


def test_delete_single_review_keeps_notes_and_can_regenerate(live_session):
    from server import services as svc
    from server.jobs import run_once

    teacher, _, _, sid = live_session
    teacher.post(f"/api/teacher/sessions/{sid}/reviews/generate", json={})
    run_once()
    stid = teacher.get(f"/api/teacher/sessions/{sid}/reviews").get_json()["items"][0]["student_id"]
    teacher.post(f"/api/teacher/reviews/{sid}/{stid}/notes", json={"content": "下次戴护目镜"})

    r = teacher.delete(f"/api/teacher/reviews/{sid}/{stid}")
    assert r.status_code == 200
    assert r.get_json()["deleted"] is True

    roster = teacher.get(f"/api/teacher/sessions/{sid}/reviews").get_json()
    assert roster["items"][0]["review_status"] == "missing"
    assert roster["summary"]["missing"] == 1 and roster["summary"]["ready"] == 0
    # 删的是报告，不是教师的批注
    assert [n["content"] for n in svc.teacher_notes(sid, stid)] == ["下次戴护目镜"]

    again = teacher.post(f"/api/teacher/sessions/{sid}/reviews/generate", json={}).get_json()
    assert again["queued"] == 1
    run_once()
    assert teacher.get(f"/api/teacher/sessions/{sid}/reviews").get_json()["items"][0]["review_status"] == "ready"


def test_delete_is_idempotent_and_batch_counts(live_session):
    from server.jobs import run_once

    teacher, _, _, sid = live_session
    teacher.post(f"/api/teacher/sessions/{sid}/reviews/generate", json={})
    run_once()
    stid = teacher.get(f"/api/teacher/sessions/{sid}/reviews").get_json()["items"][0]["student_id"]

    first = teacher.post(f"/api/teacher/sessions/{sid}/reviews/delete", json={"student_ids": [stid]}).get_json()
    assert first == {"deleted": 1, "skipped": 0, "total": 1}

    second = teacher.post(f"/api/teacher/sessions/{sid}/reviews/delete", json={"student_ids": [stid]}).get_json()
    assert second == {"deleted": 0, "skipped": 1, "total": 1}

    assert teacher.delete(f"/api/teacher/reviews/{sid}/{stid}").get_json()["deleted"] is False
    # 空列表要报参数错误，不能默认成「删全班」
    assert teacher.post(f"/api/teacher/sessions/{sid}/reviews/delete", json={"student_ids": []}).status_code == 400


def test_delete_cancels_pending_generation(live_session):
    from server import job_tasks
    from server.jobs import run_once

    teacher, _, _, sid = live_session
    teacher.post(f"/api/teacher/sessions/{sid}/reviews/generate", json={})
    stid = teacher.get(f"/api/teacher/sessions/{sid}/reviews").get_json()["items"][0]["student_id"]

    teacher.delete(f"/api/teacher/reviews/{sid}/{stid}")
    assert run_once() == 0, "任务行应已撤销，队列里不该还有东西可跑"

    # 即使任务已经在跑，落库前复查不到 running 状态也不能写回
    job_tasks.generate_review({"session_id": sid, "student_id": stid})
    roster = teacher.get(f"/api/teacher/sessions/{sid}/reviews").get_json()
    assert roster["items"][0]["review_status"] == "missing"


def test_delete_historical_session(live_session):
    """进行中的课不能删；结束后可删，且删后查不到时间线。"""
    teacher, _, _, sid = live_session

    assert teacher.delete(f"/api/teacher/sessions/{sid}").status_code == 409

    assert teacher.post(f"/api/teacher/sessions/{sid}/end").status_code == 200
    r = teacher.delete(f"/api/teacher/sessions/{sid}")
    assert r.status_code == 200 and r.get_json()["deleted"] is True

    ids = [s["id"] for s in teacher.get("/api/teacher/sessions").get_json()["items"]]
    assert sid not in ids
    assert teacher.get(f"/api/teacher/sessions/{sid}/timeline").status_code == 404


def test_only_owner_or_admin_can_delete_session(live_session, admin, app):
    """非本人的历史课不可删（404）；管理员可删任意。"""
    teacher, _, _, sid = live_session
    teacher.post(f"/api/teacher/sessions/{sid}/end")

    admin.post("/api/admin/users", json={"username": "teacher06", "password": "pass1234",
                                         "role": "teacher", "display_name": "孙老师"})
    other = app.test_client()
    login(other, "teacher06", "pass1234")

    assert other.delete(f"/api/teacher/sessions/{sid}").status_code == 404
    assert admin.delete(f"/api/teacher/sessions/{sid}").status_code == 200
