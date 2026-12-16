import { probeReferenceName } from './probeReference'
import { busCountFrom, busName, NO_CONFIG_TARGET, soleBus } from './busName'
import {abbreviateIdentifier} from './identifierText'
import { timeZoneLabel as zoneLabel } from './timeZoneLabel'
import { useContext, useEffect, useRef, useState } from 'react'
import { FarmClient, FarmRequestError, farmError } from './api/farm'
import type { FarmPage } from './farmTypes'
import { PermissionContext } from './PermissionContext'
import { companyFunctionAccess, operationAllowed } from './functionPermissions'
import './FarmCollectionEquipment.css'
import { Button } from './design'

type Discrepancy = { state: 'CLEAR' | 'NEEDS_REVIEW'; reason_codes: string[]; change_ids: string[] }
type Expected = { kind: 'GATEWAY' | 'SENSOR'; id: string; version: number }
type Candidate = { technical_asset_id: string; name: string; bus_id: string; modbus_address: number; channel_count: number; physical_asset_id?: string | null; registration_state?: string; expected?: Expected[] }
type Deployment = { period_id?: string; station_id?: string; station_name?: string; unit_id?: string; unit_name?: string; unit_code?: string; valid_from?: string; valid_until?: string; business_timezone?: string }
type Control = { state: string; generation?: number; confirmation_snapshot?: { generation: number; deployment_version: number; unit_id: string; equipment_set_hash: string } | null }
type Sync = { status: string; desired_revision?: number; reported_revision?: number | null }
type Item = {
  buses?: Array<{ bus_id: string }>;
  kind?: 'GATEWAY' | 'SENSOR'; equipment_id?: string; change_id?: string; source_id?: string; gateway_id?: string; physical_asset_id?: string; name?: string; version?: number; managed?: boolean; expected: Expected[]; allowed_actions: string[];
  current_deployment?: Deployment | null; current_installation?: { gateway_id: string; resolution_state?: string; channel_instance_ids?: string[] } | null; technical_sync?: Sync; control?: Control; business_timezone?: string; station_name?: string;
  channels?: Array<{ channel_instance_id?: string; gateway_id?: string; channel_key?: string; metric_name?: string; name?: string; metric_code?: number }>; deployments?: Deployment[]; installations?: Deployment[];
  revision?: number; change_kind?: string; operation?: string; occurred_at?: string; received_at?: string; reason?: string; review_status?: string; summary?: string;
  discrepancy?: Discrepancy; config_revision?: number; registration_candidates?: Candidate[]; target_gateway_id?: string; target_technical_asset_id?: string | null; target_bus_id?: string; target_modbus_address?: number;
}
type GatewayOption = { gateway_id: string; name: string; version: number; config_revision: number; buses: Array<{ bus_id: string }>; registration_candidates?: Candidate[]; current_deployment?: Deployment; station_name?: string; business_timezone?: string }
type UnitOption = { unit_id: string; station_id: string; station_name: string; name: string; code: string; area_value?: string; area_unit?: string }
type Options = { kind: string; source_id: string; expected: Expected[]; source: Item; gateways: GatewayOption[]; units: UnitOption[]; change?: Item }
type Receipt = { receipt_id: string; revision: number; business_effect: string; resources: Expected[]; review_status: string; technical_sync: Record<string, Sync>; control: Record<string, Control> }
type PendingReading = { event_id: string; observed_at: string; received_at: string; gateway_id: string; physical_asset_id: string; channel_id: string; metric_code: number; metric_name: string | null; unit: string | null; value_text: string | null; source_type: string; data_truth: string; quality_flags: { quality: string; calibration_state: string; control_eligible: false }; resolution_state: 'UNPROVEN' | 'CONFLICT'; collection_reason: string; related_change_ids: string[]; read_only: true }
type PendingPage = { items: PendingReading[]; has_more: boolean; next_cursor: string | null; time_from: string; time_to: string }
const emptyReadings = () => ({ open: false, loading: false, items: [] as PendingReading[], cursor: '', from: '', to: '', window: null as { time_from: string; time_to: string } | null, error: '' })
type PlanSide = { gateway_id: string; expected_config_revision: number; plan_hash: string; requires_point_creation: boolean; already_configured?: boolean }
type ConfigurationPlan = { change_id: string; physical_asset_id: string; source: PlanSide; target: PlanSide; device_applied: false }
type ImportReceipt = { receipt_id: string; side: 'SOURCE' | 'TARGET'; gateway_id: string; revision: number; payload_hash: string; device_applied: false; application_status: string; sync_status?: string }
type Command = { userId: string; company: string; action: string; path: string; body: Record<string, unknown>; attempted: boolean; gatewayLabels?: Record<string, string>; gatewayId?: string; requiresPointCreation?: boolean }
const actions: Record<string, [string, string]> = { REGISTER: ['register', '确认登记探头'], DEPLOY: ['deploy', '整盒换塘'], TRANSFER: ['transfer', '更换盒子'], CORRECT: ['correct', '更正登记'], VOID: ['void', '撤销登记'], REVIEW: ['review', '事后复核'], CONTROL_PAUSE: ['control_pause', '暂停原控制关系'], CONTROL_RECONFIRM: ['control_reconfirm', '重新确认控制关系'] }
const labels: Record<string, string> = { POSTED: '已登记', VOIDED: '已撤销', PENDING: '待复核', EXEMPT: '本人提交，免复核', VERIFIED: '复核无误', NEEDS_CORRECTION: '需要更正', PENDING_CONFIGURATION: '待更新配置', REQUIRES_ADMISSION: '待完成设备准入', WAITING_DEVICE: '等待设备同步', APPLIED: '设备已应用', NOT_CONFIGURED: '尚未配置', PAUSED: '控制关系已暂停', RECONFIRMED: '控制关系已确认', DEPLOY: '整盒换塘', TRANSFER: '探头换盒', REGISTER: '探头登记', CORRECT: '登记更正', VOID: '登记撤销' }
const metrics: Record<string, string> = { 41201: '水温', 41202: '酸碱度（pH）', 41203: '浊度', 41204: '电导率', 41206: '溶解氧', 41207: '氨氮', 41208: '亚硝酸盐', 41209: '蓝绿藻浓度' }
const root = '/collection', ident = (value: unknown): value is string => typeof value === 'string' && /^[\w-]{1,100}$/.test(value)
const expectedValid = (value: unknown): value is Expected[] => Array.isArray(value) && value.length > 0 && value.length <= 8 && value.every(row => row && ['GATEWAY', 'SENSOR'].includes(row.kind) && ident(row.id) && Number.isSafeInteger(row.version) && row.version >= 0) && new Set(value.map(row => row.kind + ':' + row.id)).size === value.length
const failureCode = (value: unknown) => value && typeof value === 'object' && 'reasonCode' in value ? String(value.reasonCode) : ''
const accessDenied = (value: unknown) => value instanceof FarmRequestError && [401, 403].includes(value.status) || ['AUTH_REQUIRED', 'AUTH_SESSION_REQUIRED', 'AUTH_SESSION_INVALID', 'AUTH_SESSION_EXPIRED', 'AUTH_SESSION_REVOKED', 'AUTH_SESSION_TOKEN_REUSED', 'AUTH_MFA_ASSURANCE_REQUIRED', 'SCOPE_FORBIDDEN', 'ROLE_FORBIDDEN', 'FUNCTION_FORBIDDEN', 'SURFACE_FORBIDDEN', 'ADMIN_HTTP_401', 'ADMIN_HTTP_403'].includes(failureCode(value))
const receiptMissing = (value: unknown) => value instanceof FarmRequestError && value.status === 404 || ['RESOURCE_NOT_FOUND', 'ADMIN_HTTP_404'].includes(failureCode(value))
const writeRejected = (value: unknown) => !accessDenied(value) && (value instanceof FarmRequestError && value.status >= 400 && value.status < 500 && ![408, 429].includes(value.status) || ['VERSION_CONFLICT', 'VALIDATION_FAILED', 'RESOURCE_NOT_FOUND', 'ADMIN_HTTP_400', 'ADMIN_HTTP_404', 'ADMIN_HTTP_409', 'ADMIN_HTTP_422'].includes(failureCode(value)))
const technicalRef = (value: unknown): value is string => typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(value)
const candidateValid = (row: Candidate) => technicalRef(row.technical_asset_id) && technicalRef(row.bus_id) && Number.isInteger(row.modbus_address) && row.modbus_address >= 1 && row.modbus_address <= 247
const targetCandidates = (target: GatewayOption | undefined, source: Item | undefined) => (target?.registration_candidates || []).filter(row => candidateValid(row) && (row.physical_asset_id === null || ident(source?.physical_asset_id || source?.equipment_id) && row.physical_asset_id === (source?.physical_asset_id || source?.equipment_id)))
const registerCandidates = (source: Item) => (source.registration_candidates || []).filter(row => candidateValid(row) && (row.registration_state === 'NEW' && row.physical_asset_id === null || row.registration_state === 'RESTORABLE' && ident(row.physical_asset_id) && expectedValid(row.expected)))
function mergeExpected(expected: Expected[], extra: Expected[]) { if (extra.length && !expectedValid(extra)) throw new Error('设备版本未确认，请重新读取'); for (const row of extra) { const old = expected.find(item => item.kind === row.kind && item.id === row.id); if (old && old.version !== row.version) throw new Error('设备版本已变化，请重新读取'); if (!old) expected.push({ ...row }) } if (!expectedValid(expected)) throw new Error('设备版本未确认，请重新读取') }
const needsReview = (row?: Item | null) => row?.discrepancy?.state === 'NEEDS_REVIEW'
function registrationOutputs(row?: Item | null) {
  const current = row?.current_installation, ids = current?.channel_instance_ids
  if (row?.kind !== 'SENSOR' || needsReview(row) || current?.resolution_state !== 'RESOLVED' || !ident(current.gateway_id) || !Array.isArray(ids) || !ids.length || !ids.every(ident) || new Set(ids).size !== ids.length) return []
  const matches = ids.map(key => (Array.isArray(row.channels) ? row.channels : []).filter(channel => channel && channel.channel_instance_id === key && channel.gateway_id === current.gateway_id))
  return matches.every(rows => rows.length === 1) ? matches.map(([channel], index) => ({ id: ids[index], label: channel.metric_name || channel.name || metrics[String(channel.metric_code)] || '指标名称待核对' })) : []
}
const rowId = (row: Item) => row.equipment_id || row.change_id || ''
const zone = (row?: Item) => row?.business_timezone || row?.current_deployment?.business_timezone || 'UNKNOWN'
const place = (row?: { current_deployment?: Deployment | null; discrepancy?: Discrepancy } & Deployment) => { if (row?.discrepancy?.state === 'NEEDS_REVIEW') return '归属待核对'; const d = row?.current_deployment || row; return d ? [d.station_name, d.unit_code, d.unit_name].filter(Boolean).join(' / ') || (d.unit_id ? '塘名待读取' : '尚未登记塘') : '尚未登记塘' }
const state = (value?: string | Sync | Control) => labels[typeof value === 'string' ? value : value && ('status' in value ? value.status : value.state) || ''] || '状态待核对'
function parseTime(value: string) {
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(\.\d{1,9})?)?(Z|[+-]\d{2}:\d{2})$/i.exec(value)
  if (!match || +match[1] < 1 || +match[4] > 23 || +match[5] > 59 || +(match[6] || 0) > 59 || match[8] !== 'Z' && (+match[8].slice(1, 3) > 23 || +match[8].slice(4) > 59)) throw new Error('请填写含时区的正确实际时间')
  const day = new Date(0); day.setUTCFullYear(+match[1], +match[2] - 1, +match[3]); day.setUTCHours(0, 0, 0, 0)
  if (day.getUTCFullYear() !== +match[1] || day.getUTCMonth() !== +match[2] - 1 || day.getUTCDate() !== +match[3] || !Number.isFinite(Date.parse(value))) throw new Error('请核对实际发生日期')
  return { instant: Date.parse(value), fraction: match[7] || '' }
}
function wall(instant: number, timeZone: string) {
  const parts = new Intl.DateTimeFormat('en-GB', { timeZone, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' }).formatToParts(new Date(instant))
  const result: Record<string, number> = {}; for (const part of parts) if (['year', 'month', 'day', 'hour', 'minute', 'second'].includes(part.type)) result[part.type] = Number(part.value)
  if (!['year', 'month', 'day', 'hour', 'minute', 'second'].every(key => Number.isInteger(result[key])) || parts.some(part => part.type === 'dayPeriod')) throw new Error('时间换算不可用，请填写完整时间')
  return result
}
const utc = (parts: Record<string, number>) => { const d = new Date(0); d.setUTCFullYear(parts.year, parts.month - 1, parts.day); d.setUTCHours(parts.hour, parts.minute, parts.second, 0); return d.getTime() }
const pad = (value: number, length = 2) => String(value).padStart(length, '0')
export function collectionWall(value: string, timeZone: string) { const p = wall(parseTime(value).instant, timeZone); return `${pad(p.year, 4)}-${pad(p.month)}-${pad(p.day)}T${pad(p.hour)}:${pad(p.minute)}` }
export function collectionInstant(value: string, timeZone: string, original: string) {
  const parsed = original ? parseTime(original) : null; if (parsed && value === collectionWall(original, timeZone)) return original
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/.exec(value); if (!match) throw new Error('请选择完整的日期与时间')
  const parts = { ...(parsed ? wall(parsed.instant, timeZone) : { second: 0 }), year: +match[1], month: +match[2], day: +match[3], hour: +match[4], minute: +match[5] }, local = utc(parts), offsets = new Set<number>()
  for (let h = -72; h <= 72; h += 3) { const instant = local + h * 3600000; offsets.add(utc(wall(instant, timeZone)) - Math.floor(instant / 1000) * 1000) }
  const candidates = [...offsets].map(offset => local - offset).filter(instant => { const actual = wall(instant, timeZone); return Object.keys(parts).every(key => actual[key] === parts[key as keyof typeof parts]) })
  if (candidates.length !== 1) throw new Error('这段当地时间不存在或出现两次，请填写带时区的完整时间')
  const instant = new Date(candidates[0]).toISOString()
  return parsed ? instant.replace(/\.\d{3}Z$/, parsed.fraction + 'Z') : instant
}
export function collectionTime(value?: string, timeZone?: string) { try { const chosen = !timeZone || timeZone === 'UNKNOWN' ? 'UTC' : timeZone; return collectionWall(value || '', chosen).replace('T', ' ') + ' ' + zoneLabel(chosen) } catch { return '时间待核对' } }
const blank = () => ({ occurredAt: new Date().toISOString(), reason: '', stationId: '', targetId: '', busId: '', address: '', candidate: '', targetMode: 'NEW', targetCandidate: '', decision: 'VERIFIED' })
function validCommand(command: Command | null, userId: string, company: string) {
  if (!command || command.userId !== userId || command.company !== company || typeof command.attempted !== 'boolean' || !command.body || !ident(command.body.client_command_id) || typeof command.body.reason !== 'string' || !command.body.reason.trim()) return false
  if (command.action === 'CONFIGURATION_IMPORT') return /^\/collection\/changes\/[\w-]+\/configuration-plan\/imports$/.test(command.path) && command.body.expected_change_id === command.path.split('/')[3] && ['SOURCE', 'TARGET'].includes(String(command.body.side)) && Number.isSafeInteger(command.body.expected_config_revision) && Number(command.body.expected_config_revision) >= 1 && /^[a-f0-9]{64}$/.test(String(command.body.plan_hash)) && ident(command.gatewayId) && typeof command.requiresPointCreation === 'boolean'
  return Boolean(actions[command.action] && /^\/collection\/(gateways\/[\w-]+\/(deployment-moves|control-pauses|control-reconfirmations)|sensor-assets\/(registrations|[\w-]+\/transfers)|changes\/[\w-]+\/(corrections|voids|reviews))$/.test(command.path) && expectedValid(command.body.expected))
}
function validatePending(value: PendingPage, sensor: string, window?: { time_from: string; time_to: string } | null, cursor = '') {
  const from = parseTime(value.time_from).instant, to = parseTime(value.time_to).instant
  if (to <= from || to - from > 31 * 86400000 || window && (value.time_from !== window.time_from || value.time_to !== window.time_to) || !Array.isArray(value.items) || value.items.length > 200 || typeof value.has_more !== 'boolean' || value.has_more && (!value.next_cursor || value.next_cursor === cursor || value.next_cursor.length > 4096)) throw new Error('待核对读数未完整读取，请重新读取')
  for (const row of value.items) if (!ident(row.event_id) || row.physical_asset_id !== sensor || !ident(row.gateway_id) || !technicalRef(row.channel_id) || !Number.isInteger(row.metric_code) || row.value_text !== null && typeof row.value_text !== 'string' || row.metric_name !== null && typeof row.metric_name !== 'string' || row.unit !== null && typeof row.unit !== 'string' || typeof row.source_type !== 'string' || typeof row.data_truth !== 'string' || row.resolution_state !== 'UNPROVEN' || row.collection_reason !== 'COLLECTION_SOURCE_TIMELINE_CONFLICT' || row.read_only !== true || !row.quality_flags || row.quality_flags.control_eligible !== false || typeof row.quality_flags.quality !== 'string' || typeof row.quality_flags.calibration_state !== 'string' || !Array.isArray(row.related_change_ids) || !row.related_change_ids.length || row.related_change_ids.some(id => !ident(id)) || parseTime(row.observed_at).instant < from || parseTime(row.observed_at).instant > to || !Number.isFinite(parseTime(row.received_at).instant)) throw new Error('待核对读数未完整读取，请重新读取')
}
function gatewayStates(receipt: Receipt, names: Record<string, string> = {}) {
  const gateways = receipt.resources.filter(row => row.kind === 'GATEWAY').map(row => row.id)
  for (const [map, field] of [[receipt.technical_sync, 'status'], [receipt.control, 'state']] as const) if (!map || Array.isArray(map) || typeof map !== 'object' || Object.keys(map).length !== gateways.length || gateways.some(key => !map[key] || typeof (map[key] as unknown as Record<string, unknown>)[field] !== 'string')) throw new Error('保存结果尚未确认，请确认原请求')
  return gateways.map(key => ({ key, name: typeof names[key] === 'string' ? names[key] : '关联盒子', sync: state(receipt.technical_sync[key]), control: state(receipt.control[key]) }))
}
export default function FarmCollectionEquipment({ client, company, userId, permissions, enabled }: { client: FarmClient; company: string; userId: string; permissions: string[]; enabled: boolean }) {
  const [kind, setKind] = useState('GATEWAY'), [rows, setRows] = useState<Item[]>([]), [cursor, setCursor] = useState(''), [query, setQuery] = useState('')
  const [selected, setSelected] = useState<Item | null>(null), [operation, setOperation] = useState(''), [options, setOptions] = useState<Options | null>(null), [draft, setDraft] = useState(blank)
  const [loading, setLoading] = useState(false), [busy, setBusy] = useState(false), [denied, setDenied] = useState(false), [uncertain, setUncertain] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState(''), [receipt, setReceipt] = useState<Receipt | null>(null)
  const [readings, setReadings] = useState(emptyReadings), readingSequence = useRef(0), readingBusy = useRef(false)
  const [sourceAction, setSourceAction] = useState('DEPLOY')
  const [plan, setPlan] = useState<ConfigurationPlan | null>(null), [importReason, setImportReason] = useState(''), [importReceipt, setImportReceipt] = useState<ImportReceipt | null>(null), [receiptNames, setReceiptNames] = useState<Record<string, string>>({})
  const epoch = useRef(0), read = useRef(0), lock = useRef(false), readLock = useRef(false), pending = useRef<Command | null>(null), owner = useRef('')
  const scope = userId + ':' + company, permissionKey = permissions.filter(code => code.startsWith('collection.')).sort().join(',') + ':' + permissions.includes('iot.telemetry.read'), storageKey = 'farm:collection-command:' + scope
  const functionAccess = companyFunctionAccess(useContext(PermissionContext), company)
  owner.current = scope
  const can = (action: string) => !denied && enabled && permissions.includes('collection.' + action)
  const canRead = permissions.includes('collection.read'), catalogActions = Object.keys(actions).filter(key => permissions.includes('collection.' + actions[key][0])), catalogAction = catalogActions.includes(sourceAction) ? sourceAction : catalogActions[0] || ''
  const canConfigure = can('read') && operationAllowed(functionAccess, '/gateways/object/configuration', 'POST', false), canCreatePoint = operationAllowed(functionAccess, '/measurement-points', 'POST', false)
  const authorization = useRef({ enabled, denied, permissions, canConfigure, canCreatePoint })
  authorization.current = { enabled, denied, permissions, canConfigure, canCreatePoint }
  const configurationEpoch = useRef({ key: '', version: 0 }), planEpoch = useRef(0)
  const configurationKey = String(canConfigure) + ':' + String(canCreatePoint)
  if (configurationEpoch.current.key !== configurationKey) { configurationEpoch.current.key = configurationKey; configurationEpoch.current.version++ }
  const canCommand = (command: Command) => { const current = authorization.current; return current.enabled && !current.denied && (command.action === 'CONFIGURATION_IMPORT' ? current.canConfigure && (command.body.side !== 'TARGET' || current.canCreatePoint) : current.permissions.includes('collection.' + actions[command.action][0])) }
  const reviewSource = needsReview(selected) ? selected : needsReview(options?.source) ? options?.source : needsReview(options?.change) ? options?.change : null
  const allowed = (action: string, row = selected) => Boolean(actions[action] && can(actions[action][0]) && row?.allowed_actions?.includes(action))
  const active = (ticket: number) => owner.current === scope && epoch.current === ticket
  const request = <T,>(suffix: string, method = 'GET', body?: unknown) => client.request<T>(client.organizationPath(company, suffix.startsWith('/sync/') ? suffix : root + suffix), method, body)
  function clearReadings() { readingSequence.current++; readingBusy.current = false; setReadings(emptyReadings()) }
  function persist(command: Command | null) { try { if (command) sessionStorage.setItem(storageKey, JSON.stringify(command)); else sessionStorage.removeItem(storageKey) } catch { throw new Error('浏览器未能保存原请求，请检查本机存储后重试') } }
  function failed(failure: unknown) { const denied = accessDenied(failure); setError(denied ? '当前会话或权限已变化，请重新登录或读取' : /[\u3400-\u9fff]/.test(farmError(failure)) ? farmError(failure) : '操作未完成，请重新读取后核对'); if (denied) { clearReadings(); read.current++; readLock.current = false; setLoading(false); setDenied(true); setRows([]); setSelected(null); setOptions(null); setOperation(''); setReceipt(null); setPlan(null); setImportReceipt(null) } }
  async function list(nextKind = kind, nextCursor = '', nextAction = catalogAction) {
    if (lock.current) return
    const ticket = epoch.current, sequence = ++read.current; readLock.current = true; setLoading(true); setError('')
    if (!nextCursor) { clearReadings(); setRows([]); setSelected(null); setOptions(null); setOperation(''); setReceipt(null); setPlan(null); setImportReceipt(null) }
    try {
      if (!canRead) {
        const value = await request<{ kind: string; sources: Item[] }>('/options?' + new URLSearchParams({ kind: nextAction }))
        if (!active(ticket) || sequence !== read.current) return
        if (value.kind !== nextAction || !Array.isArray(value.sources) || value.sources.length > 5000) throw new Error('可操作来源未完整读取，请重新读取')
        const changes = ['CORRECT', 'VOID', 'REVIEW'].includes(nextAction)
        setDenied(false); setRows(value.sources.map(row => { const source = row.source_id || row.equipment_id; if (!ident(source) || changes && !ident(row.change_id)) throw new Error('可操作来源缺少标识，请重新读取'); return { ...row, source_id: source, equipment_id: changes ? undefined : source, allowed_actions: [nextAction] } })); setCursor(''); return
      }
      const search = new URLSearchParams({ limit: '50', ...(nextKind === 'CHANGES' ? {} : { kind: nextKind }), ...(nextCursor ? { cursor: nextCursor } : {}) })
      const page = await request<FarmPage<Item>>((nextKind === 'CHANGES' ? '/changes?' : '/equipment?') + search)
      if (!active(ticket) || sequence !== read.current) return
      if (!Array.isArray(page.items) || typeof page.has_more !== 'boolean' || page.items.length > 1000 || page.items.some(row => !ident(rowId(row))) || page.has_more && (!page.next_cursor || page.next_cursor === nextCursor)) throw new Error('设备目录未完整读取，请重新读取')
      const next = nextCursor ? rows.concat(page.items.filter(row => !rows.some(old => rowId(old) === rowId(row)))) : page.items; if (next.length > 5000) throw new Error('设备目录过多，请缩小范围'); setDenied(false); setRows(next); setCursor(page.has_more ? page.next_cursor || '' : '')
    } catch (failure) { if (active(ticket) && sequence === read.current) failed(failure) }
    finally { if (active(ticket) && sequence === read.current) { readLock.current = false; setLoading(false) } }
  }
  useEffect(() => {
    clearReadings(); epoch.current++; read.current++; lock.current = false; readLock.current = false; pending.current = null
    setRows([]); setSelected(null); setOperation(''); setOptions(null); setReceipt(null); setPlan(null); setImportReceipt(null); setImportReason(''); setDenied(false); setBusy(false); setUncertain(false); setError(''); setNotice(''); setCursor('')
    if (enabled && userId && permissions.some(code => code.startsWith('collection.'))) {
      try { const stored = JSON.parse(sessionStorage.getItem(storageKey) || 'null') as Command | null; if (validCommand(stored, userId, company)) { pending.current = stored; setUncertain(true); setNotice('上次请求结果尚未确认，请确认原请求') } else if (stored !== null) { setUncertain(true); setNotice('原请求记录无法校验，请先核对已有登记') } } catch { setUncertain(true); setNotice('原请求记录无法读取，请先核对已有登记') }
      void list(kind)
    }
    return () => { epoch.current++; read.current++ }
    // 农事会话与公司由父层管理；只有同一身份范围能继续原命令。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [client, scope, permissionKey, enabled])
  async function open(row: Item, related = false) {
    if (related && (!canRead || !reviewSource?.discrepancy?.change_ids.includes(rowId(row)))) return
    if (lock.current || readLock.current || uncertain || !enabled || denied) return
    clearReadings(); const ticket = epoch.current, sequence = ++read.current; readLock.current = true; setLoading(true); setSelected(null); setOperation(''); setOptions(null); setPlan(null); setImportReceipt(null); setImportReason(''); setError('')
    try {
      const prefix = related || kind === 'CHANGES' ? '/changes/' : kind === 'GATEWAY' ? '/equipment/gateways/' : '/equipment/sensors/'
      const result = can('read') ? await request<Item>(prefix + encodeURIComponent(rowId(row))) : row
      if (!active(ticket) || sequence !== read.current) return
      if (rowId(result) !== rowId(row) || canRead && !expectedValid(result.expected)) throw new Error('设备当前依据不完整，请重新读取')
      setSelected(result); if (related) { setKind('CHANGES'); setRows([]); setCursor(''); setQuery('') }
    } catch (failure) { if (active(ticket) && sequence === read.current) failed(failure) }
    finally { if (active(ticket) && sequence === read.current) { readLock.current = false; setLoading(false) } }
  }
  async function loadOptions(action: string, row: Item, occurredAt: string) {
    const ticket = epoch.current, sequence = ++read.current; readLock.current = true; setOptions(null); setLoading(true); setError('')
    try {
      const timed = ['REGISTER', 'DEPLOY', 'TRANSFER', 'CORRECT'].includes(action); if (timed) parseTime(occurredAt)
      const source = row.source_id || rowId(row), query = new URLSearchParams({ kind: action, source_id: source, ...(timed ? { occurred_at: occurredAt } : {}), ...(['CORRECT', 'VOID', 'REVIEW'].includes(action) ? { change_id: row.change_id || '' } : {}) })
      const value = await request<Options>('/options?' + query)
      if (!active(ticket) || sequence !== read.current) return
      if (value.kind !== action || value.source_id !== source || !expectedValid(value.expected) || !value.source || !Array.isArray(value.gateways) || !Array.isArray(value.units) || value.gateways.some(g => !ident(g.gateway_id) || !Number.isSafeInteger(g.version) || !Array.isArray(g.buses)) || value.units.some(u => !ident(u.unit_id)) || action === 'REGISTER' && !Array.isArray(value.source.registration_candidates)) throw new Error('可选去向未完整读取，请重新读取')
      setOptions(value)
      if (action === 'CORRECT' && value.change?.change_kind === 'TRANSFER' && value.change.target_technical_asset_id) { const original = value.change, target = value.gateways.find(item => item.gateway_id === original.target_gateway_id), candidate = targetCandidates(target, value.source).find(item => item.technical_asset_id === original.target_technical_asset_id); if (candidate) setDraft(prior => ({ ...prior, targetId: target!.gateway_id, targetMode: 'EXISTING', targetCandidate: candidate.technical_asset_id, busId: candidate.bus_id, address: String(candidate.modbus_address) })) }
    } catch (failure) { if (active(ticket) && sequence === read.current) failed(failure) }
    finally { if (active(ticket) && sequence === read.current) { readLock.current = false; setLoading(false) } }
  }
  function begin(action: string) { if (!allowed(action) || !selected || lock.current || readLock.current || uncertain) return; const form = { ...blank(), occurredAt: action === 'CORRECT' ? selected.occurred_at || '' : new Date().toISOString() }; setDraft(form); setOperation(action); setError(''); setNotice(''); setOptions(null); void loadOptions(action, selected, form.occurredAt) }
  async function send(command: Command) {
    if (owner.current !== scope || !validCommand(command, userId, company) || !canCommand(command) || lock.current || readLock.current) return
    clearReadings(); const ticket = epoch.current; lock.current = true; read.current++; setBusy(true); setError(''); let stage = 'RECEIPT'
    try {
      let result: Receipt | ImportReceipt | undefined
      if (command.attempted) { try { result = await request<Receipt | ImportReceipt>('/sync/receipts/' + encodeURIComponent(String(command.body.client_command_id))) } catch (failure) { if (!receiptMissing(failure)) throw failure } }
      if (!active(ticket) || !canCommand(command)) return
      if (!result) { stage = 'WRITE'; command.attempted = true; persist(command); result = await client.request<Receipt | ImportReceipt>(client.organizationPath(company, command.path), 'POST', command.body) }
      if (!active(ticket)) return
      if (command.action === 'CONFIGURATION_IMPORT') {
        const value = result as ImportReceipt
        if (!ident(value.receipt_id) || value.side !== command.body.side || value.gateway_id !== command.gatewayId || !Number.isSafeInteger(value.revision) || ![Number(command.body.expected_config_revision), Number(command.body.expected_config_revision) + 1].includes(value.revision) || !/^[a-f0-9]{64}$/.test(value.payload_hash) || value.device_applied !== false || value.application_status !== 'PENDING_NOT_APPLIED') throw new Error('配置保存结果尚未确认，请确认原请求')
        persist(null); pending.current = null; setUncertain(false); setPlan(null); setOperation(''); setOptions(null); setReceipt(null)
        if (canCommand(command)) { setImportReceipt(value); setNotice('单侧配置已保存，请重新读取计划后再处理另一侧') } else { setSelected(null); setImportReceipt(null); setNotice('权限已变化，请重新读取') }
      } else {
        const value = result as Receipt
        if (!ident(value.receipt_id) || !expectedValid(value.resources) || !['POSTED', 'VOIDED'].includes(value.business_effect) || !Number.isSafeInteger(value.revision) || value.revision < 1) throw new Error('保存结果尚未确认，请确认原请求')
        const expected = command.body.expected as Expected[], extra = value.resources.filter(actual => !expected.some(prior => prior.kind === actual.kind && prior.id === actual.id))
        if (expected.some(prior => !value.resources.some(actual => actual.kind === prior.kind && actual.id === prior.id && actual.version >= prior.version)) || (command.action === 'REGISTER' && !command.body.physical_asset_id ? extra.length !== 1 || extra[0].kind !== 'SENSOR' : extra.length > 0)) throw new Error('保存结果尚未确认，请确认原请求')
        gatewayStates(value)
        persist(null); pending.current = null; setUncertain(false); setSelected(null); setRows([]); setCursor(''); setOperation(''); setOptions(null); setPlan(null); setImportReceipt(null)
        if (canCommand(command)) { setReceipt(value); setReceiptNames(command.gatewayLabels || {}); setNotice('原请求已保存，请重新读取设备') } else { setReceipt(null); setNotice('权限已变化，请重新读取') }
      }
    } catch (failure) {
      if (!active(ticket)) return
      if (command.action !== 'CONFIGURATION_IMPORT' && stage === 'WRITE' && writeRejected(failure)) { persist(null); pending.current = null; setUncertain(false); setOptions(null); setPlan(null) }
      if (command.action === 'CONFIGURATION_IMPORT') setNotice('配置请求仍保留，请确认原请求，勿另建一次保存')
      else if (!writeRejected(failure)) setNotice('结果尚未确认，请确认原请求，勿另建一次移动')
      failed(failure)
    } finally { if (active(ticket)) { lock.current = false; setBusy(false) } }
  }
  function save(event: React.FormEvent) {
    event.preventDefault(); if (!allowed(operation) || !selected || lock.current || readLock.current || uncertain) return
    try {
      if (!draft.reason.trim()) throw new Error('请填写原因')
      const needsOptions = true, timed = ['REGISTER', 'DEPLOY', 'TRANSFER', 'CORRECT'].includes(operation)
      if (needsOptions && !options) throw new Error('请重新读取可选去向')
      const expected = structuredClone(options ? options.expected : selected.expected), body: Record<string, unknown> = { client_command_id: crypto.randomUUID(), reason: draft.reason.trim(), expected }
      const changeKind = operation === 'CORRECT' ? options?.change?.change_kind || selected.change_kind : operation
      let path = ''
      if (timed) { parseTime(draft.occurredAt); body.occurred_at = draft.occurredAt }
      if (changeKind === 'DEPLOY') { const target = options?.units.find(unit => unit.unit_id === draft.targetId); if (!target) throw new Error('请选择目标塘'); body.target_unit_id = target.unit_id }
      if (changeKind === 'TRANSFER') {
        const target = options?.gateways.find(gateway => gateway.gateway_id === draft.targetId), candidate = draft.targetMode === 'EXISTING' ? targetCandidates(target, options?.source).find(row => row.technical_asset_id === draft.targetCandidate) : undefined
        if (draft.targetMode === 'EXISTING' && !candidate) throw new Error('请明确选择目标已配置的这支探头')
        const busId = candidate?.bus_id || target && soleBus(target) || draft.busId, addressText = candidate ? String(candidate.modbus_address) : draft.address, address = Number(addressText)
        if (!target || !target.buses.some(bus => bus.bus_id === busId) || !/^\d+$/.test(addressText) || !Number.isInteger(address) || address < 1 || address > 247) throw new Error(target && !target.buses.length ? NO_CONFIG_TARGET : target && target.buses.length > 1 && !busId ? '请选择接在哪一路' : '请选择目标盒并填写1至247的实际地址')
        Object.assign(body, { target_gateway_id: target.gateway_id, target_bus_id: busId, target_modbus_address: address })
        mergeExpected(expected, [{ kind: 'GATEWAY', id: target.gateway_id, version: target.version }]); mergeExpected(expected, candidate?.expected || []); if (candidate) body.target_technical_asset_id = candidate.technical_asset_id
        { body.source_config_revision = options?.source.config_revision; body.target_config_revision = target.config_revision; if (![body.source_config_revision, body.target_config_revision].every(value => Number.isSafeInteger(value) && Number(value) > 0)) throw new Error('配置版本未确认，请重新读取') }
      }
      if (operation === 'REGISTER') { const candidate = options && registerCandidates(options.source).find(row => row.technical_asset_id === draft.candidate); if (!candidate) throw new Error('请选择并确认实际探头'); if (!Number.isSafeInteger(options?.source.config_revision) || Number(options?.source.config_revision) < 1) throw new Error('配置版本未确认，请重新读取'); Object.assign(body, { gateway_id: options?.source_id, config_revision: options?.source.config_revision, technical_asset_id: candidate.technical_asset_id }); if (candidate.registration_state === 'RESTORABLE') { mergeExpected(expected, candidate.expected!); if (!expected.some(row => row.kind === 'SENSOR' && row.id === candidate.physical_asset_id) || !expected.some(row => row.kind === 'GATEWAY' && row.id === options?.source_id)) throw new Error('原实物版本未确认，请重新读取'); body.physical_asset_id = candidate.physical_asset_id } path = '/sensor-assets/registrations' }
      else if (operation === 'DEPLOY') path = `/gateways/${rowId(selected)}/deployment-moves`
      else if (operation === 'TRANSFER') path = `/sensor-assets/${rowId(selected)}/transfers`
      else if (['CORRECT', 'VOID', 'REVIEW'].includes(operation)) { path = `/changes/${selected.change_id}/${({ CORRECT: 'corrections', VOID: 'voids', REVIEW: 'reviews' })[operation]}`; if (operation === 'REVIEW') body.decision = draft.decision }
      else { path = `/gateways/${rowId(selected)}/${operation === 'CONTROL_PAUSE' ? 'control-pauses' : 'control-reconfirmations'}`; if (operation === 'CONTROL_RECONFIRM') { const snapshot = options?.source.control?.confirmation_snapshot; if (!snapshot || !ident(snapshot.unit_id) || !Number.isSafeInteger(snapshot.generation) || !Number.isSafeInteger(snapshot.deployment_version) || !/^[a-f0-9]{64}$/i.test(snapshot.equipment_set_hash)) throw new Error('控制关系未完整读取，请重新读取'); for (const field of ['generation', 'deployment_version', 'unit_id', 'equipment_set_hash'] as const) body[field] = snapshot[field] } }
      const gatewayLabels: Record<string, string> = {}
      for (const resource of expected.filter(row => row.kind === 'GATEWAY')) { const candidate = options?.gateways.find(row => row.gateway_id === resource.id); gatewayLabels[resource.id] = candidate?.name || (selected.kind === 'GATEWAY' && rowId(selected) === resource.id ? selected.name : '') || '关联盒子' }
      const sourceGateway = options?.source.gateway_id; if (sourceGateway) gatewayLabels[sourceGateway] = '源盒 · ' + (gatewayLabels[sourceGateway] || '关联盒子')
      if (typeof body.target_gateway_id === 'string') gatewayLabels[body.target_gateway_id] = '目标盒 · ' + (gatewayLabels[body.target_gateway_id] || '关联盒子')
      const command = { userId, company, action: operation, path: root + path, body, gatewayLabels, attempted: false }; if (!validCommand(command, userId, company)) throw new Error('请求依据不完整，请重新读取')
      persist(command); pending.current = command; setUncertain(true); void send(command)
    } catch (failure) { failed(failure) }
  }
  async function readPending(more = false) {
    if (!selected || selected.kind !== 'SENSOR' || !can('read') || !permissions.includes('iot.telemetry.read') || lock.current || readLock.current || readingBusy.current || uncertain || more && (!readings.cursor || !readings.window)) return
    const sensor = rowId(selected), ticket = epoch.current, detail = read.current, sequence = ++readingSequence.current, cursor = more ? readings.cursor : '', window = more ? readings.window : null
    readingBusy.current = true; setReadings(prior => ({ ...prior, open: true, loading: true, error: '', ...(more ? {} : { items: [], cursor: '', window: null }) }))
    try {
      const query = new URLSearchParams({ limit: '50', ...(cursor ? { cursor } : {}) }), from = window?.time_from || readings.from, to = window?.time_to || readings.to
      if (from || to) { if (!from || !to || parseTime(to).instant <= parseTime(from).instant || parseTime(to).instant - parseTime(from).instant > 31 * 86400000) throw new Error('请选择不超过31天的完整时间窗'); query.set('time_from', from); query.set('time_to', to) }
      const value = await request<PendingPage>(`/equipment/sensors/${encodeURIComponent(sensor)}/pending-readings?` + query)
      if (!active(ticket) || sequence !== readingSequence.current || detail !== read.current || !authorization.current.permissions.includes('iot.telemetry.read')) return
      validatePending(value, sensor, window, cursor)
      if (from && to && (parseTime(value.time_from).instant !== parseTime(from).instant || parseTime(value.time_to).instant !== parseTime(to).instant)) throw new Error('待核对读数时间窗已变化，请重新读取')
      const items = more ? readings.items.concat(value.items) : value.items, keys = items.map(row => row.event_id + ':' + row.gateway_id + ':' + row.channel_id)
      if (items.length > 5000 || new Set(keys).size !== keys.length) throw new Error('待核对读数过多或分页重复，请缩小时间窗重新读取')
      setReadings({ open: true, loading: false, items, cursor: value.has_more ? value.next_cursor || '' : '', from: value.time_from, to: value.time_to, window: { time_from: value.time_from, time_to: value.time_to }, error: '' })
    } catch (failure) { if (active(ticket) && sequence === readingSequence.current && detail === read.current) { if (accessDenied(failure)) failed(failure); else if (failureCode(failure) === 'CURSOR_INVALID') setReadings(prior => ({ ...prior, items: [], cursor: '', window: null, error: '移接登记已变化，请重新读取待核对读数' })); else setReadings(prior => ({ ...prior, error: /[\u3400-\u9fff]/.test(farmError(failure)) ? farmError(failure) : '待核对读数未读取，请重试' })) } }
    finally { if (active(ticket) && sequence === readingSequence.current) { readingBusy.current = false; setReadings(prior => ({ ...prior, loading: false })) } }
  }
  function readingTime(field: 'from' | 'to', value: string) { readingSequence.current++; readingBusy.current = false; setReadings(prior => ({ ...prior, [field]: value, items: [], cursor: '', window: null, loading: false, error: '' })) }
  async function readPlan() {
    if (!canConfigure || !selected?.change_id || selected.change_kind !== 'TRANSFER' || selected.operation === 'VOID' || lock.current || readLock.current || uncertain) return
    const ticket = epoch.current, sequence = ++read.current, configuration = configurationEpoch.current.version; readLock.current = true; setLoading(true); setPlan(null); setError('')
    try {
      const value = await request<ConfigurationPlan>(`/changes/${selected.change_id}/configuration-plan`)
      if (!active(ticket) || sequence !== read.current || configuration !== configurationEpoch.current.version || !authorization.current.canConfigure) return
      if (value.change_id !== selected.change_id || !ident(value.physical_asset_id) || value.device_applied !== false) throw new Error('配置计划未完整读取，请重新读取')
      const sides = {} as Pick<ConfigurationPlan, 'source' | 'target'>
      for (const side of ['source', 'target'] as const) { const item = value[side]; if (!item || !ident(item.gateway_id) || !Number.isSafeInteger(item.expected_config_revision) || item.expected_config_revision < 1 || !/^[a-f0-9]{64}$/.test(item.plan_hash) || typeof item.requires_point_creation !== 'boolean' || item.already_configured !== undefined && typeof item.already_configured !== 'boolean') throw new Error('配置计划未完整读取，请重新读取'); sides[side] = { gateway_id: item.gateway_id, expected_config_revision: item.expected_config_revision, plan_hash: item.plan_hash, requires_point_creation: item.requires_point_creation, already_configured: item.already_configured === true } }
      planEpoch.current = configuration
      setPlan({ change_id: value.change_id, physical_asset_id: value.physical_asset_id, device_applied: false, ...sides }); setImportReason('')
    } catch (failure) { if (active(ticket) && sequence === read.current) failed(failure) }
    finally { if (active(ticket) && sequence === read.current) { readLock.current = false; setLoading(false) } }
  }
  function importSide(side: 'SOURCE' | 'TARGET') {
    if (!authorization.current.canConfigure || !plan || planEpoch.current !== configurationEpoch.current.version || !selected || plan.change_id !== selected.change_id || uncertain || lock.current || readLock.current) return
    const item = plan[side === 'SOURCE' ? 'source' : 'target']; if (item.already_configured || side === 'TARGET' && !authorization.current.canCreatePoint) return
    try {
      if (!importReason.trim()) throw new Error('请填写配置保存原因')
      const command: Command = { userId, company, action: 'CONFIGURATION_IMPORT', path: root + `/changes/${plan.change_id}/configuration-plan/imports`, body: { client_command_id: crypto.randomUUID(), reason: importReason.trim(), side, expected_change_id: plan.change_id, expected_config_revision: item.expected_config_revision, plan_hash: item.plan_hash }, gatewayId: item.gateway_id, requiresPointCreation: item.requires_point_creation, attempted: false }
      if (!validCommand(command, userId, company)) throw new Error('配置计划依据不完整，请重新读取')
      persist(command); pending.current = command; setUncertain(true); void send(command)
    } catch (failure) { failed(failure) }
  }
  if (!enabled || !userId || !permissions.some(code => code.startsWith('collection.'))) return null
  const needsOptions = Boolean(operation), timed = ['REGISTER', 'DEPLOY', 'TRANSFER', 'CORRECT'].includes(operation), changeKind = operation === 'CORRECT' ? options?.change?.change_kind || selected?.change_kind : operation
  const target = options?.gateways.find(row => row.gateway_id === draft.targetId), timeZone = zone(options?.source || selected || undefined), targetStations = [...new Map((options?.units || []).map(unit => [unit.station_id, unit.station_name])).entries()]
  const currentOutputs = registrationOutputs(selected)
  let localTime = ''; try { if (timeZone !== 'UNKNOWN') localTime = collectionWall(draft.occurredAt, timeZone) } catch { /* 完整时间输入保留原值。 */ }
  const visible = rows.filter(row => [row.name, place(row), row.summary].join(' ').toLowerCase().includes(query.toLowerCase())), formDisabled = busy || uncertain || loading || denied
  return <section className="farm-section collection-equipment" aria-label="设备换塘"><header><h2>设备换塘</h2><Button disabled={busy || loading} onClick={() => { void list() }}>重新读取设备</Button></header>
    {error && <p role="alert" className="form-error">{error}</p>}{notice && <p role="status" className="collection-notice">{notice}</p>}{loading && <p role="status">正在读取当前依据…</p>}
    {uncertain && <Button variant="primary" disabled={busy || loading || denied || !pending.current || !canCommand(pending.current)} onClick={() => { if (pending.current) void send(pending.current) }}>确认原请求</Button>}
    {receipt && <div className="collection-receipt"><h3>{state(receipt.business_effect)}</h3><p>复核：{state(receipt.review_status)}</p>{gatewayStates(receipt, receiptNames).map(row => <div key={row.key} className="collection-history"><h4>{row.name}</h4><p>设备配置：{row.sync}</p><p>控制关系：{row.control}</p></div>)}</div>}
    {importReceipt && <div className="collection-receipt" role="status"><h3>{importReceipt.side === 'SOURCE' ? '源盒' : '目标盒'}配置已保存 · 版本{importReceipt.revision}</h3><p>本次移接待设备应用</p></div>}
    {!denied && <>{canRead ? <div className="collection-tabs" role="tablist" aria-label="设备范围">{[['GATEWAY', '盒子'], ['SENSOR', '探头'], ['CHANGES', '移动记录']].map(([value, label]) => <button key={value} role="tab" aria-selected={kind === value} disabled={busy || loading || uncertain} onClick={() => { setKind(value); setQuery(''); void list(value) }}>{label}</button>)}</div> : <label className="collection-search">选择操作<select aria-label="选择设备操作" value={catalogAction} disabled={busy || loading || uncertain} onChange={event => { setSourceAction(event.target.value); void list(kind, '', event.target.value) }}>{catalogActions.map(action => <option key={action} value={action}>{actions[action][1]}</option>)}</select></label>}
      <label className="collection-search">搜索设备<input value={query} onChange={event => setQuery(event.target.value)} placeholder="名称、基地或塘号" /></label><div className="collection-layout"><div>{visible.map(row => <button className={'collection-row ' + (rowId(selected || { expected: [], allowed_actions: [] }) === rowId(row) ? 'selected' : '')} key={rowId(row)} disabled={busy || loading || uncertain} onClick={() => { void open(row) }}><strong>{row.name || labels[row.change_kind || ''] || '移动登记'}</strong><span>{row.change_id ? collectionTime(row.occurred_at, row.business_timezone) : place(row)}</span><em>{row.change_id ? state(row.review_status) : row.managed ? '已登记' : '归属或实物待确认'}</em></button>)}{!loading && !visible.length && <p>当前范围暂无匹配设备或记录。</p>}{cursor && <Button disabled={busy || loading || uncertain} onClick={() => { void list(kind, cursor) }}>读取更多</Button>}</div>
        <div>{selected && <div className="collection-detail"><h3>{selected.name || labels[selected.change_kind || ''] || '移动登记'}</h3>{selected.change_id ? <><p>实际：{collectionTime(selected.occurred_at, selected.business_timezone)}</p><p>登记：{collectionTime(selected.received_at, selected.business_timezone)}</p><p>{selected.reason}</p><p>复核：{state(selected.review_status)}</p></> : <><p className="collection-place">{needsReview(reviewSource) ? '归属待核对' : place(selected)}</p><p>设备配置：{state(selected.technical_sync)}</p><p>控制关系：{state(selected.control)}</p>{currentOutputs.length ? <p aria-label="本次登记指标">本次登记指标：{currentOutputs.map(output => <span key={output.id}>{output.label}　</span>)}</p> : null}</>}
          {selected.kind === 'SENSOR' && canRead && permissions.includes('iot.telemetry.read') && <div className="collection-history"><Button disabled={busy || loading || uncertain || readings.loading} onClick={() => { void readPending() }}>{readings.open ? '重新读取待核对读数' : '查看待核对读数'}</Button>{readings.open && <>{(['from', 'to'] as const).map(field => { const value = readings[field]; let local = ''; try { if (value && zone(selected) !== 'UNKNOWN') local = collectionWall(value, zone(selected)) } catch { /* 完整ISO输入仍可核对。 */ } return <label key={field}>{field === 'from' ? '开始时间' : '结束时间'} · {zone(selected) === 'UNKNOWN' ? '协调世界时' : zoneLabel(zone(selected))}{local ? <input aria-label={field === 'from' ? '待核开始时间' : '待核结束时间'} type="datetime-local" value={local} disabled={readings.loading || busy} onChange={event => { try { readingTime(field, collectionInstant(event.target.value, zone(selected), value)) } catch (failure) { setReadings(prior => ({ ...prior, error: farmError(failure) })) } }} /> : <input aria-label={field === 'from' ? '待核开始时间' : '待核结束时间'} value={value} disabled={readings.loading || busy} placeholder="完整时间（含时区）" onChange={event => readingTime(field, event.target.value)} />}</label> })}{readings.loading && <p role="status">正在读取待核对读数</p>}{readings.error && <p role="alert">{readings.error}</p>}{readings.items.map(row => <div className="collection-history" key={row.event_id + ':' + row.gateway_id + ':' + row.channel_id}><strong>{probeReferenceName(row.metric_code, row.source_type) || row.metric_name || metrics[String(row.metric_code)] || '指标待核对'}：{row.value_text === null ? '缺测' : row.value_text + (row.unit || '')}</strong><p>{collectionTime(row.observed_at, zone(selected))}</p><p>历史探头移接来源待核对</p><p>{row.quality_flags.quality === 'GOOD' ? '数据质量正常' : '数据质量待核对'} · {row.quality_flags.calibration_state === 'VERIFIED' ? '校准已核验' : '校准待核验'}</p></div>)}{readings.window && !readings.loading && !readings.items.length && <p>当前时间窗没有待核对读数</p>}{readings.cursor && <Button disabled={busy || loading || readings.loading || uncertain} onClick={() => { void readPending(true) }}>读取更多待核对读数</Button>}</>}</div>}
          {needsReview(reviewSource) && <div className="collection-notice" role="status"><strong>移接来源待核对</strong>{canRead && reviewSource?.discrepancy?.change_ids.filter(ident).map((id, index) => <Button key={id} disabled={busy || loading || uncertain} onClick={() => { void open({ change_id: id, expected: [], allowed_actions: [] }, true) }}>{can('correct') ? '核对更正记录' : '查看关联记录'} {index + 1}</Button>)}</div>}
          <div className="farm-actions">{Object.keys(actions).filter(action => allowed(action)).map(action => <Button key={action} disabled={busy || loading || uncertain} onClick={() => begin(action)}>{actions[action][1]}</Button>)}</div>{(selected.deployments || selected.installations || []).map((period, index) => <div className="collection-history" key={period.period_id || index}><strong>{place(period)}</strong><p>{collectionTime(period.valid_from, period.business_timezone || zone(selected))} 至 {period.valid_until ? collectionTime(period.valid_until, period.business_timezone || zone(selected)) : '当前有效'}</p></div>)}</div>}
          {canConfigure && selected?.change_kind === 'TRANSFER' && selected.operation !== 'VOID' && <div className="collection-detail"><h3>换盒配置</h3><Button disabled={busy || loading || uncertain} onClick={() => { void readPlan() }}>读取换盒配置计划</Button>{plan && planEpoch.current === configurationEpoch.current.version && <><label>配置保存原因<textarea aria-label="配置保存原因" value={importReason} maxLength={2000} disabled={busy || loading || uncertain} onChange={event => setImportReason(event.target.value)} /></label>{(['SOURCE', 'TARGET'] as const).map(side => { const item = plan[side === 'SOURCE' ? 'source' : 'target'], pointAllowed = side !== 'TARGET' || canCreatePoint; return <div className="collection-history" key={side}><h4>{side === 'SOURCE' ? '源盒 · 移出这支探头' : '目标盒 · 接入全部指标'}</h4><p>基于当前配置版本{item.expected_config_revision}</p>{item.already_configured && <p role="status">该侧已有对应配置</p>}{!pointAllowed && <p role="status">目标探头配置权限不足</p>}<Button variant="primary" disabled={busy || loading || uncertain || !pointAllowed || item.already_configured} onClick={() => importSide(side)}>{side === 'SOURCE' ? '保存源盒配置' : '保存目标盒配置'}</Button></div>})}</>}</div>}
          {operation && selected && <form className="collection-form" aria-label="移动登记表单" onSubmit={save}><h3>{actions[operation][1]}</h3><fieldset disabled={formDisabled}>
            {timed && <><label>实际发生时间 · {timeZone === 'UNKNOWN' ? '时区待核对' : zoneLabel(timeZone)}{localTime && <input type="datetime-local" aria-label="实际发生日期时间" value={localTime} onChange={event => { try { const occurredAt = collectionInstant(event.target.value, timeZone, draft.occurredAt); setDraft({ ...draft, occurredAt, stationId: '', targetId: '', busId: '', candidate: '', targetMode: 'NEW', targetCandidate: '' }); void loadOptions(operation, selected, occurredAt) } catch (failure) { failed(failure) } }} />}</label><details open={!localTime}><summary>完整时间（含时区）</summary><input aria-label="完整实际时间" value={draft.occurredAt} onChange={event => { setDraft({ ...draft, occurredAt: event.target.value, stationId: '', targetId: '', busId: '', candidate: '', targetMode: 'NEW', targetCandidate: '' }); setOptions(null) }} /></details></>}{needsOptions && !options && <Button onClick={() => { void loadOptions(operation, selected, draft.occurredAt) }}>读取可选去向</Button>}
            {operation === 'REGISTER' && options && <label>实际探头<select aria-label="确认实物探头" value={draft.candidate} onChange={event => setDraft({ ...draft, candidate: event.target.value })}><option value="">请选择并确认</option>{registerCandidates(options.source).map(candidate => <option key={candidate.technical_asset_id} value={candidate.technical_asset_id}>{candidate.registration_state === 'RESTORABLE' ? '恢复原实物 · ' : ''}{candidate.name} / {abbreviateIdentifier(busName(candidate.bus_id, options.source.buses?.length ?? busCountFrom(candidate.bus_id, options.source.registration_candidates?.map(row => row.bus_id))))} / 地址{candidate.modbus_address} / {candidate.channel_count}项指标</option>)}</select></label>}
            {changeKind === 'DEPLOY' && options && <><label>目标基地<select aria-label="目标基地" value={draft.stationId} onChange={event => setDraft({ ...draft, stationId: event.target.value, targetId: '' })}><option value="">请选择</option>{targetStations.map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label><label>目标塘<select aria-label="目标塘" value={draft.targetId} onChange={event => setDraft({ ...draft, targetId: event.target.value })}><option value="">请选择</option>{options.units.filter(unit => unit.station_id === draft.stationId).map(unit => <option key={unit.unit_id} value={unit.unit_id}>{abbreviateIdentifier(String(unit.code??'—'))} / {unit.name} / {unit.area_value ? unit.area_value + (unit.area_unit || '') : '面积未填写'}</option>)}</select></label></>}
            {changeKind === 'TRANSFER' && options && <><label>目标盒子<select aria-label="目标盒子" value={draft.targetId} onChange={event => setDraft({ ...draft, targetId: event.target.value, busId: '', address: '', targetMode: 'NEW', targetCandidate: '' })}><option value="">请选择</option>{options.gateways.map(gateway => <option key={gateway.gateway_id} value={gateway.gateway_id}>{gateway.name} / {place(gateway)}</option>)}</select></label>{target && <><p>目标盒所属塘：{place(target)}</p><label>目标探头配置<select aria-label="目标探头配置" value={draft.targetMode} onChange={event => setDraft({ ...draft, targetMode: event.target.value, targetCandidate: '', busId: '', address: '' })}><option value="NEW">新建目标配置</option><option value="EXISTING">目标已配置这支探头</option></select></label>{draft.targetMode === 'EXISTING' && <label>目标已配探头<select aria-label="目标已配探头" value={draft.targetCandidate} onChange={event => { const candidate = targetCandidates(target, options.source).find(row => row.technical_asset_id === event.target.value); setDraft({ ...draft, targetCandidate: candidate?.technical_asset_id || '', busId: candidate?.bus_id || '', address: candidate ? String(candidate.modbus_address) : '' }) }}><option value="">请选择并确认这支探头</option>{targetCandidates(target, options.source).map(candidate => <option key={candidate.technical_asset_id} value={candidate.technical_asset_id}>{candidate.name} / {abbreviateIdentifier(busName(candidate.bus_id, target.buses.length))} / 地址{candidate.modbus_address} / {candidate.channel_count}项指标</option>)}</select></label>}{target.buses.length > 1 && <label>接在哪一路<select aria-label="接在哪一路" disabled={draft.targetMode === 'EXISTING'} value={draft.busId} onChange={event => setDraft({ ...draft, busId: event.target.value })}><option value="">请选择</option>{target.buses.map(bus => <option key={bus.bus_id} value={bus.bus_id}>{abbreviateIdentifier(busName(bus.bus_id, target.buses.length))}</option>)}</select></label>}<label>探头实际地址<input aria-label="探头实际地址" readOnly={draft.targetMode === 'EXISTING'} inputMode="numeric" maxLength={3} value={draft.address} onChange={event => setDraft({ ...draft, address: event.target.value })} /></label></>}</>}
            {operation === 'REVIEW' && <label>复核结论<select aria-label="复核结论" value={draft.decision} onChange={event => setDraft({ ...draft, decision: event.target.value })}><option value="VERIFIED">复核无误</option><option value="NEEDS_CORRECTION">需要更正</option></select></label>}
            <label>原因<textarea aria-label="移动登记原因" value={draft.reason} maxLength={2000} onChange={event => setDraft({ ...draft, reason: event.target.value })} /></label>
          </fieldset><div className="farm-actions"><Button variant="primary" type="submit" disabled={formDisabled || needsOptions && !options}>{actions[operation][1]}</Button><Button disabled={busy || uncertain} onClick={() => { read.current++; readLock.current = false; setLoading(false); setOperation(''); setOptions(null); setError('') }}>取消</Button></div></form>}
        </div></div></>}
  </section>
}
