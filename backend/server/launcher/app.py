"""一体化启动器入口（保持向后兼容的薄壳）。

真正的实现拆成了两块：
  - paths.py    程序与数据的物理布局（便携版的关键约定）
  - panel.py    后台服务 + 纯 Win32 控制面板

这里只做转发，方便老代码继续 `from server.launcher.app import main`。
新代码请直接引用 panel / paths。
"""
from __future__ import annotations

from .panel import (  # noqa: F401  对外保持原有导出
    APP_TITLE,
    APP_VERSION,
    SingleInstance,
    ServerThread,
    wait_port,
    run_gui,
    main,
)

__all__ = [
    "APP_TITLE", "APP_VERSION", "SingleInstance", "ServerThread",
    "wait_port", "run_gui", "main",
]

if __name__ == "__main__":
    raise SystemExit(main(cli="--cli" in __import__("sys").argv))
