import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import App from './App'
import type { AdminSnapshot } from './types'
const { adminApi } = vi.hoisted(() => ({ adminApi: { mode: 'api', restoreSession: vi.fn(), refreshSession: vi.fn(), getSnapshot: vi.fn(), read: vi.fn(), readPage: vi.fn(), mutate: vi.fn(), clearLocalSession: vi.fn(), logout: vi.fn() } }))
vi.mock('./api', () => ({ adminApi }))
const data: AdminSnapshot = {
  organizations: [{ id: 'company', name: '测试公司', status: 'ACTIVE', source: 'ADMIN_MANAGED' }],
  stations: [{ id: 'site', organizationId: 'company', code: 'site', name: '测试基地', organization: '测试公司', status: 'ACTIVE', source: 'ADMIN_MANAGED', freshness: '', gatewayCount: 0, sensorCount: 0 }],
  gateways: [], sensors: [], approvals: [], advice: [], feedingPlans: [], audit: [], identityUsers: [], batches: [], inspections: [], telemetry: [], ingressMessages: [], securityAlerts: [], telemetryCorrections: [], protocolMetrics: [], protocolChanges: [], systemHealth: [], adminJobs: [], recoveryIntegrations: [],
  moduleAvailability: { gateways: true, sensors: true, approvals: false, advice: true, feeding: true, audit: true, identity: true, batches: true, inspections: true, telemetry: true, ingress: false, security: true, corrections: true, protocol: true, health: true, recovery: false },
}
beforeEach(() => {
  vi.clearAllMocks(); window.history.replaceState(null, '', '/?workspace=identity')
  adminApi.restoreSession.mockResolvedValue({ userId: 'actor', displayName: '测试管理员', roles: ['PLATFORM_SUPER_ADMIN'] }); adminApi.refreshSession.mockResolvedValue(undefined); adminApi.getSnapshot.mockResolvedValue(data); adminApi.read.mockImplementation((path: string) => Promise.resolve(path.startsWith('/users?') ? { items: [], has_more: false, next_cursor: null } : {})); adminApi.readPage.mockResolvedValue({ data: [], nextCursor: null })
})
async function createForm() {
  render(<App />); fireEvent.click(await screen.findByRole('button', { name: '新增用户' }))
  fireEvent.change(screen.getByLabelText('姓名'), { target: { value: '原申请人' } }); fireEvent.change(screen.getByLabelText('手机号'), { target: { value: '13800000000' } }); fireEvent.click(screen.getByLabelText('测试基地'))
}
async function backToCompany() {
  await act(async () => { window.history.pushState(null, '', '/?workspace=organizations'); window.dispatchEvent(new PopStateEvent('popstate')) })
}
it('真实App原生popstate不卸载提交中或未知开户，原请求恢复后才解锁', async () => {
  let reject!: (failure: unknown) => void
  adminApi.mutate.mockImplementationOnce(() => new Promise((_, fail) => { reject = fail })).mockResolvedValueOnce({ authorization_mode: 'AFTER_PHONE_VERIFICATION' })
  await createForm(); fireEvent.click(screen.getByRole('button', { name: '创建邀请' })); const reads = adminApi.getSnapshot.mock.calls.length
  await backToCompany(); expect(window.location.search).toBe('?workspace=identity'); expect(screen.getByLabelText('姓名')).toHaveValue('原申请人'); expect(screen.getByRole('button', { name: '正在办理…' })).toBeDisabled(); expect(adminApi.getSnapshot).toHaveBeenCalledTimes(reads)
  await act(async () => reject({ reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' })); await screen.findByRole('button', { name: '确认原请求结果' })
  await backToCompany(); expect(window.location.search).toBe('?workspace=identity'); expect(screen.getByLabelText('姓名')).toHaveValue('原申请人'); expect(adminApi.mutate).toHaveBeenCalledOnce()
  fireEvent.click(screen.getByRole('button', { name: '确认原请求结果' })); await screen.findByText(/邀请已创建/); expect(adminApi.mutate.mock.calls[0]).toEqual(adminApi.mutate.mock.calls[1])
})
it('真实App原生popstate保留未提交开户草稿，明确收起放弃后允许离开', async () => {
  vi.spyOn(window, 'confirm').mockReturnValue(true)
  await createForm(); await backToCompany(); expect(window.location.search).toBe('?workspace=identity'); expect(screen.getByLabelText('姓名')).toHaveValue('原申请人')
  fireEvent.click(screen.getByRole('button', { name: '收起新增用户' })); await waitFor(() => expect(screen.queryByLabelText('姓名')).not.toBeInTheDocument())
  await backToCompany(); expect(window.location.search).toBe('?workspace=organizations'); expect(adminApi.mutate).not.toHaveBeenCalled(); vi.restoreAllMocks()
})
