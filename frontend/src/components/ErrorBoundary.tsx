/**
 * 渲染异常兜底：任何组件抛错都不该让用户只看到一片白。
 *
 * 之前没有错误边界，React 19 在渲染期抛错会卸载整棵树 —— 学生端正处在
 * 「加入实验 / 开摄像头 / 等判定」的流程里，白屏等于课上直接卡死，而且
 * 没有任何提示能告诉老师「是设备问题还是数据问题」。
 *
 * 这里做三件事：
 *   1. 保留错误信息与控制台堆栈（便于现场排查）；
 *   2. 给「重试」——重新挂载子树，多数瞬时错误（比如 brief 缺字段）能自愈；
 *   3. 给「返回首页」——彻底回到一个已知可用的页面。
 */
import { Component, type ErrorInfo, type ReactNode } from 'react'
import { Button } from '@/components/ui'

type Props = {
  children: ReactNode
  /** 出错区域的标题，例如「实验控制台」 */
  title?: string
  /** 嵌在页面中间时用紧凑样式，占满整屏时用默认样式 */
  compact?: boolean
  /** 点「重试」时额外做的事（例如重新拉取 brief） */
  onReset?: () => void
}

type State = { error: Error | null }

export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null }

  static getDerivedStateFromError(error: Error): State {
    return { error }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    // 生产环境没有 sourcemap 也能靠这条日志定位到组件栈
    console.error('[ui] 渲染异常', error, info.componentStack)
  }

  private reset = () => {
    this.setState({ error: null })
    this.props.onReset?.()
  }

  render() {
    const { error } = this.state
    if (!error) return this.props.children

    const { title = '页面出错了', compact = false } = this.props
    return (
      <div className={compact ? '' : 'grid min-h-[60vh] place-items-center p-6'}>
        <div className={`card w-full ${compact ? '' : 'max-w-lg'} p-5`}>
          <div className="flex items-start gap-3">
            <span className="grid size-9 shrink-0 place-items-center rounded-full bg-danger-500/12 text-danger-500">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" className="size-5" aria-hidden>
                <path d="M12 8.5v5M12 17h.01" strokeLinecap="round" />
                <path
                  d="M10.3 3.9 2.6 17.2A2 2 0 0 0 4.3 20.2h15.4a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"
                  strokeLinejoin="round"
                />
              </svg>
            </span>
            <div className="min-w-0 flex-1">
              <h2 className="text-[0.9375rem] font-semibold text-slate-900">{title}</h2>
              <p className="mt-1 text-[0.8125rem] leading-relaxed text-slate-500">
                页面渲染时遇到了意外错误。可以先点「重试」；如果反复出现，请把下面的提示告诉管理员。
              </p>
              <p className="mt-2 max-h-24 overflow-y-auto rounded-sm bg-ink-700 px-2.5 py-1.5 font-mono text-[0.6875rem] break-words text-slate-600">
                {error.message || String(error)}
              </p>
              <div className="mt-3 flex flex-wrap gap-2">
                <Button size="sm" onClick={this.reset}>
                  重试
                </Button>
                <Button variant="ghost" size="sm" onClick={() => window.location.reload()}>
                  重新加载页面
                </Button>
                <Button variant="ghost" size="sm" onClick={() => window.location.assign('/')}>
                  回到首页
                </Button>
              </div>
            </div>
          </div>
        </div>
      </div>
    )
  }
}
