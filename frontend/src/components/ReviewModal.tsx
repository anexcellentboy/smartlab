/** 单个学生的复盘详情弹窗：分数、正文、经验教训、教师点评。教师端复用。 */
import { useCallback, useEffect, useState } from 'react'
import { Markdown } from '@/components/Markdown'
import { Button, ErrorBox, Loading, Modal, fmtDateTime } from '@/components/ui'
import { api, humanize } from '@/lib/api'
import type { Review } from '@/lib/types'

type Note = { id: number; content: string; author: string; created_at: string }

export function ReviewModal({
  sessionId,
  studentId,
  onClose,
}: {
  sessionId: number
  studentId: number
  onClose: () => void
}) {
  const [review, setReview] = useState<Review | null>(null)
  const [notes, setNotes] = useState<Note[]>([])
  const [err, setErr] = useState<string | null>(null)
  const [note, setNote] = useState('')
  const [pending, setPending] = useState(false)
  const [tip, setTip] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const r = await api.get<{ review: Review; notes: Note[] }>(`/api/teacher/reviews/${sessionId}/${studentId}`)
      setReview(r.review)
      setNotes(r.notes)
      setErr(null)
    } catch (e) {
      setErr(humanize(e))
    }
  }, [sessionId, studentId])

  useEffect(() => {
    void load()
  }, [load])

  const addNote = async () => {
    if (!note.trim()) return
    setPending(true)
    try {
      await api.post(`/api/teacher/reviews/${sessionId}/${studentId}/notes`, { content: note.trim() })
      setNote('')
      setTip('点评已保存。点「重新生成复盘」可把新点评写进报告。')
      await load()
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setPending(false)
    }
  }

  return (
    <Modal open title="实验复盘" onClose={onClose} width="max-w-2xl">
      {err && !review ? (
        <ErrorBox message={err} onRetry={() => void load()} />
      ) : !review ? (
        <Loading text="复盘加载中（若刚结束实验，后台正在生成）" />
      ) : (
        <div className="space-y-4">
          <div className="flex items-center gap-4">
            <div className="grid size-16 place-items-center rounded-card bg-brand-500/10 text-3xl font-semibold text-brand-600">
              <span className="num">{review.score ?? '—'}</span>
            </div>
            <div className="text-xs text-slate-500">
              <div className="num">生成时间 {fmtDateTime(review.created_at)}</div>
              <div>满分 100，按错误、危险操作、求助次数扣分</div>
            </div>
          </div>
          <article className="max-h-72 overflow-y-auto rounded-ctl bg-ink-700 p-4">
            <Markdown text={review.content} />
          </article>
          {/* 正文已含经验教训时不再重复渲染（模型把它写进了 content） */}
          {review.lessons.length > 0 && !/经验教训|经验总结/.test(review.content) && (
            <div className="note note-warn">
              <div className="mb-1 text-xs font-medium">经验教训</div>
              <ul className="list-disc space-y-0.5 pl-4 text-sm text-slate-700">
                {review.lessons.map((l) => (
                  <li key={l}>{l}</li>
                ))}
              </ul>
            </div>
          )}
          <div>
            <div className="section-title mb-2">教师点评</div>
            <ul className="mb-3 space-y-1.5 text-sm text-slate-700">
              {notes.map((n) => (
                <li key={n.id} className="row items-start">
                  <span className="num shrink-0 text-xs text-slate-500">
                    {n.author} {fmtDateTime(n.created_at)}：
                  </span>
                  <span className="min-w-0 flex-1">{n.content}</span>
                </li>
              ))}
              {notes.length === 0 && <li className="text-slate-500">还没有点评</li>}
            </ul>
            <div className="flex gap-2">
              <input
                className="input"
                value={note}
                onChange={(e) => setNote(e.target.value)}
                placeholder="补充一句针对性建议"
              />
              <Button className="shrink-0" disabled={pending} onClick={addNote}>
                提交
              </Button>
            </div>
            {tip && <div className="note note-brand mt-3 text-xs">{tip}</div>}
          </div>
        </div>
      )}
    </Modal>
  )
}
