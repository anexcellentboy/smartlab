/**
 * 学生端入口：选实验课 → 输入课堂口令 → 选座位（老师排了座位表时）→ 进入控制台。
 *
 * 选座放在「加入之后、开摄像头之前」：座位是这一节课的事实（哪台设备、哪套试剂），
 * 必须先定下来；放进控制台会变成一边采集一边找座位，人已经到了画面里却不知道坐哪。
 *
 * 控制台（采集 / 实时判定 / 提醒 / 渲染）已拆到 ./console/ 下，这里只负责「进门」。
 */
import { useCallback, useEffect, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import SeatMap from '@/components/SeatMap'
import { ErrorBoundary } from '@/components/ErrorBoundary'
import { Button, ErrorBox, Field, Loading, Note, PageHeader } from '@/components/ui'
import { api, humanize } from '@/lib/api'
import type { Brief, SeatOverview, SessionInfo } from '@/lib/types'
import ClassConsole from '@/features/student/console/ClassConsole'

export default function StudentJoin() {
  const [params] = useSearchParams()
  const nav = useNavigate()
  const [live, setLive] = useState<SessionInfo[]>([])
  const [sessionId, setSessionId] = useState<number | null>(
    params.get('session') ? Number(params.get('session')) : null,
  )
  const [passcode, setPasscode] = useState(params.get('passcode') ?? '')
  const [brief, setBrief] = useState<Brief | null>(null)
  const [seats, setSeats] = useState<SeatOverview | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [seatBusy, setSeatBusy] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    api
      .get<{ items: SessionInfo[] }>('/api/student/sessions/live')
      .then((r) => {
        setLive(r.items)
        if (!sessionId && r.items.length === 1) setSessionId(r.items[0].id)
      })
      .catch((e) => setErr(humanize(e)))
      .finally(() => setLoading(false))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const enter = useCallback(async (sid: number) => {
    const b = await api.get<Brief>(`/api/student/sessions/${sid}/brief`)
    // 控制台要读 session / edge 里的一堆字段；缺了就在这里拦下并给出可读提示，
    // 否则会在渲染期抛错（以前没有错误边界 = 整页白屏）。
    if (!b || !b.session?.id || !b.edge || !b.experiment) {
      throw new Error('实验数据不完整（可能已被老师结束），请返回后重新加入')
    }
    setBrief(b)
  }, [])

  const loadSeats = useCallback(async (sid: number) => {
    const s = await api.get<SeatOverview>(`/api/student/sessions/${sid}/seats`)
    setSeats(s)
    return s
  }, [])

  const join = async () => {
    if (!sessionId) return setErr('请选择要加入的实验课')
    setBusy(true)
    setErr(null)
    try {
      await api.post(`/api/student/sessions/${sessionId}/join`, {
        passcode: passcode || undefined,
        device_name: navigator.userAgent.slice(0, 60),
      })
      const s = await loadSeats(sessionId)
      // 老师没排座位表：不打断流程，直接进控制台
      if (!s.lab) await enter(sessionId)
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setBusy(false)
    }
  }

  const chooseSeat = async (label: string) => {
    if (!sessionId) return
    setSeatBusy(label)
    setErr(null)
    try {
      await api.post(`/api/student/sessions/${sessionId}/seats`, { seat_label: label })
      await loadSeats(sessionId)
    } catch (e) {
      // 座位被抢 / 座位表已变：刷新一次，让界面立刻反映真实占用
      setErr(humanize(e))
      await loadSeats(sessionId).catch(() => undefined)
    } finally {
      setSeatBusy(null)
    }
  }

  const goConsole = async () => {
    if (!sessionId) return
    setBusy(true)
    setErr(null)
    try {
      await enter(sessionId)
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setBusy(false)
    }
  }

  if (loading) return <Loading />
  if (brief) {
    return (
      <ErrorBoundary title="实验控制台出错了" compact onReset={() => setBrief(null)}>
        <ClassConsole brief={brief} onExit={() => nav('/student/history', { replace: true })} />
      </ErrorBoundary>
    )
  }

  if (seats?.lab && sessionId) {
    const mySeat = seats.my_seat
    // 座位数组缺失时按空表渲染：控制台/座位图不该因为一个字段缺失就白屏
    const seatList = seats.seats ?? []
    const free = seatList.filter((s) => !s.disabled && !s.student_id).length
    return (
      <div className="mx-auto max-w-2xl space-y-6">
        <PageHeader
          title="选择座位"
          desc={`${seats.lab.name}${seats.lab.code ? ` · ${seats.lab.code}` : ''} · 可用 ${seats.seat_total} 座，已入座 ${seats.seat_taken} 人`}
        />

        {err && <ErrorBox message={err} />}

        <div className="card p-5">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <p className="text-sm text-slate-700">
              {mySeat ? (
                <>
                  你的座位：
                  <span className="num rounded-sm bg-brand-500/10 px-1.5 py-px font-mono text-brand-600">
                    {mySeat.seat_label}
                  </span>
                  （点其他座位可更换）
                </>
              ) : (
                '点一个座位坐下；灰色虚线是老师停用的位置'
              )}
            </p>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => void loadSeats(sessionId).catch((e) => setErr(humanize(e)))}
            >
              刷新
            </Button>
          </div>
          <SeatMap
            seats={seatList}
            cols={seats.lab.cols}
            showNames
            mySeat={mySeat}
            busySeat={seatBusy ?? undefined}
            onSeatClick={(s) => void chooseSeat(s.label)}
          />
          {free === 0 && !mySeat && (
            <Note tone="warn" className="mt-3">
              本实验室已没有空位，可先进入实验，请老师现场调整座位。
            </Note>
          )}
        </div>

        <div className="flex items-center justify-between gap-2">
          <span className="text-[0.8125rem] text-slate-600">进入实验后会开启摄像头与麦克风</span>
          {/* 有空位时必须先选座：否则学生已经在做实验，教师端却不知道人在哪 */}
          <Button disabled={busy || (!mySeat && free > 0)} onClick={goConsole}>
            {busy ? '进入中…' : '进入实验'}
          </Button>
        </div>
      </div>
    )
  }

  return (
    <div className="mx-auto max-w-lg space-y-6">
      <PageHeader title="加入实验课" />
      {err && <ErrorBox message={err} />}
      <div className="card space-y-3 p-5">
        <Field label="实验课" htmlFor="pick">
          <select
            id="pick"
            className="input"
            value={sessionId ?? ''}
            onChange={(e) => setSessionId(Number(e.target.value))}
          >
            <option value="">请选择</option>
            {live.map((s) => (
              <option key={s.id} value={s.id}>
                {s.title}（{s.experiment_title}）
              </option>
            ))}
          </select>
        </Field>
        <Field label="课堂口令（老师投屏的 6 位数字）" htmlFor="code">
          <input
            id="code"
            className="input text-center font-mono text-lg tracking-[0.3em]"
            maxLength={6}
            value={passcode}
            onChange={(e) => setPasscode(e.target.value.replace(/\D/g, ''))}
          />
        </Field>
        <Button className="w-full" disabled={busy || !sessionId} onClick={join}>
          {busy ? '加入中…' : '加入并开始'}
        </Button>
        <p className="text-xs text-slate-500">
          加入后浏览器会请求摄像头与麦克风权限（录像带现场声音、支持语音提问）。
          若使用 http://局域网IP 访问被拒绝，需要教师机开启 HTTPS（见部署文档）。
        </p>
      </div>
    </div>
  )
}
