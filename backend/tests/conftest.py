"""测试夹具：每个测试用独立临时库与临时媒体目录，避免污染开发数据。"""
from __future__ import annotations

import os
import sys
import tempfile

import pytest

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND)

_tmp = tempfile.mkdtemp(prefix="labtest-")
os.environ.setdefault("LAB_DISABLE_WORKER", "1")
os.environ.setdefault("INFER_MODE", "mock")
# 数据目录也隔离：加密密钥、媒体文件、存储配置都必须落在临时目录，
# 否则跑一次测试就会往真实的 data/ 里写 lab.key 与录像（曾经发生过）。
os.environ.setdefault("LAB_DATA_DIR", os.path.join(_tmp, "data"))
os.environ.setdefault("LAB_DB", os.path.join(_tmp, "data", "lab.db"))
os.makedirs(os.environ["LAB_DATA_DIR"], exist_ok=True)

from server.models import db  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_audio_config(tmp_path, monkeypatch):
    """音频 API 配置隔离：默认值不依赖开发机上 data/audio_api.json 的内容。"""
    from server.launcher import audioapi

    monkeypatch.setattr(audioapi, "config_path", lambda: str(tmp_path / "audio_api.json"))
    monkeypatch.delenv("ASR_MODEL", raising=False)
    monkeypatch.delenv("TTS_MODEL", raising=False)


@pytest.fixture(autouse=True)
def _isolate_sciencepal_config(tmp_path, monkeypatch):
    """推荐服务商配置隔离：不读开发机上的 data/sciencepal_api.json 与 .env 里的真实密钥。

    真实密钥一旦被读到，推荐用例就会真的联网跑平台 Agent（表现为「只有某台机器上挂」）。
    """
    from server.launcher import sciencepalapi

    monkeypatch.setattr(sciencepalapi, "config_path",
                        lambda: str(tmp_path / "sciencepal_api.json"))
    for name in ("SCIENCEPAL_BASE_URL", "SCIENCEPAL_API_KEY", "SCIENCEPAL_AGENT_ID",
                 "SCIENCEPAL_MODEL_ID", "SCIENCEPAL_TIMEOUT"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _isolate_qwen_config(tmp_path, monkeypatch):
    """Qwen 专用模型配置隔离：不读开发机上的 data/qwen_api.json 与 .env 里的真实密钥。

    不隔离的话，开发机上配过百炼 Key 时所有推理用例都会尝试走云端专用链路。
    """
    from server.launcher import qwenapi

    monkeypatch.setattr(qwenapi, "config_path", lambda: str(tmp_path / "qwen_api.json"))
    qwenapi._cache.clear()
    for name in ("QWEN_ENABLED", "QWEN_BASE_URL", "QWEN_API_KEY",
                 "QWEN_REALTIME_MODEL", "QWEN_REALTIME_TRANSPORT",
                 "QWEN_REALTIME_WS_URL", "QWEN_REALTIME_TIMEOUT",
                 "QWEN_REALTIME_MAX_TOKENS", "QWEN_REALTIME_TEMPERATURE",
                 "QWEN_RECOMMEND_MODEL", "QWEN_RECOMMEND_TIMEOUT",
                 "QWEN_RECOMMEND_MAX_TOKENS", "QWEN_RECOMMEND_TEMPERATURE",
                 "QWEN_RECOMMEND_ENABLE_THINKING", "QWEN_RECOMMEND_JSON_MODE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture()
def app():
    # 每个用例一个独立子目录：数据库同目录下还有 experiments_snapshot.json（实验库自愈快照），
    # 共用一个目录会让前一个用例的实验「自愈」进后一个用例的空库，出现莫名其妙的脏数据
    # （表现为 test_teaching_profile 的筛选用例偶发多出一条别的用例的实验）。
    case_dir = os.path.join(_tmp, f"case_{os.urandom(4).hex()}")
    os.makedirs(case_dir, exist_ok=True)
    db.init(os.path.join(case_dir, "lab.db"),
            pragmas={"journal_mode": "WAL", "foreign_keys": 1})
    from server import create_app
    application = create_app({"TESTING": True})
    yield application


@pytest.fixture()
def client(app):
    return app.test_client()


def login(client, username: str, password: str):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.get_json()
    return r


@pytest.fixture()
def teacher(app):
    """每个角色用独立客户端：模拟不同浏览器/设备，互不覆盖 cookie。"""
    c = app.test_client()
    login(c, "teacher01", "teacher123")
    return c


@pytest.fixture()
def student(app):
    c = app.test_client()
    login(c, "student01", "student123")
    return c


@pytest.fixture()
def admin(app):
    c = app.test_client()
    login(c, "admin", "admin123")
    return c


@pytest.fixture()
def live_session(teacher, student):
    """教师建实验并开课，学生已加入。返回 (client_teacher, client_student, exp_id, sid)。"""
    exp = teacher.post("/api/teacher/experiments", json={
        "title": "钠与水反应",
        "subject": "chemistry",
        "checkpoints": [
            {"id": "cp_1", "name": "取用镊子", "criteria": "用镊子取钠", "danger": "high"},
            {"id": "cp_2", "name": "远离水面", "criteria": "脸部保持距离", "danger": "critical"},
        ],
        "danger_rules": [{"name": "贴近观察", "severity": "critical", "desc": "脸太近会爆溅"}],
    }).get_json()["experiment"]
    ses = teacher.post("/api/teacher/sessions", json={"experiment_id": exp["id"]}).get_json()["session"]
    student.post(f"/api/student/sessions/{ses['id']}/join",
                 json={"passcode": ses["passcode"], "device_name": "测试机"})
    return teacher, student, exp["id"], ses["id"]
