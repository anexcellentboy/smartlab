#!/usr/bin/env bash
# macOS 一键启动（Apple Silicon / Intel 通用）。
#
# 用法:
#   bash scripts/mac.sh              # 首次会自动装依赖、建 .env、构建前端、起服务
#   bash scripts/mac.sh --no-build   # 跳过前端构建（frontend/dist 已存在时更快）
#   bash scripts/mac.sh 5060         # 指定端口
#
# 为什么单独有一个脚本（而不是直接用 backend/start.sh）：
#   1. macOS 自带 python3 常来自 Command Line Tools，venv 可用但 pip 要确认；
#   2. `hostname -I` 在 macOS 不存在，打印局域网地址要用 Python 取；
#   3. Homebrew 的 python 可能需要额外指定，这里做一次探测并给出可执行提示；
#   4. 首次运行会触发 Gatekeeper 对「从网络下载的可执行文件」的隔离标记，
#      引擎文件若带 com.apple.quarantine 会被直接杀掉且不报错，这里主动清掉。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

BUILD=1
PORT=""
for arg in "$@"; do
  case "$arg" in
    --no-build) BUILD=0 ;;
    --build)    BUILD=1 ;;
    -h|--help)  sed -n '2,12p' "$0"; exit 0 ;;
    ''|*[!0-9]*) ;;
    *) PORT="$arg" ;;
  esac
done
PORT="${PORT:-${LAB_PORT:-5055}}"

BOLD=$'\033[1m'; DIM=$'\033[2m'; RED=$'\033[31m'; GRN=$'\033[32m'; YEL=$'\033[33m'; OFF=$'\033[0m'
say()  { echo "${BOLD}[mac]${OFF} $*"; }
warn() { echo "${YEL}[mac] ⚠${OFF} $*"; }
die()  { echo "${RED}[mac] ✗${OFF} $*" >&2; exit 1; }

# ---------------------------------------------------------------- 0. 平台自检
if [ "${SMARTLAB_ALLOW_NON_MAC:-0}" != "1" ]; then
  [ "$(uname -s)" = "Darwin" ] || die "此脚本只用于 macOS；Linux 请用 scripts/dev.sh，Windows 请用 scripts/start_windows.bat"
fi
say "系统 $(uname -s) $(uname -m)  macOS $(sw_vers -productVersion 2>/dev/null || echo '—')"

# Python 3.10+（peewee/flask 新版要求）
PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  for cand in python3.12 python3.11 python3.10 python3; do
    if command -v "$cand" >/dev/null 2>&1; then PY="$cand"; break; fi
  done
fi
[ -n "$PY" ] || die "未找到 python3。请先安装：brew install python@3.12（或从 python.org 下载）"
PYVER=$("$PY" -c 'import sys;print("%d.%d"%sys.version_info[:2])')
"$PY" -c 'import sys;sys.exit(0 if sys.version_info>=(3,10) else 1)' \
  || die "Python 版本过低（${PYVER}），需要 3.10 及以上。brew install python@3.12"
say "Python $PYVER  ($( command -v "$PY" ))"

# 系统里没装 node 时，尝试用随包分发的 node（放在源码目录**外面**的 runtime/node，
# 这样交付/打包不会把几百 MB 的运行时混进源码树）。老位置 ~/.local/smartlab-node 仍兼容。
NODE_HOME=""
for cand in "$ROOT/../runtime/node" "$HOME/.local/smartlab-node"; do
  if [ -d "$cand" ]; then
    NODE_HOME="$cand"
    break
  fi
done
if ! command -v node >/dev/null 2>&1 && [ -n "$NODE_HOME" ]; then
  NODE_BIN=$(find "$NODE_HOME" -maxdepth 3 -type f -name node -perm -111 2>/dev/null | head -1)
  if [ -n "$NODE_BIN" ]; then
    export PATH="$(dirname "$NODE_BIN"):$PATH"
    say "使用本地 Node $("$NODE_BIN" -v)（$NODE_HOME）"
  fi
fi
command -v node >/dev/null 2>&1 || warn "未找到 node，前端将沿用已有 dist（首次部署请先装：brew install node）"
if [ "$BUILD" = "1" ] && ! command -v pnpm >/dev/null 2>&1; then
  if command -v corepack >/dev/null 2>&1; then
    say "启用 corepack 以使用 pnpm"
    corepack enable >/dev/null 2>&1 || warn "corepack enable 失败，稍后跳过前端构建"
  else
    warn "未找到 pnpm，跳过前端构建（npm i -g pnpm 后重跑可构建）"
    BUILD=0
  fi
fi

# ---------------------------------------------------------------- 1. 虚拟环境
cd backend
# 绝对路径：后面还要 cd 回项目根，相对路径会失效
VENV_PY="$ROOT/backend/.venv/bin/python"

# 判断「可用的 venv」不能只看 python 是否存在：venv 创建中途失败会留下一个空壳目录，
# 里面 python 在、pip 不在。之前只判 -x 就被误当成可用环境，后面 pip install 报
# "No module named pip"，看起来像网络问题，实际是假环境。
venv_ok() {
  [ -x "$ROOT/backend/.venv/bin/python" ] \
    && "$ROOT/backend/.venv/bin/python" -c 'import pip' >/dev/null 2>&1
}

if ! venv_ok; then
  say "创建虚拟环境 backend/.venv"
  rm -rf .venv
  if ! "$PY" -m venv .venv 2>/dev/null || ! venv_ok; then
    # 少数环境建不出 venv：
    #   - macOS 自带的 /usr/bin/python3 在部分系统版本里 ensurepip 被裁掉；
    #   - macOS Command Line Tools 的 Python 也有过 venv 缺 pip 的情况。
    # 先用 virtualenv 兜底（它能自举 pip），仍然失败才退回系统 Python —— 而退回系统
    # Python 在有 PEP 668 的机器上会被直接拒绝安装，所以那只能算最后手段。
    warn "标准 venv 创建失败，尝试用 virtualenv 兜底"
    rm -rf .venv
    if "$PY" -m pip install -q --user virtualenv >/dev/null 2>&1 \
       && "$PY" -m virtualenv -q .venv >/dev/null 2>&1 && venv_ok; then
      say "已用 virtualenv 创建隔离环境"
    else
      warn "virtualenv 也不可用，退回当前 Python（依赖装到用户目录或系统环境）"
      warn "推荐修好 venv：brew install python@3.12，然后 rm -rf backend/.venv 重跑"
      VENV_PY="$PY"
    fi
  fi
fi
[ -x "$VENV_PY" ] || command -v "$VENV_PY" >/dev/null 2>&1 || die "找不到可用的 Python"

say "安装后端依赖"
PIP_FLAGS=()
# 系统 Python + PEP 668 会拒绝写入。只在「没建出 venv」时才考虑打破这层保护，
# 而且必须让用户看见警告 —— 不能静默改系统环境。
if [ "$VENV_PY" = "$PY" ]; then
  # 先单独跑一次探针，把输出存进变量再判断：
  # 直接 `... | grep -q` 会因为 grep 提前退出触发 SIGPIPE，导致探测结果失真。
  PROBE_OUT=$("$PY" -m pip install -q -r requirements.txt 2>&1 || true)
  if printf '%s' "$PROBE_OUT" | grep -q "externally-managed-environment"; then
    warn "当前 Python 由系统包管理器托管（PEP 668），改用 --user 安装"
    PIP_FLAGS=(--user --break-system-packages)
  fi
fi
# macOS 自带 bash 3.2：`"${arr[@]}"` 在数组为空 + set -u 下会报 unbound variable，
# 必须写成 ${arr[@]+"${arr[@]}"} 才能兼容。这一行踩过，别改回去。
"$VENV_PY" -m pip install -q --upgrade pip ${PIP_FLAGS[@]+"${PIP_FLAGS[@]}"} 2>/dev/null || true
"$VENV_PY" -m pip install -q -r requirements.txt ${PIP_FLAGS[@]+"${PIP_FLAGS[@]}"} || {
  warn "默认 pip 源安装失败，改用清华镜像重试"
  "$VENV_PY" -m pip install -q -r requirements.txt ${PIP_FLAGS[@]+"${PIP_FLAGS[@]}"} \
    -i https://pypi.tuna.tsinghua.edu.cn/simple || die "依赖安装失败，请检查网络或代理"
}
cd ..

# ---------------------------------------------------------------- 2. 配置
if [ ! -f backend/.env ] && [ ! -f .env ]; then
  say "生成 backend/.env（含随机密钥）"
  cp .env.example backend/.env
  "$VENV_PY" - <<'PY'
import secrets, pathlib, re
p = pathlib.Path("backend/.env")
s = p.read_text(encoding="utf-8")
s = re.sub(r"^JWT_SECRET=.*$", f"JWT_SECRET={secrets.token_urlsafe(48)}", s, flags=re.M)
s = re.sub(r"^SECRET_KEY=.*$", f"SECRET_KEY={secrets.token_urlsafe(32)}", s, flags=re.M)
p.write_text(s, encoding="utf-8")
PY
else
  say "已存在 .env，跳过生成"
fi

# ---------------------------------------------------------------- 3. 前端
if [ "$BUILD" = "1" ] && [ -f frontend/package.json ]; then
  if [ ! -d frontend/dist/assets ]; then
    say "构建前端（首次较慢，约 1–3 分钟）"
    pnpm --dir frontend install --frozen-lockfile
    pnpm --dir frontend build
  else
    say "前端产物已存在（要重建：bash scripts/mac.sh --build 或先删 frontend/dist）"
  fi
fi

# ---------------------------------------------------------------- 4. 启动
export LAB_HOST="${LAB_HOST:-0.0.0.0}" LAB_PORT="$PORT"

LANIP=$("$VENV_PY" - <<'PY' 2>/dev/null || true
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

echo
echo "${DIM}────────────────────────────────────────────────${OFF}"
echo "  ${BOLD}教师端${OFF}    http://127.0.0.1:${PORT}"
[ -n "$LANIP" ] && echo "  ${BOLD}局域网${OFF}    http://${LANIP}:${PORT}   ${DIM}学生用这个地址${OFF}"
echo "  ${DIM}默认账号：admin/admin123 · teacher01/teacher123 · student01/student123${OFF}"
echo "  ${DIM}首次登录请立刻改密码${OFF}"
echo "${DIM}────────────────────────────────────────────────${OFF}"
echo
if [ -n "$LANIP" ]; then
  cat <<EOF
${YEL}提示（摄像头）${OFF} 浏览器只在 https 或 localhost 下允许开摄像头。
  局域网 http 访问时学生端会黑屏，三种解法：
   1) 教师机配自签 HTTPS（推荐，一次配好全班可用）
   2) 学生 Chrome 打开 chrome://flags/#unsafely-treat-insecure-origin-as-secure
      把 http://${LANIP}:${PORT} 加进去（临时，每台都要做）
   3) 只在教师机上用 http://127.0.0.1:${PORT} 演示
${DIM}（旧版提供的 Android 客户端已取消，学生统一用浏览器。）${OFF}
EOF
fi
say "启动服务（Ctrl+C 停止）"
# server 包在 backend/ 下，必须在该目录里启动（`-m server` 靠的是 cwd 在 sys.path）
cd backend
# 配置必须在 import server 之前注入：server/__init__.py 在 import 阶段就会 create_app()，
# 晚一步读到的全是默认值（JWT_SECRET 缺失 → 每次重启全体会话失效）。
# 也不能图省事 `source .env`：值里可能带空格和注释，shell 会把它当命令执行；
# 且空值项导出成 "" 会让 int(os.getenv("LAB_INFER_QUEUE","0")) 变成 int("") 直接崩。
exec "$VENV_PY" - <<'PY'
import os, sys

def load_env(path):
    out = {}
    for raw in open(path, encoding="utf-8-sig"):
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        v = v.strip()
        if v.startswith("#"):                # `KEY=   # 注释` → 空值（样例文件就是这么写的）
            v = ""
        elif " #" in v:                      # 只把「空格 + #」当行尾注释
            v = v.split(" #", 1)[0].rstrip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        out[k.strip()] = v
    return out

if os.path.isfile(".env"):
    for k, v in load_env(".env").items():
        if v:                               # 空值跳过，让代码里的默认值生效
            os.environ[k] = v
os.execv(sys.executable, [sys.executable, "-m", "server"])
PY
