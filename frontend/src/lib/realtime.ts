/**
 * 实时通道：Socket.IO 主通道 + SSE 兜底 + 低频轮询兜底。
 *
 * 鉴权：Web 端令牌在 HttpOnly cookie 里，Socket.IO 握手与 EventSource 都是同源请求，
 * 浏览器自动带 cookie，前端代码全程接触不到令牌（不放 URL、不进 localStorage）。
 */
import { io, type Socket } from 'socket.io-client'
import { API_BASE } from '@/lib/api'

export type RealtimeEvent = { type: string; data: unknown; ts?: number }
export type RealtimeStatus = 'connecting' | 'live' | 'sse' | 'polling'

export interface RealtimeHandle {
  close: () => void
  status: () => RealtimeStatus
}

type Options = {
  /** SSE 兜底地址 */
  streamPath?: string
  /** 轮询兜底（毫秒），0 表示不启用 */
  pollMs?: number
  onEvent: (e: RealtimeEvent) => void
  onStatus?: (s: RealtimeStatus) => void
}

const STATUS_PRIORITY: Record<RealtimeStatus, number> = { connecting: 0, polling: 1, sse: 2, live: 3 }

export function connectRealtime(opts: Options): RealtimeHandle {
  let socket: Socket | null = null
  let es: EventSource | null = null
  let timer: number | undefined
  let closed = false
  let status: RealtimeStatus = 'connecting'
  let warned = false

  const setStatus = (s: RealtimeStatus) => {
    // 不因为轮询先启动就把状态降级
    if (STATUS_PRIORITY[s] < STATUS_PRIORITY[status] && status !== 'connecting') return
    status = s
    opts.onStatus?.(s)
  }

  const startPolling = () => {
    if (closed || !opts.pollMs || timer) return
    setStatus('polling')
    timer = window.setInterval(() => opts.onEvent({ type: 'tick', data: null }), opts.pollMs)
  }

  const startSSE = () => {
    if (closed || es || !opts.streamPath) {
      startPolling()
      return
    }
    try {
      es = new EventSource(`${API_BASE}${opts.streamPath}`, { withCredentials: true })
    } catch {
      startPolling()
      return
    }
    es.addEventListener('ready', () => setStatus('sse'))
    const forward = (ev: MessageEvent) => {
      try {
        const parsed = JSON.parse(ev.data) as { data: unknown; ts?: number }
        opts.onEvent({ type: (ev as MessageEvent & { type: string }).type, data: parsed.data, ts: parsed.ts })
      } catch {
        /* 心跳/注释帧忽略 */
      }
    }
    ;['session.record', 'session.alert', 'session.alert_ack', 'session.state', 'session.join',
      'session.command', 'command', 'notify', 'session.heartbeat', 'infer.result',
      'infer.delta'].forEach((t) =>
      es?.addEventListener(t, forward as EventListener),
    )
    es.onerror = () => {
      es?.close()
      es = null
      startPolling()
    }
  }

  const startSocket = () => {
    socket = io(API_BASE || window.location.origin, {
      withCredentials: true,
      transports: ['websocket', 'polling'],
      reconnection: true,
      reconnectionDelay: 800,
      reconnectionDelayMax: 8000,
      timeout: 6000,
    })
    let got = false
    socket.on('connect', () => {
      got = true
      setStatus('live')
    })
    socket.on('ready', () => setStatus('live'))
    ;['session.record', 'session.alert', 'session.alert_ack', 'session.state', 'session.join',
      'session.command', 'command', 'notify', 'infer.result', 'infer.delta'].forEach((t) =>
      socket?.on(t, (data: unknown) => opts.onEvent({ type: t, data })),
    )
    socket.on('connect_error', () => {
      if (!got && !warned) {
        warned = true
        socket?.close()
        socket = null
        startSSE()
      }
    })
    socket.on('disconnect', () => {
      if (!closed) setStatus('connecting')
    })
  }

  startSocket()
  // 20 秒内没连上（局域网被限制 ws）就降级，保证教师端永远能看到状态
  const guard = window.setTimeout(() => {
    if (status === 'connecting') {
      socket?.close()
      socket = null
      startSSE()
    }
  }, 20000)

  return {
    close() {
      closed = true
      window.clearTimeout(guard)
      if (timer) window.clearInterval(timer)
      es?.close()
      socket?.close()
    },
    status: () => status,
  }
}
