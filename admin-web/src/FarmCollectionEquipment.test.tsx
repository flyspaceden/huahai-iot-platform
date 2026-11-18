import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import FarmCollectionEquipment, { collectionInstant, collectionTime, collectionWall } from './FarmCollectionEquipment'
import { FarmRequestError, type FarmClient } from './api/farm'
import { AdminRequestError } from './api/http'
import { PermissionContext } from './PermissionContext'
import type { FunctionAccess } from './functionPermissions'

const permissions = ['read', 'register', 'deploy', 'transfer', 'correct', 'void', 'review', 'control_pause', 'control_reconfirm'].map(value => 'collection.' + value)
const expected = [{ kind: 'GATEWAY', id: 'box-a', version: 2 }]
const deployment = { station_id: 'base-a', station_name: '青禾基地', unit_id: 'pond-a', unit_name: '原塘', unit_code: '0034', business_timezone: 'Asia/Shanghai' }
const gateway = { kind: 'GATEWAY', equipment_id: 'box-a', name: '青禾盒子', managed: true, version: 2, expected, current_deployment: deployment, business_timezone: 'Asia/Shanghai', technical_sync: { status: 'WAITING_DEVICE' }, control: { state: 'PAUSED', confirmation_snapshot: { generation: 3, deployment_version: 2, unit_id: 'pond-a', equipment_set_hash: 'a'.repeat(64) } }, allowed_actions: ['REGISTER', 'DEPLOY', 'CONTROL_PAUSE', 'CONTROL_RECONFIRM'] }
const sensor = { kind: 'SENSOR', equipment_id: 'sensor-a', name: '水质探头', managed: true, expected: [...expected, { kind: 'SENSOR', id: 'sensor-a', version: 4 }], current_deployment: deployment, current_installation: { gateway_id: 'box-a', resolution_state: 'RESOLVED', channel_instance_ids: ['ci-temperature', 'ci-oxygen'] }, channels: [{ channel_instance_id: 'ci-temperature', gateway_id: 'box-a', channel_key: 'temperature', metric_code: 41201 }, { channel_instance_id: 'ci-oxygen', gateway_id: 'box-a', channel_key: 'oxygen', metric_code: 41206 }], allowed_actions: ['TRANSFER'] }
const change = { change_id: 'change-a', source_id: 'box-a', change_kind: 'DEPLOY', revision: 1, expected, name: '移动登记', occurred_at: '2026-10-18T23:30:00Z', received_at: '2026-10-19T00:00:00Z', business_timezone: 'Asia/Shanghai', review_status: 'PENDING', reason: '现场换塘', allowed_actions: ['CORRECT', 'VOID', 'REVIEW'] }
const units = [{ unit_id: 'pond-b', station_id: 'base-b', station_name: '山川基地', code: '0034', name: '同号目标塘', area_value: '18.000', area_unit: '亩' }]
const gateways = [{ gateway_id: 'box-b', name: '山川盒子', version: 7, config_revision: 8, buses: [{ bus_id: 'rs485-1' }], current_deployment: { ...deployment, station_id: 'base-b', station_name: '山川基地', unit_id: 'pond-b', unit_name: '同号目标塘' } }]
const receipt = { receipt_id: 'receipt-a', change_id: 'change-a', record_id: 'record-a', revision: 1, business_effect: 'POSTED', review_status: 'PENDING', resources: [{ kind: 'GATEWAY', id: 'box-a', version: 3 }], technical_sync: { 'box-a': { status: 'WAITING_DEVICE' } }, control: { 'box-a': { state: 'PAUSED' } } }
type Body = Record<string, unknown>
function fixture(custom?: (route: string, method: string, body?: Body, originalPath?: string) => unknown) {
  const request = vi.fn().mockImplementation(async (path: string, method = 'GET', body?: Body) => {
    const parsed = new URL(path, 'https://test.invalid'), route = parsed.pathname.replace(/^\/organizations\/[^/]+/, '') + parsed.search
    const overridden = custom?.(route, method, body, path); if (overridden !== undefined) return overridden
    if (route.startsWith('/collection/equipment?')) return { items: [parsed.searchParams.get('kind') === 'SENSOR' ? sensor : gateway], has_more: false, next_cursor: null }
    if (route === '/collection/equipment/gateways/box-a') return gateway
    if (route === '/collection/equipment/sensors/sensor-a') return sensor
    if (route.startsWith('/collection/changes?')) return { items: [change], has_more: false, next_cursor: null }
    if (route === '/collection/changes/change-a') return change
    if (route.startsWith('/collection/options?')) {
      const kind = parsed.searchParams.get('kind'), source = parsed.searchParams.get('source_id'), selected = kind === 'TRANSFER' ? sensor : ['CORRECT', 'VOID', 'REVIEW'].includes(kind || '') ? change : gateway
      if (!source) return { kind, sources: [{ ...selected, source_id: 'equipment_id' in selected ? selected.equipment_id : selected.source_id }] }
      return { kind, source_id: source, source: { ...selected, control: gateway.control, config_revision: 5, registration_candidates: [{ technical_asset_id: 'legacy-asset', name: '现场多参数探头', bus_id: 'rs485-1', modbus_address: 2, channel_count: 2, registration_state: 'NEW', physical_asset_id: null, expected: [] }] }, expected: selected.expected, gateways, units, change }
    }
    if (method === 'POST') { const resources = (body!.expected as Array<{ kind: string; id: string; version: number }>).map(row => ({ ...row, version: row.version + 1 })); if (route.endsWith('/registrations') && !body!.physical_asset_id) resources.push({ kind: 'SENSOR', id: 'registered-sensor', version: 1 }); const boxes = resources.filter(row => row.kind === 'GATEWAY'); return { ...receipt, resources, technical_sync: Object.fromEntries(boxes.map(row => [row.id, { status: 'WAITING_DEVICE' }])), control: Object.fromEntries(boxes.map(row => [row.id, { state: 'PAUSED' }])) } }
    throw new Error('unexpected ' + route)
  })
  return { request, client: { request, organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient }
}
function mount(h: ReturnType<typeof fixture>, codes = permissions) { return render(<FarmCollectionEquipment client={h.client} company="A" userId="actor-a" permissions={codes} enabled />) }
function configurationRights(sensorRight = true, surface: 'BACKEND_AND_SCREEN' | 'SCREEN_ONLY' = 'BACKEND_AND_SCREEN'): FunctionAccess {
  const codes = ['surface.backend.access', 'gateway:update', ...(sensorRight ? ['sensor:update'] : [])]
  return { surface_mode: surface, effective_permissions: codes, organization_permissions: [{ organization_id: 'A', surface_mode: surface, effective_permissions: codes, version: 1, is_company_permission_owner: false }], route_permissions: [{ path: '/api/iot/admin/v1/gateways/{gateway_id}/configuration', method: 'POST', permission_code: 'gateway:update', surface: 'BACKEND' }, { path: '/api/iot/admin/v1/measurement-points', method: 'POST', permission_code: 'sensor:update', surface: 'BACKEND' }] }
}
const transferChange = { ...change, source_id: 'sensor-a', change_kind: 'TRANSFER', expected: [...sensor.expected, { kind: 'GATEWAY', id: 'box-b', version: 7 }] }
const configurationPlan = { change_id: 'change-a', physical_asset_id: 'sensor-a', device_applied: false, source: { gateway_id: 'box-a', expected_config_revision: 5, plan_hash: 'b'.repeat(64), sync_status: 'APPLIED', requires_point_creation: false, desired: { devices: ['SERVER_ONLY_SOURCE'] } }, target: { gateway_id: 'box-b', expected_config_revision: 8, plan_hash: 'c'.repeat(64), sync_status: 'APPLIED', requires_point_creation: true, requires_target_authorization: true, desired: { devices: ['SERVER_ONLY_TARGET'] } } }
const configurationReceipt = (body: Body) => ({ receipt_id: 'configuration-receipt', side: body.side, gateway_id: body.side === 'SOURCE' ? 'box-a' : 'box-b', revision: Number(body.expected_config_revision) + 1, payload_hash: 'd'.repeat(64), device_applied: false, application_status: 'PENDING_NOT_APPLIED' })
function configurationFixture(custom?: (route: string, method: string, body?: Body) => unknown) {
  return fixture((route, method, body) => {
    const value = custom?.(route, method, body); if (value !== undefined) return value
    if (route.startsWith('/collection/changes?')) return { items: [transferChange], has_more: false, next_cursor: null }
    if (route === '/collection/changes/change-a') return transferChange
    if (route === '/collection/changes/change-a/configuration-plan') return configurationPlan
    if (route.endsWith('/configuration-plan/imports') && method === 'POST') return configurationReceipt(body!)
    return undefined
  })
}
function configuredPage(h: ReturnType<typeof fixture>, access: FunctionAccess | null = configurationRights(), company = 'A', codes = permissions) { return <PermissionContext.Provider value={access || undefined}><FarmCollectionEquipment client={h.client} company={company} userId="actor-a" permissions={codes} enabled /></PermissionContext.Provider> }
async function readConfigurationPlan() { fireEvent.click(screen.getByRole('button', { name: '读取换盒配置计划' })); await screen.findByRole('button', { name: '保存源盒配置' }); input('配置保存原因', '现场移接后更新两盒配置') }
const input = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } })
const posted = (h: ReturnType<typeof fixture>) => h.request.mock.calls.filter(([, method]) => method === 'POST')
async function open(kind = 'GATEWAY') {
  if (kind !== 'GATEWAY') { const tab = screen.getByRole('tab', { name: kind === 'SENSOR' ? '探头' : '移动记录' }); await waitFor(() => expect(tab).toBeEnabled()); fireEvent.click(tab) }
  fireEvent.click(await screen.findByRole('button', { name: kind === 'GATEWAY' ? /^青禾盒子/ : kind === 'SENSOR' ? /^水质探头/ : /^移动登记/ }))
  await screen.findByRole('heading', { name: kind === 'GATEWAY' ? '青禾盒子' : kind === 'SENSOR' ? '水质探头' : '移动登记', level: 3 })
}
async function begin(label: string) {
  fireEvent.click(screen.getByRole('button', { name: label }))
  const form = await screen.findByRole('form', { name: '移动登记表单' })
  await waitFor(() => expect(within(form).getByRole('button', { name: label })).toBeEnabled())
  input('移动登记原因', '现场核对后登记'); return form
}
async function deploy() { await open(); await begin('整盒换塘'); input('目标基地', 'base-b'); input('目标塘', 'pond-b') }
function submit(label: string) { fireEvent.click(within(screen.getByRole('form', { name: '移动登记表单' })).getByRole('button', { name: label })) }
beforeEach(() => sessionStorage.clear())

it('纯查看按盒/实物显示，未有动作不显示写入口，配置和控制分开', async () => {
  const h = fixture(); mount(h, ['collection.read']); await open(); expect(screen.getByText('设备配置：等待设备同步')).toBeVisible(); expect(screen.getByText('控制关系：控制关系已暂停')).toBeVisible(); expect(screen.queryByRole('button', { name: '整盒换塘' })).not.toBeInTheDocument(); expect(posted(h)).toHaveLength(0)
})
it('capability关闭及无权限均不请求目录', () => {
  const h = fixture(), view = render(<FarmCollectionEquipment client={h.client} company="A" userId="actor-a" permissions={permissions} enabled={false} />); expect(h.request).not.toHaveBeenCalled(); view.rerender(<FarmCollectionEquipment client={h.client} company="A" userId="actor-a" permissions={[]} enabled />); expect(h.request).not.toHaveBeenCalled()
})
it('整盒跨基地选同号塘提交稳定ID及源CAS，不提交前端company/station', async () => {
  const h = fixture(); mount(h); await deploy(); submit('整盒换塘'); await screen.findByText('原请求已保存，请重新读取设备'); const body = posted(h)[0][2]; expect(body).toMatchObject({ target_unit_id: 'pond-b', reason: '现场核对后登记', expected }); expect(body).not.toHaveProperty('station_id'); expect(body).not.toHaveProperty('organization_id'); expect(screen.getByText('设备配置：等待设备同步')).toBeVisible()
})
it('明确实物登记只引用服务器配置证据，不按字符串自动合并', async () => {
  const h = fixture(); mount(h); await open(); await begin('确认登记探头'); input('确认实物探头', 'legacy-asset'); submit('确认登记探头'); await waitFor(() => expect(posted(h)).toHaveLength(1)); expect(posted(h)[0][2]).toMatchObject({ gateway_id: 'box-a', config_revision: 5, technical_asset_id: 'legacy-asset' }); expect(posted(h)[0][2]).not.toHaveProperty('physical_asset_id'); expect(posted(h)[0][2]).not.toHaveProperty('channels')
})
it('整支多参数探头换盒同时携带三资源CAS及两份配置，不填写独立塘', async () => {
  const h = fixture(); mount(h); await open('SENSOR'); expect(within(screen.getByLabelText('本次登记指标')).getByText('水温')).toBeVisible(); expect(within(screen.getByLabelText('本次登记指标')).getByText('溶解氧')).toBeVisible(); await begin('更换盒子'); input('目标盒子', 'box-b'); input('实际总线', 'rs485-1'); input('探头实际地址', '9'); submit('更换盒子'); await waitFor(() => expect(posted(h)).toHaveLength(1)); expect(posted(h)[0][2]).toMatchObject({ target_gateway_id: 'box-b', target_bus_id: 'rs485-1', target_modbus_address: 9, source_config_revision: 5, target_config_revision: 8, expected: [...sensor.expected, { kind: 'GATEWAY', id: 'box-b', version: 7 }] }); expect(posted(h)[0][2]).not.toHaveProperty('target_unit_id')
})
it('地址超范围或缺总线不POST', async () => {
  const h = fixture(); mount(h); await open('SENSOR'); await begin('更换盒子'); input('目标盒子', 'box-b'); input('探头实际地址', '248'); submit('更换盒子'); await screen.findByRole('alert'); expect(posted(h)).toHaveLength(0)
})
it.each([['CORRECT', '更正登记', 'corrections'], ['VOID', '撤销登记', 'voids'], ['REVIEW', '事后复核', 'reviews']])('%s准确变更、原因和CAS，复核不再移动', async (_, label, suffix) => {
  const h = fixture(); mount(h); await open('CHANGES'); await begin(label); if (suffix === 'corrections') { input('目标基地', 'base-b'); input('目标塘', 'pond-b') } submit(label); await waitFor(() => expect(posted(h)).toHaveLength(1)); expect(posted(h)[0][0]).toBe('/organizations/A/collection/changes/change-a/' + suffix); expect(posted(h)[0][2]).toMatchObject({ expected }); if (suffix === 'reviews') { expect(posted(h)[0][2]).toHaveProperty('decision', 'VERIFIED'); expect(posted(h)[0][2]).not.toHaveProperty('target_unit_id') }
})
it('控制重新确认只交本次options的snapshot，不发实际执行参数', async () => {
  const h = fixture(route => route.startsWith('/collection/options?') ? { kind: 'CONTROL_RECONFIRM', source_id: 'box-a', expected, source: { ...gateway, control: { state: 'PAUSED', confirmation_snapshot: { ...gateway.control.confirmation_snapshot, generation: 9 } } }, gateways: [], units: [] } : undefined); mount(h); await open(); await begin('重新确认控制关系'); submit('重新确认控制关系'); await waitFor(() => expect(posted(h)).toHaveLength(1)); expect(posted(h)[0][2]).toMatchObject({ generation: 9, deployment_version: 2, unit_id: 'pond-a', equipment_set_hash: 'a'.repeat(64) }); expect(posted(h)[0][2]).not.toHaveProperty('execute')
})
it('网络未知冻结原命令，重挂载不自动POST，确认先取原收据', async () => {
  const h = fixture((route, method) => { if (method === 'POST') throw new FarmRequestError('NETWORK_UNAVAILABLE', '网络中断'); if (route.startsWith('/sync/receipts/')) return receipt }), view = mount(h); await deploy(); submit('整盒换塘'); await screen.findByRole('button', { name: '确认原请求' }); expect(posted(h)).toHaveLength(1); const command = JSON.parse(sessionStorage.getItem('farm:collection-command:actor-a:A')!); expect(command.attempted).toBe(true); view.unmount(); mount(h); await screen.findByRole('button', { name: '确认原请求' }); await waitFor(() => expect(screen.getByRole('button', { name: '确认原请求' })).toBeEnabled()); expect(posted(h)).toHaveLength(1); fireEvent.click(screen.getByRole('button', { name: '确认原请求' })); await screen.findByText('原请求已保存，请重新读取设备'); expect(posted(h)).toHaveLength(1)
})
it('404收据只能显式同命令同body重放，双击没有第二条命令', async () => {
  let posts = 0; const h = fixture((route, method) => { if (method === 'POST' && ++posts === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '网络中断'); if (route.startsWith('/sync/receipts/')) throw new FarmRequestError('RESOURCE_NOT_FOUND', '未找到', 404) }); mount(h); await deploy(); submit('整盒换塘'); const button = await screen.findByRole('button', { name: '确认原请求' }); await waitFor(() => expect(button).toBeEnabled()); fireEvent.click(button); fireEvent.click(button); await screen.findByText('原请求已保存，请重新读取设备'); expect(posted(h)).toHaveLength(2); expect(posted(h)[0][2]).toEqual(posted(h)[1][2])
})
it('409不覆盖新版本，保留输入并要求手动重读options', async () => {
  const h = fixture((_, method) => { if (method === 'POST') throw new FarmRequestError('VERSION_CONFLICT', '关系已变化，请重新读取', 409) }); mount(h); await deploy(); submit('整盒换塘'); await screen.findByRole('alert'); expect(screen.getByLabelText('移动登记原因')).toHaveValue('现场核对后登记'); expect(within(screen.getByRole('form', { name: '移动登记表单' })).getByRole('button', { name: '整盒换塘' })).toBeDisabled(); expect(posted(h)).toHaveLength(1)
})
it('改公司后迟到options不出现旧目标，旧表单不能在新scope发POST', async () => {
  let resolve!: (value: unknown) => void; const h = fixture(route => route.startsWith('/collection/options?') ? new Promise(done => { resolve = done }) : undefined), view = mount(h); await open(); fireEvent.click(screen.getByRole('button', { name: '整盒换塘' })); await waitFor(() => expect(resolve).toBeTypeOf('function')); view.rerender(<FarmCollectionEquipment client={h.client} company="B" userId="actor-a" permissions={permissions} enabled />); await act(async () => resolve({ kind: 'DEPLOY', source_id: 'box-a', expected, source: gateway, units, gateways })); expect(screen.queryByLabelText('目标塘')).not.toBeInTheDocument(); expect(posted(h)).toHaveLength(0)
})
it('撤权清除详情，不能只靠旧按钮继续操作', async () => {
  const h = fixture(), view = mount(h); await open(); view.rerender(<FarmCollectionEquipment client={h.client} company="A" userId="actor-a" permissions={['collection.read']} enabled />); await screen.findByRole('button', { name: /^青禾盒子/ }); expect(screen.queryByRole('button', { name: '整盒换塘' })).not.toBeInTheDocument(); expect(posted(h)).toHaveLength(0)
})
it.each(['REGISTER', 'DEPLOY', 'TRANSFER', 'CORRECT', 'VOID', 'REVIEW', 'CONTROL_PAUSE', 'CONTROL_RECONFIRM'])('%s action-only只options来源和静态写回执，无设备/历史读取', async action => {
  const names: Record<string, string> = { REGISTER: '确认登记探头', DEPLOY: '整盒换塘', TRANSFER: '更换盒子', CORRECT: '更正登记', VOID: '撤销登记', REVIEW: '事后复核', CONTROL_PAUSE: '暂停原控制关系', CONTROL_RECONFIRM: '重新确认控制关系' }
  const code: Record<string, string> = { REGISTER: 'register', DEPLOY: 'deploy', TRANSFER: 'transfer', CORRECT: 'correct', VOID: 'void', REVIEW: 'review', CONTROL_PAUSE: 'control_pause', CONTROL_RECONFIRM: 'control_reconfirm' }
  const h = fixture(); mount(h, ['collection.' + code[action]]); fireEvent.click(await screen.findByRole('button', { name: action === 'TRANSFER' ? /^水质探头/ : ['CORRECT', 'VOID', 'REVIEW'].includes(action) ? /^移动登记/ : /^青禾盒子/ })); await screen.findByRole('button', { name: names[action] }); await begin(names[action]); if (action === 'REGISTER') input('确认实物探头', 'legacy-asset'); if (action === 'DEPLOY' || action === 'CORRECT') { input('目标基地', 'base-b'); input('目标塘', 'pond-b') } if (action === 'TRANSFER') { input('目标盒子', 'box-b'); input('实际总线', 'rs485-1'); input('探头实际地址', '7') } submit(names[action]); await screen.findByText('原请求已保存，请重新读取设备'); expect(h.request.mock.calls.some(([route, method]) => (method || 'GET') === 'GET' && /\/collection\/(equipment|changes)/.test(route))).toBe(false)
})
it('损坏的未知命令不能自动遗忘后再建移动', async () => {
  sessionStorage.setItem('farm:collection-command:actor-a:A', '{bad'); const h = fixture(); mount(h); await screen.findByText('原请求记录无法读取，请先核对已有登记'); expect(await screen.findByRole('button', { name: /^青禾盒子/ })).toBeDisabled(); expect(posted(h)).toHaveLength(0)
})
it('源基地北京时间跨日，与纽约宿主无关；未知用明确UTC', () => {
  expect(collectionTime('2026-10-18T23:30:00Z', 'Asia/Shanghai')).toBe('2026-10-19 07:30 北京时间'); expect(collectionTime('2026-10-18T23:30:00Z')).toBe('2026-10-18 23:30 协调世界时'); expect(collectionInstant('2026-10-19T08:30', 'Asia/Shanghai', '2026-10-18T23:30:13.123456Z')).toBe('2026-10-19T00:30:13.123456Z')
})
it('日期与时区不可用不默猜，纽约夏令时重复/空档拒绝替选', () => {
  expect(collectionTime('bad', 'Asia/Shanghai')).toBe('时间待核对'); expect(collectionTime('2026-10-18T23:30:00Z', 'Invalid/Zone')).toBe('时间待核对'); expect(() => collectionInstant('2026-11-01T01:30', 'America/New_York', '2026-11-01T08:00:00Z')).toThrow(/两次/); expect(() => collectionInstant('2026-03-08T02:30', 'America/New_York', '2026-03-08T08:00:00Z')).toThrow(/不存在/); expect(() => collectionWall('2026-02-31T00:00:00Z', 'UTC')).toThrow()
})
it('无原始时刻的新输入只转换唯一分钟，仍拒绝不存在和重复小时', () => {
  expect(collectionInstant('2026-10-20T08:30', 'Asia/Shanghai', '')).toBe('2026-10-20T00:30:00.000Z')
  expect(collectionInstant('2026-10-20T08:30', 'America/New_York', '')).toBe('2026-10-20T12:30:00.000Z')
  expect(() => collectionInstant('2026-03-08T02:30', 'America/New_York', '')).toThrow(/不存在/)
  expect(() => collectionInstant('2026-11-01T01:30', 'America/New_York', '')).toThrow(/两次/)
  const oldFold = '2026-11-01T06:30:13.123456789Z'
  expect(collectionInstant('2026-11-01T01:30', 'America/New_York', oldFold)).toBe(oldFold)
})
it('Intl无parts显示待核对，原时间参数不重写', () => {
  const raw = '2026-10-18T23:30:13.123456Z', spy = vi.spyOn(Intl.DateTimeFormat.prototype, 'formatToParts').mockImplementation(() => { throw new Error('unavailable') }); expect(collectionTime(raw, 'Asia/Shanghai')).toBe('时间待核对'); spy.mockRestore(); expect(collectionInstant('2026-10-19T07:30', 'Asia/Shanghai', raw)).toBe(raw)
})
it('TRANSFER更正保留原source/config及旧target，增加新target CAS和完整接线字段', async () => {
  const oldExpected = [...sensor.expected, { kind: 'GATEWAY', id: 'old-target', version: 6 }], original = { ...change, source_id: 'sensor-a', change_kind: 'TRANSFER', expected: oldExpected }
  const h = fixture(route => route.startsWith('/collection/changes?') ? { items: [original], has_more: false, next_cursor: null } : route === '/collection/changes/change-a' ? original : route.startsWith('/collection/options?') ? { kind: 'CORRECT', source_id: 'sensor-a', expected: oldExpected, source: { ...sensor, gateway_id: 'box-a', config_revision: 3 }, change: original, units: [], gateways } : undefined)
  mount(h); await open('CHANGES'); await begin('更正登记'); input('目标盒子', 'box-b'); input('实际总线', 'rs485-1'); input('探头实际地址', '12'); submit('更正登记'); await waitFor(() => expect(posted(h)).toHaveLength(1)); expect(posted(h)[0][2]).toMatchObject({ source_config_revision: 3, target_config_revision: 8, target_gateway_id: 'box-b', target_bus_id: 'rs485-1', target_modbus_address: 12, expected: [...oldExpected, { kind: 'GATEWAY', id: 'box-b', version: 7 }] }); expect(posted(h)[0][2]).not.toHaveProperty('physical_asset_id')
})
it('超过8个CAS资源的options拒绝，不删除版本以凑上限', async () => {
  const h = fixture(route => route.startsWith('/collection/options?') ? { kind: 'DEPLOY', source_id: 'box-a', expected: Array.from({ length: 9 }, (_, i) => ({ kind: 'GATEWAY', id: 'box-' + i, version: 1 })), source: gateway, units, gateways } : undefined); mount(h); await open(); fireEvent.click(screen.getByRole('button', { name: '整盒换塘' })); expect(await screen.findByRole('alert')).toHaveTextContent('可选去向未完整读取'); expect(posted(h)).toHaveLength(0)
})
it('取消options读取后结算等待，迟到响应不重开表单或锁住后续读取', async () => {
  let done!: (value: unknown) => void; const h = fixture(route => route.startsWith('/collection/options?') ? new Promise(resolve => { done = resolve }) : undefined); mount(h); await open(); fireEvent.click(screen.getByRole('button', { name: '整盒换塘' })); fireEvent.click(within(await screen.findByRole('form', { name: '移动登记表单' })).getByRole('button', { name: '取消' })); expect(screen.queryByRole('form', { name: '移动登记表单' })).not.toBeInTheDocument(); expect(screen.getByRole('button', { name: '重新读取设备' })).toBeEnabled(); await act(async () => done({ kind: 'DEPLOY', source_id: 'box-a', expected, source: gateway, units, gateways })); expect(screen.queryByRole('form', { name: '移动登记表单' })).not.toBeInTheDocument()
})
it('逐盒回执保留源等待/目标APPLIED及各自控制状态，不合成总已应用', async () => {
  const mixed = { ...receipt, resources: [...receipt.resources, { kind: 'GATEWAY', id: 'box-b', version: 8 }, { kind: 'SENSOR', id: 'sensor-a', version: 5 }], technical_sync: { 'box-a': { status: 'WAITING_DEVICE' }, 'box-b': { status: 'APPLIED' } }, control: { 'box-a': { state: 'PAUSED' }, 'box-b': { state: 'RECONFIRMED' } } }, h = fixture((_, method) => method === 'POST' ? mixed : undefined); mount(h); await open('SENSOR'); await begin('更换盒子'); input('目标盒子', 'box-b'); input('实际总线', 'rs485-1'); input('探头实际地址', '9'); submit('更换盒子'); await screen.findByText('原请求已保存，请重新读取设备'); expect(screen.getByText('设备配置：等待设备同步')).toBeVisible(); expect(screen.getByText('设备配置：设备已应用')).toBeVisible(); expect(screen.getByText('控制关系：控制关系已暂停')).toBeVisible(); expect(screen.getByText('控制关系：控制关系已确认')).toBeVisible()
})
it('缺少源盒状态或混入其他盒的回执保持未知，不清原命令', async () => {
  const h = fixture((_, method) => method === 'POST' ? { ...receipt, technical_sync: { foreign: { status: 'APPLIED' } } } : undefined); mount(h); await deploy(); submit('整盒换塘'); await screen.findByRole('button', { name: '确认原请求' }); expect(sessionStorage.getItem('farm:collection-command:actor-a:A')).not.toBeNull(); expect(screen.queryByText('原请求已保存，请重新读取设备')).not.toBeInTheDocument()
})
it('换盒回执缺目标资源即使源状态完整也不能清原命令', async () => {
  const h = fixture((_, method) => method === 'POST' ? receipt : undefined); mount(h); await open('SENSOR'); await begin('更换盒子'); input('目标盒子', 'box-b'); input('实际总线', 'rs485-1'); input('探头实际地址', '9'); submit('更换盒子'); await screen.findByRole('button', { name: '确认原请求' }); expect(sessionStorage.getItem('farm:collection-command:actor-a:A')).not.toBeNull(); expect(screen.queryByText('原请求已保存，请重新读取设备')).not.toBeInTheDocument()
})
it('无原IAM context或仅SCREEN使用面，collection.transfer不提供配置导入', async () => {
  const h = configurationFixture(), view = render(configuredPage(h, null)); await open('CHANGES'); expect(screen.queryByRole('button', { name: '读取换盒配置计划' })).not.toBeInTheDocument(); view.rerender(configuredPage(h, configurationRights(true, 'SCREEN_ONLY'))); expect(screen.queryByRole('button', { name: '读取换盒配置计划' })).not.toBeInTheDocument(); expect(h.request.mock.calls.some(([route]) => route.endsWith('/configuration-plan'))).toBe(false)
})
it('即使有原IAM配置权，无collection.read的action-only也不取得计划', async () => {
  const h = configurationFixture(); render(configuredPage(h, configurationRights(), 'A', ['collection.transfer'])); await screen.findByRole('button', { name: /^水质探头/ }); expect(screen.queryByRole('button', { name: '读取换盒配置计划' })).not.toBeInTheDocument(); expect(h.request.mock.calls.some(([route]) => route.endsWith('/configuration-plan'))).toBe(false)
})
it.each([true, false])('TARGET始终检查原sensor资格，requires_point_creation=%s也不借已有点越权', async pointRequired => {
  const h = configurationFixture(route => route.endsWith('/configuration-plan') ? { ...configurationPlan, target: { ...configurationPlan.target, requires_point_creation: pointRequired } } : undefined); render(configuredPage(h, configurationRights(false))); await open('CHANGES'); await readConfigurationPlan(); expect(screen.getByRole('button', { name: '保存源盒配置' })).toBeEnabled(); expect(screen.getByRole('button', { name: '保存目标盒配置' })).toBeDisabled(); fireEvent.click(screen.getByRole('button', { name: '保存目标盒配置' })); expect(posted(h)).toHaveLength(0)
})
it('SOURCE单侧只交计划hash和CAS，不交desired，不自动保存另一盒或声称设备应用', async () => {
  const h = configurationFixture(); render(configuredPage(h)); await open('CHANGES'); await readConfigurationPlan(); expect(screen.queryByText(/SERVER_ONLY/)).not.toBeInTheDocument(); fireEvent.click(screen.getByRole('button', { name: '保存源盒配置' })); await screen.findByText('本次移接待设备应用'); expect(posted(h)).toHaveLength(1); const body = posted(h)[0][2]; expect(body).toEqual({ client_command_id: expect.any(String), reason: '现场移接后更新两盒配置', side: 'SOURCE', expected_change_id: 'change-a', expected_config_revision: 5, plan_hash: 'b'.repeat(64) }); expect(body).not.toHaveProperty('desired'); expect(screen.queryByRole('button', { name: '保存目标盒配置' })).not.toBeInTheDocument(); expect(screen.getByRole('button', { name: '读取换盒配置计划' })).toBeEnabled()
})
it('另一侧必须重新GET计划和明确点击，TARGET使用自己revision/hash', async () => {
  const h = configurationFixture(); render(configuredPage(h)); await open('CHANGES'); await readConfigurationPlan(); fireEvent.click(screen.getByRole('button', { name: '保存源盒配置' })); await screen.findByText('本次移接待设备应用'); await readConfigurationPlan(); fireEvent.click(screen.getByRole('button', { name: '保存目标盒配置' })); await waitFor(() => expect(posted(h)).toHaveLength(2)); expect(posted(h)[1][2]).toMatchObject({ side: 'TARGET', expected_config_revision: 8, plan_hash: 'c'.repeat(64) }); expect(posted(h)[0][2].client_command_id).not.toBe(posted(h)[1][2].client_command_id); expect(h.request.mock.calls.filter(([route]) => route.endsWith('/configuration-plan'))).toHaveLength(2)
})
it('normal save允许noop旧revision和原APPLIED字段，但本次移接仍待设备应用', async () => {
  const h = configurationFixture((route, method, body) => route.endsWith('/imports') && method === 'POST' ? { ...configurationReceipt(body!), revision: body!.expected_config_revision, sync_status: 'APPLIED', noop: true } : undefined); render(configuredPage(h)); await open('CHANGES'); await readConfigurationPlan(); fireEvent.click(screen.getByRole('button', { name: '保存源盒配置' })); await screen.findByText('本次移接待设备应用'); expect(screen.queryByText('设备已应用')).not.toBeInTheDocument()
})
it('配置导入未知持久原命令，重挂载不POST，先查正常回执而不套业务receipt', async () => {
  let original: Body | undefined; const h = configurationFixture((route, method, body) => { if (route.endsWith('/imports') && method === 'POST') { original = body; throw new FarmRequestError('NETWORK_UNAVAILABLE', '网络中断') } if (route.startsWith('/sync/receipts/')) return configurationReceipt(original!) }), view = render(configuredPage(h)); await open('CHANGES'); await readConfigurationPlan(); fireEvent.click(screen.getByRole('button', { name: '保存源盒配置' })); await screen.findByRole('button', { name: '确认原请求' }); view.unmount(); render(configuredPage(h)); await waitFor(() => expect(screen.getByRole('button', { name: '确认原请求' })).toBeEnabled()); expect(posted(h)).toHaveLength(1); fireEvent.click(screen.getByRole('button', { name: '确认原请求' })); await screen.findByText('本次移接待设备应用'); expect(posted(h)).toHaveLength(1)
})
it('TARGET未知后撤sensor资格，原命令保留且连收据都不能借旧context请求', async () => {
  const h = configurationFixture((route, method) => { if (route.endsWith('/imports') && method === 'POST') throw new FarmRequestError('NETWORK_UNAVAILABLE', '网络中断') }), view = render(configuredPage(h)); await open('CHANGES'); await readConfigurationPlan(); fireEvent.click(screen.getByRole('button', { name: '保存目标盒配置' })); const button = await screen.findByRole('button', { name: '确认原请求' }); await waitFor(() => expect(button).toBeEnabled()); view.rerender(configuredPage(h, configurationRights(false))); expect(screen.getByRole('button', { name: '确认原请求' })).toBeDisabled(); fireEvent.click(screen.getByRole('button', { name: '确认原请求' })); expect(h.request.mock.calls.some(([route]) => route.includes('/sync/receipts/'))).toBe(false); expect(sessionStorage.getItem('farm:collection-command:actor-a:A')).not.toBeNull()
})
it('导入409也保原command/hash，不自动改CAS或生成另一侧请求', async () => {
  const h = configurationFixture((route, method) => { if (route.endsWith('/imports') && method === 'POST') throw new FarmRequestError('CONFIG_VERSION_CONFLICT', '配置已变化，请核对原请求', 409) }); render(configuredPage(h)); await open('CHANGES'); await readConfigurationPlan(); fireEvent.click(screen.getByRole('button', { name: '保存源盒配置' })); await screen.findByRole('alert'); expect(sessionStorage.getItem('farm:collection-command:actor-a:A')).not.toBeNull(); expect(screen.getByRole('button', { name: '确认原请求' })).toBeEnabled(); expect(screen.getByRole('button', { name: '保存目标盒配置' })).toBeDisabled(); expect(posted(h)).toHaveLength(1)
})
it('错side/gateway/hash或伪device_applied回执不当成功，仍保原请求', async () => {
  const h = configurationFixture((route, method, body) => route.endsWith('/imports') && method === 'POST' ? { ...configurationReceipt(body!), gateway_id: 'foreign-box', device_applied: true } : undefined); render(configuredPage(h)); await open('CHANGES'); await readConfigurationPlan(); fireEvent.click(screen.getByRole('button', { name: '保存源盒配置' })); await screen.findByRole('button', { name: '确认原请求' }); expect(screen.queryByText('本次移接待设备应用')).not.toBeInTheDocument(); expect(sessionStorage.getItem('farm:collection-command:actor-a:A')).not.toBeNull()
})
it('IAM撤回再恢复不复活旧计划，迟到计划也不能覆盖新公司', async () => {
  let done!: (value: unknown) => void; const h = configurationFixture(route => route.endsWith('/configuration-plan') ? new Promise(resolve => { done = resolve }) : undefined), view = render(configuredPage(h)); await open('CHANGES'); fireEvent.click(screen.getByRole('button', { name: '读取换盒配置计划' })); await waitFor(() => expect(done).toBeTypeOf('function')); view.rerender(configuredPage(h, configurationRights(false))); view.rerender(configuredPage(h, configurationRights())); await act(async () => done(configurationPlan)); expect(screen.queryByRole('button', { name: '保存源盒配置' })).not.toBeInTheDocument(); view.rerender(configuredPage(h, configurationRights(), 'B')); fireEvent.click(await screen.findByRole('button', { name: /^移动登记/ })); await screen.findByRole('heading', { name: '移动登记', level: 3 }); expect(screen.queryByRole('button', { name: '读取换盒配置计划' })).not.toBeInTheDocument()
})

const existingCandidates = [{ technical_asset_id: 'target-existing', name: '目标现有水质探头', bus_id: 'rs485-1', modbus_address: 19, channel_count: 2, physical_asset_id: null, registration_state: 'NEW', expected: [] }, { technical_asset_id: 'foreign-existing', name: '别人已登记的探头', bus_id: 'rs485-1', modbus_address: 20, channel_count: 2, physical_asset_id: 'other-sensor', registration_state: 'ASSIGNED', expected: [] }]
const existingGateways = [{ ...gateways[0], registration_candidates: existingCandidates }]
function existingFixture(custom?: (route: string, method: string, body?: Body) => unknown, original?: Record<string, unknown>) {
  return fixture((route, method, body) => {
    const value = custom?.(route, method, body); if (value !== undefined) return value
    if (original && route.startsWith('/collection/changes?')) return { items: [original], has_more: false, next_cursor: null }
    if (original && route === '/collection/changes/change-a') return original
    if (route.startsWith('/collection/options?') && new URL('https://test.invalid' + route).searchParams.get('source_id')) return { kind: original ? 'CORRECT' : 'TRANSFER', source_id: 'sensor-a', expected: original?.expected || sensor.expected, source: { ...sensor, config_revision: 5 }, gateways: existingGateways, units: [], change: original }
  })
}
async function chooseExisting() { await open('SENSOR'); await begin('更换盒子'); input('目标盒子', 'box-b'); input('目标探头配置', 'EXISTING'); input('目标已配探头', 'target-existing') }
it('目标现有探头必须显式确认，不按同名猜且排除其他实物占用，接线只读', async () => {
  const h = existingFixture(); mount(h); await open('SENSOR'); await begin('更换盒子'); input('目标盒子', 'box-b'); input('目标探头配置', 'EXISTING'); submit('更换盒子'); expect(await screen.findByRole('alert')).toHaveTextContent('请明确选择'); expect(posted(h)).toHaveLength(0); expect(screen.queryByRole('option', { name: /别人已登记/ })).not.toBeInTheDocument(); input('目标已配探头', 'target-existing'); expect(screen.getByLabelText('实际总线')).toBeDisabled(); expect(screen.getByLabelText('探头实际地址')).toHaveAttribute('readonly'); submit('更换盒子'); await waitFor(() => expect(posted(h)).toHaveLength(1)); expect(posted(h)[0][2]).toMatchObject({ target_technical_asset_id: 'target-existing', target_modbus_address: 19, target_bus_id: 'rs485-1' })
})
it('已配退回新配置清空ref，再选实际地址才提交，不带原技术身份', async () => {
  const h = existingFixture(); mount(h); await chooseExisting(); input('目标探头配置', 'NEW'); input('实际总线', 'rs485-1'); input('探头实际地址', '7'); submit('更换盒子'); await waitFor(() => expect(posted(h)).toHaveLength(1)); expect(posted(h)[0][2]).not.toHaveProperty('target_technical_asset_id')
})
it('已配目标UNKNOWN重放保原ref原body，先查原回执而不再选目标', async () => {
  let posts = 0; const h = existingFixture((route, method) => { if (method === 'POST' && ++posts === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '网络中断'); if (route.startsWith('/sync/receipts/')) throw new FarmRequestError('RESOURCE_NOT_FOUND', '未找到', 404) }); mount(h); await chooseExisting(); submit('更换盒子'); const button = await screen.findByRole('button', { name: '确认原请求' }); await waitFor(() => expect(button).toBeEnabled()); fireEvent.click(button); await screen.findByText('原请求已保存，请重新读取设备'); expect(posted(h)).toHaveLength(2); expect(posted(h)[0][2]).toEqual(posted(h)[1][2]); expect(posted(h)[1][2]).toHaveProperty('target_technical_asset_id', 'target-existing')
})
it('更正原已配目标预填原ref，改实际时间后仍使用相同技术身份', async () => {
  const original = { ...transferChange, target_gateway_id: 'box-b', target_technical_asset_id: 'target-existing' }, h = existingFixture(undefined, original); mount(h); await open('CHANGES'); await begin('更正登记'); expect(screen.getByLabelText('目标探头配置')).toHaveValue('EXISTING'); expect(screen.getByLabelText('目标已配探头')).toHaveValue('target-existing'); input('实际发生日期时间', '2026-10-19T08:30'); await waitFor(() => expect(screen.getByLabelText('目标已配探头')).toHaveValue('target-existing')); submit('更正登记'); await waitFor(() => expect(posted(h)).toHaveLength(1)); expect(posted(h)[0][2]).toMatchObject({ target_technical_asset_id: 'target-existing', target_modbus_address: 19 }); expect(posted(h)[0][0]).toMatch(/corrections$/)
})
it('撤销后恢复登记明确使用原UUID及候选双CAS，不另造实物，也不接管ASSIGNED', async () => {
  const candidate = { ...existingCandidates[0], technical_asset_id: 'legacy-asset', registration_state: 'RESTORABLE', physical_asset_id: 'original-sensor', expected: [...expected, { kind: 'SENSOR', id: 'original-sensor', version: 6 }] }, h = fixture(route => route.startsWith('/collection/options?') ? { kind: 'REGISTER', source_id: 'box-a', expected, source: { ...gateway, config_revision: 5, registration_candidates: [candidate, { ...candidate, technical_asset_id: 'occupied', registration_state: 'ASSIGNED' }] }, gateways: [], units: [] } : undefined); mount(h); await open(); await begin('确认登记探头'); expect(screen.getByRole('option', { name: /恢复原实物/ })).toBeInTheDocument(); expect(screen.getAllByRole('option').filter(row => row.getAttribute('value') === 'occupied')).toHaveLength(0); input('确认实物探头', 'legacy-asset'); submit('确认登记探头'); await screen.findByText('原请求已保存，请重新读取设备'); expect(posted(h)[0][2]).toMatchObject({ physical_asset_id: 'original-sensor', expected: candidate.expected })
})
it('配置计划已配侧不能重复导入，源侧仍可独立按原权限保存', async () => {
  const h = configurationFixture(route => route.endsWith('/configuration-plan') ? { ...configurationPlan, target: { ...configurationPlan.target, already_configured: true } } : undefined); render(configuredPage(h)); await open('CHANGES'); await readConfigurationPlan(); expect(screen.getByText('该侧已有对应配置')).toBeVisible(); expect(screen.getByRole('button', { name: '保存目标盒配置' })).toBeDisabled(); fireEvent.click(screen.getByRole('button', { name: '保存目标盒配置' })); expect(posted(h)).toHaveLength(0); fireEvent.click(screen.getByRole('button', { name: '保存源盒配置' })); await screen.findByText('源盒配置已保存 · 版本6'); expect(posted(h)[0][2]).toHaveProperty('side', 'SOURCE')
})
it('目标候选CAS冲突不删除旧版本以凑请求，不POST', async () => {
  const h = existingFixture(route => route.startsWith('/collection/options?') ? { kind: 'TRANSFER', source_id: 'sensor-a', expected: sensor.expected, source: { ...sensor, config_revision: 5 }, units: [], gateways: [{ ...gateways[0], registration_candidates: [{ ...existingCandidates[0], expected: [{ kind: 'GATEWAY', id: 'box-a', version: 99 }] }] }] } : undefined); mount(h); await chooseExisting(); submit('更换盒子'); expect(await screen.findByRole('alert')).toHaveTextContent('设备版本已变化'); expect(posted(h)).toHaveLength(0)
})


it('技术标识遵循配置128字符语法，点冒号及长引用不被UUID校验误拒，斜线不接管', async () => {
  const technical = 'probe.a:1' + ':'.repeat(119), bus = 'rs485:1.' + 'b'.repeat(120), candidate = { ...existingCandidates[0], technical_asset_id: technical, bus_id: bus }, h = existingFixture(route => route.startsWith('/collection/options?') ? { kind: 'TRANSFER', source_id: 'sensor-a', expected: sensor.expected, source: { ...sensor, config_revision: 5 }, units: [], gateways: [{ ...gateways[0], buses: [{ bus_id: bus }], registration_candidates: [candidate, { ...candidate, technical_asset_id: 'probe/invalid', name: '非法标识' }] }] } : undefined); expect(technical).toHaveLength(128); expect(bus).toHaveLength(128); mount(h); await open('SENSOR'); await begin('更换盒子'); input('目标盒子', 'box-b'); input('目标探头配置', 'EXISTING'); expect(screen.queryByRole('option', { name: /非法标识/ })).not.toBeInTheDocument(); input('目标已配探头', technical); submit('更换盒子'); await waitFor(() => expect(posted(h)).toHaveLength(1)); expect(posted(h)[0][2]).toMatchObject({ target_technical_asset_id: technical, target_bus_id: bus })
})
it('REGISTER可选择配置中带点冒号的真实技术引用，保持原值且不猜实物UUID', async () => {
  const candidate = { ...existingCandidates[0], technical_asset_id: 'probe.a:1', bus_id: 'rs485:1' }, h = fixture(route => route.startsWith('/collection/options?') ? { kind: 'REGISTER', source_id: 'box-a', expected, source: { ...gateway, config_revision: 5, registration_candidates: [candidate, { ...candidate, technical_asset_id: 'probe/invalid', name: '非法标识' }] }, gateways: [], units: [] } : undefined); mount(h); await open(); await begin('确认登记探头'); expect(screen.queryByRole('option', { name: /非法标识/ })).not.toBeInTheDocument(); input('确认实物探头', 'probe.a:1'); submit('确认登记探头'); await screen.findByText('原请求已保存，请重新读取设备'); expect(posted(h)[0][2]).toHaveProperty('technical_asset_id', 'probe.a:1'); expect(posted(h)[0][2]).not.toHaveProperty('physical_asset_id')
})


it.each(['SCOPE_FORBIDDEN', 'ROLE_FORBIDDEN', 'FUNCTION_FORBIDDEN', 'AUTH_REQUIRED', 'AUTH_SESSION_EXPIRED', 'AUTH_SESSION_REVOKED', 'AUTH_SESSION_TOKEN_REUSED', 'AUTH_MFA_ASSURANCE_REQUIRED', 'ADMIN_HTTP_403'])('正式AdminRequestError %s清设备读副本/去向，不依赖本地status字段', async code => {
  const h = fixture(route => route.startsWith('/collection/options?') ? Promise.reject(new AdminRequestError(code, undefined, '权限已变化')) : undefined); mount(h); await open(); fireEvent.click(screen.getByRole('button', { name: '整盒换塘' })); await screen.findByRole('alert'); expect(screen.queryByRole('heading', { name: '青禾盒子', level: 3 })).not.toBeInTheDocument(); expect(screen.queryByRole('button', { name: /^青禾盒子/ })).not.toBeInTheDocument(); expect(screen.queryByRole('form', { name: '移动登记表单' })).not.toBeInTheDocument(); expect(posted(h)).toHaveLength(0); expect(screen.getByRole('button', { name: '重新读取设备' })).toBeEnabled()
})
it.each(['RESOURCE_NOT_FOUND', 'ADMIN_HTTP_404'])('正式%s回执不存在仅显式原command/body重放，网络未知不自动POST', async code => {
  let posts = 0; const h = fixture((route, method) => { if (method === 'POST' && ++posts === 1) throw new AdminRequestError('ADMIN_NETWORK_UNAVAILABLE'); if (route.startsWith('/sync/receipts/')) throw new AdminRequestError(code) }); mount(h); await deploy(); submit('整盒换塘'); const button = await screen.findByRole('button', { name: '确认原请求' }); await waitFor(() => expect(button).toBeEnabled()); expect(posted(h)).toHaveLength(1); fireEvent.click(button); await screen.findByText('原请求已保存，请重新读取设备'); expect(posted(h)).toHaveLength(2); expect(posted(h)[0][2]).toEqual(posted(h)[1][2])
})
it.each(['AUTH_REQUIRED', 'SCOPE_FORBIDDEN', 'FUNCTION_FORBIDDEN', 'ADMIN_NETWORK_UNAVAILABLE'])('原回执%s不当404重发，权限拒绝禁用而未知保原command', async code => {
  const h = fixture((route, method) => { if (method === 'POST') throw new AdminRequestError('ADMIN_NETWORK_UNAVAILABLE'); if (route.startsWith('/sync/receipts/')) throw new AdminRequestError(code) }); mount(h); await deploy(); submit('整盒换塘'); const button = await screen.findByRole('button', { name: '确认原请求' }); await waitFor(() => expect(button).toBeEnabled()); const original = sessionStorage.getItem('farm:collection-command:actor-a:A'); fireEvent.click(button); await screen.findByRole('alert'); await waitFor(() => expect(screen.getByRole('button', { name: '重新读取设备' })).toBeEnabled()); expect(posted(h)).toHaveLength(1); expect(sessionStorage.getItem('farm:collection-command:actor-a:A')).toBe(original); if (code !== 'ADMIN_NETWORK_UNAVAILABLE') expect(button).toBeDisabled()
})
it('正式VERSION_CONFLICT明确拒绝后不误保网络未知，输入保留且必须重读options', async () => {
  const h = fixture((_, method) => method === 'POST' ? Promise.reject(new AdminRequestError('VERSION_CONFLICT')) : undefined); mount(h); await deploy(); submit('整盒换塘'); await screen.findByRole('alert'); expect(sessionStorage.getItem('farm:collection-command:actor-a:A')).toBeNull(); expect(screen.getByLabelText('移动登记原因')).toHaveValue('现场核对后登记'); expect(within(screen.getByRole('form', { name: '移动登记表单' })).getByRole('button', { name: '整盒换塘' })).toBeDisabled()
})


const timelineDiscrepancy = { state: 'NEEDS_REVIEW', reason_codes: ['COLLECTION_SOURCE_TIMELINE_CONFLICT'], change_ids: ['change-a'] }
const disputedSensor = { ...sensor, discrepancy: timelineDiscrepancy, current_deployment: null, current_installation: { gateway_id: 'box-a', resolution_state: 'UNPROVEN' }, control: { state: 'PAUSED' } }
it('来源冲突明确待核、不猜目标塘，用户才读取相关记录并使用原CORRECT权限入口', async () => {
  const h = fixture(route => route === '/collection/equipment/sensors/sensor-a' ? disputedSensor : route === '/collection/changes/change-a' ? { ...change, discrepancy: timelineDiscrepancy } : undefined); mount(h); await open('SENSOR'); expect(screen.getByText('移接来源待核对')).toBeVisible(); expect(screen.getByText('归属待核对')).toBeVisible(); expect(screen.getByText('控制关系：控制关系已暂停')).toBeVisible(); expect(h.request.mock.calls.some(([url]) => url.endsWith('/changes/change-a'))).toBe(false); fireEvent.click(screen.getByRole('button', { name: '核对更正记录 1' })); await screen.findByRole('button', { name: '更正登记' }); expect(h.request.mock.calls.filter(([url]) => url.endsWith('/changes/change-a'))).toHaveLength(1); expect(posted(h)).toHaveLength(0)
})
it('仅read可看待核记录而不新增更正权限，action-only只options见标记不查历史', async () => {
  const h = fixture(route => route === '/collection/equipment/sensors/sensor-a' ? disputedSensor : undefined), view = mount(h, ['collection.read']); await open('SENSOR'); expect(screen.getByRole('button', { name: '查看关联记录 1' })).toBeVisible(); expect(screen.queryByRole('button', { name: '更正登记' })).not.toBeInTheDocument(); view.unmount(); const action = fixture(route => route.startsWith('/collection/options?') && new URL('https://test.invalid' + route).searchParams.get('source_id') ? { kind: 'TRANSFER', source_id: 'sensor-a', expected: sensor.expected, source: { ...disputedSensor, config_revision: 5 }, gateways, units: [] } : undefined); mount(action, ['collection.transfer']); fireEvent.click(await screen.findByRole('button', { name: /^水质探头/ })); await begin('更换盒子'); expect(screen.getByText('移接来源待核对')).toBeVisible(); expect(screen.queryByRole('button', { name: /关联记录|核对更正记录/ })).not.toBeInTheDocument(); expect(action.request.mock.calls.some(([url]) => /\/collection\/(equipment|changes)/.test(url))).toBe(false)
})
it('相关记录读取迟到不覆盖新公司，不能用旧discrepancy自动查询或保存', async () => {
  let done!: (value: unknown) => void; const h = fixture(route => route === '/collection/equipment/sensors/sensor-a' ? disputedSensor : route === '/collection/changes/change-a' ? new Promise(resolve => { done = resolve }) : undefined), view = mount(h); await open('SENSOR'); fireEvent.click(screen.getByRole('button', { name: '核对更正记录 1' })); await waitFor(() => expect(done).toBeTypeOf('function')); view.rerender(<FarmCollectionEquipment client={h.client} company="B" userId="actor-a" permissions={permissions} enabled />); await act(async () => done({ ...change, discrepancy: timelineDiscrepancy })); expect(screen.queryByRole('heading', { name: '移动登记', level: 3 })).not.toBeInTheDocument(); expect(posted(h)).toHaveLength(0)
})

const pendingRow = { event_id: 'event-a', observed_at: '2026-10-18T23:30:00Z', received_at: '2026-10-18T23:30:01Z', gateway_id: 'box-a', physical_asset_id: 'sensor-a', channel_id: 'channel.temp:1', metric_code: 41201, metric_name: '水温', unit: '℃', value_text: '7.23', source_type: 'DEVICE', data_truth: 'RAW', quality_flags: { quality: 'GOOD', calibration_state: 'UNVERIFIED', control_eligible: false }, resolution_state: 'UNPROVEN', collection_reason: 'COLLECTION_SOURCE_TIMELINE_CONFLICT', related_change_ids: ['change-a'], read_only: true }
const pendingPageResult = { items: [pendingRow], has_more: false, next_cursor: null, time_from: '2026-10-12T00:00:00+00:00', time_to: '2026-10-19T00:00:00+00:00' }
function pendingFixture(custom?: (route: string) => unknown) { return fixture(route => route.includes('/pending-readings') ? custom ? custom(route) : pendingPageResult : undefined) }
const pendingPermissions = [...permissions, 'iot.telemetry.read']
it('待核读数需要双权，只有用户点击才GET，原值只读并用源基地时区显示', async () => {
  const noTelemetry = pendingFixture(), view = mount(noTelemetry); await open('SENSOR'); expect(screen.queryByRole('button', { name: '查看待核对读数' })).not.toBeInTheDocument(); expect(noTelemetry.request.mock.calls.some(([url]) => url.includes('/pending-readings'))).toBe(false); view.unmount(); const h = pendingFixture(); mount(h, pendingPermissions); await open('SENSOR'); expect(h.request.mock.calls.some(([url]) => url.includes('/pending-readings'))).toBe(false); fireEvent.click(screen.getByRole('button', { name: '查看待核对读数' })); expect(await screen.findByText('水温：7.23℃')).toBeVisible(); expect(screen.getByText('2026-10-19 07:30 北京时间')).toBeVisible(); expect(screen.getByText('历史探头移接来源待核对')).toBeVisible(); expect(posted(h)).toHaveLength(0)
})
it('待核分页按服务端原UTC窗口，改时间不自动GET且31天外不请求', async () => {
  const h = pendingFixture(route => ({ ...pendingPageResult, items: [{ ...pendingRow, event_id: route.includes('cursor=next') ? 'event-b' : 'event-a' }], has_more: !route.includes('cursor=next'), next_cursor: route.includes('cursor=next') ? null : 'next' })); mount(h, pendingPermissions); await open('SENSOR'); fireEvent.click(screen.getByRole('button', { name: '查看待核对读数' })); fireEvent.click(await screen.findByRole('button', { name: '读取更多待核对读数' })); await waitFor(() => expect(screen.getAllByText('水温：7.23℃')).toHaveLength(2)); const requests = h.request.mock.calls.filter(([url]) => url.includes('/pending-readings')); expect(requests).toHaveLength(2); const query = new URL('https://test.invalid' + requests[1][0]).searchParams; expect(query.get('time_from')).toBe(pendingPageResult.time_from); expect(query.get('time_to')).toBe(pendingPageResult.time_to); input('待核开始时间', '2026-08-01T00:00'); expect(screen.queryByText('水温：7.23℃')).not.toBeInTheDocument(); expect(h.request.mock.calls.filter(([url]) => url.includes('/pending-readings'))).toHaveLength(2); fireEvent.click(screen.getByRole('button', { name: '重新读取待核对读数' })); expect(await screen.findByRole('alert')).toHaveTextContent('31天'); expect(h.request.mock.calls.filter(([url]) => url.includes('/pending-readings'))).toHaveLength(2)
})
it.each(['AUTH_SESSION_EXPIRED', 'SCOPE_FORBIDDEN'])('待核请求正式%s清读副本和原详情，不把旧值留在新权限下', async code => {
  let count = 0; const h = pendingFixture(() => { if (++count > 1) throw new AdminRequestError(code); return pendingPageResult }); mount(h, pendingPermissions); await open('SENSOR'); fireEvent.click(screen.getByRole('button', { name: '查看待核对读数' })); await screen.findByText('水温：7.23℃'); fireEvent.click(screen.getByRole('button', { name: '重新读取待核对读数' })); await screen.findByRole('alert'); expect(screen.queryByText('水温：7.23℃')).not.toBeInTheDocument(); expect(screen.queryByRole('heading', { name: '水质探头', level: 3 })).not.toBeInTheDocument(); expect(posted(h)).toHaveLength(0)
})
it('撤遥测权或切公司后迟到待核读数不展示，不自动刷新或POST', async () => {
  let done!: (value: unknown) => void; const h = pendingFixture(() => new Promise(resolve => { done = resolve })), view = mount(h, pendingPermissions); await open('SENSOR'); fireEvent.click(screen.getByRole('button', { name: '查看待核对读数' })); await waitFor(() => expect(done).toBeTypeOf('function')); view.rerender(<FarmCollectionEquipment client={h.client} company="A" userId="actor-a" permissions={permissions} enabled />); await act(async () => done(pendingPageResult)); expect(screen.queryByText('水温：7.23℃')).not.toBeInTheDocument(); expect(screen.queryByRole('button', { name: /待核对读数/ })).not.toBeInTheDocument(); expect(posted(h)).toHaveLength(0)
})
it.each([{ ...pendingRow, physical_asset_id: 'foreign-sensor' }, { ...pendingRow, read_only: false }, { ...pendingRow, quality_flags: { ...pendingRow.quality_flags, control_eligible: true } }, { ...pendingRow, resolution_state: 'RESOLVED' }])('待核响应不接受其他实物、可控或已归属条目 %#', async wrong => {
  const h = pendingFixture(() => ({ ...pendingPageResult, items: [wrong] })); mount(h, pendingPermissions); await open('SENSOR'); fireEvent.click(screen.getByRole('button', { name: '查看待核对读数' })); expect(await screen.findByRole('alert')).toHaveTextContent('待核对读数未完整读取'); expect(screen.queryByText('水温：7.23℃')).not.toBeInTheDocument(); expect(posted(h)).toHaveLength(0)
})
it('待核分页换窗不能拼接结果，保已读页并报错', async () => {
  let count = 0; const h = pendingFixture(() => ++count === 1 ? { ...pendingPageResult, has_more: true, next_cursor: 'next' } : { ...pendingPageResult, items: [{ ...pendingRow, event_id: 'event-b' }], time_from: '2026-10-11T00:00:00+00:00' }); mount(h, pendingPermissions); await open('SENSOR'); fireEvent.click(screen.getByRole('button', { name: '查看待核对读数' })); fireEvent.click(await screen.findByRole('button', { name: '读取更多待核对读数' })); expect(await screen.findByRole('alert')).toHaveTextContent('待核对读数未完整读取'); expect(screen.getAllByText('水温：7.23℃')).toHaveLength(1)
})


it('重新读取已更正后的空待核结果清除旧值，不自动查询历史或提交更正', async () => {
  let count = 0; const h = pendingFixture(() => ({ ...pendingPageResult, items: ++count === 1 ? [pendingRow] : [] })); mount(h, pendingPermissions); await open('SENSOR'); fireEvent.click(screen.getByRole('button', { name: '查看待核对读数' })); await screen.findByText('水温：7.23℃'); fireEvent.click(screen.getByRole('button', { name: '重新读取待核对读数' })); await screen.findByText('当前时间窗没有待核对读数'); expect(screen.queryByText('水温：7.23℃')).not.toBeInTheDocument(); expect(h.request.mock.calls.some(([route]) => /history|production|telemetry/.test(route))).toBe(false); expect(posted(h)).toHaveLength(0)
})


it('登记更正使CURSOR_INVALID时清旧读数/游标，保留当前业务草稿而不重发写请求', async () => {
  let count = 0; const h = pendingFixture(() => { if (++count > 1) throw new AdminRequestError('CURSOR_INVALID'); return { ...pendingPageResult, has_more: true, next_cursor: 'next' } }); mount(h, pendingPermissions); await open('SENSOR'); await begin('更换盒子'); input('移动登记原因', '尚未提交的现场说明'); fireEvent.click(screen.getByRole('button', { name: '查看待核对读数' })); fireEvent.click(await screen.findByRole('button', { name: '读取更多待核对读数' })); expect(await screen.findByRole('alert')).toHaveTextContent('移接登记已变化'); expect(screen.queryByText('水温：7.23℃')).not.toBeInTheDocument(); expect(screen.queryByRole('button', { name: '读取更多待核对读数' })).not.toBeInTheDocument(); expect(screen.getByLabelText('移动登记原因')).toHaveValue('尚未提交的现场说明'); expect(screen.getByRole('heading', { name: '水质探头', level: 3 })).toBeVisible(); expect(posted(h)).toHaveLength(0)
})


it('四条换盒历史CI只显示当前登记的两项并保留原回包', async () => {
  const value = { ...sensor, current_installation: { gateway_id: 'box-b', resolution_state: 'RESOLVED', channel_instance_ids: ['ci-target-oxygen', 'ci-target-temperature'] }, channels: [...sensor.channels, { channel_instance_id: 'ci-target-temperature', gateway_id: 'box-b', channel_key: 'temperature', metric_code: 41201 }, { channel_instance_id: 'ci-target-oxygen', gateway_id: 'box-b', channel_key: 'oxygen', metric_code: 41206 }] }, before = JSON.stringify(value)
  const h = fixture(route => route === '/collection/equipment/sensors/sensor-a' ? value : undefined); mount(h); await open('SENSOR')
  const summary = screen.getByLabelText('本次登记指标'); expect(within(summary).getAllByText('水温')).toHaveLength(1); expect(within(summary).getAllByText('溶解氧')).toHaveLength(1); expect(summary.textContent).toMatch(/溶解氧.*水温/); expect(value.channels).toHaveLength(4); expect(JSON.stringify(value)).toBe(before); expect(posted(h)).toHaveLength(0)
})
it('无当前安装、缺登记引用、冲突或盒子历史不冒作本次指标', async () => {
  const cases = [{ ...sensor, current_installation: null }, { ...sensor, current_installation: { gateway_id: 'box-a', resolution_state: 'RESOLVED' } }, { ...sensor, current_installation: { ...sensor.current_installation, resolution_state: 'UNPROVEN' } }, { ...sensor, discrepancy: { state: 'NEEDS_REVIEW', reason_codes: ['COLLECTION_SOURCE_TIMELINE_CONFLICT'], change_ids: ['change-a'] } }, { ...gateway, channels: sensor.channels }]
  for (const value of cases) { const h = fixture(route => route === '/collection/equipment/' + (value.kind === 'SENSOR' ? 'sensors/sensor-a' : 'gateways/box-a') ? value : undefined), view = mount(h); await open(value.kind); expect(screen.queryByLabelText('本次登记指标')).not.toBeInTheDocument(); expect(screen.queryByText('水温 / 溶解氧')).not.toBeInTheDocument(); view.unmount() }
})
it('不同channel key即便同metric也保留两项真实登记输出', async () => {
  const value = { ...sensor, channels: sensor.channels.map((row, index) => ({ ...row, channel_key: index ? 'lower-temperature' : 'upper-temperature', metric_code: 41201 })) }, h = fixture(route => route === '/collection/equipment/sensors/sensor-a' ? value : undefined); mount(h); await open('SENSOR'); expect(within(screen.getByLabelText('本次登记指标')).getAllByText('水温')).toHaveLength(2); expect(value.channels).toHaveLength(2)
})
it('CONFIG_SAVE后继和新输出不推测成已应用的登记指标', async () => {
  const value = { ...sensor, technical_sync: { status: 'WAITING_DEVICE' }, channels: [...sensor.channels, { ...sensor.channels[0], channel_instance_id: 'ci-successor', predecessor_id: 'ci-temperature', creation_basis: 'CONFIG_SAVE', config_revision: 8, metric_name: '配置后继水温' }, { channel_instance_id: 'ci-new-output', gateway_id: 'box-a', channel_key: 'ph', metric_code: 41202, creation_basis: 'CONFIG_SAVE', config_revision: 8 }] }, before = JSON.stringify(value), h = fixture(route => route === '/collection/equipment/sensors/sensor-a' ? value : undefined); mount(h); await open('SENSOR'); const summary = screen.getByLabelText('本次登记指标'); expect(within(summary).getByText('水温')).toBeVisible(); expect(within(summary).getByText('溶解氧')).toBeVisible(); expect(summary).not.toHaveTextContent('配置后继水温'); expect(summary).not.toHaveTextContent('酸碱度'); expect(screen.getByText('设备配置：等待设备同步')).toBeVisible(); expect(JSON.stringify(value)).toBe(before)
})
it('登记引用缺失、歧义或不同盒时不展示局部猜测摘要', async () => {
  const cases = [{ ...sensor, channels: sensor.channels.slice(0, 1) }, { ...sensor, channels: sensor.channels.map(row => ({ ...row, gateway_id: 'box-b' })) }, { ...sensor, channels: [...sensor.channels, sensor.channels[0]] }, { ...sensor, current_installation: { ...sensor.current_installation, channel_instance_ids: ['ci-temperature', 'ci-temperature'] } }]
  for (const value of cases) { const h = fixture(route => route === '/collection/equipment/sensors/sensor-a' ? value : undefined), view = mount(h); await open('SENSOR'); expect(screen.queryByLabelText('本次登记指标')).not.toBeInTheDocument(); expect(screen.queryByText('水温 / 溶解氧')).not.toBeInTheDocument(); view.unmount() }
})

it('换盒长总线标签缩略但真实DOM与请求回执保留原始target_bus_id',async()=>{
 const longBus='rs485-field-20261114-000002';const h=fixture(route=>route.startsWith('/collection/options?')&&route.includes('source_id=')?{kind:'TRANSFER',source_id:'sensor-a',source:{...sensor,config_revision:5},expected:sensor.expected,gateways:[{...gateways[0],buses:[{bus_id:longBus}]}],units,change}:undefined);mount(h);await open('SENSOR');await begin('更换盒子');input('目标盒子','box-b');const select=screen.getByLabelText('实际总线') as HTMLSelectElement,option=Array.from(select.options).find(o=>o.textContent?.includes('…'))!;expect(option).toBeDefined();expect(option.value).toBe(longBus);fireEvent.change(select,{target:{value:option.value}});expect(select.value).toBe(longBus);input('探头实际地址','9');submit('更换盒子');await screen.findByText('原请求已保存，请重新读取设备');expect(posted(h)).toHaveLength(1);expect(posted(h)[0][2]).toMatchObject({target_gateway_id:'box-b',target_bus_id:longBus,target_modbus_address:9,source_config_revision:5,target_config_revision:8})
})
