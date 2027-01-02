import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import CommandScreen from './CommandScreen'
import { PermissionContext } from './PermissionContext'
import type { FunctionAccess } from './functionPermissions'
import { pondCritical, pondIds, pondSnapshot } from './screenPond.fixtures'
import { catalogWith, fieldIds, fieldSnapshotFixture } from './screenField.fixtures'
const api = vi.hoisted(() => ({ mode: 'api', request: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { get mode() { return api.mode } } }))
vi.mock('./api/http', () => ({ request: api.request }))
vi.mock('./WaterMonitor', () => ({ useWaterMonitor: () => ({ snapshot: null, error: '', refresh: vi.fn() }) }))
vi.mock('./CommandDiseasePreview', () => ({ default: () => null }))
const remote = vi.hoisted(() => ({ calls: [] as unknown[][] }))
vi.mock('./RemoteSensing', async () => ({ ...await vi.importActual('./RemoteSensing'), default: ({ field }: { field?: boolean }) => <p>{field ? '地块识别' : '塘面识别'}</p>, useRemoteCatalog: (...args: unknown[]) => { remote.calls.push(args); return { items: [], jobs: [], status: 'ready' } } }))
vi.mock('./ScreenMap', () => ({ default: ({ onOpenRemote }: { onOpenRemote: () => void }) => <button onClick={onOpenRemote}>查看遥感</button> }))
vi.mock('./PlatformTelemetry', async () => ({ ...await vi.importActual('./PlatformTelemetry'), default: () => null }))
vi.mock('./PathogenKnowledge', () => ({ default: () => null }))
vi.mock('./AquaticFeedKnowledge', () => ({ default: () => null }))
vi.mock('./ScreenLunarCalendar', () => ({ default: () => null }))
const access: FunctionAccess = { surface_mode: 'SCREEN_ONLY', effective_permissions: ['surface.screen.access', 'screen:read'], organization_permissions: [{ organization_id: pondIds.organization, surface_mode: 'SCREEN_ONLY', effective_permissions: ['surface.screen.access', 'screen:read'], grants: [], version: 1, is_company_permission_owner: false }] }
const stations = [{ station_id: pondIds.base, station_name: '滨海基地', organization_id: pondIds.organization, source_type: 'DEVICE', screen_status: 'ACTIVE', published_revision_id: pondIds.revision }]
let types: ('POND' | 'FIELD')[]
beforeEach(() => {
  window.localStorage.clear(); vi.stubEnv('VITE_ADMIN_MODE', 'api'); types = ['FIELD']; remote.calls.length = 0
  api.request.mockReset()
  api.request.mockImplementation((path: string) => path.endsWith('/ponds') ? Promise.resolve(catalogWith(types))
    : path.includes('pond-critical-alerts') ? Promise.resolve(pondCritical(''))
      : Promise.resolve(path.includes('/ponds/d0') ? fieldSnapshotFixture(path.split('/')[4]) : pondSnapshot(pondIds.a)))
})
afterEach(() => { vi.useRealTimers(); vi.unstubAllEnvs() })
const renderScreen = () => render(<PermissionContext.Provider value={access}><CommandScreen account={{ farmEnabled: true, displayName: '看屏人', roles: ['VIEWER'] }} scope="base" title="基地大屏" stations={stations} selectedId={pondIds.base} data={null}/></PermissionContext.Provider>)
const openRemote = () => fireEvent.click(screen.getByRole('button', { name: '查看遥感' }))

it('选中地块时也去取本基地的遥感，弹窗写地块识别', async () => {
  renderScreen()
  await screen.findByRole('option', { name: '荔枝一区' })
  fireEvent.change(screen.getByRole('combobox', { name: /地块/ }), { target: { value: fieldIds.a } })
  await waitFor(() => expect(remote.calls.at(-1)).toEqual([true, expect.any(String), `/screens/${pondIds.base}/remote-sensing`]))
  openRemote()
  expect(screen.getByText('地块识别')).toBeVisible()
})

it('只有鱼塘的基地仍写塘面识别', async () => {
  types = ['POND']
  renderScreen()
  await waitFor(() => expect(remote.calls.at(-1)?.[0]).toBe(true))
  openRemote()
  expect(screen.getByText('塘面识别')).toBeVisible()
})

it('目录刷新失败时，打开着的地块弹窗不跳回塘面识别', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  renderScreen()
  await screen.findByRole('option', { name: '荔枝一区' })
  openRemote()
  expect(screen.getByText('地块识别')).toBeVisible()
  api.request.mockImplementation(() => Promise.reject(new Error('ADMIN_NETWORK_UNAVAILABLE')))
  await act(async () => { await vi.advanceTimersByTimeAsync(31000) })
  await waitFor(() => expect(screen.queryByRole('option', { name: '荔枝一区' })).not.toBeInTheDocument())
  expect(screen.getByText('地块识别')).toBeVisible()
})

it('有地块的基地还没选时，紧急预警说的是本基地；选中塘口后只说其他塘', async () => {
  types = ['POND', 'FIELD']
  renderScreen()
  expect(await screen.findByRole('region', { name: '本基地紧急摘要' })).toBeVisible()
  const select = screen.getByRole('combobox', { name: /塘口或地块/ })
  fireEvent.change(select, { target: { value: pondIds.a } })
  expect(await screen.findByRole('region', { name: '其他授权塘紧急摘要' })).toBeVisible()
})
