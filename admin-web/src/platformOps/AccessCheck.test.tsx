// 接入排查：断在哪一段、按钮跟 actions 走、要确认的再确认、结果不明原样重发。
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { PlatformGateway } from '../devices/devices.api'
import { ids } from '../test/devicesMock'
import { platformGateway, platformGateways, platformRequest, requestId } from '../test/platformOpsMock'
import { AccessCheck } from './AccessCheck'

const api = vi.hoisted(() => ({ mode: 'api', read: vi.fn(), mutate: vi.fn() }))
vi.mock('../api', () => ({ adminApi: api }))
let items: PlatformGateway[], next: string | null
const failure = (reasonCode: string, status: number) => Object.assign(new Error('服务端的话'), { reasonCode, status })
beforeEach(() => {
  items = platformGateways(); next = null
  window.history.replaceState(null, '', '/?workspace=access-check')
  api.read.mockReset().mockImplementation(async () => ({ items, next_cursor: next }))
  api.mutate.mockReset().mockImplementation(async (_path, _method, body) => ({ action: body.action, request_id: null, session_id: null, gateway: items.find(item => _path.includes(item.gateway_id)) }))
})
const card = async (name: string) => within(await screen.findByRole('region', { name }))
const press = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }))
const more = async (name: string, item: string) => { fireEvent.click((await card(name)).getByRole('button', { name: '更多：' + name })); fireEvent.click(screen.getByRole('menuitem', { name: item })) }
const menu = async (name: string) => { const own = await card(name); fireEvent.click(own.getByRole('button', { name: '更多：' + name })); return own.getAllByRole('menuitem').map(item => item.textContent) }
const reason = (value = '现场换了板子') => fireEvent.change(screen.getByLabelText(/原因/), { target: { value } })
const search = (value: string) => fireEvent.change(screen.getByRole('searchbox'), { target: { value } })
const lastRead = () => { const [path, query = ''] = (api.read.mock.lastCall![0] as string).split('?'); return [path, Object.fromEntries(new URLSearchParams(query))] }

it('三段标出断在哪；普通离线先看电源和网络，程序没写完的才要插电脑', async () => {
  render(<AccessCheck />)
  const offline = await card('3 号塘的盒子')
  const stages = offline.getAllByRole('listitem')
  expect(stages.map(item => item.dataset.state)).toEqual(['done', 'stopped', 'todo'])
  expect(stages[1]).toHaveTextContent('断在这里')
  expect(offline.getByText('先看电源和网络')).toBeInTheDocument()
  expect(offline.queryByText(/插电脑/)).not.toBeInTheDocument()
  const half = await card('装到一半的盒子')
  expect(half.getAllByRole('listitem')[0].dataset.state).toBe('stopped')
  expect(half.getByText('要到现场插电脑处理')).toBeInTheDocument()
  // 后端给了 RESTART_INSTALL，这里不显示：点了会把安装记到平台人员名下
  expect(half.getAllByRole('button').map(item => item.textContent)).toEqual(['看盒子'])
  expect((await card('正常的盒子')).getByText('停用旧版登记后才能隔离')).toBeInTheDocument()
})

it('以前有一条没换成凭据的申请，原密码照常能用：离线仍先看电源和网络', async () => {
  items = [platformGateway({ requests: [platformRequest({ status: 'FAILED', maintenance_required: true })] })]
  render(<AccessCheck />)
  const own = await card('3 号塘的盒子')
  expect(own.getByText('先看电源和网络')).toBeInTheDocument()
  expect(own.queryByText(/插电脑/)).not.toBeInTheDocument()
})

it('凭据已撤销的写接入已撤销，不写离线；没装完、没有凭据的照旧', async () => {
  items = [platformGateway({ credential_state: 'REVOKED', credential_expires_at: null }), platformGateways()[0]]
  render(<AccessCheck />)
  const own = await card('3 号塘的盒子')
  expect(own.getByText('接入已撤销')).toBeInTheDocument()
  expect(own.queryByText('离线')).not.toBeInTheDocument(); expect(own.queryByText('先看电源和网络')).not.toBeInTheDocument()
  const half = await card('装到一半的盒子')
  expect(half.getByText('安装中')).toBeInTheDocument(); expect(half.queryByText('接入已撤销')).not.toBeInTheDocument()
})

it('按钮只看 actions', async () => {
  items = [platformGateway({ name: '甲', auth_status: 'QUARANTINED', problem: null, actions: ['RELEASE'] }), platformGateway({ gateway_id: ids.otherBox, name: '乙', auth_status: 'REVOKED', problem: null, credential_state: 'REVOKED', credential_expires_at: null, actions: [] }), platformGateways()[2]]
  render(<AccessCheck />)
  expect(await menu('甲')).toEqual(['解除隔离'])
  const gone = await card('乙')
  expect(gone.getByText('接入已撤销')).toBeInTheDocument()
  expect(gone.queryByText(/到期/)).not.toBeInTheDocument()
  expect(gone.getAllByRole('button').map(item => item.textContent)).toEqual(['看盒子'])
  expect((await card('正常的盒子')).getByRole('button', { name: /延长一年/ })).toBeInTheDocument()
  expect(await menu('正常的盒子')).toEqual(['申请记录', '停用旧版登记', '撤销接入'])
})

it('查任意公司的盒子：记在地址栏，从地址栏带来的直接查，一页一页翻', async () => {
  window.history.replaceState(null, '', '/?workspace=access-check&q=SN-TEST-3'); next = ids.box
  render(<AccessCheck />)
  expect(screen.getByRole('searchbox')).toHaveValue('SN-TEST-3')
  await card('3 号塘的盒子')
  expect(lastRead()).toEqual(['/device-platform/gateways', { q: 'SN-TEST-3', limit: '20' }])
  items = [platformGateway({ gateway_id: ids.station, name: '下一页的盒子' })]; next = null
  press('下一页')
  await card('下一页的盒子')
  expect(screen.queryByRole('region', { name: '3 号塘的盒子' })).not.toBeInTheDocument()
  expect(lastRead()).toEqual(['/device-platform/gateways', { q: 'SN-TEST-3', limit: '20', cursor: ids.box }])
  search(' 甲塘 ')
  await waitFor(() => expect(lastRead()).toEqual(['/device-platform/gateways', { q: '甲塘', limit: '20' }]))
  expect(new URLSearchParams(window.location.search).get('q')).toBe('甲塘')
})

it('没搜时只列没装完和离线的，可以看全部；搜的时候找所有盒子，也可以只看有问题的', async () => {
  render(<AccessCheck />); await card('3 号塘的盒子')
  expect(lastRead()[1]).toEqual({ limit: '20' })
  expect(screen.getByRole('radio', { name: '没装完和离线' })).toBeChecked()
  fireEvent.click(screen.getByRole('radio', { name: '全部' }))
  await waitFor(() => expect(lastRead()[1]).toEqual({ limit: '20', problem: 'false' }))
  press('清空筛选')
  await waitFor(() => expect(lastRead()[1]).toEqual({ limit: '20' }))
  search('甲塘')
  expect(screen.getByRole('radio', { name: '全部' })).toBeChecked()
  await waitFor(() => expect(lastRead()[1]).toEqual({ q: '甲塘', limit: '20' }))
  fireEvent.click(screen.getByRole('radio', { name: '没装完和离线' }))
  await waitFor(() => expect(lastRead()[1]).toEqual({ q: '甲塘', limit: '20', problem: 'true' }))
})

it('正在填原因时名单换了内容，填的还在', async () => {
  render(<AccessCheck />); await card('3 号塘的盒子')
  items = [platformGateway({ gateway_id: ids.station, name: '别的盒子' })]
  search('别的')
  await more('3 号塘的盒子', '撤销接入'); reason('现场已拆')
  await screen.findByRole('region', { name: '别的盒子', hidden: true })
  expect(screen.getByLabelText(/原因/)).toHaveValue('现场已拆')
  expect(screen.getByText(/\/ 3 号塘的盒子 \//)).toBeInTheDocument()
})

it('先发出的查询晚回来，不盖掉后一次的', async () => {
  render(<AccessCheck />); await card('3 号塘的盒子')
  let late: (value: unknown) => void = () => {}
  api.read.mockImplementationOnce(() => new Promise(resolve => { late = resolve })).mockImplementationOnce(async () => ({ items: [platformGateway({ name: '后查的' })], next_cursor: null }))
  const before = api.read.mock.calls.length
  search('先查'); await waitFor(() => expect(api.read).toHaveBeenCalledTimes(before + 1)); search('后查')
  await card('后查的')
  await act(async () => late({ items: [platformGateway({ name: '先查的' })], next_cursor: null }))
  expect(screen.queryByRole('region', { name: '先查的' })).not.toBeInTheDocument()
})

it('看盒子：换到那家公司', async () => {
  render(<AccessCheck />)
  fireEvent.click((await card('3 号塘的盒子')).getByRole('button', { name: /看盒子/ }))
  const query = new URLSearchParams(window.location.search)
  expect([query.get('workspace'), query.get('company_id'), query.get('device_id')]).toEqual(['device', ids.otherOrg, ids.box])
})

it.each([['隔离', 'QUARANTINE', '隔离后盒子连不上平台，解除后恢复'], ['解除隔离', 'RELEASE', '解除后盒子可以重新连上平台'], ['撤销接入', 'REVOKE', '撤销后这台盒子不能再接入平台']])('%s：先填原因，再确认一次才提交', async (label, action, warning) => {
  items = [platformGateway({ actions: ['QUARANTINE', 'RELEASE', 'REVOKE'] })]
  render(<AccessCheck />)
  await more('3 号塘的盒子', label)
  expect(screen.getByRole('button', { name: '下一步' })).toBeDisabled()
  const place = '另一家公司 / 示例基地 / 3 号塘的盒子 / 机身编号 SN-TEST-3'
  expect(screen.getByText(place)).toBeInTheDocument()
  reason(); press('下一步')
  expect(screen.getByText(place)).toBeInTheDocument()
  expect(screen.getByText(new RegExp(warning))).toBeInTheDocument()
  expect(api.mutate).not.toHaveBeenCalled()
  expect(screen.getByRole('button', { name: '确认' + label })).toBeDisabled()
  fireEvent.click(screen.getByRole('checkbox')); press('确认' + label)
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(api.mutate).toHaveBeenCalledExactlyOnceWith(`/device-platform/gateways/${ids.box}/actions`, 'POST', { action, version: 7, reason: '现场换了板子' }, { version: 7, idempotencyKey: expect.any(String) })
})

const revoke = (over = {}) => platformRequest({ action: 'REVOKE', status: 'FAILED', can_approve: false, ...over })
const applied = { status: 'APPLIED', can_approve: false } as const
it.each([
  ['撤销没做成', [revoke()], true], ['没做成以后又换过凭据', [platformRequest(applied), revoke()], false], ['后来撤销做成了', [revoke(applied), revoke()], false], ['撤销申请取消了', [revoke({ status: 'CANCELLED' })], false], ['换凭据没做成', [revoke({ action: 'ROTATE' })], false],
])('解除隔离（%s）', async (_, requests, warned) => {
  items = [platformGateway({ name: '甲', auth_status: 'QUARANTINED', requests, actions: ['RELEASE', 'REVOKE'] })]
  render(<AccessCheck />)
  await more('甲', '解除隔离')
  reason(); press('下一步')
  expect(screen.getByText(/解除后盒子可以重新连上平台/)).toBeInTheDocument()
  expect(screen.queryByText(/上次撤销接入没做成/) !== null).toBe(warned)
})

it('批准别人提的解除隔离：撤销没做成时一样提醒', async () => {
  items = [platformGateway({ name: '甲', auth_status: 'QUARANTINED', requests: [platformRequest({ kind: 'RELEASE', action: 'RELEASE' }), revoke()], actions: ['APPROVE'] })]
  render(<AccessCheck />)
  await more('甲', '申请记录')
  press('批准'); reason('已核对'); press('下一步')
  expect(screen.getByText(/上次撤销接入没做成/)).toBeInTheDocument()
})

it('批准带申请编号和那条申请的版本；做完换成新的一行', async () => {
  const last = platformGateways()[2], done = platformGateway({ ...last, requests: [platformRequest({ status: 'APPLIED', can_approve: false })], actions: ['EXTEND'] })
  api.mutate.mockResolvedValue({ action: 'APPROVE', request_id: requestId, session_id: null, gateway: done })
  render(<AccessCheck />)
  await more('正常的盒子', '申请记录')
  press('批准'); reason('已核对'); press('批准')
  await waitFor(() => expect(api.mutate).toHaveBeenCalledTimes(1))
  expect(api.mutate.mock.calls[0][2]).toEqual({ action: 'APPROVE', version: 2, reason: '已核对', request_id: requestId })
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect((await card('正常的盒子')).getByRole('status')).toHaveTextContent('已批准')
  expect(await menu('正常的盒子')).toEqual(['申请记录'])
})

it.each([['REVOKE', /撤销后这台盒子不能再接入平台/], ['RELEASE', /解除后盒子可以重新连上平台/]] as const)('批准一条 %s 申请：和直接做一样写明后果，再确认一次', async (action, warning) => {
  items = [platformGateway({ name: '甲', requests: [platformRequest({ action })], actions: ['APPROVE'] })]
  render(<AccessCheck />)
  await more('甲', '申请记录')
  press('批准'); reason('已核对'); press('下一步')
  expect(screen.getByText(warning)).toBeInTheDocument()
  expect(api.mutate).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('checkbox')); press('确认批准申请')
  await waitFor(() => expect(api.mutate).toHaveBeenCalledTimes(1))
  expect(api.mutate.mock.calls[0][2]).toMatchObject({ action: 'APPROVE', version: 2, request_id: requestId })
})

it('取消申请带那条申请的编号和版本', async () => {
  items = [platformGateway({ name: '甲', requests: [platformRequest({ can_cancel: true })], actions: ['CANCEL_REQUEST'] })]
  render(<AccessCheck />)
  await more('甲', '申请记录')
  press('取消申请'); reason('不用了'); press('取消申请')
  await waitFor(() => expect(api.mutate).toHaveBeenCalledTimes(1))
  expect(api.mutate.mock.calls[0][2]).toEqual({ action: 'CANCEL_REQUEST', version: 2, reason: '不用了', request_id: requestId })
})

it('关掉出错的弹窗后晚到的重读，不盖掉后来做成的', async () => {
  api.mutate.mockRejectedValueOnce(failure('STATE_TRANSITION_INVALID', 409))
  render(<AccessCheck />)
  const extend = async () => { fireEvent.click((await card('正常的盒子')).getByRole('button', { name: /延长一年/ })); reason(); press('延长一年') }
  await extend(); await screen.findByRole('alert')
  let late: (value: unknown) => void = () => {}
  api.read.mockImplementationOnce(() => new Promise(resolve => { late = resolve }))
  press('取消')
  api.mutate.mockResolvedValueOnce({ action: 'EXTEND', request_id: null, session_id: null, gateway: { ...platformGateways()[2], version: 8, actions: [] } })
  await extend(); await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  await act(async () => late({ items: [platformGateways()[2]], next_cursor: null }))
  expect((await card('正常的盒子')).queryByRole('button', { name: /延长一年/ })).not.toBeInTheDocument()
})

it('结果不明：锁住内容，用同一个编号原样重发', async () => {
  api.mutate.mockRejectedValueOnce(failure('NETWORK_UNAVAILABLE', 0))
  render(<AccessCheck />)
  fireEvent.click((await card('正常的盒子')).getByRole('button', { name: /延长一年/ }))
  reason(); press('延长一年')
  await screen.findByRole('alert')
  expect(screen.getByLabelText(/原因/)).toBeDisabled()
  press('延长一年')
  await waitFor(() => expect(api.mutate).toHaveBeenCalledTimes(2))
  expect(api.mutate.mock.calls[1]).toEqual(api.mutate.mock.calls[0])
})

it('版本冲突：重读这一台，再点用新版本；已经不能做的不让再点', async () => {
  api.mutate.mockRejectedValueOnce(failure('VERSION_CONFLICT', 409))
  render(<AccessCheck />)
  fireEvent.click((await card('正常的盒子')).getByRole('button', { name: /延长一年/ }))
  api.read.mockImplementation(async () => ({ items: [{ ...platformGateways()[2], version: 9 }], next_cursor: null }))
  reason(); press('延长一年')
  await screen.findByText('别人刚改过，请再试一次。')
  expect(api.read).toHaveBeenLastCalledWith('/device-platform/gateways?q=' + ids.twoBusBox)
  press('延长一年')
  await waitFor(() => expect(api.mutate).toHaveBeenCalledTimes(2))
  expect(api.mutate.mock.calls[1][2].version).toBe(9)
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  fireEvent.click((await card('正常的盒子')).getByRole('button', { name: /延长一年/ }))
  api.mutate.mockRejectedValueOnce(failure('VERSION_CONFLICT', 409))
  api.read.mockImplementation(async () => ({ items: [{ ...platformGateways()[2], actions: [] }], next_cursor: null }))
  reason(); press('延长一年')
  await screen.findByText('别人刚改过，请再试一次。')
  expect(screen.getByRole('button', { name: '延长一年' })).toBeDisabled()
})

it('凭据到期：不写离线，延长一年后显示新到期日；做不了时直接显示后端给的原因', async () => {
  const expired = platformGateway({ credential_state: 'EXPIRED', credential_expires_at: '2026-12-10T02:00:00Z', actions: ['EXTEND'] })
  items = [expired]
  api.mutate.mockRejectedValueOnce(Object.assign(new Error('这台盒子现在不能做这个操作，请刷新。'), { reasonCode: 'STATE_TRANSITION_INVALID', status: 409 }))
    .mockResolvedValueOnce({ action: 'EXTEND', request_id: null, session_id: null, gateway: { ...expired, version: 8, credential_state: 'OK', credential_expires_at: '2027-12-17T02:00:00Z', actions: [] } })
  render(<AccessCheck />)
  const own = await card('3 号塘的盒子')
  expect(own.getByText('接入凭据 2026 年 12 月 10 日已到期')).toBeInTheDocument()
  expect(own.queryByText('离线')).not.toBeInTheDocument(); expect(own.queryByText('先看电源和网络')).not.toBeInTheDocument()
  fireEvent.click(own.getByRole('button', { name: /延长一年/ }))
  expect(api.mutate).not.toHaveBeenCalled()
  reason('现场还在用'); press('延长一年')
  expect(await screen.findByRole('alert')).toHaveTextContent('这台盒子现在不能做这个操作，请刷新。')
  press('延长一年')
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(api.mutate.mock.calls[1][2]).toEqual({ action: 'EXTEND', version: 7, reason: '现场还在用' })
  const status = (await card('3 号塘的盒子')).getByRole('status')
  expect(status.textContent).toBe('已延长到 2027 年 12 月 17 日')
  const calm = async () => { const now = await card('3 号塘的盒子'); expect(now.queryByText('离线')).not.toBeInTheDocument(); expect(now.queryByText('先看电源和网络')).not.toBeInTheDocument() }
  await calm()
  // 还没连回来时重查也不叫人看电源；联系上以后再断的照常说
  const extended = { ...expired, version: 8, credential_state: 'OK' as const, credential_expires_at: '2027-12-17T02:00:00Z', actions: [] }
  items = [extended]; search('SN'); await waitFor(() => expect(lastRead()[1]).toMatchObject({ q: 'SN' })); await calm()
  expect((await card('3 号塘的盒子')).getByText('接入凭据 2027 年 12 月 17 日到期')).toBeInTheDocument()
  items = [{ ...extended, last_contact_at: '2026-12-17T03:00:00Z' }]; search('SN-TEST')
  expect(await screen.findByText('先看电源和网络')).toBeInTheDocument()
})
