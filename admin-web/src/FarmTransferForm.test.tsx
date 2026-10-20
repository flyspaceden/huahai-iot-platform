import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import FarmWorkspace from './FarmWorkspace'

const company = 'transfer-company'
const units = [
  { unit_id: 'pond-a', station_id: 'base-a', name: '34号塘', unit_type: 'POND' },
  { unit_id: 'pond-b', station_id: 'base-a', name: '35号塘', unit_type: 'POND' },
  { unit_id: 'pond-c', station_id: 'base-a', name: '36号塘', unit_type: 'POND' },
  { unit_id: 'other-base', station_id: 'base-b', name: '1号塘', unit_type: 'POND' },
]
const cycle = (unit: string, id = unit + '-current', state = 'OPEN') => ({ cycle_id: id, unit_id: unit, state, opened_at: '2026-10-01T00:00:00Z', closed_at: state === 'CLOSED' ? '2026-10-10T00:00:00Z' : null })
const data = (value: unknown, status = 200) => new Response(JSON.stringify(status < 400 ? { data: value } : { error: value }), { status, headers: { 'Content-Type': 'application/json' } })
const page = (items: unknown[]) => data({ items, has_more: false, next_cursor: null })
let permissions: string[], posted: Array<Record<string, unknown>>, requests: string[]
let handle: (path: string, init: RequestInit) => Response | Promise<Response> | undefined
beforeEach(() => {
  permissions = ['production.transfer', 'structure.unit.read', 'structure.station.read']; posted = []; requests = []; handle = () => undefined
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    requests.push(path)
    const custom = handle(path, init); if (custom) return custom
    if (path.endsWith('/auth/session/bootstrap')) return data({ csrf_token: 'test-only' })
    if (path.split('?')[0].endsWith('/me/companies')) return page([{ organization_id: company, name: '转塘测试公司' }, { organization_id: 'company-b', name: '另一测试公司' }])
    if (path.endsWith('/auth/company-context')) return data({ access_token: 'test-only' })
    if (path.endsWith('/bootstrap')) return data({ organization: { organization_id: company, name: '转塘测试公司' }, member: { user_id: 'user', role_code: 'FARMER', scope_mode: 'SCOPED', is_reviewer: false, permissions }, stations: [{ station_id: 'base-a', name: '甲基地' }, { station_id: 'base-b', name: '乙基地' }], groups: [], units, species: [], templates: [{ template_id: 'transfer-template', name: '转塘记录模板', current_version: 7 }], warehouses: [], feed_products: [], feed_lots: [], capabilities: {}, business_timezones: { 'base-a': 'Asia/Shanghai' } })
    if (path.endsWith('/units/pond-a/cycles')) return page([cycle('pond-a'), cycle('pond-a', 'previous-a', 'CLOSED')])
    if (path.endsWith('/units/pond-b/cycles')) return page([cycle('pond-b')])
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
