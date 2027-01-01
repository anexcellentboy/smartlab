"""打源码交付包（只出一个 zip）。

为什么单独一个脚本：
  - 交付形态就一种：纯源码，不含任何二进制。用户明确只要源码版本。
  - 需要保留 Unix 可执行权限（scripts/*.sh），否则 Mac 用户解压后得自己 chmod。
  - 中文文件名必须置 UTF-8 标志位（0x800），否则 Windows 资源管理器里会乱码。

用法: python3 packaging/make_src_zip.py [输出路径]
"""
from __future__ import annotations

import os
import stat
import sys
import time
import zipfile

UTF8_FLAG = 0x800
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERSION = "2.3.0"
ARC = f"smartlab-v{VERSION}-src"

# 不带：依赖、构建中间物、本地状态、缓存
EXCLUDE_DIR = {
    "node_modules", "__pycache__", ".git", ".pytest_cache", ".vite",
    "dist", "build", "logs", "data", ".mypy_cache", ".ruff_cache", ".venv",
}
# frontend/dist 是「已构建的前端产物」，要带。
# 带它，机器上没装 node/pnpm 也能跑起完整界面 —— macOS 上尤其重要，
# 否则用户看到空白页无从判断是「没构建」还是「构建失败」。
ALLOW_SUBTREE = {"frontend/dist"}

EXCLUDE_SUFFIX = (".pyc", ".pyo", ".log", ".db", ".db-wal", ".db-shm")


def _add(zf: zipfile.ZipFile, src: str, arc: str) -> None:
    st = os.stat(src)
    zi = zipfile.ZipInfo(arc, date_time=time.localtime(st.st_mtime)[:6])
    mode = stat.S_IMODE(st.st_mode)
    zi.external_attr = (mode | (stat.S_IFDIR if stat.S_ISDIR(st.st_mode) else stat.S_IFREG)) << 16
    zi.flag_bits |= UTF8_FLAG
    zi.compress_type = zipfile.ZIP_DEFLATED
    if stat.S_ISDIR(st.st_mode):
        zf.writestr(zi, b"")
        return
    zi.file_size = st.st_size
    with open(src, "rb") as f, zf.open(zi, "w") as out:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            out.write(chunk)


def build(out_path: str) -> int:
    n = 0
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for dp, dns, fns in os.walk(ROOT):
            rel_dir = os.path.relpath(dp, ROOT).replace(os.sep, "/")
            dns[:] = sorted(
                d for d in dns
                if d not in EXCLUDE_DIR or f"{rel_dir}/{d}".lstrip("./") in ALLOW_SUBTREE
            )
            base = ARC if rel_dir == "." else f"{ARC}/{rel_dir}"
            _add(zf, dp, base + "/")
            for fn in sorted(fns):
                if fn.endswith(EXCLUDE_SUFFIX):
                    continue
                if fn in ("lab.db", ".env"):
                    continue
                # .env 系列只放行示例文件
                if fn.startswith(".env") and not fn.endswith(".example"):
                    continue
                p = os.path.join(dp, fn)
                if os.path.islink(p):
                    continue
                _add(zf, p, f"{base}/{fn}")
                n += 1

        # 自检：关键入口必须在包里，否则用户解压后不知道从哪开始
        names = set(zf.namelist())
        required = [
            f"{ARC}/MAC部署说明.txt",
            f"{ARC}/README.md",
            f"{ARC}/交付说明.md",
            f"{ARC}/.env.example",
            f"{ARC}/scripts/mac.sh",
            f"{ARC}/scripts/dev.sh",
            f"{ARC}/backend/requirements.txt",
            f"{ARC}/backend/server/__init__.py",
            f"{ARC}/backend/docs/部署与使用说明.md",
            f"{ARC}/frontend/dist/index.html",
        ]
        missing = [r for r in required if r not in names]
        assert not missing, f"源码包缺少必要文件: {missing}"

        # 不该带的：密钥、数据库、依赖目录
        leaked = [
            x for x in names
            if x.endswith("/.env") or "node_modules" in x or ".venv" in x
            or x.endswith((".pyc", "/lab.db"))
        ]
        assert not leaked, f"源码包含有不该带的文件: {leaked[:5]}"

    return n


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else f"/workspace/{ARC}.zip"
    count = build(out)
    print(f"{out}: {count} 个文件, {os.path.getsize(out) / 1048576:.2f}MB")
