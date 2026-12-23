import { AdminRequestError } from '../api/http'
import { FarmClient, FarmRequestError } from '../api/farm'
import { plainError, submit } from './api'

afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers() })

it('后台（IAM 会话）网络断开时同一操作编号重试，成功后只算一次', async () => {
  vi.useFakeTimers()
  const client = new FarmClient()
  const request = vi.spyOn(client, 'request')
    .mockRejectedValueOnce(new AdminRequestError('ADMIN_NETWORK_UNAVAILABLE'))
    .mockRejectedValueOnce(new AdminRequestError('ADMIN_HTTP_503', undefined, undefined, 503))
    .mockResolvedValueOnce({ ok: true })
  const done = submit(client, '/organizations/o/production/events', { event_type: 'FEED' })
  await vi.runAllTimersAsync()
  await expect(done).resolves.toEqual({ ok: true })
  expect(request).toHaveBeenCalledTimes(3)
  const ids = request.mock.calls.map(call => (call[2] as { client_command_id: string }).client_command_id)
  expect(new Set(ids).size).toBe(1)
})

it('后台 409 等业务错误不重试，直接抛出', async () => {
  const client = new FarmClient()
  const request = vi.spyOn(client, 'request').mockRejectedValue(new AdminRequestError('ALREADY_CLAIMED', 'tr-9', '已由李工处理', 409))
  await expect(submit(client, '/x', {})).rejects.toBeInstanceOf(AdminRequestError)
  expect(request).toHaveBeenCalledTimes(1)
})

it('plainError：后台错误与本地错误给出同样的中文提示，并去掉 trace_id', () => {
  expect(plainError(new AdminRequestError('ALREADY_CLAIMED', 'trace-1', '已由李工处理', 409))).toBe('已由李工处理')
  expect(plainError(new AdminRequestError('VERSION_CONFLICT', 'trace-2', 'x', 409))).toBe('这条记录刚被别人改过，已为你刷新，请再看一眼。')
  expect(plainError(new FarmRequestError('VERSION_CONFLICT', 'x', 409))).toBe('这条记录刚被别人改过，已为你刷新，请再看一眼。')
  expect(plainError(new AdminRequestError('ADMIN_NETWORK_UNAVAILABLE'))).toBe('网络不稳定，没有保存成功。填写的内容还在，请稍后再点保存。')
  expect(plainError(new AdminRequestError('ADMIN_NETWORK_UNAVAILABLE'), '记录没有读取成功。')).toBe('网络不稳定，记录没有读取成功。')
  expect(plainError(new AdminRequestError('SCOPE_FORBIDDEN', undefined, undefined, 403))).toBe('你没有这项操作的权限，请联系公司负责人开通。')
  expect(plainError(new AdminRequestError('ADMIN_HTTP_401', undefined, undefined, 401))).toBe('登录已过期，请重新登录。')
  expect(plainError(new AdminRequestError('SOMETHING'), '没保存')).toBe('没保存')
  expect(plainError(new FarmRequestError('X', 'local message'))).toBe('local message')
  expect(plainError(new Error('boom'), '没保存')).toBe('没保存')
})
