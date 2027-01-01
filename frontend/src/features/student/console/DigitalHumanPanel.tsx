/**
 * 数字人指导面板（学生实验控制台）。
 *
 * 形象默认由内置 SVG 渲染：表情跟着 guide.emotion、口型跟着朗读状态（speaking），
 * 所以不接任何数字人平台也能「有个人在旁边讲」。管理员配置了外部渲染服务时，
 * 改用服务返回的视频/音频，失败自动回落到内置形象（videoFailed / avatar.fallback）。
 *
 * 这里不做网络、不碰设备：所有状态由 useDigitalGuide 给，组件只负责呈现与点击。
 */
import { useEffect, useId, useState, type FormEvent } from 'react'
import { Badge, Button, Note } from '@/components/ui'
import type {
  DigitalAvatar,
  DigitalGuide,
  DigitalGuideStep,
} from '@/lib/types'

/** 口型帧：说话时循环切换嘴张合，比逐字 viseme 简单但对得上语流 */
const MOUTH_FRAMES = [2.5, 7, 4, 6]

function AvatarSvg({
  style, emotion, speaking,
}: {
  style: string
  emotion: string
  speaking: boolean
}) {
  const uid = useId().replace(/:/g, '')
  const bgId = `dh-bg-${uid}`
  const [frame, setFrame] = useState(0)
  useEffect(() => {
    if (!speaking) return   // 帧号留着无妨：不说话时 mouth 直接取静态值
    const t = window.setInterval(() => setFrame((f) => (f + 1) % MOUTH_FRAMES.length), 130)
    return () => window.clearInterval(t)
  }, [speaking])

  const alert = emotion === 'alert'
  const serious = emotion === 'serious'
  const smile = emotion === 'smile'
  const mouth = speaking ? MOUTH_FRAMES[frame] : 2.2
  const eyeR = alert ? 4.2 : 3
  const browY = alert ? 52 : smile ? 48 : 50
  const accent = alert ? '#ef4444' : '#38bdf8'

  return (
    <svg viewBox="0 0 120 150" className="h-full w-full" role="img" aria-label="数字人指导教师形象">
      <defs>
        <linearGradient id={bgId} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stopColor={alert ? '#fee2e2' : '#e0f2fe'} />
          <stop offset="100%" stopColor={alert ? '#fecaca' : '#e0e7ff'} />
        </linearGradient>
      </defs>
      <rect width="120" height="150" rx="14" fill={`url(#${bgId})`} />
      {style === 'robot' ? (
        <>
          <path d="M18 150 Q20 116 42 108 L78 108 Q100 116 102 150 Z" fill="#cbd5e1" />
          <path d="M60 30 L60 18" stroke="#64748b" strokeWidth="3" strokeLinecap="round" />
          <circle cx="60" cy="16" r="5" fill={accent} />
          <rect x="29" y="34" width="62" height="58" rx="16" fill="#e2e8f0" stroke="#94a3b8" strokeWidth="2" />
          <rect x="37" y="50" width="46" height="20" rx="9" fill="#0f172a" />
          <circle cx="50" cy="60" r={eyeR + 1.5} fill={accent} />
          <circle cx="70" cy="60" r={eyeR + 1.5} fill={accent} />
          <rect x="50" y="79" width="20" height={Math.max(3, mouth)} rx="3" fill={accent} opacity="0.9" />
          <path d="M40 102 L80 102" stroke="#94a3b8" strokeWidth="2" />
        </>
      ) : (
        <>
          <path d="M16 150 Q18 112 42 103 L78 103 Q102 112 104 150 Z" fill="#eef2f9" />
          <path d="M50 100 L60 121 L70 100 L64 96 L56 96 Z" fill="#ffffff" />
          <path d="M60 121 L60 150" stroke="#cbd5e1" strokeWidth="2" />
          <rect x="52" y="88" width="16" height="15" rx="6" fill="#f3c9a7" />
          <ellipse cx="60" cy="65" rx="27" ry="31" fill="#f8d8bb" />
          <circle cx="33" cy="68" r="4.5" fill="#f3c9a7" />
          <circle cx="87" cy="68" r="4.5" fill="#f3c9a7" />
          <path d="M33 62 Q31 30 60 30 Q89 30 87 62 L83 49 Q70 41 60 42 Q47 42 37 51 Z" fill="#31384a" />
          {/* 护目镜：实验室安全规范，也顺带把眼睛框住更好认 */}
          <rect x="34" y="54" width="52" height="17" rx="7" fill="#dbeafe" fillOpacity="0.55"
            stroke={alert ? '#f87171' : '#7dd3fc'} strokeWidth="2" />
          <line x1="34" y1="62" x2="27" y2="61" stroke="#94a3b8" strokeWidth="2" />
          <line x1="86" y1="62" x2="93" y2="61" stroke="#94a3b8" strokeWidth="2" />
          <circle cx="49" cy="62" r={eyeR} fill="#1e293b" />
          <circle cx="71" cy="62" r={eyeR} fill="#1e293b" />
          <line x1="43" y1={browY} x2="55" y2={alert ? browY + 3 : browY} stroke="#31384a"
            strokeWidth="2.4" strokeLinecap="round" />
          <line x1="65" y1={browY} x2="77" y2={alert ? browY - 3 : browY} stroke="#31384a"
            strokeWidth="2.4" strokeLinecap="round" />
          {smile && !speaking ? (
            <path d="M52 84 Q60 91 68 84" fill="none" stroke="#b45309" strokeWidth="2.4"
              strokeLinecap="round" />
          ) : (
            <ellipse cx="60" cy="85" rx={serious ? 6 : 7} ry={mouth}
              fill={alert ? '#b91c1c' : '#9a4a3c'} />
          )}
          <rect x="84" y="118" width="20" height="14" rx="3" fill="#ffffff" stroke="#cbd5e1" />
          <circle cx="88" cy="125" r="2.4" fill={accent} />
        </>
      )}
    </svg>
  )
}

export function DigitalHumanPanel({
  name,
  avatarStyle,
  guide,
  avatar,
  steps,
  stepIndex,
  progress,
  speaking,
  loading,
  err,
  auto,
  mediaKey,
  onToggleAuto,
  onStep,
  onAsk,
  onReplay,
}: {
  name: string
  avatarStyle: string
  guide: DigitalGuide | null
  avatar: DigitalAvatar
  steps: DigitalGuideStep[]
  stepIndex: number
  progress: { done: number; total: number }
  speaking: boolean
  loading: boolean
  err: string | null
  auto: boolean
  mediaKey: number
  onToggleAuto: (on: boolean) => void
  onStep: (index: number) => void
  onAsk: (text: string) => void
  onReplay: () => void
}) {
  const [question, setQuestion] = useState('')
  /** 记下加载失败的 URL：换了新视频就自动再试，同一个失败地址不再反复请求 */
  const [failedVideoUrl, setFailedVideoUrl] = useState('')
  const externalVideo = !!(avatar.provider === 'external' && avatar.video_url &&
    failedVideoUrl !== avatar.video_url && !avatar.fallback)
  const externalAudio = !!(avatar.provider === 'external' && avatar.audio_url && !avatar.video_url && !avatar.fallback)

  const submit = (e: FormEvent) => {
    e.preventDefault()
    const q = question.trim()
    if (!q || loading) return
    onAsk(q)
    setQuestion('')
  }

  const badge = guide?.safety
    ? <Badge tone="danger">安全提醒</Badge>
    : loading
      ? <Badge tone="warn">正在组织讲解…</Badge>
      : speaking
        ? <Badge tone="pass">正在讲解</Badge>
        : <Badge tone="info">{externalVideo || externalAudio ? '外部形象' : '内置形象'}</Badge>

  return (
    <section className="card p-5">
      <div className="mb-3 flex items-center justify-between gap-2">
        <h2 className="section-title">数字人指导</h2>
        {badge}
      </div>

      <div className="flex gap-4">
        <div className="h-32 w-28 shrink-0 overflow-hidden rounded-sm">
          {externalVideo ? (
            <video
              key={`${mediaKey}-${avatar.video_url}`}
              className="h-full w-full object-cover"
              src={avatar.video_url}
              autoPlay
              playsInline
              onError={() => setFailedVideoUrl(avatar.video_url)}
            />
          ) : (
            <AvatarSvg style={avatarStyle} emotion={guide?.emotion ?? 'calm'} speaking={speaking} />
          )}
        </div>

        <div className="min-w-0 flex-1">
          <div className="mb-1 flex items-baseline justify-between gap-2">
            <span className="text-sm font-semibold text-slate-900">{name}</span>
            <span className="text-[11px] text-slate-500">
              查验点 {progress.done}/{progress.total} · 第 {stepIndex + 1}/{Math.max(1, steps.length)} 步
            </span>
          </div>
          <div className={`min-h-[68px] rounded-sm px-3 py-2 text-xs leading-relaxed ${
            guide?.safety ? 'bg-danger-500/10 text-danger-500' : 'bg-ink-700 text-slate-700'
          }`}>
            {loading && !guide ? '正在准备本步的讲解…' : guide?.text ?? '点「讲解本步」，数字人会结合查验点告诉你现在该做什么。'}
          </div>
          {guide?.cue && <p className="mt-1 text-[11px] text-slate-500">动作：{guide.cue}</p>}
          {externalAudio && (
            <audio key={`${mediaKey}-${avatar.audio_url}`} className="mt-1 h-7 w-full" src={avatar.audio_url} controls autoPlay />
          )}
        </div>
      </div>

      {/* 步骤导航：数字人跟着步骤走，学生也能自己跳到某一步重听 */}
      {steps.length > 0 && (
        <div className="mt-3 flex gap-1.5 overflow-x-auto pb-1">
          {steps.map((s) => (
            <button
              key={s.index}
              type="button"
              title={s.text}
              onClick={() => onStep(s.index)}
              className={`shrink-0 rounded-sm px-2 py-1 text-[11px] transition-colors ${
                s.index === stepIndex
                  ? 'bg-brand-500 text-white'
                  : 'bg-ink-700 text-slate-600 hover:bg-ink-700/70'
              }`}
            >
              {s.index + 1}. {s.title}
            </button>
          ))}
        </div>
      )}

      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Button variant="ghost" size="sm" disabled={loading || stepIndex <= 0}
          onClick={() => onStep(stepIndex - 1)}>上一步</Button>
        <Button variant="ghost" size="sm" disabled={loading || stepIndex >= steps.length - 1}
          onClick={() => onStep(stepIndex + 1)}>下一步</Button>
        <Button variant="primary" size="sm" disabled={loading || !guide} onClick={onReplay}>
          重讲本步
        </Button>
        <label className="ml-auto flex items-center gap-1 text-[11px] text-slate-600"
          title="查验不合格或出现危险时，数字人自动开口纠正">
          <input type="checkbox" checked={auto} onChange={(e) => onToggleAuto(e.target.checked)} />
          自动指导
        </label>
      </div>

      <form className="mt-2 flex gap-2" onSubmit={submit}>
        <input
          className="input min-w-0 flex-1"
          value={question}
          maxLength={200}
          placeholder={`问${name}：这一步为什么…`}
          aria-label="向数字人提问"
          onChange={(e) => setQuestion(e.target.value)}
        />
        <Button variant="ghost" size="sm" type="submit" disabled={!question.trim() || loading}>
          提问
        </Button>
      </form>

      {err && <p className="mt-2 text-xs text-danger-500">{err}</p>}
      {avatar.fallback && avatar.message && (
        <Note tone="warn" className="mt-2">{avatar.message}</Note>
      )}
    </section>
  )
}
