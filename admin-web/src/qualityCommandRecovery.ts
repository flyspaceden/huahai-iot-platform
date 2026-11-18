import { AdminRequestError } from './api/http'
import { FarmRequestError, type FarmClient } from './api/farm'
import type { QualityPendingCommand, QualityOptions } from './qualityReportTypes'

export interface QualityRecoveryGuard { userId: string; signal?: AbortSignal; active: () => boolean; onWrite?: () => void }
export interface QualityRestoredDraft { command: QualityPendingCommand; detail: unknown }
export interface LabUploadTarget { unit_id: string | null; batch_id: string | null; document_id?: string }
export const missingQualityReceipt = (error: unknown) => Boolean(error && typeof error === 'object' && 'status' in error && error.status === 404 && 'reasonCode' in error && error.reasonCode === 'RESOURCE_NOT_FOUND')
function current(guard: QualityRecoveryGuard) { if (guard.signal?.aborted || !guard.active()) throw new DOMException('账号、公司或权限已变化，原操作已保留', 'AbortError') }
function inCurrentContext(client: FarmClient, guard: QualityRecoveryGuard) { const version = client.contextVersion?.(), active = guard.active; return { ...guard, active: () => active() && client.contextVersion?.() === version } }
function denied(message: string): never { throw new FarmRequestError('SCOPE_FORBIDDEN', message, 403) }
export async function assertQualityActor(client: FarmClient, company: string, guard: QualityRecoveryGuard) {
  current(guard)
  const value = await client.request<{ member?: { user_id?: string } }>(client.organizationPath(company, '/bootstrap'), 'GET', undefined, guard.signal)
  current(guard)
  if (!guard.userId || value?.member?.user_id !== guard.userId) denied('当前身份与原操作不一致，请在原账号和原公司核对。')
}
function route(client: FarmClient, company: string, command: QualityPendingCommand) {
  const base = client.organizationPath(company, '')
  if (command.kind === 'REPORT' && command.path === base + '/quality-reports') return { method: 'POST', savedId: '' }
  const prefix = command.kind === 'LAB' ? '/lab-documents' : command.kind === 'STANDARD' ? '/report-standards' : ''
  if (!prefix) denied('原操作类型未完整读取，请保留原操作。')
  if (command.path === base + prefix) return { method: 'POST', savedId: '' }
  const tail = command.path.slice((base + prefix + '/').length)
  if (command.path.startsWith(base + prefix + '/') && /^[A-Za-z0-9_-]+(?:\/versions)?$/.test(tail)) {
    const [savedId, suffix] = tail.split('/')
    if (command.kind === 'LAB' && suffix === 'versions' || command.kind === 'STANDARD' && !suffix) return { method: command.kind === 'STANDARD' ? 'PUT' : 'POST', savedId }
  }
  return denied('原操作地址不属于当前公司，请保留原操作。')
}
export async function assertQualityCommandAccess(client: FarmClient, company: string, command: QualityPendingCommand, guard: QualityRecoveryGuard, actorChecked = false) {
  guard = inCurrentContext(client, guard)
  if (!actorChecked) await assertQualityActor(client, company, guard)
  const target = route(client, company, command)
  if (command.kind === 'LAB' && command.body.schema_version === 2) return (await import('./qualityLabV2')).assertLabV2CommandAccess(client, company, command, guard, true)
  const options = await client.request<QualityOptions>(client.organizationPath(company, '/quality-report-options'), 'GET', undefined, guard.signal)
  current(guard)
  if (!options?.permissions || !Array.isArray(options.unit_options) || !Array.isArray(options.batch_options)) denied('当前操作目录未完整读取，原操作仍保留。')
  const permission = command.kind === 'REPORT' ? 'can_generate' : command.kind === 'LAB' ? 'can_edit_lab' : 'can_configure_standards'
  if (options.permissions[permission] !== true) denied('当前没有原操作的保存权限，请重新读取权限后核对。')
  let retained = false, latest: unknown = null, detail: unknown = null
  if (target.savedId) {
    if (command.kind === 'LAB') {
      const value = await client.request<{ document?: { document_id: string }; version?: { document_id: string; unit_id: string | null; batch_id: string | null }; permissions?: { can_edit_lab: boolean } }>(client.organizationPath(company, '/lab-documents/' + target.savedId), 'GET', undefined, guard.signal)
      current(guard)
      if (value?.document?.document_id !== target.savedId || value.version?.document_id !== target.savedId || value.permissions?.can_edit_lab !== true) denied('当前不能更正这份原资料，原内容仍保留。')
      latest = value.version; detail = value
      retained = (value.version.unit_id || null) === (command.body.unit_id || null) && (value.version.batch_id || null) === (command.body.batch_id || null)
    } else {
      const value = await client.request<{ standard?: { standard_id: string }; permissions?: { can_configure_standards: boolean } }>(client.organizationPath(company, '/report-standards/' + target.savedId), 'GET', undefined, guard.signal)
      current(guard)
      if (value?.standard?.standard_id !== target.savedId || value.permissions?.can_configure_standards !== true) denied('当前不能维护这份依据，原内容仍保留。')
      latest = value.standard; detail = value
    }
  }
  if (command.kind !== 'STANDARD' && !retained) {
    const unit = typeof command.body.unit_id === 'string' && command.body.unit_id
    const batch = typeof command.body.batch_id === 'string' && command.body.batch_id
    const writable = command.kind === 'REPORT' ? 'can_generate' : 'can_edit_lab'
    if (Boolean(unit) === Boolean(batch) || unit && !options.unit_options.some(row => row.unit_id === unit && row[writable] === true) || batch && !options.batch_options.some(row => row.batch_id === batch && row[writable] === true)) denied('原操作目标已不在当前可写范围，原内容仍保留。')
  }
  return { ...target, options, latest, detail }
}
export async function continueQualityCommand<T>(client: FarmClient, company: string, original: QualityPendingCommand, guard: QualityRecoveryGuard): Promise<T> {
  const command = structuredClone(original)
  guard = inCurrentContext(client, guard)
  if (command.kind === 'LAB' && command.body.schema_version === 2) { const target = route(client, company, command); return (await import('./qualityLabV2')).continueLabV2(client, company, command, target.savedId, guard) as Promise<T> }
  route(client, company, command); current(guard)
  let found = false, result: T | undefined
  try { result = await client.request<T>(client.organizationPath(company, '/sync/receipts/' + encodeURIComponent(String(command.body.client_command_id))), 'GET', undefined, guard.signal); found = true }
  catch (error) { current(guard); if (!missingQualityReceipt(error)) throw error }
  await assertQualityActor(client, company, guard)
  if (found) return result as T
  const target = await assertQualityCommandAccess(client, company, command, guard, true)
  current(guard); guard.onWrite?.()
  const saved = await client.request<T>(command.path, target.method, command.body, guard.signal)
  current(guard); return saved
}

export interface RejectedQualityCommand { command: QualityPendingCommand; status: number; reason_code: string }
const pendingReportKey = (company: string, userId: string) => 'farm:pending-report:v1:' + encodeURIComponent(userId) + ':' + encodeURIComponent(company)
export function pendingReport(company: string, userId: string): QualityPendingCommand | null {
  const raw = localStorage.getItem(pendingReportKey(company, userId))
  if (raw === null) return null
  const row = JSON.parse(raw), body = row?.body
  if (row?.kind !== 'REPORT' || row.path !== '/organizations/' + encodeURIComponent(company) + '/quality-reports' || body?.report_type !== 'POND_PERIOD' || typeof body.client_command_id !== 'string' || !body.client_command_id || typeof body.unit_id !== 'string' || !body.unit_id || typeof body.date_from !== 'string' || typeof body.date_to !== 'string') throw new Error('原报告请求未完整读取，已保留原内容。')
  return row
}
export function preservePendingReport(company: string, userId: string, command: QualityPendingCommand) {
  const previous = pendingReport(company, userId)
  if (previous && JSON.stringify(previous) !== JSON.stringify(command)) throw new Error('本机已有另一笔报告待确认，原请求仍保留。请重新打开报告中心。')
  if (!previous) localStorage.setItem(pendingReportKey(company, userId), JSON.stringify(command))
}
export function clearPendingReport(company: string, userId: string, command: QualityPendingCommand) {
  const previous = pendingReport(company, userId)
  if (!previous) return
  if (JSON.stringify(previous) !== JSON.stringify(command)) throw new Error('本机报告待办已变化，未覆盖原请求。')
  localStorage.removeItem(pendingReportKey(company, userId))
}
export function archiveRejectedQualityCommand(company: string, userId: string | undefined, failure: RejectedQualityCommand) {
  if (!userId) throw new Error('原操作身份未完整读取，失败输入仍保留。')
  const key = 'farm:quality-rejected:' + encodeURIComponent(userId) + ':' + encodeURIComponent(company)
  const raw = sessionStorage.getItem(key), rows: RejectedQualityCommand[] = raw ? JSON.parse(raw) : []
  if (!Array.isArray(rows)) throw new Error('本机失败输入未完整读取，请保留原操作。')
  const previous = rows.find(row => row.command?.body?.client_command_id === failure.command.body.client_command_id)
  if (previous && JSON.stringify(previous.command) !== JSON.stringify(failure.command)) throw new Error('本机原操作内容不一致，请保留原输入。')
  if (!previous) sessionStorage.setItem(key, JSON.stringify([...rows, structuredClone(failure)]))
}
export function knownContinuationRejection(error: unknown): error is FarmRequestError | AdminRequestError {
  return (error instanceof FarmRequestError || error instanceof AdminRequestError) && (error.status === 409 && error.reasonCode === 'VERSION_CONFLICT' || error.status === 422 && error.reasonCode === 'VALIDATION_FAILED')
}
