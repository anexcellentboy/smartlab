/** 学生历史：历次实验、得分、复盘详情与老师点评。 */
import { useCallback, useEffect, useState } from 'react'
import { Markdown } from '@/components/Markdown'
import { SearchInput } from '@/components/SearchInput'
import { Badge, Button, Empty, ErrorBox, Loading, Modal, Note, PageHeader, SkeletonRows, fmtDateTime } from '@/components/ui'
import { api, humanize } from '@/lib/api'
import { matchKeyword } from '@/lib/search'
import type { ExperimentRecord, Review, SessionInfo } from '@/lib/types'

type HistoryItem = {
  session: SessionInfo
  status: string
  score: number | null
  review_ready: boolean
  joined_at: string
}

export default function StudentHistory() {
  const [items, setItems] = useState<HistoryItem[]>([])
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState<string | null>(null)
  const [open, setOpen] = useState<number | null>(null)
  /** 按实验名搜索历史记录 */
  const [keyword, setKeyword] = useState('')
  /** 复盘生成是异步的：刚下课跳到这里时通常还在「生成中」，自动拉几次省得学生手动刷新 */
  const [tries, setTries] = useState(0)

  const load = useCallback(async (silent = false) => {
    // 轮询用 silent：否则每 3 秒整页闪一次 Loading
    if (!silent) setLoading(true)
    try {
      const r = await api.get<{ items: HistoryItem[] }>('/api/student/history')
      setItems(r.items)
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

  // 有「已结束但复盘还没生成」的记录时，每 3 秒复查一次，最多 6 次（约 18 秒）
  useEffect(() => {
    if (loading || tries >= 6) return
    if (!items.some((it) => it.session.status !== 'live' && !it.review_ready)) return
    const t = window.setTimeout(() => {
      setTries((n) => n + 1)
      void load(true)
    }, 3000)
    return () => window.clearTimeout(t)
  }, [items, loading, tries, load])

  const visibleItems = items.filter((it) =>
    matchKeyword(keyword, it.session.experiment_title, it.session.title),
  )

  if (loading)
    return (
      <div className="space-y-6">
        <PageHeader title="历史与复盘" desc="每次实验结束都会自动生成复盘；老师点评会一并显示" />
        <SkeletonRows rows={5} />
      </div>
    )
  if (err) return <ErrorBox message={err} onRetry={() => void load()} />

  return (
    <div className="space-y-6">
      <PageHeader
        title="历史与复盘"
        desc="每次实验结束都会自动生成复盘；老师点评会一并显示"
        actions={
          items.length > 0 ? (
            <SearchInput
              value={keyword}
              onChange={setKeyword}
              placeholder="搜索实验名称"
              ariaLabel="搜索历史实验"
              className="w-56"
            />
          ) : undefined
        }
      />

      {items.length === 0 ? (
        <Empty text="还没有实验记录" />
      ) : visibleItems.length === 0 ? (
        <Empty
          text={`没有匹配「${keyword.trim()}」的实验记录`}
          action={
            <Button size="sm" variant="ghost" onClick={() => setKeyword('')}>
              清除搜索
            </Button>
          }
        />
      ) : (
        <div className="card">
          <div className="table-wrap">
            <table className="table-base">
              <thead>
                <tr>
                  <th>实验</th>
                  <th>加入时间</th>
                  <th>状态</th>
                  <th>得分</th>
                  <th className="text-right">复盘</th>
                </tr>
              </thead>
              <tbody>
                {visibleItems.map((it) => (
                  <tr key={it.session.id}>
                    <td className="font-medium">{it.session.experiment_title}</td>
                    <td className="num text-xs text-slate-500">{fmtDateTime(it.joined_at)}</td>
                    <td>
                      {it.session.status === 'live' ? (
                        <Badge tone="pass">进行中</Badge>
                      ) : (
                        <Badge tone="unknown">已结束</Badge>
                      )}
                    </td>
                    <td className="num font-medium">{it.score ?? '—'}</td>
                    <td className="text-right">
                      <Button
                        variant="ghost"
                        size="sm"
                        disabled={!it.review_ready}
                        onClick={() => setOpen(it.session.id)}
                      >
                        {it.review_ready ? '查看复盘' : '生成中'}
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {open && <ReviewDetail sessionId={open} onClose={() => setOpen(null)} />}
    </div>
  )
}

function ReviewDetail({ sessionId, onClose }: { sessionId: number; onClose: () => void }) {
  const [review, setReview] = useState<Review | null>(null)
  const [notes, setNotes] = useState<{ id: number; content: string; author: string; created_at: string }[]>([])
  /** 复盘里的「实验数据记录」一节：过程数据 + 老师批阅结果 */
  const [record, setRecord] = useState<ExperimentRecord | null>(null)
  const [err, setErr] = useState<string | null>(null)

  useEffect(() => {
    api
      .get<{ status: string; review?: Review; notes?: typeof notes; record?: ExperimentRecord | null }>(
        `/api/student/sessions/${sessionId}/review`,
      )
      .then((r) => {
        setRecord(r.record ?? null)
        if (r.review) {
          setReview(r.review)
          setNotes(r.notes ?? [])
        } else setErr('复盘还在生成，请稍后刷新')
      })
      .catch((e) => setErr(humanize(e)))
  }, [sessionId])

  return (
    <Modal open title="实验复盘" onClose={onClose} width="max-w-2xl">
      {err && !review ? (
        <ErrorBox message={err} />
      ) : !review ? (
        <Loading />
      ) : (
        <div className="space-y-3">
          <div className="flex items-center gap-4">
            <div className="grid size-14 place-items-center rounded-card bg-brand-500/10 text-2xl font-semibold text-brand-600">
              <span className="num">{review.score ?? '—'}</span>
            </div>
            <div className="text-xs text-slate-500">
              <div className="num">{fmtDateTime(review.created_at)}</div>
              <div>本实验综合评分</div>
            </div>
          </div>
          {/* 用 Markdown 渲染：复盘正文里现在有「实验数据记录」表格，纯文本会把表格拍平 */}
          <article className="max-h-72 overflow-y-auto rounded-ctl bg-ink-700 p-3">
            <Markdown text={review.content} />
          </article>
          {review.lessons.length > 0 && (
            <Note tone="warn" title="经验教训">
              <ul className="mt-1 list-disc space-y-0.5 pl-4 text-sm text-slate-700">
                {review.lessons.map((l) => (
                  <li key={l}>{l}</li>
                ))}
              </ul>
            </Note>
          )}
          {record && (
            <div>
              <div className="mb-1 flex flex-wrap items-center gap-2 text-xs font-medium text-slate-600">
                实验数据记录
                <Badge tone={record.status === 'reviewed' ? 'pass' : record.status === 'returned' ? 'fail' : 'warn'}>
                  {record.status_text}
                </Badge>
                {record.score !== null && <span className="text-slate-500">老师评分 {record.score}</span>}
              </div>
              <table className="table-base">
                <thead>
                  <tr>
                    <th>记录项</th>
                    <th>数值</th>
                    <th>单位</th>
                  </tr>
                </thead>
                <tbody>
                  {record.rows.map((row) => (
                    <tr key={row.field_id}>
                      <td>{row.label}</td>
                      <td className={row.value ? 'font-medium' : 'text-slate-500'}>{row.value || '—'}</td>
                      <td className="text-xs text-slate-500">{row.unit || '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {record.notes && (
                <p className="mt-2 whitespace-pre-wrap text-sm text-slate-700">{record.notes}</p>
              )}
              {record.comment && (
                <p className="mt-1 text-sm text-brand-400">老师批阅：{record.comment}</p>
              )}
            </div>
          )}
          {notes.length > 0 && (
            <div>
              <div className="mb-1 text-xs font-medium text-slate-600">老师点评</div>
              <ul className="space-y-1 text-sm text-slate-700">
                {notes.map((n) => (
                  <li key={n.id}>
                    <span className="text-slate-500">
                      {n.author} {fmtDateTime(n.created_at)}：
                    </span>
                    {n.content}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
    </Modal>
  )
}
