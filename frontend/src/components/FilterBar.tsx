/**
 * 列表页筛选条。
 *
 * 抽出前 Experiments / Labs / Students / Users 四个页面各写一遍
 * 「若干字典下拉 + 清除筛选」，加一个筛选条件要改四处，漏一处就出现
 * 「筛选了但没有清除按钮」这种半成品状态。
 *
 * 这里只管排版与「有筛选才显示清除」；具体筛选状态仍留在页面，避免过度抽象。
 * 关键词（search）与字典下拉（meta）都算「已筛选」，清除按钮会一并复位；
 * 自由节点（node，如角色下拉）需要传 active 才会参与这个判断。
 */
import type { ReactNode } from 'react'
import { MetaSelect, type MetaKind } from '@/features/meta/MetaSelect'
import { SearchInput } from './SearchInput'
import { Button } from './ui'

export type FilterField =
  | {
      type: 'meta'
      kind: MetaKind
      value: string
      placeholder: string
      onChange: (v: string) => void
      /** 下拉宽度，默认 w-40 */
      width?: string
    }
  | {
      /** 关键词搜索：与 meta 一样参与「清除筛选」的自动判断 */
      type: 'search'
      value: string
      placeholder: string
      onChange: (v: string) => void
      /** 搜索框宽度，默认 w-56 */
      width?: string
    }
  | {
      type: 'node'
      node: ReactNode
      width?: string
      /** 该字段有值时是否算作「已筛选」；默认不算（自由节点由调用方用 active 覆盖） */
      active?: boolean
    }

export function FilterBar({
  fields,
  active,
  onClear,
}: {
  fields: FilterField[]
  /** 不传则按「任一 meta 字段有值」自动判断 */
  active?: boolean
  onClear: () => void
}) {
  const hasActive =
    active ??
    fields.some((f) =>
      f.type === 'meta' || f.type === 'search' ? !!f.value : f.type === 'node' ? !!f.active : false,
    )
  return (
    <div className="flex flex-wrap items-center gap-2">
      {fields.map((f, i) => (
        <div key={`${f.type}-${i}`} className={f.width ?? (f.type === 'search' ? 'w-56' : 'w-40')}>
          {f.type === 'meta' ? (
            <MetaSelect
              kind={f.kind}
              value={f.value}
              placeholder={f.placeholder}
              allowAdd={false}
              onChange={f.onChange}
            />
          ) : f.type === 'search' ? (
            <SearchInput value={f.value} placeholder={f.placeholder} onChange={f.onChange} className="w-full" />
          ) : (
            f.node
          )}
        </div>
      ))}
      {hasActive && (
        <Button variant="ghost" size="sm" onClick={onClear}>
          清除筛选
        </Button>
      )}
    </div>
  )
}
