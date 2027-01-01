/** 服务端口面板：改端口 / 监听范围，并在失焦时校验可用性。 */
import { useEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui'
import { api, humanize } from '@/lib/api'
import type { SystemStatus } from '@/features/admin/system/types'

export function PortPanel({
  data,
  busy,
  act,
}: {
  data: SystemStatus
  busy: string | null
  act: (key: string, fn: () => Promise<unknown>, okText: string) => Promise<void>
}) {
  const [port, setPort] = useState(String(data.port.settings.port))
  const [scope, setScope] = useState<'local' | 'lan'>(data.port.settings.scope)
  const [hint, setHint] = useState<{ free: boolean; note: string } | null>(null)
  const dirty = useRef(false)

  useEffect(() => {
    if (dirty.current) return
    setPort(String(data.port.settings.port))
    setScope(data.port.settings.scope)
  }, [data.port.settings.port, data.port.settings.scope])

  const check = async (p: string, s: 'local' | 'lan') => {
    const n = Number(p)
    if (!Number.isInteger(n) || n < 1024 || n > 65535) {
      setHint({ free: false, note: '端口需在 1024-65535 之间' })
      return
    }
    try {
      const r = await api.get<{ free: boolean; suggested: string; owner: string; reserved: boolean }>(
        `/api/admin/system/port/check?port=${n}&scope=${s}`,
      )
      if (r.reserved) setHint({ free: false, note: '该端口被模型 API 服务保留' })
      else if (r.free) setHint({ free: true, note: '可用' })
      else
        setHint({
          free: false,
          note: `已被占用${r.owner ? `（${r.owner}）` : ''}${r.suggested ? `，建议 ${r.suggested}` : ''}`,
        })
    } catch (e) {
      setHint({ free: false, note: humanize(e) })
    }
  }

  return (
    <section className="card p-5">
      <h2 className="section-title mb-3">服务端口</h2>
      <div className="space-y-3">
        <label className="label">
          端口
          <input
            className="input mt-1 w-32 font-mono"
            value={port}
            inputMode="numeric"
            onChange={(e) => {
              dirty.current = true
              setPort(e.target.value.replace(/\D/g, '').slice(0, 5))
              setHint(null)
            }}
            onBlur={() => void check(port, scope)}
          />
        </label>
        {hint && (
          <p className={`text-xs ${hint.free ? 'text-ok-400' : 'text-danger-500'}`}>{hint.note}</p>
        )}

        <div className="text-xs text-slate-600">
          允许访问范围
          <div className="mt-1 flex flex-col gap-1">
            <label className="flex items-center gap-2">
              <input
                type="radio"
                checked={scope === 'local'}
                onChange={() => {
                  dirty.current = true
                  setScope('local')
                  setHint(null)
                }}
              />
              仅本机（127.0.0.1）· 其他设备无法连接
            </label>
            <label className="flex items-center gap-2">
              <input
                type="radio"
                checked={scope === 'lan'}
                onChange={() => {
                  dirty.current = true
                  setScope('lan')
                  setHint(null)
                }}
              />
              局域网（0.0.0.0）· 学生平板可连接
            </label>
          </div>
        </div>

        <Button
          size="sm"
          disabled={busy !== null}
          onClick={() =>
            void act(
              'save',
              () => api.post('/api/admin/system/port', { port: Number(port), scope }),
              '设置已保存；端口或监听范围变化需重启服务生效',
            ).then(() => {
              dirty.current = false
            })
          }
        >
          保存设置
        </Button>

        <div className="rounded-sm bg-ink-700 p-2 text-xs text-slate-500">
          当前生效：{data.port.current.host}:{data.port.current.port}
          {data.port.current.port !== Number(port) && ' · 与设置不一致，重启后生效'}
        </div>
      </div>
    </section>
  )
}
