/**
 * 实验档案批阅弹窗：看学生记的过程数据 → 打分 + 意见 → 通过或退回。
 *
 * 单独一个弹窗而不是塞进复盘弹窗：批阅的对象是「学生填的数据表」，
 * 和 AI 生成的复盘正文不是一回事，教师需要能边看数据边写意见。
 */
import { useCallback, useEffect, useState } from 'react'
import { Badge, Button, ErrorBox, Field, Loading, Modal, fmtDateTime } from '@/components/ui'
import { api, humanize } from '@/lib/api'
import type { ExperimentRecord, RecordField, RecordStatus } from '@/lib/types'

const STATUS_TONE: Record<RecordStatus, string> = {
  draft: 'unknown',
  submitted: 'warn',
  reviewed: 'pass',
  returned: 'fail',
}

type Payload = {
  template: RecordField[]
  student: { id: number; name: string; username: string }
  record: ExperimentRecord | null
}

export function RecordReviewModal({
  sessionId,
  studentId,
  onClose,
  onReviewed,
}: {
  sessionId: number
  studentId: number
  onClose: () => void
  onReviewed?: () => void
}) {
  const [data, setData] = useState<Payload | null>(null)
  const [score, setScore] = useState('')
  const [comment, setComment] = useState('')
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState<'approve' | 'return' | null>(null)
  const [msg, setMsg] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const r = await api.get<Payload>(`/api/teacher/sessions/${sessionId}/records/${studentId}`)
      setData(r)
      setScore(r.record?.score === null || r.record?.score === undefined ? '' : String(r.record.score))
      setComment(r.record?.comment ?? '')
      setErr(null)
    } catch (e) {
      setErr(humanize(e))
    }
  }, [sessionId, studentId])

  useEffect(() => {
    void load()
  }, [load])

  const act = async (action: 'approve' | 'return') => {
    setBusy(action)
    setMsg(null)
    try {
      await api.post(`/api/teacher/sessions/${sessionId}/records/${studentId}/review`, {
        score: score.trim() === '' ? null : Number(score),
        comment: comment.trim(),
        action,
      })
      setMsg(action === 'approve' ? '已通过批阅' : '已退回，学生可继续修改')
      await load()
      onReviewed?.()
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setBusy(null)
    }
  }

  const record = data?.record ?? null

  return (
    <Modal open title="批阅实验档案" onClose={onClose} width="max-w-2xl">
      {err && !data ? (
        <ErrorBox message={err} onRetry={() => void load()} />
      ) : !data ? (
        <Loading text="档案加载中…" />
      ) : !record ? (
        <p className="py-8 text-center text-sm text-slate-500">
          {data.student.name} 这节课没有建立实验档案（未记录过程数据）
        </p>
      ) : (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-3">
            <span className="text-sm font-medium text-slate-900">{data.student.name}</span>
            <Badge tone={STATUS_TONE[record.status]}>{record.status_text}</Badge>
            <span className="text-xs text-slate-500">
              提交 {fmtDateTime(record.submitted_at)}
              {record.reviewed_at ? ` · 上次批阅 ${fmtDateTime(record.reviewed_at)}` : ''}
            </span>
          </div>

          <div className="table-wrap rounded-ctl bg-ink-700 p-2">
            <table className="table-base">
              <thead>
                <tr>
                  <th>记录项</th>
                  <th>数值</th>
                  <th>单位</th>
                  <th>来源</th>
                </tr>
              </thead>
              <tbody>
                {(record.rows.length ? record.rows : []).map((row) => (
                  <tr key={row.field_id}>
                    <td>{row.label}</td>
                    <td className={row.value ? 'font-medium' : 'text-slate-500'}>{row.value || '未填'}</td>
                    <td className="text-xs text-slate-500">{row.unit || '—'}</td>
                    <td className="text-xs text-slate-500">
                      {row.source === 'ai' ? 'AI 识别' : row.source === 'manual' ? '手动填写' : '—'}
                    </td>
                  </tr>
                ))}
                {record.rows.length === 0 && (
                  <tr>
                    <td colSpan={4} className="text-slate-500">
                      没有记录任何数据
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>

          {record.notes && (
            <div className="rounded-ctl bg-ink-700 p-3">
              <div className="mb-1 text-xs font-medium text-slate-600">实验现象与结论</div>
              <p className="whitespace-pre-wrap text-sm text-slate-700">{record.notes}</p>
            </div>
          )}

          <div className="grid gap-3 sm:grid-cols-[110px_1fr]">
            <Field label="档案分" hint="0-100，可留空">
              <input
                className="input"
                inputMode="numeric"
                value={score}
                onChange={(e) => setScore(e.target.value)}
                placeholder="90"
              />
            </Field>
            <Field label="批阅意见">
              <input
                className="input"
                value={comment}
                onChange={(e) => setComment(e.target.value)}
                placeholder="如：温度记录准确，现象描述缺少颜色变化"
              />
            </Field>
          </div>

          {err && <ErrorBox message={err} />}
          {msg && <p className="text-xs text-brand-400">{msg}</p>}

          {record.status === 'draft' ? (
            <div className="note note-warn text-xs">
              学生还在填写中，暂不能批阅；实验结束（学生结束或教师下课）后草稿会自动转为待批阅。
            </div>
          ) : (
            <div className="flex justify-end gap-2">
              <Button variant="ghost" loading={busy === 'return'} disabled={busy !== null} onClick={() => void act('return')}>
                退回重填
              </Button>
              <Button loading={busy === 'approve'} disabled={busy !== null} onClick={() => void act('approve')}>
                通过批阅
              </Button>
            </div>
          )}
        </div>
      )}
    </Modal>
  )
}
