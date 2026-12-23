// 盒子页走农事接口的弹窗：换地方、拆回报废、取下、换到别的盒子、换新盒子。
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { FarmClient } from '../../api/farm'
import { boxDetail, boxRow, deviceBoard, ids, probeDetail, workOrder } from '../../test/devicesMock'
import type { BoxDetail, DeviceRow, Replacement } from '../devices.api'
import { MoveBoxDialog } from './MoveBox'
import { MoveProbeDialog } from './MoveProbe'
import { RemoveProbeDialog } from './RemoveProbe'
import { ReplaceBoxDialog } from './ReplaceBox'
import { RetireBoxDialog } from './RetireBox'

type Reply = (path: string, method: string, body: Record<string, unknown>) => unknown
function setup(reply: Reply) {
  const request = vi.fn(async (path: string, method = 'GET', body: Record<string, unknown> = {}) => {
    const value = reply(path, method, body)
    if (value instanceof Error) throw value
    return value
  })
  const onClose = vi.fn(), onDone = vi.fn()
  const client = { request, organizationPath: (_org: string, path: string) => path } as unknown as FarmClient
  return { props: { client, org: ids.org, onClose, onDone }, onClose, onDone, posts: () => request.mock.calls.filter(call => call[1] === 'POST') }
}
const refuse = (reasonCode: string, status = 409) => Object.assign(new Error('服务端说明'), { reasonCode, status })
const click = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }))
const pick = async (name: RegExp) => fireEvent.click(await screen.findByRole('radio', { name }))
const otherBox = (over: Partial<DeviceRow> = {}) => boxRow('NORMAL', { device_id: ids.otherBox, gateway_id: ids.otherBox, name: '二号盒子', expected: [{ kind: 'GATEWAY', id: ids.otherBox, version: 8 }], ...over as object })
const probe = probeDetail()

beforeEach(() => window.history.replaceState(null, '', '/?workspace=device&device_id=' + ids.box))

describe('换地方', () => {
  const units = [
    { unit_id: ids.unit, station_id: ids.station, name: '1 号塘' }, { unit_id: ids.otherUnit, station_id: ids.station, name: '2 号塘' }, { unit_id: 'far', station_id: ids.otherStation, name: '外基地塘' },
  ]
  const reads = (items: DeviceRow[]): Reply => path => path.startsWith('/collection/options') ? { units } : path === '/device-board' ? deviceBoard(items) : { change_id: 'c' }

  it('只列同基地的地方；结果不明时原样重发，时间也不变', async () => {
    let failed = false
    const view = setup((path, method, body) => {
      if (method === 'POST' && !failed) { failed = true; return refuse('HTTP_500', 500) }
      return reads([])(path, method, body)
    })
    render(<MoveBoxDialog {...view.props} detail={boxDetail()} />)
    expect(await screen.findByRole('radio', { name: '2 号塘' })).toBeChecked()
    expect(screen.getAllByRole('radio')).toHaveLength(1)
    expect(screen.queryByRole('button', { name: '有探头留在原处' })).not.toBeInTheDocument()
    click('换过去')
    expect(await screen.findByRole('alert')).toHaveTextContent('还不确定')
    expect(screen.getByRole('button', { name: '取消' })).toBeDisabled()
    await new Promise(resolve => setTimeout(resolve, 5))
    click('换过去')
    await waitFor(() => expect(view.onDone).toHaveBeenCalledWith('现在装在2 号塘'))
    const [first, second] = view.posts()
    expect(first[0]).toBe(`/collection/gateways/${ids.box}/deployment-moves`)
    expect(first[2]).toMatchObject({ target_unit_id: ids.otherUnit, expected: [{ kind: 'GATEWAY', id: ids.box, version: 3 }] })
    expect(second[2]).toEqual(first[2])
  })

  it('塘很多时能搜，已经选中的不因为搜别的不见；按回车不会提交', async () => {
    const view = setup(path => path.startsWith('/collection/options') ? { units: Array.from({ length: 20 }, (_, index) => ({ unit_id: 'u' + index, station_id: ids.station, name: `${20 - index} 号塘` })) } : deviceBoard([]))
    render(<MoveBoxDialog {...view.props} detail={boxDetail()} />)
    fireEvent.click(await screen.findByRole('radio', { name: '3 号塘' }))
    const names = () => screen.getAllByRole('radio').map(item => item.closest('label')!.textContent)
    expect(names().slice(0, 3)).toEqual(['1 号塘', '2 号塘', '3 号塘'])
    const search = screen.getByRole('searchbox', { name: '搜索塘或地块' })
    fireEvent.change(search, { target: { value: '15' } })
    expect(names()).toEqual(['3 号塘', '15 号塘'])
    expect(screen.getByRole('radio', { name: '3 号塘' })).toBeChecked()
    expect(fireEvent.keyDown(search, { key: 'Enter' })).toBe(false)
    expect(view.posts()).toHaveLength(0)
  })

  it('只带气象站的盒子可以直接装在基地上；带水质探头的没有这一项', async () => {
    const base_target = { station_id: ids.station, station_name: '示例基地' }
    const view = setup((path, method, body) => path.startsWith('/collection/options') ? { units, base_target } : reads([])(path, method, body))
    const first = render(<MoveBoxDialog {...view.props} detail={boxDetail({ probes: [probeDetail({ use_kind: 'WEATHER' })] })} />)
    await pick(/^基地气象站/)
    click('换过去')
    await waitFor(() => expect(view.onDone).toHaveBeenCalledWith('现在装在基地气象站'))
    expect(view.posts()[0][2]).toMatchObject({ target_station_id: ids.station })
    expect(view.posts()[0][2]).not.toHaveProperty('target_unit_id')
    first.unmount()
    render(<MoveBoxDialog {...view.props} detail={boxDetail()} />)
    await screen.findByRole('radio', { name: '2 号塘' })
    expect(screen.queryByRole('radio', { name: /基地气象站/ })).toBeNull()
  })

  it('原处还有别的盒子时，可以让探头留在原处', async () => {
    const view = setup(reads([boxRow(), otherBox(), probe]))
    render(<MoveBoxDialog {...view.props} detail={boxDetail()} />)
    fireEvent.click(await screen.findByRole('button', { name: '有探头留在原处' }))
    expect(screen.getByRole('checkbox', { name: /水质探头/ })).toBeEnabled()
    expect(view.posts()).toHaveLength(0)
  })
})

describe('拆回或报废', () => {
  it('写明几只探头会停止读数；报废再确认一次', async () => {
    const view = setup(() => ({ change_id: 'c', closed_alerts: 0, quarantined: true }))
    render(<RetireBoxDialog {...view.props} detail={boxDetail()} />)
    expect(screen.getByText(/1 只探头会停止读数/)).toBeInTheDocument()
    await pick(/^报废/)
    click('报废')
    expect(view.posts()).toHaveLength(0)
    // 同一个位置连点两下也不能报废
    expect(screen.getByRole('button', { name: '确认报废' })).toBeDisabled()
    fireEvent.click(screen.getByRole('checkbox', { name: '我知道报废后不能恢复' }))
    click('确认报废')
    await waitFor(() => expect(view.onDone).toHaveBeenCalledWith('已报废'))
    expect(view.posts()[0][0]).toBe(`/collection/gateways/${ids.box}/scraps`)
  })

  it('拆回时碰到别人刚改过：重读版本再交', async () => {
    const fresh = boxDetail({ box: { ...boxDetail().box, expected: [{ kind: 'GATEWAY', id: ids.box, version: 4 }] } })
    const view = setup((_path, method, body) => method === 'GET' ? fresh : (body.expected as Array<{ version: number }>)[0].version === 3 ? refuse('VERSION_CONFLICT') : { change_id: 'c', closed_alerts: 0, quarantined: false })
    render(<RetireBoxDialog {...view.props} detail={boxDetail()} />)
    click('拆回')
    expect(await screen.findByRole('alert')).toHaveTextContent('别人刚改过')
    click('拆回')
    await waitFor(() => expect(view.onDone).toHaveBeenCalled())
    expect(view.posts().map(call => call[0])).toEqual(Array(2).fill(`/collection/gateways/${ids.box}/detachments`))
  })
})

it('取下探头：二选一原因，不问时间', async () => {
  const view = setup(() => ({ change_id: 'c', boxes: [{ gateway_id: ids.box, saved: true, pending_reason: null }] }))
  render(<RemoveProbeDialog {...view.props} detail={boxDetail()} probe={probe} />)
  expect(screen.getByRole('button', { name: '取下' })).toBeDisabled()
  expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
  expect(screen.getByText(/取下后不能撤销/)).toBeInTheDocument()
  await pick(/^坏了/)
  click('取下')
  await waitFor(() => expect(view.onDone).toHaveBeenCalledWith('已经取下', { pending: false }))
  expect(view.posts()[0]).toEqual([`/collection/sensor-assets/${ids.probe}/removals`, 'POST', { client_command_id: expect.any(String), reason_code: 'BROKEN', reason: '坏了', expected: probe.expected }])
})

describe('换到别的盒子', () => {
  const there = (probes: BoxDetail['probes']) => boxDetail({ box: { ...boxDetail().box, ...otherBox(), gateway_code: 'GW-TEST-2', gateway_version: 8 } as BoxDetail['box'], probes })
  const reads = (target: BoxDetail): Reply => (path, method) => method === 'POST' ? { change_id: 'c', boxes: [{ gateway_id: ids.box, saved: false, pending_reason: '盒子离线' }] }
    : path === '/device-board' ? deviceBoard([boxRow(), otherBox(), boxRow('OFFLINE'), boxRow('NOT_INSTALLED'), otherBox({ device_id: 'far', gateway_id: 'far', name: '外基地盒子', station_id: ids.otherStation })]) : target

  it('只列同基地在线的盒子；默认保持原来的地址；设置没存上时说上线后会收到', async () => {
    const view = setup(reads(there([])))
    render(<MoveProbeDialog {...view.props} detail={boxDetail()} probe={probe} />)
    expect(await screen.findByRole('radio', { name: /二号盒子/ })).toBeChecked()
    expect(screen.getAllByRole('radio')).toHaveLength(1)
    await waitFor(() => expect(screen.getByRole('button', { name: '换过去' })).toBeEnabled())
    click('换过去')
    await waitFor(() => expect(view.onDone).toHaveBeenCalledWith('已经换好，盒子上线后会收到新设置', { pending: true }))
    const body = view.posts()[0][2]
    expect(body).toMatchObject({ target_gateway_id: ids.otherBox })
    expect(body).not.toHaveProperty('target_modbus_address')
    expect(body!.expected).toContainEqual({ kind: 'GATEWAY', id: ids.otherBox, version: 8 })
  })

  it('装在基地上的盒子只给气象站换', async () => {
    const answer = reads(there([]))
    const view = setup((path, method, body) => path === '/device-board' ? deviceBoard([boxRow(), otherBox({ place: 'STATION', unit_id: null, unit_name: '基地气象站' })]) : answer(path, method, body))
    const first = render(<MoveProbeDialog {...view.props} detail={boxDetail()} probe={probe} />)
    expect(await screen.findByText('这个基地没有别的在线盒子。')).toBeVisible()
    first.unmount()
    render(<MoveProbeDialog {...view.props} detail={boxDetail()} probe={probeDetail({ use_kind: 'WEATHER' })} />)
    expect(await screen.findByRole('radio', { name: /二号盒子/ })).toBeChecked()
  })

  it.each([['没有权限存盒子设置，请联系公司负责人。', '没有权限存盒子设置'], ['', '还没有收到过设置']])('那台盒子还没有设置：有服务端的原因就用原因（%s）', async (message, shown) => {
    const answer = reads(there([]))
    const view = setup((path, method, body) => method === 'POST' ? Object.assign(new Error(message), { reasonCode: 'COLLECTION_BUS_UNPROVEN', status: 409 }) : answer(path, method, body))
    render(<MoveProbeDialog {...view.props} detail={boxDetail()} probe={probe} />)
    await waitFor(() => expect(screen.getByRole('button', { name: '换过去' })).toBeEnabled())
    click('换过去')
    expect(await screen.findByRole('alert')).toHaveTextContent(shown)
  })

  it('换好了但没收到回应：这只探头自己已经在那台盒子上，不提示地址被占', async () => {
    let target = there([]), posted = 0
    const view = setup((path, method, body) => {
      if (method === 'POST' && posted++ === 0) { target = there([probe]); return refuse('HTTP_500', 500) }
      return reads(target)(path, method, body)
    })
    render(<MoveProbeDialog {...view.props} detail={boxDetail()} probe={probe} />)
    await waitFor(() => expect(screen.getByRole('button', { name: '换过去' })).toBeEnabled())
    click('换过去')
    expect(await screen.findByRole('alert')).toHaveTextContent('还不确定')
    await new Promise(resolve => setTimeout(resolve, 20))
    expect(screen.queryByRole('note')).not.toBeInTheDocument()
    click('换过去')
    await waitFor(() => expect(view.onDone).toHaveBeenCalled())
  })

  it('每一路都占了这个地址：给一个空地址，改好再换', async () => {
    const view = setup(reads(there([probeDetail({ device_id: 'p8', address: 1 }), probeDetail({ device_id: 'p9', address: 2 })])))
    render(<MoveProbeDialog {...view.props} detail={boxDetail()} probe={probe} />)
    expect(await screen.findByRole('note')).toHaveTextContent('先把这只探头的地址改成 3')
    fireEvent.change(screen.getByLabelText('改好的地址'), { target: { value: '2' } })
    click('地址改好了，换过去')
    expect(await screen.findByRole('alert')).toHaveTextContent('也有探头了')
    fireEvent.change(screen.getByLabelText('改好的地址'), { target: { value: '3' } })
    click('地址改好了，换过去')
    await waitFor(() => expect(view.onDone).toHaveBeenCalled())
    expect(view.posts()[0][2]).toMatchObject({ target_bus_id: 'rs485-1', target_modbus_address: 3 })
  })
})

describe('换一台新盒子', () => {
  const spare = boxRow('NOT_INSTALLED', { name: '备用盒子' })
  const step = (code: Replacement['steps'][number]['code'], label: string, done: boolean) => ({ code, label, done })
  const progress = (state: Replacement['state'], moved: boolean, blocked: Replacement['blocked'] = null): Replacement => ({
    replacement_id: 'r1', state, old_gateway_id: ids.box, new_gateway_id: spare.gateway_id, blocked, pending_reason: state === 'DONE' ? '盒子离线' : null, steps: [step('PLACE', '装到原来的地方', true), step('MOVE_PROBES', '搬探头', moved)],
  })

  it('列同基地没装的和全新的；显示步骤，接着做到完；维修单选了报废的旧盒子直接报废', async () => {
    const view = setup((path, method) => method === 'GET' ? deviceBoard([boxRow(), otherBox(), spare, boxRow('NOT_INSTALLED', { device_id: 'far', gateway_id: 'far', station_id: ids.otherStation })])
      : path.endsWith('/continue') ? progress('DONE', true) : progress('OPEN', false, { code: 'X', text: '新盒子还没收到设置' }))
    render(<ReplaceBoxDialog {...view.props} detail={boxDetail()} order={workOrder({ resolution: 'RETIRED', status: 'DONE' })} />)
    await pick(/备用盒子/)
    expect(screen.getAllByRole('radio')).toHaveLength(2)
    expect(screen.getByRole('radio', { name: /接一台全新的/ })).toBeInTheDocument()
    expect(screen.getByText('旧盒子会报废，不能恢复。')).toBeInTheDocument()
    click('换上')
    expect(await screen.findByText('换成 备用盒子。旧盒子会报废，不能恢复。')).toBeInTheDocument()
    expect(await screen.findByRole('list', { name: '换盒进度' })).toHaveTextContent('搬探头还没做')
    expect(screen.getByRole('note')).toHaveTextContent('新盒子还没收到设置')
    expect(view.posts()[0][2]).toMatchObject({ old_gateway_id: ids.box, new_gateway_id: spare.gateway_id, old_disposition: 'SCRAPPED', order_id: ids.order })
    click('接着做')
    fireEvent.click(await screen.findByRole('button', { name: '看新盒子' }))
    expect(view.onDone).toHaveBeenCalledWith('换好了，探头和设置已搬到新盒子，盒子上线后会收到新设置', { pending: true })
    expect(new URLSearchParams(window.location.search).get('device_id')).toBe(spare.gateway_id)
  })

  it('上次没换完：打开就是进度，能接着做', async () => {
    const view = setup(path => path === '/device-board' ? deviceBoard([boxRow(), spare]) : progress('OPEN', true))
    render(<ReplaceBoxDialog {...view.props} detail={boxDetail({ box: { ...boxDetail().box, replacement_id: 'r1' } })} />)
    expect(await screen.findByRole('button', { name: '接着做' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '不换了' })).not.toBeInTheDocument()
  })

  it('接不下去的：说清原因；取消之前列出探头各在哪台，取消以后说新盒子留在哪', async () => {
    const stuck = { ...progress('OPEN', true), pending_reason: '新盒子已经拆回，这次换新接不下去。', can_cancel: true, probes: { new: ['溶解氧探头'], old: ['水温探头'] }, new_place: '二号塘' }
    const view = setup((path, method) => path === '/device-board' ? deviceBoard([boxRow(), spare]) : method === 'GET' ? stuck : { ...stuck, state: 'CANCELLED', pending_reason: null })
    render(<ReplaceBoxDialog {...view.props} detail={boxDetail({ box: { ...boxDetail().box, replacement_id: 'r1' } })} />)
    expect(await screen.findByRole('note')).toHaveTextContent('这次换新接不下去')
    click('不换了')
    expect(view.posts()).toHaveLength(0)
    const asked = screen.getByRole('alertdialog')
    expect(asked).toHaveTextContent('已经在新盒子上：溶解氧探头')
    expect(asked).toHaveTextContent('还在旧盒子上：水温探头')
    click('确定不换')
    await waitFor(() => expect(view.onDone).toHaveBeenCalledWith('已取消。新盒子留在二号塘', { pending: false }))
  })

  it('接一台全新的：带上旧盒子和维修单去加盒子', async () => {
    const view = setup(() => deviceBoard([boxRow()]))
    render(<ReplaceBoxDialog {...view.props} detail={boxDetail()} order={workOrder({ resolution: 'RETIRED' })} />)
    await waitFor(() => expect(screen.getByRole('radio', { name: /接一台全新的/ })).toBeChecked())
    click('下一步')
    expect(Object.fromEntries(new URLSearchParams(window.location.search))).toEqual({ workspace: 'add-box', station_id: ids.station, unit_id: ids.unit, replace: ids.box, old_disposition: 'SCRAPPED', order_id: ids.order })
    expect(view.posts()).toHaveLength(0)
  })
})
