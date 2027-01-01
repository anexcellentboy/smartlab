/**
 * 实验室专用端（常驻实验室的设备）。
 *
 * 设备位置在本机登记：从实验室列表里人工选一间，再点选这台设备的座位；
 * 位置存在 localStorage，不需要识别码，也不需要任何设备账号。
 *
 * 绑定之后流程：
 *   1. 学生用自己的账号登录，老师开始实验后直接加入；
 *   2. 座位由设备位置决定（不是学生自己点），加入时一并占座；
 *   3. 实验结束后自动退出登录，把设备留给下一位同学。
 *
 * 待机时除「已开始的实验课」外，还显示老师提前预约的安排（见下方 upcoming）：
 * 学生进门就能看到这间教室接下来要做什么，不用等老师开课。
 *
 * 所以它不进 AppShell（没有侧栏），也不复用「加入 → 选座」那套页面。
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import SeatMap from '@/components/SeatMap'
import { ErrorBoundary } from '@/components/ErrorBoundary'
import { SearchInput } from '@/components/SearchInput'
import { ExperimentContent } from '@/components/ExperimentContent'
import { Badge, Button, ErrorBox, Field, Loading, Modal, Note, fmtDateTime } from '@/components/ui'
import { api, humanize } from '@/lib/api'
import { BRAND } from '@/lib/brand'
import { matchKeyword } from '@/lib/search'
import type {
  Brief, Experiment, JoinResult, SessionInfo, TerminalBooking, TerminalLab,
  TerminalLiveSession,
} from '@/lib/types'
import { seatList } from '@/lib/seats'
import { useAuth } from '@/features/auth/authStore'
import ClassConsole from '@/features/student/console/ClassConsole'

const LOC_KEY = 'lab.terminal.location'
/** 没有实时推送，靠轮询感知「老师开始实验」；8 秒与看板兜底轮询保持一致 */
const POLL_MS = 8000

const ROLE_LABEL: Record<string, string> = { student: '学生', teacher: '教师', admin: '管理员' }

/** 这台设备登记的物理位置 */
type DeviceLocation = {
  lab_id: number
  lab_name: string
  lab_code: string
  seat_label: string
}

function loadLocation(): DeviceLocation | null {
  try {
    const raw = window.localStorage.getItem(LOC_KEY)
    if (!raw) return null
    const v = JSON.parse(raw) as Partial<DeviceLocation>
    const labId = Number(v.lab_id)
    const seat = String(v.seat_label ?? '').trim()
    if (!labId || !seat) return null
    return {
      lab_id: labId,
      lab_name: String(v.lab_name ?? ''),
      lab_code: String(v.lab_code ?? ''),
      seat_label: seat,
    }
  } catch {
    // 隐私模式 / 手工改坏了：当作没登记，走首次设置
    return null
  }
}

function saveLocation(v: DeviceLocation) {
  try {
    window.localStorage.setItem(LOC_KEY, JSON.stringify(v))
  } catch {
    // storage 不可用时仅本次会话有效，不阻断使用
  }
}


export default function Terminal() {
  const { user, loading, login, logout } = useAuth()

  const [labs, setLabs] = useState<TerminalLab[]>([])
  const [labsLoading, setLabsLoading] = useState(true)
  const [labsErr, setLabsErr] = useState<string | null>(null)
  const [loc, setLoc] = useState<DeviceLocation | null>(() => loadLocation())
  const [editing, setEditing] = useState(false)

  /** 登录后：本班老师进行中的实验课 */
  const [classes, setClasses] = useState<SessionInfo[]>([])
  /** 登录前：局域网里正在进行的实验课概览 */
  const [publicLive, setPublicLive] = useState<TerminalLiveSession[]>([])
  /** 登录前：这间实验室将要开始的预约（老师提前排的课） */
  const [upcoming, setUpcoming] = useState<TerminalBooking[]>([])
  /** 教师登录后：实验任务列表（在实验室现场挑今天要上的实验） */
  const [teacherExps, setTeacherExps] = useState<Experiment[]>([])
  /** 正在查看预习详情的实验（教师） */
  const [expDetail, setExpDetail] = useState<Experiment | null>(null)
  const [liveErr, setLiveErr] = useState<string | null>(null)

  const [brief, setBrief] = useState<Brief | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [passcode, setPasscode] = useState('')
  const [joining, setJoining] = useState<number | null>(null)

  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [authBusy, setAuthBusy] = useState(false)
  const [authErr, setAuthErr] = useState<string | null>(null)

  const loadLabs = useCallback(async () => {
    try {
      const r = await api.get<{ items: TerminalLab[] }>('/api/terminal/labs')
      setLabs(r.items)
      setLabsErr(null)
    } catch (e) {
      setLabsErr(humanize(e))
    } finally {
      setLabsLoading(false)
    }
  }, [])

  const refreshLive = useCallback(async () => {
    try {
      if (user?.role === 'student') {
        const r = await api.get<{ items: SessionInfo[] }>('/api/student/sessions/live')
        setClasses(r.items)
        setPublicLive([])
      } else {
        const r = await api.get<{ items: TerminalLiveSession[] }>('/api/terminal/live')
        setPublicLive(r.items)
        setClasses([])
      }
      setLiveErr(null)
    } catch (e) {
      setLiveErr(humanize(e))
    }
    // 教师登录：现场要能翻到自己的实验任务（详情走同一个实验正文组件）
    if (user?.role === 'teacher') {
      try {
        const r = await api.get<{ items: Experiment[] }>('/api/teacher/experiments')
        setTeacherExps(r.items ?? [])
      } catch (e) {
        setLiveErr(humanize(e))
      }
    } else {
      setTeacherExps([])
    }
    // 预约列表单独拉：失败只影响「即将开始」，不该让正在进行的课程也显示成错误
    try {
      const q = loc ? `?lab_id=${loc.lab_id}` : ''
      const r = await api.get<{ items: TerminalBooking[] }>(`/api/terminal/upcoming${q}`)
      setUpcoming(r.items ?? [])
    } catch {
      setUpcoming([])
    }
  }, [user, loc])

  useEffect(() => {
    void loadLabs()
  }, [loadLabs])

  useEffect(() => {
    // 控制台里自带实时通道；只有待机/等待时才需要轮询
    if (brief) return
    void refreshLive()
    const t = window.setInterval(() => void refreshLive(), POLL_MS)
    return () => window.clearInterval(t)
  }, [refreshLive, brief])

  /** 设备座位在实验室布局里是否仍然有效（改过行列 / 座位被停用 / 实验室被删） */
  const locLab = useMemo(
    () => (loc ? labs.find((l) => l.id === loc.lab_id) ?? null : null),
    [labs, loc],
  )
  const seatOk = useMemo(
    () => Boolean(locLab && seatList(locLab).some((s) => s.label === loc!.seat_label && !s.disabled)),
    [locLab, loc],
  )
  /** 实验室列表拿到之后才发现位置作废：提示重新登记，不静默失败 */
  const locationStale = !labsLoading && !labsErr && Boolean(loc) && !seatOk

  const chooseLocation = (v: DeviceLocation) => {
    saveLocation(v)
    setLoc(v)
    setEditing(false)
    setErr(null)
  }

  const leave = useCallback(async () => {
    setBrief(null)
    setErr(null)
    setPasscode('')
    setAuthErr(null)
    setPassword('')
    setTeacherExps([])
    setExpDetail(null)
    try {
      // 只退本机：不能把学生自己手机上的登录一起吊销
      await logout({ deviceOnly: true })
    } catch {
      // 登出失败也要回到「未登录」界面，Cookie 由后端自行过期
    }
    // 登录态变化会触发轮询 effect 重新拉「登录前」的课程概览，这里不再重复请求
  }, [logout])

  const doLogin = async (ev: React.FormEvent) => {
    ev.preventDefault()
    setAuthErr(null)
    setAuthBusy(true)
    try {
      const u = await login(username.trim(), password)
      setPassword('')
      // 学生进来是加入实验；教师进来是翻实验任务（开课仍在工作台的实时看板）
      if (u.role === 'admin') {
        setAuthErr('实验室专用端供学生加入实验、教师查看实验任务，管理员请用工作台登录')
      }
    } catch (e) {
      setAuthErr(humanize(e))
    } finally {
      setAuthBusy(false)
    }
  }

  const join = async (s: SessionInfo) => {
    if (!loc) return
    setJoining(s.id)
    setErr(null)
    try {
      await api.post<JoinResult>(`/api/student/sessions/${s.id}/join`, {
        passcode: passcode || undefined,
        device_name: '实验室专用端',
        // 座位由设备位置决定：普通浏览器不传这两个字段，行为不变
        lab_id: loc.lab_id,
        seat_label: loc.seat_label,
      })
      const b = await api.get<Brief>(`/api/student/sessions/${s.id}/brief`)
      if (!b || !b.session?.id || !b.edge || !b.experiment) {
        throw new Error('实验数据不完整（可能已被老师结束），请稍后重试')
      }
      setBrief(b)
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setJoining(null)
    }
  }

  /* ------------------------------------------------------------ 实验进行中：直接进控制台 */
  if (brief) {
    return (
      <div className="min-h-full bg-ink-950">
        <div className="border-b border-ink-600 bg-white/85 backdrop-blur">
          <div className="mx-auto flex w-full max-w-[1200px] flex-wrap items-center gap-2 px-4 py-2.5 text-xs text-slate-600 lg:px-8">
            <span className="chip border-ink-600 bg-white">
              设备位置 · {loc?.lab_name ?? '—'} · {loc?.seat_label ?? '—'}
            </span>
            <span className="truncate">当前学生 · {user?.display_name}</span>
            <span className="ml-auto text-slate-500">实验结束后会自动退出登录</span>
          </div>
        </div>
        <main className="mx-auto w-full max-w-[1200px] px-4 py-5 lg:px-8">
          <ErrorBoundary title="实验控制台出错了" compact onReset={() => setBrief(null)}>
            <ClassConsole brief={brief} onExit={() => void leave()} />
          </ErrorBoundary>
        </main>
      </div>
    )
  }

  return (
    <div className="min-h-full bg-ink-950">
      {/* 顶栏：设备位置 + 当前账号，始终可改/可退 */}
      <header className="border-b border-ink-600 bg-white/85 glass-strong">
        <div className="mx-auto flex w-full max-w-[1100px] flex-wrap items-center gap-3 px-4 py-3.5 lg:px-8">
          <span className="grid size-9 shrink-0 place-items-center overflow-hidden rounded-ctl bg-gradient-to-br from-brand-400 to-brand-600 text-white shadow-sm">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" className="size-[18px]" aria-hidden>
              <path d="M9 3h6M10 3v6.2L4.6 18a2 2 0 0 0 1.7 3h11.4a2 2 0 0 0 1.7-3L14 9.2V3" />
              <path d="M7.4 15h9.2" />
            </svg>
          </span>
          <div className="leading-tight">
            <div className="text-[0.9375rem] font-semibold text-slate-900">{BRAND.short_name}</div>
            <div className="text-[0.6875rem] tracking-wide text-slate-500">实验室专用端 · 常驻设备</div>
          </div>

          <div className="ml-auto flex flex-wrap items-center gap-2">
            {loc && (
              <>
                <span className="chip border-ink-600 bg-white text-slate-700" title="这台设备登记的物理位置">
                  <span className="text-slate-500">设备位置</span>
                  <span className="font-medium">{loc.lab_name}</span>
                  <span className="num font-mono text-brand-600">{loc.seat_label}</span>
                </span>
                <Button variant="ghost" size="sm" onClick={() => setEditing(true)}>
                  修改位置
                </Button>
              </>
            )}
            {user && (
              <>
                <Badge tone={user.role === 'admin' ? 'warn' : 'info'}>
                  {user.display_name} · {ROLE_LABEL[user.role]}
                </Badge>
                <Button variant="ghost" size="sm" onClick={() => void leave()}>
                  退出登录
                </Button>
              </>
            )}
          </div>
        </div>
      </header>

      <main className="mx-auto w-full max-w-[1100px] px-4 py-8 lg:px-8">
        {/* ① 位置没登记，或登记过的座位在新布局里已不存在：重新登记 */}
        {!loc || locationStale ? (
          <section className="mx-auto max-w-2xl space-y-4">
            <div>
              <div className="eyebrow mb-2">第 1 步</div>
              <h1 className="text-[1.5rem] font-semibold tracking-[-0.02em] text-slate-900">
                {loc ? '设备位置需要重新登记' : '登记这台设备的位置'}
              </h1>
              <p className="mt-1.5 text-sm text-slate-500">
                这台设备常驻实验室：从实验室列表里人工选一间，再点选这台设备的座位。
                学生登录后会自动坐到这个座位。
              </p>
            </div>

            {locationStale && (
              <Note tone="warn">
                原来登记的座位「{loc?.seat_label}」在实验室布局里已经不存在或已停用，
                请重新选择这台设备的位置。
              </Note>
            )}
            {labsErr && <ErrorBox message={labsErr} onRetry={() => void loadLabs()} />}

            <div className="card p-5">
              {labsLoading ? (
                <Loading text="正在读取实验室…" />
              ) : (
                <LocationSetup
                  labs={labs}
                  initial={loc}
                  onSave={chooseLocation}
                />
              )}
            </div>
          </section>
        ) : (
          <div className="space-y-4">
            <div>
              <div className="eyebrow mb-2">第 2 步</div>
              <h1 className="text-[1.5rem] font-semibold tracking-[-0.02em] text-slate-900">
                {user?.role === 'student' ? '加入实验课' : user?.role === 'teacher' ? '实验任务' : '登录这台设备'}
              </h1>
              <p className="mt-1.5 text-sm text-slate-500">
                {user?.role === 'teacher' ? (
                  <>用教师账号登录后可以现场翻本班实验任务与预习详情；开课仍在工作台的「实时看板」。</>
                ) : (
                  <>
                    老师开始实验后，用你自己的账号登录这台设备即可加入；这台设备会自动占用座位{' '}
                    <span className="num font-mono text-brand-600">{loc.seat_label}</span>。
                  </>
                )}
              </p>
            </div>

            {err && <ErrorBox message={err} />}
            {liveErr && <ErrorBox message={liveErr} onRetry={() => void refreshLive()} />}

            {loading ? (
              <div className="card p-5">
                <Loading />
              </div>
            ) : !user ? (
              /* ② 未登录：一边登录，一边看看老师开课了没 */
              <div className="grid gap-4 lg:grid-cols-[minmax(0,0.95fr)_minmax(0,1fr)]">
                <form onSubmit={doLogin} className="card space-y-4 p-6">
                  <h2 className="section-title">账号登录</h2>
                  <Field label="用户名" htmlFor="terminal-username">
                    <input
                      id="terminal-username"
                      className="input"
                      autoComplete="username"
                      value={username}
                      onChange={(e) => setUsername(e.target.value)}
                      placeholder="请输入学号 / 用户名"
                      required
                    />
                  </Field>
                  <Field label="密码" htmlFor="terminal-password">
                    <input
                      id="terminal-password"
                      className="input"
                      type="password"
                      autoComplete="current-password"
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      placeholder="请输入密码"
                      required
                    />
                  </Field>
                  {authErr && <ErrorBox message={authErr} />}
                  <Button type="submit" className="w-full" loading={authBusy}>
                    登录
                  </Button>
                  <p className="text-xs leading-relaxed text-slate-500">
                    学生用学号登录即可加入实验；教师也可登录查看实验任务。
                    这是公用设备：离开前请点右上角「退出登录」。
                  </p>
                </form>

                <LiveStatus
                  items={publicLive}
                  upcoming={upcoming}
                  labName={loc.lab_name}
                  onRefresh={() => void refreshLive()}
                  emptyText="老师还没有开始实验课，设备每 8 秒自动检查一次。"
                />
              </div>
            ) : user.role === 'teacher' ? (
              /* ③ 教师登录：现场翻实验任务与预习详情（开课仍在工作台看板） */
              <section className="card space-y-4 p-6">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <h2 className="section-title mb-0">实验任务列表</h2>
                    <p className="mt-1 text-xs text-slate-500">
                      全校共享的实验库。点「预习详情」翻简介、步骤、查验点与红线；
                      要开课请回工作台的「实时看板」。
                    </p>
                  </div>
                  <Button variant="ghost" size="sm" onClick={() => void refreshLive()}>
                    刷新
                  </Button>
                </div>

                {teacherExps.length === 0 ? (
                  <div className="empty-dashed">
                    <span>实验库还没有实验。老师可以在工作台「实验与查验点」里新建。</span>
                  </div>
                ) : (
                  <ul className="space-y-2">
                    {teacherExps.map((e) => (
                      <li key={e.id} className="panel flex flex-wrap items-center gap-3 p-4">
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-[0.9375rem] font-semibold text-slate-900">{e.title}</span>
                            <Badge tone="info">{e.subject || '未分科'}</Badge>
                            {e.grade && <Badge tone="unknown">{e.grade}</Badge>}
                          </div>
                          <div className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-slate-500">
                            <span className="num">{e.checkpoints.length}</span> 个查验点
                            {(e.equipment?.length ?? 0) > 0 && (
                              <>
                                <span>·</span>
                                <span className="num">{e.equipment!.length}</span> 项器材
                              </>
                            )}
                            {e.danger_rules.length > 0 && (
                              <>
                                <span>·</span>
                                <span className="num text-warn-400">{e.danger_rules.length}</span> 条红线
                              </>
                            )}
                            {e.teacher_name && (
                              <>
                                <span>·</span>
                                <span>{e.teacher_name}</span>
                              </>
                            )}
                          </div>
                        </div>
                        <Button variant="ghost" size="sm" onClick={() => setExpDetail(e)}>
                          预习详情
                        </Button>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            ) : user.role === 'admin' ? (
              /* ④ 公用设备上残留了管理员登录态：不允许在这里操作，提示退出 */
              <div className="card space-y-3 p-6">
                <Note tone="warn">
                  当前登录的是「管理员」账号（{user.display_name}）。
                  实验室专用端供学生加入实验、教师查看实验任务，管理员请用工作台登录。
                </Note>
                <div>
                  <Button onClick={() => void leave()}>退出登录</Button>
                </div>
              </div>
            ) : (
              /* ⑤ 学生已登录：列出本班进行中的实验课 */
              <section className="card space-y-4 p-6">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <h2 className="section-title mb-0">进行中的实验课</h2>
                  <div className="flex flex-wrap items-end gap-2">
                    <Field label="课堂口令（老师要求时填写）" htmlFor="terminal-code" className="w-40">
                      <input
                        id="terminal-code"
                        className="input text-center font-mono tracking-[0.2em]"
                        maxLength={6}
                        value={passcode}
                        onChange={(e) => setPasscode(e.target.value.replace(/\D/g, ''))}
                        placeholder="6 位数字"
                      />
                    </Field>
                    <Button variant="ghost" size="sm" onClick={() => void refreshLive()}>
                      刷新
                    </Button>
                  </div>
                </div>

                {classes.length === 0 ? (
                  <div className="empty-dashed">
                    <span>老师还没有开始实验课。设备会自动检查，开始后这里会出现「加入实验」。</span>
                  </div>
                ) : (
                  <ul className="space-y-2">
                    {classes.map((s) => {
                      // 本节课的实验室与设备位置不一致时，座位对不上，先改设备位置
                      const labMismatch = Boolean(s.lab_id && loc.lab_id && s.lab_id !== loc.lab_id)
                      const disabled = labMismatch || (Boolean(s.lab_id) && !seatOk)
                      return (
                        <li key={s.id} className="panel flex flex-wrap items-center gap-3 p-4">
                          <div className="min-w-0 flex-1">
                            <div className="text-[0.9375rem] font-semibold text-slate-900">{s.title}</div>
                            <div className="mt-0.5 text-xs text-slate-500">
                              {s.experiment_title} ·{' '}
                              {s.lab_name ? (
                                <>
                                  实验室 {s.lab_name}
                                  {s.lab_code ? `（${s.lab_code}）` : ''}
                                </>
                              ) : (
                                '本节课未排座位表'
                              )}{' '}
                              · <span className="num">{s.students}</span> 人已加入
                            </div>
                            {labMismatch && (
                              <p className="mt-1.5 text-xs text-warn-400">
                                本节课在「{s.lab_name}」进行，与这台设备的实验室不一致。
                                如果设备被搬动过，请先点右上角「修改位置」。
                              </p>
                            )}
                          </div>
                          <Button
                            size="sm"
                            loading={joining === s.id}
                            disabled={disabled || (joining !== null && joining !== s.id)}
                            onClick={() => void join(s)}
                          >
                            加入实验
                          </Button>
                        </li>
                      )
                    })}
                  </ul>
                )}
              </section>
            )}
          </div>
        )}
      </main>

      {editing && loc && (
        <Modal open title="修改设备位置" onClose={() => setEditing(false)} width="max-w-2xl">
          <LocationSetup
            labs={labs}
            initial={loc}
            onSave={chooseLocation}
            onCancel={() => setEditing(false)}
          />
        </Modal>
      )}

      {expDetail && (
        <Modal open title={expDetail.title} onClose={() => setExpDetail(null)} width="max-w-3xl">
          <div className="space-y-4">
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <Badge tone="info">{expDetail.subject || '未分科'}</Badge>
              {expDetail.grade && <Badge tone="unknown">{expDetail.grade}</Badge>}
              <Badge tone="unknown">{expDetail.checkpoints.length} 个查验点</Badge>
              {(expDetail.equipment?.length ?? 0) > 0 && (
                <Badge tone="unknown">{expDetail.equipment!.length} 项器材</Badge>
              )}
              {expDetail.danger_rules.length > 0 && (
                <Badge tone="danger">{expDetail.danger_rules.length} 条红线</Badge>
              )}
              {expDetail.teacher_name && (
                <span className="ml-auto text-slate-500">授课教师 · {expDetail.teacher_name}</span>
              )}
            </div>
            <ExperimentContent exp={expDetail} />
            <div className="flex justify-end border-t border-ink-600 pt-4">
              <Button variant="ghost" onClick={() => setExpDetail(null)}>
                关闭
              </Button>
            </div>
          </div>
        </Modal>
      )}
    </div>
  )
}

/**
 * 登录前的「老师开课了没」+「接下来有什么课」。
 * 只展示课程名、实验、教师与时间，不含口令与学生名单。
 */
function LiveStatus({
  items,
  upcoming,
  labName,
  emptyText,
  onRefresh,
}: {
  items: TerminalLiveSession[]
  upcoming: TerminalBooking[]
  labName: string
  emptyText: string
  onRefresh: () => void
}) {
  return (
    <section className="card space-y-4 p-6">
      <div className="flex items-center justify-between gap-2">
        <h2 className="section-title mb-0">实验课状态</h2>
        <Button variant="ghost" size="sm" onClick={onRefresh}>
          刷新
        </Button>
      </div>
      {items.length === 0 ? (
        <div className="empty-dashed">
          <span>{emptyText}</span>
        </div>
      ) : (
        <>
          <p className="text-xs text-slate-500">已有实验课开始，登录你的账号即可加入。</p>
          <ul className="space-y-2">
            {items.map((s) => (
              <li key={s.id} className="panel p-3.5">
                <div className="text-sm font-medium text-slate-900">{s.title}</div>
                <div className="mt-0.5 text-xs text-slate-500">
                  {s.experiment_title} · {s.teacher_name} 老师
                  {s.lab_name ? ` · ${s.lab_name}` : ''} · <span className="num">{s.students}</span> 人已加入
                </div>
              </li>
            ))}
          </ul>
        </>
      )}

      {/* 预约：学生进门先看这里，知道接下来这间教室排了什么课 */}
      <div className="border-t border-ink-600 pt-3">
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold text-slate-800">即将开始</h3>
          <span className="text-xs text-slate-500">{labName ? `${labName} 的预约` : '全部实验室'}</span>
        </div>
        {upcoming.length === 0 ? (
          <p className="text-xs text-slate-500">近三天没有预约。老师可以在「实时看板 → 预约实验课」里提前排课。</p>
        ) : (
          <ul className="space-y-2">
            {upcoming.map((b) => (
              <li key={b.id} className="panel p-3.5">
                <div className="flex flex-wrap items-baseline gap-2">
                  <span className="num font-mono text-xs text-brand-600">{fmtDateTime(b.scheduled_at)}</span>
                  <span className="text-sm font-medium text-slate-900">{b.experiment_title}</span>
                </div>
                <div className="mt-0.5 text-xs text-slate-500">
                  {b.teacher_name} 老师
                  {b.lab_name ? ` · ${b.lab_name}` : ''}
                  {b.lab_code ? `（${b.lab_code}）` : ''} · 约 <span className="num">{b.duration_min}</span> 分钟
                </div>
                {b.note && <div className="mt-1 text-xs text-slate-600">{b.note}</div>}
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  )
}

/**
 * 设备位置登记：人工选择这台设备所在的实验室，再点选具体座位。
 *
 * 不给设备发识别码、也不建设备账号：装设备的人从启用中的实验室列表里选一间，
 * 再点选这台机器实际所在的座位即可。位置存在本机，学生随后用自己的账号登录，
 * 座位就由这里登记的物理位置决定。
 */
function LocationSetup({
  labs,
  initial,
  onSave,
  onCancel,
}: {
  labs: TerminalLab[]
  initial: DeviceLocation | null
  onSave: (v: DeviceLocation) => void
  onCancel?: () => void
}) {
  const initialLab = initial ? labs.find((l) => l.id === initial.lab_id) ?? null : null
  const [lab, setLab] = useState<TerminalLab | null>(initialLab)
  const [seat, setSeat] = useState(initial?.seat_label ?? '')
  /** 实验室较多时不必滚一长条下拉：关键词 + 学科筛选 */
  const [labKeyword, setLabKeyword] = useState('')
  const [labSubject, setLabSubject] = useState('')

  const labSubjects = useMemo(
    () => [...new Set(labs.flatMap((l) => l.subjects))].sort((a, b) => a.localeCompare(b, 'zh-CN')),
    [labs],
  )
  const visibleLabs = useMemo(
    () =>
      labs.filter(
        (l) =>
          (!labSubject || l.subjects.includes(labSubject)) &&
          matchKeyword(labKeyword, l.name, l.code, l.location, l.subjects.join(' ')),
      ),
    [labs, labSubject, labKeyword],
  )

  const seats = useMemo(() => (lab ? seatList(lab) : []), [lab])
  // 改过行列 / 座位被停用后，存下来的旧座位号可能已经不存在：不能原样保存回去
  const seatValid = seats.some((s) => s.label === seat && !s.disabled)

  const chooseLab = (raw: string) => {
    const id = raw ? Number(raw) : 0
    setLab(labs.find((l) => l.id === id) ?? null)
    setSeat('') // 换实验室后旧座位号没有意义
  }

  /* ① 还没确定实验室：从启用中的实验室里人工选一间 */
  if (!lab) {
    return (
      <div className="space-y-4">
        <div className="grid gap-2 sm:grid-cols-[1fr_auto]">
          <SearchInput
            value={labKeyword}
            onChange={setLabKeyword}
            placeholder="搜索实验室名称 / 房间号 / 位置"
            ariaLabel="搜索实验室"
            className="w-full"
          />
          {labSubjects.length > 0 && (
            <select
              className="input sm:w-36"
              value={labSubject}
              aria-label="按学科筛选实验室"
              onChange={(e) => setLabSubject(e.target.value)}
            >
              <option value="">全部学科</option>
              {labSubjects.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
          )}
        </div>
        <Field label="这台设备在哪间实验室" htmlFor="terminal-lab" hint="只列出启用中的实验室">
          <select id="terminal-lab" className="input" defaultValue="" onChange={(e) => chooseLab(e.target.value)}>
            <option value="">请选择实验室</option>
            {visibleLabs.map((l) => (
              <option key={l.id} value={l.id}>
                {l.name}
                {l.code ? ` · ${l.code}` : ''}
                {l.location ? ` · ${l.location}` : ''}
              </option>
            ))}
          </select>
        </Field>
        {labs.length === 0 ? (
          <Note tone="warn">
            还没有可用的实验室。请老师或管理员先在「实验室与座位表」里创建实验室并排好座位。
          </Note>
        ) : visibleLabs.length === 0 ? (
          <Note tone="warn">没有符合条件的实验室，换个关键词或清除学科筛选再试。</Note>
        ) : (
          <p className="text-xs text-slate-500">
            选好实验室后，下一页点选这台设备实际所在的座位；不需要识别码，也不需要给设备建账号。
          </p>
        )}
      </div>
    )
  }

  /* ② 实验室已确定：选择这台设备的座位 */
  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-ctl bg-brand-500/5 px-3 py-2">
        <div className="text-sm">
          <span className="font-medium text-slate-900">{lab.name}</span>
          <span className="ml-2 text-xs text-slate-500">
            {[lab.code, lab.location].filter(Boolean).join(' · ') || '未填写房间号'}
          </span>
        </div>
        <Button
          variant="ghost"
          size="sm"
          onClick={() => {
            setLab(null)
            setSeat('')
          }}
        >
          换一间实验室
        </Button>
      </div>

      <div>
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
          <span className="label mb-0">这台设备的座位（点座位选择）</span>
          <span className="text-xs text-slate-500">
            可用 <span className="num">{lab.seat_total}</span> 座 · 虚线为不可用座位
          </span>
        </div>
        <SeatMap
          seats={seats}
          cols={lab.cols}
          selectedSeat={seat}
          onSeatClick={(s) => setSeat(s.label)}
          compact
        />
        <p className="mt-2 text-xs text-slate-600">
          {seatValid ? (
            <>
              已选择座位：
              <span className="num rounded-sm bg-brand-500/10 px-1.5 py-px font-mono text-brand-600">
                {seat}
              </span>
            </>
          ) : seat ? (
            <span className="text-warn-400">原座位「{seat}」已不可用，请重新选择</span>
          ) : (
            '还没有选择座位'
          )}
        </p>
      </div>

      <div className="flex flex-wrap items-center justify-end gap-2">
        {onCancel && (
          <Button variant="ghost" onClick={onCancel}>
            取消
          </Button>
        )}
        <Button
          disabled={!seatValid}
          onClick={() => {
            if (!seatValid) return
            onSave({
              lab_id: lab.id,
              lab_name: lab.name,
              lab_code: lab.code || lab.location,
              seat_label: seat,
            })
          }}
        >
          保存设备位置
        </Button>
      </div>
    </div>
  )
}
