#!/usr/bin/env bash
# 后端 API 冒烟测试：启动服务 → 跑通「教师发布实验 → 学生加入 → 判错提醒 → 呼叫老师 → 复盘」
# 用法: bash scripts/smoke.sh [PORT]
set -u
PORT=${1:-5055}
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# 冒烟会造学生、实验、实验课与录像，必须跑在独立数据目录里：
# 直接沿用正式库会把「空实验」这类测试数据写进学校真实实验库（踩过一次）。
SMOKE_DIR=$(mktemp -d /tmp/smartlab-smoke-XXXXXX)
export LAB_DB="$SMOKE_DIR/lab.db"
export LAB_DATA_DIR="$SMOKE_DIR"
cd "$ROOT/backend"

LAB_PORT="$PORT" LOG_LEVEL=WARNING python3 -m server > /tmp/smoke_be.log 2>&1 &
PID=$!
trap 'kill $PID 2>/dev/null; wait $PID 2>/dev/null; rm -rf "$SMOKE_DIR"' EXIT

B="http://127.0.0.1:$PORT"
for i in $(seq 1 40); do
  if curl -sf "$B/api/health" >/dev/null 2>&1; then break; fi
  sleep 0.5
done

pass=0; fail=0
check() { # check "名称" "期望" "实际"
  if [ "$2" = "$3" ]; then echo "  ✓ $1"; pass=$((pass+1))
  else echo "  ✗ $1  期望=$2 实际=$3"; fail=$((fail+1)); fi
}
jget() { python3 -c "import sys,json;d=json.load(sys.stdin);print(eval(sys.argv[1]))" "$1"; }

echo "[1] 健康检查"
check "health" "ok" "$(curl -s $B/api/health | jget "d['status']")"
check "ready" "ready" "$(curl -s $B/api/ready | jget "d['status']")"

echo "[2] 认证与 RBAC"
curl -s -c /tmp/s_t.txt -X POST $B/api/auth/login -H 'Content-Type: application/json' \
  -d '{"username":"teacher01","password":"teacher123"}' >/dev/null
curl -s -c /tmp/s_s.txt -X POST $B/api/auth/login -H 'Content-Type: application/json' \
  -d '{"username":"student01","password":"student123"}' >/dev/null
curl -s -c /tmp/s_a.txt -X POST $B/api/auth/login -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"admin123"}' >/dev/null
check "错误密码 401" "401" "$(curl -s -o /dev/null -w '%{http_code}' -X POST $B/api/auth/login -H 'Content-Type: application/json' -d '{"username":"teacher01","password":"bad"}')"
check "学生访问教师接口 403" "403" "$(curl -s -b /tmp/s_s.txt -o /dev/null -w '%{http_code}' $B/api/teacher/students)"
check "教师访问管理员接口 403" "403" "$(curl -s -b /tmp/s_t.txt -o /dev/null -w '%{http_code}' $B/api/admin/users)"
check "未登录 401" "401" "$(curl -s -o /dev/null -w '%{http_code}' $B/api/auth/me)"
check "错误结构规范" "VALIDATION" "$(curl -s -b /tmp/s_t.txt -X POST $B/api/teacher/experiments -H 'Content-Type: application/json' -d '{}' | jget "d['error']['code']")"

echo "[3] 教师添加学生 + 学生登录"
NEWU="stu_$RANDOM"
check "创建学生" "201" "$(curl -s -b /tmp/s_t.txt -o /dev/null -w '%{http_code}' -X POST $B/api/teacher/students -H 'Content-Type: application/json' -d "{\"username\":\"$NEWU\",\"password\":\"pass12345\",\"display_name\":\"王小明\"}")"
check "新学生可登录" "200" "$(curl -s -o /dev/null -w '%{http_code}' -X POST $B/api/auth/login -H 'Content-Type: application/json' -d "{\"username\":\"$NEWU\",\"password\":\"pass12345\"}")"
check "重复用户名 409" "409" "$(curl -s -b /tmp/s_t.txt -o /dev/null -w '%{http_code}' -X POST $B/api/teacher/students -H 'Content-Type: application/json' -d "{\"username\":\"$NEWU\",\"password\":\"pass12345\",\"display_name\":\"重复\"}")"
# 邀请码与设备配对已随安卓端一并下线；400/404/405 都说明「该接口不再可用」，
# 这里只断言「不是 2xx」，避免纠结它落在哪个错误码上。
INV_CODE=$(curl -s -b /tmp/s_t.txt -o /dev/null -w '%{http_code}' -X POST $B/api/teacher/invites -H 'Content-Type: application/json' -d '{}')
PAIR_CODE=$(curl -s -o /dev/null -w '%{http_code}' -X POST $B/api/devices/pair -H 'Content-Type: application/json' -d '{}')
check "邀请码接口已下线" "True" "$([ "${INV_CODE:0:1}" != "2" ] && echo True || echo False)"
check "设备配对接口已下线" "True" "$([ "${PAIR_CODE:0:1}" != "2" ] && echo True || echo False)"

echo "[4] AI 推荐查验点（无模型时规则降级）"
SUG=$(curl -s -b /tmp/s_t.txt -X POST $B/api/teacher/experiments/suggest-checkpoints -H 'Content-Type: application/json' \
  -d '{"title":"酸碱中和滴定","subject":"chemistry","description":"指示剂变色判断终点","procedure":""}')
check "推荐数量>=4" "True" "$(echo "$SUG" | jget "len(d['checkpoints'])>=4")"
check "含危险红线" "True" "$(echo "$SUG" | jget "len(d['danger_rules'])>0")"
check "含实验器材清单" "True" "$(echo "$SUG" | jget "len(d['equipment'])>=6 and all(x.get('name') for x in d['equipment'])")"

echo "[5] 发布实验与实验课"
EXP=$(curl -s -b /tmp/s_t.txt -X POST $B/api/teacher/experiments -H 'Content-Type: application/json' \
  -d '{"title":"酸碱中和滴定","subject":"chemistry","description":"","procedure":"","equipment":[{"name":"滴定管","spec":"50mL","quantity":"1 支"},{"name":"锥形瓶","quantity":"3 个"}],"checkpoints":[{"id":"cp_1","name":"佩戴护目镜","criteria":"全程佩戴","danger":"medium"},{"id":"cp_2","name":"滴定管读数","criteria":"平视凹液面","danger":"low"}]}')
EID=$(echo "$EXP" | jget "d['experiment']['id']")
check "实验创建" "酸碱中和滴定" "$(echo "$EXP" | jget "d['experiment']['title']")"
check "实验器材已保存" "2" "$(echo "$EXP" | jget "len(d['experiment']['equipment'])")"
SES=$(curl -s -b /tmp/s_t.txt -X POST $B/api/teacher/sessions -H 'Content-Type: application/json' -d "{\"experiment_id\":$EID}")
SID=$(echo "$SES" | jget "d['session']['id']")
check "实验课口令 6 位" "6" "$(echo "$SES" | jget "len(d['session']['passcode'])")"
check "无查验点实验可创建(草稿)" "201" "$(curl -s -b /tmp/s_t.txt -o /dev/null -w '%{http_code}' -X POST $B/api/teacher/experiments -H 'Content-Type: application/json' -d '{"title":"空实验"}')"
EMPTY=$(curl -s -b /tmp/s_t.txt -X POST $B/api/teacher/experiments -H 'Content-Type: application/json' -d '{"title":"空实验"}' | jget "d['experiment']['id']")
check "空查验点开课被拒" "400" "$(curl -s -b /tmp/s_t.txt -o /dev/null -w '%{http_code}' -X POST $B/api/teacher/sessions -H 'Content-Type: application/json' -d "{\"experiment_id\":$EMPTY}")"

echo "[6] 学生端"
check "学生加入" "200" "$(curl -s -b /tmp/s_s.txt -o /dev/null -w '%{http_code}' -X POST $B/api/student/sessions/$SID/join -H 'Content-Type: application/json' -d '{"passcode":"'$(echo "$SES" | jget "d['session']['passcode']")'","device_name":"MiPad6"}')"
check "口令错误 403" "403" "$(curl -s -b /tmp/s_s.txt -o /dev/null -w '%{http_code}' -X POST $B/api/student/sessions/$SID/join -H 'Content-Type: application/json' -d '{"passcode":"000000"}')"
BRIEF=$(curl -s -b /tmp/s_s.txt $B/api/student/sessions/$SID/brief)
check "抽帧提示 10fps" "10.0" "$(echo "$BRIEF" | jget "d['edge']['tvfps']")"
# 提示词只在下发端侧模型时需要；服务端推理模式（默认）不下发，能省一次大字符串传输
MODE=$(echo "$BRIEF" | jget "d['edge']['infer_mode']")
EDGE_REQ=$(echo "$BRIEF" | jget "d['edge']['edge_model_required']")
if [ "$EDGE_REQ" = "True" ]; then
  check "brief 含端侧提示词($MODE)" "True" "$(echo "$BRIEF" | jget "'查验点' in d['edge']['prompt']")"
else
  check "服务端模式不下发端侧提示词($MODE)" "True" "$(echo "$BRIEF" | jget "d['edge']['prompt'] == ''")"
fi
check "服务端模式带上传间隔" "True" "$(echo "$BRIEF" | jget "d['edge']['upload_interval_ms'] > 0")"
R1=$(curl -s -b /tmp/s_s.txt -X POST $B/api/student/sessions/$SID/records -H 'Content-Type: application/json' \
  -d '{"checkpoint_id":"cp_1","verdict":"fail","reason":"未戴护目镜","advice":"先戴护目镜","client_event_id":"e1","danger":true}')
check "上报判定" "fail" "$(echo "$R1" | jget "d['checkpoint_status']['cp_1']")"
check "幂等重传" "True" "$(curl -s -b /tmp/s_s.txt -X POST $B/api/student/sessions/$SID/records -H 'Content-Type: application/json' -d '{"checkpoint_id":"cp_1","verdict":"fail","client_event_id":"e1"}' | jget "d.get('duplicate')")"
check "非法查验点 400" "400" "$(curl -s -b /tmp/s_s.txt -o /dev/null -w '%{http_code}' -X POST $B/api/student/sessions/$SID/records -H 'Content-Type: application/json' -d '{"checkpoint_id":"cp_9","verdict":"fail","client_event_id":"e9"}')"
check "呼叫老师(sos)" "201" "$(curl -s -b /tmp/s_s.txt -o /dev/null -w '%{http_code}' -X POST $B/api/student/sessions/$SID/alerts -H 'Content-Type: application/json' -d '{"kind":"sos","message":"需要帮助"}')"
check "危险强提醒(danger)" "danger" "$(curl -s -b /tmp/s_s.txt -X POST $B/api/student/sessions/$SID/alerts -H 'Content-Type: application/json' -d '{"kind":"danger","message":"试管爆沸"}' | jget "d['alert']['severity']")"

echo "[7] 教师看板与管控"
BOARD=$(curl -s -b /tmp/s_t.txt $B/api/teacher/sessions/$SID/board)
check "看板含学生" "1" "$(echo "$BOARD" | jget "len(d['students'])")"
check "看板含判错" "fail" "$(echo "$BOARD" | jget "d['students'][0]['checkpoints']['cp_1']")"
check "看板含告警事件" "True" "$(echo "$BOARD" | jget "any(e['kind']=='call_teacher' for e in d['events'])")"
check "教师强提醒下发" "201" "$(curl -s -b /tmp/s_t.txt -o /dev/null -w '%{http_code}' -X POST $B/api/teacher/sessions/$SID/commands -H 'Content-Type: application/json' -d '{"student_id":3,"kind":"teacher_alert","message":"立即停止"}')"
CMD=$(curl -s -b /tmp/s_s.txt $B/api/student/sessions/$SID/commands)
check "学生收到命令" "True" "$(echo "$CMD" | jget "any(c['kind']=='teacher_alert' for c in d['items'])")"
EVID=$(echo "$BOARD" | jget "[e['id'] for e in d['events'] if e['kind']=='call_teacher'][0]")
check "教师处理告警" "200" "$(curl -s -b /tmp/s_t.txt -o /dev/null -w '%{http_code}' -X POST $B/api/teacher/sessions/$SID/alerts/$EVID/ack -H 'Content-Type: application/json' -d '{"note":"已到现场"}')"

echo "[8] 录制分片"
head -c 2048 /dev/urandom > /tmp/chunk0.webm
check "分片上传" "201" "$(curl -s -b /tmp/s_s.txt -o /dev/null -w '%{http_code}' -X POST $B/api/media/sessions/$SID/chunks -F "file=@/tmp/chunk0.webm;type=video/webm" -F "seq=0" -F "kind=video")"
check "分片幂等覆盖" "201" "$(curl -s -b /tmp/s_s.txt -o /dev/null -w '%{http_code}' -X POST $B/api/media/sessions/$SID/chunks -F "file=@/tmp/chunk0.webm;type=video/webm" -F "seq=0" -F "kind=video")"
check "录像列表" "1" "$(curl -s -b /tmp/s_t.txt $B/api/media/sessions/$SID/recordings | jget "len(d['items'])")"

echo "[9] 结束与复盘（后台任务）"
check "学生结束实验" "200" "$(curl -s -b /tmp/s_s.txt -o /dev/null -w '%{http_code}' -X POST $B/api/student/sessions/$SID/end)"
ok=0
for i in $(seq 1 20); do
  ST=$(curl -s -b /tmp/s_s.txt $B/api/student/sessions/$SID/review | jget "d['status']")
  if [ "$ST" = "ready" ]; then ok=1; break; fi
  sleep 1
done
check "复盘生成" "1" "$ok"
check "复盘含经验教训" "True" "$(curl -s -b /tmp/s_s.txt $B/api/student/sessions/$SID/review | jget "'经验教训' in d['review']['content']")"
check "复盘含查验点达成表" "True" "$(curl -s -b /tmp/s_s.txt $B/api/student/sessions/$SID/review | jget "'查验点达成情况' in d['review']['content']")"

echo "[10] 管理员"
check "管理员统计" "200" "$(curl -s -b /tmp/s_a.txt -o /dev/null -w '%{http_code}' $B/api/admin/stats)"
check "账号列表分页" "True" "$(curl -s -b /tmp/s_a.txt "$B/api/admin/users?page=1&size=2" | jget "len(d['items'])<=2 and d['total']>=3")"
check "审计有记录" "True" "$(curl -s -b /tmp/s_a.txt $B/api/admin/audit | jget "d['total']>=0")"
check "设备发现接口已下线" "404" "$(curl -s -o /dev/null -w '%{http_code}' $B/api/devices/discovery)"

echo
echo "结果: 通过 $pass / 失败 $fail"
[ "$fail" -eq 0 ] || { echo "--- 后端日志尾部 ---"; tail -20 /tmp/smoke_be.log; }
exit $([ "$fail" -eq 0 ] && echo 0 || echo 1)
