# 接口调用方法（教师机后端 + 端侧模型）

本文分两部分：

1. **后端 REST / 实时接口**——网页前端实际调用的契约；
2. **模型调用方法**——视觉模型的部署与请求格式。

> 统一约定：
> - 所有接口前缀 `/api`，请求/响应都是 JSON（UTF-8），上传除外（multipart）。
> - 鉴权：**只用 HttpOnly cookie**（`lab_at` / `lab_rt`，`SameSite=Lax`）。服务端不下发任何
>   JS 可读的令牌，响应体里也没有 `access_token`——即使页面被注入脚本也偷不走令牌。
> - **令牌不进 URL**，也不进 localStorage。
> - 错误统一为 `{"error":{"code","message","request_id"}}`，`request_id` 与服务端日志一一对应。

> **范围说明**：正文只详述**核心链路**接口（认证、教师、学生、媒体、运维）。
> 管理员账号管理与埋点类接口见文末「附录 A 未展开接口」，只列路径不展开字段——
> 需要完整字段时以运行时路由表（`app.url_map`）为准。

> **v2.3 已移除**（调用会得到 404/405，属预期）：
> `/api/devices/*`（设备发现/配对/心跳）、`/api/teacher/invites`（邀请码）、
> `/api/speech/*` 与 `/tts/*`（服务端语音合成）。学生端统一用账号密码在网页端登录。
>
> **语音能力仍然存在，但换了实现**：朗读由浏览器 `speechSynthesis` 完成（无服务端 TTS、
> 无音频文件，离线可用）；语音提问见第四节的 `/ask`，识别优先走服务端 OpenAI 兼容的
> `/audio/transcriptions`（配置 `ASR_MODEL`），未配置时前端退回浏览器识别或让学打字。

---

## 一、认证

| 方法 | 路径 | 角色 | 说明 |
|---|---|---|---|
| POST | `/api/auth/login` | 公开 | `{username,password}` → `Set-Cookie: lab_at/lab_rt`，**响应体只有 user**，不含令牌 |
| POST | `/api/auth/refresh` | 公开 | 读 `lab_rt` cookie，一次性轮换（旧令牌立即失效），新 cookie 覆盖旧的 |
| POST | `/api/auth/logout` | 任意 | 容忍过期令牌，清 cookie 并吊销该用户全部刷新令牌；`{"scope":"device"}` 只清本机 cookie（实验室专用端换学生时用，不踢掉学生自己手机上的登录） |
| GET | `/api/auth/me` | 登录 | 当前用户 |
| POST | `/api/auth/password` | 登录 | `{old_password,new_password}`，改密后强制重新登录 |

```bash
# 登录：令牌只出现在 Set-Cookie 里
curl -i -c jar.txt -X POST http://127.0.0.1:5055/api/auth/login \
  -H 'Content-Type: application/json' -d '{"username":"teacher01","password":"teacher123"}'
# → Set-Cookie: lab_at=<jwt>; HttpOnly; SameSite=Lax
# → Set-Cookie: lab_rt=<jwt>; HttpOnly; SameSite=Lax
# → {"id":2,"username":"teacher01","role":"teacher","name":"张老师"}   ← 注意：没有 access_token 字段

# 刷新：cookie 自动携带，无需 body
curl -i -b jar.txt -c jar.txt -X POST http://127.0.0.1:5055/api/auth/refresh
# 旧 lab_rt 立即作废（重放返回 401）
```

## 三、教师端

| 方法 | 路径 | 说明 |
|---|---|---|
| GET/POST | `/api/teacher/students` | 学生列表（分页/搜索，可按 `grade`、`class_name` 筛）/ 添加（可带 `grade`、`class_name`）；`POST /students/batch` 批量导入（逐行返回失败原因，`grade`/`class_name` 可作为整批默认值） |
| PATCH | `/api/teacher/students/<sid>` | 仅启用/停用（改密走管理员，避免教师越权） |
| DELETE | `/api/teacher/students/<sid>` | 删除（软删除）本班学生：账号不可登录，历史实验/复盘保留 |
| POST | `/api/teacher/students/batch-delete` | 批量删除本班学生 `{ids:[...]}`；非本班/不存在的账号逐条跳过并返回原因 |
| GET/POST | `/api/teacher/experiments` | 统一实验库（教师 + 管理员）：列表（全校共享池，不分作者，可按 `grade`/`subject` 筛）/ 新建（一律共享，可带 `grade`/`subject`） |
| GET/PUT/DELETE | `/api/teacher/experiments/<eid>` | 实验详情 / 更新 / 删除（**任何教师与管理员都能更新，包括管理员创建的实验**；删除仅限作者与管理员，且已被他人开过课时拒绝）。实验对象含 `equipment[]`（实验器材，`{id,name,spec,quantity,note,source}`）：`source ∈ manual/ai/rule` 说明来源（教师填 / 模型推荐 / 升级时内置基线补齐），预习详情、预习推送与课堂大屏都按这份清单展示 |
| POST | `/api/teacher/experiments/<eid>/clone` | 复制实验到自己名下（副本同样共享；编辑已无需复制，主要用作另存草稿） |
| GET/POST/PUT/DELETE | `/api/teacher/experiments/<eid>/push-previews` | 实验预习推送：`POST {student_ids:[...], note?, lab_id?, location?, class_time?}` 追加/更新；`PUT` 以 `student_ids` 为最终名单整体替换（空数组=取消全部），可选 `sync_booking:true` + `scheduled_at`（UTC ISO）把实验室与时间同步成一条实验预约（同实验室同时间幂等复用，冲突时回 `booking_error` 但不影响推送）；`DELETE` 取消全部。`lab_id`（实验室，自动带出实验室名）、`location`（实验地点）与 `class_time`（实验课时间，含日期与时间：提交 `YYYY-MM-DDTHH:mm`，落库/展示为 `YYYY-MM-DD HH:mm`）会同实验名称、实验器材（取实验的 `equipment[]`，最多摘要 8 项）一起写进推送记录与站内通知（只能推给自己的学生，越权 id 逐条跳过；实验室不存在返回 404）/ `GET` 查看已推送给谁（含 `lab_id`、`lab_name`、`location`、`class_time`） |
| POST | `/api/student/experiments/<eid>/preview-read` | 学生打开预习详情后标记该条推送已读（幂等） |
| POST | `/api/teacher/experiments/suggest-checkpoints` | **模型主动推荐实验设计**：`{title, subject, description?, procedure?}` → `{objective, description, procedure, equipment[], checkpoints[], danger_rules[], record_template[], sections[], filled_by_rule[], truncated, engine, provider}`；`provider ∈ sciencepal/local_model/rule` 表示推荐来源（`/stream` 为 SSE 版本，边生成边显示） |
| GET/POST | `/api/labs` | 统一实验室库（教师 + 管理员）：列表（全校实验室，不分作者，可按 `subject` 筛）/ 新建（一律共享，`subjects` 为多值数组） |
| GET/POST/DELETE | `/api/meta/options` | 统一字典（年级 `grade` / 班级 `class` / 科目 `subject`）：`GET ?kind=` 列出、`POST {kind,name}` 新增（教师+管理员，重名幂等）、`DELETE /<id>` 教师与管理员均可（教师端不再提供基础数据管理页，仅在下拉里就地新增） |
| GET/PUT/DELETE | `/api/labs/<lid>` | 实验室详情（含座位坐标）/ 更新布局（管理员与教师都能改，正在上课时拒绝改布局）/ 删除（有历史课会拒绝，改为停用） |
| GET | `/api/teacher/sessions` | 我的实验课列表 |
| POST | `/api/teacher/sessions` | 发起实验课 → 返回 6 位课堂口令；可带 `lab_id` 排座位、`ai_auto_check`（默认 true）决定本课是否开启 AI 实时查验 |
| GET | `/api/teacher/sessions/<sid>/seats` | 本节座位表：每座学生 + 未选座名单 |
| POST | `/api/teacher/sessions/<sid>/seats` | 教师替学生排座 `{student_id, seat_label}` |
| DELETE | `/api/teacher/sessions/<sid>/seats/<student_id>` | 清空某学生的座位 |
| PATCH | `/api/teacher/sessions/<sid>/lab` | 课上更换实验室（已有人选座时拒绝） |
| GET | `/api/teacher/sessions/<sid>/board` | 看板：每学生各查验点状态 + 事件流 |
| POST | `/api/teacher/sessions/<sid>/commands` | `{student_id, kind, payload:{message}}`，`kind ∈ teacher_alert / pause / resume / reload_checkpoints`。`teacher_alert` 与学生页面顶部告警条 + 提示音联动；`speak` 已随语音移除（仍容忍但只当文字提醒） |
| POST | `/api/teacher/sessions/<sid>/alerts/<event_id>/ack` | 处理告警（学生端收到 `session.alert_ack`） |
| GET | `/api/teacher/sessions/<sid>/timeline` | 时间轴（复盘回放） |
| GET | `/api/teacher/sessions/<sid>/reviews` | **复盘名册**（以加入学生为准，未产生事件的学生也在内）：每生 `review_status ∈ ready/generating/missing`、得分、过程计数；支持 `status`、`q`、`sort=name/score/score_asc/risk` |
| POST | `/api/teacher/sessions/<sid>/reviews/generate` | 批量补生成复盘，`{student_ids?}`；缺省为全班未生成的学生，已生成的不重复生成 |
| POST | `/api/teacher/reviews/<session_id>/<student_id>/regenerate` | 删旧复盘并重新排队（让新补的教师点评进入报告） |
| DELETE | `/api/teacher/reviews/<session_id>/<student_id>` | 删除单个学生的复盘：撤掉排队/执行中的生成任务，教师点评保留，学生端回到「未生成」 |
| POST | `/api/teacher/sessions/<sid>/reviews/delete` | 批量删除，`{student_ids:[...]}`，返回 `deleted/skipped/total`；空数组报 400（不默认删全班） |
| GET | `/api/teacher/sessions/<sid>/reviews.csv` | 导出整班复盘成绩单（UTF-8 BOM，Excel 直开不乱码） |
| GET | `/api/teacher/reviews` | 最近 50 条复盘（仅本人实验课，管理员可见全部） |
| GET | `/api/teacher/reviews/<session_id>/<student_id>` | 单个学生复盘详情 + 教师点评 |
| POST | `/api/teacher/reviews/<session_id>/<student_id>/notes` | 教师点评 |
| GET | `/api/teacher/sessions/<sid>/records` | **实验档案名册**：每生档案状态（`draft/submitted/reviewed/returned`，空串=未建立）、已填项数、档案分；`summary` 含待批阅/已批阅/未建立计数 |
| GET | `/api/teacher/sessions/<sid>/records/<student_id>` | 单个学生的档案详情（记录表 + 逐项数值 + 现象结论） |
| POST | `/api/teacher/sessions/<sid>/records/<student_id>/review` | **批阅档案**：`{score, comment, action:"approve|return"}`；草稿状态回 409 `RECORD_NOT_SUBMITTED`，退回后学生可继续修改 |
| POST | `/api/teacher/sessions/<sid>/end` | 结束实验课（有内容的档案草稿自动转为「待批阅」） |
| GET | `/api/teacher/bookings` | **我给实验课排的预约**（管理员可见全部）；默认只列还没开始的，`?include_past=1` 连最近已开始的也列；每项带 `preview_pushed_at` / `preview_count`（0 表示还没推送实验预习） |
| POST | `/api/teacher/bookings` | 预约实验课 `{experiment_id, lab_id, scheduled_at, duration_min?, note?, push_preview?, student_ids?}`；`scheduled_at` 为 ISO 时间（前端提交前 `toISOString()` 转 UTC）；同一实验室或同一教师同一时段已有预约回 409。`push_preview=true` 时顺手把实验预习推给本班学生（`student_ids` 缺省=全班，预习里带实验室与上课时间），响应多一个 `preview:{pushed, skipped, error?}`；推送失败不影响预约本身 |
| POST | `/api/teacher/bookings/<bid>/push-preview` | **补推实验预习**（预约列表里「未推送预习」的一键处理）；可选 `{student_ids}`，缺省=本班全体；成功后在预约上记 `preview_pushed_at` / `preview_count` |
| DELETE | `/api/teacher/bookings/<bid>` | 取消预约（仅预约人/管理员，已上过课的拒绝） |

### 实验室与座位表

一次实验的座位关系是三层：`LabRoom`（实验室，保存行列与被停用的座位）→
`Session.lab_id`（这节课用了哪一间）→ `SeatAssignment`（这节课谁坐哪）。

- **座位按课隔离**：同一间实验室一天上多节课，上一节的座位不会带到下一节；
- **占用靠唯一索引**：`(session_id, seat_label)` 与 `(session_id, student_id)` 都是数据库唯一索引，
  40 人同时点同一个座位只有一个人成功，其余得到 `409 SEAT_TAKEN`（应用层只负责给友好提示）；
- **停用座位**：柱子、水槽、讲台位置用 `disabled:["A1"]` 记录，不参与选座；
  收缩行列时会自动丢掉网格外的停用标记。

```bash
# 1. 建实验室：6 行 8 列，A1 是柱子
curl -b jar.txt -X POST http://127.0.0.1:5055/api/labs \
  -H 'Content-Type: application/json' \
  -d '{"name":"化学实验室 A","code":"A-305","rows":6,"cols":8,"disabled":["A1"],"shared":true}'
# → {"lab":{"id":1,"seat_total":47,...},"seats":[{"label":"A1","disabled":true},...]}

# 2. 开课时带上 lab_id：学生加入后先选座，再进实验控制台
curl -b jar.txt -X POST http://127.0.0.1:5055/api/teacher/sessions \
  -H 'Content-Type: application/json' -d '{"experiment_id":1,"lab_id":1}'

# 3. 学生选座
curl -b stu.txt -X POST http://127.0.0.1:5055/api/student/sessions/5/seats \
  -H 'Content-Type: application/json' -d '{"seat_label":"B3"}'
# 被抢：409 {"error":{"code":"SEAT_TAKEN","message":"座位 B3 已被 李明 占用"}}
```

## 四、学生端（浏览器）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/student/experiments` | 本班实验（含当前 live 会话） |
| GET | `/api/student/sessions/live` | 局域网内可加入的实验课 |
| POST | `/api/student/sessions/<sid>/join` | `{passcode}` 口令校验（不设口令则不校验）；实验室专用端可再带 `{lab_id, seat_label}`，入课即按设备位置占座（实验室不一致 409 `LAB_MISMATCH`，座位被占 409 `SEAT_TAKEN`，两种失败都不会先建入课记录） |
| GET | `/api/student/sessions/<sid>/brief` | **端侧所需的一切**：`edge.infer_mode / edge_model_required / upload_interval_ms / tvfps / focus_ids / checkpoint_schema / danger_rules`；`edge.voice = {asr, tts}` 声明语音识别走服务端还是浏览器、朗读由谁负责；`edge.digital_human = {enabled, name, avatar, provider, proactive, speak}` 声明数字人指导能力（老版本服务端无此字段，按未开启处理）；仅 `local_edge` 模式下发 `prompt`；`seat` 为本人座位（未选座为 `null`） |
| GET | `/api/student/sessions/<sid>/seats` | 座位表 + `my_seat`（需先 join；未排座位时 `lab=null`） |
| POST | `/api/student/sessions/<sid>/seats` | 选座 `{seat_label:"B3"}`；重复调用即换座，座位被占回 409 `SEAT_TAKEN` |
| DELETE | `/api/student/sessions/<sid>/seats` | 释放自己的座位 |
| POST | `/api/student/sessions/<sid>/start` | 开始实验（有座位时同时把座位标记为已入座） |
| POST | `/api/student/sessions/<sid>/heartbeat` | 心跳（教师端显示「在线」） |
| POST | `/api/student/sessions/<sid>/records` | 上报一条判定（`client_event_id` 幂等） |
| POST | `/api/student/sessions/<sid>/records/batch` | 批量补传（≤50 条） |
| GET | `/api/student/sessions/<sid>/record` | **我的实验档案**：`template`（老师定义的数据记录表）+ `record`（未建立时为 `null`）+ `editable` |
| POST | `/api/student/sessions/<sid>/record` | 建立/保存档案草稿 `{rows:[{field_id,value,source:"manual|ai"}], notes}`；模板外的字段被忽略，重复保存是覆盖同一份 |
| POST | `/api/student/sessions/<sid>/record/submit` | 提交批阅：必填缺项回 400，提交后锁定（改需教师退回） |
| POST | `/api/student/sessions/<sid>/record/ai-fill` | **AI 识别填写**：`{image}` → `{values:[{field_id,value,confidence,reason}]}`，只返回建议值不落库 |
| POST | `/api/student/sessions/<sid>/frames` | 关键帧证据（JPEG base64 ≤1.5MB） |
| POST | `/api/student/sessions/<sid>/frames/infer` | **服务端推理**：`{image, ts_ms}` → 立即 `202 {accepted, position, seq}`；结果经 `infer.result` 推回 |
| POST | `/api/student/sessions/<sid>/alerts` | `kind=sos|help|danger` |
| POST | `/api/student/sessions/<sid>/ask` | **语音/文字提问**：`multipart` 字段 `audio`（webm/opus ≤8MB）或 JSON `{question}` → `{question, answer, via}`；同一学生同一节课最小间隔 2 秒；语音交互关闭时回 409 `VOICE_DISABLED` |
| POST | `/api/student/tts` | **可选的服务端合成**：`{text}` → `audio/mpeg` 字节；未配置合成模型回 409 `TTS_UNAVAILABLE`（前端退回浏览器朗读）；同一学生 1.2 秒内只合成一次 |
| POST | `/api/student/sessions/<sid>/digital-guide` | **数字人现场指导**：`{trigger, step_index?, message?, checkpoint_id?, verdict?}` → `{guide, avatar, spec, steps, progress, trigger}`；见下节；同一学生同一节课最小间隔 1.5 秒 |
| GET | `/api/student/sessions/<sid>/commands` | 轮询兜底拉命令（并标记 delivered） |
| POST | `/api/student/commands/<cid>/ack` | 命令回执 |
| POST | `/api/student/sessions/<sid>/end` | 结束 → 入队生成复盘 |
| GET | `/api/student/sessions/<sid>/review` | `{"status":"pending"}` 或 `{"status":"ready","review":{...}}` |
| GET | `/api/student/history` | 我的历史实验与得分 |

### 教室专用端（班级大屏，登录前可用）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/classroom/classes` | 可选年级与班级：按学生实际的（年级, 班级）组合聚合，再并上字典里还没分配到学生的班 → `items[]` 每项 `grade/name/students`（`grade` 空串 = 该班还没有年级信息），另附 `grades[]`（年级字典 ∪ 学生实际年级，供年级选择用，按「学段 + 序号」排序：初一…初三、高一…高三）；只有人数，不含学生名单 |
| GET | `/api/classroom/tasks` | **本班实验任务**：`?class_name=`（必填，缺失/空 400 `VALIDATION`）`&grade=`（可选，不传 = 该班所有年级）→ `{grade, class_name, students, live[], items[]}`；`items[].experiment` 是完整预习内容（简介/步骤/查验点/红线），`items[].preview` 是本班推送的合并结果（`note/lab_name/location/class_time/teacher_name/pushed_at/students/read`，未推送为 `null`），`items[].live_session` 标记该实验是否正在进行 |

页面 `/classroom`：先选年级（`全部年级` 或某一个年级）、再选该年级下的班级（两者都存本机
localStorage，可随时换）→ 只读展示任务列表与预习详情，每 15 秒轮询一次。
任务 = 本班老师创建的实验 + 已推送给本班学生的实验；刻意不下发学生姓名、学号、判定结果与
课堂口令 —— 大屏挂在教室里，路过的人都能看到。

### 实验室专用端（常驻公用设备，登录前可用）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/terminal/labs` | 启用中的实验室 + 座位表布局：`id/name/code/location/rows/cols/subjects/disabled/seat_total`；只下发画座位表所需字段，不含备注与创建人 |
| GET | `/api/terminal/live` | 进行中的实验课概览：`title/experiment_title/teacher_name/lab_id/lab_name/students`；不含口令、学生名单与判定数据 |
| GET | `/api/terminal/upcoming` | **将要开始的预约**：`?lab_id=`（本机登记的设备位置，不传=全部）`&hours=`（默认 72）→ 每项 `experiment_title/teacher_name/lab_name/lab_code/scheduled_at/duration_min/note`；同样不含口令、名单与判定数据 |

页面流程：设备位置由现场**人工登记**——从上面的实验室列表里选一间，再点选这台设备的座位，
位置存本机；不需要登录，也不需要任何设备账号，不使用识别码（识别码方案已取消：
`POST /api/terminal/bind`、`POST /api/labs/<lid>/join-code` 均已删除）。

学生在同一页面登录自己的账号 → 老师开始实验后点「加入实验」。加入时前端把
`{lab_id, seat_label}` 一并提交给 `/api/student/sessions/<sid>/join`，由后端占座；
换学生时用 `POST /api/auth/logout {"scope":"device"}` 只退本机登录态。
待机画面除「进行中的实验课」外还会显示这间实验室的预约（学生进门即知接下来有什么课）。

**教师登录**：同一页面也接受教师账号。登录后显示实验任务列表（`GET /api/teacher/experiments`），
点「预习详情」可看完整的预习内容；开课仍在工作台的「实时看板」里做（本页不提供开课入口）。
管理员账号在这台公用设备上会被提示退出，避免把管理操作留在无人看管的机器上。

判定上报示例（幂等：同一 `client_event_id` 重发返回 `duplicate:true`，不会重复计数）：

```bash
curl -X POST http://127.0.0.1:5055/api/student/sessions/1/records \
  -H "Authorization: Bearer $API_KEY" -H 'Content-Type: application/json' -d '{
    "client_event_id":"8f2c…","checkpoint_id":"cp_1","verdict":"fail",
    "reason":"滴定管尖有气泡","advice":"排气泡","confidence":0.82,"danger":false,"engine":"local_edge"}'
# → {"ok":true,"checkpoint_status":{"cp_1":"fail"}}
```

`verdict` 取值：`pass`（合格）/ `fail`（不合格）/ `warn`（看不清）/ `unknown`。
`danger=true` 且 `verdict=fail` 时服务端把事件升级为 `danger` 级别，教师端红色强提醒。

### 服务端推理（`INFER_MODE=server`，默认）

学生端只抽帧上传，判定在教师机完成，结果异步推回。上传接口**不等待模型**：

```bash
curl -X POST http://127.0.0.1:5055/api/student/sessions/1/frames/infer \
  -H "Authorization: Bearer $API_KEY" -H 'Content-Type: application/json' \
  -d '{"image":"<JPEG base64，长边448>","ts_ms":1792295720121}'
# 202 {"accepted":true,"position":1,"seq":1,"server_time_ms":1792295720200}
# 200 {"accepted":false,"reason":"inflight"}   ← 上一帧还没判完，本帧直接丢弃
```

判定结果（WebSocket / SSE 的 `infer.result` 事件，房间 `student:{uid}` + `session:{sid}`）：

```json
{
  "seq": 1, "session_id": 1, "student_id": 3, "ts": 1792295720,
  "engine": "vision-model", "latency_ms": 412, "busy": false,
  "verdicts": [
    {"checkpoint_id": "cp_1", "verdict": "pass", "reason": "", "advice": ""},
    {"checkpoint_id": "cp_2", "verdict": "fail", "reason": "滴定管尖有气泡", "advice": "排气泡",
     "checkpoint_status": {"cp_1": "pass", "cp_2": "fail"}}
  ],
  "danger": false, "danger_level": "low", "danger_msg": "", "call_teacher": false,
  "summary": "——"
}
```

服务端繁忙或超时时推 `{"busy": true, "message": "服务器繁忙，稍后继续检测"}`，学生端据此提示而不报错。
判定入库使用去重键 `srv-{session}-{student}-{seq}-{checkpoint}`，弱网重传不会重复计分。

### 流式增量 `infer.delta`（过程信息，可忽略）

模型在教师机上流式推理时，判定文本边生成边推给学生端，形成"AI 正在看…"的实时反馈。
这是**纯增量**事件：不订阅它的客户端行为与改造前完全一致。

```json
{"session_id": 1, "seq": 1, "index": 1, "text": "{\"verdicts\":[{\"checkpoint_id\":"}
```

| 字段 | 说明 |
|---|---|
| `seq` | 与 `infer.result` 同一个帧序号；`seq` 变化说明换了一帧，前端应清空重来 |
| `index` | 本帧内第几次推送，从 1 递增，用于丢弃乱序到达的旧包 |
| `text` | 本次增量文本。**不是**完整 JSON，不要单独解析，只能拼接展示 |

三条约定必须遵守，否则会出问题：

1. **只发给学生本人**（房间 `student:{uid}`），不发 `session:{sid}`。发到班级房间会让 40 个学生的字幕互相串台。
2. **`text` 是拼图碎片**，`index` 连续拼接才是模型原文。前端建议只保留末尾若干字符做展示，不做 JSON 解析。
3. **以 `infer.result` 为准**。`infer.delta` 可能中途停止（引擎不支持流式、超出推送上限、推理超时），最终判定永远看 `infer.result`。

推送节奏由服务端控制，客户端无需节流：攒够 `LAB_STREAM_FLUSH_MS`（默认 80ms）才发一次，
单帧最多 `LAB_STREAM_MAX_DELTAS`（默认 40）条、累计 400 字符，超出后静默直到 `infer.result`。

> 引擎不支持 `stream: true`（回 4xx/5xx）时服务端自动退回一次性调用，判定照常产出，
> `infer.result.engine` 会带 `_nostream` 后缀（如 `server_recheck_nostream`），可据此判断本帧没走流式。

**限流与丢弃策略**（服务端强制，客户端不必自己算）：

| 策略 | 默认 | 效果 |
|---|---|---|
| 每学生同时 1 帧在途 | 固定 | 上一帧未完成时新帧 `accepted=false`，保证判定「新鲜」 |
| 全局并发 | `LAB_INFER_CONCURRENCY=2` | 保护 CPU/GPU 不被瞬时突增压垮 |
| 队列上限 | `LAB_INFER_QUEUE=48` | 满时丢最旧帧 |
| 帧存活 | `LAB_FRAME_TTL_MS=1500` | 排队超过 1.5 秒的帧直接丢，不判过期画面 |
| 单帧超时 | `LAB_INFER_TIMEOUT=20` | 超时回 `busy`，线程不悬挂 |

### 语音问答 `/ask`

学生在实验过程中问「这一步为什么…」时的同步接口：音频先转文字（服务端 ASR，可选），
再结合本节课的查验点、危险红线与当前进度生成 1~3 句口语化回答，前端用浏览器朗读出来。

可选的 `frames`（最多 6 帧 base64 JPEG/WebP，时间从早到晚）会把学生刚才的操作画面一并交给
视觉模型：学生问的常是「我刚才这一步对不对」，只给当前一帧看不出操作过程。画面链路失败时
自动退回纯文本回答，不会因此让人问不了问题。

```bash
# 文字提问（浏览器识别成功、或学生打字）
curl -X POST http://127.0.0.1:5055/api/student/sessions/1/ask \
  -H "Authorization: Bearer $API_KEY" -H 'Content-Type: application/json' \
  -d '{"question":"稀释硫酸为什么先加水？"}'
# → {"question":"…","answer":"…","via":"text","frames":0}

# 带最近几帧画面提问（前端采集缓冲里的图；接受 data:image/...;base64, 前缀）
curl -X POST http://127.0.0.1:5055/api/student/sessions/1/ask \
  -H "Authorization: Bearer $API_KEY" -H 'Content-Type: application/json' \
  -d '{"question":"我刚才这一步对吗？","frames":["data:image/jpeg;base64,..."]}'
# → {"question":"…","answer":"…","via":"text","frames":1}

# 语音提问（录音 webm/opus，≤8MB；需在服务端配置 ASR_MODEL）
# 多部分上传时画面帧走表单字段 frames（JSON 字符串），例如 -F 'frames=["data:image/jpeg;base64,..."]'
curl -X POST http://127.0.0.1:5055/api/student/sessions/1/ask \
  -H "Authorization: Bearer $API_KEY" -F "audio=@ask.webm"
# → {"question":"识别出的文字","answer":"…","via":"server_asr","frames":0}
```

| 状态 | code | 含义 / 前端应做什么 |
|---|---|---|
| 503 | `ASR_UNAVAILABLE` | 服务端没配 `ASR_MODEL` 或识别失败 → 退回浏览器识别 / 提示打字 |
| 502 | `MODEL_ERROR` | 模型调用失败 → 提示稍后再问或呼叫老师 |
| 429 | `RATE_LIMITED` | 同一学生同一节课 2 秒内重复提问（`ASK_MIN_INTERVAL_S`） |
| 400 | `VALIDATION` | 空问题 / 空录音；未加入该课回 403 `FORBIDDEN` |

朗读默认也在浏览器：前端 `lib/voice.ts` 用系统语音离线朗读；管理员接入了
服务端合成模型时，前端改为 `POST /api/student/tts` 取音频播放，失败自动退回浏览器。
音频接入是**可选配置**（`/api/admin/system/audio-api`，见附录）：

- 识别模型留空 → 前端用浏览器识别（Chrome/Edge 需要外网）；
- 合成模型留空 → 前端用浏览器朗读；
- 地址/密钥留空 → 复用「模型 API」的配置，只有音频服务单独部署时才需要另填。

### 数字人指导 `/digital-guide`

学生做实验时数字人讲「现在该做什么」的同步接口。与 `/ask`（学生问一句答一句）不同，
它会结合 `Experiment.procedure` 切出的步骤、查验点状态、危险红线和触发原因，
一次返回文字、表情、手势、步骤号与步骤列表，供学生端驱动形象与步骤导航。

`trigger` 取值：`start`（开场）、`step`（点步骤 / 上一步 / 下一步）、
`checkpoint_fail`（查验不合格，自动触发）、`danger`（危险告警，自动触发）、`question`（面板里提问）。

```bash
curl -X POST http://127.0.0.1:5055/api/student/sessions/1/digital-guide \
  -H "Authorization: Bearer $API_KEY" -H 'Content-Type: application/json' \
  -d '{"trigger":"checkpoint_fail","step_index":1,"checkpoint_id":"cp_2","verdict":"fail"}'
# → {"guide":{"text":"…","emotion":"serious","gesture":"point","step_index":1,
#             "focus_checkpoint":"","safety":false,"cue":"对照查验点重做这一步"},
#    "avatar":{"provider":"builtin","video_url":"","audio_url":"","visemes":[],
#              "fallback":false,"message":""},
#    "spec":{"enabled":true,"name":"小钢炮","avatar":"teacher","provider":"builtin",
#            "proactive":true,"speak":true},
#    "steps":[{"index":0,"title":"检查器材","text":"…"}],
#    "step_index":1,"progress":{"done":1,"total":2,"status":{}},"trigger":"checkpoint_fail"}
```

两种形象来源（`PUT /api/admin/system/digital-human-api` 配置）：

- `builtin`（默认）：`avatar.provider="builtin"`，形象与口型由前端内置 SVG 渲染，
  话术复用「模型 API」、朗读复用 `/tts` 或浏览器朗读，零额外服务；
- `external`：本系统仍生成话术，再 `POST {base_url}{render_path}` 请求第三方渲染，
  默认 `render_path=/v1/digital-human/render`，请求体为
  `{text, cue, emotion, gesture, avatar_id, session_id, student_id}`，
  响应 `{video_url?, audio_url?, visemes?:[{t,v}]}`；
  健康检查是 `GET {base_url}/v1/digital-human/health`。
  渲染失败时 `avatar.fallback=true`，前端自动回落到内置形象，指导本身不会中断。

话术模型超时、返回非 JSON、外部渲染失败都会自动降级到规则兜底话术 —— 实验进行中
「数字人没反应」比「说得不够聪明」更糟。管理员关闭总开关时回 409
`DIGITAL_HUMAN_DISABLED`；连点步骤 / 自动触发叠加时限流回 429 `RATE_LIMITED`
（`DIGITAL_GUIDE_MIN_INTERVAL_S`，默认 1.5 秒）。

## 五、媒体（录像与关键帧）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/media/sessions/<sid>/chunks` | 录像分片，multipart：`file` + `seq/kind/duration_ms`；同 `seq` 覆盖，天然幂等 |
| GET | `/api/media/sessions/<sid>/recordings` | 分片清单 |
| GET | `/api/media/recordings/<rid>` | 播放（支持 Range） |
| GET | `/api/media/frames/<name>` | 关键帧图片 |

## 六、实时通道

**Socket.IO**（主通道）：握手时把令牌放 `auth` 载荷（不进 URL）。

```js
const s = io('http://192.168.1.10:5055', { auth: { token: accessToken }, transports: ['websocket','polling'] })
s.on('ready', (d) => console.log('rooms', d.rooms))
s.on('command', (d) => { /* teacher_alert / pause / resume / reload_checkpoints */ })
```

房间：`teacher:{tid}`、`session:{sid}`、`student:{uid}`。
事件：`session.record` `session.alert` `session.alert_ack` `session.state` `session.join` `session.command` `command` `notify` `infer.result`。

**SSE 兜底**：`GET /api/stream/teacher`、`GET /api/stream/sessions/<sid>`，格式 `event: <类型>\ndata: {seq,ts,data}`。
**轮询兜底**：学生端每 3 秒 `GET /api/student/sessions/<sid>/commands`。

降级顺序：Socket.IO → SSE → 轮询。任何一级通了都不影响业务。

---

## 七、模型：视觉模型

三种部署形态由 `INFER_MODE` 选择：

| 值 | 推理位置 | 适用 |
|---|---|---|
| `server`（默认，主推） | 服务端调用模型 API（本机或云端），学生只上传单帧 | 学生设备只要能开浏览器；模型统一升级、判定结果服务端存档 |
| `local_edge` | **学生设备本地**（浏览器 WASM/WebGPU） | 时延最低、教师机零算力压力；需自备端侧权重，本包未内置 |
| `mock` | 无模型，规则判定 | 演示与联调 |

> **Qwen 专用适配**：管理员在「系统运维 → Qwen 专用模型」填了百炼 API Key 后，
> AI 实时查验优先走 `qwen3.8-omni-flash-realtime`（`server/qwen_adapter.py` 的
> `modalities=["text"]` + SSE / Realtime WebSocket），AI 推荐查验点优先走
> `qwen3.8-flash`（JSON mode + 关闭混合思考）。两段配置相互独立；
> 未配置或调用失败时各自回落到下面描述的通用链路，判定结果的 JSON 契约不变。

### 1. 端侧（`local_edge`）

> v2.3 已删除 Android 客户端与其 JNI 加载层（`LlamaEngine` / `LlamaBridge` / `TtsEngine`）。
> 若确需端侧推理，请在浏览器里自行接入 WASM/WebGPU 推理实现，接口契约同下表——
> 服务端只认最终上报的 JSON，不关心你在哪儿算的。

调用参数（端侧时延参考，实测 200–600ms）：

| 参数 | 值 | 理由 |
|---|---|---|
| 图像长边 | 448 | 视觉编码器原始训练分辨率附近，再大只增时延 |
| `maxTokens` | 96 | 判定结果只含 3–5 个短字段 |
| `temperature` | 0 | 判定要稳定，不要创造 |
| 切片 | 1 slice | 多 slice 会成倍拉长时延 |
| 线程 | 核数-1（2–6） | 留一核给相机与 UI，避免抽帧掉帧 |

### 2. 服务端侧（`server`，任意 OpenAI 兼容模型 API）

系统不托管推理进程，只调用一个已经在跑的 OpenAI 兼容服务。本机服务示例：

```bash
# 例：本机 Ollama（也可换 LM Studio / llama.cpp server / vLLM / 云端百炼、OpenAI）
ollama serve                 # 默认监听 127.0.0.1:11434
ollama pull qwen2.5-vl:7b
```

然后在浏览器 `admin` 登录 →「系统运维」→「模型 API」→ 快速填入 Ollama →
点「测试连接」→「保存并应用」（写入 `data/model_api.json`，立即生效）。

等价的接口调用（与页面同一契约）：

```bash
curl -X PUT http://127.0.0.1:5055/api/admin/system/model-api \
  -H 'Content-Type: application/json' -b cookie.txt \
  -d '{"base_url":"http://127.0.0.1:11434/v1","model":"qwen2.5-vl:7b"}'

curl -X POST http://127.0.0.1:5055/api/admin/system/model-api/test \
  -H 'Content-Type: application/json' -b cookie.txt -d '{}'
```

判定请求本身（后端 `vision_client` 发出的形状，云端把 host 换成对应地址即可）：

```bash
IMG="data:image/jpeg;base64,$(base64 -w0 frame.jpg)"
curl http://127.0.0.1:11434/v1/chat/completions -H 'Content-Type: application/json' -d "{
  \"model\":\"qwen2.5-vl:7b\",\"temperature\":0,\"max_tokens\":96,
  \"messages\":[{\"role\":\"user\",\"content\":[
    {\"type\":\"text\",\"text\":\"<服务端下发的 prompt>\"},
    {\"type\":\"image_url\",\"image_url\":{\"url\":\"$IMG\"}}]}]}"
```

### 3. 提示词契约（端侧与教师机侧完全一致）

服务端 `infer.build_edge_prompt()` 生成，通过 `/brief` 的 `edge.prompt` 下发，端侧原样喂给本地视觉模型：

```
你是实验安全助教。看画面，逐条判断查验点：pass正确/fail错误/warn看不清。
查验点:
- cp_1: 佩戴护目镜｜观察:...｜合格:全程佩戴
- cp_2: 滴定管读数｜观察:...｜合格:平视凹液面
危险红线:违规加热:直接加热试管底部
只输出JSON:{"verdicts":[{"checkpoint_id":"cp_1","verdict":"pass","advice":"不超过12字"}],"danger":false,"danger_level":"low|medium|high|critical","summary":"一句话"}
```

`focus_ids` 只给**尚未合格的最多 3 个**查验点：端侧模型容量有限，一次问全部查验点会明显降准确率。

**解析必须宽容**（`infer.parse_model_output`）：
去 ```json 代码块 → 截取首个 `{...}` → 逐字段校验 → 非法 `checkpoint_id` 丢弃 → `verdict` 不在枚举内降级为 `warn`。
小模型输出噪声是常态，不能假设它严格守约。

### 4. 「0.1 秒抽帧」的真实含义

```
每 100ms 一帧（CAPTURE_FPS=10）
        │
        ├─ L1 帧差（64×48 灰度，< 2ms）：画面没变就丢，不进模型
        │
        └─ 变化且距上次 L2 ≥ 800ms（L2_INTERVAL_MS）
                └─ L2 调视觉模型看图判定（200–600ms）
```

抽帧频率 ≠ 模型调用频率。若每帧都过模型：单帧 300ms → 实际约 3fps，帧队列积压，
判定的画面比现实晚数秒——对危险提醒是致命的。分级检测正是为了让「抽得勤」和「算得动」同时成立。

---

## 八、告警呈现与语音（无服务端 TTS 接口）

不调用任何 TTS 服务、不返回音频字节、不依赖音频文件 —— 提示音与朗读都在端上完成；
语音识别默认走服务端（可选 `ASR_MODEL`，见第四节），没配时退回浏览器识别。
这一节没有 API，只有实现约束：语音相关代码集中在 `lib/alarm.ts`（提示音）与
`lib/voice.ts`（朗读/浏览器识别），页面不许绕过它们直接摸 `speechSynthesis`。

| 环节 | 实现 | 约束 |
|---|---|---|
| 提示音 | `frontend/src/lib/alarm.ts` 用 Web Audio `createOscillator` 现场合成 | 不引入 `.mp3/.wav`，打包不必管资源路径；`square` 方波，教室嘈杂环境听得见 |
| 音色区分 | 危险 = 1200Hz × 3 连击；普通错误 = 880Hz × 2 声 | 淡入淡出 12/20ms，避免爆音 |
| 防连珠炮 | 同一等级 1.5 秒内只响一次 | 一帧返回多条 `fail` 时不会响成一片 |
| 自动播放限制 | 学生点「开始采集」时调用 `primeAlarm()` + `primeVoice()` | **必须**在用户手势内，否则 context 停在 `suspended`、首次朗读静默失败且不报错 |
| 语音播报 | `lib/voice.ts` `speakAlert()` 念出 advice：默认浏览器语音，接入音频 API 时走 `/api/student/tts` | 只念 `fail`/`danger`；同文案 8 秒去重、间隔 1.8 秒；新告警取消旧朗读；服务端失败自动退回浏览器 |
| 朗读开关 | 学生页「语音播报」复选框 → `setVoiceEnabled` | 与「告警音」独立开关；关闭后文字告警照常显示 |
| 总开关 | 管理员「系统运维 → 语音 API」`enabled=false` → brief 下发 `voice.tts=none` | 学生端不渲染「语音播报」与提问入口，但**AI 查验对话记录照常显示**；录像声音不受影响 |
| 语音提问 | `useVoiceAsk` → `POST /ask`（附最近几帧画面） → 回答同样朗读 | 识别不可用/失败必须给出可执行提示（打字兜底），不能「点了没反应」 |
| 录像音频 | 学生控制台「麦克风」开关决定是否请求音轨，`MediaRecorder` 用 `vp9,opus`（纯音频用 `audio/webm;codecs=opus`） | 关掉麦克风就不请求（录像无声）；系统层面被拒才降级纯视频，界面明确提示 |
| 何时响 | 只有 `verdict === 'fail'` 或 `danger` | `pass` / `unknown` / `warn` 静音；`busy` 只在 `reason` 为 `timeout`/`error` 时响，排队静默 |
| 何时显示 | **所有非合格判定都上屏**，与开关无关 | 关掉「告警音」后文字原因照常显示，避免「静音 = 看不到原因」 |

对应的学生端字段（判定回包里已存在，前端直接渲染）：

```json
{
  "seq": 12, "latency_ms": 565, "busy": false, "danger": false,
  "verdicts": [
    {"checkpoint_id": "cp_1", "verdict": "fail",
     "advice": "试管口未对准酒精灯外焰，请调整高度",
     "reason": "加热位置偏离"}
  ]
}
```

学生页告警条取 `advice`（缺失时退回 `reason`，再缺失用「请检查<查验点名>」兜底），
并拼接 `checkpoint_schema` 里的中文名 → 显示为「这一步不合格 · 加热试管：试管口未对准…」。
教师页从事件流 `session.record` 的 `data.cp_id` / `data.advice` 还原同样的信息，
按 `student_id` 取最新一条非 `info` 事件，渲染在卡片顶部与页面汇总条。

---

## 九、Mock 模式（无模型演示）

```bash
export INFER_MODE=mock
python3 -m server      # 判定结果可预测，便于前端联调与验收
```

Mock 下 `suggest-checkpoints` 走内置化学/物理规则库（见 `infer.recommend_checkpoints`），
`records` 上报的判定照常入库、看板照常刷新、复盘照常生成——除了「模型判断」这一步，整条链路都是真的。

---

## 十、系统运维接口（顶级管理员）

系统运维相关能力（Qwen 专用模型、模型 API 接入、AI 推荐服务商、语音 API、数字人指导、对外端口、防火墙）都由这一组接口提供，
网页 `/admin/system` 即调用它们。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/admin/system/status` | `{infer_mode, model_api, model_api_config, model_api_presets, audio_api, digital_human_api, qwen_api, sciencepal_api, port, paths}` 全量快照 |
| GET | `/api/admin/system/digital-human-api` | 数字人配置：`{config, spec, provider, base_url, ready, message, avatar_presets, providers, config_path}`；Key 只回报 `api_key_set` |
| PUT | `/api/admin/system/digital-human-api` | `{enabled, name, avatar, provider:"builtin"\|"external", base_url?, api_key?, avatar_id?, render_path?, guide_model?, proactive, speak, timeout?}`；`external` 缺地址或参数非法回 **400 + `code:"VALIDATION"`**。写入 `data/digital_human_api.json`，保存即生效；`verify` 随响应带回探活结果 |
| POST | `/api/admin/system/digital-human-api/test` | 可带未保存的配置；`builtin` 只检查模型 API 配置，`external` 探 `GET /v1/digital-human/health` |
| GET | `/api/admin/system/model-api` | `{config, status, presets}`；Key 只回报 `api_key_set`，不发明文 |
| PUT | `/api/admin/system/model-api` | `{base_url, model, api_key?, timeout?, clear_api_key?}`；地址非法 **400 + `code:"VALIDATION"`** |
| POST | `/api/admin/system/model-api/test` | 可带未保存的 `{base_url, model, api_key?}`，同步返回 `{ok, status}` |
| GET | `/api/admin/system/qwen-api` | Qwen 专用模型：`{config, transports, realtime_ready, recommend_ready, realtime_model, recommend_model, message, config_path}`；Key 只回报 `api_key_set`。两段配置分别对应 AI 实时查验与 AI 推荐查验点 |
| PUT | `/api/admin/system/qwen-api` | `{enabled, base_url, api_key?, realtime_model, realtime_transport:"chat_stream"\|"realtime_ws", realtime_ws_url, realtime_*, recommend_*}`；校验失败 **400 + `code:"VALIDATION"`**。写入 `data/qwen_api.json`，与 `model_api.json` 互不干扰；保存后 `verify` 带回探活结果 |
| POST | `/api/admin/system/qwen-api/test` | 可带未保存的地址与 Key，探测 `/models` 并分别返回 `{realtime_ready, recommend_ready, ws_dependency, models}` |
| GET | `/api/admin/system/sciencepal-api` | 推荐服务商：`{config, providers, provider, ready, message, source, env_detected, config_path}`；`provider` 是**实际生效**链路，只可能是 `sciencepal` / `local` |
| PUT | `/api/admin/system/sciencepal-api` | `{provider:"sciencepal"\|"local"}` + 本地模型 `{base_url, model?, api_key?, timeout?}` 或 SciencePal `{api_key?, clear_api_key?}`；`sciencepal` 下的 `base_url/agent_id/model_id/timeout` 一律忽略（部署固定）；本地模型写入 `model_api.json`。保存后立刻探一次，`verify` 随响应带回 |
| POST | `/api/admin/system/sciencepal-api/test` | 可带未保存的配置；本地模型探测 `/models`，SciencePal 走 `GET /agents/{id}`（不消耗运行额度，只用已保存的地址与 Agent） |
| GET | `/api/admin/system/port` | `{settings, current, ports, firewall, manual_open, manual_close}` |
| POST | `/api/admin/system/port` | `{port, scope:"local"\|"lan", firewall_open?}`；返回 `needs_restart` |
| GET | `/api/admin/system/port/check?port=&scope=` | `{free, suggested, owner, reserved}` |
| POST | `/api/admin/system/firewall/open` | 放行 TCP 端口（弹 UAC）；失败 409 + `details[0].manual` |
| POST | `/api/admin/system/firewall/close` | 撤销放行 |
| GET | `/api/admin/system/lan-url` | `{scope, port, urls, reachable}`，学生该访问的地址 |

`model_api` 对象关键字段：`state`（`ready / unreachable / unconfigured / unknown`）、`base_url`、
`model`、`models[]`（`/v1/models` 上报的模型 id）、`message`、`latency_ms`、`checked_at`。
`status` 不阻塞：结果过期时后台刷新，接口永远返回上一份快照；需要确定性结果用 `/model-api/test`。

`/api/ready` 额外暴露推理队列运行态，便于监控：

```json
{"status":"ready","checks":{"db":true,"ws":true,"infer_queue":true},
 "infer":{"mode":"server","queued":0,"inflight":1,"concurrency":2,"avg_latency_ms":412,
          "stats":{"queued":128,"done":126,"dropped":2,"busy_replies":0,"failed":0}}}
```

---

## 附录 A 未展开接口

以下接口在路由表中真实存在且已被前端/客户端使用，但字段较直白，这里只列路径。
全部需要登录；标注 `admin` 的还需要顶级管理员角色。

| 方法 | 路径 | 角色 | 说明 |
|---|---|---|---|
| GET | `/api/health` | 公开 | 存活探针：`{status, version, infer_mode}`，**刻意不查库**，库挂了也能回 200 |
| GET | `/api/version` | 公开 | `{api, infer_mode, vision_model, tts_model, asr_model, voice{enabled,asr,tts}, capabilities[]}`，客户端据此判断能力 |

`capabilities` 取值：`ws`（Socket.IO）、`server_infer`（服务端推理）、`edge_infer`（端侧推理）、
`sse`（SSE 兜底）、`chunk_upload`（分片上传）、`voice_ask`（语音问答 `/ask`）、
`server_asr`（**服务端语音识别可用**，仅配置了识别模型时出现）、
`server_tts`（**服务端语音合成可用**，仅配置了合成模型时出现）、
`infer_delta`（**会推流式增量**，仅 `INFER_MODE≠mock` 且 `LAB_INFER_STREAM=1` 时出现）。
客户端不要硬编码，按声明决定是否渲染流式字幕、麦克风走服务端还是浏览器。
| GET | `/api/admin/users` | admin | 账号列表（`role ∈ admin/teacher/student`，支持 `role` / `q` / `grade` / `class_name` / `subject` / 分页） |
| POST | `/api/admin/users` | admin | 新建账号（教师可带 `subject`，学生可带 `grade`/`class_name`；角色只有 admin/teacher/student） |
| POST | `/api/admin/users/batch` | admin | 批量新建 `{role, default_password?, teacher_id?, grade?, class_name?, subject?, users:[{username, display_name?}]}`，逐行返回失败原因 |
| PATCH | `/api/admin/users/<id>` | admin | 停用/启用、改密、改显示名、改 `grade`/`class_name`/`subject` |
| DELETE | `/api/admin/users/<id>` | admin | 软删除（保留历史数据，不物理删） |
| POST | `/api/admin/users/batch-delete` | admin | 批量软删除 `{ids:[...]}`；不能删自己、必须保留一个管理员，违规逐条跳过 |
| GET | `/api/admin/audit` | admin | 审计日志，按操作人/动作/时间过滤 |
| GET | `/api/admin/stats` | admin | 首页概览：人数、实验数、判定通过率 |
| GET | `/api/admin/jobs/dead` | admin | 死信任务列表 |
| POST | `/api/admin/jobs/<id>/retry` | admin | 重投一个死信任务 |
| GET | `/api/teacher/notifications` | 教师 | 未读通知（学生呼叫、危险告警汇总） |
| POST | `/api/teacher/notifications/read` | 教师 | 批量标记已读 |
| POST | `/api/teacher/students/batch` | 教师 | 批量导入学生，逐行返回成功/失败原因 |
| GET | `/api/stream/teacher` | 教师 | SSE 兜底通道（Socket.IO 不可用时） |
| GET | `/api/stream/sessions/<sid>` | 学生 | 同上，按实验课订阅 |
| POST | `/api/teacher/experiments/suggest-checkpoints/stream` | 教师 | 流式生成实验设计建议（目标/说明、步骤、查验点、数据记录表） |

> 实时通道优先走 Socket.IO；`/api/stream/*` 是 SSE 降级路径，事件名与 Socket.IO 一致。

### `POST /api/teacher/experiments/suggest-checkpoints/stream` 的事件序列

请求体与同步版一致：`{title, subject, description?, procedure?}`。响应是 `text/event-stream`：

| 顺序 | 事件 | 载荷 | 说明 |
|---|---|---|---|
| 1 | `token` | `{"text": "..."}` | 模型原始文本片段，**几十条**，用于"正在生成"的实时显示；不是 JSON，不要解析 |
| 2 | `meta` | `{"engine": null, "nostream": false, "sections": ["objective","procedure","equipment","checkpoints","record_template"]}` | 生成结束。`nostream=true` 表示引擎不支持流式、已退回一次性调用；`sections` 说明本次实际产出哪几块 |
| 3 | `design` | `{"objective": "...", "description": "...", "procedure": "...", "equipment": [...], "record_template": [...]}` | **目标/说明、操作步骤、实验器材、实验数据记录表**一次推完（成块内容，不逐条） |
| 4 | `checkpoint` | `{"index": 1, "name": "...", "desc": "...", "criteria": "...", "category": "安全"}` | 每条查验点一个事件，逐条落进表单 |
| 5 | `danger` | `{"name": "...", "desc": "...", "severity": "high", "action": "..."}` | 每条危险红线一个事件 |
| 6 | `done` | `{}` | 正常结束 |

> 五块内容的字段名、写作规范与 JSON 契约统一定义在 `server/sciencepal_agent.py`，
> 平台 Agent 的 system_prompt 与本地模型回落提示词共用同一份（见 `docs/SciencePal_Agent.md`）。

失败时用 `event: error`，载荷 `{"message": "..."}`，可能是模型报错或 60 秒生成超时。
客户端收到 `error` 或 `done` 都应关闭连接；中途断开不会让服务端残留推理线程。

