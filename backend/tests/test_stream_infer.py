"""流式推理（逐 token 推给学生端）的契约测试。

守的是四件事：
  1. 增量按顺序拼接后 == 模型原始输出（不丢字、不乱序）
  2. 引擎不支持 stream 时自动降级，结果与一次性调用完全同构
  3. 增量只发给学生本人，不发 session 房间（否则 40 人字幕互相串台）
  4. infer.result 的字段结构与改造前一致（教师看板/录播/评审都依赖它）
"""
from __future__ import annotations

import json

import pytest

from server import infer
from server import vision_client as mc


# ------------------------------------------------------------------ 单元：客户端
def test_stream_chat_yields_pieces_in_order(monkeypatch):
    """SSE 解析：data: 行按顺序还原成文本，[DONE] 之后不再产出。"""
    class FakeResp:
        status_code = 200
        def iter_lines(self, decode_unicode=True):
            for payload in ['{"choices":[{"delta":{"content":"护眼"}}]}',
                            '{"choices":[{"delta":{"content":"镜已"}}]}',
                            '{"choices":[{"delta":{"content":"佩戴"}}]}']:
                yield f"data: {payload}"
            yield "data: [DONE]"
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def close(self):
            pass
        text = ""

    monkeypatch.setattr(mc.requests, "post", lambda *a, **k: FakeResp())
    gen = mc.chat_text([{"role": "user", "content": "x"}], stream=True)
    assert "".join(gen) == "护眼镜已佩戴"


def test_stream_unsupported_raises_dedicated_error(monkeypatch):
    """引擎回 400 时必须抛 StreamUnsupported，上层才能据此降级而不是当故障。

    _stream_chat 是生成器：请求在**首次迭代**时才发出，所以异常也从迭代里冒出来。
    这一点很关键 —— 它保证了「已经吐过字之后才失败」不会被误判成「不支持流式」
    而重试一遍（那样前端会看到内容重复）。
    """
    class BadResp:
        status_code = 400
        text = '{"error":"stream not supported"}'
        def iter_lines(self, decode_unicode=True):
            return iter(())
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def close(self):
            pass

    monkeypatch.setattr(mc.requests, "post", lambda *a, **k: BadResp())
    gen = mc._stream_chat({"model": "x", "messages": []})   # 调用本身不抛
    with pytest.raises(mc.StreamUnsupported):
        next(gen)                                          # 迭代时才抛


def test_stream_body_is_read_inside_response_context(monkeypatch):
    """回归：读流必须在 `with resp:` 之内完成。

    曾经把内层生成器 return 到 with 外面再迭代，连接此时已被关闭，
    iter_lines 立刻结束 —— 不报错、不抛异常，一个字都没有。
    """
    class BodyResp:
        status_code = 200
        text = ""
        closed = False

        def iter_lines(self, decode_unicode=True):
            if BodyResp.closed:
                raise AssertionError("响应已关闭还在读流：会出现「静默零输出」")
            yield 'data: {"choices":[{"delta":{"content":"ok"}}]}'
            yield "data: [DONE]"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            BodyResp.closed = True
            return False

        def close(self):
            BodyResp.closed = True

    monkeypatch.setattr(mc.requests, "post", lambda *a, **k: BodyResp())
    assert "".join(mc.chat_text([{"role": "user", "content": "x"}], stream=True)) == "ok"


def test_recheck_stream_falls_back_to_blocking(monkeypatch):
    """不支持流式 → 自动退回一次性调用，结果仍然可解析，并打上 _nostream 标记。"""
    def boom(*a, **k):
        raise mc.StreamUnsupported("400")

    monkeypatch.setattr(mc, "chat_vision_stream", boom)
    monkeypatch.setattr(mc, "chat_vision", lambda *a, **k: json.dumps({
        "verdicts": [{"checkpoint_id": "cp_1", "verdict": "pass",
                      "reason": "已佩戴", "advice": ""}],
        "danger": False, "danger_level": "low", "danger_msg": "",
        "call_teacher": False, "summary": "正常",
    }))
    monkeypatch.setattr(infer, "INFER_MODE", "server")

    res = infer.recheck_stream("ZmFrZQ==", [{"id": "cp_1", "name": "护目镜"}], [])
    assert res.verdicts and res.verdicts[0].checkpoint_id == "cp_1"
    assert res.engine.endswith("_nostream")


def test_recheck_stream_reports_deltas(monkeypatch):
    """每段增量都要回调出去，且最终结果来自同一套解析。"""
    seen: list[str] = []

    def fake_stream(image_b64, prompt, **kw):
        for piece in ["{", '"verdicts"', ':[]', '}']:
            kw["on_delta"](piece)
        return '{"verdicts":[],"danger":true,"danger_level":"high","danger_msg":"明火无人看管"}'

    monkeypatch.setattr(mc, "chat_vision_stream", fake_stream)
    monkeypatch.setattr(infer, "INFER_MODE", "server")

    res = infer.recheck_stream("ZmFrZQ==", [{"id": "cp_1"}], [], on_delta=seen.append)
    assert "".join(seen) == '{"verdicts":[]}', "增量拼接后必须等于模型原文"
    assert res.danger is True and res.danger_level == "high"


def test_on_delta_failure_does_not_break_inference(monkeypatch):
    """推送回调炸了（比如前端断开），推理本身不能跟着挂。"""
    def fake_stream(*a, **k):
        k["on_delta"]("{" * 1000)      # 回调内部会抛，必须被 safe_delta 吞掉
        return '{"verdicts":[]}'

    monkeypatch.setattr(mc, "chat_vision_stream", fake_stream)
    monkeypatch.setattr(infer, "INFER_MODE", "server")

    def bad_cb(_):
        raise RuntimeError("socket closed")

    res = infer.recheck_stream("ZmFrZQ==", [], [], on_delta=bad_cb)
    assert res is not None


# ------------------------------------------------------------------ 队列：推送边界
def test_delta_pusher_merges_and_caps():
    """合并窗口 + 条数上限：不能每来一个字就推一次。"""
    from server import infer_queue as iq

    sent: list[dict] = []
    import server.realtime as rt

    orig = rt.to_student
    rt.to_student = lambda uid, ev, data: sent.append({"uid": uid, "ev": ev, **data})
    try:
        q = iq.InferQueue()
        job = iq.Job(ts_ms=0, session_id=7, student_id=42, frame_b64="", seq=3)
        on_delta, finish = q._make_delta_pusher(job)
        for i in range(500):                     # 远超上限
            on_delta("字")
        finish()
    finally:
        rt.to_student = orig

    assert all(s["ev"] == "infer.delta" for s in sent)
    assert len(sent) <= iq.MAX_DELTAS + 1, "超出上限后必须停止推送"
    assert all(s["uid"] == 42 for s in sent), "增量只能发给该学生本人"


def test_delta_goes_to_student_not_session():
    """确认推 delta 用的是 to_student（房间隔离），不是 to_session。"""
    import inspect
    from server import infer_queue as iq

    src = inspect.getsource(iq.InferQueue._make_delta_pusher)
    assert "to_student" in src
    assert "to_session" not in src, "delta 发到 session 房间会让全班的字幕串台"


# ------------------------------------------------------------------ 结果结构不变
def test_final_result_shape_unchanged():
    """infer.result 的字段集合必须与改造前一致，否则教师看板会静默失效。"""
    import inspect as _i

    from server import infer_queue as iq

    expected = {"session_id", "seq", "latency_ms", "verdicts", "danger", "danger_level",
                "danger_msg", "call_teacher", "summary", "engine", "ts", "busy"}
    src = _i.getsource(iq.InferQueue._apply)
    for key in expected:
        assert f'"{key}"' in src, f"infer.result 少了字段 {key}"


def test_timeout_still_flushes_pending_deltas(monkeypatch):
    """推理超时/异常时，已经攒在缓冲里的增量必须冲出去。

    否则学生先看到几行字，然后那些字凭空消失 —— 比干脆不推更让人困惑。
    """
    import time as _t

    from server import infer_queue as iq

    sent: list[dict] = []
    import server.realtime as rt

    orig = rt.to_student
    rt.to_student = lambda uid, ev, data: sent.append({"ev": ev, **data})
    try:
        q = iq.InferQueue()
        job = iq.Job(ts_ms=0, session_id=7, student_id=42, frame_b64="", seq=5)
        on_delta, finish = q._make_delta_pusher(job)
        on_delta("半个判定")            # 落进缓冲，还没到 flush 窗口
        finish()                        # 模拟超时分支里的强制冲刷
    finally:
        rt.to_student = orig
    assert sent and sent[0]["text"] == "半个判定"


# ------------------------------------------------------------------ 能力声明
def test_version_declares_infer_delta_only_when_enabled(monkeypatch):
    """/api/version 只在真的会推增量时才声明 infer_delta。

    客户端据此决定要不要渲染流式字幕；关掉流式还声明就是骗客户端。
    """
    from server import create_app
    from server import infer_queue as iq

    app = create_app()
    c = app.test_client()

    monkeypatch.setattr(iq, "STREAM_ENABLED", True)
    monkeypatch.setattr(infer, "INFER_MODE", "server")
    assert "infer_delta" in c.get("/api/version").get_json()["capabilities"]

    monkeypatch.setattr(iq, "STREAM_ENABLED", False)
    assert "infer_delta" not in c.get("/api/version").get_json()["capabilities"]
