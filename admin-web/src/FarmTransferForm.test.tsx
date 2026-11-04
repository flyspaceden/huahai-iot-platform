import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import FarmWorkspace from './FarmWorkspace'
import { readFileSync } from 'node:fs'

const company = 'transfer-company'
const units = [
  { unit_id: 'pond-a', station_id: 'base-a', name: '34号塘', unit_type: 'POND' },
  { unit_id: 'pond-b', station_id: 'base-a', name: '35号塘', unit_type: 'POND' },
  { unit_id: 'pond-c', station_id: 'base-a', name: '36号塘', unit_type: 'POND' },
  { unit_id: 'pond-d', station_id: 'base-a', name: '37号塘', unit_type: 'POND' },
  { unit_id: 'other-base', station_id: 'base-b', name: '1号塘', unit_type: 'POND' },
]
const cycle = (unit: string, id = unit + '-current', state = 'OPEN') => ({ cycle_id: id, unit_id: unit, state, opened_at: '2026-10-01T00:00:00Z', closed_at: state === 'CLOSED' ? '2026-10-10T00:00:00Z' : null })
const data = (value: unknown, status = 200) => new Response(JSON.stringify(status < 400 ? { data: value } : { error: value }), { status, headers: { 'Content-Type': 'application/json' } })
const page = (items: unknown[]) => data({ items, has_more: false, next_cursor: null })
let permissions: string[], posted: Array<Record<string, unknown>>, requests: string[]
let handle: (path: string, init: RequestInit) => Response | Promise<Response> | undefined
beforeEach(() => {
  sessionStorage.clear()
  permissions = ['production.transfer', 'structure.unit.read', 'structure.station.read']; posted = []; requests = []; handle = () => undefined
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    requests.push(path)
    const custom = handle(path, init); if (custom) return custom
    if (path.includes('/sync/receipts/')) return data({ reason_code: 'RESOURCE_NOT_FOUND', message: '尚无回执' }, 404)
    if (path.endsWith('/auth/session/bootstrap')) return data({ csrf_token: 'test-only' })
    if (path.split('?')[0].endsWith('/me/companies')) return page([{ organization_id: company, name: '转塘测试公司' }, { organization_id: 'company-b', name: '另一测试公司' }])
    if (path.endsWith('/auth/company-context')) return data({ access_token: 'test-only' })
    if (path.endsWith('/bootstrap')) return data({ organization: { organization_id: company, name: '转塘测试公司' }, member: { user_id: 'user', role_code: 'FARMER', scope_mode: 'SCOPED', is_reviewer: false, permissions }, stations: [{ station_id: 'base-a', name: '甲基地' }, { station_id: 'base-b', name: '乙基地' }], groups: [], units, species: [], templates: [{ template_id: 'transfer-template', name: '转塘记录模板', current_version: 7 }], warehouses: [], feed_products: [], feed_lots: [], capabilities: {}, business_timezones: { 'base-a': 'Asia/Shanghai' } })
    if (path.endsWith('/units/pond-a/cycles')) return page([cycle('pond-a'), cycle('pond-a', 'previous-a', 'CLOSED')])
    if (path.endsWith('/units/pond-b/cycles')) return page([cycle('pond-b')])
    if (path.endsWith('/units/pond-d/cycles')) return page([cycle('pond-d')])
    if (path.endsWith('/units/other-base/cycles')) return page([cycle('other-base')])
    if (path.split('?')[0].endsWith('/templates/transfer-template/versions')) return page([{ template_id: 'transfer-template', version: 7, required_attachments: 0, fields: [{ key: 'site_note', label: '现场说明', value_type: 'STRING' }] }])
    if (path.endsWith('/production/events') && init.method === 'POST') { posted.push(JSON.parse(String(init.body))); return data({ record_id: 'record', revision: 1, effect_status: 'POSTED', review_status: 'PENDING', discrepancies: [] }) }
    return page([])
  }))
})
afterEach(() => vi.unstubAllGlobals())
async function openTransfer() {
  render(<FarmWorkspace />)
  await screen.findByRole('option', { name: '转塘测试公司' })
  fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } })
  await screen.findByRole('navigation', { name: '生产管理分区' })
  fireEvent.click(screen.getByRole('button', { name: '批次与作业' }))
  fireEvent.click(screen.getByRole('button', { name: '记录分塘／转塘' }))
  return within(screen.getByRole('dialog', { name: '记录分塘／转塘' }))
}
async function selectSource() {
  fireEvent.change(screen.getByLabelText('源塘'), { target: { value: 'pond-a' } })
  await waitFor(() => expect(screen.getByLabelText('来源塘期')).toHaveValue('pond-a-current'))
}
function fillTransfer() {
  fireEvent.change(screen.getByLabelText('实际转出数量'), { target: { value: '10' } })
  fireEvent.change(screen.getByLabelText('目标塘1'), { target: { value: 'pond-b' } })
  fireEvent.change(screen.getByLabelText('目标塘1实际转入数量'), { target: { value: '7' } })
}

it('仅按重量转塘：每个去向至少录入一项，缺失尾数按未知提交', async () => {
  const dialog = await openTransfer()
  await selectSource()
  fireEvent.change(dialog.getByLabelText('目标塘1'), { target: { value: 'pond-b' } })
  fireEvent.change(dialog.getByLabelText('实际转出重量（公斤）'), { target: { value: '12.5' } })
  const save = dialog.getByRole('button', { name: '记录分塘／转塘' })
  fireEvent.click(save)
  expect(await dialog.findByRole('alert')).toHaveTextContent('目标塘1实际转入的尾数与重量至少填写一项')
  expect(posted).toHaveLength(0)
  fireEvent.change(dialog.getByLabelText('目标塘1实际转入重量（公斤）'), { target: { value: '12.5' } })
  fireEvent.click(save)
  await waitFor(() => expect(posted).toHaveLength(1))
  expect(posted[0]).toMatchObject({
    source: { cycle_id: 'pond-a-current', count: null, weight_kg: '12.5' },
    destinations: [{ unit_id: 'pond-b', count: null, weight_kg: '12.5' }],
  })
})

it('转塘目标行有独立窄屏单列样式，选择和数量保持同一行组且不提交', async () => {
  const dialog = await openTransfer()
  const row = dialog.getByLabelText('目标塘1').closest('.farm-transfer-target-row')
  expect(row).toHaveClass('farm-formula-input')
  expect(dialog.getByLabelText('目标塘1实际转入数量').closest('.farm-transfer-target-row')).toBe(row)
  const css = readFileSync('src/farm-workspace.css', 'utf8')
  expect(css).toMatch(/@media\(max-width:600px\)\s*\{\s*\.farm-transfer-target-row\s*\{\s*flex-direction:column;\s*align-items:stretch;/)
  expect(css).toMatch(/\.farm-transfer-target-row > label\s*\{\s*flex:none;\s*min-width:0;\s*width:100%;/)
  expect(posted).toHaveLength(0)
})

const originalTransfer = {
  event_type: 'TRANSFER', occurred_at: '2026-10-05T04:30:27.123456+00:00', note: '原现场说明',
  source: { cycle_id: 'previous-a', count: '10.125', weight_kg: '7.250', measurement_basis: 'ESTIMATED' },
  destinations: [
    { unit_id: 'pond-b', cycle_id: 'pond-b-previous', count: '6.125', weight_kg: '3.500', measurement_basis: 'REPORTED' },
    { unit_id: 'pond-c', cycle_id: 'pond-c-current', count: '4.000', weight_kg: '3.750', measurement_basis: 'MEASURED' },
  ],
  template_ref: { template_id: 'transfer-template', version: 7 }, extra_values: { site_note: '原模板说明' }, attachments: ['original-attachment'],
}
async function openTransferCorrection(original: Record<string, unknown> = originalTransfer) {
  permissions.push('production.read', 'records.correct')
  const prior = handle
  handle = (path, init) => {
    const response = prior(path, init); if (response) return response
    if (path.includes('/sync/receipts/')) return data({ reason_code: 'RESOURCE_NOT_FOUND', message: '尚无回执' }, 404)
    if (path.endsWith('/production/events') && (!init.method || init.method === 'GET')) return page([{ record_id: 'transfer-record', event_type: 'TRANSFER' }])
    if (path.endsWith('/records/transfer-record')) return data({ record: { record_id: 'transfer-record', record_kind: 'TRANSFER' }, current_revision: { operation: 'CREATE', occurred_at: original.occurred_at }, revision: 4, review_status: 'PENDING', allowed_actions: ['CORRECT'], payload: original, production_lines: [{ unit_id: 'pond-a', cycle_id: 'previous-a', direction: 'OUT', count_value: '10.125' }, { unit_id: 'pond-b', cycle_id: 'pond-b-previous', direction: 'IN', count_value: '6.125' }, { unit_id: 'pond-c', cycle_id: 'pond-c-current', direction: 'IN', count_value: '4.000' }], inventory_lines: [] })
    if (path.endsWith('/records/transfer-record/corrections') && init.method === 'POST') { posted.push(JSON.parse(String(init.body))); return data({ record_id: 'transfer-record', revision: 5, revision_id: 'transfer-revision-5', effect_status: 'POSTED', review_status: 'PENDING' }) }
    return undefined
  }
  render(<FarmWorkspace />)
  await screen.findByRole('option', { name: '转塘测试公司' })
  fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } })
  fireEvent.click(await screen.findByRole('button', { name: '批次与作业' }))
  fireEvent.click(await within(screen.getByRole('region', { name: '逐次作业' })).findByRole('button', { name: '查看详情' }))
  fireEvent.click(await screen.findByRole('button', { name: '更正作业内容' }))
  return within(await screen.findByRole('dialog', { name: '提交完整记录更正' }))
}

it('转塘更正复用源塘和多目标编辑，保留原轮次、独立依据、重量和未编辑时间精度', async () => {
  const dialog = await openTransferCorrection()
  await waitFor(() => expect(dialog.getByLabelText('来源塘期')).toHaveValue('previous-a'))
  expect(dialog.getByLabelText('源塘')).toHaveValue('pond-a')
  expect(dialog.getByLabelText('目标塘1')).toHaveValue('pond-b')
  expect(dialog.getByLabelText('目标塘2')).toHaveValue('pond-c')
  expect(dialog.queryByLabelText('实际转出 塘期')).not.toBeInTheDocument()
  expect(dialog.queryByText('pond-b-previous')).not.toBeInTheDocument()
  fireEvent.change(dialog.getByLabelText('实际转出数量'), { target: { value: '11.125' } })
  fireEvent.change(dialog.getByRole('combobox', { name: '数量依据' }), { target: { value: 'MEASURED' } })
  fireEvent.change(dialog.getByLabelText('目标塘1实际转入数量'), { target: { value: '7.125' } })
  fireEvent.change(dialog.getByLabelText('目标塘1数量依据'), { target: { value: 'ESTIMATED' } })
  fireEvent.change(dialog.getByLabelText('更正／撤销原因'), { target: { value: '核对现场转塘数量' } })
  fireEvent.click(dialog.getByRole('button', { name: '提交完整记录更正' }))
  await waitFor(() => expect(posted).toHaveLength(1))
  expect(posted[0]).toMatchObject({ expected_version: 4, reason: '核对现场转塘数量', production: { ...originalTransfer, source: { ...originalTransfer.source, count: '11.125', measurement_basis: 'MEASURED' }, destinations: [{ ...originalTransfer.destinations[0], count: '7.125', measurement_basis: 'ESTIMATED' }, originalTransfer.destinations[1]] } })
  expect((posted[0].production as Record<string, unknown>).client_command_id).toBe(posted[0].client_command_id)
})

it('转塘更正更换目标塘清除旧轮次，增减目标不自动分摊其它行', async () => {
  const dialog = await openTransferCorrection()
  await waitFor(() => expect(dialog.getByLabelText('来源塘期')).toHaveValue('previous-a'))
  fireEvent.click(dialog.getByRole('button', { name: '移除目标塘2' }))
  fireEvent.change(dialog.getByLabelText('目标塘1'), { target: { value: 'pond-c' } })
  expect(dialog.getByLabelText('目标塘1实际转入数量')).toHaveValue('6.125')
  fireEvent.click(dialog.getByRole('button', { name: '增加目标塘' }))
  fireEvent.change(dialog.getByLabelText('目标塘2'), { target: { value: 'pond-b' } })
  fireEvent.change(dialog.getByLabelText('目标塘2实际转入数量'), { target: { value: '4.000' } })
  fireEvent.change(dialog.getByLabelText('更正／撤销原因'), { target: { value: '核对实际接收塘' } })
  fireEvent.click(dialog.getByRole('button', { name: '提交完整记录更正' }))
  await waitFor(() => expect(posted).toHaveLength(1))
  const changed = (posted[0].production as Record<string, unknown>).destinations as Array<Record<string, unknown>>
  expect(changed).toHaveLength(2)
  expect(changed[0]).toMatchObject({ unit_id: 'pond-c', cycle_id: null, count: '6.125', weight_kg: '3.500', measurement_basis: 'REPORTED' })
  expect(changed[1]).toMatchObject({ unit_id: 'pond-b', count: '4.000' })
  expect(changed[1].cycle_id).toBeFalsy()
})

it('转塘更正源目录未完整分页不提交，也不改选当前轮次', async () => {
  let finish: ((response: Response) => void) | undefined
  handle = path => path.endsWith('/units/pond-a/cycles') ? data({ items: [cycle('pond-a')], has_more: true, next_cursor: 'old-source' }) : path.endsWith('/units/pond-a/cycles?cursor=old-source') ? new Promise<Response>(resolve => { finish = resolve }) : undefined
  const dialog = await openTransferCorrection()
  await waitFor(() => expect(finish).toBeDefined())
  expect(dialog.getByLabelText('来源塘期')).toHaveValue('previous-a')
  expect(dialog.getByRole('button', { name: '提交完整记录更正' })).toBeDisabled()
  await act(async () => finish!(page([cycle('pond-a', 'previous-a', 'CLOSED')])))
  await waitFor(() => expect(dialog.getByRole('button', { name: '提交完整记录更正' })).toBeEnabled())
  expect(dialog.getByLabelText('来源塘期')).toHaveValue('previous-a')
  expect(posted).toHaveLength(0)
})

it.each([403, 503])('转塘更正源目录%s失败时原输入和轮次不丢，重读成功前禁提交', async status => {
  handle = path => path.endsWith('/units/pond-a/cycles') ? data({ reason_code: status === 403 ? 'SCOPE_FORBIDDEN' : 'RETRYABLE_UNAVAILABLE', message: '轮次暂不可读' }, status) : undefined
  const dialog = await openTransferCorrection()
  await waitFor(() => expect(dialog.getByRole('button', { name: '提交完整记录更正' })).toBeDisabled())
  expect(dialog.getByLabelText('来源塘期')).toHaveValue('previous-a')
  expect(dialog.getByLabelText('目标塘1实际转入数量')).toHaveValue('6.125')
  expect(await dialog.findByRole('alert')).toBeVisible()
  handle = () => undefined
  fireEvent.click(dialog.getByRole('button', { name: '重新读取塘期' }))
  await waitFor(() => expect(dialog.getByRole('button', { name: '提交完整记录更正' })).toBeEnabled())
  expect(dialog.getByLabelText('来源塘期')).toHaveValue('previous-a')
  expect(posted).toHaveLength(0)
})

it('转塘更正原来源轮次不再可用时保留待核对选择，不自动换成另一个当前轮次', async () => {
  handle = path => path.endsWith('/units/pond-a/cycles') ? page([cycle('pond-a')]) : undefined
  const dialog = await openTransferCorrection()
  await dialog.findByRole('option', { name: /^养殖中：/ })
  expect(dialog.getByLabelText('来源塘期')).toHaveValue('previous-a')
  expect(dialog.getByRole('button', { name: '提交完整记录更正' })).toBeDisabled()
  expect(posted).toHaveLength(0)
})

it('转塘更正未知结果保留完整嵌套正文和CAS及原UUID，不由再次读取目录重建', async () => {
  handle = (path, init) => {
    if (path.endsWith('/records/transfer-record/corrections') && init.method === 'POST') { posted.push(JSON.parse(String(init.body))); return posted.length === 1 ? data({ reason_code: 'RETRYABLE_UNAVAILABLE', message: '结果尚未确认' }, 503) : data({ record_id: 'transfer-record', revision: 5, revision_id: 'transfer-revision-5' }) }
    return undefined
  }
  const dialog = await openTransferCorrection()
  await waitFor(() => expect(dialog.getByRole('button', { name: '提交完整记录更正' })).toBeEnabled())
  fireEvent.change(dialog.getByLabelText('更正／撤销原因'), { target: { value: '核对原目标数量' } })
  fireEvent.click(dialog.getByRole('button', { name: '提交完整记录更正' }))
  await dialog.findByRole('button', { name: '用原操作重试' })
  expect(dialog.getByLabelText('源塘')).toBeDisabled()
  expect(dialog.getByLabelText('目标塘1')).toBeDisabled()
  expect(dialog.getByLabelText('目标塘1数量依据')).toBeDisabled()
  expect(dialog.getByRole('button', { name: '增加目标塘' })).toBeDisabled()
  expect(dialog.getByRole('button', { name: '关闭' })).toBeDisabled()
  fireEvent.click(dialog.getByRole('button', { name: '用原操作重试' }))
  await waitFor(() => expect(posted).toHaveLength(2))
  expect(posted[1]).toEqual(posted[0])
  expect(posted[0]).toMatchObject({ expected_version: 4, production: originalTransfer })
})

it('转塘更正保留只报重量的原行与cycle-only目标，不补造尾数或更换轮次', async () => {
  const targetWithoutUnit = Object.fromEntries(Object.entries(originalTransfer.destinations[0]).filter(([key]) => key !== 'unit_id'))
  const original = { ...originalTransfer, source: { ...originalTransfer.source, count: null }, destinations: [{ ...targetWithoutUnit, count: null }] }
  const dialog = await openTransferCorrection(original)
  await waitFor(() => expect(dialog.getByRole('button', { name: '提交完整记录更正' })).toBeEnabled())
  expect(dialog.getByLabelText('目标塘1')).toHaveValue('pond-b')
  expect(dialog.getByLabelText('目标塘1实际转入数量')).toHaveValue('')
  fireEvent.change(dialog.getByLabelText('更正／撤销原因'), { target: { value: '仅核对重量记录' } })
  fireEvent.click(dialog.getByRole('button', { name: '提交完整记录更正' }))
  await waitFor(() => expect(posted).toHaveLength(1))
  expect(posted[0]).toMatchObject({ production: original })
  expect(((posted[0].production as Record<string, unknown>).destinations as Array<Record<string, unknown>>)[0]).not.toHaveProperty('unit_id')
})

it('转塘更正遇后端轮次冲突保留输入，不清原轮次或自动另建新记录', async () => {
  handle = (path, init) => {
    if (path.endsWith('/records/transfer-record/corrections') && init.method === 'POST') { posted.push(JSON.parse(String(init.body))); return data({ reason_code: 'VERSION_CONFLICT', message: '本单元历史轮次存在冲突，请指定并核对塘期' }, 409) }
    return undefined
  }
  const dialog = await openTransferCorrection()
  await waitFor(() => expect(dialog.getByRole('button', { name: '提交完整记录更正' })).toBeEnabled())
  fireEvent.change(dialog.getByLabelText('目标塘1实际转入数量'), { target: { value: '7.000' } })
  fireEvent.change(dialog.getByLabelText('更正／撤销原因'), { target: { value: '保留本次现场核对' } })
  fireEvent.click(dialog.getByRole('button', { name: '提交完整记录更正' }))
  await dialog.findByText('服务器当前版本；上方输入已保留。')
  expect(dialog.getByLabelText('来源塘期')).toHaveValue('previous-a')
  expect(dialog.getByLabelText('目标塘1实际转入数量')).toHaveValue('7.000')
  expect(dialog.getByRole('button', { name: '提交完整记录更正' })).toBeDisabled()
  expect(posted).toHaveLength(1)
  expect(posted[0]).toMatchObject({ production: { source: { cycle_id: 'previous-a' }, destinations: [{ cycle_id: 'pond-b-previous' }, { cycle_id: 'pond-c-current' }] } })
})

it('更正换源A到同基地D，B和C的原数量重量依据与轮次全部保留', async () => {
  const dialog = await openTransferCorrection()
  await waitFor(() => expect(dialog.getByRole('button', { name: '提交完整记录更正' })).toBeEnabled())
  fireEvent.change(dialog.getByLabelText('源塘'), { target: { value: 'pond-d' } })
  expect(dialog.getByLabelText('目标塘1')).toHaveValue('pond-b')
  expect(dialog.getByLabelText('目标塘2')).toHaveValue('pond-c')
  expect(dialog.getByLabelText('目标塘1实际转入数量')).toHaveValue('6.125')
  expect(dialog.getByLabelText('目标塘2实际转入重量（公斤）')).toHaveValue('3.750')
  expect(dialog.getByLabelText('目标塘2数量依据')).toHaveValue('MEASURED')
  await dialog.findByRole('option', { name: /^养殖中：/ })
  expect(dialog.getByLabelText('来源塘期')).toHaveValue('')
  fireEvent.change(dialog.getByLabelText('来源塘期'), { target: { value: 'pond-d-current' } })
  fireEvent.change(dialog.getByLabelText('更正／撤销原因'), { target: { value: '核对原始转出塘' } })
  fireEvent.click(dialog.getByRole('button', { name: '提交完整记录更正' }))
  await waitFor(() => expect(posted).toHaveLength(1))
  expect(posted[0]).toMatchObject({ production: { source: { cycle_id: 'pond-d-current', count: '10.125', weight_kg: '7.250', measurement_basis: 'ESTIMATED' }, destinations: originalTransfer.destinations } })
})

it('更正源改成B仅清B目标绑定并要求重选，B原数量重量依据与C原轮次保留', async () => {
  const dialog = await openTransferCorrection()
  await waitFor(() => expect(dialog.getByRole('button', { name: '提交完整记录更正' })).toBeEnabled())
  fireEvent.change(dialog.getByLabelText('源塘'), { target: { value: 'pond-b' } })
  expect(dialog.getByLabelText('目标塘1')).toHaveValue('')
  expect(dialog.getByLabelText('目标塘1实际转入数量')).toHaveValue('6.125')
  expect(dialog.getByLabelText('目标塘1实际转入重量（公斤）')).toHaveValue('3.500')
  expect(dialog.getByLabelText('目标塘1数量依据')).toHaveValue('REPORTED')
  expect(dialog.getByLabelText('目标塘2')).toHaveValue('pond-c')
  expect(dialog.getByText('请选择新的目标塘')).toBeVisible()
  await dialog.findByRole('option', { name: /^养殖中：/ })
  fireEvent.change(dialog.getByLabelText('来源塘期'), { target: { value: 'pond-b-current' } })
  expect(dialog.getByRole('button', { name: '提交完整记录更正' })).toBeDisabled()
  fireEvent.change(dialog.getByLabelText('目标塘1'), { target: { value: 'pond-d' } })
  expect(dialog.queryByText('请选择新的目标塘')).not.toBeInTheDocument()
  fireEvent.change(dialog.getByLabelText('更正／撤销原因'), { target: { value: '核对转出与接收塘' } })
  fireEvent.click(dialog.getByRole('button', { name: '提交完整记录更正' }))
  await waitFor(() => expect(posted).toHaveLength(1))
  expect(posted[0]).toMatchObject({ production: { destinations: [{ unit_id: 'pond-d', cycle_id: null, count: '6.125', weight_kg: '3.500', measurement_basis: 'REPORTED' }, originalTransfer.destinations[1]] } })
})

it('更正源换到异基地时逐行保留数量重量依据但清除非法绑定，不能提交', async () => {
  const dialog = await openTransferCorrection()
  await waitFor(() => expect(dialog.getByRole('button', { name: '提交完整记录更正' })).toBeEnabled())
  fireEvent.change(dialog.getByLabelText('源塘'), { target: { value: 'other-base' } })
  expect(dialog.getByLabelText('目标塘1')).toHaveValue('')
  expect(dialog.getByLabelText('目标塘2')).toHaveValue('')
  expect(dialog.getByLabelText('目标塘1实际转入数量')).toHaveValue('6.125')
  expect(dialog.getByLabelText('目标塘2实际转入数量')).toHaveValue('4.000')
  expect(dialog.getByLabelText('目标塘2实际转入重量（公斤）')).toHaveValue('3.750')
  expect(dialog.getByLabelText('目标塘2数量依据')).toHaveValue('MEASURED')
  expect(dialog.getAllByText('请选择新的目标塘')).toHaveLength(2)
  await dialog.findByRole('option', { name: /^养殖中：/ })
  fireEvent.change(dialog.getByLabelText('来源塘期'), { target: { value: 'other-base-current' } })
  expect(dialog.getByRole('button', { name: '提交完整记录更正' })).toBeDisabled()
  expect(posted).toHaveLength(0)
})

it('不依赖生产历史读取，从授权塘自动带当前轮次，多目标原数量与模板备注按原合同提交', async () => {
  const dialog = await openTransfer()
  expect(dialog.queryByLabelText('源塘期编号')).not.toBeInTheDocument()
  expect(dialog.queryByText(/每行：单元编号/)).not.toBeInTheDocument()
  await selectSource(); fillTransfer()
  expect(within(screen.getByLabelText('目标塘1')).queryByRole('option', { name: /34号塘|乙基地/ })).not.toBeInTheDocument()
  expect(dialog.queryByText('pond-a-current')).not.toBeInTheDocument()
  fireEvent.click(dialog.getByRole('button', { name: '增加目标塘' }))
  expect(within(screen.getByLabelText('目标塘2')).queryByRole('option', { name: /35号塘/ })).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('目标塘2'), { target: { value: 'pond-c' } })
  fireEvent.change(screen.getByLabelText('目标塘2实际转入数量'), { target: { value: '2.125' } })
  fireEvent.change(screen.getByLabelText('数量依据'), { target: { value: 'ESTIMATED' } })
  fireEvent.change(screen.getByLabelText('备注'), { target: { value: '原样记录差异' } })
  fireEvent.change(screen.getByLabelText('公司字段模板（选填）'), { target: { value: 'transfer-template' } })
  fireEvent.change(await screen.findByLabelText('现场说明'), { target: { value: '保留模板字段' } })
  expect(dialog.getByText(/转出与转入数量不一致时仍记录/)).toBeVisible()
  fireEvent.click(dialog.getByRole('button', { name: '记录分塘／转塘' }))
  await waitFor(() => expect(posted).toHaveLength(1))
  expect(posted[0]).toMatchObject({ event_type: 'TRANSFER', source: { cycle_id: 'pond-a-current', count: '10', measurement_basis: 'ESTIMATED' }, destinations: [{ unit_id: 'pond-b', count: '7', measurement_basis: 'ESTIMATED' }, { unit_id: 'pond-c', count: '2.125', measurement_basis: 'ESTIMATED' }], note: '原样记录差异', template_ref: { template_id: 'transfer-template', version: 7 }, extra_values: { site_note: '保留模板字段' }, attachments: [] })
  expect(posted[0]).not.toHaveProperty('from_cycle_id'); expect(posted[0]).not.toHaveProperty('quantity_basis')
  expect(requests.some(path => path.includes('/workspace'))).toBe(false)
})

it('历史补记可显式选择已结束轮次并按原周期提交', async () => {
  const dialog = await openTransfer(); await selectSource(); fillTransfer()
  fireEvent.change(screen.getByLabelText('来源塘期'), { target: { value: 'previous-a' } })
  fireEvent.change(screen.getByLabelText('发生时间'), { target: { value: '2026-10-05T12:00' } })
  fireEvent.click(dialog.getByRole('button', { name: '记录分塘／转塘' }))
  await waitFor(() => expect(posted).toHaveLength(1)); expect(posted[0].source).toMatchObject({ cycle_id: 'previous-a' })
})

it('换源塘丢弃旧塘迟到周期，旧目标与周期不沿用，换公司关闭表单', async () => {
  let release: ((response: Response) => void) | undefined
  handle = path => path.endsWith('/units/pond-a/cycles') ? new Promise<Response>(resolve => { release = resolve }) : undefined
  const dialog = await openTransfer()
  fireEvent.change(screen.getByLabelText('源塘'), { target: { value: 'pond-a' } })
  await waitFor(() => expect(release).toBeDefined())
  fireEvent.change(screen.getByLabelText('目标塘1'), { target: { value: 'pond-c' } })
  fireEvent.change(screen.getByLabelText('源塘'), { target: { value: 'pond-b' } })
  await waitFor(() => expect(screen.getByLabelText('来源塘期')).toHaveValue('pond-b-current'))
  expect(screen.getByLabelText('目标塘1')).toHaveValue(''); expect(screen.getByLabelText('目标塘1实际转入数量')).toHaveValue('')
  await act(async () => { release!(page([cycle('pond-a')])) })
  expect(screen.getByLabelText('来源塘期')).toHaveValue('pond-b-current')
  expect(dialog.queryByRole('option', { name: /pond-a-current/ })).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: 'company-b' } })
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument()); expect(posted).toHaveLength(0)
})

it('周期完整分页后才自动选择末页当前轮次，首段或异常周期不能拿来提交', async () => {
  let release: ((response: Response) => void) | undefined
  handle = path => path.endsWith('/units/pond-a/cycles') ? data({ items: [cycle('pond-a', 'old-a', 'CLOSED')], has_more: true, next_cursor: 'last+page' }) : path.includes('/units/pond-a/cycles?cursor=') ? new Promise<Response>(resolve => { release = resolve }) : undefined
  const dialog = await openTransfer()
  fireEvent.change(screen.getByLabelText('源塘'), { target: { value: 'pond-a' } })
  await waitFor(() => expect(release).toBeDefined()); expect(screen.getByLabelText('来源塘期')).toHaveValue(''); expect(dialog.getByRole('button', { name: '记录分塘／转塘' })).toBeDisabled()
  await act(async () => { release!(page([cycle('pond-a', 'last-cycle')])) })
  await waitFor(() => expect(screen.getByLabelText('来源塘期')).toHaveValue('last-cycle'))
  expect(within(screen.getByLabelText('来源塘期')).getAllByRole('option')).toHaveLength(3)
  expect(requests.some(path => path.endsWith('?cursor=last%2Bpage'))).toBe(true)
})

it.each([403, 503])('源周期读取%s失败清空周期并禁提交，重新读取后仍可继续', async status => {
  handle = path => path.endsWith('/units/pond-a/cycles') ? data({ reason_code: status === 403 ? 'SCOPE_FORBIDDEN' : 'RETRYABLE_UNAVAILABLE', message: '周期暂不可读' }, status) : undefined
  const dialog = await openTransfer(); fireEvent.change(screen.getByLabelText('源塘'), { target: { value: 'pond-a' } })
  expect(await screen.findByRole('alert')).toHaveTextContent(status === 403 ? '当前账号没有此公司或资源的操作权限。' : '周期暂不可读'); expect(screen.getByLabelText('来源塘期')).toHaveValue(''); expect(dialog.getByRole('button', { name: '记录分塘／转塘' })).toBeDisabled()
  handle = () => undefined
  fireEvent.click(dialog.getByRole('button', { name: '重新读取塘期' }))
  await waitFor(() => expect(screen.getByLabelText('来源塘期')).toHaveValue('pond-a-current')); expect(posted).toHaveLength(0)
})

it('未知结果冻结源目标模板与同一命令，重试不重复创建或改变原数量', async () => {
  let attempts = 0
  handle = (path, init) => {
    if (path.endsWith('/production/events') && init.method === 'POST') { attempts++; posted.push(JSON.parse(String(init.body))); return attempts === 1 ? data({ reason_code: 'RETRYABLE_UNAVAILABLE', message: '回执暂未确认' }, 503) : data({ record_id: 'same-record', revision: 1 }) }
    return undefined
  }
  const dialog = await openTransfer(); await selectSource(); fillTransfer()
  fireEvent.click(dialog.getByRole('button', { name: '记录分塘／转塘' }))
  expect(await screen.findByRole('button', { name: '用原操作重试' })).toBeVisible()
  expect(screen.getByLabelText('源塘')).toBeDisabled(); expect(screen.getByLabelText('来源塘期')).toBeDisabled(); expect(screen.getByLabelText('目标塘1')).toBeDisabled(); expect(dialog.getByRole('button', { name: '增加目标塘' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '用原操作重试' }))
  await waitFor(() => expect(posted).toHaveLength(2)); expect(posted[1]).toEqual(posted[0])
})

it('无转塘权限不显示转塘入口', async () => {
  permissions = ['production.read']
  render(<FarmWorkspace />); await screen.findByRole('option', { name: '转塘测试公司' }); fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } }); await screen.findByRole('navigation', { name: '生产管理分区' }); fireEvent.click(screen.getByRole('button', { name: '批次与作业' }))
  expect(screen.queryByRole('button', { name: '记录分塘／转塘' })).not.toBeInTheDocument()
})

it('只有历史周期时保留人工选择，非法数量不发送；移除目标行不影响其余值', async () => {
  handle = path => path.endsWith('/units/pond-a/cycles') ? page([cycle('pond-a', 'old-a', 'CLOSED')]) : undefined
  const dialog = await openTransfer(); fireEvent.change(screen.getByLabelText('源塘'), { target: { value: 'pond-a' } })
  await screen.findByRole('option', { name: /^已结束：/ }); expect(screen.getByLabelText('来源塘期')).toHaveValue(''); expect(dialog.getByRole('button', { name: '记录分塘／转塘' })).toBeDisabled()
  fireEvent.change(screen.getByLabelText('来源塘期'), { target: { value: 'old-a' } }); fillTransfer()
  fireEvent.click(dialog.getByRole('button', { name: '增加目标塘' })); fireEvent.change(screen.getByLabelText('目标塘2'), { target: { value: 'pond-c' } }); fireEvent.change(screen.getByLabelText('目标塘2实际转入数量'), { target: { value: '3' } })
  fireEvent.click(dialog.getByRole('button', { name: '移除目标塘2' })); expect(screen.getByLabelText('目标塘1实际转入数量')).toHaveValue('7')
  fireEvent.change(screen.getByLabelText('实际转出数量'), { target: { value: '0' } }); fireEvent.submit(dialog.getByRole('button', { name: '记录分塘／转塘' }).closest('form')!)
  expect(await screen.findByRole('alert')).toHaveTextContent(/须为大于零的数量/); expect(posted).toHaveLength(0)
})
