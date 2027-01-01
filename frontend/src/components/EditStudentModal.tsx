/**
 * 编辑学生弹窗（教师端）：修改本班学生的姓名、年级、班级。
 *
 * 与「添加学生」区分：这里是改已有账号的教学归属，不含密码（改密归管理员）。
 * 年级/班级走统一字典下拉，保证与筛选、统计里的写法一致。
 */
import { useEffect, useState } from 'react'
import { MetaSelect } from '@/features/meta/MetaSelect'
import { Button, Field, Modal } from './ui'
import { api, humanize } from '@/lib/api'
import type { StudentRow } from '@/lib/types'

export function EditStudentModal({
  open,
  student,
  onClose,
  onSaved,
}: {
  open: boolean
  student: StudentRow | null
  onClose: () => void
  onSaved: () => void
}) {
  const [displayName, setDisplayName] = useState('')
  const [grade, setGrade] = useState('')
  const [className, setClassName] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  // 每次打开用当前学生数据回填
  useEffect(() => {
    if (student) {
      setDisplayName(student.display_name || '')
      setGrade(student.grade || '')
      setClassName(student.class_name || '')
      setErr(null)
    }
  }, [student])

  if (!student) return null

  const save = async () => {
    setBusy(true)
    setErr(null)
    try {
      await api.patch(`/api/teacher/students/${student.id}`, {
        display_name: displayName,
        grade,
        class_name: className,
      })
      onSaved()
      onClose()
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal open={open} title={`编辑学生 · ${student.display_name}`} onClose={onClose}>
      <div className="space-y-3">
        {err && <p className="text-xs text-danger-500">{err}</p>}
        <Field label="姓名" htmlFor="e-name">
          <input
            id="e-name"
            className="input"
            value={displayName}
            onChange={(e) => setDisplayName(e.target.value)}
          />
        </Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="年级（可选）" htmlFor="e-grade">
            <MetaSelect id="e-grade" kind="grade" value={grade} onChange={setGrade} />
          </Field>
          <Field label="班级（可选）" htmlFor="e-class">
            <MetaSelect id="e-class" kind="class" value={className} onChange={setClassName} />
          </Field>
        </div>
        <Button className="w-full" loading={busy} onClick={save}>
          保存
        </Button>
      </div>
    </Modal>
  )
}
