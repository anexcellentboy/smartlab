/**
 * 统一字典下拉：年级 / 班级 / 科目。
 *
 * 选项存在后端的 metaoption 表里（教师与管理员都能在下拉里「+ 新增」），
 * 这样不会出现「高一 / 高1 / 高一（1）」三种写法并存。
 * 业务表里存的仍是字符串：选项被删掉后，历史值依然能显示（见 extra 选项）。
 */
import { useEffect, useState } from 'react'
import { api, humanize } from '@/lib/api'
import { Button } from '@/components/ui'

export type MetaKind = 'grade' | 'class' | 'subject'

export interface MetaOption {
  id: number
  kind: MetaKind
  name: string
}

const LABEL: Record<MetaKind, string> = { grade: '年级', class: '班级', subject: '科目' }
const HINT: Record<MetaKind, string> = { grade: '如：高一', class: '如：1班', subject: '如：化学' }

// 一次会话内缓存，避免每个下拉都打一次接口；新增后同步更新
const cache = new Map<MetaKind, MetaOption[]>()
const inflight = new Map<MetaKind, Promise<MetaOption[]>>()

export async function loadMetaOptions(kind: MetaKind): Promise<MetaOption[]> {
  const hit = cache.get(kind)
  if (hit) return hit
  const running = inflight.get(kind)
  if (running) return running
  const p = api
    .get<{ items: MetaOption[] }>(`/api/meta/options?kind=${kind}`)
    .then((r) => {
      cache.set(kind, r.items)
      return r.items
    })
    .finally(() => inflight.delete(kind))
  inflight.set(kind, p)
  return p
}

function useOptions(kind: MetaKind): [MetaOption[], (list: MetaOption[]) => void] {
  const [items, setItems] = useState<MetaOption[]>(cache.get(kind) ?? [])
  useEffect(() => {
    let alive = true
    void loadMetaOptions(kind)
      .then((list) => {
        if (alive) setItems(list)
      })
      .catch(() => {
        /* 字典拉不到不影响主流程，页面后续请求会暴露真正的错误 */
      })
    return () => {
      alive = false
    }
  }, [kind])
  return [items, setItems]
}

async function addOption(kind: MetaKind, name: string): Promise<MetaOption | null> {
  try {
    const r = await api.post<{ option: MetaOption }>('/api/meta/options', { kind, name })
    return r.option
  } catch (e) {
    window.alert(humanize(e))
    return null
  }
}

function askName(kind: MetaKind): string {
  return (window.prompt(`新增${LABEL[kind]}（${HINT[kind]}）`) || '').trim()
}

/** 单选：用于学生年级/班级、教师科目、实验年级/科目 */
export function MetaSelect({
  kind,
  value,
  onChange,
  placeholder = '未设置',
  allowAdd = true,
  disabled,
  id,
}: {
  kind: MetaKind
  value: string
  onChange: (v: string) => void
  placeholder?: string
  allowAdd?: boolean
  disabled?: boolean
  id?: string
}) {
  const [items, setItems] = useOptions(kind)
  const [busy, setBusy] = useState(false)

  const add = async () => {
    const name = askName(kind)
    if (!name) return
    setBusy(true)
    const option = await addOption(kind, name)
    setBusy(false)
    if (!option) return
    const list = items.some((i) => i.name === option.name) ? items : [...items, option]
    cache.set(kind, list)
    setItems(list)
    onChange(option.name)
  }

  return (
    <div className="flex items-center gap-1">
      <select
        id={id}
        className="input flex-1"
        value={value}
        disabled={disabled}
        onChange={(e) => onChange(e.target.value)}
      >
        <option value="">{placeholder}</option>
        {items.map((o) => (
          <option key={o.id} value={o.name}>
            {o.name}
          </option>
        ))}
        {/* 历史值不在字典里（选项被删过）也要能显示出来，不能悄悄变成空 */}
        {value && !items.some((i) => i.name === value) && <option value={value}>{value}</option>}
      </select>
      {allowAdd && (
        <Button variant="ghost" size="sm" type="button" loading={busy} onClick={add}>
          + 新增
        </Button>
      )}
    </div>
  )
}

/** 多选：用于实验室科目（一间实验室可由多科共用） */
export function MetaMultiSelect({
  kind,
  value,
  onChange,
  allowAdd = true,
  emptyText = '未标注科目',
}: {
  kind: MetaKind
  value: string[]
  onChange: (v: string[]) => void
  allowAdd?: boolean
  emptyText?: string
}) {
  const [items, setItems] = useOptions(kind)
  const [busy, setBusy] = useState(false)

  const toggle = (name: string) =>
    onChange(value.includes(name) ? value.filter((x) => x !== name) : [...value, name])

  const add = async () => {
    const name = askName(kind)
    if (!name) return
    setBusy(true)
    const option = await addOption(kind, name)
    setBusy(false)
    if (!option) return
    const list = items.some((i) => i.name === option.name) ? items : [...items, option]
    cache.set(kind, list)
    setItems(list)
    if (!value.includes(option.name)) onChange([...value, option.name])
  }

  const names = [...items.map((o) => o.name), ...value.filter((v) => !items.some((o) => o.name === v))]

  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {names.length === 0 && <span className="text-xs text-slate-500">{emptyText}</span>}
      {names.map((name) => {
        const on = value.includes(name)
        return (
          <button
            key={name}
            type="button"
            onClick={() => toggle(name)}
            className={`chip cursor-pointer ${
              on ? 'border-brand-500 bg-brand-500/15 text-brand-400' : 'text-slate-500'
            }`}
          >
            {name}
          </button>
        )
      })}
      {allowAdd && (
        <Button variant="ghost" size="sm" type="button" loading={busy} onClick={add}>
          + 新增
        </Button>
      )}
    </div>
  )
}
