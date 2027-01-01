/**
 * 实验预习推送 / 管理：教师把某个实验推给本班学生，并可随时管理推送名单。
 *
 * 实验库是全校共享池，但学生端「我的实验」只列自己老师的实验。推送后，
 * 被推的实验会出现在学生的预习列表里（带「老师推送」标记与这里的留言），
 * 所以教师可以把同事的好实验直接推荐给自己班，不必先复制一份。
 *
 * 管理能力（本次新增）：
 *  - 打开时拉取本教师在此实验上「已推送」的名单，并默认勾选；
 *  - 勾选/取消勾选后「保存推送名单」= 以当前勾选为最终名单整体替换：
 *      新勾的追加，取消勾的撤销；
 *  - 「取消全部推送」清空本教师在此实验上的所有推送。
 *
 * 推送内容：除留言外还带「上课地点」与「实验课时间」。地点可以从实验室库
 * 下拉里挑（自动填成「名称 · 门牌 · 楼栋」），也可以手填；两者都会进学生的
 * 预习详情与站内通知（通知里同时带上实验名称）。
 *
 * 只能管理自己的学生：后端按 `User.teacher == 登录教师` 过滤，越权 id 逐条跳过。
 *
 * 学生名单可按年级 / 班级筛选。筛选只改变显示，不清空勾选：保存是「以勾选为
 * 最终名单」整体替换，若切换筛选就丢掉暂时看不到的学生，会误撤销已推送的人。
 */
import { useEffect, useMemo, useState } from 'react'
import { FilterBar } from './FilterBar'
import { Button, Field, Modal, Note, Spinner, fmtDateTime } from './ui'
import { api, humanize } from '../lib/api'
import { matchKeyword } from '../lib/search'
import type { Experiment, LabRoom, Paged, StudentRow } from '../lib/types'

interface PushRecord {
  student_id: number
  student_name: string
  note: string
  lab_id: number | null
  lab_name: string
  location: string
  class_time: string
  read: boolean
  pushed_at: string
}

/** 推送时同步出来的实验预约（同一实验室同一时间复用同一条） */
interface SyncBooking {
  id: number
  lab_id: number
  lab_name: string
  scheduled_at: string
  duration_min: number
}

/** 实验室在「地点」下拉里的显示文案：名称 · 门牌 · 楼栋（缺项自动省略） */
function labLabel(lab: LabRoom): string {
  return [lab.name, lab.code, lab.location].filter(Boolean).join(' · ')
}

/** 筛选项只取名单里真实存在的年级 / 班级，字典没维护也能筛 */
function uniqueSorted(values: string[]): string[] {
  return [...new Set(values.filter(Boolean))].sort((a, b) => a.localeCompare(b, 'zh-CN'))
}

/** 一次拉齐本教师全部学生：接口 size 上限 200，分页累加避免大班漏人 */
async function fetchAllStudents(): Promise<StudentRow[]> {
  const size = 200
  const first = await api.get<Paged<StudentRow>>(`/api/teacher/students?page=1&size=${size}`)
  const rest = await Promise.all(
    Array.from({ length: Math.max(0, (first.pages ?? 1) - 1) }, (_, i) =>
      api.get<Paged<StudentRow>>(`/api/teacher/students?page=${i + 2}&size=${size}`),
    ),
  )
  const rows = [first, ...rest].flatMap((r) => r.items ?? [])
  // 多教师组织下同一学生可能属于多个组织，按 id 去重后再进勾选名单
  return [...new Map(rows.map((s) => [s.id, s])).values()].filter((s) => s.active)
}

export function PushPreviewModal({
  exp,
  onClose,
}: {
  exp: Experiment
  onClose: () => void
}) {
  const [students, setStudents] = useState<StudentRow[]>([])
  /** 名单筛选条件：只影响显示，不影响已勾选的最终名单 */
  const [grade, setGrade] = useState('')
  const [className, setClassName] = useState('')
  /** 关键词：按姓名 / 用户名 / 学号搜索名单 */
  const [keyword, setKeyword] = useState('')
  const [pushedIds, setPushedIds] = useState<number[]>([])
  const [picked, setPicked] = useState<number[]>([])
  const [note, setNote] = useState('')
  /** 实验室、上课地点与实验课时间：随推送一起下发给学生 */
  const [labId, setLabId] = useState('')
  const [location, setLocation] = useState('')
  /** datetime-local 的值（YYYY-MM-DDTHH:mm），必须同时包含日期与时间 */
  const [classTime, setClassTime] = useState('')
  /** 旧版手填文本（如「周三 第 3-4 节」）无法回填到选择器，留作提示 */
  const [legacyTime, setLegacyTime] = useState('')
  const [labs, setLabs] = useState<LabRoom[]>([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [clearing, setClearing] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [done, setDone] = useState<string | null>(null)
  /** 推送成功但预约没同步上（时间冲突、时间已过等），单独提示 */
  const [bookingWarn, setBookingWarn] = useState<string | null>(null)

  useEffect(() => {
    let alive = true
    Promise.all([
      fetchAllStudents(),
      api.get<{ items: PushRecord[] }>(`/api/teacher/experiments/${exp.id}/push-previews`),
      // 实验室库取不到不影响推送，只是地点没有下拉候选
      api.get<{ items: LabRoom[] }>('/api/labs').catch(() => ({ items: [] as LabRoom[] })),
    ])
      .then(([studentRows, pr, lr]) => {
        if (!alive) return
        setStudents(studentRows)
        const labList = lr.items ?? []
        setLabs(labList)
        const records = pr.items ?? []
        const ids = records.map((r) => r.student_id)
        const rec = records[0]
        setPushedIds(ids)
        setPicked(ids)
        setNote(rec?.note ?? '')
        // 实验室可能已被删除：不在列表里就不回填，避免保存时带着失效 id
        const savedLab = labList.some((l) => l.id === rec?.lab_id) ? rec?.lab_id : null
        setLabId(savedLab ? String(savedLab) : '')
        setLocation(rec?.location ?? '')
        // 后端存「2026-11-12 14:00」，datetime-local 需要 T 分隔；旧版手填文本只做提示
        const savedTime = (rec?.class_time ?? '').trim()
        const m = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/.exec(savedTime)
        setClassTime(m ? `${m[1]}T${m[2]}` : '')
        setLegacyTime(m ? '' : savedTime)
      })
      .catch((e) => {
        if (alive) setErr(humanize(e))
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
    }
  }, [exp.id])

  /** 下拉候选直接取自学生名单，不依赖「基础数据」里是否维护过字典 */
  const gradeOptions = useMemo(
    () => uniqueSorted(students.map((s) => s.grade ?? '')),
    [students],
  )
  /** 班级候选随年级联动：选了高一，就只列出高一实际有的班级 */
  const classOptions = useMemo(
    () => uniqueSorted(
      students.filter((s) => !grade || s.grade === grade).map((s) => s.class_name ?? ''),
    ),
    [students, grade],
  )
  const visible = useMemo(
    () => students.filter((s) =>
      (!grade || s.grade === grade) &&
      (!className || s.class_name === className) &&
      matchKeyword(keyword, s.display_name, s.username, s.grade, s.class_name)),
    [students, grade, className, keyword],
  )
  const filtered = !!grade || !!className || !!keyword.trim()
  const visiblePicked = visible.filter((s) => picked.includes(s.id)).length
  /** 当前筛选看不见、但仍在最终名单里的学生：保存时不能被误撤销 */
  const hiddenPicked = picked.length - visiblePicked
  const allVisiblePicked = visible.length > 0 && visiblePicked === visible.length
  const countText = useMemo(() => {
    const parts = [picked.length ? `已选 ${picked.length} 人` : '尚未选择学生']
    if (filtered) parts.push(`当前显示 ${visible.length} 人`)
    if (filtered && hiddenPicked > 0) parts.push(`筛选外已选 ${hiddenPicked} 人`)
    if (pushedIds.length) parts.push(`当前已推送 ${pushedIds.length} 人`)
    return parts.join(' · ')
  }, [picked.length, visible.length, filtered, hiddenPicked, pushedIds.length])

  const toggle = (id: number) =>
    setPicked((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]))

  /** 全选 / 取消只作用于当前筛选结果，其它筛选条件下已选的人保持不动 */
  const toggleVisible = () => {
    const ids = visible.map((s) => s.id)
    setPicked((prev) =>
      allVisiblePicked
        ? prev.filter((id) => !ids.includes(id))
        : [...new Set([...prev, ...ids])],
    )
  }

  const save = async () => {
    setBusy(true)
    setErr(null)
    setDone(null)
    setBookingWarn(null)
    try {
      // datetime-local 是本地时间，转成 UTC ISO 交给后端建预约（与预约弹窗一致）
      const at = classTime ? new Date(classTime) : null
      const scheduledAt = at && !Number.isNaN(at.getTime()) ? at.toISOString() : ''
      // 只有同时填了实验室与实验课时间才同步预约，否则保持「只推送」
      const syncBooking = !!(labId && scheduledAt)
      const r = await api.put<{
        pushed: number
        removed: number
        skipped: { student_id: number; reason: string }[]
        booking?: SyncBooking
        booking_error?: string
      }>(
        `/api/teacher/experiments/${exp.id}/push-previews`,
        {
          student_ids: picked,
          note: note.trim(),
          lab_id: labId ? Number(labId) : null,
          location: location.trim(),
          class_time: classTime.trim(),
          sync_booking: syncBooking,
          scheduled_at: syncBooking ? scheduledAt : undefined,
        },
      )
      const skipped = r.skipped?.length ?? 0
      const parts = [`已推送 ${r.pushed} 人`]
      if (r.removed) parts.push(`取消 ${r.removed} 人`)
      if (skipped) parts.push(`${skipped} 个账号被跳过`)
      if (r.booking) {
        parts.push(`已同步预约「${r.booking.lab_name} · ${fmtDateTime(r.booking.scheduled_at)}」`)
      }
      setDone(parts.join('，'))
      setBookingWarn(r.booking_error ?? null)
      setPushedIds(picked)
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setBusy(false)
    }
  }

  const clearAll = async () => {
    if (!window.confirm('确定要取消该实验的全部推送吗？学生预习列表里将不再出现这条推荐。')) return
    setClearing(true)
    setErr(null)
    setDone(null)
    setBookingWarn(null)
    try {
      const r = await api.del<{ removed: number }>(`/api/teacher/experiments/${exp.id}/push-previews`)
      setPicked([])
      setPushedIds([])
      setDone(r.removed ? `已取消全部推送（${r.removed} 人）` : '当前没有可取消的推送')
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setClearing(false)
    }
  }

  return (
    <Modal open title={`推送与管理预习 · ${exp.title}`} onClose={onClose} width="max-w-xl">
      <div className="space-y-4">
        <p className="text-[0.8125rem] leading-relaxed text-slate-500">
          勾选要推送的学生后保存：新勾选的会加入预习列表，取消勾选的会撤销推送。可按年级、班级筛出名单，筛选只改变显示，不会取消已勾选的人。填写实验室与实验课时间后，保存时会同步创建一条实验预约。学生打开后能看到完整的简介、步骤、实验器材、查验点与危险红线，也能看到这里的实验名称、实验室、实验地点与实验课时间。
        </p>

        {(exp.equipment?.length ?? 0) > 0 && (
          <p className="text-xs leading-relaxed text-slate-500">
            实验器材 ·{' '}
            {(exp.equipment ?? []).slice(0, 8).map((x) => x.name).join('、')}
            {(exp.equipment?.length ?? 0) > 8 ? ` 等 ${exp.equipment!.length} 项` : ''}
            <span className="text-slate-400">（学生在预习详情与站内通知里都能看到）</span>
          </p>
        )}


        {err && <Note tone="danger">{err}</Note>}
        {done && <Note tone="ok">{done}</Note>}
        {bookingWarn && <Note tone="warn">推送已保存，但预约未同步：{bookingWarn}</Note>}

        <div className="card overflow-hidden">
          <div className="border-b border-ink-700 px-4 py-2.5">
            <FilterBar
              active={filtered}
              fields={[
                {
                  type: 'search',
                  value: keyword,
                  placeholder: '搜索姓名 / 用户名',
                  onChange: setKeyword,
                },
                {
                  type: 'node',
                  width: 'w-36',
                  active: !!grade,
                  node: (
                    <select
                      aria-label="按年级筛选学生"
                      className="input"
                      value={grade}
                      onChange={(e) => {
                        const next = e.target.value
                        setGrade(next)
                        // 换年级后原来选的班级可能不存在，避免筛出空名单
                        setClassName((cur) =>
                          cur && !students.some((s) =>
                            (!next || s.grade === next) && s.class_name === cur) ? '' : cur,
                        )
                      }}
                    >
                      <option value="">全部年级</option>
                      {gradeOptions.map((g) => <option key={g} value={g}>{g}</option>)}
                    </select>
                  ),
                },
                {
                  type: 'node',
                  width: 'w-36',
                  active: !!className,
                  node: (
                    <select
                      aria-label="按班级筛选学生"
                      className="input"
                      value={className}
                      onChange={(e) => setClassName(e.target.value)}
                    >
                      <option value="">全部班级</option>
                      {classOptions.map((c) => <option key={c} value={c}>{c}</option>)}
                    </select>
                  ),
                },
              ]}
              onClear={() => { setGrade(''); setClassName(''); setKeyword('') }}
            />
          </div>
          <div className="flex items-center justify-between gap-2 border-b border-ink-700 px-4 py-2.5">
            <span className="text-xs text-slate-500">{countText}</span>
            <div className="flex shrink-0 items-center gap-3">
              {filtered && hiddenPicked > 0 && (
                <button
                  type="button"
                  className="text-xs font-medium text-slate-500 hover:underline"
                  onClick={() => setPicked([])}
                >
                  清空全部选择
                </button>
              )}
              {visible.length > 0 && (
                <button
                  type="button"
                  className="text-xs font-medium text-brand-500 hover:underline"
                  onClick={toggleVisible}
                >
                  {allVisiblePicked
                    ? (filtered ? '取消当前显示' : '清空选择')
                    : (filtered ? '全选当前显示' : '全选')}
                </button>
              )}
            </div>
          </div>
          <div className="max-h-64 overflow-y-auto p-1.5">
            {loading ? (
              <div className="flex items-center justify-center gap-2 py-8 text-xs text-slate-500">
                <Spinner className="size-3.5" />
                正在加载学生…
              </div>
            ) : students.length === 0 ? (
              <p className="px-3 py-8 text-center text-xs text-slate-500">
                还没有学生账号，先在「学生管理」里添加学生。
              </p>
            ) : visible.length === 0 ? (
              <p className="px-3 py-8 text-center text-xs text-slate-500">
                没有符合搜索或年级 / 班级条件的学生，试试「清除筛选」。
              </p>
            ) : (
              visible.map((s) => {
                const on = picked.includes(s.id)
                const already = pushedIds.includes(s.id)
                return (
                  <label
                    key={s.id}
                    className={`flex cursor-pointer items-center gap-2.5 px-4 py-2.5 text-sm transition-colors ${
                      on ? 'bg-brand-500/[0.07] text-slate-900' : 'text-slate-700 hover:bg-ink-800'
                    }`}
                  >
                    <input type="checkbox" checked={on} onChange={() => toggle(s.id)} />
                    <span className="min-w-0 flex-1 truncate">{s.display_name || s.username}</span>
                    {already && (
                      <span className="chip shrink-0 bg-ok-400/15 text-ok-400">
                        已推送
                      </span>
                    )}
                    <span className="shrink-0 text-xs text-slate-500">
                      {[s.grade, s.class_name].filter(Boolean).join(' · ') || s.username}
                    </span>
                  </label>
                )
              })
            )}
          </div>
        </div>

        <div className="grid gap-4 sm:grid-cols-3">
          <Field label="实验室" htmlFor="push-lab" hint="从实验室库选择">
            <select
              id="push-lab"
              className="input"
              value={labId}
              onChange={(e) => {
                const next = e.target.value
                setLabId(next)
                const lab = labs.find((l) => String(l.id) === next)
                if (lab) {
                  // 选实验室后自动带出地点（楼栋 + 门牌），教师仍可手改
                  setLocation([lab.location, lab.code].filter(Boolean).join(' ') || lab.name)
                }
              }}
            >
              <option value="">不指定实验室</option>
              {labs.map((lab) => (
                <option key={lab.id} value={lab.id}>
                  {labLabel(lab)}
                  {lab.active ? '' : '（已停用）'}
                </option>
              ))}
            </select>
          </Field>

          <Field label="实验地点" htmlFor="push-location" hint="选实验室后自动带出，可改">
            <input
              id="push-location"
              className="input"
              maxLength={128}
              placeholder="例如：实验楼3层 302"
              value={location}
              onChange={(e) => setLocation(e.target.value)}
            />
          </Field>

          <Field
            label="实验课时间"
            htmlFor="push-time"
            hint={legacyTime ? `原填写「${legacyTime}」，请重新选择日期与时间` : '包含日期和时间'}
          >
            <input
              id="push-time"
              type="datetime-local"
              className="input"
              value={classTime}
              onChange={(e) => setClassTime(e.target.value)}
            />
          </Field>
        </div>

        {labId && classTime && (
          <p className="text-xs text-slate-500">
            保存推送时会同步预约该实验室与时间（默认 45 分钟）；同一实验室同一时间不会重复创建。
          </p>
        )}

        <Field label="推送留言（可选）" htmlFor="push-note" hint="例如：上课前重点看第 2、3 个查验点">
          <textarea
            id="push-note"
            className="input h-20 resize-none"
            maxLength={200}
            placeholder="想提醒学生注意什么"
            value={note}
            onChange={(e) => setNote(e.target.value)}
          />
        </Field>

        <div className="flex flex-wrap items-center justify-between gap-2">
          <Button
            variant="danger"
            disabled={pushedIds.length === 0 || busy || clearing}
            loading={clearing}
            onClick={clearAll}
          >
            {clearing ? null : '取消全部推送'}
          </Button>
          <div className="flex items-center gap-2">
            <Button variant="ghost" onClick={onClose}>
              关闭
            </Button>
            <Button disabled={busy || clearing} loading={busy} onClick={save}>
              {busy ? null : `保存推送名单${picked.length ? `（${picked.length} 人）` : ''}`}
            </Button>
          </div>
        </div>
      </div>
    </Modal>
  )
}
