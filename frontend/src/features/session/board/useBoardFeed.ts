/**
 * 教师看板数据流：列表加载 / 整板刷新 / 实时通道 / 告警合并都集中在这里。
 *
 * Board.tsx 只做交互，不碰请求与实时细节。设计取舍：
 * - 列表（实验/场次/实验室）首次拉取，选中场次后按 id 拉整板。
 * - 实时通道走 socket → SSE → 轮询三级兜底；session.record 就地合并到 board，
 *   不必等下一次整板刷新，否则 SSE 下（无轮询兜底）告警条会迟迟不出现。
 * - 实时推来的告警单独存一份 liveAlerts，合并时覆盖同学生的整板告警。
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import { api, humanize } from '@/lib/api'
import { connectRealtime, type RealtimeStatus } from '@/lib/realtime'
import type { AlertAckPayload, Board, Experiment, LabRoom, SessionInfo } from '@/lib/types'
import { latestAlerts, recalc, type LiveAlert, type StudentAlert } from './parts'

/** session.record 实时推送的单帧判定 */
type SessionRecord = {
  student_id: number
  checkpoint_id?: string
  verdict: string
  severity: string
  student_name?: string
  advice?: string
  reason?: string
  ts?: string
}

/** 最近一条异常已被教师结案的学生：整板刷新回来时要撤掉他们的实时告警缓存 */
function resolvedStudentIds(events: Board['events']): Set<number> {
  const seen = new Set<number>()
  const out = new Set<number>()
  for (const ev of events) {
    if (ev.severity === 'info' || seen.has(ev.student_id)) continue
    seen.add(ev.student_id)
    if (ev.data?.open === false) out.add(ev.student_id)
  }
  return out
}

export function useBoardFeed() {
  const [experiments, setExperiments] = useState<Experiment[]>([])
  const [sessions, setSessions] = useState<SessionInfo[]>([])
  const [labs, setLabs] = useState<LabRoom[]>([])
  const [activeId, setActiveId] = useState<number | null>(null)
  const [board, setBoard] = useState<Board | null>(null)
  const [status, setStatus] = useState<RealtimeStatus>('connecting')
  const [err, setErr] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  /** 实时通道直接推来的告警（SSE 没有整板轮询兜底，单独存一份） */
  const [liveAlerts, setLiveAlerts] = useState<Map<number, LiveAlert>>(() => new Map())

  const reloadLists = useCallback(async () => {
    try {
      const [exps, sess, labsRes] = await Promise.all([
        api.get<{ items: Experiment[] }>('/api/teacher/experiments'),
        api.get<{ items: SessionInfo[] }>('/api/teacher/sessions'),
        api.get<{ items: LabRoom[] }>('/api/labs').catch(() => ({ items: [] as LabRoom[] })),
      ])
      setExperiments(exps.items ?? [])
      setSessions(sess.items ?? [])
      setLabs((labsRes.items ?? []).filter((l) => l.active))
      // 没有当前选中课时，自动选中进行中的一节
      setActiveId((prev) => prev ?? (sess.items ?? []).find((s) => s.status === 'live')?.id ?? null)
      setErr(null)
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setLoading(false)
    }
  }, [])

  const reloadBoard = useCallback(async (id: number, silent = false) => {
    try {
      const data = await api.get<Board>(`/api/teacher/sessions/${id}/board`, { retry: 1 })
      setBoard(data)
      // 整板是服务端最新快照（事件落库后才推实时帧）：撤掉已结案学生的实时告警缓存，
      // 否则 SSE / 断线重连没收到 ack 回执时，处理完的警报会被缓存重新盖回看板。
      const resolved = resolvedStudentIds(data.events)
      setLiveAlerts((prev) => {
        if (prev.size === 0 || resolved.size === 0) return prev
        const next = new Map(prev)
        for (const sid of resolved) next.delete(sid)
        return next
      })
    } catch (e) {
      if (!silent) setErr(humanize(e))
    }
  }, [])

  useEffect(() => {
    void reloadLists()
  }, [reloadLists])

  // 切换场次：清空旧板与实时告警，重新拉取
  useEffect(() => {
    if (!activeId) return
    setBoard(null)
    setLiveAlerts(new Map())
    void reloadBoard(activeId)
  }, [activeId, reloadBoard])

  // 实时通道：socket → SSE → 轮询兜底；session.record 就地合并
  useEffect(() => {
    if (!activeId) return
    const handle = connectRealtime({
      streamPath: `/api/stream/sessions/${activeId}`,
      pollMs: 3000,
      onStatus: setStatus,
      onEvent: (e) => {
        if (e.type === 'session.record') {
          const rec = e.data as SessionRecord
          const cpId = rec.checkpoint_id ?? ''
          setBoard((prev) => {
            if (!prev) return prev
            return {
              ...prev,
              students: prev.students.map((s) =>
                s.student_id === rec.student_id
                  ? {
                      ...s,
                      checkpoints: { ...s.checkpoints, [cpId]: rec.verdict as never },
                      progress: recalc(s.progress, s.checkpoints[cpId], rec.verdict),
                      alert_count: rec.severity === 'info' ? s.alert_count : s.alert_count + 1,
                      danger_count: rec.severity === 'danger' ? s.danger_count + 1 : s.danger_count,
                    }
                  : s,
              ),
            }
          })
          if (rec.severity !== 'info') {
            setLiveAlerts((prev) => {
              const next = new Map(prev)
              next.set(rec.student_id, {
                student_id: rec.student_id,
                student_name: rec.student_name || prev.get(rec.student_id)?.student_name || `#${rec.student_id}`,
                checkpoint_id: rec.checkpoint_id || '',
                reason: (rec.advice || rec.reason || '').trim() || '检测到异常操作',
                severity: rec.severity === 'danger' ? 'danger' : 'warn',
                at: rec.ts || new Date().toISOString(),
              })
              return next
            })
          }
        }
        if (e.type === 'session.alert_ack') {
          // 教师现场处理完该学生：先立刻撤掉他的实时告警，不等整板刷新回来
          const p = e.data as Partial<AlertAckPayload> | null
          if (typeof p?.student_id === 'number') {
            const sid = p.student_id
            setLiveAlerts((prev) => {
              if (!prev.has(sid)) return prev
              const next = new Map(prev)
              next.delete(sid)
              return next
            })
          }
          void reloadBoard(activeId, true)
        }
        if (
          e.type === 'tick' ||
          e.type === 'session.join' ||
          e.type === 'session.seat'
        ) {
          void reloadBoard(activeId, true)
        }
      },
    })
    return () => handle.close()
  }, [activeId, reloadBoard])

  const activeSession = useMemo(
    () => board?.session ?? sessions.find((s) => s.id === activeId) ?? null,
    [board, sessions, activeId],
  )

  /** 告警合并：整板事件流算出的 + 实时通道刚推来的（后者覆盖同学生） */
  const alerts = useMemo(() => {
    const base = board ? latestAlerts(board.events, board.checkpoints) : new Map<number, StudentAlert>()
    if (liveAlerts.size === 0) return base
    const nameOf = (id: string) => board?.checkpoints.find((c) => c.id === id)?.name ?? id
    for (const [sid, la] of liveAlerts) {
      base.set(sid, {
        student_id: sid,
        student_name: la.student_name,
        checkpoint: la.checkpoint_id ? nameOf(la.checkpoint_id) : '异常操作',
        reason: la.reason,
        severity: la.severity,
        at: la.at,
      })
    }
    return base
  }, [board, liveAlerts])

  const dangerCount = useMemo(
    () => [...alerts.values()].filter((a) => a.severity === 'danger').length,
    [alerts],
  )

  const seatAlerts = useMemo(() => {
    const m = new Map<number, { severity: 'warn' | 'danger'; text: string }>()
    for (const [sid, a] of alerts) m.set(sid, { severity: a.severity, text: `${a.checkpoint}：${a.reason}` })
    return m
  }, [alerts])

  return {
    experiments,
    sessions,
    labs,
    activeId,
    setActiveId,
    board,
    activeSession,
    status,
    err,
    setErr,
    loading,
    alerts,
    dangerCount,
    seatAlerts,
    reloadLists,
    reloadBoard,
  }
}
