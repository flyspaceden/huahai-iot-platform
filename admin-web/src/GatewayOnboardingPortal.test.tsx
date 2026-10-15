import { webcrypto } from 'node:crypto'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, afterEach, expect, it, vi } from 'vitest'
import Portal from './GatewayOnboardingPortal'
import { gcjToWgs } from './stationLocation'
import { cityChoices, provinceKey } from './StationAddressFields'

const { collection, mutate } = vi.hoisted(() => ({ collection: vi.fn(), mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', mutate } }))
vi.mock('./api/http', () => ({ readAuthorizedCollection: collection }))
vi.mock('./GatewayOnboardingWorkspace', () => ({ default: ({ station }: { station: { name: string } }) => <div>接入基地：{station.name}</div> }))
vi.mock('./SensorConfigurationWorkspace', () => ({ default: () => <div>采集配置</div> }))
const manager = { displayName: '管理员', roles: ['PLATFORM_SUPER_ADMIN'] }
const stations = [
  { station_id: 's1', station_code: 'S1', name: '甲养殖场', organization_id: 'org', status: 'ACTIVE', province: '广东', city: '阳江', district: '阳东区', address_detail: '大沟镇一号塘' },
  { station_id: 's2', station_code: 'S2', name: '乙基地', organization_id: 'org', status: 'ACTIVE', province: '广西', city: '桂林市', district: '临桂区', address_detail: '稻田路88号' },
]
beforeEach(() => {
  vi.clearAllMocks();vi.stubGlobal('crypto', webcrypto);window.history.replaceState({}, '', '/')
  vi.stubGlobal('fetch',vi.fn(async (url:string) => ({ok:true,text:async()=>JSON.stringify({features:[{properties:{adcode:Number(url.split('/').at(-1)?.replace('.json','')),name:'所选地区',center:[112.01,21.86]},geometry:{type:'Polygon',coordinates:[[[111,21],[113,21],[113,23],[111,23],[111,21]]]}}]})})))
  collection.mockImplementation(async (path: string) => path === '/stations' ? stations : [{ organization_id: 'org', name: '华海', status: 'ACTIVE' }])
})
afterEach(() => vi.unstubAllGlobals())
it('多个基地先明确选择，按省市区与具体地址查找后接入', async () => {
  render(<Portal user={manager} onLogout={vi.fn()} />)
  const selected = await screen.findByRole('combobox', { name: '所属基地' })
  expect(selected).toHaveTextContent('点击选择所属基地');expect(screen.queryByText(/接入基地：/)).not.toBeInTheDocument()
  fireEvent.change(screen.getByRole('combobox', { name: '按省份筛选' }), { target: { value: '广东省' } })
  expect(screen.queryByRole('option', { name: /乙基地/ })).not.toBeInTheDocument()
  fireEvent.change(screen.getByRole('combobox', { name: '按地级市筛选' }), { target: { value: '阳江市' } })
  fireEvent.change(screen.getByRole('combobox', { name: '按区县筛选' }), { target: { value: '阳东区' } })
  fireEvent.change(screen.getByRole('textbox', { name: '搜索基地或地址' }), { target: { value: '一号塘' } })
  expect(screen.getByText('找到 1 个授权基地。')).toBeInTheDocument()
  fireEvent.click(selected); fireEvent.click(screen.getByRole('option', { name: /甲养殖场/ }));expect(screen.getByText('接入基地：甲养殖场')).toBeInTheDocument()
})
it('没有基地也可新建，联动地址保存并选中，保留默认未启用状态', async () => {
  collection.mockImplementation(async (path: string) => path === '/stations' ? [] : [{ organization_id: 'org', name: '华海', status: 'ACTIVE' }])
  let finish!: (v: unknown) => void
  mutate.mockImplementation(() => new Promise(resolve => { finish = resolve }))
  render(<Portal user={manager} onLogout={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '新建基地' }))
  await waitFor(() => expect(screen.getByRole('combobox', { name: '经营主体' })).toHaveValue('org'))
  fireEvent.change(screen.getByRole('textbox', { name: '基地名称' }), { target: { value: '新养殖场' } })
  fireEvent.change(screen.getByRole('combobox', { name: '基地类型' }), { target: { value: 'AQUACULTURE' } })
  fireEvent.change(screen.getByRole('combobox', { name: '省份 / 自治区 / 直辖市' }), { target: { value: '广东省' } })
  fireEvent.change(screen.getByRole('combobox', { name: '地级市 / 地区 / 自治州' }), { target: { value: '阳江市' } })
  fireEvent.change(screen.getByRole('combobox', { name: '区 / 县 / 县级市' }), { target: { value: '阳东区' } })
  fireEvent.change(screen.getByRole('textbox', { name: '详细地址' }), { target: { value: '大沟镇海边村一号塘' } })
  fireEvent.click(await screen.findByRole('button', { name: '使用区域定位（待核验）' }))
  fireEvent.click(screen.getByRole('button', { name: '创建基地' }));fireEvent.click(screen.getByRole('button', { name: '正在创建…' }))
  expect(mutate).toHaveBeenCalledTimes(1)
  expect(mutate.mock.calls[0][2]).toEqual({ organization_id: 'org', name: '新养殖场', station_type: 'AQUACULTURE', province: '广东省', city: '阳江市', district: '阳东区', address_detail: '大沟镇海边村一号塘', longitude:Number(gcjToWgs([112.01,21.86])[0].toFixed(6)), latitude:Number(gcjToWgs([112.01,21.86])[1].toFixed(6)), remote_monitoring:expect.objectContaining({enabled:true,ownership_status:'UNCONFIRMED',bbox_wgs84:expect.any(Array)}) })
  const [west,south,east,north]=mutate.mock.calls[0][2].remote_monitoring.bbox_wgs84
  expect(west).toBeLessThan(mutate.mock.calls[0][2].longitude);expect(east).toBeGreaterThan(mutate.mock.calls[0][2].longitude)
  expect(south).toBeLessThan(mutate.mock.calls[0][2].latitude);expect(north).toBeGreaterThan(mutate.mock.calls[0][2].latitude)
  await act(async () => finish({ station_id: 'new', station_code: 'NEW', organization_id: 'org', name: '新养殖场', status: 'INACTIVE', province: '广东省', city: '阳江市', district: '阳东区', address_detail: '大沟镇海边村一号塘', longitude:Number(gcjToWgs([112.01,21.86])[0].toFixed(6)), latitude:Number(gcjToWgs([112.01,21.86])[1].toFixed(6)) }))
  expect(screen.getByRole('combobox', { name: '所属基地' })).toHaveTextContent('新养殖场')
  expect(screen.getByText(/尚未启用/)).toBeInTheDocument();expect(screen.queryByText('接入基地：新养殖场')).not.toBeInTheDocument()
  expect(mutate).toHaveBeenCalledTimes(1)
})
it('基地操作员只选择已授权基地，不扩大基地创建权限', async () => {
  render(<Portal user={{ displayName: '操作员', roles: ['STATION_OPERATOR'] }} onLogout={vi.fn()} />)
  await screen.findByRole('combobox', { name: '所属基地' });expect(screen.queryByRole('button', { name: '新建基地' })).not.toBeInTheDocument()
  expect(collection).not.toHaveBeenCalledWith('/organizations')
})
it('空地址不会被当成北京，直辖市区县统一到市级选项', () => {
  expect(provinceKey(undefined)).toBe('');expect(provinceKey('广西')).toBe(provinceKey('广西壮族自治区'))
  expect(cityChoices('重庆市')).toHaveLength(1)
  expect(cityChoices('重庆市')[0].children?.some(d => d.name === '巫山县')).toBe(true)
})

it.each(['ADMIN_NETWORK_UNAVAILABLE', 'INTERNAL_ERROR', 'UNKNOWN_ERROR'])('创建结果 %s 时保留原内容和幂等键，不允许关闭后另建', async reasonCode => {
  collection.mockImplementation(async (path: string) => path === '/stations' ? [] : [{ organization_id: 'org', name: '华海', status: 'ACTIVE' }])
  mutate.mockRejectedValueOnce({ reasonCode }).mockResolvedValueOnce({ station_id: 'new', station_code: 'NEW', organization_id: 'org', name: '新养殖场', status: 'INACTIVE' })
  render(<Portal user={manager} onLogout={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '新建基地' }))
  await waitFor(() => expect(screen.getByRole('combobox', { name: '经营主体' })).toHaveValue('org'))
  fireEvent.change(screen.getByRole('textbox', { name: '基地名称' }), { target: { value: '新养殖场' } })
  fireEvent.change(screen.getByRole('combobox', { name: '基地类型' }), { target: { value: 'AQUACULTURE' } })
  fireEvent.change(screen.getByRole('combobox', { name: '省份 / 自治区 / 直辖市' }), { target: { value: '广东省' } })
  fireEvent.change(screen.getByRole('combobox', { name: '地级市 / 地区 / 自治州' }), { target: { value: '阳江市' } })
  fireEvent.change(screen.getByRole('combobox', { name: '区 / 县 / 县级市' }), { target: { value: '阳东区' } })
  fireEvent.change(screen.getByRole('textbox', { name: '详细地址' }), { target: { value: '海边村一号塘' } })
  fireEvent.click(await screen.findByRole('button', { name: '使用区域定位（待核验）' }))
  fireEvent.click(screen.getByRole('button', { name: '创建基地' }))
  await screen.findByRole('button', { name: '重试确认创建结果' })
  expect(screen.getByRole('textbox', { name: '基地名称' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '取消' })).toBeDisabled()
  const lockedMap=screen.getByRole('application',{name:'点击选择基地位置'});expect(lockedMap).toHaveAttribute('aria-disabled','true');fireEvent.keyDown(lockedMap,{key:'ArrowRight'});fireEvent.keyDown(lockedMap,{key:'Enter'})
  fireEvent.click(screen.getByRole('button', { name: '关闭编辑' }))
  expect(screen.getByRole('dialog', { name: '新建基地' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '重试确认创建结果' }))
  await waitFor(() => expect(screen.getByRole('combobox', { name: '所属基地' })).toHaveTextContent('新养殖场'))
  expect(mutate.mock.calls[1]).toEqual(mutate.mock.calls[0])
})

it('选中基地后单独显示完整名称、地址和档案状态', async () => {
  render(<Portal user={manager} onLogout={vi.fn()} />)
  const selected = await screen.findByRole('combobox', { name: '所属基地' })
  expect(screen.queryByRole('region', { name: '当前选中基地' })).not.toBeInTheDocument()
  fireEvent.click(selected); fireEvent.click(screen.getByRole('option', { name: /甲养殖场/ }))
  const card = screen.getByRole('region', { name: '当前选中基地' })
  expect(card).toHaveTextContent('甲养殖场')
  expect(card).toHaveTextContent('广东 / 阳江 / 阳东区 / 大沟镇一号塘')
  expect(card).toHaveTextContent('已启用')
})

it('自定义基地选择支持键盘选择与 Escape 关闭', async () => {
  render(<Portal user={manager} onLogout={vi.fn()} />)
  const selected = await screen.findByRole('combobox', { name: '所属基地' })
  fireEvent.keyDown(selected, { key: 'ArrowDown' });expect(selected).toHaveAttribute('aria-expanded', 'true')
  fireEvent.keyDown(selected, { key: 'ArrowDown' });fireEvent.keyDown(selected, { key: 'Enter' })
  expect(selected).toHaveTextContent('甲养殖场');expect(selected).toHaveAttribute('aria-expanded', 'false')
  fireEvent.click(selected);fireEvent.keyDown(selected, { key: 'Escape' });expect(selected).toHaveAttribute('aria-expanded', 'false')
})
