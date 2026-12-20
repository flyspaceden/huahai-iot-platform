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
let fieldSnapshot: ReturnType<typeof fieldSnapshotFixture>
beforeEach(() => {
  api.mode = 'api'; window.localStorage.clear(); vi.stubEnv('VITE_ADMIN_MODE', 'api')
  fieldSnapshot = fieldSnapshotFixture(); api.request.mockReset()
  api.request.mockImplementation((path: string) => path.endsWith('/ponds') ? Promise.resolve(catalogWith(['FIELD'])) : path.includes('pond-critical-alerts') ? Promise.resolve(pondCritical('')) : Promise.resolve(path.includes(fieldIds.a) ? fieldSnapshot : pondSnapshot(pondIds.a)))
})
afterEach(() => { vi.unstubAllEnvs() })

it('选中地块后，感知能力按探头和气象站的真实读数点亮，没有的不亮', async () => {
  const now = new Date().toISOString()
  fieldSnapshot.readings.push({ code: 41307, label: '氮（参考值）', value_text: '6', unit: 'mg/kg', observed_at: now, state: 'AVAILABLE' })
  render(<PermissionContext.Provider value={access}><CommandScreen account={{ farmEnabled: true, displayName: '看屏人', roles: ['VIEWER'] }} scope="company" title="公司大屏" stations={stations} selectedId={pondIds.base} data={null} /></PermissionContext.Provider>)
  await screen.findByRole('option', { name: '荔枝一区' })
  fireEvent.click(screen.getByRole('button', { name: '基地感知能力' }))
  const card = (name: RegExp) => within(screen.getByRole('group', { name: '十类感知能力' })).getByRole('button', { name })
  expect(card(/^土壤/)).toHaveTextContent('请先选择地块')
  fireEvent.click(screen.getByRole('button', { name: /返回大屏/ }))
  fireEvent.change(screen.getByRole('combobox', { name: /地块/ }), { target: { value: fieldIds.a } })
  fireEvent.click(screen.getByRole('button', { name: '基地感知能力' }))
  await waitFor(() => expect(card(/^土壤/)).toHaveAttribute('data-active', 'true'))
  expect(card(/^土壤/)).toHaveTextContent('近 1 小时')
  for (const name of [/^空气/, /^气象/]) expect(card(name)).toHaveAttribute('data-active', 'true')
  for (const name of [/^氨氮/, /^亚硝酸盐/, /^水体/]) expect(card(name)).toHaveAttribute('data-active', 'false')
  fireEvent.click(card(/^土壤/))
  expect(screen.getAllByText('氮（参考值）').length).toBeGreaterThan(0)
  expect(screen.getByText('6 mg/kg')).toBeVisible()
})

it('整页：地块的探头和气象格子都能点，点开是“读数走势”窗口', async () => {
  render(<PermissionContext.Provider value={access}><CommandScreen account={{ farmEnabled: true, displayName: '看屏人', roles: ['VIEWER'] }} scope="company" title="公司大屏" stations={stations} selectedId={pondIds.base} data={null} /></PermissionContext.Provider>)
  await screen.findByRole('option', { name: '荔枝一区' })
  fireEvent.change(screen.getByRole('combobox', { name: /地块/ }), { target: { value: fieldIds.a } })
  expect(await screen.findByRole('button', { name: '查看空气温度走势' })).toBeVisible()
  fireEvent.click(await screen.findByRole('button', { name: '查看土壤温度走势' }))
  expect(await screen.findByRole('group', { name: '选择读数' })).toBeVisible()
  expect(screen.getByText('读数走势')).toBeVisible()
})
