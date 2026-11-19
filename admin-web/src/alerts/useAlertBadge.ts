// 侧栏“预警列表”红点：当前公司“进行中（无人认领）”的预警数。
// 公司 = 农事页面当前选中的公司（选公司时派发 FARM_COMPANY_EVENT，同时写入地址栏 company_id）；
// 没有选过时，若账号只属于一家公司就用它；多家且未选时不显示。
// 每 60 秒读一次；标签页隐藏时暂停，回到前台立即刷新；预警页认领/处理后（ALERTS_CHANGED_EVENT）、切换公司后立即刷新。
// 某家公司返回 401/403：这家公司不再轮询（不显示红点），换到别的公司时重新开始。
import { useEffect, useMemo, useState } from 'react'
import { FarmClient } from '../api/farm'
import type { FarmOrganization, FarmPage } from '../farmTypes'
import { FARM_COMPANY_EVENT } from '../pondBoard/useFarmCompany'
import { ALERTS_CHANGED_EVENT, alertsApi, isDenied } from './api'
import { rememberCompanyNames } from '../companyContext'

export const BADGE_POLL_MS = 60_000
/** 第一次读取稍晚一点，不和页面首屏数据抢请求。 */
export const BADGE_FIRST_MS = 1_500

const hidden = () => typeof document !== 'undefined' && document.visibilityState === 'hidden'

export function useAlertBadge(enabled: boolean, local = false): number | null {
  const client = useMemo(() => (enabled ? new FarmClient(local) : null), [enabled, local])
  const [count, setCount] = useState<number | null>(null)

  useEffect(() => {
    if (!client) { setCount(null); return }
    let alive = true, timer = 0, busy = false, again = false, generation = 0
    let soleCompany: string | null | undefined
    let selected: string | null = null      // 最近一次 FARM_COMPANY_EVENT 选中的公司
    let denied: string | null = null        // 返回 401/403 的公司：不再轮询它

    async function company(): Promise<string | null> {
      const requested = selected ?? new URLSearchParams(window.location.search).get('company_id')
      if (requested) return requested
      if (soleCompany === undefined) {
        const page = await client!.request<FarmPage<FarmOrganization>>('/me/companies?limit=2')
        if (Array.isArray(page?.items)) rememberCompanyNames(page.items) // 只属一家公司时顶栏据此显示公司名
        soleCompany = page.items.length === 1 && !page.has_more ? page.items[0].organization_id : null
      }
      return soleCompany
    }
    async function refresh() {
      if (!alive || hidden()) return
      if (busy) { again = true; return }   // 正在读：读完马上再读一次，不丢掉这次刷新请求
      busy = true
      const mine = ++generation
      let org: string | null = null
      try {
        org = await company()
        if (!alive || mine !== generation) return
        if (!org || org === denied) { setCount(null); return }
        const page = await alertsApi.list(client!, org, { status: 'active', limit: 1 })
        if (alive && mine === generation) setCount(typeof page?.counts?.active === 'number' ? page.counts.active : null)
      } catch (reason) {
        if (!alive || mine !== generation) return
        // 没有权限或会话失效：这家公司不再读，红点不显示；其他错误保留上一次的数字，下一轮再试。
        if (isDenied(reason)) { denied = org; setCount(null) }
      } finally {
        busy = false
        if (again && alive) { again = false; void refresh() }
      }
    }
    function schedule(delay: number) {
      window.clearTimeout(timer)
      timer = window.setTimeout(() => { void refresh().finally(() => { if (alive) schedule(BADGE_POLL_MS) }) }, delay)
    }
    const now = () => { if (!hidden()) schedule(0) }
    const switched = (event: Event) => {
      const id = (event as CustomEvent<string>).detail
      selected = typeof id === 'string' && id ? id : null
      generation += 1          // 旧公司还没回来的结果作废
      setCount(null)
      if (selected !== denied) denied = null
      now()
    }
    schedule(BADGE_FIRST_MS)
    document.addEventListener('visibilitychange', now)
    window.addEventListener(ALERTS_CHANGED_EVENT, now)
    window.addEventListener(FARM_COMPANY_EVENT, switched)
    return () => {
      alive = false
      window.clearTimeout(timer)
      document.removeEventListener('visibilitychange', now)
      window.removeEventListener(ALERTS_CHANGED_EVENT, now)
      window.removeEventListener(FARM_COMPANY_EVENT, switched)
    }
  }, [client])

  return count
}
