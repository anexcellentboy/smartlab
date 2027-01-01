/**
 * 实验室与座位表（教师 / 管理员共用）。
 *
 * 实验室是「全校资产」：一律共享，不分作者；管理员和教师都能直接改布局与座位表，
 * 没有「复制到自己名下」这一步。座位表是客观事实，谁发现柱子位置标错了都应该能改。
 *
 * 座位表本身不逐座落库：行列规则生成 A1/B2…，只有被停用的座位需要保存，
 * 改行列时不会留下看不见的旧坐标。
 */
import { useState } from 'react'
import { FilterBar } from '@/components/FilterBar'
import { MetaMultiSelect } from '@/features/meta/MetaSelect'
import SeatMap from '@/components/SeatMap'
import { Badge, Button, Empty, ErrorBox, Field, Loading, Modal, Note, PageHeader } from '@/components/ui'
import { api, humanize } from '@/lib/api'
import { matchKeyword } from '@/lib/search'
import { useAsync } from '@/lib/useAsync'
import type { LabRoom } from '@/lib/types'

type Draft = {
  name: string
  code: string
  location: string
  /** 覆盖科目（多值）：一间实验室可由化学、生物共用 */
  subjects: string[]
  rows: number
  cols: number
  disabled: Set<string>
  note: string
  active: boolean
}

const emptyDraft = (): Draft => ({
  name: '',
  code: '',
  location: '',
  subjects: [],
  rows: 6,
  cols: 8,
  disabled: new Set(),
  note: '',
  active: true,
})

const draftFrom = (lab: LabRoom): Draft => ({
  name: lab.name,
  code: lab.code,
  location: lab.location,
  subjects: lab.subjects ?? [],
  rows: lab.rows,
  cols: lab.cols,
  disabled: new Set(lab.disabled),
  note: lab.note,
  active: lab.active,
})

/** 按行列规则生成座位（与后端 services_lab.seat_labels 保持一致） */
function buildSeats(rows: number, cols: number, disabled: Set<string>) {
  const out = []
  for (let r = 1; r <= rows; r += 1) {
    const letter = String.fromCharCode(64 + r)
    for (let c = 1; c <= cols; c += 1) {
      const label = `${letter}${c}`
      out.push({ label, row: r, col: c, disabled: disabled.has(label) })
    }
  }
  return out
}

export default function Labs() {
  /** 操作类错误；列表本身的错误走 useAsync */
  const [err, setErr] = useState<string | null>(null)
  const [editing, setEditing] = useState<LabRoom | 'new' | null>(null)
  const [preview, setPreview] = useState<LabRoom | null>(null)
  const [busyId, setBusyId] = useState<number | null>(null)
  /** 列表筛选：按覆盖科目（空串表示全部） */
  const [fSubject, setFSubject] = useState('')
  /** 关键词搜索：匹配名称、房间号、位置、科目与备注 */
  const [keyword, setKeyword] = useState('')

  const list = useAsync(
    (signal) => {
      // 实验室库只有一个视图：全校实验室（不分作者）
      const qs = fSubject ? `?subject=${encodeURIComponent(fSubject)}` : ''
      return api.get<{ items: LabRoom[] }>(`/api/labs${qs}`, { signal })
    },
    [fSubject],
  )

  const all = list.data?.items ?? []
  // 关键词在前端过滤：备注、授课教师也要能搜到
  const items = all.filter((lab) =>
    matchKeyword(
      keyword,
      lab.name,
      lab.code,
      lab.location,
      lab.note,
      lab.teacher_name,
      lab.subjects.join(' '),
    ),
  )
  const error = err ?? list.error

  const act = async (lab: LabRoom, fn: () => Promise<unknown>) => {
    setBusyId(lab.id)
    try {
      await fn()
      list.reload()
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setBusyId(null)
    }
  }

  const remove = (lab: LabRoom) => {
    if (!window.confirm(`删除实验室「${lab.name}」？已有历史课使用时会拒绝删除，可改为停用。`)) return
    void act(lab, () => api.del(`/api/labs/${lab.id}`))
  }

  const toggleActive = (lab: LabRoom) =>
    void act(lab, () => api.put(`/api/labs/${lab.id}`, { active: !lab.active }))

  return (
    <div className="space-y-6">
      <PageHeader
        title="实验室与座位表"
        desc="统一实验室库：全校共享，管理员与教师都能改布局。设置行列并停用柱子/水槽等不可用座位；实验室专用端在这份列表里人工选择实验室与座位"
        actions={<Button onClick={() => setEditing('new')}>新建实验室</Button>}
      />

      {error && <ErrorBox message={error} />}

      {/* 关键词搜索 + 按覆盖科目筛选（一间实验室可标多个科目） */}
      <FilterBar
        fields={[
          {
            type: 'search',
            value: keyword,
            placeholder: '搜索名称 / 房间号 / 位置',
            onChange: setKeyword,
          },
          { type: 'meta', kind: 'subject', value: fSubject, placeholder: '全部科目', onChange: setFSubject },
        ]}
        onClear={() => {
          setKeyword('')
          setFSubject('')
        }}
      />

      {list.loading ? (
        <Loading />
      ) : items.length === 0 ? (
        all.length === 0 && !fSubject ? (
          <Empty
            text="还没有实验室"
            action={
              <Button size="sm" onClick={() => setEditing('new')}>
                建一间
              </Button>
            }
          />
        ) : (
          <Empty
            text={
              keyword.trim()
                ? `没有匹配「${keyword.trim()}」的实验室`
                : '没有符合科目筛选的实验室'
            }
            action={
              <Button
                size="sm"
                variant="ghost"
                onClick={() => {
                  setKeyword('')
                  setFSubject('')
                }}
              >
                清除筛选
              </Button>
            }
          />
        )
      ) : (
        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
          {items.map((lab) => (
            <LabCard
              key={lab.id}
              lab={lab}
              busy={busyId === lab.id}
              onPreview={() => setPreview(lab)}
              onEdit={() => setEditing(lab)}
              onToggleActive={() => toggleActive(lab)}
              onRemove={() => remove(lab)}
            />
          ))}
        </div>
      )}

      {preview && <SeatPreview lab={preview} onClose={() => setPreview(null)} />}

      {editing && (
        <LabEditor
          initial={editing === 'new' ? null : editing}
          onClose={() => setEditing(null)}
          onSaved={async () => {
            setEditing(null)
            list.reload()
          }}
        />
      )}
    </div>
  )
}

/**
 * 单间实验室卡片：只负责「把一间实验室的信息与可用操作排开」。
 * 数据与动作全部由页面层注入，卡片自身不碰网络，方便日后复用到开课时选实验室。
 */
function LabCard({
  lab,
  busy,
  onPreview,
  onEdit,
  onToggleActive,
  onRemove,
}: {
  lab: LabRoom
  busy: boolean
  onPreview: () => void
  onEdit: () => void
  onToggleActive: () => void
  onRemove: () => void
}) {
  return (
    <div className={`card card-hover p-5 ${lab.active ? '' : 'opacity-60'}`}>
      <div className="flex items-center gap-1.5">
        <span className="truncate font-medium">{lab.name}</span>
        {!lab.active && <Badge tone="unknown">已停用</Badge>}
      </div>
      <div className="text-xs text-slate-500">
        {[lab.code, lab.location].filter(Boolean).join(' · ') || '未填写房间号'}
      </div>
      <div className="mt-1 text-xs text-slate-600">
        {lab.rows} 行 × {lab.cols} 列 · 可用 {lab.seat_total} 座
        {lab.disabled.length > 0 && <span className="text-slate-500">（停用 {lab.disabled.length}）</span>}
      </div>
      {/* 覆盖科目：多值，一间实验室可由多科共用 */}
      <div className="mt-1 flex flex-wrap gap-1">
        {lab.subjects.length === 0 ? (
          <span className="text-xs text-slate-500">未标注科目</span>
        ) : (
          lab.subjects.map((s) => (
            <span key={s} className="chip">
              {s}
            </span>
          ))
        )}
      </div>
      <div className="mt-0.5 text-xs text-slate-500">{lab.is_mine ? '我创建的' : `由 ${lab.teacher_name} 创建`}</div>

      {/* 全校共享、人人可改：不再有「复制到我的」，也不再有共享开关 */}
      <div className="mt-3 flex flex-wrap gap-1">
        <Button variant="ghost" size="sm" onClick={onPreview}>
          座位表
        </Button>
        <Button variant="ghost" size="sm" onClick={onEdit}>
          编辑
        </Button>
        <Button variant="ghost" size="sm" disabled={busy} onClick={onToggleActive}>
          {lab.active ? '停用' : '启用'}
        </Button>
        <Button variant="ghost" size="sm" onClick={onRemove}>
          删除
        </Button>
      </div>
    </div>
  )
}

function SeatPreview({ lab, onClose }: { lab: LabRoom; onClose: () => void }) {
  const seats = buildSeats(lab.rows, lab.cols, new Set(lab.disabled))
  return (
    <Modal open title={`座位表 · ${lab.name}`} onClose={onClose} width="max-w-3xl">
      <div className="space-y-3">
        <p className="text-xs text-slate-500">
          共 {lab.rows} 行 × {lab.cols} 列，可用 {lab.seat_total} 座；虚线座位为停用（不参与选座）。
        </p>
        <SeatMap seats={seats} cols={lab.cols} compact />
        {lab.note && <Note tone="info">{lab.note}</Note>}
      </div>
    </Modal>
  )
}

function LabEditor({
  initial,
  onClose,
  onSaved,
}: {
  initial: LabRoom | null
  onClose: () => void
  onSaved: () => Promise<void>
}) {
  const [draft, setDraft] = useState<Draft>(() => (initial ? draftFrom(initial) : emptyDraft()))
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const seats = buildSeats(draft.rows, draft.cols, draft.disabled)

  const toggleSeat = (label: string) =>
    setDraft((d) => {
      const next = new Set(d.disabled)
      if (next.has(label)) next.delete(label)
      else next.add(label)
      return { ...d, disabled: next }
    })

  const setDim = (key: 'rows' | 'cols', raw: string) => {
    const value = Math.min(20, Math.max(1, Number(raw) || 1))
    setDraft((d) => {
      const next = { ...d, [key]: value }
      // 缩小行列后，网格外的停用标记要一起丢掉，否则保存时后端会报「座位不在范围内」
      const valid = new Set(buildSeats(next.rows, next.cols, new Set()).map((s) => s.label))
      next.disabled = new Set([...d.disabled].filter((label) => valid.has(label)))
      return next
    })
  }

  const save = async () => {
    if (!draft.name.trim()) {
      setErr('请填写实验室名称')
      return
    }
    setBusy(true)
    setErr(null)
    try {
      const body = {
        name: draft.name,
        code: draft.code,
        location: draft.location,
        subjects: draft.subjects,
        rows: draft.rows,
        cols: draft.cols,
        disabled: [...draft.disabled],
        note: draft.note,
        active: draft.active,
      }
      if (initial) await api.put(`/api/labs/${initial.id}`, body)
      else await api.post('/api/labs', body)
      await onSaved()
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal open title={initial ? '编辑实验室' : '新建实验室'} onClose={onClose} width="max-w-3xl">
      <div className="space-y-4">
        <div className="grid gap-3 md:grid-cols-[1fr_140px_140px]">
          <Field label="实验室名称" htmlFor="lab-name">
            <input
              id="lab-name"
              className="input"
              value={draft.name}
              onChange={(e) => setDraft({ ...draft, name: e.target.value })}
              placeholder="如：化学实验室 A"
            />
          </Field>
          <Field label="房间号" htmlFor="lab-code">
            <input
              id="lab-code"
              className="input"
              value={draft.code}
              onChange={(e) => setDraft({ ...draft, code: e.target.value })}
              placeholder="A-305"
            />
          </Field>
          <Field label="位置" htmlFor="lab-loc">
            <input
              id="lab-loc"
              className="input"
              value={draft.location}
              onChange={(e) => setDraft({ ...draft, location: e.target.value })}
              placeholder="实验楼 3 层"
            />
          </Field>
        </div>

        <Field
          label="覆盖科目"
          hint="可多选：一间实验室可以由化学、生物共用；开课时按科目筛选实验室"
        >
          <MetaMultiSelect
            kind="subject"
            value={draft.subjects}
            onChange={(v) => setDraft({ ...draft, subjects: v })}
          />
        </Field>

        <div className="grid gap-3 md:grid-cols-[repeat(2,120px)_1fr]">
          <Field label="行数（A、B…）" htmlFor="lab-rows">
            <input
              id="lab-rows"
              className="input"
              type="number"
              min={1}
              max={20}
              value={draft.rows}
              onChange={(e) => setDim('rows', e.target.value)}
            />
          </Field>
          <Field label="每行座位数" htmlFor="lab-cols">
            <input
              id="lab-cols"
              className="input"
              type="number"
              min={1}
              max={20}
              value={draft.cols}
              onChange={(e) => setDim('cols', e.target.value)}
            />
          </Field>
          <div className="flex items-end gap-3 text-xs text-slate-600">
            <span>
              可用 <span className="text-slate-800">{draft.rows * draft.cols - draft.disabled.size}</span> 座
              {draft.disabled.size > 0 && <span className="text-slate-500">（停用 {draft.disabled.size}）</span>}
            </span>
            <label className="flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={draft.active}
                onChange={(e) => setDraft({ ...draft, active: e.target.checked })}
              />
              启用
            </label>
          </div>
        </div>

        <div>
          <div className="mb-1 flex items-center justify-between">
            <span className="label mb-0">
              点击座位可停用（柱子、水槽、讲台位置），再点一次恢复启用
              {draft.disabled.size > 0 && (
                <span className="ml-1 text-slate-500">已停用 {draft.disabled.size} 座</span>
              )}
            </span>
            <Button variant="ghost" size="sm" onClick={() => setDraft({ ...draft, disabled: new Set() })}>
              全部启用
            </Button>
          </div>
          <SeatMap
            seats={seats}
            cols={draft.cols}
            onSeatClick={(s) => toggleSeat(s.label)}
            toggleDisabled
            compact
          />
        </div>

        <Field label="备注（可选）" htmlFor="lab-note">
          <textarea
            id="lab-note"
            className="input h-16 resize-none"
            value={draft.note}
            onChange={(e) => setDraft({ ...draft, note: e.target.value })}
            placeholder="如：靠窗两个座位靠近水槽，注意用电安全"
          />
        </Field>

        {err && <ErrorBox message={err} />}

        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            取消
          </Button>
          <Button onClick={save} loading={busy}>
            保存
          </Button>
        </div>
      </div>
    </Modal>
  )
}
