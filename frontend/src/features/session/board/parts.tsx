/**
 * 看板的纯展示零件：学生卡片、事件流、告警计算。
 *
 * 从 Board.tsx 里拆出来：那个文件 700 多行，容器逻辑（轮询/实时通道/下发命令）
 * 和展示代码混在一起。零件只接收 props，不发请求、不管状态，
 * 这样教师端看板的行为改动不会牵连到这些渲染细节。
 */
import { memo, useState } from 'react'
import { Badge, Button, Progress, fmtTime } from '@/components/ui'
import type { Checkpoint, LabEvent, StudentBoard } from '@/lib/types'

/** 从事件流里提取出的「某学生的当前告警」。 */
export type StudentAlert = {
  student_id: number
  student_name: string
  checkpoint: string
  reason: string
  severity: 'warn' | 'danger'
  at: string
}

/**
 * 实时通道 session.record 直接推来的告警。
 *
 * 事件流只在整板刷新时重取，SSE 下没有轮询兜底，若只依赖 board.events，
 * 卡片告警条与座位标色会等到下一次刷新才出现。这里单独存一份「刚推来的」，
 * 合并时覆盖同学生的旧告警。
 */
export type LiveAlert = {
  student_id: number
  student_name: string
  checkpoint_id: string
  reason: string
  severity: 'warn' | 'danger'
  at: string
}

/**
 * 每个学生最近一条告警（供卡片展示用）。
 *
 * 只看 severity != 'info' 的事件：pass 不算告警，否则卡片上会一直挂着「合格」。
 * 同一学生多条时取最新（事件已按 id 倒序），并且**不limit**——一个学生可能最早
 * 就出错了，后面全是别人的事件，限制了会漏掉他。
 * 教师点过「已处理」后，最新那条异常会带 data.open === false：该生当前无告警，
 * 也不能让更早的旧异常顶上来，否则处理完了卡片/座位/汇总还挂着警报。
 */
export function latestAlerts(events: LabEvent[], points: Checkpoint[]): Map<number, StudentAlert> {
  const nameOf = (id: string) => points.find((p) => p.id === id)?.name ?? id
  const out = new Map<number, StudentAlert>()
  const seen = new Set<number>()
  for (const ev of events) {
    if (ev.severity === 'info') continue
    if (seen.has(ev.student_id)) continue        // 倒序遍历 → 第一次遇到就是最新
    seen.add(ev.student_id)
    if (ev.data?.open === false) continue       // 已结案：不是活跃告警
    // 原因优先取事件 data 里的 reason/advice，退回 content（已含 "[cp_id] 原因" 格式）
    const cpId = typeof ev.data?.cp_id === 'string' ? ev.data.cp_id : ''
    const advice = typeof ev.data?.advice === 'string' ? ev.data.advice : ''
    const raw = advice || ev.content.replace(/^\[[^\]]*\]\s*/, '')
    out.set(ev.student_id, {
      student_id: ev.student_id,
      student_name: ev.student_name || `#${ev.student_id}`,
      checkpoint: cpId ? nameOf(cpId) : (KIND_TEXT[ev.kind] ?? ev.kind),
      reason: raw.trim() || '检测到异常操作',
      severity: ev.severity === 'danger' ? 'danger' : 'warn',
      at: ev.created_at,
    })
  }
  return out
}

const VERDICT_TEXT: Record<string, string> = { pass: '合格', fail: '错误', warn: '待确认', unknown: '—' }
const SEVERITY_TEXT: Record<string, string> = { info: '信息', warn: '提醒', danger: '危险' }
const KIND_TEXT: Record<string, string> = {
  checkpoint_pass: '查验通过',
  checkpoint_fail: '操作错误',
  checkpoint_warn: '疑似错误',
  danger_alert: '危险告警',
  call_teacher: '呼叫老师',
  teacher_alert: '教师提醒',
}

export function recalc(
  p: StudentBoard['progress'],
  oldVerdict: string | undefined,
  newVerdict: string,
): StudentBoard['progress'] {
  const next = { ...p }
  if (oldVerdict && oldVerdict in next) (next as Record<string, number>)[oldVerdict] -= 1
  if (newVerdict in next) (next as Record<string, number>)[newVerdict] += 1
  return next
}

// 一节课 30 人 × 每人 8 个查验点，事件每 1-2 秒进来一次。不 memo 的话，
// 一条新事件会把所有学生卡片（含全部查验点 <li>）重渲染一遍。
// points 是稳定的 schema 引用，student/alert 由父层按学生重建，引用不变的卡片直接跳过。
export const StudentCard = memo(function StudentCard({
  student,
  points,
  alert,
  onCall,
}: {
  student: StudentBoard
  points: Checkpoint[]
  /** 该学生最近一条非正常判定；null 表示当前没有需要提醒的问题 */
  alert: StudentAlert | null
  onCall: () => void
}) {
  const callLabel: Record<string, string> = { sos: '呼叫老师', danger: '危险', help: '求助' }
  const danger = alert?.severity === 'danger'
  // 信息密度：一节 30 人 × 8 个查验点 = 240 行，全量铺开会把「哪里错了」淹掉。
  // 默认只列异常项（fail / warn），教师需要逐个核对时再展开全部。
  const [expandAll, setExpandAll] = useState(false)
  const abnormal = points.filter((p) => {
    const v = student.checkpoints[p.id]
    return v === 'fail' || v === 'warn'
  })
  const visible = expandAll ? points : abnormal
  return (
    <div
      id={`stu-${student.student_id}`}
      className={`card scroll-mt-24 p-5 ${
        student.call_state !== 'none' ? 'border-danger-500/50 ring-1 ring-danger-500/30' : ''
      } ${danger ? 'border-danger-500/60' : ''}`}
    >
      <div className="flex items-start justify-between gap-2">
        <div>
          <div className="flex items-center gap-2">
            <span className="text-[0.9375rem] font-semibold tracking-[-0.01em] text-slate-900">{student.name}</span>
            <span className={`size-1.5 rounded-full ${student.online ? 'bg-ok-400' : 'bg-slate-500'}`} />
            {student.seat_label && (
              <span className="num rounded-sm bg-brand-500/10 px-1.5 py-px font-mono text-[0.6875rem] text-brand-600">
                {student.seat_label}
              </span>
            )}
            {student.call_state !== 'none' && <Badge tone="danger">{callLabel[student.call_state]}</Badge>}
          </div>
          <div className="mt-1 text-xs text-slate-500">
            合格 <span className="num">{student.progress.pass}</span>/<span className="num">{student.progress.total}</span> · 错误{' '}
            <span className="num">{student.progress.fail}</span> · 提醒 <span className="num">{student.alert_count}</span>
            {student.danger_count > 0 && <span className="text-danger-500"> · 危险 {student.danger_count}</span>}
          </div>
        </div>
        <Button variant="ghost" size="sm" onClick={onCall}>
          提醒
        </Button>
      </div>

      {/* 告警条：姓名旁边直接写清「哪个查验点、错在哪」，教师不用翻事件流 */}
      {alert && (
        <div role="alert" className={`note mt-3 ${danger ? 'note-danger' : 'note-warn'}`}>
          <div className="flex items-center gap-1.5 text-xs font-medium">
            <span>{danger ? '⛔' : '⚠️'}</span>
            <span className="min-w-0 truncate" title={alert.checkpoint}>
              {alert.checkpoint}
            </span>
            <span className="num ml-auto shrink-0 text-[10px] font-normal opacity-70">{fmtTime(alert.at)}</span>
          </div>
          <div className="mt-0.5 line-clamp-2 text-slate-700" title={alert.reason}>
            {alert.reason}
          </div>
        </div>
      )}

      <div className="mt-2">
        <Progress value={student.progress.pass} total={student.progress.total || 1} />
      </div>

      <ul className="mt-3 space-y-1.5">
        {visible.map((p) => {
          const v = student.checkpoints[p.id] ?? 'unknown'
          return (
            <li key={p.id} className="flex items-center justify-between gap-2 text-[0.8125rem]">
              <span className="min-w-0 truncate text-slate-600" title={p.criteria}>
                <span className="num mr-1 text-slate-500">{p.id}</span>
                {p.name}
              </span>
              <Badge tone={v === 'unknown' ? 'unknown' : v}>{VERDICT_TEXT[v] ?? v}</Badge>
            </li>
          )
        })}
        {!expandAll && abnormal.length === 0 && (
          <li className="text-[0.8125rem] text-slate-500">查验点暂无异常</li>
        )}
      </ul>
      {points.length > abnormal.length && (
        <button
          type="button"
          onClick={() => setExpandAll((v) => !v)}
          className="mt-2.5 text-[0.75rem] text-brand-600 transition-colors hover:text-brand-500"
        >
          {expandAll ? '只看异常' : `显示全部 ${points.length} 个查验点`}
        </button>
      )}
    </div>
  )
})

/** 事件流只渲染最近若干条：整节课累积上千条时，全量 DOM 会把滚动拖到卡顿 */
const EVENT_LIMIT = 80

export function EventList({ events, points }: { events: LabEvent[]; points: Checkpoint[] }) {
  const nameOf = (id: string) => points.find((p) => p.id === id)?.name ?? id
  if (events.length === 0)
    return (
      <div className="empty-dashed">
        <span>暂无事件，学生开始操作后会实时出现。</span>
      </div>
    )
  return (
    <ul className="max-h-80 space-y-2 overflow-y-auto pr-1">
      {events.slice(0, EVENT_LIMIT).map((ev) => (
        <li key={ev.id} className="flex items-start gap-2 text-[0.8125rem] leading-relaxed">
          <span className="num w-16 shrink-0 text-slate-500">{fmtTime(ev.created_at)}</span>
          <Badge tone={ev.severity}>{SEVERITY_TEXT[ev.severity] ?? ev.severity}</Badge>
          <span className="w-20 shrink-0 truncate text-slate-600">{ev.student_name || `#${ev.student_id}`}</span>
          <span className="min-w-0 flex-1 text-slate-700">
            {KIND_TEXT[ev.kind] ?? ev.kind}
            {typeof ev.data?.cp_id === 'string' && ev.data.cp_id ? ` · ${nameOf(ev.data.cp_id)}` : ''}
            {ev.content ? ` · ${ev.content.replace(/^\[[^\]]*\]\s*/, '')}` : ''}
          </span>
        </li>
      ))}
    </ul>
  )
}
