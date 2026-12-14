// 顶栏正下方的 AI 额度细线（设计稿 docs/plans/AI_QUOTA_BAR_DESIGN_20261210.md）：
//   整宽 3px 灰底，彩色长度 = 本周已用百分比；<50 绿、≥50 黄、≥80 橙、≥90 红，用完整条红。不配文字。
//   点击区 12px 透明：上 8px 在顶栏下内边距里，只往下伸出 4px，不挡顶栏按钮，页面滚动后最多盖住正文 4px。
//   点开说明：哪家公司、已用 x%、每周一 00:00 重置、会员状态和到期日（最后一天）；用完时说明 AI 已暂停。只显示百分比，不显示点数和金额。
//   公司 = 顶栏显示的那家（顶栏用 companyContext.topbarCompany 算出编号传进来），所以细线和顶栏公司名永远一致。
//   只在公司身份、且接口给了百分比（有有效权益）时显示；拿不到数据时不显示、不报错。是否公司身份由顶栏判断后才挂载本组件。
//   取数：挂载、换公司、收到刷新事件、回到前台时取；之后每次取完 60 秒再取一次（后台 AI 也会耗额度）。都经 60 秒缓存。
import { useEffect, useMemo, useRef, useState } from 'react'
import { FarmClient } from '../api/farm'
import { adminPageHref } from '../AdminSidebar'
import { Button, Dialog } from '../design'
import { aiMembershipApi, dateText, endDateText, statusText, type MembershipOverview } from './aiMembership.api'
import { AI_QUOTA_CHANGED_EVENT, AI_QUOTA_TTL_MS, clampPercent, quotaTone, readAiQuota } from './aiQuota'
import './aiQuota.css'

const hidden = () => typeof document !== 'undefined' && document.visibilityState === 'hidden'

/** 没有外壳切页函数时（独立接入页）：整页跳到 AI 会员页，带上当前公司。 */
function openByLocation(companyId: string) {
  const href = new URL(adminPageHref('ai-membership'), window.location.origin)
  href.searchParams.set('company_id', companyId)
  window.location.assign(href.pathname + href.search)
}

export default function AiQuotaBar({ companyId, companyName, onOpen }: { companyId: string; companyName: string; onOpen?: (companyId: string) => void }) {
  const client = useMemo(() => new FarmClient(), [])
  const [shown, setShown] = useState<{ org: string; value: MembershipOverview | null } | null>(null)
  const [open, setOpen] = useState(false)
  const latest = useRef(0)

  useEffect(() => {
    if (!companyId) return
    let alive = true, timer = 0
    const load = () => {
      window.clearTimeout(timer)
      // 每次取完都从现在起再等 60 秒（不会因为中途刷新过而拖到 120 秒）；隐藏时不取，回到前台再取
      timer = window.setTimeout(load, AI_QUOTA_TTL_MS)
      if (hidden()) return
      // 先后保护：较早发出的请求晚回来时不覆盖较新的结果
      const ticket = ++latest.current
      void readAiQuota(companyId, id => aiMembershipApi.overview(client, id)).then(value => {
        if (alive && ticket === latest.current) setShown({ org: companyId, value })
      })
    }
    const visible = () => { if (!hidden()) load() }
    load()
    window.addEventListener(AI_QUOTA_CHANGED_EVENT, load)
    document.addEventListener('visibilitychange', visible)
    return () => { alive = false; window.clearTimeout(timer); window.removeEventListener(AI_QUOTA_CHANGED_EVENT, load); document.removeEventListener('visibilitychange', visible) }
  }, [client, companyId])

  // 换公司后、新公司的结果回来前不显示上一家的线
  const value = shown && shown.org === companyId ? shown.value : null
  const percent = value && !value.unavailable ? clampPercent(value.percent) : null
  if (!companyId || percent === null || !value) return null
  const tone = quotaTone(percent)
  const exhausted = percent >= 100
  const width = exhausted ? '100%' : `${percent}%`
  return <>
    <button type="button" className="ai-quota-bar" data-tone={tone} aria-label={`本周 AI 额度已用 ${percent}%，点击查看说明`} title={`本周 AI 额度已用 ${percent}%`} aria-haspopup="dialog" onClick={() => setOpen(true)}>
      <span className="ai-quota-bar__track" aria-hidden="true"><span className="ai-quota-bar__fill" style={{ width }} /></span>
    </button>
    <Dialog open={open} onClose={() => setOpen(false)} title="本周 AI 额度" closeLabel="关闭说明"
      footer={<><Button onClick={() => setOpen(false)}>关闭</Button><Button variant="primary" onClick={() => { setOpen(false); if (onOpen) onOpen(companyId); else openByLocation(companyId) }}>查看额度</Button></>}>
      <div className="ai-quota-detail">
        {companyName && <p className="ai-quota-detail__company">公司：{companyName}</p>}
        <p className="ai-quota-detail__used">本周已用 <strong>{percent}%</strong></p>
        <div className="ai-quota-detail__bar" data-tone={tone} aria-hidden="true"><span style={{ width }} /></div>
        <p>每周一 00:00 重置{value.resets_at ? `（下次 ${dateText(value.resets_at)}）` : ''}</p>
        {value.status && <p>会员状态：{statusText[value.status] ?? value.status}</p>}
        {value.expires_at && <p>有效期至 {endDateText(value.expires_at)}</p>}
        {exhausted && <p className="ai-quota-detail__paused" role="note">本周 AI 已暂停，下周一自动恢复，也可以加量。</p>}
      </div>
    </Dialog>
  </>
}
