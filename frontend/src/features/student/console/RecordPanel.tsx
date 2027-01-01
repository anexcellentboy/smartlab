/**
 * 学生端「实验档案」面板：实验过程中记录过程数据。
 *
 * 两种填写方式并存是产品需求的核心：
 *   - 自主填写：按老师定义的记录表逐项敲；
 *   - AI 识别填写：从当前摄像头画面抓一帧，让模型读出仪器数值回填。
 * AI 只回填「建议值」，学生核对后再保存 —— 仪器读数会被反光、角度带偏，
 * 直接把模型输出写进档案，批阅时全是说不清的错值。
 *
 * 档案状态（填写中 → 待批阅 → 已批阅/已退回）决定能否编辑：提交后锁定，
 * 老师退回才能继续改。
 */
import { useCallback, useEffect, useState, type RefObject } from 'react'
import { Badge, Button, ErrorBox, Field, Loading } from '@/components/ui'
import { api, humanize } from '@/lib/api'
import type { RecordSheet, RecordStatus } from '@/lib/types'

const STATUS_TONE: Record<RecordStatus, string> = {
  draft: 'unknown',
  submitted: 'warn',
  reviewed: 'pass',
  returned: 'fail',
}

export function RecordPanel({
  sid,
  videoRef,
  sessionLive,
}: {
  sid: number
  videoRef: RefObject<HTMLVideoElement | null>
  /** 实验已结束时仍允许查看档案，但不再建议 AI 识别（画面已停） */
  sessionLive: boolean
}) {
  const [sheet, setSheet] = useState<RecordSheet | null>(null)
  const [values, setValues] = useState<Record<string, string>>({})
  const [sources, setSources] = useState<Record<string, 'manual' | 'ai'>>({})
  const [notes, setNotes] = useState('')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState<'save' | 'submit' | 'ai' | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [msg, setMsg] = useState<string | null>(null)

  const apply = useCallback((data: RecordSheet) => {
    setSheet(data)
    const v: Record<string, string> = {}
    const src: Record<string, 'manual' | 'ai'> = {}
    for (const row of data.record?.rows ?? []) {
      v[row.field_id] = row.value ?? ''
      if (row.source === 'ai') src[row.field_id] = 'ai'
      else if (row.source === 'manual') src[row.field_id] = 'manual'
    }
    for (const f of data.template) if (!(f.id in v)) v[f.id] = ''
    setValues(v)
    setSources(src)
    setNotes(data.record?.notes ?? '')
  }, [])

  const load = useCallback(
    async (silent = false) => {
      if (!silent) setLoading(true)
      try {
        apply(await api.get<RecordSheet>(`/api/student/sessions/${sid}/record`))
        setErr(null)
      } catch (e) {
        setErr(humanize(e))
      } finally {
        setLoading(false)
      }
    },
    [sid, apply],
  )

  useEffect(() => {
    void load()
  }, [load])

  const template = sheet?.template ?? []
  const record = sheet?.record ?? null
  const editable = sheet?.editable ?? true
  const filled = template.filter((f) => (values[f.id] ?? '').trim() !== '').length

  const rowsPayload = () =>
    template.map((f) => ({
      field_id: f.id,
      value: (values[f.id] ?? '').trim(),
      source: sources[f.id] ?? 'manual',
    }))

  const save = async (toast = '已保存草稿') => {
    setBusy('save')
    setMsg(null)
    try {
      const r = await api.post<{ record: NonNullable<RecordSheet['record']> }>(
        `/api/student/sessions/${sid}/record`,
        { rows: rowsPayload(), notes },
      )
      setSheet((s) => (s ? { ...s, record: r.record, editable: r.record.status === 'draft' || r.record.status === 'returned' } : s))
      setMsg(toast)
      setErr(null)
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setBusy(null)
    }
  }

  const submit = async () => {
    if (!window.confirm('提交后老师才能批阅，提交期间你不能修改。确认提交？')) return
    setBusy('submit')
    setMsg(null)
    try {
      // 先保存再提交：学生最后改的那一格不该在提交时丢掉
      await api.post(`/api/student/sessions/${sid}/record`, { rows: rowsPayload(), notes })
      await api.post(`/api/student/sessions/${sid}/record/submit`)
      await load(true)
      setMsg('已提交，等待老师批阅')
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setBusy(null)
    }
  }

  const aiFill = async () => {
    const video = videoRef.current
    if (!video || !video.videoWidth) {
      setErr('摄像头还没打开，先点「开始采集」再让 AI 识别')
      return
    }
    setBusy('ai')
    setMsg(null)
    try {
      // 只抓一帧送检：记录表要的是读数，不是连续画面
      const canvas = document.createElement('canvas')
      const max = 640
      const scale = Math.min(1, max / Math.max(video.videoWidth, video.videoHeight))
      canvas.width = Math.round(video.videoWidth * scale)
      canvas.height = Math.round(video.videoHeight * scale)
      canvas.getContext('2d')?.drawImage(video, 0, 0, canvas.width, canvas.height)
      const image = canvas.toDataURL('image/jpeg', 0.7).split(',')[1]
      const r = await api.post<{ values: { field_id: string; value: string }[]; engine: string; error?: string }>(
        `/api/student/sessions/${sid}/record/ai-fill`,
        { image },
      )
      if (!r.values.length) {
        setErr(r.error || 'AI 没读出可用的数值，请自己填写或调整仪器位置后重试')
        return
      }
      const next = { ...values }
      const nextSrc = { ...sources }
      for (const v of r.values) {
        next[v.field_id] = v.value
        nextSrc[v.field_id] = 'ai'
      }
      setValues(next)
      setSources(nextSrc)
      setErr(null)
      setMsg(`AI 识别到 ${r.values.length} 项，请核对后保存`)
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setBusy(null)
    }
  }

  if (loading) return <Loading text="实验档案加载中…" />
  if (!sheet) return err ? <ErrorBox message={err} onRetry={() => void load()} /> : null
  if (!sheet.has_template) return null

  return (
    <div className="card p-5">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <h2 className="section-title">实验档案 · 数据记录</h2>
        <div className="flex items-center gap-2">
          {record && <Badge tone={STATUS_TONE[record.status]}>{record.status_text}</Badge>}
          <span className="text-xs text-slate-500">
            已填 {filled}/{template.length}
          </span>
        </div>
      </div>

      {!record && (
        <div className="note note-brand mb-3 text-xs">
          还没有建立实验档案。填写数据并保存即自动建档，实验结束后档案随复盘一起提交给老师批阅。
        </div>
      )}
      {record?.status === 'returned' && (
        <div className="note note-danger mb-3 text-xs">
          老师退回了这份档案{record.comment ? `：${record.comment}` : ''}。修改后可重新提交。
        </div>
      )}
      {record?.status === 'reviewed' && (
        <div className="note note-ok mb-3 text-xs">
          已批阅{record.score !== null ? ` · ${record.score} 分` : ''}
          {record.comment ? ` · ${record.comment}` : ''}
        </div>
      )}

      <div className="space-y-2">
        {template.map((f) => (
          <div key={f.id} className="grid items-end gap-2 sm:grid-cols-[1fr_1fr]">
            <Field
              label={f.label + (f.required === false ? '（选填）' : '')}
              hint={f.ai_hint ? `AI 识别提示：${f.ai_hint}` : undefined}
            >
              {f.type === 'select' && (f.options?.length ?? 0) > 0 ? (
                <select
                  className="input"
                  value={values[f.id] ?? ''}
                  disabled={!editable}
                  onChange={(e) => {
                    setValues((v) => ({ ...v, [f.id]: e.target.value }))
                    setSources((s) => ({ ...s, [f.id]: 'manual' }))
                  }}
                >
                  <option value="">未选择</option>
                  {(f.options ?? []).map((o) => (
                    <option key={o} value={o}>
                      {o}
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  className="input"
                  inputMode={f.type === 'number' ? 'decimal' : undefined}
                  value={values[f.id] ?? ''}
                  disabled={!editable}
                  placeholder={f.type === 'number' ? '数值' : '记录内容'}
                  onChange={(e) => {
                    setValues((v) => ({ ...v, [f.id]: e.target.value }))
                    setSources((s) => ({ ...s, [f.id]: 'manual' }))
                  }}
                />
              )}
            </Field>
            <div className="flex items-center gap-2 text-xs text-slate-500">
              {f.unit && <span>单位：{f.unit}</span>}
              {sources[f.id] === 'ai' && (values[f.id] ?? '') !== '' && <Badge tone="info">AI 识别</Badge>}
            </div>
          </div>
        ))}
      </div>

      <Field label="实验现象与结论" className="mt-3">
        <textarea
          className="input h-20 resize-none"
          value={notes}
          disabled={!editable}
          placeholder="如：钠块熔成小球浮于水面，溶液变红，收集到气体并检验为氢气"
          onChange={(e) => setNotes(e.target.value)}
        />
      </Field>

      {err && <div className="mt-2"><ErrorBox message={err} /></div>}
      {msg && <p className="mt-2 text-xs text-brand-400">{msg}</p>}

      <div className="mt-3 flex flex-wrap gap-2">
        <Button
          variant="ghost"
          size="sm"
          loading={busy === 'ai'}
          disabled={!editable || !sessionLive || busy !== null}
          onClick={() => void aiFill()}
        >
          {busy === 'ai' ? 'AI 识别中…' : '📷 AI 识别填写'}
        </Button>
        <Button variant="ghost" size="sm" loading={busy === 'save'} disabled={!editable || busy !== null} onClick={() => void save()}>
          保存草稿
        </Button>
        <Button size="sm" loading={busy === 'submit'} disabled={!editable || busy !== null} onClick={() => void submit()}>
          {record?.status === 'returned' ? '重新提交' : '提交批阅'}
        </Button>
        {!editable && <span className="self-center text-xs text-slate-500">已提交，等待老师批阅（退回后可继续修改）</span>}
      </div>
    </div>
  )
}
