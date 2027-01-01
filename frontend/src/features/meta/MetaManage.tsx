/** 基础数据统一管理：年级 / 班级 / 科目。
 *
 * 管理员与教师共享同一份字典（metaoption 表），在此页新增 / 重命名 / 删除。
 * - 重命名会同步替换历史业务数据（学生年级/班级、教师科目、实验年级/科目、实验室科目）。
 * - 删除只影响下拉选项，历史业务数据里的旧字符串保留，避免脏数据。
 */
import { useEffect, useState } from 'react'
import { Button, Empty, ErrorBox, Field, Modal, PageHeader, SkeletonRows, Tabs } from '@/components/ui'
import { api, humanize } from '@/lib/api'
import type { MetaKind } from './MetaSelect'

const KINDS: { key: MetaKind; label: string; hint: string }[] = [
  { key: 'grade', label: '年级', hint: '如：高一' },
  { key: 'class', label: '班级', hint: '如：1班' },
  { key: 'subject', label: '科目', hint: '如：化学' },
]

interface Option {
  id: number
  kind: MetaKind
  name: string
}

type EditState = { mode: 'add' } | { mode: 'rename'; option: Option } | null

export default function MetaManage() {
  const [kind, setKind] = useState<MetaKind>('grade')
  const [options, setOptions] = useState<Option[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [edit, setEdit] = useState<EditState>(null)
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [opError, setOpError] = useState<string | null>(null)

  const load = async () => {
    setLoading(true)
    setError(null)
    try {
      const r = await api.get<{ items: Option[] }>('/api/meta/options')
      setOptions(r.items)
    } catch (e) {
      setError(humanize(e))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void load()
  }, [])

  const info = KINDS.find((k) => k.key === kind)!
  const current = options.filter((o) => o.kind === kind)

  const openAdd = () => {
    setName('')
    setOpError(null)
    setEdit({ mode: 'add' })
  }

  const openRename = (option: Option) => {
    setName(option.name)
    setOpError(null)
    setEdit({ mode: 'rename', option })
  }

  const submit = async () => {
    const n = name.trim()
    if (!n) {
      setOpError('请填写名称')
      return
    }
    setBusy(true)
    setOpError(null)
    try {
      if (edit?.mode === 'add') {
        await api.post('/api/meta/options', { kind, name: n })
      } else if (edit?.mode === 'rename') {
        await api.put(`/api/meta/options/${edit.option.id}`, { name: n })
      }
      setEdit(null)
      await load()
    } catch (e) {
      setOpError(humanize(e))
    } finally {
      setBusy(false)
    }
  }

  const remove = async (option: Option) => {
    const label = KINDS.find((k) => k.key === option.kind)?.label ?? option.kind
    if (!window.confirm(`删除${label}「${option.name}」？已使用的历史数据不会改变，只是下拉不再提供该选项。`)) return
    try {
      await api.del(`/api/meta/options/${option.id}`)
      await load()
    } catch (e) {
      window.alert(humanize(e))
    }
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="基础数据"
        desc="统一管理年级、班级、科目：管理员与教师共享同一份字典，增删改会同步到学生、实验与实验室。"
        actions={<Button onClick={openAdd}>+ 新增{info.label}</Button>}
      />

      <Tabs
        value={kind}
        onChange={setKind}
        items={KINDS.map((k) => ({
          key: k.key,
          label: k.label,
          count: options.filter((o) => o.kind === k.key).length,
        }))}
      />

      {loading ? (
        <SkeletonRows rows={4} />
      ) : error ? (
        <ErrorBox message={error} onRetry={load} />
      ) : current.length === 0 ? (
        <Empty text={`还没有${info.label}，点右上角「+ 新增」添加（${info.hint}）`} />
      ) : (
        <div className="card overflow-hidden">
          <ul className="divide-y divide-ink-700">
            {current.map((o) => (
              <li key={o.id} className="flex items-center justify-between gap-3 px-5 py-3">
                <span className="text-sm font-medium text-slate-800">{o.name}</span>
                <div className="flex items-center gap-1">
                  <Button variant="ghost" size="sm" onClick={() => openRename(o)}>
                    重命名
                  </Button>
                  <Button variant="ghost" size="sm" className="text-danger-500" onClick={() => remove(o)}>
                    删除
                  </Button>
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}

      <Modal
        open={edit !== null}
        title={edit?.mode === 'rename' ? `重命名${info.label}` : `新增${info.label}`}
        onClose={() => setEdit(null)}
      >
        <div className="space-y-4">
          <Field label={`${info.label}名称`} hint={info.hint} error={opError}>
            <input
              className="input w-full"
              value={name}
              autoFocus
              onChange={(e) => setName(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') void submit()
              }}
              placeholder={info.hint}
            />
          </Field>
          {edit?.mode === 'rename' && (
            <p className="text-xs text-slate-500">重命名会同步更新已引用旧名称的学生、实验和实验室数据。</p>
          )}
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setEdit(null)}>
              取消
            </Button>
            <Button loading={busy} onClick={submit}>
              保存
            </Button>
          </div>
        </div>
      </Modal>
    </div>
  )
}
