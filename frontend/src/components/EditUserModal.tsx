/**
 * 编辑账号弹窗（管理员端）：修改任意账号的资料。
 *
 * 字段随角色联动：学生改 年级/班级 + 所属教师；教师改 科目；管理员可改启用状态与姓名。
 * 与「新建账号」共用同一套字段约束；密码留空表示不改（要改才填，至少 8 位）。
 */
import { useEffect, useState } from 'react'
import { MetaSelect } from '@/features/meta/MetaSelect'
import { useAuth } from '@/features/auth/authStore'
import { Button, Field, Modal } from './ui'
import { api, humanize } from '@/lib/api'
import type { Role, User } from '@/lib/types'

interface Teacher {
  id: number
  display_name: string
}

export function EditUserModal({
  open,
  user,
  onClose,
  onSaved,
}: {
  open: boolean
  user: User | null
  onClose: () => void
  onSaved: () => void
}) {
  const [displayName, setDisplayName] = useState('')
  const [role, setRole] = useState<Role>('student')
  const [grade, setGrade] = useState('')
  const [className, setClassName] = useState('')
  const [subject, setSubject] = useState('')
  const [teacherId, setTeacherId] = useState<string>('')
  const [active, setActive] = useState(true)
  const [password, setPassword] = useState('')
  const [teachers, setTeachers] = useState<Teacher[]>([])
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [teacherLoadErr, setTeacherLoadErr] = useState(false)
  const me = useAuth((s) => s.user)
  /** 只有超级管理员能授予/撤销管理员角色 */
  const canGrantAdmin = Boolean(me && me.role === 'admin' && me.is_super)

  // 打开时回填，并拉取教师列表（学生改所属教师用）
  useEffect(() => {
    if (!user) return
    setDisplayName(user.display_name || '')
    setRole(user.role)
    setGrade(user.grade || '')
    setClassName(user.class_name || '')
    setSubject(user.subject || '')
    setTeacherId(user.teacher_id != null ? String(user.teacher_id) : '')
    setActive(user.active)
    setPassword('')
    setErr(null)
    setTeacherLoadErr(false)
    // 打开即拉取，避免切换角色后再加载导致下拉短暂为空
    void api
      .get<{ items: Teacher[] }>('/api/admin/users?role=teacher&size=100')
      .then((r) => setTeachers(r.items ?? []))
      .catch(() => {
        setTeachers([])
        setTeacherLoadErr(true)
      })
  }, [user])

  if (!user) return null

  // 普通管理员编辑自己：后端只允许改姓名与密码，界面上也只给这两项
  const selfOnly = user.role === 'admin' && !canGrantAdmin && user.id === me?.id

  const save = async () => {
    setBusy(true)
    setErr(null)
    const payload: Record<string, unknown> = { display_name: displayName }
    if (!selfOnly) {
      payload.role = role
      payload.active = active
      if (role === 'student') {
        payload.grade = grade
        payload.class_name = className
        payload.teacher_id = teacherId ? Number(teacherId) : null
      } else if (role === 'teacher') {
        payload.subject = subject
      }
    }
    if (password) payload.password = password
    try {
      await api.patch(`/api/admin/users/${user.id}`, payload)
      onSaved()
      onClose()
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal open={open} title={`编辑账号 · ${user.display_name}`} onClose={onClose}>
      <div className="space-y-3">
        {err && <p className="text-xs text-danger-500">{err}</p>}
        <Field label="姓名" htmlFor="eu-name">
          <input
            id="eu-name"
            className="input"
            value={displayName}
            onChange={(e) => setDisplayName(e.target.value)}
          />
        </Field>
        {!selfOnly && (
          <Field label="角色" htmlFor="eu-role">
            <select
              id="eu-role"
              className="input"
              value={role}
              onChange={(e) => setRole(e.target.value as Role)}
            >
              <option value="teacher">教师</option>
              <option value="student">学生</option>
              {(canGrantAdmin || role === 'admin') && <option value="admin">管理员</option>}
            </select>
          </Field>
        )}

        {/* 属性随角色联动 */}
        {role === 'student' ? (
          <>
            <div className="grid grid-cols-2 gap-3">
              <Field label="年级（可选）" htmlFor="eu-grade">
                <MetaSelect id="eu-grade" kind="grade" value={grade} onChange={setGrade} />
              </Field>
              <Field label="班级（可选）" htmlFor="eu-class">
                <MetaSelect id="eu-class" kind="class" value={className} onChange={setClassName} />
              </Field>
            </div>
            <Field label="所属教师" htmlFor="eu-teacher">
              <select
                id="eu-teacher"
                className="input"
                value={teacherId}
                onChange={(e) => setTeacherId(e.target.value)}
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
        ) : role === 'teacher' ? (
          <Field label="科目（可选）" htmlFor="eu-subject">
            <MetaSelect id="eu-subject" kind="subject" value={subject} onChange={setSubject} />
          </Field>
        ) : null}

        {!selfOnly && (
          <Field label="状态" htmlFor="eu-active">
            <label className="flex items-center gap-2 text-sm text-slate-700">
              <input
                id="eu-active"
                type="checkbox"
                checked={active}
                onChange={(e) => setActive(e.target.checked)}
              />
              启用（取消勾选将停用该账号并强制下线）
            </label>
          </Field>
        )}
        <Field label="重置密码（可选，至少 8 位）" htmlFor="eu-pwd" hint="留空表示不修改密码">
          <input
            id="eu-pwd"
            className="input"
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </Field>

        <Button className="w-full" loading={busy} onClick={save}>
          保存
        </Button>
      </div>
    </Modal>
  )
}
