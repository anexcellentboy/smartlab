"""Qwen 专用适配：两条链路各用一个模型、请求契约、回落行为与管理接口。"""
from __future__ import annotations

import json
import sys
import types

import pytest

from server import infer
from server import qwen_adapter
from server import vision_client as mc
from server.launcher import modelapi, qwenapi

DESIGN_JSON = json.dumps({
    "objective": "验证质量守恒",
    "description": "称量反应前后总质量",
    "procedure": "1. 称量\n2. 记录数据",
    "equipment": [{"id": "eq_1", "name": "电子天平", "spec": "0.01g", "quantity": "1 台"}],
    "checkpoints": [{"id": "cp_1", "name": "戴护目镜", "criteria": "全程佩戴"}],
    "danger_rules": [{"name": "试管口对人", "severity": "critical"}],
    "record_template": [{"id": "rf_1", "label": "反应前总质量", "unit": "g"}],
}, ensure_ascii=False)

VERDICT_JSON = json.dumps({
    "verdicts": [{"checkpoint_id": "cp_1", "verdict": "pass", "advice": "保持"}],
    "danger": False, "danger_level": "low", "summary": "操作规范",
}, ensure_ascii=False)


class _Resp:
    """requests.Response 的最小替身：够 iter_sse / json / 上下文管理用。"""

    def __init__(self, *, status=200, lines=None, payload=None, text=""):
        self.status_code = status
        self.lines = lines or []
        self.payload = payload or {}
        self._text = text

    @property
    def text(self):
        return self._text

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def iter_lines(self, decode_unicode=True):
        yield from self.lines

    def json(self):
        return self.payload


def _enable(monkeypatch) -> qwenapi.QwenConfig:
    """两条链路都启用；测试里所有网络调用仍由 monkeypatch 挡住。"""
    cfg = qwenapi.save_config({"api_key": "sk-unit-test"})
    monkeypatch.setattr(modelapi, "probe", lambda *a, **kw: {
        "state": "ready", "message": "接口可用", "models": [],
        "base_url": cfg.base_url, "latency_ms": 1,
    })
    return cfg


# ---------------------------------------------------------------- 配置隔离
def test_defaults_bind_one_model_per_feature():
    cfg = qwenapi.load_config()
    assert cfg.realtime_model == "qwen3.8-omni-flash-realtime"
    assert cfg.recommend_model == "qwen3.8-flash"
    # 默认就是 Realtime 部署，且查验参数都有内置默认值
    assert cfg.realtime_transport == qwenapi.TRANSPORTS[0] == "realtime_ws"
    assert cfg.realtime_reuse_session is True
    assert cfg.realtime_frame_interval_ms == 1500
    assert cfg.realtime_max_frame_edge == 448
    # 没 Key = 两条链路都不启用，老部署行为不变
    assert not qwenapi.realtime_ready()
    assert not qwenapi.recommend_ready()
    assert not mc.qwen_realtime_available()
    assert not mc.qwen_recommend_available()


def test_saving_key_enables_both_without_writing_model_api(monkeypatch):
    def _must_not_write(*a, **kw):
        raise AssertionError("Qwen 配置不能写回共用的 model_api.json")

    monkeypatch.setattr(modelapi, "save_config", _must_not_write)
    qwenapi.save_config({"api_key": "sk-secret", "recommend_model": "qwen3.8-flash-turbo"})
    st = qwenapi.status()
    assert st["realtime_ready"] and st["recommend_ready"]
    assert st["realtime_model"] == qwenapi.REALTIME_MODEL   # 改推荐没动实时
    assert st["recommend_model"] == "qwen3.8-flash-turbo"
    assert "api_key" not in st["config"] and st["config"]["api_key_set"] is True
    assert "sk-secret" not in json.dumps(st, ensure_ascii=False)


def test_disabled_config_keeps_both_links_off():
    qwenapi.save_config({"api_key": "sk-secret", "enabled": False})
    st = qwenapi.status()
    assert not st["realtime_ready"] and not st["recommend_ready"]


def test_save_rejects_bad_transport():
    with pytest.raises(ValueError):
        qwenapi.save_config({"realtime_transport": "grpc"})


# ---------------------------------------------------------------- 请求契约
def test_realtime_payload_uses_omni_contract():
    cfg = qwenapi.QwenConfig(api_key="k", realtime_model=qwenapi.REALTIME_MODEL)
    payload = qwen_adapter.realtime_payload("FRAME", "判断", "系统提示", cfg, stream=True)
    assert payload["model"] == "qwen3.8-omni-flash-realtime"
    assert payload["modalities"] == ["text"]
    assert payload["stream"] is True
    assert payload["stream_options"] == {"include_usage": True}
    assert payload["messages"][0]["role"] == "system"
    content = payload["messages"][1]["content"]
    assert content[0]["type"] == "text"
    assert content[1]["image_url"]["url"] == "data:image/jpeg;base64,FRAME"


def test_recommend_payload_uses_flash_contract():
    cfg = qwenapi.QwenConfig(api_key="k", recommend_model=qwenapi.RECOMMEND_MODEL)
    once = qwen_adapter.recommend_payload("推荐", cfg, stream=False)
    assert once["model"] == "qwen3.8-flash"
    assert once["response_format"] == {"type": "json_object"}
    assert once["enable_thinking"] is False
    stream = qwen_adapter.recommend_payload("推荐", cfg, stream=True)
    # 流式 JSON mode 在部分百炼版本会 400，只在一次性调用里开启
    assert "response_format" not in stream
    assert stream["stream_options"] == {"include_usage": True}


def test_extract_content_handles_multimodal_array_and_ignores_audio():
    assert qwen_adapter.extract_content("abc") == "abc"
    assert qwen_adapter.extract_content([
        {"type": "text", "text": "{"},
        {"type": "audio", "audio": {"data": "BASE64"}},
        {"type": "text", "text": "}"},
    ]) == "{}"
    assert qwen_adapter.extract_delta({"reasoning_content": "想一想",
                                       "content": [{"type": "text", "text": "结论"}]}) == "结论"


def test_iter_sse_yields_text_and_maps_http_error():
    lines = ["data: " + json.dumps({"choices": [{"delta": {"content": "{\"a\":"}}]}),
             "data: " + json.dumps({"choices": [{"delta": {"content": [{"type": "text", "text": "1}"}]}}]}),
             "data: [DONE]"]
    assert list(qwen_adapter.iter_sse(_Resp(lines=lines))) == ['{"a":', "1}"]
    with pytest.raises(qwen_adapter.QwenStreamUnsupported):
        list(qwen_adapter.iter_sse(_Resp(status=400, text="bad request")))


def test_stream_unsupported_is_mapped_to_shared_exception(monkeypatch):
    def _raise(*a, **kw):
        raise qwen_adapter.QwenStreamUnsupported("HTTP 400")

    monkeypatch.setattr(qwen_adapter, "realtime_check", _raise)
    with pytest.raises(mc.StreamUnsupported):
        mc.qwen_realtime_check("FRAME", "判断", stream=True)


def test_realtime_ws_session_sends_frame_and_collects_deltas(monkeypatch):
    sent: list[dict] = []
    events = [
        {"type": "session.created"},
        {"type": "response.output_text.delta", "delta": '{"ver'},
        {"type": "response.text.delta", "delta": 'dicts":[]}'},
        {"type": "response.done"},
    ]

    class _WS:
        def send(self, raw):
            sent.append(json.loads(raw))

        def settimeout(self, _t):
            pass

        def recv(self):
            return json.dumps(events.pop(0)) if events else ""

        def close(self):
            pass

    stub = types.ModuleType("websocket")
    stub.create_connection = lambda *a, **kw: _WS()
    monkeypatch.setitem(sys.modules, "websocket", stub)

    cfg = qwenapi.QwenConfig(api_key="k", realtime_transport="realtime_ws")
    pieces: list[str] = []
    text = qwen_adapter.realtime_ws_check("FRAME", "判断", "只输出 JSON", cfg,
                                          on_delta=pieces.append)
    assert text == '{"verdicts":[]}'
    assert pieces == ['{"ver', 'dicts":[]}']
    assert [e["type"] for e in sent] == ["session.update", "conversation.item.create",
                                         "response.create"]
    assert sent[0]["session"]["modalities"] == ["text"]
    assert sent[1]["item"]["content"][1]["type"] == "input_image"


def test_realtime_ws_without_dependency_is_unavailable(monkeypatch):
    monkeypatch.setitem(sys.modules, "websocket", None)
    cfg = qwenapi.QwenConfig(api_key="k")
    with pytest.raises(qwen_adapter.QwenUnavailable):
        qwen_adapter.realtime_ws_check("FRAME", "判断", None, cfg)


# ---------------------------------------------------------------- 实时查验链路
def test_recheck_prefers_qwen_omni_realtime(monkeypatch):
    _enable(monkeypatch)
    monkeypatch.setattr(infer, "INFER_MODE", "server")
    calls = []

    def fake_check(frame, prompt, system=None, **kw):
        calls.append((frame, kw))
        return VERDICT_JSON

    monkeypatch.setattr(mc, "qwen_realtime_check", fake_check)

    def _must_not_fallback(*a, **kw):
        raise AssertionError("专用链路成功时不应回落通用模型")

    monkeypatch.setattr(mc, "chat_vision", _must_not_fallback)
    res = infer.recheck("FRAME", [{"id": "cp_1"}], [])
    assert res.engine == "qwen_omni_realtime"
    assert res.verdicts[0].verdict == "pass"
    assert calls[0][1]["stream"] is False
    assert calls[0][1]["max_tokens"] == 600


def test_recheck_falls_back_when_qwen_fails(monkeypatch):
    _enable(monkeypatch)
    monkeypatch.setattr(infer, "INFER_MODE", "server")

    def _raise(*a, **kw):
        raise RuntimeError("云端超时")

    monkeypatch.setattr(mc, "qwen_realtime_check", _raise)
    monkeypatch.setattr(mc, "chat_vision", lambda *a, **kw: VERDICT_JSON)
    res = infer.recheck("FRAME", [{"id": "cp_1"}], [])
    assert res.engine == "server_recheck"
    assert res.verdicts[0].verdict == "pass"


def test_recheck_stream_nostream_fallback_keeps_qwen_model(monkeypatch):
    _enable(monkeypatch)
    monkeypatch.setattr(infer, "INFER_MODE", "server")

    def fake_check(frame, prompt, system=None, **kw):
        if kw.get("stream"):
            raise mc.StreamUnsupported("HTTP 400")
        return VERDICT_JSON

    monkeypatch.setattr(mc, "qwen_realtime_check", fake_check)

    def _must_not_fallback(*a, **kw):
        raise AssertionError("应留在同一个专用模型上重试，而不是切回通用模型")

    monkeypatch.setattr(mc, "chat_vision_stream", _must_not_fallback)
    monkeypatch.setattr(mc, "chat_vision", _must_not_fallback)
    res = infer.recheck_stream("FRAME", [{"id": "cp_1"}], [])
    assert res.engine == "qwen_omni_realtime_nostream"   # infer_queue 会计入流式降级
    assert res.verdicts[0].verdict == "pass"


def test_recheck_stream_passes_deltas_to_qwen(monkeypatch):
    _enable(monkeypatch)
    monkeypatch.setattr(infer, "INFER_MODE", "server")
    seen: list[str] = []

    def fake_check(frame, prompt, system=None, **kw):
        kw["on_delta"]("增")
        kw["on_delta"]("量")
        return VERDICT_JSON

    monkeypatch.setattr(mc, "qwen_realtime_check", fake_check)
    res = infer.recheck_stream("FRAME", [{"id": "cp_1"}], [], on_delta=seen.append)
    assert res.engine == "qwen_omni_realtime_stream"
    assert seen == ["增", "量"]


# ---------------------------------------------------------------- 推荐查验点链路
def test_recommend_prefers_qwen_flash(monkeypatch):
    _enable(monkeypatch)
    monkeypatch.setattr(mc, "qwen_recommend", lambda prompt, stream=False, on_delta=None: DESIGN_JSON)
    monkeypatch.setattr(mc, "sciencepal_enabled", lambda: False)

    def _must_not_fallback(*a, **kw):
        raise AssertionError("专用推荐成功时不应回落")

    monkeypatch.setattr(mc, "chat_text", _must_not_fallback)
    rec = mc.recommend_experiment_design("质量守恒", "chemistry", "", "")
    assert rec["provider"] == "qwen_flash"
    assert rec["checkpoints"]
    assert mc.recommend_provider() == "qwen_flash"


def test_recommend_falls_back_when_qwen_output_empty(monkeypatch):
    _enable(monkeypatch)
    monkeypatch.setattr(mc, "qwen_recommend", lambda prompt, stream=False, on_delta=None: "{}")
    monkeypatch.setattr(mc, "sciencepal_enabled", lambda: False)
    monkeypatch.setattr(mc, "chat_text", lambda *a, **kw: DESIGN_JSON)
    rec = mc.recommend_experiment_design("质量守恒", "chemistry", "", "")
    assert rec["provider"] == "local_model"
    assert rec["checkpoints"]


def test_recommend_stream_falls_back_to_qwen_once_when_stream_rejected(monkeypatch):
    _enable(monkeypatch)
    calls = []

    def fake_recommend(prompt, stream=False, on_delta=None):
        calls.append(stream)
        if stream:
            raise mc.StreamUnsupported("HTTP 400")
        return DESIGN_JSON

    monkeypatch.setattr(mc, "qwen_recommend", fake_recommend)
    monkeypatch.setattr(mc, "sciencepal_enabled", lambda: False)
    rec = mc.recommend_checkpoints_stream("质量守恒", "chemistry", "", "")
    assert calls == [True, False]
    assert rec["provider"] == "qwen_flash"
    assert rec["checkpoints"]


def test_recommend_provider_reports_original_link_when_qwen_off(monkeypatch):
    monkeypatch.setattr(mc, "qwen_recommend_available", lambda: False)
    monkeypatch.setattr("server.launcher.sciencepalapi.effective",
                        lambda: {"provider": "sciencepal"})
    assert mc.recommend_provider() == "sciencepal"


# ---------------------------------------------------------------- 管理接口
def test_status_snapshot_exposes_qwen_section(admin):
    r = admin.get("/api/admin/system/status")
    assert r.status_code == 200, r.get_json()
    sec = r.get_json()["qwen_api"]
    assert sec["realtime_model"] == qwenapi.REALTIME_MODEL
    assert sec["recommend_model"] == qwenapi.RECOMMEND_MODEL
    assert sec["realtime_ready"] is False and sec["recommend_ready"] is False
    assert r.get_json()["paths"]["qwen_config"].endswith("qwen_api.json")


def test_qwen_api_put_saves_without_echoing_key(admin, monkeypatch):
    monkeypatch.setattr(modelapi, "probe", lambda *a, **kw: {
        "state": "ready", "message": "接口可用", "models": [], "latency_ms": 1,
    })
    r = admin.put("/api/admin/system/qwen-api", json={
        "api_key": "sk-top-secret", "realtime_model": qwenapi.REALTIME_MODEL,
        "recommend_model": "qwen3.8-flash-custom",
    })
    assert r.status_code == 200, r.get_json()
    assert "sk-top-secret" not in r.get_data(as_text=True)
    body = r.get_json()
    assert body["realtime_ready"] and body["recommend_ready"]
    assert body["recommend_model"] == "qwen3.8-flash-custom"
    assert qwenapi.load_config().realtime_model == qwenapi.REALTIME_MODEL


def test_qwen_api_test_requires_key_before_probe(admin):
    r = admin.post("/api/admin/system/qwen-api/test", json={})
    assert r.status_code == 200
    body = r.get_json()
    assert body["ok"] is False and body["state"] == "unconfigured"


# ---------------------------------------------------------------- 默认项与优化
def test_default_preset_points_to_qwen_realtime():
    """通用接入的预设首位也要是 Qwen 默认模型，页面上第一个选项不指向本地引擎。"""
    presets = modelapi.presets()
    assert presets[0]["model"] == qwenapi.REALTIME_MODEL
    assert "qwen3.8-flash" in presets[0]["note"]


def test_status_exposes_defaults(admin):
    """「恢复默认」按钮的数据源来自后端，不在前端另写一份模型名。"""
    d = admin.get("/api/admin/system/status").get_json()["qwen_api"]["defaults"]
    assert d["realtime_model"] == qwenapi.REALTIME_MODEL
    assert d["recommend_model"] == qwenapi.RECOMMEND_MODEL
    assert d["realtime_transport"] == "realtime_ws"
    assert d["realtime_frame_interval_ms"] == 1500


def test_save_rejects_bad_frame_params():
    with pytest.raises(ValueError):
        qwenapi.save_config({"realtime_frame_interval_ms": 5})
    with pytest.raises(ValueError):
        qwenapi.save_config({"realtime_jpeg_quality": 2.0})


def test_clean_model_text_strips_thinking_and_fences():
    raw = '<think>我先看看画面</think>\n```json\n{"a":1}\n```'
    assert qwen_adapter.clean_model_text(raw) == '{"a":1}'
    assert "我先看看画面" in qwen_adapter.clean_model_text(raw, strip_thinking=False)


def test_parse_model_output_strips_qwen_thinking():
    text = "<think>先判断一下</think>\n```json\n" + VERDICT_JSON + "\n```"
    res = infer.parse_model_output(text, [{"id": "cp_1"}])
    assert res.verdicts[0].verdict == "pass"
    assert res.summary == "操作规范"


def test_qwen_check_prompt_is_realtime_specific():
    """长会话必须明确「只看最新一帧」，否则历史画面会污染判定。"""
    assert "最新的一帧" in qwen_adapter.QWEN_CHECK_SYSTEM
    assert "忽略本会话" in qwen_adapter.QWEN_CHECK_SYSTEM
    assert mc.QWEN_CHECK_SYSTEM == qwen_adapter.QWEN_CHECK_SYSTEM
    assert "@smartlab_checkpoint_recommender" not in qwen_adapter.QWEN_CHECK_SYSTEM


def test_realtime_session_is_reused_across_frames(monkeypatch):
    """同一个「课堂+学生」的三帧只握一次手，这是 Realtime 部署的核心优化。"""
    created: list = []

    class _WS:
        def __init__(self):
            self.queue: list = []

        def send(self, raw):
            if json.loads(raw).get("type") == "response.create":
                self.queue = [
                    {"type": "response.output_text.delta", "delta": '{"verdicts":[]}'},
                    {"type": "response.done"},
                ]

        def settimeout(self, _t):
            pass

        def recv(self):
            return json.dumps(self.queue.pop(0)) if self.queue else ""

        def close(self):
            pass

    def create(*_a, **_kw):
        ws = _WS()
        created.append(ws)
        return ws

    stub = types.ModuleType("websocket")
    stub.create_connection = create
    monkeypatch.setitem(sys.modules, "websocket", stub)
    cfg = qwenapi.QwenConfig(api_key="k", realtime_transport="realtime_ws")
    qwen_adapter.close_sessions()
    try:
        for _ in range(3):
            out = qwen_adapter.realtime_ws_check("FRAME", "判断", None, cfg,
                                                 session_key="sid:1")
            assert "verdicts" in out
        assert len(created) == 1
    finally:
        qwen_adapter.close_sessions()


def test_realtime_check_passes_session_key(monkeypatch):
    seen: list = []

    def fake_ws(image, prompt, system, cfg, on_delta=None, session_key=""):
        seen.append(session_key)
        return VERDICT_JSON

    monkeypatch.setattr(qwen_adapter, "realtime_ws_check", fake_ws)
    _enable(monkeypatch)
    monkeypatch.setattr(infer, "INFER_MODE", "server")
    infer.recheck_stream("FRAME", [{"id": "cp_1"}], [], session_key="sid:7")
    assert seen == ["sid:7"]
