/**
 * 轻量 Markdown 渲染（零依赖）。
 *
 * 为什么不用 react-markdown / marked：复盘文本由服务端模型生成，只用到
 * 标题、段落、无序/有序列表、表格、粗体、行内代码这几种子集；为此引入 40KB+ 依赖不值得。
 *
 * 安全：全程走 React 的文本节点插值（不使用 dangerouslySetInnerHTML），
 * 因此即使模型吐出 `<script>` 也只会被当成普通文字显示。
 */

type Block =
  | { kind: 'h'; level: number; text: string }
  | { kind: 'p'; text: string }
  | { kind: 'ul'; items: string[] }
  | { kind: 'ol'; items: string[] }
  | { kind: 'table'; head: string[]; rows: string[][] }

function splitRow(line: string): string[] {
  return line
    .replace(/^\s*\|/, '')
    .replace(/\|\s*$/, '')
    .split('|')
    .map((c) => c.trim())
}

function isDivider(line: string): boolean {
  return /^\s*\|?[\s:|-]+\|[\s:|-]*$/.test(line) && line.includes('-')
}

function parse(md: string): Block[] {
  const lines = md.replace(/\r\n/g, '\n').split('\n')
  const blocks: Block[] = []
  let i = 0

  while (i < lines.length) {
    const line = lines[i]

    if (!line.trim()) {
      i += 1
      continue
    }

    // 标题
    const h = line.match(/^(#{1,4})\s+(.*)$/)
    if (h) {
      blocks.push({ kind: 'h', level: h[1].length, text: h[2] })
      i += 1
      continue
    }

    // 表格：首行含 |，次行是分隔行
    if (line.includes('|') && i + 1 < lines.length && isDivider(lines[i + 1])) {
      const head = splitRow(line)
      const rows: string[][] = []
      i += 2
      while (i < lines.length && lines[i].includes('|') && lines[i].trim()) {
        rows.push(splitRow(lines[i]))
        i += 1
      }
      blocks.push({ kind: 'table', head, rows })
      continue
    }

    // 列表
    if (/^\s*([-*+])\s+/.test(line)) {
      const items: string[] = []
      while (i < lines.length && /^\s*([-*+])\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*([-*+])\s+/, ''))
        i += 1
      }
      blocks.push({ kind: 'ul', items })
      continue
    }
    if (/^\s*\d+[.)]\s+/.test(line)) {
      const items: string[] = []
      while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*\d+[.)]\s+/, ''))
        i += 1
      }
      blocks.push({ kind: 'ol', items })
      continue
    }

    // 段落：吃到空行或下一个块起始
    const buf: string[] = [line]
    i += 1
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^(#{1,4})\s+/.test(lines[i]) &&
      !/^\s*([-*+])\s+/.test(lines[i]) &&
      !/^\s*\d+[.)]\s+/.test(lines[i]) &&
      !(lines[i].includes('|') && i + 1 < lines.length && isDivider(lines[i + 1]))
    ) {
      buf.push(lines[i])
      i += 1
    }
    blocks.push({ kind: 'p', text: buf.join(' ') })
  }
  return blocks
}

/** 行内：`code` 与 **bold**（用 React 节点，不拼 HTML） */
function inline(text: string, keyBase: string): React.ReactNode[] {
  const out: React.ReactNode[] = []
  const re = /(`([^`]+)`)|(\*\*([^*]+)\*\*)/g
  let last = 0
  let m: RegExpExecArray | null
  let n = 0
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) out.push(text.slice(last, m.index))
    if (m[2]) {
      out.push(
        <code key={`${keyBase}-c${n}`} className="rounded-sm bg-ink-700 px-1 py-0.5 font-mono text-xs">
          {m[2]}
        </code>,
      )
    } else if (m[4]) {
      out.push(
        <strong key={`${keyBase}-b${n}`} className="font-semibold text-slate-900">
          {m[4]}
        </strong>,
      )
    }
    last = m.index + m[0].length
    n += 1
  }
  if (last < text.length) out.push(text.slice(last))
  return out
}

export function Markdown({ text, className = '' }: { text: string; className?: string }) {
  const blocks = parse(text || '')
  return (
    <div className={`space-y-2.5 text-sm leading-7 text-slate-800 ${className}`}>
      {blocks.map((b, idx) => {
        const key = `b${idx}`
        switch (b.kind) {
          case 'h':
            return (
              <h3
                key={key}
                className={
                  b.level <= 2
                    ? 'pt-2 text-base font-semibold text-slate-900'
                    : 'pt-1.5 text-sm font-semibold text-slate-900'
                }
              >
                {inline(b.text, key)}
              </h3>
            )
          case 'p':
            return <p key={key}>{inline(b.text, key)}</p>
          case 'ul':
            return (
              <ul key={key} className="list-disc space-y-0.5 pl-4">
                {b.items.map((it, j) => (
                  <li key={`${key}-${j}`}>{inline(it, `${key}-${j}`)}</li>
                ))}
              </ul>
            )
          case 'ol':
            return (
              <ol key={key} className="list-decimal space-y-0.5 pl-4">
                {b.items.map((it, j) => (
                  <li key={`${key}-${j}`}>{inline(it, `${key}-${j}`)}</li>
                ))}
              </ol>
            )
          case 'table':
            return (
              <div key={key} className="table-wrap">
                <table className="table-base">
                  <thead>
                    <tr>
                      {b.head.map((c, j) => (
                        <th key={`${key}-h${j}`}>{inline(c, `${key}-h${j}`)}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {b.rows.map((r, ri) => (
                      <tr key={`${key}-r${ri}`}>
                        {r.map((c, ci) => (
                          <td key={`${key}-r${ri}c${ci}`}>{inline(c, `${key}-r${ri}c${ci}`)}</td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )
          default:
            return null
        }
      })}
    </div>
  )
}
