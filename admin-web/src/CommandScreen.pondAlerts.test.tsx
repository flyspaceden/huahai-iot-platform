import { act, fireEvent, render, screen } from '@testing-library/react'
import CommandScreen from './CommandScreen'
import { PermissionContext } from './PermissionContext'
import type { FunctionAccess } from './functionPermissions'

const { request } = vi.hoisted(() => ({ request: vi.fn().mockResolvedValue({}) }))
vi.mock('./api/http', () => ({ request }))
vi.mock('./PondAlertCenter', () => ({ default: ({ readPage }: { readPage: (query: URLSearchParams, signal: AbortSignal) => Promise<unknown> }) => <button onClick={() => { void readPage(new URLSearchParams({ status: 'ACTIVE' }), new AbortController().signal) }}>读取塘口预警</button> }))
vi.mock('./WaterMonitor', () => ({ useWaterMonitor: () => ({ snapshot: null, error: '', refresh: vi.fn() }) }))
vi.mock('./CommandDiseasePreview', () => ({ default: () => null }))
vi.mock('./RemoteSensing', () => ({ default: () => null, useRemoteCatalog: () => ({ items: [], jobs: [], status: 'ready' }) }))
vi.mock('./ScreenMap', () => ({ default: () => null }))
vi.mock('./ScreenCapabilities', () => ({ default: () => null }))
vi.mock('./PlatformTelemetry', () => ({ default: () => null }))
vi.mock('./PathogenKnowledge', () => ({ default: () => null }))
vi.mock('./AquaticFeedKnowledge', () => ({ default: () => null }))
vi.mock('./ScreenLunarCalendar', () => ({ default: () => null }))
const access: FunctionAccess = { surface_mode: 'SCREEN_ONLY', effective_permissions: ['surface.screen.access', 'screen:read'], organization_permissions: [{ organization_id: 'company-a', surface_mode: 'SCREEN_ONLY', effective_permissions: ['surface.screen.access', 'screen:read'], version: 1, is_company_permission_owner: false }] }
const stations = [{ station_id: 'base-a', station_name: '滨海基地', organization_id: 'company-a', source_type: 'DEVICE' }]
afterEach(() => { vi.unstubAllEnvs(); vi.clearAllMocks() })
it('真实大屏接授权只读screen REST；只看大屏账号无需后台权限或公司切换写入', async () => {
  vi.stubEnv('VITE_ADMIN_MODE', 'api')
  render(<PermissionContext.Provider value={access}><CommandScreen scope="base" title="塘口监测" stations={stations} selectedId="base-a" data={null} /></PermissionContext.Provider>)
  await act(async () => {})
  expect(screen.getByText('塘口实时预警')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '读取塘口预警' }))
  expect(request).toHaveBeenCalledWith('/screen-overview/pond-alerts?status=ACTIVE&organization_id=company-a&station_id=base-a', { signal: expect.any(AbortSignal) })
})
it('草稿预览和演示构建不启动现场报警读取', () => {
  vi.stubEnv('VITE_ADMIN_MODE', 'api')
  const view = render(<PermissionContext.Provider value={access}><CommandScreen scope="base" title="塘口监测" stations={stations} selectedId="base-a" data={null} preview /></PermissionContext.Provider>)
  expect(screen.queryByText('塘口实时预警')).not.toBeInTheDocument()
  vi.stubEnv('VITE_ADMIN_MODE', 'demo')
  view.rerender(<PermissionContext.Provider value={access}><CommandScreen scope="base" title="塘口监测" stations={stations} selectedId="base-a" data={null} /></PermissionContext.Provider>)
  expect(screen.queryByText('塘口实时预警')).not.toBeInTheDocument(); expect(request).not.toHaveBeenCalled()
})
