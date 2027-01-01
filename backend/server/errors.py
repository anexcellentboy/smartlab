"""统一错误结构与全局错误处理。

前端约定：所有失败响应形如
  {"error": {"code": "...", "message": "给用户看的中文提示", "request_id": "...", "details": [...]}}
绝不返回堆栈、SQL 语句或服务器路径。
"""
from __future__ import annotations

import logging
import traceback

from flask import Flask, jsonify, request
from werkzeug.exceptions import HTTPException, NotFound

from .security import AuthError

log = logging.getLogger("lab.errors")

MESSAGES = {
    "UNAUTHORIZED": "请先登录",
    "FORBIDDEN": "没有权限执行该操作",
    "TOKEN_EXPIRED": "登录已过期，正在刷新",
    "REFRESH_INVALID": "登录状态失效，请重新登录",
    "VALIDATION": "提交的内容不完整或格式有误",
    "NOT_FOUND": "资源不存在或已被删除",
    "CONFLICT": "操作冲突，请刷新后重试",
    "RATE_LIMITED": "操作过于频繁，请稍后再试",
}


class BizError(Exception):
    """业务错误（服务层抛出）。status 用 HTTP 语义，code 给前端做文案映射。"""

    def __init__(self, message: str, status: int = 400, code: str = "VALIDATION"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


def err(code: str, message: str | None = None, status: int = 400, details=None):
    body = {"code": code, "message": message or MESSAGES.get(code, "请求失败"),
            "request_id": getattr(request, "rid", "-")}
    if details:
        body["details"] = details
    return jsonify({"error": body}), status


def register_error_handlers(app: Flask) -> None:
    @app.errorhandler(BizError)
    def _biz(e: BizError):
        return err(e.code, e.message, e.status)

    @app.errorhandler(AuthError)
    def _auth(e: AuthError):
        return err(e.code, e.message, e.status)

    @app.errorhandler(HTTPException)
    def _http(e: HTTPException):
        code = {400: "VALIDATION", 401: "UNAUTHORIZED", 403: "FORBIDDEN",
                404: "NOT_FOUND", 405: "VALIDATION", 413: "PAYLOAD_TOO_LARGE",
                429: "RATE_LIMITED"}.get(e.code or 500, "HTTP_ERROR")
        return err(code, e.description if e.code and e.code < 500 else None, e.code or 500)

    @app.errorhandler(Exception)
    def _unhandled(e: Exception):
        rid = getattr(request, "rid", "-")
        log.error("unhandled error rid=%s path=%s err=%s\n%s", rid, request.path,
                  type(e).__name__, traceback.format_exc(limit=3))
        return err("INTERNAL", "服务器开小差了，请稍后重试", 500)
