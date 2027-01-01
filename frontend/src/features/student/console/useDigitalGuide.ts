/**
 * 数字人指导：把 /digital-guide 的一条讲解接到学生控制台上。
 *
 * 三条触发路径，共用同一个请求收口：
 *   - 进入控制台自动开场（start）；
 *   - 实验过程中查验失败 / 危险告警时自动讲解（checkpoint_fail / danger，可关）；
 *   - 学生自己点步骤、重讲、打字提问（step / question）。
 *
 * 朗读复用 lib/voice.ts：不另起一套 TTS，管理员关掉语音或学生关掉「语音播报」
 * 时数字人只留字幕，形象也不会一直张着嘴（speak 的 onEnd / 兜底计时都会复位）。
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, api, humanize } from '@/lib/api'
import { speak } from '@/lib/voice'
import type {
  DigitalAvatar,
  DigitalGuide,
  DigitalGuideResult,
  DigitalGuideStep,
  DigitalHumanSpec,
  Verdict,
} from '@/lib/types'

export type GuideTrigger = 'start' | 'step' | 'checkpoint_fail' | 'danger' | 'question'

/** 自动讲解的最小间隔：一次判定会连着推好几帧，不能每帧都生成一条话术 */
const AUTO_GAP_MS = 4000

type RequestOpts = {
  stepIndex?: number
  message?: string
  checkpointId?: string
  verdict?: string
  /** 自动触发：被节流/限流时静默跳过，不打扰学生 */
  silent?: boolean
}

const EMPTY_AVATAR: DigitalAvatar = {
  provider: 'builtin', video_url: '', audio_url: '', visemes: [], fallback: false, message: '',
}

export function useDigitalGuide({
  sid,
  spec,
  tts,
  verdicts,
  dangerTick = 0,
}: {
  sid: number
  spec?: DigitalHumanSpec
  /** /brief 的 voice.tts：none 时不朗读，只上字幕 */
  tts?: string
  /** 实时判定结果，用于查验失败时主动指导 */
  verdicts: Record<string, Verdict>
  /** 最近一条 danger 提醒的 id；变化时才触发一次制止话术 */
  dangerTick?: number
}) {
  const enabled = spec?.enabled === true
  const [guide, setGuide] = useState<DigitalGuide | null>(null)
  const [avatar, setAvatar] = useState<DigitalAvatar>(EMPTY_AVATAR)
  const [steps, setSteps] = useState<DigitalGuideStep[]>([])
  const [stepIndex, setStepIndex] = useState(0)
  const [progress, setProgress] = useState({ done: 0, total: 0 })
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [speaking, setSpeaking] = useState(false)
  const [auto, setAuto] = useState(spec?.proactive !== false)
  /** 「重讲」时自增：外部数字人视频靠换 key 重新播放，而不是再合成一次话术 */
  const [mediaKey, setMediaKey] = useState(0)

  const seqRef = useRef(0)
  const timerRef = useRef<number | null>(null)
  const startedRef = useRef(false)
  const lastFailRef = useRef('')
  const lastAutoAtRef = useRef(0)
  const lastDangerRef = useRef(0)

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current)
      timerRef.current = null
    }
  }, [])

  /** 朗读一条讲解并驱动口型；没有声音时立即收嘴型 */
  const play = useCallback(
    (text: string) => {
      clearTimer()
      const finish = () => {
        clearTimer()
        setSpeaking(false)
      }
      if (spec?.speak === false || tts === 'none') {
        setSpeaking(false)
        return
      }
      // speak 内部会打断上一条并触发它的 onEnd（会 setSpeaking(false)）：
      // 因此本条的 setSpeaking(true) 必须放在 speak 之后，否则会被那次复位盖掉
      const started = speak(text, {
        rate: 1.03, maxChars: 180, interrupt: true, onEnd: finish,
      })
      if (!started) {
        setSpeaking(false)
        return
      }
      setSpeaking(true)
      // 兜底：个别语音引擎既不发声也不发 onend，不能让数字人一直张着嘴
      timerRef.current = window.setTimeout(
        finish,
        Math.min(30000, Math.max(3000, text.length * 320)),
      )
    },
    [clearTimer, spec?.speak, tts],
  )

  const request = useCallback(
    async (trigger: GuideTrigger, opts: RequestOpts = {}) => {
      if (!enabled) return
      const seq = ++seqRef.current
      setLoading(true)
      if (!opts.silent) setErr(null)
      try {
        // retry:1 —— 模型失败重试只会让学生多等几秒并重复烧额度
        const r = await api.post<DigitalGuideResult>(
          `/api/student/sessions/${sid}/digital-guide`,
          {
            trigger,
            step_index: opts.stepIndex ?? 0,
            message: opts.message ?? '',
            checkpoint_id: opts.checkpointId ?? '',
            verdict: opts.verdict ?? '',
          },
          { retry: 1 },
        )
        if (seq !== seqRef.current) return       // 晚到的旧讲解不能盖掉最新一条
        setGuide(r.guide)
        setAvatar(r.avatar ?? EMPTY_AVATAR)
        setSteps(r.steps ?? [])
        setStepIndex(r.guide?.step_index ?? r.step_index ?? 0)
        setProgress({ done: r.progress?.done ?? 0, total: r.progress?.total ?? 0 })
        // 外部渲染服务返回的视频/音频自带人声，不能再叠加一次本地朗读
        const externalMedia = r.avatar?.provider === 'external' &&
          !!(r.avatar.video_url || r.avatar.audio_url)
        if (externalMedia) {
          clearTimer()
          setSpeaking(false)          // 外部视频自带口型，内置 SVG 不动嘴
        } else {
          play(r.guide?.text ?? '')
        }
      } catch (e) {
        if (seq !== seqRef.current) return
        if (opts.silent && e instanceof ApiError && e.code === 'RATE_LIMITED') return
        setErr(opts.silent ? null : humanize(e))
      } finally {
        if (seq === seqRef.current) setLoading(false)
      }
    },
    [clearTimer, enabled, play, sid],
  )

  // 开场只来一次：StrictMode 的挂载→卸载→再挂载、以及 brief 轮询都不能重复触发
  useEffect(() => {
    if (!enabled || startedRef.current) return
    startedRef.current = true
    void request('start', { silent: true })
  }, [enabled, request])

  // 查验失败时主动纠正：只在「失败集合」变化时触发，同一个错误连推几帧不会刷屏
  useEffect(() => {
    if (!enabled || !auto || spec?.proactive === false) return
    const bad = Object.entries(verdicts).filter(([, v]) => v === 'fail' || v === 'warn')
    if (!bad.length) {
      lastFailRef.current = ''
      return
    }
    const sig = bad.map(([k, v]) => `${k}:${v}`).sort().join('|')
    if (sig === lastFailRef.current) return
    lastFailRef.current = sig
    const now = Date.now()
    if (now - lastAutoAtRef.current < AUTO_GAP_MS) return
    lastAutoAtRef.current = now
    void request('checkpoint_fail', {
      checkpointId: bad[0][0], verdict: bad[0][1], silent: true,
    })
  }, [auto, enabled, request, spec?.proactive, verdicts])

  // 危险告警最高优先级：立即打断并制止，不受「失败集合」去重影响
  useEffect(() => {
    if (!enabled || !auto || !dangerTick || dangerTick === lastDangerRef.current) return
    lastDangerRef.current = dangerTick
    void request('danger', { silent: true })
  }, [auto, dangerTick, enabled, request])

  useEffect(() => () => clearTimer(), [clearTimer])

  const goStep = useCallback(
    (index: number) => {
      const i = Math.max(0, Math.min(index, Math.max(0, steps.length - 1)))
      setStepIndex(i)
      void request('step', { stepIndex: i })
    },
    [request, steps.length],
  )

  const ask = useCallback(
    (text: string) => {
      const q = text.trim()
      if (q) void request('question', { stepIndex, message: q })
    },
    [request, stepIndex],
  )

  const replay = useCallback(() => {
    if (!guide?.text) return
    if (avatar.provider === 'external' && (avatar.video_url || avatar.audio_url)) {
      setMediaKey((k) => k + 1)
    } else {
      play(guide.text)
    }
  }, [avatar, guide, play])

  return {
    enabled, spec, guide, avatar, steps, stepIndex, progress,
    loading, err, speaking, auto, setAuto, mediaKey,
    goStep, ask, replay,
  }
}
