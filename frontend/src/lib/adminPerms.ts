/** 管理端权限：与后端 server/security.py 的 ADMIN_PERMISSIONS 一一对应。
 *
 * 超级管理员恒有全部权限，并可给普通管理员逐项开关；普通管理员只能看到
 * 被授予的导航与页面。后端每个接口仍会再校验一次，这里只负责界面显隐。
 */
import type { AdminPermission, User } from './types'

export interface AdminPermissionMeta {
  key: AdminPermission
  label: string
  desc: string
  /** 该权限对应的管理页路径（也是权限被收回后跳转时的候选首页） */
  path: string
}

/** 顺序即侧栏顺序，也是「没有账号权限时的落点」的优先顺序 */
export const ADMIN_PERMISSIONS: AdminPermissionMeta[] = [
  { key: 'accounts', label: '账号与统计', desc: '管理教师/学生账号、查看运行统计', path: '/admin' },
  { key: 'experiments', label: '实验库管理', desc: '维护全校实验、查验点与实验档案', path: '/admin/experiments' },
  { key: 'labs', label: '实验室与座位表', desc: '维护实验室、座位表与实验课预约', path: '/admin/labs' },
  { key: 'meta', label: '基础数据', desc: '维护年级/班级/科目字典', path: '/admin/meta' },
  { key: 'audit', label: '审计日志', desc: '查看全站操作审计', path: '/admin/audit' },
  { key: 'system', label: '系统运维', desc: '模型/音频接入、端口、存储等系统设置', path: '/admin/system' },
]

export function isSuperAdmin(user: User | null | undefined): boolean {
  return Boolean(user && user.role === 'admin' && user.is_super)
}

export function adminCan(user: User | null | undefined, perm: AdminPermission): boolean {
  if (!user || user.role !== 'admin') return false
  if (user.is_super) return true
  return (user.permissions ?? []).includes(perm)
}

/** 管理员登录后的首页：第一个有权限的页面；一个都没有时停在账号页（显示无权限提示） */
export function adminHome(user: User | null | undefined): string {
  return ADMIN_PERMISSIONS.find((p) => adminCan(user, p.key))?.path ?? '/admin'
}
