/**
 * 摄像头采集与送检。
 *
 * 原先这段逻辑（startCapture / stopCapture / 帧回调 / 卸载清理）埋在 565 行组件中间，
 * 还顺手改了 5 个 UI state。抽出来之后，组件只拿 running/motion/framesSent 三个只读值。
 *
 * 两种推理形态的分支保持不变：
 *   - 服务端推理：只上传抽帧，判定由服务器算完推回（infer.result），学生端不阻塞；
 *   - 端侧推理：本地判定后把结论上报（report），并按「画面未变 + 同一查验点已送检」跳过重复上报。
 *
 * 采集权限由学生自己决定（控制台顶部两个常驻开关）：
 *   - 摄像头开 + 麦克风开：正常录像并送检（默认）；
 *   - 摄像头开 + 麦克风关：录像无声，开流时**不请求**麦克风（不弹权限框）；
 *   - 摄像头关 + 麦克风开：只录音（隐私选择），没有画面也就不做 AI 查验；
 *   - 两个都关：什么都不采，明确提示而不是静默失败。
 * 开关变化且正在采集 → 重开媒体流（MediaRecorder 绑的是具体 stream，不能热插拔音轨），
 * 分片序号沿用同一个计数器，不会把已上传的分片覆盖掉。
 */
import { useEffect, useRef, useState } from 'react'
import { api, humanize } from '@/lib/api'
import { EdgeCapture, RecordingUploader } from '@/lib/capture'
import { primeAlarm } from '@/lib/alarm'
import { primeVoice } from '@/lib/voice'
import type { Brief, Verdict } from '@/lib/types'
import type { Say } from '@/features/student/console/useClassAlerts'

/** 问 AI 时最多附带几帧历史画面（多图会显著拉长模型响应时间，4~6 帧够看出操作趋势） */
const MAX_RECENT_FRAMES = 5
/** 历史帧缓冲区上限：比上面多留一点，问的时候取最近的几帧 */
const FRAME_BUFFER = 8

const AUDIO_CONSTRAINTS: MediaTrackConstraints = {
  echoCancellation: true,
  noiseSuppression: true,
  autoGainControl: true,
}

export function useEdgeCapture({
  sid,
  brief,
  verdictsRef,
  intervalRef,
  report,
  say,
  setErr,
}: {
  sid: number
  brief: Brief
  verdictsRef: React.RefObject<Record<string, Verdict>>
  intervalRef: React.RefObject<number>
  report: (cpId: string, verdict: Verdict, advice: string, danger?: boolean, image?: string) => Promise<void>
  say: Say
  setErr: (message: string | null) => void
}) {
  const videoRef = useRef<HTMLVideoElement>(null)
  const captureRef = useRef<EdgeCapture | null>(null)
  const recorderRef = useRef<RecordingUploader | null>(null)
  /** 只录音模式（摄像头关）时的音频流：没有 EdgeCapture 持有它，得自己停 */
  const audioStreamRef = useRef<MediaStream | null>(null)
  const lastSentRef = useRef(0)
  /** 已送检帧的状态签名：同一画面（同一组查验点状态）不重复上报，避免刷爆服务端与事件流 */
  const lastSigRef = useRef('')

  const [running, setRunning] = useState(false)
  /** 与 running 同步的 ref：开关回调里读 state 会拿到渲染时的旧值 */
  const runningRef = useRef(false)
  const [motion, setMotion] = useState(0)
  const [framesSent, setFramesSent] = useState(0)
  /** 本次采集是否带麦克风音轨（权限被拒时录像无声，界面上要说明） */
  const [audio, setAudio] = useState(true)
  /** 学生选择的采集权限（常驻开关，不必重新点「开始采集」） */
  const [cameraOn, setCameraOnState] = useState(true)
  const [micOn, setMicOnState] = useState(true)
  const cameraOnRef = useRef(true)
  const micOnRef = useRef(true)
  /** 分片序号跨「切权限重开流」保持递增，避免 seq 归零覆盖已上传分片 */
  const seqRef = useRef(0)
  /** 最近若干帧：学生问 AI 时一起发过去，让模型看到「刚才在做什么」而不只是当前一张 */
  const recentRef = useRef<{ ts: number; dataUrl: string }[]>([])

  const closeStream = async () => {
    captureRef.current?.stop()
    captureRef.current = null
    audioStreamRef.current?.getTracks().forEach((t) => t.stop())
    audioStreamRef.current = null
    await recorderRef.current?.stop()
    recorderRef.current = null
    runningRef.current = false
    setRunning(false)
  }

  /** 开一个录制器（视频或纯音频都用它）：分片序号接着上一个录制器往下记 */
  const attachRecorder = (stream: MediaStream) => {
    const rec = new RecordingUploader(
      sid,
      (seq) => {
        seqRef.current = seq + 1
      },
      seqRef.current,
    )
    rec.start(stream, 5000)
    recorderRef.current = rec
    runningRef.current = true
    setRunning(true)
  }

  /** 只录音：学生关了摄像头但仍希望留下现场声音（AI 查验需要画面，这里明说） */
  const openAudioOnly = async (announce: boolean): Promise<boolean> => {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: AUDIO_CONSTRAINTS })
      audioStreamRef.current = stream
      recentRef.current = []
      setMotion(0)
      setAudio(true)
      attachRecorder(stream)
      if (announce) {
        await api.post(`/api/student/sessions/${sid}/start`)
        say('开始实验：摄像头已关闭，本次只录音；AI 查验需要打开摄像头', 'info')
      }
      return true
    } catch (e) {
      setErr(
        e instanceof Error && e.name === 'NotAllowedError'
          ? '麦克风权限被拒绝：请允许本页使用麦克风，或打开摄像头开始采集'
          : humanize(e),
      )
      return false
    }
  }

  /**
   * 按当前权限开流并开始送检/录像。
   * `announce=true` 只用于学生点「开始采集」：中途切开关重开流时不重复上报 /start。
   */
  const openStream = async (announce: boolean): Promise<boolean> => {
    // 必须在这里（用户点击的手势栈里）唤醒声音：
    // 浏览器禁止自动播放，等到收到判定再创建会停在 suspended，表现为「没声音也不报错」。
    primeAlarm()
    primeVoice()
    setErr(null)

    if (!cameraOnRef.current) {
      if (!micOnRef.current) {
        setErr('摄像头与麦克风都已关闭：请至少打开一个开关再开始采集')
        return false
      }
      return openAudioOnly(announce)
    }
    if (!videoRef.current) return false

    // 服务端推理形态：学生端不加载模型，只抽帧上传
    const serverInfer = brief.edge.infer_mode !== 'local_edge'
    // 开课时关掉了 AI 实时查验：照常录像留证，但不送检（服务端也会拒收）
    const aiEnabled = brief.edge.ai_auto_check !== false
    try {
      const capture = new EdgeCapture({
        video: videoRef.current,
        fps: brief.edge.tvfps,
        onFrame: (f) => {
          setMotion(f.motion)
          if (aiEnabled) {
            // 留一份给「问 AI」：附带最近几帧，模型才能判断操作过程而不只是当前状态
            recentRef.current = [...recentRef.current, { ts: f.ts, dataUrl: f.dataUrl }].slice(-FRAME_BUFFER)
          }
          if (!aiEnabled) return
          // 送检节流：server 模式按后端给的 upload_interval_ms（默认 1.5s），端侧模式 4s
          if (Date.now() - lastSentRef.current < (serverInfer ? intervalRef.current : 4000)) return
          if (serverInfer) {
            // 服务端推理：只上传抽帧，判定由服务器算完推回（infer.result），学生端不阻塞
            lastSentRef.current = Date.now()
            setFramesSent((n) => n + 1)
            void api
              .post(`/api/student/sessions/${sid}/frames/infer`, { image: f.dataUrl, ts_ms: f.ts })
              .catch(() => undefined)
            return
          }
          const focus = brief.edge.focus_ids?.[0]
          if (!focus) return
          // 画面没变（帧差极小）且该查验点已送检过 → 跳过：教师端事件流不该被同一条「存疑」刷满
          const sig = `${focus}:${verdictsRef.current?.[focus] ?? 'none'}`
          if (f.motion < 0.005 && lastSigRef.current === sig) return
          lastSigRef.current = sig
          lastSentRef.current = Date.now()
          setFramesSent((n) => n + 1)
          void report(focus, 'warn', '请对准操作区域，模型正在复核', false, f.dataUrl).catch(() => undefined)
        },
      })
      const stream = await capture.start({ video: true, audio: micOnRef.current })
      captureRef.current = capture
      setAudio(capture.hasAudio)
      attachRecorder(stream)
      if (announce) {
        await api.post(`/api/student/sessions/${sid}/start`)
        if (!aiEnabled) say('开始实验；本节课未开启 AI 实时查验，请按老师要求操作', 'info')
        else if (!capture.hasAudio) say('麦克风未开启，本次录像没有声音', 'info')
        else say('开始实验，我会实时提醒操作要点', 'info')
      }
      return true
    } catch (e) {
      setErr(
        e instanceof Error && e.name === 'NotAllowedError'
          ? '摄像头权限被拒绝：请点击地址栏的摄像头图标，允许本页使用摄像头'
          : humanize(e),
      )
      return false
    }
  }

  const startCapture = async () => {
    if (runningRef.current) return
    await openStream(true)
  }

  const stopCapture = async () => {
    await closeStream()
    // 停止采集不代表要离开页面，所以只停声，不销毁 AudioContext
    // （下次「开始采集」还要用；真正销毁在组件卸载时）
  }

  /**
   * 切换摄像头：
   *   - 关 → 立即停流（指示灯灭、AI 查验停）；还有麦克风就切成只录音；
   *   - 开 → 重开成「画面 + 当前麦克风状态」。
   */
  const setCameraOn = async (on: boolean) => {
    cameraOnRef.current = on
    setCameraOnState(on)
    if (!runningRef.current) return
    await closeStream()
    const ok = await openStream(false)
    if (!ok) return
    if (!on) say('摄像头已关闭：已切换为只录音；AI 查验需要画面', 'info')
    else say('摄像头已开启，继续录像与 AI 查验', 'info')
  }

  /** 切换麦克风：录像音轨由本次开流决定，所以正在采集时重开一次流 */
  const setMicOn = async (on: boolean) => {
    micOnRef.current = on
    setMicOnState(on)
    if (!runningRef.current) return
    await closeStream()
    const ok = await openStream(false)
    if (!ok) return
    say(on ? '麦克风已开启，录像会带上现场声音' : '麦克风已关闭，本次录像没有声音', 'info')
  }

  /**
   * 取最近几帧画面（含当前一帧）给「问 AI」用。
   * 学生问「刚才这一步对吗」时，只发一张静图看不出过程，带上前后几帧模型才有依据。
   */
  const recentFrames = (max = MAX_RECENT_FRAMES): string[] => {
    const buf = recentRef.current.slice(-max).map((f) => f.dataUrl)
    const now = captureRef.current?.snapshot(0.6, 640)
    if (!now) return buf
    return [...buf.slice(-(max - 1)), now]
  }

  // 卸载兜底：设备还在跑就关掉，否则摄像头指示灯会一直亮
  useEffect(
    () => () => {
      captureRef.current?.stop()
      audioStreamRef.current?.getTracks().forEach((t) => t.stop())
      void recorderRef.current?.stop()
    },
    [],
  )

  return {
    videoRef,
    running,
    motion,
    framesSent,
    audio,
    cameraOn,
    micOn,
    startCapture,
    stopCapture,
    setCameraOn,
    setMicOn,
    recentFrames,
  }
}
