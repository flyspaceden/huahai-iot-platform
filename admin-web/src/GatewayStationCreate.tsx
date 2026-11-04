import { useEffect, useRef, useState } from 'react'
import { AssetDialog } from './AssetWorkspace'
import { adminApi } from './api'
import { readAuthorizedCollection } from './api/http'
import StationAddressFields from './StationAddressFields'
import StationLocationPicker from './StationLocationPicker'
import { defaultMonitoring, monitoringRequest, validMonitoring, type RemoteMonitoring } from './remoteMonitoring'

export type GatewayStation = { id: string; code: string; name: string; organizationId: string; status?: string; selectionOnly?: boolean; province?: string; city?: string; district?: string; address_detail?: string }
type Row = Record<string, unknown>
const text = (value: unknown) => typeof value === 'string' ? value : ''
const stationTypes = [
  ['CROP', '种植'], ['LIVESTOCK', '畜牧养殖'], ['POULTRY', '禽类养殖'],
  ['AQUACULTURE', '水产养殖'], ['LAB', '实验室'], ['MIXED', '综合基地'],
]
const reason = (error: unknown) => error && typeof error === 'object' && 'reasonCode' in error ? String(error.reasonCode) : ''
// 只有明确拒绝的请求可换内容；网络、服务端或未知错误均沿用原尝试。
const uncertainResult = (error: unknown) => !/^(ROLE_FORBIDDEN|SCOPE_FORBIDDEN|ORGANIZATION_NOT_FOUND|ORGANIZATION_INACTIVE|STATION_CODE_CONFLICT|STATION_CODE_EXISTS|VALIDATION_ERROR|REQUEST_VALIDATION_FAILED|IDEMPOTENCY_KEY_REUSED|IDEMPOTENCY_CONFLICT|IDEMPOTENCY_KEY_REQUIRED|IDEMPOTENCY_KEY_INVALID|ADMIN_HTTP_4\d\d|AUTH_SESSION_.*)$/.test(reason(error))
const message = (error: unknown) => {
  const code = reason(error)
  if (code.startsWith('AUTH_SESSION_')) { window.dispatchEvent(new Event('huahai-admin-session-ended')); return '登录已失效，请重新登录后核对基地列表。' }
  if (/FORBIDDEN|NOT_FOUND/.test(code)) return '没有在该经营主体下新建基地的权限，请核对账号授权。'
  if (uncertainResult(error)) return '创建结果尚未确认。请用相同内容重试确认，系统不会重复创建基地。'
  return '基地创建未完成，请核对资料后重试。'
}

export default function GatewayStationCreate({ preferredOrganization, onCreated, onClose, roles = [] }: {
  preferredOrganization?: string; onCreated: (station: GatewayStation) => void; onClose: () => void; roles?: string[];
}) {
  const [organizations, setOrganizations] = useState<Array<{ id: string; name: string }>>([])
  const [values, setValues] = useState<Record<string, string>>({})
  const [loading, setLoading] = useState(true), [busy, setBusy] = useState(false), [error, setError] = useState('')
  const [uncertain, setUncertain] = useState(false)
  const [manualAddress, setManualAddress] = useState(false)
  const [monitoring,setMonitoring]=useState<RemoteMonitoring>()
  const [loadAttempt, setLoadAttempt] = useState(0)
  const alive = useRef(true), locked = useRef(false), retry = useRef<{ body: string; key: string } | null>(null)
  useEffect(() => {
    alive.current = true
    void readAuthorizedCollection<Row>('/organizations').then(rows => {
      if (!alive.current) return
      const list = rows.filter(r => r.status === 'ACTIVE' && text(r.organization_id)).map(r => ({ id: text(r.organization_id), name: text(r.name) }))
      setOrganizations(list)
      setValues(v => ({ ...v, organization_id: list.some(o => o.id === preferredOrganization) ? preferredOrganization! : list.length === 1 ? list[0].id : '' }))
    }).catch(e => { if (alive.current) setError(reason(e).startsWith('AUTH_SESSION_') ? message(e) : '经营主体暂时无法读取，请重新读取后再填写。') }).finally(() => { if (alive.current) setLoading(false) })
    return () => { alive.current = false }
  }, [preferredOrganization, loadAttempt])
  const close = () => { if (!locked.current && !uncertain) onClose() }
  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    if (locked.current || loading) return
    const payload: Row = {}
    for (const field of ['organization_id', 'name', 'station_type', 'province', 'city', 'district', 'address_detail']) {
      payload[field] = values[field]?.trim()
      if (!payload[field]) { setError('请填写经营主体、基地名称、基地类型和完整地址。'); return }
    }
    if (!organizations.some(o => o.id === payload.organization_id)) { setError('请选择当前有权限的经营主体。'); return }
    for (const field of ['subtype', 'province', 'city', 'district']) if (values[field]?.trim()) payload[field] = values[field].trim()
    if (!values.latitude?.trim() || !values.longitude?.trim()) { setError('请在地图上选择位置，或确认使用区域定位。'); return }
    for (const field of ['latitude', 'longitude']) {
      if (!values[field]?.trim()) continue
      const value = Number(values[field]), limit = field === 'latitude' ? 90 : 180
      if (!Number.isFinite(value) || Math.abs(value) > limit) { setError('定位结果无效，请重新在地图上选择位置。'); return }
      payload[field] = value
    }
    if (monitoring) {
      if(!validMonitoring(monitoring,Number(values.longitude),Number(values.latitude))){setError('监测范围需包含基地位置，跨度为0.2至20公里。');return}
      payload.remote_monitoring=monitoringRequest(monitoring)
    }
    const body = JSON.stringify(payload)
    if (!retry.current || retry.current.body !== body) retry.current = { body, key: crypto.randomUUID() }
    locked.current = true; setBusy(true); setError('')
    try {
      const row = await adminApi.mutate<Row>('/stations', 'POST', payload, { idempotencyKey: retry.current.key })
      if (!alive.current) return
      if (!text(row.station_id) || !text(row.station_code) || !text(row.organization_id)) {
        setUncertain(true); setError('基地创建响应尚待确认，请用原内容重试确认。'); return
      }
      onCreated({ id: text(row.station_id), code: text(row.station_code), name: text(row.name), organizationId: text(row.organization_id), status: text(row.status), province: text(row.province), city: text(row.city), district: text(row.district), address_detail: text(row.address_detail) })
    } catch (e) {
      if (alive.current) {
        setError(message(e))
        setUncertain(uncertainResult(e))
      }
    } finally { locked.current = false; if (alive.current) setBusy(false) }
  }
  const input = (name: string, label: string, maxLength: number, type = 'text') => <label>{label}<input aria-label={label} type={type} maxLength={maxLength} step={type === 'number' ? 'any' : undefined} value={values[name] ?? ''} onChange={e => setValues(v => ({ ...v, [name]: e.target.value }))} /></label>
  return <AssetDialog title="新建基地" onClose={close}>
    <p>先创建基地档案，再将网关归到这个基地。基地编号由系统生成；创建和启用是两个步骤。</p>
    {loading && <p role="status">正在读取可选经营主体…</p>}
    {!loading && !organizations.length && !error && <p role="alert">没有可用的经营主体，请先核对主体状态和账号权限。</p>}
    {!loading && !organizations.length && error && <button type="button" className="secondary" onClick={() => { setLoading(true); setError(''); setLoadAttempt(n => n + 1) }}>重新读取经营主体</button>}
    {uncertain && <p role="status">上次结果尚未确认，资料暂时锁定；重试会沿用原请求。</p>}
    <form onSubmit={submit}>
      <fieldset disabled={loading || busy || uncertain} className="asset-fields"><div className="mutation-grid">
        <label>经营主体 *<select aria-label="经营主体" required value={values.organization_id ?? ''} onChange={e => setValues(v => ({ ...v, organization_id: e.target.value }))}><option value="">请选择经营主体</option>{organizations.map(o => <option key={o.id} value={o.id}>{o.name}</option>)}</select></label>
        <label>基地名称 *<input aria-label="基地名称" required maxLength={256} value={values.name ?? ''} onChange={e => setValues(v => ({ ...v, name: e.target.value }))} /></label>
        <label>基地类型 *<select aria-label="基地类型" required value={values.station_type ?? ''} onChange={e => setValues(v => ({ ...v, station_type: e.target.value }))}><option value="">请选择基地类型</option>{stationTypes.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
        {input('subtype', '具体用途（选填）', 128)}
      </div><StationAddressFields value={values} onChange={address => {setMonitoring(undefined);setValues(v => ({ ...v, ...address, latitude: '', longitude: '' }))}} required manual={manualAddress} onManualChange={setManualAddress} /><StationLocationPicker disabled={loading || busy || uncertain} value={values} monitoring={monitoring} canConfirm={roles.includes('PLATFORM_SUPER_ADMIN')} onMonitoringChange={setMonitoring} onChange={position => {setValues(v => ({ ...v, ...position }));setMonitoring(defaultMonitoring(Number(position.longitude),Number(position.latitude)))}} /></fieldset>
      <p>地图位置由系统记录；区域定位仍需核验，不代表基地真实边界。</p>
      {error && <p role="alert" className="form-error">{error}</p>}
      <div className="drawer-actions"><button type="button" className="secondary" disabled={busy || uncertain} onClick={close}>取消</button><button type="submit" disabled={busy || loading || !organizations.length}>{busy ? '正在创建…' : uncertain ? '重试确认创建结果' : '创建基地'}</button></div>
    </form>
  </AssetDialog>
}
