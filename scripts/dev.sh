#!/usr/bin/env bash
# 开发环境一键启动（Linux/macOS）。Windows 请直接双击 启动.bat。
#   1. 缺 .env 就从 .env.example 复制一份并生成随机密钥
#   2. 装后端依赖（可选 --deps）
#   3. 前端产物不存在就先构建
#   4. 起服务，浏览器打开控制台
#
# 用法: bash scripts/dev.sh [--deps] [PORT]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

DEPS=0
PORT=""
for arg in "$@"; do
  case "$arg" in
    --deps) DEPS=1 ;;
    ''|*[!0-9]*) ;;
    *) PORT="$arg" ;;
  esac
done

echo "==> 1/4 环境变量"
if [ ! -f .env ]; then
  cp .env.example .env
  # 只在本地生成密钥；.env 已在 .gitignore 里
  python3 - <<'PY'
import secrets, pathlib, re
p = pathlib.Path(".env")
s = p.read_text(encoding="utf-8")
s = re.sub(r"^JWT_SECRET=.*$", f"JWT_SECRET={secrets.token_urlsafe(48)}", s, flags=re.M)
s = re.sub(r"^SECRET_KEY=.*$", f"SECRET_KEY={secrets.token_urlsafe(32)}", s, flags=re.M)
p.write_text(s, encoding="utf-8")
print("    已生成 .env（含随机 JWT_SECRET / SECRET_KEY）")
PY
else
  echo "    .env 已存在，跳过"
fi

echo "==> 2/4 后端依赖"
if [ "$DEPS" = "1" ]; then
  python3 -m pip install -q -r backend/requirements.txt
  echo "    已安装"
else
  python3 -c "import flask, peewee" 2>/dev/null && echo "    已就绪" \
    || { echo "    缺少依赖，请加 --deps 重跑：bash scripts/dev.sh --deps"; exit 1; }
fi

echo "==> 3/4 前端产物"
if [ -d frontend/dist/assets ]; then
  echo "    已存在（改了前端就 pnpm --dir frontend build 重新生成）"
elif command -v pnpm >/dev/null 2>&1; then
  pnpm --dir frontend install --frozen-lockfile
  pnpm --dir frontend build
else
  echo "    未装 pnpm，前端页面将不可用（API 仍可调）"
fi

echo "==> 4/4 启动服务"
[ -n "$PORT" ] && export LAB_PORT="$PORT"
echo "    文档: http://127.0.0.1:${LAB_PORT:-5055}/docs/api"
echo "    按 Ctrl+C 停止"
exec python3 -m server
