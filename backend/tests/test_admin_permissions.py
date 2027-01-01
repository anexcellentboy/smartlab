"""管理员分级契约：超级管理员可配置普通管理员能进入哪些管理模块。

要守住的事：
  1. 初始管理员是超级管理员，拥有全部权限；
  2. 普通管理员只能访问被授予的模块，未授予的接口一律 403；
  3. 普通管理员不能创建管理员、改别人的权限，也不能改超级管理员；
  4. 超级管理员收回权限后立即生效，系统始终保留至少一名启用超管。
"""
from __future__ import annotations

from conftest import login


def _new_admin(admin, username, permissions):
    r = admin.post("/api/admin/users", json={
        "username": username, "password": "pass12345", "role": "admin",
        "permissions": permissions,
    })
    assert r.status_code == 201, r.get_json()
    return r.get_json()["user"]


def _client(app, username, password="pass12345"):
    c = app.test_client()
    login(c, username, password)
    return c


def test_bootstrap_admin_is_super(admin):
    me = admin.get("/api/auth/me").get_json()["user"]
    assert me["is_super"] is True
    assert set(me["permissions"]) == {"accounts", "experiments", "labs", "meta", "audit", "system"}


def test_super_creates_limited_admin(app, admin):
    _new_admin(admin, "ops_lab", ["labs"])

    ops = _client(app, "ops_lab")
    me = ops.get("/api/auth/me").get_json()["user"]
    assert me["is_super"] is False
    assert me["permissions"] == ["labs"]

    # 被授予的模块可用，其余一律拒绝
    assert ops.get("/api/labs").status_code == 200
    assert ops.get("/api/meta/options").status_code == 403
    assert ops.get("/api/admin/users").status_code == 403
    assert ops.get("/api/admin/audit").status_code == 403
    assert ops.get("/api/admin/system/status").status_code == 403


def test_ordinary_admin_cannot_touch_admins(app, admin):
    _new_admin(admin, "ops_accounts", ["accounts"])
    ops = _client(app, "ops_accounts")
    super_id = admin.get("/api/auth/me").get_json()["user"]["id"]

    # 不能创建管理员、不能改超级管理员、不能给自己加权限
    r = ops.post("/api/admin/users", json={
        "username": "ops_evil", "password": "pass12345", "role": "admin",
    })
    assert r.status_code == 403
    assert ops.patch(f"/api/admin/users/{super_id}", json={"display_name": "改名"}).status_code == 403
    me_id = ops.get("/api/auth/me").get_json()["user"]["id"]
    assert ops.patch(f"/api/admin/users/{me_id}", json={"permissions": ["system"]}).status_code == 403
    # 自己的姓名/密码可以改
    assert ops.patch(f"/api/admin/users/{me_id}", json={"display_name": "运维甲"}).status_code == 200
    # 但批删管理员会被逐条跳过
    r = ops.post("/api/admin/users/batch-delete", json={"ids": [super_id]})
    assert r.status_code == 200
    assert r.get_json()["disabled_count"] == 0


def test_super_revokes_permissions_immediately(app, admin):
    u = _new_admin(admin, "ops_both", ["labs", "accounts"])
    ops = _client(app, "ops_both")
    assert ops.get("/api/admin/users").status_code == 200

    r = admin.patch(f"/api/admin/users/{u['id']}", json={"permissions": ["labs"]})
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["user"]["permissions"] == ["labs"]

    assert ops.get("/api/admin/users").status_code == 403
    assert ops.get("/api/labs").status_code == 200


def test_last_super_stays(admin):
    me = admin.get("/api/auth/me").get_json()["user"]
    # 不能把自己降级或停用
    assert admin.patch(f"/api/admin/users/{me['id']}", json={"role": "teacher"}).status_code == 409
    assert admin.patch(f"/api/admin/users/{me['id']}", json={"active": False}).status_code == 409
    assert admin.delete(f"/api/admin/users/{me['id']}").status_code == 409
