#!/usr/bin/env bash
# 交付前自检：编译 / 单元测试 / 接口冒烟 / 前端构建。
# 用法: bash scripts/verify.sh
# 退出码 0 = 全部通过，可直接分发。
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PORT="${PORT:-5079}"
pass=0; fail=0
ok()   { echo "  ✓ $1"; pass=$((pass+1)); }
bad()  { echo "  ✗ $1"; fail=$((fail+1)); }

echo "[1/5] Python 语法编译"
if python3 -m compileall -q "$ROOT/backend/server" >/dev/null 2>&1; then ok "backend/server 编译通过"
else bad "backend/server 编译失败"; fi

echo "[2/5] 后端单元 + 集成测试"
if (cd "$ROOT/backend" && python3 -m pytest -q -p no:cacheprovider >/tmp/verify_pytest.log 2>&1); then
  # pytest -q 的汇总行是「44 passed in 12.3s」；没有汇总时退回数进度点
  CNT=$(grep -oE '[0-9]+ passed' /tmp/verify_pytest.log | tail -1)
  [ -z "$CNT" ] && CNT="$(grep -oE '^\.+' /tmp/verify_pytest.log | tr -d '\n' | wc -c | tr -d ' ') 项通过"
  ok "pytest $CNT"
else
  bad "pytest 失败，详见 /tmp/verify_pytest.log"
fi

echo "[3/5] 接口冒烟（教师发布 → 学生判定 → 复盘 → 管理）"
SMOKE=$(bash "$ROOT/scripts/smoke.sh" "$PORT" 2>/dev/null | grep -E "^结果:")
if echo "$SMOKE" | grep -q "失败 0"; then ok "$SMOKE"; else bad "$SMOKE"; fi

echo "[4/5] 前端类型检查与构建"
if [ -d "$ROOT/frontend/node_modules" ]; then
  if (cd "$ROOT/frontend" && npx tsc --noEmit && pnpm build >/tmp/verify_build.log 2>&1); then
    ok "tsc + build 通过"
  else
    bad "前端构建失败，详见 /tmp/verify_build.log"
  fi
else
  echo "  - 跳过（frontend/node_modules 不存在，先 pnpm install）"
fi

echo "[5/5] 部署脚本与资源完整性"
for f in scripts/start_windows.bat scripts/labctl.sh backend/start.sh .env.example; do
  if [ -f "$ROOT/$f" ]; then ok "$f 存在"; else bad "$f 缺失"; fi
done
if grep -q "def resource_root" "$ROOT/backend/server/launcher/paths.py"; then
  ok "资源路径兼容（paths.resource_root）"
else
  bad "paths.py 缺少 resource_root，前端/模板会找不到"
fi
# 全平台统一 web 部署：不再提供 exe，源码分发包里不该残留 PyInstaller 配置
if [ -z "$(find "$ROOT/packaging" -maxdepth 1 \( -name '*.spec' -o -name 'build_portable*' \) 2>/dev/null)" ]; then
  ok "无 PyInstaller 残留（web 部署形态）"
else
  bad "packaging/ 仍有 exe 打包文件，与 web 部署形态冲突"
fi
# 交付约束：界面/文档里不得出现具体模型或厂商名，换引擎不该改代码
HITS=$(grep -rniE 'minicpm|openbmb|cosyvoice|sensevoice|moss-tts|llama-server' \
  --include='*.py' --include='*.md' --include='*.txt' --include='*.bat' --include='*.sh' \
  --include='*.spec' --include='*.tsx' --include='*.ts' --include='*.html' \
  --include='*.example' "$ROOT/backend" "$ROOT/frontend/src" "$ROOT/packaging" \
  "$ROOT/scripts" "$ROOT/.env.example" "$ROOT/启动与关闭说明.md" 2>/dev/null || true)
if [ -z "$HITS" ]; then
  ok "无具体模型/厂商名称（仅保留通用格式后缀）"
else
  echo "$HITS" | head -3
  bad "发现具体模型/厂商名称，应改为通用表述"
fi

echo
echo "================================"
echo "  通过 $pass / 失败 $fail"
echo "================================"
[ "$fail" -eq 0 ] || exit 1
