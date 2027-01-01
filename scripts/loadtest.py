"""并发压测：测量服务端在 N 个班 × M 人同时上课时的真实承载。

为什么不用 ab / wrk：
  本系统的压力不是「同一个 URL 打多少次」，而是**长连接 + 大量不同账号的写请求**。
  每个学生有自己的 cookie、自己的帧、自己的房间，通用压测工具模拟不出来。

测什么（按对并发的威胁排序）：
  1. 帧上传：最频繁的写路径，同时触发队列准入判断
  2. 心跳：每台设备周期写 last_heartbeat，纯 DB 写
  3. 事件上报：每个查验点一条 Event 插入，是最大的表
  4. 看板/复盘查询：教师端并发读

用法：
  python3 scripts/loadtest.py --base http://127.0.0.1:5055 --classes 4 --per-class 10
  python3 scripts/loadtest.py --base ... --classes 4 --per-class 10 --duration 30
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import random
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Optional

import requests

# 1x1 PNG，真实 JPEG 对带宽敏感但与并发瓶颈无关
TINY = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQ"
        "DwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


@dataclass
class Stats:
    """线程安全的名字 -> 耗时列表。"""
    lock: threading.Lock = field(default_factory=threading.Lock)
    hits: dict = field(default_factory=dict)
    errors: list = field(default_factory=list)

    def add(self, name: str, ms: float) -> None:
        with self.lock:
            self.hits.setdefault(name, []).append(ms)

    def err(self, name: str, detail: str) -> None:
        with self.lock:
            if len(self.errors) < 30:
                self.errors.append(f"{name}: {detail}")

    def report(self) -> dict:
        out = {}
        with self.lock:
            for name, arr in self.hits.items():
                if not arr:
                    continue
                s = sorted(arr)
                p = lambda q: s[min(len(s) - 1, int(len(s) * q))]
                out[name] = {
                    "n": len(s),
                    "avg": round(statistics.mean(s), 1),
                    "p50": round(p(0.50), 1),
                    "p95": round(p(0.95), 1),
                    "p99": round(p(0.99), 1),
                    "max": round(s[-1], 1),
                }
        return out


class Student:
    def __init__(self, base: str, session_id: int, username: str, password: str):
        self.base = base
        self.sid = session_id
        self.s = requests.Session()
        self.username = username
        self.password = password
        self.ok = False

    def login(self) -> bool:
        try:
            r = self.s.post(f"{self.base}/api/auth/login",
                            json={"username": self.username, "password": self.password},
                            timeout=10)
            self.ok = r.status_code == 200
        except Exception:
            self.ok = False
        return self.ok

    def timed(self, name: str, fn, st: Stats) -> None:
        t0 = time.time()
        try:
            fn()
        except Exception as exc:
            st.err(name, str(exc)[:120])
        finally:
            st.add(name, (time.time() - t0) * 1000)


def run(base: str, classes: int, per_class: int, duration: float,
        teacher: tuple[str, str], student_tpl: tuple[str, str],
        engine_latency_hint: int) -> int:
    st = Stats()

    # ---------- 1. 教师登录，每班开一门课 ----------
    ts = requests.Session()
    r = ts.post(f"{base}/api/auth/login", json={"username": teacher[0], "password": teacher[1]})
    if r.status_code != 200:
        print(f"教师登录失败: {r.text[:200]}")
        return 1
    tinfo = r.json()["user"]
    print(f"教师登录 OK (id={tinfo['id']})")

    exps = ts.get(f"{base}/api/teacher/experiments").json()
    exp_items = exps.get("items") or exps.get("experiments") or []
    # 开班要求实验已有查验点，先挑一个现成的
    usable = [e for e in exp_items if e.get("checkpoints") or e.get("checkpoint_count")]
    if usable:
        eid = usable[0]["id"]
    else:
        r = ts.post(f"{base}/api/teacher/experiments", json={
            "title": "压测实验", "subject": "化学",
            "checkpoints": [{"id": "cp_1", "name": "护目镜", "desc": "须佩戴"},
                            {"id": "cp_2", "name": "滴定管", "desc": "无气泡"}],
        })
        eid = r.json()["experiment"]["id"]
    print(f"使用实验 id={eid}")

    sessions = []
    for i in range(classes):
        r = ts.post(f"{base}/api/teacher/sessions",
                    json={"experiment_id": eid, "title": f"压测班{i + 1}"})
        if r.status_code not in (200, 201):
            print(f"开班失败: {r.text[:200]}")
            return 1
        sessions.append(r.json()["session"]["id"])
    print(f"已开 {len(sessions)} 个班: {sessions}")

    # ---------- 2. 学生登录并加入 ----------
    # 账号按全局编号分配，一个账号只进一个班，否则同一个人在多班里排队会互相干扰
    students: list[Student] = []
    n = 0
    for ci, sid in enumerate(sessions):
        for j in range(per_class):
            n += 1
            u = student_tpl[0].replace("{num}", f"{n:04d}") \
                              .replace("{class_i}", str(ci)).replace("{j}", str(j))
            stu = Student(base, sid, u, student_tpl[1])
            if not stu.login():
                continue
            r = stu.s.post(f"{base}/api/student/sessions/{sid}/join", json={})
            if r.status_code not in (200, 201):
                st.err("加入课堂", r.text[:120])
                continue
            stu.s.post(f"{base}/api/student/sessions/{sid}/start", json={})
            students.append(stu)
    print(f"已就绪学生 {len(students)} 名（{classes} 班 × {per_class} 人）")
    if not students:
        print("没有可用学生，检查种子数据（student01..N）")
        return 1

    print(f"开始压测 {duration}s，引擎单帧约 {engine_latency_hint}ms …\n")
    stop = time.time() + duration
    sent = {"frames": 0, "accepted": 0, "dropped_inflight": 0, "dropped_queue": 0}

    def upload_loop(stu: Student, interval: float) -> None:
        seq_local = 0
        while time.time() < stop:
            seq_local += 1
            body = {"image": TINY, "ts_ms": int(time.time() * 1000)}
            t0 = time.time()
            try:
                r = stu.s.post(f"{base}/api/student/sessions/{stu.sid}/frames/infer",
                               json=body, timeout=15)
                dt = (time.time() - t0) * 1000
                st.add("帧上传", dt)
                with st.lock:
                    sent["frames"] += 1
                    if r.status_code in (200, 202):
                        j = r.json()
                        if j.get("accepted"):
                            sent["accepted"] += 1
                        elif j.get("reason") == "inflight":
                            sent["dropped_inflight"] += 1
                        else:
                            sent["dropped_queue"] += 1
            except Exception as exc:
                st.err("帧上传", str(exc)[:120])
            time.sleep(interval)

    def heartbeat_loop(stu: Student, interval: float) -> None:
        while time.time() < stop:
            t0 = time.time()
            try:
                stu.s.post(f"{base}/api/student/sessions/{stu.sid}/heartbeat",
                           json={"battery": 80}, timeout=10)
            except Exception as exc:
                st.err("心跳", str(exc)[:120])
            finally:
                st.add("心跳", (time.time() - t0) * 1000)
            time.sleep(interval)

    def record_loop(stu: Student, interval: float) -> None:
        while time.time() < stop:
            t0 = time.time()
            try:
                stu.s.post(f"{base}/api/student/sessions/{stu.sid}/records", json={
                    "records": [{"checkpoint_id": "cp_1", "verdict": "pass",
                                 "ts_ms": int(time.time() * 1000), "reason": "压测"}]}, timeout=10)
            except Exception as exc:
                st.err("事件上报", str(exc)[:120])
            finally:
                st.add("事件上报", (time.time() - t0) * 1000)
            time.sleep(interval)

    def board_loop() -> None:
        while time.time() < stop:
            t0 = time.time()
            try:
                ts.get(f"{base}/api/teacher/sessions/{sessions[0]}/board", timeout=15)
            except Exception as exc:
                st.err("看板查询", str(exc)[:120])
            finally:
                st.add("看板查询", (time.time() - t0) * 1000)
            time.sleep(1.0)

    threads: list[threading.Thread] = []
    for stu in students:
        threads.append(threading.Thread(target=upload_loop, args=(stu, 1.5), daemon=True))
        threads.append(threading.Thread(target=heartbeat_loop, args=(stu, 5.0), daemon=True))
        # 只让 1/3 的学生上报事件，模拟真实比例（不是每个查验点都同时命中）
        if random.random() < 0.34:
            threads.append(threading.Thread(target=record_loop, args=(stu, 6.0), daemon=True))
    for _ in range(max(1, classes // 2)):
        threads.append(threading.Thread(target=board_loop, daemon=True))

    for t in threads:
        t.start()
    while time.time() < stop:
        time.sleep(1)
    for t in threads:
        t.join(timeout=5)

    # ---------- 3. 报告 ----------
    print("=" * 74)
    print(f"{'路径':<12}{'次数':>7}{'avg':>9}{'p50':>9}{'p95':>9}{'p99':>9}{'max':>9}")
    print("-" * 74)
    for name, m in st.report().items():
        print(f"{name:<12}{m['n']:>7}{m['avg']:>9}{m['p50']:>9}{m['p95']:>9}{m['p99']:>9}{m['max']:>9}")
    print("=" * 74)
    print(f"帧总数 {sent['frames']}  准入 {sent['accepted']}  "
          f"inflight 丢弃 {sent['dropped_inflight']}  队列丢弃 {sent['dropped_queue']}")
    acc = sent["accepted"] / max(1, sent["frames"]) * 100
    print(f"准入率 {acc:.1f}%")

    try:
        r = ts.get(f"{base}/api/ready")
        q = r.json().get("infer") or {}
        if q:
            stats = q.get("stats") or {}
            print(f"队列: 并发 {q.get('concurrency')}  在队 {q.get('queued')}  "
                  f"在途 {q.get('inflight')}  stream={q.get('stream')}")
            print(f"统计: 完成 {stats.get('done')}  丢弃 {stats.get('dropped')}  "
                  f"失败 {stats.get('failed')}  "
                  f"平均延迟 {q.get('avg_latency_ms')}ms  首字 {q.get('avg_first_token_ms')}ms")
    except Exception as exc:
        print(f"队列快照读取失败: {exc}")

    if st.errors:
        print("\n错误样本（最多 30 条）：")
        for e in st.errors[:10]:
            print("  -", e)
        return 1
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:5055")
    ap.add_argument("--classes", type=int, default=4)
    ap.add_argument("--per-class", type=int, default=10)
    ap.add_argument("--duration", type=float, default=20)
    ap.add_argument("--teacher", default="teacher01:teacher123")
    ap.add_argument("--student-tpl", default="lt_{num}:load123",
                    help="学生账号模板，{num} 会替换成 0001..N；密码统一")
    ap.add_argument("--engine-ms", type=int, default=500, help="引擎单帧耗时，仅用于打印")
    ap.add_argument("--cores", type=int, default=0,
                    help="模拟目标机器的逻辑核数（0=用本机）。用来在强机上推算教师机能承载多少"
                         "——并发数按 cores//2 推算，与后端 _auto_concurrency 同一公式")
    a = ap.parse_args()
    tp = tuple(a.teacher.split(":", 1))
    # 学生账号模板：默认用种子里的批量学生（stu_xxxx），密码按 DEMO 默认
    stp = tuple(a.student_tpl.split(":", 1))
    if a.cores > 0:
        lanes = max(2, min(16, a.cores // 2)) if a.cores != 1 else 1
        print(f"[预演] 目标机器 {a.cores} 逻辑核 → 按 cores//2 推算并发 {lanes} 路"
              f"（后端同公式，见 backend/server/infer_queue.py:_auto_concurrency）")
        print(f"[预演] 本机实际并发 = {os.cpu_count()} 核 → {max(2, min(16, (os.cpu_count() or 4)//2))} 路，"
              f"下面测的是本机数字\n")
    return run(a.base, a.classes, a.per_class, a.duration, tp, stp, a.engine_ms)


if __name__ == "__main__":
    sys.exit(main())
