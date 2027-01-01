"""语音 API 的可选装配：默认浏览器、填模型才走服务端、密钥不外泄。

这些约束决定了「没配音频服务的学校也能正常上课」，
所以除了单元级模式判断，还要从管理接口走一遍完整保存/读取。
"""
from __future__ import annotations


def test_defaults_use_browser_capabilities():
    from server.launcher import audioapi

    status = audioapi.status()
    assert status["asr_mode"] == "browser"
    assert status["tts_mode"] == "browser"
    assert status["using_model_api"] is True, "地址留空时复用模型 API"
    assert status["base_url"], "复用时应给出生效地址"


def test_save_switches_modes_and_hides_key():
    from server.launcher import audioapi

    cfg = audioapi.save_config({
        "enabled": True,
        "asr_model": "whisper-1",
        "tts_model": "tts-1",
        "base_url": "127.0.0.1:9000",
        "api_key": "sk-secret",
        "asr_language": "zh",
        "tts_voice": "alloy",
        "timeout": 20,
    })
    assert cfg.base_url == "http://127.0.0.1:9000/v1", "地址要规整成带协议与 /v1"
    public = cfg.public()
    assert "api_key" not in public, "密钥绝不能回传前端"
    assert public["api_key_set"] is True

    status = audioapi.status()
    assert status["asr_mode"] == "server"
    assert status["tts_mode"] == "server"
    assert status["using_model_api"] is False


def test_disable_turns_everything_off():
    from server.launcher import audioapi

    audioapi.save_config({"enabled": False, "asr_model": "whisper-1", "tts_model": "tts-1"})
    status = audioapi.status()
    assert status["asr_mode"] == "off"
    assert status["tts_mode"] == "none"


def test_save_rejects_bad_timeout():
    from server.launcher import audioapi

    try:
        audioapi.save_config({"enabled": True, "timeout": 9999})
    except ValueError as exc:
        assert "超时" in str(exc)
    else:                                          # pragma: no cover
        raise AssertionError("非法超时应被拒绝")


def test_admin_endpoints_save_and_read(admin):
    r = admin.put("/api/admin/system/audio-api", json={
        "enabled": True, "asr_model": "whisper-1", "tts_model": "",
        "base_url": "", "timeout": 15,
    })
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert body["ok"] is True
    assert body["asr_mode"] == "server"
    assert body["tts_mode"] == "browser"

    got = admin.get("/api/admin/system/audio-api").get_json()
    assert got["config"]["asr_model"] == "whisper-1"


def test_admin_test_browser_mode_needs_no_network(admin):
    r = admin.post("/api/admin/system/audio-api/test", json={
        "enabled": True, "asr_model": "", "tts_model": "",
    })
    assert r.status_code == 200
    body = r.get_json()
    assert body["state"] == "browser" and body["ok"] is True


def test_admin_endpoint_requires_admin(teacher):
    assert teacher.get("/api/admin/system/audio-api").status_code == 403
    assert teacher.put("/api/admin/system/audio-api", json={}).status_code == 403
