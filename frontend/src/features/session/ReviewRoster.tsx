/**
 * 复盘管理名册：谁已生成、谁没有、谁还在生成。
 *
 * 设计取舍：名册以「加入过本课的学生」为准，而不是事件流。
 * 全程没触发任何事件的学生在旧页面上根本不出现，教师没法发现他缺复盘。
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import { RecordReviewModal } from '@/components/RecordReviewModal'
import { SearchInput } from '@/components/SearchInput'
import { Badge, Button, Empty, ErrorBox, Loading, Note, Progress, Stat, fmtDateTime } from '@/components/ui'
import { API_BASE, api, humanize } from '@/lib/api'
import type { ReviewRoster as Roster, ReviewStatus } from '@/lib/types'

const RECORD_TONE: Record<string, string> = {
  draft: 'unknown',
  submitted: 'warn',
  reviewed: 'pass',
  returned: 'fail',
}

const STATUS_TEXT: Record<ReviewStatus, string> = {
  ready: '已生成',
  generating: '生成中',
  missing: '未生成',
}

const STATUS_TONE: Record<ReviewStatus, string> = {
  ready: 'pass',
  generating: 'warn',
  missing: 'unknown',
}

export function ReviewRoster({ sessionId, onOpenReview }: { sessionId: number; onOpenReview: (studentId: number) => void }) {
  const [data, setData] = useState<Roster | null>(null)
  const [status, setStatus] = useState('')
  const [keyword, setKeyword] = useState('')
  const [sort, setSort] = useState('name')
  const [selected, setSelected] = useState<number[]>([])
  const [err, setErr] = useState<string | null>(null)
  const [msg, setMsg] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  /** 正在批阅实验档案的学生 id（null 表示弹窗关闭） */
  const [recordStudent, setRecordStudent] = useState<number | null>(null)

  const query = useMemo(() => {
    const p = new URLSearchParams()
    if (status) p.set('status', status)
    if (keyword.trim()) p.set('q', keyword.trim())
    p.set('sort', sort)
    return `?${p.toString()}`
  }, [status, keyword, sort])

  const load = useCallback(
    async (silent = false) => {
      try {
        const r = await api.get<Roster>(`/api/teacher/sessions/${sessionId}/reviews${query}`)
        setData(r)
        setSelected((cur) => cur.filter((id) => r.items.some((i) => i.student_id === id)))
        setErr(null)
      } catch (e) {
        if (!silent) setErr(humanize(e))
      }
    },
    [sessionId, query],
  )

  useEffect(() => {
    void load()
  }, [load])

  // 有任务在排/在跑时轻量轮询，生成完自动更新状态，教师不用手动刷新
  const generating = data?.summary.generating ?? 0
  useEffect(() => {
    if (!generating) return
    const timer = setInterval(() => void load(true), 5000)
    return () => clearInterval(timer)
  }, [generating, load])

  const items = data?.items ?? []
  const selectableIds = items.map((i) => i.student_id)
  const allSelected = selectableIds.length > 0 && selectableIds.every((id) => selected.includes(id))

  const toggleAll = () => {
    setSelected(allSelected ? [] : selectableIds)
  }

  const toggleOne = (id: number) => {
    setSelected((cur) => (cur.includes(id) ? cur.filter((x) => x !== id) : [...cur, id]))
  }

  const generate = async (studentIds?: number[]) => {
    setBusy(true)
    setMsg(null)
    try {
      const target = studentIds ?? (selected.length ? selected : undefined)
      const r = await api.post<{ queued: number; skipped: number }>(
        `/api/teacher/sessions/${sessionId}/reviews/generate`,
        target ? { student_ids: target } : {},
      )
      setMsg(
        r.queued
          ? `已提交 ${r.queued} 份复盘生成任务${r.skipped ? `，${r.skipped} 份已有复盘已跳过` : ''}`
          : '所选学生都已有复盘，无需重复生成',
      )
      setSelected([])
      await load(true)
    } catch (e) {
      setMsg(humanize(e))
    } finally {
      setBusy(false)
    }
  }

  const regenerate = async (studentId: number) => {
    if (!window.confirm('删除现有复盘并重新生成？重新生成会采纳最新补的教师点评。')) return
    setBusy(true)
    setMsg(null)
    try {
      await api.post(`/api/teacher/reviews/${sessionId}/${studentId}/regenerate`)
      setMsg('已重新排入生成队列')
      await load(true)
    } catch (e) {
      setMsg(humanize(e))
    } finally {
      setBusy(false)
    }
  }

  const remove = async (studentId: number, name: string) => {
    if (!window.confirm(`删除 ${name} 的复盘？教师点评会保留，学生端将显示「未生成」，可以再补生成。`)) return
    setBusy(true)
    setMsg(null)
    try {
      await api.del(`/api/teacher/reviews/${sessionId}/${studentId}`)
      setMsg(`已删除 ${name} 的复盘`)
      await load(true)
    } catch (e) {
      setMsg(humanize(e))
    } finally {
      setBusy(false)
    }
  }

  const removeSelected = async () => {
    if (!selected.length) return
    if (!window.confirm(`删除所选 ${selected.length} 份复盘？教师点评会保留，之后可随时补生成。`)) return
    setBusy(true)
    setMsg(null)
    try {
      const r = await api.post<{ deleted: number; skipped: number }>(
        `/api/teacher/sessions/${sessionId}/reviews/delete`,
        { student_ids: selected },
      )
      setMsg(`已删除 ${r.deleted} 份复盘${r.skipped ? `，${r.skipped} 份本来就没有生成` : ''}`)
      setSelected([])
      await load(true)
    } catch (e) {
      setMsg(humanize(e))
    } finally {
      setBusy(false)
    }
  }

  const exportCsv = async () => {
    setMsg(null)
    try {
      const res = await fetch(`${API_BASE}/api/teacher/sessions/${sessionId}/reviews.csv`, {
        credentials: 'include',
      })
      if (!res.ok) throw new Error('导出失败，请稍后重试')
      const blob = await res.blob()
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `复盘成绩单-实验课${sessionId}.csv`
      a.click()
      // 立刻 revoke 在部分浏览器会掐断下载，延后释放
      setTimeout(() => URL.revokeObjectURL(url), 1000)
      setMsg('成绩单已导出（Excel 可直接打开）')
    } catch (e) {
      setMsg(humanize(e))
    }
  }

  if (err) return <ErrorBox message={err} onRetry={() => void load()} />
  if (!data) return <Loading text="复盘名册加载中…" />

  const { summary } = data

  return (
    <div className="space-y-6">
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
        <Stat
          label="参与学生"
          value={summary.students}
          unit="人"
          hint={`错误 ${summary.fail_total} · 危险 ${summary.danger_total}`}
        />
        <Stat label="复盘已生成" value={`${summary.ready} / ${summary.students}`}>
          <Progress value={summary.ready} total={summary.students || 1} />
        </Stat>
        <Stat
          label="待补齐"
          value={summary.missing}
          unit="人"
          hint={summary.generating ? `${summary.generating} 份正在生成` : '没有排队中的任务'}
          tone={summary.missing ? 'warn' : 'plain'}
        />
        <Stat
          label="平均分"
          value={summary.avg_score === null ? '—' : summary.avg_score}
          hint="仅统计已生成的复盘"
        />
        {/* 实验档案：过程数据记录的提交与批阅情况，与复盘分开统计 */}
        <Stat
          label="实验档案"
          value={`${summary.record_reviewed} / ${summary.students}`}
          unit="已批阅"
          hint={`待批阅 ${summary.record_submitted} · 未建立 ${summary.record_missing}`}
          tone={summary.record_submitted ? 'warn' : 'plain'}
        />
      </div>

      <section className="card">
        <div className="flex flex-wrap items-center gap-2 p-5 pb-3">
          <SearchInput
            value={keyword}
            onChange={setKeyword}
            placeholder="搜索姓名 / 账号"
            ariaLabel="搜索学生"
            className="w-56"
          />
          <select className="input w-auto" value={status} onChange={(e) => setStatus(e.target.value)} aria-label="筛选复盘状态">
            <option value="">全部状态</option>
            <option value="ready">已生成</option>
            <option value="generating">生成中</option>
            <option value="missing">未生成</option>
          </select>
          <select className="input w-auto" value={sort} onChange={(e) => setSort(e.target.value)} aria-label="排序方式">
            <option value="name">按姓名</option>
            <option value="score">得分从高到低</option>
            <option value="score_asc">得分从低到高</option>
            <option value="risk">风险优先</option>
          </select>
          <div className="ml-auto flex flex-wrap gap-2">
            <Button variant="ghost" size="sm" onClick={() => void exportCsv()}>
              导出成绩单
            </Button>
            {selected.length > 0 && (
              <Button variant="ghost" size="sm" className="text-danger-500" disabled={busy} onClick={() => void removeSelected()}>
                删除所选（{selected.length}）
              </Button>
            )}
            <Button size="sm" disabled={busy} onClick={() => void generate()}>
              {selected.length ? `生成所选（${selected.length}）` : '补齐未生成复盘'}
            </Button>
          </div>
        </div>

        {msg && <Note tone="brand" className="mx-5 mb-3">{msg}</Note>}

        {items.length === 0 ? (
          <div className="px-5 pb-5">
            <Empty text={summary.students ? '没有符合筛选条件的学生' : '还没有学生加入本次实验课'} />
          </div>
        ) : (
          <div className="table-wrap">
            <table className="table-base">
              <thead>
                <tr>
                  <th className="w-8">
                    <input type="checkbox" checked={allSelected} onChange={toggleAll} aria-label="全选" />
                  </th>
                  <th>学生</th>
                  <th>复盘</th>
                  <th>得分</th>
                  <th>过程统计</th>
                  <th>实验档案</th>
                  <th>点评</th>
                  <th>生成时间</th>
                  <th className="text-right">操作</th>
                </tr>
              </thead>
              <tbody>
                {items.map((it) => (
                  <tr key={it.student_id}>
                    <td>
                      <input
                        type="checkbox"
                        checked={selected.includes(it.student_id)}
                        onChange={() => toggleOne(it.student_id)}
                        aria-label={`选择 ${it.name}`}
                      />
                    </td>
                    <td>
                      <div className="font-medium">{it.name}</div>
                      <div className="text-xs text-slate-500">
                        {it.username} · {fmtDateTime(it.joined_at)} 加入
                      </div>
                    </td>
                    <td>
                      <Badge tone={STATUS_TONE[it.review_status]}>{STATUS_TEXT[it.review_status]}</Badge>
                    </td>
                    <td className="font-semibold">{it.score ?? '—'}</td>
                    <td className="whitespace-nowrap text-xs text-slate-600">
                      通过 {it.events.pass} · 错误 {it.events.fail} · 存疑 {it.events.warn}
                      {it.events.danger > 0 && <span className="text-danger-500"> · 危险 {it.events.danger}</span>}
                      {it.events.help > 0 && <span className="text-slate-500"> · 求助 {it.events.help}</span>}
                    </td>
                    <td className="whitespace-nowrap">
                      <Badge tone={RECORD_TONE[it.record_status] ?? 'unknown'}>{it.record_status_text}</Badge>
                      {it.record_score !== null && (
                        <span className="ml-1 text-xs font-semibold text-slate-700">{it.record_score} 分</span>
                      )}
                    </td>
                    <td className="text-xs text-slate-600">{it.notes_count || '—'}</td>
                    <td className="whitespace-nowrap text-xs text-slate-500">{fmtDateTime(it.review_at)}</td>
                    <td className="whitespace-nowrap text-right">
                      <Button
                        variant="ghost"
                        size="sm"
                        disabled={it.review_status !== 'ready'}
                        onClick={() => onOpenReview(it.student_id)}
                      >
                        查看
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        className="ml-1"
                        disabled={busy || it.review_status === 'generating'}
                        onClick={() => (it.review_status === 'ready' ? void regenerate(it.student_id) : void generate([it.student_id]))}
                      >
                        {it.review_status === 'ready' ? '重生成' : '生成'}
                      </Button>
                      {it.review_status !== 'missing' && (
                        <Button
                          variant="ghost"
                          size="sm"
                          className="ml-1 text-danger-500"
                          disabled={busy}
                          onClick={() => void remove(it.student_id, it.name)}
                        >
                          删除
                        </Button>
                      )}
                      {/* 实验档案批阅：与复盘独立，学生没交档案时也能点开看看缺在哪 */}
                      <Button variant="ghost" size="sm" className="ml-1" onClick={() => setRecordStudent(it.student_id)}>
                        批阅档案
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {recordStudent !== null && (
        <RecordReviewModal
          sessionId={sessionId}
          studentId={recordStudent}
          onClose={() => setRecordStudent(null)}
          onReviewed={() => void load(true)}
        />
      )}
    </div>
  )
}

