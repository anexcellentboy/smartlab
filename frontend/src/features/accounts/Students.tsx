/** 学生管理：单个/批量添加、批量删除、启停账号、重置密码、按年级/班级筛选。 */
import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { AddStudentModal } from '@/components/AddStudentModal'
import { EditStudentModal } from '@/components/EditStudentModal'
import { BulkNote, formatBulkDelete, type BulkDeleteResult } from '@/components/BulkNote'
import { FilterBar } from '@/components/FilterBar'
import { Badge, Button, Empty, ErrorBox, PageHeader, Pagination, SkeletonRows, fmtDateTime } from '@/components/ui'
import { api, humanize } from '@/lib/api'
import { useStudents } from '@/lib/queries'
import { useSelection } from '@/lib/useSelection'
import type { StudentRow } from '@/lib/types'

const SIZE = 20

export default function Students() {
  const [page, setPage] = useState(1)
  const [q, setQ] = useState('')
  const [grade, setGrade] = useState('')
  const [className, setClassName] = useState('')
  const [adding, setAdding] = useState(false)
  const [editing, setEditing] = useState<StudentRow | null>(null)
  const [busy, setBusy] = useState(false)
  /** 操作类错误；列表本身的错误走 list.error */
  const [err, setErr] = useState<string | null>(null)
  /** 批量删除的部分成功提示（跳过原因） */
  const [note, setNote] = useState<string | null>(null)

  const params = new URLSearchParams({ page: String(page), size: String(SIZE), q })
  if (grade) params.set('grade', grade)
  if (className) params.set('class_name', className)

  const list = useStudents(params.toString())
  const client = useQueryClient()
  const rows = list.data?.items ?? []
  const total = list.data?.total ?? 0
  const sel = useSelection(rows, [page, q, grade, className])

  const toggle = async (s: StudentRow) => {
    try {
      await api.patch(`/api/teacher/students/${s.id}`, { active: !s.active })
      await client.invalidateQueries({ queryKey: ['students'] })
    } catch (e) {
      setErr(humanize(e))
    }
  }

  const removeOne = async (s: StudentRow) => {
    if (!window.confirm(`删除学生「${s.display_name}」？账号将无法登录，历史实验与复盘保留。`)) return
    try {
      await api.del(`/api/teacher/students/${s.id}`)
      await client.invalidateQueries({ queryKey: ['students'] })
    } catch (e) {
      setErr(humanize(e))
    }
  }

  const removeSelected = async () => {
    if (sel.count === 0) return
    if (!window.confirm(`删除选中的 ${sel.count} 名学生？账号将无法登录，历史实验与复盘保留。`)) return
    setBusy(true)
    try {
      const r = await api.post<BulkDeleteResult>('/api/teacher/students/batch-delete', { ids: sel.ids })
      sel.clear()
      await client.invalidateQueries({ queryKey: ['students'] })
      setNote(formatBulkDelete(r))
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setBusy(false)
    }
  }

  const resetPwd = async (s: StudentRow) => {
    // 教师只负责启停；口令重置属管理员权限（最小权限原则）
    setErr(`${s.display_name} 的密码需要系统管理员重置：管理员登录 → 账号与统计 → 该学生 → 重置密码`)
  }

  const pages = Math.max(1, Math.ceil(total / SIZE))
  const error = err ?? (list.error ? humanize(list.error) : null)

  return (
    <div className="space-y-6">
      <PageHeader
        title="学生管理"
        desc={`共 ${total} 名学生 · 学生用账号密码在网页端登录`}
        actions={
          <>
            <Button variant="danger" disabled={sel.count === 0 || busy} onClick={removeSelected}>
              删除所选{sel.count > 0 ? `（${sel.count}）` : ''}
            </Button>
            <Button onClick={() => setAdding(true)}>添加学生</Button>
          </>
        }
      />

      {error && <ErrorBox message={error} />}
      <BulkNote text={note} />

      {/* 关键词 + 年级/班级筛选：选项来自统一字典，都是学生账号上的字段 */}
      <FilterBar
        fields={[
          {
            type: 'search',
            value: q,
            placeholder: '搜索姓名 / 用户名',
            onChange: (v) => {
              setPage(1)
              setQ(v)
            },
          },
          {
            type: 'meta',
            kind: 'grade',
            value: grade,
            placeholder: '全部年级',
            onChange: (v) => {
              setPage(1)
              setGrade(v)
            },
          },
          {
            type: 'meta',
            kind: 'class',
            value: className,
            placeholder: '全部班级',
            onChange: (v) => {
              setPage(1)
              setClassName(v)
            },
          },
        ]}
        onClear={() => {
          setPage(1)
          setQ('')
          setGrade('')
          setClassName('')
        }}
      />

      <div className="card">
        {list.isLoading ? (
          <div className="p-5">
            <SkeletonRows rows={6} />
          </div>
        ) : rows.length === 0 ? (
          <Empty
            text={
              q || grade || className
                ? '没有符合搜索或年级 / 班级条件的学生'
                : '还没有学生，点右上角「添加学生」'
            }
          />
        ) : (
          <div className="table-wrap">
          <table className="table-base">
            <thead>
              <tr>
                <th className="w-8">
                  <input type="checkbox" checked={sel.allChecked} onChange={sel.toggleAll} aria-label="全选本页学生" />
                </th>
                <th>姓名</th>
                <th>用户名</th>
                <th>年级 / 班级</th>
                <th>状态</th>
                <th>设备</th>
                <th>创建时间</th>
                <th className="text-right">操作</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((s) => (
                <tr key={s.id} className={sel.has(s.id) ? 'bg-brand-500/10' : undefined}>
                  <td>
                    <input
                      type="checkbox"
                      checked={sel.has(s.id)}
                      onChange={() => sel.toggle(s.id)}
                      aria-label={`选择 ${s.display_name}`}
                    />
                  </td>
                  <td className="font-medium">{s.display_name}</td>
                  <td className="text-slate-600">{s.username}</td>
                  <td className="text-xs text-slate-600">
                    {[s.grade, s.class_name].filter(Boolean).join(' · ') || '—'}
                  </td>
                  <td>{s.active ? <Badge tone="pass">启用</Badge> : <Badge tone="unknown">停用</Badge>}</td>
                  <td>
                    {s.online ? <Badge tone="pass">在线</Badge> : <span className="text-xs text-slate-500">离线</span>}
                    {s.running_session > 0 && <span className="ml-1 text-xs text-brand-400">实验中</span>}
                  </td>
                  <td className="text-xs text-slate-500">{fmtDateTime(s.created_at)}</td>
                  <td className="text-right">
                    <Button variant="ghost" size="sm" className="mr-1" onClick={() => setEditing(s)}>
                      编辑
                    </Button>
                    <Button variant="ghost" size="sm" className="mr-1" onClick={() => resetPwd(s)}>
                      重置密码
                    </Button>
                    <Button variant="ghost" size="sm" className="mr-1" onClick={() => toggle(s)}>
                      {s.active ? '停用' : '启用'}
                    </Button>
                    <Button variant="ghost" size="sm" onClick={() => removeOne(s)}>
                      删除
                    </Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          </div>
        )}
      </div>

      {pages > 1 && (
        <Pagination page={page} total={total} pageSize={SIZE} onPage={(p) => setPage(p)} />
      )}

      <AddStudentModal
        open={adding}
        onClose={() => setAdding(false)}
        onSaved={() => {
          void client.invalidateQueries({ queryKey: ['students'] })
        }}
      />

      <EditStudentModal
        open={editing !== null}
        student={editing}
        onClose={() => setEditing(null)}
        onSaved={() => {
          void client.invalidateQueries({ queryKey: ['students'] })
        }}
      />
    </div>
  )
}
