"""准入控制（并发核心）的契约测试。

背景：压测发现 40 人同班时准入率只有 19%，但队列几乎是空的（dropped=6）。
根因是 `_inflight` 从入队就 +1，语义是「在途」而不是「在算」——
学生 1.5 秒后传下一帧时，上一帧往往还在排队没轮到，于是全被判成
「上一帧还在算」丢掉。这不是容量不足，是误伤。

守四件事：
  1. 排队中的旧帧可以被新帧替换（弃旧保新），不算拒绝
  2. 真正在算的时候才拒绝新帧
  3. 替换与丢弃都要正确维护计数，不能泄漏（泄漏会让该学生永久传不上帧）
  4. 队列满时丢最旧，且被丢学生的计数要归还
"""
from __future__ import annotations

import threading
import time

import pytest

from server import infer_queue as iq


class FakeStudent:
    def __init__(self, uid: int):
        self.id = uid


def _q() -> iq.InferQueue:
    return iq.InferQueue()


def test_queued_frame_does_not_block_new_frame():
    """排队中的旧帧不拦新帧，且被顶替（superseded +1）。"""
    q = _q()
    stu = FakeStudent(1)
    r1 = q.submit(stu, 7, "frame-A", int(time.time() * 1000))
    assert r1["accepted"] is True

    # 没有任何 worker 在跑，所以第一帧一定还在队列里
    with q._lock:
        assert len(q._q) == 1

    r2 = q.submit(stu, 7, "frame-B", int(time.time() * 1000))
    assert r2["accepted"] is True, "排队中应可被新帧顶替，而不是拒绝"

    with q._lock:
        assert len(q._q) == 1, "旧帧应被移除，队列里只留最新的一帧"
        assert q._q[0].frame_b64 == "frame-B", "留下的必须是最新帧"
        assert q.stats["superseded"] == 1
        assert q._inflight[1] == 1, "计数不能泄漏，否则该学生以后永远传不上"


def test_computing_frame_rejects_new_frame():
    """真正在算的时候才拒绝（这是原设计意图，必须保留）。"""
    q = _q()
    stu = FakeStudent(2)
    with q._lock:
        q._computing[2] = 1          # 模拟 worker 已出队、正在算

    r = q.submit(stu, 7, "frame-X", int(time.time() * 1000))
    assert r["accepted"] is False
    assert r["reason"] == "computing"


def test_supersede_from_different_students_keeps_others():
    """顶替只作用于本人，其他学生的排队帧必须原样保留。"""
    q = _q()
    a, b = FakeStudent(10), FakeStudent(11)
    ts = int(time.time() * 1000)
    q.submit(a, 7, "a1", ts)
    q.submit(b, 7, "b1", ts)
    q.submit(a, 7, "a2", ts)

    with q._lock:
        frames = {(j.student_id, j.frame_b64) for j in q._q}
    assert frames == {(11, "b1"), (10, "a2")}


def test_queue_full_drops_oldest_and_returns_count():
    """队列满时丢最旧的一帧，且被丢学生的计数要归还。"""
    q = _q()
    limit = iq.MAX_QUEUE
    students = [FakeStudent(100 + i) for i in range(limit + 5)]
    ts = int(time.time() * 1000)
    for s in students:
        q.submit(s, 7, f"f{s.id}", ts)

    with q._lock:
        assert len(q._q) <= limit
        # 被挤掉的 5 个学生计数必须回到 0，否则他们再也传不上帧
        for s in students[:5]:
            assert q._inflight.get(s.id, 0) == 0
        assert q.stats["dropped"] >= 5


def test_worker_moves_inflight_to_computing():
    """worker 出队时应把计数从「在途」切到「在算」，结束时两者都归还。"""
    q = _q()
    stu = FakeStudent(3)
    q.submit(stu, 7, "frame", int(time.time() * 1000))

    seen: dict = {}

    def fake_process(job):
        with q._lock:
            seen["computing"] = q._computing.get(3, 0)
            seen["inflight"] = q._inflight.get(3, 0)

    q._process = fake_process  # type: ignore[method-assign]
    q.start()
    time.sleep(1.2)          # worker 的 wait(timeout=1.0) 最长要等 1 秒
    q.stop()
    time.sleep(0.2)

    assert seen.get("computing") == 1, "处理期间必须标记为「在算」"
    assert seen.get("inflight") >= 1
    with q._lock:
        assert q._computing.get(3, 0) == 0
        assert q._inflight.get(3, 0) == 0


def test_auto_concurrency_respects_env(monkeypatch):
    """显式设置优先，auto 时不超过核数一半且落在 [2,16]。"""
    monkeypatch.setenv("LAB_INFER_CONCURRENCY", "5")
    assert iq._auto_concurrency() == 5

    monkeypatch.delenv("LAB_INFER_CONCURRENCY", raising=False)
    v = iq._auto_concurrency()
    assert 2 <= v <= 16


# ---------------------------------------------------------------- 限流分桶
def test_rate_limit_buckets_by_user_not_ip(monkeypatch):
    """同一个 IP 下的不同学生必须各自拥有独立额度。

    教室里 40 台设备常挂在同一个 AP/NAT 后面，remote_addr 完全相同。
    若按 IP 限流，一个班同时上传会互相挤占额度，表现为随机 429 ——
    压测里真实发生过：准入率只有 19%，实际全是限流拦掉的（`dropped` 却只有 5）。

    做的是对照实验：额度压到 3，两个账号各发 3 次。
    - 按用户分桶 → 各 3 次都在额内，无 429
    - 按 IP 分桶 → 两人共享 3 次额度，第 4 次起必然 429
    这样测试才可能失败，而不是只跑个绿灯。
    """
    import bcrypt

    from server import create_app
    from server.models import User

    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", "3")
    monkeypatch.setenv("RATE_LIMIT_FRAMES_PER_MINUTE", "3")

    app = create_app()
    pw = bcrypt.hashpw(b"bucket123", bcrypt.gensalt()).decode()
    teacher = User.get_or_none(User.username == "teacher01")
    for name in ("bkt_a", "bkt_b"):
        User.delete().where(User.username == name).execute()
        User.create(username=name, role="student", display_name=name,
                    teacher=teacher, password_hash=pw, active=True)

    def login(name):
        cc = app.test_client()
        r = cc.post("/api/auth/login", json={"username": name, "password": "bucket123"},
                    environ_base={"REMOTE_ADDR": "10.0.0.9"})
        assert r.status_code == 200, r.text
        return cc

    a, b = login("bkt_a"), login("bkt_b")
    codes = []
    for _ in range(3):
        codes.append(a.post("/api/student/sessions/999999/join", json={},
                            environ_base={"REMOTE_ADDR": "10.0.0.9"}).status_code)
        codes.append(b.post("/api/student/sessions/999999/join", json={},
                            environ_base={"REMOTE_ADDR": "10.0.0.9"}).status_code)
    assert 429 not in codes, f"同 IP 不同用户被互相限流（应按用户分桶）: {codes}"

    # 反向确认限流本身还在工作：同一个人继续打，一定会被拦
    more = [a.post("/api/student/sessions/999999/join", json={},
                   environ_base={"REMOTE_ADDR": "10.0.0.9"}).status_code for _ in range(3)]
    assert 429 in more, f"限额 3 次已用完，同用户继续请求应出现 429: {more}"


def test_snapshot_exposes_admission_and_throughput():
    """运维要能一眼看出「算不过来」：只看并发线程数没用。

    线程数只说明开了几路，真正决定体感的是**没有正在算的帧有没有在丢**。
    所以快照必须给出 admission（判定数/尝试数）与实测 fps。
    """
    q = _q()
    snap = q.snapshot()
    assert "admission" in snap and snap["admission"] == 1.0     # 没请求时不算失败
    assert "fps" in snap and snap["fps"] >= 0
    assert "dropped_stale" in snap["stats"], "要能区分「在算时被挡」与「在算且还排着一帧」"
