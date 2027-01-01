"""语音问答接口：音频 → 文字 → 结合实验上下文回答。

两类失败必须给出**可操作**的提示，而不是笼统的「失败」：
  - 服务端没配 ASR_MODEL → ASR_UNAVAILABLE（前端据此退回浏览器识别/让学打字）；
  - 模型调用失败 → MODEL_ERROR（学生该呼叫老师，而不是反复重试）。
"""
from __future__ import annotations

import io


def _reset_ask_gate() -> None:
    """清掉进程级提问节流表：用例之间共享解释器，不清会互相 429。"""
    from server.api import student as api_student
    api_student._ask_last.clear()


def _reset_tts_gate() -> None:
    from server.api import student as api_student
    api_student._tts_last.clear()


def _ask(client, sid: int, **kwargs):
    _reset_ask_gate()
    return client.post(f"/api/student/sessions/{sid}/ask", **kwargs)


def test_brief_declares_voice_capability(live_session):
    _, student, _, sid = live_session
    edge = student.get(f"/api/student/sessions/{sid}/brief").get_json()["edge"]
    # 默认形态：语音交互开启，识别与朗读都在浏览器，不依赖任何服务端音频服务
    assert edge["voice"] == {"enabled": True, "asr": "browser", "tts": "browser"}
    assert edge["tts_model"] == ""


def test_ask_text_uses_experiment_context(live_session, monkeypatch):
    _, student, _, sid = live_session
    import server.audio_client as audio_client

    captured: dict = {}

    def fake_answer(question, context, frames=None):
        captured.update(question=question, context=context, frames=frames)
        return "先加酸后加水，沿器壁缓慢加入。"
    monkeypatch.setattr(audio_client, "answer_question", fake_answer)

    r = _ask(student, sid, json={"question": "稀释硫酸怎么加？"})
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert body["answer"] == "先加酸后加水，沿器壁缓慢加入。"
    assert body["question"] == "稀释硫酸怎么加？"
    assert body["via"] == "text"
    # 上下文必须来自本节课，而不是一份通用提示词
    assert captured["context"]["title"] == "钠与水反应"
    assert captured["context"]["checkpoints"], "查验点要带进上下文"
    assert captured["context"]["danger_rules"], "危险红线要带进上下文"


def test_ask_forwards_recent_frames(live_session, monkeypatch):
    """提问附带的最近几帧要原样送到模型层（只看当前一帧看不出操作过程）。

    学生端会把采集缓冲里的 base64 图放进 frames；接口层只做数量兜底，
    不能静默丢掉 —— 丢了就变成「AI 看不到我在做什么」。
    """
    _, student, _, sid = live_session
    import server.audio_client as audio_client

    captured: dict = {}

    def fake_answer(question, context, frames=None):
        captured["frames"] = frames
        return "看到了，你刚才在倾斜试管。"

    monkeypatch.setattr(audio_client, "answer_question", fake_answer)

    shots = [f"data:image/jpeg;base64,AAA{i}" for i in range(3)]
    r = _ask(student, sid, json={"question": "我刚才这一步对吗？", "frames": shots})
    assert r.status_code == 200, r.get_json()
    assert captured["frames"] == shots
    assert r.get_json()["frames"] == 3


def test_ask_audio_without_asr_says_so(live_session, monkeypatch):
    _, student, _, sid = live_session
    monkeypatch.delenv("ASR_MODEL", raising=False)
    r = _ask(
        student, sid,
        data={"audio": (io.BytesIO(b"x" * 3000), "ask.webm", "audio/webm")},
        content_type="multipart/form-data",
    )
    assert r.status_code == 503
    assert r.get_json()["error"]["code"] == "ASR_UNAVAILABLE"


def test_ask_audio_transcribes_then_answers(live_session, monkeypatch):
    _, student, _, sid = live_session
    monkeypatch.setenv("ASR_MODEL", "whisper-1")
    import server.audio_client as audio_client

    monkeypatch.setattr(audio_client, "transcribe",
                        lambda blob, filename="ask.webm", language="zh": "为什么试管会变热")
    monkeypatch.setattr(audio_client, "answer_question",
                        lambda q, ctx, frames=None: f"因为反应放热：{q}")

    r = _ask(
        student, sid,
        data={"audio": (io.BytesIO(b"x" * 3000), "ask.webm", "audio/webm")},
        content_type="multipart/form-data",
    )
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert body["via"] == "server_asr"
    assert body["question"] == "为什么试管会变热"
    assert body["answer"].startswith("因为反应放热")


def test_ask_rejects_empty_question(live_session):
    _, student, _, sid = live_session
    r = _ask(student, sid, json={"question": "   "})
    assert r.status_code == 400
    assert r.get_json()["error"]["code"] == "VALIDATION"


def test_ask_model_failure_is_reported(live_session, monkeypatch):
    _, student, _, sid = live_session
    import server.audio_client as audio_client

    def boom(question, context, frames=None):
        raise RuntimeError("model down")
    monkeypatch.setattr(audio_client, "answer_question", boom)

    r = _ask(student, sid, json={"question": "下一步做什么"})
    assert r.status_code == 502
    assert r.get_json()["error"]["code"] == "MODEL_ERROR"


def test_ask_requires_joined_session(student, teacher):
    """没加入这节课的学生不能提问（否则可以绕过课堂边界烧模型额度）。"""
    exp = teacher.post("/api/teacher/experiments", json={
        "title": "未加入的实验", "checkpoints": [{"id": "cp_1", "name": "观察"}],
    }).get_json()["experiment"]
    ses = teacher.post("/api/teacher/sessions", json={"experiment_id": exp["id"]}).get_json()["session"]
    r = _ask(student, ses["id"], json={"question": "我能问吗"})
    assert r.status_code == 403
    assert r.get_json()["error"]["code"] == "FORBIDDEN"


def test_voice_disabled_blocks_ask_and_hides_panel(live_session):
    """管理员关掉语音交互后：brief 声明关闭，问答接口拒绝，学生端只留文字告警。"""
    from server.launcher import audioapi

    _, student, _, sid = live_session
    audioapi.save_config({"enabled": False, "asr_model": "", "tts_model": ""})
    voice = student.get(f"/api/student/sessions/{sid}/brief").get_json()["edge"]["voice"]
    assert voice == {"enabled": False, "asr": "off", "tts": "none"}

    r = student.post(f"/api/student/sessions/{sid}/ask", json={"question": "还能问吗"})
    assert r.status_code == 409
    assert r.get_json()["error"]["code"] == "VOICE_DISABLED"


def test_tts_falls_back_to_browser_when_not_configured(student):
    """没配合成模型：接口明确回 409，前端据此改用浏览器朗读（不是静默失败）。"""
    _reset_tts_gate()
    r = student.post("/api/student/tts", json={"text": "注意安全"})
    assert r.status_code == 409
    assert r.get_json()["error"]["code"] == "TTS_UNAVAILABLE"


def test_tts_returns_audio_when_configured(student, monkeypatch):
    """接入服务端合成后，返回音频字节且不让浏览器缓存（告警内容每次都不同）。"""
    monkeypatch.setenv("TTS_MODEL", "tts-1")
    import server.audio_client as audio_client

    captured = {}

    def fake_synth(text, voice="", fmt="mp3"):
        captured["text"] = text
        return b"ID3-fake-audio"
    monkeypatch.setattr(audio_client, "synthesize", fake_synth)

    _reset_tts_gate()
    r = student.post("/api/student/tts", json={"text": "注意，试管口不要对着人"})
    assert r.status_code == 200
    assert r.mimetype == "audio/mpeg"
    assert r.data == b"ID3-fake-audio"
    assert r.headers.get("Cache-Control") == "no-store"
    assert captured["text"] == "注意，试管口不要对着人"

    # 空文本要在落地前拦掉（否则每次都会白烧一次合成调用）
    _reset_tts_gate()
    r2 = student.post("/api/student/tts", json={"text": "   "})
    assert r2.status_code == 400
    assert r2.get_json()["error"]["code"] == "VALIDATION"
