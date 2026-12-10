// 顶栏 AI 额度细线的数据（设计稿 docs/plans/AI_QUOTA_BAR_DESIGN_20261210.md）：
//   同一家公司 60 秒内共用一次“AI 会员总览”请求（含进行中的请求）；换公司重新取；
//   用完一次 AI 功能、离开 AI 会员页时调用 refreshAiQuota()，作废缓存并通知细线重新取。
// 这个模块很轻（不引用接口代码），各页面打刷新点时不会把 AI 会员页的代码带进来。

/** 缓存时长：60 秒内各处共用同一次请求。 */
export const AI_QUOTA_TTL_MS = 60_000
/** 刷新事件：细线收到后按当前公司重新取（缓存已作废）。 */
export const AI_QUOTA_CHANGED_EVENT = 'huahai-ai-quota-changed'

/** 细线颜色档：<50 绿、≥50 黄、≥80 橙、≥90 红（用完整条红）。分界点写死，不做成参数。 */
export type QuotaTone = 'ok' | 'caution' | 'warn' | 'crit'
export function quotaTone(percent: number): QuotaTone {
  if (percent >= 90) return 'crit'
  if (percent >= 80) return 'warn'
  if (percent >= 50) return 'caution'
  return 'ok'
}

/** 百分比收进 0～100 范围（不取整，后台给几位小数就显示几位）；不是数字时为 null。 */
export function clampPercent(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? Math.max(0, Math.min(100, value)) : null
}

interface Entry<T> { org: string; at: number; promise: Promise<T | null> }
let entry: Entry<unknown> | null = null

/**
 * 读某家公司的总览：同一家公司 60 秒内（从发出请求算起）返回同一次请求的结果；
 * 读失败按“没有数据”（null）处理，同样缓存 60 秒，不反复打接口、不报错。
 */
export function readAiQuota<T>(org: string, load: (org: string) => Promise<T>, now = Date.now()): Promise<T | null> {
  if (entry && entry.org === org && now - entry.at < AI_QUOTA_TTL_MS) return entry.promise as Promise<T | null>
  const promise = load(org).then(value => value ?? null, () => null)
  entry = { org, at: now, promise }
  return promise
}

/** 几处几乎同时要求刷新（例如两处同时轮询同一个识别任务）时合成一次通知。 */
export const AI_QUOTA_REFRESH_DEBOUNCE_MS = 300
let pending: ReturnType<typeof setTimeout> | undefined

/** 作废缓存，稍等片刻（合并连发）后通知细线重新取（AI 功能提交成功、离开 AI 会员页时调用）。 */
export function refreshAiQuota() {
  entry = null
  if (typeof window === 'undefined') return
  clearTimeout(pending)
  pending = setTimeout(() => {
    pending = undefined
    entry = null // 合并期间若有人按旧缓存取过，这里再作废一次，保证通知后取到的是新数据
    window.dispatchEvent(new Event(AI_QUOTA_CHANGED_EVENT))
  }, AI_QUOTA_REFRESH_DEBOUNCE_MS)
}

/** 登出 / 换账号时清掉（不通知）。 */
export function resetAiQuota() { entry = null; clearTimeout(pending); pending = undefined }
