import { useEffect, useRef, useState, type FormEvent } from 'react'
import { farmError, type FarmClient } from './api/farm'
import { Button, Checkbox, Select, Textarea } from './design'
import './station-weather-sources.css'

type Station = { station_id: string; name: string }
type PointOption = { point_id: string; name: string; metric_codes?: number[] }
/** GET ORG/stations/{id}/weather-sources 里本组件用到的部分。 */
export type WeatherSources = {
  station_id: string; station_name?: string; version: number; point_options: PointOption[]
  observed: { point_ids: string[] }; forecast: { provider: string | null }
  permissions?: { can_configure?: boolean }
}
type Saved = { version: number; observed_point_ids?: string[] | null; provider?: string | null }

const reasonCode = (error: unknown) => error && typeof error === 'object' && 'reasonCode' in error ? String(error.reasonCode) : ''
const validSources = (value: WeatherSources, station: string) => !!value && value.station_id === station && Number.isSafeInteger(value.version) && Array.isArray(value.point_options) && Array.isArray(value.observed?.point_ids)

/** 基地气象站：给一个基地指定气象站测点，这个基地的塘口和地块共用它的读数。 */
export default function StationWeatherSources({ client, company, stations, permissions, isOwner = false, fixedStation = false }: { client: FarmClient; company: string; stations: Station[]; permissions: string[]; isOwner?: boolean; /** 已经在一个基地里：不选基地、不写说明、不问原因。 */ fixedStation?: boolean }) {
  const [stationId, setStationId] = useState(stations.length === 1 ? stations[0].station_id : '')
  const [sources, setSources] = useState<WeatherSources | null>(null), [checked, setChecked] = useState<string[]>([]), [reason, setReason] = useState('')
  const [loading, setLoading] = useState(false), [busy, setBusy] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState(''), [retry, setRetry] = useState(0)
  const epoch = useRef(0)
  const configure = isOwner || permissions.includes('iot.weather.configure'), allowed = configure || permissions.includes('iot.weather.read')
  // 服务端的话里也可能有“测点”，在基地页里换成“气象站”
  const failureText = (failure: unknown) => fixedStation ? farmError(failure).replace(/(气象站)?测点/g, '气象站') : farmError(failure)
  const path = (value: string) => client.organizationPath(company, value)
  useEffect(() => { if (stationId && !stations.some(row => row.station_id === stationId)) setStationId(stations.length === 1 ? stations[0].station_id : '') }, [stations, stationId])
  useEffect(() => {
    const ticket = ++epoch.current
    setSources(null); setChecked([]); setReason(''); setError(''); setNotice('')
    if (!allowed || !stationId) return
    setLoading(true)
    client.request<WeatherSources>(path(`/stations/${encodeURIComponent(stationId)}/weather-sources`)).then(value => {
      if (epoch.current !== ticket) return
      if (!validSources(value, stationId)) throw new Error('气象站设置没有读全，请点“重新读取”。')
      setSources(value); setChecked(value.observed.point_ids.map(String).filter(id => value.point_options.some(row => String(row.point_id) === id)))
    }).catch(failure => { if (epoch.current === ticket) setError(failureText(failure)) }).finally(() => { if (epoch.current === ticket) setLoading(false) })
    return () => { epoch.current++ }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [client, company, stationId, allowed, retry])
  async function save(event: FormEvent) {
    event.preventDefault()
    if (!sources || busy) return
    if (!fixedStation && !reason.trim()) { setError('请填写原因。'); return }
    const provider = sources.forecast?.provider ?? null
    if (!provider && !checked.length) { setError(fixedStation ? '请至少勾选一个。' : '请至少勾选一个测点。'); return }
    const ticket = epoch.current, station = stationId; setBusy(true); setError(''); setNotice('')
    try {
      // 天气预报来源原样带回：这里只改测点，不动预报设置。
      const saved = await client.request<Saved>(path(`/stations/${encodeURIComponent(station)}/weather-sources`), 'PUT', { client_command_id: crypto.randomUUID(), expected_version: sources.version, provider, observed_point_ids: checked, reason: fixedStation ? '在基地页修改' : reason.trim() })
      if (epoch.current !== ticket) return
      if (!saved || !Number.isSafeInteger(saved.version)) throw new Error('是否保存还没确认，请点“重新读取”核对。')
      const ids = Array.isArray(saved.observed_point_ids) ? saved.observed_point_ids.map(String) : checked
      setSources({ ...sources, version: saved.version, observed: { ...sources.observed, point_ids: ids }, forecast: { ...sources.forecast, provider: saved.provider ?? provider } })
      setChecked(ids); setReason(''); setNotice('基地气象站已保存。')
    } catch (failure) {
      // 这里只改测点、预报来源原样带回；基地位置证明失效时后端以 DEPENDENCY_NOT_READY 拒收，要说清楚先去核实位置。
      if (epoch.current === ticket) setError(reasonCode(failure) === 'VERSION_CONFLICT' ? '这个基地的气象站刚被别人改过，请点“重新读取”后再保存。' : reasonCode(failure) === 'DEPENDENCY_NOT_READY' ? fixedStation ? '基地位置需要先重新核实，才能保存气象站。' : '基地位置需要先重新核实，才能保存气象站测点' : failureText(failure))
    } finally { if (epoch.current === ticket) setBusy(false) }
  }
  if (!allowed) return null
  const canSave = !!sources && sources.permissions?.can_configure !== false && configure
  const options = sources?.point_options ?? []
  // 原来勾过、但最近 7 天没报数的测点不在可选里，保存时会被去掉，要先说清楚。
  const dropped = (sources?.observed.point_ids ?? []).filter(id => !options.some(row => String(row.point_id) === String(id))).length
  const choices = options.map(row => <Checkbox key={row.point_id} label={row.name || (fixedStation ? '没有名字的气象站' : '未命名测点')} checked={checked.includes(String(row.point_id))} onChange={event => { const id = String(row.point_id), on = event.target.checked; setChecked(previous => on ? [...previous.filter(value => value !== id), id] : previous.filter(value => value !== id)) }} />)
  const reload = <Button disabled={busy || loading} onClick={() => setRetry(value => value + 1)}>重新读取</Button>
  if (fixedStation) {
    // 没有可选的、也没有天气预报来源时，服务端不收空的设置，不给保存
    const savable = canSave && (options.length > 0 || Boolean(sources?.forecast?.provider))
    return <section className="station-weather-sources" aria-label="气象站">
      {error && <p className="places-error" role="alert">{error}</p>}{notice && <p className="places-notice" role="status">{notice}</p>}
      {loading && <p role="status">正在读取…</p>}
      {!sources && error && reload}
      {sources && !options.length && <p>这个基地最近 7 天没有气象读数。</p>}
      {sources && (options.length > 0 || dropped > 0) && <form onSubmit={event => { void save(event) }}>
        {options.length > 0 && <fieldset disabled={busy || !canSave}><legend>气象站读数来自</legend>{choices}</fieldset>}
        {dropped > 0 && <p>原来选的有 {dropped} 个最近 7 天没有气象读数{savable ? '，保存后会去掉' : ''}。</p>}
        <div className="station-weather-sources__actions">{savable && <Button variant="primary" type="submit" disabled={busy || loading}>保存</Button>}{reload}</div>
        {!canSave && <p>你可以查看，修改要请公司负责人开通权限。</p>}
      </form>}
    </section>
  }
  return <section className="farm-section station-weather-sources" aria-label="基地气象站"><header><h2>基地气象站</h2></header>
    <p>气象站属于整个基地，这个基地的塘口和地块共用它的读数。测点要先在设备登记里接好，并且最近 7 天报过气象读数，才会出现在这里。</p>
    <p>只有地块、没有塘的基地：气象站的盒子和别的盒子一样走安装向导，选这个基地的任意一个地块；登记好以后到这里把它的测点勾上。</p>
    {error && <p className="form-error" role="alert">{error}</p>}{notice && <p className="farm-notice" role="status">{notice}</p>}
    <Select label="基地" value={stationId} placeholder="请选择基地" options={stations.map(row => ({ value: row.station_id, label: row.name }))} disabled={busy} onChange={event => setStationId(event.target.value)} />
    {!stations.length && <p>还没有基地。</p>}
    {loading && <p role="status">正在读取…</p>}
    {sources && <form onSubmit={event => { void save(event) }}>
      <fieldset disabled={busy || !canSave}>
        <legend>气象站测点</legend>
        {!options.length && <p>这个基地还没有报过气象读数的测点。</p>}
        {choices}
        {dropped > 0 && <p>原来选的测点里有 {dropped} 个最近 7 天没有报数，这里不再列出，保存后会去掉。</p>}
        {canSave && <Textarea label="原因" value={reason} maxLength={2000} onChange={event => setReason(event.target.value)} />}
      </fieldset>
      <div className="farm-actions">
        {canSave && <Button variant="primary" type="submit" disabled={busy || loading}>保存</Button>}
        {reload}
      </div>
      {!canSave && <p>你可以查看，修改要请公司负责人开通权限。</p>}
    </form>}
  </section>
}
