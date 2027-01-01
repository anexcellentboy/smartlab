/**
 * 告警提示音：用 Web Audio 现场合成，不依赖任何音频文件。
 *
 * 为什么不用 <audio src="beep.mp3">：
 *   1. 打包时要额外保证音频文件进产物、路径正确 —— 一个纯功能模块不该带来这种风险；
 *   2. 浏览器对「同时播放多个音频元素」有实例上限，40 人班级高频触发时容易哑火；
 *   3. 合成音可以按等级区分音高与节奏，比一段固定录音更容易分辨轻重。
 *
 * 关键约束（踩过的坑）：
 *   - **浏览器禁止自动播放**：AudioContext 必须在用户手势（点击）里创建或 resume，
 *     否则状态停在 `suspended`，play() 静默失败 —— 表现为「代码没报错但没声音」。
 *     所以调用方要在点「开始采集」时调 `primeAlarm()`。
 *   - **不能每帧都响**：一次判定可能连续返回多条 fail，逐条播会变成噪音。
 *     这里做全局节流：同一等级 1.5 秒内只响一次。
 *   - 页面切到后台时 AudioContext 会被挂起，收到事件时先尝试 resume。
 */

export type AlarmTone = 'danger' | 'fail'

/** 同一等级两次响铃的最小间隔（毫秒）。 */
const THROTTLE_MS = 1500

let ctx: AudioContext | null = null
let enabled = true
const lastPlayedAt: Record<AlarmTone, number> = { danger: 0, fail: 0 }

function audioContext(): AudioContext | null {
  if (typeof window === 'undefined') return null
  const Ctor = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
  if (!Ctor) return null
  if (!ctx) {
    try {
      ctx = new Ctor()
    } catch {
      return null
    }
  }
  return ctx
}

/**
 * 在用户手势里调用一次，把 AudioContext 从 suspended 拉起来。
 * 不调用也能响，但首次可能被浏览器拦截。
 */
export function primeAlarm(): void {
  const c = audioContext()
  if (c && c.state === 'suspended') void c.resume()
}

/** 开关告警音（学生页复选框）。关掉后完全不发声，屏幕告警不受影响。 */
export function setAlarmEnabled(on: boolean): void {
  enabled = on
}

/**
 * 播放一次提示音。
 *
 * - fail：两声短促的中音（880Hz），像「注意一下」；
 * - danger：三连快频高音（1200Hz），更响更长，像警报。
 *
 * 返回是否真的播了（被节流或未启用时返回 false，便于测试与排查）。
 */
export function playAlarm(tone: AlarmTone): boolean {
  if (!enabled) return false
  const now = Date.now()
  if (now - lastPlayedAt[tone] < THROTTLE_MS) return false

  const c = audioContext()
  if (!c) return false
  // 后台标签页切回来时 context 可能是 suspended，先唤醒
  if (c.state === 'suspended') {
    void c.resume()
  }

  lastPlayedAt[tone] = now
  const pattern: Array<{ freq: number; at: number; dur: number; gain: number }> =
    tone === 'danger'
      ? [
          { freq: 1200, at: 0, dur: 0.14, gain: 0.28 },
          { freq: 1200, at: 0.20, dur: 0.14, gain: 0.28 },
          { freq: 1200, at: 0.40, dur: 0.18, gain: 0.30 },
        ]
      : [
          { freq: 880, at: 0, dur: 0.11, gain: 0.20 },
          { freq: 880, at: 0.16, dur: 0.11, gain: 0.20 },
        ]

  const t0 = c.currentTime
  for (const p of pattern) {
    const osc = c.createOscillator()
    const gain = c.createGain()
    osc.type = 'square'          // 方波穿透力强，教室嘈杂环境听得见
    osc.frequency.value = p.freq
    // 淡入淡出，避免爆音（直接开关会听到「啪」）
    const start = t0 + p.at
    const end = start + p.dur
    gain.gain.setValueAtTime(0, start)
    gain.gain.linearRampToValueAtTime(p.gain, start + 0.012)
    gain.gain.setValueAtTime(p.gain, end - 0.02)
    gain.gain.linearRampToValueAtTime(0, end)
    osc.connect(gain)
    gain.connect(c.destination)
    osc.start(start)
    osc.stop(end + 0.01)
  }
  return true
}

/** 离开页面时释放音频资源（不释放会一直占着一个 AudioContext）。 */
export function closeAlarm(): void {
  if (ctx) {
    void ctx.close().catch(() => undefined)
    ctx = null
  }
}
