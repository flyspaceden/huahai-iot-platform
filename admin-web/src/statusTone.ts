import type { Tone } from './design'

/**
 * 状态文字 → 设计底子色调，与旧 App `Status` 组件的判断逐条一致：
 * 旧 danger → crit、warn → warn、good → ok、muted → neutral。传入已转成中文的状态文字（uiText 之后）。
 */
export function statusTone(label: string): Tone {
  if (label === '高' || label.includes('拒绝') || label.includes('离线') || label.includes('隔离') || label.includes('故障')) return 'crit'
  if (label === '中' || label.includes('测试') || label.includes('待') || label === '数据较早' || label.includes('关注') || label.includes('维护')) return 'warn'
  // “未启用 / 未通过 / 不在线”等否定状态不能因为含“启用 / 通过 / 在线”而显示成绿色（2026-11-25 用户反馈“已启用”“未启用”都是绿色）
  if (/[未不非]/.test(label)) return 'neutral'
  if (label.includes('正常') || label.includes('在线') || label.includes('批准') || label.includes('启用') || label.includes('缓解') || label.includes('通过')) return 'ok'
  return 'neutral'
}
