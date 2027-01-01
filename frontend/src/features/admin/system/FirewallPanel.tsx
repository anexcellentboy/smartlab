/** 防火墙与访问地址面板：一键放行 + 学生该访问的局域网地址。 */
import { Badge, Button } from '@/components/ui'
import { api } from '@/lib/api'
import type { SystemStatus } from '@/features/admin/system/types'

export function FirewallPanel({
  data,
  busy,
  act,
}: {
  data: SystemStatus
  busy: string | null
  act: (key: string, fn: () => Promise<unknown>, okText: string) => Promise<void>
}) {
  const fw = data.port.firewall
  const ips = data.port.ports.lan_ips
  return (
    <section className="card p-5">
      <div className="mb-3 flex items-center justify-between">
        <h2 className="section-title">防火墙</h2>
        <Badge tone={fw.exists ? 'ok' : 'danger'}>{fw.exists ? '已放行' : '未放行'}</Badge>
      </div>
      <p className="text-xs text-slate-600">
        规则 <code className="font-mono text-slate-700">{fw.rule}</code>
        {fw.firewall_on === false && ' · 系统防火墙当前为关闭状态'}
        {fw.note && ` · ${fw.note}`}
      </p>
      <div className="mt-3 flex flex-wrap gap-2">
        <Button
          size="sm"
          disabled={busy !== null || fw.exists}
          onClick={() => void act('fwopen', () => api.post('/api/admin/system/firewall/open'), '已放行端口')}
        >
          {busy === 'fwopen' ? '等待授权…' : '一键放行'}
        </Button>
        <Button
          variant="ghost"
          size="sm"
          disabled={busy !== null || !fw.exists}
          onClick={() => void act('fwclose', () => api.post('/api/admin/system/firewall/close'), '已撤销放行')}
        >
          撤销放行
        </Button>
      </div>
      <p className="mt-2 text-xs text-slate-500">
        放行会弹出管理员授权（UAC）。规则只作用于「专用/域」网络 ——
        教室网络若被识别为「公用」，请在防火墙里手动勾选。
      </p>

      <h3 className="mb-1 mt-4 text-xs font-medium text-slate-700">学生端访问地址</h3>
      {ips.length === 0 ? (
        <p className="text-xs text-slate-500">未检测到局域网地址（请确认已连接网线或 Wi-Fi）</p>
      ) : (
        <ul className="space-y-0.5 font-mono text-xs text-brand-600">
          {ips.map((ip) => (
            <li key={ip}>
              http://{ip}:{data.port.settings.port}
            </li>
          ))}
        </ul>
      )}
      {(!fw.exists || data.port.settings.scope === 'local') && (
        <p className="mt-1 text-xs text-warn-500">
          ⚠ 当前 {data.port.settings.scope === 'local' ? '仅监听本机' : '端口未放行'}，上面的地址学生打不开。
        </p>
      )}
    </section>
  )
}
