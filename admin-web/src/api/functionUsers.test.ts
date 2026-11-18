import { beforeEach, expect, it, vi } from 'vitest'
import { companyUsersPage } from './functionUsers'
const { request } = vi.hoisted(() => ({ request: vi.fn() }))
vi.mock('./http', () => ({ request }))
beforeEach(() => { request.mockReset() })
it('当前页请求显式稳定排序、过滤与游标，不遍历后续页', async () => {
  request.mockResolvedValue({ items: [{ user_id: 'u', display_name: '甲' }], next_cursor: 'next', has_more: true })
  const controller = new AbortController(), result = await companyUsersPage('company', { q: ' 张 ', status: 'ACTIVE', roleCode: 'VIEWER', sort: '-created_at', cursor: 'old' }, controller.signal)
  expect(request).toHaveBeenCalledOnce(); expect(request).toHaveBeenCalledWith('/organizations/company/function-users?limit=20&sort=-created_at&q=%E5%BC%A0&status=ACTIVE&role_code=VIEWER&cursor=old', { signal: controller.signal }); expect(result.next_cursor).toBe('next')
})
it('默认姓名稳定排序，结束页清除无效下一游标', async () => {
  request.mockResolvedValue({ items: [], has_more: false, next_cursor: 'unused' })
  expect(await companyUsersPage('company', {})).toEqual({ items: [], has_more: false, next_cursor: null }); expect(request.mock.calls[0][0]).toContain('sort=name')
})
it.each([{}, { items: [] }, { items: [], has_more: true, next_cursor: '' }, { items: [], has_more: true, next_cursor: 'old' }, { items: [{ user_id: 'u' }], has_more: false }, { items: [{ user_id: 'u', display_name: '甲' }, { user_id: 'u', display_name: '重复' }], has_more: false }])('不完整或重复游标分页不冒充空列表 %j', async value => {
  request.mockResolvedValue(value); await expect(companyUsersPage('company', { cursor: 'old' })).rejects.toThrow('人员分页资料不完整')
})
