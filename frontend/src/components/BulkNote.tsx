/**
 * 批量操作的部分成功提示。
 *
 * 批量删除永远不会「全成功或全失败」：不存在的 id、别人的学生、最后一个管理员
 * 都会被跳过。把这些跳过原因吞掉，用户会以为全删了。这里统一成一条黄色提示，
 * 并把「已删除 N 个；跳过 M 个：账号（原因）」的措辞收敛到一处。
 */

export type BulkDeleteResult = {
  disabled_count: number
  skipped: { id: number; username: string; reason: string }[]
}

export function formatBulkDelete(r: BulkDeleteResult): string | null {
  if (!r.skipped?.length) return null
  const detail = r.skipped
    .map((s) => `${s.username || `#${s.id}`}（${s.reason}）`)
    .join('、')
  return `已删除 ${r.disabled_count} 个；跳过 ${r.skipped.length} 个：${detail}`
}

export function BulkNote({ text }: { text: string | null }) {
  if (!text) return null
  return (
    <div className="note note-warn text-xs text-slate-700">
      {text}
    </div>
  )
}
