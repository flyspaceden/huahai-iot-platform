import { uiError } from './uiError'
import { useEffect, useRef, useState } from 'react'
import { FarmClient, farmError } from './api/farm'
import { PondAlarmSound } from './pondAlarmSound'
import { alertLabel, pondAlertTime, type PondAlert, type PondAlertPage, type PondAlertHealth } from './pondAlertTypes'
import type { FarmResource } from './farmTypes'
import './pond-alerts.css'
import './risk-presentation.css'

const runtimeHealthName = (health: PondAlertHealth) => [
  health.evaluation_state === 'NOT_STARTED' && (health.started_rule_count ?? 0) > 0 ? '部分预警尚未启动' : healthNames[health.evaluation_state],
  (health.unknown_rule_count ?? 0) > 0 ? health.unknown_rule_count + '项预警依据不足' : '',
].filter(Boolean).join(' · ')
const str = (value: unknown) => typeof value === 'string' ? value : ''
const healthNames = { NOT_STARTED: '监测尚未启动', RUNNING: '后台监测运行中', STALE: '后台监测已中断' }
const knownCount = (value: unknown): value is number => typeof value === 'number' && Number.isInteger(value) && value >= 0
function valid(page: PondAlertPage) {
  return page && Array.isArray(page.items) && page.items.length <= 200 && typeof page.has_more === 'boolean' && page.health && Object.hasOwn(healthNames, page.health.evaluation_state) && [page.health.monitored_units, page.health.units_without_sensors, page.health.stale_units, page.health.rule_count].every(value => Number.isInteger(value) && value >= 0) && [page.health.started_rule_count,page.health.pending_rule_count,page.health.unknown_rule_count].every(value => value == null || knownCount(value)) && page.items.every(item => item && typeof item.alert_id === 'string' && typeof item.unit_id === 'string' && typeof item.base_name === 'string' && (item.pond_code === null || typeof item.pond_code === 'string') && typeof item.alert_type === 'string' && typeof item.type_label === 'string' && ['WARNING', 'CRITICAL'].includes(item.severity) && ['ACTIVE', 'RECOVERED', 'RETIRED'].includes(item.status) && typeof item.test_only === 'boolean')
}
export type ScreenPondAlertData = { scope: string; unit_id: string; current: PondAlertPage | null; other: { items: PondAlert[]; has_more: boolean; excluded_unit_id: string | null } | null; otherState: 'LOADING' | 'READY' | 'UNAVAILABLE' | 'FORBIDDEN' | 'DISABLED'; message?: string }
export default function PondAlertCenter({ client, company, stations = [], units = [], allowed, compact = false, fixedStation = '', scopeVersion = '', readPage, onExplanation, fixedUnit = '', initialStation = '', initialUnit = '', eventKind, screenData, onSelectUnit }: { client: FarmClient; company: string; screenData?: ScreenPondAlertData; onSelectUnit?: (unitId: string) => void; stations?: FarmResource[]; units?: FarmResource[]; allowed: boolean; compact?: boolean; fixedStation?: string; scopeVersion?: string; fixedUnit?: string; initialStation?: string; initialUnit?: string; eventKind?: 'MEASURED' | 'FORECAST'; onExplanation?: (alertId: string) => void; readPage?: (query: URLSearchParams, signal: AbortSignal) => Promise<PondAlertPage> }) {
  const [stationId, setStationId] = useState(initialStation), [unitId, setUnitId] = useState(initialUnit), [status, setStatus] = useState('ACTIVE'), [refresh, setRefresh] = useState(0)
  const [result, setResult] = useState<{ scope: string; page: PondAlertPage } | null>(null), [error, setError] = useState(''), [loading, setLoading] = useState(false), [blocked, setBlocked] = useState(false)
  const [soundOn, setSoundOn] = useState(false), [soundError, setSoundError] = useState('')
  const [silenced, setSilenced] = useState<Set<string>>(() => new Set())
  const [sound] = useState(() => new PondAlarmSound()), seen = useRef(new Map<string, string>()), sequence = useRef(0), soundSequence = useRef(0)
  const scope = [company, fixedStation || stationId, fixedUnit || unitId, status, allowed, scopeVersion, eventKind].join(':')
  const controlled = screenData !== undefined
  const screenCurrent = controlled && screenData.scope === scopeVersion && screenData.unit_id === fixedUnit && allowed && !blocked
  const screenPage = screenCurrent && screenData.current && valid(screenData.current) && screenData.current.items.every(item => item.station_id === fixedStation && item.unit_id === fixedUnit && !item.test_only) ? screenData.current : null
  const page = controlled ? screenPage : result?.scope === scope && allowed && !blocked ? result.page : null
  const otherValid = screenCurrent && screenData.otherState === 'READY' && screenData.other && screenData.other.excluded_unit_id === (fixedUnit || null) && Array.isArray(screenData.other.items) && screenData.other.items.length<=200 && typeof screenData.other.has_more === 'boolean' && screenData.other.items.every(item => item && typeof item.alert_id==='string' && typeof item.unit_id==='string' && (item.pond_code===null || typeof item.pond_code==='string') && typeof item.pond_name==='string' && typeof item.type_label==='string' && item.station_id === fixedStation && item.unit_id !== fixedUnit && item.status === 'ACTIVE' && item.severity === 'CRITICAL' && item.test_only === false)
  const otherItems = otherValid && screenData?.other ? screenData.other.items : []
  const items = page?.items.filter(item => !eventKind || (item.alert_type === 'FORECAST' || item.source_type === 'WEATHER_FORECAST') === (eventKind === 'FORECAST')) ?? []
  useEffect(() => { sound.stop() }, [scope, sound])
  useEffect(() => {
    const clear = () => { sequence.current += 1; soundSequence.current += 1; setBlocked(true); setResult(null); setSoundOn(false); sound.close(); seen.current.clear() }
    for (const name of ['huahai-admin-session-ended', 'huahai-screen-access-ended', 'huahai-permissions-changed']) window.addEventListener(name, clear)
    return () => { for (const name of ['huahai-admin-session-ended', 'huahai-screen-access-ended', 'huahai-permissions-changed']) window.removeEventListener(name, clear) }
  }, [sound])
  useEffect(() => {
    soundSequence.current += 1; sound.close(); setSoundOn(false); setSoundError(''); seen.current.clear(); setSilenced(new Set()); setResult(null); setBlocked(false)
    return () => { soundSequence.current += 1; sound.close(); seen.current.clear() }
  }, [company, allowed, scopeVersion, fixedStation, sound])
  useEffect(() => {
    const controller = new AbortController(), ticket = ++sequence.current; let timer: ReturnType<typeof setTimeout> | undefined
    setResult(null); setError('')
    if (controlled || !allowed || (!company && !readPage) || blocked) { setLoading(false); return () => controller.abort() }
    async function poll() {
      setLoading(true)
      const query = new URLSearchParams({ status }); if (fixedStation || stationId) query.set('station_id', fixedStation || stationId); if (fixedUnit || unitId) query.set('unit_id', fixedUnit || unitId)
      try {
        const next = readPage ? await readPage(query, controller.signal) : await client.request<PondAlertPage>(client.organizationPath(company, '/alert-center?' + query), 'GET', undefined, controller.signal)
        if (controller.signal.aborted || ticket !== sequence.current) return
        if (!valid(next)) throw new Error('预警数据未完整读取')
        setResult({ scope, page: next }); setError('')
      } catch (reason) {
        if (!controller.signal.aborted && ticket === sequence.current) { setResult(null); setError(farmError(reason)); sound.stop(); const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''; if (/AUTH|FORBIDDEN|SCOPE/.test(code)) { soundSequence.current += 1; setBlocked(true); setSoundOn(false); sound.close(); seen.current.clear() } }
      } finally {
        if (!controller.signal.aborted && ticket === sequence.current) { setLoading(false); timer = setTimeout(() => { void poll() }, 5000) }
      }
    }
    void poll()
    return () => { controller.abort(); if (timer) clearTimeout(timer); sequence.current += 1 }
  }, [client, company, fixedStation, fixedUnit, stationId, unitId, status, allowed, blocked, refresh, scope, sound, readPage, controlled])
  useEffect(() => { if (controlled && (!screenCurrent || fixedUnit && !screenPage || screenData?.otherState !== 'READY' || !otherValid)) sound.stop() }, [controlled, screenCurrent, fixedUnit, screenPage, screenData?.otherState, otherValid, sound])
  useEffect(() => {
    if ((!page && !otherItems.length) || !soundOn) return
    const candidates = [...new Map([...(page?.items ?? []), ...otherItems].map(item => [item.alert_id, item])).values()]
    const active = candidates.filter(item => (!eventKind || (item.alert_type === 'FORECAST' || item.source_type === 'WEATHER_FORECAST') === (eventKind === 'FORECAST')) && item.status === 'ACTIVE' && !item.test_only && !item.muted && !silenced.has(item.alert_id + ':' + (item.notification_generation ?? item.severity)))
    const changed = active.some(item => seen.current.get(item.alert_id) !== String(item.notification_generation ?? item.severity))
    for (const item of active) seen.current.set(item.alert_id, String(item.notification_generation ?? item.severity))
    if (changed && !sound.play()) { setSoundOn(false); setSoundError('声音被浏览器暂停，请重新开启') }
  }, [page, screenData, soundOn, sound, silenced, eventKind])
  async function enable() { const ticket = ++soundSequence.current; try { await sound.enable(); if (ticket !== soundSequence.current) return; setSoundError(''); setSoundOn(true) } catch (reason) { if (ticket !== soundSequence.current) return; setSoundError(uiError(reason, '声音暂不可用')); setSoundOn(false) } }
  async function testSound() { const ticket = ++soundSequence.current; try { await sound.enable(); if (ticket !== soundSequence.current) return; if (!sound.play()) throw new Error('声音试听未播放'); setSoundError('') } catch (reason) { if (ticket !== soundSequence.current) return; setSoundError(uiError(reason, '声音暂不可用')) } }
  if (!allowed) return <section className="pond-alert-center"><p>当前账号没有预警查看权限。</p></section>
  return <section className={'pond-alert-center' + (compact ? ' pond-alert-center--screen' : '')} aria-label="塘口预警中心">
    <header className="pond-alert-toolbar"><div><h2>{controlled && !fixedUnit ? '预警' : '塘口预警'}</h2>{page?.location_context?.single_base && page.location_context.base_name && <p className="pond-alert-base-context">当前基地：{page.location_context.base_name}</p>}<p role="status">{page ? runtimeHealthName(page.health) : blocked ? '访问权限已失效' : loading ? '正在读取预警…' : '监测状态未确认'}</p></div><div className="pond-alert-audio"><span className={soundOn ? 'sound-ready' : ''}>{soundOn ? '声音已开启' : '声音未开启'}</span><button type="button" disabled={blocked} onClick={() => soundOn ? (soundSequence.current += 1, sound.stop(), setSoundOn(false)) : void enable()}>{soundOn ? '关闭声音' : '开启声音'}</button><button type="button" disabled={blocked} onClick={() => { void testSound() }}>试听</button></div></header>
    {controlled && <section className="screen-other-critical" data-state={screenCurrent && screenData.otherState === 'READY' && otherValid ? otherItems.length ? 'critical' : 'quiet' : 'unknown'} aria-label={fixedUnit ? '本基地其他塘紧急预警' : '本基地紧急预警'}><header><h3>{fixedUnit ? '本基地其他塘紧急预警' : '本基地紧急预警'}</h3></header>{!screenCurrent || screenData.otherState === 'LOADING' ? <p role="status">正在核验紧急预警…</p> : screenData.otherState==='FORBIDDEN' ? <p role="status">{fixedUnit ? '无权查看其他塘预警' : '无权查看本基地预警'}</p> : screenData.otherState==='DISABLED' ? <p role="status">本基地预警栏目未启用</p> : screenData.otherState !== 'READY' || !otherValid ? <p role="status">{fixedUnit ? '未能核验其他塘紧急预警' : '未能核验本基地紧急预警'}</p> : !otherItems.length ? <p>当前范围暂无紧急预警</p> : <div>{otherItems.map(item => <article key={item.alert_id}><strong>{item.pond_name || (item.pond_code ? item.pond_code + '号塘' : '塘口')}</strong><b>紧急</b><p>{alertLabel(item.type_label, item.metric_label)}</p><span>触发 {pondAlertTime(item.triggered_at)}</span><div><button type="button" onClick={() => onSelectUnit?.(item.unit_id)}>{fixedUnit ? '查看该塘' : '查看'}</button>{silenced.has(item.alert_id + ':' + (item.notification_generation ?? item.severity)) ? <span>本浏览器本次声音已关闭</span> : <button type="button" onClick={() => { sound.stop(); setSilenced(previous => new Set(previous).add(item.alert_id + ':' + (item.notification_generation ?? item.severity))) }}>关闭本次声音</button>}</div></article>)}</div>}{otherValid && screenData.other?.has_more && <p role="status">还有其他紧急预警，请缩小查看范围</p>}</section>}
    {controlled && !page && <p className="pond-alert-empty">{screenData.message || (fixedUnit ? '本塘预警暂未读取' : '请选择塘口或地块查看预警')}</p>}
    {soundError && <p className="pond-alert-error" role="alert">{soundError}</p>}
    {!compact && <div className="pond-alert-filters"><label>基地<select aria-label="预警基地" value={stationId} onChange={event => { setStationId(event.target.value); setUnitId('') }}><option value="">全部授权基地</option>{stations.map(station => <option key={str(station.station_id)} value={str(station.station_id)}>{str(station.name)}</option>)}</select></label><label>塘口<select aria-label="预警塘口" value={unitId} onChange={event => setUnitId(event.target.value)}><option value="">全部授权塘口</option>{units.filter(unit => !stationId || unit.station_id === stationId).map(unit => <option key={str(unit.unit_id)} value={str(unit.unit_id)}>{str(unit.name)}</option>)}</select></label><label>预警状态<select aria-label="预警状态" value={status} onChange={event => setStatus(event.target.value)}><option value="ACTIVE">正在预警</option><option value="ALL">全部记录</option></select></label><button type="button" disabled={loading || blocked} onClick={() => setRefresh(value => value + 1)}>重新读取</button></div>}
    {error && <p className="pond-alert-error" role="alert">{error}</p>}
    {page && (!knownCount(page.health.standard_incomplete_units) || !knownCount(page.health.standard_conflict_units) || page.health.standard_incomplete_units > 0 || page.health.standard_conflict_units > 0) && <div className="pond-alert-coverage" role="status" aria-label="鱼种保护标准覆盖"><strong>鱼种保护标准待完善</strong>{knownCount(page.health.standard_incomplete_units) ? page.health.standard_incomplete_units > 0 && <span>鱼种标准未齐 {page.health.standard_incomplete_units}塘</span> : <span>鱼种标准覆盖尚未核实</span>}{knownCount(page.health.standard_conflict_units) ? page.health.standard_conflict_units > 0 && <span className="species-standard-danger">混养标准冲突 {page.health.standard_conflict_units}塘</span> : <span>混养标准冲突塘数尚未核实</span>}</div>}
    {page && <>{(!knownCount(page.health.unconfigured_units) || !knownCount(page.health.unknown_sensor_units) || page.health.unconfigured_units > 0 || page.health.unknown_sensor_units > 0) && <div className="pond-alert-coverage" role="status"><strong>监测覆盖待完善</strong><span>{knownCount(page.health.unconfigured_units) ? '基础预警未配置 ' + page.health.unconfigured_units + ' 塘' : '基础预警未配置塘数尚未核实'}</span><span>{knownCount(page.health.unknown_sensor_units) ? '探头接入尚未核实 ' + page.health.unknown_sensor_units + ' 塘' : '探头接入覆盖尚未核实'}</span></div>}<div className="pond-alert-health"><span>监测中 {page.health.monitored_units} 塘</span><span className={page.health.units_without_sensors ? 'attention' : ''}>未接入探头 {page.health.units_without_sensors} 塘</span><span className={page.health.stale_units ? 'attention' : ''}>数据中断 {page.health.stale_units} 塘</span><span>更新于 {pondAlertTime(page.health.last_evaluated_at)}</span></div>
    {!items.length && <p className="pond-alert-empty">{page.health.evaluation_state === 'RUNNING' ? '当前范围暂无预警记录' : '尚不能确认当前塘口状态'}</p>}
    <div className="pond-alert-list">{items.map(item => <article key={item.alert_id} className={'pond-alert-item severity-' + item.severity.toLowerCase() + (item.status === 'RECOVERED' ? ' is-recovered' : item.status === 'RETIRED' ? ' is-retired' : '') + (item.risk_assessment ? ' is-inferred' : '')}>
      <div className="pond-alert-location" aria-label={item.location_label}>{item.show_base_name !== false && <strong className="pond-alert-base-name">{item.base_name || '基地待核对'}</strong>}<strong className="pond-alert-pond-name">{controlled ? item.pond_name || (item.pond_code ? item.pond_code + '号塘' : '塘口待核对') : item.pond_code ? item.pond_code + '号塘' : item.pond_name || '塘口待核对'}</strong><span>{item.status === 'RETIRED' ? '已停止监测此规则' : item.status === 'RECOVERED' ? item.risk_assessment ? '触发条件已解除' : '已恢复' : item.severity === 'CRITICAL' ? '紧急' : '预警'}</span>{item.test_only && <span>本地测试</span>}</div>
      <h3>{alertLabel(item.type_label || '预警类型待核对', item.metric_label)}</h3>
      {item.alert_type.includes('PATHOGEN') && <p>风险提示，非感染确诊</p>}
      {item.risk_assessment ? <div className="pond-alert-risk-summary"><span className="risk-kind">间接风险推断</span><p>{item.risk_assessment.summary}</p></div> : <div className="pond-alert-value">{item.value !== null && item.value !== undefined ? <><strong>{item.value}</strong><span>{item.unit}</span></> : <strong>{item.alert_type === 'FORECAST' || item.source_type === 'WEATHER_FORECAST' ? '查看预报计算结果' : item.alert_type === 'RULE' ? '查看条件计算结果' : '当前读数不可用'}</strong>}{item.threshold_text && <span>{item.threshold_text}</span>}</div>}
      <div className="pond-alert-times"><span>触发 {pondAlertTime(item.triggered_at)}</span><span>{item.alert_type === 'FORECAST' || item.source_type === 'WEATHER_FORECAST' ? '预报发布' : '采集'} {pondAlertTime(item.observed_at)}</span>{item.recovered_at && <span>恢复 {pondAlertTime(item.recovered_at)}</span>}</div>
      <div className="pond-alert-actions">{onExplanation && <button type="button" className="pond-alert-explain" onClick={() => onExplanation(item.alert_id)}>查看原因</button>}{item.status === 'ACTIVE' && <div className="pond-alert-local-mute">{silenced.has(item.alert_id + ':' + (item.notification_generation ?? item.severity)) ? <span>本浏览器本次声音已关闭</span> : <button type="button" onClick={() => { sound.stop(); setSilenced(previous => new Set(previous).add(item.alert_id + ':' + (item.notification_generation ?? item.severity))) }}>关闭本次声音</button>}</div>}</div>
    </article>)}</div>{page.has_more && <p role="status">仅显示最近记录，请选择基地或塘口缩小范围。</p>}</>}
  </section>
}

/** 独立演练区：手动读取，不参与正式列表、声音或通知。服务端另行校验本地环境。 */
export function PondDiseaseDemo({ client, company, local, allowed }: { client: FarmClient; company: string; local: boolean; allowed: boolean }) {
  type DemoPage = PondAlertPage & { mode: string; policy: { writes_formal_events: boolean; sends_wechat: boolean; diagnosis: boolean } }
  const [opened, setOpened] = useState(false), [result, setResult] = useState<{ company: string; page: DemoPage } | null>(null), [loading, setLoading] = useState(false), [error, setError] = useState('')
  const sequence = useRef(0), controller = useRef<AbortController | null>(null)
  useEffect(() => { sequence.current += 1; controller.current?.abort(); setResult(null); setOpened(false); setError(''); setLoading(false); return () => { sequence.current += 1; controller.current?.abort() } }, [company, local, allowed])
  useEffect(() => {
    const clear = () => { sequence.current += 1; controller.current?.abort(); setResult(null); setLoading(false); setError('访问权限已变化，请刷新工作台') }
    for (const name of ['huahai-admin-session-ended', 'huahai-permissions-changed']) window.addEventListener(name, clear)
    return () => { for (const name of ['huahai-admin-session-ended', 'huahai-permissions-changed']) window.removeEventListener(name, clear) }
  }, [])
  const page = result?.company === company && local && allowed ? result.page : null
  async function readDemo() {
    if (!local || !allowed || !company || loading) return
    const ticket = ++sequence.current, requestController = new AbortController(); controller.current?.abort(); controller.current = requestController; setOpened(true); setResult(null); setLoading(true); setError('')
    try {
      const next = await client.request<DemoPage>(client.organizationPath(company, '/alert-center/demo'), 'GET', undefined, requestController.signal)
      if (requestController.signal.aborted || ticket !== sequence.current) return
      if (!valid(next) || next.mode !== 'DEMO_ONLY' || !next.policy || next.policy.writes_formal_events !== false || next.policy.sends_wechat !== false || next.policy.diagnosis !== false || next.items.some(item => !item.test_only || !['TEST_ONLY', 'TEST_GENERATOR'].includes(item.source_type) || item.observed_at)) throw new Error('演练数据隔离标记不完整，已停止展示')
      setResult({ company, page: next })
    } catch (reason) { if (!requestController.signal.aborted && ticket === sequence.current) setError(farmError(reason)) }
    finally { if (!requestController.signal.aborted && ticket === sequence.current) setLoading(false) }
  }
  if (!local || !allowed) return null
  return <section className="pond-alert-center pond-alert-demo" aria-label="病害预警演练"><div className="pond-alert-toolbar"><div><h2>病害预警演练</h2><p>演练数据，不代表现场检测，不发送微信通知。</p></div><button type="button" disabled={loading} onClick={() => { void readDemo() }}>{loading ? '正在读取演练…' : opened ? '重新读取演练' : '查看演练'}</button></div>
    {error && <p className="pond-alert-error" role="alert">{error}</p>}{page && <>{page.location_context?.single_base && page.location_context.base_name && <p className="pond-alert-base-context">当前基地：{page.location_context.base_name}</p>}{!page.items.length && <p>当前没有可演练的授权塘口。</p>}<div className="pond-alert-list">{page.items.map(item => <article className="pond-alert-item" key={item.alert_id}><div className="pond-alert-location">{item.show_base_name !== false && <strong>{item.base_name}</strong>}<strong className="pond-alert-pond-name">{item.pond_code ? item.pond_code + '号塘' : item.pond_name}</strong><span>演练</span></div><h3>{item.type_label}</h3><p>{item.message || '模拟病害风险提示，仅用于查看预警效果。'}</p><p>尚无现场病原检测结果</p></article>)}</div></>}
  </section>
}
