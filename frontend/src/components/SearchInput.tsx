/**
 * 列表搜索框：放大镜 + 一键清除，形状与 `.input` 一致。
 *
 * 之前各页面自己拼 `input`：大小不一（w-40 / w-48 / w-56），没有清除按钮，
 * 「清除筛选」也不一定管得到它。这里统一外观与无障碍属性，
 * 过滤逻辑仍归调用方：实验库/实验室在前端按关键词过滤，账号列表走接口的 q。
 */
export function SearchInput({
  value,
  onChange,
  placeholder = '搜索',
  ariaLabel,
  className = 'w-56',
}: {
  value: string
  onChange: (v: string) => void
  placeholder?: string
  /** 屏幕阅读器用；不传就用 placeholder */
  ariaLabel?: string
  /** 外层宽度类，默认 w-56 */
  className?: string
}) {
  return (
    <div className={`relative ${className}`}>
      <svg
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
        className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-slate-400"
        aria-hidden
      >
        <circle cx="11" cy="11" r="7" />
        <path d="m16.5 16.5 4 4" />
      </svg>
      <input
        className="input pr-7 pl-8"
        value={value}
        placeholder={placeholder}
        aria-label={ariaLabel ?? placeholder}
        onChange={(e) => onChange(e.target.value)}
      />
      {value && (
        <button
          type="button"
          aria-label="清除搜索"
          onClick={() => onChange('')}
          className="absolute top-1/2 right-1.5 grid size-5 -translate-y-1/2 place-items-center rounded-full text-slate-400 transition-colors hover:bg-ink-700 hover:text-slate-700"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" className="size-3" aria-hidden>
            <path d="M6 6l12 12M18 6 6 18" />
          </svg>
        </button>
      )}
    </div>
  )
}
