// 侧栏“预警列表”红点：当前公司“进行中（无人认领）”的预警数。
// 公司 = 地址栏 company_id（农事页面选公司时会写入），没有时若账号只属于一家公司就用它；多家且未选时不显示。
// 每 60 秒读一次；标签页隐藏时暂停，回到前台立即刷新；预警页认领/处理后（ALERTS_CHANGED_EVENT）也立即刷新。
import { useEffect, useMemo, useState } from 'react'
import { FarmClient } from '../api/farm'
import type { FarmOrganization, FarmPage } from '../farmTypes'
import { ALERTS_CHANGED_EVENT, alertsApi, errorCode } from './api'

export const BADGE_POLL_MS = 60_000
/** 第一次读取稍晚一点，不和页面首屏数据抢请求。 */
export const BADGE_FIRST_MS = 1_500

const hidden = () => typeof document !== 'undefined' && document.visibilityState === 'hidden'

export function useAlertBadge(enabled: boolean, local = false): number | null {
  const client = useMemo(() => (enabled ? new FarmClient(local) : null), [enabled, local])
  const [count, setCount] = useState<number | null>(null)

  useEffect(() => {
    if (!client) { setCount(null); return }
    let alive = true, timer = 0, busy = false, soleCompany: string | null | undefined
    let stopped = false

    async function company(): Promise<string | null> {
      const requested = new URLSearchParams(window.location.search).get('company_id')
      if (requested) return requested
      if (soleCompany === undefined) {
        const page = await client!.request<FarmPage<FarmOrganization>>('/me/companies?limit=2')
        soleCompany = page.items.length === 1 && !page.has_more ? page.items[0].organization_id : null
      }
      return soleCompany
    }
    async function refresh() {
      if (!alive || busy || stopped || hidden()) return
      busy = true
      try {
        const org = await company()
        if (!alive) return
        if (!org) { setCount(null); return }
        const page = await alertsApi.list(client!, org, { status: 'active', limit: 1 })
        if (alive) setCount(typeof page?.counts?.active === 'number' ? page.counts.active : null)
      } catch (reason) {
        if (!alive) return
        // 没有权限或会话失效：不再轮询，也不显示红点；其他错误保留上一次的数字，下一轮再试。
        const code = errorCode(reason)
        if (/FORBIDDEN|AUTH|HTTP_40[13]/.test(code)) { stopped = true; setCount(null) }
      } finally { busy = false }
    }
    function schedule(delay: number) {
      window.clearTimeout(timer)
      timer = window.setTimeout(() => { void refresh().finally(() => { if (alive) schedule(BADGE_POLL_MS) }) }, delay)
    }
    const now = () => { if (!hidden()) schedule(0) }
    schedule(BADGE_FIRST_MS)
    document.addEventListener('visibilitychange', now)
    window.addEventListener(ALERTS_CHANGED_EVENT, now)
    return () => {
      alive = false
      window.clearTimeout(timer)
      document.removeEventListener('visibilitychange', now)
      window.removeEventListener(ALERTS_CHANGED_EVENT, now)
    }
  }, [client])

  return count
}
