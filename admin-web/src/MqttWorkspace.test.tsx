import {renderPond as render,testPondQuery,testUnit} from './test/pondScope'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import MqttWorkspace from './MqttWorkspace'
import type { Gateway, Station } from './types'
const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read, mutate } }))
const station: Station = { id: 'station-a', code: 'A', name: '阳江基地', organization: '华海', status: 'ACTIVE', source: 'ADMIN_MANAGED', freshness: '', gatewayCount: 1, sensorCount: 1 }
const gateway: Gateway = { id: 'gw-a', stationId: 'station-a', code: 'GW01', name: '鱼塘网关', stationCode: 'A', serialNo: '', status: '正常', firmware: '', lastSeen: '', source: 'ADMIN_MANAGED' }
const roles = ['PLATFORM_SUPER_ADMIN']
const snapshot = {unit_id:testUnit, identities: [], requests: [], actions: { request: true }, deployment_ready: false, endpoint: null }
beforeEach(() => { read.mockReset().mockResolvedValue(snapshot); mutate.mockReset().mockResolvedValue({}) })
function page(role = roles) { return render(<MqttWorkspace station={station} gateways={[gateway, { ...gateway, id: 'other', stationId: 'station-b', name: '其他基地网关' }]} roles={role} />) }
async function fill() { await screen.findByLabelText(/^选择网关/); fireEvent.change(screen.getByLabelText(/^选择网关/), { target: { value: 'gw-a' } }); fireEvent.change(screen.getByLabelText(/^申请原因/), { target: { value: '首台网关联调' } }) }
it('精简时区说明后保留秒和未知时间保护', async () => {
  read.mockResolvedValue({ ...snapshot, identities: [{ gateway_id: 'gw-a', gateway_code: 'GW01', node_id: 'node-1', status: 'ACTIVE', sync_status: 'SYNCED', credential_version: 7, expires_at: null, latest_received_at: '2026-11-08T04:34:56Z', latest_stored_at: 'invalid-time' }] })
  page()
  expect(await screen.findByText(/12:34:56/)).toBeVisible()
  expect(screen.getAllByText('尚未获取')).toHaveLength(2)
  expect(screen.queryByText(/北京时间|UTC\+8/)).not.toBeInTheDocument()
  expect(mutate).not.toHaveBeenCalled()
})
it('直接管理模式不声称设备已经在线或等待第二人审批', async () => {
  read.mockResolvedValue({ ...snapshot, direct_management: true })
  mutate.mockResolvedValue({ status: 'APPROVED', review_policy: 'DIRECT_LOGIN' })
  page(); await fill()
  expect(screen.getByText(/直接管理已启用/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '提交申请' }))
  await screen.findByText(/操作已直接授权，无需额外审批/)
})
it('选择现有网关而非手填内部ID，明确未部署边界', async () => {
  page(); await fill()
  expect(screen.getByText(/消息接收服务尚未发布/)).toBeInTheDocument()
  expect(screen.queryByRole('option', { name: /其他基地/ })).not.toBeInTheDocument()
  expect(screen.queryByLabelText(/密码|基地 ID|节点 ID/)).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '提交申请' }))
  await screen.findByText(/申请已提交/)
  expect(mutate).toHaveBeenCalledWith(testPondQuery('/mqtt/requests'), 'POST', { station_id: 'station-a', gateway_id: 'gw-a', action: 'ENROLL', expected_version: 0, reason: '首台网关联调' }, { idempotencyKey: expect.any(String) })
})
it('未知提交结果重试复用幂等键，忙时阻止重复提交', async () => {
  let reject!: (e: Error) => void
  mutate.mockImplementationOnce(() => new Promise((_, no) => { reject = no }))
  page(); await fill(); fireEvent.click(screen.getByRole('button', { name: '提交申请' }))
  expect(screen.getByRole('button', { name: '正在提交…' })).toBeDisabled()
  await act(async () => reject(new Error('network')))
  await screen.findByRole('alert'); fireEvent.click(screen.getByRole('button', { name: '提交申请' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(2))
  expect(mutate.mock.calls[0][3]).toEqual(mutate.mock.calls[1][3])
})
it('切换基地不显示旧响应或旧表单', async () => {
  let resolve!: (v: unknown) => void
  read.mockImplementationOnce(() => new Promise(r => { resolve = r }))
  const { rerender } = page()
  rerender(<MqttWorkspace station={{ ...station, id: 'station-b', code: 'B', name: '桂林基地' }} gateways={[]} roles={roles} />)
  await screen.findByLabelText(/^选择网关/)
  await act(async () => resolve({ ...snapshot, identities: [{ gateway_id: 'old', gateway_code: '旧基地不可见', node_id: 'n', credential_version: 1, status: 'ACTIVE', sync_status: 'SYNCED' }] }))
  expect(screen.queryByText('旧基地不可见')).not.toBeInTheDocument()
  expect(screen.getByLabelText(/^申请原因/)).toHaveValue('')
  expect(read).toHaveBeenLastCalledWith(testPondQuery('/mqtt/stations/station-b'), expect.any(AbortSignal))
})
it('角色和服务器授权都必须允许才可申请', async () => {
  const { unmount } = page(['VIEWER']); await screen.findByText(/当前账号只能查看/); expect(screen.queryByLabelText(/^申请原因/)).not.toBeInTheDocument(); unmount()
  read.mockResolvedValue({ ...snapshot, actions: { request: false } }); page(); await screen.findByText(/当前账号只能查看/); expect(screen.queryByLabelText(/^申请原因/)).not.toBeInTheDocument()
})
it('加载失败可刷新，不显示假空记录', async () => {
  read.mockRejectedValueOnce(new Error('network')); page(); await screen.findByRole('alert')
  expect(screen.queryByText('暂无接入申请。')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '刷新接入状态' })); await screen.findByText('暂无接入申请。')
})
it('凭证有效不等于在线，轮换带实际版本且不暴露同步错误细节', async () => {
  read.mockResolvedValue({ ...snapshot, identities: [{ gateway_id: 'gw-a', gateway_code: 'GW01', node_id: 'node-1', status: 'ACTIVE', sync_status: 'FAILED', credential_version: 7, expires_at: null, last_sync_error: 'internal-secret-detail', latest_received_at: null, latest_stored_at: null }] })
  page(); await fill()
  expect(screen.getByText('凭证有效')).toBeInTheDocument()
  expect(screen.queryByText('在线')).not.toBeInTheDocument()
  expect(screen.queryByText('internal-secret-detail')).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('申请操作'), { target: { value: 'ROTATE' } })
  fireEvent.click(screen.getByRole('button', { name: '提交申请' }))
  await waitFor(() => expect(mutate).toHaveBeenCalled())
  expect(mutate.mock.calls[0][2]).toMatchObject({ action: 'ROTATE', expected_version: 7 })
})
it('变更申请内容会生成新的幂等键', async () => {
  mutate.mockRejectedValueOnce(new Error('network')); page(); await fill()
  fireEvent.click(screen.getByRole('button', { name: '提交申请' })); await screen.findByRole('alert')
  fireEvent.change(screen.getByLabelText(/^申请原因/), { target: { value: '不同的申请内容' } })
  fireEvent.click(screen.getByRole('button', { name: '提交申请' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(2))
  expect(mutate.mock.calls[0][3]).not.toEqual(mutate.mock.calls[1][3])
})
it('模块未配置显示明确说明而不是网络失败', async () => {
  read.mockRejectedValue({ reasonCode: 'ADMIN_CAPABILITY_DISABLED' }); page()
  expect(await screen.findByRole('alert')).toHaveTextContent('MQTT 管理模块尚未配置，请联系管理员。')
})
it('实际待审状态翻译为中文', async () => {
  read.mockResolvedValue({ ...snapshot, requests: [{ id: 'r1', gateway_id: 'gw-a', action: 'ENROLL', status: 'PENDING_REVIEW', created_at: '2026-09-07T00:00:00Z' }] }); page()
  expect(await screen.findByText('待审批')).toBeInTheDocument()
})
const pending = { id: 'request-1', gateway_id: 'gw-a', action: 'ENROLL', status: 'PENDING_REVIEW', created_at: '2026-09-07T00:00:00Z', version: 4, can_review: true, can_cancel: true }
async function reviewForm() {
  await screen.findByRole('button', { name: '审批' }); fireEvent.click(screen.getByRole('button', { name: '审批' }))
  fireEvent.change(screen.getByLabelText(/^审批意见/), { target: { value: '已核对现场设备' } })
}
it('审批权限以服务器逐行裁决，自审批禁止时不显示审批入口', async () => {
  read.mockResolvedValue({ ...snapshot, actions: { request: false, review: true }, requests: [{ ...pending, can_review: false }] })
  page(); await screen.findByText('待审批')
  expect(screen.queryByRole('button', { name: '审批' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '取消申请' })).toBeInTheDocument()
})
it('缺少服务器许可或版本时不显示审批和取消按钮', async () => {
  read.mockResolvedValue({ ...snapshot, requests: [{ ...pending, version: undefined }, { ...pending, id: 'r2', can_review: undefined, can_cancel: undefined }] })
  page(); await screen.findByText('申请编号：r2')
  expect(screen.queryByRole('button', { name: '审批' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '取消申请' })).not.toBeInTheDocument()
})
it('审批携带精确版本并重读服务器，不把批准显示为在线', async () => {
  read.mockResolvedValueOnce({ ...snapshot, requests: [pending] }).mockResolvedValue({ ...snapshot, requests: [{ ...pending, status: 'APPROVED', version: 5, can_review: false, can_cancel: false }] })
  page(); await reviewForm(); fireEvent.click(screen.getByRole('button', { name: '提交审批' }))
  expect(await screen.findByText('等待配置')).toBeInTheDocument()
  expect(mutate).toHaveBeenCalledWith(testPondQuery('/mqtt/requests/request-1/review'), 'POST', { decision: 'APPROVE', version: 4, note: '已核对现场设备' }, { version: 4, idempotencyKey: expect.any(String) })
  expect(screen.getByText(/审批已通过，等待配置/)).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '审批' })).not.toBeInTheDocument()
})
it('审批未知结果相同内容重试复用key，内容改变生成新key，忙时不能重复操作', async () => {
  let reject!: (e: Error) => void
  read.mockResolvedValue({ ...snapshot, requests: [pending] })
  mutate.mockImplementationOnce(() => new Promise((_, no) => { reject = no })).mockRejectedValueOnce(new Error('network'))
  page(); await reviewForm(); fireEvent.click(screen.getByRole('button', { name: '提交审批' }))
  expect(screen.getByRole('button', { name: '正在处理…' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '取消申请' })).toBeDisabled()
  await act(async () => reject(new Error('network')))
  fireEvent.click(await screen.findByRole('button', { name: '提交审批' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(2))
  await waitFor(() => expect(screen.getByRole('button', { name: '提交审批' })).toBeEnabled())
  expect(mutate.mock.calls[0][3]).toEqual(mutate.mock.calls[1][3])
  fireEvent.change(screen.getByLabelText('审批决定'), { target: { value: 'REJECT' } })
  fireEvent.click(screen.getByRole('button', { name: '提交审批' }))
  await screen.findByText('申请已拒绝。')
  expect(mutate.mock.calls[2][2]).toMatchObject({ decision: 'REJECT', version: 4 })
  expect(mutate.mock.calls[2][3].idempotencyKey).not.toBe(mutate.mock.calls[1][3].idempotencyKey)
})
it('取消要求明确确认，发送版本且未知结果不乐观改列表', async () => {
  read.mockResolvedValue({ ...snapshot, requests: [{ ...pending, can_review: false }] }); mutate.mockRejectedValueOnce(new Error('network'))
  page(); fireEvent.click(await screen.findByRole('button', { name: '取消申请' }))
  expect(mutate).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '确认取消申请' })); await screen.findByRole('alert')
  expect(screen.getByText('待审批')).toBeInTheDocument()
  expect(screen.queryByText('申请已取消。')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '确认取消申请' })); await screen.findByText('申请已取消。')
  expect(mutate.mock.calls[0]).toEqual([testPondQuery('/mqtt/requests/request-1/cancel'), 'POST', { version: 4 }, { version: 4, idempotencyKey: expect.any(String) }])
  expect(mutate.mock.calls[0][3]).toEqual(mutate.mock.calls[1][3])
})
it('切换基地清除审批意见并丢弃迟到的审批响应', async () => {
  let resolve!: (v: unknown) => void
  read.mockResolvedValueOnce({ ...snapshot, requests: [pending] }).mockResolvedValue(snapshot)
  mutate.mockImplementationOnce(() => new Promise(r => { resolve = r }))
  const { rerender } = page(); await reviewForm(); fireEvent.click(screen.getByRole('button', { name: '提交审批' }))
  rerender(<MqttWorkspace station={{ ...station, id: 'station-b', name: '桂林基地' }} gateways={[]} roles={roles} />)
  await screen.findByText('暂无接入申请。')
  await act(async () => resolve({}))
  expect(screen.queryByLabelText(/^审批意见/)).not.toBeInTheDocument()
  expect(screen.queryByText(/审批已通过/)).not.toBeInTheDocument()
  expect(read).toHaveBeenCalledTimes(2)
})
it('审批版本冲突保留未确认状态，刷新后采用新版本', async () => {
  read.mockResolvedValueOnce({ ...snapshot, requests: [pending] }).mockResolvedValue({ ...snapshot, requests: [{ ...pending, version: 5 }] })
  mutate.mockRejectedValueOnce({ reasonCode: 'VERSION_CONFLICT' })
  page(); await reviewForm(); fireEvent.click(screen.getByRole('button', { name: '提交审批' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('版本已变化')
  fireEvent.click(screen.getByRole('button', { name: '刷新接入状态' }))
  await screen.findByLabelText(/^审批意见/); fireEvent.click(screen.getByRole('button', { name: '提交审批' }))
  await screen.findByText(/审批已通过/)
  expect(mutate.mock.calls[1][2]).toMatchObject({ version: 5 })
})

it.each([
 ['PREPARING', '准备新凭证，保留原凭证'],
 ['WAITING_DEVICE', '等待设备保存并验证新凭证'],
 ['DEVICE_CONFIRMED', '设备已确认，等待服务端切换'],
 ['COMMITTED', '新凭证已生效，正在停用旧凭证'],
 ['COMPLETE', '设备迁移完成，旧凭证已停用'],
 ['EXPIRED', '迁移窗口已结束，原凭证保持原到期时间'],
])('凭据迁移 %s 显示对应设备阶段', async (migration_phase, text) => {
 read.mockResolvedValue({ ...snapshot, requests: [{ ...pending, action: 'ROTATE', status: 'APPLYING', migration_phase, can_review: false, can_cancel: false }] })
 page()
 expect(await screen.findByText(text)).toBeInTheDocument()
})
it('旧设备维护要求明确且不显示迁移完成', async () => {
 read.mockResolvedValue({ ...snapshot, requests: [{ ...pending, action: 'ROTATE', status: 'FAILED', maintenance_required: true }] })
 page()
 expect(await screen.findByText('需要先升级或现场维护，原凭证未更换')).toBeInTheDocument()
 expect(screen.queryByText('设备迁移完成，旧凭证已停用')).not.toBeInTheDocument()
})
it.each([true, false])('自然到期续期入口只服从服务端许可 %s', async can_renew => {
  read.mockResolvedValue({ ...snapshot, identities: [{ gateway_id: 'gw-a', gateway_code: 'GW01', node_id: 'node-a', status: 'REVOKED', sync_status: 'SYNCED', credential_version: 2, expires_at: '2026-10-01T00:00:00Z', latest_received_at: null, latest_stored_at: null, last_sync_error: null, can_renew }] })
  page(); await fill()
  const option = screen.getByRole('option', { name: can_renew ? '申请到期续期' : '申请轮换凭证' })
  expect(option).toHaveProperty('disabled', !can_renew)
  expect(screen.getByRole('option', { name: '申请撤销接入' })).toHaveProperty('disabled', !can_renew)
})

it.each(['ROTATE', 'REVOKE'])('服务端许可的自然到期身份可以实际提交 %s', async action => {
  read.mockResolvedValue({ ...snapshot, identities: [{ gateway_id: 'gw-a', gateway_code: 'GW01', node_id: 'node-a', status: 'REVOKED', sync_status: 'SYNCED', credential_version: 2, expires_at: '2026-10-01T00:00:00Z', latest_received_at: null, latest_stored_at: null, last_sync_error: null, can_renew: true }] })
  page(); await fill()
  fireEvent.change(screen.getByLabelText('申请操作'), { target: { value: action } })
  fireEvent.click(screen.getByRole('button', { name: '提交申请' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1))
  expect(mutate.mock.calls[0][2]).toMatchObject({ action, expected_version: 2 })
})

it.each([false, undefined])('明确撤销身份不能通过表单事件绕过续期许可 %s', async can_renew => {
  read.mockResolvedValue({ ...snapshot, identities: [{ gateway_id: 'gw-a', gateway_code: 'GW01', node_id: 'node-a', status: 'REVOKED', sync_status: 'SYNCED', credential_version: 2, expires_at: '2026-10-01T00:00:00Z', latest_received_at: null, latest_stored_at: null, last_sync_error: null, can_renew }] })
  page(); await fill()
  fireEvent.change(screen.getByLabelText('申请操作'), { target: { value: 'ROTATE' } })
  fireEvent.click(screen.getByRole('button', { name: '提交申请' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('请先选择可维护的已有接入身份')
  expect(mutate).not.toHaveBeenCalled()
})

it('盒子移出A塘后保留A塘操作史，目录外只标历史盒子且不能审批/取消旧任务',async()=>{read.mockResolvedValue({...snapshot,requests:[{...pending,gateway_id:'moved-to-B',can_review:true,can_cancel:true}]});render(<MqttWorkspace station={station} gateways={[]} roles={roles}/>);expect(await screen.findByText('历史盒子 · ved-to-B')).toBeVisible();expect(screen.getByText('申请编号：request-1')).toBeVisible();expect(screen.queryByRole('alert')).not.toBeInTheDocument();expect(screen.queryByRole('button',{name:'审批'})).not.toBeInTheDocument();expect(screen.queryByRole('button',{name:'取消申请'})).not.toBeInTheDocument();expect(screen.queryByRole('option',{name:/moved-to-B/})).not.toBeInTheDocument();expect(mutate).not.toHaveBeenCalled()})
it('原塘审批表单打开后当前目录移走盒子，旧表单失效且不能再写',async()=>{read.mockResolvedValue({...snapshot,requests:[pending]});const view=page();await reviewForm();const form=screen.getByRole('form',{name:'审批接入申请'});view.rerender(<MqttWorkspace station={station} gateways={[]} roles={roles}/>);expect(screen.queryByRole('form',{name:'审批接入申请'})).not.toBeInTheDocument();expect(await screen.findByText('历史盒子 · gw-a')).toBeVisible();fireEvent.submit(form);expect(mutate).not.toHaveBeenCalled()})
it('错误unit回包拒绝显示，不把另一塘请求当作本塘历史',async()=>{read.mockResolvedValue({...snapshot,unit_id:'another-pond',requests:[{...pending,id:'其他塘私密任务'}]});page();expect(await screen.findByRole('alert')).toBeVisible();expect(screen.queryByText('申请编号：其他塘私密任务')).not.toBeInTheDocument()})
it('塘口盒子目录迟于接入记录到达时自动重新核对，不把合法身份停在读取失败',async()=>{
 read.mockResolvedValue({...snapshot,identities:[{gateway_id:'gw-a',gateway_code:'GW01',node_id:'n',credential_version:1,status:'ACTIVE',sync_status:'SYNCED'}]})
 const view=render(<MqttWorkspace station={station} gateways={[]} roles={roles}/>);await screen.findByRole('alert')
 view.rerender(<MqttWorkspace station={station} gateways={[gateway]} roles={roles}/>)
 await screen.findByText('服务器已同步');expect(screen.queryByRole('alert')).not.toBeInTheDocument();expect(mutate).not.toHaveBeenCalled()
})
