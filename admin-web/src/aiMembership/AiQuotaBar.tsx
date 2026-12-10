// 顶栏正下方的 AI 额度细线（设计稿 docs/plans/AI_QUOTA_BAR_DESIGN_20261210.md）：
//   整宽 3px 灰底，彩色长度 = 本周已用百分比；<50 绿、≥50 黄、≥80 橙、≥90 红，用完整条红。不配文字。
//   点击区约 16px（透明，一半落在顶栏底部留白、一半落在正文上方留白），不挡顶栏按钮和页面内容。
//   点开说明：已用 x%、每周一 00:00 重置、会员状态和到期日（最后一天）；用完时说明 AI 已暂停。只显示百分比，不显示点数和金额。
//   只在公司身份、且接口给了百分比（有有效权益）时显示；拿不到数据时不显示、不报错。是否公司身份由顶栏判断后才挂载本组件。
//   取数：挂载、换公司、收到刷新事件、回到前台时取；打开期间每 60 秒取一次（后台 AI 也会耗额度）。都经 60 秒缓存，不会多打接口。
import { useEffect, useMemo, useState } from 'react'
import { FarmClient } from '../api/farm'
import { Button, Dialog } from '../design'
import { FARM_COMPANY_EVENT } from '../pondBoard/useFarmCompany'
import { aiMembershipApi, dateText, endDateText, statusText, type MembershipOverview } from './aiMembership.api'
import { AI_QUOTA_CHANGED_EVENT, AI_QUOTA_TTL_MS, clampPercent, quotaTone, readAiQuota } from './aiQuota'
import './aiQuota.css'

const urlCompany = () => new URLSearchParams(window.location.search).get('company_id') ?? ''
const hidden = () => typeof document !== 'undefined' && document.visibilityState === 'hidden'

/**
 * 当前公司：农事页面选定的公司（FARM_COMPANY_EVENT）> 地址栏 company_id > 账号只属一家公司时的这家（顶栏按功能权限算好传进来）。
 * 进公司失败（事件给空）或多家公司未选时为空：细线不显示。
 */
function useQuotaCompany(soleCompany: string): string {
  const [selected, setSelected] = useState<string | null>(null)
  const [fromUrl, setFromUrl] = useState(urlCompany)
  useEffect(() => {
    const switched = (event: Event) => { const id = (event as CustomEvent<unknown>).detail; setSelected(typeof id === 'string' ? id : null); setFromUrl(urlCompany()) }
    const sync = () => { setSelected(null); setFromUrl(urlCompany()) }
    window.addEventListener(FARM_COMPANY_EVENT, switched)
    window.addEventListener('popstate', sync)
    return () => { window.removeEventListener(FARM_COMPANY_EVENT, switched); window.removeEventListener('popstate', sync) }
  }, [])
  return selected === '' ? '' : (selected ?? fromUrl) || soleCompany
}

/** 去公司侧“AI 会员”页：与侧栏切页同样改地址栏，再让外壳按地址栏切页（有未保存的人员操作时外壳会拦下）。 */
function openAiMembership() {
  const params = new URLSearchParams(window.location.search)
  params.set('workspace', 'ai-membership')
  window.history.pushState(null, '', '/?' + params.toString() + window.location.hash)
  window.dispatchEvent(new PopStateEvent('popstate'))
}

export default function AiQuotaBar({ soleCompany = '' }: { soleCompany?: string }) {
  const client = useMemo(() => new FarmClient(), [])
  const org = useQuotaCompany(soleCompany)
  const [shown, setShown] = useState<{ org: string; value: MembershipOverview | null } | null>(null)
  const [open, setOpen] = useState(false)

  useEffect(() => {
    if (!org) return
    let alive = true
    const load = () => { if (!hidden()) void readAiQuota(org, id => aiMembershipApi.overview(client, id)).then(value => { if (alive) setShown({ org, value }) }) }
    const visible = () => load()
    load()
    const timer = window.setInterval(load, AI_QUOTA_TTL_MS)
    window.addEventListener(AI_QUOTA_CHANGED_EVENT, load)
    document.addEventListener('visibilitychange', visible)
    return () => { alive = false; window.clearInterval(timer); window.removeEventListener(AI_QUOTA_CHANGED_EVENT, load); document.removeEventListener('visibilitychange', visible) }
  }, [client, org])

  // 换公司后、新公司的结果回来前不显示上一家的线
  const value = shown && shown.org === org ? shown.value : null
  const percent = value && !value.unavailable ? clampPercent(value.percent) : null
  if (!org || percent === null || !value) return null
  const tone = quotaTone(percent)
  const exhausted = percent >= 100
  const label = `本周 AI 额度已用 ${percent}%，点击查看说明`
  return <>
    <button type="button" className="ai-quota-bar" data-tone={tone} aria-label={label} title={`本周 AI 额度已用 ${percent}%`} aria-haspopup="dialog" onClick={() => setOpen(true)}>
      <span className="ai-quota-bar__track" aria-hidden="true"><span className="ai-quota-bar__fill" style={{ width: exhausted ? '100%' : `${percent}%` }} /></span>
    </button>
    <Dialog open={open} onClose={() => setOpen(false)} title="本周 AI 额度" closeLabel="关闭说明"
      footer={<><Button onClick={() => setOpen(false)}>关闭</Button><Button variant="primary" onClick={() => { setOpen(false); openAiMembership() }}>查看额度</Button></>}>
      <div className="ai-quota-detail">
        <p className="ai-quota-detail__used">本周已用 <strong>{percent}%</strong></p>
        <div className="ai-quota-detail__bar" data-tone={tone} aria-hidden="true"><span style={{ width: exhausted ? '100%' : `${percent}%` }} /></div>
        <p>每周一 00:00 重置{value.resets_at ? `（下次 ${dateText(value.resets_at)}）` : ''}</p>
        {value.status && <p>会员状态：{statusText[value.status] ?? value.status}</p>}
        {value.expires_at && <p>有效期至 {endDateText(value.expires_at)}</p>}
        {exhausted && <p className="ai-quota-detail__paused" role="note">本周 AI 已暂停，下周一自动恢复，也可以加量</p>}
      </div>
    </Dialog>
  </>
}
