import { operationAllowed, type FunctionAccess } from '../functionPermissions'
import type { AdminAdapter, AdminSnapshot, FeedingPlan, IngressMessage, InspectionRecord, LoginRecord, ReviewStatus, SourceType } from '../types'
import { parseDemoCapabilities } from '../DemoCapabilities'
import { parseMonitoring } from '../remoteMonitoring'
import { sessionCoordinator, sessionTabId, SessionEpochChangedError, type SessionTaskContext } from './sessionCoordinator'
import { ReadQueue, readQueue } from './readQueue'

const prefix = '/api/iot/admin/v1'
let csrfToken = ''
let functionAccess: FunctionAccess | undefined
type Row = Record<string, unknown>
type ModuleKey = keyof AdminSnapshot['moduleAvailability']
interface Envelope<T> { data?: T; error?: { reason_code?: string; message?: string }; trace_id?: string }
interface PageResult<T> { data: T; nextCursor: string | null }

const MAX_COLLECTION_ITEMS = 10_000
const MAX_COLLECTION_PAGES = 100
const foregroundReads = new ReadQueue(1)

export class AdminRequestError extends Error {
  constructor(readonly reasonCode: string, readonly traceId?: string, message?: string, readonly status = 0) { super(traceId ? `${message ?? reasonCode} · trace_id=${traceId}` : message ?? reasonCode) }
}

async function requestPage<T>(path: string, init: RequestInit = {}, requestPrefix = prefix, queue = readQueue): Promise<PageResult<T>> {
  const epoch = sessionCoordinator.epoch
  const method = (init.method ?? 'GET').toUpperCase()
  const readOnly = ['GET', 'HEAD', 'OPTIONS'].includes(method)
  let changePhone = false
  if (path === '/auth/sms/challenges' && typeof init.body === 'string') { try { changePhone = JSON.parse(init.body).purpose === 'CHANGE_PHONE' } catch { /* Invalid body is rejected by the service. */ } }
  const anonymous = !changePhone && (['/auth/login', '/auth/mfa/verify', '/auth/mfa/recovery/verify', '/auth/sms/challenges', '/auth/sms/verify', '/auth/phone-onboarding/status', '/auth/phone-onboarding/mfa/enroll/start', '/auth/phone-onboarding/mfa/enroll/confirm', '/auth/phone-onboarding/complete', '/auth/qr/challenges'].includes(path) || /^\/auth\/qr\/challenges\/[^/]+$/.test(path) || /^\/auth\/phone-invitations\/[^/]+\/accept$/.test(path))
  const run = async (context: SessionTaskContext) => {
    if (!readOnly && !anonymous && path !== '/auth/session/bootstrap') {
      // Another tab may have replaced CSRF. Bootstrap and write share one lock.
      const bootstrap = await rawRequestPage<{ csrf_token: string }>('/auth/session/bootstrap', { method: 'POST' }, context)
      context.assertCurrent()
      if (typeof bootstrap.data.csrf_token !== 'string' || !bootstrap.data.csrf_token) throw new AdminRequestError('AUTH_RESPONSE_INVALID')
    }
    return rawRequestPage<T>(path, init, context, requestPrefix)
  }
  return readOnly ? queue.run(() => {
    if (!sessionCoordinator.isCurrent(epoch)) throw new SessionEpochChangedError()
    init.signal?.throwIfAborted()
    return sessionCoordinator.runShared(run)
  }, init.signal ?? undefined) : sessionCoordinator.runExclusive(run)
}

async function rawRequestPage<T>(path: string, init: RequestInit, context: SessionTaskContext, requestPrefix = prefix): Promise<PageResult<T>> {
  context.assertCurrent()
  init.signal?.throwIfAborted()
  const method = (init.method ?? 'GET').toUpperCase()
  const headers = new Headers(init.headers)
  headers.set('Accept', 'application/json')
  if (init.body && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  if (!['GET', 'HEAD', 'OPTIONS'].includes(method) && csrfToken) headers.set('X-CSRF-Token', csrfToken)
  const deadline = ['GET', 'HEAD', 'OPTIONS'].includes(method) ? AbortSignal.timeout(45000) : null
  const signal = deadline ? init.signal ? AbortSignal.any([init.signal, deadline]) : deadline : init.signal
  let response: Response
  try { response = await fetch(`${requestPrefix}${path}`, { ...init, signal, headers, credentials: 'include' }) }
  catch (error) { context.assertCurrent(); if (init.signal?.aborted) throw error; throw new AdminRequestError('ADMIN_NETWORK_UNAVAILABLE') }
  let payload: Envelope<T>
  try { payload = await response.json() as Envelope<T> }
  catch (error) { if (init.signal?.aborted) throw error; if (deadline?.aborted) throw new AdminRequestError('ADMIN_NETWORK_UNAVAILABLE'); throw new AdminRequestError(response.ok ? 'ADMIN_RESPONSE_INVALID' : `ADMIN_HTTP_${response.status}`, undefined, undefined, response.status) }
  context.assertCurrent()
  init.signal?.throwIfAborted()
  if (!response.ok || payload?.data === undefined) {
    const missingPondDocuments = response.status === 404 && /^\/screens\/[^/]+\/ponds\/[^/]+\/documents(?:\?|$)/.test(path)
    if ([403,404].includes(response.status) && !missingPondDocuments && (path.startsWith('/screens') || path.includes('/screen-'))) window.dispatchEvent(new Event('huahai-screen-access-ended'))
    if (response.status === 401 && (!path.startsWith('/auth/') || ['/auth/session/bootstrap','/auth/refresh','/auth/phone/change'].includes(path))) window.dispatchEvent(new Event('huahai-admin-session-ended'))
    const reason = payload?.error?.reason_code ?? ''
    throw new AdminRequestError(/^[A-Z][A-Z0-9_]{2,63}$/.test(reason) ? reason : `ADMIN_HTTP_${response.status}`, payload?.trace_id, requestPrefix !== prefix || /\/(function-permissions|permission-owners|function-users|super-admins|role-definitions|insurers|crops|billing|device-platform)(\/|$)/.test(path) || ['/organizations/open', '/auth/password/set'].includes(path) ? payload?.error?.message : undefined, response.status)
  }
  if (path.startsWith('/auth/') && payload.data && typeof payload.data === 'object' && 'csrf_token' in payload.data && typeof payload.data.csrf_token === 'string') csrfToken = payload.data.csrf_token
  if ((['/auth/login','/auth/mfa/verify','/auth/mfa/recovery/verify','/auth/sms/verify','/auth/phone-onboarding/complete'].includes(path) || (/^\/auth\/qr\/challenges\/[^/]+$/.test(path) && (payload.data as { status?: string } | undefined)?.status === 'AUTHENTICATED')) && payload.data && typeof payload.data === 'object' && 'user' in payload.data && 'csrf_token' in payload.data && typeof BroadcastChannel !== 'undefined') {
    const channel = new BroadcastChannel('huahai-session-state')
    channel.postMessage({type:'auth-changed',tabId:sessionTabId})
    channel.close()
  }
  return { data: payload.data, nextCursor: response.headers.get('X-Next-Cursor') }
}

export async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  return (await requestPage<T>(path, init)).data
}

export async function requestFarm<T>(path: string, init: RequestInit = {}): Promise<T> {
  return (await requestPage<T>(path, init, '/api/iot/farm/v1')).data
}

export async function requestFarmBlob(path: string, grant: string, signal?: AbortSignal): Promise<Blob> {
  if (typeof path !== 'string' || /[^\x21-\x7e]/.test(path) || !/^\/organizations\/[A-Za-z0-9_-]{1,128}\/media\/[A-Za-z0-9_-]{1,128}\/download$/.test(path)) throw new AdminRequestError('MEDIA_ACCESS_INVALID', undefined, '文件访问地址不属于当前业务服务。')
  if (typeof grant !== 'string' || /[^\x21-\x7e]/.test(grant) || !/^[0-9a-f]{32,4096}\.[0-9a-f]{64}$/.test(grant)) throw new AdminRequestError('MEDIA_ACCESS_INVALID', undefined, '文件访问授权不完整，请重新读取。')
  const epoch = sessionCoordinator.epoch
  return readQueue.run(() => {
    if (!sessionCoordinator.isCurrent(epoch)) throw new SessionEpochChangedError()
    signal?.throwIfAborted()
    return sessionCoordinator.runShared(async context => {
    context.assertCurrent()
    signal?.throwIfAborted()
    let response: Response
    try { response = await fetch('/api/iot/farm/v1' + path, { method: 'GET', signal, credentials: 'include', redirect: 'error', headers: { Accept: 'image/*, application/pdf', 'X-Farm-Media-Grant': grant } }) }
    catch (error) { context.assertCurrent(); if (signal?.aborted) throw error; throw new AdminRequestError('ADMIN_NETWORK_UNAVAILABLE', undefined, '文件暂时无法读取，请重试。') }
    context.assertCurrent()
    if (response.redirected) throw new AdminRequestError('MEDIA_ACCESS_INVALID', undefined, '文件地址发生跳转，已停止读取。')
    if (response.status !== 200) {
      const payload = await response.json().catch(() => ({})) as Envelope<unknown>
      context.assertCurrent()
      signal?.throwIfAborted()
      if (response.status === 401 && payload.error?.reason_code === 'AUTH_REQUIRED') window.dispatchEvent(new Event('huahai-admin-session-ended'))
      throw new AdminRequestError(payload.error?.reason_code ?? `ADMIN_HTTP_${response.status}`, payload.trace_id, payload.error?.message ?? '文件暂不可访问，请重新读取。', response.status)
    }
    const blob = await response.blob()
    context.assertCurrent()
    signal?.throwIfAborted()
    return blob
    })
  }, signal)
}

export async function requestScreenDocumentBlob(path: string, signal?: AbortSignal): Promise<{ blob: Blob; headers: Headers }> {
  const uuid = '[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}'
  if (!new RegExp('^/screens/' + uuid + '/ponds/' + uuid + '/documents/' + uuid + '/versions/[1-9][0-9]*/original$').test(path)) throw new AdminRequestError('MEDIA_ACCESS_INVALID', undefined, '文件路径不属于当前塘口资料。')
  const epoch = sessionCoordinator.epoch
  return readQueue.run(() => sessionCoordinator.runShared(async context => {
    if (!sessionCoordinator.isCurrent(epoch)) throw new SessionEpochChangedError()
    context.assertCurrent(); signal?.throwIfAborted()
    let response: Response
    try { response = await fetch(prefix + path, { method: 'GET', signal, credentials: 'include', redirect: 'error', headers: { Accept: 'image/jpeg, image/png, application/pdf' } }) }
    catch (error) { context.assertCurrent(); if (signal?.aborted) throw error; throw new AdminRequestError('ADMIN_NETWORK_UNAVAILABLE', undefined, '原件读取失败，请重试。') }
    context.assertCurrent(); signal?.throwIfAborted()
    if (response.redirected) throw new AdminRequestError('MEDIA_ACCESS_INVALID', undefined, '文件地址发生跳转，已停止读取。')
    if (response.status !== 200) {
      const payload = await response.json().catch(() => ({})) as Envelope<unknown>
      context.assertCurrent(); signal?.throwIfAborted()
      if (response.status === 401) window.dispatchEvent(new Event('huahai-admin-session-ended'))
      if (response.status === 403) window.dispatchEvent(new Event('huahai-screen-access-ended'))
      throw new AdminRequestError(payload.error?.reason_code ?? `ADMIN_HTTP_${response.status}`, payload.trace_id, payload.error?.message ?? '当前塘口资料暂不可访问，请重新读取。', response.status)
    }
    const blob = await response.blob()
    context.assertCurrent(); signal?.throwIfAborted()
    return { blob, headers: response.headers }
  }), signal)
}

function pagePath(path: string, cursor: string | null): string {
  const [base, query = ''] = path.split('?', 2)
  const params = new URLSearchParams(query)
  params.set('limit', '200')
  if (cursor) params.set('cursor', cursor)
  else params.delete('cursor')
  return `${base}?${params.toString()}`
}

export async function getCollection<T>(path: string, signal?: AbortSignal): Promise<T[]> {
  const values: T[] = []
  const seenCursors = new Set<string>()
  let cursor: string | null = null
  for (let page = 0; page < MAX_COLLECTION_PAGES; page += 1) {
    const result: PageResult<T[]> = await requestPage<T[]>(pagePath(path, cursor), { signal })
    if (!Array.isArray(result.data)) throw new AdminRequestError('ADMIN_RESPONSE_INVALID')
    if (values.length + result.data.length > MAX_COLLECTION_ITEMS) {
      throw new AdminRequestError('ADMIN_COLLECTION_TOO_LARGE')
    }
    values.push(...result.data)
    if (!result.nextCursor) return values
    if (seenCursors.has(result.nextCursor)) throw new AdminRequestError('ADMIN_PAGINATION_LOOP')
    seenCursors.add(result.nextCursor)
    cursor = result.nextCursor
  }
  throw new AdminRequestError('ADMIN_PAGINATION_LIMIT')
}

const text = (value: unknown, fallback = '—') => typeof value === 'string' || typeof value === 'number' ? String(value) : fallback
// Identity fields must never inherit presentation placeholders or business codes.
const optionalText = (value: unknown): string | undefined => typeof value === 'string' && value.trim() ? value : undefined
const identifier = (value: unknown): string | undefined => {
  const result = optionalText(value)
  return result && !['-', '—'].includes(result.trim()) ? result : undefined
}
const optionalNumber = (value: unknown): number | undefined => typeof value === 'number' && Number.isFinite(value) ? value : undefined
const SOURCE_TYPES = new Set<SourceType>(['TEST_GENERATOR', 'DEVICE', 'MANUAL', 'LAB', 'AI_DERIVED', 'ADMIN_MANAGED', 'LEGACY_IMPORT'])
const source = (...values: unknown[]): SourceType => {
  for (const value of values) {
    const normalized = typeof value === 'string' ? value.trim().toUpperCase() : ''
    if (SOURCE_TYPES.has(normalized as SourceType)) return normalized as SourceType
    if (normalized.startsWith('TEST_GENERATOR')) return 'TEST_GENERATOR'
  }
  return 'UNKNOWN'
}
const health = (value: unknown): '正常' | '需关注' | '离线' | '已隔离' => ({ ACTIVE: '正常', PENDING: '需关注', CALIBRATION_DUE: '需关注', FAULT: '离线', QUARANTINED: '已隔离', REVOKED: '已隔离' }[String(value)] ?? '需关注') as '正常' | '需关注' | '离线' | '已隔离'
const review = (value: unknown) => ({ DRAFT: '草稿', PENDING_REVIEW: '待审批', APPROVED: '已批准', REJECTED: '已拒绝', EXPIRED: '已过期', APPLIED: '已应用', CANCELLED: '已取消', REVOKED: '已撤销' }[String(value)] ?? '待审批') as ReviewStatus
const roleLabel = (value: unknown) => ({ PLATFORM_SUPER_ADMIN: '平台超级管理员', ORG_ADMIN: '机构管理员', STATION_OPERATOR: '基地操作员', INSPECTOR: '检测人员', AI_ANALYST: 'AI分析人员', REVIEWER: '审核人员', CONTROL_OPERATOR: '设备控制员', AUDITOR: '审计人员', VIEWER: '只读用户' }[String(value)] ?? text(value))
/** 功能入口只取必要基地关系，不因此取得基地档案或设备读取权。 */
export async function readStationOptions(permission: string, signal?: AbortSignal, includeInactive = false, details = false): Promise<Row[]> {
  const rows = new Map<string, Row>(), seen = new Set<string>()
  let cursor: string | null = null
  for (let page = 0; page < MAX_COLLECTION_PAGES; page += 1) {
    const query = new URLSearchParams({ for_permission: permission, limit: '100' }); if (cursor) query.set('cursor', cursor)
    if (includeInactive) query.set('include_inactive', 'true')
    if (details) query.set('details', 'true')
    const result = await request<{ items: Row[]; next_cursor: string | null; has_more: boolean }>(`/resource-options/stations?${query}`, { signal })
    if (!Array.isArray(result.items) || result.items.length > 200 || typeof result.has_more !== 'boolean') throw new AdminRequestError('ADMIN_RESPONSE_INVALID')
    for (const row of result.items) {
      if (!row || typeof row !== 'object') throw new AdminRequestError('ADMIN_RESPONSE_INVALID')
      const id = identifier(row.station_id), organization = identifier(row.organization_id)
      if (!id || !organization || typeof row.name !== 'string' || !row.name.trim() || rows.has(id) && rows.get(id)!.organization_id !== organization) throw new AdminRequestError('ADMIN_RESPONSE_INVALID')
      rows.set(id, { ...(details ? row : {}), station_id: id, organization_id: organization, name: row.name, station_type: row.station_type, source_type: row.source_type, data_truth: row.data_truth, status: row.status, station_code: identifier(row.station_code) ?? id, selection_only: details ? row.selection_only : true })
    }
    if (rows.size > MAX_COLLECTION_ITEMS) throw new AdminRequestError('ADMIN_COLLECTION_TOO_LARGE')
    if (!result.has_more) return [...rows.values()]
    if (typeof result.next_cursor !== 'string' || !result.next_cursor || seen.has(result.next_cursor)) throw new AdminRequestError('ADMIN_PAGINATION_LOOP')
    seen.add(result.next_cursor); cursor = result.next_cursor
  }
  throw new AdminRequestError('ADMIN_PAGINATION_LIMIT')
}

type OnboardingPermission = 'gateway:create' | 'sensor:create'
type StationRead = { epoch: number; rows: Promise<Row[]> }
/** 还在途的可接入基地读取。外壳和页面同时要时只发一遍；按权限对象（每次登录都是新的）和登录轮次认，读完就丢。 */
let stationReads = new WeakMap<FunctionAccess, Map<OnboardingPermission, StationRead>>()
function shareStationRead(access: FunctionAccess, permission: OnboardingPermission, read: () => Promise<Row[]>): Promise<Row[]> {
  const epoch = sessionCoordinator.epoch
  const reads = stationReads.get(access) ?? new Map<OnboardingPermission, StationRead>()
  stationReads.set(access, reads)
  const current = reads.get(permission)
  if (current?.epoch === epoch) return current.rows
  const entry = { epoch, rows: read() }
  reads.set(permission, entry)
  const forget = () => { if (reads.get(permission) === entry) reads.delete(permission) }
  entry.rows.then(forget, forget)
  return entry.rows
}
async function stationChoices(permissions: readonly string[]): Promise<Row[]> {
  const choices = new Map<string, Row>()
  for (const action of permissions) for (const row of await readStationOptions(action)) {
    const prior = choices.get(String(row.station_id))
    if (prior && prior.organization_id !== row.organization_id) throw new AdminRequestError('ADMIN_RESPONSE_INVALID')
    choices.set(String(row.station_id), row)
  }
  return [...choices.values()]
}

export async function readOnboardingStations(access: FunctionAccess | undefined, permission: OnboardingPermission, includeAddresses = false): Promise<Row[]> {
  const path = permission === 'gateway:create' ? '/gateway-onboardings' : '/sensors'
  if (!access?.route_permissions) return getCollection<Row>('/stations')
  const readPath = permission === 'gateway:create' ? '/gateway-onboardings' : '/sensors'
  const permissions = [
    ...(operationAllowed(access, path, 'POST') ? [permission] : []),
    ...(operationAllowed(access, readPath) ? [permission === 'gateway:create' ? 'gateway:read' : 'sensor:read'] : []),
  ]
  if (!permissions.length) return getCollection<Row>('/stations')
  const options = await shareStationRead(access, permission, () => stationChoices(permissions))
  if (!includeAddresses || !operationAllowed(access, '/stations')) return options
  // 完整地址只补充同一授权选项；不能用基地档案扩大新增设备的范围。
  try {
    const full = new Map((await getCollection<Row>('/stations')).map(row => [row.station_id, row]))
    return options.map(option => { const row = full.get(option.station_id); return row?.organization_id === option.organization_id ? { ...row, station_id: option.station_id, organization_id: option.organization_id, station_code: option.station_code } : option })
  } catch (error) {
    if (error instanceof AdminRequestError && error.reasonCode.startsWith('AUTH_SESSION_')) throw error
    return options
  }
}

async function snapshotStations(signal?: AbortSignal, stationDetails: boolean | 'management' = true, includeSetupStations = true, historicalStations = false): Promise<Row[]> {
  const hasFull = operationAllowed(functionAccess, '/stations')
  const useSummary = !stationDetails && hasFull && functionAccess?.effective_permissions.includes('station:read')
  const modulePaths: Array<[string, string[], string]> = [
    ['station:read', ['/water-monitor', '/disease-demo'], 'GET'], ['gateway:read', ['/gateways'], 'GET'], ['sensor:read', ['/sensors'], 'GET'],
    ['batch:read', ['/batches'], 'GET'], ['inspection:read', ['/inspections'], 'GET'], ['alert:read', ['/alerts', '/aquaculture', '/aquaculture-real'], 'GET'],
    ['advice:read', ['/decision-advice'], 'GET'], ['feeding:read', ['/feeding-plans'], 'GET'], ['telemetry:read', ['/telemetry/latest', '/ingest/messages'], 'GET'],
    ['gateway:create', ['/gateway-onboardings'], 'POST'], ['sensor:create', ['/sensors'], 'POST'],
  ]
  const permissions = modulePaths.filter(([code, paths, method]) => (!hasFull || includeSetupStations && method === 'POST') && functionAccess?.effective_permissions.includes(code) && paths.some(path => operationAllowed(functionAccess, path, method))).map(([code]) => code)
  const [full, ...options] = await Promise.all([
    stationDetails === 'management' && hasFull ? readStationOptions('station:read', signal, true, true)
      : useSummary ? readStationOptions('station:read', signal, historicalStations)
      : hasFull ? getCollection<Row>('/stations', signal) : Promise.resolve<Row[]>([]),
    ...permissions.map(permission => readStationOptions(permission, signal)),
  ])
  const rows = new Map<string, Row>(full.map(row => [String(row.station_id), row]))
  for (const choices of options) {
    for (const option of choices) {
      const existing = rows.get(String(option.station_id))
      if (existing && existing.organization_id !== option.organization_id) throw new AdminRequestError('ADMIN_RESPONSE_INVALID')
      if (!existing) rows.set(String(option.station_id), option)
    }
    if (rows.size > MAX_COLLECTION_ITEMS) throw new AdminRequestError('ADMIN_COLLECTION_TOO_LARGE')
  }
  return [...rows.values()]
}
const stateLabel = (value: unknown) => ({ ACTIVE: '已启用', INACTIVE: '未启用', LOCKED: '已锁定', ENROLLED: '已设置', NOT_ENROLLED: '未设置', DISABLED: '已停用', RUNNING: '执行中', SUCCEEDED: '已成功', FAILED: '已失败', PENDING: '待执行', CANCELLED: '已取消', EXPIRED: '已过期' }[String(value)] ?? text(value))
const jobTypeLabel = (value: unknown) => ({ AUDIT_EXPORT: '审计导出', TEST_DATA_CLEANUP: '测试数据清理' }[String(value)] ?? text(value))
const healthReason = (row: Row) => text(row.message, {
  PROCESS_RESPONDING: '服务响应正常', POSTGRESQL_QUERY_OK: '数据库查询正常',
  TDENGINE_PROBE_NOT_CONFIGURED: '时序数据库检查尚未配置', WORKER_QUEUE_BLOCKED: '后台任务队列需要检查',
  WORKER_PROBE_NOT_CONFIGURED: '后台任务检查尚未配置', DISK_PROBE_NOT_CONFIGURED: '磁盘检查尚未配置',
  BACKUP_PROBE_NOT_CONFIGURED: '备份检查尚未配置', HEALTH_PROBE_NOT_CONFIGURED: '健康检查尚未配置',
  HEALTH_PROBE_TIMEOUT: '健康检查超时，请重试',
}[String(row.reason_code)] ?? '检查结果待核实')

type ModuleRead<T> = { available: true; data: T; nextCursor?: string | null } | { available: false; data: T; reason: '无权限' | '模块暂不可用' | '请先选择塘口' | '当前页面未读取' }
const WINDOWED_PATHS = new Set(['/ingest/messages', '/ingest/rejections', '/audit-logs', '/system/jobs'])
async function optionalCollection<T>(path: string, fallback: T[], signal?: AbortSignal): Promise<ModuleRead<T[]>> {
  if (!operationAllowed(functionAccess, path)) return { available: false, data: fallback, reason: '无权限' }
  try {
    if (WINDOWED_PATHS.has(path)) {
      const page = await requestPage<T[]>(pagePath(path, null), { signal })
      if (!Array.isArray(page.data) || page.data.length > 200) throw new AdminRequestError('ADMIN_RESPONSE_INVALID')
      return { available: true, data: page.data, nextCursor: page.nextCursor }
    }
    return { available: true, data: await getCollection<T>(path, signal) }
  }
  catch (error) {
    if (signal?.aborted) throw error
    if (error instanceof AdminRequestError && (error.status === 401 || error.reasonCode.startsWith('AUTH_SESSION_'))) throw error
    if (error instanceof AdminRequestError && ['ROLE_FORBIDDEN', 'FUNCTION_PERMISSION_FORBIDDEN', 'FUNCTION_FORBIDDEN', 'SCOPE_FORBIDDEN'].includes(error.reasonCode)) return { available: false, data: fallback, reason: '无权限' }
    if (error instanceof AdminRequestError && error.reasonCode === 'ADMIN_CAPABILITY_DISABLED') return { available: false, data: fallback, reason: '模块暂不可用' }
    if (error instanceof AdminRequestError && (error.status >= 500 || error.status === 429 || error.reasonCode === 'ADMIN_NETWORK_UNAVAILABLE')) return { available: false, data: fallback, reason: '模块暂不可用' }
    throw error
  }
}
export function mapIngressMessage(row: Row): IngressMessage {
  return { id: text(row.message_id), stationId: identifier(row.station_id), stationCode: text(row.station_code, row.scope_binding === 'UNBOUND' ? '未绑定' : '未知范围'), gateway: text(row.gateway_code, text(row.node_id)), receivedAt: text(row.received_at), outcome: ({ PROCESSED: '已接收', RECEIVED: '处理中', PROCESSING: '处理中', RETRY: '需重试', REJECTED: '已拒绝', DEAD: '已拒绝' }[text(row.status)] ?? '处理中') as IngressMessage['outcome'], reasonCode: text(row.error_code, text(row.status)), source: source(row.source_type) }
}

export type ApiUser = { user_id?: string; farm_enabled?: boolean; display_name: string; roles: string[]; function_access?: FunctionAccess }
type LoginResult = { status: string; csrf_token?: string; user?: ApiUser }
const userView = (user: ApiUser) => { functionAccess = user.function_access; return { ...(user.user_id ? { userId: user.user_id } : {}), ...(typeof user.farm_enabled === 'boolean' ? { farmEnabled: user.farm_enabled } : {}), displayName: user.display_name, roles: user.roles, ...(user.function_access ? { functionAccess: user.function_access } : {}) } }
/** 登录接口（含短信登录）返回的账号：记下功能权限供页面与请求判定，并转成页面用的账号对象。 */
export const adoptLoginUser = (user: ApiUser) => userView(user)

export const httpAdapter: AdminAdapter = {
  mode: 'api',
  async login({ loginName, password }) {
    sessionCoordinator.bumpEpoch()
    csrfToken = ''
    const data = await request<LoginResult>('/auth/login', { method: 'POST', body: JSON.stringify({ login_name: loginName, password }) })
    if (data.status === 'MFA_REQUIRED') return { mfaRequired: true }
    if (!data.user || !data.csrf_token) throw new AdminRequestError('AUTH_RESPONSE_INVALID')
    return { mfaRequired: false, user: userView(data.user) }
  },
  async verifyMfa(code) {
    const data = await request<LoginResult>('/auth/mfa/verify', { method: 'POST', body: JSON.stringify({ code }) })
    if (!data.user || !data.csrf_token) throw new AdminRequestError('AUTH_RESPONSE_INVALID')
    return userView(data.user)
  },
  async verifyMfaRecovery(code) {
    const data = await request<LoginResult>('/auth/mfa/recovery/verify', { method: 'POST', body: JSON.stringify({ recovery_code: code }) })
    if (!data.user || !data.csrf_token) throw new AdminRequestError('AUTH_RESPONSE_INVALID')
    return userView(data.user)
  },
  async changePassword({ currentPassword, newPassword }) {
    await request<{ status: string }>('/auth/password/change', { method: 'POST', body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }) })
    sessionCoordinator.bumpEpoch(); csrfToken = ''
  },
  async listLogins(signal) {
    const data = await request<{ items?: Array<{ login_id: string; occurred_at: string; method: string; device_label?: string; ip_masked?: string; is_new_device?: boolean; is_current?: boolean; active?: boolean }> }>('/me/logins', { signal })
    if (!Array.isArray(data?.items)) throw new AdminRequestError('AUTH_RESPONSE_INVALID')
    return data.items.map(item => ({ id: String(item.login_id), occurredAt: String(item.occurred_at), method: (['QR', 'SMS', 'PASSWORD'].includes(item.method) ? item.method : 'PASSWORD') as LoginRecord['method'], deviceLabel: item.device_label ?? '', ipMasked: item.ip_masked ?? '', isNewDevice: item.is_new_device === true, isCurrent: item.is_current === true, active: item.active === true }))
  },
  async revokeOtherSessions() {
    const data = await request<{ revoked?: number }>('/auth/sessions/revoke-others', { method: 'POST' })
    return typeof data?.revoked === 'number' ? data.revoked : 0
  },
  clearLocalSession() { sessionCoordinator.bumpEpoch(); csrfToken = ''; functionAccess = undefined },
  async restoreSession() {
    try {
      const data = await request<LoginResult>('/auth/session/bootstrap', { method: 'POST' })
      if (!data.user || !data.csrf_token) throw new AdminRequestError('AUTH_RESPONSE_INVALID')
      return userView(data.user)
    } catch (error) {
      if (error instanceof AdminRequestError && ['AUTH_SESSION_REQUIRED', 'AUTH_SESSION_EXPIRED', 'AUTH_SESSION_REVOKED', 'AUTH_SESSION_INVALID', 'AUTH_SESSION_TOKEN_REUSED'].includes(error.reasonCode)) return null
      throw error
    }
  },
  async refreshSession() { const data = await request<{ csrf_token: string }>('/auth/refresh', { method: 'POST' }); if (!data.csrf_token) throw new AdminRequestError('AUTH_RESPONSE_INVALID') },
  async logout() { if (!csrfToken) return; try { await request<{ status: string }>('/auth/logout', { method: 'POST' }) } finally { sessionCoordinator.bumpEpoch(); csrfToken = '' } },
  async mutate<T = unknown>(path: string, method: 'POST' | 'PATCH' | 'PUT', payload: Record<string, unknown>, options: { version?: number; idempotencyKey?: string } = {}) {
    const idempotencyKey = options.idempotencyKey ?? (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function' ? crypto.randomUUID() : `huai-${Date.now()}-${Math.random().toString(36).slice(2)}`)
    const headers = new Headers({ 'Idempotency-Key': idempotencyKey })
    if (options.version !== undefined) headers.set('If-Match', `"${options.version}"`)
    try { return await request<T>(path, { method, headers, body: JSON.stringify(payload) }) }
    // 写之前开始的读取里没有这次的改动（如刚建的基地），之后的不再接着用
    finally { stationReads = new WeakMap() }
  },
  async read<T = unknown>(path: string, signal?: AbortSignal): Promise<T> {
    // A partial latest page must not be mistaken for a base without device readings.
    if (['/telemetry/latest','/gateways','/sensors'].includes(path.split('?')[0])) return await getCollection<Row>(path, signal) as T
    return request<T>(path, { signal })
  },
  readPage<T = unknown>(path: string, signal?: AbortSignal): Promise<PageResult<T>> {
    return requestPage<T>(path, { signal }, prefix, foregroundReads)
  },
  async getSnapshot({ modules, signal, stationDetails, directory = 'stations', includeSetupStations, includeUserNames, scopedIngress, historicalStations } = {}) {
    const read = (module: ModuleKey, path: string): Promise<ModuleRead<Row[]>> =>
      !modules || modules.includes(module) ? optionalCollection<Row>(path, [], signal)
        : Promise.resolve({ available: false, data: [], reason: '当前页面未读取' })
    const approvals = read('approvals', '/change-requests')
    const batchRecords = includeUserNames
      ? approvals.then(result => result.data.some(row => row.action === 'batch.cancel')
        ? read('batches', '/batches')
        : { available: false as const, data: [], reason: '当前页面未读取' as const })
      : read('batches', '/batches')
    const [organizations, stations, managedUsers, roleCatalog, permissionCatalog, gateways, sensors, batches, inspections, changeRequests, alerts, advice, plans, telemetry, corrections, metrics, metricChanges, ingestMessages, ingestRejections, systemHealth, jobs, audit] = await Promise.all([
      (directory === 'stations' || directory === 'organizations') && operationAllowed(functionAccess, '/organizations') ? getCollection<Row>('/organizations', signal) : Promise.resolve<Row[]>([]),
      (directory === 'stations' || directory === 'station-only') ? snapshotStations(signal, stationDetails, includeSetupStations, historicalStations) : Promise.resolve<Row[]>([]),
      includeUserNames ? optionalCollection<Row>('/users', [], signal) : read('identity', '/users'),
      read('identity', '/roles'), read('identity', '/permissions'),
      Promise.resolve<ModuleRead<Row[]>>({available:false,data:[],reason:operationAllowed(functionAccess,'/gateways')?'请先选择塘口':'无权限'}),
      Promise.resolve<ModuleRead<Row[]>>({available:false,data:[],reason:operationAllowed(functionAccess,'/sensors')?'请先选择塘口':'无权限'}),
      batchRecords, read('inspections', '/inspections'), approvals, read('security', '/alerts'), read('advice', '/decision-advice'), read('feeding', '/feeding-plans'),
      Promise.resolve<ModuleRead<Row[]>>({available:false,data:[],reason:operationAllowed(functionAccess,'/telemetry/latest')?'请先选择塘口':'无权限'}),
      read('corrections', '/telemetry-corrections'), read('protocol', '/metrics'), read('protocol', '/metric-change-requests'),
      read('ingress', '/ingest/messages'),
      scopedIngress ? Promise.resolve<ModuleRead<Row[]>>({ available: true, data: [] }) : read('ingress', '/ingest/rejections'), read('health', '/system/health'), read('recovery', '/system/jobs'), read('audit', '/audit-logs'),
    ])
    return mapAdminSnapshotData({organizations,stations,managedUsers,roleCatalog,permissionCatalog,gateways,sensors,batches,inspections,changeRequests,alerts,advice,plans,telemetry,corrections,metrics,metricChanges,ingestMessages,ingestRejections,systemHealth,jobs,audit})
  },
}


export function mapAdminSnapshotData({organizations,stations,managedUsers,roleCatalog,permissionCatalog,gateways,sensors,batches,inspections,changeRequests,alerts,advice,plans,telemetry,corrections,metrics,metricChanges,ingestMessages,ingestRejections,systemHealth,jobs,audit}:{organizations:Row[];stations:Row[];managedUsers:ModuleRead<Row[]>;roleCatalog:ModuleRead<Row[]>;permissionCatalog:ModuleRead<Row[]>;gateways:ModuleRead<Row[]>;sensors:ModuleRead<Row[]>;batches:ModuleRead<Row[]>;inspections:ModuleRead<Row[]>;changeRequests:ModuleRead<Row[]>;alerts:ModuleRead<Row[]>;advice:ModuleRead<Row[]>;plans:ModuleRead<Row[]>;telemetry:ModuleRead<Row[]>;corrections:ModuleRead<Row[]>;metrics:ModuleRead<Row[]>;metricChanges:ModuleRead<Row[]>;ingestMessages:ModuleRead<Row[]>;ingestRejections:ModuleRead<Row[]>;systemHealth:ModuleRead<Row[]>;jobs:ModuleRead<Row[]>;audit:ModuleRead<Row[]>}){
    const orgNames = new Map(organizations.filter(row => identifier(row.organization_id)).map(row => [text(row.organization_id), text(row.name)]))
    const stationCodes = new Map(stations.filter(row => identifier(row.station_id)).map(row => [text(row.station_id), text(row.station_code)]))
    const stationSources = new Map(stations.filter(row => identifier(row.station_id)).map(row => [text(row.station_id), source(row.source_type, row.data_truth, row.truth_label)]))
    const gatewayRows = gateways.data
    const sensorRows = sensors.data
    const batchRows = batches.data
    const metricRows = metrics.data
    const gatewayById = new Map(gatewayRows.filter(row => identifier(row.gateway_id)).map(row => [text(row.gateway_id), row]))
    const sensorCodes = new Map(sensorRows.filter(row => identifier(row.sensor_id)).map(row => [text(row.sensor_id), text(row.sensor_code)]))
    const metricNames = new Map(metricRows.map(row => [text(row.code), `${text(row.code)} · ${text(row.name)} ${text(row.unit, '')}`.trim()]))
    const batchCodes = new Map(batchRows.filter(row => identifier(row.batch_id)).map(row => [text(row.batch_id), text(row.batch_code)]))
    const stationForSensor = (sensor: Row) => stationCodes.get(text(gatewayById.get(text(sensor.gateway_id))?.station_id)) ?? '未知范围'
    const telemetryRows = telemetry.data
    const latestStationTime = (stationId: unknown) => telemetryRows.filter(item => identifier(stationId) !== undefined && item.station_id === stationId).map(item => text(item.observed_at, '')).sort().at(-1)
    const telemetryValue = (row: Row) => text((row.effective_overlay as Row | undefined)?.display_value, text((row.original as Row | undefined)?.value_text, '未读取'))
    const telemetrySource = (row: Row) => source((row.original as Row | undefined)?.source_type, (row.original as Row | undefined)?.data_truth, (row.original as Row | undefined)?.truth_label)
    const reason: AdminSnapshot['moduleReasons'] = {}
    const moduleResults: Array<[ModuleKey, ModuleRead<unknown[]>]> = [
      ['identity', managedUsers], ['identity', roleCatalog], ['identity', permissionCatalog], ['gateways', gateways], ['sensors', sensors], ['batches', batches], ['inspections', inspections], ['approvals', changeRequests], ['security', alerts], ['advice', advice], ['feeding', plans], ['telemetry', telemetry], ['corrections', corrections], ['protocol', metrics], ['protocol', metricChanges], ['ingress', ingestMessages], ['health', systemHealth], ['recovery', jobs], ['audit', audit],
    ]
    for (const [key, result] of moduleResults) if (!result.available) reason[key] ??= result.reason
    const enabled = (result: ModuleRead<unknown[]>) => result.available
    const inspectionQuarantine = (row: Row): '扫描通过' | '隔离中' | '已拒绝' | '附件状态未加载' => ({ SCANNED: '扫描通过', READY: '扫描通过', PASSED: '扫描通过', QUARANTINED: '隔离中', REJECTED: '已拒绝' }[String(row.attachment_status ?? row.storage_status ?? '').toUpperCase()] ?? '附件状态未加载') as '扫描通过' | '隔离中' | '已拒绝' | '附件状态未加载'
    return {
      organizations: organizations.map(row => ({ id: identifier(row.organization_id) ?? '', name: text(row.name), status: text(row.status, 'UNKNOWN'), source: source(row.source_type, row.data_truth, row.truth_label), creditSubjectRef: text(row.credit_subject_ref, ''), version: typeof row.version === 'number' ? row.version : undefined, businessType: optionalText(row.business_type) })),
      stations: stations.map(row => ({ remoteMonitoring: parseMonitoring(row.remote_monitoring), demoCapabilities: parseDemoCapabilities(row.demo_capabilities), id: identifier(row.station_id), organizationId: identifier(row.organization_id), stationType: optionalText(row.station_type), subtype: optionalText(row.subtype), province: optionalText(row.province), city: optionalText(row.city), district: optionalText(row.district), addressDetail: optionalText(row.address_detail), latitude: optionalNumber(row.latitude), longitude: optionalNumber(row.longitude), rawStatus: optionalText(row.status), code: text(row.station_code), name: text(row.name), organization: orgNames.get(text(row.organization_id)) ?? text(row.organization_id), status: text(row.status) as 'ACTIVE' | 'MAINTENANCE' | 'INACTIVE', source: source(row.source_type, row.data_truth, row.truth_label), freshness: row.selection_only ? '仅基地选择目录；未读取观测或设备数量' : text(latestStationTime(row.station_id) ?? row.freshness ?? row.last_seen_at, '尚无观测记录'), gatewayCount: row.selection_only ? undefined : Number(row.gateway_count ?? 0), sensorCount: row.selection_only ? undefined : Number(row.sensor_count ?? 0), version: typeof row.version === 'number' ? row.version : undefined })),
      gateways: gatewayRows.map(row => ({ id: identifier(row.gateway_id), stationId: identifier(row.station_id), nodeId: identifier(row.node_id), code: text(row.gateway_code), name: text(row.display_name ?? row.node_id), stationCode: stationCodes.get(text(row.station_id)) ?? text(row.station_id), serialNo: text(row.serial_no), status: health(row.auth_status), rawStatus: text(row.auth_status), firmware: text(row.firmware_version), lastSeen: text(row.last_seen_at ?? row.last_seen, '最后数据待核验'), source: source(row.source_type, row.data_truth, row.truth_label, stationSources.get(text(row.station_id))), version: typeof row.version === 'number' ? row.version : undefined })),
      sensors: sensorRows.map(row => { const gateway = gatewayById.get(text(row.gateway_id)); const observation = telemetryRows.find(item => identifier(row.sensor_id) !== undefined && item.sensor_id === row.sensor_id); return { id: identifier(row.sensor_id), gatewayId: identifier(row.gateway_id), metricCode: optionalNumber(row.metric_code), modbusAddress: optionalNumber(row.modbus_address), installPosition: optionalText(row.install_position), rawStatus: optionalText(row.status), code: text(row.sensor_code), name: text(row.install_position, text(row.sensor_code)), stationCode: stationForSensor(row), metric: metricNames.get(text(row.metric_code)) ?? text(row.metric_code), value: telemetryValue(observation ?? {}), status: health(row.status), calibration: text(row.calibration_summary, '标定记录需在详情核验'), freshness: text(observation?.observed_at ?? row.freshness ?? row.last_seen_at, '尚无观测记录'), source: observation ? telemetrySource(observation) : source(row.source_type, row.data_truth, row.truth_label, stationSources.get(text(gateway?.station_id))), version: typeof row.version === 'number' ? row.version : undefined } }),
      approvals: changeRequests.data.map(row => ({ id: text(row.request_id), organizationId: typeof row.organization_id === 'string' && row.organization_id ? row.organization_id : undefined, stationCode: row.station_id ? (stationCodes.get(text(row.station_id)) ?? text(row.station_id)) : undefined, type: text(row.action), target: `${text(row.object_type)} · ${text(row.object_id)}`, applicant: text(row.created_by), submittedAt: text(row.submitted_at, '尚未提交'), policy: `需要 ${text((row.approval_policy as Row | undefined)?.required_approvals, '1')} 人审批`, status: review(row.status), rawStatus: text(row.status), source: source(row.source_type, row.data_truth, row.truth_label), action: text(row.action), objectType: text(row.object_type), objectId: text(row.object_id), payloadHash: text(row.payload_hash, ''), objectHash: text(row.object_hash, ''), scopeHash: text(row.scope_hash, ''), evidenceHash: text(row.evidence_hash, ''), planHash: text(row.plan_hash, ''), intendedApplierId: text(row.intended_applier_id, ''), version: typeof row.version === 'number' ? row.version : undefined })),
      advice: advice.data.map(row => ({ id: text(row.advice_id), title: text(row.title), stationCode: stationCodes.get(text(row.station_id)) ?? text(row.station_id), generatedBy: text(row.generated_by), validUntil: text(row.valid_until), reviewStatus: review(row.review_status), rawStatus: text(row.review_status), source: source((row.evidence as Row[] | undefined)?.[0]?.source_type, row.data_truth, row.truth_label, row.source_type), evidence: ((row.evidence as Row[] | undefined) ?? []).map(item => `${text(item.metric_code)} · ${text(item.value)} · ${source(item.source_type, item.data_truth, item.truth_label)}`), evidenceSetHash: text(row.evidence_set_hash, ''), version: typeof row.version === 'number' ? row.version : undefined })),
      feedingPlans: plans.data.map(row => ({ id: text(row.plan_id), stationCode: stationCodes.get(text(row.station_id)) ?? text(row.station_id), batch: batchCodes.get(text(row.batch_id)) ?? text(row.batch_id), status: ({ APPROVED: '已批准', PENDING_REVIEW: '待审批', PREPARED: '已准备命令' }[text(row.status)] ?? '待审批') as FeedingPlan['status'], rawStatus: text(row.status), dailyLimit: `目标 ${text(row.target_daily_feed_kg)} kg`, evidence: `证据快照 ${text(row.evidence_set_hash)}`, evidenceSetHash: text(row.evidence_set_hash, ''), reviewRequestId: text(row.review_request_id, ''), source: source((row.evidence as Row[] | undefined)?.[0]?.source_type, row.data_truth, row.truth_label, row.source_type), version: typeof row.version === 'number' ? row.version : undefined })),
      audit: audit.data.map(row => ({ id: text(row.event_id), stationCode: row.station_id ? stationCodes.get(text(row.station_id)) : undefined, source: source(row.source_type, row.data_truth, row.truth_label), at: text(row.occurred_at), action: text(row.action), actor: text(row.actor_hint, '系统'), target: text(row.target_hint), result: text(row.result), reasonCode: text(row.reason_code) })),
      identityUsers: managedUsers.data.map(row => ({ id: text(row.user_id), name: text(row.display_name), login: text(row.login_name), stationCode: Array.isArray(row.station_scopes) && row.station_scopes.length === 1 ? stationCodes.get(text(row.station_scopes[0])) : undefined, role: Array.isArray(row.roles) ? row.roles.map(roleLabel).join(' / ') : '尚未分配角色', session: `账号${stateLabel(row.status)} · 二次验证${stateLabel(row.mfa_status)}`, status: text(row.status), mfaStatus: text(row.mfa_status), roles: Array.isArray(row.roles) ? row.roles.map((value) => text(value)) : [], organizationIds: Array.isArray(row.organization_scopes) ? row.organization_scopes.map((value) => text(value)) : [], stationIds: Array.isArray(row.station_scopes) ? row.station_scopes.map((value) => text(value)) : [], version: typeof row.version === 'number' ? row.version : undefined, source: 'UNAVAILABLE' })),
      batches: batchRows.map(row => ({ farmManaged: row.farm_managed === true, internalId: identifier(row.batch_id), stationId: identifier(row.station_id), plannedStartedAt: optionalText(row.planned_started_at), id: identifier(row.batch_id) ?? '', stationCode: stationCodes.get(text(row.station_id)) ?? text(row.station_id), name: text(row.batch_code), species: text(row.commodity), status: ({ PLANNED: '计划中', ACTIVE: '进行中', COMPLETED: '已归档', CANCELLED: '已取消' }[text(row.status)] ?? '计划中') as '进行中' | '计划中' | '已归档' | '已取消', rawStatus: text(row.status), startedAt: text(row.planned_started_at), source: source(row.source_type, row.data_truth, row.truth_label), version: typeof row.version === 'number' ? row.version : undefined })),
      inspections: inspections.data.map(row => ({ id: text(row.inspection_id), stationCode: stationCodes.get(text(batchRows.find(batch => text(batch.batch_id) === text(row.batch_id))?.station_id)) ?? '未知范围', batchId: batchCodes.get(text(row.batch_id)) ?? text(row.batch_id), item: text((row.result_payload as Row | undefined)?.item, '检测记录'), status: ({ PASS: '已定稿', PENDING: '待复核', FAIL: '未通过', INCONCLUSIVE: '结论不确定', CANCELLED: '已取消' }[text(row.status)] ?? '已隔离') as InspectionRecord['status'], rawStatus: text(row.status), attachment: text(row.attachment_filename, '附件元数据未加载'), quarantine: inspectionQuarantine(row), source: source(row.source_type, row.data_truth, row.truth_label), version: typeof row.version === 'number' ? row.version : undefined, payloadHash: text(row.payload_hash, '') })),
      telemetry: telemetryRows.map(row => ({ observationEventId: identifier(row.observation_event_id), correctionEligible: row.correction_eligible === true && identifier(row.observation_event_id) !== undefined, id: identifier(row.observation_event_id) ?? identifier(row.telemetry_id) ?? '', stationCode: stationCodes.get(text(row.station_id)) ?? text(row.station_id), sensorCode: row.channel_id ? text(row.point_name, '未命名测点') : sensorCodes.get(text(row.sensor_id)) ?? text(row.sensor_id), metric: metricNames.get(text(row.metric_code)) ?? text(row.metric_code), metricCode: optionalNumber(row.metric_code), rawValue: text((row.original as Row | undefined)?.value_text, '未读取'), value: telemetryValue(row), observedAt: text(row.observed_at), kind: '实时', source: telemetrySource(row), gatewayId: identifier(row.gateway_id), channelId: identifier(row.channel_id), assetId: identifier(row.asset_id), pointId: identifier(row.point_id), pointName: optionalText(row.point_name), gatewayName: optionalText(row.gateway_name), busId: optionalText(row.bus_id), modbusAddress: optionalNumber(row.modbus_address) })),
      ingressMessages: [...ingestMessages.data.map(mapIngressMessage), ...ingestRejections.data.map(row => ({ id: `rejection:${text(row.reason_code)}`, stationCode: '系统范围', gateway: '接入拒绝汇总', receivedAt: text(row.last_seen_at), outcome: '已拒绝' as const, reasonCode: `${text(row.reason_code)} · ${text(row.rejection_count, '0')}次`, source: 'UNAVAILABLE' as const }))],
      securityAlerts: alerts.data.map(row => ({ id: text(row.alert_id), stationCode: stationCodes.get(text(row.station_id)) ?? text(row.station_id), severity: ({ HIGH: '高', MEDIUM: '中' }[text(row.severity)] ?? '低') as '高' | '中' | '低', title: text(row.message), status: text(row.status) === 'RESOLVED' ? '已缓解' : '待核验', detectedAt: text(row.detected_at ?? row.created_at ?? row.acknowledged_at, '发现时间待核验'), source: source(row.source_type, row.data_truth, row.truth_label), version: typeof row.version === 'number' ? row.version : undefined })),
      telemetryCorrections: corrections.data.map(row => ({ id: text(row.correction_id), stationCode: stationCodes.get(text(row.station_id)) ?? text(row.station_id), telemetryId: text(row.observation_event_id), originalValue: text(row.original_value), proposedValue: text(row.corrected_value, '未替换'), reason: text(row.reason), applicant: text(row.submitted_by), status: review(row.status), rawStatus: text(row.status), operation: text(row.operation), source: source(row.source_type, row.data_truth, row.truth_label), version: typeof row.version === 'number' ? row.version : undefined, payloadHash: text(row.payload_hash, ''), objectHash: text(row.target_object_hash ?? row.object_hash, ''), scopeHash: text(row.scope_hash, ''), leafHash: text(row.submitted_leaf_hash ?? row.leaf_hash, '') })),
      protocolMetrics: metricRows.map(row => ({ code: text(row.code), name: text(row.name), unit: text(row.unit), version: text(row.protocol_version ?? row.version, '受控 registry'), status: text(row.registry_status) === 'ACTIVE' ? '生效' : '待变更', source: source(row.source_type, row.data_truth, row.truth_label) })),
      protocolChanges: metricChanges.data.map(row => ({ id: text(row.request_id), title: `指标 ${text(row.code)} 变更`, fromVersion: text(row.base_version), toVersion: text((row.proposed_version as Row | undefined)?.protocol_version, '目标版本待提供'), status: review(row.status), rawStatus: text(row.status), source: source(row.source_type, row.data_truth, row.truth_label), version: typeof row.version === 'number' ? row.version : undefined, baseVersion: typeof row.base_version === 'number' ? row.base_version : Number(row.base_version ?? 0), payloadHash: text(row.payload_hash, ''), objectHash: text(row.object_hash, ''), scopeHash: text(row.scope_hash, '') })),
      systemHealth: systemHealth.data.map(row => ({ component: ({ api: '后台服务', postgresql: '业务数据库', tdengine: '时序数据库', worker: '后台任务', disk: '磁盘', backup: '备份' }[text(row.component)] ?? '其他组件'), status: ({ HEALTHY: '正常', ATTENTION: '需关注', UNVERIFIED: '需关注' }[text(row.status)] ?? '离线') as '正常' | '需关注' | '离线', checkedAt: text(row.checked_at), evidence: healthReason(row), source: 'UNAVAILABLE' })),
      adminJobs: jobs.data.map(row => ({ id: text(row.job_id), type: jobTypeLabel(row.job_type), status: stateLabel(row.status), createdAt: text(row.created_at, '创建时间待提供'), source: source(row.source_type, row.data_truth, row.truth_label), version: typeof row.version === 'number' ? row.version : undefined })),
      recoveryIntegrations: [],
      moduleAvailability: { gateways: enabled(gateways), sensors: enabled(sensors), approvals: enabled(changeRequests), advice: enabled(advice), feeding: enabled(plans), audit: enabled(audit), identity: enabled(managedUsers) && enabled(roleCatalog) && enabled(permissionCatalog), batches: enabled(batches), inspections: enabled(inspections), telemetry: enabled(telemetry), ingress: enabled(ingestMessages), security: enabled(alerts), corrections: enabled(corrections), protocol: enabled(metrics) && enabled(metricChanges), health: enabled(systemHealth), recovery: enabled(jobs) },
      moduleReasons: reason,
      collectionWindows: {
        ingress: { loaded: ingestMessages.data.length, limit: 200, hasMore: ingestMessages.available && Boolean(ingestMessages.nextCursor) },
        audit: { loaded: audit.data.length, limit: 200, hasMore: audit.available && Boolean(audit.nextCursor) },
        jobs: { loaded: jobs.data.length, limit: 200, hasMore: jobs.available && Boolean(jobs.nextCursor) },
      },
    } satisfies AdminSnapshot
}

/** 独立基地入口复用既有分页上限，不加载其他管理模块。 */
export async function readAuthorizedCollection<T>(path: string): Promise<T[]> {
  return getCollection<T>(path)
}
