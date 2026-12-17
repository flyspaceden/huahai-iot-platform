import { FarmRequestError } from './api/farm'
import { uncertainResult } from './useCommand'

it('结果不明的判断：网络断开、5xx、响应读不出、请求被中止', () => {
  expect(uncertainResult(new FarmRequestError('NETWORK_UNAVAILABLE', 'x'))).toBe(true)
  expect(uncertainResult(new FarmRequestError('ADMIN_HTTP_503', 'x', 503))).toBe(true)
  expect(uncertainResult(new FarmRequestError('ADMIN_RESPONSE_INVALID', 'x', 200))).toBe(true)
  expect(uncertainResult(Object.assign(new Error('aborted'), { name: 'AbortError' }))).toBe(true)
  expect(uncertainResult(new FarmRequestError('VERSION_CONFLICT', 'x', 409))).toBe(false)
})
