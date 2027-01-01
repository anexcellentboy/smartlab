"""程序与数据的物理布局（便携版的核心约定）。

**一条铁律：软件不依赖安装位置，也不依赖任何外部运行时。**

    <程序目录>/                     ← 可以是 U 盘、桌面、任意盘符
      SmartLab.exe                  主程序（端口/监听范围从 data/launcher.json 读）
      _internal/                    内置 Python 与依赖（只读，PyInstaller 产出，不手改）
      data/                         数据：lab.db、launcher.json、model_api.json、录屏、截图
      logs/                         日志：app.log
      启动.bat / 启动.sh             首次运行生成 .env 后启动
      使用说明.txt

推理不在本目录里跑：程序只调用一个本地/远程的 OpenAI 兼容模型 API，
地址与模型名由管理员在「系统运维」页面填写（落盘 data/model_api.json）。

为什么把「可写目录」和「资源目录」分开：
  打包后 datas 落在 `_internal/`（PyInstaller 6 的布局），而数据库、日志、模型
  必须写在用户能看见、能备份、能拷走的地方 —— 也就是 exe 同级。
  两者混用就会出现「把目录拷到另一台机器，数据没了但程序还在」这种事故。
"""
from __future__ import annotations

import os
import sys


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_root() -> str:
    """可写根目录：打包后为 exe 所在目录，源码运行时为仓库根。"""
    if is_frozen():
        return os.path.dirname(os.path.abspath(sys.executable))
    here = os.path.dirname(os.path.abspath(__file__))          # backend/server/launcher
    return os.path.abspath(os.path.join(here, "..", "..", ".."))


def resource_root() -> str:
    """只读资源根目录（模板、前端产物）。

    打包后：<exe 目录>/_internal；源码运行：仓库根。
    """
    if is_frozen():
        internal = os.path.join(app_root(), "_internal")
        if os.path.isdir(internal):
            return internal
        # PyInstaller 5 及更早把资源直接铺在 exe 同级
        return getattr(sys, "_MEIPASS", app_root())
    return app_root()


def data_dir() -> str:
    """数据目录。可用 LAB_DATA_DIR 覆盖（容器/测试用），否则 <程序目录>/data。"""
    explicit = os.environ.get("LAB_DATA_DIR")
    if explicit:
        os.makedirs(explicit, exist_ok=True)
        return explicit
    db = os.environ.get("LAB_DB", "")
    if db:
        d = os.path.dirname(os.path.abspath(db))
        os.makedirs(d, exist_ok=True)
        return d
    d = os.path.join(app_root(), "data")
    os.makedirs(d, exist_ok=True)
    return d


def logs_dir() -> str:
    d = os.path.join(app_root(), "logs")
    os.makedirs(d, exist_ok=True)
    return d


def ensure_layout() -> None:
    """首次启动补齐目录，避免用户看到「目录不存在」的报错。"""
    for d in (data_dir(), logs_dir()):
        try:
            os.makedirs(d, exist_ok=True)
        except OSError:
            pass
