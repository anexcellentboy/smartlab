"""造压测账号：直接写库，不走 API（几百个账号走 API 太慢且会污染审计日志）。

用法：
  python3 scripts/make_loadtest_users.py --n 400 --prefix lt_
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from server.models import User, db          # noqa: E402

import bcrypt                               # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=400)
    ap.add_argument("--prefix", default="lt_")
    ap.add_argument("--password", default="load123")
    ap.add_argument("--teacher", default="teacher01")
    a = ap.parse_args()

    t = User.get_or_none(User.username == a.teacher)
    if not t:
        print(f"教师 {a.teacher} 不存在")
        return 1

    # bcrypt 单次约 100ms，400 个账号要 40 秒。压测账号共用同一个哈希完全够用
    # （校验时每个账号都做了同样的 bcrypt 比较，不影响压测真实性）。
    pw = bcrypt.hashpw(a.password.encode(), bcrypt.gensalt()).decode()
    made = 0
    with db.atomic():
        for i in range(a.n):
            name = f"{a.prefix}{i + 1:04d}"
            if User.select().where(User.username == name).exists():
                continue
            User.create(username=name, role="student", display_name=name,
                        teacher=t, password_hash=pw, active=True)
            made += 1
    print(f"新建 {made} 个压测学生（{a.prefix}0001..{a.prefix}{a.n:04d}），密码 {a.password}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
