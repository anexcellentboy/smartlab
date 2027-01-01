"""端口/防火墙/模型进程管理的单元与接口测试。

原则：纯函数直接测（快、无副作用）；涉及「真的绑端口」的用临时 socket 模拟占用；
防火墙只测「非 Windows 下如实失败并给出 manual 命令」——绝不在 CI 里真改防火墙。
"""
from __future__ import annotations

import json
import os
import socket

import pytest


@pytest.fixture()
def isolated_settings(tmp_path, monkeypatch):
    """把配置目录指到临时目录，避免测试改到开发用的 launcher.json。"""
    monkeypatch.setenv("LAB_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("LAB_PORT", raising=False)
    monkeypatch.delenv("LAB_HOST", raising=False)
    from server.launcher import portctl
    return portctl


def test_settings_roundtrip_and_atomic_write(isolated_settings, tmp_path):
    pc = isolated_settings
    s = pc.load_settings()
    assert s.port == 5055 and s.scope == "local" and s.host == "127.0.0.1"

    s.port, s.scope = 5099, "lan"
    pc.save_settings(s)
    on_disk = json.loads((tmp_path / "launcher.json").read_text(encoding="utf-8"))
    assert on_disk["port"] == 5099 and on_disk["scope"] == "lan"
    # 原子写不留临时文件
    assert not (tmp_path / "launcher.json.tmp").exists()

    again = pc.load_settings()
    assert again.port == 5099 and again.host == "0.0.0.0"


def test_env_overrides_file(isolated_settings, monkeypatch):
    pc = isolated_settings
    pc.save_settings(pc.PortSettings(port=5100, scope="lan"))
    monkeypatch.setenv("LAB_PORT", "5200")
    monkeypatch.setenv("LAB_HOST", "127.0.0.1")
    s = pc.load_settings()
    assert s.port == 5200 and s.scope == "local"


def test_corrupt_settings_falls_back(isolated_settings, tmp_path):
    """launcher.json 被写坏（断电/手改）不能让软件起不来。"""
    (tmp_path / "launcher.json").write_text("{ this is not json", encoding="utf-8")
    s = isolated_settings.load_settings()
    assert s.port == 5055 and s.scope == "local"


def test_port_clamped(isolated_settings):
    s = isolated_settings.load_settings()
    assert isolated_settings.save_settings(
        isolated_settings.PortSettings(port=99999)).port == 65535
    assert isolated_settings.save_settings(
        isolated_settings.PortSettings(port=80)).port == 1024


def test_pick_free_port_skips_occupied(isolated_settings):
    pc = isolated_settings
    holder = socket.socket()
    holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    holder.bind(("0.0.0.0", 5177))
    holder.listen(1)
    try:
        assert pc.is_free(5177) is False
        port, note = pc.pick_free_port(5177)
        assert port > 5177 and "5177" in note
        assert pc.is_free(port) is True
    finally:
        holder.close()


def test_apply_rejects_reserved_and_keeps_old(isolated_settings):
    pc = isolated_settings
    pc.save_settings(pc.PortSettings(port=5150, scope="local"))
    reserved = sorted(pc._reserved())[0]
    res = pc.apply(reserved, "lan")
    assert res["ok"] is False and "保留" in res["message"]
    assert pc.load_settings().port == 5150          # 失败不改配置


def test_port_bump_is_visible_to_user():
    """端口顺延不能只写日志：面板要么有 port_note，要么弹过提示框。

    这条守的是「文档承诺 vs 实际行为」：使用说明写了「被占用会自动往后找」，
    用户如果不知道新端口，会照旧端口去访问/放行防火墙，等于白配置。
    """
    import inspect
    from server.launcher import panel as panel_mod

    src = inspect.getsource(panel_mod._boot)
    assert 'state["port_note"]' in src, "顺延后必须把说明存进 state，供面板显示"
    assert "_msgbox" in src, "顺延时应弹一次提示，避免用户不知情"
    # 面板 refresh 要把这个提示画出来
    assert "port_note" in inspect.getsource(panel_mod.WinPanel.refresh), \
        "refresh 未读取 port_note，用户在面板上看不到顺延结果"


def test_apply_same_port_allowed_while_running(isolated_settings):
    """运行中的端口本来就绑着，重新保存配置不该被判定为「被占用」。"""
    pc = isolated_settings
    holder = socket.socket()
    holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    holder.bind(("0.0.0.0", 5160))
    holder.listen(1)
    try:
        pc.save_settings(pc.PortSettings(port=5160, scope="lan"))
        res = pc.apply(5160, "lan", open_fw=False)
        assert res["ok"] is True and res["needs_restart"] is False
    finally:
        holder.close()


def test_apply_scope_change_marks_restart(isolated_settings):
    pc = isolated_settings
    pc.save_settings(pc.PortSettings(port=5170, scope="local"))
    res = pc.apply(5170, "lan", open_fw=False)
    assert res["ok"] is True and res["needs_restart"] is True
    assert res["settings"]["host"] == "0.0.0.0"


@pytest.mark.skipif(os.name == "nt", reason="该用例验证非 Windows 的降级行为")
def test_firewall_degrades_with_manual_command(isolated_settings):
    pc = isolated_settings
    res = pc.open_firewall(5055)
    assert res["ok"] is False
    assert "netsh advfirewall firewall add rule" in res["manual"]
    assert 'name="SmartLab TCP 5055"' in res["manual"]
    assert "delete rule" in pc.manual_command(5055, "close")


def test_firewall_state_shape(isolated_settings):
    st = isolated_settings.firewall_state(5055)
    assert st["rule"] == "SmartLab TCP 5055"
    assert isinstance(st["exists"], bool)


# ---------------------------------------------------------------- 接口
def test_system_status_requires_admin(student):
    assert student.get("/api/admin/system/status").status_code == 403


def test_system_status_shape(admin):
    r = admin.get("/api/admin/system/status")
    assert r.status_code == 200
    d = r.get_json()
    assert set(d) >= {"infer_mode", "model_api", "model_api_config", "port", "paths"}
    assert "state" in d["model_api"] and "base_url" in d["model_api"]
    assert "base_url" in d["model_api_config"] and "api_key" not in d["model_api_config"]
    assert "settings" in d["port"] and "firewall" in d["port"]


def test_port_check_suggests_alternative(admin):
    holder = socket.socket()
    holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    holder.bind(("0.0.0.0", 5188))
    holder.listen(1)
    try:
        r = admin.get("/api/admin/system/port/check?port=5188&scope=lan")
        d = r.get_json()
        assert d["free"] is False and d["suggested"] and d["suggested"] != 5188
    finally:
        holder.close()


def test_port_set_rejects_bad_input(admin):
    assert admin.post("/api/admin/system/port", json={"port": "abc"}).status_code == 400
    assert admin.post("/api/admin/system/port", json={"port": 70000}).status_code == 400
    assert admin.post("/api/admin/system/port", json={"port": 5055, "scope": "mars"}).status_code == 400


def test_port_set_persists(admin, isolated_settings):
    pc = isolated_settings
    pc.save_settings(pc.PortSettings(port=5055, scope="local"))
    r = admin.post("/api/admin/system/port", json={"port": 5321, "scope": "lan", "firewall_open": False})
    assert r.status_code == 200, r.get_json()
    assert pc.load_settings().port == 5321
    assert pc.load_settings().scope == "lan"


def test_lan_url_lists_ips(admin):
    d = admin.get("/api/admin/system/lan-url").get_json()
    assert d["port"] > 0 and isinstance(d["urls"], list)
    assert all(u.startswith("http://") for u in d["urls"])


# ---------------------------------------------------------------- 本地模型 API 接入
@pytest.fixture()
def isolated_modelapi(tmp_path, monkeypatch):
    """临时数据目录 + 干净的 VISION_* 环境，避免测试互相污染。"""
    monkeypatch.setenv("LAB_DATA_DIR", str(tmp_path))
    for k in ("VISION_BASE_URL", "VISION_MODEL", "VISION_API_KEY", "VISION_TIMEOUT"):
        monkeypatch.delenv(k, raising=False)
    from server.launcher import modelapi
    return modelapi


def test_model_api_config_roundtrip(isolated_modelapi):
    """页面保存的配置要落盘、能读回，并且立刻同步到环境变量。"""
    m = isolated_modelapi
    cfg = m.save_config({"base_url": "127.0.0.1:1234", "model": "qwen2.5-vl", "timeout": 30})
    assert cfg.base_url == "http://127.0.0.1:1234/v1"      # 补协议、补 /v1
    assert cfg.model == "qwen2.5-vl"

    again = m.load_config()
    assert again.base_url == cfg.base_url and again.model == cfg.model
    # 现取配置的调用方（vision_client）读的就是这里
    assert os.environ["VISION_BASE_URL"] == cfg.base_url
    assert os.environ["VISION_MODEL"] == "qwen2.5-vl"


def test_model_api_seeds_from_env_when_no_file(isolated_modelapi, monkeypatch):
    """还没有 model_api.json 时，用 .env / 环境变量做种子（老部署平滑迁移）。"""
    m = isolated_modelapi
    monkeypatch.setenv("VISION_BASE_URL", "http://127.0.0.1:11434/v1")
    monkeypatch.setenv("VISION_MODEL", "llava")
    cfg = m.load_config()
    assert cfg.base_url == "http://127.0.0.1:11434/v1" and cfg.model == "llava"
    assert not os.path.isfile(m.config_path()), "只读状态不该凭空写出配置文件"


def test_model_api_rejects_bad_url(isolated_modelapi):
    m = isolated_modelapi
    for bad in ("", "ftp://127.0.0.1/v1", "http:// bad url", "not a url"):
        with pytest.raises(ValueError):
            m.save_config({"base_url": bad})
    with pytest.raises(ValueError):
        m.save_config({"base_url": "http://127.0.0.1:1234/v1", "timeout": 9999})


def test_model_api_key_never_echoed(isolated_modelapi):
    """密钥只回报「已设置」，任何接口都不能回传明文。"""
    m = isolated_modelapi
    m.save_config({"base_url": "http://127.0.0.1:1234/v1", "api_key": "sk-secret"})
    assert m.load_config().public().get("api_key") is None
    assert m.load_config().public()["api_key_set"] is True
    # 空字符串 = 保持原值
    m.save_config({"base_url": "http://127.0.0.1:1234/v1", "api_key": ""})
    assert m.load_config().api_key == "sk-secret"
    m.save_config({"base_url": "http://127.0.0.1:1234/v1", "clear_api_key": True})
    assert m.load_config().api_key == ""


def _fake_openai_server(payload_models):
    """起一个只响应 /v1/models 的最小 HTTP 服务，模拟本地模型 API。"""
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class H(BaseHTTPRequestHandler):
        def do_GET(self):                                  # noqa: N802
            if self.path.rstrip("/").endswith("/models"):
                body = json.dumps({"data": [{"id": m} for m in payload_models]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_error(404)

        def log_message(self, *a):                          # 静音
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


def test_model_api_probe_ready_and_auto_model(isolated_modelapi):
    m = isolated_modelapi
    srv, port = _fake_openai_server(["qwen2.5-vl:7b", "llava"])
    try:
        m.save_config({"base_url": f"http://127.0.0.1:{port}"})
        st = m.status(force=True)
        assert st["state"] == "ready"
        assert st["models"] == ["qwen2.5-vl:7b", "llava"]
        # 没填模型名时，用接口上报的第一个
        assert m.resolved_model() == "qwen2.5-vl:7b"
    finally:
        srv.shutdown()


def test_model_api_probe_unreachable(isolated_modelapi):
    """接口没起时必须给出可读原因，而不是抛异常把请求打 500。"""
    m = isolated_modelapi
    srv, port = _fake_openai_server([])
    srv.shutdown()
    srv.server_close()
    m.save_config({"base_url": f"http://127.0.0.1:{port}"})
    st = m.status(force=True)
    assert st["state"] in ("unreachable", "unconfigured")
    assert st["message"]


def test_model_api_endpoints(admin, isolated_modelapi):
    """图形化接入的接口口径：保存 / 读取 / 测试连接。"""
    r = admin.put("/api/admin/system/model-api",
                  json={"base_url": "127.0.0.1:1234", "model": "qwen2.5-vl"})
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["config"]["base_url"] == "http://127.0.0.1:1234/v1"

    got = admin.get("/api/admin/system/model-api").get_json()
    assert got["config"]["model"] == "qwen2.5-vl"

    # 地址非法 → 400 而不是 500
    assert admin.put("/api/admin/system/model-api", json={"base_url": ""}).status_code == 400

    # 测试连接：指向一个必然连不上的端口，也必须返回结构化结果
    t = admin.post("/api/admin/system/model-api/test", json={"base_url": "http://127.0.0.1:1/v1"})
    assert t.status_code == 200
    assert t.get_json()["ok"] is False
    assert t.get_json()["status"]["state"] in ("unreachable", "unconfigured")


def test_system_status_requires_admin_for_model_api(student):
    assert student.put("/api/admin/system/model-api", json={"base_url": "x"}).status_code == 403


# ---------------------------------------------------------------- 版本号一致性
def test_app_version_is_single_source():
    """版本号只能有一个来源。

    踩过的坑：`/api/health` 里写的是 `app.config.get("APP_VERSION", "2.1.0")`，
    而没有任何代码往 config 里写这个键 —— 于是兜底值悄悄生效，接口长期返回 2.1.0，
    面板显示的却是另一个数。这种「兜底值顶替真实值」的陈旧信息在打包交付时特别误导人。
    现在规定：后端包根定义一次，health 与面板都读它。
    """
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "server"
    init_src = (root / "__init__.py").read_text(encoding="utf-8")
    m = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', init_src, re.M)
    assert m, "server/__init__.py 必须定义 APP_VERSION"
    version = m.group(1)
    assert re.match(r"^\d+\.\d+\.\d+$", version), f"版本号格式不对: {version}"

    # health 不许再写兜底字面量
    obs = (root / "observability.py").read_text(encoding="utf-8")
    assert 'app.config.get("APP_VERSION"' not in obs, "health 不应再用 config 兜底值"
    assert "from . import APP_VERSION" in obs

    # 面板不许自己再定义一份
    panel = (root / "launcher" / "panel.py").read_text(encoding="utf-8")
    assert not re.search(r'^APP_VERSION\s*=', panel, re.M), "面板应引用后端包根的常量，不要重复定义"
    assert "from .. import APP_VERSION" in panel

    # 文档里标的版本要与代码一致（避免又出现「文档写 2.2、程序跑 2.1」）
    for doc in ("README.md", "交付说明.md"):
        p = Path(__file__).resolve().parents[2] / doc
        if p.exists():
            text = p.read_text(encoding="utf-8")
            assert version in text, f"{doc} 未写当前版本号 {version}"


# ---------------------------------------------------------------- 启动脚本
def test_mac_script_exists_and_is_executable():
    """macOS 启动脚本必须存在且可执行，并且不含 `hostname -I`（macOS 没有这个参数）。"""
    from pathlib import Path

    p = Path(__file__).resolve().parents[2] / "scripts" / "mac.sh"
    assert p.exists(), "缺少 scripts/mac.sh"
    assert os.access(p, os.X_OK), "scripts/mac.sh 需要可执行权限"
    src = p.read_text(encoding="utf-8")
    # 只扫真实代码行：注释里说明「为什么不用 hostname -I」是合理的
    code = "\n".join(
        line for line in src.splitlines() if not line.lstrip().startswith("#")
    )
    assert "hostname -I" not in code, "macOS 的 hostname 不支持 -I，请用 Python 取出口网卡地址"
    # 启动必须在 backend/ 里（-m server 依赖 cwd）；实际是用 heredoc 载入 .env 后再 exec
    assert "\ncd backend\n" in src
    assert '"-m", "server"' in src


def test_no_engine_process_left():
    """本地推理已改为「接一个模型 API」，仓库里不该再有引擎子进程管理代码。

    这条是防回归：引擎托管会 Popen 外部二进制、扫 engine/ 目录、下载权重，
    与「图形化填一个地址」的形态互斥，两套逻辑并存时排障成本极高。
    """
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "server"
    assert not (root / "launcher" / "engine.py").exists(), "engine.py 应已移除"
    src = "\n".join(p.read_text(encoding="utf-8") for p in root.rglob("*.py"))
    for dead in ("find_server_binary", "download_model_async", "LAB_ENGINE_CMD"):
        assert dead not in src, f"不应再出现引擎托管相关的 {dead}"
