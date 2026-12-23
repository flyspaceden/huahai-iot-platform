// 核对安装记录：登记、更正、撤销、复核各发什么；对不上的排在最前；待核对读数列出来；结果不明原样重发。
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { FarmClient } from '../../api/farm'
import { boxDetail, boxInfo, FARM_DEVICE_CODES, deviceAccess, ids, probeDetail } from '../../test/devicesMock'
import type { Change } from './checkInstall.api'
import CheckInstall from './CheckInstall'

const request = vi.fn(), onChanged = vi.fn()
const client = { request, organizationPath: (_org: string, path: string) => path } as unknown as FarmClient
const gateway = { kind: 'GATEWAY' as const, id: ids.box, version: 3 }, sensor = { kind: 'SENSOR' as const, id: ids.probe, version: 2 }, other = { kind: 'GATEWAY' as const, id: ids.otherBox, version: 8 }
const change = (n: number, over: Partial<Change> = {}): Change => ({
  change_id: 'change-' + n, change_kind: 'DEPLOY', operation: 'CREATE', occurred_at: `2026-12-0${n}T02:00:00Z`, reason: '原因' + n, source_id: ids.box, review_status: 'EXEMPT',
  business_timezone: 'Asia/Shanghai', expected: [gateway], allowed_actions: [], ...over,
})
const transfer = change(1, { change_kind: 'TRANSFER', source_id: ids.probe, expected: [sensor, gateway], allowed_actions: ['CORRECT', 'VOID'] })
const candidate = { technical_asset_id: 'tech-9', name: '土壤探头', bus_id: 'rs485-1', modbus_address: 9, physical_asset_id: null, registration_state: 'NEW', expected: [gateway] }
let candidates: object[], writes: Array<{ path: string; body: Record<string, unknown> }>

beforeEach(() => {
  candidates = []; writes = []; onChanged.mockReset()
  request.mockReset().mockImplementation(async (path: string, method = 'GET', body?: Record<string, unknown>) => {
    if (method === 'POST') { writes.push({ path, body: body! }); return { change_id: 'new' } }
    const url = new URL(path, 'http://x'), at = url.pathname.replace('/collection', '')
    if (at === '/changes') return { items: [change(3, { review_status: 'PENDING', allowed_actions: ['REVIEW'] }), change(2, { reason: '别的盒子', expected: [other] })].filter(item => item.expected.some(value => value.id === url.searchParams.get('gateway_id'))), has_more: false, next_cursor: null }
    if (at === '/changes/change-1') return transfer
    if (at.endsWith('/pending-readings')) return { items: [{ event_id: 'e', gateway_id: ids.box, channel_id: 'c', observed_at: '2026-12-02T02:00:00Z', metric_code: 2, metric_name: null, unit: 'mg/L', value_text: '6.1', source_type: 'DEVICE' }], has_more: false, next_cursor: null }
    if (at.startsWith('/equipment/sensors/')) return { discrepancy: { change_ids: ['change-1'] } }
    if (at === '/options') return {
      expected: url.searchParams.get('kind') === 'CORRECT' ? [sensor, gateway] : [gateway],
      source: { business_timezone: 'Asia/Shanghai', config_revision: 4, registration_candidates: candidates }, units: [],
      gateways: [
        { gateway_id: ids.box, name: '正常的盒子', version: 3, config_revision: 4, station_id: ids.station, buses: [{ bus_id: 'rs485-1' }], registration_candidates: [] },
        { gateway_id: ids.otherBox, name: '二号盒子', version: 8, config_revision: 6, station_id: ids.station, buses: [{ bus_id: 'rs485-1' }, { bus_id: 'rs485-2' }], registration_candidates: [] },
        { gateway_id: 'far', name: '别的基地的盒子', version: 1, config_revision: 1, station_id: ids.otherStation, buses: [], registration_candidates: [] },
      ],
      change: url.searchParams.get('kind') === 'CORRECT' ? { ...transfer, target_gateway_id: ids.box, target_bus_id: 'rs485-1', target_modbus_address: 1 } : null,
    }
    throw Object.assign(new Error('x'), { status: 404, reasonCode: 'RESOURCE_NOT_FOUND' })
  })
})

function open() {
  const detail = boxDetail({ box: boxInfo('NEEDS_REVIEW', { device_id: ids.box, gateway_id: ids.box }), probes: [probeDetail({ needs_review: true })] })
  render(<CheckInstall client={client} org={ids.org} detail={detail} access={deviceAccess([], [...FARM_DEVICE_CODES, 'iot.telemetry.read'])} onClose={() => {}} onChanged={onChanged} />)
}
const click = async (name: string | RegExp) => fireEvent.click(await screen.findByRole('button', { name }))
const reason = () => fireEvent.change(screen.getByLabelText('原因'), { target: { value: '核对过了' } })
const save = (name = '保存') => fireEvent.click(screen.getByRole('button', { name }))

it('对不上的排在最前，只向接口要这台盒子的；待核对读数列出来', async () => {
  open()
  const rows = within(await screen.findByRole('region', { name: '安装记录' })).getAllByRole('listitem')
  expect(rows).toHaveLength(2)
  expect(rows[0]).toHaveTextContent('探头换盒子对不上')
  expect(rows[1]).toHaveTextContent('换地方待复核')
  expect(await screen.findByText('6.1 mg/L')).toBeVisible()
  const path = request.mock.calls.map(([value]) => String(value)).find(value => value.includes('pending-readings'))!
  const query = new URL(path, 'http://x').searchParams
  expect(Date.parse(query.get('time_to')!) - Date.parse(query.get('time_from')!)).toBe(31 * 86400_000)
})

it('探头的资料看不到：照样列出安装记录，说有看不到的', async () => {
  const respond = request.getMockImplementation()!
  request.mockImplementation(async (path, method, body) => {
    if (/\/equipment\/sensors\/[^/]+$/.test(path)) throw Object.assign(new Error('x'), { status: 404, reasonCode: 'RESOURCE_NOT_FOUND' })
    return respond(path, method, body)
  })
  open()
  expect(await screen.findByText('换地方')).toBeVisible()
  expect(screen.getByText('有对不上的记录你看不到，请联系公司负责人。')).toBeVisible()
})

it('登记：带设置版本和选中的探头；不确定存上没有时原样重发', async () => {
  candidates = [candidate]
  open()
  await click('登记')
  await waitFor(() => expect(screen.getByLabelText('探头')).toHaveDisplayValue('土壤探头，地址 9'))
  reason()
  const respond = request.getMockImplementation()!
  request.mockImplementation(async (path, method, body) => { const value = await respond(path, method, body); if (method === 'POST' && writes.length === 1) throw Object.assign(new Error('x'), { reasonCode: 'NETWORK_UNAVAILABLE', status: 0 }); return value })
  save()
  await screen.findByText(/还不确定有没有保存成功/)
  expect(screen.getByRole('button', { name: '关闭' })).toBeDisabled()
  save()
  expect(await screen.findByText('探头已登记')).toBeVisible()
  expect(writes[1]).toEqual(writes[0])
  expect(writes[0]).toMatchObject({ path: '/collection/sensor-assets/registrations', body: { gateway_id: ids.box, config_revision: 4, technical_asset_id: 'tech-9', reason: '核对过了', expected: [gateway] } })
  expect(onChanged).toHaveBeenCalledTimes(1)
})

it('换过来的探头已经在这台盒子上：不算没登记的，也不会被自动选中', async () => {
  candidates = [{ ...candidate, technical_asset_id: 'probe-water-1', name: '水质探头', modbus_address: 1 }, candidate]
  open()
  const region = await screen.findByRole('region', { name: '没登记的探头' })
  expect(within(region).getAllByRole('listitem').map(item => item.textContent)).toEqual(['土壤探头，地址 9'])
  await click('登记')
  await waitFor(() => expect(screen.getByLabelText('探头')).toHaveDisplayValue('土壤探头，地址 9'))
  expect(within(screen.getByLabelText('探头')).queryByText(/水质探头/)).toBeNull()
})

it('有一条对不上的看不到：别的照常显示；翻页时登记变了就从头读', async () => {
  const respond = request.getMockImplementation()!
  let pages = 0
  request.mockImplementation(async (path, method, body) => {
    if (path === '/collection/changes/change-1') throw Object.assign(new Error('x'), { status: 404, reasonCode: 'RESOURCE_NOT_FOUND' })
    const value = await respond(path, method, body)
    if (!path.includes('pending-readings')) return value
    if (path.includes('cursor=')) throw Object.assign(new Error('x'), { status: 400, reasonCode: 'CURSOR_INVALID' })
    return ++pages === 1 ? { ...value, has_more: true, next_cursor: 'old' } : { ...value, items: [{ ...value.items[0], value_text: '7.2' }] }
  })
  open()
  expect(await screen.findByText(/有对不上的记录你看不到/)).toBeVisible()
  expect(screen.getByText('换地方')).toBeVisible()
  fireEvent.click(within(screen.getByRole('region', { name: '水质探头待核对的读数' })).getByRole('button', { name: '下一页' }))
  expect(await screen.findByText('7.2 mg/L')).toBeVisible()
  expect(screen.queryByText('6.1 mg/L')).toBeNull()
})

it('安装记录翻页；存完还在原来那一页', async () => {
  const respond = request.getMockImplementation()!
  request.mockImplementation(async (path, method, body) => {
    if (!path.startsWith('/collection/changes?')) return respond(path, method, body)
    return path.includes('cursor=next') ? { items: [change(4, { reason: '更早的一条', review_status: 'PENDING', allowed_actions: ['REVIEW'] })], has_more: false, next_cursor: null } : { items: [change(3)], has_more: true, next_cursor: 'next' }
  })
  open()
  const region = within(await screen.findByRole('region', { name: '安装记录' }))
  fireEvent.click(await region.findByRole('button', { name: '下一页' }))
  expect(await region.findByText('更早的一条')).toBeVisible()
  expect(region.queryByText('对不上')).toBeNull()
  await click(/^复核换地方/)
  reason(); save()
  await screen.findByText('复核已存下')
  expect(region.getByText('更早的一条')).toBeVisible()
  expect(region.getByText('第 2 页')).toBeInTheDocument()
})

it('更正换盒：只列同一个基地的盒子；去向没改只更正时间，改了就带两边的设置版本', async () => {
  open()
  await click(/^更正探头换盒子/)
  const target = await screen.findByLabelText('换到')
  expect(within(target).queryByText('别的基地的盒子')).toBeNull()
  fireEvent.change(screen.getByLabelText('实际时间'), { target: { value: '2026-12-01T09:00' } })
  await waitFor(() => expect(screen.getByRole('button', { name: '保存' })).toBeEnabled())
  reason(); save()
  await screen.findByText('记录已更正')
  expect(writes[0].path).toBe('/collection/changes/change-1/corrections')
  expect(writes[0].body).toMatchObject({ occurred_at: '2026-12-01T01:00:00Z', expected: [sensor, gateway] })
  expect(writes[0].body).not.toHaveProperty('target_gateway_id')

  await click(/^更正探头换盒子/)
  fireEvent.change(await screen.findByLabelText('换到'), { target: { value: ids.otherBox } })
  fireEvent.change(screen.getByLabelText('接在'), { target: { value: 'rs485-2' } })
  fireEvent.change(screen.getByLabelText('地址'), { target: { value: '5' } })
  reason(); save()
  await screen.findByText('记录已更正')
  expect(writes[1].body).toMatchObject({ target_gateway_id: ids.otherBox, target_bus_id: 'rs485-2', target_modbus_address: 5, source_config_revision: 4, target_config_revision: 6, expected: [sensor, gateway, other] })
})

it('撤销和复核', async () => {
  open()
  await click(/^撤销探头换盒子/)
  reason(); save('撤销')
  await screen.findByText('记录已撤销')
  await click(/^复核换地方/)
  fireEvent.change(screen.getByLabelText('结论'), { target: { value: 'NEEDS_CORRECTION' } })
  reason(); save()
  await screen.findByText('复核已存下')
  expect(writes).toMatchObject([
    { path: '/collection/changes/change-1/voids', body: { reason: '核对过了', expected: [sensor, gateway] } },
    { path: '/collection/changes/change-3/reviews', body: { decision: 'NEEDS_CORRECTION', expected: [gateway] } },
  ])
})

it('别人先改过：原因留着，重读后用最新的版本再存', async () => {
  candidates = [candidate]
  open()
  await click('登记')
  await waitFor(() => expect(screen.getByLabelText('探头')).toHaveDisplayValue('土壤探头，地址 9'))
  reason()
  const respond = request.getMockImplementation()!, newer = { ...gateway, version: 4 }
  request.mockImplementation(async (path, method, body) => {
    const value = await respond(path, method, body)
    if (method === 'POST' && writes.length === 1) throw Object.assign(new Error('x'), { reasonCode: 'VERSION_CONFLICT', status: 409 })
    return writes.length && path.includes('/options') ? { ...value, expected: [newer], source: { ...value.source, config_revision: 5 } } : value
  })
  save()
  expect(await screen.findByRole('alert')).toBeVisible()
  expect(onChanged).not.toHaveBeenCalled()
  expect(screen.getByLabelText('原因')).toHaveValue('核对过了')
  await waitFor(() => expect(screen.getByRole('button', { name: '保存' })).toBeEnabled())
  save()
  await screen.findByText('探头已登记')
  expect(writes[1].body).toMatchObject({ expected: [newer], config_revision: 5, reason: '核对过了' })
  expect(writes[1].body.client_command_id).not.toBe(writes[0].body.client_command_id)
})

it('登记撤销过的探头：用原来那只实物的编号，两边的版本都带上', async () => {
  const old = { ...sensor, id: 'old-probe', version: 6 }
  candidates = [{ ...candidate, registration_state: 'RESTORABLE', physical_asset_id: 'old-probe', expected: [gateway, old] }]
  open()
  await click('登记')
  await waitFor(() => expect(screen.getByLabelText('探头')).toHaveDisplayValue('土壤探头，地址 9'))
  reason(); save()
  await screen.findByText('探头已登记')
  expect(writes[0].body).toMatchObject({ technical_asset_id: 'tech-9', physical_asset_id: 'old-probe', expected: [gateway, old] })
})

it('更正换盒：那个地址已经是别的探头就不存；是同一只就接上它', async () => {
  const respond = request.getMockImplementation()!
  const there = (address: number, physical: string) => ({ ...candidate, technical_asset_id: 'tech-' + address, modbus_address: address, physical_asset_id: physical, registration_state: 'ASSIGNED', expected: [other] })
  request.mockImplementation(async (path, method, body) => {
    const value = await respond(path, method, body)
    if (path.includes('/options')) value.gateways[1].registration_candidates = [there(5, 'someone-else'), there(6, ids.probe)]
    return value
  })
  open()
  await click(/^更正探头换盒子/)
  fireEvent.change(await screen.findByLabelText('换到'), { target: { value: ids.otherBox } })
  fireEvent.change(screen.getByLabelText('接在'), { target: { value: 'rs485-1' } })
  fireEvent.change(screen.getByLabelText('地址'), { target: { value: '5' } })
  reason(); save()
  expect(await screen.findByRole('alert')).toHaveTextContent('已经有别的探头')
  expect(writes).toHaveLength(0)
  fireEvent.change(screen.getByLabelText('地址'), { target: { value: '6' } })
  save()
  await screen.findByText('记录已更正')
  expect(writes[0].body).toMatchObject({ target_gateway_id: ids.otherBox, target_modbus_address: 6, target_technical_asset_id: 'tech-6' })
})
