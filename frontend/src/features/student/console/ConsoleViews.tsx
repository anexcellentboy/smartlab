/**
 * 学生控制台的展示层：只吃 props，不碰网络与设备。
 *
 * 拆出来的边界是「一块屏幕区域」：顶部状态条、告警条、流式字幕、视频区、查验点、
 * 即时提醒、危险红线、复盘卡。原来这些 JSX 全部内联在 685 行的组件 return 里，
 * 想调一个间距要在 5 层嵌套的 div 里数括号。
 */
import type { RefObject } from 'react'
import { Badge, Button, PageHeader, Progress } from '@/components/ui'
import type { RealtimeStatus } from '@/lib/realtime'
import type { Brief, Checkpoint, DangerRule, Verdict } from '@/lib/types'
import type { Tongue } from '@/features/student/console/useClassAlerts'

const VERDICT_TEXT: Record<string, string> = {
  pass: '合格',
  fail: '操作错误',
  warn: '待确认',
  unknown: '待检',
}

export function ConsoleHeader({
  brief,
  status,
  inferLatency,
  alarmOn,
  onAlarmChange,
  running,
  ending,
  confirmFinish,
  voiceOn,
  voiceAvailable,
  cameraOn,
  micOn,
  onStart,
  onStop,
  onFinish,
  onVoiceChange,
  onCameraChange,
  onMicChange,
}: {
  brief: Brief
  status: RealtimeStatus
  inferLatency: number
  alarmOn: boolean
  onAlarmChange: (on: boolean) => void
  running: boolean
  /** 实验已结束、正在跳回历史页：此时所有操作都应禁用 */
  ending: boolean
  confirmFinish: boolean
  /** 失败/危险时是否朗读原因（与提示音分开控制） */
  voiceOn: boolean
  /** 管理员是否开启了语音交互；关闭时不渲染开关，避免「点了没反应」 */
  voiceAvailable: boolean
  /** 学生自主选择的采集权限：关掉摄像头 = 停录像与 AI 查验；关掉麦克风 = 录像无声 */
  cameraOn: boolean
  micOn: boolean
  onStart: () => void
  onStop: () => void
  onFinish: () => void
  onVoiceChange: (on: boolean) => void
  onCameraChange: (on: boolean) => void
  onMicChange: (on: boolean) => void
}) {
  const edge = brief.edge
  return (
    <PageHeader
      title={brief.experiment.title}
      desc={
        <>
          {brief.session.lab_name ? `${brief.session.lab_name} · ` : ''}
          {brief.seat ? `座位 ${brief.seat.seat_label} · ` : ''}
          {edge.ai_auto_check === false ? (
            <>本课未开启 AI 实时查验 · 仅录像留证 · 链路 {status}</>
          ) : (
            <>
              抽帧 {edge.tvfps} fps · {edge.vision_model} · {edge.infer_mode === 'local_edge' ? '端侧推理' : '服务端推理'} ·
              链路 {status}
              {edge.infer_mode !== 'local_edge' && inferLatency > 0 ? ` · 判定 ${inferLatency} ms` : ''}
            </>
          )}
        </>
      }
      actions={
        <>
          {/* 采集权限是学生自己的选择：随时可关，关掉就真的停设备，不是只藏画面 */}
          <label
            className="flex items-center gap-1 text-xs text-slate-600"
            title="关闭后立即停流：没有录像、没有 AI 查验；需要时再打开"
          >
            <input type="checkbox" checked={cameraOn} onChange={(e) => onCameraChange(e.target.checked)} />
            摄像头
          </label>
          <label
            className="flex items-center gap-1 text-xs text-slate-600"
            title="关闭后开流不请求麦克风，录像没有现场声音（语音提问仍可单独授权）"
          >
            <input type="checkbox" checked={micOn} onChange={(e) => onMicChange(e.target.checked)} />
            麦克风
          </label>
          <label className="flex items-center gap-1 text-xs text-slate-600" title="关闭后不再有提示音，屏幕告警仍会显示">
            <input type="checkbox" checked={alarmOn} onChange={(e) => onAlarmChange(e.target.checked)} />
            告警音
          </label>
          {voiceAvailable && (
            <label
              className="flex items-center gap-1 text-xs text-slate-600"
              title="失败/危险时用语音念出原因；与提示音可分开开关（管理员关闭语音交互后此项不显示）"
            >
              <input type="checkbox" checked={voiceOn} onChange={(e) => onVoiceChange(e.target.checked)} />
              语音播报
            </label>
          )}
          {running ? (
            <Button variant="ghost" className="flex-1 sm:flex-none" onClick={onStop} disabled={ending}>
              停止采集
            </Button>
          ) : (
            <Button className="flex-1 sm:flex-none" onClick={onStart} disabled={ending}>
              开始采集
            </Button>
          )}
          <Button
            variant="danger"
            className="flex-1 sm:flex-none"
            onClick={onFinish}
            disabled={ending}
          >
            {ending ? '正在返回…' : confirmFinish ? '确认结束？' : '结束实验'}
          </Button>
        </>
      }
    />
  )
}

/**
 * 顶部告警条：去掉语音播报后，这是学生获知「哪里做错了」的**主要通道**。
 * 因此刻意做重：整宽、高对比、大字号、带图标，且必须写明查验点名 + 原因。
 * 危险用红色实心，普通失败用琥珀色描边 —— 让学生不读文字也能分辨轻重。
 */
export function AlertBanner({ alert }: { alert: Tongue | null }) {
  if (!alert) return null
  const danger = alert.tone === 'danger'
  return (
    <div
      className={
        danger
          ? 'flex items-start gap-3 rounded-ctl border-2 border-danger-500 bg-danger-500/20 px-4 py-3'
          : 'flex items-start gap-3 rounded-ctl border-2 border-warn-500/70 bg-warn-500/10 px-4 py-3'
      }
      role="alert"
      aria-live="assertive"
    >
      <span className="mt-0.5 shrink-0 text-lg leading-none">{danger ? '⛔' : '⚠️'}</span>
      <div className="min-w-0">
        <div className={danger ? 'text-sm font-semibold text-danger-500' : 'text-sm font-semibold text-warn-500'}>
          {danger ? '危险操作，请立即停止' : '这一步不合格'}
          {alert.point ? ` · ${alert.point}` : ''}
        </div>
        <div className="mt-0.5 text-sm text-slate-800">{alert.text}</div>
      </div>
    </div>
  )
}

/** 流式字幕：模型边看边写的原文。刻意的弱视觉层级（灰、斜体、单行截断） */
export function LiveCaption({ text }: { text: string }) {
  if (!text) return null
  return (
    <div className="flex items-start gap-2 rounded-sm bg-ink-700 px-3 py-2">
      <span className="mt-px shrink-0 text-xs text-slate-500">AI 正在看</span>
      <span className="line-clamp-2 text-xs italic text-slate-600">{text}</span>
    </div>
  )
}

export function VideoStage({
  videoRef,
  brief,
  running,
  motion,
  framesSent,
  audio,
  cameraOn,
  onCall,
}: {
  videoRef: RefObject<HTMLVideoElement | null>
  brief: Brief
  running: boolean
  motion: number
  framesSent: number
  /** 本次录像是否带麦克风声音；false 时明确告诉学生「回放没有声音」 */
  audio: boolean
  /** 学生是否开着摄像头；关掉时盖一层说明，而不是留一块黑屏让人猜 */
  cameraOn: boolean
  onCall: (kind: 'sos' | 'danger' | 'help') => void
}) {
  return (
    <div className="card relative overflow-hidden p-0">
      <video ref={videoRef} className="aspect-video w-full bg-black object-cover" muted playsInline />
      {!cameraOn && (
        <div className="absolute inset-0 flex flex-col items-center justify-center gap-1 bg-ink-700/95 text-center text-xs text-slate-400">
          <span className="text-2xl">📷</span>
          <span className="text-sm text-slate-300">
            {running ? '只录音中（无画面）' : '摄像头已关闭'}
          </span>
          <span>打开顶部「摄像头」开关可继续录像与 AI 查验</span>
        </div>
      )}
      <div className="absolute inset-x-0 bottom-0 flex items-center justify-between bg-gradient-to-t from-black/80 to-transparent px-3 py-2 text-xs text-white/90">
        <span>
          {!cameraOn
            ? running
              ? '摄像头已关闭 · 只录音'
              : '摄像头已关闭'
            : running
              ? `画面变化 ${(motion * 100).toFixed(1)}% · 已送检 ${framesSent} 帧` +
                (brief.edge.infer_mode === 'local_edge' ? '' : ' · 服务器判定中') +
                (audio ? ' · 录像含声音' : ' · 未开麦克风，录像无声')
              : '未开始采集'}
        </span>
        <div className="flex gap-1.5">
          <Button variant="ghost" size="sm" onClick={() => onCall('help')}>
            求助
          </Button>
          <Button size="sm" onClick={() => onCall('sos')}>
            呼叫老师
          </Button>
          <Button variant="danger" size="sm" onClick={() => onCall('danger')}>
            危险
          </Button>
        </div>
      </div>
    </div>
  )
}

export function CheckpointPanel({
  schema,
  focusIds,
  verdicts,
  onToggle,
}: {
  schema: Checkpoint[]
  focusIds: string[]
  verdicts: Record<string, Verdict>
  onToggle: (cpId: string, current: Verdict) => void
}) {
  const total = schema.length
  const passed = Object.values(verdicts).filter((v) => v === 'pass').length
  return (
    <div className="card p-5">
      <div className="mb-2 flex items-center justify-between text-sm">
        <span className="section-title">查验点</span>
        <span className="text-xs text-slate-500">
          已通过 <span className="num">{passed}</span>/<span className="num">{total}</span>
        </span>
      </div>
      <Progress value={passed} total={total || 1} />
      <ul className="mt-3 space-y-1.5">
        {schema.map((c) => {
          const v = verdicts[c.id] ?? 'unknown'
          const focus = focusIds.includes(c.id)
          return (
            <li key={c.id} className="flex items-start justify-between gap-2 text-xs">
              <span className="min-w-0">
                <span className={focus ? 'text-brand-400' : 'text-slate-600'}>
                  {focus ? '▸ ' : ''}
                  {c.name}
                </span>
                <span className="ml-1 text-slate-500">{c.criteria}</span>
              </span>
              <button
                className="shrink-0"
                onClick={() => onToggle(c.id, v)}
                type="button"
                title="点击切换自评状态"
              >
                <Badge tone={v === 'unknown' ? 'unknown' : v}>{VERDICT_TEXT[v]}</Badge>
              </button>
            </li>
          )
        })}
      </ul>
    </div>
  )
}

export function DangerRules({ rules }: { rules: DangerRule[] }) {
  if (rules.length === 0) return null
  return (
    <div className="card p-5">
      <h2 className="section-title mb-2 text-danger-500">危险红线</h2>
      <ul className="space-y-1 text-xs text-slate-600">
        {rules.map((r) => (
          <li key={r.name}>· {r.name}</li>
        ))}
      </ul>
    </div>
  )
}
