/** 登录态：cookie 存令牌，这里只保存用户资料（角色、姓名），不落任何敏感凭证。 */
import { create } from 'zustand'
import { api, onUnauthorized } from '@/lib/api'
import type { User } from '@/lib/types'

type AuthState = {
  user: User | null
  loading: boolean
  error: string | null
  /** 被动下线（令牌过期 / 账号停用）：登录页据此提示「登录状态已失效」；主动登出为 false */
  sessionExpired: boolean
  bootstrap: () => Promise<void>
  login: (username: string, password: string) => Promise<User>
  /**
   * 退出登录。
   * - 默认吊销该账号全部刷新令牌（换设备也需重新登录）
   * - deviceOnly：只清本机登录态，供实验室专用端这类公用设备换人时使用
   */
  logout: (opts?: { deviceOnly?: boolean }) => Promise<void>
  setUser: (u: User | null) => void
}

export const useAuth = create<AuthState>((set) => ({
  user: null,
  loading: true,
  error: null,
  sessionExpired: false,

  bootstrap: async () => {
    set({ loading: true })
    try {
      const { user } = await api.get<{ user: User }>('/api/auth/me', { retry: 0 })
      set({ user, loading: false, error: null, sessionExpired: false })
    } catch {
      set({ user: null, loading: false })
    }
  },

  login: async (username, password) => {
    const { user } = await api.post<{ user: User }>('/api/auth/login', { username, password }, { retry: 0 })
    set({ user, error: null, sessionExpired: false })
    return user
  },

  logout: async (opts) => {
    try {
      await api.post('/api/auth/logout', opts?.deviceOnly ? { scope: 'device' } : undefined, { retry: 0 })
    } finally {
      // 登出后保持「已判定」状态，避免守卫把用户当作还在加载
      set({ user: null, loading: false, sessionExpired: false })
    }
  },

  setUser: (user) => set({ user }),
}))

// 任意请求确认登录态失效（401 且续期失败 / 账号停用）→ 清空本地登录态，
// 路由守卫监听到 user 变为 null 后把用户送回登录页（并带上来源路径）
onUnauthorized((reason) => {
  const { user, sessionExpired } = useAuth.getState()
  // 首次访问本就没有登录态，别提示「已失效」；令牌过期/续期失败则一定是被动下线
  const hadSession = Boolean(user) || reason === 'TOKEN_EXPIRED' || reason === 'REFRESH_INVALID'
  useAuth.setState({ user: null, sessionExpired: hadSession || sessionExpired })
})
