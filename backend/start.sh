#!/usr/bin/env bash
# 智能实验教学系统 · 一键启动（教师机）
#
# 用法：
#   bash backend/start.sh                 # 默认 0.0.0.0:5055
#   bash backend/start.sh --port 5055 --host 0.0.0.0 --build
#   bash backend/start.sh --no-build      # 跳过前端构建（dist 已存在时更快）
#
# 做的事：建 venv → 装依赖 → 构建前端 → 加载 .env → 启动（托管 SPA）
set -e
cd "$(dirname "$0")"

PORT="${LAB_PORT:-5055}"
HOST="${LAB_HOST:-0.0.0.0}"
BUILD=1
while [[ $# -gt 0 ]]; do
  case "$1" in
    --port) PORT="$2"; shift 2;;
    --host) HOST="$2"; shift 2;;
    --build) BUILD=1; shift;;
    --no-build) BUILD=0; shift;;
    -h|--help) sed -n '2,10p' "$0"; exit 0;;
    *) shift;;
  esac
done

# ---------- 依赖 ----------
if [ ! -d ".venv" ]; then
  echo "[start] 创建虚拟环境"
  python3 -m venv .venv
fi
./.venv/bin/pip install -q --upgrade pip
./.venv/bin/pip install -q -r requirements.txt

# ---------- 前端 ----------
if [ "$BUILD" = "1" ] && [ -f "../frontend/package.json" ]; then
  if command -v pnpm >/dev/null 2>&1; then
    echo "[start] 构建前端 (pnpm)"
    (cd ../frontend && pnpm install --silent && pnpm build)
  else
    echo "[start] 未找到 pnpm，跳过前端构建（沿用已有 frontend/dist）"
  fi
fi

# ---------- 环境变量 ----------
if [ -f ".env" ]; then
  echo "[start] 加载 backend/.env"
  set -a; . ./.env; set +a
else
  echo "[start] 未找到 backend/.env，使用默认值（cp ../.env.example .env 后可改配置）"
fi

export LAB_HOST="$HOST" LAB_PORT="$PORT"
if [ -z "${JWT_SECRET:-}" ] || [[ "$JWT_SECRET" == CHANGE_ME* ]]; then
  echo "[start] ⚠ JWT_SECRET 未配置：仅适合本地演示，生产请生成随机密钥"
fi

# 局域网 IP：macOS 没有 `hostname -I`，统一用 Python 拿出口网卡地址（跨平台一致）
LANIP=$(./.venv/bin/python - <<'PY' 2>/dev/null
import socket
try:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(0.5)
        s.connect(("8.8.8.8", 80))          # 不真正发包，只为让系统选出出口网卡
        ip = s.getsockname()[0]
        print("" if ip.startswith("127.") else ip)
except Exception:
    print("")
PY
)
echo "[start] 教师端:  http://127.0.0.1:${PORT}"
[ -n "$LANIP" ] && echo "[start] 局域网:  http://${LANIP}:${PORT}   （学生端浏览器打开该地址 → 输入课堂口令）"
echo "[start] 推理形态: INFER_MODE=${INFER_MODE:-server}  视觉模型: ${VISION_MODEL:-（未配置）}"

exec ./.venv/bin/python -m server
