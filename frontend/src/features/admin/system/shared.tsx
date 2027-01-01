/** 系统运维各面板共用的小组件（纯展示，不含业务状态）。 */

export function Row({ k, v }: { k: string; v: string }) {
  return (
    <div className="flex min-w-0 gap-1.5">
      <dt className="shrink-0 text-slate-500">{k}</dt>
      <dd className="truncate text-slate-700">{v}</dd>
    </div>
  )
}

/** 面板统一的「状态徽标 + 耗时」头部，避免每个面板各写一套颜色。 */
export function PanelTitle({
  title,
  hint,
  children,
}: {
  title: string
  hint?: string
  children?: React.ReactNode
}) {
  return (
    <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
      <div className="flex items-center gap-2">
        <h2 className="section-title">{title}</h2>
        {children}
      </div>
      {hint && <span className="text-xs text-slate-500">{hint}</span>}
    </div>
  )
}
