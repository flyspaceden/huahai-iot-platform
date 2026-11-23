// 加探头引导的进度：记在本机 localStorage（关掉标签页再打开也能接着做），按账号 + 公司分开；
// 完成时、退出登录、换账号登录时清掉。读写都包在 try/catch 里：存储不可用只是不能续做，不影响本次。
// 单独成文件：App 登出/换账号时清理不必把引导页本身打进主包。
const PREFIX = 'hh-add-probe-guide:v2:'
const keyOf = (userId: string, organizationId: string) => `${PREFIX}${encodeURIComponent(userId)}:${encodeURIComponent(organizationId)}`
const MAX_AGE = 7 * 86400000
/** 地址栏里只给加探头引导用的参数（带进来的盒子、看原因的探头等）；离开引导或从菜单重新进入时去掉。 */
export const GUIDE_QUERY_KEYS = ['gateway_id', 'initial', 'install', 'check', 'sensor_id', 'sensor_bus', 'sensor_address'] as const

export interface ProbeProgress<T> { value: T; organizationId: string; at: number }

function keys(): string[] {
  try {
    const out: string[] = []
    for (let i = 0; i < window.localStorage.length; i += 1) { const key = window.localStorage.key(i); if (key?.startsWith(PREFIX)) out.push(key) }
    return out
  } catch { return [] }
}

/** 这个账号在这家公司上次没做完的进度（不跨公司接续）。过期（7 天）的不算；不知道公司时不接续。 */
export function readProbeProgress<T>(userId: string, organizationId?: string | null): ProbeProgress<T> | null {
  if (!organizationId) return null
  const own = `${PREFIX}${encodeURIComponent(userId)}:`
  let best: ProbeProgress<T> | null = null
  for (const key of keys()) {
    if (!key.startsWith(own)) continue
    const org = decodeURIComponent(key.slice(own.length))
    if (organizationId && org !== organizationId) continue
    try {
      const parsed = JSON.parse(window.localStorage.getItem(key) ?? 'null') as { value?: T; at?: number } | null
      if (!parsed || parsed.value == null || !Number.isFinite(parsed.at) || Date.now() - Number(parsed.at) > MAX_AGE) continue
      if (!best || Number(parsed.at) > best.at) best = { value: parsed.value, organizationId: org, at: Number(parsed.at) }
    } catch { /* 坏记录当作没有 */ }
  }
  return best
}

/** 写进度（同一账号只留一条）；value 为 null 时清掉这个账号的进度。 */
export function writeProbeProgress<T>(userId: string, organizationId: string | null, value: T | null) {
  const own = `${PREFIX}${encodeURIComponent(userId)}:`
  try {
    for (const key of keys()) if (key.startsWith(own)) window.localStorage.removeItem(key)
    if (value != null && organizationId) window.localStorage.setItem(keyOf(userId, organizationId), JSON.stringify({ value, at: Date.now() }))
  } catch { /* 记不住进度只是不能续做 */ }
}

/** 退出登录时清掉全部；换账号登录时传入新账号，只留新账号自己的。 */
export function clearProbeProgress(keepUserId?: string | null) {
  const own = keepUserId ? `${PREFIX}${encodeURIComponent(keepUserId)}:` : null
  try { for (const key of keys()) if (!own || !key.startsWith(own)) window.localStorage.removeItem(key) } catch { /* 忽略 */ }
}
