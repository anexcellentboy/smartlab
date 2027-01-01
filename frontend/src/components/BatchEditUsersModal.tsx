/**
 * 批量设置弹窗（管理员端）：对勾选的多个账号统一更新字段。
 *
 * 每个字段带「应用」开关，只把打开并填了的字段下发，未打开的保持原值（避免误清空）。
 * 年级/班级/所属老师作用于学生，科目作用于教师，状态对所有人生效——后端会按角色自动过滤。
 */
import { useEffect, useState } from 'react'
import { MetaSelect } from '@/features/meta/MetaSelect'
import { Button, Field, Modal, Note } from './ui'
import { api, humanize } from '@/lib/api'

interface Teacher {
  id: number
  display_name: string
}

export function BatchEditUsersModal({
  open,
  ids,
  count,
  onClose,
  onSaved,
}: {
  open: boolean
  ids: number[]
  count: number
  onClose: () => void
  onSaved: () => void
}) {
  const [applyGrade, setApplyGrade] = useState(false)
  const [applyClass, setApplyClass] = useState(false)
  const [applyTeacher, setApplyTeacher] = useState(false)
  const [applyActive, setApplyActive] = useState(false)
  const [grade, setGrade] = useState('')
  const [className, setClassName] = useState('')
  const [teacherId, setTeacherId] = useState<string>('')
  const [active, setActive] = useState<'keep' | 'on' | 'off'>('keep')
  const [teachers, setTeachers] = useState<Teacher[]>([])
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [teacherLoadErr, setTeacherLoadErr] = useState(false)
  const [result, setResult] = useState<{ updated_count: number; skipped: { username: string; reason: string }[] } | null>(null)

  useEffect(() => {
    if (open) {
      setApplyGrade(false)
      setApplyClass(false)
      setApplyTeacher(false)
      setApplyActive(false)
      setGrade('')
      setClassName('')
      setTeacherId('')
      setActive('keep')
      setErr(null)
      setResult(null)
      setTeacherLoadErr(false)
      void api
        .get<{ items: Teacher[] }>('/api/admin/users?role=teacher&size=100')
        .then((r) => setTeachers(r.items ?? []))
        .catch(() => {
          setTeachers([])
          setTeacherLoadErr(true)
        })
    }
  }, [open])

  const nothingApplied = !applyGrade && !applyClass && !applyTeacher && !applyActive

  const save = async () => {
    setBusy(true)
    setErr(null)
    const fields: Record<string, unknown> = {}
    if (applyGrade) fields.grade = grade
    if (applyClass) fields.class_name = className
    if (applyTeacher) fields.teacher_id = teacherId ? Number(teacherId) : null
    if (applyActive) fields.active = active === 'on'
    try {
      const r = await api.post<{ updated_count: number; skipped: { username: string; reason: string }[] }>(
        '/api/admin/users/batch-update',
        { ids, fields },
      )
      setResult({ updated_count: r.updated_count, skipped: r.skipped })
      onSaved()
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal open={open} title={`批量设置 · 已选 ${count} 个账号`} onClose={onClose}>
      <div className="space-y-3">
        {err && <Note tone="danger">{err}</Note>}
        {result && (
          <div className="panel p-3.5 text-xs">
            <div className="text-ok-400">
              已更新 <span className="num">{result.updated_count}</span> 个
            </div>
            {result.skipped.length > 0 && (
              <ul className="mt-1 list-disc pl-4 text-slate-500">
                {result.skipped.slice(0, 8).map((s, i) => (
                  <li key={i}>
                    {s.username || `#${i}`}：{s.reason}
                  </li>
                ))}
                {result.skipped.length > 8 && <li>…共 {result.skipped.length} 条跳过</li>}
              </ul>
            )}
          </div>
        )}

        <Field label="统一设置年级（勾选后生效）" htmlFor="b-grade">
          <label className="mb-1 flex items-center gap-2 text-xs text-slate-500">
            <input type="checkbox" checked={applyGrade} onChange={(e) => setApplyGrade(e.target.checked)} /> 应用到此项
          </label>
          <MetaSelect id="b-grade" kind="grade" value={grade} onChange={setGrade} disabled={!applyGrade} />
        </Field>
        <Field label="统一设置班级（勾选后生效）" htmlFor="b-class">
          <label className="mb-1 flex items-center gap-2 text-xs text-slate-500">
            <input type="checkbox" checked={applyClass} onChange={(e) => setApplyClass(e.target.checked)} /> 应用到此项
          </label>
          <MetaSelect id="b-class" kind="class" value={className} onChange={setClassName} disabled={!applyClass} />
        </Field>
        <Field label="统一设置所属教师（仅学生，勾选后生效）" htmlFor="b-teacher">
          <label className="mb-1 flex items-center gap-2 text-xs text-slate-500">
            <input type="checkbox" checked={applyTeacher} onChange={(e) => setApplyTeacher(e.target.checked)} /> 应用到此项
          </label>
          <select className="input" value={teacherId} disabled={!applyTeacher}
            onChange={(e) => setTeacherId(e.target.value)}>
            <option value="">未分配</option>
            {teachers.map((t) => (
              <option key={t.id} value={String(t.id)}>{t.display_name}</option>
            ))}
          </select>
          {teacherLoadErr && (
            <p className="mt-1 text-xs text-danger-500">教师列表加载失败，请关闭弹窗重试（或刷新页面）</p>
          )}
        </Field>
        <Field label="统一设置状态（勾选后生效）" htmlFor="b-active">
          <label className="mb-1 flex items-center gap-2 text-xs text-slate-500">
            <input type="checkbox" checked={applyActive} onChange={(e) => setApplyActive(e.target.checked)} /> 应用到此项
          </label>
          <select className="input" value={active} disabled={!applyActive}
            onChange={(e) => setActive(e.target.value as 'keep' | 'on' | 'off')}>
            <option value="keep">不修改</option>
            <option value="on">启用</option>
            <option value="off">停用</option>
          </select>
        </Field>

        <Button className="w-full" loading={busy} disabled={nothingApplied} onClick={save}>
          应用到 {count} 个账号
        </Button>
        {nothingApplied && <p className="text-center text-xs text-slate-500">请至少打开一个字段</p>}
      </div>
    </Modal>
  )
}
