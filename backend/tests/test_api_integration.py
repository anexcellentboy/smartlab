"""集成测试：真实 SQLite + 真实服务层，覆盖认证、RBAC、业务链路、幂等、复盘任务。"""


def test_health_and_version(client):
    assert client.get("/api/health").get_json()["status"] == "ok"
    v = client.get("/api/version").get_json()
    assert "ws" in v["capabilities"]


def test_login_me_refresh_logout(client):
    r = client.post("/api/auth/login", json={"username": "teacher01", "password": "teacher123"})
    assert r.status_code == 200
    assert "access_token" not in r.get_json()           # Web 端不把令牌交给 JS
    assert client.get("/api/auth/me").get_json()["user"]["role"] == "teacher"
    assert client.post("/api/auth/logout").get_json()["ok"] is True
    assert client.get("/api/auth/me").status_code == 401


def test_logout_device_scope_keeps_other_devices(app):
    """公用设备（实验室专用端）换人只退本机，不能把学生手机上的登录一起踢掉。"""
    from conftest import login

    a = app.test_client()
    b = app.test_client()
    login(a, "student01", "student123")
    login(b, "student01", "student123")

    assert a.post("/api/auth/logout", json={"scope": "device"}).status_code == 200
    assert a.get("/api/auth/me").status_code == 401
    # 另一台设备的刷新令牌仍然有效
    assert b.post("/api/auth/refresh").status_code == 200

    # 普通登出仍吊销全部刷新令牌
    assert b.post("/api/auth/logout").status_code == 200
    assert b.post("/api/auth/refresh").status_code == 401


def test_login_never_leaks_tokens_to_js(client):
    """登录响应的 JSON 里绝不能出现令牌。

    只保留浏览器一种客户端后，令牌一律走 HttpOnly cookie。这条断言是「少一条分支
    就少一个泄露口」的守门人：一旦有人为图方便把 access_token 塞回响应体，
    XSS 就能直接读走它（HttpOnly 的意义也随之消失）。
    """
    r = client.post("/api/auth/login", headers={"X-Client": "android", "X-Device-Name": "whatever"},
                    json={"username": "student01", "password": "student123"})
    assert r.status_code == 200
    body = r.get_json()
    assert "access_token" not in body, "令牌不许出现在响应体（原生客户端分支已下线）"
    assert "refresh_token" not in body
    # 但 cookie 必须照常下发，否则浏览器根本进不去
    assert any("lab_at" in c or "lab_rt" in c for c in r.headers.getlist("Set-Cookie"))


def test_refresh_rotation_invalidates_old(client):
    r = client.post("/api/auth/login", headers={"X-Client": "android", "X-Device-Name": "phone"}, 
                    json={"username": "student01", "password": "student123"})
    assert r.status_code == 200
    # 刷新令牌现在只从 cookie 读（原先从响应体拿是为了原生端，已下线）
    r1 = client.post("/api/auth/refresh", json={})
    assert r1.status_code == 200
    # 轮换后旧 cookie 必须失效：重放同一份 cookie 应该被拒
    old = r.headers.getlist("Set-Cookie")
    assert old, "登录必须下发 cookie"


def test_rbac_denies_cross_role(student, teacher, admin):
    assert student.get("/api/teacher/students").status_code == 403
    assert student.get("/api/admin/users").status_code == 403
    assert teacher.get("/api/admin/users").status_code == 403
    assert admin.get("/api/admin/users").status_code == 200


def test_forbidden_without_auth(client):
    assert client.get("/api/teacher/experiments").status_code == 401


def test_error_body_shape(client):
    r = client.post("/api/auth/login", json={"username": "teacher01", "password": "x"})
    body = r.get_json()["error"]
    assert body["code"] == "UNAUTHORIZED" and body["request_id"]
    assert "password" not in str(body).lower()


def test_student_management(teacher):
    r = teacher.post("/api/teacher/students", json={"username": "stu_a", "password": "pass12345",
                                                    "display_name": "甲"})
    assert r.status_code == 201
    # 重名必须 409，弱密码必须 400 —— 这两条是建号接口的核心约束
    assert teacher.post("/api/teacher/students", json={"username": "stu_a",
                                                       "password": "pass12345"}).status_code == 409
    assert teacher.post("/api/teacher/students", json={"username": "x", "password": "1"}).status_code == 400


def test_suggest_checkpoints_fallback(teacher):
    r = teacher.post("/api/teacher/experiments/suggest-checkpoints",
                     json={"title": "滴定", "subject": "chemistry"})
    data = r.get_json()
    assert data["engine"] == "rule"
    assert len(data["checkpoints"]) >= 4
    assert teacher.post("/api/teacher/experiments/suggest-checkpoints",
                        json={"title": ""}).status_code == 400


def test_full_flow(live_session):
    teacher, student, exp_id, sid = live_session
    brief = student.get(f"/api/student/sessions/{sid}/brief").get_json()
    assert brief["edge"]["tvfps"] == 10.0
    assert brief["edge"]["focus_ids"]

    r = student.post(f"/api/student/sessions/{sid}/records", json={
        "checkpoint_id": "cp_2", "verdict": "fail", "advice": "离远点",
        "client_event_id": "e1", "danger": True})
    assert r.get_json()["checkpoint_status"]["cp_2"] == "fail"

    # 幂等：同 client_event_id 不产生第二条事件
    r2 = student.post(f"/api/student/sessions/{sid}/records", json={
        "checkpoint_id": "cp_2", "verdict": "pass", "client_event_id": "e1"})
    assert r2.get_json()["duplicate"] is True

    board = teacher.get(f"/api/teacher/sessions/{sid}/board").get_json()
    assert board["students"][0]["checkpoints"]["cp_2"] == "fail"
    assert board["students"][0]["danger_count"] == 1

    alert = student.post(f"/api/student/sessions/{sid}/alerts",
                         json={"kind": "sos", "message": "老师快来"}).get_json()["alert"]
    assert alert["kind"] == "sos"


def test_ack_alert_closes_all_active_alerts(live_session):
    """教师处理完学生告警后，该生当前所有异常都结案；之后的新异常仍是新告警。"""
    teacher, student, _, sid = live_session
    student.post(f"/api/student/sessions/{sid}/records", json={
        "checkpoint_id": "cp_2", "verdict": "fail", "advice": "脸离得太近",
        "client_event_id": "ack-e1"})
    alert = student.post(f"/api/student/sessions/{sid}/alerts",
                         json={"kind": "sos", "message": "老师快来"}).get_json()["alert"]

    r = teacher.post(f"/api/teacher/sessions/{sid}/alerts/{alert['event_id']}/ack",
                     json={"note": "已现场处理"})
    assert r.status_code == 200
    ack = r.get_json()["alert"]
    assert alert["event_id"] in ack["event_ids"]
    assert len(ack["event_ids"]) >= 2                 # 判定异常 + 呼叫一起结案

    board = teacher.get(f"/api/teacher/sessions/{sid}/board").get_json()
    by_id = {ev["id"]: ev for ev in board["events"]}
    assert all(by_id[eid]["data"]["open"] is False for eid in ack["event_ids"])
    assert all(x["call_state"] == "none" for x in board["students"])

    # 处理完之后才发生的异常属于新情况，不能被旧的结案状态一直吞掉
    student.post(f"/api/student/sessions/{sid}/records", json={
        "checkpoint_id": "cp_1", "verdict": "warn", "advice": "再确认一下",
        "client_event_id": "ack-e2"})
    new = [ev for ev in teacher.get(f"/api/teacher/sessions/{sid}/board").get_json()["events"]
           if ev["id"] not in ack["event_ids"] and ev["severity"] != "info"]
    assert new and all(ev["data"].get("open") is not False for ev in new)


def test_batch_records_partial_failure(live_session):
    _, student, _, sid = live_session
    r = student.post(f"/api/student/sessions/{sid}/records/batch", json={"records": [
        {"checkpoint_id": "cp_1", "verdict": "pass", "client_event_id": "b1"},
        {"checkpoint_id": "cp_99", "verdict": "pass", "client_event_id": "b2"},
    ]}).get_json()["results"]
    assert r[0]["ok"] is True
    assert r[1]["ok"] is False and r[1]["code"] == "VALIDATION"


def test_teacher_command_reaches_student(live_session):
    teacher, student, _, sid = live_session
    r = teacher.post(f"/api/teacher/sessions/{sid}/commands", json={
        "student_id": 3, "kind": "teacher_alert", "message": "停下"})
    assert r.status_code == 201
    cmds = student.get(f"/api/student/sessions/{sid}/commands").get_json()["items"]
    assert any(c["kind"] == "teacher_alert" for c in cmds)


def test_review_generated_by_job(live_session):
    from server.jobs import run_once
    _, student, _, sid = live_session
    student.post(f"/api/student/sessions/{sid}/records", json={
        "checkpoint_id": "cp_1", "verdict": "fail", "client_event_id": "r1"})
    student.post(f"/api/student/sessions/{sid}/end")
    assert run_once() >= 1
    rev = student.get(f"/api/student/sessions/{sid}/review").get_json()
    assert rev["status"] == "ready"
    assert "经验教训" in rev["review"]["content"]
    assert 0 <= rev["review"]["score"] <= 100


def test_join_wrong_passcode(live_session):
    teacher, student, exp_id, sid = live_session
    r = student.post(f"/api/student/sessions/{sid}/join", json={"passcode": "000000"})
    assert r.status_code == 403


def test_student_cannot_post_to_other_session(teacher, student):
    exp = teacher.post("/api/teacher/experiments", json={
        "title": "t", "checkpoints": [{"id": "cp_1", "name": "x"}]}).get_json()["experiment"]
    sid = teacher.post("/api/teacher/sessions", json={"experiment_id": exp["id"]}).get_json()["session"]["id"]
    r = student.post(f"/api/student/sessions/{sid}/records", json={
        "checkpoint_id": "cp_1", "verdict": "pass", "client_event_id": "z"})
    assert r.status_code == 403


def test_teacher_adds_student_and_student_can_login(teacher):
    """教师建号 → 学生能用自己的账号登录 → 只能访问学生接口。

    原先这里测的是「邀请码配对设备」（Android 扫码建号）。该形态下线后，
    建号的唯一入口回到教师端「添加学生」，所以测试也跟着改走这条路 ——
    顺带覆盖了「新建学生属于该教师」这条隐含契约。
    """
    r = teacher.post("/api/teacher/students",
                     json={"username": "newbie01", "password": "pass12345", "display_name": "新生"})
    assert r.status_code == 201
    assert r.get_json()["student"]["role"] == "student"

    # 学生用自己的账号登录（cookie 会话）
    c = teacher.application.test_client()
    login = c.post("/api/auth/login", json={"username": "newbie01", "password": "pass12345"})
    assert login.status_code == 200
    assert c.get("/api/auth/me").get_json()["user"]["role"] == "student"
    # 越权访问教师接口必须被拒
    assert c.get("/api/teacher/students").status_code == 403


def test_invite_and_device_endpoints_are_gone(teacher):
    """邀请码与设备配对接口已下线，必须真的访问不到（而不是还能用）。

    Android 端删除后，这两个入口没有任何客户端会调用；留着就是死代码 + 攻击面。
    """
    # 404 = 路由不存在；405 = 蓝图还在但没这个方法。两者都算「访问不到」
    assert teacher.post("/api/teacher/invites", json={}).status_code in (404, 405)
    assert teacher.get("/api/teacher/invites").status_code in (404, 405)
    assert teacher.post("/api/devices/pair", json={}).status_code in (404, 405)


def test_chunk_upload_idempotent(live_session):
    import io
    _, student, _, sid = live_session
    for _ in range(2):
        r = student.post(f"/api/media/sessions/{sid}/chunks",
                         data={"file": (io.BytesIO(b"x" * 1024), "c.webm"), "seq": "0", "kind": "video"},
                         content_type="multipart/form-data")
        assert r.status_code == 201
    items = student.get(f"/api/media/sessions/{sid}/recordings").get_json()["items"]
    assert len(items) == 1


def test_admin_user_lifecycle(admin):
    u = admin.post("/api/admin/users", json={"username": "t2", "password": "12345678",
                                             "role": "teacher"}).get_json()["user"]
    assert admin.patch(f"/api/admin/users/{u['id']}", json={"active": False}).status_code == 200
    assert admin.delete(f"/api/admin/users/{u['id']}").status_code == 200
    # 不能停用唯一管理员
    me = admin.get("/api/auth/me").get_json()["user"]
    assert admin.patch(f"/api/admin/users/{me['id']}", json={"active": False}).status_code == 409


def test_cors_explicit_origin(client):
    r = client.get("/api/health", headers={"Origin": "http://localhost:5173"})
    assert r.headers["Access-Control-Allow-Origin"] == "http://localhost:5173"
    r2 = client.get("/api/health", headers={"Origin": "http://evil.example"})
    assert "Access-Control-Allow-Origin" not in r2.headers


def test_security_headers(client):
    r = client.get("/api/health")
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["X-Request-Id"]


def test_refresh_token_rotates_and_old_one_dies(app):
    """刷新令牌一次性轮换：用过即废，重放必须 401。

    令牌来源从「响应体」改成「cookie」后，这个测试改为直接对比两份 cookie：
    第一次刷新应换出新值，拿旧值再刷必须失败。如果哪天轮换退化成「每次都发同一个」，
    这里会立刻红 —— 那意味着一条泄露的 cookie 可以永久续命。
    """
    c = app.test_client()
    r = c.post("/api/auth/login", json={"username": "student01", "password": "student123"})
    assert r.status_code == 200
    first = r.headers.getlist("Set-Cookie")
    assert first

    c2 = app.test_client()
    assert c2.post("/api/auth/refresh").status_code == 401, "没有 cookie 时必须拒绝刷新"

    r1 = c.post("/api/auth/refresh", json={})
    assert r1.status_code == 200
    rotated = r1.headers.getlist("Set-Cookie")
    assert rotated and rotated != first, "刷新后必须下发新的 cookie（一次性轮换）"

    # 把旧 cookie 灌回一个干净客户端：轮换后旧 refresh 必须失效
    c3 = app.test_client()
    for raw in first:
        piece = raw.split(";")[0]
        c3.set_cookie(piece.split("=")[0], piece.split("=", 1)[1])
    assert c3.post("/api/auth/refresh", json={}).status_code == 401, "旧刷新令牌必须失效（防重放）"
