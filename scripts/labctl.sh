#!/usr/bin/env bash
# SmartLab 快捷控制脚本（macOS / Linux）—— 后台启停 + 健康检查一站搞定。
#
# 用法:
#   bash scripts/labctl.sh                 # 等同于 start
#   bash scripts/labctl.sh start [端口]    # 后台启动，写 logs/run.pid、logs/run.log
#   bash scripts/labctl.sh stop            # 优雅停止（TERM 收尾，5 秒不退再 KILL）
#   bash scripts/labctl.sh restart [端口]  # 重启
#   bash scripts/labctl.sh status          # 运行状态 / 健康检查 / 模型 API
#   bash scripts/labctl.sh logs [-f]       # 看日志（-f 跟随）
#
# 与 backend/start.sh、scripts/mac.sh 的区别：那两个是「前台跑 + 装依赖 + 建前端」，
# 这个只负责已经部署好的系统怎么起停，适合日常上课开关机。
# 启动方式与《启动与关闭说明.md》一致：先 config.bootstrap() 再 run_server()，
# 这样 data/.env 才会被加载（否则每次重启 JWT_SECRET 变，全员被登出）。
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 1

VENV_PY="$ROOT/backend/.venv/bin/python"
PID_FILE="$ROOT/logs/run.pid"
LOG_FILE="$ROOT/logs/run.log"
BOOT_CODE='from server.launcher import config; config.bootstrap(); from server import run_server; run_server()'

if [ -t 1 ]; then
  BOLD=$'\033[1m'; DIM=$'\033[2m'; RED=$'\033[31m'; GRN=$'\033[32m'; YEL=$'\033[33m'; OFF=$'\033[0m'
else
  BOLD=''; DIM=''; RED=''; GRN=''; YEL=''; OFF=''
fi
say()  { echo "${BOLD}[lab]${OFF} $*"; }
ok()   { echo "${GRN}✓${OFF} $*"; }
warn() { echo "${YEL}⚠${OFF} $*"; }
die()  { echo "${RED}✗${OFF} $*" >&2; exit 1; }

# ---------------------------------------------------------------- 工具函数
read_port() {
  local f="$ROOT/data/launcher.json" p=""
  if [ -f "$f" ]; then
    p=$(sed -nE 's/.*"port"[[:space:]]*:[[:space:]]*([0-9]+).*/\1/p' "$f" | head -1)
  fi
  echo "${p:-5055}"
}

read_scope() {
  local f="$ROOT/data/launcher.json" s=""
  if [ -f "$f" ]; then
    s=$(sed -nE 's/.*"scope"[[:space:]]*:[[:space:]]*"([a-z]+)".*/\1/p' "$f" | head -1)
  fi
  echo "${s:-local}"
}

# 端口上正在监听的 PID
port_pid() { lsof -nP -iTCP:"$1" -sTCP:LISTEN -t 2>/dev/null | head -1; }

# PID 是否属于本项目（防止 PID 复用误杀别的进程）
pid_is_ours() {
  [ -n "${1:-}" ] || return 1
  ps -p "$1" -o command= 2>/dev/null | grep -q 'launcher import config'
}

running_pid() {
  local p=""
  [ -f "$PID_FILE" ] && p=$(cat "$PID_FILE" 2>/dev/null | tr -dc '0-9')
  if pid_is_ours "$p"; then echo "$p"; return 0; fi
  # PID 文件丢了/过期：退回按端口找，并确认是我们的进程
  p=$(port_pid "$(read_port)")
  if pid_is_ours "$p"; then echo "$p"; return 0; fi
  return 1
}

health_ok() {
  curl -s -m 2 "http://127.0.0.1:$1/api/health" 2>/dev/null \
    | grep -q '"status"[[:space:]]*:[[:space:]]*"ok"'
}

lan_ip() {
  "$VENV_PY" -c 'import socket;s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
try:
    s.connect(("8.8.8.8",80));print(s.getsockname()[0])
except Exception:print("127.0.0.1")' 2>/dev/null || echo "127.0.0.1"
}

model_line() {
  [ -f "$LOG_FILE" ] || return 0
  grep -F '"local model api' "$LOG_FILE" 2>/dev/null | tail -1 \
    | sed -E 's/.*"msg": "([^"]*)".*/\1/'
}

print_addrs() {
  echo "  本机：${BOLD}http://127.0.0.1:$1${OFF}"
  if [ "$(read_scope)" = "lan" ]; then
    echo "  局域网：${BOLD}http://$(lan_ip):$1${OFF}"
  else
    echo "  局域网：${DIM}未开启（data/launcher.json 的 scope=local）${OFF}"
  fi
}

# ---------------------------------------------------------------- start
cmd_start() {
  local PORT="$1" pid

  if pid=$(running_pid); then
    if health_ok "$PORT"; then
      ok "已在运行（PID ${pid}），无需重复启动"
      print_addrs "$PORT"
      return 0
    fi
    warn "进程 $pid 在，但健康检查未通过；用 restart 可重建"
    return 1
  fi

  [ -x "$VENV_PY" ] || die "找不到 $VENV_PY —— 请先按《启动与关闭说明.md》附「首次准备」创建虚拟环境"
  mkdir -p "$ROOT/logs"

  local occ; occ=$(port_pid "$PORT")
  if [ -n "$occ" ]; then
    die "端口 $PORT 被占用（PID ${occ}）。换端口：bash scripts/labctl.sh start 5060"
  fi

  say "启动中… 端口 ${PORT}，日志 logs/run.log"
  cd "$ROOT/backend" || die "进入 backend 失败"
  nohup "$VENV_PY" -c "$BOOT_CODE" >> "$LOG_FILE" 2>&1 &
  pid=$!
  echo "$pid" > "$PID_FILE"
  cd "$ROOT" || true

  local i
  for i in $(seq 1 30); do
    if health_ok "$PORT"; then
      ok "启动成功（PID ${pid}）"
      print_addrs "$PORT"
      local m; m=$(model_line)
      [ -n "$m" ] && echo "  模型：${DIM}${m}${OFF}"
      return 0
    fi
    kill -0 "$pid" 2>/dev/null || break
    sleep 0.5
  done

  rm -f "$PID_FILE"
  echo "—— logs/run.log 末尾 ——" >&2
  tail -n 20 "$LOG_FILE" 2>/dev/null >&2
  die "启动失败（15 秒内健康检查未通过），请看上面的日志"
}

# ---------------------------------------------------------------- stop
cmd_stop() {
  local pid; pid=$(running_pid) || {
    local occ; occ=$(port_pid "$(read_port)")
    if [ -n "$occ" ]; then
      warn "端口 $(read_port) 上有进程 ${occ}，但不是本项目（命令行不匹配），未处理"
    else
      ok "系统未在运行"
    fi
    rm -f "$PID_FILE"
    return 0
  }

  say "停止中…（PID ${pid}，先 TERM 让它收尾）"
  kill -TERM "$pid" 2>/dev/null || die "发送 TERM 失败"

  local i
  for i in $(seq 1 10); do
    kill -0 "$pid" 2>/dev/null || { rm -f "$PID_FILE"; ok "已停止"; return 0; }
    sleep 0.5
  done

  warn "5 秒未退出，强制结束"
  kill -KILL "$pid" 2>/dev/null
  sleep 1
  rm -f "$PID_FILE"
  if kill -0 "$pid" 2>/dev/null; then die "进程 $pid 仍在，请手动检查"; fi
  ok "已强制停止"
}

# ---------------------------------------------------------------- status
cmd_status() {
  local PORT pid
  PORT=$(read_port)
  echo "${BOLD}SmartLab 状态${OFF}"

  if pid=$(running_pid); then
    echo "  进程：${GRN}运行中${OFF}（PID ${pid}）"
  else
    echo "  进程：${RED}未运行${OFF}"
  fi

  local occ; occ=$(port_pid "$PORT")
  if [ -n "$occ" ]; then
    echo "  端口：$PORT 监听中（PID ${occ}）"
  else
    echo "  端口：$PORT 未监听"
  fi

  if health_ok "$PORT"; then
    echo "  健康：$(curl -s -m 2 "http://127.0.0.1:$PORT/api/health")"
    echo "  首页：HTTP $(curl -s -o /dev/null -w '%{http_code}' -m 3 "http://127.0.0.1:$PORT/")"
    print_addrs "$PORT"
    local m; m=$(model_line)
    [ -n "$m" ] && echo "  模型：${DIM}${m}${OFF}"
  else
    echo "  健康：${RED}不可用${OFF}"
  fi

  echo "  日志：logs/run.log$([ -f "$LOG_FILE" ] && echo "（$(wc -l < "$LOG_FILE" | tr -d ' ') 行）")"
}

# ---------------------------------------------------------------- logs
cmd_logs() {
  [ -f "$LOG_FILE" ] || die "还没有日志（logs/run.log 不存在），先跑 start"
  if [ "${1:-}" = "-f" ]; then
    say "跟随 logs/run.log（Ctrl+C 退出）"
    tail -n 50 -f "$LOG_FILE"
  else
    tail -n "${1:-50}" "$LOG_FILE"
  fi
}

# ---------------------------------------------------------------- 入口
CMD="${1:-start}"
[ $# -gt 0 ] && shift || true

case "$CMD" in
  start)   cmd_start "${1:-$(read_port)}" ;;
  stop)    cmd_stop ;;
  restart)
    cmd_stop
    sleep 1
    cmd_start "${1:-$(read_port)}"
    ;;
  status)  cmd_status ;;
  logs)    cmd_logs "${1:-50}" ;;
  -h|--help|help) sed -n '2,13p' "$0" ;;
  *)
    # 第一个参数是纯数字时，当作端口启动：`labctl.sh 5060`
    if printf '%s' "$CMD" | grep -qE '^[0-9]+$'; then
      cmd_start "$CMD"
    else
      die "未知命令：${CMD}（可用：start stop restart status logs）"
    fi
    ;;
esac
