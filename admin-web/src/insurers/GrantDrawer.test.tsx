// 授权抽屉里的“摄像头照片”：总开关开着时只显示已勾、不可改，保存仍按这条授权自己的勾选提交。
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import GrantDrawer from './GrantDrawer'
import { BUILTIN_CATALOG, type Grant, type GrantOptions } from './insurers.api'

const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('../api', () => ({ adminApi: { mode: 'api', read, mutate } }))

const options: GrantOptions = {
  organization: { id: 'o1', name: '华海公司' },
  stations: [{ station_id: 's1', name: '示例基地', units: [{ unit_id: 'f1', name: '东 1 号地块', code: 'F1', unit_type: 'FIELD' }] }],
}
const grant: Grant = {
  grant_id: 'g1', organization: { id: 'o1', name: '华海公司' },
  scope: { mode: 'UNITS', stations: [], units: [{ unit_id: 'f1', name: '东 1 号地块', unit_type: 'FIELD', station_id: 's1', station_name: '示例基地' }] },
  categories: ['PROFILE', 'READINGS', 'DEVICES', 'WEATHER'], valid_from: '2026-11-17', valid_until: '2027-11-16',
  state: 'ACTIVE', expires_in_days: 300, note: '', version: 2,
}

beforeEach(() => {
  read.mockReset().mockImplementation(async (path: string) => {
    if (path === '/insurers/grant-options?organization_id=o1') return options
    throw new Error(`unexpected ${path}`)
  })
  mutate.mockReset().mockImplementation(async () => ({ ...grant, version: 3 }))
})

const pondOptions: GrantOptions = {
  organization: { id: 'o1', name: '华海公司' },
  stations: [{ station_id: 's1', name: '示例基地', units: [{ unit_id: 'p1', name: '1 号塘', code: 'P1', unit_type: 'POND' }] }],
}
const pondGrant: Grant = { ...grant, scope: { mode: 'UNITS', stations: [], units: [{ unit_id: 'p1', name: '1 号塘', unit_type: 'POND', station_id: 's1', station_name: '示例基地' }] } }

async function openDrawer(cameraEnabled: boolean, current: Grant = grant, unitName = '东 1 号地块（地块）') {
  render(<GrantDrawer open insurer={{ insurer_id: 'i1', name: '保险公司甲', camera_enabled: cameraEnabled }} grant={current} catalog={BUILTIN_CATALOG} onClose={() => {}} onSaved={() => {}} />)
  const drawer = await screen.findByRole('dialog', { name: '修改授权 · 保险公司甲' })
  await within(drawer).findByRole('checkbox', { name: unitName })
  return drawer
}

it('预设都不带摄像头照片', () => {
  expect(BUILTIN_CATALOG.categories.some(item => item.code === 'CAMERA' && item.label === '摄像头照片')).toBe(true)
  expect(BUILTIN_CATALOG.presets.every(preset => !preset.categories.includes('CAMERA'))).toBe(true)
})

it('总开关开着：摄像头照片已勾、不可改，保存不把它写进授权', async () => {
  const drawer = await openDrawer(true)
  const camera = within(drawer).getByRole('switch', { name: '摄像头照片' })
  expect(camera).toHaveAttribute('aria-checked', 'true')
  expect(camera).toBeDisabled()
  expect(within(drawer).getByText('已由总开关开通')).toBeVisible()
  await act(async () => { fireEvent.click(within(drawer).getByRole('button', { name: '保存授权' })) })
  expect(mutate).toHaveBeenCalledTimes(1)
  expect(mutate.mock.calls[0][2].categories).toEqual(['PROFILE', 'READINGS', 'DEVICES', 'WEATHER'])
})

it('总开关关着：可以勾选，保存的种类按勾选', async () => {
  const drawer = await openDrawer(false)
  const camera = within(drawer).getByRole('switch', { name: '摄像头照片' })
  expect(camera).toHaveAttribute('aria-checked', 'false')
  expect(camera).toBeEnabled()
  expect(within(drawer).queryByText('已由总开关开通')).toBeNull()
  expect(within(drawer).getByText('只对地块有效')).toBeVisible()
  fireEvent.click(camera)
  expect(camera).toHaveAttribute('aria-checked', 'true')
  await act(async () => { fireEvent.click(within(drawer).getByRole('button', { name: '保存授权' })) })
  expect(mutate.mock.calls[0][2].categories).toEqual(['PROFILE', 'READINGS', 'DEVICES', 'CAMERA', 'WEATHER'])
})

it('总开关开着时点权限包：这条授权原存的摄像头照片保留', async () => {
  const drawer = await openDrawer(true, { ...grant, categories: ['PROFILE', 'READINGS', 'DEVICES', 'CAMERA', 'WEATHER'] })
  fireEvent.click(within(drawer).getByRole('button', { name: /承保核验/ }))
  await act(async () => { fireEvent.click(within(drawer).getByRole('button', { name: '保存授权' })) })
  expect(mutate.mock.calls[0][2].categories).toEqual(['PROFILE', 'READINGS', 'DEVICES', 'RECORDS', 'PHOTOS', 'CAMERA', 'DOCUMENTS', 'WEATHER'])
})

it('只有塘的授权：摄像头照片不勾、不可选，原存的值照原样保存', async () => {
  read.mockImplementation(async (path: string) => {
    if (path === '/insurers/grant-options?organization_id=o1') return pondOptions
    throw new Error(`unexpected ${path}`)
  })
  for (const on of [true, false]) {
    const drawer = await openDrawer(on, { ...pondGrant, categories: ['PROFILE', 'CAMERA'] }, '1 号塘')
    const camera = within(drawer).getByRole('switch', { name: '摄像头照片' })
    expect(camera).toHaveAttribute('aria-checked', 'false')
    expect(camera).toBeDisabled()
    expect(within(drawer).getByText('只对地块有效')).toBeVisible()
    expect(within(drawer).queryByText('已由总开关开通')).toBeNull()
    if (on) { cleanup(); continue }
    // 原存了 CAMERA：点权限包、保存都不悄悄去掉（后端对塘本来就不给看）
    fireEvent.click(within(drawer).getByRole('button', { name: /全部可看/ }))
    await act(async () => { fireEvent.click(within(drawer).getByRole('button', { name: '保存授权' })) })
    expect(mutate.mock.calls[0][2].categories).toContain('CAMERA')
  }
})
