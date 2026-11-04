import { useContext } from 'react'
import { act, fireEvent, render, screen } from '@testing-library/react'
import CommandScreen from './CommandScreen'
import { PermissionContext } from './PermissionContext'
import { operationAllowed, type FunctionAccess } from './functionPermissions'

const { water } = vi.hoisted(() => ({ water: vi.fn(() => ({ snapshot: null, error: '', refresh: vi.fn() })) }))
vi.mock('./WaterMonitor', () => ({ useWaterMonitor: water }))
vi.mock('./CommandDiseasePreview', () => ({ default: () => null }))
vi.mock('./RemoteSensing', () => ({ default: () => null, useRemoteCatalog: () => ({ items: [], jobs: [], status: 'ready' }) }))
vi.mock('./ScreenMap', () => ({ default: () => null }))
vi.mock('./ScreenCapabilities', () => ({ default: () => {
  const access = useContext(PermissionContext)
  return <p>{operationAllowed(access, '/water-monitor/station/configure', 'POST', false) ? '可配置当前公司' : '当前公司只读'}</p>
} }))
vi.mock('./PlatformTelemetry', async () => ({ ...await vi.importActual('./PlatformTelemetry'), default: () => null }))
vi.mock('./PathogenKnowledge', () => ({ default: () => null }))
vi.mock('./AquaticFeedKnowledge', () => ({ default: () => null }))
vi.mock('./ScreenLunarCalendar', () => ({ default: () => null }))

it('大屏显式草稿仍按基地公司投影权限，且不读基地联调数据', async () => {
  const access: FunctionAccess = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'station:update'], route_permissions: [{ path: '/api/iot/admin/v1/water-monitor/{station_id}/configure', method: 'POST', permission_code: 'station:update', surface: 'BACKEND' }], organization_permissions: [
    { organization_id: 'a', surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'station:update'], grants: [], version: 1, is_company_permission_owner: false },
    { organization_id: 'b', surface_mode: 'SCREEN_ONLY', effective_permissions: ['surface.screen.access', 'screen:read'], grants: [], version: 1, is_company_permission_owner: false },
  ] }
  const stations = [{ station_id: 'a-station', station_name: 'A基地', organization_id: 'a', source_type: 'DEVICE' }, { station_id: 'b-station', station_name: 'B基地', organization_id: 'b', source_type: 'DEVICE' }]
  const view = render(<PermissionContext.Provider value={access}><CommandScreen scope="company" title="大屏" stations={stations} selectedId="a-station" data={null} preview /></PermissionContext.Provider>)
  await act(async () => {})
  fireEvent.click(screen.getByRole('button',{name:'基地感知能力'}))
  expect(screen.getByText('可配置当前公司')).toBeVisible()
  expect(water).toHaveBeenLastCalledWith('a-station', false, 'screen')
  view.rerender(<PermissionContext.Provider value={access}><CommandScreen scope="company" title="大屏" stations={stations} selectedId="b-station" data={null} preview /></PermissionContext.Provider>)
  fireEvent.click(screen.getByRole('button',{name:'基地感知能力'}))
  expect(screen.getByText('当前公司只读')).toBeVisible()
  expect(water).toHaveBeenLastCalledWith('b-station', false, 'screen')
  view.rerender(<PermissionContext.Provider value={access}><CommandScreen scope="company" title="大屏" stations={[{ ...stations[0], organization_id: undefined }]} selectedId="a-station" data={null} preview /></PermissionContext.Provider>)
  fireEvent.click(screen.getByRole('button',{name:'基地感知能力'}))
  expect(screen.getByText('当前公司只读')).toBeVisible()
})
