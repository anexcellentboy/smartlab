/** 后端数据结构（与 server/api/* 的响应一一对应，改动后端时同步这里） */

/** 账号只有三类；实验室专用端不需要登录，也不占角色 */
export type Role = 'admin' | 'teacher' | 'student'

/** 普通管理员可被授予的管理模块（超级管理员恒有全部） */
export type AdminPermission = 'accounts' | 'experiments' | 'labs' | 'meta' | 'audit' | 'system'

export interface User {
  id: number
  username: string
  display_name: string
  role: Role
  /** 超级管理员：可管理普通管理员并配置其权限 */
  is_super?: boolean
  /** 实际生效的管理权限（后端已按超管/普通管理员算好） */
  permissions?: AdminPermission[]
  active: boolean
  teacher_id: number | null
  teacher_name?: string
  /** 教学属性（学生：年级/班级；教师：科目；管理员留空） */
  grade?: string
  class_name?: string
  subject?: string
  must_change_password?: boolean
  created_at?: string
}

export interface StudentRow extends User {
  online: boolean
  running_session: number
}

export type Danger = 'low' | 'medium' | 'high' | 'critical'

export interface Checkpoint {
  id: string
  name: string
  desc?: string
  criteria?: string
  advice?: string
  category?: string
  danger?: Danger
  source?: 'manual' | 'ai'
}

export interface DangerRule {
  name: string
  severity: Danger
  desc: string
}

/* ------------------------------ 实验器材 ------------------------------ */

/** 实验器材清单的一项：教师在备课里写清「用什么、什么规格、多少」 */
export interface Equipment {
  id: string
  name: string
  /** 规格 / 浓度，如 250mL、0.1mol/L */
  spec?: string
  /** 数量，如「2 个」「每组 1 套」 */
  quantity?: string
  /** 用途或准备要求，如「使用前检漏」 */
  note?: string
  /** manual=教师填的，ai=模型推荐的，rule=升级时用内置基线补齐的 */
  source?: 'manual' | 'ai' | 'rule'
}

/* ------------------------------ 实验档案 / 实验数据记录表 ------------------------------ */

export type RecordFieldType = 'text' | 'number' | 'select'

/** 实验数据记录表的一个字段（教师在新建实验、编辑查验点时定义） */
export interface RecordField {
  id: string
  label: string
  unit?: string
  type?: RecordFieldType
  /** type=select 的可选值 */
  options?: string[]
  /** 关联的查验点：记录的是那一步的操作数据 */
  checkpoint_id?: string
  /** 给模型看的识别提示，如「量筒液面读数」 */
  ai_hint?: string
  required?: boolean
}

/** 档案状态：填写中 / 待批阅 / 已批阅 / 已退回 */
export type RecordStatus = 'draft' | 'submitted' | 'reviewed' | 'returned'

export interface RecordRow {
  field_id: string
  label: string
  unit?: string
  value: string
  /** manual=学生填的，ai=模型从画面识别后确认的，空=还没填 */
  source?: '' | 'manual' | 'ai'
  ts?: string | null
}

/** 学生一次实验课的一份实验档案 */
export interface ExperimentRecord {
  id: number
  session_id: number
  student_id: number
  title: string
  rows: RecordRow[]
  notes: string
  status: RecordStatus
  status_text: string
  score: number | null
  comment: string
  reviewer: string
  submitted_at: string | null
  reviewed_at: string | null
  created_at: string
  updated_at: string | null
}

/** 学生端拉取的档案面板数据 */
export interface RecordSheet {
  session_id: number
  experiment_title: string
  template: RecordField[]
  record: ExperimentRecord | null
  editable: boolean
  has_template: boolean
}

/** AI 识别填写返回的建议值（未落库，学生确认后才保存） */
export interface RecordAiFill {
  values: { field_id: string; label?: string; unit?: string; value: string; confidence?: number; reason?: string }[]
  engine: string
  error?: string
}

export interface RecordRosterItem {
  student_id: number
  username: string
  name: string
  status: RecordStatus | ''
  status_text: string
  score: number | null
  filled: number
  total: number
  ai_count: number
  submitted_at: string | null
  reviewed_at: string | null
  comment: string
}

export interface RecordRoster {
  session: { id: number; title: string }
  template: RecordField[]
  summary: {
    students: number
    missing: number
    draft: number
    submitted: number
    reviewed: number
    returned: number
    avg_score: number | null
  }
  items: RecordRosterItem[]
}

export interface Experiment {
  id: number
  title: string
  subject: string
  /** 适用年级（取自统一字典；空串表示不分年级） */
  grade?: string
  description?: string
  procedure?: string
  checkpoints: Checkpoint[]
  danger_rules: DangerRule[]
  /** 实验器材清单：预习详情、教室/实验室大屏都会展示（空数组表示还没填写） */
  equipment?: Equipment[]
  /** 实验数据记录表：学生实验档案按这张表填写（空数组表示本实验不要求记录数据） */
  record_template?: RecordField[]
  teacher_id: number
  teacher_name?: string
  created_at?: string
  live_session?: SessionInfo | null
  // 统一实验库：实验一律共享（shared 恒为 true）。
  // can_edit 对教师/管理员恒为 true（人人可改）；can_delete 仅作者与管理员。
  shared?: boolean
  is_mine?: boolean
  can_edit?: boolean
  can_delete?: boolean
  /** 学生端：本实验是老师推送来的预习（null 表示不是推送，或本班老师自己的实验） */
  preview?: PreviewInfo | null
}

/** 教师向学生推送的实验预习信息 */
export interface PreviewInfo {
  /** 推送留言 */
  note: string
  /** 实验室（教师从实验室库选择；lab_id 为 null 表示没选） */
  lab_id?: number | null
  lab_name?: string
  /** 实验地点（教师推送时填写；空串表示没填） */
  location?: string
  /** 实验课时间（教师推送时填写；空串表示没填） */
  class_time?: string
  /** 推送人（可能是同事，不一定是本班老师） */
  teacher_name: string
  pushed_at: string
  read: boolean
  /** 是否由本班老师推送 */
  from_my_teacher: boolean
}

export interface SessionInfo {
  id: number
  title: string
  status: 'live' | 'ended'
  experiment_id: number
  experiment_title: string
  teacher_id: number
  started_at: string
  ended_at: string | null
  students: number
  passcode?: string
  join_url?: string
  /** 本节课使用的实验室；null 表示没排座位，学生加入后不选座 */
  lab_id?: number | null
  lab_name?: string | null
  lab_code?: string | null
  seat_total?: number
  seats_taken?: number
  /** 开课时选择的「是否开启 AI 实时查验」；关掉则本课只采集录像、不做自动判定 */
  ai_auto_check: boolean
}

/** 实验室专用端：登记设备位置时可选的实验室（登录前下发的最小字段） */
export interface TerminalLab {
  id: number
  name: string
  code: string
  location: string
  rows: number
  cols: number
  subjects: string[]
  disabled: string[]
  seat_total: number
}

/** 实验室专用端：将要开始的预约（登录前可见，不含口令与学生名单） */
export interface TerminalBooking {
  id: number
  experiment_id: number
  experiment_title: string
  teacher_id: number
  teacher_name: string
  lab_id: number
  lab_name: string
  lab_code: string
  scheduled_at: string
  duration_min: number
  status: string
  session_id: number | null
  note: string
  /** 实验预习是否已推送：null/0 表示还没推，教师端据此提示 */
  preview_pushed_at?: string | null
  preview_count?: number
  created_at: string
}

/** 教师预约的实验课（与 TerminalBooking 同构，名字单独起便于前端区分来源） */
export type LabBooking = TerminalBooking

/** 预约时顺手推送预习的结果：pushed=0 且带 error 时只是提示，不影响预约 */
export type BookingPreviewResult = {
  pushed: number
  skipped?: { student_id: number; reason: string }[]
  error?: string
}

/** 实验室专用端：进行中的实验课概览（登录前可见，不含口令与学生名单） */
export interface TerminalLiveSession {
  id: number
  title: string
  experiment_title: string
  teacher_name: string
  lab_id: number | null
  lab_name: string | null
  lab_code: string | null
  started_at: string
  students: number
}

/* ------------------------------ 教室专用端（班级大屏） ------------------------------ */

/** 教室专用端：可选班级（登录前下发，只有年级/班名/人数，没有学生名单） */
export interface ClassroomClass {
  /** 该班学生所属年级；空串表示字典里还没分配到学生的班 */
  grade: string
  name: string
  students: number
}

/** 教室专用端：班级选择面板数据（grades 为可选年级清单） */
export interface ClassroomClasses {
  items: ClassroomClass[]
  grades: string[]
}

/** 教室专用端：本班收到 / 老师发出的预习信息（同一实验多次推送时已合并） */
export interface ClassroomPreview {
  /** 推送留言 */
  note: string
  lab_name: string
  location: string
  class_time: string
  /** 推送教师，多位用「、」连接 */
  teacher_name: string
  pushed_at: string
  /** 本班收到推送的学生数 / 其中已读数 */
  students: number
  read: number
}

/** 教室专用端：一条实验任务（预习详情在 experiment 里） */
export interface ClassroomTask {
  experiment: Experiment
  /** null 表示老师创建了实验但还没向本班推送预习 */
  preview: ClassroomPreview | null
  /** 该实验正在进行（本班老师开的课） */
  live_session: SessionInfo | null
}

/** 教室专用端：一次拉取的本班任务与进行中的课 */
export interface ClassroomBoard {
  /** 本次查询的年级；空串表示该班所有年级 */
  grade: string
  class_name: string
  students: number
  live: SessionInfo[]
  items: ClassroomTask[]
}

/** 加入实验课的响应：座位由专用端的设备位置决定，未排座位表的课为 null */
export interface JoinResult {
  session: SessionInfo
  student_session_id: number
  seat: MySeat | null
}

/** 实验室与座位表（统一实验室库，教师与管理员共用） */
export interface LabRoom {
  id: number
  name: string
  code: string
  location: string
  rows: number
  cols: number
  /** 覆盖科目（一间实验室可由多科共用），空数组表示未标注 */
  subjects: string[]
  /** 停用座位（柱子、水槽、讲台位置），如 ["A1","B4"] */
  disabled: string[]
  seat_total: number
  seat_count: number
  shared: boolean
  active: boolean
  note: string
  teacher_id: number | null
  teacher_name: string
  is_mine: boolean
  can_edit: boolean
  created_at?: string
}

export interface LabSeat {
  label: string
  row: number
  col: number
  disabled: boolean
}

export interface SeatOccupant extends LabSeat {
  student_id: number | null
  student_name: string
  status: string
}

export interface MySeat {
  seat_label: string
  row: number
  col: number
  status: string
}

/** 一节课的座位表（学生侧多一个 my_seat） */
export interface SeatOverview {
  session_id: number
  live: boolean
  lab: LabRoom | null
  seats: SeatOccupant[]
  unseated: { student_id: number; name: string; status: string }[]
  seat_total: number
  seat_taken: number
  my_seat?: MySeat | null
}

export type Verdict = 'pass' | 'fail' | 'warn' | 'unknown'

export interface StudentBoard {
  student_id: number
  name: string
  status: string
  checkpoints: Record<string, Verdict>
  /** 座位号；没选座时为空串 */
  seat_label?: string
  alert_count: number
  danger_count: number
  call_state: 'none' | 'sos' | 'danger' | 'help'
  online: boolean
  last_heartbeat: string | null
  pending_commands: number
  progress: { total: number; pass: number; fail: number; warn: number }
}

export interface LabEvent {
  id: number
  student_id: number
  student_name?: string
  kind: string
  severity: 'info' | 'warn' | 'danger'
  content: string
  created_at: string
  data?: Record<string, unknown>
}

export interface Board {
  session: SessionInfo
  checkpoints: Checkpoint[]
  danger_rules: DangerRule[]
  students: StudentBoard[]
  events: LabEvent[]
  /** 本节座位图（未排座位时 lab 为 null、seats 为空） */
  seats?: SeatOverview
}

export interface AlertPayload {
  event_id: number
  session_id: number
  student_id: number
  student_name: string
  kind: 'sos' | 'danger' | 'help'
  severity: 'warn' | 'danger'
  message: string
  checkpoint_id?: string
  ts: string
  status: 'open'
}

/** 教师处理完告警后的实时回执（教师房间与场次房间都会收到） */
export interface AlertAckPayload {
  event_id: number
  event_ids: number[]
  session_id: number
  student_id: number
  acked_by: string
  note: string
  acked_at: string
}

export interface Review {
  id: number
  session_id: number
  content: string
  score: number | null
  lessons: string[]
  created_at: string
}

export type ReviewStatus = 'ready' | 'generating' | 'missing'

/** 复盘管理名册的一行（对应 GET /api/teacher/sessions/:id/reviews 的 items） */
export interface ReviewRosterItem {
  student_id: number
  username: string
  name: string
  joined_at: string
  /** 学生在本课的采集状态：idle | running | done */
  status: string
  review_status: ReviewStatus
  score: number | null
  review_id: number | null
  review_at: string | null
  lessons: string[]
  notes_count: number
  events: { pass: number; fail: number; warn: number; danger: number; help: number }
  /** 实验档案状态；空串表示学生还没建立档案 */
  record_status: RecordStatus | ''
  record_status_text: string
  record_score: number | null
}

export interface ReviewRoster {
  session: SessionInfo
  summary: {
    students: number
    ready: number
    generating: number
    missing: number
    avg_score: number | null
    fail_total: number
    danger_total: number
    /** 实验档案：待批阅 / 已批阅 / 未建立 */
    record_submitted: number
    record_reviewed: number
    record_missing: number
  }
  items: ReviewRosterItem[]
}

/** 学生端语音能力（由 /brief 下发；管理员可整体关闭或接入服务端音频 API） */
export interface VoiceSpec {
  /** 语音交互总开关；false 时学生页不出现朗读与问答 */
  enabled: boolean
  /** 识别通道：server=服务端 ASR，browser=浏览器识别，off=不可用 */
  asr: 'server' | 'browser' | 'off'
  /** 朗读通道：server=服务端合成，browser=浏览器朗读，none=关闭 */
  tts: 'server' | 'browser' | 'none'
}

/** 数字人能力（由 /brief 下发；管理员在「系统运维 → 数字人」里配置） */
export interface DigitalHumanSpec {
  /** false 时学生控制台整块数字人面板不渲染 */
  enabled: boolean
  name: string
  /** 内置形象：teacher / robot；外部渲染失败时也是兜底形象 */
  avatar: string
  /** builtin=前端内置形象；external=外部数字人渲染服务 */
  provider: string
  /** 查验失败 / 危险时是否自动讲解 */
  proactive: boolean
  /** 讲解是否朗读；false 时只有字幕 */
  speak: boolean
}

/** 实验步骤（后端从 Experiment.procedure 的 Markdown 里切出来，不下发原始全文） */
export interface DigitalGuideStep {
  index: number
  title: string
  text: string
}

/** 一条数字人讲解：文字驱动字幕，情绪/手势驱动形象 */
export interface DigitalGuide {
  text: string
  emotion: string
  gesture: string
  step_index: number
  focus_checkpoint: string
  safety: boolean
  cue: string
}

/** 外部渲染服务的产物；fallback=true 表示渲染失败，前端改用内置形象 */
export interface DigitalAvatar {
  provider: string
  video_url: string
  audio_url: string
  visemes: { t: number; v: string }[]
  fallback: boolean
  message: string
}

/** POST /api/student/sessions/<sid>/digital-guide 的响应 */
export interface DigitalGuideResult {
  guide: DigitalGuide
  avatar: DigitalAvatar
  spec: DigitalHumanSpec
  steps: DigitalGuideStep[]
  step_index: number
  progress: { done: number; total: number; status: Record<string, string> }
  trigger: string
}

export interface EdgeSpec {
  /** 仅 local_edge 模式下发（端侧模型用）；server 模式为空串 */
  prompt: string
  system: string
  checkpoint_schema: Checkpoint[]
  danger_rules: DangerRule[]
  focus_ids: string[]
  /** 抽帧频率（0.1 秒一帧 = 10） */
  tvfps: number
  /** 服务端模式下每帧最小送检间隔（毫秒） */
  upload_interval_ms: number
  l2_interval_ms: number
  vision_model: string
  /** 已废弃：服务端不再做语音合成，恒为空串（保留字段兼容老客户端） */
  tts_model: string
  /** 语音能力：识别走服务端还是浏览器、朗读由谁负责 */
  voice: VoiceSpec
  /** 数字人指导能力；老版本服务端不下发该字段，按「未开启」处理 */
  digital_human?: DigitalHumanSpec
  /** server：模型在服务器；local_edge：模型在学生设备；mock：演示 */
  infer_mode: 'server' | 'local_edge' | 'mock'
  /** 本节课是否开启 AI 实时查验（false 时端上不送检，只录像） */
  ai_auto_check: boolean
  /** 是否需要在学生设备上加载模型 */
  edge_model_required: boolean
}

/** 服务端推理的流式增量（WS 事件 infer.delta）
 *  只是「模型正在写什么」的过程字幕，不参与查验点判定；
 *  最终结论仍以 infer.result 为准。 */
export interface InferDelta {
  session_id: number
  seq: number
  /** 第几段，从 1 开始（用于丢弃乱序到达的旧片段） */
  index: number
  text: string
}

/** 服务端推理推回的单帧判定（WS 事件 infer.result） */
export interface InferResult {
  session_id: number
  seq: number
  latency_ms: number
  busy: boolean
  message?: string
  /** busy 的原因：timeout/error = 真失败（该出声）；queue/inflight = 排队中（静默） */
  reason?: string
  danger: boolean
  danger_level?: string
  danger_msg?: string
  call_teacher?: boolean
  summary?: string
  engine?: string
  verdicts: {
    checkpoint_id: string
    verdict: string
    advice?: string
    reason?: string
    checkpoint_status?: Record<string, string>
  }[]
}

export interface Brief {
  experiment: Experiment
  session: SessionInfo
  edge: EdgeSpec
  student_session_id: number
  /** 学生在本节的座位，未选座为 null */
  seat?: MySeat | null
}

export interface Notification {
  id: number
  kind: string
  title: string
  body: string
  level: 'info' | 'warn' | 'danger'
  link: string
  read: boolean
  created_at: string
}

export interface Paged<T> {
  items: T[]
  total: number
  page: number
  size: number
  pages: number
}

export interface AdminStats {
  teachers: number
  students: number
  admins: number
  experiments: number
  sessions: number
  live_sessions: number
  alerts: number
}
