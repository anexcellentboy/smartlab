/**
 * 内置品牌：全站名称固定，不支持页面自定义。
 *
 * 图标使用 public/favicon.svg（index.html 已声明），各页面统一渲染内置线性图标，
 * 因此这里只保留展示用的文案常量。
 */
export const BRAND = {
  /** 全称：浏览器标签、登录页 */
  title: '智能实验教学系统',
  /** 简称：侧栏与顶栏 */
  short_name: '智能实验教学',
  /** 副标题：侧栏品牌区第二行 */
  tagline: 'LAN · AI 实验护航',
} as const
