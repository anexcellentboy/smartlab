"""把交付物打成 zip。

为什么不用 `zip` 命令：
  1) zip 命令行默认不置 UTF-8 标志位，中文文件名（使用说明.txt、启动与关闭说明.md 等）
     在 Windows 资源管理器里会变乱码；显式置 0x800 标志位后 Win10+ 与 7-Zip 都能正确显示。
  2) 需要保留 Unix 可执行权限（scripts/*.sh 等），否则用户解压后得自己 chmod。
"""
from __future__ import annotations

import os
import stat
import sys
import zipfile

UTF8_FLAG = 0x800


def add_file(zf: zipfile.ZipFile, src: str, arcname: str) -> None:
    st = os.stat(src)
    zi = zipfile.ZipInfo(arcname, date_time=_dt(st.st_mtime))
    # 权限位要显式写进 external_attr，否则解压后全是 644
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


def _dt(ts: float) -> tuple[int, int, int, int, int, int]:
    import time
    return time.localtime(ts)[:6]


def zip_dir(out_path: str, src_dir: str, arc_root: str) -> int:
    """把 src_dir 打成 zip，内部顶层目录名为 arc_root。返回文件条目数。"""
    n = 0
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for dirpath, dirnames, filenames in os.walk(src_dir):
            dirnames.sort()
            rel = os.path.relpath(dirpath, src_dir)
            base = arc_root if rel == "." else f"{arc_root}/{rel}".replace(os.sep, "/")
            add_file(zf, dirpath, base + "/")
            for fn in sorted(filenames):
                add_file(zf, os.path.join(dirpath, fn), f"{base}/{fn}")
                n += 1
    return n


def zip_files(out_path: str, pairs: list[tuple[str, str]]) -> int:
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for src, arc in pairs:
            add_file(zf, src, arc)
    return len(pairs)


if __name__ == "__main__":
    mode = sys.argv[1]
    out = sys.argv[2]
    if mode == "dir":
        n = zip_dir(out, sys.argv[3], sys.argv[4])
    else:
        pairs = [(sys.argv[i], sys.argv[i + 1]) for i in range(3, len(sys.argv), 2)]
        n = zip_files(out, pairs)
    print(f"{out}: {n} 个文件, {os.path.getsize(out) / 1048576:.1f}MB")
