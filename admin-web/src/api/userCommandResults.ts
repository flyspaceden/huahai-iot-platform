import { request } from './http'
import { FarmRequestError } from './farm'

export type UserCommandKind = 'role-grant' | 'access-maintenance'
export type UserCommandRequest = { request_id: string; action: string; object_type: string; object_id: string; status: string; created_by: string; version: number; base_version?: number; payload: Record<string, unknown>; expires_at?: string; applied_at?: string | null; applied_by?: string | null; payload_hash?: string; scope_hash?: string; object_hash?: string; reviews?: Array<{ decision?: string; payload_hash?: string }> }
export type UserCommandResult = { is_lookup: true; kind: UserCommandKind; target_user_id: string } & ({ result_state: 'PENDING' } | { result_state: 'SUCCEEDED'; original_request: UserCommandRequest; current_request: UserCommandRequest | null; request_id: string; request_ref: string })
const validRequest = (value: unknown, userId: string, kind: UserCommandKind): value is UserCommandRequest => {
  if (!value || typeof value !== 'object') return false
  const row = value as Record<string, unknown>
  return typeof row.request_id === 'string' && /^[A-Za-z0-9_.:-]{1,128}$/.test(row.request_id) && row.object_id === userId && row.action === (kind === 'role-grant' ? 'iam.role.assign' : 'iam.access.maintain') && row.object_type === (kind === 'role-grant' ? 'admin_user' : 'admin_user_access') && typeof row.status === 'string' && typeof row.created_by === 'string' && Boolean(row.created_by) && Number.isSafeInteger(row.version) && Number(row.version) >= 1 && Boolean(row.payload && typeof row.payload === 'object' && !Array.isArray(row.payload))
}

export async function lookupUserCommand(userId: string, kind: UserCommandKind, key: string): Promise<UserCommandResult> {
  const result = await request<UserCommandResult>(`/users/${encodeURIComponent(userId)}/command-results/${kind}`, { headers: { 'Idempotency-Key': key } })
  const baseValid = result?.is_lookup === true && result.kind === kind && result.target_user_id === userId
  if (baseValid && result.result_state === 'PENDING') return result
  if (!baseValid || result.result_state !== 'SUCCEEDED' || !validRequest(result.original_request, userId, kind) || result.request_id !== result.original_request.request_id || result.request_ref !== `/api/iot/admin/v1/change-requests/${encodeURIComponent(result.request_id)}` || result.current_request !== null && (!validRequest(result.current_request, userId, kind) || result.current_request.request_id !== result.request_id || result.current_request.created_by !== result.original_request.created_by)) throw new FarmRequestError('RESPONSE_INVALID', '原申请查询回执不完整，结果仍待核对。')
  return result
}

export function assertUserCommandReceipt(value: unknown, userId: string, kind: UserCommandKind, actorId: string, expected: Record<string, unknown>): asserts value is UserCommandRequest {
  const row = value as UserCommandRequest | null
  const arraysEqual = (left: unknown, right: unknown) => Array.isArray(left) && Array.isArray(right) && left.every(item => typeof item === 'string') && right.every(item => typeof item === 'string') && JSON.stringify([...left].sort()) === JSON.stringify([...right].sort())
  const dateEqual = (left: unknown, right: unknown) => left == null && right == null || typeof left === 'string' && typeof right === 'string' && Number.isFinite(Date.parse(left)) && Date.parse(left) === Date.parse(right)
  const payload = row?.payload
  const operationMatches = kind === 'role-grant' ? payload?.role_code === expected.role_code : payload?.operation === expected.operation && (expected.operation !== 'REVOKE_ROLE' || payload?.role_code === expected.role_code)
  const scopesMatch = expected.operation === 'REVOKE_ROLE' || arraysEqual(payload?.organization_ids, expected.organization_ids) && arraysEqual(payload?.station_ids, expected.station_ids) && dateEqual(payload?.valid_until, expected.valid_until)
  const appliedMatches = row?.status !== 'APPLIED' || typeof row.applied_by === 'string' && Boolean(row.applied_by) && typeof row.applied_at === 'string' && Number.isFinite(Date.parse(row.applied_at)) && typeof row.payload_hash === 'string' && /^[a-f0-9]{64}$/i.test(row.payload_hash) && Array.isArray(row.reviews) && row.reviews.some(review => review.decision === 'APPROVE' && review.payload_hash === row.payload_hash)
  if (!validRequest(value, userId, kind) || !['DRAFT', 'APPLIED'].includes(value.status) || value.created_by !== actorId || value.base_version !== expected.base_version || payload?.reason !== expected.reason || !operationMatches || !scopesMatch || !appliedMatches) throw new FarmRequestError('RESPONSE_INVALID', '保存回执未确认，原操作已保留，请核对原申请。')
}
