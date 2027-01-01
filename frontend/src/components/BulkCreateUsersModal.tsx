/**
 * 批量新建账号弹窗（管理员）。
 *
 * 从 Users.tsx 里拆出来：那个页面 500 多行，列表、统计、批量导入混在一起。
 * 这里只负责「一次建一批账号」，结果明细（成功数 + 每行失败原因）留在弹窗内展示，
 * 用户不用关掉弹窗再去别处找原因。
 */
import { useEffect, useState } from 'react'
import { MetaSelect } from '@/features/meta/MetaSelect'
import { useAuth } from '@/features/auth/authStore'
import { Button, Field, Modal } from './ui'
import { api, humanize } from '../lib/api'
import type { Paged, Role, User } from '../lib/types'

export type BulkCreateResult = { created: number; failed: { username: string; reason: string }[] }

const EMPTY = {
  role: 'student' as Role,
  password: '',
  text: '',
  teacher_id: '',
  grade: '',
  class_name: '',
  subject: '',
}

export function BulkCreateUsersModal({
  open,
  onClose,
  onSaved,
}: {
  open: boolean
  onClose: () => void
  /** 建号成功后刷新列表（弹窗保持打开以便继续导入） */
  onSaved: () => void
}) {
  const [form, setForm] = useState({ ...EMPTY })
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const me = useAuth((s) => s.user)
  /** 只有超级管理员能批量创建管理员账号 */
  const canGrantAdmin = Boolean(me && me.role === 'admin' && me.is_super)
  const [result, setResult] = useState<BulkCreateResult | null>(null)
  const [teachers, setTeachers] = useState<User[]>([])

  useEffect(() => {
    if (!open) return
    setResult(null)
    setForm({ ...EMPTY })
    setErr(null)
    api
      .get<Paged<User>>('/api/admin/users?role=teacher&size=100')
      .then((r) => setTeachers(r.items.filter((t) => t.active)))
      .catch(() => setTeachers([])) // 取不到教师列表不影响建号，只是归属先留空
  }, [open])

  /** 每行「用户名,姓名」，密码统一用初始密码 */
  const submit = async () => {
    const users = form.text
      .split('\n')
      .map((l) => l.trim())
      .filter(Boolean)
      .map((l) => {
        const [username, display_name] = l.split(/[,，\t]/).map((x) => x?.trim() ?? '')
        return { username, display_name: display_name || username }
      })
      .filter((r) => r.username)
    if (users.length === 0) {
      setErr('请至少填写一行「用户名,姓名」')
      return
    }
    setBusy(true)
    setErr(null)
    try {
      const r = await api.post<BulkCreateResult>('/api/admin/users/batch', {
        role: form.role,
        default_password: form.password,
        teacher_id: form.role === 'student' && form.teacher_id ? Number(form.teacher_id) : null,
        // 整批共用同一组教学属性：一次导入一个班 / 一批同科老师
        grade: form.role === 'student' ? form.grade : '',
        class_name: form.role === 'student' ? form.class_name : '',
        subject: form.role === 'teacher' ? form.subject : '',
        users,
      })
      setResult(r)
      onSaved()
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal open={open} title="批量新建账号" onClose={onClose} width="max-w-xl">
      <div className="space-y-3">
        {err && <p className="text-xs text-danger-500">{err}</p>}
        <div className="grid grid-cols-2 gap-3">
          <Field label="角色" htmlFor="b-role">
            <select
              id="b-role"
              className="input"
              value={form.role}
              onChange={(e) => setForm({ ...form, role: e.target.value as Role })}
            >
              <option value="student">学生</option>
              <option value="teacher">教师</option>
              {canGrantAdmin && <option value="admin">管理员</option>}
            </select>
          </Field>
          <Field label="统一初始密码（至少 8 位）" htmlFor="b-pwd">
            <input
              id="b-pwd"
              className="input"
              value={form.password}
              onChange={(e) => setForm({ ...form, password: e.target.value })}
              placeholder="如：lab202600"
            />
          </Field>
        </div>

        {form.role === 'student' && (
          <>
            <div className="grid grid-cols-2 gap-3">
              <Field label="年级（可选，整批共用）" htmlFor="b-grade">
                <MetaSelect id="b-grade" kind="grade" value={form.grade} onChange={(v) => setForm({ ...form, grade: v })} />
              </Field>
              <Field label="班级（可选，整批共用）" htmlFor="b-class">
                <MetaSelect
                  id="b-class"
                  kind="class"
                  value={form.class_name}
                  onChange={(v) => setForm({ ...form, class_name: v })}
                />
              </Field>
            </div>
            <Field label="所属教师（可选）" htmlFor="b-teacher" hint="不指定时该学生不属于任何班级，暂时无法加入课堂">
              <select
                id="b-teacher"
                className="input"
                value={form.teacher_id}
                onChange={(e) => setForm({ ...form, teacher_id: e.target.value })}
              >
                <option value="">不指定</option>
                {teachers.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.display_name}（{t.username}）
                  </option>
                ))}
              </select>
            </Field>
          </>
        )}

        {form.role === 'teacher' && (
          <Field label="科目（可选，整批共用）" htmlFor="b-subject">
            <MetaSelect
              id="b-subject"
              kind="subject"
              value={form.subject}
              onChange={(v) => setForm({ ...form, subject: v })}
            />
          </Field>
        )}

        <Field
          label="账号列表：每行「用户名,姓名」"
          htmlFor="b-text"
          hint="用户名重复或格式不对的行会单独跳过并列出原因，不影响其他行"
        >
          <textarea
            id="b-text"
            className="input h-36 resize-none font-mono text-xs"
            placeholder={'stu2024001,王小明\nstu2024002,李小红'}
            value={form.text}
            onChange={(e) => setForm({ ...form, text: e.target.value })}
          />
        </Field>

        {result && (
          <div className="panel p-3.5 text-xs">
            <div className="text-slate-700">
              已创建 <span className="num">{result.created}</span> 个账号
              {result.failed.length > 0 && `，失败 ${result.failed.length} 个`}
            </div>
            {result.failed.length > 0 && (
              <ul className="mt-1 space-y-0.5 text-warn-500">
                {result.failed.slice(0, 10).map((f) => (
                  <li key={`${f.username}-${f.reason}`}>
                    {f.username || '（空用户名）'}：{f.reason}
                  </li>
                ))}
                {result.failed.length > 10 && <li>…还有 {result.failed.length - 10} 条</li>}
              </ul>
            )}
          </div>
        )}

        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            关闭
          </Button>
          <Button loading={busy} disabled={form.password.length < 8 || !form.text.trim()} onClick={submit}>
            开始导入
          </Button>
        </div>
      </div>
    </Modal>
  )
}
