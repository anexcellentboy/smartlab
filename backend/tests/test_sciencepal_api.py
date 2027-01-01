"""推荐服务商（SciencePal / 本地模型）的配置契约。

要守住的事：
  1. 老部署的 `.env` 配置被当作种子，升级后不用重新填一遍；
  2. 页面保存后以文件为准，密钥绝不回传前端；
  3. 平台缺 Key / Agent ID 时**回落**本地模型，而不是报错（设计如此）；
  4. 本地模型必须能填地址与 API Key，且写进「模型 API」同一份配置；
  5. SciencePal 的平台地址 / Agent ID 不接受页面修改，只允许更新密钥；
  6. 「内置学科规则库」不再作为可选服务商；
  7. 管理接口只对管理员开放。
"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate_and_offline(tmp_path, monkeypatch):
    """每个用例独立的配置文件 + 探测桩：单元测试不该真的去连模型服务。"""
    from server.launcher import modelapi, sciencepalapi

    monkeypatch.setattr(sciencepalapi, "config_path",
                        lambda: str(tmp_path / "sciencepal_api.json"))
    monkeypatch.setattr(modelapi, "config_path", lambda: str(tmp_path / "model_api.json"))
    monkeypatch.setattr(modelapi, "probe", lambda cfg=None, timeout=0: {
        "state": "ready",
        "base_url": (cfg.base_url if cfg else ""),
        "model": (cfg.model if cfg else ""),
        "models": ["demo-model"],
        "message": "接口可用（测试桩）",
        "latency_ms": 1,
        "checked_at": 0.0,
    })
    # modelapi.save_config 会把配置写回环境变量，测试结束后必须还原
    for key in ("VISION_BASE_URL", "VISION_MODEL", "VISION_API_KEY", "VISION_TIMEOUT",
                "SCIENCEPAL_BASE_URL", "SCIENCEPAL_API_KEY", "SCIENCEPAL_AGENT_ID",
                "SCIENCEPAL_MODEL_ID", "SCIENCEPAL_TIMEOUT"):
        monkeypatch.delenv(key, raising=False)


def test_env_seed_keeps_legacy_deployment(monkeypatch):
    from server.launcher import sciencepalapi

    monkeypatch.setenv("SCIENCEPAL_API_KEY", "sk-old")
    monkeypatch.setenv("SCIENCEPAL_AGENT_ID", "agent-1")
    monkeypatch.setenv("SCIENCEPAL_BASE_URL", "https://sciencepal.ai/api")

    cfg = sciencepalapi.load_config()
    assert cfg.provider == "sciencepal", "老部署升级后应自动沿用在用平台"
    assert cfg.api_key == "sk-old" and cfg.agent_id == "agent-1"
    assert sciencepalapi.status()["source"] == "env"
    assert sciencepalapi.enabled() is True


def test_providers_are_only_two():
    from server.launcher import sciencepalapi

    ids = [p["id"] for p in sciencepalapi.providers()]
    assert ids == ["sciencepal", "local"], "内置规则库不再作为可选服务商"


def test_save_hides_key_and_switches_provider():
    from server.launcher import sciencepalapi

    cfg = sciencepalapi.save_config({
        "provider": "sciencepal",
        "api_key": "sk-secret",
    })
    public = cfg.public()
    assert "api_key" not in public, "密钥绝不能回传前端"
    assert public["api_key_set"] is True
    assert sciencepalapi.status()["source"] == "file"

    # 换服务商：只提交 provider，其余字段保持原值，便于「只换链路不重填」
    cfg = sciencepalapi.save_config({"provider": "local"})
    assert cfg.provider == "local" and cfg.api_key == "sk-secret"
    status = sciencepalapi.status()
    assert status["provider"] == "local"
    assert sciencepalapi.enabled() is False


def test_sciencepal_ignores_address_and_agent_updates():
    """平台地址 / Agent ID 由部署固定：页面请求里带了也不生效。"""
    from server.launcher import sciencepalapi

    sciencepalapi.save_config({"provider": "sciencepal", "api_key": "sk-1"})
    before = sciencepalapi.load_config()

    sciencepalapi.save_config({
        "provider": "sciencepal",
        "base_url": "https://evil.example/api",
        "agent_id": "hacked-agent",
        "model_id": "other-model",
        "timeout": 9,
        "api_key": "sk-2",
    })
    after = sciencepalapi.load_config()
    assert after.base_url == before.base_url
    assert after.agent_id == before.agent_id
    assert after.model_id == before.model_id
    assert after.timeout == before.timeout
    assert after.api_key == "sk-2", "密钥仍然允许更新"


def test_local_provider_writes_model_api_config():
    """本地模型复用「模型 API」：地址与密钥必须落到同一份配置里。"""
    from server.launcher import modelapi, sciencepalapi

    sciencepalapi.save_config({
        "provider": "local",
        "base_url": "127.0.0.1:11434",
        "api_key": "sk-local",
        "model": "qwen2.5",
        "timeout": 45,
    })
    cfg = modelapi.load_config()
    assert cfg.base_url == "http://127.0.0.1:11434/v1"
    assert cfg.api_key == "sk-local" and cfg.model == "qwen2.5" and cfg.timeout == 45
    assert sciencepalapi.status()["provider"] == "local"


def test_missing_key_falls_back_to_local():
    from server.launcher import sciencepalapi

    sciencepalapi.save_config({
        "provider": "sciencepal",
        "agent_id": "agent-1",
        "clear_api_key": True,
    })
    status = sciencepalapi.status()
    assert status["provider"] == "local", "缺 Key 应回落到本地模型"
    assert "回落" in status["message"]
    assert sciencepalapi.enabled() is False


def test_rule_provider_is_rejected_on_save():
    """旧客户端再提交 rule 必须被拒绝；老配置文件读取时按本地模型迁移。"""
    from server.launcher import sciencepalapi

    with pytest.raises(ValueError):
        sciencepalapi.save_config({"provider": "rule"})
    with pytest.raises(ValueError):
        sciencepalapi.save_config({"provider": "openai"})
    with pytest.raises(ValueError):
        sciencepalapi.save_config({"provider": "local", "timeout": 9999})


def test_admin_endpoints_save_and_read(admin):
    r = admin.put("/api/admin/system/sciencepal-api",
                  json={"provider": "local", "base_url": "127.0.0.1:11434/v1", "timeout": 60})
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert body["ok"] is True
    assert body["provider"] == "local"

    got = admin.get("/api/admin/system/sciencepal-api").get_json()
    assert got["config"]["provider"] == "local"

    # 系统状态快照里也要有，页面轮询一次就拿到
    snap = admin.get("/api/admin/system/status").get_json()
    assert snap["sciencepal_api"]["provider"] == "local"
    assert snap["paths"]["sciencepal_config"].endswith("sciencepal_api.json")


def test_admin_test_endpoint_probes_local_model(admin):
    r = admin.post("/api/admin/system/sciencepal-api/test",
                   json={"provider": "local", "base_url": "127.0.0.1:11434/v1",
                         "api_key": "sk-test"})
    assert r.status_code == 200
    body = r.get_json()
    assert body["state"] == "ready"
    assert body["models"] == ["demo-model"]


def test_admin_endpoint_requires_admin(teacher):
    assert teacher.get("/api/admin/system/sciencepal-api").status_code == 403
    assert teacher.put("/api/admin/system/sciencepal-api", json={}).status_code == 403
    assert teacher.post("/api/admin/system/sciencepal-api/test", json={}).status_code == 403
