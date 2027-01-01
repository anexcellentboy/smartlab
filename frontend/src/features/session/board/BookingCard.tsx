/**
 * 教师预约实验课：提前定下「什么时候、在哪间实验室、上哪个实验」。
 *
 * 为什么要预约：实验室专用端常驻在实验室里，学生进门就能看到这间教室接下来的
 * 安排，不必等老师开课才发现走错教室。预约**不会**开课、也不占座位 —— 真正上课
 * 仍是在看板上点「发布实验课」，后端会顺手把匹配的预约标记成已完成。
 *
 * 预约时顺手推送实验预习（默认勾选）：学生端预习列表需要「实验 + 实验室 + 上课
 * 时间」，这三样预约里正好都有；不在这里推，教师往往就不推了。已经建好的预约如果
 * 漏推，卡片上会标出「未推送预习」并给一个补推按钮 —— 这是给教师的提醒。
 *
 * 时间以本地时区填写，提交前转成 ISO（UTC），与服务端其它时间字段保持一致。
 */
import { useCallback, useEffect, useState } from 'react'
import { SearchInput } from '@/components/SearchInput'
import { Badge, Button, ErrorBox, Field, Modal, Note, fmtDateTime } from '@/components/ui'
import { api, humanize } from '@/lib/api'
import { matchKeyword } from '@/lib/search'
import type { BookingPreviewResult, Experiment, LabBooking, LabRoom } from '@/lib/types'

const DURATIONS = [45, 90, 120]

/** 预习推送结果 → 一句就地提示（预约成功但没推出去时尤其要说清原因） */
function previewNotice(p?: BookingPreviewResult): { tone: 'ok' | 'warn'; text: string } | null {
  if (!p) return null
  if (p.error) return { tone: 'warn', text: `预习未推送：${p.error}` }
  if (p.pushed > 0) return { tone: 'ok', text: `已把实验预习推送给 ${p.pushed} 名学生` }
  return null
}

/** 今天（本地时区）的 YYYY-MM-DD，作为日期输入框默认值 */
function today(): string {
  const d = new Date()
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

export function BookingCard({
  experiments,
  labs,
}: {
  experiments: Experiment[]
  labs: LabRoom[]
}) {
  const [items, setItems] = useState<LabBooking[]>([])
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState<string | null>(null)
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [experimentId, setExperimentId] = useState('')
  const [labId, setLabId] = useState('')
  /** 预约弹窗里的搜索：实验库与实验室库都可能很长 */
  const [expKeyword, setExpKeyword] = useState('')
  const [labKeyword, setLabKeyword] = useState('')
  const [date, setDate] = useState(today())
  const [time, setTime] = useState('')
  const [duration, setDuration] = useState('45')
  const [note, setNote] = useState('')
  /** 预约时顺手推送实验预习：默认打开，取消勾选才需要教师自己去实验库推 */
  const [pushPreview, setPushPreview] = useState(true)
  /** 创建/补推后的就地反馈（例如本班还没有学生，预习没推成功） */
  const [notice, setNotice] = useState<{ tone: 'ok' | 'warn'; text: string } | null>(null)
  const [pushBusy, setPushBusy] = useState<number | null>(null)

  const load = useCallback(async () => {
    try {
      const r = await api.get<{ items: LabBooking[] }>('/api/teacher/bookings')
      setItems(r.items ?? [])
      setErr(null)
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const reset = () => {
    setExperimentId('')
    setLabId('')
    setDate(today())
    setTime('')
    setDuration('45')
    setNote('')
    setPushPreview(true)
  }

  const create = async () => {
    setBusy(true)
    try {
      // input 给的是本地时间；toISOString() 转成 UTC，后端按 UTC 存储
      const at = new Date(`${date}T${time}`)
      const r = await api.post<{ booking: LabBooking; preview?: BookingPreviewResult }>(
        '/api/teacher/bookings',
        {
          experiment_id: Number(experimentId),
          lab_id: Number(labId),
          scheduled_at: at.toISOString(),
          duration_min: Number(duration),
          note,
          // 不传 student_ids = 推给本班全体学生
          push_preview: pushPreview,
        },
      )
      setOpen(false)
      reset()
      setNotice(previewNotice(r.preview))
      await load()
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setBusy(false)
    }
  }

  /** 补推预习：卡片上「未推送预习」的一键处理 */
  const push = async (b: LabBooking) => {
    setPushBusy(b.id)
    try {
      const r = await api.post<{ booking: LabBooking; preview?: BookingPreviewResult }>(
        `/api/teacher/bookings/${b.id}/push-preview`,
        {},
      )
      setNotice(previewNotice(r.preview))
      await load()
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setPushBusy(null)
    }
  }

  const cancel = async (b: LabBooking) => {
    if (!window.confirm(`取消「${b.experiment_title}」在 ${fmtDateTime(b.scheduled_at)} 的预约？`)) return
    try {
      await api.del(`/api/teacher/bookings/${b.id}`)
      await load()
    } catch (e) {
      setErr(humanize(e))
    }
  }

  /** 搜索只过滤候选，已选中的一项始终保留，否则下拉会显示成空 */
  const visibleExperiments = experiments.filter(
    (x) =>
      String(x.id) === experimentId ||
      matchKeyword(expKeyword, x.title, x.subject, x.grade, x.teacher_name),
  )
  const visibleLabs = labs.filter(
    (l) =>
      String(l.id) === labId ||
      matchKeyword(labKeyword, l.name, l.code, l.location, l.subjects.join(' ')),
  )

  return (
    <section className="card p-5">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="section-title">预约实验课</h2>
          <p className="mt-1 text-xs text-slate-500">
            预约会显示在对应实验室的专用端，学生进门就能看到接下来的实验安排；到点仍在这里点「发布实验课」开课。
            新增预约时默认把实验预习一起推给学生（含实验室与上课时间）。
          </p>
        </div>
        <Button variant="ghost" size="sm" onClick={() => setOpen(true)}>
          新增预约
        </Button>
      </div>

      {err && <ErrorBox message={err} />}
      {notice && <Note tone={notice.tone} className="mb-2">{notice.text}</Note>}

      {/* 「提醒教师」：还有预约没推预习时，学生端预习列表里看不到这些实验 */}
      {items.some((b) => !b.preview_count) && (
        <Note tone="warn" className="mb-2">
          有 {items.filter((b) => !b.preview_count).length} 个预约还没推送实验预习，
          学生端预习列表里看不到这些实验，可点对应行的「推送预习」补上。
        </Note>
      )}

      {loading ? (
        <p className="py-2 text-xs text-slate-500">加载中…</p>
      ) : items.length === 0 ? (
        <p className="py-2 text-xs text-slate-500">还没有预约。提前排好课，专用端会替你通知学生。</p>
      ) : (
        <ul className="divide-y divide-ink-600">
          {items.map((b) => (
            <li key={b.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <span className="font-mono text-xs text-slate-500">{fmtDateTime(b.scheduled_at)}</span>
                  <span className="font-medium">{b.experiment_title}</span>
                  <Badge tone="info">{b.lab_name}</Badge>
                  {b.lab_code && <span className="text-xs text-slate-500">{b.lab_code}</span>}
                  {b.preview_count ? (
                    <span className="text-xs text-slate-500">已推送预习 {b.preview_count} 人</span>
                  ) : (
                    <Badge tone="warn">未推送预习</Badge>
                  )}
                </div>
                {b.note && <div className="mt-0.5 text-xs text-slate-500">{b.note}</div>}
              </div>
              <div className="flex items-center gap-1">
                {!b.preview_count && (
                  <Button
                    variant="ghost"
                    size="sm"
                    loading={pushBusy === b.id}
                    disabled={pushBusy !== null && pushBusy !== b.id}
                    onClick={() => void push(b)}
                  >
                    推送预习
                  </Button>
                )}
                <Button variant="ghost" size="sm" onClick={() => void cancel(b)}>
                  取消
                </Button>
              </div>
            </li>
          ))}
        </ul>
      )}

      <Modal open={open} title="新增实验课预约" onClose={() => setOpen(false)}>
        <div className="space-y-3">
          <Field label="实验" htmlFor="bk-exp">
            <div className="space-y-2">
              <SearchInput
                value={expKeyword}
                onChange={setExpKeyword}
                placeholder="搜索实验名称 / 科目 / 年级"
                className="w-full"
              />
              <select
                id="bk-exp"
                className="input"
                value={experimentId}
                onChange={(e) => setExperimentId(e.target.value)}
              >
                <option value="">请选择实验</option>
                {visibleExperiments.map((x) => (
                  <option key={x.id} value={String(x.id)}>
                    {x.title}
                    {x.subject ? `（${x.subject}）` : ''}
                  </option>
                ))}
              </select>
              {visibleExperiments.length === 0 && (
                <p className="text-xs text-slate-500">没有匹配的实验，清除搜索可看全部。</p>
              )}
            </div>
          </Field>
          <Field label="实验室" htmlFor="bk-lab">
            <div className="space-y-2">
              <SearchInput
                value={labKeyword}
                onChange={setLabKeyword}
                placeholder="搜索实验室名称 / 房间号 / 科目"
                className="w-full"
              />
              <select id="bk-lab" className="input" value={labId} onChange={(e) => setLabId(e.target.value)}>
                <option value="">请选择实验室</option>
                {visibleLabs.map((l) => (
                  <option key={l.id} value={String(l.id)}>
                    {l.name}
                    {l.location ? `（${l.location}）` : ''}
                  </option>
                ))}
              </select>
              {visibleLabs.length === 0 && (
                <p className="text-xs text-slate-500">没有匹配的实验室，清除搜索可看全部。</p>
              )}
            </div>
          </Field>
          <div className="grid grid-cols-2 gap-3">
            <Field label="日期" htmlFor="bk-date">
              <input
                id="bk-date"
                className="input"
                type="date"
                value={date}
                onChange={(e) => setDate(e.target.value)}
              />
            </Field>
            <Field label="开始时间" htmlFor="bk-time">
              <input
                id="bk-time"
                className="input"
                type="time"
                value={time}
                onChange={(e) => setTime(e.target.value)}
              />
            </Field>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <Field label="时长" htmlFor="bk-dur">
              <select
                id="bk-dur"
                className="input"
                value={duration}
                onChange={(e) => setDuration(e.target.value)}
              >
                {DURATIONS.map((m) => (
                  <option key={m} value={String(m)}>
                    {m} 分钟
                  </option>
                ))}
              </select>
            </Field>
            <Field label="给专用端的提示（可选）" htmlFor="bk-note">
              <input
                id="bk-note"
                className="input"
                maxLength={200}
                placeholder="如：带计算器、先到先坐"
                value={note}
                onChange={(e) => setNote(e.target.value)}
              />
            </Field>
          </div>
          <label className="flex items-start gap-2 text-sm text-slate-700">
            <input
              type="checkbox"
              className="mt-0.5"
              checked={pushPreview}
              onChange={(e) => setPushPreview(e.target.checked)}
            />
            <span>
              同时推送实验预习给本班学生
              <span className="block text-xs text-slate-500">
                预习列表里会带上课时间与实验室，学生能提前准备；本班还没有学生时只提示、不影响预约。
              </span>
            </span>
          </label>
          <Note tone="info">
            同一间实验室同一时段只能有一节课；与已有预约冲突时会提示换时间或换实验室。
          </Note>
          <Button
            className="w-full"
            loading={busy}
            disabled={!experimentId || !labId || !date || !time}
            onClick={() => void create()}
          >
            创建预约
          </Button>
        </div>
      </Modal>
    </section>
  )
}
