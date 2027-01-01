/** 座位号规则（与后端 services_lab.seat_labels 一致）：A1、A2…B1… */
import type { LabRoom } from '@/lib/types'

/** 只取画座位表需要的布局字段（实验室列表 / 专用端登记设备位置都要用） */
export type LabLayout = Pick<LabRoom, 'rows' | 'cols' | 'disabled'>

export function seatList(lab: LabLayout) {
  const off = new Set(lab.disabled ?? [])
  const out: { label: string; row: number; col: number; disabled: boolean }[] = []
  for (let r = 1; r <= lab.rows; r += 1) {
    const letter = String.fromCharCode(64 + r)
    for (let c = 1; c <= lab.cols; c += 1) {
      const label = `${letter}${c}`
      out.push({ label, row: r, col: c, disabled: off.has(label) })
    }
  }
  return out
}
