/**
 * 添加学生弹窗：单个创建 + 批量导入。
 *
 * 从 Students.tsx 里拆出来（页面原本 400 行，一半是表单）。这里只负责「怎么建学生」，
 * 建完交给页面刷新列表。
 */
import { useState } from 'react'
import { BulkNote } from './BulkNote'
import { MetaSelect } from '@/features/meta/MetaSelect'
import { Button, Field, Modal } from './ui'
import { api, humanize } from '../lib/api'

const EMPTY = {
  username: '',
  password: '',
  display_name: '',
  grade: '',
  class_name: '',
  batch: '',
}

export function AddStudentModal({
  open,
  onClose,
  onSaved,
}: {
  open: boolean
  onClose: () => void
  onSaved: () => void
}) {
  const [form, setForm] = useState({ ...EMPTY })
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)

  const close = () => {
    setErr(null)
    setNote(null)
    setForm({ ...EMPTY })
    onClose()
  }

  const addOne = async () => {
    setBusy(true)
    setErr(null)
    try {
      await api.post('/api/teacher/students', {
        username: form.username,
        password: form.password,
        display_name: form.display_name,
        grade: form.grade,
        class_name: form.class_name,
      })
      close()
      onSaved()
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setBusy(false)
    }
  }

  const addBatch = async () => {
    setBusy(true)
    setErr(null)
    try {
      // 每行：用户名,密码,姓名
      const students = form.batch
        .split('\n')
        .map((l) => l.trim())
        .filter(Boolean)
        .map((l) => {
          const [username, password, display_name] = l.split(/[,，\t]/).map((x) => x?.trim() ?? '')
          return { username, password, display_name: display_name || username }
        })
      const r = await api.post<{
        created: number
        failed: { username: string; reason: string }[]
      }>('/api/teacher/students/batch', {
        students,
        grade: form.grade,
        class_name: form.class_name,
      })
      onSaved()
      if (r.failed?.length) {
        setNote(`已创建 ${r.created} 个，失败 ${r.failed.length} 个：${r.failed.map((f) => f.username).join('、')}`)
        setForm({ ...EMPTY, batch: form.batch })
      } else {
        close()
      }
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal open={open} title="添加学生" onClose={close}>
      <div className="space-y-3">
        {err && <p className="text-xs text-danger-500">{err}</p>}
        <BulkNote text={note} />
        <div className="grid grid-cols-2 gap-3">
          <Field label="姓名" htmlFor="s-name">
            <input
              id="s-name"
              className="input"
              value={form.display_name}
              onChange={(e) => setForm({ ...form, display_name: e.target.value })}
            />
          </Field>
          <Field label="用户名" htmlFor="s-user">
            <input
              id="s-user"
              className="input"
              value={form.username}
              onChange={(e) => setForm({ ...form, username: e.target.value })}
            />
          </Field>
        </div>
        <div className="grid grid-cols-2 gap-3">
          <Field label="年级（可选）" htmlFor="s-grade">
            <MetaSelect id="s-grade" kind="grade" value={form.grade} onChange={(v) => setForm({ ...form, grade: v })} />
          </Field>
          <Field label="班级（可选）" htmlFor="s-class">
            <MetaSelect
              id="s-class"
              kind="class"
              value={form.class_name}
              onChange={(v) => setForm({ ...form, class_name: v })}
            />
          </Field>
        </div>
        <Field label="初始密码（至少 8 位）" htmlFor="s-pwd">
          <input
            id="s-pwd"
            className="input"
            value={form.password}
            onChange={(e) => setForm({ ...form, password: e.target.value })}
          />
        </Field>
        <Button className="w-full" disabled={!form.username || form.password.length < 8} loading={busy} onClick={addOne}>
          创建单个学生
        </Button>

        <div className="border-t border-ink-600 pt-3">
          <Field
            label="批量导入：每行「用户名,密码,姓名」"
            htmlFor="s-batch"
            hint="上方填的年级/班级会作为整批默认值（一次导入一个班）"
          >
            <textarea
              id="s-batch"
              className="input h-28 resize-none font-mono text-xs"
              placeholder={'stu01,pass12345,王小明\nstu02,pass12345,李小红'}
              value={form.batch}
              onChange={(e) => setForm({ ...form, batch: e.target.value })}
            />
          </Field>
          <Button variant="ghost" className="mt-2 w-full" disabled={!form.batch.trim()} loading={busy} onClick={addBatch}>
            批量创建
          </Button>
        </div>
      </div>
    </Modal>
  )
}
