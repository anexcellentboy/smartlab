/**
 * 复盘页：两个视图共用一个实验课选择器。
 *  - 复盘管理：全班名册，看谁缺复盘、批量补齐、导出成绩单（ReviewRoster）
 *  - 回放与讲评：事件时间线 + 录像分片 + 逐个学生看复盘（本文件）
 */
import { useCallback, useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { ReviewModal } from '@/components/ReviewModal'
import { Badge, Button, Empty, ErrorBox, Loading, PageHeader, Tabs, fmtTime } from '@/components/ui'
import { api, humanize } from '@/lib/api'
import type { LabEvent, SessionInfo } from '@/lib/types'
import { ReviewRoster } from '@/features/session/ReviewRoster'

type Timeline = {
  events: LabEvent[]
  recordings: { id: number; student_id: number; student_name: string; seq: number; size: number; url: string }[]
  frames_count: number
}

type Tab = 'manage' | 'replay'

const KIND_TEXT: Record<string, string> = {
  checkpoint_pass: '查验通过',
  checkpoint_fail: '操作错误',
  checkpoint_warn: '疑似错误',
  danger_alert: '危险告警',
  call_teacher: '呼叫老师',
  teacher_alert: '教师提醒',
}

const TABS: { id: Tab; label: string }[] = [
  { id: 'manage', label: '复盘管理' },
  { id: 'replay', label: '回放与讲评' },
]

export default function Reviews() {
  const [sessions, setSessions] = useState<SessionInfo[]>([])
  const [active, setActive] = useState<number | null>(null)
  const [tab, setTab] = useState<Tab>('manage')
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState<string | null>(null)
  const [openStudent, setOpenStudent] = useState<number | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [opErr, setOpErr] = useState<string | null>(null)

  // 看板「结束实验」后带 ?session=<id> 跳过来：直接选中刚才那节课，
  // 而不是让老师在一长串历史课里再找一次
  const [params] = useSearchParams()
  const wanted = Number(params.get('session') ?? '')
  const wantedId = Number.isFinite(wanted) && wanted > 0 ? wanted : null

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const r = await api.get<{ items: SessionInfo[] }>('/api/teacher/sessions')
      setSessions(r.items)
      setActive((cur) => {
        if (cur && r.items.some((s) => s.id === cur)) return cur
        if (wantedId && r.items.some((s) => s.id === wantedId)) return wantedId
        return r.items[0]?.id ?? null
      })
      setErr(null)
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setLoading(false)
    }
  }, [wantedId])

  useEffect(() => {
    void load()
  }, [load])

  const activeSession = sessions.find((s) => s.id === active) ?? null

  const removeCurrent = async () => {
    if (!activeSession) return
    if (!window.confirm(
      `删除实验课「${activeSession.title}」（#${activeSession.id}）及其录像、事件与复盘？此操作不可恢复。`,
    )) return
    setDeleting(true)
    setOpErr(null)
    try {
      await api.del(`/api/teacher/sessions/${activeSession.id}`)
      setOpenStudent(null)
      await load()
    } catch (e) {
      setOpErr(humanize(e))
    } finally {
      setDeleting(false)
    }
  }

  if (loading) return <Loading />
  if (err) return <ErrorBox message={err} onRetry={() => void load()} />

  return (
    <div className="space-y-6">
      <PageHeader
        title="复盘与录像"
        desc="管理全班复盘（谁缺、批量补齐、导出成绩单），或按时间线回放实验过程逐个讲评"
        actions={
          <>
            <Tabs<Tab> value={tab} onChange={setTab} items={TABS.map((t) => ({ key: t.id, label: t.label }))} />
            <select className="input w-auto" value={active ?? ''} onChange={(e) => setActive(Number(e.target.value))} aria-label="选择实验课">
              {sessions.map((s) => (
                <option key={s.id} value={s.id}>
                  #{s.id} {s.title}（{s.status === 'live' ? '进行中' : '已结束'}）
                </option>
              ))}
            </select>
            {activeSession && activeSession.status !== 'live' && (
              <Button variant="danger" size="sm" loading={deleting} onClick={removeCurrent}>
                {deleting ? null : '删除这节课'}
              </Button>
            )}
          </>
        }
      />

      {opErr && <p className="text-xs text-danger-500">{opErr}</p>}

      {sessions.length === 0 && <Empty text="还没有实验课记录" />}

      {/* key 让切换实验课时名册重新挂载：分页/勾选/提示一律归零，不会串课 */}
      {active && tab === 'manage' && (
        <ReviewRoster key={active} sessionId={active} onOpenReview={setOpenStudent} />
      )}
      {active && tab === 'replay' && <ReplayView sessionId={active} onOpenReview={setOpenStudent} />}

      {active && openStudent && (
        <ReviewModal sessionId={active} studentId={openStudent} onClose={() => setOpenStudent(null)} />
      )}
    </div>
  )
}

function ReplayView({ sessionId, onOpenReview }: { sessionId: number; onOpenReview: (studentId: number) => void }) {
  const [timeline, setTimeline] = useState<Timeline | null>(null)
  const [err, setErr] = useState<string | null>(null)

  const load = useCallback(async () => {
    setTimeline(null)
    try {
      const r = await api.get<Timeline>(`/api/teacher/sessions/${sessionId}/timeline`)
      setTimeline(r)
      setErr(null)
    } catch (e) {
      setErr(humanize(e))
    }
  }, [sessionId])

  useEffect(() => {
    void load()
  }, [load])

  if (err && !timeline) return <ErrorBox message={err} onRetry={() => void load()} />
  if (!timeline) return <Loading text="时间线加载中…" />

  const students = Array.from(
    new Map(timeline.events.map((e) => [e.student_id, e.student_name || `#${e.student_id}`])).entries(),
  )

  return (
    <div className="grid gap-6 lg:grid-cols-[1.4fr_1fr]">
      <section className="card p-5">
        <h2 className="section-title mb-3">时间线（{timeline.events.length} 条）</h2>
        <ul className="max-h-[520px] space-y-1.5 overflow-y-auto pr-1">
          {timeline.events.map((ev) => (
            <li key={ev.id} className="flex items-start gap-2 text-sm">
              <span className="num w-16 shrink-0 text-xs text-slate-500">{fmtTime(ev.created_at)}</span>
              <Badge tone={ev.severity}>{KIND_TEXT[ev.kind] ?? ev.kind}</Badge>
              <span className="w-20 shrink-0 truncate text-slate-600">{ev.student_name}</span>
              <span className="min-w-0 flex-1 text-slate-700">{ev.content.replace(/^\[[^\]]*\]\s*/, '')}</span>
            </li>
          ))}
        </ul>
        {timeline.events.length === 0 && (
          <div className="empty-dashed">
            <span>暂无事件，学生开始操作后会实时出现。</span>
          </div>
        )}
      </section>

      <div className="space-y-6">
        <section className="card p-5">
          <h2 className="section-title mb-3">学生复盘</h2>
          {students.length === 0 ? (
            <Empty text="本次实验没有学生事件记录" />
          ) : (
            <ul className="space-y-2">
              {students.map(([id, name]) => (
                <li key={id} className="row justify-between">
                  <span className="text-sm font-medium text-slate-800">{name}</span>
                  <Button variant="ghost" size="sm" onClick={() => onOpenReview(id)}>
                    查看复盘
                  </Button>
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="card p-5">
          <h2 className="section-title mb-3">录像片段（{timeline.recordings.length}）</h2>
          {timeline.recordings.length === 0 ? (
            <Empty text="本次没有上传录像" />
          ) : (
            <div className="space-y-3">
              {timeline.recordings.slice(0, 12).map((r) => (
                <div key={r.id} className="text-sm text-slate-600">
                  <div className="mb-1.5 text-xs text-slate-500">
                    {r.student_name} · 第 {r.seq + 1} 片 · {(r.size / 1024 / 1024).toFixed(1)} MB
                  </div>
                  {/* 录像走 HttpOnly cookie 鉴权，用 fetch → blob 播放避免 URL 携带令牌 */}
                  <RecordingPlayer url={r.url} />
                </div>
              ))}
            </div>
          )}
        </section>
      </div>
    </div>
  )
}

function RecordingPlayer({ url }: { url: string }) {
  const [src, setSrc] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)

  useEffect(() => {
    let revoke: string | null = null
    let cancelled = false
    fetch(`${import.meta.env.VITE_API_BASE ?? ''}${url}`, { credentials: 'include' })
      .then(async (r) => {
        if (!r.ok) throw new Error('录像加载失败')
        const blob = await r.blob()
        if (cancelled) return
        const obj = URL.createObjectURL(blob)
        revoke = obj
        setSrc(obj)
      })
      .catch((e: Error) => setErr(e.message))
    return () => {
      cancelled = true
      if (revoke) URL.revokeObjectURL(revoke)
    }
  }, [url])

  if (err) return <p className="text-xs text-danger-500">{err}</p>
  if (!src) return <div className="h-20 animate-pulse rounded-sm bg-ink-700" />
  return <video src={src} controls className="w-full rounded-sm" preload="metadata" />
}
