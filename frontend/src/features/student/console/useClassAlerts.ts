/**
 * 学生端提醒（上屏 + 提示音 + 语音播报）与两个声音开关。
 *
 * 抽出来的原因：这块策略有明确的边界（去重窗口 8 秒、只有 fail/danger 出声、
 * 关声音不影响上屏），但原先和摄像头、实时事件、渲染全挤在一个组件里，
 * 22 个 state 里它占了 4 个，改一个去重窗口要翻 500 行。
 *
 * 原则不变：
 *   - 上屏**永远发生**（受 8 秒去重保护），告警原因是学生必须看到的信息；
 *   - 出声只在 fail / danger 时发生，由 lib/speech.ts 的策略决定；
 *   - 提示音与语音播报是两个独立开关：教室嘈杂时可只留提示音，或只留人声。
 * 早期版本把「上屏」和「出声」绑在同一个开关里，导致「关声音 = 连文字提醒也没了」。
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { alarmFor, type AlarmLevel } from '@/lib/speech'
import { playAlarm, setAlarmEnabled } from '@/lib/alarm'
import { setVoiceEnabled, speakAlert } from '@/lib/voice'

/** 同一条提醒 8 秒内不重复上屏（L1 每 4 秒送检一次，没有这道闸门会连续刷屏） */
const DEDUPE_MS = 8000
/**
 * 上屏条数上限：这些提醒现在会随对话记录一起常驻在聊天框里，
 * 学生要能回溯「刚才哪一步被提醒过」，所以不再只留 8 条。
 */
const MAX_TONGUES = 40

export type Tongue = {
  id: number
  text: string
  tone: 'info' | 'warn' | 'danger'
  /** 该条是否伴随提示音；决定是否作为「当前告警」高亮 */
  alert: boolean
  /** 关联的查验点名（告警条要显示「哪个点出问题」） */
  point?: string
  ts: number
}

export type SayOptions = {
  verdict?: string | null
  danger?: boolean
  point?: string
}

export type Say = (text: string, tone?: Tongue['tone'], opts?: SayOptions) => void

export function useClassAlerts() {
  const [tongues, setTongues] = useState<Tongue[]>([])
  const [alarmOn, setAlarmOn] = useState(true)
  const [voiceOn, setVoiceOn] = useState(true)
  const lastSayRef = useRef<{ text: string; ts: number }>({ text: '', ts: 0 })

  useEffect(() => {
    setAlarmEnabled(alarmOn)
  }, [alarmOn])

  useEffect(() => {
    setVoiceEnabled(voiceOn)
  }, [voiceOn])

  const say = useCallback<Say>((text, tone = 'info', opts = {}) => {
    const level: AlarmLevel | null =
      opts.point !== undefined || opts.danger !== undefined
        ? alarmFor(opts.verdict ?? (tone === 'danger' ? 'danger' : tone === 'warn' ? 'warn' : null), opts.danger)
        : null
    const withAlarm = level !== null

    const now = Date.now()
    if (lastSayRef.current.text === text && now - lastSayRef.current.ts < DEDUPE_MS) return
    lastSayRef.current = { text, ts: now }

    setTongues((prev) =>
      [{ id: now + Math.random(), text, tone, alert: withAlarm, point: opts.point, ts: now }, ...prev].slice(
        0,
        MAX_TONGUES,
      ),
    )

    if (withAlarm && level) {
      playAlarm(level)
      // 人声解释「哪里错了」，与提示音配合：先听见，再听懂
      speakAlert(text, level === 'danger' ? 'danger' : 'fail')
    }
  }, [])

  /** 当前需要醒目展示的告警：最近一条带提示音的提醒（fail / danger） */
  const currentAlert = tongues.find((t) => t.alert) ?? null

  return { tongues, currentAlert, say, alarmOn, setAlarmOn, voiceOn, setVoiceOn }
}
