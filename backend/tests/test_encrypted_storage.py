"""数据加密存储与外部存储接入。

覆盖四件事：
  1. 敏感字段确实以密文落盘，ORM 读出仍是明文（业务代码无感）；
  2. 口令等「要能查回来用」的字段加密后，加入实验课等流程照常工作；
  3. 存储后端默认本地、可切换到 S3 兼容对象存储，密钥落盘不得是明文；
  4. 管理员接口的权限与「密钥不回传明文」。
"""
from __future__ import annotations

import json
import os

import pytest


def _raw(table: str, column: str, row_id: int):
    from server.models import db
    row = db.execute_sql(f"SELECT {column} FROM {table} WHERE id = ?", (row_id,)).fetchone()
    return row[0] if row else None


# ---------------------------------------------------------------- 加密内核
def test_ciphertext_roundtrip_and_plaintext_compat():
    from server import crypto

    token = crypto.encrypt("钠与水反应：浮、熔、游、响、红")
    assert token.startswith("enc:v1:")
    assert crypto.decrypt(token) == "钠与水反应：浮、熔、游、响、红"
    assert crypto.is_encrypted(token)

    # 历史明文原样返回；损坏的密文也不抛错（宁可一条数据可见，不阻断启动）
    assert crypto.decrypt("历史明文") == "历史明文"
    assert crypto.decrypt("enc:v1:@@@not-base64@@@") == "enc:v1:@@@not-base64@@@"
    # 重复加密不会叠加前缀
    assert crypto.encrypt(token) == token


def test_key_file_created_under_data_dir():
    from server import crypto

    crypto.master_key()
    assert os.path.isfile(crypto.key_path())
    st = crypto.key_status()
    assert st["available"] is True and st["key_id"]


# ---------------------------------------------------------------- 业务字段
def test_experiment_fields_are_encrypted_at_rest(teacher):
    from server.models import Experiment

    exp = teacher.post("/api/teacher/experiments", json={
        "title": "加密落盘验证",
        "description": "现象：剧烈放气",
        "procedure": "1. 取钠 2. 投入水中",
        "checkpoints": [{"id": "cp_1", "name": "用镊子取钠", "criteria": "不得徒手"}],
        "danger_rules": [{"name": "近距离观察", "severity": "critical"}],
        "record_template": [{"label": "温度", "unit": "℃", "type": "number"}],
    }).get_json()["experiment"]

    for column in ("description", "procedure", "checkpoints", "danger_rules", "record_template"):
        raw = _raw("experiment", column, exp["id"])
        assert isinstance(raw, str) and raw.startswith("enc:v1:"), f"{column} 未加密"

    # ORM 读出来仍是明文，接口与业务逻辑不受影响
    e = Experiment.get_by_id(exp["id"])
    assert e.description == "现象：剧烈放气"
    assert json.loads(e.checkpoints)[0]["name"] == "用镊子取钠"
    assert teacher.get(f"/api/teacher/experiments/{exp['id']}").status_code == 200


def test_passcode_encrypted_but_join_still_works(teacher, student):
    from server.models import Session

    exp = teacher.post("/api/teacher/experiments", json={
        "title": "口令加密",
        "checkpoints": [{"id": "cp_1", "name": "取钠", "criteria": "用镊子"}],
    }).get_json()["experiment"]
    ses = teacher.post("/api/teacher/sessions",
                       json={"experiment_id": exp["id"]}).get_json()["session"]

    raw = _raw("session", "passcode", ses["id"])
    assert raw.startswith("enc:v1:")
    plain = Session.get_by_id(ses["id"]).passcode
    assert plain.isdigit() and len(plain) == 6

    r = student.post(f"/api/student/sessions/{ses['id']}/join",
                     json={"passcode": plain, "device_name": "测试机"})
    assert r.status_code == 200, r.get_json()


def test_experiment_record_is_encrypted(teacher, student):
    exp = teacher.post("/api/teacher/experiments", json={
        "title": "档案加密",
        "checkpoints": [{"id": "cp_1", "name": "取钠", "criteria": "用镊子"}],
        "record_template": [{"id": "rf_temp", "label": "温度", "unit": "℃", "type": "number"}],
    }).get_json()["experiment"]
    sid = teacher.post("/api/teacher/sessions",
                       json={"experiment_id": exp["id"]}).get_json()["session"]["id"]
    student.post(f"/api/student/sessions/{sid}/join", json={"passcode": ""})

    student.post(f"/api/student/sessions/{sid}/record",
                 json={"rows": [{"field_id": "rf_temp", "value": "38.5"}],
                       "notes": "钠块熔成小球"})
    rec_id = student.get(f"/api/student/sessions/{sid}/record").get_json()["record"]["id"]

    for column in ("rows", "notes", "title"):
        assert _raw("experimentrecord", column, rec_id).startswith("enc:v1:")

    got = student.get(f"/api/student/sessions/{sid}/record").get_json()["record"]
    assert got["notes"] == "钠块熔成小球"
    assert {r["field_id"]: r["value"] for r in got["rows"]}["rf_temp"] == "38.5"


# ---------------------------------------------------------------- 存储后端
@pytest.fixture()
def store(tmp_path, monkeypatch):
    from server import storage

    monkeypatch.setattr(storage, "config_path", lambda: str(tmp_path / "storage.json"))
    monkeypatch.setattr(storage, "local_root", lambda: str(tmp_path / "media"))
    return storage, tmp_path


def test_local_storage_roundtrip(store):
    storage, tmp = store
    assert storage.status()["effective"] == "local"

    key = "recordings/s1_u1_kvideo_n00001.webm"
    storage.put_bytes(key, b"chunk-data", "video/webm")
    assert storage.exists(key)
    data, _ctype = storage.get_bytes(key)
    assert data == b"chunk-data"
    assert storage.size(key) == len(b"chunk-data")
    assert os.path.isfile(tmp / "media" / "recordings" / "s1_u1_kvideo_n00001.webm")
    assert storage.delete(key) is True
    assert storage.exists(key) is False


def test_storage_config_encrypts_credentials(store):
    storage, tmp = store
    cfg = storage.save_config({
        "enabled": False,
        "endpoint": "minio.local:9000",
        "bucket": "smartlab",
        "access_key": "AKIA-TEST-ACCESS",
        "secret_key": "SECRET-TEST-KEY",
    })
    assert cfg.access_key == "AKIA-TEST-ACCESS"
    assert cfg.endpoint == "http://minio.local:9000"      # 没写协议时默认 http

    text = (tmp / "storage.json").read_text(encoding="utf-8")
    assert "AKIA-TEST-ACCESS" not in text
    assert "SECRET-TEST-KEY" not in text

    loaded = storage.load_config()
    assert loaded.secret_key == "SECRET-TEST-KEY"
    pub = loaded.public()
    assert "secret_key" not in pub and "access_key" not in pub
    assert pub["secret_key_set"] is True and pub["configured"] is True


def test_external_storage_requires_complete_config(store):
    storage, _tmp = store
    with pytest.raises(ValueError):
        storage.save_config({"enabled": True, "endpoint": "minio.local:9000", "bucket": ""})


def test_storage_test_connection_reports_unreachable(store):
    storage, _tmp = store
    res = storage.test_connection({
        "endpoint": "http://127.0.0.1:1", "bucket": "nope",
        "access_key": "a", "secret_key": "b",
    }, timeout=1)
    assert res["ok"] is False and res["state"] == "error"


# ---------------------------------------------------------------- 管理员接口
def test_admin_storage_endpoints_and_permissions(admin, teacher, client, store):
    storage, _tmp = store

    assert client.get("/api/admin/system/storage").status_code == 401
    assert teacher.get("/api/admin/system/storage").status_code == 403

    got = admin.get("/api/admin/system/storage")
    assert got.status_code == 200
    body = got.get_json()
    assert body["encryption"]["algorithm"] == "AES-256-GCM"
    assert body["status"]["effective"] == "local"
    # 服务器磁盘路径不出现在运维页面/接口里
    assert "local_root" not in body["status"] and "config_path" not in body["status"]
    assert "path" not in body["encryption"]

    r = admin.put("/api/admin/system/storage", json={
        "enabled": False,
        "endpoint": "http://127.0.0.1:9000",
        "bucket": "lab",
        "access_key": "AK",
        "secret_key": "SK",
    })
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["config"]["secret_key_set"] is True
    assert "SK" not in json.dumps(r.get_json())

    enc = admin.get("/api/admin/system/encryption").get_json()
    assert enc["key"]["available"] is True
    assert any("experiment" in row["table"] for row in enc["covered"])

    # 快照里也带加密与存储状态：系统运维页轮询即可回显
    snap = admin.get("/api/admin/system/status").get_json()
    assert snap["storage"]["effective"] == "local"
    assert snap["encryption"]["available"] is True
