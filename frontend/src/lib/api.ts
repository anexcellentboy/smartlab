/**
 * 类型化 API 客户端。
 * - Base URL 只来自 VITE_API_BASE（缺省同源），不出现任何硬编码地址
 * - 令牌不进 localStorage / URL：Web 端依赖 HttpOnly cookie
 * - 401 → 静默调用 /api/auth/refresh 后重试一次；确认失效则广播登出事件，由路由守卫回登录页
 * - 4xx 不重试（业务错误），5xx / 网络错误自动重试（最多 3 次，指数退避）
 */
export const API_BASE: string = (import.meta.env.VITE_API_BASE ?? '').replace(/\/$/, '')

export type ApiErrorShape = {
  code: string
  message: string
  requestId?: string
  details?: unknown
}

export class ApiError extends Error {
  status: number
  code: string
  requestId?: string
  details?: unknown

  constructor(status: number, shape: ApiErrorShape) {
    super(shape.message)
    this.name = 'ApiError'
    this.status = status
    this.code = shape.code
    this.requestId = shape.requestId
    this.details = shape.details
  }

  get isNetwork() {
    return this.status === 0
  }
}

/** 后端错误码 → 中文可读文案（未覆盖的沿用后端 message） */
const CODE_TEXT: Record<string, string> = {
  VALIDATION: '提交的内容不完整或有误',
  UNAUTHORIZED: '请先登录',
  FORBIDDEN: '没有操作权限',
  NOT_FOUND: '内容不存在或已被删除',
  CONFLICT: '数据冲突，请刷新后重试',
  RATE_LIMITED: '操作过于频繁，请稍后再试',
  PAYLOAD_TOO_LARGE: '文件过大',
  INTERNAL: '服务器开小差了，请稍后重试',
  TOKEN_EXPIRED: '登录已过期',
  TOKEN_INVALID: '登录已过期',
  REFRESH_INVALID: '登录状态失效，请重新登录',
  ACCOUNT_DISABLED: '账号已停用，请联系管理员',
  SESSION_ENDED: '实验课已结束',
  NETWORK: '网络不可用，请检查与教师机的局域网连接',
}

export function humanize(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.isNetwork) return CODE_TEXT.NETWORK
    if (err.status >= 500) return CODE_TEXT.INTERNAL
    return err.message || CODE_TEXT[err.code] || '操作失败'
  }
  if (err instanceof Error) return err.message
  return '未知错误'
}

const LOGOUT_EVENT = 'lab:logout'

/** 登录态失效原因：与后端错误码同源，登录页据此决定是否提示「已失效」 */
export type UnauthorizedReason =
  | 'TOKEN_EXPIRED' | 'TOKEN_INVALID' | 'REFRESH_INVALID' | 'ACCOUNT_DISABLED' | 'UNAUTHORIZED'

/** 订阅「登录态失效」：路由守卫据此把用户送回登录页 */
export function onUnauthorized(fn: (reason: UnauthorizedReason) => void) {
  const handler = (e: Event) => {
    fn((e as CustomEvent<UnauthorizedReason | undefined>).detail ?? 'UNAUTHORIZED')
  }
  window.addEventListener(LOGOUT_EVENT, handler)
  return () => window.removeEventListener(LOGOUT_EVENT, handler)
}

/** 这里只广播事件，不改 URL：跳转统一交给路由守卫（保留来源路径，登录后回跳） */
function notifyUnauthorized(reason: UnauthorizedReason) {
  window.dispatchEvent(new CustomEvent<UnauthorizedReason>(LOGOUT_EVENT, { detail: reason }))
}

/** 这些端点自己管令牌生命周期，401 时不能再触发续期（会递归） */
const NO_REFRESH = new Set(['/api/auth/login', '/api/auth/refresh', '/api/auth/logout'])

/**
 * 静默续期，三态：
 * - ok：换到新令牌，原请求重试一次
 * - invalid：服务端明确判定刷新令牌无效 → 登录态失效，回登录页
 * - offline：网络/服务端故障，说明不了登录态 → 不动登录态，照常抛错
 *   （教室断网时把人踢回登录页，反而连缓存内容都看不到了）
 */
type RefreshResult = 'ok' | 'invalid' | 'offline'

let refreshing: Promise<RefreshResult> | null = null

async function tryRefresh(): Promise<RefreshResult> {
  refreshing ??= (async () => {
    try {
      const r = await fetch(`${API_BASE}/api/auth/refresh`, {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
      })
      if (r.ok) return 'ok'
      return r.status === 401 || r.status === 403 ? 'invalid' : 'offline'
    } catch {
      return 'offline'
    } finally {
      setTimeout(() => (refreshing = null), 0)
    }
  })()
  return refreshing
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))

export type RequestOptions = {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'
  body?: unknown
  form?: FormData
  signal?: AbortSignal
  retry?: number
  /** 内部使用：401 只重试一次 */
  _retried?: boolean
}

async function parse(res: Response): Promise<unknown> {
  const text = await res.text()
  if (!text) return null
  try {
    return JSON.parse(text)
  } catch {
    return text
  }
}

export async function request<T = unknown>(path: string, opts: RequestOptions = {}): Promise<T> {
  const { method = 'GET', body, form, signal, retry = 3, _retried = false } = opts
  const headers: Record<string, string> = { Accept: 'application/json' }
  let payload: BodyInit | undefined
  if (form) {
    payload = form
  } else if (body !== undefined) {
    headers['Content-Type'] = 'application/json'
    payload = JSON.stringify(body)
  }

  let attempt = 0
  for (;;) {
    let res: Response
    try {
      res = await fetch(`${API_BASE}${path}`, {
        method,
        headers,
        body: payload,
        credentials: 'include',
        signal,
      })
    } catch (err) {
      if (signal?.aborted) throw err
      if (attempt < retry) {
        attempt += 1
        await sleep(300 * 2 ** (attempt - 1))
        continue
      }
      throw new ApiError(0, { code: 'NETWORK', message: CODE_TEXT.NETWORK })
    }

    // 401 → 静默续期后重试一次；只有服务端判定刷新令牌无效才算登录态失效
    let sessionDead = false
    if (res.status === 401 && !NO_REFRESH.has(path.split('?')[0])) {
      if (_retried) {
        // 刚续过期还是 401：会话确实没了
        sessionDead = true
      } else {
        const r = await tryRefresh()
        if (r === 'ok') return request<T>(path, { ...opts, _retried: true })
        sessionDead = r === 'invalid'
      }
    }

    const data = await parse(res)
    if (res.ok) return data as T

    // 5xx 与服务端瞬时错误自动重试；4xx 直接抛给调用方
    if (res.status >= 500 && attempt < retry) {
      attempt += 1
      await sleep(400 * 2 ** (attempt - 1))
      continue
    }

    const shaped = (data ?? {}) as { error?: { code?: string; message?: string; request_id?: string } }
    const err = shaped.error
    const code = err?.code ?? (res.status === 401 ? 'UNAUTHORIZED' : 'INTERNAL')

    // 登录态失效 / 账号被停用：广播出去，路由守卫据此送回登录页
    if (sessionDead || code === 'ACCOUNT_DISABLED') notifyUnauthorized(code as UnauthorizedReason)

    throw new ApiError(res.status, {
      code,
      message: err?.message ?? CODE_TEXT[code] ?? CODE_TEXT[res.status === 401 ? 'UNAUTHORIZED' : 'INTERNAL'],
      requestId: err?.request_id,
      details: (data as { details?: unknown })?.details,
    })
  }
}

export const api = {
  get: <T>(p: string, o?: RequestOptions) => request<T>(p, { ...o, method: 'GET' }),
  post: <T>(p: string, body?: unknown, o?: RequestOptions) => request<T>(p, { ...o, method: 'POST', body }),
  put: <T>(p: string, body?: unknown, o?: RequestOptions) => request<T>(p, { ...o, method: 'PUT', body }),
  patch: <T>(p: string, body?: unknown, o?: RequestOptions) => request<T>(p, { ...o, method: 'PATCH', body }),
  del: <T>(p: string, o?: RequestOptions) => request<T>(p, { ...o, method: 'DELETE' }),
  upload: <T>(p: string, form: FormData, o?: RequestOptions) =>
    request<T>(p, { ...o, method: 'POST', form }),
}
