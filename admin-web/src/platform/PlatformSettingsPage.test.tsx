// 平台开关主流程：平台超管看到“详细用药”当前状态 → 切换要填原因 → 提交带版本号、原因与幂等键 → 版本冲突后重读；菜单只给平台超管。
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import AdminSidebar, { adminPageAllowed } from '../AdminSidebar'
import { adminApi } from '../api'
import type { FunctionAccess } from '../functionPermissions'
import PlatformSettingsPage, { CONFLICT_MESSAGE } from './PlatformSettingsPage'
import { adminPlatformSettingsTransport, setPlatformSettingsTransport, type PlatformSettings } from './platformSettings.api'

const snapshot = (enabled: boolean, version: number, events: PlatformSettings['events'] = []): PlatformSettings => ({
  items: [{ key: 'pathogen_drug_detail', enabled, version, updated_at: version > 1 ? '2026-11-28T02:00:00Z' : null, updated_by_name: version > 1 ? '王平台' : null }],
  events,
})

function mockAdmin(reads: PlatformSettings[]) {
  setPlatformSettingsTransport(adminPlatformSettingsTransport)
  let call = 0
  const read = vi.spyOn(adminApi, 'read').mockImplementation(async (path: string) => {
    if (path !== '/platform-settings') throw new Error('unexpected ' + path)
    return structuredClone(reads[Math.min(call++, reads.length - 1)]) as never
  })
  return { read }
}

afterEach(() => { vi.restoreAllMocks(); setPlatformSettingsTransport(null) })

it('平台超管看到页面与当前状态、修改记录', async () => {
  mockAdmin([snapshot(false, 2, [{ enabled_from: true, enabled_to: false, version: 2, reason: '类目未开通', actor_name: '王平台', created_at: '2026-11-28T02:00:00Z' }])])
  render(<PlatformSettingsPage />)
  expect(await screen.findByRole('heading', { name: '平台开关' })).toBeVisible()
  const row = screen.getByRole('group', { name: '详细用药（用法用量、疗程、不能用于、注意事项）' })
  expect(within(row).getByText('当前：已关闭')).toBeVisible()
  expect(within(row).getByRole('button', { name: '打开详细用药' })).toBeEnabled()
  const table = screen.getByRole('table')
  expect(table).toHaveTextContent('王平台')
  expect(table).toHaveTextContent('从开到关')
  expect(table).toHaveTextContent('类目未开通')
})

it('打开时提示服务类目；不填原因不能提交；提交带 expected_version、原因与幂等键', async () => {
  mockAdmin([snapshot(false, 1)])
  const mutate = vi.spyOn(adminApi, 'mutate').mockResolvedValue(snapshot(true, 2, [{ enabled_from: false, enabled_to: true, version: 2, reason: '类目已开通', actor_name: '王平台', created_at: '2026-11-28T03:00:00Z' }]) as never)
  render(<PlatformSettingsPage />)
  fireEvent.click(await screen.findByRole('button', { name: '打开详细用药' }))
  const dialog = screen.getByRole('alertdialog')
  expect(dialog).toHaveTextContent('打开前请确认微信小程序服务类目已包含相关类目（兽药、农药用药内容）；所有用药内容仍为参考建议')
  const confirm = within(dialog).getByRole('button', { name: '确认打开' })
  expect(confirm).toBeDisabled()
  fireEvent.change(within(dialog).getByLabelText(/修改原因/), { target: { value: '   ' } })
  expect(confirm).toBeDisabled()
  fireEvent.click(confirm)
  expect(mutate).not.toHaveBeenCalled()
  fireEvent.change(within(dialog).getByLabelText(/修改原因/), { target: { value: ' 类目已开通 ' } })
  fireEvent.click(confirm)
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1))
  expect(mutate).toHaveBeenCalledWith('/platform-settings/pathogen-drug-detail', 'PUT', { enabled: true, expected_version: 1, reason: '类目已开通' }, { idempotencyKey: expect.stringMatching(/\S{8,}/) })
  expect(await screen.findByRole('status')).toHaveTextContent('已打开详细用药')
  expect(screen.getByRole('status')).toHaveAttribute('data-tone', 'ok')
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  expect(screen.getByText('当前：已打开')).toBeVisible()
  expect(screen.getByRole('table')).toHaveTextContent('类目已开通')
})

it('关闭时不显示服务类目提示', async () => {
  mockAdmin([snapshot(true, 3)])
  render(<PlatformSettingsPage />)
  fireEvent.click(await screen.findByRole('button', { name: '关闭详细用药' }))
  expect(screen.getByRole('alertdialog')).not.toHaveTextContent('服务类目')
})

it('版本冲突：提示“设置已被别人改过，已刷新”并重新读取', async () => {
  const { read } = mockAdmin([snapshot(false, 1), snapshot(true, 2)])
  vi.spyOn(adminApi, 'mutate').mockRejectedValue(Object.assign(new Error('VERSION_CONFLICT'), { reasonCode: 'VERSION_CONFLICT', status: 409 }))
  render(<PlatformSettingsPage />)
  fireEvent.click(await screen.findByRole('button', { name: '打开详细用药' }))
  fireEvent.change(screen.getByLabelText(/修改原因/), { target: { value: '类目已开通' } })
  fireEvent.click(screen.getByRole('button', { name: '确认打开' }))
  expect(await screen.findByRole('status')).toHaveTextContent(CONFLICT_MESSAGE)
  expect(screen.getByRole('status')).toHaveAttribute('data-tone', 'warn')
  await waitFor(() => expect(read).toHaveBeenCalledTimes(2))
  expect(await screen.findByText('当前：已打开')).toBeVisible()
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
})

it('菜单：只有平台超管在“系统”下看到“平台开关”', () => {
  const owner: FunctionAccess = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'audit:read'], is_company_permission_owner: true, route_permissions: [{ path: '/api/iot/admin/v1/system/health', method: 'GET', permission_code: 'system:read', surface: 'BACKEND' }] }
  expect(adminPageAllowed('platform-settings', owner)).toBe(false)
  expect(adminPageAllowed('platform-settings', undefined)).toBe(false)
  expect(adminPageAllowed('platform-settings', owner, true)).toBe(true)
  const { unmount } = render(<AdminSidebar page="health" companyAccess={owner} />)
  expect(screen.queryByRole('link', { name: '平台开关' })).not.toBeInTheDocument()
  unmount()
  render(<AdminSidebar page="health" platformAdmin />)
  expect(screen.getByRole('link', { name: '平台开关' })).toHaveAttribute('href', '/?workspace=platform-settings')
})
