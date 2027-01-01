/**
 * 学生实验控制台：只做编排。
 *
 * 摄像头/送检/录音 → useEdgeCapture
 * 实时事件/判定 → useClassSession
 * 提醒、提示音与朗读 → useClassAlerts
 * 语音提问 → useVoiceAsk
 * 数字人指导 → useDigitalGuide + DigitalHumanPanel
 * 视图 → ConsoleViews
 *
 * 拆分前这是一个 565 行、22 个 useState、11 个 useRef 的组件；现在这里只剩
 * 「谁依赖谁」和「点按钮之后发生什么」，任何一块单独改都不会碰到另外两块。
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { ErrorBox, Note } from '@/components/ui'
import { api, humanize } from '@/lib/api'
import { closeAlarm } from '@/lib/alarm'
import { alertText, verdictNeedsAlarm } from '@/lib/speech'
import { configureVoice, stopSpeaking } from '@/lib/voice'
import type { Brief, Verdict } from '@/lib/types'
import {
  AlertBanner,
  CheckpointPanel,
  ConsoleHeader,
  DangerRules,
  LiveCaption,
  VideoStage,
} from '@/features/student/console/ConsoleViews'
import { RecordPanel } from '@/features/student/console/RecordPanel'
import { DigitalHumanPanel } from '@/features/student/console/DigitalHumanPanel'
import { useClassAlerts } from '@/features/student/console/useClassAlerts'
import { useClassSession } from '@/features/student/console/useClassSession'
import { useDigitalGuide } from '@/features/student/console/useDigitalGuide'
import { useEdgeCapture } from '@/features/student/console/useEdgeCapture'
import { useVoiceAsk } from '@/features/student/console/useVoiceAsk'
import { VoiceAskPanel } from '@/features/student/console/VoiceAskPanel'

export default function ClassConsole({ brief, onExit }: { brief: Brief; onExit: () => void }) {
  const sid = brief.session.id
  const [err, setErr] = useState<string | null>(null)
  const [confirmFinish, setConfirmFinish] = useState(false)
  /** 实验已结束、正在返回历史页（避免学生对着一个「点了没反应」的页面发呆） */
  const [ending, setEnding] = useState(false)

  // 结束动作可能来自三处：自己点结束、老师结束课堂、离开页面清理。
  // 用 ref + 一次性闸门保证只跳一次，且回调变化不会重建实时连接。
  const leavingRef = useRef(false)
  const onExitRef = useRef(onExit)
  const stopRef = useRef<() => void | Promise<void>>(() => undefined)

  useEffect(() => {
    onExitRef.current = onExit
  }, [onExit])

  const leaveTo = useCallback((delay = 900) => {
    if (leavingRef.current) return
    leavingRef.current = true
    setEnding(true)
    // 留一点时间让学生看见「已结束」和最后一条提醒，再跳走
    window.setTimeout(() => onExitRef.current(), delay)
  }, [])

  const { tongues, currentAlert, say, alarmOn, setAlarmOn, voiceOn, setVoiceOn } = useClassAlerts()
  const { status, verdicts, verdictsRef, intervalRef, markVerdict, liveText, inferLatency, paused } =
    useClassSession({
      sid,
      brief,
      say,
      // 老师结束了课堂：立刻停采集并返回历史，别让摄像头继续开着
      onEnded: () => {
        void stopRef.current()
        leaveTo(600)
      },
    })
  /** 语音交互是否启用：管理员在「系统运维 → 语音 API」里可整体关闭 */
  const voiceAvailable = brief.edge.voice?.enabled !== false && brief.edge.voice?.tts !== 'none'
  useEffect(() => {
    // 朗读走服务端还是浏览器由服务端配置决定；切课/改配置后重新拉 brief 即生效
    configureVoice(brief.edge.voice?.tts ?? 'browser')
  }, [brief.edge.voice?.tts])

  /** 自评 / 端侧判定回传：写一条记录，并按策略决定是否响铃 */
  const report = useCallback(
    async (cpId: string, verdict: Verdict, advice: string, danger = false, image?: string) => {
      const client_event_id = `${sid}-${cpId}-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`
      try {
        await api.post(`/api/student/sessions/${sid}/records`, {
          checkpoint_id: cpId,
          verdict,
          advice,
          reason: advice,
          danger: danger || verdict === 'fail',
          engine: 'web-l1',
          client_event_id,
        })
        markVerdict(cpId, verdict)
        // 告警策略：只有 fail 与 danger 响铃（见 lib/speech.ts）
        if (verdictNeedsAlarm(verdict) || danger) {
          const name = brief.edge.checkpoint_schema?.find((c) => c.id === cpId)?.name ?? cpId
          say(alertText(advice, name), danger ? 'danger' : 'warn', { verdict, danger, point: name })
        }
        if (image) {
          await api
            .post(`/api/student/sessions/${sid}/frames`, {
              image,
              ts_ms: Date.now(),
              checkpoint_id: cpId,
              verdict,
            })
            .catch(() => undefined)
        }
      } catch (e) {
        setErr(humanize(e))
      }
    },
    [brief.edge.checkpoint_schema, markVerdict, say, sid],
  )

  const {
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
  } = useEdgeCapture({
    sid,
    brief,
    verdictsRef,
    intervalRef,
    report,
    say,
    setErr,
  })

  // 问答要在采集之后拿「最近几帧」：顺序不能反，否则 frames() 永远只有空数组
  const ask = useVoiceAsk({ sid, voice: brief.edge.voice, frames: recentFrames })

  // 数字人指导：开场、查验失败/危险时主动讲解，学生也能自己点步骤或提问。
  // 危险信号取最近一条 danger 提醒的 id，避免同一条告警重复触发。
  const dangerTick = tongues.find((t) => t.tone === 'danger')?.id ?? 0
  const dh = useDigitalGuide({
    sid,
    spec: brief.edge.digital_human,
    tts: brief.edge.voice?.tts,
    verdicts,
    dangerTick,
  })

  // 供「老师结束课堂」的回调调用：此时 stopCapture 还没定义完，用 ref 拿到最新的
  useEffect(() => {
    stopRef.current = stopCapture
  }, [stopCapture])

  const finish = async () => {
    // 不用 window.confirm：部分移动端 WebView/预览面板会静默忽略它，导致「点了结束没反应」
    if (!confirmFinish) {
      setConfirmFinish(true)
      return
    }
    setConfirmFinish(false)
    setEnding(true)
    await stopCapture()
    try {
      await api.post(`/api/student/sessions/${sid}/end`)
      // 结束后直接回历史页：复盘在「历史与复盘」里看，不必让学生守着控制台等生成
      leaveTo()
    } catch (e) {
      setEnding(false)
      setErr(humanize(e))
    }
  }

  const callTeacher = async (kind: 'sos' | 'danger' | 'help') => {
    try {
      await api.post(`/api/student/sessions/${sid}/alerts`, {
        kind,
        message: kind === 'danger' ? '我可能在做危险操作，请老师立即过来' : '需要老师帮助',
      })
      say(kind === 'danger' ? '已向老师发出强提醒' : '已呼叫老师', 'danger')
    } catch (e) {
      setErr(humanize(e))
    }
  }

  // 离开页面时释放音频资源（采集/录音的清理分别在 useEdgeCapture、useVoiceAsk 里）
  useEffect(
    () => () => {
      closeAlarm()
      stopSpeaking()
    },
    [],
  )

  // 后端字段因版本差异缺失时不能让整个控制台崩溃：缺什么就按空列表渲染
  const schema = brief.edge?.checkpoint_schema ?? []
  const focusIds = brief.edge?.focus_ids ?? []
  const dangerRules = brief.edge?.danger_rules ?? []

  return (
    <div className="space-y-5">
      <ConsoleHeader
        brief={brief}
        status={status}
        inferLatency={inferLatency}
        alarmOn={alarmOn}
        onAlarmChange={setAlarmOn}
        running={running}
        ending={ending}
        confirmFinish={confirmFinish}
        voiceOn={voiceOn}
        voiceAvailable={voiceAvailable}
        cameraOn={cameraOn}
        micOn={micOn}
        onStart={startCapture}
        onStop={stopCapture}
        onFinish={finish}
        onVoiceChange={setVoiceOn}
        onCameraChange={(on) => void setCameraOn(on)}
        onMicChange={(on) => void setMicOn(on)}
      />

      {ending && (
        <Note tone="brand" role="status">
          实验已结束，正在返回「历史与复盘」…
        </Note>
      )}

      {err && <ErrorBox message={err} />}
      {/* 弱网：SSE 断了会退到轮询，判定仍有结果但会晚几秒。
          不提示的话，学生会以为「AI 不看了」而反复挥手试探。 */}
      {status === 'polling' && (
        <Note tone="warn">网络较弱，已切换为轮询模式；判定结果会比平时晚几秒</Note>
      )}
      {paused && <Note tone="danger">老师已暂停你的操作</Note>}

      <AlertBanner alert={currentAlert} />
      <LiveCaption text={liveText} />

      <div className="grid gap-3 lg:grid-cols-[1.3fr_1fr]">
        <div className="space-y-3">
          <VideoStage
            videoRef={videoRef}
            brief={brief}
            running={running}
            motion={motion}
            framesSent={framesSent}
            audio={audio}
            cameraOn={cameraOn}
            onCall={callTeacher}
          />
          <CheckpointPanel
            schema={schema}
            focusIds={focusIds}
            verdicts={verdicts}
            onToggle={(cpId, current) => void report(cpId, current === 'pass' ? 'fail' : 'pass', '学生自评')}
          />
          {/* 实验档案：只有老师给这个实验配了数据记录表才出现 */}
          {(brief.experiment.record_template?.length ?? 0) > 0 && (
            <RecordPanel
              sid={sid}
              videoRef={videoRef}
              sessionLive={brief.session.status === 'live' && !ending}
            />
          )}
        </div>

        <div className="space-y-3">
          {/* 数字人指导：可选能力，管理员在「系统运维 → 数字人」关掉后整块不渲染 */}
          {dh.enabled && (
            <DigitalHumanPanel
              name={dh.spec?.name || 'AI 助教'}
              avatarStyle={dh.spec?.avatar || 'teacher'}
              guide={dh.guide}
              avatar={dh.avatar}
              steps={dh.steps}
              stepIndex={dh.stepIndex}
              progress={dh.progress}
              speaking={dh.speaking}
              loading={dh.loading}
              err={dh.err}
              auto={dh.auto}
              mediaKey={dh.mediaKey}
              onToggleAuto={dh.setAuto}
              onStep={dh.goStep}
              onAsk={dh.ask}
              onReplay={dh.replay}
            />
          )}
          {/* 对话记录常驻：AI 主动查验的提醒与学生的提问落在同一条时间线上。
              语音交互被管理员关闭时仍渲染（只留记录），否则查验结果就没地方看了。 */}
          <VoiceAskPanel
            mode={ask.mode}
            turns={ask.turns}
            notes={tongues}
            listening={ask.listening}
            asking={ask.asking}
            err={ask.err}
            askEnabled={voiceAvailable}
            onAsk={(text) => void ask.askText(text)}
            onStart={() => void ask.startListening()}
            onStop={ask.stopListening}
          />
          <DangerRules rules={dangerRules} />
        </div>
      </div>

      {!running && !ending && (
        <p className="text-center text-xs text-slate-500">
          提示：顶部的「摄像头 / 麦克风」开关由你自己决定——摄像头关掉就只录音（没有画面，也没有 AI 查验），
          麦克风关掉则录像无声；两个开关随时可改，改动会立即重开媒体流。
        </p>
      )}
    </div>
  )
}
