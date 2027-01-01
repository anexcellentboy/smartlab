/** 系统运维页面的状态文案（放在独立文件：组件文件只导出组件，热更新才不失效）。 */

export const API_LABEL: Record<string, [string, 'ok' | 'warn' | 'danger' | 'info']> = {
  ready: ['已连接', 'ok'],
  unreachable: ['连不上', 'danger'],
  unconfigured: ['未配置', 'warn'],
  unknown: ['检测中', 'info'],
}
