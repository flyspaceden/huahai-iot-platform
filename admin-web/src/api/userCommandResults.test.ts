import { beforeEach, expect, it, vi } from 'vitest'
import { lookupUserCommand } from './userCommandResults'
const { request } = vi.hoisted(() => ({ request: vi.fn() }))
vi.mock('./http', () => ({ request }))
const original = { request_id: 'original-1', action: 'iam.role.assign', object_type: 'admin_user', object_id: 'user-a', status: 'DRAFT', created_by: 'original-actor', version: 1, payload: { role_code: 'VIEWER', reason: '原原因' } }
const result = { is_lookup: true, result_state: 'SUCCEEDED', kind: 'role-grant', target_user_id: 'user-a', original_request: original, current_request: { ...original, status: 'APPLIED', version: 4 }, request_id: original.request_id, request_ref: '/api/iot/admin/v1/change-requests/' + original.request_id }
beforeEach(() => { request.mockReset() })
it('仅GET同原key核对，原创建回执和当前申请状态分开保留，不传新草稿', async () => {
  request.mockResolvedValue(result); const loaded = await lookupUserCommand('user-a', 'role-grant', 'original-key')
  expect(request).toHaveBeenCalledWith('/users/user-a/command-results/role-grant', { headers: { 'Idempotency-Key': 'original-key' } }); expect(loaded).toEqual(result)
  if (loaded.result_state === 'SUCCEEDED') { expect(loaded.original_request.status).toBe('DRAFT'); expect(loaded.current_request?.status).toBe('APPLIED') }
})
it('PENDING只表示仍待核对，允许无原DTO；不伪造任何成功结果', async () => {
  request.mockResolvedValue({ is_lookup: true, result_state: 'PENDING', kind: 'access-maintenance', target_user_id: 'user-a' }); expect((await lookupUserCommand('user-a', 'access-maintenance', 'key')).result_state).toBe('PENDING'); expect(request).toHaveBeenCalledOnce()
})
it.each([{ target_user_id: 'another-user' }, { kind: 'access-maintenance' }, { is_lookup: false }, { result_state: 'NOT_FOUND' }, { request_ref: 'https://example.com/foreign' }, { original_request: { ...original, object_id: 'another-user' } }, { current_request: { ...original, request_id: 'foreign' } }])('拒绝错误身份/原操作类别/引用或回执 %j', async patch => {
  request.mockResolvedValue({ ...result, ...patch }); await expect(lookupUserCommand('user-a', 'role-grant', 'key')).rejects.toMatchObject({ reasonCode: 'RESPONSE_INVALID' })
})
it.each([401, 403, 404])('HTTP%s原样向调用者报告，不把404当未提交或自动发POST', async status => {
  request.mockRejectedValue({ status, reasonCode: status === 404 ? 'RESOURCE_NOT_FOUND' : 'ROLE_FORBIDDEN' }); await expect(lookupUserCommand('user-a', 'role-grant', 'key')).rejects.toMatchObject({ status }); expect(request).toHaveBeenCalledOnce()
})
