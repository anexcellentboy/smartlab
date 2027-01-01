"""账号批量增删契约。

要守住的三件事：
  1. 批量新建逐行返回成败，重复用户名不能拖垮整批；
  2. 「删除」是软删除：账号立刻不能登录，但历史实验/事件/复盘都还在；
  3. 教师只能删自己班的学生，管理员不能删自己、必须留一个启用的管理员。
"""
from __future__ import annotations

from conftest import login


def _new_client(app, username, password):
    c = app.test_client()
    login(c, username, password)
    return c


def test_admin_batch_create_uses_default_password(admin, app):
    r = admin.post("/api/admin/users/batch", json={
        "role": "student",
        "default_password": "pass12345",
        "users": [
            {"username": "b01", "display_name": "甲"},
            {"username": "b02"},                 # 没填姓名 → 用用户名
            {"username": "b01"},                 # 批内重名 → 单独失败
        ],
    })
    assert r.status_code == 201, r.get_json()
    data = r.get_json()
    assert data["created"] == 2
    assert [u["username"] for u in data["items"]] == ["b01", "b02"]
    assert data["failed"] == [{"username": "b01", "reason": "用户名已存在"}]

    c = app.test_client()
    login(c, "b01", "pass12345")             # 统一初始密码真的能登进来
    assert c.get("/api/auth/me").status_code == 200


def test_admin_batch_create_rejects_short_password(admin):
    r = admin.post("/api/admin/users/batch", json={
        "role": "teacher", "default_password": "123",
        "users": [{"username": "t_bad"}],
    })
    assert r.status_code == 201
    data = r.get_json()
    assert data["created"] == 0
    assert "至少 8 位" in data["failed"][0]["reason"]


def test_admin_batch_delete_is_soft_and_guards_self(admin, app):
    created = admin.post("/api/admin/users/batch", json={
        "role": "teacher", "default_password": "pass12345",
        "users": [{"username": "t_del1"}, {"username": "t_del2"}],
    }).get_json()
    ids = [u["id"] for u in created["items"]]
    me = admin.get("/api/auth/me").get_json()["user"]

    out = admin.post("/api/admin/users/batch-delete",
                     json={"ids": ids + [me["id"], 99999]}).get_json()
    assert out["disabled_count"] == 2
    reasons = {s["reason"] for s in out["skipped"]}
    assert reasons == {"不能删除自己的账号", "账号不存在"}

    # 软删除：登录被拒，但账号仍在库里（管理员列表可见）
    c = app.test_client()
    r = c.post("/api/auth/login", json={"username": "t_del1", "password": "pass12345"})
    assert r.status_code == 403
    listed = admin.get("/api/admin/users?role=teacher&q=t_del1").get_json()["items"]
    assert listed and listed[0]["active"] is False

    # 幂等：再删一次不报错
    again = admin.post("/api/admin/users/batch-delete", json={"ids": ids}).get_json()
    assert again["skipped"] == []


def test_admin_cannot_delete_last_active_admin(admin, app):
    created = admin.post("/api/admin/users", json={
        "username": "a2", "password": "pass12345", "role": "admin"}).get_json()["user"]
    out = admin.post("/api/admin/users/batch-delete", json={"ids": [created["id"]]}).get_json()
    assert out["disabled_count"] == 1

    # 现在只剩 admin 一个启用管理员，删它必须被拒（自己那条先命中「不能删自己」）
    me = admin.get("/api/auth/me").get_json()["user"]
    out = admin.delete(f"/api/admin/users/{me['id']}")
    assert out.status_code == 409


def test_teacher_batch_delete_only_own_students(teacher, admin, app):
    admin.post("/api/admin/users", json={
        "username": "teacher09", "password": "pass12345", "role": "teacher"})
    other = _new_client(app, "teacher09", "pass12345")

    mine = teacher.post("/api/teacher/students/batch", json={"students": [
        {"username": "s_a", "password": "pass123", "display_name": "甲"},
        {"username": "s_b", "password": "pass123"},
    ]}).get_json()
    assert mine["created"] == 2                 # 返回条数，不是数组
    foreign = other.post("/api/teacher/students", json={
        "username": "s_x", "password": "pass123"}).get_json()["student"]

    ids = [u["id"] for u in mine["items"]] + [foreign["id"]]
    out = teacher.post("/api/teacher/students/batch-delete", json={"ids": ids}).get_json()
    assert out["disabled_count"] == 2
    assert [s["reason"] for s in out["skipped"]] == ["不在你的班级中"]
    # 别的老师的学生不受影响
    assert other.get("/api/teacher/students").get_json()["total"] == 1

    # 单条删除接口同样受「只限本班」约束
    assert teacher.delete(f"/api/teacher/students/{foreign['id']}").status_code == 409


def test_teacher_cannot_delete_staff_accounts(teacher, admin, app):
    admin_user = admin.get("/api/auth/me").get_json()["user"]
    out = teacher.post("/api/teacher/students/batch-delete",
                       json={"ids": [admin_user["id"]]}).get_json()
    assert out["disabled_count"] == 0
    assert out["skipped"][0]["reason"] == "不在你的班级中"
