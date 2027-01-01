/**
 * 座位表网格：实验室编辑、学生选座、教师看板三个场景共用。
 *
 * 座位坐标由后端按行列规则生成（A1、A2…），这里只负责画。停用座位画成虚线：
 * 它是「有位置但坐不了」（柱子、水槽、讲台），和「没有这个座位」是两回事，
 * 教师改布局时必须看得见。
 */
import type { LabSeat, MySeat } from '@/lib/types'

export type SeatCell = LabSeat & { student_id?: number | null; student_name?: string; status?: string }

/** 座位级别的告警（教师看板用）：谁出问题直接在座位上标出来。 */
export type SeatAlert = { severity: 'warn' | 'danger'; text: string }

export default function SeatMap({
  seats,
  cols,
  showNames = false,
  mySeat,
  selectedSeat,
  busySeat,
  onSeatClick,
  alerts,
  toggleDisabled = false,
  compact = false,
}: {
  seats: SeatCell[]
  cols: number
  /** 教师端/座位表预览：在座位里显示学生姓名 */
  showNames?: boolean
  mySeat?: MySeat | null
  selectedSeat?: string
  busySeat?: string
  onSeatClick?: (seat: SeatCell) => void
  /**
   * 学生 ID → 当前告警。教师看板把「人出的问题」投影到座位上，
   * 座位多、卡片滚出屏幕时也能一眼定位是谁。
   */
  alerts?: ReadonlyMap<number, SeatAlert>
  /**
   * 座位表编辑模式：停用的座位也可以点，点一下停用、再点一下重新启用。
   * 学生选座 / 教师看板必须保持 false —— 那里停用座位是「坐不了」，不能点。
   */
  toggleDisabled?: boolean
  compact?: boolean
}) {
  if (seats.length === 0) {
    return <p className="py-8 text-center text-sm text-slate-500">还没有座位，先设置行列数</p>
  }
  const rowCount = Math.max(...seats.map((s) => s.row))
  const byCell = new Map(seats.map((s) => [`${s.row}-${s.col}`, s]))
  const colNumbers = Array.from({ length: cols }, (_, i) => i + 1)

  return (
    <div className="space-y-2 overflow-x-auto">
      <div className="mx-auto w-2/3 rounded-ctl border border-ink-600 bg-gradient-to-b from-ink-700 to-ink-800 py-1 text-center text-[0.6875rem] tracking-[0.2em] text-slate-500">
        讲台
      </div>
      <div
        className="grid gap-1.5"
        style={{ gridTemplateColumns: `18px repeat(${cols}, minmax(${compact ? '34px' : '48px'}, 1fr))` }}
      >
        <span />
        {colNumbers.map((c) => (
          <span key={`h-${c}`} className="text-center text-[11px] text-slate-500">
            {c}
          </span>
        ))}
        {Array.from({ length: rowCount }, (_, i) => i + 1).map((r) => (
          <RowCells
            key={`r-${r}`}
            row={r}
            cols={cols}
            letter={String.fromCharCode(64 + r)}
            byCell={byCell}
            showNames={showNames}
            mySeat={mySeat}
            selectedSeat={selectedSeat}
            busySeat={busySeat}
            onSeatClick={onSeatClick}
            alerts={alerts}
            toggleDisabled={toggleDisabled}
            compact={compact}
          />
        ))}
      </div>
    </div>
  )
}

function RowCells({
  row,
  cols,
  letter,
  byCell,
  showNames,
  mySeat,
  selectedSeat,
  busySeat,
  onSeatClick,
  alerts,
  toggleDisabled,
  compact,
}: {
  row: number
  cols: number
  letter: string
  byCell: Map<string, SeatCell>
  showNames: boolean
  mySeat?: MySeat | null
  selectedSeat?: string
  busySeat?: string
  onSeatClick?: (seat: SeatCell) => void
  alerts?: ReadonlyMap<number, SeatAlert>
  toggleDisabled: boolean
  compact: boolean
}) {
  return (
    <>
      <span className="self-center text-center text-[11px] text-slate-500">{letter}</span>
      {Array.from({ length: cols }, (_, i) => i + 1).map((c) => {
        const seat = byCell.get(`${row}-${c}`)
        if (!seat) return <span key={`${row}-${c}`} />
        const mine = mySeat?.seat_label === seat.label
        const occupied = Boolean(seat.student_id)
        const selected = selectedSeat === seat.label
        const busy = busySeat === seat.label
        // 告警挂在人身上，只有坐着人的座位才可能带告警
        const alert = occupied && seat.student_id ? alerts?.get(seat.student_id) ?? null : null
        // 编辑模式允许点停用座位，用来「点一下停用、再点一下启用」
        const clickable = Boolean(onSeatClick) && (toggleDisabled || !seat.disabled)
        // 优先级：停用 > 告警 > 我的座位 > 选中 > 已占用 > 空座
        const alertCls =
          alert?.severity === 'danger'
            ? 'border-danger-500 bg-danger-500/15 text-danger-500'
            : 'border-warn-500/70 bg-warn-500/10 text-warn-500'
        const cls = seat.disabled
          ? `border-dashed border-ink-600 bg-transparent text-slate-500 ${
              toggleDisabled ? 'cursor-pointer hover:border-brand-500/50' : 'cursor-not-allowed'
            }`
          : alert
            ? alertCls
            : mine
              ? 'border-brand-500 bg-brand-500/20 text-brand-600'
              : selected
                ? 'border-brand-500 bg-brand-500/[0.08] text-brand-600'
                : occupied
                  ? 'border-sky-200 bg-sky-50/70 text-sky-800'
                  : 'border-ink-600 bg-white text-slate-500 hover:border-brand-500/50 hover:text-slate-800'
        return (
          <button
            key={seat.label}
            type="button"
            disabled={!clickable || busy}
            onClick={() => onSeatClick?.(seat)}
            title={
              seat.disabled
                ? `${seat.label}（已停用${toggleDisabled ? '，点击重新启用' : ''}）`
                : occupied
                  ? `${seat.label} · ${seat.student_name || '已占用'}${alert ? ` · ${alert.severity === 'danger' ? '危险' : '提醒'}：${alert.text}` : ''}`
                  : `${seat.label}${mine ? '（我的座位）' : ''}`
            }
            className={`relative flex min-w-0 flex-col items-center justify-center rounded-sm border px-1.5 text-xs transition-all disabled:opacity-60 ${cls} ${
              compact ? 'h-8' : 'h-11'
            }`}
          >
            <span className="font-mono leading-none">{seat.label}</span>
            {showNames && occupied && (
              <span className="mt-0.5 max-w-full truncate text-[11px] leading-none opacity-80">
                {seat.student_name}
              </span>
            )}
            {busy && <span className="mt-0.5 text-[9px] leading-none">…</span>}
            {alert && (
              <span
                aria-hidden
                className={`absolute right-0.5 top-0.5 size-1.5 rounded-full ${
                  alert.severity === 'danger' ? 'bg-danger-500' : 'bg-warn-400'
                }`}
              />
            )}
          </button>
        )
      })}
    </>
  )
}
