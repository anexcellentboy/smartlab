/**
 * 列表关键词匹配（实验 / 实验室 / 账号共用）。
 *
 * 约定：
 *  - 空格分词，多个词之间是「与」：输入「高一 化学」只会留下同时命中的行；
 *  - 忽略大小写与首尾空白，空关键词视为全部命中；
 *  - 只做前端过滤，不改接口：实验库与实验室本来就一次返回全量，
 *    账号列表的搜索仍走接口的 q 参数（见 Users / Students）。
 */
export function matchKeyword(keyword: string, ...fields: (string | null | undefined)[]): boolean {
  const terms = keyword.trim().toLowerCase().split(/\s+/).filter(Boolean)
  if (terms.length === 0) return true
  const haystack = fields.filter(Boolean).join(' ').toLowerCase()
  return terms.every((term) => haystack.includes(term))
}
