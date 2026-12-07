import {abbreviateIdentifier} from './identifierText'
import Identifier from './Identifier'
import {useAdminPond,usePondApi,pondContextError} from './AdminPondContext'
import { usePermissionCheck } from './PermissionContext'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { adminApi } from './api'
import type { Gateway, Station } from './types'
import './MqttWorkspace.css'
import { Button, PageHeader, Select, Table, Textarea } from './design'

type Action = 'ENROLL' | 'ROTATE' | 'REVOKE'
interface Identity { gateway_id: string; gateway_code: string; node_id: string; status: string; sync_status: string; credential_version: number; expires_at: string | null; last_sync_error: string | null; latest_received_at: string | null; latest_stored_at: string | null; can_renew?: boolean }
interface RequestRecord { id: string; gateway_id: string; action: string; status: string; created_at: string; version?: number; can_review?: boolean; can_cancel?: boolean; migration_phase?: string | null; maintenance_required?: boolean }
interface Snapshot {unit_id:string; identities: Identity[]; requests: RequestRecord[]; actions: { request: boolean; review?: boolean }; direct_management?: boolean; deployment_ready: boolean; endpoint: null | { host: string; port: number; tls: true } }
const labels: Record<string, string> = { ENROLL: '申请接入', ROTATE: '申请轮换凭证', REVOKE: '申请撤销接入', ACTIVE: '凭证有效', PENDING: '待处理', PENDING_REVIEW: '待审批', PENDING_APPROVAL: '待审批', APPROVED: '已批准', REJECTED: '已拒绝', APPLIED: '已应用', REVOKED: '已撤销', EXPIRED: '已过期', SYNCED: '已同步', FAILED: '同步失败', DISABLED: '已停用' }
const label = (value: string) => ({ APPROVED: '等待配置', APPLYING: '配置中', FAILED: '配置失败', CANCELLED: '已取消', NOT_ENROLLED: '未登记 MQTT', NOT_CONFIGURED: '尚未配置' }[value] ?? labels[value] ?? '待核验')
const migrationLabel = (record: RequestRecord) => record.maintenance_required ? '需要先升级或现场维护，原凭证未更换' : ({ PREPARING: '准备新凭证，保留原凭证', WAITING_DEVICE: '等待设备保存并验证新凭证', DEVICE_CONFIRMED: '设备已确认，等待服务端切换', COMMITTED: '新凭证已生效，正在停用旧凭证', COMPLETE: '设备迁移完成，旧凭证已停用', EXPIRED: '迁移窗口已结束，原凭证保持原到期时间' }[record.migration_phase ?? ''] ?? label(record.status))
const time = (value: string | null) => value && Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString('zh-CN', { hour12: false, timeZone: 'Asia/Shanghai' }) : '尚未获取'
function errorMessage(reason: unknown, fallback = '请求未确认成功，请检查网络后重试。相同内容重试不会重复创建申请。', unitType?: string | null) {
  const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''
  if (/POND|COLLECTION_TARGET/.test(code))return pondContextError(reason, unitType)
  if (code.startsWith('AUTH_SESSION_')) window.dispatchEvent(new Event('huahai-admin-session-ended'))
  return ({ MQTT_ADMIN_DISABLED: 'MQTT 管理模块尚未配置，请联系管理员。', MQTT_REQUEST_PENDING: '此网关已有待处理申请，可能正在等待审批或执行配置，请刷新查看进度。', MQTT_REVIEW_FORBIDDEN: '不能审批自己的申请或取消他人的申请，请核对申请人与当前账号。', MQTT_GATEWAY_BINDING_FROZEN: '网关归属已冻结，不能通过此申请改变绑定，请联系管理员核验。', MQTT_REQUEST_IMMUTABLE: '申请已进入不可变更的状态，不能继续审批或取消，请刷新查看结果。', VERSION_PRECONDITION_REQUIRED: '缺少操作所需的版本信息，请刷新后重新核对。', MQTT_SOURCE_POLICY_FORBIDDEN: '当前只允许隔离联调基地申请 MQTT。', MQTT_ACTION_UNAVAILABLE: '当前身份状态不支持该操作，请刷新核对。', IDEMPOTENCY_CONFLICT: '请求内容已变化，请核对后重新申请。', ADMIN_CAPABILITY_DISABLED: 'MQTT 管理模块尚未配置，请联系管理员。', ROLE_FORBIDDEN: '当前账号没有执行此操作的权限。', SCOPE_FORBIDDEN: '当前基地不在授权范围内。', VERSION_CONFLICT: '设备版本已变化，请刷新后重新核对。' }[code] ?? fallback)
}

export default function MqttWorkspace({ station, gateways, roles }: { station?: Station; gateways: Gateway[]; roles: string[] }) {
  const pond=useAdminPond();if(adminApi.mode==='api'&&!pond?.unit)return <p className="boundary-note">请先选择塘口</p>
  return <MqttStation key={pond?.scopeKey ?? station?.id ?? station?.code ?? 'none'} station={station} gateways={gateways} roles={roles} />
}
function MqttStation({ station, gateways, roles }: { station?: Station; gateways: Gateway[]; roles: string[] }) {
  const pondApi=usePondApi()
  const [data, setData] = useState<Snapshot | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [gatewayId, setGatewayId] = useState('')
  const [action, setAction] = useState<Action>('ENROLL')
  const [reason, setReason] = useState('')
  const [selectedRequest, setSelectedRequest] = useState<{ id: string; mode: 'review' | 'cancel' } | null>(null)
  const [decision, setDecision] = useState<'APPROVE' | 'REJECT'>('APPROVE')
  const [note, setNote] = useState('')
  const alive = useRef(true), serial = useRef(0), submitting = useRef(false)
  const retry = useRef<{ content: string; key: string } | null>(null)
  const requestRetries = useRef(new Map<string, string>())
  const readAbort = useRef<AbortController | null>(null)
  const available = gateways.filter(g => g.id && g.stationId === station?.id)
  const availableKey = available.map(g=>g.id).sort().join(':')
  const identity = data?.identities.find(i => i.gateway_id === gatewayId)
  const enrolled = Boolean(identity && identity.credential_version > 0)
  const permission = usePermissionCheck()
  const allowed = pondApi.context?.canWrite===true && adminApi.mode === 'api' && data?.actions.request === true && permission('/mqtt/requests', 'POST', roles.some(r => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR'].includes(r)))
  async function load() {
    readAbort.current?.abort()
    const request = ++serial.current
    if (!station?.id || adminApi.mode !== 'api' || pondApi.context?.gatewaysLoading) {
      setLoading(Boolean(pondApi.context?.gatewaysLoading)); setError(''); setData(null); return
    }
    const controller = new AbortController(); readAbort.current = controller
    setLoading(true); setError(''); setData(null)
    try {
      const result = await pondApi.read<Snapshot>(`/mqtt/stations/${encodeURIComponent(station.id)}`, controller.signal)
      if (controller.signal.aborted || !alive.current || request !== serial.current) return
      if (!result || result.unit_id!==pondApi.context?.unit?.unit_id || !Array.isArray(result.identities) || !Array.isArray(result.requests) || typeof result.actions?.request !== 'boolean' || result.identities.some(row=>!available.some(g=>g.id===row.gateway_id)) || result.requests.some(row=>typeof row.id!=='string'||!row.id||typeof row.gateway_id!=='string'||!row.gateway_id)) throw new Error('INVALID_RESPONSE')
      if (alive.current && request === serial.current) setData(result)
    } catch (e) { if (!controller.signal.aborted && alive.current && request === serial.current) setError(errorMessage(e, '暂时无法读取接入记录，请刷新重试。', pondApi.context?.unit?.unit_type)) }
    finally { if (!controller.signal.aborted && alive.current && request === serial.current) setLoading(false) }
  }
  useEffect(() => { alive.current = true; void load(); return () => { alive.current = false; serial.current++; readAbort.current?.abort() } }, [station?.id, availableKey, pondApi.context?.gatewaysLoading])
  const currentRequest = data?.requests.find(r => r.id === selectedRequest?.id)
  const currentGateway=(r:RequestRecord)=>available.some(g=>g.id===r.gateway_id)
  const requestGatewayName=(r:RequestRecord)=>available.find(g=>g.id===r.gateway_id)?.name??'历史盒子 · '+r.gateway_id.slice(-8)
  const validVersion = (r: RequestRecord) => Number.isSafeInteger(r.version) && (r.version ?? -1) >= 0
  async function actOnRequest(event: FormEvent) {
    event.preventDefault()
    const record = currentRequest, mode = selectedRequest?.mode
    if (submitting.current || !pondApi.context?.canWrite || loading || !record || !currentGateway(record) || !mode || !validVersion(record) || adminApi.mode !== 'api') return
    if (mode === 'review' ? record.can_review !== true || !note.trim() : record.can_cancel !== true) return
    const version = record.version as number
    const path = `/mqtt/requests/${encodeURIComponent(record.id)}/${mode}`
    const body = mode === 'review' ? { decision, version, note: note.trim() } : { version }
    const content = JSON.stringify([path, body])
    let key = requestRetries.current.get(content)
    if (!key) { key = crypto.randomUUID(); requestRetries.current.set(content, key) }
    submitting.current = true; setBusy(true); setError(''); setMessage('')
    try {
      await pondApi.mutate(path, 'POST', body, { version, idempotencyKey: key })
      if (!alive.current) return
      requestRetries.current.delete(content); setSelectedRequest(null); setNote('')
      setMessage(mode === 'cancel' ? '申请已取消。' : decision === 'APPROVE' ? '审批已通过，等待配置；这不代表设备已经在线。' : '申请已拒绝。')
      await load()
    } catch (e) { if (alive.current) setError(errorMessage(e, undefined, pondApi.context?.unit?.unit_type)) }
    finally { submitting.current = false; if (alive.current) setBusy(false) }
  }
  async function submit(event: FormEvent) {
    event.preventDefault()
    if (submitting.current || !allowed || !station?.id || !available.some(g => g.id === gatewayId) || !reason.trim()) return
    if (action !== 'ENROLL' && (!enrolled || (identity?.status === 'REVOKED' && identity.can_renew !== true))) { setError('请先选择可维护的已有接入身份。'); return }
    if (action === 'ENROLL' && enrolled) { setError('该网关已有 MQTT 身份，请选择轮换或撤销操作。'); return }
    const body = { station_id: station.id, gateway_id: gatewayId, action, expected_version: identity?.credential_version ?? 0, reason: reason.trim() }
    const content = JSON.stringify(body)
    if (retry.current?.content !== content) retry.current = { content, key: crypto.randomUUID() }
    submitting.current = true; setBusy(true); setError(''); setMessage('')
    try {
      const response = await pondApi.mutate<{ status?: string; review_policy?: string }>('/mqtt/requests', 'POST', body, { idempotencyKey: retry.current.key })
      if (!alive.current) return
      retry.current = null; setReason(''); setMessage(response?.review_policy === 'DIRECT_LOGIN' ? '操作已直接授权，无需额外审批；等待设备账号配置完成。配置完成不代表设备已经上传数据。' : '申请已提交，等待处理；设备接入状态尚未因此改变。'); await load()
    } catch (e) { if (alive.current) setError(errorMessage(e, undefined, pondApi.context?.unit?.unit_type)) }
    finally { submitting.current = false; if (alive.current) setBusy(false) }
  }
  return <section className="workspace-block mqtt-workspace" aria-labelledby="mqtt-title">
    <PageHeader title="MQTT 接入" description={`${station?.name ?? '请先选择基地'}：管理设备接入申请，不在此填写数据库密码或内部编号。`} actions={<Button disabled={busy || loading || !station?.id} onClick={() => void load()}>刷新接入状态</Button>} />
    {!station?.id && <p role="status">请先选择已建档的基地。</p>}
    {adminApi.mode !== 'api' && <p role="status">演示环境不提交设备接入申请。</p>}
    {loading && <p role="status">正在读取接入记录…</p>}
    {error && <p className="mqtt-notice" role="alert">{error}</p>}
    {message && <p role="status">{message}</p>}
    {data && <>
      {data.direct_management && <p className="mqtt-notice">直接管理已启用：提交接入或凭证操作后由系统执行，无需第二人审批。未标定数据可以采集，质量标为待核验，不自动启用设备控制。</p>}
      <p className="mqtt-notice">{data.deployment_ready && data.endpoint ? `接收地址：${data.endpoint.host}，端口：${data.endpoint.port}，必须使用加密连接。` : '消息接收服务尚未发布。现在只能准备接入申请，提交不代表设备已启用或已联网。'}</p>
      <p>服务器同步状态、设备确认、收到采样和成功入库分别显示。设备迁移完成后才会停用旧凭证。</p>
      <Table caption="MQTT 接入身份" rows={data.identities} rowKey="gateway_id" emptyText="该塘尚无 MQTT 接入身份。" columns={[
        { key: 'gw', title: '网关 / 节点', minWidth: 200, render: i => <><Identifier value={String(i.gateway_code??'—')}/><small><Identifier value={String(i.node_id??'—')}/></small></> },
        { key: 'status', title: '凭证状态', minWidth: 140, render: i => i.can_renew === true ? '已到期，可申请续期' : label(i.status) },
        { key: 'sync', title: '服务器同步状态', minWidth: 160, render: i => <>{i.sync_status === 'SYNCED' ? '服务器已同步' : label(i.sync_status)}{i.last_sync_error && <small>同步异常，请联系管理员核验。</small>}</> },
        { key: 'ver', title: '版本 / 到期时间', minWidth: 170, render: i => <>{i.credential_version}<small>{time(i.expires_at)}</small></> },
        { key: 'recv', title: '最后收到采样', minWidth: 160, render: i => time(i.latest_received_at) },
        { key: 'stored', title: '最后成功入库', minWidth: 160, render: i => time(i.latest_stored_at) },
      ]} />
      {allowed ? <form className="mqtt-form" onSubmit={submit}><h2>提交接入申请</h2><fieldset disabled={busy}><Select label="选择网关" required value={gatewayId} onChange={e => { setGatewayId(e.target.value); setAction('ENROLL') }} placeholder="请选择当前塘口的网关" options={available.map(g => ({ value: g.id!, label: `${g.name}（${abbreviateIdentifier(String(g.code??'—'))}）` }))} /><Select label="申请操作" value={action} onChange={e => setAction(e.target.value as Action)} options={[{ value: 'ENROLL', label: '申请接入', disabled: enrolled }, { value: 'ROTATE', label: identity?.can_renew === true ? '申请到期续期' : '申请轮换凭证', disabled: !enrolled || (identity?.status === 'REVOKED' && identity.can_renew !== true) }, { value: 'REVOKE', label: '申请撤销接入', disabled: !enrolled || (identity?.status === 'REVOKED' && identity.can_renew !== true) }]} /><Textarea fieldClassName="mqtt-reason" label="申请原因" required maxLength={1000} value={reason} onChange={e => setReason(e.target.value)} placeholder="说明设备用途或变更原因" /></fieldset>{!available.length && <p>当前塘口没有可关联的网关，请先在网关页面建档。</p>}{action === 'ROTATE' && <p className="mqtt-notice">新凭证需经受控交付由设备保存并验证。旧程序须先升级或现场维护；增加探头只需更新采集配置。</p>}{action === 'REVOKE' && <p className="mqtt-notice">撤销生效后，该接入身份将无法继续上传。提交前请核对设备。</p>}<Button type="submit" variant="primary" disabled={busy || loading || !available.some(g => g.id === gatewayId) || !reason.trim()}>{busy ? '正在提交…' : '提交申请'}</Button></form> : <p>当前账号只能查看接入记录，不能提交申请。</p>}
      <h2>申请记录</h2><Table caption="申请记录" rows={data.requests} rowKey="id" emptyText="暂无接入申请。" columns={[
        { key: 'gw', title: '网关', minWidth: 200, render: r => <>{requestGatewayName(r)}<small>申请编号：<Identifier value={String(r.id??'—')}/></small></> },
        { key: 'action', title: '操作', minWidth: 130, render: r => label(r.action) },
        { key: 'status', title: '处理状态', minWidth: 200, render: r => migrationLabel(r) },
        { key: 'created', title: '申请时间', minWidth: 160, render: r => time(r.created_at) },
        { key: 'ops', title: '处理申请', minWidth: 190, render: r => <div className="mqtt-row-actions">{r.can_review === true && currentGateway(r) && validVersion(r) && <Button disabled={busy || loading || !pondApi.context?.canWrite} onClick={() => { setSelectedRequest({ id: r.id, mode: 'review' }); setDecision('APPROVE'); setNote(''); setError(''); setMessage('') }}>审批</Button>}{r.can_cancel === true && currentGateway(r) && validVersion(r) && <Button disabled={busy || loading || !pondApi.context?.canWrite} onClick={() => { setSelectedRequest({ id: r.id, mode: 'cancel' }); setNote(''); setError(''); setMessage('') }}>取消申请</Button>}</div> },
      ]} />
      {currentRequest && selectedRequest && currentGateway(currentRequest) && validVersion(currentRequest) && (selectedRequest.mode === 'review' ? currentRequest.can_review === true : currentRequest.can_cancel === true) && <form className="mqtt-form mqtt-review" onSubmit={actOnRequest} aria-label={selectedRequest.mode === 'review' ? '审批接入申请' : '确认取消申请'}>
        <h2>{selectedRequest.mode === 'review' ? '审批接入申请' : '确认取消申请'}</h2>
        <p>网关：{requestGatewayName(currentRequest)}；申请编号：<Identifier value={String(currentRequest.id??'—')}/>；操作：{label(currentRequest.action)}；版本：{currentRequest.version}。</p>
        {selectedRequest.mode === 'review' ? <fieldset disabled={busy}><Select label="审批决定" value={decision} onChange={e => setDecision(e.target.value as 'APPROVE' | 'REJECT')} options={[{ value: 'APPROVE', label: '同意' }, { value: 'REJECT', label: '拒绝' }]} /><Textarea fieldClassName="mqtt-reason" label="审批意见" required maxLength={1000} value={note} onChange={e => setNote(e.target.value)} /></fieldset> : <p>取消这份申请不会撤销已经生效的设备凭证。</p>}
        {selectedRequest.mode === 'review' && <p className="mqtt-notice">同意后需等待配置执行。审批通过不代表设备已联网或已上传数据。</p>}
        <div className="mqtt-row-actions"><Button type="submit" variant="primary" disabled={busy || loading || (selectedRequest.mode === 'review' && !note.trim())}>{busy ? '正在处理…' : selectedRequest.mode === 'review' ? '提交审批' : '确认取消申请'}</Button><Button disabled={busy} onClick={() => setSelectedRequest(null)}>关闭操作</Button></div>
      </form>}
    </>}
  </section>
}
