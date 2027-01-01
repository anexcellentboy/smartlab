/**
 * 实验编辑器：名称 / 学科 / 年级 / 说明 / 器材 / 查验点 / 实验数据记录表 / 危险红线。
 *
 * 从 Experiments.tsx 里拆出来：那个文件原本 600 多行，列表与表单混在一起，
 * 改查验点样式要在 300 行表单里翻。这里只关心「怎么编辑一个实验」，
 * 保存成功后由页面负责刷新列表。
 *
 * 数据记录表和查验点放在同一张表单里是刻意的：教师设计查验点时最清楚
 * 「这一步要测什么数」，拆到另一个页面去配，记录项就会长期空着。
 * 器材清单同理：说明里的器材是散在文字里的，单独一栏才拿得去实验室准备。
 */
import { useState } from 'react'
import { MetaSelect } from '@/features/meta/MetaSelect'
import { Badge, Button, ErrorBox, Field, Modal, Note } from '@/components/ui'
import { api, humanize } from '@/lib/api'
import type {
  Checkpoint,
  Danger,
  DangerRule,
  Equipment,
  Experiment,
  RecordField,
  RecordFieldType,
} from '@/lib/types'

const DANGERS: Danger[] = ['low', 'medium', 'high', 'critical']
const DANGER_TEXT: Record<Danger, string> = { low: '低', medium: '中', high: '高', critical: '极高' }

const FIELD_TYPES: RecordFieldType[] = ['text', 'number', 'select']
const FIELD_TYPE_TEXT: Record<RecordFieldType, string> = { text: '文本', number: '数值', select: '选项' }

/** 模型一次推荐的五块内容：目标/说明、操作步骤、实验器材、查验点、实验数据记录表 */
type Suggestion = {
  engine: string
  objective?: string
  description?: string
  procedure?: string
  equipment?: Equipment[]
  checkpoints: Checkpoint[]
  danger_rules: DangerRule[]
  record_template?: RecordField[]
  /** 模型本次真正给出的块：objective/procedure/equipment/checkpoints/record_template */
  sections?: string[]
  /** 由内置规则模板补齐的块（模型没给、但为了能用而补上的） */
  filled_by_rule?: string[]
  /** 模型输出被平台截断（靠后的块可能不完整） */
  truncated?: boolean
  /** 推荐来源：sciencepal / local_model / rule */
  provider?: string
  error?: string
}

type Draft = {
  title: string
  subject: string
  grade: string
  description: string
  procedure: string
  equipment: Equipment[]
  checkpoints: Checkpoint[]
  danger_rules: DangerRule[]
  record_template: RecordField[]
}

const emptyDraft = (): Draft => ({
  title: '',
  subject: '',
  grade: '',
  description: '',
  procedure: '',
  equipment: [],
  checkpoints: [],
  danger_rules: [],
  record_template: [],
})
export function ExperimentEditor({
  initial,
  onClose,
  onSaved,
}: {
  initial: Experiment | null
  onClose: () => void
  onSaved: () => Promise<void>
}) {
  const [draft, setDraft] = useState<Draft>(() =>
    initial
      ? {
          title: initial.title,
          subject: initial.subject || '',
          grade: initial.grade || '',
          description: initial.description ?? '',
          procedure: initial.procedure ?? '',
          equipment: initial.equipment ?? [],
          checkpoints: initial.checkpoints,
          danger_rules: initial.danger_rules,
          record_template: initial.record_template ?? [],
        }
      : emptyDraft(),
  )
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [suggesting, setSuggesting] = useState(false)
  const [suggest, setSuggest] = useState<Suggestion | null>(null)
  const [picked, setPicked] = useState<Set<string>>(new Set())
  /** 记录表字段的勾选（与查验点分开选：只想要数据表时不用被迫收查验点） */
  const [pickedFields, setPickedFields] = useState<Set<string>>(new Set())
  /** 器材的勾选：模型一次给的清单往往比这次要用的多，教师可以只采纳一部分 */
  const [pickedEquip, setPickedEquip] = useState<Set<string>>(new Set())

  const setCp = (id: string, patch: Partial<Checkpoint>) =>
    setDraft((d) => ({ ...d, checkpoints: d.checkpoints.map((c) => (c.id === id ? { ...c, ...patch } : c)) }))

  const setEquip = (id: string, patch: Partial<Equipment>) =>
    setDraft((d) => ({
      ...d,
      // 教师一改就归为手填：内置基线/模型的来源标记不再成立，「请修改」的提示也随之消失
      equipment: d.equipment.map((x) => (x.id === id ? { ...x, ...patch, source: 'manual' } : x)),
    }))

  const addEquip = () =>
    setDraft((d) => ({
      ...d,
      equipment: [
        ...d.equipment,
        { id: `eq_${Date.now().toString(36).slice(-4)}`, name: '', spec: '', quantity: '', note: '', source: 'manual' },
      ],
    }))

  const addCp = () =>
    setDraft((d) => ({
      ...d,
      checkpoints: [
        ...d.checkpoints,
        { id: `cp_${Date.now().toString(36).slice(-4)}`, name: '', criteria: '', desc: '', danger: 'low', source: 'manual' },
      ],
    }))

  const setField = (id: string, patch: Partial<RecordField>) =>
    setDraft((d) => ({
      ...d,
      record_template: d.record_template.map((f) => (f.id === id ? { ...f, ...patch } : f)),
    }))

  const addField = () =>
    setDraft((d) => ({
      ...d,
      record_template: [
        ...d.record_template,
        {
          id: `rf_${Date.now().toString(36).slice(-4)}`,
          label: '',
          unit: '',
          type: 'number',
          required: true,
          checkpoint_id: '',
          ai_hint: '',
        },
      ],
    }))

  const askAI = async () => {
    if (!draft.title.trim()) {
      setErr('先填实验名称，模型才能给出针对性建议')
      return
    }
    setSuggesting(true)
    setErr(null)
    try {
      const r = await api.post<Suggestion>('/api/teacher/experiments/suggest-checkpoints', {
        title: draft.title,
        subject: draft.subject,
        description: draft.description,
        procedure: draft.procedure,
      })
      setSuggest(r)
      setPicked(new Set(r.checkpoints.map((c) => c.id)))
      setPickedFields(new Set((r.record_template ?? []).map((f) => f.id)))
      setPickedEquip(new Set((r.equipment ?? []).map((x) => x.id)))
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setSuggesting(false)
    }
  }

  /**
   * 应用推荐内容：**直接替换**表单里原有的四块内容。
   *
   * 为什么不再「空才填 / 追加」：教师点这个按钮的意图是「再给我一版」，旧的半成品留着
   * 只会和新内容打架 —— 两套步骤编号、两批查验点、记录表还指向已经作废的查验点。
   * 重新推荐 = 换一版，直接覆盖才是教师预期。
   *
   * 覆盖仍然要处理 id：
   *  1. 推荐内部的 cp id 可能重号/缺失，替换后不能撞号，否则端侧画面判定会串到别的点上；
   *  2. 记录表的 checkpoint_id 要跟着重编号走，否则数据记录挂到了不存在的查验点。
   * 空的部分不覆盖：模型没给某块、或教师把某块全不选时，保留原内容，避免把表单清空。
   */
  const applySuggest = () => {
    if (!suggest) return
    const chosen = suggest.checkpoints.filter((c) => picked.has(c.id))
    const fields = (suggest.record_template ?? []).filter((f) => pickedFields.has(f.id))
    const equip = (suggest.equipment ?? []).filter((x) => pickedEquip.has(x.id))
    const mergedText = [
      suggest.objective?.trim() ? `【实验目标】${suggest.objective.trim()}` : '',
      suggest.description?.trim() ? `【实验说明】${suggest.description.trim()}` : '',
    ]
      .filter(Boolean)
      .join('\n\n')

    setDraft((d) => {
      // 替换语义下集合从空开始：只需防止推荐内部自己撞号
      const used = new Set<string>()
      const idMap = new Map<string, string>()
      const nextCp = chosen.map((c, i) => {
        let id = c.id || `cp_ai_${i + 1}`
        if (used.has(id)) {
          let n = 2
          while (used.has(`${id}_${n}`)) n += 1
          id = `${id}_${n}`
        }
        used.add(id)
        if (c.id) idMap.set(c.id, id)
        return { ...c, id }
      })

      const fieldIds = new Set<string>()
      const nextFields = fields.map((f, i) => {
        let fid = f.id || `rf_ai_${i + 1}`
        while (fieldIds.has(fid)) fid = `${fid}_x`
        fieldIds.add(fid)
        // 关联的查验点被重编号就跟着换；没被选中的查验点则清空关联
        return { ...f, id: fid, checkpoint_id: f.checkpoint_id ? idMap.get(f.checkpoint_id) ?? '' : '' }
      })

      // 器材只重编号（互相之间不引用）。来源沿用推荐回传的标记：模型给的是 ai，
      // 模型没给、由内置基线补的是 rule —— 后者在表单里会提示「请按实际情况修改」。
      const equipIds = new Set<string>()
      const nextEquip = equip.map((x, i) => {
        let eid = x.id || `eq_ai_${i + 1}`
        while (equipIds.has(eid)) eid = `${eid}_x`
        equipIds.add(eid)
        return { ...x, id: eid, source: x.source ?? 'ai' }
      })

      return {
        ...d,
        description: mergedText || d.description,
        procedure: (suggest.procedure ?? '').trim() || d.procedure,
        checkpoints: nextCp.length ? nextCp : d.checkpoints,
        danger_rules: suggest.danger_rules.length ? suggest.danger_rules : d.danger_rules,
        record_template: nextFields.length ? nextFields : d.record_template,
        equipment: nextEquip.length ? nextEquip : d.equipment,
      }
    })
    setSuggest(null)
  }

  const save = async () => {
    if (!draft.title.trim()) return setErr('请填写实验名称')
    if (draft.checkpoints.length === 0) return setErr('至少需要一个查验点，否则无法开课')
    if (draft.checkpoints.some((c) => !c.name.trim())) return setErr('查验点名称不能为空')
    setBusy(true)
    setErr(null)
    try {
      const body = { ...draft, checkpoints: draft.checkpoints.map((c, i) => ({ ...c, id: c.id || `cp_${i + 1}` })) }
      if (initial) await api.put(`/api/teacher/experiments/${initial.id}`, body)
      else await api.post('/api/teacher/experiments', body)
      await onSaved()
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal open title={initial ? '编辑实验' : '新建实验'} onClose={onClose} width="max-w-3xl">
      <div className="space-y-4">
        <div className="grid gap-3 md:grid-cols-[1fr_170px]">
          <Field label="实验名称" htmlFor="e-title">
            <input
              id="e-title"
              className="input"
              value={draft.title}
              onChange={(e) => setDraft({ ...draft, title: e.target.value })}
              placeholder="如：钠与水反应"
            />
          </Field>
          <Field label="学科" htmlFor="e-subject">
            <MetaSelect
              id="e-subject"
              kind="subject"
              value={draft.subject}
              onChange={(v) => setDraft({ ...draft, subject: v })}
              placeholder="未选择"
            />
          </Field>
        </div>

        <Field label="适用年级" htmlFor="e-grade" hint="不填表示不分年级；用于实验库按年级筛选">
          <MetaSelect
            id="e-grade"
            kind="grade"
            value={draft.grade}
            onChange={(v) => setDraft({ ...draft, grade: v })}
            placeholder="不分年级"
          />
        </Field>

        <div className="grid gap-3 md:grid-cols-2">
          <Field label="目标 / 说明" htmlFor="e-desc">
            <textarea
              id="e-desc"
              className="input h-20 resize-none"
              value={draft.description}
              onChange={(e) => setDraft({ ...draft, description: e.target.value })}
            />
          </Field>
          <Field label="操作步骤（供模型推断查验点）" htmlFor="e-proc">
            <textarea
              id="e-proc"
              className="input h-20 resize-none"
              value={draft.procedure}
              onChange={(e) => setDraft({ ...draft, procedure: e.target.value })}
            />
          </Field>
        </div>

        <div className="flex flex-wrap items-center justify-end gap-2">
          <div className="flex gap-2">
            <Button variant="ghost" onClick={askAI} loading={suggesting}>
              {suggesting ? '模型思考中…' : '✨ 让模型推荐实验设计'}
            </Button>
            <Button variant="ghost" onClick={addCp}>
              手动添加
            </Button>
          </div>
        </div>

        {/* 实验器材：预习推送、教室/实验室大屏都按这张清单展示，学生据此提前准备 */}
        <div>
          <div className="mb-1 flex items-center justify-between">
            <span className="text-sm text-slate-700">实验器材</span>
            <Button variant="ghost" size="sm" onClick={addEquip}>
              添加器材
            </Button>
          </div>
          <p className="mb-2 text-xs text-slate-500">
            写清这次实验要用的器材与试剂（规格、数量、用途）。预习推送会一并发给学生，
            学生就知道上课前要准备什么；不用全都填，留空表示暂不公开器材清单。
          </p>
          {draft.equipment.length === 0 && (
            <div className="empty-dashed">
              还没有器材清单，点「让模型推荐实验设计」可一次生成
            </div>
          )}
          <div className="space-y-2">
            {draft.equipment.map((x) => (
              <div key={x.id} className="panel p-4">
                <div className="grid gap-2 md:grid-cols-[1fr_1fr_130px_32px]">
                  <Field label="名称">
                    <input
                      className="input"
                      placeholder="如：圆底烧瓶"
                      value={x.name}
                      onChange={(e) => setEquip(x.id, { name: e.target.value })}
                    />
                  </Field>
                  <Field label="规格 / 浓度">
                    <input
                      className="input"
                      placeholder="如：250mL"
                      value={x.spec ?? ''}
                      onChange={(e) => setEquip(x.id, { spec: e.target.value })}
                    />
                  </Field>
                  <Field label="数量">
                    <input
                      className="input"
                      placeholder="如：2 个"
                      value={x.quantity ?? ''}
                      onChange={(e) => setEquip(x.id, { quantity: e.target.value })}
                    />
                  </Field>
                  <Button
                    variant="ghost"
                    className="mt-5 h-9 w-9 justify-center p-0"
                    onClick={() =>
                      setDraft((d) => ({ ...d, equipment: d.equipment.filter((y) => y.id !== x.id) }))
                    }
                    aria-label="删除器材"
                  >
                    ✕
                  </Button>
                </div>
                <input
                  className="input mt-2 text-xs"
                  placeholder="用途或准备要求（如：使用前检漏、提前配好 0.1mol/L）"
                  value={x.note ?? ''}
                  onChange={(e) => setEquip(x.id, { note: e.target.value })}
                />
                {x.source === 'rule' && (
                  <p className="mt-1 text-xs text-slate-500">来自内置基线，请按本实验实际情况修改</p>
                )}
              </div>
            ))}
          </div>
        </div>

        <div className="space-y-2">
          {draft.checkpoints.length === 0 && (
            <div className="empty-dashed">
              还没有查验点，点「让模型推荐」快速生成一版
            </div>
          )}
          {draft.checkpoints.map((c) => (
            <div key={c.id} className="panel p-4">
              <div className="grid gap-2 md:grid-cols-[1fr_1fr_120px_32px]">
                <Field label="名称">
                  <input className="input" value={c.name} onChange={(e) => setCp(c.id, { name: e.target.value })} />
                </Field>
                <Field label="合格标准（模型判定依据）">
                  <input
                    className="input"
                    value={c.criteria ?? ''}
                    onChange={(e) => setCp(c.id, { criteria: e.target.value })}
                  />
                </Field>
                <Field label="风险">
                  <select
                    className="input"
                    value={c.danger ?? 'low'}
                    onChange={(e) => setCp(c.id, { danger: e.target.value as Danger })}
                  >
                    {DANGERS.map((d) => (
                      <option key={d} value={d}>
                        {DANGER_TEXT[d]}
                      </option>
                    ))}
                  </select>
                </Field>
                <Button
                  variant="ghost"
                  className="mt-5 h-9 w-9 justify-center p-0"
                  onClick={() => setDraft((d) => ({ ...d, checkpoints: d.checkpoints.filter((x) => x.id !== c.id) }))}
                  aria-label="删除查验点"
                >
                  ✕
                </Button>
              </div>
              <input
                className="input mt-2 text-xs"
                placeholder="该查验点不合格时给学生的提示文案（可选）"
                value={c.advice ?? ''}
                onChange={(e) => setCp(c.id, { advice: e.target.value })}
              />
            </div>
          ))}
        </div>

        {/* 实验数据记录表：学生实验过程中按这张表记录，可手动填写或 AI 识别回填 */}
        <div>
          <div className="mb-1 flex items-center justify-between">
            <span className="text-sm text-slate-700">实验数据记录表</span>
            <Button variant="ghost" size="sm" onClick={addField}>
              添加记录项
            </Button>
          </div>
          <p className="mb-2 text-xs text-slate-500">
            学生在实验过程中按这张表留下过程数据；可关联到某个查验点。留空则由学生自主填写，
            填了「AI 识别提示」后模型可以从摄像头画面里读数回填（学生确认后保存）。
          </p>
          {draft.record_template.length === 0 && (
            <div className="empty-dashed">
              还没有记录项；不加记录项时学生端不会出现实验档案填写面板
            </div>
          )}
          <div className="space-y-2">
            {draft.record_template.map((f) => (
              <div key={f.id} className="panel p-4">
                <div className="grid gap-2 md:grid-cols-[1fr_84px_104px_1fr_32px]">
                  <Field label="记录项">
                    <input
                      className="input"
                      placeholder="如：反应温度"
                      value={f.label}
                      onChange={(e) => setField(f.id, { label: e.target.value })}
                    />
                  </Field>
                  <Field label="单位">
                    <input
                      className="input"
                      placeholder="℃"
                      value={f.unit ?? ''}
                      onChange={(e) => setField(f.id, { unit: e.target.value })}
                    />
                  </Field>
                  <Field label="类型">
                    <select
                      className="input"
                      value={f.type ?? 'text'}
                      onChange={(e) => setField(f.id, { type: e.target.value as RecordFieldType })}
                    >
                      {FIELD_TYPES.map((t) => (
                        <option key={t} value={t}>
                          {FIELD_TYPE_TEXT[t]}
                        </option>
                      ))}
                    </select>
                  </Field>
                  <Field label="关联查验点">
                    <select
                      className="input"
                      value={f.checkpoint_id ?? ''}
                      onChange={(e) => setField(f.id, { checkpoint_id: e.target.value })}
                    >
                      <option value="">不关联</option>
                      {draft.checkpoints.map((c) => (
                        <option key={c.id} value={c.id}>
                          {c.name || c.id}
                        </option>
                      ))}
                    </select>
                  </Field>
                  <Button
                    variant="ghost"
                    className="mt-5 h-9 w-9 justify-center p-0"
                    onClick={() =>
                      setDraft((d) => ({ ...d, record_template: d.record_template.filter((x) => x.id !== f.id) }))
                    }
                    aria-label="删除记录项"
                  >
                    ✕
                  </Button>
                </div>
                <div className="mt-2 grid gap-2 md:grid-cols-[1fr_auto]">
                  <input
                    className="input text-xs"
                    placeholder="AI 识别提示（如：量筒液面读数），留空表示只能手动填写"
                    value={f.ai_hint ?? ''}
                    onChange={(e) => setField(f.id, { ai_hint: e.target.value })}
                  />
                  <label className="flex items-center gap-1.5 text-xs text-slate-600">
                    <input
                      type="checkbox"
                      checked={f.required !== false}
                      onChange={(e) => setField(f.id, { required: e.target.checked })}
                    />
                    必填
                  </label>
                </div>
                {f.type === 'select' && (
                  <input
                    className="input mt-2 text-xs"
                    placeholder="可选项，用逗号分隔（如：爆鸣声,无变化）"
                    value={(f.options ?? []).join(',')}
                    onChange={(e) =>
                      setField(f.id, { options: e.target.value.split(/[,，]/).map((s) => s.trim()).filter(Boolean) })
                    }
                  />
                )}
              </div>
            ))}
          </div>
        </div>

        <div>
          <div className="mb-1 flex items-center justify-between">
            <span className="text-sm text-slate-700">危险红线</span>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => setDraft((d) => ({ ...d, danger_rules: [...d.danger_rules, { name: '', severity: 'high', desc: '' }] }))}
            >
              添加红线
            </Button>
          </div>
          {draft.danger_rules.map((r, i) => (
            <div key={`${r.name}-${i}`} className="mb-2 grid gap-2 md:grid-cols-[1fr_1fr_110px_32px]">
              <input
                className="input"
                placeholder="红线名称"
                value={r.name}
                onChange={(e) =>
                  setDraft((d) => ({ ...d, danger_rules: d.danger_rules.map((x, j) => (j === i ? { ...x, name: e.target.value } : x)) }))
                }
              />
              <input
                className="input"
                placeholder="为什么危险"
                value={r.desc}
                onChange={(e) =>
                  setDraft((d) => ({ ...d, danger_rules: d.danger_rules.map((x, j) => (j === i ? { ...x, desc: e.target.value } : x)) }))
                }
              />
              <select
                className="input"
                value={r.severity}
                onChange={(e) =>
                  setDraft((d) => ({
                    ...d,
                    danger_rules: d.danger_rules.map((x, j) => (j === i ? { ...x, severity: e.target.value as Danger } : x)),
                  }))
                }
              >
                {DANGERS.map((d) => (
                  <option key={d} value={d}>
                    {DANGER_TEXT[d]}
                  </option>
                ))}
              </select>
              <Button
                variant="ghost"
                className="h-9 w-9 justify-center p-0"
                onClick={() => setDraft((d) => ({ ...d, danger_rules: d.danger_rules.filter((_, j) => j !== i) }))}
                aria-label="删除红线"
              >
                ✕
              </Button>
            </div>
          ))}
        </div>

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

      <Modal open={!!suggest} title="模型推荐的实验设计" onClose={() => setSuggest(null)} width="max-w-3xl">
        {suggest && (
          <div className="space-y-3">
            <p className="text-xs text-slate-500">
              来源：
              {suggest.provider === 'sciencepal'
                ? 'SciencePal 平台 Agent'
                : suggest.provider === 'local_model'
                  ? '本地模型'
                  : '内置学科规则库（离线兜底）'}
              {suggest.error ? ` · ${suggest.error}` : ''}
              {(suggest.filled_by_rule?.length ?? 0) > 0 && suggest.engine === 'llm' && (
                <span className="text-warn-500">
                  {' '}
                  · 模型未给出的部分已用内置模板补齐，请按本实验实际情况修改
                </span>
              )}
              {suggest.truncated && (
                <span className="text-warn-500"> · 模型输出被截断，靠后的内容可能不完整</span>
              )}
            </p>

            {/* 1. 目标 / 说明：文本块，应用时整段替换 */}
            <section className="panel p-4">
              <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
                <span className="text-sm font-medium text-slate-900">目标 / 说明</span>
                {draft.description.trim() && (
                  <span className="text-xs text-slate-500">应用后会替换现有说明</span>
                )}
              </div>
              {suggest.objective && (
                <p className="text-sm text-slate-700">
                  <span className="text-slate-500">实验目标：</span>
                  {suggest.objective}
                </p>
              )}
              <p className="mt-1 whitespace-pre-wrap text-xs leading-relaxed text-slate-600">
                {suggest.description || '（模型没有给出说明）'}
              </p>
            </section>

            {/* 2. 操作步骤 */}
            <section className="panel p-4">
              <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
                <span className="text-sm font-medium text-slate-900">操作步骤</span>
                {draft.procedure.trim() && (
                  <span className="text-xs text-slate-500">应用后会替换现有步骤</span>
                )}
              </div>
              <p className="whitespace-pre-wrap text-xs leading-relaxed text-slate-600">
                {suggest.procedure || '（模型没有给出步骤）'}
              </p>
            </section>

            {/* 3. 实验器材：应用后整体替换（未勾选的不进表单） */}
            <section className="panel p-4">
              <div className="mb-2 flex items-center justify-between">
                <span className="text-sm font-medium text-slate-900">
                  实验器材（{pickedEquip.size}/{suggest.equipment?.length ?? 0}）
                  {draft.equipment.length > 0 && (
                    <span className="ml-1 text-xs font-normal text-slate-500">
                      · 现有 {draft.equipment.length} 项将被替换
                    </span>
                  )}
                </span>
                {(suggest.equipment?.length ?? 0) > 0 && (
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() =>
                      setPickedEquip(
                        pickedEquip.size === (suggest.equipment?.length ?? 0)
                          ? new Set()
                          : new Set((suggest.equipment ?? []).map((x) => x.id)),
                      )
                    }
                  >
                    {pickedEquip.size === (suggest.equipment?.length ?? 0) ? '全不选' : '全选'}
                  </Button>
                )}
              </div>
              <ul className="space-y-1.5">
                {(suggest.equipment ?? []).map((x) => (
                  <li key={x.id} className="flex items-start gap-2 text-sm">
                    <input
                      type="checkbox"
                      className="mt-1"
                      checked={pickedEquip.has(x.id)}
                      onChange={(e) =>
                        setPickedEquip((prev) => {
                          const next = new Set(prev)
                          if (e.target.checked) next.add(x.id)
                          else next.delete(x.id)
                          return next
                        })
                      }
                    />
                    <div className="min-w-0">
                      <span className="font-medium">{x.name}</span>
                      {x.spec && <span className="ml-1 text-xs text-slate-500">{x.spec}</span>}
                      {x.quantity && <span className="ml-1 text-xs text-slate-600">× {x.quantity}</span>}
                      {x.note && <div className="text-xs text-slate-500">{x.note}</div>}
                    </div>
                  </li>
                ))}
                {(suggest.equipment?.length ?? 0) === 0 && (
                  <li className="text-xs text-slate-500">（模型没有给出器材清单）</li>
                )}
              </ul>
            </section>

            {/* 4. 查验点：应用后整体替换（未勾选的不进表单） */}
            <section className="panel p-4">
              <div className="mb-2 flex items-center justify-between">
                <span className="text-sm font-medium text-slate-900">
                  查验点（{picked.size}/{suggest.checkpoints.length}）
                  {draft.checkpoints.length > 0 && (
                    <span className="ml-1 text-xs font-normal text-slate-500">
                      · 现有 {draft.checkpoints.length} 个将被替换
                    </span>
                  )}
                </span>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() =>
                    setPicked(
                      picked.size === suggest.checkpoints.length
                        ? new Set()
                        : new Set(suggest.checkpoints.map((c) => c.id)),
                    )
                  }
                >
                  {picked.size === suggest.checkpoints.length ? '全不选' : '全选'}
                </Button>
              </div>
              <ul className="space-y-2">
                {suggest.checkpoints.map((c) => (
                  <li key={c.id} className="flex items-start gap-2">
                    <input
                      type="checkbox"
                      className="mt-1"
                      checked={picked.has(c.id)}
                      onChange={(e) =>
                        setPicked((prev) => {
                          const next = new Set(prev)
                          if (e.target.checked) next.add(c.id)
                          else next.delete(c.id)
                          return next
                        })
                      }
                    />
                    <div className="min-w-0">
                      <div className="flex items-center gap-2 text-sm">
                        <span className="font-medium">{c.name}</span>
                        <Badge tone={c.danger === 'critical' ? 'danger' : c.danger === 'high' ? 'warn' : 'info'}>
                          {DANGER_TEXT[(c.danger ?? 'low') as Danger]}
                        </Badge>
                        {c.category && <span className="text-xs text-slate-500">{c.category}</span>}
                      </div>
                      <div className="text-xs text-slate-600">{c.criteria}</div>
                      {c.desc && <div className="text-xs text-slate-500">{c.desc}</div>}
                    </div>
                  </li>
                ))}
                {suggest.checkpoints.length === 0 && (
                  <li className="text-xs text-slate-500">（模型没有给出查验点）</li>
                )}
              </ul>
            </section>

            {/* 5. 实验数据记录表 */}
            {(suggest.record_template?.length ?? 0) > 0 && (
              <section className="panel p-4">
                <div className="mb-2 flex items-center justify-between">
                  <span className="text-sm font-medium text-slate-900">
                    实验数据记录表（{pickedFields.size}/{suggest.record_template?.length}）
                    {draft.record_template.length > 0 && (
                      <span className="ml-1 text-xs font-normal text-slate-500">
                        · 现有 {draft.record_template.length} 项将被替换
                      </span>
                    )}
                  </span>
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() =>
                      setPickedFields(
                        pickedFields.size === (suggest.record_template?.length ?? 0)
                          ? new Set()
                          : new Set((suggest.record_template ?? []).map((f) => f.id)),
                      )
                    }
                  >
                    {pickedFields.size === (suggest.record_template?.length ?? 0) ? '全不选' : '全选'}
                  </Button>
                </div>
                <ul className="space-y-1.5">
                  {(suggest.record_template ?? []).map((f) => (
                    <li key={f.id} className="flex items-start gap-2 text-sm">
                      <input
                        type="checkbox"
                        className="mt-1"
                        checked={pickedFields.has(f.id)}
                        onChange={(e) =>
                          setPickedFields((prev) => {
                            const next = new Set(prev)
                            if (e.target.checked) next.add(f.id)
                            else next.delete(f.id)
                            return next
                          })
                        }
                      />
                      <div className="min-w-0">
                        <span className="font-medium">{f.label}</span>
                        {f.unit && <span className="ml-1 text-xs text-slate-500">（{f.unit}）</span>}
                        <span className="ml-1 text-xs text-slate-500">
                          {FIELD_TYPE_TEXT[(f.type ?? 'text') as RecordFieldType]}
                          {f.required === false ? ' · 选填' : ''}
                        </span>
                        {f.ai_hint && <div className="text-xs text-slate-500">AI 识别：{f.ai_hint}</div>}
                      </div>
                    </li>
                  ))}
                </ul>
              </section>
            )}

            {suggest.danger_rules.length > 0 && (
              <Note tone="danger" title="危险红线（全部采纳，应用后替换现有红线）">
                <ul className="mt-1 space-y-0.5 text-xs text-slate-700">
                  {suggest.danger_rules.map((r) => (
                    <li key={r.name}>
                      · {r.name}：{r.desc}
                    </li>
                  ))}
                </ul>
              </Note>
            )}

            <p className="text-xs text-slate-500">
              应用后会替换当前的说明、步骤、器材、查验点与记录表；未勾选的部分保留原样。
            </p>
            <Button
              className="w-full"
              onClick={applySuggest}
              disabled={picked.size === 0 && pickedFields.size === 0 && pickedEquip.size === 0}
            >
              替换为这版内容（{picked.size} 个查验点 · {pickedFields.size} 个记录项 ·{' '}
              {pickedEquip.size} 项器材）
            </Button>
          </div>
        )}
      </Modal>
    </Modal>
  )
}
