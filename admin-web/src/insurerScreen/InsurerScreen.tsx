// 保险大屏 /screens/insurer：保险公司的人用电脑看被授权的塘；平台超级管理员带 ?as_insurer= 预览某家保险公司看到的样子。
// 顶栏（保险公司名称、基地切换、预览提示、退出）+ 左栏（承保概况、塘清单）+ 中栏（承保范围示意）+ 右栏（选中塘、基地预警）。
// 每 60 秒重新取一次首页和当前塘的数据；页面不可见时暂停。只读，没有任何填写、处理入口；不显示阈值；预警不显示处理人姓名，地块种植记录显示记录人。
import { useEffect, useMemo, useState } from 'react'
import type { AuthenticatedUser } from '../types'
import InsurerPondPanel, { typeText, when } from './InsurerPondPanel'
import InsurerScope, { statusText } from './InsurerScope'
import { insurerScreenApi, isGone, type Alert, type GeometryItem, type Home } from './insurerScreen.api'
import { alertStateText, insurerAlertName, bases, overview } from './model'
import './insurerScreen.css'

const REFRESH_MS = 60_000
const EMPTY = '暂时没有可以查看的塘或地块。授权生效后会出现在这里。'
const GONE = '已不能查看，请联系平台'

/** 每 60 秒加一；页面不可见时不加，重新可见时马上加一次。 */
function useTick() {
  const [tick, setTick] = useState(0)
  useEffect(() => {
    const bump = () => { if (document.visibilityState !== 'hidden') setTick(value => value + 1) }
    const timer = window.setInterval(bump, REFRESH_MS)
    const visible = () => { if (document.visibilityState === 'visible') setTick(value => value + 1) }
    document.addEventListener('visibilitychange', visible)
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', visible) }
  }, [])
  return tick
}

function Shell({ children }: { children: React.ReactNode }) {
  return <main className="isc appearance-dark">{children}</main>
}

export default function InsurerScreen({ user, onLogout }: { user: AuthenticatedUser; onLogout: () => Promise<void> }) {
  const access = user.functionAccess
  const insurerAccount = access?.surface_mode === 'INSURER_SCREEN'
  if (insurerAccount && !access?.insurer) return <Shell>
    <div className="isc-gone" role="alert"><p>{GONE}</p><button type="button" className="isc-btn" onClick={() => { void onLogout() }}>退出</button></div>
  </Shell>
  const asInsurer = insurerAccount ? null : new URLSearchParams(window.location.search).get('as_insurer') || null
  return <InsurerScreenContent asInsurer={asInsurer} fallbackName={access?.insurer?.name ?? ''} onLogout={onLogout} />
}

function InsurerScreenContent({ asInsurer, fallbackName, onLogout }: { asInsurer: string | null; fallbackName: string; onLogout: () => Promise<void> }) {
  const api = useMemo(() => insurerScreenApi(asInsurer), [asInsurer])
  const tick = useTick()
  const [retry, setRetry] = useState(0)
  const [home, setHome] = useState<Home | null>(null)
  const [homeError, setHomeError] = useState(false)
  // 首页 404 = 整体已不能查看：清空所有内容，不再显示停用前的数据
  const [gone, setGone] = useState(false)
  const [readAt, setReadAt] = useState('')
  useEffect(() => {
    let alive = true
    api.home().then(next => { if (!alive) return; setHome(next); setHomeError(false); setGone(false); setReadAt(new Date().toISOString()) })
      .catch(reason => { if (!alive) return; setHomeError(true); if (isGone(reason)) { setGone(true); setHome(null); setAlerts(null); setReadAt('') } })
    return () => { alive = false }
  }, [api, tick, retry])

  const list = useMemo(() => home ? bases(home) : [], [home])
  const [baseKey, setBaseKey] = useState('')
  const base = list.find(item => item.key === baseKey) ?? list[0] ?? null
  const [unitId, setUnitId] = useState('')
  const unit = base?.units.find(item => item.unit_id === unitId) ?? base?.units[0] ?? null

  // 地理范围：换基地时读一次；读不到就全部画方块
  const [geometries, setGeometries] = useState<{ stationId: string; items: GeometryItem[] } | null>(null)
  const stationId = base?.stationId ?? ''
  useEffect(() => {
    if (!stationId) return
    let alive = true
    api.geometries(stationId).then(result => { if (alive) setGeometries({ stationId, items: result.items }) })
      .catch(() => { if (alive) setGeometries({ stationId, items: [] }) })
    return () => { alive = false }
  }, [api, stationId])

  // 基地预警栏：这个基地至少有一个塘口或地块开了“预警”才读（天气预警的 unit_id 也是本基地开了“预警”的单元）
  const alertUnits = useMemo(() => new Set((base?.units ?? []).filter(item => item.categories.includes('ALERTS')).map(item => item.unit_id)), [base])
  const wantsAlerts = alertUnits.size > 0
  const [alerts, setAlerts] = useState<{ items: Alert[]; more: boolean } | null>(null)
  const [alertsError, setAlertsError] = useState(false)
  useEffect(() => {
    if (!wantsAlerts) return
    let alive = true
    api.openAlerts().then(result => { if (alive) { setAlerts(result); setAlertsError(false) } }).catch(reason => { if (!alive) return; setAlertsError(true); if (isGone(reason)) setAlerts(null) })
    return () => { alive = false }
  }, [api, wantsAlerts, tick])
  const baseAlerts = alerts ? alerts.items.filter(alert => alertUnits.has(alert.unit_id)) : null

  const name = home?.insurer.name || fallbackName
  const top = <header className="isc-top">
    <div className="isc-top__title"><b>{name ? `${name} · 承保监测` : '承保监测'}</b>{readAt && <small>只读 · {when(readAt)} 更新</small>}</div>
    {asInsurer && <p className="isc-preview" role="status">预览：按 {name || '这家保险公司'} 的授权显示</p>}
    {list.length > 1 && <div className="isc-bases" role="group" aria-label="切换基地">{list.map(item => <button key={item.key} type="button" aria-pressed={item.key === base?.key} onClick={() => { setBaseKey(item.key); setUnitId('') }}>{item.label}</button>)}</div>}
    {asInsurer
      ? <button type="button" className="isc-btn" onClick={() => window.close()}>关闭预览</button>
      : <button type="button" className="isc-btn" onClick={() => { void onLogout() }}>退出</button>}
  </header>

  // 已不能查看：和“不是保险在用人员”同一个样子，只留提示和一个按钮
  if (gone) return <Shell><div className="isc-gone" role="alert"><p>{GONE}</p>{asInsurer
    ? <button type="button" className="isc-btn" onClick={() => window.close()}>关闭预览</button>
    : <button type="button" className="isc-btn" onClick={() => { void onLogout() }}>退出</button>}</div></Shell>
  if (!home) return <Shell>{top}<div className="isc-empty" role={homeError ? 'alert' : 'status'}>{homeError
    ? <>{asInsurer ? '这家保险公司暂时无法预览，' : '暂时读取不到，'}60 秒后自动重试。<button type="button" className="isc-btn" onClick={() => setRetry(value => value + 1)}>重新读取</button></>
    : '正在读取…'}</div></Shell>
  if (!base || !unit) return <Shell>{top}<div className="isc-empty" role="status">{EMPTY}</div></Shell>

  const numbers = overview(base)
  const shownGeometries = geometries?.stationId === base.stationId ? geometries.items : null
  return <Shell>
    {top}
    {homeError && <p className="isc-muted isc-stale" role="status">最新数据暂时读取不到，正在显示上一次的内容。</p>}
    <div className="isc-grid">
      <div className="isc-col">
        <section className="isc-panel" aria-label="承保概况">
          <h3>承保概况</h3>
          <div className="isc-nums">
            <div><b>{numbers.units}</b><small>塘 / 地块</small></div>
            <div><b>{numbers.online ?? '–'}</b><small>设备在线</small></div>
            <div><b className={numbers.alerting ? 'st-bad' : ''}>{numbers.alerting ?? '–'}</b><small>预警中</small></div>
          </div>
        </section>
        <section className="isc-panel" aria-label="塘和地块">
          <h3>塘和地块</h3>
          <div className="isc-units">{base.units.map(item => <button key={item.unit_id} type="button" aria-pressed={item.unit_id === unit.unit_id} onClick={() => setUnitId(item.unit_id)}>
            <span>{item.name}<small className="isc-muted"> {typeText(item.unit_type)}</small></span>
            <span className={item.status === 'ALERTING' ? 'st-bad' : item.status === 'OFFLINE' ? 'st-off' : 'st-ok'}>{statusText(item)}</span>
          </button>)}</div>
        </section>
      </div>
      <section className="isc-panel isc-center" aria-label="承保范围">
        <h3>{base.stationName} · 承保范围</h3>
        <InsurerScope units={base.units} geometries={shownGeometries} selected={unit.unit_id} insurerName={name} onSelect={setUnitId} />
      </section>
      <div className="isc-col">
        <InsurerPondPanel key={base.key + ':' + unit.unit_id} api={api} unit={unit} tick={tick} alerts={baseAlerts ? baseAlerts.filter(alert => alert.unit_id === unit.unit_id || Boolean(alert.place)) : null} />
        {wantsAlerts && <section className="isc-panel" aria-label="预警">
          <h3>预警</h3>
          {!baseAlerts ? <p className="isc-muted" role="status">{alertsError ? '暂时读取不到，稍后自动重试。' : '正在读取…'}</p>
            : !baseAlerts.length ? <p className="isc-muted">当前没有预警。</p>
            : <ul className="isc-list">{baseAlerts.map(alert => <li key={alert.alert_id}>
              <button type="button" className="isc-alert" onClick={() => setUnitId(alert.unit_id)}>
                <b>{insurerAlertName(alert)}</b>
                <small>{alertStateText(alert)} · {when(alert.opened_at)}</small>
              </button>
            </li>)}</ul>}
          {alerts?.more && <small className="isc-muted">只显示最近的 50 条。</small>}
        </section>}
      </div>
    </div>
  </Shell>
}
