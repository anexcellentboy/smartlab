/**
 * 语音提问：录音 → 识别 → 结合实验上下文回答 → 朗读。
 *
 * 语音是可选项（管理员在「系统运维 → 语音 API」决定），这里按 /brief 的 voice 渲染：
 *   - enabled=false：整块面板不渲染（ClassConsole 判断），本 hook 保持沉默；
 *   - asr=server：MediaRecorder 录 webm/opus，POST /ask 走后端识别（无外网教室可用）；
 *   - asr=browser：退回浏览器 SpeechRecognition（需要外网，但零配置）；
 *   - 两条都不可用：按钮禁用，打字提问照常可用 —— 不能让人卡在「点了没反应」。
 *
 * 录音同时也在录像（useEdgeCapture），两条 getUserMedia 共用同一支麦克风，
 * 浏览器会各自拿到一份音轨；提问结束后只关自己这条，不影响录像。
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { api, humanize } from '@/lib/api'
import {
  browserRecognitionAvailable,
  listenOnce,
  speak,
  type VoiceListener,
} from '@/lib/voice'
import type { VoiceSpec } from '@/lib/types'

/** 一次提问最长录多久：15 秒足够说清一句问题，也防止误触后一直录。 */
const MAX_RECORD_MS = 15000
/** 少于这个字节数基本是误触（约 0.1 秒空音） */
const MIN_AUDIO_BYTES = 1200
/** 对话记录常驻：留最近这么多轮，长课也只保留有意义的上下文，不会无限增长 */
const MAX_TURNS = 40

export type AskTurn = { id: number; role: 'me' | 'ai'; text: string; ts: number }
export type AskMode = 'server' | 'browser' | 'none'

export function useVoiceAsk({
  sid,
  voice,
  frames,
}: {
  sid: number
  voice?: VoiceSpec
  /** 取最近几帧画面：提问时一起送给模型，让它看得到操作过程而不只是当前一瞬 */
  frames?: () => string[]
}) {
  const [turns, setTurns] = useState<AskTurn[]>([])
  const [listening, setListening] = useState(false)
  const [asking, setAsking] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  const recorderRef = useRef<MediaRecorder | null>(null)
  const streamRef = useRef<MediaStream | null>(null)
  const chunksRef = useRef<Blob[]>([])
  const timerRef = useRef<number | null>(null)
  const listenerRef = useRef<VoiceListener | null>(null)
  /** 卸载后 onstop 仍会触发：不能在这时继续上传（会造成「已离开页面还在提问」） */
  const aliveRef = useRef(true)

  const mode: AskMode =
    !voice || !voice.enabled || voice.asr === 'off'
      ? 'none'
      : voice.asr === 'server'
        ? 'server'
        : browserRecognitionAvailable()
          ? 'browser'
          : 'none'

  const push = useCallback((role: AskTurn['role'], text: string) => {
    const ts = Date.now()
    setTurns((prev) => [...prev, { id: ts + Math.random(), role, text, ts }].slice(-MAX_TURNS))
  }, [])

  const releaseStream = useCallback(() => {
    streamRef.current?.getTracks().forEach((t) => t.stop())
    streamRef.current = null
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current)
      timerRef.current = null
    }
  }, [])

  const showAnswer = useCallback(
    (question: string, answer: string) => {
      push('me', question)
      push('ai', answer)
      // 回答要能直接听：学生手上多半戴着护目镜/手套，没空盯屏幕
      if (voice?.tts !== 'none') speak(answer, { rate: 1.05, maxChars: 200, interrupt: true })
    },
    [push, voice?.tts],
  )

  const askText = useCallback(
    async (question: string) => {
      const q = question.trim()
      if (!q || asking) return
      setAsking(true)
      setErr(null)
      try {
        // 附带最近几帧：模型能看到「刚才在做什么」，回答才针对学生刚问的那一步
        const shots = frames?.() ?? []
        // retry:1 —— 模型失败（502/503）重试只会让学生多等几秒并重复烧额度
        const r = await api.post<{ question: string; answer: string }>(
          `/api/student/sessions/${sid}/ask`,
          shots.length ? { question: q, frames: shots } : { question: q },
          { retry: 1 },
        )
        showAnswer(r.question || q, r.answer)
      } catch (e) {
        setErr(humanize(e))
      } finally {
        setAsking(false)
      }
    },
    [asking, frames, showAnswer, sid],
  )

  const submitAudio = useCallback(
    async (blob: Blob) => {
      if (blob.size < MIN_AUDIO_BYTES) {
        setErr('录音太短，请完整说一句再松手')
        return
      }
      setAsking(true)
      setErr(null)
      try {
        const form = new FormData()
        form.append('audio', blob, 'ask.webm')
        // 多部分上传时画面帧只能走 JSON 字符串字段（后端 parsed 后按图片序列处理）
        const shots = frames?.() ?? []
        if (shots.length) form.append('frames', JSON.stringify(shots))
        const r = await api.upload<{ question: string; answer: string }>(
          `/api/student/sessions/${sid}/ask`,
          form,
          { retry: 1 },
        )
        showAnswer(r.question, r.answer)
      } catch (e) {
        setErr(humanize(e))
      } finally {
        setAsking(false)
      }
    },
    [frames, showAnswer, sid],
  )

  const startListening = useCallback(async () => {
    if (listening || asking) return
    setErr(null)
    if (mode === 'none') {
      setErr('当前环境不支持语音识别，请在右侧输入框打字提问')
      return
    }

    if (mode === 'browser') {
      const listener = listenOnce({
        onText: (text) => void askText(text),
        onError: (msg) => setErr(msg),
        onEnd: () => {
          listenerRef.current = null
          setListening(false)
        },
      })
      if (!listener) {
        setErr('当前浏览器不支持语音识别，请打字提问')
        return
      }
      listenerRef.current = listener
      setListening(true)
      return
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      })
      streamRef.current = stream
      const mime = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4'].find((m) =>
        MediaRecorder.isTypeSupported(m),
      )
      const rec = new MediaRecorder(stream, mime ? { mimeType: mime, audioBitsPerSecond: 64_000 } : undefined)
      chunksRef.current = []
      rec.ondataavailable = (e) => {
        if (e.data.size > 0) chunksRef.current.push(e.data)
      }
      rec.onstop = () => {
        const type = chunksRef.current[0]?.type || 'audio/webm'
        const blob = new Blob(chunksRef.current, { type })
        chunksRef.current = []
        recorderRef.current = null
        releaseStream()
        if (!aliveRef.current) return
        setListening(false)
        void submitAudio(blob)
      }
      rec.start()
      recorderRef.current = rec
      setListening(true)
      // 超时兜底：学生说完忘了点停止，不能一直在录
      timerRef.current = window.setTimeout(() => {
        if (recorderRef.current?.state === 'recording') recorderRef.current.stop()
      }, MAX_RECORD_MS)
    } catch (e) {
      releaseStream()
      setErr(
        e instanceof Error && e.name === 'NotAllowedError'
          ? '麦克风权限被拒绝：请允许本页使用麦克风，或直接打字提问'
          : humanize(e),
      )
    }
  }, [askText, asking, listening, mode, releaseStream, submitAudio])

  const stopListening = useCallback(() => {
    if (listenerRef.current) {
      listenerRef.current.stop()
      listenerRef.current = null
    }
    if (recorderRef.current?.state === 'recording') {
      recorderRef.current.stop()      // onstop 里统一收尾并上传
      return
    }
    setListening(false)
  }, [])

  // 卸载兜底：正在录音/识别就停掉，否则麦克风指示灯会一直亮
  useEffect(() => {
    // StrictMode 下 effect 会「挂载→卸载→再挂载」，这里必须重置回 true
    aliveRef.current = true
    return () => {
      aliveRef.current = false
      listenerRef.current?.stop()
      listenerRef.current = null
      recorderRef.current?.stop()
      recorderRef.current = null
      streamRef.current?.getTracks().forEach((t) => t.stop())
      streamRef.current = null
      if (timerRef.current !== null) window.clearTimeout(timerRef.current)
    }
  }, [])

  return { turns, listening, asking, err, mode, askText, startListening, stopListening }
}
