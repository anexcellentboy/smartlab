/**
 * 端侧采集：摄像头 10fps（0.1 秒一帧）抽帧 + L1 轻量变化判定 + 关键帧留证 + 录制分片上传。
 *
 * 设计取舍：
 * - 端侧视觉模型需要本地加载权重；浏览器默认走服务端推理，本地只做轻量 L1：
 *   缩小到 64×64 灰度图算帧差能量，判断「画面是否有实质变化」，命中变化才抓关键帧上传，
 *   由服务端/端侧模型做 L2 复核，避免 10fps 全量上传把局域网打满。
 * - 抽帧按时间戳节流（不是 setInterval 堆帧），丢帧不影响判定时刻。
 * - 录制音轨与视频同流：教师复盘时能听到现场声音（「试管为什么响」这类问题回放时最有用）。
 *   麦克风被拒不能让整堂课开不了摄像头，所以拿不到音频时退回纯视频并标记 `hasAudio=false`。
 */
import { api } from '@/lib/api'

export type FrameSample = {
  ts: number
  motion: number
  dataUrl: string
}

export type CaptureOptions = {
  video: HTMLVideoElement
  fps?: number
  onFrame?: (f: FrameSample) => void
  /** 画面变化超过阈值才算「值得送检」 */
  motionThreshold?: number
}

/** 学生自主选择的采集权限：摄像头 / 麦克风可各自开关（见控制台顶部两个开关） */
export type MediaPrefs = {
  video: boolean
  audio: boolean
}

export class EdgeCapture {
  private stream: MediaStream | null = null
  private raf = 0
  private lastGrab = 0
  private prev: Uint8ClampedArray | null = null
  private canvas = document.createElement('canvas')
  private ctx: CanvasRenderingContext2D | null
  private interval: number
  private opts: CaptureOptions
  /** 本次采集是否真的带上了麦克风音轨（权限被拒时为 false） */
  private audio = false

  constructor(opts: CaptureOptions) {
    this.opts = opts
    this.interval = 1000 / (opts.fps ?? 10)
    this.canvas.width = 64
    this.canvas.height = 48
    this.ctx = this.canvas.getContext('2d', { willReadFrequently: true })
  }

  get hasAudio(): boolean {
    return this.audio
  }

  /**
   * 按学生选择的权限开流。
   *
   * `prefs.audio=false` 时**根本不请求麦克风**：不弹权限框，也不占用设备。
   * 只有学生选了开麦、但系统层面被拒/被占用时，才退回纯视频（录像无声），
   * 不能让一个麦克风问题把整堂课的画面采集中断。
   */
  async start(prefs: MediaPrefs = { video: true, audio: true }) {
    const video: MediaTrackConstraints = {
      width: { ideal: 1280 },
      height: { ideal: 720 },
      facingMode: 'environment',
    }
    // 回声消除/降噪：教室里有回授和风扇声，原始音轨在复盘时几乎听不清人说话
    const audio: MediaTrackConstraints = {
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: true,
    }
    if (!prefs.video) throw new Error('摄像头已关闭，无法采集画面')
    try {
      // prefs.audio=false 时传 false，浏览器不会请求麦克风权限
      this.stream = await navigator.mediaDevices.getUserMedia({ video, audio: prefs.audio ? audio : false })
      this.audio = this.stream.getAudioTracks().length > 0
    } catch (err) {
      if (!(err instanceof DOMException)) throw err
      if (!prefs.audio) throw err
      // 麦克风被拒/被别的程序占用时，不能让整堂课连摄像头都开不了；
      // 退回纯视频，上层据 hasAudio 提示「录像无声」。
      this.stream = await navigator.mediaDevices.getUserMedia({ video, audio: false })
      this.audio = false
    }
    this.opts.video.srcObject = this.stream
    await this.opts.video.play()
    this.loop()
    return this.stream
  }

  private loop = () => {
    this.raf = requestAnimationFrame(this.loop)
    const now = performance.now()
    if (now - this.lastGrab < this.interval) return
    this.lastGrab = now
    this.tick()
  }

  private tick() {
    const { video, onFrame, motionThreshold = 0.025 } = this.opts
    if (!this.ctx || video.readyState < 2) return
    this.ctx.drawImage(video, 0, 0, this.canvas.width, this.canvas.height)
    const { data } = this.ctx.getImageData(0, 0, this.canvas.width, this.canvas.height)
    const gray = new Uint8ClampedArray(data.length / 4)
    for (let i = 0, j = 0; i < data.length; i += 4, j += 1) {
      gray[j] = (data[i] * 299 + data[i + 1] * 587 + data[i + 2] * 114) / 1000
    }
    let motion = 1
    if (this.prev) {
      let diff = 0
      for (let i = 0; i < gray.length; i += 1) diff += Math.abs(gray[i] - this.prev[i])
      motion = diff / (gray.length * 255)
    }
    this.prev = gray
    // 只在「有变化」时把缩略图交给上层做 L2，静态画面不产生噪声判定
    if (motion >= motionThreshold && onFrame) {
      // 送检帧：长边 448、质量 0.6 → 单帧 ~35KB，10 fps 采集下 1.5s 送一次也不压垮局域网
      onFrame({ ts: Date.now(), motion, dataUrl: this.snapshot(0.6, 448) })
    }
  }

  /**
   * 抓一张截图（JPEG）。
   *
   * maxSide 是必须的：视觉模型输入内部也只用到 448 左右，
   * 传 1280×720 的原图（base64 后 ~200KB）只是白烧局域网带宽与服务器解码时间。
   * 留证用可传 720，送检用 448。
   */
  snapshot(quality = 0.6, maxSide = 0): string {
    const { video } = this.opts
    const sw = video.videoWidth || 640
    const sh = video.videoHeight || 480
    const long = Math.max(sw, sh)
    const ratio = maxSide && long > maxSide ? maxSide / long : 1
    const c = document.createElement('canvas')
    c.width = Math.round(sw * ratio)
    c.height = Math.round(sh * ratio)
    c.getContext('2d')?.drawImage(video, 0, 0, c.width, c.height)
    return c.toDataURL('image/jpeg', quality)
  }

  stop() {
    cancelAnimationFrame(this.raf)
    this.stream?.getTracks().forEach((t) => t.stop())
    this.stream = null
    this.prev = null
  }
}

/** 浏览器侧录制：MediaRecorder 每 timeSlice 秒产出一个分片，立即上传（断网可用队列重试） */
export class RecordingUploader {
  private recorder: MediaRecorder | null = null
  private seq: number
  private queue: Blob[] = []
  private flushing = false
  private sessionId: number
  private onProgress?: (seq: number, bytes: number) => void
  /** 分片类别：纯音频（学生只开了麦克风）时后端按音频存，回放不会当成坏视频 */
  private kind = 'video'

  /**
   * `startSeq` 让「中途切换摄像头/麦克风」后的新录制器接着原序号往上记，
   * 不会从 0 重来把前面的分片覆盖掉（后端按 seq 幂等覆盖同名文件）。
   */
  constructor(sessionId: number, onProgress?: (seq: number, bytes: number) => void, startSeq = 0) {
    this.sessionId = sessionId
    this.onProgress = onProgress
    this.seq = startSeq
  }

  start(stream: MediaStream, timeSliceMs = 5000) {
    const withVideo = stream.getVideoTracks().length > 0
    const withAudio = stream.getAudioTracks().length > 0
    this.kind = withVideo ? 'video' : 'audio'
    // 带了音轨就必须显式声明 opus，否则部分浏览器会退回裸 video/webm，回放没有声音。
    // 纯音频（学生关了摄像头）时不能再用 video/*：MediaRecorder 会直接抛 NotSupportedError。
    const candidates = !withVideo
      ? ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4']
      : withAudio
        ? ['video/webm;codecs=vp9,opus', 'video/webm;codecs=vp8,opus', 'video/webm']
        : ['video/webm;codecs=vp9', 'video/webm;codecs=vp8', 'video/webm']
    const mime = candidates.find((m) => MediaRecorder.isTypeSupported(m))
    this.recorder = new MediaRecorder(
      stream,
      mime
        ? { mimeType: mime, videoBitsPerSecond: 1_200_000, audioBitsPerSecond: 64_000 }
        : undefined,
    )
    this.recorder.ondataavailable = (e) => {
      if (e.data.size > 0) {
        this.queue.push(e.data)
        void this.flush()
      }
    }
    this.recorder.start(timeSliceMs)
  }

  private async flush() {
    if (this.flushing) return
    this.flushing = true
    try {
      while (this.queue.length) {
        const blob = this.queue[0]
        const form = new FormData()
        form.append('file', blob, `chunk_${this.seq}.webm`)
        form.append('seq', String(this.seq))
        form.append('kind', this.kind)
        try {
          await api.upload(`/api/media/sessions/${this.sessionId}/chunks`, form, { retry: 2 })
          this.onProgress?.(this.seq, blob.size)
          this.seq += 1
          this.queue.shift()
        } catch {
          // 网络抖动：保留在队列里，5 秒后重试，避免丢录像
          window.setTimeout(() => void this.flush(), 5000)
          break
        }
      }
    } finally {
      this.flushing = false
    }
  }

  async stop() {
    if (this.recorder && this.recorder.state !== 'inactive') {
      await new Promise<void>((resolve) => {
        this.recorder!.onstop = () => resolve()
        this.recorder!.stop()
      })
    }
    this.recorder = null
    await this.flush()
  }
}
