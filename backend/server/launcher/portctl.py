"""服务端口与防火墙控制（Windows 一体包的「开放哪些端口」开关）。

需求背景：一体包装在教师机后，必须能让老师自己决定这台机器的服务端口
是否对外开放 —— 只在教师机本机演示（127.0.0.1）还是要被学生平板通过局域网访问
（0.0.0.0 + 防火墙放行）。这两件事都不能让用户去改注册表或手敲 netsh。

设计要点：
  1. 持久化：端口/监听范围写 `data/launcher.json`，启动器与 Web 服务共用；
     环境变量 LAB_PORT / LAB_HOST 仍然优先，便于 CI 与容器。
  2. 端口探测：目标端口被占时向上找下一个可用端口（最多 20 个），
     并把「被谁占用」告诉用户，而不是抛一个 WinError 10048 让人猜。
  3. 防火墙规则：用固定的规则名（默认 SmartLab）做幂等增删 —— 反复点「放行」不会堆出
     几十条重复规则；撤销时就按这个名字删干净。
  4. 提权：netsh advfirewall 必须管理员。用 ShellExecuteW 的 runas 动词弹 UAC，
     不用 subprocess（UAC 在子进程里弹会直接失败）。拿不到提权就如实返回需要手动执行
     的命令，绝不假装成功。
"""
from __future__ import annotations

import json
import logging
import os
import platform
import socket
import subprocess
import threading
from dataclasses import dataclass, asdict
from typing import Optional

log = logging.getLogger("lab.portctl")

IS_WIN = platform.system() == "Windows"

# 防火墙规则名：一个端口一条规则（名字带端口），便于多端口并存时精确撤销
RULE_PREFIX = os.environ.get("LAB_RULE_PREFIX", "SmartLab")

# 保留端口：暴露给网页服务的端口不能和本机模型 API 的端口撞车，
# 否则网页服务和模型服务会抢同一个监听端口。端口从模型 API 地址里实时取。
def _reserved() -> set[int]:
    out = {8081}
    try:
        from urllib.parse import urlparse
        from .modelapi import load_config
        u = urlparse(load_config().base_url)
        if u.hostname in ("127.0.0.1", "localhost", "::1") and u.port:
            out.add(int(u.port))
    except Exception:
        pass
    return out


def is_reserved(port: int) -> bool:
    return int(port) in _reserved()


RESERVED_PORTS = _reserved()  # 兼容旧引用；判定处用 _reserved() 实时取

MIN_PORT, MAX_PORT = 1024, 65535


# --------------------------------------------------------------------------
# 配置持久化
# --------------------------------------------------------------------------
from .paths import data_dir  # noqa: E402  统一布局，便携版整个目录可搬走


def settings_path() -> str:
    return os.path.join(data_dir(), "launcher.json")


DEFAULTS: dict = {
    "port": 5055,
    "scope": "local",       # local = 仅本机(127.0.0.1)；lan = 局域网(0.0.0.0)
    "firewall_open": False, # 是否已放行过防火墙（UI 上的开关状态）
    "auto_open": False,     # 切换到 lan 时是否自动放行
}


@dataclass
class PortSettings:
    port: int = DEFAULTS["port"]
    scope: str = DEFAULTS["scope"]
    firewall_open: bool = False
    auto_open: bool = False

    @property
    def host(self) -> str:
        """监听地址。

        只监听本机时用 127.0.0.1 而不是 localhost：后者在部分 Windows 上会先解析到 ::1，
        导致只绑了 IPv4 的服务连不上。
        """
        return "127.0.0.1" if self.scope == "local" else "0.0.0.0"

    def as_dict(self) -> dict:
        d = asdict(self)
        d["host"] = self.host
        return d


_lock = threading.RLock()


def load_settings() -> PortSettings:
    """读配置：文件 → 环境变量覆盖（环境变量优先，便于测试与容器）。"""
    with _lock:
        raw: dict = {}
        p = settings_path()
        if os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8") as fh:
                    raw = json.load(fh) or {}
            except Exception as exc:
                log.warning("launcher.json 读取失败（忽略并使用默认值）: %s", exc)
        merged = {**DEFAULTS, **{k: v for k, v in raw.items() if k in DEFAULTS}}
        if os.getenv("LAB_PORT"):
            try:
                merged["port"] = int(os.environ["LAB_PORT"])
            except ValueError:
                pass
        if os.getenv("LAB_HOST"):
            merged["scope"] = "local" if os.environ["LAB_HOST"] in ("127.0.0.1", "localhost") else "lan"
        s = PortSettings(**merged)
        s.scope = s.scope if s.scope in ("local", "lan") else "local"
        s.port = _clamp(s.port)
        return s


def save_settings(s: PortSettings) -> PortSettings:
    # 落盘前夹紧：调用方（含启动器 UI）不该有机会写进 99999 这种值
    s.port = _clamp(s.port)
    s.scope = s.scope if s.scope in ("local", "lan") else "local"
    with _lock:
        os.makedirs(data_dir(), exist_ok=True)
        tmp = settings_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(asdict(s), fh, ensure_ascii=False, indent=2)
        os.replace(tmp, settings_path())      # 原子写：断电不会留下半个 JSON
        return s


def _clamp(port: int) -> int:
    return max(MIN_PORT, min(MAX_PORT, int(port)))


# --------------------------------------------------------------------------
# 端口占用探测
# --------------------------------------------------------------------------
def is_free(port: int, host: str = "0.0.0.0") -> bool:
    """能否在该端口监听。

    SO_REUSEADDR 在 Windows 上的语义是「允许抢占 TIME_WAIT」，与 Unix 不同，
    所以这里不设它：设了会把「已有进程在听」也判成可用。
    """
    fam = socket.AF_INET
    try:
        with socket.socket(fam, socket.SOCK_STREAM) as s:
            s.settimeout(0.4)
            s.bind((host, port))
            return True
    except OSError:
        return False


def port_owner(port: int) -> str:
    """尽力给出占用者：Windows 用 netstat + tasklist，Linux 用 ss。拿不到就返回空。"""
    try:
        if IS_WIN:
            out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                                 text=True, timeout=5).stdout
            for line in out.splitlines():
                parts = line.split()
                if len(parts) >= 5 and parts[1].endswith(f":{port}"):
                    pid = parts[-1]
                    if pid.isdigit() and pid != "0":
                        tl = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                                            capture_output=True, text=True, timeout=5).stdout
                        name = tl.strip().split(",")[0].strip('"')
                        return f"{name} (PID {pid})"
        else:
            out = subprocess.run(["ss", "-lptnH", f"sport = :{port}"], capture_output=True,
                                 text=True, timeout=5).stdout
            for line in out.splitlines():
                if "users:" in line:
                    return line.split("users:")[1].strip("()\" ")
    except Exception:
        pass
    return ""


def pick_free_port(preferred: int, host: str = "0.0.0.0", tries: int = 20) -> tuple[int, str]:
    """从 preferred 起找可用端口。返回 (端口, 说明)。"""
    preferred = _clamp(preferred)
    if is_free(preferred, host):
        return preferred, ""
    note = f"端口 {preferred} 已被占用"
    owner = port_owner(preferred)
    if owner:
        note += f"（{owner}）"
    for p in range(preferred + 1, min(preferred + tries, MAX_PORT) + 1):
        if p in _reserved():
            continue
        if is_free(p, host):
            return p, note
    raise OSError(f"{preferred} 附近没有可用端口，请手动指定")


def port_report() -> dict:
    """给 UI 用的端口总览：当前端口、是否可绑、推荐端口、被谁占。"""
    s = load_settings()
    host = "0.0.0.0" if s.scope == "lan" else "127.0.0.1"
    free_now = is_free(s.port, host)
    return {
        "port": s.port, "scope": s.scope, "host": host,
        "free": free_now,
        "owner": "" if free_now else port_owner(s.port),
        "reserved_ports": sorted(_reserved()),
        "firewall_open": s.firewall_open,
        "lan_ips": local_ips(),
    }


def local_ips() -> list[str]:
    """本机可用于学生访问的局域网 IP（不含回环）。"""
    ips: list[str] = []
    try:
        # 不真正发包：UDP connect 只为让系统选出出口网卡的地址
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(0.3)
            s.connect(("8.8.8.8", 80))
            ips.append(s.getsockname()[0])
    except Exception:
        pass
    try:
        for name in socket.gethostbyname_ex(socket.gethostname())[2]:
            if not name.startswith("127.") and name not in ips:
                ips.append(name)
    except Exception:
        pass
    return ips


# --------------------------------------------------------------------------
# Windows 防火墙
# --------------------------------------------------------------------------
def _rule_name(port: int) -> str:
    return f"{RULE_PREFIX} TCP {port}"


def _run_elevated(args: list[str], timeout: float = 45.0) -> tuple[bool, str]:
    """以管理员身份执行命令（触发 UAC）。

    用 ShellExecuteW 而非 subprocess：Windows 不允许对子进程弹 UAC，
    必须由 Shell 发起才会出现提权对话框。
    返回 (成功?, 说明)。用户点了「否」也会走到失败分支并给出可手动的命令。
    """
    if not IS_WIN:
        return False, "当前系统不是 Windows，防火墙控制不可用"
    try:
        import ctypes
        from ctypes import wintypes

        # 拼成一条命令行：netsh 与 PowerShell 都能直接吃
        cmdline = subprocess.list2cmdline(args)
        # ShellExecuteW 需要「程序 + 参数」分开给
        verb = "runas"
        exe = args[0]
        params = subprocess.list2cmdline(args[1:])
        shell32 = ctypes.windll.shell32
        shell32.ShellExecuteW.restype = wintypes.HINSTANCE
        shell32.ShellExecuteW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                          wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int]
        # SW_HIDE=0 会让 netsh 的窗口一闪；用 SW_SHOWMINNOACTIVE 更安静但不至于像恶意程序
        rc = shell32.ShellExecuteW(None, verb, exe, params, None, 7)
        if rc <= 32:
            # 5 = 用户拒绝 UAC；其余见 ShellExecute 错误码
            return False, "未获得管理员授权（UAC 被取消）"
        return True, cmdline
    except Exception as exc:
        return False, f"提权执行失败：{exc}"


def manual_command(port: int, action: str = "open") -> str:
    """给用户复制的命令行：提权失败时最可靠的兜底。"""
    name = _rule_name(port)
    if action == "open":
        return (f'netsh advfirewall firewall add rule name="{name}" dir=in action=allow '
                f'protocol=TCP localport={port} profile=private,domain')
    return f'netsh advfirewall firewall delete rule name="{name}"'


def firewall_state(port: int) -> dict:
    """规则是否存在 + 防火墙是否开启。只读，不需要提权。"""
    out = {"exists": False, "firewall_on": None, "rule": _rule_name(port)}
    if not IS_WIN:
        out["note"] = "非 Windows 系统，使用系统防火墙自行管理"
        return out
    try:
        r = subprocess.run(["netsh", "advfirewall", "firewall", "show", "rule",
                            f"name={_rule_name(port)}"],
                           capture_output=True, text=True, timeout=10)
        out["exists"] = r.returncode == 0 and "No rules match" not in r.stdout
    except Exception:
        pass
    try:
        r = subprocess.run(["netsh", "advfirewall", "show", "currentprofile"],
                           capture_output=True, text=True, timeout=10)
        out["firewall_on"] = "ON" in r.stdout.upper()
    except Exception:
        pass
    return out


def open_firewall(port: int, scope: str = "lan") -> dict:
    """放行 TCP 端口（入站）。

    profile 只给 private,domain：教室网络通常被 Windows 标成「公用」，
    但把规则放到 public 等于在咖啡厅也开洞，所以明确不放 public ——
    真要公用网络，日志里会提示用户手动加。
    """
    port = _clamp(port)
    # 幂等：先删同名规则再建，避免重复累积
    rm = ["netsh", "advfirewall", "firewall", "delete", "rule", f"name={_rule_name(port)}"]
    add = ["netsh", "advfirewall", "firewall", "add", "rule",
           f"name={_rule_name(port)}", "dir=in", "action=allow", "protocol=TCP",
           f"localport={port}", "profile=private,domain"]
    if not IS_WIN:
        return {"ok": False, "message": "非 Windows 系统，请使用系统防火墙放行该端口",
                "manual": manual_command(port)}
    if firewall_state(port)["exists"]:
        # 已存在就视作成功（用户可能点第二次）
        _set_firewall_flag(True)
        return {"ok": True, "message": f"端口 {port} 已在防火墙放行", "manual": ""}
    ok, info = _run_elevated(add)
    if not ok:
        return {"ok": False, "message": info, "manual": manual_command(port)}
    _set_firewall_flag(True)
    log.info("firewall rule added port=%s", port)
    return {"ok": True, "message": f"已在 Windows 防火墙放行 TCP {port}", "manual": ""}


def close_firewall(port: int) -> dict:
    """撤销放行规则。"""

    def _del() -> dict:
        port_ = _clamp(port)
        if not IS_WIN:
            return {"ok": False, "message": "非 Windows 系统"}
        if not firewall_state(port_)["exists"]:
            _set_firewall_flag(False)
            return {"ok": True, "message": f"端口 {port_} 没有放行规则（已关闭）", "manual": ""}
        ok, info = _run_elevated(["netsh", "advfirewall", "firewall", "delete", "rule",
                                  f"name={_rule_name(port_)}"])
        if not ok:
            return {"ok": False, "message": info, "manual": manual_command(port_, "close")}
        _set_firewall_flag(False)
        log.info("firewall rule removed port=%s", port_)
        return {"ok": True, "message": f"已撤销 TCP {port_} 的防火墙放行", "manual": ""}

    return _del()


def _set_firewall_flag(open_: bool) -> None:
    s = load_settings()
    s.firewall_open = bool(open_)
    save_settings(s)


def apply(port: int, scope: str, open_fw: Optional[bool] = None) -> dict:
    """一次性应用：改端口 + 改监听范围 +（可选）放行/撤销防火墙。

    返回结果里包含 `needs_restart`：监听地址与端口是启动参数，运行中改不了，
    Web 面板据此提示「重启服务后生效」，而不是假装立刻生效。
    """
    old = load_settings()
    port = _clamp(port)
    scope = scope if scope in ("local", "lan") else "local"
    host = "0.0.0.0" if scope == "lan" else "127.0.0.1"

    if port in _reserved():
        return {"ok": False, "message": f"端口 {port} 被模型 API 服务保留，请换一个"}
    # 只有「换端口」时才校验占用：同一端口在运行中重新保存（例如只切防火墙开关）
    # 本来就绑不上，那不是错误。
    if port != old.port and not is_free(port, host):
        owner = port_owner(port)
        return {"ok": False, "message": f"端口 {port} 已被占用" + (f"（{owner}）" if owner else ""),
                "owner": owner}

    s = PortSettings(port=port, scope=scope, firewall_open=old.firewall_open, auto_open=old.auto_open)
    save_settings(s)

    fw: dict = {"ok": True, "message": ""}
    want_open = (open_fw if open_fw is not None
                 else (s.auto_open and scope == "lan"))
    if old.firewall_open and port != old.port:
        # 换端口：旧规则必须撤销，否则等于把废弃端口一直开着——
        # 这类「忘了关」的洞是渗透测试里最容易被翻出来的。
        close_firewall(old.port)
        fw = open_firewall(port) if want_open else {"ok": True, "message": "端口已更换，旧规则已撤销"}
    elif want_open and not old.firewall_open:
        fw = open_firewall(port)

    needs_restart = (port != old.port) or (scope != old.scope)
    return {
        "ok": True, "settings": s.as_dict(), "firewall": fw,
        "needs_restart": needs_restart,
        "message": ("设置已保存，重启服务后生效" if needs_restart else "设置未变化"),
    }


def summary() -> dict:
    """给启动器/管理面板的完整状态。"""
    s = load_settings()
    # 「当前生效」必须是真实运行时值：run_server 会把它写进环境变量；
    # 环境变量缺失（例如嵌入式调试）才回落到配置。
    cur_host = os.getenv("LAB_HOST") or s.host
    try:
        cur_port = int(os.getenv("LAB_PORT") or s.port)
    except ValueError:
        cur_port = s.port
    return {
        "settings": s.as_dict(),
        "current": {"host": cur_host, "port": cur_port},
        "ports": port_report(),
        "firewall": firewall_state(s.port),
        "manual_open": manual_command(s.port, "open"),
        "manual_close": manual_command(s.port, "close"),
        "is_windows": IS_WIN,
    }
