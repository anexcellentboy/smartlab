import { Suspense, lazy, useEffect, type ComponentType, type ReactNode } from 'react'
import { Navigate, Route, Routes, useLocation } from 'react-router-dom'
import AppShell from '@/app/AppShell'
import { ErrorBoundary } from '@/components/ErrorBoundary'
import { Spinner } from '@/components/ui'
import { adminCan, adminHome } from '@/lib/adminPerms'
import type { AdminPermission, Role, User } from '@/lib/types'
import { useAuth } from '@/features/auth/authStore'

/**
 * 路由加载器：
 * - 登录态路由使用懒加载 + chunk + 兜底（兜底失败整页刷新拿新的入口清单）
 * - CatchAll 路由本身保留（已登录用户访问不存在的路径直接跳回自己的首页）
 */
const CHUNK_RETRY_KEY = 'lab.chunk-reloaded'

/**
 * 懒加载 + 旧 chunk 失效兜底。
 *
 * 发版后浏览器手里的入口文件指向已被替换的分片，动态 import 会 404。
 * 这里先整页刷新一次去拿新的入口清单；同一会话只刷一次，避免断网时无限刷新。
 */
function lazyRoute(loader: () => Promise<{ default: ComponentType }>) {
  return lazy(async () => {
    try {
      const mod = await loader()
      try {
        window.sessionStorage.removeItem(CHUNK_RETRY_KEY)
      } catch {
        // 隐私模式下 storage 不可用：拿不到标记就当作已重试过，别在这里再刷一次
      }
      return mod
    } catch (err) {
      console.error('路由加载失败', err)
      try {
        if (!window.sessionStorage.getItem(CHUNK_RETRY_KEY)) {
          window.sessionStorage.setItem(CHUNK_RETRY_KEY, '1')
          window.location.reload()
        }
      } catch {
        // storage 不可用时只展示兜底，不刷新
      }
      return { default: CatchAllFailure }
    }
  })
}

const Login = lazyRoute(() => import('@/features/auth/Login'))
const AdminAudit = lazyRoute(() => import('@/features/admin/Audit'))
const AdminSystem = lazyRoute(() => import('@/features/admin/System'))
const AdminUsers = lazyRoute(() => import('@/features/accounts/Users'))
const MetaManage = lazyRoute(() => import('@/features/meta/MetaManage'))
const TeacherBoard = lazyRoute(() => import('@/features/session/Board'))
const TeacherExperiments = lazyRoute(() => import('@/features/experiments/Experiments'))
const TeacherLabs = lazyRoute(() => import('@/features/labs/Labs'))
const TeacherReviews = lazyRoute(() => import('@/features/session/Reviews'))
const TeacherStudents = lazyRoute(() => import('@/features/accounts/Students'))
const StudentHistory = lazyRoute(() => import('@/features/student/History'))
const StudentHome = lazyRoute(() => import('@/features/student/Home'))
const StudentJoin = lazyRoute(() => import('@/features/student/Join'))
/* 专用端：常驻教室/实验室的公用设备，独立于三个角色工作台 */
const Classroom = lazyRoute(() => import('@/features/classroom/Classroom'))
const Terminal = lazyRoute(() => import('@/features/terminal/Terminal'))

const ALL_ROLES: Role[] = ['admin', 'teacher', 'student']
// 各角色登录后的首页；专用端 /terminal 不需要账号，也不在这里分流
const HOME: Record<Role, string> = {
  admin: '/admin', teacher: '/teacher', student: '/student',
}

/** 登录后的落点：管理员按权限决定（没有账号权限时不能停在 /admin） */
function homeFor(user: User): string {
  return user.role === 'admin' ? adminHome(user) : HOME[user.role]
}

type PageDef = { path: string; roles: Role[]; Comp: ComponentType; perm?: AdminPermission }
const PAGES: PageDef[] = [
  { path: '/teacher', roles: ['teacher'], Comp: TeacherBoard },
  { path: '/teacher/students', roles: ['teacher'], Comp: TeacherStudents },
  { path: '/teacher/experiments', roles: ['teacher'], Comp: TeacherExperiments },
  { path: '/teacher/labs', roles: ['teacher'], Comp: TeacherLabs },
  { path: '/teacher/reviews', roles: ['teacher'], Comp: TeacherReviews },
  { path: '/student', roles: ['student'], Comp: StudentHome },
  { path: '/student/join', roles: ['student'], Comp: StudentJoin },
  { path: '/student/history', roles: ['student'], Comp: StudentHistory },
  { path: '/admin', roles: ['admin'], Comp: AdminUsers, perm: 'accounts' },
  { path: '/admin/experiments', roles: ['admin'], Comp: TeacherExperiments, perm: 'experiments' },
  { path: '/admin/labs', roles: ['admin'], Comp: TeacherLabs, perm: 'labs' },
  { path: '/admin/meta', roles: ['admin'], Comp: MetaManage, perm: 'meta' },
  { path: '/admin/audit', roles: ['admin'], Comp: AdminAudit, perm: 'audit' },
  { path: '/admin/system', roles: ['admin'], Comp: AdminSystem, perm: 'system' },
]

/**
 * 会话守卫：整个工作台（AppShell + 页面）都要求有登录态。
 *
 * 必须包在 AppShell 外层 —— AppShell 在 user 为空时直接不渲染 Outlet，
 * 内层 Guard 根本没机会执行跳转，登录态一失效就只剩一片空白。
 */
const RequireAuth = ({ children }: { children: ReactNode }) => {
  const { user, loading } = useAuth()
  const loc = useLocation()
  if (loading) {
    return (
      <div className="grid min-h-[50vh] place-items-center">
        <Spinner className="size-6 text-brand-500" />
      </div>
    )
  }
  // 未登录 / 登录态失效：记住来源（含查询串），登录成功后原路返回
  if (!user) return <Navigate to="/login" replace state={{ from: loc.pathname + loc.search }} />
  return <>{children}</>
}

/** 普通管理员什么权限都没被授予时的兜底页（否则会在唯一入口来回跳） */
function NoAdminAccess() {
  return (
    <div className="card p-8 text-center">
      <div className="text-sm font-medium text-slate-900">当前账号还没有任何管理权限</div>
      <div className="mt-1 text-xs text-slate-500">请联系超级管理员为你开通需要使用的管理模块。</div>
    </div>
  )
}

/**
 * 受保护页面：路径与角色对应，顺序即侧栏顺序；
 * 管理员页面还要校验模块权限（超级管理员恒通过）。
 */
const Guard = ({ roles, perm, children }: { roles: Role[]; perm?: AdminPermission; children: ReactNode }) => {
  const user = useAuth((s) => s.user)
  const loc = useLocation()
  // 登录态由外层 RequireAuth 保证，这里只做角色分流
  if (!user) return <Navigate to="/login" replace />
  if (!roles.includes(user.role)) return <Navigate to={homeFor(user)} replace />
  if (perm && !adminCan(user, perm)) {
    const home = adminHome(user)
    // 连一个管理权限都没有：停在当前页给出提示，避免自己跳自己
    if (home === loc.pathname) return <NoAdminAccess />
    return <Navigate to={home} replace />
  }
  return <>{children}</>
}

function PageFallback() {
  return (
    <div className="grid min-h-[50vh] place-items-center py-16">
      <Spinner className="size-6 text-brand-500" />
    </div>
  )
}

/**
 * chunk 加载彻底失败时的兜底页：整页刷新仍拿不到分片（如断网）才会看到它
 */
function CatchAllFailure() {
  return <div className="text-center p-8 text-slate-500">此页面加载失败，已尝试重试，请刷新重试</div>
}

/** 未匹配的路径：已登录回自己的首页，未登录去登录页 */
function CatchAll() {
  const { user, loading } = useAuth()
  if (loading) return <PageFallback />
  return <Navigate to={user ? homeFor(user) : '/login'} replace />
}

export default function App() {
  const bootstrap = useAuth((s) => s.bootstrap)
  const loc = useLocation()
  useEffect(() => {
    void bootstrap()
  }, [bootstrap])
  return (
    <ErrorBoundary key={loc.pathname} title="应用出错了">
      <Suspense fallback={<PageFallback />}>
        <Routes>
          <Route path="/login" element={<Login />} />
          {/* 专用端不需要登录守卫：教室端选班级即可看本班任务，实验室端先登记设备位置 */}
          <Route path="/classroom" element={<Classroom />} />
          <Route path="/terminal" element={<Terminal />} />
          <Route element={<RequireAuth><AppShell /></RequireAuth>}>
            {PAGES.map(({ path, roles, perm, Comp }) => (
              <Route
                key={path}
                path={path}
                element={
                  <Guard roles={roles} perm={perm}>
                    <Comp />
                  </Guard>
                }
              />
            ))}
          </Route>
          <Route path="*" element={<CatchAll />} />
        </Routes>
      </Suspense>
    </ErrorBoundary>
  )
}

/** 角色清单导出给侧栏/调试用（与 PAGES 同源，避免两处写死） */
export { ALL_ROLES }
