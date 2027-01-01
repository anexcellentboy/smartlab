/**
 * 教室专用端（班级大屏）。
 *
 * 常驻教室讲台：先选本班班级，然后一直显示「本班当前的实验任务 + 预习详情」，
 * 让学生进教室就知道这节课做什么、要提前准备什么。
 *
 * 和实验室专用端一样，它不进 AppShell、不需要账号：
 *   - 班级选择存在本机 localStorage，一台教室机只服务一个班；
 *   - 数据来自登录前可用的 /api/classroom/*（只下发本班任务与推送留言，
 *     不含学生名单、判定结果与课堂口令）；
 *   - 每 15 秒刷新一次，老师刚推送的预习会自动出现在大屏上。
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { ExperimentContent } from '@/components/ExperimentContent'
import { SearchInput } from '@/components/SearchInput'
import { Badge, Button, Empty, ErrorBox, Loading, Note, fmtDateTime } from '@/components/ui'
import { api, humanize } from '@/lib/api'
import { BRAND } from '@/lib/brand'
import { matchKeyword } from '@/lib/search'
import type { ClassroomBoard, ClassroomClass, ClassroomClasses, ClassroomTask } from '@/lib/types'

const GRADE_KEY = 'lab.classroom.grade'
const CLASS_KEY = 'lab.classroom.class'
/** 没有实时推送：靠轮询感知「老师刚推送的预习 / 刚开的课」 */
const POLL_MS = 15000
/** 「全部年级」的占位值：空串本身就表示不按年级筛选 */
const ALL_GRADES = ''

function loadStored(key: string): string {
  try {
    return window.localStorage.getItem(key) ?? ''
  } catch {
    // 隐私模式下 storage 不可用：每次进来重新选年级/班级
    return ''
  }
}

function saveStored(key: string, value: string) {
  try {
    if (value) window.localStorage.setItem(key, value)
    else window.localStorage.removeItem(key)
  } catch {
    // storage 不可用时仅本次会话有效，不阻断使用
  }
}

export default function Classroom() {
  const [classes, setClasses] = useState<ClassroomClass[]>([])
  const [grades, setGrades] = useState<string[]>([])
  const [classesLoading, setClassesLoading] = useState(true)
  const [classesErr, setClassesErr] = useState<string | null>(null)
  const [classKeyword, setClassKeyword] = useState('')

  /** 大屏服务的年级与班级；年级为空串表示该班的所有年级 */
  const [grade, setGrade] = useState<string>(() => loadStored(GRADE_KEY))
  const [className, setClassName] = useState<string>(() => loadStored(CLASS_KEY))
  const [board, setBoard] = useState<ClassroomBoard | null>(null)
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [selectedId, setSelectedId] = useState<number | null>(null)

  const loadClasses = useCallback(async () => {
    try {
      const r = await api.get<ClassroomClasses>('/api/classroom/classes')
      setClasses(r.items)
      setGrades(r.grades ?? [])
      // 字典里改过年级名：存下来的年级已经不存在时退回「全部年级」，别让大屏卡在空列表
      setGrade((g) => (g && !(r.grades ?? []).includes(g) ? ALL_GRADES : g))
      setClassesErr(null)
    } catch (e) {
      setClassesErr(humanize(e))
    } finally {
      setClassesLoading(false)
    }
  }, [])

  const loadBoard = useCallback(async () => {
    if (!className) return
    setLoading(true)
    try {
      const q = new URLSearchParams({ class_name: className })
      if (grade) q.set('grade', grade)
      const r = await api.get<ClassroomBoard>(`/api/classroom/tasks?${q.toString()}`)
      setBoard(r)
      setErr(null)
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setLoading(false)
    }
  }, [className, grade])

  useEffect(() => {
    void loadClasses()
  }, [loadClasses])

  useEffect(() => {
    if (!className) {
      setBoard(null)
      return
    }
    void loadBoard()
    const t = window.setInterval(() => void loadBoard(), POLL_MS)
    return () => window.clearInterval(t)
  }, [className, grade, loadBoard])

  const tasks: ClassroomTask[] = board?.items ?? []
  /** 选中项在新一轮轮询里可能被老师撤回：退回第一条，避免详情区空白 */
  const selected = useMemo(
    () => tasks.find((t) => t.experiment.id === selectedId) ?? tasks[0] ?? null,
    [tasks, selectedId],
  )
  /** 选了年级就只看该年级的班；不选年级时列出全部（含字典里还没分年级的班） */
  const visibleClasses = classes.filter(
    (c) => (!grade || c.grade === grade) && matchKeyword(classKeyword, c.name, c.grade),
  )

  const chooseClass = (g: string, name: string) => {
    saveStored(GRADE_KEY, g)
    saveStored(CLASS_KEY, name)
    setGrade(g)
    setClassName(name)
    setBoard(null)
    setSelectedId(null)
    setErr(null)
  }

  const switchClass = () => {
    saveStored(CLASS_KEY, '')
    setClassName('')
    setBoard(null)
    setSelectedId(null)
  }

  return (
    <div className="min-h-full bg-ink-950">
      <header className="border-b border-ink-600 bg-white/85 glass-strong">
        <div className="mx-auto flex w-full max-w-[1400px] flex-wrap items-center gap-3 px-4 py-3.5 lg:px-8">
          <span className="grid size-9 shrink-0 place-items-center overflow-hidden rounded-ctl bg-gradient-to-br from-brand-400 to-brand-600 text-white shadow-sm">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" className="size-[18px]" aria-hidden>
              <path d="M3 4h18v11H3z" />
              <path d="M12 15v5M8 20h8" />
            </svg>
          </span>
          <div className="leading-tight">
            <div className="text-[0.9375rem] font-semibold text-slate-900">{BRAND.short_name}</div>
            <div className="text-[0.6875rem] tracking-wide text-slate-500">教室专用端 · 班级大屏</div>
          </div>

          <div className="ml-auto flex flex-wrap items-center gap-2">
            {className && (
              <>
                <span className="chip border-ink-600 bg-white text-slate-700" title="这台设备当前服务的年级与班级">
                  <span className="text-slate-500">当前</span>
                  <span className="font-medium">{grade || '全部年级'}</span>
                  <span className="font-medium">{className || '未选择'}</span>
                  <span className="num font-mono text-brand-600">{board?.students ?? 0} 人</span>
                </span>
                <Button variant="ghost" size="sm" onClick={switchClass}>
                  换班级
                </Button>
                <Button variant="ghost" size="sm" onClick={() => void loadBoard()}>
                  刷新
                </Button>
              </>
            )}
            <Link to="/login" className="text-xs text-slate-500 hover:underline">
              返回登录
            </Link>
          </div>
        </div>
      </header>

      <main className="mx-auto w-full max-w-[1400px] px-4 py-8 lg:px-8">
        {!className ? (
          /* ① 还没有选定班级：这台大屏服务哪个班 */
          <section className="mx-auto max-w-3xl space-y-4">
            <div>
              <div className="eyebrow mb-2">第 1 步</div>
              <h1 className="text-[1.5rem] font-semibold tracking-[-0.02em] text-slate-900">选择本班年级与班级</h1>
              <p className="mt-1.5 text-sm text-slate-500">
                这台设备常驻教室：先选年级，再选这个年级的班级，大屏会一直显示本班的实验任务与预习要求。
                年级与班级来自账号资料与「基础数据」字典，选错随时可以换。
              </p>
            </div>

            {classesErr && <ErrorBox message={classesErr} onRetry={() => void loadClasses()} />}

            <div className="card space-y-4 p-5">
              {classesLoading ? (
                <Loading text="正在读取班级…" />
              ) : classes.length === 0 ? (
                <Empty text="还没有可选的班级：请老师先在「学生管理」或「基础数据」里填好年级与班级。" />
              ) : (
                <>
                  {/* 年级：只有一个年级时也照常显示，避免大屏上的班级含义不清 */}
                  <div className="space-y-2">
                    <div className="label mb-0">年级</div>
                    <div className="seg flex-wrap">
                      <button
                        type="button"
                        className="seg-item"
                        data-active={grade === ALL_GRADES}
                        onClick={() => setGrade(ALL_GRADES)}
                      >
                        全部年级
                      </button>
                      {grades.map((g) => (
                        <button
                          key={g}
                          type="button"
                          className="seg-item"
                          data-active={grade === g}
                          onClick={() => setGrade(g)}
                        >
                          {g}
                        </button>
                      ))}
                    </div>
                  </div>

                  <SearchInput
                    value={classKeyword}
                    onChange={setClassKeyword}
                    placeholder="搜索班级（如 高一（3）班）"
                    ariaLabel="搜索班级"
                    className="w-full"
                  />
                  <ul className="grid gap-2 sm:grid-cols-2">
                    {visibleClasses.map((c) => (
                      <li key={`${c.grade}-${c.name}`}>
                        <button
                          type="button"
                          onClick={() => chooseClass(c.grade, c.name)}
                          className="panel card-hover flex w-full items-center justify-between gap-3 p-3.5 text-left"
                        >
                          <span className="min-w-0">
                            <span className="block truncate text-sm font-medium text-slate-900">
                              {c.grade && <span className="mr-1.5 text-xs font-normal text-slate-500">{c.grade}</span>}
                              {c.name}
                            </span>
                            <span className="num mt-0.5 block text-xs text-slate-500">{c.students} 名学生</span>
                          </span>
                          <span className="text-xs text-brand-500">选择 →</span>
                        </button>
                      </li>
                    ))}
                  </ul>
                  {visibleClasses.length === 0 && (
                    <p className="text-sm text-slate-500">
                      {grade ? `「${grade}」下还没有班级：换个年级，或先在「基础数据」里补班级。` : '没有匹配的班级。'}
                    </p>
                  )}
                </>
              )}
            </div>
          </section>
        ) : (
          /* ② 已选班级：本班实验任务（左）+ 预习详情（右） */
          <div className="space-y-4">
            <div className="flex flex-wrap items-end justify-between gap-2">
              <div>
                <h1 className="text-[1.5rem] font-semibold tracking-[-0.02em] text-slate-900">
                  {grade ? `${grade} · ` : ''}
                  {className} · 实验任务
                </h1>
                <p className="mt-1 text-sm text-slate-500">
                  点左侧任务查看完整预习要求（实验简介、步骤、查验点与危险红线）。
                </p>
              </div>
              {board && board.live.length > 0 && (
                <Badge tone="pass">
                  {board.live.length} 节课正在进行
                </Badge>
              )}
            </div>

            {err && <ErrorBox message={err} onRetry={() => void loadBoard()} />}

            {board && board.live.length > 0 && (
              <section className="card space-y-2 p-4">
                <h2 className="section-title mb-0">正在进行</h2>
                <ul className="space-y-1.5">
                  {board.live.map((s) => (
                    <li key={s.id} className="panel flex flex-wrap items-baseline gap-x-3 gap-y-1 p-3">
                      <span className="text-sm font-medium text-slate-900">{s.title}</span>
                      <span className="text-xs text-slate-500">
                        {s.experiment_title}
                        {s.lab_name ? ` · ${s.lab_name}` : ''} · <span className="num">{s.students}</span> 人已加入
                      </span>
                    </li>
                  ))}
                </ul>
              </section>
            )}

            {loading && !board ? (
              <div className="card p-6">
                <Loading text="正在读取本班实验任务…" />
              </div>
            ) : tasks.length === 0 ? (
              <div className="card p-6">
                <Empty text="本班暂时没有实验任务：老师创建实验或推送预习后，这里会自动出现。" />
              </div>
            ) : (
              <div className="grid gap-4 lg:grid-cols-[minmax(0,24rem)_minmax(0,1fr)]">
                <ul className="space-y-2">
                  {tasks.map((t) => {
                    const exp = t.experiment
                    const active = selected?.experiment.id === exp.id
                    return (
                      <li key={exp.id}>
                        <button
                          type="button"
                          onClick={() => setSelectedId(exp.id)}
                          className={`panel card-hover w-full space-y-2 p-4 text-left ${
                            active ? 'ring-2 ring-brand-500' : ''
                          }`}
                        >
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-[0.9375rem] font-semibold text-slate-900">{exp.title}</span>
                            {t.live_session && <Badge tone="pass">进行中</Badge>}
                            {!t.preview && <Badge tone="unknown">未推送预习</Badge>}
                          </div>
                          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-slate-500">
                            <span>{exp.subject || '未分科'}</span>
                            {exp.grade && <span>· {exp.grade}</span>}
                            <span className="num">· {exp.checkpoints.length} 个查验点</span>
                            {(exp.equipment?.length ?? 0) > 0 && (
                              <span className="num">· {exp.equipment!.length} 项器材</span>
                            )}
                            {exp.danger_rules.length > 0 && (
                              <span className="num text-warn-400">· {exp.danger_rules.length} 条红线</span>
                            )}
                          </div>
                          {t.preview && (
                            <div className="text-xs text-slate-500">
                              {t.preview.teacher_name} 老师推送 · {fmtDateTime(t.preview.pushed_at)}
                              {t.preview.class_time ? ` · 上课时间 ${t.preview.class_time}` : ''}
                            </div>
                          )}
                        </button>
                      </li>
                    )
                  })}
                </ul>

                <section className="card space-y-5 p-6">
                  {selected ? (
                    <>
                      <div className="flex flex-wrap items-center gap-2">
                        <h2 className="text-[1.125rem] font-semibold tracking-[-0.01em] text-slate-900">
                          {selected.experiment.title}
                        </h2>
                        <Badge tone="info">{selected.experiment.subject || '未分科'}</Badge>
                        {selected.experiment.grade && <Badge tone="unknown">{selected.experiment.grade}</Badge>}
                        {selected.experiment.teacher_name && (
                          <span className="ml-auto text-xs text-slate-500">
                            授课教师 · {selected.experiment.teacher_name}
                          </span>
                        )}
                      </div>

                      {selected.preview && (
                        <Note tone="brand">
                          <div className="flex flex-wrap items-center gap-x-2 text-xs font-medium text-brand-600">
                            <span className="size-1.5 rounded-full bg-brand-500" />
                            {selected.preview.teacher_name} 老师推送的预习
                            <span className="font-normal text-slate-500">
                              <span className="num">{selected.preview.read}</span>/
                              <span className="num">{selected.preview.students}</span> 人已读
                            </span>
                          </div>
                          {selected.preview.note && (
                            <p className="mt-1 text-[0.8125rem] leading-relaxed text-slate-700">
                              {selected.preview.note}
                            </p>
                          )}
                          {(selected.preview.lab_name || selected.preview.location || selected.preview.class_time) && (
                            <div className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1 text-[0.8125rem] text-slate-700">
                              {selected.preview.lab_name && (
                                <span>
                                  <span className="text-slate-500">实验室 · </span>
                                  {selected.preview.lab_name}
                                </span>
                              )}
                              {selected.preview.location && (
                                <span>
                                  <span className="text-slate-500">地点 · </span>
                                  {selected.preview.location}
                                </span>
                              )}
                              {selected.preview.class_time && (
                                <span>
                                  <span className="text-slate-500">实验课时间 · </span>
                                  {selected.preview.class_time}
                                </span>
                              )}
                            </div>
                          )}
                        </Note>
                      )}

                      <ExperimentContent exp={selected.experiment} />
                    </>
                  ) : (
                    <Empty text="从左侧选择一条实验任务查看预习详情。" />
                  )}
                </section>
              </div>
            )}
          </div>
        )}
      </main>
    </div>
  )
}
