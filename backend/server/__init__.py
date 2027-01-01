"""智能实验教学系统 - 主应用（基于 v2 demo 扩展）

角色: 顶级管理员(admin) / 教师(teacher) / 学生(student)
后端: Flask + SQLite; 模型: 视觉理解（部署在服务端）

启动顺序（任一失败即拒绝启动，快速失败）：
  1. 生产环境配置校验   2. 建库/迁移   3. 组织表   4. 蓝图装配
  5. 后台任务线程       6. Socket.IO 实时通道
"""
from __future__ import annotations

import logging
import os
import secrets
import sys

from flask import Flask, send_from_directory

from .models import User, init_db

# 全程序唯一的版本号来源：health 接口、控制面板标题、打包脚本都读这里。
# 之前 /api/health 用的是 app.config.get("APP_VERSION", "2.1.0") 兜底值，
# 而没人往 config 里写这个键，导致版本号停在 2.1.0 不动 —— 这类「兜底值悄悄生效」
# 是最难发现的一类陈旧信息，所以改成显式常量。
APP_VERSION = "2.3.0"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(os.path.dirname(BASE_DIR), "static")


def _check_env() -> None:
    if os.getenv("APP_ENV", "development") != "production":
        return
    problems = []
    if len(os.getenv("JWT_SECRET", "")) < 32:
        problems.append("JWT_SECRET 必须为 >=32 字符随机串")
    if not os.getenv("SECRET_KEY"):
        problems.append("SECRET_KEY 必须显式配置")
    origins = os.getenv("CORS_ORIGINS", "")
    if not origins or "*" in origins:
        problems.append("生产环境 CORS_ORIGINS 必须为显式来源列表")
    if os.getenv("COOKIE_SECURE", "0") != "1":
        problems.append("生产环境必须 HTTPS 并设置 COOKIE_SECURE=1")
    if os.getenv("BOOTSTRAP_ADMIN_PASSWORD", "").startswith("CHANGE_ME"):
        problems.append("生产环境必须修改 BOOTSTRAP_ADMIN_PASSWORD")
    if problems:
        sys.stderr.write("[config] 启动失败: " + "; ".join(problems) + "\n")
        raise SystemExit(2)


def create_app(config_overrides: dict | None = None):
    _check_env()
    app = Flask(__name__, static_folder=STATIC_DIR)
    app.config["SECRET_KEY"] = os.getenv("SECRET_KEY") or secrets.token_hex(32)
    app.config["MAX_CONTENT_LENGTH"] = int(os.getenv("MAX_UPLOAD_MB", "64")) * 1024 * 1024
    app.config["JSON_AS_ASCII"] = False
    if config_overrides:
        app.config.update(config_overrides)

    init_db()

    from .migrations import run_migrations
    run_migrations(log=lambda m: app.logger.info(m))

    from .organizations import bind_orgs, ensure_org_schema, multi_teacher_infer
    ensure_org_schema()
    bind_orgs()

    from . import models_ext  # noqa: F401  注册新表元数据

    # ---------------- 前端入口（frontend/dist 同源托管） ----------------
    spa_dist = _spa_dist()
    HAS_SPA = os.path.isdir(os.path.join(spa_dist, "assets")) if spa_dist else False

    @app.route("/")
    def home():
        """唯一入口：React 构建产物。

        v2 的 Jinja 页面与 /legacy/* 蓝图已随旧链路一并移除。所以产物缺失时
        不再「悄悄回落到旧页面」，而是直接 503 —— 否则用户看到的是上一版的界面，
        比报错更难排查。
        """
        if HAS_SPA:
            # index.html 必须不缓存：构建后资源 hash 会变，浏览器若复用旧 index.html，
            # 会去请求已被覆盖的旧 hash 文件 → 404 → 白屏。这里用 no-store 强制每次取最新。
            resp = send_from_directory(spa_dist, "index.html")
            resp.headers["Cache-Control"] = "no-store"
            return resp
        return "前端产物缺失：请先构建 frontend/dist（pnpm --dir frontend build）", 503

    # ---------------- 新增 REST API（/api/*，React 前端与 Android 共用） ----------------
    from .api import register_api
    from .errors import register_error_handlers
    from .observability import init_observability
    register_api(app)
    register_error_handlers(app)
    init_observability(app)

    # ---------------- 实时通道（Socket.IO，前端 socket.io-client） ----------------
    from .ws import init_socketio
    init_socketio(app)

    # ---------------- React 前端（frontend/dist，构建后由后端同源托管） ----------------
    _mount_spa(app, spa_dist)

    _seed()

    # ---------------- 实验库兜底 ----------------
    # 启动时刷新 data/experiments_snapshot.json；若实验表被外部脚本/手写 SQL
    # 整体清空（两次事故都是这种情况），这里会直接从快照写回。
    from .experiment_guard import guard_on_startup
    guard_on_startup()

    # ---------------- 后台任务 ----------------
    from . import job_tasks  # noqa: F401  注册 handler
    from .jobs import Worker
    if os.getenv("LAB_DISABLE_WORKER", "0") != "1":
        Worker().start()

    # ---------------- 服务端推理队列 ----------------
    # 学生端只抽帧上传，判定在服务器完成（server / mock 模式）；local_edge 下也启动，
    # 用于「端侧判 fail 后服务端复核」的场景，未使用时不占资源。
    from . import infer_queue
    if os.getenv("LAB_DISABLE_WORKER", "0") != "1":
        infer_queue.start()

    # ---------------- 本地模型 API（不再托管推理进程） ----------------
    # 只做一次后台探活并把结果写进日志：接口没起也不影响 Web 服务启动，
    # 判定相关功能由 infer_queue 回「服务器繁忙」，教师端仍有规则库兜底。
    from . import infer as _infer
    from .launcher import modelapi as _modelapi
    if _infer.INFER_MODE == "server":
        _cfg = _modelapi.load_config()
        _st = _modelapi.status()          # 不阻塞：内部起线程探测
        logging.getLogger("lab").info(
            "local model api: %s model=%s state=%s",
            _cfg.base_url, _cfg.model or "(auto)", _st.get("state"))
    logging.getLogger("lab").info("app ready (multi_teacher=%s)", multi_teacher_infer())
    return app


def _spa_dist() -> str:
    """前端产物目录：源码运行为 <repo>/frontend/dist，打包后在 _internal/frontend/dist。

    打包后 cwd 与目录结构都不可假设，所以按「优先用 launcher 提供的资源根」查找，
    再回落到源码树；都没有则返回空串（此时 home() 返回 503）。
    """
    candidates: list[str] = []
    try:
        from .launcher.paths import resource_root
        candidates.append(os.path.join(resource_root(), "frontend", "dist"))
    except Exception:
        pass
    candidates.append(os.path.join(os.path.dirname(os.path.dirname(BASE_DIR)), "frontend", "dist"))
    for c in candidates:
        if os.path.isdir(os.path.join(c, "assets")):
            return c
    return candidates[0] if candidates else ""


def _mount_spa(app: Flask, dist: str = "") -> None:
    """同源托管 React 构建产物（frontend/dist）。

    为什么不做 /web 子路径：React Router 以站点根为基准，挂子路径会把
    `navigate('/teacher')` 打到 `/teacher`；同源根路径又恰好让 HttpOnly cookie 与
    Socket.IO 握手天然带会话，无需把令牌暴露给 JS。
    """
    from flask import send_from_directory

    # 目录由 create_app 通过 _spa_dist() 计算（源码树或打包后的 _internal）
    if not dist or not os.path.isdir(os.path.join(dist, "assets")):
        app.logger.warning("frontend/dist 不存在：前端页面未启用，先执行 cd frontend && pnpm build")
        return

    for sub in ("assets", "static"):
        path = os.path.join(dist, sub)
        if os.path.isdir(path):
            # 带内容 hash 的资源可长缓存：hash 一变文件名就变，天然失效。
            app.add_url_rule(f"/{sub}/<path:filename>", f"_spa_{sub}",
                             lambda filename, _p=path: send_from_directory(_p, filename, max_age=31536000))

    @app.route("/<path:path>")
    def _spa(path: str):
        # /api/* 绝不会走到页面兜底：未匹配的接口必须返回 JSON 404
        if path == "api" or path.startswith("api/"):
            from flask import abort
            abort(404)
        # 其余路径交给 React Router（history 路由刷新不会 404）
        target = os.path.join(dist, path)
        if path and os.path.isfile(target) and os.path.abspath(target).startswith(os.path.abspath(dist)):
            # assets/ 下的文件带 hash，可长缓存；favicon.svg 等根目录文件保持默认
            max_age = 31536000 if path.startswith("assets/") else None
            return send_from_directory(dist, path, max_age=max_age)
        resp = send_from_directory(dist, "index.html")
        resp.headers["Cache-Control"] = "no-store"
        return resp

    app.logger.info("SPA mounted at / (%s)", dist)


def _seed():
    """首次启动：管理员 + 演示教师/学生（口令可用环境变量覆盖）。"""
    if User.select().where(User.role == "admin").count() == 0:
        a = User(username=os.getenv("BOOTSTRAP_ADMIN_USERNAME", "admin"), role="admin",
                 display_name="系统管理员", is_super=True)
        a.set_password(os.getenv("BOOTSTRAP_ADMIN_PASSWORD", "admin123"))
        a.save()
        print("[seed] 超级管理员已创建:", a.username)
    if not User.select().where(User.username == "teacher01").exists():
        t = User(username="teacher01", role="teacher", display_name="张老师")
        t.set_password(os.getenv("DEMO_TEACHER_PASSWORD", "teacher123"))
        t.save()
        print("[seed] 演示教师已创建: teacher01")
    if not User.select().where(User.username == "student01").exists():
        t = User.get_or_none(User.username == "teacher01")
        s = User(username="student01", role="student", display_name="李明", teacher=t)
        s.set_password(os.getenv("DEMO_STUDENT_PASSWORD", "student123"))
        s.save()
        print("[seed] 演示学生已创建: student01")


app = create_app()

def run_server() -> None:
    """生产启动入口：优先用 Socket.IO（支持 WebSocket 升级），未安装则退回 Flask。

    监听地址与端口：环境变量优先（容器/CI），否则读 launcher.json
    （一体包的托盘面板改的就是它）。端口被占时自动顺延并打到日志，
    而不是让用户对着 WinError 10048 发愣。
    """
    from .launcher import portctl
    cfg = portctl.load_settings()
    host = os.getenv("LAB_HOST") or cfg.host
    want = int(os.getenv("LAB_PORT") or cfg.port)
    port, note = portctl.pick_free_port(want, "0.0.0.0" if host == "0.0.0.0" else "127.0.0.1")
    if note:
        logging.getLogger("lab").warning("%s，改用端口 %s", note, port)
    from .ws import HAS_SOCKETIO, socketio
    if HAS_SOCKETIO and socketio is not None:
        # allow_unsafe_werkzeug：教室场景单进程足够；WS 升级由 simple-websocket 承担
        socketio.run(app, host=host, port=port, allow_unsafe_werkzeug=True,
                     debug=False, use_reloader=False)
    else:
        app.run(host=host, port=port, debug=False, threaded=True)


if __name__ == "__main__":
    run_server()
