"""一体机运维接口：本地模型 API 接入 + 端口开放 + 防火墙（仅顶级管理员）。

为什么不放在 launcher 的本地面板里就够：
  统一到 Web 面板后，管理员在任意一台连进局域网的电脑上就能配置模型、改端口，
  不必跑到教师机前点托盘图标；托盘面板只是同一套能力的本地快捷方式。

模型部分只做「接入」不做「托管」：本系统不再拉起推理子进程，
只保存一个 OpenAI 兼容服务的地址/模型/密钥并探测它通不通。
"""
from __future__ import annotations

from flask import Blueprint, g, jsonify, request

from .. import crypto, storage
from ..errors import BizError, err
from ..launcher import audioapi, digitalhumanapi, modelapi, paths, qwenapi, sciencepalapi
from ..launcher import portctl
from ..models import AuditLog
from ..security import admin_perm_required

bp = Blueprint("api_system", __name__, url_prefix="/api/admin/system")


def _snapshot() -> dict:
    """模型 + 端口 + 防火墙的一次性快照（前端面板 3 秒轮询）。

    modelapi.status() 不阻塞：过期就后台刷新，本次仍返回上一份结果。
    """
    from .. import infer
    return {
        "infer_mode": infer.INFER_MODE,
        "model_api": modelapi.status(),
        "model_api_config": modelapi.load_config().public(),
        "model_api_presets": modelapi.presets(),
        # 音频 API 是可选项：默认全部走浏览器，页面上只显示「浏览器」状态
        "audio_api": audioapi.status(),
        # 数字人指导（可选）：默认内置形象 + 复用模型 API 生成话术
        "digital_human_api": digitalhumanapi.status(),
        # 实验设计推荐的服务商（SciencePal / 本地模型）：
        # 老部署是在 .env 里配 SCIENCEPAL_*；现在页面上可换服务商、更新密钥
        "sciencepal_api": sciencepalapi.status(),
        # Qwen 专用模型：实时查验与推荐查验点各用各的模型，状态分开显示
        "qwen_api": qwenapi.status(),
        # 数据加密与存储后端：加密状态只读；外部存储由管理员开关控制
        "encryption": crypto.key_status(),
        "storage": storage.public_status(),
        "storage_config": storage.load_config().public(),
        "port": portctl.summary(),
        "paths": {
            "root": paths.app_root(),
            "data_dir": paths.data_dir(),
            "logs_dir": paths.logs_dir(),
            "config": modelapi.config_path(),
            "audio_config": audioapi.config_path(),
            "digital_human_config": digitalhumanapi.config_path(),
            "sciencepal_config": sciencepalapi.config_path(),
            "qwen_config": qwenapi.config_path(),
        },
    }


@bp.get("/status")
@admin_perm_required("system")
def status():
    return jsonify(_snapshot())


# ---------------------------------------------------------------- 模型 API（本地/云端）
@bp.get("/model-api")
@admin_perm_required("system")
def model_api_get():
    """当前接入配置 + 可用性 + 可选模型列表（页面下拉框的数据源）。"""
    return jsonify({
        "config": modelapi.load_config().public(),
        "status": modelapi.status(),
        "presets": modelapi.presets(),
    })


@bp.put("/model-api")
@admin_perm_required("system")
def model_api_put():
    """保存接入配置。保存后立即生效，不需要重启服务。"""
    data = request.get_json(silent=True) or {}
    try:
        cfg = modelapi.save_config(data)
    except ValueError as exc:
        raise BizError(str(exc), 400, "VALIDATION")
    return jsonify({
        "ok": True,
        "config": cfg.public(),
        "status": modelapi.status(),
    })


@bp.post("/model-api/test")
@admin_perm_required("system")
def model_api_test():
    """「测试连接」：允许先试未保存的地址，同步返回探测结果。"""
    data = request.get_json(silent=True) or {}
    try:
        res = modelapi.test_connection(data)
    except ValueError as exc:
        raise BizError(str(exc), 400, "VALIDATION")
    return jsonify({"ok": res.get("state") == "ready", "status": res})


# ---------------------------------------------------------------- 音频 API（可选）
@bp.get("/audio-api")
@admin_perm_required("system")
def audio_api_get():
    """当前音频接入（ASR/TTS 模型名、是否复用模型 API、生效模式）。"""
    return jsonify(audioapi.status())


@bp.put("/audio-api")
@admin_perm_required("system")
def audio_api_put():
    """保存音频接入配置：模型名留空即表示该能力留在浏览器，改完即时生效。

    保存即校验（常规配置流程）：落盘后立刻探一次真实接口，把结果随响应带回。
    原来的两步「先测试连接、再保存」经常出现「测通了但没保存」，回教室才发现没生效。
    探测失败不影响保存结果 —— 浏览器识别/朗读本来就不依赖这步。
    """
    data = request.get_json(silent=True) or {}
    try:
        audioapi.save_config(data)
    except ValueError as exc:
        raise BizError(str(exc), 400, "VALIDATION")
    try:
        verify = audioapi.test_connection()
    except Exception as exc:                  # 探测本身出错 = 已保存但未验证，不该报失败
        verify = {"ok": None, "state": "unknown",
                  "message": f"配置已保存，但连通性检查失败：{exc}"}
    return jsonify({"ok": True, **audioapi.status(), "verify": verify})


@bp.post("/audio-api/test")
@admin_perm_required("system")
def audio_api_test():
    """「测试连接」：探测 /models（配了合成模型时再真合成一句）。"""
    data = request.get_json(silent=True) or {}
    try:
        res = audioapi.test_connection(data)
    except ValueError as exc:
        raise BizError(str(exc), 400, "VALIDATION")
    return jsonify(res)


# ---------------------------------------------------------------- 数字人指导（可选）
@bp.get("/digital-human-api")
@admin_perm_required("system")
def digital_human_api_get():
    """当前数字人配置、生效链路与内置形象预设（不回传 API Key 明文）。"""
    return jsonify(digitalhumanapi.status())


@bp.put("/digital-human-api")
@admin_perm_required("system")
def digital_human_api_put():
    """保存数字人配置：改完即时生效，保存后立刻验一次，失败不影响已保存。"""
    data = request.get_json(silent=True) or {}
    try:
        digitalhumanapi.save_config(data)
    except ValueError as exc:
        raise BizError(str(exc), 400, "VALIDATION")
    try:
        verify = digitalhumanapi.test_connection()
    except Exception as exc:
        verify = {"ok": None, "state": "unknown",
                  "message": f"配置已保存，但连通性检查失败：{exc}"}
    return jsonify({"ok": True, **digitalhumanapi.status(), "verify": verify})


@bp.post("/digital-human-api/test")
@admin_perm_required("system")
def digital_human_api_test():
    """「测试连接」：内置形态只检查模型 API 配置，外部形态探一次 health 端点。"""
    data = request.get_json(silent=True) or {}
    try:
        return jsonify(digitalhumanapi.test_connection(data))
    except ValueError as exc:
        raise BizError(str(exc), 400, "VALIDATION")


# ---------------------------------------------------- 实验设计推荐（SciencePal / 本地）
@bp.get("/sciencepal-api")
@admin_perm_required("system")
def sciencepal_api_get():
    """当前推荐服务商：配置值、实际生效链路、配置来源（页面/.env）。"""
    return jsonify(sciencepalapi.status())


@bp.put("/sciencepal-api")
@admin_perm_required("system")
def sciencepal_api_put():
    """更新 API 密钥或更换服务商：保存即生效，无需重启。

    - 本地模型：地址与密钥写进 model_api.json（与视觉判定共用同一套接入）；
    - SciencePal：只接受密钥更新，平台地址与 Agent ID 由部署配置固定。

    与音频 API 一致，保存后立刻探一次（换服务商/改密钥后马上知道通不通），
    探测失败不影响已保存的事实 —— 推荐还可以回落到本地模型。
    """
    data = request.get_json(silent=True) or {}
    try:
        sciencepalapi.save_config(data)
    except ValueError as exc:
        raise BizError(str(exc), 400, "VALIDATION")
    try:
        verify = sciencepalapi.test_connection()
    except Exception as exc:                  # 探测本身出错 = 已保存但未验证
        verify = {"ok": None, "state": "unknown",
                  "message": f"配置已保存，但连通性检查失败：{exc}"}
    return jsonify({"ok": True, **sciencepalapi.status(), "verify": verify})


@bp.post("/sciencepal-api/test")
@admin_perm_required("system")
def sciencepal_api_test():
    """「测试连接」：SciencePal 走 `GET /agents/{id}`（不消耗运行额度）。"""
    data = request.get_json(silent=True) or {}
    try:
        res = sciencepalapi.test_connection(data)
    except ValueError as exc:
        raise BizError(str(exc), 400, "VALIDATION")
    return jsonify(res)


# ------------------------------------------- Qwen 专用模型（实时查验 / 推荐查验点）
@bp.get("/qwen-api")
@admin_perm_required("system")
def qwen_api_get():
    """两条链路各自的专用模型配置与生效状态（不回传 API Key 明文）。"""
    return jsonify(qwenapi.status())


@bp.put("/qwen-api")
@admin_perm_required("system")
def qwen_api_put():
    """保存专用模型配置：改实时查验不会影响推荐，反之亦然。保存即生效。"""
    data = request.get_json(silent=True) or {}
    try:
        qwenapi.save_config(data)
    except (ValueError, TypeError) as exc:
        raise BizError(str(exc), 400, "VALIDATION")
    try:
        verify = qwenapi.test_connection()
    except Exception as exc:
        verify = {"ok": None, "state": "unknown",
                  "message": f"配置已保存，但连通性检查失败：{exc}"}
    return jsonify({"ok": True, **qwenapi.status(), "verify": verify})


@bp.post("/qwen-api/test")
@admin_perm_required("system")
def qwen_api_test():
    """「测试连接」：允许先试未保存的地址与 Key，同步返回探测结果。"""
    data = request.get_json(silent=True) or {}
    try:
        res = qwenapi.test_connection(data)
    except ValueError as exc:
        raise BizError(str(exc), 400, "VALIDATION")
    return jsonify(res)


# ---------------------------------------------------------------- 端口 / 防火墙
@bp.get("/port")
@admin_perm_required("system")
def port_get():
    return jsonify(portctl.summary())


@bp.post("/port")
@admin_perm_required("system")
def port_set():
    """改端口 / 监听范围 / 是否放行防火墙。"""
    data = request.get_json(silent=True) or {}
    try:
        port = int(data.get("port"))
    except (TypeError, ValueError):
        raise BizError("端口必须是数字", 400, "VALIDATION")
    if not (portctl.MIN_PORT <= port <= portctl.MAX_PORT):
        raise BizError(f"端口需在 {portctl.MIN_PORT}-{portctl.MAX_PORT} 之间", 400, "VALIDATION")
    scope = str(data.get("scope") or "local")
    if scope not in ("local", "lan"):
        raise BizError("监听范围只能是 local 或 lan", 400, "VALIDATION")
    open_fw = data.get("firewall_open")
    res = portctl.apply(port, scope, None if open_fw is None else bool(open_fw))
    if not res.get("ok"):
        raise BizError(res.get("message") or "设置失败", 409, "PORT")
    return jsonify(res)


@bp.post("/firewall/open")
@admin_perm_required("system")
def firewall_open():
    data = request.get_json(silent=True) or {}
    port = int(data.get("port") or portctl.load_settings().port)
    res = portctl.open_firewall(port)
    # ok=False 时返回 409 + details.manual：需要提权或需要手动执行，
    # 前端要把可复制的 netsh 命令展示出来，而不是只给一句「失败」
    if not res.get("ok"):
        return err("FIREWALL", res.get("message") or "放行失败", 409,
                   details=[{"manual": res.get("manual", "")}])
    return jsonify(res)


@bp.post("/firewall/close")
@admin_perm_required("system")
def firewall_close():
    data = request.get_json(silent=True) or {}
    port = int(data.get("port") or portctl.load_settings().port)
    res = portctl.close_firewall(port)
    if not res.get("ok"):
        return err("FIREWALL", res.get("message") or "撤销失败", 409,
                   details=[{"manual": res.get("manual", "")}])
    return jsonify(res)


@bp.get("/port/check")
@admin_perm_required("system")
def port_check():
    """输入框失焦时校验：这个端口能不能用、被谁占了。"""
    try:
        port = int(request.args.get("port") or 0)
    except ValueError:
        raise BizError("端口必须是数字", 400, "VALIDATION")
    scope = request.args.get("scope") or portctl.load_settings().scope
    host = "0.0.0.0" if scope == "lan" else "127.0.0.1"
    free = portctl.is_free(port, host) if portctl.MIN_PORT <= port <= portctl.MAX_PORT else False
    suggested = ""
    if not free:
        try:
            suggested, _ = portctl.pick_free_port(port, host)
        except OSError:
            suggested = ""
    return jsonify({"port": port, "free": free, "suggested": suggested,
                    "owner": "" if free else portctl.port_owner(port),
                    "reserved": portctl.is_reserved(port)})


@bp.get("/lan-url")
@admin_perm_required("system")
def lan_url():
    """学生该访问哪个地址：端口 × 本机各网卡 IP 拼出来，直接给学生扫/输。"""
    s = portctl.load_settings()
    urls = [f"http://{ip}:{s.port}" for ip in portctl.local_ips()]
    return jsonify({"scope": s.scope, "port": s.port, "urls": urls,
                    "reachable": s.scope == "lan" and s.firewall_open})


# ---------------------------------------------------------------- 数据加密与存储
def _audit(action: str, target: str, meta: dict | None = None) -> None:
    import json

    AuditLog.create(actor=g.user, action=action, target=target[:128],
                    meta=json.dumps(meta or {}, ensure_ascii=False),
                    ip=request.remote_addr or "")


@bp.get("/storage")
@admin_perm_required("system")
def storage_get():
    """数据加密状态 + 当前存储后端 + 外部存储配置（密钥只回报是否已设置）。"""
    return jsonify({
        "status": storage.public_status(),
        "config": storage.load_config().public(),
        "encryption": crypto.key_status(),
    })


@bp.put("/storage")
@admin_perm_required("system")
def storage_put():
    """保存存储配置。

    `enabled` 就是「是否接入外部存储」的总开关：关掉即回到本地磁盘，
    已写到外部的对象不删除（不替管理员删数据）。
    """
    data = request.get_json(silent=True) or {}
    try:
        cfg = storage.save_config(data)
    except ValueError as exc:
        raise BizError(str(exc), 400, "VALIDATION")
    _audit("storage.update", "storage",
           {"enabled": cfg.enabled, "endpoint": cfg.endpoint, "bucket": cfg.bucket,
            "prefix": cfg.prefix})
    return jsonify({"ok": True, "status": storage.public_status(), "config": cfg.public()})


@bp.post("/storage/test")
@admin_perm_required("system")
def storage_test():
    """测试连接：允许先试未保存的配置，同步返回结果。"""
    data = request.get_json(silent=True) or {}
    res = storage.test_connection(data)
    return jsonify(res)


@bp.get("/encryption")
@admin_perm_required("system")
def encryption_get():
    """加密覆盖范围与密钥来源（只读）。"""
    return jsonify({
        "key": crypto.key_status(),
        "algorithm": crypto.ALGORITHM,
        "covered": [
            {"table": "experiment", "fields": ["description", "procedure", "danger_rules",
                                               "checkpoints", "record_template"]},
            {"table": "session / studentsession", "fields": ["passcode", "note",
                                                             "checkpoint_status", "review_json"]},
            {"table": "event / review / teachernote", "fields": ["content", "data", "lessons"]},
            {"table": "experimentrecord", "fields": ["title", "rows", "notes", "comment"]},
            {"table": "命令 / 通知 / 预习推送 / 实验室备注", "fields": ["payload", "title", "body", "note"]},
            {"table": "model_api.json / audio_api.json / sciencepal_api.json / "
                      "digital_human_api.json / storage.json",
             "fields": ["api_key", "access_key", "secret_key"]},
        ],
        "notes": [
            "账号密码使用 bcrypt 单向哈希，不可逆，也不回传明文",
            "标题、时间、外键等检索必需字段保持明文，否则列表与索引不可用",
        ],
    })

