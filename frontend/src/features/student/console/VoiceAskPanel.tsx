/**
 * AI 对话面板（从 ConsoleViews 拆出）。
 *
 * 为什么单独一个文件：它是控制台里唯一「有输入、有状态、有网络」的展示块，
 * 留在纯展示的 ConsoleViews 里会让那个文件继续膨胀，也不方便按需隐藏。
 *
 * 这一块现在是**常驻对话记录**：AI 主动查验的提醒（tongues）与学生自己的提问/回答
 * 按时间落进同一条时间线，实验过程中一直保留，学生回头看能对上「哪一步被提醒过」。
 * 早期版本把它做成两处（即时提醒列表 + 问 AI 卡片），学生要在两个框里找上下文。
 *
 * 语音是可选能力（管理员在「系统运维 → 语音 API」决定），因此这里三件事必须做对：
 *   1. 识别通道不可用时按钮要禁用并说明原因，不能「点了没反应」；
 *   2. 打字入口永远保留 —— 嘈杂教室/没麦克风时这是唯一可靠的方式；
 *   3. 回答的朗读交给 lib/voice.ts，本组件不直接调浏览器语音接口。
 */
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Badge, Button } from '@/components/ui'
import type { Tongue } from '@/features/student/console/useClassAlerts'
import type { AskMode, AskTurn } from '@/features/student/console/useVoiceAsk'

/** 时间线最多渲染多少条：常驻不等于无限增长，长课也只需要最近几十条上下文 */
const MAX_ITEMS = 60

type Item = {
  key: string
  ts: number
  role: 'me' | 'ai'
  text: string
  tone?: Tongue['tone']
  alert?: boolean
  point?: string
}

const TONE_TEXT: Record<string, string> = { danger: '危险', warn: '提醒', info: '提示' }

export function VoiceAskPanel({
  mode,
  turns,
  notes,
  listening,
  asking,
  err,
  askEnabled = true,
  onAsk,
  onStart,
  onStop,
}: {
  mode: AskMode
  turns: AskTurn[]
  /** AI 主动查验产生的提醒：与问答共用同一条时间线，实验过程中常驻 */
  notes: Tongue[]
  listening: boolean
  asking: boolean
  err: string | null
  /** 管理员关掉语音交互时仍然保留这条时间线，只是不能再提问 */
  askEnabled?: boolean
  onAsk: (text: string) => void
  onStart: () => void
  onStop: () => void
}) {
  const [text, setText] = useState('')
  const listRef = useRef<HTMLDivElement>(null)
  const submit = (e: FormEvent) => {
    e.preventDefault()
    const q = text.trim()
    if (!q || asking) return
    onAsk(q)
    setText('')
  }
  const modeText =
    mode === 'server' ? '服务端语音识别' : mode === 'browser' ? '浏览器语音识别' : '仅支持打字'

  const items: Item[] = [
    ...notes.map((n) => ({
      key: `n-${n.id}`,
      ts: n.ts,
      role: 'ai' as const,
      text: n.text,
      tone: n.tone,
      alert: n.alert,
      point: n.point,
    })),
    ...turns.map((t) => ({
      key: `t-${t.id}`,
      ts: t.ts,
      role: t.role,
      text: t.text,
    })),
  ]
    .sort((a, b) => a.ts - b.ts)
    .slice(-MAX_ITEMS)

  // 新消息进来时滚到底：学生手上戴着手套，不该还要自己拖滚动条找最新一句
  useEffect(() => {
    const el = listRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [items.length])

  return (
    <div className="card p-5">
      <div className="mb-2 flex items-center justify-between">
        <h2 className="section-title">AI 对话</h2>
        <span className="text-xs text-slate-500">{modeText}</span>
      </div>

      <div ref={listRef} className="mb-2 max-h-72 space-y-1.5 overflow-y-auto pr-1">
        {items.length === 0 ? (
          <p className="text-xs text-slate-500">
            开始采集后，AI 的查验提醒会出现在这里；也可直接问「这一步为什么要慢加」，回答会朗读出来。
          </p>
        ) : (
          items.map((it) => (
            <div key={it.key} className="flex items-start gap-2 text-xs">
              <Badge tone={it.role === 'me' ? 'unknown' : it.tone ?? 'pass'}>
                {it.role === 'me' ? '我' : TONE_TEXT[it.tone ?? ''] ?? 'AI'}
              </Badge>
              <span className="min-w-0 text-slate-700">
                {it.point && <span className="mr-1 text-slate-500">{it.point}：</span>}
                {it.text}
              </span>
              {it.alert && (
                // 标出哪几条是「响过铃」的，学生回看时能对上刚才那声提示音
                <span className="ml-auto shrink-0 text-[10px] text-slate-500">🔔</span>
              )}
            </div>
          ))
        )}
      </div>

      {err && <p className="mb-2 text-xs text-danger-500">{err}</p>}

      {askEnabled ? (
        <>
          <div className="flex gap-2">
            <Button
              variant={listening ? 'danger' : 'primary'}
              size="sm"
              onClick={listening ? onStop : onStart}
              disabled={asking || mode === 'none'}
              title={mode === 'none' ? '当前环境不支持语音识别，请在右侧输入框打字' : '点一下开始说话，说完再点停止'}
            >
              {listening ? '停止并提问' : asking ? '思考中…' : '说话'}
            </Button>
            <form className="flex min-w-0 flex-1 gap-2" onSubmit={submit}>
              <input
                className="input min-w-0 flex-1"
                value={text}
                maxLength={200}
                placeholder="也可以直接打字提问"
                aria-label="提问内容"
                onChange={(e) => setText(e.target.value)}
              />
              <Button variant="ghost" size="sm" type="submit" disabled={!text.trim() || asking}>
                发送
              </Button>
            </form>
          </div>
          <p className="mt-2 text-[11px] text-slate-500">
            提问时会附上最近几帧画面，AI 看到的就不只是当前一瞬。
          </p>
        </>
      ) : (
        <p className="text-[11px] text-slate-500">
          管理员已关闭语音交互：这里只保留 AI 查验记录，提问请直接找老师。
        </p>
      )}
    </div>
  )
}
