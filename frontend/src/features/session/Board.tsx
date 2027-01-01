/**
 * 教师实时看板：选择/开启实验课 → 每个学生各查验点状态 → 告警（姓名+原因）→ 事件流 → 下发提醒。
 *
 * 告警呈现的设计取舍：
 *   去掉语音播报后，教师端必须**不翻事件流也能看到谁出了什么问题**。
 *   所以每个学生卡片顶部直接显示「最新一条非正常判定」的查验点名与原因，
 *   页面顶部再给一条「N 人在告警」的汇总，点击可跳到对应卡片。
 */
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import SeatMap, { type SeatCell } from '@/components/SeatMap'
import { SearchInput } from '@/components/SearchInput'
import { Badge, Button, Empty, ErrorBox, Field, Loading, Modal, PageHeader, StatusDot } from '@/components/ui'
import { api, humanize } from '@/lib/api'
import { matchKeyword } from '@/lib/search'
import type { SessionInfo, StudentBoard } from '@/lib/types'
import { EventList, StudentCard } from '@/features/session/board/parts'
import { BookingCard } from '@/features/session/board/BookingCard'
import { useBoardFeed } from '@/features/session/board/useBoardFeed'
export default function TeacherBoard() {
  const nav = useNavigate()
  /** 数据流（列表/整板/实时通道/告警）都在 hook 里，这里只管交互 */
  const {
    experiments,
    sessions,
    labs,
    activeId,
    board,
    activeSession,
    status,
    err,
    setErr,
    loading,
    alerts,
    dangerCount,
    seatAlerts,
    setActiveId,
    reloadLists,
    reloadBoard,
  } = useBoardFeed()

  /** 开课选项：本节课是否开启 AI 实时查验（与实验无关，同一实验不同班级可分别设置） */
  const [labId, setLabId] = useState('')
  const [aiCheck, setAiCheck] = useState(true)
  const [picking, setPicking] = useState(false)
  /** 发布弹窗里的搜索：实验与实验室都可能有很多条 */
  const [expKeyword, setExpKeyword] = useState('')
  const [labKeyword, setLabKeyword] = useState('')
  const [speakTo, setSpeakTo] = useState<StudentBoard | null>(null)
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState(false)
  /** 座位图上被选中的「待安排座位」学生 */
  const [seatTarget, setSeatTarget] = useState<number | null>(null)
  const [seatBusy, setSeatBusy] = useState<string | null>(null)

  const start = async (experimentId: number) => {
    setBusy(true)
    try {
      const r = await api.post<{ session: SessionInfo }>('/api/teacher/sessions', {
        experiment_id: experimentId,
        lab_id: labId ? Number(labId) : null,
        ai_auto_check: aiCheck,
      })
      setPicking(false)
      setLabId('')
      setAiCheck(true)
      await reloadLists()
      setActiveId(r.session.id)
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setBusy(false)
    }
  }

  const end = async () => {
    if (!activeSession) return
    if (!window.confirm('结束实验课？结束后学生端会立即生成复盘。')) return
    try {
      await api.post(`/api/teacher/sessions/${activeSession.id}/end`)
      await reloadLists()
      // 结束即进入复盘：刚下课这段时间是讲评的黄金时间，
      // 留在看板只会看到一张空板，还要自己再点进「复盘与录像」找刚结束的课。
      nav(`/teacher/reviews?session=${activeSession.id}`)
    } catch (e) {
      setErr(humanize(e))
    }
  }

  const send = async (kind: string) => {
    if (!speakTo || !activeSession) return
    setBusy(true)
    try {
      await api.post(`/api/teacher/sessions/${activeSession.id}/commands`, {
        student_id: speakTo.student_id,
        kind,
        payload: { message: msg || '老师提醒：请按规范操作' },
      })
      setMsg('')
      setSpeakTo(null)
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setBusy(false)
    }
  }

  /**
   * 座位图点击：占用中的座位 → 清空；空座位 → 安排给选中的未入座学生。
   * 已经在实验中的学生不提供「拖动换座」，避免把正在采集的画面和座位错位。
   */
  const seatAction = async (seat: SeatCell) => {
    if (!board?.session || !activeId) return
    if (seat.student_id) {
      if (!window.confirm(`清空 ${seat.student_name || '该学生'} 的座位 ${seat.label}？`)) return
      setSeatBusy(seat.label)
      try {
        await api.del(`/api/teacher/sessions/${board.session.id}/seats/${seat.student_id}`)
        await reloadBoard(activeId, true)
      } catch (e) {
        setErr(humanize(e))
      } finally {
        setSeatBusy(null)
      }
      return
    }
    if (!seatTarget) {
      setErr('请先在座位图上方选择一个还没入座的学生，再点座位')
      return
    }
    setSeatBusy(seat.label)
    try {
      await api.post(`/api/teacher/sessions/${board.session.id}/seats`, {
        student_id: seatTarget,
        seat_label: seat.label,
      })
      setSeatTarget(null)
      await reloadBoard(activeId, true)
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setSeatBusy(null)
    }
  }

  /** 发布弹窗里的选项过滤：已选中的实验室即使不匹配也保留，避免下拉显示成空 */
  const visibleLabs = labs.filter(
    (l) =>
      String(l.id) === labId ||
      matchKeyword(labKeyword, l.name, l.code, l.location, l.subjects.join(' ')),
  )
  const visibleExperiments = experiments.filter((e) =>
    matchKeyword(expKeyword, e.title, e.subject, e.grade, e.teacher_name, ...e.checkpoints.map((c) => c.name)),
  )

  if (loading) return <Loading />
  if (err && !board) return <ErrorBox message={err} onRetry={() => void reloadLists()} />

  return (
    <div className="space-y-6">
      <PageHeader
        title="实时看板"
        desc={
          activeSession
            ? `${activeSession.experiment_title} · 口令 ${activeSession.passcode ?? '——'} · ${activeSession.students} 人已加入${
                activeSession.ai_auto_check === false ? ' · AI 实时查验已关闭' : ''
              }`
            : '还没有进行中的实验课'
        }
        actions={
          <>
            <StatusDot status={status} />
            {sessions.some((s) => s.status === 'live') && (
              <select
                className="input w-auto"
                value={activeId ?? ''}
                onChange={(e) => setActiveId(Number(e.target.value))}
                aria-label="选择实验课"
              >
                <option value="">选择实验课</option>
                {sessions.map((s) => (
                  <option key={s.id} value={s.id}>
                    #{s.id} {s.title}（{s.status === 'live' ? '进行中' : '已结束'}）
                  </option>
                ))}
              </select>
            )}
            <Button onClick={() => setPicking(true)}>发布实验课</Button>
            {activeSession?.status === 'live' && (
              <Button variant="ghost" onClick={end}>
                结束实验
              </Button>
            )}
          </>
        }
      />

      {err && <ErrorBox message={err} />}

      {/* 预约在上、看板在下：开课前先看到「接下来排了什么」，开课后才关注课堂内 */}
      <BookingCard experiments={experiments} labs={labs} />

      {board && alerts.size > 0 && (
        /*
         * 告警汇总：一眼看清「现在有几个人在出问题」。
         * 学生多的时候卡片会滚出屏幕，教师需要这条汇总 + 一键跳转，
         * 否则只能逐个卡片找红框 —— 上课时没有这个时间。
         */
        <section className={dangerCount > 0 ? 'note note-danger' : 'note note-warn'}>
          <div className="mb-2 flex flex-wrap items-center gap-2">
            <span className={dangerCount > 0 ? 'text-sm font-semibold text-danger-500' : 'text-sm font-semibold text-warn-500'}>
              ⚠️ {alerts.size} 人需要关注
            </span>
            {dangerCount > 0 && (
              <Badge tone="danger">{dangerCount} 人危险</Badge>
            )}
            <span className="text-xs text-slate-500">点姓名跳到该学生</span>
          </div>
          <ul className="flex flex-wrap gap-x-4 gap-y-1.5">
            {[...alerts.values()]
              .sort((a, b) => (a.severity === b.severity ? 0 : a.severity === 'danger' ? -1 : 1))
              .map((a) => (
                <li key={a.student_id}>
                  <button
                    type="button"
                    className="text-left text-xs hover:underline"
                    onClick={() => {
                      document.getElementById(`stu-${a.student_id}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' })
                    }}
                  >
                    <span className={a.severity === 'danger' ? 'font-medium text-danger-500' : 'font-medium text-warn-500'}>
                      {a.student_name}
                    </span>
                    <span className="text-slate-600"> · {a.checkpoint}：{a.reason}</span>
                  </button>
                </li>
              ))}
          </ul>
        </section>
      )}

      {!board && <Empty text="选择或发布一个实验课以查看看板" />}

      {board && (
        <>
          <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
            {board.students.length === 0 && (
              <div className="card p-5 md:col-span-2 xl:col-span-3">
                <Empty
                  text={`还没有学生加入。让学生用「课堂口令 ${board.session.passcode}」加入，或在学生管理里用邀请码添加。`}
                />
              </div>
            )}
            {board.students.map((s) => (
              <StudentCard
                key={s.student_id}
                student={s}
                points={board.checkpoints}
                alert={alerts.get(s.student_id) ?? null}
                onCall={() => {
                  setSpeakTo(s)
                  setMsg('')
                }}
              />
            ))}
          </div>

          {board.seats?.lab && (
            <section className="card p-5">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <h2 className="section-title">
                  座位表 · {board.seats.lab.name}
                  {board.seats.lab.code ? <span className="font-normal text-slate-500">（{board.seats.lab.code}）</span> : null}
                </h2>
                <div className="flex flex-wrap items-center gap-3 text-xs text-slate-500">
                  <span>
                    已入座 {board.seats.seat_taken}/{board.seats.seat_total}
                    {board.seats.unseated.length > 0 && ` · ${board.seats.unseated.length} 人未入座`}
                  </span>
                  {board.seats.seats.some((s) => s.student_id && seatAlerts.has(s.student_id)) && (
                    <span className="flex items-center gap-2">
                      <span className="flex items-center gap-1">
                        <span aria-hidden className="size-2 rounded-full bg-warn-400" />
                        提醒
                      </span>
                      <span className="flex items-center gap-1">
                        <span aria-hidden className="size-2 rounded-full bg-danger-500" />
                        危险
                      </span>
                    </span>
                  )}
                </div>
              </div>

              {board.seats.unseated.length > 0 && (
                <div className="mb-3 flex flex-wrap items-center gap-1.5">
                  <span className="text-xs text-slate-500">待安排：</span>
                  {board.seats.unseated.map((u) => (
                    <button
                      key={u.student_id}
                      type="button"
                      onClick={() => setSeatTarget(seatTarget === u.student_id ? null : u.student_id)}
                      className={`rounded-sm border px-2 py-1 text-xs transition-colors ${
                        seatTarget === u.student_id
                          ? 'border-brand-500 bg-brand-500/20 text-brand-600'
                          : 'border-ink-600 text-slate-600 hover:text-slate-800'
                      }`}
                    >
                      {u.name}
                    </button>
                  ))}
                  <span className="ml-1 text-xs text-slate-500">
                    {seatTarget ? '选中后点空座位即可安排' : '选中学生后点空座位安排'}
                  </span>
                </div>
              )}

              <SeatMap
                seats={board.seats.seats}
                cols={board.seats.lab.cols}
                showNames
                alerts={seatAlerts}
                busySeat={seatBusy ?? undefined}
                onSeatClick={(s) => void seatAction(s)}
              />
            </section>
          )}

          <section className="card p-5">
            <h2 className="section-title mb-3">事件流</h2>
            <EventList events={board.events} points={board.checkpoints} />
          </section>

          {board.danger_rules.length > 0 && (
            <section className="card p-5">
              <h2 className="section-title mb-3">危险红线</h2>
              <ul className="space-y-1 text-sm text-slate-600">
                {board.danger_rules.map((r) => (
                  <li key={r.name} className="flex items-center gap-2">
                    <Badge tone={r.severity === 'critical' ? 'danger' : 'warn'}>{r.severity}</Badge>
                    <span className="text-slate-800">{r.name}</span>
                    <span className="text-xs text-slate-500">{r.desc}</span>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </>
      )}

      <Modal open={picking} title="发布实验课" onClose={() => setPicking(false)}>
        <Field label="实验室（可选，选了学生加入后按座位表选座）" htmlFor="board-lab" className="mb-3">
          <div className="space-y-2">
            <SearchInput
              value={labKeyword}
              onChange={setLabKeyword}
              placeholder="搜索实验室名称 / 房间号 / 科目"
              className="w-full"
            />
            <select id="board-lab" className="input" value={labId} onChange={(e) => setLabId(e.target.value)}>
              <option value="">不排座位</option>
              {visibleLabs.map((l) => (
                <option key={l.id} value={l.id}>
                  {l.name}
                  {l.code ? `（${l.code}）` : ''} · 可用 {l.seat_total} 座
                </option>
              ))}
            </select>
            {visibleLabs.length === 0 && (
              <p className="text-xs text-slate-500">没有匹配的实验室，清除搜索可看全部。</p>
            )}
          </div>
        </Field>
        <Field
          label="AI 实时查验"
          className="mb-3"
          hint="只作用于本次开课：关掉后学生端照常录像，但不做自动判定，由老师现场巡查。"
        >
          <label className="flex items-center gap-2 text-sm text-slate-700">
            <input type="checkbox" checked={aiCheck} onChange={(e) => setAiCheck(e.target.checked)} />
            开启 AI 实时查验
          </label>
        </Field>
        {experiments.length === 0 ? (
          <Empty text="还没有实验，请先在「实验与查验点」里创建" />
        ) : (
          <>
            <SearchInput
              value={expKeyword}
              onChange={setExpKeyword}
              placeholder="搜索实验名称 / 科目 / 年级 / 查验点"
              className="mb-2 w-full"
            />
            {visibleExperiments.length === 0 ? (
              <Empty text={`没有匹配「${expKeyword.trim()}」的实验`} />
            ) : (
              <ul className="space-y-2">
                {visibleExperiments.map((e) => (
                  <li key={e.id} className="row">
                    <div className="min-w-0">
                      <div className="truncate text-sm font-medium">{e.title}</div>
                      <div className="text-xs text-slate-500">
                        {[e.subject || '未分类', e.grade].filter(Boolean).join(' · ')} · {e.checkpoints.length} 个查验点 ·{' '}
                        {e.danger_rules.length} 条红线
                      </div>
                    </div>
                    <Button size="sm" disabled={busy} onClick={() => start(e.id)}>
                      开课
                    </Button>
                  </li>
                ))}
              </ul>
            )}
          </>
        )}
      </Modal>

      <Modal open={!!speakTo} title={`提醒 ${speakTo?.name ?? ''}`} onClose={() => setSpeakTo(null)}>
        <div className="space-y-3">
          <textarea
            className="input h-24 resize-none"
            placeholder="给学生的文字提醒（会直接显示在学生页面）"
            value={msg}
            onChange={(e) => setMsg(e.target.value)}
          />
          <div className="flex flex-wrap gap-2">
            <Button variant="danger" disabled={busy} onClick={() => send('teacher_alert')}>
              强提醒（红色告警）
            </Button>
            <Button variant="ghost" disabled={busy} onClick={() => send('pause')}>
              暂停该学生
            </Button>
            <Button variant="ghost" disabled={busy} onClick={() => send('resume')}>
              恢复
            </Button>
          </div>
        </div>
      </Modal>
    </div>
  )
}

