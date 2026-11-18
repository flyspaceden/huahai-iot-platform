import { FarmRequestError, type FarmClient } from './api/farm'
import { missingQualityReceipt } from './qualityCommandRecovery'
import { collectionWall } from './FarmCollectionEquipment'

type Row = Record<string, unknown>
export type PhotoCorrectionScope = { company: string; actorId: string; local: boolean; photoId: string }
export type PhotoCorrectionDraft = { state: 'UNKNOWN' | 'REJECTED'; body: Row; values: Record<string, string> }
const id = /^[A-Za-z0-9_-]{1,128}$/
const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i
const fields = new Set(['client_command_id', 'expected_version', 'expected_assignment_version', 'reason', 'category_code', 'note', 'capture_at', 'time_source', 'unit_id', 'cycle_id'])
const object = (value: unknown): value is Row => !!value && typeof value === 'object' && !Array.isArray(value)
const positive = (value: unknown) => typeof value === 'number' && Number.isSafeInteger(value) && value > 0
const invalid = () => new Error('本机照片更正草稿不完整，请保留原页面并恢复本机存储后重试。')

export function photoCorrectionScope(path: string, actorId: string | undefined, local: boolean): PhotoCorrectionScope | null {
  const match = path.match(/^\/organizations\/([A-Za-z0-9_-]{1,128})\/photos\/([A-Za-z0-9_-]{1,128})\/corrections$/)
  return match && actorId && id.test(actorId) ? { company: match[1], photoId: match[2], actorId, local } : null
}
function key(scope: PhotoCorrectionScope) {
  if (![scope.company, scope.actorId, scope.photoId].every(value => id.test(value)) || typeof scope.local !== 'boolean') throw invalid()
  return 'farm:photo-correction:' + JSON.stringify([scope.local, scope.actorId, scope.company, scope.photoId])
}
function check(draft: unknown): asserts draft is PhotoCorrectionDraft {
  if (!object(draft) || (draft.state !== 'UNKNOWN' && draft.state !== 'REJECTED') || !object(draft.body) || !object(draft.values) ||
      typeof draft.body.client_command_id !== 'string' || !uuid.test(draft.body.client_command_id) || !positive(draft.body.expected_version) ||
      typeof draft.body.reason !== 'string' || !draft.body.reason.trim() || Object.keys(draft.body).some(field => !fields.has(field)) ||
      ('expected_assignment_version' in draft.body && !positive(draft.body.expected_assignment_version)) ||
      Object.entries(draft.body).some(([field, value]) => !['expected_version', 'expected_assignment_version'].includes(field) && !(typeof value === 'string' || value === null && ['note', 'capture_at', 'cycle_id'].includes(field))) ||
      Object.values(draft.values).some(value => typeof value !== 'string')) throw invalid()
}
export function readPhotoCorrection(scope: PhotoCorrectionScope): PhotoCorrectionDraft | null {
  const raw = sessionStorage.getItem(key(scope)); if (raw === null) return null
  let stored: unknown
  try { stored = JSON.parse(raw) } catch { throw invalid() }
  if (!object(stored) || !object(stored.scope)) throw invalid()
  const source = stored.scope
  if (['company', 'actorId', 'local', 'photoId'].some(field => source[field] !== scope[field as keyof PhotoCorrectionScope])) throw invalid()
  check(stored.draft); return stored.draft
}
function write(scope: PhotoCorrectionScope, draft: PhotoCorrectionDraft) {
  check(draft)
  const encoded = JSON.stringify({ scope, draft }), target = key(scope)
  try { sessionStorage.setItem(target, encoded); if (sessionStorage.getItem(target) !== encoded) throw invalid() }
  catch { throw new Error('本机未能保留照片更正草稿，未发送新操作；请保留此页面后重试。') }
}
export function rememberPhotoCorrection(scope: PhotoCorrectionScope, body: Row, values: Record<string, string>, replaceRejected?: string) {
  const previous = readPhotoCorrection(scope)
  if (previous && !(previous.state === 'UNKNOWN' && JSON.stringify(previous.body) === JSON.stringify(body)) &&
      !(previous.state === 'REJECTED' && previous.body.client_command_id === replaceRejected && body.client_command_id !== replaceRejected)) {
    throw new Error('还有原照片更正待核对，请先恢复或明确放弃原草稿。')
  }
  const draft: PhotoCorrectionDraft = { state: 'UNKNOWN', body, values }
  write(scope, draft); return draft
}
export function rejectPhotoCorrection(scope: PhotoCorrectionScope, commandId: unknown) {
  const draft = readPhotoCorrection(scope)
  if (!draft || draft.body.client_command_id !== commandId) throw invalid()
  const rejected = { ...draft, state: 'REJECTED' as const }; write(scope, rejected); return rejected
}
export function clearPhotoCorrection(scope: PhotoCorrectionScope, commandId: unknown) {
  const draft = readPhotoCorrection(scope)
  if (draft && draft.body.client_command_id !== commandId) throw new Error('本机原照片更正已变化，未清除其它草稿。')
  sessionStorage.removeItem(key(scope))
  if (sessionStorage.getItem(key(scope)) !== null) throw new Error('服务器结果已确认，本机照片更正记录尚未清理，请继续核对原操作。')
}
export function hasPhotoCorrection(scope: PhotoCorrectionScope | null) {
  if (!scope) return false
  try { return readPhotoCorrection(scope) !== null } catch { return true }
}
export function restorePhotoCorrectionValues(current: Record<string, string>, draft: PhotoCorrectionDraft, timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone) {
  const next: Record<string, string> = { ...current, reason: draft.values.reason ?? String(draft.body.reason) }
  for (const field of ['category_code', 'note', 'unit_id', 'cycle_id']) if (Object.hasOwn(draft.body, field)) next[field] = draft.values[field] ?? String(draft.body[field] ?? '')
  if (Object.hasOwn(draft.body, 'unit_id') && !Object.hasOwn(draft.body, 'cycle_id')) next.cycle_id = ''
  if (Object.hasOwn(draft.body, 'capture_at')) { next.capture_at = draft.body.capture_at === null ? '' : collectionWall(String(draft.body.capture_at), timeZone); next._photo_time_unknown = draft.body.capture_at === null ? 'true' : '' }
  return next
}
export function validatePhotoCorrectionReceipt(scope: PhotoCorrectionScope, body: Row, result: Row) {
  if (!object(result) || result.photo_id !== scope.photoId || typeof result.record_id !== 'string' || !result.record_id || result.revision !== Number(body.expected_version) + 1 || typeof result.revision_id !== 'string' || !result.revision_id) {
    throw new FarmRequestError('RESPONSE_INVALID', '照片更正回执未确认，请继续核对原操作。')
  }
}
export async function resumePhotoCorrection(client: FarmClient, scope: PhotoCorrectionScope, body: Row, onPost?: () => void) {
  const context = client.contextVersion(), base = client.organizationPath(scope.company, '')
  const active = () => { if (client.contextVersion() !== context) throw new FarmRequestError('RESPONSE_INVALID', '身份或公司已变化，原照片更正仍保留。') }
  let receipt: Row | undefined
  try { receipt = await client.request<Row>(base + '/sync/receipts/' + encodeURIComponent(String(body.client_command_id)), 'GET', undefined, undefined, scope.actorId); active(); validatePhotoCorrectionReceipt(scope, body, receipt) }
  catch (failure) { active(); if (!missingQualityReceipt(failure)) throw failure }
  const bootstrap = await client.request<{ organization: Row; member: Row }>(base + '/bootstrap'); active()
  if (bootstrap.organization.organization_id !== scope.company || bootstrap.member.user_id !== scope.actorId) throw new FarmRequestError('SCOPE_FORBIDDEN', '请恢复原账号和公司后核对照片更正。', 403)
  if (receipt) return receipt
  const permissions = bootstrap.member.permissions
  if (!Array.isArray(permissions) || !permissions.includes('photos.correct') || ('unit_id' in body && !permissions.includes('photos.rearchive'))) throw new FarmRequestError('SCOPE_FORBIDDEN', '原照片更正权限尚未恢复，原请求已保留。', 403)
  const photo = await client.request<Row>(base + '/photos/' + scope.photoId); active()
  if (photo.photo_id !== scope.photoId || !Array.isArray(photo.allowed_actions) || !photo.allowed_actions.includes('CORRECT')) throw new FarmRequestError('SCOPE_FORBIDDEN', '当前照片不可更正，原请求已保留。', 403)
  onPost?.()
  const result = await client.request<Row>(base + '/photos/' + scope.photoId + '/corrections', 'POST', body, undefined, scope.actorId); active()
  validatePhotoCorrectionReceipt(scope, body, result); return result
}
