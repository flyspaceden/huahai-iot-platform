// 维修单：四种结果选完打开对应的下一步；没有后续权限的只关单。
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { FarmClient } from '../api/farm'
import { boxDetail, boxRow, deviceAccess, deviceBoard, equipmentAccess, ids, probeRow, workOrder } from '../test/devicesMock'
import type { BoxDialogProps } from './dialogs/dialogProps'
import type { DeviceAccess, Resolution, WorkOrder } from './devices.api'
import { WorkOrders } from './WorkOrders'

const { dialog } = vi.hoisted(() => ({ dialog: (name: string) => ({ order, probe, detail, onDone }: BoxDialogProps) =>
  <div role="dialog" aria-label={name}><p>{[detail.box.name, probe?.name, order?.resolution].filter(Boolean).join(' ')}</p><button onClick={() => onDone('做好了')}>做完</button></div> }))
vi.mock('./dialogs/RemoveProbe', () => ({ RemoveProbeDialog: dialog('取下探头') }))
vi.mock('./dialogs/ReplaceBox', () => ({ ReplaceBoxDialog: dialog('换一台新盒子') }))
vi.mock('./dialogs/RetireBox', () => ({ RetireBoxDialog: dialog('拆回或报废') }))

const boxOrder = workOrder(), probeOrder = workOrder({ device_kind: 'SENSOR', device_id: ids.probe, device_name: '水质探头' })
let orders: WorkOrder[]
const request = vi.fn()
const param = (key: string) => new URLSearchParams(window.location.search).get(key)
async function finish(order: WorkOrder, label: string, access: DeviceAccess = equipmentAccess()) {
  orders = [order]
  window.history.replaceState(null, '', '/?workspace=devices')
  render(<WorkOrders client={new FarmClient()} org={ids.org} access={access} />)
  fireEvent.click(await screen.findByRole('button', { name: /^处理完了/ }))
  const form = within(screen.getByRole('dialog', { name: '处理完了' }))
  fireEvent.click(form.getByRole('radio', { name: label }))
  fireEvent.click(form.getByRole('button', { name: '确定' }))
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '处理完了' })).toBeNull())
}
const sent = () => request.mock.calls.filter(([, method]) => method === 'POST')

beforeEach(() => {
  request.mockReset().mockImplementation(async (path: string, method = 'GET', body?: { resolution: Resolution }) => {
    if (method === 'POST') {
      orders = orders.map(order => ({ ...order, status: 'DONE', resolution: body!.resolution, closed_at: '2026-12-16T03:00:00Z', version: 2 }))
      return orders[0]
    }
    if (path.includes('/device-work-orders')) return { items: orders.filter(order => (order.status === 'DONE') === path.includes('status=DONE')), scope: 'COMPANY' }
    return /\/device-board\/[^?]/.test(path) ? boxDetail() : deviceBoard([boxRow('NORMAL'), probeRow()])
  })
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(request as never)
})
afterEach(() => { vi.restoreAllMocks(); window.history.replaceState(null, '', '/') })

it.each([['修好了', 'FIXED'], ['检查没问题', 'NO_FAULT']])('%s：只记录', async (label, resolution) => {
  await finish(boxOrder, label)
  expect(sent()).toHaveLength(1)
  expect(sent()[0][2]).toMatchObject({ action: 'COMPLETE', resolution, expected_version: 1 })
  expect(await screen.findByRole('region', { name: '处理过的' })).toHaveTextContent(label)
  expect(screen.queryByRole('dialog')).toBeNull()
})

it.each([['换了新的', '换一台新盒子', 'REPLACED'], ['报废', '拆回或报废', 'RETIRED']])('盒子%s：接着打开“%s”', async (label, next, resolution) => {
  await finish(boxOrder, label)
  await screen.findByRole('button', { name: '做完' })
  expect(screen.getByRole('dialog', { name: next })).toHaveTextContent('正常的盒子 ' + resolution)
})

it('探头报废：打开“取下探头”，做完留在维修单', async () => {
  await finish(probeOrder, '报废')
  const done = await screen.findByRole('button', { name: '做完' })
  expect(screen.getByRole('dialog', { name: '取下探头' })).toHaveTextContent('水质探头 RETIRED')
  fireEvent.click(done)
  expect(await screen.findByRole('status')).toHaveTextContent('做好了')
  expect(param('workspace')).toBe('devices')
})

it('探头换了新的：先取下旧的，接着进加探头', async () => {
  await finish(probeOrder, '换了新的')
  fireEvent.click(await screen.findByRole('button', { name: '做完' }))
  expect([param('workspace'), param('device_id')]).toEqual(['add-probe', ids.box])
})

it('没有后续权限的只关单', async () => {
  await finish(probeOrder, '报废', deviceAccess([], ['collection.read', 'collection.deploy']))
  expect(await screen.findByRole('region', { name: '处理过的' })).toHaveTextContent('报废')
  expect(screen.queryByRole('dialog')).toBeNull()
})
