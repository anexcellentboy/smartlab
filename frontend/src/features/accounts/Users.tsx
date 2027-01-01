/** 顶级管理员：统计概览 + 教师/学生账号全生命周期（含批量新建/删除、年级/班级/科目）。 */
import { useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { BulkCreateUsersModal } from '@/components/BulkCreateUsersModal'
import { AdminPermissionsModal } from '@/components/AdminPermissionsModal'
import { BatchEditUsersModal } from '@/components/BatchEditUsersModal'
import { EditUserModal } from '@/components/EditUserModal'
import { BulkNote, formatBulkDelete, type BulkDeleteResult } from '@/components/BulkNote'
import { FilterBar } from '@/components/FilterBar'
import { MetaSelect } from '@/features/meta/MetaSelect'
import { Badge, Button, Empty, ErrorBox, Field, Modal, PageHeader, Pagination, SkeletonRows, Stat, fmtDateTime } from '@/components/ui'
import { isSuperAdmin } from '@/lib/adminPerms'
import { api, humanize } from '@/lib/api'
import { useUsers } from '@/lib/queries'
import { useSelection } from '@/lib/useSelection'
import type { AdminStats, Role, User } from '@/lib/types'
import { useAuth } from '@/features/auth/authStore'

const ROLE_TEXT: Record<Role, string> = {
  admin: '管理员', teacher: '教师', student: '学生',
}

const EMPTY_FORM = {
  username: '', password: '', display_name: '', role: 'teacher' as Role,
  grade: '', class_name: '', subject: '', teacher_id: '' as string,
}

const SIZE = 20

export default function AdminUsers() {
  const me = useAuth((s) => s.user)
  const [role, setRole] = useState<Role | ''>('')
  const [q, setQ] = useState('')
  const [page, setPage] = useState(1)
  /** 操作类错误；列表本身的错误走 data.error */
  const [err, setErr] = useState<string | null>(null)
  /** 批量删除的部分成功提示 */
  const [note, setNote] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  const [form, setForm] = useState({ ...EMPTY_FORM })
  /** 列表筛选：空串表示全部 */
  const [fGrade, setFGrade] = useState('')
  const [fClass, setFClass] = useState('')
  const [fSubject, setFSubject] = useState('')
  const [bulkOpen, setBulkOpen] = useState(false)
  const [batchOpen, setBatchOpen] = useState(false)
  const [editing, setEditing] = useState<User | null>(null)
  /** 正在配置权限的普通管理员（null 表示弹窗关闭） */
  const [permissionTarget, setPermissionTarget] = useState<User | null>(null)
  const superAdmin = isSuperAdmin(me)
  /** 新建/编辑时供「所属教师」下拉使用 */
  const [teachers, setTeachers] = useState<{ id: number; display_name: string }[]>([])
  const [teacherLoadErr, setTeacherLoadErr] = useState(false)

  useEffect(() => {
    if (creating) {
      setTeacherLoadErr(false)
      void api
        .get<{ items: { id: number; display_name: string }[] }>('/api/admin/users?role=teacher&size=100')
        .then((r) => setTeachers(r.items ?? []))
        .catch(() => {
          setTeachers([])
          setTeacherLoadErr(true)
        })
    }
  }, [creating])

  const params = new URLSearchParams({ page: String(page), size: String(SIZE), q })
  if (role) params.set('role', role)
  if (fGrade) params.set('grade', fGrade)
  if (fClass) params.set('class_name', fClass)
  if (fSubject) params.set('subject', fSubject)

  const list = useUsers(params.toString())
  const statsQuery = useQuery({
    queryKey: ['admin', 'stats'],
    queryFn: () => api.get<AdminStats>('/api/admin/stats'),
  })
  const client = useQueryClient()
  const stats = statsQuery.data ?? null
  const rows = list.data?.items ?? []
  const total = list.data?.total ?? 0
  const sel = useSelection(rows, [page, role, q, fGrade, fClass, fSubject])

  const create = async () => {
    try {
      // 未选老师时不传该字段，避免后端按空串解析报错
      const payload: Record<string, unknown> = {
        username: form.username,
        password: form.password,
        display_name: form.display_name,
        role: form.role,
        grade: form.grade,
        class_name: form.class_name,
        subject: form.subject,
      }
      if (form.teacher_id) payload.teacher_id = Number(form.teacher_id)
      await api.post('/api/admin/users', payload)
      setCreating(false)
      setForm({ ...EMPTY_FORM })
      await client.invalidateQueries({ queryKey: ['users'] })
      await client.invalidateQueries({ queryKey: ['admin', 'stats'] })
    } catch (e) {
      setErr(humanize(e))
    }
  }

  const resetPwd = async (u: User) => {
    const pwd = window.prompt(`为 ${u.display_name} 设置新密码（至少 8 位）`)
    if (!pwd) return
    try {
      await api.patch(`/api/admin/users/${u.id}`, { password: pwd })
      setErr(null)
      window.alert('已重置；该账号所有设备需重新登录')
    } catch (e) {
      setErr(humanize(e))
    }
  }

  const toggle = async (u: User) => {
    try {
      await api.patch(`/api/admin/users/${u.id}`, { active: !u.active })
      await client.invalidateQueries({ queryKey: ['users'] })
    } catch (e) {
      setErr(humanize(e))
    }
  }

  const remove = async (u: User) => {
    if (!window.confirm(`删除账号「${u.display_name}」？账号将无法登录，历史实验数据会保留。`)) return
    try {
      await api.del(`/api/admin/users/${u.id}`)
      await client.invalidateQueries({ queryKey: ['users'] })
    } catch (e) {
      setErr(humanize(e))
    }
  }

  const removeSelected = async () => {
    if (sel.count === 0) return
    if (!window.confirm(`删除选中的 ${sel.count} 个账号？账号将无法登录，历史实验数据会保留。`)) return
    try {
      const r = await api.post<BulkDeleteResult>('/api/admin/users/batch-delete', { ids: sel.ids })
      sel.clear()
      await client.invalidateQueries({ queryKey: ['users'] })
      setNote(formatBulkDelete(r))
    } catch (e) {
      setErr(humanize(e))
    }
  }

  const pages = Math.max(1, Math.ceil(total / SIZE))
  const error = err ?? (list.error ? humanize(list.error) : null)

  return (
    <div className="space-y-6">
      <PageHeader
        title="账号与统计"
        desc={
          superAdmin
            ? '超级管理员：管理全部账号、配置普通管理员权限、查看系统运行数据'
            : '管理员：管理教师与学生账号（支持批量新建/删除）、查看系统运行数据'
        }
        actions={
          <>
            <Button variant="ghost" onClick={() => setBulkOpen(true)}>
              批量新建
            </Button>
            <Button variant="danger" disabled={sel.count === 0} onClick={removeSelected}>
              删除所选{sel.count > 0 ? `（${sel.count}）` : ''}
            </Button>
            <Button variant="ghost" disabled={sel.count === 0} onClick={() => setBatchOpen(true)}>
              批量设置{sel.count > 0 ? `（${sel.count}）` : ''}
            </Button>
            <Button onClick={() => setCreating(true)}>新建账号</Button>
          </>
        }
      />

      {stats && (
        <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-7">
          <Stat label="教师" value={stats.teachers} unit="人" />
          <Stat label="学生" value={stats.students} unit="人" />
          <Stat label="管理员" value={stats.admins} unit="人" />
          <Stat label="实验" value={stats.experiments} unit="个" />
          <Stat label="实验课" value={stats.sessions} unit="节" />
          <Stat label="进行中" value={stats.live_sessions} unit="节" tone={stats.live_sessions ? 'brand' : 'plain'} />
          <Stat label="危险告警" value={stats.alerts} unit="条" tone={stats.alerts ? 'danger' : 'plain'} />
        </div>
      )}

      {error && <ErrorBox message={error} />}
      <BulkNote text={note} />

      <FilterBar
        active={!!(q || role || fGrade || fClass || fSubject)}
        fields={[
          {
            type: 'search',
            value: q,
            placeholder: '搜索用户名 / 姓名',
            onChange: (v) => {
              setPage(1)
              setQ(v)
            },
          },
          {
            type: 'node',
            width: 'w-32',
            active: !!role,
            node: (
              <select
                className="input"
                value={role}
                aria-label="按角色筛选"
                onChange={(e) => {
                  setPage(1)
                  setRole(e.target.value as Role | '')
                }}
              >
                <option value="">全部角色</option>
                <option value="teacher">教师</option>
                <option value="student">学生</option>
                <option value="admin">管理员</option>
              </select>
            ),
          },
          {
            type: 'meta',
            kind: 'grade',
            value: fGrade,
            placeholder: '全部年级',
            width: 'w-36',
            onChange: (v) => {
              setPage(1)
              setFGrade(v)
            },
          },
          {
            type: 'meta',
            kind: 'class',
            value: fClass,
            placeholder: '全部班级',
            width: 'w-36',
            onChange: (v) => {
              setPage(1)
              setFClass(v)
            },
          },
          {
            type: 'meta',
            kind: 'subject',
            value: fSubject,
            placeholder: '全部科目',
            width: 'w-36',
            onChange: (v) => {
              setPage(1)
              setFSubject(v)
            },
          },
        ]}
        onClear={() => {
          setPage(1)
          setQ('')
          setRole('')
          setFGrade('')
          setFClass('')
          setFSubject('')
        }}
      />
      <span className="text-xs text-slate-500">共 {total} 个账号</span>

      <div className="card">
        {list.isLoading ? (
          <div className="p-5">
            <SkeletonRows rows={6} />
          </div>
        ) : rows.length === 0 ? (
          <Empty text="没有匹配的账号" />
        ) : (
          <div className="table-wrap">
            <table className="table-base">
            <thead>
              <tr>
                <th className="w-8">
                  <input type="checkbox" checked={sel.allChecked} onChange={sel.toggleAll} aria-label="全选本页账号" />
                </th>
                <th>姓名</th>
                <th>用户名</th>
                <th>角色</th>
                <th>年级 / 班级</th>
                <th>科目</th>
                <th>所属教师</th>
                <th>状态</th>
                <th>创建时间</th>
                <th className="text-right">操作</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((u) => (
                <tr key={u.id} className={sel.has(u.id) ? 'bg-brand-500/10' : undefined}>
                  <td>
                    <input
                      type="checkbox"
                      checked={sel.has(u.id)}
                      onChange={() => sel.toggle(u.id)}
                      aria-label={`选择 ${u.display_name}`}
                    />
                  </td>
                  <td className="font-medium">{u.display_name}</td>
                  <td className="text-slate-600">{u.username}</td>
                  <td>
                    {u.role === 'admin' ? (
                      <span className="inline-flex items-center gap-1.5">
                        {ROLE_TEXT[u.role]}
                        {u.is_super && <Badge tone="info">超级</Badge>}
                      </span>
                    ) : (
                      ROLE_TEXT[u.role]
                    )}
                  </td>
                  <td className="text-xs text-slate-600">
                    {[u.grade, u.class_name].filter(Boolean).join(' · ') || '—'}
                  </td>
                  <td className="text-xs text-slate-600">{u.subject || '—'}</td>
                  <td className="text-xs text-slate-500">{u.teacher_name ?? '—'}</td>
                  <td>{u.active ? <Badge tone="pass">启用</Badge> : <Badge tone="unknown">停用</Badge>}</td>
                  <td className="text-xs text-slate-500">{fmtDateTime(u.created_at)}</td>
                  <td className="text-right whitespace-nowrap">
                    {u.role === 'admin' ? (
                      superAdmin ? (
                        <>
                          {!u.is_super && (
                            <Button
                              variant="ghost"
                              size="sm"
                              className="mr-1"
                              onClick={() => setPermissionTarget(u)}
                            >
                              权限
                            </Button>
                          )}
                          <Button variant="ghost" size="sm" className="mr-1" onClick={() => setEditing(u)}>
                            编辑
                          </Button>
                          <Button variant="ghost" size="sm" className="mr-1" onClick={() => resetPwd(u)}>
                            重置密码
                          </Button>
                          <Button
                            variant="ghost"
                            size="sm"
                            className="mr-1"
                            onClick={() => toggle(u)}
                            disabled={u.id === me?.id}
                          >
                            {u.active ? '停用' : '启用'}
                          </Button>
                          <Button variant="ghost" size="sm" onClick={() => remove(u)} disabled={u.id === me?.id}>
                            删除
                          </Button>
                        </>
                      ) : u.id === me?.id ? (
                        <Button variant="ghost" size="sm" onClick={() => setEditing(u)}>
                          编辑
                        </Button>
                      ) : (
                        <span className="pr-1 text-xs text-slate-400">—</span>
                      )
                    ) : (
                      <>
                        <Button variant="ghost" size="sm" className="mr-1" onClick={() => setEditing(u)}>
                          编辑
                        </Button>
                        <Button variant="ghost" size="sm" className="mr-1" onClick={() => resetPwd(u)}>
                          重置密码
                        </Button>
                        <Button variant="ghost" size="sm" className="mr-1" onClick={() => toggle(u)} disabled={u.id === me?.id}>
                          {u.active ? '停用' : '启用'}
                        </Button>
                        <Button variant="ghost" size="sm" onClick={() => remove(u)} disabled={u.id === me?.id}>
                          删除
                        </Button>
                      </>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          </div>
        )}
      </div>

      {pages > 1 && (
        <Pagination
          page={page}
          total={total}
          pageSize={SIZE}
          onPage={(p) => setPage(p)}
        />
      )}

      <Modal open={creating} title="新建账号" onClose={() => setCreating(false)}>
        <div className="space-y-3">
          <Field label="姓名" htmlFor="a-name">
            <input
              id="a-name"
              className="input"
              value={form.display_name}
              onChange={(e) => setForm({ ...form, display_name: e.target.value })}
            />
          </Field>
          <div className="grid grid-cols-2 gap-3">
            <Field label="用户名" htmlFor="a-user">
              <input
                id="a-user"
                className="input"
                value={form.username}
                onChange={(e) => setForm({ ...form, username: e.target.value })}
              />
            </Field>
            <Field label="角色" htmlFor="a-role">
              <select
                id="a-role"
                className="input"
                value={form.role}
                onChange={(e) => setForm({ ...form, role: e.target.value as Role })}
              >
                <option value="teacher">教师</option>
                <option value="student">学生</option>
                {superAdmin && <option value="admin">管理员</option>}
              </select>
            </Field>
          </div>
          {/* 教学属性：学生填年级/班级/所属教师，教师填科目 */}
          {form.role === 'student' ? (
            <>
              <div className="grid grid-cols-2 gap-3">
                <Field label="年级（可选）" htmlFor="a-grade">
                  <MetaSelect
                    id="a-grade"
                    kind="grade"
                    value={form.grade}
                    onChange={(v) => setForm({ ...form, grade: v })}
                  />
                </Field>
                <Field label="班级（可选）" htmlFor="a-class">
                  <MetaSelect
                    id="a-class"
                    kind="class"
                    value={form.class_name}
                    onChange={(v) => setForm({ ...form, class_name: v })}
                  />
                </Field>
              </div>
              <Field label="所属教师（可选）" htmlFor="a-teacher">
                <select
                  id="a-teacher"
                  className="input"
                  value={form.teacher_id}
                  onChange={(e) => setForm({ ...form, teacher_id: e.target.value })}
                >
                  <option value="">未分配</option>
                  {teachers.map((t) => (
                    <option key={t.id} value={String(t.id)}>
                      {t.display_name}
                    </option>
                  ))}
                </select>
                {teacherLoadErr && (
                  <p className="mt-1 text-xs text-danger-500">
                    教师列表加载失败，请关闭弹窗重试（或刷新页面）
                  </p>
                )}
              </Field>
            </>
          ) : form.role === 'teacher' ? (
            <Field label="科目（可选）" htmlFor="a-subject">
              <MetaSelect
                id="a-subject"
                kind="subject"
                value={form.subject}
                onChange={(v) => setForm({ ...form, subject: v })}
              />
            </Field>
          ) : null}
          <Field label="初始密码（至少 8 位）" htmlFor="a-pwd">
            <input
              id="a-pwd"
              className="input"
              value={form.password}
              onChange={(e) => setForm({ ...form, password: e.target.value })}
            />
          </Field>
          <Button
            className="w-full"
            disabled={!form.username || form.password.length < 8}
            onClick={create}
          >
            创建
          </Button>
        </div>
      </Modal>

      <BulkCreateUsersModal
        open={bulkOpen}
        onClose={() => setBulkOpen(false)}
        onSaved={() => {
          void client.invalidateQueries({ queryKey: ['users'] })
        }}
      />

      <EditUserModal
        open={editing !== null}
        user={editing}
        onClose={() => setEditing(null)}
        onSaved={() => {
          void client.invalidateQueries({ queryKey: ['users'] })
          void client.invalidateQueries({ queryKey: ['admin', 'stats'] })
        }}
      />

      <BatchEditUsersModal
        open={batchOpen}
        ids={sel.ids}
        count={sel.count}
        onClose={() => setBatchOpen(false)}
        onSaved={() => {
          sel.clear()
          void client.invalidateQueries({ queryKey: ['users'] })
        }}
      />

      <AdminPermissionsModal
        open={permissionTarget !== null}
        user={permissionTarget}
        onClose={() => setPermissionTarget(null)}
        onSaved={() => {
          void client.invalidateQueries({ queryKey: ['users'] })
        }}
      />
    </div>
  )
}
