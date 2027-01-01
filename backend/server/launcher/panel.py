"""便携版启动器：后台服务 + 纯 Win32 控制面板（零第三方依赖）。

为什么不用 tkinter：
  便携版要求「拷到任何一台 Windows 都能跑」。tkinter 依赖同目录下的 tcl/tk 数据
  和若干 DLL，打包时容易缺；改用 ctypes 直接调 user32/comctl32 后，面板只依赖
  Windows 自带的 DLL，PyInstaller 一定能打进去，也不会因为缺资源而白屏。

为什么自绘而不是用 .rc 资源文件：
  .rc 需要 Windows 专用的编译步骤，Linux/CI 上无法验证；自绘用 listbox 承载
  各项状态与按钮，跨平台可跑（Linux 下无窗口，用 --cli 模式）。

线程模型：
  Web 服务跑在后台线程；UI 只在主线程。后台线程要改界面时只能往队列里塞
  `(动作, 参数)`，由主线程的定时器取出执行 —— Win32 窗口句柄不是线程安全的。
"""
from __future__ import annotations

import ctypes
import logging
import os
import platform
import queue
import socket
import sys
import threading
import time
import webbrowser
from typing import Callable, Optional

from . import config as config_mod
from . import paths

IS_WIN = platform.system() == "Windows"
log = logging.getLogger("lab.launcher")

APP_TITLE = "智能实验教学系统 · 服务端"
# 版本号唯一来源在后端包根，避免面板与 /api/health 各写一份
from .. import APP_VERSION  # noqa: E402


# --------------------------------------------------------------------------
# 单实例
# --------------------------------------------------------------------------
class SingleInstance:
    """同名实例只允许一个。Windows 用命名互斥体，其它平台用本地端口锁。"""

    def __init__(self, name: str = "SmartLab.Server") -> None:
        self.name = name
        self._handle = None
        self._sock: Optional[socket.socket] = None

    def acquire(self) -> bool:
        if IS_WIN:
            try:
                from ctypes import wintypes

                k32 = ctypes.windll.kernel32
                k32.CreateMutexW.restype = wintypes.HANDLE
                try:
                    user = os.getlogin()
                except OSError:
                    user = str(os.getpid())
                h = k32.CreateMutexW(None, True, f"Global\\{self.name}.{user}")
                if k32.GetLastError() == 183:              # ERROR_ALREADY_EXISTS
                    return False
                self._handle = h
                return True
            except Exception:
                pass                                        # 降级为端口锁
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", 5099))
            s.listen(1)
            self._sock = s
            return True
        except OSError:
            return False

    def release(self) -> None:
        if self._handle is not None:
            try:
                ctypes.windll.kernel32.CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None


# --------------------------------------------------------------------------
# 服务线程
# --------------------------------------------------------------------------
class ServerThread(threading.Thread):
    """在后台线程里跑 WSGI/Socket.IO。

    单进程而非再 spawn 一个解释器：onedir 包再起子进程要多一份内存，
    教室场景单台教师机只服务一个班，单进程足够。
    """

    def __init__(self, port: int, host: str, boot: dict | None = None) -> None:
        super().__init__(name="lab-server", daemon=True)
        self.port, self.host = port, host
        self.boot = boot or {}
        self.error: str = ""
        self.log_file = ""

    def run(self) -> None:
        # 配置必须在「导入 server」之前注入，而且只做一次：
        # server 在 import 阶段就建好 app 并读环境变量，晚一步就全是默认值。
        if not self.boot:
            self.boot = config_mod.bootstrap()
        self.log_file = setup_file_logging()
        # 文件日志是这一份服务的唯一留痕：一旦换过端口，就把实际端口写进去，
        # 否则「日志说 5055、实际在 5056」会让人排查半天
        log.info("服务端口 %s，监听 %s，配置 %s", self.port, self.host,
                 os.environ.get("LAB_DATA_DIR", ""))

        try:
            os.environ["LAB_HOST"] = self.host
            os.environ["LAB_PORT"] = str(self.port)
            # 无控制台打包后 stdout 是 None，werkzeug 一 print 就炸；接到日志文件上
            log_to_file = open(self.log_file, "a", encoding="utf-8", buffering=1)
            sys.stdout = sys.stdout or log_to_file
            sys.stderr = sys.stderr or log_to_file

            from server import app
            from server.ws import HAS_SOCKETIO, socketio

            if HAS_SOCKETIO and socketio is not None:
                socketio.run(app, host=self.host, port=self.port,
                             allow_unsafe_werkzeug=True, debug=False, use_reloader=False)
            else:
                app.run(host=self.host, port=self.port, debug=False, threaded=True)
        except OSError as exc:
            self.error = f"端口 {self.port} 无法监听：{exc}"
            log.error("server bind failed: %s", exc)
        except Exception as exc:                          # pragma: no cover
            self.error = str(exc)
            log.exception("server crashed")


_LOGGING_READY = False


def setup_file_logging() -> str:
    """把日志同时写到 logs/app.log（按大小轮转），返回文件路径。

    便携版没有控制台，文件日志是唯一能事后排查的东西，所以默认就开。
    """
    global _LOGGING_READY
    path = os.path.join(paths.logs_dir(), "app.log")
    if _LOGGING_READY:
        return path
    from logging.handlers import RotatingFileHandler

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    try:
        fh = RotatingFileHandler(path, maxBytes=4 * 1024 * 1024, backupCount=3,
                                 encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        root.addHandler(fh)
        _LOGGING_READY = True
    except OSError as exc:
        log.warning("无法写日志文件 %s：%s", path, exc)
    return path


def wait_port(host: str, port: int, timeout: float = 25.0) -> bool:
    probe = "127.0.0.1" if host == "0.0.0.0" else host
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection((probe, port), timeout=1.0):
                return True
        except OSError:
            time.sleep(0.3)
    return False


# --------------------------------------------------------------------------
# Win32 薄封装（只用到 user32 / comctl32 / shell32 的十几个函数）
# --------------------------------------------------------------------------
if IS_WIN:
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    comctl32 = ctypes.windll.comctl32
    shell32 = ctypes.windll.shell32
    kernel32 = ctypes.windll.kernel32

    WS_OVERLAPPEDWINDOW = 0x00CF0000
    WS_CHILD, WS_VISIBLE = 0x40000000, 0x10000000
    WS_VSCROLL, WS_BORDER, WS_TABSTOP = 0x00200000, 0x00800000, 0x00010000
    LBS_NOTIFY, LBS_NOINTEGRALHEIGHT = 0x0001, 0x0100
    ES_AUTOHSCROLL, ES_READONLY = 0x0080, 0x0800
    BS_PUSHBUTTON, BS_GROUPBOX = 0x0000, 0x0007
    BS_AUTORADIOBUTTON = 0x0009
    BM_SETCHECK, BM_GETCHECK = 0x00F1, 0x00F0
    LB_RESETCONTENT, LB_ADDSTRING, LB_SETCURSEL = 0x0184, 0x0180, 0x0186
    WM_COMMAND, WM_CLOSE, WM_SETFONT, WM_DESTROY = 0x0111, 0x0010, 0x0030, 0x0002
    WM_TIMER, WM_NOTIFY = 0x0113, 0x004E
    WM_GETMINMAXINFO = 0x0024
    SW_SHOWNORMAL, SW_SHOWMINNOACTIVE = 1, 7
    MB_OK, MB_ICONWARNING, MB_ICONERROR, MB_ICONINFORMATION = 0, 0x30, 0x10, 0x40
    MB_YESNO, IDYES = 0x4, 6
    CF_UNICODETEXT, GMEM_MOVEABLE = 13, 0x0002
    COLOR_WINDOW = 5
    DEFAULT_GUI_FONT = 17
    SM_CXSCREEN, SM_CYSCREEN = 0, 1

    WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_longlong, wintypes.HWND, wintypes.UINT,
                                 wintypes.WPARAM, wintypes.LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [("style", wintypes.UINT),
                    ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HANDLE),
                    ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR),
                    ("lpszClassName", wintypes.LPCWSTR)]


def _msgbox(text: str, title: str = APP_TITLE, flags: int = 0x40) -> int:
    if not IS_WIN:
        print(f"[{title}] {text}")
        return 1
    return user32.MessageBoxW(None, text, title, flags)


class WinPanel:
    """控制面板（纯 Win32）。

    交互设计：左侧一个列表承载「状态 + 地址」，下面一排按钮。
    不用自绘列表控件，是因为 listbox 够用且对高 DPI、键盘操作都天然友好。
    """

    # 控件 ID
    ID_LIST = 1001
    ID_PORT = 1002
    ID_RADIO_LOCAL = 1003
    ID_RADIO_LAN = 1004
    ID_BTN_OPEN, ID_BTN_CLOSE, ID_BTN_APPLY = 1010, 1011, 1012
    ID_BTN_WEB, ID_BTN_COPY = 1013, 1014
    ID_BTN_LOGS, ID_BTN_QUIT = 1030, 1031
    ID_TIMER = 1

    def __init__(self, portctl, modelapi_mod, state: dict) -> None:
        self.portctl = portctl
        self.modelapi_mod = modelapi_mod
        self.state = state
        self.hwnd = None
        self._ctl: dict[int, int] = {}
        self._queue: "queue.Queue[Callable[[], None]]" = queue.Queue()
        self._wndproc_ref = None          # 必须持有引用，否则回调会被回收
        self._closing = False

    # ---------------- 工具 ----------------
    def post(self, fn: Callable[[], None]) -> None:
        """线程安全地把动作投递给 UI 线程。"""
        self._queue.put(fn)

    def _text(self, cid: int, value: str) -> None:
        self.post(lambda: user32.SetWindowTextW(self._ctl[cid], value))

    def _mk(self, cls: str, text: str, style: int, x: int, y: int, w: int, h: int,
            cid: int, parent=None) -> int:
        hwnd = user32.CreateWindowExW(
            0, cls, text, style, x, y, w, h,
            parent or self.hwnd, ctypes.c_void_p(cid),
            kernel32.GetModuleHandleW(None), None)
        self._ctl[cid] = hwnd
        user32.SendMessageW(hwnd, WM_SETFONT,
                            user32.GetStockObject(DEFAULT_GUI_FONT), 1)
        return hwnd

    # ---------------- 业务动作 ----------------
    def _apply(self) -> None:
        try:
            port = int(self._get_text(self.ID_PORT))
        except (TypeError, ValueError):
            _msgbox("端口必须是 1024-65535 之间的数字", flags=MB_ICONERROR)
            return
        scope = "local" if user32.SendMessageW(self._ctl[self.ID_RADIO_LOCAL], BM_GETCHECK, 0, 0) == 1 else "lan"
        res = self.portctl.apply(port, scope)
        if not res.get("ok"):
            _msgbox(res.get("message", "设置失败"), flags=MB_ICONERROR)
            return
        if res.get("needs_restart"):
            _msgbox("设置已保存。请退出后重新打开程序，新端口才会生效。\n"
                    "（进程内的 Web 服务无法平滑换端口，这里不做假热切换。）",
                    flags=MB_ICONINFORMATION)

    def _get_text(self, cid: int) -> str:
        n = user32.GetWindowTextLengthW(self._ctl[cid])
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(self._ctl[cid], buf, n + 1)
        return buf.value

    def _firewall(self, open_it: bool) -> None:
        try:
            port = int(self._get_text(self.ID_PORT))
        except ValueError:
            _msgbox("端口无效", flags=MB_ICONERROR)
            return
        cb = self.portctl.open_firewall if open_it else self.portctl.close_firewall
        res = cb(port)
        if not res.get("ok"):
            msg = res.get("message", "")
            manual = res.get("manual")
            if manual:
                msg += "\n\n可在「管理员身份」的命令提示符里执行：\n" + manual
            _msgbox(msg, flags=MB_ICONWARNING)

    def _copy_first_url(self) -> None:
        urls = self.portctl.summary().get("ports", {}).get("lan_ips") or []
        port = self.state.get("port") or self.portctl.load_settings().port
        text = f"http://{urls[0]}:{port}" if urls else f"http://127.0.0.1:{port}"
        if not IS_WIN:
            print(text)
            return
        if not user32.OpenClipboard(self.hwnd):
            return
        try:
            user32.EmptyClipboard()
            data = (text + "\0").encode("utf-16-le")
            h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
            p = kernel32.GlobalLock(h)
            ctypes.memmove(p, data, len(data))
            kernel32.GlobalUnlock(h)
            user32.SetClipboardData(CF_UNICODETEXT, h)
        finally:
            user32.CloseClipboard()

    def _confirm_quit(self) -> None:
        # 从 WM_CLOSE 进来时窗口还活着；从「退出」按钮进来时也一样。
        # 用独立的 MessageBeep 之外不再弹二次确认以外的窗口，避免对话框套娃。
        if _msgbox("退出将停止网页服务，学生端会断开。确定退出？", flags=MB_YESNO | MB_ICONINFORMATION) == IDYES:
            self._closing = True
            user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)

    # ---------------- 刷新 ----------------
    def refresh(self) -> None:
        try:
            data = self.portctl.summary()
        except Exception as exc:                     # 配置损坏也不该让面板崩
            log.warning("port summary failed: %s", exc)
            data = {}
        s = data.get("settings", {})
        fw = data.get("firewall", {})
        ips = (data.get("ports") or {}).get("lan_ips") or []
        running = bool(self.state.get("server") and self.state["server"].is_alive())
        port = self.state.get("port") or s.get("port")

        try:
            cfg = self.modelapi_mod.load_config()
            st = self.modelapi_mod.status()
        except Exception:
            cfg, st = None, {}
        api_map = {"ready": "✓ 已连接", "unreachable": "× 连不上",
                   "unconfigured": "○ 未配置", "unknown": "… 检测中"}

        lines = [
            f"程序版本    {APP_VERSION}",
            f"程序目录    {paths.app_root()}",
            "",
            f"服务状态    {'● 运行中' if running else '○ 已停止'}",
            f"访问地址    http://127.0.0.1:{port}",
            f"监听范围    {'局域网（学生可连接）' if s.get('scope') == 'lan' else '仅本机'}",
            f"防火墙      {'已放行 TCP ' + str(s.get('port')) if fw.get('exists') else '未放行'}",
        ]
        if ips:
            lines.append("局域网地址  " + "    ".join(f"http://{ip}:{port}" for ip in ips[:4]))
        else:
            lines.append("局域网地址  （未检测到网卡，可能未联网）")
        ports_note = self.state.get("port_note")
        if ports_note:
            lines.append(f"注意        {ports_note}")
        lines += [
            "",
            f"模型 API    {api_map.get(st.get('state'), st.get('state') or '—')}",
            f"接口地址    {(cfg.base_url if cfg else '') or '未配置'}",
            f"模型        {(cfg.model if cfg else '') or '自动（取接口上报的第一个）'}",
        ]
        if st.get("models"):
            lines.append("可用模型    " + "、".join(str(m) for m in st["models"][:4]))
        if st.get("message"):
            lines.append(f"接口消息    {st.get('message')}")
        if st.get("state") in ("unconfigured", "unreachable"):
            lines.append("提示        在浏览器打开本系统 → 系统运维，图形化填写模型 API 地址（本地或云端）")

        def _paint() -> None:
            lb = self._ctl[self.ID_LIST]
            user32.SendMessageW(lb, LB_RESETCONTENT, 0, 0)
            for ln in lines:
                user32.SendMessageW(lb, LB_ADDSTRING, 0, ln)
            if not self._get_text(self.ID_PORT):
                user32.SetWindowTextW(self._ctl[self.ID_PORT], str(port))
        self.post(_paint)

    def _drain(self) -> None:
        while True:
            try:
                fn = self._queue.get_nowait()
            except queue.Empty:
                return
            try:
                fn()
            except Exception:
                log.exception("ui action failed")

    # ---------------- 窗口过程 ----------------
    def _on_command(self, cid: int) -> None:
        if cid == self.ID_BTN_OPEN:
            self._firewall(True)
        elif cid == self.ID_BTN_CLOSE:
            self._firewall(False)
        elif cid == self.ID_BTN_APPLY:
            self._apply()
        elif cid == self.ID_BTN_WEB:
            webbrowser.open(f"http://127.0.0.1:{self.state.get('port') or self.portctl.load_settings().port}")
        elif cid == self.ID_BTN_COPY:
            self._copy_first_url()
        elif cid == self.ID_BTN_LOGS:
            if IS_WIN:
                os.startfile(paths.logs_dir())        # noqa: S606  打开资源管理器
        elif cid == self.ID_BTN_QUIT:
            self._confirm_quit()
        self.refresh()

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_COMMAND:
            cid = wparam & 0xFFFF
            self.post(lambda: self._on_command(cid))
            return 0
        if msg == WM_TIMER:
            self._drain()
            return 0
        if msg == WM_CLOSE:
            if not self._closing:
                self.post(self._confirm_quit)
                return 0
            user32.DestroyWindow(self.hwnd)
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    # ---------------- 构建 ----------------
    def build(self) -> int:
        hinst = kernel32.GetModuleHandleW(None)
        cls = "SmartLabPanel"
        self._wndproc_ref = WNDPROC(self._wndproc)
        wc = WNDCLASSW()
        wc.style = 0x0002 | 0x0020                    # CS_HREDRAW | CS_VREDRAW
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32512))   # IDC_ARROW
        wc.hbrBackground = ctypes.c_void_p(COLOR_WINDOW + 1)
        wc.lpszClassName = cls
        comctl32.InitCommonControls()
        if not user32.RegisterClassW(ctypes.byref(wc)):
            if kernel32.GetLastError() != 1410:        # ERROR_CLASS_ALREADY_EXISTS
                raise ctypes.WinError()

        sw, sh = user32.GetSystemMetrics(SM_CXSCREEN), user32.GetSystemMetrics(SM_CYSCREEN)
        w, h = min(860, sw - 80), min(620, sh - 120)
        x, y = (sw - w) // 2, (sh - h) // 3
        self.hwnd = user32.CreateWindowExW(
            0, cls, f"{APP_TITLE}  v{APP_VERSION}",
            WS_OVERLAPPEDWINDOW, x, y, w, h, None, None, hinst, None)
        if not self.hwnd:
            raise ctypes.WinError()

        pad = 16
        self._mk("STATIC", "智能实验教学系统", WS_CHILD | WS_VISIBLE, pad, 14, 300, 24, 1)
        self._mk("STATIC", "网页与数据库跑在这台机器上 · 模型通过模型 API 接入（本地或云端） · 免安装，整个文件夹可搬走",
                 WS_CHILD | WS_VISIBLE, pad, 40, w - pad * 2 - 20, 20, 2)

        # 注意：LBS_SORT = 0x0004 不能加，否则状态行会被按字母重排
        self._mk("LISTBOX", "", WS_CHILD | WS_VISIBLE | WS_BORDER | WS_VSCROLL |
                 LBS_NOTIFY | LBS_NOINTEGRALHEIGHT,
                 pad, 68, w - pad * 2 - 20, h - 260, self.ID_LIST)

        ybtn = h - 186
        self._mk("STATIC", "端口", WS_CHILD | WS_VISIBLE, pad, ybtn + 6, 40, 20, 3)
        self._mk("EDIT", "", WS_CHILD | WS_VISIBLE | WS_BORDER | ES_AUTOHSCROLL | WS_TABSTOP,
                 pad + 44, ybtn + 2, 76, 24, self.ID_PORT)
        self._mk("BUTTON", "仅本机", WS_CHILD | WS_VISIBLE | BS_AUTORADIOBUTTON | WS_TABSTOP,
                 pad + 136, ybtn + 4, 76, 22, self.ID_RADIO_LOCAL)
        self._mk("BUTTON", "局域网", WS_CHILD | WS_VISIBLE | BS_AUTORADIOBUTTON | WS_TABSTOP,
                 pad + 212, ybtn + 4, 76, 22, self.ID_RADIO_LAN)
        if self.portctl.load_settings().scope == "lan":
            user32.SendMessageW(self._ctl[self.ID_RADIO_LAN], BM_SETCHECK, 1, 0)
        else:
            user32.SendMessageW(self._ctl[self.ID_RADIO_LOCAL], BM_SETCHECK, 1, 0)
        self._mk("BUTTON", "保存", WS_CHILD | WS_VISIBLE | BS_PUSHBUTTON | WS_TABSTOP,
                 pad + 296, ybtn, 76, 26, self.ID_BTN_APPLY)
        self._mk("BUTTON", "放行防火墙", WS_CHILD | WS_VISIBLE | BS_PUSHBUTTON | WS_TABSTOP,
                 pad + 380, ybtn, 110, 26, self.ID_BTN_OPEN)
        self._mk("BUTTON", "撤销放行", WS_CHILD | WS_VISIBLE | BS_PUSHBUTTON | WS_TABSTOP,
                 pad + 496, ybtn, 96, 26, self.ID_BTN_CLOSE)
        self._mk("BUTTON", "打开网页", WS_CHILD | WS_VISIBLE | BS_PUSHBUTTON | WS_TABSTOP,
                 pad + 600, ybtn, 96, 26, self.ID_BTN_WEB)
        self._mk("BUTTON", "复制地址", WS_CHILD | WS_VISIBLE | BS_PUSHBUTTON | WS_TABSTOP,
                 pad + 704, ybtn, 90, 26, self.ID_BTN_COPY)

        y2 = ybtn + 36
        self._mk("STATIC", "模型接入：浏览器打开本系统 → 系统运维，图形化填写模型 API 地址（本地/云端）",
                 WS_CHILD | WS_VISIBLE, pad, y2 + 4, 470, 20, 4)
        self._mk("BUTTON", "打开日志目录", WS_CHILD | WS_VISIBLE | BS_PUSHBUTTON | WS_TABSTOP,
                 pad + 520, y2, 120, 26, self.ID_BTN_LOGS)
        self._mk("BUTTON", "退出", WS_CHILD | WS_VISIBLE | BS_PUSHBUTTON | WS_TABSTOP,
                 w - pad - 20 - 96, y2, 96, 26, self.ID_BTN_QUIT)

        user32.ShowWindow(self.hwnd, SW_SHOWNORMAL)
        user32.UpdateWindow(self.hwnd)
        user32.SetTimer(self.hwnd, self.ID_TIMER, 1200, None)
        return self.run_loop()

    def run_loop(self) -> int:
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        return 0


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------
def _boot(state: dict, portctl, panel: Optional[WinPanel], boot: dict | None = None) -> None:
    cfg = portctl.load_settings()
    host = os.getenv("LAB_HOST") or cfg.host
    want = int(os.getenv("LAB_PORT") or cfg.port)
    try:
        port, note = portctl.pick_free_port(want, "0.0.0.0" if host == "0.0.0.0" else "127.0.0.1")
    except OSError as exc:
        log.error("no free port: %s", exc)
        _msgbox(f"找不到可用端口：{exc}", flags=MB_ICONERROR)
        return
    if note:
        # 顺延后必须让用户看得见：否则他照原端口去访问、去放行防火墙，全是白忙。
        log.warning("%s，改用端口 %s", note, port)
        state["port_note"] = f"{note} → 已改用 {port}"
        if panel:
            panel.post(lambda: _msgbox(
                f"{note}，已改用端口 {port}。\n\n"
                "面板上的访问地址与防火墙放行都以新端口为准。",
                title="端口已自动顺延"))
    else:
        state.pop("port_note", None)
    state["port"], state["host"] = port, host
    srv = ServerThread(port, host, boot=boot)
    state["server"] = srv
    srv.start()
    if wait_port(host, port, timeout=60):
        log.info("server ready on %s:%s", host, port)
        if not panel:
            # 无面板时（例如开发机上只想要一个窗口）给个可复制的提示
            _msgbox(f"服务已启动。\n\n本机访问： http://127.0.0.1:{port}", flags=MB_ICONINFORMATION)
        first = (boot or {}).get("fresh")
        if first and panel:
            pwd = first.get("admin_password", "")
            panel.post(lambda: _msgbox(
                "首次启动，已自动生成配置。\n\n"
                f"管理员账号： admin\n初始密码： {pwd}\n\n"
                f"（同样写在 {first.get('env_file', 'data/.env')} 的 BOOTSTRAP_ADMIN_PASSWORD，"
                "首次登录后会要求修改）", flags=MB_ICONINFORMATION))
    else:
        log.error("server failed to start: %s", srv.error)
        _msgbox(f"服务未能启动：{srv.error or '超时，请查看 logs/app.log'}", flags=MB_ICONERROR)
    if panel:
        panel.refresh()


def run_gui() -> int:
    if not IS_WIN:
        # 非 Windows：等价于 --cli，别让服务器因为没有窗口而无法运行
        config_mod.bootstrap()
        setup_file_logging()
        from server import run_server
        run_server()
        return 0

    import importlib
    modelapi_mod = importlib.import_module("server.launcher.modelapi")
    portctl = importlib.import_module("server.launcher.portctl")

    paths.ensure_layout()
    state: dict = {"server": None, "port": 0, "host": ""}
    panel = WinPanel(portctl, modelapi_mod, state)
    # 配置先落地：面板要显示端口、数据目录，也依赖 data/.env 里的值
    boot = config_mod.bootstrap()
    state["boot"] = boot
    log.info("配置文件：%s", boot.get("env_file"))

    def _start() -> None:
        threading.Thread(target=_boot, args=(state, portctl, panel, boot), daemon=True).start()

    # 面板画出来之后再起服务，用户先看到窗口，不会对着空白屏等
    panel.post(_start)
    rc = panel.build()
    return rc


def main(cli: bool = False) -> int:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if not getattr(sys, "frozen", False):
        here = os.path.dirname(os.path.abspath(__file__))
        root_dir = os.path.dirname(os.path.dirname(here))
        if root_dir not in sys.path:
            sys.path.insert(0, root_dir)

    import importlib
    portctl = importlib.import_module("server.launcher.portctl")

    cli = cli or "--cli" in sys.argv
    guard = SingleInstance()
    if not guard.acquire():
        if not cli:
            s = portctl.load_settings()
            webbrowser.open(f"http://127.0.0.1:{s.port}")
            return 0
        log.warning("检测到另一个实例在运行，仍以 --cli 模式启动（端口冲突会自动换端口）")
    try:
        if cli or (not IS_WIN and not os.getenv("DISPLAY")):
            boot = config_mod.bootstrap()      # 配置必须在导入 server 之前注入
            setup_file_logging()
            run_server = importlib.import_module("server").run_server
            run_server()
            return 0
        return run_gui()
    finally:
        guard.release()


if __name__ == "__main__":
    raise SystemExit(main(cli="--cli" in sys.argv))
