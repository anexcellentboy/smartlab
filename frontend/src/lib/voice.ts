/**
 * 语音输出（朗读）与语音输入（浏览器识别）的浏览器侧封装。
 *
 * 朗读有两套实现，由管理员在「系统运维 → 语音 API」里决定，属于**可选装配**：
 *   - browser（默认）：浏览器自带 speechSynthesis，离线可用、零音频文件；
 *     代价是 Linux/精简系统可能没装中文语音，此时直接退回「只有提示音」。
 *   - server：接 OpenAI 兼容的 /audio/speech，全场音色统一；地址与密钥可以复用
 *     模型 API。请求失败（未配置 / 超时 / 429）时**自动退回浏览器朗读**，
 *     绝不能因为「音频服务抖了」让告警没了声音。
 *
 * 语音识别同样两种：服务端 ASR（无外网教室可用）或浏览器识别（兜底），
 * 见 backend/server/audio_client.py 与 launcher/audioapi.py。
 *
 * 与 alarm.ts 相同的约束：
 *   - 浏览器禁止自动播放：首次朗读必须在用户手势里唤醒（primeVoice）；
 *   - 告警会连续到达：speakAlert 只播最近一条并去重，避免排成长队；
 *   - 学生正在听问答时来了危险告警：先 cancel 当前朗读，再播告警。
 */
import { API_BASE } from '@/lib/api'

/** 朗读开关（学生页复选框）。关闭后完全不发声，屏幕告警不受影响。 */
let enabled = true

/** 当前朗读通道；由 /brief 的 voice.tts 决定，页面切换时 configureVoice 更新。 */
export type VoiceTtsMode = 'browser' | 'server' | 'none'
let ttsMode: VoiceTtsMode = 'browser'

/** 服务端合成播放器：同一时刻只放一条，新消息打断旧的。 */
let player: HTMLAudioElement | null = null
let serverAbort: AbortController | null = null
let currentObjectUrl = ''
/** 当前这次朗读结束时的回调：数字人靠它收嘴型，播完必须复位，不能一直张着嘴 */
let currentOnEnd: (() => void) | null = null

function finishSpeaking(): void {
  const cb = currentOnEnd
  currentOnEnd = null
  try {
    cb?.()
  } catch {
    // 调用方的清理逻辑出错不该影响后续朗读
  }
}
/** 告警朗读节流：连续到达的失败判定不能一句接一句念。 */
const ALERT_GAP_MS = 1800
/** 同一条告警 8 秒内不重复念（与上屏去重窗口一致）。 */
const ALERT_DEDUPE_MS = 8000
let lastAlertText = ''
let lastAlertAt = 0

function synth(): SpeechSynthesis | null {
  if (typeof window === 'undefined') return null
  return window.speechSynthesis ?? null
}

/** 在用户手势里调用一次，让语音引擎完成初始化（部分浏览器首次朗读会静音）。 */
export function primeVoice(): void {
  const s = synth()
  if (!s) return
  try {
    s.getVoices()
    // 空的 utterance 不会出声，但能把引擎从「未初始化」拉到可用状态
    if (s.paused) s.resume()
  } catch {
    // 引擎不可用时什么都不做：提示音仍然会响
  }
}

export function setVoiceEnabled(on: boolean): void {
  enabled = on
  if (!on) stopSpeaking()
}

export function isVoiceEnabled(): boolean {
  return enabled
}

/**
 * 切换朗读通道（来自 /brief 的 voice.tts）。
 * `none` = 管理员在「语音 API」里关掉了语音交互，此时任何朗读都不发声。
 */
export function configureVoice(mode: VoiceTtsMode): void {
  ttsMode = mode
  if (mode === 'none') stopSpeaking()
}

export function currentTtsMode(): VoiceTtsMode {
  return ttsMode
}

export function canSpeak(): boolean {
  if (ttsMode === 'server') return true
  return !!synth() && typeof window !== 'undefined' && 'SpeechSynthesisUtterance' in window
}

/** 去掉 Markdown 标记：朗读出来不该出现「星号井号」。 */
export function toSpeakable(text: string): string {
  return (text || '')
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/`([^`]*)`/g, '$1')
    .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/[#*_>~|]/g, '')
    .replace(/\s+/g, ' ')
    .trim()
}

function pickChineseVoice(s: SpeechSynthesis): SpeechSynthesisVoice | null {
  let voices: SpeechSynthesisVoice[] = []
  try {
    voices = s.getVoices() ?? []
  } catch {
    return null
  }
  return voices.find((v) => /^(zh|cmn)/i.test(v.lang)) ?? voices.find((v) => /chinese|中文|普通话/i.test(v.name)) ?? null
}

export type SpeakOptions = {
  /** 语速，默认 1.05（比默认略快，课堂环境更利索） */
  rate?: number
  /** 最长朗读字数，超出截断，避免一段复盘念三分钟 */
  maxChars?: number
  /** 是否打断当前朗读，默认 true */
  interrupt?: boolean
  /** 本次朗读真正结束时回调（被打断、失败、没有语音引擎时也会回调一次） */
  onEnd?: () => void
}

/** 浏览器朗读（默认通道，也是服务端失败时的兜底）。 */
function speakViaBrowser(clean: string, opts: SpeakOptions): boolean {
  const s = synth()
  if (!s || typeof window === 'undefined' || !('SpeechSynthesisUtterance' in window)) return false
  try {
    const utter = new SpeechSynthesisUtterance(clean)
    utter.lang = 'zh-CN'
    utter.rate = opts.rate ?? 1.05
    utter.pitch = 1
    const voice = pickChineseVoice(s)
    if (voice) utter.voice = voice
    utter.onend = finishSpeaking
    utter.onerror = finishSpeaking
    s.speak(utter)
    return true
  } catch {
    return false
  }
}

/**
 * 服务端朗读：取音频字节后播放。失败绝不抛给调用方 ——
 * 未配置 / 超时 / 429 都直接退回浏览器朗读，告警不能变成哑巴。
 */
async function speakViaServer(clean: string, opts: SpeakOptions): Promise<void> {
  const ctrl = new AbortController()
  serverAbort = ctrl
  try {
    const res = await fetch(`${API_BASE}/api/student/tts`, {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json', Accept: 'audio/mpeg' },
      body: JSON.stringify({ text: clean }),
      signal: ctrl.signal,
    })
    if (!res.ok) throw new Error(`tts HTTP ${res.status}`)
    const blob = await res.blob()
    if (!blob.size) throw new Error('tts empty audio')
    if (ctrl.signal.aborted) return
    const url = URL.createObjectURL(blob)
    currentObjectUrl = url
    const audio = new Audio(url)
    player = audio
    audio.onended = () => {
      URL.revokeObjectURL(url)
      if (currentObjectUrl === url) currentObjectUrl = ''
      if (player === audio) player = null
      finishSpeaking()
    }
    await audio.play()
  } catch (err) {
    if ((err as Error)?.name === 'AbortError') return
    speakViaBrowser(clean, opts)
  } finally {
    if (serverAbort === ctrl) serverAbort = null
  }
}

/**
 * 朗读一段文字，返回是否已发起（服务端通道是异步的，只能表示「已交给播放器」）。
 * 被关闭 / 空文本 / 通道为 none 时返回 false（调用方不需要区分）。
 */
export function speak(text: string, opts: SpeakOptions = {}): boolean {
  if (!enabled || ttsMode === 'none') return false
  const clean = toSpeakable(text).slice(0, opts.maxChars ?? 180)
  if (!clean) return false
  if (opts.interrupt !== false) stopSpeaking()
  currentOnEnd = opts.onEnd ?? null
  if (ttsMode === 'server') {
    void speakViaServer(clean, opts)
    return true
  }
  const started = speakViaBrowser(clean, opts)
  if (!started) finishSpeaking()   // 没有语音引擎：回调也要到，否则数字人会一直张着嘴
  return started
}

/**
 * 告警朗读：只念最近一条，同文案 8 秒内不重复。
 *
 * 与 playAlarm 是两条独立通道（提示音先响，人声再解释），
 * 关闭「语音播报」不影响提示音，反之亦然。
 */
export function speakAlert(text: string, tone: 'danger' | 'fail' = 'fail'): boolean {
  if (!enabled) return false
  const now = Date.now()
  const body = (text || '').trim()
  if (!body) return false
  if (body === lastAlertText && now - lastAlertAt < ALERT_DEDUPE_MS) return false
  if (now - lastAlertAt < ALERT_GAP_MS) return false
  lastAlertText = body
  lastAlertAt = now
  return speak(`${tone === 'danger' ? '危险，' : '注意，'}${body}`, {
    interrupt: true,
    rate: tone === 'danger' ? 1.15 : 1.05,
    maxChars: 120,
  })
}

export function stopSpeaking(): void {
  finishSpeaking()
  try {
    synth()?.cancel()
  } catch {
    // 忽略：引擎不可用时无需处理
  }
  serverAbort?.abort()
  serverAbort = null
  if (player) {
    try {
      player.pause()
    } catch {
      // 已销毁的 audio 元素无需处理
    }
    player = null
  }
  if (currentObjectUrl) {
    URL.revokeObjectURL(currentObjectUrl)
    currentObjectUrl = ''
  }
}

// ---------------------------------------------------------------------------
// 浏览器语音识别（兜底通道）
// ---------------------------------------------------------------------------
type RecognitionEvent = {
  results: ArrayLike<ArrayLike<{ transcript: string }>>
  resultIndex: number
}
type RecognitionLike = {
  lang: string
  continuous: boolean
  interimResults: boolean
  maxAlternatives: number
  start(): void
  stop(): void
  abort(): void
  onresult: ((e: RecognitionEvent) => void) | null
  onerror: ((e: { error?: string }) => void) | null
  onend: (() => void) | null
}
type RecognitionCtor = new () => RecognitionLike

function recognitionCtor(): RecognitionCtor | null {
  if (typeof window === 'undefined') return null
  const w = window as unknown as { SpeechRecognition?: RecognitionCtor; webkitSpeechRecognition?: RecognitionCtor }
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null
}

export function browserRecognitionAvailable(): boolean {
  return recognitionCtor() !== null
}

export type VoiceListener = { stop: () => void }

/**
 * 用浏览器识别一次（说完自动结束）。
 * 返回 null 表示当前浏览器不支持 —— 调用方应提示「请打字提问」。
 */
export function listenOnce(opts: {
  lang?: string
  onText: (text: string) => void
  onError?: (message: string) => void
  onEnd?: () => void
}): VoiceListener | null {
  const Ctor = recognitionCtor()
  if (!Ctor) return null
  const rec = new Ctor()
  rec.lang = opts.lang ?? 'zh-CN'
  rec.continuous = false
  rec.interimResults = false
  rec.maxAlternatives = 1

  let got = false
  rec.onresult = (e) => {
    const idx = e.resultIndex ?? 0
    const text = e.results?.[idx]?.[0]?.transcript ?? ''
    if (text.trim()) {
      got = true
      opts.onText(text.trim())
    }
  }
  rec.onerror = (e) => {
    const code = e.error ?? ''
    const msg =
      code === 'not-allowed' || code === 'service-not-allowed'
        ? '麦克风不可用：请允许本页使用麦克风，或改用文字提问'
        : code === 'no-speech'
          ? '没有听到声音，请再说一次'
          : `语音识别失败${code ? `（${code}）` : ''}，请改用文字提问`
    opts.onError?.(msg)
    got = true
  }
  rec.onend = () => {
    if (!got) opts.onError?.('没有听到内容，请再说一次或改用文字提问')
    opts.onEnd?.()
  }
  try {
    rec.start()
  } catch {
    opts.onError?.('语音识别启动失败，请改用文字提问')
    return null
  }
  return { stop: () => rec.stop() }
}
