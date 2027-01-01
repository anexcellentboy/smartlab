/**
 * 系统运维页的数据编排：3 秒轮询快照 + 统一的「执行动作 → 提示 → 刷新」流程。
 *
 * 抽成 hook 的原因：端口/防火墙/模型 API/音频 API 四个面板都要「按一下、
 * 显示结果、刷新状态」，写在页面里会让每个面板各自维护 busy/toast，互相盖掉。
 */
import { useCallback, useEffect, useState } from 'react'
import { ApiError, api, humanize } from '@/lib/api'
import type { SystemStatus } from '@/features/admin/system/types'

export function useSystemStatus() {
  const [data, setData] = useState<SystemStatus | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [toast, setToast] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [manual, setManual] = useState<string | null>(null)

  const load = useCallback(async (quiet = false) => {
    try {
      const s = await api.get<SystemStatus>('/api/admin/system/status')
      setData(s)
      setErr(null)
    } catch (e) {
      if (!quiet) setErr(humanize(e))
    }
  }, [])

  useEffect(() => {
    void load()
    // 轮询：状态徽标要能反映「模型服务刚启动/刚挂掉」
    const t = window.setInterval(() => void load(true), 3000)
    return () => window.clearInterval(t)
  }, [load])

  useEffect(() => {
    if (!toast) return
    const t = window.setTimeout(() => setToast(null), 4000)
    return () => window.clearTimeout(t)
  }, [toast])

  const act = useCallback(
    async (key: string, fn: () => Promise<unknown>, okText: string) => {
      setBusy(key)
      setManual(null)
      try {
        await fn()
        setToast(okText)
        await load(true)
      } catch (e) {
        // 防火墙失败时后端会带回 manual 命令，直接展示，别让用户去搜 netsh 语法
        if (e instanceof ApiError && Array.isArray(e.details)) {
          const d = e.details[0] as { manual?: string } | undefined
          if (d?.manual) setManual(d.manual)
        }
        setToast(humanize(e))
      } finally {
        setBusy(null)
      }
    },
    [load],
  )

  return { data, err, toast, setToast, busy, manual, setManual, load, act }
}
