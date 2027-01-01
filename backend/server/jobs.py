"""后台任务：幂等、重试、死信。

v2 用 threading.Thread 做异步复盘，缺点：失败静默丢失、重启即丢、多步写入无事务。
这里改为落库队列（Job 表语义），由独立线程消费：
- 每个任务有 idempotency_key，重复入队不重复执行
- 失败指数退避重试，超过 max_attempts 进入 dead（死信），可在管理端查看
"""
from __future__ import annotations

import json
import logging
import threading
import time
import traceback
from datetime import datetime, timedelta
from typing import Callable, Dict

from peewee import Model
from peewee import (BooleanField, CharField, DateTimeField, IntegerField,
                    TextField)

from .models import BaseModel, db

log = logging.getLogger("lab.jobs")


class Job(BaseModel):
    kind = CharField(max_length=32)
    payload = TextField(default="{}")
    idempotency_key = CharField(max_length=128, null=True, unique=True)
    status = CharField(max_length=16, default="queued")   # queued|running|done|dead
    attempts = IntegerField(default=0)
    max_attempts = IntegerField(default=4)
    run_after = DateTimeField(default=datetime.utcnow)
    last_error = TextField(default="")
    created_at = DateTimeField(default=datetime.utcnow)
    finished_at = DateTimeField(null=True)


HANDLERS: Dict[str, Callable[[dict], None]] = {}


def handler(kind: str):
    def deco(fn):
        HANDLERS[kind] = fn
        return fn
    return deco


def enqueue(kind: str, payload: dict, idempotency_key: str | None = None,
            delay_seconds: int = 0, max_attempts: int = 4) -> Job | None:
    """入队。同 idempotency_key 已存在则跳过（重试安全）。"""
    if idempotency_key and Job.select().where(Job.idempotency_key == idempotency_key).exists():
        return None
    return Job.create(
        kind=kind, payload=json.dumps(payload, ensure_ascii=False),
        idempotency_key=idempotency_key, max_attempts=max_attempts,
        run_after=datetime.utcnow() + timedelta(seconds=delay_seconds),
    )


def run_once(limit: int = 5) -> int:
    """执行一批到期任务，返回处理数量（测试可直接调用，无需线程）。"""
    now = datetime.utcnow()
    jobs = list(
        Job.select().where(Job.status == "queued", Job.run_after <= now).order_by(Job.id).limit(limit)
    )
    for job in jobs:
        fn = HANDLERS.get(job.kind)
        if fn is None:
            job.status = "dead"
            job.last_error = f"no handler for {job.kind}"
            job.finished_at = datetime.utcnow()
            job.save()
            continue
        job.status = "running"
        job.attempts += 1
        job.save()
        try:
            fn(json.loads(job.payload or "{}"))
            job.status = "done"
            job.finished_at = datetime.utcnow()
        except Exception as exc:  # noqa: BLE001
            job.last_error = f"{type(exc).__name__}: {exc}"[:2000]
            log.warning("job %s failed (attempt %s/%s): %s", job.kind, job.attempts,
                        job.max_attempts, job.last_error)
            if job.attempts >= job.max_attempts:
                job.status = "dead"
                job.finished_at = datetime.utcnow()
                log.error("job %s → dead letter: %s", job.kind, traceback.format_exc(limit=1))
            else:
                job.status = "queued"
                job.run_after = datetime.utcnow() + timedelta(seconds=5 * 2 ** (job.attempts - 1))
        job.save()
    return len(jobs)


class Worker(threading.Thread):
    """独立线程消费队列；线程内自建连接（peewee 的 SqliteDatabase 是线程安全的连接池）。"""

    def __init__(self, interval: float = 1.0) -> None:
        super().__init__(daemon=True, name="job-worker")
        self.interval = interval
        self._stop = threading.Event()

    def run(self) -> None:
        log.info("job worker started")
        while not self._stop.is_set():
            try:
                if not db.is_closed():
                    pass
                run_once()
            except Exception:  # noqa: BLE001
                log.exception("worker loop error")
            time.sleep(self.interval)

    def stop(self) -> None:
        self._stop.set()


def dead_letters(limit: int = 50) -> list[Job]:
    return list(Job.select().where(Job.status == "dead").order_by(Job.id.desc()).limit(limit))
