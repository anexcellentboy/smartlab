/**
 * 学生端实时通道：接收服务端判定、流式字幕、教师命令，并维护心跳与自适应上传间隔。
 *
 * 这里集中了原先 Join.tsx 里最长的一段（约 90 行事件处理），它对外只暴露
 * verdicts / liveText / status / paused 四个可读状态 + 一个 setVerdicts（自评用），
 * 渲染层完全不需要知道事件协议长什么样。
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '@/lib/api'
import { connectRealtime, type RealtimeStatus } from '@/lib/realtime'
import { alertText, busyNeedsAlarm, pickAlarmVerdict } from '@/lib/speech'
import type { Brief, InferDelta, InferResult, Verdict } from '@/lib/types'
import type { Say, Tongue } from '@/features/student/console/useClassAlerts'

export function useClassSession({
  sid,
  brief,
  say,
  onEnded,
}: {
  sid: number
  brief: Brief
  say: Say
  /** 实验课被老师结束时回调（控制台负责停采集并跳走，避免学生停在无意义的页面） */
  onEnded?: () => void
}) {
  const [status, setStatus] = useState<RealtimeStatus>('connecting')
  const [verdicts, setVerdicts] = useState<Record<string, Verdict>>({})
  const [liveText, setLiveText] = useState('')
  /** 服务端推理平均时延（毫秒），显示在顶部状态条，让学生知道「机器在看」 */
  const [inferLatency, setInferLatency] = useState(0)
  const [paused, setPaused] = useState(false)

  // 供 10fps 抽帧回调读取最新判定（回调闭包里拿不到最新 state）
  const verdictsRef = useRef<Record<string, Verdict>>({})
  verdictsRef.current = verdicts

  /**
   * 上传间隔自适应：服务端会按实测吞吐把间隔放宽到「算得过来」的节奏，
   * 但 brief 只在加入时拉一次，所以这里定期取回最新值。
   * 只在服务端推理形态下有意义（端侧推理是本地算力，不受班级人数影响）。
   */
  const intervalRef = useRef(brief.edge.upload_interval_ms)
  intervalRef.current = brief.edge.upload_interval_ms

  const liveSeqRef = useRef(0)
  const liveIdxRef = useRef(0) // 同一帧内的增量序号，用于丢弃重复/乱序包

  // 回调放进 ref：老师结束的事件不该因为组件重渲染而重建整条实时连接
  const onEndedRef = useRef(onEnded)
  useEffect(() => {
    onEndedRef.current = onEnded
  }, [onEnded])

  // ---------------- 实时通道 ----------------
  useEffect(() => {
    const h = connectRealtime({
      streamPath: `/api/stream/sessions/${sid}`,
      pollMs: 5000,
      onStatus: setStatus,
      onEvent: (e) => {
        if (e.type === 'command') {
          const c = e.data as { id?: number; kind: string; payload?: { message?: string } }
          if (c.kind === 'pause') {
            setPaused(true)
            say('老师已暂停你的操作，请举手示意', 'danger', { danger: true })
          } else if (c.kind === 'resume') {
            setPaused(false)
            say('可以继续操作了', 'info')
          } else if (c.kind === 'alert_acked') {
            say('老师已收到你的呼叫，正在赶来', 'info')
          } else if (c.payload?.message) {
            // 教师点名强提醒：属于「必须打断」的情形，按 danger 响
            say(c.payload.message, 'danger', { danger: true })
          }
          // 回执：让教师端看到命令已送达
          if (c.id) void api.post(`/api/student/commands/${c.id}/ack`).catch(() => undefined)
        }
        if (e.type === 'infer.delta') {
          // 流式字幕：只用来告诉学生「AI 正在看什么」，不参与查验点判定
          const d = e.data as InferDelta
          if (d.seq < liveSeqRef.current) return // 旧帧的迟到片段，丢弃
          if (d.seq > liveSeqRef.current) {
            liveSeqRef.current = d.seq
            liveIdxRef.current = 0
            setLiveText(d.text ?? '')
          } else {
            // 同一帧内也要防乱序：index 不递增说明是重复包或迟到的旧包
            if (d.index <= liveIdxRef.current) return
            setLiveText((t) => (t + (d.text ?? '')).slice(-240)) // 只留尾部，防无限增长
          }
          liveIdxRef.current = d.index
          return
        }
        if (e.type === 'infer.result') {
          // 服务端推理推回的判定：更新查验点徽标 + 文字/语音提醒 + 危险强提示
          const r = e.data as InferResult
          setLiveText('') // 最终结论到了，字幕让位
          liveIdxRef.current = 0

          if (r.busy) {
            // 只有真超时/真错误才响；排队中静默（1.5s 后自动重传，响铃等于全班被连吵）
            if (r.message && busyNeedsAlarm(r.reason)) {
              say(r.message, 'warn', { verdict: 'fail' })
            } else if (r.message) {
              say(r.message, 'warn') // 仍然上屏，只是不响
            }
            return
          }
          setInferLatency(r.latency_ms ?? 0)
          if (r.verdicts?.length) {
            setVerdicts((v) => {
              const next = { ...v }
              r.verdicts.forEach((x) => {
                if (x.verdict === 'pass' || x.verdict === 'fail' || x.verdict === 'warn') {
                  next[x.checkpoint_id] = x.verdict as Verdict
                }
              })
              return next
            })
            // 告警策略见 lib/speech.ts：只有 fail / danger 响铃，且一帧只响一次。
            // 文字告警对所有非 pass 判定都上屏 —— 学生必须能读到原因，哪怕不响。
            const alertVerdict = pickAlarmVerdict(r.verdicts)
            const failed = r.verdicts.filter((x) => x.verdict === 'fail' || x.verdict === 'warn')
            const target = alertVerdict ?? failed[0]
            if (target) {
              const name = brief.edge.checkpoint_schema?.find((c) => c.id === target.checkpoint_id)?.name
              say(alertText(target.advice, name ?? target.checkpoint_id), 'warn', {
                verdict: target.verdict,
                point: name ?? target.checkpoint_id,
              })
            }
          }
          if (r.danger) {
            say(r.danger_msg || r.summary || '检测到危险操作，请立即停止', 'danger', { danger: true })
          }
          return
        }
        if (e.type === 'session.state') {
          const s = e.data as { status?: string }
          if (s.status === 'ended') {
            say('实验课已结束，正在返回历史', 'info')
            onEndedRef.current?.()
          }
        }
      },
    })
    return () => h.close()
  }, [sid, brief.edge.checkpoint_schema, say])

  // ---------------- 心跳：让教师端判定在线/离线 ----------------
  useEffect(() => {
    const ping = () =>
      void api
        .post(`/api/student/sessions/${sid}/heartbeat`, { tvfps: brief.edge.tvfps })
        .catch(() => undefined)
    const t = window.setInterval(ping, 10000)
    ping()
    return () => window.clearInterval(t)
  }, [sid, brief.edge.tvfps])

  // ---------------- 自适应上传间隔轮询 ----------------
  useEffect(() => {
    if (brief.edge.infer_mode === 'local_edge') return
    const t = setInterval(() => {
      void api
        .get<Brief>(`/api/student/sessions/${sid}/brief`)
        .then((b) => {
          intervalRef.current = b.edge.upload_interval_ms
        })
        .catch(() => undefined)
    }, 20000)
    return () => clearInterval(t)
  }, [brief.edge.infer_mode, sid])

  const markVerdict = useCallback((cpId: string, verdict: Verdict) => {
    setVerdicts((v) => ({ ...v, [cpId]: verdict }))
  }, [])

  return { status, verdicts, verdictsRef, intervalRef, markVerdict, liveText, inferLatency, paused }
}

export type { Tongue }
