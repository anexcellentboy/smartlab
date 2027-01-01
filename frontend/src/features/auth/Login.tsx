/**
 * 登录页：左侧品牌视觉（深色面 + 极光 + 网格），右侧玻璃表单。
 *
 * 原来是「一屏白底居中一张卡」，在局域网投影/大屏上显得空而单薄；
 * 分屏后既有产品气质，也不需要任何图片资源（纯 CSS 渐变 + 网格绘制）。
 */
import { useEffect, useState } from 'react'
import { Link, Navigate, useLocation, useNavigate } from 'react-router-dom'
import { adminHome } from '@/lib/adminPerms'
import { humanize } from '@/lib/api'
import { BRAND } from '@/lib/brand'
import type { User } from '@/lib/types'
import { useAuth } from '@/features/auth/authStore'
import { Button, Field, Spinner } from '@/components/ui'

const HOME: Record<string, string> = {
  admin: '/admin',
  teacher: '/teacher',
  student: '/student',
}

/** 管理员按被授予的权限落到第一个可用页面 */
const homeOf = (u: User) => (u.role === 'admin' ? adminHome(u) : HOME[u.role] ?? '/')

/** 模块级求值：渲染期调用 Date 属不纯操作，会让 React Compiler 跳过优化 */
const YEAR = new Date().getFullYear()

const HIGHLIGHTS = [
  { icon: 'M3 12h3.4L9 6.4 12.6 18 15.4 12H21', title: '实时研判', desc: '边缘视觉逐帧核对查验点，异常当场落到座位' },
  { icon: 'M12 3l7 3v6c0 4.2-2.9 7.6-7 9-4.1-1.4-7-4.8-7-9V6z', title: '危险红线', desc: '触碰红线即刻强提醒，教师端一键确认处理' },
  { icon: 'M4 5.5A2.5 2.5 0 0 1 6.5 3H20v15H6.5A2.5 2.5 0 0 0 4 20.5z', title: '全程留痕', desc: '录像与判定同轴对齐，课后复盘有据可依' },
]

export default function Login() {
  const { user, login, loading, bootstrap, sessionExpired } = useAuth()
  const nav = useNavigate()
  const loc = useLocation()
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [resolved, setResolved] = useState(false)
  // 被守卫送过来时带着来源路径（如登录态过期前所在的页面）：登录后原路返回
  const fromState = (loc.state as { from?: string } | null)?.from
  const from = fromState?.startsWith('/') ? fromState : undefined

  useEffect(() => {
    setResolved(!loading)
  }, [loading])

  // 直接访问 /login 时 store 尚未 bootstrap：必须等它判定完再决定去留，
  // 否则刚登录成功就会被「未登录 → 跳登录页」的守卫反复踢回去。
  // 被动下线（sessionExpired）时刚判定失败过，不再重复探测一遍。
  useEffect(() => {
    if (!user && !sessionExpired) void bootstrap()
  }, [user, sessionExpired, bootstrap])

  if (loading || (!user && !resolved)) {
    return (
      <div className="grid h-full place-items-center">
        <Spinner className="size-6 text-brand-500" />
      </div>
    )
  }
  if (user) return <Navigate to={from ?? homeOf(user)} replace />

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setErr(null)
    setBusy(true)
    try {
      const u = await login(username.trim(), password)
      nav(from ?? homeOf(u), { replace: true })
    } catch (e2) {
      setErr(humanize(e2))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="grid min-h-full lg:grid-cols-[minmax(0,1.05fr)_minmax(0,1fr)]">
      {/* 左：品牌面。小屏隐藏，避免表单被挤到需要滚动的半屏 */}
      <section
        className="relative hidden overflow-hidden bg-nav-950 px-14 py-12 lg:flex lg:flex-col"
        style={{
          backgroundImage:
            'radial-gradient(38rem 30rem at 8% -8%, rgba(16,185,129,0.22), transparent 62%), radial-gradient(34rem 26rem at 96% 104%, rgba(14,116,144,0.26), transparent 60%)',
        }}
      >
        {/* 极光：两块缓慢漂移的品牌色光斑，给静态深色面一点呼吸 */}
        <div aria-hidden className="pointer-events-none absolute inset-0 overflow-hidden">
          <div className="animate-aurora absolute -top-24 -left-16 size-[28rem] rounded-full bg-emerald-400/10 blur-3xl" />
          <div
            className="animate-aurora absolute -right-24 bottom-0 size-[26rem] rounded-full bg-cyan-400/10 blur-3xl"
            style={{ animationDelay: '-6s', animationDuration: '24s' }}
          />
        </div>
        <div aria-hidden className="grid-bg pointer-events-none absolute inset-0 opacity-[0.35] mix-blend-plus-lighter" />

        <div className="relative flex items-center gap-3">
          <span className="grid size-10 place-items-center overflow-hidden rounded-ctl bg-gradient-to-br from-emerald-400 to-teal-600 text-white shadow-[0_10px_30px_-10px_rgba(16,185,129,0.9)]">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" className="size-5" aria-hidden>
              <path d="M9 3h6M10 3v6.2L4.6 18a2 2 0 0 0 1.7 3h11.4a2 2 0 0 0 1.7-3L14 9.2V3" />
              <path d="M7.4 15h9.2" />
            </svg>
          </span>
          <div className="leading-tight">
            <div className="text-[0.9375rem] font-semibold text-white">{BRAND.title}</div>
            <div className="text-[0.6875rem] tracking-wide text-emerald-100/45">{BRAND.tagline}</div>
          </div>
        </div>

        <div className="relative mt-auto mb-auto max-w-lg py-12">
          <div className="mb-5 inline-flex items-center gap-2 rounded-full border border-white/10 bg-white/[0.06] px-3 py-1 text-[0.6875rem] text-emerald-100/70">
            <span className="size-1.5 rounded-full bg-emerald-400" />
            局域网部署 · 数据不出校
          </div>
          <h1 className="text-[2.35rem] leading-[1.15] font-semibold tracking-[-0.03em] text-white">
            让每一次实验
            <br />
            <span className="bg-gradient-to-r from-emerald-300 via-teal-200 to-cyan-300 bg-clip-text text-transparent">
              都被看见、被记录
            </span>
          </h1>
          <p className="mt-4 max-w-md text-[0.9375rem] leading-relaxed text-emerald-50/55">
            摄像头与座位表绑定，AI 按查验点逐项判定；教师看板上，谁、在哪个步骤、出了什么问题，一眼可见。
          </p>

          <ul className="mt-9 space-y-4">
            {HIGHLIGHTS.map((h) => (
              <li key={h.title} className="flex items-start gap-3">
                <span className="grid size-8 shrink-0 place-items-center rounded-sm border border-white/10 bg-white/[0.06] text-emerald-300">
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" className="size-4" aria-hidden>
                    <path d={h.icon} />
                  </svg>
                </span>
                <div className="min-w-0">
                  <div className="text-[0.875rem] font-medium text-emerald-50/90">{h.title}</div>
                  <div className="text-[0.8125rem] text-emerald-100/40">{h.desc}</div>
                </div>
              </li>
            ))}
          </ul>
        </div>

        <div className="relative text-[0.6875rem] text-emerald-100/30">© {YEAR} {BRAND.short_name} · 仅限校内网络访问</div>
      </section>

      {/* 右：表单 */}
      <section className="relative flex items-center justify-center px-6 py-12">
        <div aria-hidden className="grid-bg pointer-events-none absolute inset-0 opacity-60 lg:hidden" />
        <div className="relative w-full max-w-[26rem]">
          <div className="mb-7 flex items-center gap-3 lg:hidden">
            <span className="grid size-10 place-items-center overflow-hidden rounded-ctl bg-gradient-to-br from-brand-400 to-brand-600 text-white shadow-sm">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" className="size-5" aria-hidden>
                <path d="M9 3h6M10 3v6.2L4.6 18a2 2 0 0 0 1.7 3h11.4a2 2 0 0 0 1.7-3L14 9.2V3" />
              </svg>
            </span>
            <div className="text-[0.9375rem] font-semibold text-slate-900">{BRAND.title}</div>
          </div>

          <div className="mb-6">
            <div className="eyebrow mb-2">账号登录</div>
            <h2 className="text-[1.625rem] font-semibold tracking-[-0.02em] text-slate-900">欢迎回来</h2>
            <p className="mt-1.5 text-sm text-slate-500">使用学校分配的账号进入工作台</p>
          </div>

          <form
            onSubmit={submit}
            className="rounded-card border border-slate-900/[0.07] bg-white/85 p-6 shadow-elevated glass-strong"
          >
            <div className="space-y-4">
              <Field label="用户名" htmlFor="username">
                <input
                  id="username"
                  className="input"
                  placeholder="请输入用户名"
                  autoComplete="username"
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  required
                />
              </Field>
              <Field label="密码" htmlFor="password">
                <input
                  id="password"
                  type="password"
                  className="input"
                  placeholder="请输入密码"
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  required
                />
              </Field>
            </div>
            {sessionExpired && !err && (
              <div className="note note-warn mt-4">登录状态已失效，请重新登录</div>
            )}
            {err && (
              <div className="note note-danger mt-4 flex items-start gap-2">
                <span className="min-w-0">{err}</span>
              </div>
            )}
            <Button className="mt-5 w-full" type="submit" loading={busy}>
              {busy ? null : '登录'}
            </Button>
            <p className="mt-4 text-center text-[0.75rem] text-slate-500">首次部署请用管理员账号登录后立即修改密码</p>
          </form>

          {/* 两个专用端各占一行：入口与说明不挤在一起 */}
          <div className="mt-4 space-y-1 text-center text-[0.75rem]">
            <p>
              <Link to="/classroom" className="text-brand-500 hover:underline">
                教室专用端 →
              </Link>
              <span className="ml-1.5 text-slate-500">班级大屏看本班实验任务</span>
            </p>
            <p>
              <Link to="/terminal" className="text-brand-500 hover:underline">
                实验室专用端 →
              </Link>
              <span className="ml-1.5 text-slate-500">常驻实验室的公用设备</span>
            </p>
          </div>

          <div className="mt-6 flex items-center justify-center gap-4 text-[0.6875rem] text-slate-500">
            <span className="flex items-center gap-1.5">
              <span className="size-1.5 rounded-full bg-ok-400" />
              局域网内网直连
            </span>
            <span className="h-3 w-px bg-slate-200" />
            <span>AI 视觉研判</span>
            <span className="h-3 w-px bg-slate-200" />
            <span>实时告警</span>
          </div>
        </div>
      </section>
    </div>
  )
}
