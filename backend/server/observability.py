"""可观测性与边界防护：请求 ID、结构化日志、限流、安全响应头、CORS、健康检查。

日志字段：ts / level / rid / method / path / status / dur_ms / uid / error_code
不记录请求体与令牌。
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
import uuid
from collections import defaultdict, deque

from flask import Flask, Response, g, jsonify, request

from .realtime import hub


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "rid": getattr(record, "rid", "-"),
            "uid": getattr(record, "uid", "-"),
        }
        for k in ("method", "path", "status", "dur_ms", "error_code"):
            if hasattr(record, k):
                payload[k] = getattr(record, k)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info).splitlines()[-1]
        return json.dumps(payload, ensure_ascii=False)


def init_observability(app: Flask) -> None:
    root = logging.getLogger()
    root.handlers.clear()
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(JsonFormatter())
    root.addHandler(h)
    root.setLevel(os.getenv("LOG_LEVEL", "INFO").upper())
    logging.getLogger("werkzeug").setLevel("WARNING")

    origins = [o.strip() for o in os.getenv(
        "CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",") if o.strip()]
    rate_limit = int(os.getenv("RATE_LIMIT_PER_MINUTE", "300"))
    hits: dict[str, deque] = defaultdict(deque)

    # 同一间教室里 40 台设备很可能都在同一个 NAT/AP 后面，remote_addr 完全相同。
    # 若只按 IP 限流，一个班同时上课就会互相挤占额度（40 人 × 40 次/分 = 1600，
    # 默认 300 直接爆），表现为「有人莫名其妙 429」。所以：
    #   - 已登录用户：按用户 ID 分桶，天然隔离
    #   - 未登录（登录、健康检查等）：退回按 IP
    # 帧上传是最高频的写路径，单独给一个更宽的额度。
    frame_rate_limit = int(os.getenv("RATE_LIMIT_FRAMES_PER_MINUTE", "600"))

    def _bucket_key() -> str:
        path = request.path
        # 单帧上传：每人每 1.5 秒一帧 = 40 次/分，留足余量
        scope = "frames" if path.endswith("/frames/infer") else "write"
        ident = _ident_from_request()
        return f"{ident}:{scope}"

    def _ident_from_request() -> str:
        """尽量拿到「是谁」，拿不到才退回 IP。

        限流跑在 before_request，早于 role_required 里的完整认证，所以这里只做
        最轻量的解析：解 JWT 取 sub，不查库、不校验账号状态——真正的鉴权仍在
        role_required 里做。解不开就当匿名，按 IP 分桶。
        """
        from .security import ACCESS_COOKIE, decode_access

        raw = ""
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            raw = auth[7:].strip()
            if raw.startswith("lab_"):
                # 设备 Key 不在这里查库（太重），用 key 前缀做标识即可
                return f"dev{raw[:16]}"
        else:
            raw = request.cookies.get(ACCESS_COOKIE) or request.headers.get("X-Access-Token", "")
        if raw:
            try:
                sub = decode_access(raw).get("sub")
                if sub is not None:
                    return f"u{sub}"
            except Exception:
                pass
        return f"ip{request.remote_addr}"

    @app.before_request
    def _before():
        g.rid = request.headers.get("X-Request-Id") or uuid.uuid4().hex[:12]
        request.rid = g.rid  # type: ignore[attr-defined]
        g.t0 = time.perf_counter()
        # 限流：仅作用于写请求；按「用户 + 用途」分桶，避免同教室互相挤占
        if request.method not in ("GET", "HEAD", "OPTIONS") and not request.path.startswith("/socket.io"):
            key = _bucket_key()
            limit = frame_rate_limit if key.endswith(":frames") else rate_limit
            q = hits[key]
            now = time.time()
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= limit:
                return jsonify({"error": {"code": "RATE_LIMITED",
                                          "message": "操作过于频繁，请稍后再试",
                                          "request_id": g.rid}}), 429
            q.append(now)

    @app.after_request
    def _after(resp: Response):
        # CORS：显式来源，不用 *
        origin = request.headers.get("Origin")
        if origin and origin in origins:
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Vary"] = "Origin"
            resp.headers["Access-Control-Allow-Credentials"] = "true"
            resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, X-Access-Token, X-Request-Id"
            resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("Permissions-Policy", "camera=(self), microphone=(self)")
        resp.headers["X-Request-Id"] = getattr(g, "rid", "-")
        if resp.status_code >= 400:
            api_log = logging.getLogger("lab.access")
            api_log.warning("request failed", extra={
                "rid": getattr(g, "rid", "-"), "uid": getattr(g, "uid", "-"),
                "method": request.method, "path": request.path, "status": resp.status_code,
                "dur_ms": round((time.perf_counter() - getattr(g, "t0", time.perf_counter())) * 1000, 1),
            })
        return resp

    @app.teardown_request
    def _teardown(_exc):
        # 写操作（POST/PUT/PATCH/DELETE）也必须留痕：此前只记录 GET，两次
        # 「实验库被整体清空」都因为成功的 DELETE 不落日志而无从追溯来源。
        if request.method != "OPTIONS" and request.path.startswith(("/api", "/ws")):
            logging.getLogger("lab.access").info("request", extra={
                "rid": getattr(g, "rid", "-"), "uid": getattr(g, "uid", "-"),
                "method": request.method, "path": request.path,
                "dur_ms": round((time.perf_counter() - getattr(g, "t0", time.perf_counter())) * 1000, 1),
            })

    @app.route("/api/health")
    def health():
        """轻量健康检查：给控制面板/反向代理探活用，不能依赖数据库。"""
        from . import infer
        from . import APP_VERSION
        return jsonify({"status": "ok", "version": APP_VERSION,
                        "infer_mode": infer.INFER_MODE})

    @app.route("/api/ready")
    def ready():
        from .models import db
        checks = {"db": False}
        try:
            checks["db"] = db.execute_sql("SELECT 1").fetchone()[0] == 1
        except Exception:
            checks["db"] = False
        checks["ws"] = hub is not None
        try:
            from .infer_queue import queue
            checks["infer_queue"] = True
            snap = queue().snapshot()
        except Exception:
            snap = {}
        ok = all(checks.values())
        return jsonify({"status": "ready" if ok else "degraded", "checks": checks,
                        "infer": snap}), (200 if ok else 503)

    @app.route("/api/version")
    def version():
        from . import infer
        from .infer_queue import STREAM_ENABLED
        from .audio_client import asr_model, tts_mode
        from .launcher import audioapi
        cfg = audioapi.load_config()
        caps = ["ws", "server_infer", "edge_infer", "sse", "chunk_upload"]
        # 只有真的会推 infer.delta 时才声明，客户端据此决定要不要订阅流式字幕
        if STREAM_ENABLED and infer.INFER_MODE != "mock":
            caps.append("infer_delta")
        # 语音能力是可选装配：关掉时不声明，接入服务端时额外声明 asr/tts
        if cfg.enabled:
            caps.append("voice_ask")
            if audioapi.asr_mode(cfg) == "server":
                caps.append("server_asr")
            if tts_mode() == "server":
                caps.append("server_tts")
        return jsonify({
            "api": "2",
            "infer_mode": infer.INFER_MODE,
            "vision_model": os.getenv("VISION_MODEL", ""),
            # 服务端合成模型名（未接入时为空；字段保留兼容，勿删）
            "tts_model": cfg.tts_model if audioapi.tts_mode(cfg) == "server" else "",
            "asr_model": asr_model(),
            "voice": {"enabled": cfg.enabled,
                      "asr": audioapi.asr_mode(cfg),
                      "tts": audioapi.tts_mode(cfg)},
            "capabilities": caps,
        })
