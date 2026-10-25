import { useEffect, useRef, useState } from 'react'
import { AssetDialog } from './AssetWorkspace'
import { FarmClient, FarmRequestError, farmError } from './api/farm'
import { invalidateAlertAccess } from './alertRuleCenterTypes'
import type { FarmResource } from './farmTypes'
import { pondAlertTime } from './pondAlertTypes'

interface WeatherSources { station_id: string; station_name: string; version: number; state: string; permissions?: { can_configure: boolean; can_read_weather?: boolean }; point_options?: Array<{ point_id: string; name: string }>; observed: { state: string; point_ids?: string[]; items?: FarmResource[] }; forecast: { state: string; provider: string | null }; issues: Array<{ message: string }> }
interface WeatherForecast { station_id?: string; horizon_hours?: number; state: string; issued_at?: string | null; valid_from?: string | null; valid_until?: string | null; resolution?: string; provider?: string | { code: string; name: string } | null; items: Array<{ valid_at: string; temperature_c: string | null; condition_text: string; issued_at: string; wind_direction_text?: string; wind_power_text?: string }>; missing_fields?: string[]; issues?: Array<{ message: string }>; coverage?: { available_points: number; complete: boolean; has_gaps: boolean } }
const stateText: Record<string, string> = { CONFIGURATION_REQUIRED: '预报来源待配置', NOT_CONFIGURED: '预报来源未接入', NO_DATA: '尚未读取有效预报', STALE: '预报已过期', ERROR: '预报读取失败', AVAILABLE: '逐小时预报可用', PARTIAL: '预报覆盖不完整' }
const missingText: Record<string, string> = { pressure_hpa: '气压', rainfall_mm: '降雨量', wind_speed_ms: '风速', humidity_pct: '湿度' }
const str = (value: unknown) => typeof value === 'string' ? value : ''
export default function AlertWeatherSources({ client, company, stations, canReadWeather = true }: { client: FarmClient; company: string; stations: FarmResource[]; canReadWeather?: boolean }) {
  const permissionContext = company + ':' + canReadWeather
  const [selected, setSelected] = useState({ context: '', stationId: '' }), [view, setView] = useState('observed'), [revision, setRevision] = useState(0), [options, setOptions] = useState<{ context: string; revision: number; items: FarmResource[] } | null>(null), [optionsError, setOptionsError] = useState(''), [data, setData] = useState<{ key: string; sources: WeatherSources; forecast: WeatherForecast | null } | null>(null), [error, setError] = useState(''), [loading, setLoading] = useState(false), [action, setAction] = useState<'source' | 'refresh' | null>(null)
  const stationOptions = canReadWeather ? stations : options?.context === permissionContext && options.revision === revision ? options.items : []
  const context = permissionContext + ':' + stationOptions.map(station => str(station.station_id)).sort().join(',')
  const stationId = selected.context === context ? selected.stationId : ''
  const activeView = canReadWeather ? view : 'sources'
  const key = context + ':' + stationId
  const current = data?.key === key ? data : null
  useEffect(() => {
    if (canReadWeather) return
    const controller = new AbortController(); setOptions(null); setOptionsError('')
    void client.request<{ items: FarmResource[] }>(client.organizationPath(company, '/weather-source-options'), 'GET', undefined, controller.signal).then(value => {
      if (controller.signal.aborted) return
      if (!Array.isArray(value?.items) || !value.items.every(item => typeof item.station_id === 'string' && typeof item.name === 'string')) throw new Error('可配置基地未完整读取，请重新读取。')
      setOptions({ context: permissionContext, revision, items: value.items })
    }).catch(reason => { if (!controller.signal.aborted) { invalidateAlertAccess(reason); setOptionsError(farmError(reason)) } })
    return () => controller.abort()
  }, [client, company, canReadWeather, permissionContext, revision])
  useEffect(() => {
    const controller = new AbortController(); setData(null); setError(''); setAction(null); setLoading(Boolean(stationId))
    if (!stationId) return
    const path = client.organizationPath(company, '/stations/' + encodeURIComponent(stationId))
    void Promise.all([client.request<WeatherSources>(path + '/weather-sources', 'GET', undefined, controller.signal), canReadWeather ? client.request<WeatherForecast>(path + '/weather-forecast?horizon_hours=24', 'GET', undefined, controller.signal) : Promise.resolve(null)]).then(([sources, forecast]) => {
      if (controller.signal.aborted) return
      if (sources?.station_id !== stationId || !sources.observed || !sources.forecast || canReadWeather && (forecast?.station_id !== stationId || forecast.horizon_hours !== 24 || !Array.isArray(forecast.items))) throw new Error('气象来源资料未完整读取，请重新读取。')
      setData({ key, sources, forecast })
    }).catch(reason => { if (!controller.signal.aborted) { invalidateAlertAccess(reason); setError(farmError(reason)) } }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [client, company, stationId, revision, key, canReadWeather])
  return <section aria-label="气象与预报"><header className="alert-page-header alert-page-actions"><div className="alert-row-actions">{current?.sources.permissions?.can_configure && <button type="button" className="primary" onClick={() => setAction('source')}>设置气象来源</button>}<button type="button" className="secondary" disabled={loading} onClick={() => setRevision(value => value + 1)}>重新读取</button></div></header><div className="alert-context-row"><label>气象基地<select value={stationId} onChange={event => setSelected({ context, stationId: event.target.value })}><option value="">请选择基地</option>{stationOptions.map(station => <option key={str(station.station_id)} value={str(station.station_id)}>{str(station.name)}</option>)}</select></label></div>{canReadWeather && <div className="alert-tabs">{[['observed', '气象实测'], ['24', '未来24小时'], ['sources', '来源设置']].map(([value, label]) => <button key={value} type="button" className="secondary" aria-pressed={view === value} onClick={() => setView(value)}>{label}</button>)}</div>}{optionsError && <p role="alert" className="alert-message">{optionsError}</p>}{loading && <p role="status">正在读取气象来源…</p>}{error && <p role="alert" className="alert-message">{error}</p>}{current && <>
    {canReadWeather && activeView === 'observed' && <section aria-label="气象实测"><p className={current.sources.observed.state === 'NOT_CONFIGURED' ? 'alert-message' : ''}>{current.sources.observed.state === 'NOT_CONFIGURED' ? '气象站实测来源尚未配置。' : '已绑定 ' + (current.sources.observed.point_ids?.length ?? 0) + ' 个气象测点。'}</p>{current.sources.observed.items?.length ? <div className="table-frame"><table><thead><tr><th>气象指标</th><th>实测值</th><th>采集时间</th></tr></thead><tbody>{current.sources.observed.items.map((item, index) => <tr key={index}><td>{str(item.metric_label) || str(item.point_name)}</td><td>{String(item.value ?? '缺数据')} {str(item.unit)}</td><td>{pondAlertTime(str(item.observed_at))}</td></tr>)}</tbody></table></div> : current.sources.observed.state !== 'NOT_CONFIGURED' && <p>尚未返回有效气象实测读数。</p>}</section>}
    {canReadWeather && activeView === '24' && current.forecast && <section aria-label="未来24小时"><div className="alert-forecast-actions">{current.sources.permissions?.can_configure && current.sources.forecast.provider && <button type="button" className="secondary" onClick={() => setAction('refresh')}>刷新24小时预报</button>}</div><p className={['AVAILABLE', 'PARTIAL'].includes(current.forecast.state) ? '' : 'alert-message'} role="status">{current.forecast.state === 'CONFIGURATION_REQUIRED' ? '未来24小时预报尚未配置。' : stateText[current.forecast.state] ?? '预报状态待核对'}</p><div className="alert-inline-facts"><span>来源 {typeof current.forecast.provider === 'object' ? current.forecast.provider?.name ?? '未配置' : current.forecast.provider === 'TENCENT_LOCATION' ? '腾讯位置服务' : '未配置'}</span><span>{current.forecast.resolution === 'HOURLY' ? '逐小时' : '时间分辨率未确认'}</span><span>发布 {pondAlertTime(current.forecast.issued_at)}</span><span>有效至 {pondAlertTime(current.forecast.valid_until)}</span></div>{current.forecast.coverage && <p>覆盖 {current.forecast.coverage.available_points} 个预测时点{current.forecast.coverage.has_gaps ? '，存在时段缺口' : ''}</p>}{current.forecast.missing_fields?.length ? <p className="alert-message">缺少 {current.forecast.missing_fields.map(field => missingText[field] ?? field).join('、')}，相应规则无法判断。</p> : null}{current.forecast.issues?.map((issue, index) => <p key={index} className="alert-message">{issue.message}</p>)}{current.forecast.items.length > 0 && <div className="table-frame"><table><thead><tr><th>预测时间（北京时间）</th><th>预报气温</th><th>天气</th><th>风向与风力</th></tr></thead><tbody>{current.forecast.items.map(item => <tr key={item.valid_at}><td>{pondAlertTime(item.valid_at)}</td><td>{item.temperature_c ?? '缺数据'} ℃</td><td>{item.condition_text || '缺数据'}</td><td>{[item.wind_direction_text, item.wind_power_text].filter(Boolean).join(' ') || '缺数据'}</td></tr>)}</tbody></table></div>}</section>}
    {activeView === 'sources' && <section aria-label="来源设置"><dl className="alert-result-facts"><div><dt>版本</dt><dd>第 {current.sources.version ?? 0} 版</dd></div><div><dt>预报供应商</dt><dd>{current.sources.forecast.provider === 'TENCENT_LOCATION' ? '腾讯位置服务 · 未来24小时' : '尚未配置'}</dd></div><div><dt>气象测点</dt><dd>{current.sources.observed.point_ids?.map(id => current.sources.point_options?.find(point => point.point_id === id)?.name ?? '已绑定测点').join('、') || '尚未配置'}</dd></div><div><dt>适用范围</dt><dd>{current.sources.station_name}内的塘口</dd></div></dl>{current.sources.issues.map((issue, index) => <p key={index} className="alert-message">{issue.message}</p>)}</section>}
  </>}{action && current && <WeatherAction key={key + ':' + action} client={client} company={company} sources={current.sources} refreshing={action === 'refresh'} onClose={() => setAction(null)} onSaved={() => { setAction(null); setRevision(value => value + 1) }} />}</section>
}
function WeatherAction({ client, company, sources, refreshing, onClose, onSaved }: { client: FarmClient; company: string; sources: WeatherSources; refreshing: boolean; onClose: () => void; onSaved: () => void }) {
  const [provider, setProvider] = useState(sources.forecast.provider ?? ''), [pointIds, setPointIds] = useState(sources.observed.point_ids ?? []), [reason, setReason] = useState(''), [error, setError] = useState(''), [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false), [conflict, setConflict] = useState(false)
  const pending = useRef<Record<string, unknown> | null>(null), alive = useRef(true), lock = useRef(false)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  async function save() {
    if (lock.current || conflict) return
    lock.current = true; setBusy(true); setError('')
    try {
      if (!pending.current && (!reason.trim() || !refreshing && !provider && !pointIds.length)) throw new Error('请选择气象来源并填写变更原因。')
      const body = pending.current ?? { client_command_id: crypto.randomUUID(), expected_version: sources.version, reason, ...(!refreshing ? { provider: provider || null, observed_point_ids: pointIds } : {}) }; pending.current = body
      const result = await client.request<FarmResource>(client.organizationPath(company, '/stations/' + encodeURIComponent(sources.station_id) + (refreshing ? '/weather-forecast/refresh' : '/weather-sources')), refreshing ? 'POST' : 'PUT', body)
      if (!alive.current) return
      if (refreshing) {
        if (typeof result.request_id !== 'string' || !['COMPLETED', 'FAILED', 'FETCHING', 'STALE'].includes(str(result.status))) throw new FarmRequestError('RESPONSE_INVALID', '刷新回执未确认，请用原操作重试。')
        if (result.status === 'FETCHING') { setUncertain(true); setError('预报请求处理中，请用原操作查询结果。'); return }
        pending.current = null; setUncertain(false)
        if (result.status !== 'COMPLETED') throw new Error(result.status === 'STALE' ? '气象来源已变化，请返回并重新读取。' : '本次未取得有效预报，请核对来源状态后再刷新。')
      } else if (result.station_id !== sources.station_id || result.version !== sources.version + 1) throw new FarmRequestError('RESPONSE_INVALID', '来源保存回执未确认，请用原操作重试。')
      onSaved()
    } catch (caught) { if (alive.current) { if (invalidateAlertAccess(caught)) return; const code = caught && typeof caught === 'object' && 'reasonCode' in caught ? String(caught.reasonCode) : ''; setError(farmError(caught)); setUncertain(Boolean(pending.current) && /NETWORK|HTTP_5|RETRYABLE|RESPONSE_INVALID/.test(code)); setConflict(code === 'VERSION_CONFLICT'); if (!/NETWORK|HTTP_5|RETRYABLE|RESPONSE_INVALID/.test(code)) pending.current = null } }
    finally { if (alive.current) { lock.current = false; setBusy(false) } }
  }
  return <AssetDialog title={refreshing ? '刷新24小时预报' : '设置气象来源'} closeDisabled={busy || uncertain} onClose={() => { if (!busy && !uncertain) onClose() }}><div className="alert-rule-editor"><fieldset disabled={busy || uncertain || conflict}>{!refreshing && <><label>预报供应商<select value={provider} onChange={event => setProvider(event.target.value)}><option value="">不接入预报</option><option value="TENCENT_LOCATION">腾讯位置服务 · 逐小时24小时预报</option></select></label><div className="alert-weather-points" role="group" aria-label="本基地气象测点"><span className="alert-field-label">本基地气象测点</span><div className="alert-unit-checks">{sources.point_options?.map(point => <label key={point.point_id}><input type="checkbox" checked={pointIds.includes(point.point_id)} onChange={event => setPointIds(current => event.target.checked ? [...current, point.point_id] : current.filter(id => id !== point.point_id))} />{point.name}</label>)}</div>{!sources.point_options?.length && <p>本基地没有可选气象测点。</p>}</div></>}<label>{refreshing ? '刷新原因' : '变更原因'}<textarea value={reason} onChange={event => setReason(event.target.value)} /></label></fieldset>{error && <p role="alert" className="alert-message">{error}</p>}{uncertain && <p role="status">结果未确认，输入已锁定。</p>}<div className="alert-editor-actions"><button type="button" className="secondary" disabled={busy || uncertain} onClick={onClose}>返回</button><button type="button" className="primary" disabled={busy || conflict} onClick={() => { void save() }}>{uncertain ? '用原操作重试' : refreshing ? '刷新24小时预报' : '保存气象来源'}</button></div></div></AssetDialog>
}
