import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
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
vi.mock('./RemoteSensing', async () => ({ ...await vi.importActual('./RemoteSensing'), default: () => null, useRemoteCatalog: () => ({ items: [], jobs: [], status: 'ready' }) }))
vi.mock('./ScreenMap', () => ({ default: () => null }))
vi.mock('./PlatformTelemetry', async () => ({ ...await vi.importActual('./PlatformTelemetry'), default: () => null }))
vi.mock('./PathogenKnowledge', () => ({ default: () => null }))
vi.mock('./AquaticFeedKnowledge', () => ({ default: () => null }))
vi.mock('./ScreenLunarCalendar', () => ({ default: () => null }))
const access: FunctionAccess = { surface_mode: 'SCREEN_ONLY', effective_permissions: ['surface.screen.access', 'screen:read'], organization_permissions: [{ organization_id: pondIds.organization, surface_mode: 'SCREEN_ONLY', effective_permissions: ['surface.screen.access', 'screen:read'], grants: [], version: 1, is_company_permission_owner: false }] }
const stations = [{ station_id: pondIds.base, station_name: '滨海基地', organization_id: pondIds.organization, source_type: 'DEVICE', screen_status: 'ACTIVE', published_revision_id: pondIds.revision }]
const fieldC = 'd0000000-0000-4000-8000-000000000003'

/** 目录：两块地有相机的标 has_cameras；第三块没有相机。 */
function catalog(cameras: string[]) {
  const value = catalogWith(['POND', 'FIELD'])
  const items = [...value.items, { unit_id: fieldC, code: 'F3', name: '荔枝三区', unit_type: 'FIELD' as const }]
    .map(item => item.unit_type === 'FIELD' ? { ...item, has_cameras: cameras.includes(item.unit_id) } : item)
  return { ...value, items, total: items.length }
}
let cameras: string[]
beforeEach(() => {
  api.mode = 'api'; window.localStorage.clear(); vi.stubEnv('VITE_ADMIN_MODE', 'api'); cameras = [fieldIds.a]
  api.request.mockReset()
  api.request.mockImplementation((path: string) => path.endsWith('/ponds') ? Promise.resolve(catalog(cameras))
    : path.includes('pond-critical-alerts') ? Promise.resolve(pondCritical(''))
      : path.includes('/cameras') ? Promise.resolve({ views: [] })
        : Promise.resolve(path.includes('/ponds/d0') ? fieldSnapshotFixture(path.split('/')[4]) : pondSnapshot(pondIds.a)))
})
afterEach(() => { vi.unstubAllEnvs() })
const renderScreen = () => render(<PermissionContext.Provider value={access}><CommandScreen account={{ farmEnabled: true, displayName: '看屏人', roles: ['VIEWER'] }} scope="company" title="公司大屏" stations={stations} selectedId={pondIds.base} data={null} /></PermissionContext.Provider>)
const dock = () => screen.getByRole('navigation', { name: '大屏模块' })

it('dock shows 摄像头 only when a field has cameras', async () => {
  const view = renderScreen()
  await screen.findByRole('option', { name: '荔枝一区' })
  expect(within(dock()).getByRole('button', { name: '摄像头' })).toBeVisible()
  view.unmount()
  cameras = []
  renderScreen()
  await screen.findByRole('option', { name: '荔枝一区' })
  expect(within(dock()).queryByRole('button', { name: '摄像头' })).toBeNull()
})

it('screen dock puts cameras second', async () => {
  const names = () => within(dock()).getAllByRole('button').map(button => button.textContent?.replace(/^[^\u4e00-\u9fa5]+/, ''))
  const view = renderScreen()
  await screen.findByRole('option', { name: '荔枝一区' })
  expect(names().slice(0, 3)).toEqual(['基地感知能力', '摄像头', '农事知识库'])
  const withCameras = names()
  view.unmount()
  cameras = []
  renderScreen()
  await screen.findByRole('option', { name: '荔枝一区' })
  expect(names()).not.toContain('摄像头')
  expect(names()).toEqual(withCameras.filter(name => name !== '摄像头'))
})

it('opens dialog with camera panel, defaults to selected field', async () => {
  cameras = [fieldIds.a, fieldIds.b]
  renderScreen()
  await screen.findByRole('option', { name: '荔枝二区' })
  fireEvent.change(screen.getByRole('combobox', { name: /地块/ }), { target: { value: fieldIds.b } })
  fireEvent.click(within(dock()).getByRole('button', { name: '摄像头' }))
  const dialog = await screen.findByRole('dialog', { name: '摄像头' })
  expect(within(dialog).getByText('当前地块：荔枝二区')).toBeVisible()
  await waitFor(() => expect(api.request).toHaveBeenCalledWith(`/screens/${pondIds.base}/ponds/${fieldIds.b}/cameras`, expect.anything()))
  expect(await within(dialog).findByText('这块地还没有摄像头照片')).toBeVisible()
})

it('unit picker lists only fields with cameras', async () => {
  cameras = [fieldIds.a, fieldIds.b]
  renderScreen()
  await screen.findByRole('option', { name: '荔枝一区' })
  fireEvent.click(within(dock()).getByRole('button', { name: '摄像头' }))
  const dialog = await screen.findByRole('dialog', { name: '摄像头' })
  const picker = within(dialog).getByRole('combobox', { name: '地块' })
  expect(within(picker).getAllByRole('option').map(option => option.textContent)).toEqual(['荔枝一区', '荔枝二区'])
})
