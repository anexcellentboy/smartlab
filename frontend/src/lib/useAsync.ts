/**
 * 统一异步数据加载。
 *
 * 抽出前，Experiments / Students / Reviews / History / Users / Audit 六个页面各自手写
 * 一模一样的一套：`loading + err + load(useCallback) + useEffect`，还都漏了同一件事 ——
 * 组件卸载或依赖变化后旧请求仍会 setState（切页面时的「内存泄漏」警告就是这么来的）。
 *
 * 这里用 AbortController + alive 标记保证：
 *   - 依赖变化时旧请求被 abort，不会覆盖新结果；
 *   - 卸载后不再写 state；
 *   - 错误统一走 humanize()，页面只负责渲染。
 */
import { useCallback, useEffect, useRef, useState, type DependencyList } from 'react'
import { humanize } from '@/lib/api'

export type AsyncState<T> = {
  data: T | null
  loading: boolean
  error: string | null
  /** 重新拉取（保持 loading 态，用于「重试」按钮与操作后刷新） */
  reload: () => void
  /** 本地直接改写数据，避免操作后整表重取（可选） */
  setData: (updater: T | ((prev: T | null) => T | null)) => void
}

export function useAsync<T>(loader: (signal: AbortSignal) => Promise<T>, deps: DependencyList = []): AsyncState<T> {
  const [data, setData] = useState<T | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [tick, setTick] = useState(0)

  // loader 每次渲染都是新函数，放进 deps 会导致死循环，所以用 ref 持有最新引用
  const loaderRef = useRef(loader)
  loaderRef.current = loader

  useEffect(() => {
    const ac = new AbortController()
    let alive = true
    setLoading(true)
    loaderRef
      .current(ac.signal)
      .then((d) => {
        if (!alive) return
        setData(d)
        setError(null)
      })
      .catch((e) => {
        if (!alive || ac.signal.aborted) return
        setError(humanize(e))
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
      ac.abort()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick])

  const reload = useCallback(() => setTick((t) => t + 1), [])

  const update = useCallback((updater: T | ((prev: T | null) => T | null)) => {
    setData((prev) => (typeof updater === 'function' ? (updater as (p: T | null) => T | null)(prev) : updater))
  }, [])

  return { data, loading, error, reload, setData: update }
}
