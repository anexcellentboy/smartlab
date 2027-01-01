"""API v1 装配。控制器只做：解析入参 → 调服务 → 格式化响应。"""
from __future__ import annotations

from flask import Flask

API_VERSION = "v1"


def register_api(app: Flask) -> None:
    from . import (admin, auth, classroom, labs, media, meta, student,
                   system, teacher, terminal, ws_api)

    app.register_blueprint(auth.bp)
    app.register_blueprint(teacher.bp)
    app.register_blueprint(student.bp)
    app.register_blueprint(admin.bp)
    app.register_blueprint(media.bp)
    app.register_blueprint(ws_api.bp)
    app.register_blueprint(system.bp)
    app.register_blueprint(labs.bp)
    app.register_blueprint(meta.bp)
    app.register_blueprint(terminal.bp)
    app.register_blueprint(classroom.bp)

