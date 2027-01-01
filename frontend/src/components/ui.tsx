/** 轻量 UI 原子与状态提示。 */
import type { ButtonHTMLAttributes, ReactNode } from 'react'

export function Spinner({ className = '' }: { className?: string }) {
  return (
    <span
      className={`inline-block size-4 animate-spin rounded-full border-2 border-current border-t-transparent ${className}`}
      role="status"
      aria-label="加载中"
    />
  )
}

export function Loading({ text = '加载中…' }: { text?: string }) {
  return (
    <div className="flex items-center justify-center gap-2 py-12 text-sm text-slate-500">
      <Spinner />
      {text}
    </div>
  )
}

export function ErrorBox({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div className="note note-danger items-center">
      <span className="min-w-0 flex-1">{message}</span>
      {onRetry && (
        <button className="btn btn-ghost btn-sm shrink-0" onClick={onRetry} type="button">
          重试
        </button>
      )}
    </div>
  )
}

/** 空态：图标装在圆形浅底里，比一个裸图标更有「被设计过」的完成度 */
export function Empty({ text, action, icon }: { text: string; action?: ReactNode; icon?: ReactNode }) {
  return (
    <div className="flex flex-col items-center gap-3 py-12 text-center">
      <span className="grid size-11 place-items-center rounded-full bg-ink-700 text-slate-500">
        {icon ?? (
          <svg
            className="size-5"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden
          >
            <path d="M3 7.5 12 3l9 4.5M3 7.5V17l9 4.5 9-4.5V7.5M3 7.5 12 12l9-4.5" />
          </svg>
        )}
      </span>
      <span className="max-w-sm text-sm text-slate-500">{text}</span>
      {action}
    </div>
  )
}

/** 虚线空态：用于「放点什么进来」的可操作区域，与普通空态区分 */
export function EmptySlot({ text, action }: { text: string; action?: ReactNode }) {
  return (
    <div className="empty-dashed">
      <span>{text}</span>
      {action}
    </div>
  )
}

const SEVERITY_STYLE: Record<string, string> = {
  info: 'bg-sky-100 text-sky-700',
  pass: 'bg-ok-400/15 text-ok-400',
  ok: 'bg-ok-400/15 text-ok-400',
  warn: 'bg-warn-500/15 text-warn-500',
  fail: 'bg-danger-500/15 text-danger-500',
  danger: 'bg-danger-500/20 text-danger-500',
  unknown: 'bg-ink-700 text-slate-600',
}

export function Badge({ tone = 'info', children }: { tone?: string; children: ReactNode }) {
  return <span className={`chip ${SEVERITY_STYLE[tone] ?? SEVERITY_STYLE.info}`}>{children}</span>
}

export function Modal({
  open,
  title,
  onClose,
  children,
  width = 'max-w-lg',
}: {
  open: boolean
  title: string
  onClose: () => void
  children: ReactNode
  width?: string
}) {
  if (!open) return null
  return (
    <div className="overlay flex items-center justify-center p-4" onClick={onClose}>
      <div
        className={`modal-panel w-full ${width} max-h-[86vh] overflow-y-auto p-5`}
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-modal="true"
        aria-label={title}
      >
        <div className="mb-4 flex items-center justify-between gap-4">
          <h3 className="text-lg font-semibold tracking-[-0.01em] text-slate-900">{title}</h3>
          <button
            className="grid size-7 shrink-0 place-items-center rounded-sm text-slate-500 transition-colors hover:bg-ink-700 hover:text-slate-700"
            onClick={onClose}
            type="button"
            aria-label="关闭"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" className="size-4" aria-hidden>
              <path d="M6 6l12 12M18 6 6 18" />
            </svg>
          </button>
        </div>
        {children}
      </div>
    </div>
  )
}

export function Progress({ value, total, tone = 'brand' }: { value: number; total: number; tone?: string }) {
  const pct = total > 0 ? Math.round((value / total) * 100) : 0
  const bg = tone === 'danger' ? 'bg-danger-500' : tone === 'warn' ? 'bg-warn-500' : 'bg-brand-500'
  return (
    <div className="h-1.5 w-full overflow-hidden rounded-full bg-ink-700">
      <div className={`h-full rounded-full ${bg} transition-all duration-500`} style={{ width: `${pct}%` }} />
    </div>
  )
}

export function StatusDot({ status }: { status: 'live' | 'sse' | 'polling' | 'connecting' }) {
  const map = {
    live: ['bg-ok-400', '实时'],
    sse: ['bg-sky-400', 'SSE'],
    polling: ['bg-warn-400', '轮询'],
    connecting: ['bg-slate-500 animate-pulse', '连接中'],
  } as const
  const [cls, text] = map[status]
  return (
    <span className="chip bg-ink-700 text-slate-600">
      <span className={`size-1.5 rounded-full ${cls}`} />
      {text}
    </span>
  )
}

export function fmtTime(iso?: string | null) {
  if (!iso) return '—'
  const d = new Date(iso.endsWith('Z') || iso.includes('+') ? iso : `${iso}Z`)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleTimeString('zh-CN', { hour12: false })
}

export function fmtDateTime(iso?: string | null) {
  if (!iso) return '—'
  const d = new Date(iso.endsWith('Z') || iso.includes('+') ? iso : `${iso}Z`)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString('zh-CN', { hour12: false })
}

/* ---------------------------------------------------------------------------
 * 以下是把各页面里手写的样式组合收敛成的原子。
 * 之前 11 个页面各写各的：`btn btn-primary`（btn 重复两遍）、label + input
 * 手拼、页头三行重复。改视觉要改 11 个文件，改一处漏十处。
 * ------------------------------------------------------------------------- */

const BTN_VARIANT = { primary: 'btn-primary', ghost: 'btn-ghost', danger: 'btn-danger' } as const

export function Button({
  variant = 'primary',
  size = 'md',
  loading = false,
  className = '',
  type = 'button',
  children,
  ...rest
}: {
  variant?: keyof typeof BTN_VARIANT
  size?: 'sm' | 'md'
  loading?: boolean
} & ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button
      type={type}
      className={`btn ${BTN_VARIANT[variant]} ${size === 'sm' ? 'btn-sm' : ''} ${className}`}
      {...rest}
      disabled={rest.disabled || loading}
    >
      {loading && <Spinner className="size-3.5" />}
      {children}
    </button>
  )
}

/** 表单项：label + 控件 + 提示/错误，统一间距与错误色 */
export function Field({
  label,
  htmlFor,
  hint,
  error,
  className = '',
  children,
}: {
  label?: string
  htmlFor?: string
  hint?: string
  error?: string | null
  className?: string
  children: ReactNode
}) {
  return (
    <div className={className}>
      {label && (
        <label className="label" htmlFor={htmlFor}>
          {label}
        </label>
      )}
      {children}
      {error ? (
        <p className="mt-1 text-xs text-danger-500">{error}</p>
      ) : hint ? (
        <p className="mt-1 text-xs text-slate-500">{hint}</p>
      ) : null}
    </div>
  )
}

/** 页签：筛选「全部 / 我的 / 共享」这类同质切换 */
export function Tabs<T extends string>({
  value,
  onChange,
  items,
  className = '',
}: {
  value: T
  onChange: (v: T) => void
  items: { key: T; label: string; count?: number }[]
  className?: string
}) {
  return (
    <div className={`seg ${className}`} role="tablist">
      {items.map((it) => (
        <button
          key={it.key}
          type="button"
          role="tab"
          aria-selected={value === it.key}
          data-active={value === it.key}
          onClick={() => onChange(it.key)}
          className="seg-item"
        >
          {it.label}
          {typeof it.count === 'number' && <span className="num ml-1 text-slate-500">{it.count}</span>}
        </button>
      ))}
    </div>
  )
}

/**
 * 页头：眉标 + 标题 + 说明 + 右侧操作。
 *
 * 视觉结构从「一条分割线」改为「留白 + 轻量眉标」：分割线在浅色背景上会把
 * 页面切成上下两块，去掉后内容与页头连成一片，更像仪表盘而非后台表单。
 */
export function PageHeader({
  title,
  desc,
  actions,
  eyebrow,
}: {
  title: ReactNode
  desc?: ReactNode
  actions?: ReactNode
  eyebrow?: ReactNode
}) {
  return (
    <header className="flex flex-wrap items-end justify-between gap-x-6 gap-y-3">
      <div className="min-w-0">
        {eyebrow && <div className="eyebrow mb-2 flex items-center gap-2">{eyebrow}</div>}
        <h1 className="text-[1.5rem] leading-tight font-semibold tracking-[-0.02em] text-slate-900">{title}</h1>
        {desc && <p className="mt-1.5 max-w-3xl text-sm text-slate-500">{desc}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </header>
  )
}

/**
 * KPI 数字块：眉标（说明这是什么）+ 渐变数字（这是多少）+ 可选单位/脚注。
 *
 * 之前账号页与复盘页各写了一套 Stat，字号、层级、颜色都不一样；
 * 统一到这里之后，「一排数字」在任何页面都是同一种仪表盘语言。
 */
export function Stat({
  label,
  value,
  unit,
  hint,
  tone = 'brand',
  className = '',
  children,
}: {
  label: ReactNode
  value: ReactNode
  unit?: ReactNode
  hint?: ReactNode
  tone?: 'brand' | 'warn' | 'danger' | 'ok' | 'plain'
  className?: string
  children?: ReactNode
}) {
  const toneClass =
    tone === 'warn'
      ? 'text-warn-500'
      : tone === 'danger'
        ? 'text-danger-500'
        : tone === 'ok'
          ? 'text-ok-400'
          : tone === 'plain'
            ? 'text-slate-900'
            : ''
  return (
    <div className={`panel px-4 py-3.5 ${className}`}>
      <div className="eyebrow mb-2 truncate">{label}</div>
      <div className="flex items-baseline gap-1">
        <span className={`stat-value ${toneClass}`}>{value}</span>
        {unit && <span className="text-xs text-slate-500">{unit}</span>}
      </div>
      {hint && <div className="mt-1.5 truncate text-xs text-slate-500">{hint}</div>}
      {children && <div className="mt-2.5">{children}</div>}
    </div>
  )
}

/**
 * 提示条：语义色统一由 .note 系列控制，替代各页面手写的色块。
 *
 * 色调类名写成字面量映射而不是 `note-${tone}` 拼接：
 * 拼接出来的类名在构建期无法被扫描器识别，基础 .note 样式会被整条丢掉。
 */
const NOTE_TONE: Record<'info' | 'brand' | 'warn' | 'danger' | 'ok', string> = {
  info: 'note-info',
  brand: 'note-brand',
  warn: 'note-warn',
  danger: 'note-danger',
  ok: 'note-ok',
}

export function Note({
  tone = 'info',
  title,
  children,
  action,
  role,
  className = '',
}: {
  tone?: 'info' | 'brand' | 'warn' | 'danger' | 'ok'
  title?: ReactNode
  children?: ReactNode
  action?: ReactNode
  role?: 'status' | 'alert'
  className?: string
}) {
  return (
    <div className={`note ${NOTE_TONE[tone]} flex items-start gap-3 ${className}`} role={role}>
      <div className="min-w-0 flex-1">
        {title && <div className="font-semibold">{title}</div>}
        {children && <div className={title ? 'mt-0.5 opacity-90' : ''}>{children}</div>}
      </div>
      {action && <div className="shrink-0">{action}</div>}
    </div>
  )
}

/**
 * 分页器：账号页 / 学生页 / 审计页三处重复实现，收敛成一个。
 * 首页/末页禁用态明确，避免用户点出空页。
 */
export function Pagination({
  page,
  total,
  pageSize,
  onPage,
}: {
  page: number
  total: number
  pageSize: number
  onPage: (p: number) => void
}) {
  const pages = Math.max(1, Math.ceil(total / Math.max(1, pageSize)))
  const from = total === 0 ? 0 : (page - 1) * pageSize + 1
  const to = Math.min(total, page * pageSize)
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 text-sm text-slate-500">
      <span className="num">
        {total === 0 ? '暂无数据' : `第 ${from}-${to} 条 / 共 ${total} 条`}
      </span>
      <div className="flex items-center gap-2">
        <Button variant="ghost" size="sm" disabled={page <= 1} onClick={() => onPage(page - 1)}>
          上一页
        </Button>
        <span className="num px-1 text-slate-600">
          {page} / {pages}
        </span>
        <Button variant="ghost" size="sm" disabled={page >= pages} onClick={() => onPage(page + 1)}>
          下一页
        </Button>
      </div>
    </div>
  )
}

/** 骨架块：表格/卡片首次加载用，比整页 Spinner 少一次布局跳动 */
export function Skeleton({ className = '' }: { className?: string }) {
  return <div className={`skeleton ${className}`} />
}

/** 骨架列表：整页 Spinner 的替代品，先给出行高再填数据 */
export function SkeletonRows({ rows = 4, className = '' }: { rows?: number; className?: string }) {
  return (
    <div className={`space-y-2.5 ${className}`} aria-busy="true" aria-live="polite">
      {Array.from({ length: rows }).map((_, i) => (
        <Skeleton key={i} className="h-12 w-full" />
      ))}
    </div>
  )
}
