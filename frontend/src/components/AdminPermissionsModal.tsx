/**
 * 普通管理员权限配置（仅超级管理员可用）。
 *
 * 勾选决定这名管理员能进入哪些管理模块：导航与页面路由会立即生效，
 * 后端对应接口也会按同一份权限校验。超级管理员不需要配置（恒有全部权限）。
 */
import { useEffect, useState } from 'react'
import { ADMIN_PERMISSIONS } from '@/lib/adminPerms'
import { api, humanize } from '@/lib/api'
import type { AdminPermission, User } from '@/lib/types'
import { Button, Modal } from './ui'

export function AdminPermissionsModal({
  open,
  user,
  onClose,
  onSaved,
}: {
  open: boolean
  user: User | null
  onClose: () => void
  /** 保存成功：父组件刷新列表，让新权限立即反映到界面 */
  onSaved: () => void
}) {
  const [selected, setSelected] = useState<AdminPermission[]>([])
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  useEffect(() => {
    if (!open || !user) return
    setSelected(user.is_super ? ADMIN_PERMISSIONS.map((p) => p.key) : [...(user.permissions ?? [])])
    setErr(null)
  }, [open, user])

  if (!user) return null

  const toggle = (key: AdminPermission) => {
    setSelected((prev) => (prev.includes(key) ? prev.filter((p) => p !== key) : [...prev, key]))
  }

  const save = async () => {
    setBusy(true)
    setErr(null)
    try {
      await api.patch(`/api/admin/users/${user.id}`, { permissions: selected })
      onSaved()
      onClose()
    } catch (e) {
      setErr(humanize(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal open={open} title={`管理权限 · ${user.display_name}`} onClose={onClose}>
      <div className="space-y-3">
        {err && <p className="text-xs text-danger-500">{err}</p>}
        <p className="text-xs text-slate-500">
          勾选后该管理员可以进入对应模块。取消勾选后对应接口立即失效，页面刷新后导航也会隐藏。
        </p>
        <div className="space-y-1.5">
          {ADMIN_PERMISSIONS.map((p) => (
            <label
              key={p.key}
              className="flex cursor-pointer items-start gap-2.5 rounded-ctl border border-ink-600 bg-white/70 px-3 py-2.5 transition-colors hover:border-brand-500/40"
            >
              <input
                type="checkbox"
                className="mt-0.5"
                checked={selected.includes(p.key)}
                onChange={() => toggle(p.key)}
              />
              <span className="min-w-0 leading-tight">
                <span className="block text-sm font-medium text-slate-900">{p.label}</span>
                <span className="block text-xs text-slate-500">{p.desc}</span>
              </span>
            </label>
          ))}
        </div>
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            取消
          </Button>
          <Button loading={busy} onClick={save}>
            保存权限
          </Button>
        </div>
      </div>
    </Modal>
  )
}
