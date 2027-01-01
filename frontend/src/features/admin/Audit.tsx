/** 审计日志 + 死信任务（失败的后台任务可重试）。 */
import { useState } from 'react'
import { Badge, Button, Empty, ErrorBox, Note, PageHeader, Pagination, SkeletonRows, fmtDateTime } from '@/components/ui'
import { api } from '@/lib/api'
import type { Paged } from '@/lib/types'
import { useAsync } from '@/lib/useAsync'

type AuditRow = { id: number; actor: string; action: string; target: string; meta: Record<string, unknown>; created_at: string }
type DeadJob = { id: number; kind: string; attempts: number; error: string; payload: Record<string, unknown> }

const SIZE = 30

export default function AdminAudit() {
  const [page, setPage] = useState(1)

  const { data, loading, error, reload } = useAsync(async (signal) => {
    const [audit, jobs] = await Promise.all([
      api.get<Paged<AuditRow>>(`/api/admin/audit?page=${page}&size=${SIZE}`, { signal }),
      api.get<{ items: DeadJob[] }>('/api/admin/jobs/dead', { signal }),
    ])
    return { rows: audit.items, total: audit.total, jobs: jobs.items }
  }, [page])

  const rows = data?.rows ?? []
  const jobs = data?.jobs ?? []
  const total = data?.total ?? 0

  const retry = async (j: DeadJob) => {
    await api.post(`/api/admin/jobs/${j.id}/retry`).catch(() => undefined)
    reload()
  }

  if (loading)
    return (
      <div className="space-y-6">
        <PageHeader title="审计日志" desc="账号变更、实验发布等敏感操作全部留痕" />
        <SkeletonRows rows={8} />
      </div>
    )
  if (error) return <ErrorBox message={error} onRetry={reload} />

  return (
    <div className="space-y-6">
      <PageHeader title="审计日志" desc={`账号变更、实验发布等敏感操作全部留痕 · 共 ${total} 条`} />

      {jobs.length > 0 && (
        <Note tone="danger" title={`死信任务（${jobs.length}）`}>
          <ul className="mt-1.5 space-y-1.5">
            {jobs.map((j) => (
              <li key={j.id} className="flex items-center justify-between gap-2">
                <span className="min-w-0 truncate text-slate-700">
                  #{j.id} {j.kind} · 尝试 {j.attempts} 次 · <span className="text-danger-500">{j.error}</span>
                </span>
                <Button variant="ghost" size="sm" className="shrink-0" onClick={() => void retry(j)}>
                  重试
                </Button>
              </li>
            ))}
          </ul>
        </Note>
      )}

      <div className="card">
        {rows.length === 0 ? (
          <Empty text="暂无审计记录" />
        ) : (
          <div className="table-wrap">
            <table className="table-base">
              <thead>
                <tr>
                  <th>时间</th>
                  <th>操作人</th>
                  <th>动作</th>
                  <th>对象</th>
                  <th>详情</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.id}>
                    <td className="num whitespace-nowrap text-xs text-slate-500">{fmtDateTime(r.created_at)}</td>
                    <td>{r.actor}</td>
                    <td>
                      <Badge tone={r.action.includes('delete') || r.action.includes('toggle') ? 'warn' : 'info'}>
                        {r.action}
                      </Badge>
                    </td>
                    <td className="text-xs text-slate-600">{r.target}</td>
                    <td
                      className="num max-w-md truncate text-xs text-slate-500"
                      title={JSON.stringify(r.meta)}
                    >
                      {Object.entries(r.meta ?? {})
                        .map(([k, v]) => `${k}=${String(v)}`)
                        .join(' · ') || '—'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {total > SIZE && (
        <Pagination page={page} total={total} pageSize={SIZE} onPage={(p) => setPage(p)} />
      )}
    </div>
  )
}
