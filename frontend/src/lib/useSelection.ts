/**
 * 表格勾选状态。
 *
 * 抽出前 Students / Users 各写一遍：selected 集合、全选、翻页或切筛选时清空。
 * 「清空」这条最容易漏 —— 漏了就会在翻页后把看不见的行一起删掉。
 */
import { useCallback, useEffect, useMemo, useState } from 'react'

export type Selection = {
  /** 勾选数量 */
  count: number
  /** 勾选的 id 数组（批量接口直接用） */
  ids: number[]
  has: (id: number) => boolean
  toggle: (id: number) => void
  /** 全选/取消全选当前页 */
  toggleAll: () => void
  clear: () => void
  /** 当前页是否已全选（用于表头 checkbox） */
  allChecked: boolean
}

export function useSelection<T extends { id: number }>(
  rows: T[],
  /** 依赖变化时清空勾选：翻页、搜索、切筛选 */
  resetKeys: unknown[] = [],
): Selection {
  const [selected, setSelected] = useState<Set<number>>(() => new Set())
  // 用字符串做依赖，避免调用方每次渲染都传新数组导致 effect 反复执行
  const key = resetKeys.map((k) => String(k)).join('|')

  useEffect(() => {
    setSelected(new Set())
  }, [key])

  const has = useCallback((id: number) => selected.has(id), [selected])

  const toggle = useCallback((id: number) => {
    setSelected((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }, [])

  const allChecked = rows.length > 0 && rows.every((r) => selected.has(r.id))

  const toggleAll = useCallback(() => {
    setSelected((prev) => {
      if (rows.length > 0 && rows.every((r) => prev.has(r.id))) return new Set()
      return new Set(rows.map((r) => r.id))
    })
  }, [rows])

  const clear = useCallback(() => setSelected(new Set()), [])

  const ids = useMemo(() => [...selected], [selected])

  return { count: selected.size, ids, has, toggle, toggleAll, clear, allChecked }
}
