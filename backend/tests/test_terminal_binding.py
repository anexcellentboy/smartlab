"""实验室专用端的绑定契约：人工选择实验室与座位，不需要设备账号，也不需要识别码。

要守住的事：
  1. 账号体系里没有 device 角色：管理员建号时传 role=device 直接 400，
     老库残留的 device 账号也不出现在账号列表里；
  2. 专用端登录前就能读到实验室列表，画座位表所需的行列与停用座位一并下发；
  3. 识别码方案已取消：生成码 / 凭码绑定两个端点都不存在，实验室数据里也不再带码。
"""
from __future__ import annotations


def _lab(teacher, **over):
    payload = {"name": "化学实验室 A", "code": "A-305", "location": "实验楼 3 层",
               "rows": 2, "cols": 3, "disabled": ["A1"], "shared": True}
    payload.update(over)
    r = teacher.post("/api/labs", json=payload)
    assert r.status_code == 201, r.get_json()
    return r.get_json()["lab"]


def test_device_role_is_gone(teacher, admin):
    lab = _lab(teacher)
    r = admin.post("/api/admin/users", json={
        "username": "dev-a305-b2", "password": "device123", "display_name": "A305-B2 平板",
        "role": "device", "lab_id": lab["id"], "seat_label": "B2",
    })
    assert r.status_code == 400, r.get_json()
    assert admin.get("/api/admin/stats").get_json().get("devices") is None


def test_legacy_device_accounts_are_hidden(teacher, admin):
    from server.models import User

    User.create(username="legacy-dev", role="device", display_name="旧设备",
                password_hash="x", active=False)
    items = admin.get("/api/admin/users?size=100").get_json()["items"]
    assert all(u["role"] != "device" for u in items)
    assert admin.get("/api/admin/users?role=device").get_json()["total"] == 0


def test_terminal_lab_list_is_enough_for_manual_binding(app, teacher):
    """人工绑定：登录前就能拿到实验室列表，画座位表所需的行列与停用座位都在里面。"""
    lab = _lab(teacher)
    anon = app.test_client()  # 专用端登记位置发生在任何登录之前
    items = anon.get("/api/terminal/labs").get_json()["items"]
    got = next(item for item in items if item["id"] == lab["id"])
    assert (got["rows"], got["cols"]) == (2, 3)
    assert got["disabled"] == ["A1"]
    assert got["seat_total"] == 5
    # 识别码不再下发：设备位置由现场人工点选
    assert "join_code" not in got


def test_join_code_binding_is_removed(app, teacher):
    """识别码方案已取消：生成码、凭码绑定两个端点都不存在，实验室视图也不带码。"""
    lab = _lab(teacher)
    assert "join_code" not in lab

    anon = app.test_client()
    # 路由已删除：要么 404（没有这条规则），要么 405（同路径只匹配了别的方法）
    assert anon.post("/api/terminal/bind", json={"code": "ANYCODE"}).status_code in (404, 405)
    assert teacher.post(f"/api/labs/{lab['id']}/join-code").status_code in (404, 405)
