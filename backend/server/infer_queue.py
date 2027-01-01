"""服务端集中推理：学生端只抽帧上传，模型在教师机/服务器上跑。

为什么要这样切（与端侧推理的取舍）：
  - 端侧推理：时延低（200–600ms），但对手机算力有要求，型号一多就不齐；
  - 服务端推理：手机只做采集（任何能装浏览器的设备都行），模型统一升级、统一口径，
    代价是 N 路画面共享一张显卡/一个 CPU 模型 —— 必须做**准入控制**，不能来一帧算一帧。

因此这里不是「把请求转给模型」，而是一个**有界判定队列**：
  1. 每个学生同时最多 1 个任务（in-flight），过期帧直接丢（实时性优先于完整性）；
  2. 全局并发上限由 LAB_INFER_CONCURRENCY 控制，超出的排队而不是压垮模型；
  3. 队列超长时丢弃最旧任务，并回一条「服务器繁忙」以免学生端误以为在检测；
  4. 单帧推理有超时，模型卡住不会把队列永久占死。

单进程部署（Windows 一体包）下队列天然全局唯一；多进程时需换成 Redis 队列。
"""
from __future__ import annotations

import logging
import os
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, Optional

from . import infer
from . import services as svc
from .errors import BizError
from .models import Session, StudentSession, User

log = logging.getLogger("lab.infer_queue")

# 空串必须当成「未配置」：.env.example 里这一项是留空的，`set -a; . ./.env` 会把
# 它导出成 ""，int("") 会在 import 阶段直接抛 ValueError —— 表现为启动即 traceback，
# 从报错完全看不出跟配置有关。同理见 _auto_concurrency()。
MAX_QUEUE = int((os.getenv("LAB_INFER_QUEUE") or "0").strip() or "0")   # 0 = 按并发数自动推算，见下
FRAME_TTL_MS = int(os.getenv("LAB_FRAME_TTL_MS", "1500"))
INFER_TIMEOUT = float(os.getenv("LAB_INFER_TIMEOUT", "20"))
# ---- 流式（逐 token 推给学生本人） ----
STREAM_ENABLED = os.getenv("LAB_INFER_STREAM", "1") not in ("0", "false", "no")
FLUSH_MS = int(os.getenv("LAB_STREAM_FLUSH_MS", "80"))         # 合并窗口，太密会刷屏
MAX_DELTAS = int(os.getenv("LAB_STREAM_MAX_DELTAS", "40"))    # 单帧最多推多少条
MAX_DELTA_CHARS = 400                                          # 单帧累计字符上限（防跑飞）


def _auto_concurrency() -> int:
    """按 CPU 核数推算并发数。

    一个班 40 人、1.5 秒上传一帧 = 26.7 帧/秒。CPU 单帧约 500ms，需要 13 路并发
    才能吃下；写死 2 路时准入率只有 10%（40 人里同时只有 4 人在判），
    学生看到的是「一直在等 AI」。

    但并发不是越大越好：每路都要占一份内存与一次前向计算，超过核数只会互相抢占。
    所以取「核数的一半」：留一半给 Flask、SQLite、序列化与浏览器。
    8 核机器 → 4 路（约 8 帧/秒，覆盖 1/3 学生）；16 核 → 8 路；32 核 → 16 路。
    """
    explicit = os.getenv("LAB_INFER_CONCURRENCY", "").strip()
    if explicit:
        return max(1, int(explicit))
    cores = os.cpu_count() or 4
    return max(2, min(16, cores // 2))


CONCURRENCY = _auto_concurrency()
if MAX_QUEUE <= 0:
    # 队列至少要能容纳「一个班全员同时上传 + 一轮在途」，否则高峰期直接丢帧。
    # 40 人是目标班级规模，取 40 + 2×并发，下限 48。
    MAX_QUEUE = max(48, 40 + CONCURRENCY * 2)


@dataclass(order=True)
class Job:
    ts_ms: int
    session_id: int
    student_id: int
    frame_b64: str = field(compare=False)
    seq: int = field(compare=False, default=0)
    enqueued_at: float = field(compare=False, default_factory=time.time)


class InferQueue:
    def __init__(self) -> None:
        self._q: Deque[Job] = deque()
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._inflight: Dict[int, int] = {}     # student_id -> 已入队（含排队中）的任务数
        self._computing: Dict[int, int] = {}    # student_id -> 正在被模型计算的任务数
        self._threads: list[threading.Thread] = []
        self._stop = False
        self.stats = {"queued": 0, "done": 0, "dropped": 0, "dropped_stale": 0,
                      "failed": 0, "busy_replies": 0,
                      "stream_deltas": 0, "stream_fallback": 0, "superseded": 0}
        self._started_at = time.time()          # 用于估算实测吞吐（fps）
        self._last_latency: list[int] = []
        self._last_first_token: list[int] = []

    # ------------------------------------------------------------ 生命周期
    def start(self) -> None:
        if self._threads:
            return
        for i in range(CONCURRENCY):
            t = threading.Thread(target=self._worker, name=f"infer-{i}", daemon=True)
            t.start()
            self._threads.append(t)
        log.info("infer queue started (concurrency=%s, max_queue=%s, mode=%s)",
                 CONCURRENCY, MAX_QUEUE, infer.INFER_MODE)

    def stop(self) -> None:
        self._stop = True
        with self._cv:
            self._cv.notify_all()

    # ------------------------------------------------------------ 入队
    def submit(self, student: User, sid: int, frame_b64: str, ts_ms: int) -> dict:
        """学生端上传一帧 → 排队。立即返回，不等模型（学生端不阻塞抽帧）。"""
        if not frame_b64:
            raise BizError("缺少画面数据", 400, "VALIDATION")
        if len(frame_b64) > 3_000_000:
            raise BizError("画面过大（base64 后应小于 3MB）", 413, "PAYLOAD_TOO_LARGE")
        now_ms = int(time.time() * 1000)
        if ts_ms and now_ms - ts_ms > FRAME_TTL_MS * 4:
            raise BizError("画面时间戳过旧，请检查设备时钟", 400, "VALIDATION")

        with self._lock:
            # 只有「正在被模型计算」的帧才拒绝新帧。排队中的帧不拦——
            # 它还没开始算，用新帧顶替它反而更符合「要最新画面」的目标。
            #
            # 这条区分是压测发现的关键：早先 _inflight 从入队就 +1，语义变成
            # 「在途」而不是「在算」。40 人同时上传后，第二帧来时第一帧还在排队
            # 没轮到，于是全被判成 inflight 丢掉，实测准入率只有 19%，
            # 而队列本身几乎是空的（dropped 仅 6）。这是误伤，不是容量不足。
            if self._computing.get(student.id, 0) > 0:
                # 两种情况要分开记：一个只是「正在算」，另一个是「正在算 + 还排着一帧」。
                # 后者说明该学生持续在等，是最直接的容量告急信号（见 snapshot 的
                # admission 与容量等式），排障时一眼能看出到底是算不过来还是别的原因。
                self.stats["dropped"] += 1
                if self._inflight.get(student.id, 0) > 0:
                    self.stats["dropped_stale"] += 1
                return {"accepted": False, "reason": "computing"}

            # 同一学生已有排队中的旧帧 → 换成新的（弃旧保新）。
            # 用身份比较而不是 remove()：Job 是 order=True 的 dataclass，
            # remove 会按值相等匹配，同学生同毫秒的两帧可能删错对象。
            stale = [j for j in self._q if j.student_id == student.id]
            if stale:
                keep = [j for j in self._q if j.student_id != student.id]
                self._q.clear()
                self._q.extend(keep)
                self._inflight[student.id] = max(
                    0, self._inflight.get(student.id, len(stale)) - len(stale))
                self.stats["superseded"] += len(stale)

            if len(self._q) >= MAX_QUEUE:
                victim = self._q.popleft()                         # 丢最旧，掉队比拥塞好
                self._inflight[victim.student_id] = max(0, self._inflight.get(victim.student_id, 1) - 1)
                self.stats["dropped"] += 1
            self.stats["seq"] = self.stats.get("seq", 0) + 1
            job = Job(session_id=sid, student_id=student.id, frame_b64=frame_b64,
                      ts_ms=ts_ms or now_ms, seq=self.stats["seq"])
            self._q.append(job)
            self._inflight[student.id] = self._inflight.get(student.id, 0) + 1
            self.stats["queued"] = len(self._q)
            self._cv.notify()
        return {"accepted": True, "seq": job.seq, "position": len(self._q)}

    def snapshot(self) -> dict:
        """教师端/运维看队列水位。字段按「能不能解释一个现象」来定，不追求多。"""
        with self._lock:
            lat = list(self._last_latency)[-20:]
            ft = list(self._last_first_token)[-20:]
            avg_lat = int(sum(lat) / len(lat)) if lat else 0
            done = self.stats["done"]
            tried = done + self.stats["dropped"]
            # 实测吞吐：真的算完了多少帧/秒。这是唯一能用来做容量结论的数字，
            # 因为并发数只是「开了几个线程」，线程多不等于吞吐大（会互相抢占）。
            span = time.time() - self._started_at
            fps = round(done / span, 2) if span > 1 else 0.0
            return {
                "mode": infer.INFER_MODE,
                "concurrency": CONCURRENCY,
                "queued": len(self._q),
                "inflight": sum(self._inflight.values()),
                "computing": sum(self._computing.values()),
                "stream": STREAM_ENABLED,
                "stats": dict(self.stats),
                "avg_latency_ms": avg_lat,
                "avg_first_token_ms": int(sum(ft) / len(ft)) if ft else 0,
                # 准入率：上传的帧里有多少真的被判定。低于 ~90% 就是算不过来，
                # 此时该加大间隔（UPLOAD_INTERVAL_MS）或换更强CPU/加显卡，而不是加线程。
                "admission": round(done / tried, 3) if tried else 1.0,
                "fps": fps,
                "uptime_s": int(span),
            }

    # ------------------------------------------------------------ 消费
    def _worker(self) -> None:
        while not self._stop:
            job: Optional[Job] = None
            with self._cv:
                while not self._q and not self._stop:
                    self._cv.wait(timeout=1.0)
                if self._stop:
                    return
                job = self._q.popleft()
                self.stats["queued"] = len(self._q)
                # 出队即标记「正在计算」：只有这个状态才拒绝该学生的新帧
                self._computing[job.student_id] = self._computing.get(job.student_id, 0) + 1
            try:
                self._process(job)
            except Exception as exc:                      # 单帧失败不能拖垮 worker
                log.warning("infer job failed sid=%s uid=%s err=%s", job.session_id, job.student_id, exc)
                with self._lock:
                    self.stats["failed"] += 1
            finally:
                with self._lock:
                    self._computing[job.student_id] = max(0, self._computing.get(job.student_id, 1) - 1)
                    self._inflight[job.student_id] = max(0, self._inflight.get(job.student_id, 1) - 1)

    def _process(self, job: Job) -> None:
        s = Session.get_or_none(Session.id == job.session_id)
        ss = StudentSession.get_or_none(StudentSession.session_id == job.session_id,
                                        StudentSession.student == job.student_id)
        if not s or not ss or s.status != "live":
            return
        # 画面太旧（积压）就不算了：判一个几秒前的画面会误导学生
        if int(time.time() * 1000) - job.ts_ms > FRAME_TTL_MS + 2000:
            with self._lock:
                self.stats["dropped"] += 1
            return

        import json
        points = json.loads(s.experiment.checkpoints or "[]")
        danger_rules = json.loads(s.experiment.danger_rules or "[]")
        done = ss.get_cp()
        focus = [c["id"] for c in points if done.get(c.get("id")) != "pass"][:3] or None

        t0 = time.time()
        result, first_token_ms = self._run_model(job, points, danger_rules, focus, ss)
        latency = int((time.time() - t0) * 1000)
        with self._lock:
            self._last_latency.append(latency)
            if first_token_ms:
                self._last_first_token.append(first_token_ms)
            self.stats["done"] += 1

        self._apply(job, s, ss, result, latency)

    # ------------------------------------------------------------ 流式转发
    def _make_delta_pusher(self, job: Job):
        """返回 (on_delta 回调, 取首字耗时函数)。

        为什么要合并：一次判定可能吐出几百个 token，逐个推给 Socket.IO
        纯属浪费——前端肉眼根本跟不上 80ms 以内的变化，反而拖慢推送通道。
        所以攒够 FLUSH_MS 或 FLUSH_CHARS 才发一次。

        为什么只发本人：delta 是「这台设备正在分析什么」的过程信息，
        发到 session 房间会让 40 个学生的字幕互相串台。
        """
        from .realtime import to_student

        buf: list[str] = []
        state = {"deltas": 0, "chars": 0, "last": 0.0, "first_token_ms": 0}
        started = time.time()

        def flush(force: bool = False) -> None:
            if not buf:
                return
            now = time.time()
            if not force and (now - state["last"]) * 1000 < FLUSH_MS:
                return
            text = "".join(buf)
            buf.clear()
            state["last"] = now
            state["deltas"] += 1
            with self._lock:
                self.stats["stream_deltas"] += 1
            to_student(job.student_id, "infer.delta", {
                "session_id": job.session_id,
                "seq": job.seq,
                "index": state["deltas"],
                "text": text,
            })

        def on_delta(piece: str) -> None:
            if not piece:
                return
            if state["deltas"] >= MAX_DELTAS or state["chars"] >= MAX_DELTA_CHARS:
                return                      # 超上限后静默，只等最终结果
            if not state["first_token_ms"]:
                state["first_token_ms"] = int((time.time() - started) * 1000)
            buf.append(piece)
            state["chars"] += len(piece)
            flush()

        def finish() -> int:
            flush(force=True)
            return state["first_token_ms"]

        return on_delta, finish

    def _run_model(self, job: Job, points: list, danger_rules: list,
                   focus: Optional[list], ss: Optional[StudentSession] = None,
                   ) -> tuple[infer.CheckResult, int]:
        """真正调模型。返回 (结果, 首字耗时ms)。

        流式模式下边生成边把增量推给学生端；引擎不支持流式时由
        infer.recheck_stream 内部自动降级，这里不需要额外分支。
        超时用「首字超时 + 总超时」两级：流式的意义就是早看到东西，
        首字迟迟不来，后面来了也没价值。
        """
        box: dict[str, Any] = {}
        on_delta, finish = self._make_delta_pusher(job)
        use_stream = STREAM_ENABLED and infer.INFER_MODE != "mock"
        # Qwen Realtime 的长连接按「课堂 + 学生」复用：一节课只握一次手。
        # 通用模型链路会忽略这个 key，所以不需要在这里分叉。
        session_key = f"{job.session_id}:{job.student_id}"

        def run() -> None:
            try:
                if infer.INFER_MODE == "mock":
                    box["r"] = infer.mock_result(points, focus)
                elif use_stream:
                    box["r"] = infer.recheck_stream(job.frame_b64, points, danger_rules,
                                                    on_delta=on_delta,
                                                    session_key=session_key)
                else:
                    box["r"] = infer.recheck(job.frame_b64, points, danger_rules,
                                             session_key=session_key) or \
                        infer.mock_result(points, focus)
            except Exception as exc:
                box["e"] = exc

        th = threading.Thread(target=run, daemon=True)
        th.start()
        th.join(timeout=INFER_TIMEOUT)
        if th.is_alive():
            # 超时也要把已攒下的增量吐出去：学生已经看到的字不该凭空消失
            finish()
            return (infer.CheckResult(verdicts=[], summary="推理超时", engine="server_timeout",
                                      latency_ms=int(INFER_TIMEOUT * 1000)), 0)
        if "e" in box:
            log.warning("model call failed: %s", box["e"])
            finish()
            return (infer.CheckResult(verdicts=[], summary="推理服务不可用",
                                      engine="server_error"), 0)
        first_ms = finish()
        res = box.get("r")
        if isinstance(res, infer.CheckResult):
            if res.engine.endswith("_nostream"):
                with self._lock:
                    self.stats["stream_fallback"] += 1
            return res, first_ms
        return infer.CheckResult(), first_ms

    def _apply(self, job: Job, s: Session, ss: StudentSession,
               result: infer.CheckResult, latency: int) -> None:
        """把模型判定落库（幂等键 = 会话+学生+序号），并推回学生端与教师端。"""
        student = User.get_or_none(User.id == job.student_id)
        if not student:
            return
        from .realtime import to_session, to_student, to_teacher

        if not result.verdicts:
            busy = result.engine in ("server_timeout", "server_error")
            if busy:
                with self._lock:
                    self.stats["busy_replies"] += 1
            to_student(student.id, "infer.result", {
                "session_id": s.id, "seq": job.seq, "busy": busy,
                # reason 决定学生端要不要出声：timeout/error 是真失败（该提醒），
                # 其余是排队等正常现象（静默，1.5s 后自己重传）
                "reason": result.engine or "busy",
                "message": result.summary or "服务器繁忙，稍后继续检测",
                "latency_ms": latency, "ts": job.ts_ms,
            })
            return

        applied = []
        for v in result.verdicts:
            key = f"srv-{s.id}-{job.student_id}-{job.seq}-{v.checkpoint_id}"
            try:
                out = svc.submit_record(student, s.id, {
                    "checkpoint_id": v.checkpoint_id,
                    "verdict": v.verdict,
                    "reason": v.reason or result.summary,
                    "advice": v.advice,
                    "confidence": v.confidence,
                    "danger": result.danger or v.severity == "danger",
                    "engine": result.engine,
                    "client_event_id": key,
                })
                applied.append({"checkpoint_id": v.checkpoint_id, "verdict": v.verdict,
                                "advice": v.advice, "reason": v.reason,
                                "checkpoint_status": out.get("checkpoint_status")})
            except BizError as exc:
                log.debug("skip verdict %s: %s", v.checkpoint_id, exc.code)

        payload = {
            "session_id": s.id, "seq": job.seq, "latency_ms": latency,
            "verdicts": applied, "danger": result.danger, "danger_level": result.danger_level,
            "danger_msg": result.danger_msg, "call_teacher": result.call_teacher,
            "summary": result.summary, "engine": result.engine, "ts": job.ts_ms, "busy": False,
        }
        to_student(student.id, "infer.result", payload)
        to_session(s.id, "infer.result", {**payload, "student_id": student.id})
        if result.danger:
            try:
                svc.raise_alert(student, s.id, "danger",
                                result.danger_msg or result.summary or "检测到危险操作")
            except BizError:
                pass


_queue: Optional[InferQueue] = None


def queue() -> InferQueue:
    global _queue
    if _queue is None:
        _queue = InferQueue()
    return _queue


def start() -> None:
    if infer.INFER_MODE in ("server", "local_edge", "mock"):
        queue().start()
