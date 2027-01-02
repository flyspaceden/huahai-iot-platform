// 授权抽屉里的“摄像头照片”：总开关开着时只显示已勾、不可改，保存仍按这条授权自己的勾选提交。
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import GrantDrawer from './GrantDrawer'
import { BUILTIN_CATALOG, type Grant, type GrantOptions } from './insurers.api'

const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
// 公司列表的下一页游标在响应头里，由 readPage 给出
const { cursors } = vi.hoisted(() => ({ cursors: {} as Record<string, string> }))
vi.mock('../api', () => ({ adminApi: { mode: 'api', read, mutate, readPage: async (path: string) => ({ data: await read(path), nextCursor: cursors[path] ?? null }) } }))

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

/* ———————— 塘很多、公司很多 ———————— */

const manyUnits: GrantOptions = {
  organization: { id: 'o1', name: '华海公司' },
  stations: ['东', '西'].map(side => ({ station_id: side, name: `${side}基地`, units: Array.from({ length: 20 }, (_, i) => ({ unit_id: `${side}${i + 1}`, name: `${side} ${i + 1} 号塘`, code: '', unit_type: 'POND' })) })),
}

it('搜索、全选搜到的、折叠、只看已选都不会多带或少带一口：提交的就是勾着的', async () => {
  read.mockImplementation(async () => manyUnits)
  const scope: Grant['scope'] = { mode: 'UNITS', stations: [], units: [{ unit_id: '西3', name: '西 3 号塘', unit_type: 'POND', station_id: '西', station_name: '西基地' }] }
  render(<GrantDrawer open insurer={{ insurer_id: 'i1', name: '保险公司甲' }} grant={{ ...grant, scope }} catalog={BUILTIN_CATALOG} onClose={() => {}} onSaved={() => {}} />)
  const press = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }))
  const find = (value: string) => fireEvent.change(screen.getByRole('searchbox'), { target: { value } })
  const box = (name: string) => screen.getByRole('checkbox', { name })
  await screen.findByRole('searchbox')
  // 折叠着的看不见，也没有能把它们选上的按钮
  expect(screen.queryByRole('checkbox', { name: /号塘/ })).toBeNull()
  expect(screen.queryByRole('button', { name: /^全选/ })).toBeNull()
  // “1 号塘”在东基地搜到 1、11 两口；取消其中一口
  find('东基地 1号塘'); press('全选搜到的 2 口塘'); fireEvent.click(box('东 11 号塘'))
  find('西 20'); fireEvent.click(box('西 20 号塘'))
  find('没有这口塘'); expect(screen.getByText('没有找到')).toBeVisible()
  press('只看已选（3）')
  const shown = screen.getAllByRole('checkbox', { name: /号塘/ })
  expect(shown).toHaveLength(3)
  shown.forEach(item => expect(item).toBeChecked())
  // 在“只看已选”里点掉一口，马上勾回来
  fireEvent.click(box('西 3 号塘')); expect(box('西 3 号塘')).not.toBeChecked(); fireEvent.click(box('西 3 号塘'))
  await act(async () => { press('保存授权') })
  expect(mutate.mock.calls[0][2].scope).toEqual({ mode: 'UNITS', station_ids: [], unit_ids: ['东1', '西3', '西20'] })
})

it('全选某个基地只选那个基地的；勾得多时先说数量、数据和日期，塘名另外列', async () => {
  read.mockImplementation(async () => manyUnits)
  render(<GrantDrawer open insurer={{ insurer_id: 'i1', name: '保险公司甲' }} grant={{ ...grant, scope: { mode: 'UNITS', stations: [], units: [] } }} catalog={BUILTIN_CATALOG} onClose={() => {}} onSaved={() => {}} />)
  fireEvent.click(await screen.findByRole('button', { name: /^西基地/ }))
  fireEvent.click(screen.getByRole('button', { name: '全选西基地的 20 口塘' }))
  expect(screen.getByText(/^保险公司甲 可以看 华海公司 的 20 口塘；数据：.+；2026-11-17 至 2027-11-16。$/)).toBeVisible()
  expect(screen.getByLabelText('勾着的塘和地块')).toHaveTextContent(/^西基地：西 1 号塘、.+、西 20 号塘$/)
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '保存授权' })) })
  expect(mutate.mock.calls[0][2].scope).toEqual({ mode: 'UNITS', station_ids: [], unit_ids: manyUnits.stations[1].units.map(unit => unit.unit_id) })
})

it('养殖公司后一页没读到：说没读到，不拿一部分当全部', async () => {
  const first = '/organizations?status=ACTIVE&limit=200'
  cursors[first] = 'c/2'
  read.mockImplementation(async (path: string) => { if (path !== first) throw new Error('断网'); return [{ organization_id: 'o1', name: '养殖公司 1', status: 'ACTIVE', business_type: 'AQUACULTURE' }] })
  render(<GrantDrawer open insurer={{ insurer_id: 'i1', name: '保险公司甲' }} grant={null} catalog={BUILTIN_CATALOG} onClose={() => {}} onSaved={() => {}} />)
  expect(await screen.findByText('养殖公司没有读到')).toBeVisible()
  expect(screen.queryByText('养殖公司 1')).toBeNull()
})

it('养殖公司读完所有页，能搜；换公司后原来勾的塘不带过去', async () => {
  const first = '/organizations?status=ACTIVE&limit=200', second = `${first}&cursor=c%2F2`
  const company = (n: number) => ({ organization_id: `o${n}`, name: `养殖公司 ${n}`, status: 'ACTIVE', business_type: 'AQUACULTURE' })
  cursors[first] = 'c/2'
  read.mockImplementation(async (path: string) => path === first ? Array.from({ length: 200 }, (_, i) => company(i + 1)) : path === second ? [company(201)]
    : { ...pondOptions, organization: { id: path.split('=')[1], name: '公司' } })
  render(<GrantDrawer open insurer={{ insurer_id: 'i1', name: '保险公司甲' }} grant={null} catalog={BUILTIN_CATALOG} onClose={() => {}} onSaved={() => {}} />)
  fireEvent.click(await screen.findByRole('checkbox', { name: '1 号塘' }))
  fireEvent.change(screen.getByRole('searchbox', { name: '搜索养殖公司' }), { target: { value: '201' } })
  // 搜到的，加上现在选着的那家
  expect(within(screen.getByRole('radiogroup', { name: '养殖公司' })).getAllByRole('radio')).toHaveLength(2)
  await act(async () => { fireEvent.click(screen.getByRole('radio', { name: '养殖公司 201' })) })
  expect(await screen.findByRole('checkbox', { name: '1 号塘' })).not.toBeChecked()
  expect(screen.getByRole('button', { name: '保存授权' })).toBeDisabled()
  expect(read).toHaveBeenCalledWith(second)
})
