// 菜单与“待批准 N”用：当前公司里“我能管谁”（F1 GET ORG/me/member-authority）。
import { useEffect, useState } from 'react'
import { FarmClient } from '../api/farm'
import { FARM_COMPANY_EVENT } from '../pondBoard/useFarmCompany'
import { PEOPLE_CHANGED_EVENT, peopleApi, type MemberAuthority } from './people.api'

/**
 * 菜单用：当前公司（地址栏 company_id，或只属一家公司时那一家）里“我能管谁”与待批准数。
 * null = 还不知道（没选公司、读不到）：菜单按原样显示，不隐藏。
 */
export function useMemberAuthority(enabled: boolean): MemberAuthority | null {
  const [state, setState] = useState<MemberAuthority | null>(null)
  useEffect(() => {
    if (!enabled) { setState(null); return }
    const client = new FarmClient()
    let alive = true, generation = 0, selected: string | null = null
    let sole: string | null | undefined
    async function company() {
      const requested = selected ?? new URLSearchParams(window.location.search).get('company_id')
      if (requested) return requested
      if (sole === undefined) {
        const page = await client.request<{ items: Array<{ organization_id: string }>; has_more: boolean }>('/me/companies?limit=2')
        sole = page.items.length === 1 && !page.has_more ? page.items[0].organization_id : null
      }
      return sole
    }
    async function refresh() {
      const mine = ++generation
      try {
        const org = await company()
        if (!alive || mine !== generation) return
        if (!org) { setState(null); return }
        const value = await peopleApi.authority(client, org)
        if (alive && mine === generation) setState(value)
      } catch {
        if (alive && mine === generation) setState(null)
      }
    }
    const onCompany = (event: Event) => { const id = (event as CustomEvent<unknown>).detail; selected = typeof id === 'string' && id ? id : null; void refresh() }
    const onChanged = () => { void refresh() }
    void refresh()
    window.addEventListener(FARM_COMPANY_EVENT, onCompany)
    window.addEventListener(PEOPLE_CHANGED_EVENT, onChanged)
    window.addEventListener('focus', onChanged)
    return () => { alive = false; window.removeEventListener(FARM_COMPANY_EVENT, onCompany); window.removeEventListener(PEOPLE_CHANGED_EVENT, onChanged); window.removeEventListener('focus', onChanged) }
  }, [enabled])
  return state
}
