/**
 * 应用骨架：角色守卫 + 分组侧边导航 + 玻璃顶栏 + 未处理告警的全局强提醒。
 *
 * 结构取舍：
 *   - 侧栏改为深色面（浅色内容区 + 深色导航），比「白底白侧栏」有明确的前后层级；
 *   - 导航按「工作台 / 资源与配置 / 系统」分组，条目变多时不会堆成一长条；
 *   - 桌面端可折叠为图标栏，小屏（<md）收进抽屉，避免侧栏挤占内容宽度。
 */
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { adminCan } from '@/lib/adminPerms'
import { api, humanize } from '@/lib/api'
import { BRAND } from '@/lib/brand'
import { connectRealtime, type RealtimeStatus } from '@/lib/realtime'
import type { AdminPermission, AlertAckPayload, AlertPayload, Role } from '@/lib/types'
import { useAuth } from '@/features/auth/authStore'
import { Button, fmtTime } from '@/components/ui'

type NavGroup = 'main' | 'manage' | 'system'

type NavItem = {
  to: string
  label: string
  roles: Role[]
  icon: string
  group: NavGroup
  /** 管理员条目：普通管理员需要该权限才显示；超级管理员恒显示 */
  perm?: AdminPermission
}

const NAV: NavItem[] = [
  { to: '/teacher', label: '实时看板', roles: ['teacher'], icon: 'pulse', group: 'main' },
  { to: '/teacher/students', label: '学生管理', roles: ['teacher'], icon: 'users', group: 'main' },
  { to: '/teacher/experiments', label: '实验与查验点', roles: ['teacher'], icon: 'flask', group: 'manage' },
  { to: '/teacher/labs', label: '实验室与座位表', roles: ['teacher'], icon: 'seat', group: 'manage' },
  { to: '/teacher/reviews', label: '复盘与录像', roles: ['teacher'], icon: 'film', group: 'manage' },
  { to: '/student', label: '我的实验', roles: ['student'], icon: 'flask', group: 'main' },
  { to: '/student/history', label: '历史与复盘', roles: ['student'], icon: 'history', group: 'main' },
  { to: '/admin', label: '账号与统计', roles: ['admin'], icon: 'shield', group: 'main', perm: 'accounts' },
  { to: '/admin/experiments', label: '实验库管理', roles: ['admin'], icon: 'flask', group: 'manage', perm: 'experiments' },
  { to: '/admin/labs', label: '实验室与座位表', roles: ['admin'], icon: 'seat', group: 'manage', perm: 'labs' },
  { to: '/admin/meta', label: '基础数据', roles: ['admin'], icon: 'book', group: 'manage', perm: 'meta' },
  { to: '/admin/audit', label: '审计日志', roles: ['admin'], icon: 'list', group: 'system', perm: 'audit' },
  { to: '/admin/system', label: '系统运维', roles: ['admin'], icon: 'settings', group: 'system', perm: 'system' },
]

const GROUP_LABEL: Record<NavGroup, string> = {
  main: '工作台',
  manage: '资源与配置',
  system: '系统',
}

const ROLE_LABEL: Record<Role, string> = {
  admin: '顶级管理员', teacher: '教师', student: '学生',
}

const ROLE_SPACE: Record<Role, string> = {
  admin: '管理控制台', teacher: '教学工作台', student: '学生空间',
}

/* 线性图标：比 emoji 更克制，且颜色跟随文字（选中/悬停自动变色） */
const ICONS: Record<string, ReactNode> = {
  pulse: <path d="M3 12h3.4L9 6.4 12.6 18 15.4 12H21" />,
  users: (
    <>
      <circle cx="9" cy="8" r="3.2" />
      <path d="M2.8 20c.4-3.4 3-5.6 6.2-5.6s5.8 2.2 6.2 5.6" />
      <path d="M17 8.4a2.6 2.6 0 1 0 0-5" />
      <path d="M18 14.6c2 .6 3.4 2.4 3.7 5.4" />
    </>
  ),
  flask: (
    <>
      <path d="M9 3h6" />
      <path d="M10 3v6.2L4.6 18a2 2 0 0 0 1.7 3h11.4a2 2 0 0 0 1.7-3L14 9.2V3" />
      <path d="M7.4 15h9.2" />
    </>
  ),
  seat: (
    <>
      <rect x="4" y="3.5" width="16" height="9.5" rx="2.5" />
      <path d="M7 13v7M17 13v7M4 17h16" />
    </>
  ),
  film: (
    <>
      <rect x="3" y="5" width="18" height="14" rx="2.5" />
      <path d="M3 9.5h18M3 14.5h18M8.5 5v14M15.5 5v14" />
    </>
  ),
  book: (
    <>
      <path d="M4 5.5A2.5 2.5 0 0 1 6.5 3H20v15H6.5A2.5 2.5 0 0 0 4 20.5z" />
      <path d="M4 5.5v15" />
    </>
  ),
  history: (
    <>
      <circle cx="12" cy="12.5" r="8" />
      <path d="M12 8.5v4.4l2.8 1.8" />
    </>
  ),
  shield: (
    <>
      <path d="M12 3l7 3v6c0 4.2-2.9 7.6-7 9-4.1-1.4-7-4.8-7-9V6z" />
      <path d="M9 12l2 2 4-4" />
    </>
  ),
  list: (
    <>
      <path d="M9 6h11M9 12h11M9 18h11" />
      <circle cx="4.2" cy="6" r="1.1" />
      <circle cx="4.2" cy="12" r="1.1" />
      <circle cx="4.2" cy="18" r="1.1" />
    </>
  ),
  settings: (
    <>
      <circle cx="12" cy="12" r="3" />
      <path d="M12 2.8v2.8M12 18.4v2.8M4.1 7.4l2.4 1.4M17.5 15.2l2.4 1.4M4.1 16.6l2.4-1.4M17.5 8.8l2.4-1.4" />
    </>
  ),
  menu: <path d="M4 7h16M4 12h16M4 17h16" />,
  collapse: <path d="M14 6l-6 6 6 6" />,
  expand: <path d="M10 6l6 6-6 6" />,
  bell: (
    <>
      <path d="M6 9a6 6 0 1 1 12 0c0 4 1.4 5.4 2 6H4c.6-.6 2-2 2-6" />
      <path d="M10 20a2.2 2.2 0 0 0 4 0" />
    </>
  ),
  logout: (
    <>
      <path d="M15 4h3a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-3" />
      <path d="M10 8l-4 4 4 4M6 12h9" />
    </>
  ),
}

function Icon({ name, className = 'size-[18px]' }: { name: string; className?: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      className={className}
      aria-hidden
    >
      {ICONS[name] ?? ICONS.pulse}
    </svg>
  )
}

const STATUS_TEXT: Record<RealtimeStatus, string> = {
  live: '实时连接',
  sse: 'SSE 通道',
  polling: '轮询模式',
  connecting: '连接中',
}

const STATUS_DOT: Record<RealtimeStatus, string> = {
  live: 'bg-emerald-400',
  sse: 'bg-sky-400',
  polling: 'bg-amber-400',
  connecting: 'bg-slate-500 animate-pulse',
}

export default function AppShell() {
  const { user, logout } = useAuth()
  const loc = useLocation()
  const nav = useNavigate()
  const [alerts, setAlerts] = useState<AlertPayload[]>([])
  const [status, setStatus] = useState<RealtimeStatus>('connecting')
  const [unread, setUnread] = useState(0)
  const [toast, setToast] = useState<string | null>(null)
  const [collapsed, setCollapsed] = useState(false)
  const [drawer, setDrawer] = useState(false)
  const handleRef = useRef<{ close: () => void } | null>(null)

  useEffect(() => {
    if (!user || user.role === 'admin') return
    const handle = connectRealtime({
      streamPath: '/api/stream/teacher',
      pollMs: 8000,
      onStatus: setStatus,
      onEvent: (e) => {
        if (e.type === 'session.alert') {
          const a = e.data as AlertPayload
          setAlerts((prev) => [a, ...prev.filter((x) => x.event_id !== a.event_id)].slice(0, 5))
          setUnread((n) => n + 1)
        }
        if (e.type === 'session.alert_ack') {
          // 其它标签页 / 其它教师端点过「已处理」：只撤掉服务端已结案的那些告警，
          // 处理完之后新产生的告警不能跟着一起消失
          const p = e.data as Partial<AlertAckPayload> | null
          const ids = new Set(p?.event_ids ?? (p?.event_id ? [p.event_id] : []))
          setAlerts((prev) => prev.filter((x) => !ids.has(x.event_id)))
        }
        if (e.type === 'notify') {
          const n = e.data as { title?: string; body?: string }
          setToast(n.title ?? '收到新通知')
          setUnread((v) => v + 1)
        }
      },
    })
    handleRef.current = handle
    return () => {
      handle.close()
      handleRef.current = null
    }
  }, [user])

  useEffect(() => {
    if (!toast) return
    const t = window.setTimeout(() => setToast(null), 4000)
    return () => window.clearTimeout(t)
  }, [toast])

  const ack = async (a: AlertPayload) => {
    try {
      const res = await api.post<{ alert: AlertAckPayload }>(
        `/api/teacher/sessions/${a.session_id}/alerts/${a.event_id}/ack`, { note: '已现场处理' },
      )
      // 后端会把该生当前所有告警一起结案，按返回的 event_ids 一次撤干净，
      // 避免点掉一条又弹下一条；处理完之后新来的告警不在名单里，照常显示
      const ids = new Set(res.alert?.event_ids?.length ? res.alert.event_ids : [a.event_id])
      setAlerts((prev) => prev.filter((x) => !ids.has(x.event_id)))
      setToast(`已确认 ${a.student_name} 的告警`)
    } catch (err) {
      setToast(humanize(err))
    }
  }

  const items = useMemo(
    () =>
      user
        ? NAV.filter((n) => n.roles.includes(user.role) && (!n.perm || adminCan(user, n.perm)))
        : [],
    [user],
  )
  const groups = useMemo(() => {
    const order: NavGroup[] = ['main', 'manage', 'system']
    return order
      .map((g) => ({ key: g, label: GROUP_LABEL[g], items: items.filter((n) => n.group === g) }))
      .filter((g) => g.items.length > 0)
  }, [items])

  if (!user) return null

  const danger = alerts.find((a) => a.kind === 'danger' || a.kind === 'sos')
  const current = items.find((n) => loc.pathname === n.to) ?? items.find((n) => loc.pathname.startsWith(`${n.to}/`))
  const roleLabel = user.role === 'admin' && user.is_super ? '超级管理员' : ROLE_LABEL[user.role]

  const doLogout = async () => {
    await logout()
    nav('/login', { replace: true })
  }

  /** 侧栏内容：桌面侧栏与移动抽屉共用同一份，保证两处永远一致 */
  const sidebarBody = (compact: boolean) => (
    <>
      <div className={`flex items-center gap-2.5 ${compact ? 'justify-center' : 'justify-between'} px-3 pt-5 pb-4`}>
        <div className="flex min-w-0 items-center gap-2.5">
          <span className="relative grid size-9 shrink-0 place-items-center overflow-hidden rounded-ctl bg-gradient-to-br from-emerald-400/90 to-teal-600 text-white shadow-[0_8px_20px_-8px_rgba(16,185,129,0.9)]">
            <Icon name="flask" className="size-[18px]" />
          </span>
          {!compact && (
            <div className="min-w-0 leading-tight">
              <div className="truncate text-[0.875rem] font-semibold text-white" title={BRAND.title}>
                {BRAND.short_name}
              </div>
              {BRAND.tagline && (
                <div className="truncate text-[0.6875rem] tracking-wide text-emerald-100/45">{BRAND.tagline}</div>
              )}
            </div>
          )}
        </div>
        {!compact && (
          <button
            type="button"
            onClick={() => setCollapsed(true)}
            className="hidden shrink-0 rounded-sm p-1.5 text-emerald-100/40 transition-colors hover:bg-white/10 hover:text-white md:block"
            aria-label="收起侧栏"
          >
            <Icon name="collapse" className="size-4" />
          </button>
        )}
      </div>

      <nav className="flex-1 overflow-y-auto overflow-x-hidden px-2.5 pb-2">
        {groups.map((g) => (
          <div key={g.key} className="mb-1">
            {compact ? (
              <div className="mx-3 my-2 h-px bg-white/10" />
            ) : (
              <div className="px-2 pt-3 pb-1.5 text-[0.6875rem] font-semibold tracking-[0.14em] text-emerald-100/30 uppercase">
                {g.label}
              </div>
            )}
            <div className="space-y-0.5">
              {g.items.map((n) => (
                <NavLink
                  key={n.to}
                  to={n.to}
                  end={n.to.split('/').length === 2}
                  title={compact ? n.label : undefined}
                  onClick={() => setDrawer(false)}
                  className={`nav-item ${compact ? 'justify-center px-0' : ''}`}
                >
                  <Icon name={n.icon} className="size-[18px] shrink-0" />
                  {!compact && <span className="truncate">{n.label}</span>}
                  {!compact && unread > 0 && n.label.includes('看板') && (
                    <span className="ml-auto rounded-full bg-rose-500 px-1.5 py-px text-[10px] font-semibold text-white">
                      {unread}
                    </span>
                  )}
                  {compact && unread > 0 && n.label.includes('看板') && (
                    <span className="absolute top-1 right-1.5 size-1.5 rounded-full bg-rose-500" />
                  )}
                </NavLink>
              ))}
            </div>
          </div>
        ))}
      </nav>

      <div className={`mx-2.5 mb-3 rounded-ctl border border-white/[0.07] bg-white/[0.04] ${compact ? 'p-2' : 'p-2.5'}`}>
        {compact ? (
          <div className="flex justify-center" title={STATUS_TEXT[status]}>
            <span className={`size-2 rounded-full ${STATUS_DOT[status]}`} />
          </div>
        ) : (
          <>
            <div className="flex items-center gap-2 text-[0.6875rem] text-emerald-100/50">
              <span className={`size-1.5 rounded-full ${STATUS_DOT[status]}`} />
              {STATUS_TEXT[status]}
            </div>
            <div className="mt-2.5 flex items-center gap-2">
              <span className="grid size-8 shrink-0 place-items-center rounded-full bg-white/10 text-xs font-semibold text-white">
                {user.display_name?.slice(0, 1) || '?'}
              </span>
              <div className="min-w-0 flex-1 leading-tight">
                <div className="truncate text-[0.8125rem] text-white">{user.display_name}</div>
                <div className="text-[0.6875rem] text-emerald-100/40">{roleLabel}</div>
              </div>
              <button
                type="button"
                onClick={() => void doLogout()}
                className="shrink-0 rounded-sm p-1.5 text-emerald-100/40 transition-colors hover:bg-white/10 hover:text-white"
                aria-label="退出登录"
                title="退出登录"
              >
                <Icon name="logout" className="size-4" />
              </button>
            </div>
          </>
        )}
      </div>
    </>
  )

  return (
    <div className="flex min-h-full">
      {/* 桌面侧栏：sticky 全高，深色面 + 右侧极细描边 */}
      <aside
        className={`sticky top-0 hidden h-screen shrink-0 flex-col border-r border-black/40 bg-nav-950 transition-[width] duration-200 md:flex ${
          collapsed ? 'w-[68px]' : 'w-[248px]'
        }`}
        style={{
          backgroundImage:
            'radial-gradient(28rem 22rem at 0% -6%, rgba(16,185,129,0.16), transparent 60%), radial-gradient(22rem 18rem at 110% 108%, rgba(14,116,144,0.18), transparent 62%)',
          boxShadow: 'var(--shadow-nav)',
        }}
      >
        {sidebarBody(collapsed)}
        {collapsed && (
          <button
            type="button"
            onClick={() => setCollapsed(false)}
            className="mx-auto mb-3 rounded-sm p-1.5 text-emerald-100/40 transition-colors hover:bg-white/10 hover:text-white"
            aria-label="展开侧栏"
          >
            <Icon name="expand" className="size-4" />
          </button>
        )}
      </aside>

      {/* 小屏抽屉 */}
      {drawer && (
        <div className="fixed inset-0 z-50 md:hidden">
          <div className="overlay" onClick={() => setDrawer(false)} />
          <aside
            className="animate-slide-in absolute inset-y-0 left-0 flex w-[262px] flex-col bg-nav-950"
            style={{
              backgroundImage:
                'radial-gradient(28rem 22rem at 0% -6%, rgba(16,185,129,0.16), transparent 60%), radial-gradient(22rem 18rem at 110% 108%, rgba(14,116,144,0.18), transparent 62%)',
              boxShadow: 'var(--shadow-nav)',
            }}
          >
            {sidebarBody(false)}
          </aside>
        </div>
      )}

      <div className="flex min-w-0 flex-1 flex-col">
        {/* 顶栏：面包屑 + 连接状态 + 未读；玻璃质地在滚动时保持内容可见 */}
        <header className="sticky top-0 z-30 border-b border-slate-900/[0.07] glass-strong">
          <div className="mx-auto flex h-16 w-full max-w-[1440px] items-center gap-3 px-4 lg:px-8">
            <button
              type="button"
              onClick={() => setDrawer(true)}
              className="-ml-1 rounded-sm p-2 text-slate-500 transition-colors hover:bg-ink-700 hover:text-slate-900 md:hidden"
              aria-label="打开导航"
            >
              <Icon name="menu" className="size-5" />
            </button>

            <div className="flex min-w-0 items-center gap-2.5 text-[0.8125rem]">
              <span className="hidden shrink-0 text-slate-500 sm:inline">{ROLE_SPACE[user.role]}</span>
              <span className="hidden h-3.5 w-px bg-ink-700 sm:inline" />
              <span className="truncate font-medium tracking-[-0.01em] text-slate-900">{current?.label ?? '概览'}</span>
            </div>

            <div className="ml-auto flex items-center gap-2">
              <span className="chip hidden border-ink-600 bg-white/80 text-slate-600 sm:inline-flex">
                <span className={`size-1.5 rounded-full ${STATUS_DOT[status]}`} />
                {STATUS_TEXT[status]}
              </span>
              <button
                type="button"
                onClick={() => setUnread(0)}
                className="relative rounded-sm p-2 text-slate-500 transition-colors hover:bg-ink-700 hover:text-slate-900"
                aria-label={`未读提醒 ${unread} 条`}
                title={unread > 0 ? `${unread} 条未读提醒` : '暂无未读提醒'}
              >
                <Icon name="bell" className="size-[18px]" />
                {unread > 0 && (
                  <span className="absolute top-1 right-1 grid min-w-3.5 place-items-center rounded-full bg-rose-500 px-1 text-[9px] font-semibold leading-[14px] text-white">
                    {unread > 99 ? '99+' : unread}
                  </span>
                )}
              </button>
            </div>
          </div>
        </header>

        <main className="min-w-0 flex-1 px-4 py-6 lg:px-8 lg:py-8">
          <div className="mx-auto w-full max-w-[1440px]">
            <Outlet context={{ unread, clearUnread: () => setUnread(0) }} />
          </div>
        </main>
      </div>

      {/* 危险 / 呼叫老师的强提醒：全屏红框 + 直接确认入口 */}
      {danger && (
        <div
          key={danger.event_id}
          className="fixed inset-x-4 top-4 z-40 mx-auto max-w-2xl animate-danger rounded-card border border-danger-500/30 bg-white/95 p-4 shadow-pop backdrop-blur-xl"
          role="alert"
        >
          <div className="flex items-start gap-3">
            <span className="grid size-9 shrink-0 place-items-center rounded-full bg-danger-500/10 text-danger-500">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" className="size-5" aria-hidden>
                <path d="M12 8.5v5M12 17h.01" strokeLinecap="round" />
                <path d="M10.3 3.9 2.6 17.2A2 2 0 0 0 4.3 20.2h15.4a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z" strokeLinejoin="round" />
              </svg>
            </span>
            <div className="min-w-0 flex-1">
              <div className="font-semibold text-danger-500">
                {danger.kind === 'danger' ? '危险操作强提醒' : '学生呼叫老师'} · {danger.student_name}
              </div>
              <div className="text-sm text-slate-700">{danger.message}</div>
              <div className="text-xs text-slate-500">{fmtTime(danger.ts)}</div>
            </div>
            <Button variant="danger" size="sm" onClick={() => ack(danger)}>
              已处理
            </Button>
          </div>
        </div>
      )}

      {toast && (
        <div className="fixed right-4 bottom-4 z-40 animate-toast-in rounded-card border border-slate-900/[0.07] bg-white/95 px-4 py-2.5 text-sm text-slate-700 shadow-pop backdrop-blur-xl">
          {toast}
        </div>
      )}
    </div>
  )
}
