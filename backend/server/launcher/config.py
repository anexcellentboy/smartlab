"""便携版配置加载：`.env` + `data/launcher.json` → 进程环境变量。

为什么要有这一层：
  便携版的承诺是「解压即用，不改系统」。但 Flask/Peewee 各处都靠 `os.getenv`
  取配置，如果让用户去设系统环境变量，就变成了「要先配环境才能跑」。
  所以启动最初期把配置文件读进 `os.environ`，之后全程序照旧用 getenv，
  一个字都不用改，也不会污染系统（只影响本进程及其子进程）。

优先级：
  真实环境变量 > data/.env > <程序目录>/.env > data/launcher.json 派生项

单文件不写 JSON 是因为 .env 更符合教学场景：老师能用记事本打开、加注释、互相拷贝。
"""
from __future__ import annotations

import logging
import os
import secrets

from . import paths

log = logging.getLogger("lab.config")

# 写进 .env 的默认项：只在缺失时补，不覆盖用户已写的值
DEFAULTS = {
    "APP_ENV": "production",
    "INFER_MODE": "server",
    "LAB_HOST": "",
    "LAB_PORT": "",
    "LAB_INFER_CONCURRENCY": "2",
    "UPLOAD_INTERVAL_MS": "1500",
    "COOKIE_SECURE": "false",
}

SECRET_KEYS = ("JWT_SECRET", "SECRET_KEY")


def env_candidates() -> list[str]:
    return [os.path.join(paths.data_dir(), ".env"), os.path.join(paths.app_root(), ".env")]


def parse_env_file(path: str) -> dict[str, str]:
    """解析 KEY=VALUE。忽略注释与空行；容忍行尾 ` # 注释` 与引号。"""
    out: dict[str, str] = {}
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                key = key.strip()
                val = val.strip()
                # 去掉行尾注释：只有「空格 + #」才算，避免误伤值里的 #
                # 但 `KEY=      # 注释` 这种（.env.example 全篇都是）strip 之后 # 就跑到了
                # 值开头，再按「空格 + #」判断就漏了，值会变成注释文本本身 ——
                # 曾导致 int(os.getenv("LAB_PORT")) 直接 ValueError。所以先判开头。
                if val.startswith("#"):
                    val = ""
                elif " #" in val:
                    val = val.split(" #", 1)[0].rstrip()
                if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
                    val = val[1:-1]
                if key:
                    out[key] = val
    except OSError as exc:
        log.warning("读取 %s 失败：%s", path, exc)
    return out


def write_env_file(path: str, values: dict[str, str], header: str = "") -> None:
    """原子写入：先写临时文件再替换，避免断电留下半个 .env。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        if header:
            fh.write(header.rstrip() + "\n\n")
        for k, v in values.items():
            fh.write(f"{k}={v}\n")
    os.replace(tmp, path)


def ensure_env_file() -> tuple[str, dict]:
    """首次启动生成 data/.env（随机密钥），之后只补缺失项。

    返回 (路径, {"first_run": bool, "admin_password": str})。
    first_run 为真时说明这次刚生成，调用方负责把初始密码展示一次（且不写日志）。
    """
    target = env_candidates()[0]
    first_run = not os.path.isfile(target)
    existing = parse_env_file(target) if not first_run else {}
    generated_pw = ""
    changed = False

    for k, v in DEFAULTS.items():
        if k not in existing:
            existing[k] = v
            changed = True
    for k in SECRET_KEYS:
        if not existing.get(k):
            existing[k] = secrets.token_urlsafe(48)
            changed = True
    if first_run and not existing.get("BOOTSTRAP_ADMIN_PASSWORD"):
        # 首次生成随机管理员密码，只回显一次（不写进日志、不打进 API）
        generated_pw = secrets.token_urlsafe(9)
        existing["BOOTSTRAP_ADMIN_PASSWORD"] = generated_pw
        changed = True

    if changed or not os.path.isfile(target):
        write_env_file(
            target, existing,
            header="# 智能实验教学系统 · 便携版配置\n"
                   "# 本文件含密钥，不要外传。整个目录拷到别的机器时一起带走即可。\n"
                   "# 修改后重启程序生效。",
        )
        log.info("已生成/补全配置文件 %s", target)
    return target, {"first_run": first_run, "admin_password": generated_pw}


def bootstrap() -> dict:
    """在导入 server 之前调用：把配置灌进 os.environ。

    返回 {"env_file": ..., "generated_password": ...}，后者只用于界面一次性提示。
    """
    paths.ensure_layout()
    env_file, meta = ensure_env_file()
    file_values = {}
    # 先读程序目录下的（旧版习惯），再用 data/.env 覆盖
    for p in reversed(env_candidates()):
        if os.path.isfile(p):
            file_values.update(parse_env_file(p))

    for k, v in file_values.items():
        if k not in os.environ or os.environ.get(k, "") == "":
            os.environ[k] = v

    # 数据目录显式下发：数据库、日志、上传文件都以它为准，
    # 不依赖任何模块的当前工作目录
    dd = paths.data_dir()
    os.environ["LAB_DATA_DIR"] = dd
    os.environ.setdefault("LAB_DB", os.path.join(dd, "lab.db"))
    return {
        "env_file": env_file,
        "fresh": meta if meta.get("first_run") else {},
    }
