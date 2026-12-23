// 农事接口的长列表“按页码取”：把搜索、筛选、排序、第几页拼成参数，给 useServerList 的 load 用。
// 请求里带 offset，接口就回这一页和总数；老页面和旧版小程序不带 offset，照旧按游标读。
import type { FarmClient } from './api/farm'
import { chinaDay, timeRange, type ServerPage, type ServerQuery } from './design'

/** 时间条件（今天 / 近 7 天 / 自选）→ 接口要的起止日期，两头都算在内。 */
export function dayParams(value: string, now = Date.now()): { date_from?: string; date_to?: string } {
  const { from, to } = timeRange(value, now)
  return { ...(from != null ? { date_from: chinaDay(from) } : {}), ...(to != null ? { date_to: chinaDay(to - 1) } : {}) }
}

/**
 * path 是带公司的完整路径，可以自带固定参数（例如只看某口塘）。
 * filters 的键就是接口的参数名；时间筛选的键固定写 `time`，换成 date_from / date_to。
 */
export function farmPage<T = Record<string, unknown>>(client: FarmClient, path: string) {
  const [route, fixed = ''] = path.split('?')
  return ({ q, filters, sort, limit, offset, signal }: ServerQuery) => {
    const { time = '', ...rest } = filters
    const query = new URLSearchParams(fixed)
    const set = (key: string, value?: string) => { if (value) query.set(key, value) }
    query.set('limit', String(limit))
    query.set('offset', String(offset))
    set('q', q)
    set('sort', sort ? `${sort.dir === 'desc' ? '-' : ''}${sort.key}` : '')
    Object.entries({ ...rest, ...dayParams(time) }).forEach(([key, value]) => set(key, value))
    return client.request<ServerPage<T>>(`${route}?${query}`, 'GET', undefined, signal)
  }
}
