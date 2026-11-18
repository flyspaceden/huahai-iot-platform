import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import FarmWorkspace from './FarmWorkspace'
import { FarmClient } from './api/farm'

const company = '10000000-0000-4000-8000-000000000001'
const bootstrap = { organization: { organization_id: company, name: '测试公司' }, member: { user_id: 'member', role_code: 'PHOTO_MANAGER', scope_mode: 'ALL', is_reviewer: false, permissions: ['production.read', 'production.stock', 'production.mortality', 'photos.read', 'documents.read', 'documents.create', 'counting.read'] }, stations: [], groups: [], units: [], species: [], warehouses: [], feed_products: [], feed_lots: [], capabilities: { counting: false, photo_upload: true, iot_read: false }, business_timezones: {} }
const data = (value: unknown, status = 200) => new Response(JSON.stringify(status < 400 ? { data: value } : { error: value }), { status, headers: { 'Content-Type': 'application/json' } })
let calls: Array<{ path: string; body: unknown }>
beforeEach(() => {
  sessionStorage.clear()
  calls = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    calls.push({ path, body: init.body ? JSON.parse(String(init.body)) : undefined })
    if (path.endsWith('/auth/session/bootstrap')) return data({ csrf_token: 'csrf' })
    if (path.split('?')[0].endsWith('/me/companies')) return data({ items: [{ organization_id: company, name: '测试公司' }], has_more: false, next_cursor: null })
    if (path.endsWith('/auth/company-context')) return data({ access_token: 'scoped' })
    if (path.endsWith('/bootstrap')) return data(bootstrap)
    if (path.endsWith('/overview-settings')) return data({ version: 0, metric_codes: [41206], metric_options: [{ code: 41206, label: '溶氧', unit: 'mg/L' }] })
    if (path.endsWith('/photos/photo/assignment-history')) return data({ items: [{ assignment_version: 1, assignment_status: 'UNASSIGNED' }] })
    if (path.endsWith('/photos/photo')) return data({ photo_id: 'photo', revision: 1, assignment_version: 1, allowed_actions: ['VIEW'], note: '仅查看照片', assignment_status: 'UNASSIGNED' })
    if (path.endsWith('/photos')) return data({ items: [{ photo_id: 'photo', assignment_status: 'UNASSIGNED' }], has_more: false, next_cursor: null })
    return data({ items: [], next_cursor: null, has_more: false })
  }))
})
afterEach(() => vi.unstubAllGlobals())

it.each(['permission', 'unit', 'actor', 'bootstrap403'].flatMap(loss => ['first', 'next'].map(phase => [loss, phase])))('P9日汇总权限：%s变化时拒绝%s迟到页并清私域资料', async (loss, phase) => {
  const original = globalThis.fetch
  let changed = false, release!: (value: Response) => void, bootstrapReads = 0
  const oldPage = { items: [{ business_date: '2026-11-08', event_type: 'TRANSFER', direction: 'IN', count: '10', count_is_complete: true, weight_kg: '1', weight_is_complete: true, event_count: 1 }], has_more: true, next_cursor: 'next' }
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) {
      bootstrapReads += 1
      if (changed && loss === 'bootstrap403') return data({ reason_code: 'SCOPE_FORBIDDEN', message: '公司访问已撤回' }, 403)
      return data({ ...bootstrap, member: { ...bootstrap.member, user_id: changed && loss === 'actor' ? 'new-actor' : 'member', permissions: changed && loss === 'permission' ? ['photos.read'] : bootstrap.member.permissions }, units: changed && loss === 'unit' ? [] : [{ unit_id: 'pond', name: '一号塘', status: 'ACTIVE' }] })
    }
    if (path.includes('/units/pond/daily-totals')) {
      if (phase === 'first' || path.includes('cursor=next')) return new Promise<Response>(resolve => { release = resolve })
      return data(oldPage)
    }
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '批次与作业' })); fireEvent.click(screen.getByRole('button', { name: '日汇总' }))
  if (phase === 'next') { await screen.findByRole('table', { name: '按日作业汇总' }); fireEvent.click(screen.getByRole('button', { name: '下一页' })) }
  await waitFor(() => expect(release).toBeTypeOf('function'))
  changed = true
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '刷新工作台' })); await Promise.resolve() })
  await waitFor(() => expect(bootstrapReads).toBe(2))
  const retainedOldPage = Boolean(screen.queryByRole('table', { name: '按日作业汇总' }))
  if (loss === 'permission' && phase === 'next') {
    changed = false
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '刷新工作台' })); await Promise.resolve() })
    await waitFor(() => expect(bootstrapReads).toBe(3))
  }
  await act(async () => release(data({ ...oldPage, items: [{ ...oldPage.items[0], business_date: '2026-11-09', private_marker: 'late-private-daily' }] })))
  expect(screen.queryByRole('table', { name: '按日作业汇总' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '下一页' })).not.toBeInTheDocument()
  expect(screen.queryByText('late-private-daily')).not.toBeInTheDocument()
  expect(retainedOldPage).toBe(false)
})

it.each([403, 404])('P9日汇总权限：下一页%s清页和翻页按钮', async status => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, units: [{ unit_id: 'pond', name: '一号塘' }] })
    if (path.includes('/units/pond/daily-totals')) return path.includes('cursor=next') ? data({ reason_code: status === 403 ? 'SCOPE_FORBIDDEN' : 'RESOURCE_NOT_FOUND', message: '目标塘当前不可访问' }, status) : data({ items: [{ business_date: '2026-11-08', event_type: 'TRANSFER', direction: 'IN', event_count: 1 }], has_more: true, next_cursor: 'next' })
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '批次与作业' })); fireEvent.click(screen.getByRole('button', { name: '日汇总' }))
  fireEvent.click(await screen.findByRole('button', { name: '下一页' }))
  await waitFor(() => expect(screen.queryByRole('table', { name: '按日作业汇总' })).not.toBeInTheDocument())
  expect(screen.queryByRole('button', { name: '下一页' })).not.toBeInTheDocument()
  expect(screen.getByRole('alert')).toBeVisible()
})

it('P9日汇总权限：普通网络失败保当前页可重试', async () => {
  const original = globalThis.fetch
  let attempts = 0
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, units: [{ unit_id: 'pond', name: '一号塘' }] })
    if (path.includes('/units/pond/daily-totals')) {
      if (path.includes('cursor=next') && ++attempts === 1) throw new TypeError('offline')
      return data({ items: [{ business_date: path.includes('cursor=next') ? '2026-11-09' : '2026-11-08', event_type: 'TRANSFER', direction: 'IN', event_count: 1 }], has_more: !path.includes('cursor=next'), next_cursor: 'next' })
    }
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '批次与作业' })); fireEvent.click(screen.getByRole('button', { name: '日汇总' }))
  fireEvent.click(await screen.findByRole('button', { name: '下一页' }))
  await waitFor(() => expect(screen.getByRole('button', { name: '下一页' })).toBeEnabled())
  expect(screen.getByRole('cell', { name: '2026-11-08' })).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '下一页' }))
  await screen.findByRole('cell', { name: '2026-11-09' })
  expect(attempts).toBe(2)
})

it('P9日汇总权限：仍授权的停用/已清塘目录不撤回历史页', async () => {
  const original = globalThis.fetch
  let inactive = false, release!: (value: Response) => void, bootstrapReads = 0
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) { bootstrapReads += 1; return data({ ...bootstrap, units: [{ unit_id: 'pond', name: '一号塘', status: inactive ? 'INACTIVE' : 'ACTIVE', current_cycle: null }] }) }
    if (path.includes('/units/pond/daily-totals')) return path.includes('cursor=next') ? new Promise<Response>(resolve => { release = resolve }) : data({ items: [{ business_date: '2026-11-08', event_type: 'CLOSE_CYCLE', direction: 'OBSERVATION', event_count: 1 }], has_more: true, next_cursor: 'next' })
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '批次与作业' })); fireEvent.click(screen.getByRole('button', { name: '日汇总' }))
  fireEvent.click(await screen.findByRole('button', { name: '下一页' }))
  await waitFor(() => expect(release).toBeTypeOf('function'))
  inactive = true
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '刷新工作台' })); await Promise.resolve() })
  await waitFor(() => expect(bootstrapReads).toBe(2))
  expect(screen.getByRole('cell', { name: '2026-11-08' })).toBeVisible()
  await act(async () => release(data({ items: [{ business_date: '2026-11-09', event_type: 'CLOSE_CYCLE', direction: 'OBSERVATION', event_count: 1 }], has_more: false, next_cursor: null })))
  expect(screen.getByRole('cell', { name: '2026-11-09' })).toBeVisible()
})

it.each(['close', 'company'])('P9日汇总权限：%s后迟到页不重开旧详情', async action => {
  const original = globalThis.fetch, other = '10000000-0000-4000-8000-000000000002'
  let release!: (value: Response) => void
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.split('?')[0].endsWith('/me/companies')) return data({ items: [{ organization_id: company, name: '测试公司' }, { organization_id: other, name: '另一公司' }], has_more: false, next_cursor: null })
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, organization: { organization_id: path.includes(other) ? other : company, name: path.includes(other) ? '另一公司' : '测试公司' }, units: path.includes(other) ? [] : [{ unit_id: 'pond', name: '一号塘' }] })
    if (path.includes('/units/pond/daily-totals')) return path.includes('cursor=next') ? new Promise<Response>(resolve => { release = resolve }) : data({ items: [{ business_date: '2026-11-08', event_type: 'TRANSFER', direction: 'IN', event_count: 1 }], has_more: true, next_cursor: 'next' })
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '批次与作业' })); fireEvent.click(screen.getByRole('button', { name: '日汇总' }))
  fireEvent.click(await screen.findByRole('button', { name: '下一页' }))
  await waitFor(() => expect(release).toBeTypeOf('function'))
  if (action === 'close') fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '关闭编辑' }))
  else fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: other } })
  await act(async () => release(data({ items: [{ business_date: '2026-11-09', private_marker: 'closed-private-daily' }], has_more: false, next_cursor: null })))
  if (action === 'company') await waitFor(() => expect(screen.getByLabelText('当前公司')).toHaveValue(other))
  expect(screen.queryByRole('table', { name: '按日作业汇总' })).not.toBeInTheDocument()
  expect(screen.queryByText('closed-private-daily')).not.toBeInTheDocument()
})

it.each([false, true])('P9只读展示：记录参考默认折叠并保留完整性提示，未计算=%s', async notComputable => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/production/events')) return data({ items: [{ record_id: 'folded-reference', event_type: 'MORTALITY' }], has_more: false })
    if (path.endsWith('/records/folded-reference')) return data({ record: { record_id: 'folded-reference', record_kind: 'MORTALITY' }, current_revision: { operation: 'CREATE' }, revision: 1, allowed_actions: [], payload: { event_type: 'MORTALITY', count: '5' }, production_lines: [], inventory_lines: [], source_intakes: [], source_context: { state: notComputable ? 'KNOWN' : 'PARTIAL_UNKNOWN' }, calculation_snapshots: notComputable ? [{ field_key: 'ref', label: '合成参考项', scope: 'RECORD', intake_id: null, calculated_value: null, corrected_value: null, correction_reason: null, effective_value: null, state: 'NOT_COMPUTABLE', error_code: 'FORMULA_INPUT_MISSING' }] : [] })
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(await screen.findByRole('button', { name: '查看详情' }))
  const dialog = within(await screen.findByRole('dialog'))
  const summary = await dialog.findByText(/参考计算与来源依据/)
  expect(summary.closest('details')).not.toHaveAttribute('open')
  expect(dialog.getByRole('region', { name: '作业主要信息' })).toBeVisible()
  expect(dialog.getByRole('region', { name: '参考计算结果', hidden: true })).not.toBeVisible()
  expect(dialog.getByText(notComputable ? '含待核对参考项' : '来源未完整确认')).toBeVisible()
  fireEvent.click(summary)
  expect(dialog.getByRole('region', { name: '参考计算结果' })).toBeVisible()
  expect(dialog.getByText(/仅供参考，不写入实际数量/)).toBeVisible()
})

it.each([
  ['PERMISSION_OWNER', true, true, '可管理本公司 · 复核负责人'],
  ['COMPANY_ADMIN', true, false, '可管理本公司'],
  ['COMPANY_ADMIN', false, true, '业务管理人员 · 复核负责人'],
])('P9只读展示：身份文案精简但保留复核资格 %s/%s/%s', async (role, owner, reviewer, expected) => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => path.includes('/organizations/') && path.endsWith('/bootstrap') ? data({ ...bootstrap, member: { ...bootstrap.member, role_code: role, is_company_permission_owner: owner, is_reviewer: reviewer } }) : original(path, init)))
  await selectCompany()
  expect(screen.getByLabelText('当前公司').closest('.farm-company')?.querySelector('p')).toHaveTextContent(String(expected))
  expect(screen.getByLabelText('当前公司').closest('.farm-company')).not.toHaveTextContent(' · 本公司最高负责人')
})

it('P9只读展示：日汇总紧凑展示未知与投喂，按原cursor翻页不重算', async () => {
  const original = globalThis.fetch, paths: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, units: [{ unit_id: 'pond', name: '一号塘' }] })
    if (path.includes('/units/pond/daily-totals')) { paths.push(path); return path.includes('cursor=next') ? data({ items: [{ business_date: '2026-11-09', event_type: 'FEED', direction: 'OBSERVATION', event_count: 1, count: null, weight_kg: null, feed_kg: '3.125' }], has_more: false, next_cursor: null }) : data({ items: [{ business_date: '2026-11-08', event_type: 'TRANSFER', direction: 'IN', event_count: 2, count: null, weight_kg: '5.000', known_count: '200.000', known_weight_kg: '5.000', count_is_complete: false, weight_is_complete: true, feed_kg: null }], has_more: true, next_cursor: 'next' }) }
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '批次与作业' })); fireEvent.click(screen.getByRole('button', { name: '日汇总' }))
  const dialog = within(await screen.findByRole('dialog'))
  const table = within(await dialog.findByRole('table', { name: '按日作业汇总' }))
  expect(table.getByRole('cell', { name: '未知' })).toBeVisible()
  expect(dialog.getByText('200.000')).not.toBeVisible()
  fireEvent.click(dialog.getByRole('button', { name: '下一页' }))
  await dialog.findByRole('cell', { name: '2026-11-09' })
  expect(dialog.getByRole('cell', { name: '3.125' })).toBeVisible()
  expect(dialog.getAllByRole('cell', { name: '—' })).toHaveLength(2)
  expect(dialog.queryByRole('button', { name: '下一页' })).not.toBeInTheDocument()
  fireEvent.click(dialog.getByRole('button', { name: '回到首页' }))
  await dialog.findByRole('cell', { name: '2026-11-08' })
  expect(paths.filter(path => path.endsWith('/daily-totals'))).toHaveLength(2)
  expect(paths.filter(path => path.endsWith('/daily-totals?cursor=next'))).toHaveLength(1)
})

it.each(['MORTALITY', 'HARVEST', 'OBSERVATION', 'CLOSE_CYCLE'])('精简作业表单：%s只显示本类必要字段', async eventType => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => path.includes('/organizations/') && path.endsWith('/bootstrap') ? data({ ...bootstrap, member: { ...bootstrap.member, permissions: ['production.read', ...['stock', 'supplement', 'mortality', 'harvest', 'observation', 'close_cycle'].map(code => 'production.' + code)] }, units: [{ unit_id: 'pond', name: '一号塘' }] }) : original(path, init)))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '批次与作业' })); fireEvent.click(screen.getByRole('button', { name: '记录生产作业' }))
  const dialog = within(screen.getByRole('dialog', { name: '记录生产作业' }))
  fireEvent.change(dialog.getByLabelText('作业类型'), { target: { value: eventType } })
  expect(dialog.queryByLabelText('物种（首次放养必填）')).not.toBeInTheDocument()
  expect(dialog.queryByLabelText('来源／供应商')).not.toBeInTheDocument()
  expect(dialog.queryByLabelText('来源凭据')).not.toBeInTheDocument()
  expect(dialog.getByLabelText('生产单元')).toBeVisible(); expect(dialog.getByLabelText('发生时间')).toBeVisible(); expect(dialog.getByLabelText('备注')).toBeVisible()
  for (const label of ['数量', '人工重量（公斤）', '数量依据']) {
    if (['OBSERVATION', 'CLOSE_CYCLE'].includes(eventType)) expect(dialog.getByLabelText(label)).not.toBeVisible()
    else expect(dialog.getByLabelText(label)).toBeVisible()
  }
  expect(dialog.getByText('添加照片或附件（选填）')).toBeVisible()
})

it.each(['MORTALITY', 'HARVEST', 'OBSERVATION', 'CLOSE_CYCLE'])('精简作业表单：切换到%s不提交隐藏旧值，未知失败原操作不变', async eventType => {
  const original = globalThis.fetch, posted: Record<string, unknown>[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: ['production.read', ...['stock', 'mortality', 'harvest', 'observation', 'close_cycle'].map(code => 'production.' + code)] }, species: [{ species_id: 'fish', name: '草鱼' }], units: [{ unit_id: 'pond', name: '一号塘' }] })
    if (path.endsWith('/production/events') && init.method === 'POST') { posted.push(JSON.parse(String(init.body))); throw new TypeError('response lost') }
    if (path.includes('/sync/receipts/')) return data({ record_id: 'observed', revision: 1, effect_status: 'POSTED', review_status: 'PENDING' })
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '批次与作业' })); fireEvent.click(screen.getByRole('button', { name: '记录生产作业' }))
  const dialog = within(screen.getByRole('dialog', { name: '记录生产作业' }))
  fireEvent.change(dialog.getByLabelText('作业类型'), { target: { value: 'STOCK' } })
  const source = dialog.getByText('来源信息（选填）').closest('details')!
  expect(source).not.toHaveAttribute('open'); expect(dialog.getByLabelText('来源／供应商')).not.toBeVisible()
  fireEvent.click(dialog.getByText('来源信息（选填）'))
  fireEvent.change(dialog.getByLabelText('来源／供应商'), { target: { value: '只属于放养的供应商' } })
  fireEvent.change(dialog.getByLabelText('来源凭据'), { target: { value: '来源单001' } })
  fireEvent.change(dialog.getByLabelText('物种（首次放养必填）'), { target: { value: 'fish' } })
  fireEvent.change(dialog.getByLabelText('生产单元'), { target: { value: 'pond' } })
  fireEvent.change(dialog.getByLabelText('数量'), { target: { value: '20' } })
  fireEvent.change(dialog.getByLabelText('人工重量（公斤）'), { target: { value: '4' } })
  fireEvent.change(dialog.getByLabelText('作业类型'), { target: { value: 'MORTALITY' } })
  fireEvent.change(dialog.getByLabelText('作业类型'), { target: { value: 'STOCK' } })
  expect(dialog.getByLabelText('来源／供应商')).toHaveValue('只属于放养的供应商')
  expect(dialog.getByLabelText('数量')).toHaveValue('20')
  fireEvent.change(dialog.getByLabelText('作业类型'), { target: { value: eventType } })
  if (['MORTALITY', 'HARVEST'].includes(eventType)) fireEvent.change(dialog.getByLabelText('数量'), { target: { value: '' } })
  fireEvent.change(dialog.getByLabelText('备注'), { target: { value: '巡塘实际说明' } })
  fireEvent.click(dialog.getByRole('button', { name: '记录生产作业' }))
  await screen.findByRole('button', { name: '用原操作重试' })
  expect(posted).toHaveLength(1)
  expect(posted[0]).toMatchObject({ event_type: eventType, unit_id: 'pond', note: '巡塘实际说明' })
  for (const key of ['species_id', 'batch_id', 'supplier_name', 'source_reference']) expect(posted[0]).not.toHaveProperty(key)
  if (['MORTALITY', 'HARVEST'].includes(eventType)) expect(posted[0]).toMatchObject({ count: null, weight_kg: '4', measurement_basis: 'REPORTED' })
  else expect(posted[0]).toMatchObject({ count: null, weight_kg: null, measurement_basis: 'REPORTED' })
  const command = posted[0].client_command_id
  fireEvent.click(screen.getByRole('button', { name: '用原操作重试' }))
  await screen.findByText(/已记录，正式生效/)
  expect(posted).toHaveLength(1); expect(posted[0].client_command_id).toBe(command)
})

it.each(['OBSERVATION', 'CLOSE_CYCLE'])('精简作业表单：%s可展开填写数量，各类型草稿独立保留', async eventType => {
  const original = globalThis.fetch, posted: Record<string, unknown>[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: ['production.read', 'production.stock', 'production.observation', 'production.close_cycle'] }, species: [{ species_id: 'fish', name: '草鱼' }], units: [{ unit_id: 'pond', name: '一号塘' }] })
    if (path.endsWith('/production/events') && init.method === 'POST') { posted.push(JSON.parse(String(init.body))); return data({ record_id: 'saved', revision: 1, effect_status: 'POSTED', review_status: 'PENDING' }) }
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '批次与作业' })); fireEvent.click(screen.getByRole('button', { name: '记录生产作业' }))
  const dialog = within(screen.getByRole('dialog', { name: '记录生产作业' }))
  fireEvent.change(dialog.getByLabelText('作业类型'), { target: { value: 'STOCK' } })
  fireEvent.change(dialog.getByLabelText('数量'), { target: { value: '20' } })
  fireEvent.change(dialog.getByLabelText('作业类型'), { target: { value: eventType } })
  expect(dialog.getByLabelText('数量')).toHaveValue('')
  fireEvent.click(dialog.getByText('更多信息（选填）'))
  expect(dialog.getByLabelText('数量')).toBeVisible()
  fireEvent.change(dialog.getByLabelText('数量'), { target: { value: '3' } })
  fireEvent.change(dialog.getByLabelText('人工重量（公斤）'), { target: { value: '1.250' } })
  fireEvent.change(dialog.getByLabelText('作业类型'), { target: { value: 'STOCK' } })
  expect(dialog.getByLabelText('数量')).toHaveValue('20')
  fireEvent.change(dialog.getByLabelText('作业类型'), { target: { value: eventType } })
  expect(dialog.getByLabelText('数量')).toHaveValue('3')
  expect(dialog.getByLabelText('人工重量（公斤）')).toHaveValue('1.250')
  fireEvent.change(dialog.getByLabelText('生产单元'), { target: { value: 'pond' } })
  fireEvent.click(dialog.getByRole('button', { name: '记录生产作业' }))
  await waitFor(() => expect(posted).toHaveLength(1))
  expect(posted[0]).toMatchObject({ event_type: eventType, count: '3', weight_kg: '1.250' })
})

it('精简作业表单：放养来源折叠后仍可提交，字段功能保留', async () => {
  const original = globalThis.fetch, posted: Record<string, unknown>[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: ['production.stock'] }, species: [{ species_id: 'fish', name: '草鱼' }], units: [{ unit_id: 'pond', name: '一号塘' }] })
    if (path.endsWith('/production/events') && init.method === 'POST') { posted.push(JSON.parse(String(init.body))); return data({ record_id: 'stocked', revision: 1, effect_status: 'POSTED', review_status: 'PENDING' }) }
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '批次与作业' })); fireEvent.click(screen.getByRole('button', { name: '记录生产作业' }))
  const dialog = within(screen.getByRole('dialog', { name: '记录生产作业' }))
  fireEvent.change(dialog.getByLabelText('作业类型'), { target: { value: 'STOCK' } })
  fireEvent.click(dialog.getByText('来源信息（选填）'))
  fireEvent.change(dialog.getByLabelText('来源／供应商'), { target: { value: '原供应商' } })
  fireEvent.change(dialog.getByLabelText('来源凭据'), { target: { value: '原来源单' } })
  fireEvent.click(dialog.getByText('来源信息（选填）'))
  fireEvent.change(dialog.getByLabelText('生产单元'), { target: { value: 'pond' } })
  fireEvent.change(dialog.getByLabelText('物种（首次放养必填）'), { target: { value: 'fish' } })
  fireEvent.change(dialog.getByLabelText('数量'), { target: { value: '100' } })
  fireEvent.click(dialog.getByRole('button', { name: '记录生产作业' }))
  await waitFor(() => expect(posted).toHaveLength(1))
  expect(posted[0]).toMatchObject({ species_id: 'fish', count: '100', supplier_name: '原供应商', source_reference: '原来源单' })
})
async function selectCompany() {
  render(<FarmWorkspace />)
  await screen.findByRole('option', { name: '测试公司' })
  fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } })
  await screen.findByRole('navigation', { name: '生产管理分区' })
}
it.each(['iot.alert_rules.edit', 'iot.weather.configure', 'iot.alert_points.configure'])('仅配置账号%s选公司后直接进入有权预警分区，不先请求生产概览', async permission => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/bootstrap') && path.includes('/organizations/')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: [permission] } })
    if (path.endsWith('/alert-rules')) return data({ items: [], metric_options: [], unit_options: [], permissions: { can_edit: true }, capabilities: {} })
    if (path.endsWith('/weather-source-options')) return data({ items: [{ station_id: 'base-a', name: '授权气象基地' }] })
    if (path.endsWith('/alert-point-options')) return data({ unit_options: [], permissions: { can_read: true, can_configure: true } })
    return original(path, init)
  }))
  await selectCompany(); expect(screen.getByRole('button', { name: '预警' })).toHaveAttribute('aria-current', 'page')
  if (permission === 'iot.alert_rules.edit') expect(await screen.findByRole('region', { name: '规则库' })).toBeVisible()
  else if (permission === 'iot.weather.configure') expect(await screen.findByRole('option', { name: '授权气象基地' })).toBeVisible()
  else expect(await screen.findByRole('heading', { name: '测点档案' })).toBeVisible()
  expect(screen.queryByRole('heading', { name: '小程序首页重点指标' })).not.toBeInTheDocument(); expect(calls.some(call => /\/production\/events|\/overview-settings|\/weather-forecast/.test(call.path))).toBe(false); expect(screen.getByRole('button', { name: '生产概览' })).toBeVisible()
})
it.each([
  { permissions: ['photos.read', 'photos.correct', 'photos.rearchive'], pure: true },
  { permissions: ['photos.read', 'structure.unit.read'], pure: false },
  { permissions: ['photos.read', 'iot.telemetry.read'], pure: false },
])('无生产读取权的照片及混合权限账号不请求生产记录：$permissions', async ({ permissions, pure }) => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => path.endsWith('/bootstrap') && path.includes('/organizations/') ? data({ ...bootstrap, member: { ...bootstrap.member, permissions } }) : original(path, init)))
  await selectCompany(); const nav = within(screen.getByRole('navigation', { name: '生产管理分区' }))
  if (pure) { expect(nav.getByRole('button', { name: '照片管理' })).toHaveAttribute('aria-current', 'page'); expect(nav.getAllByRole('button')).toHaveLength(1) }
  else { expect(nav.getByRole('button', { name: '生产概览' })).toHaveAttribute('aria-current', 'page'); fireEvent.click(screen.getByRole('button', { name: '查看未归档照片' })); expect(nav.getByRole('button', { name: '照片管理' })).toHaveAttribute('aria-current', 'page') }
  await screen.findByRole('region', { name: '照片' }); expect(calls.some(call => /\/production\/events/.test(call.path))).toBe(false)
})
it('有生产读取权仍在原概览读取生产记录', async () => {
  await selectCompany(); expect(screen.getByRole('button', { name: '生产概览' })).toHaveAttribute('aria-current', 'page'); expect(await screen.findByRole('region', { name: '最近作业' })).toBeVisible(); await waitFor(() => expect(calls.some(call => /\/production\/events/.test(call.path))).toBe(true))
})
it('有生产读取权的普通用户即使具配置权，也保留原生产概览落点', async () => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => path.endsWith('/bootstrap') && path.includes('/organizations/') ? data({ ...bootstrap, member: { ...bootstrap.member, permissions: ['production.read', 'iot.alert_rules.edit'] } }) : original(path, init)))
  await selectCompany(); expect(screen.getByRole('button', { name: '生产概览' })).toHaveAttribute('aria-current', 'page'); expect(screen.getByText('设置小程序首页指标')).toBeVisible(); expect(screen.getByRole('heading', { name: '小程序首页重点指标' })).not.toBeVisible(); fireEvent.click(screen.getByText('设置小程序首页指标')); expect(await screen.findByRole('heading', { name: '小程序首页重点指标' })).toBeVisible(); await waitFor(() => expect(calls.some(call => call.path.includes('/production/events'))).toBe(true)); expect(calls.some(call => /\/alert-rules|\/weather-source-options/.test(call.path))).toBe(false)
})
it('仅公司鱼种标准设置权且无生产读取权时，首次选公司直接进入品种与阶段', async () => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/bootstrap') && path.includes('/organizations/')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: ['iot.alerts.standard_configure'] } })
    if (path.endsWith('/species-alert-standards')) return data(speciesAlertCatalog)
    return original(path, init)
  }))
  await selectCompany(); expect(screen.getByRole('button', { name: '预警' })).toHaveAttribute('aria-current', 'page'); expect(await screen.findByRole('region', { name: '公司鱼种预警标准' })).toBeVisible(); expect(await screen.findByRole('button', { name: '保存公司鱼种标准' })).toBeVisible(); expect(screen.queryByRole('heading', { name: '小程序首页重点指标' })).not.toBeInTheDocument(); expect(calls.some(call => /\/production\/events|\/overview-settings/.test(call.path))).toBe(false)
})
it('只有气象配置权时保留预警入口，并从必要配置目录读取基地', async () => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: ['iot.weather.configure'] } })
    if (path.endsWith('/weather-source-options')) return data({ items: [{ station_id: 'base', name: '可配置基地', source_version: 0 }] })
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '预警' })); expect(await screen.findByRole('option', { name: '可配置基地' })).toBeVisible(); expect(screen.queryByRole('button', { name: '未来24小时' })).not.toBeInTheDocument(); expect(calls.some(call => call.path.includes('/weather-forecast'))).toBe(false)
})
it('天气专用账号同权限与空塘目录刷新基地A到B后，移除旧基地事实和选择', async () => {
  const original = globalThis.fetch; let stationId = 'base-a'
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: ['structure.station.read', 'iot.weather.read'] }, stations: [{ station_id: stationId, name: stationId === 'base-a' ? '海湾基地' : '河口基地' }], units: [] })
    if (path.endsWith('/weather/stations') || path.endsWith('/weather-source-options')) return data({ items: [{ station_id: stationId, name: stationId === 'base-a' ? '海湾基地' : '河口基地' }] })
    if (path.endsWith('/weather-sources')) return data({ station_id: 'base-a', station_name: '海湾基地', version: 1, observed: { state: 'NOT_CONFIGURED', items: [] }, forecast: { state: 'CONFIGURED', provider: 'TENCENT_LOCATION' }, permissions: { can_configure: false, can_read_weather: true }, issues: [] })
    if (path.endsWith('/weather-forecast?horizon_hours=24')) return data({ station_id: 'base-a', horizon_hours: 24, state: 'AVAILABLE', resolution: 'HOURLY', items: [{ valid_at: '2026-10-22T13:00:00Z', temperature_c: '26.5', condition_text: '多云', issued_at: '2026-10-22T12:00:00Z' }] })
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '预警' })); await screen.findByRole('option', { name: '海湾基地' }); fireEvent.change(screen.getByLabelText('气象基地'), { target: { value: 'base-a' } }); fireEvent.click(screen.getByRole('button', { name: '未来24小时' })); await screen.findByText('26.5 ℃'); stationId = 'base-b'; fireEvent.click(screen.getByRole('button', { name: '刷新工作台' })); await screen.findByRole('option', { name: '河口基地' }); expect(screen.queryByText('26.5 ℃')).not.toBeInTheDocument(); expect(screen.getByLabelText('气象基地')).toHaveValue(''); expect(screen.queryByRole('option', { name: '海湾基地' })).not.toBeInTheDocument()
})
it('仅有预警配置权限也能进入规则页，不同时开放预警读取入口', async () => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: ['iot.alerts.configure'] } })
    return original(path, init)
  }))
  await selectCompany()
  expect(screen.queryByRole('button', { name: '塘口预警' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '预警' }))
  fireEvent.click(screen.getByRole('button', { name: '基础界限与提醒' }))
  expect(screen.getByRole('combobox', { name: '规则塘口' })).toBeVisible()
})
const speciesAlertCatalog = { version: 1, standards: [{ standard_id: 'fish-stage', species_id: 'fish', species_name: '草鱼', stage_name: '鱼苗', version: 1, limits: [{ metric_code: 41206, lower: '5', upper: null }] }], species_options: [{ species_id: 'fish', name: '草鱼' }], metric_options: [{ code: 41206, label: '溶氧', unit: 'mg/L' }], permissions: { can_manage_standards: true, can_manage_species: false } }
it('独立鱼种标准设置权限只开放公司标准写入口，不增加塘预警或原规则设置权限', async () => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: ['iot.alerts.standard_configure'] } })
    if (path.endsWith('/species-alert-standards')) return data(speciesAlertCatalog)
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '预警' }))
  expect(await screen.findByRole('button', { name: '保存公司鱼种标准' })).toBeVisible(); expect(screen.queryByRole('button', { name: '塘口预警' })).not.toBeInTheDocument(); expect(screen.queryByRole('combobox', { name: '规则塘口' })).not.toBeInTheDocument()
})
it('放苗时按公司鱼种阶段选择并提交，不按日龄自动选择阶段', async () => {
  const original = globalThis.fetch, posted: unknown[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, species: [{ species_id: 'fish', name: '草鱼' }], units: [{ unit_id: 'pond', name: '34号塘' }] })
    if (path.endsWith('/species-alert-standards')) return data(speciesAlertCatalog)
    if (path.endsWith('/production/events') && init.method === 'POST') { posted.push(JSON.parse(String(init.body))); return data({ record_id: 'stocked', revision: 1 }) }
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '批次与作业' })); fireEvent.click(screen.getByRole('button', { name: '记录生产作业' }))
  fireEvent.change(screen.getByLabelText('作业类型'), { target: { value: 'STOCK' } }); fireEvent.change(screen.getByLabelText('生产单元'), { target: { value: 'pond' } }); fireEvent.change(screen.getByLabelText('物种（首次放养必填）'), { target: { value: 'fish' } })
  await screen.findByRole('option', { name: '草鱼 / 鱼苗' }); expect(screen.getByLabelText('鱼种生长阶段')).toHaveValue('')
  fireEvent.change(screen.getByLabelText('鱼种生长阶段'), { target: { value: 'fish-stage' } }); fireEvent.change(screen.getByLabelText('数量'), { target: { value: '100' } }); fireEvent.click(within(screen.getByRole('dialog', { name: '记录生产作业' })).getByRole('button', { name: '记录生产作业' }))
  await waitFor(() => expect(posted).toHaveLength(1)); expect(posted[0]).toMatchObject({ event_type: 'STOCK', species_id: 'fish', alert_standard_id: 'fish-stage', unit_id: 'pond' })
})
it('仅有放苗权限且无物种读取权限时，使用已授权标准目录补足本表单鱼种，不开放物种目录读取', async () => {
  const original = globalThis.fetch, posted: unknown[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: ['production.stock'] }, species: [], units: [{ unit_id: 'pond', name: '34号塘' }] })
    if (path.endsWith('/species-alert-standards')) return data({ ...speciesAlertCatalog, permissions: { can_manage_standards: false, can_manage_species: false } })
    if (path.endsWith('/production/events') && init.method === 'POST') { posted.push(JSON.parse(String(init.body))); return data({ record_id: 'stocked', revision: 1 }) }
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '批次与作业' })); fireEvent.click(screen.getByRole('button', { name: '记录生产作业' })); fireEvent.change(screen.getByLabelText('作业类型'), { target: { value: 'STOCK' } })
  expect(await screen.findByRole('option', { name: '草鱼' })).toBeVisible(); fireEvent.change(screen.getByLabelText('物种（首次放养必填）'), { target: { value: 'fish' } }); fireEvent.change(screen.getByLabelText('鱼种生长阶段'), { target: { value: 'fish-stage' } }); fireEvent.change(screen.getByLabelText('生产单元'), { target: { value: 'pond' } }); fireEvent.change(screen.getByLabelText('数量'), { target: { value: '100' } }); fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '记录生产作业' }))
  await waitFor(() => expect(posted).toHaveLength(1)); expect(posted[0]).toMatchObject({ species_id: 'fish', alert_standard_id: 'fish-stage' }); expect(calls.some(call => call.path.endsWith('/species'))).toBe(false)
})
it('鸡舍进场保留原作业流程，不显示鱼种阶段选择', async () => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, species: [{ species_id: 'chicken', name: '鸡' }], units: [{ unit_id: 'coop', name: '第一鸡舍', unit_type: 'COOP' }] })
    if (path.endsWith('/species-alert-standards')) return data(speciesAlertCatalog)
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '批次与作业' })); fireEvent.click(screen.getByRole('button', { name: '记录生产作业' })); fireEvent.change(screen.getByLabelText('作业类型'), { target: { value: 'STOCK' } }); fireEvent.change(screen.getByLabelText('生产单元'), { target: { value: 'coop' } })
  expect(screen.queryByLabelText('鱼种生长阶段')).not.toBeInTheDocument(); expect(within(screen.getByLabelText('物种（首次放养必填）')).getByRole('option', { name: '鸡' })).toBeVisible()
})
it('阶段目录失败不阻止现场放苗，明确标准未齐；切换其他作业不提交旧阶段', async () => {
  const original = globalThis.fetch, posted: unknown[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, species: [{ species_id: 'fish', name: '草鱼' }], units: [{ unit_id: 'pond', name: '34号塘' }] })
    if (path.endsWith('/species-alert-standards')) return data({ reason_code: 'HTTP_503', message: '稍后重试' }, 503)
    if (path.endsWith('/production/events') && init.method === 'POST') { posted.push(JSON.parse(String(init.body))); return data({ record_id: 'stocked', revision: 1 }) }
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '批次与作业' })); fireEvent.click(screen.getByRole('button', { name: '记录生产作业' }))
  fireEvent.change(screen.getByLabelText('作业类型'), { target: { value: 'STOCK' } }); expect(await screen.findByText('阶段标准暂未读取，可先记录作业，之后补齐。')).toBeVisible()
  fireEvent.change(screen.getByLabelText('生产单元'), { target: { value: 'pond' } }); fireEvent.change(screen.getByLabelText('物种（首次放养必填）'), { target: { value: 'fish' } }); fireEvent.change(screen.getByLabelText('数量'), { target: { value: '100' } }); fireEvent.click(within(screen.getByRole('dialog', { name: '记录生产作业' })).getByRole('button', { name: '记录生产作业' }))
  await waitFor(() => expect(posted).toHaveLength(1)); expect(posted[0]).toMatchObject({ event_type: 'STOCK', alert_standard_id: null })
})
it('成员和物种状态使用中文，真实名称中的字母与提交枚举不变', async () => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, is_company_permission_owner: true, permissions: ['members.read', 'members.permission_manage', 'members.update'] } })
    if (path.split('?')[0].endsWith('/members')) return data({ items: [{ membership_id: 'worker', display_name: 'A组张师傅', role_code: 'FARMER', scope_mode: 'SCOPED', status: 'SUSPENDED', version: 1 }], has_more: false })
    if (path.endsWith('/members/worker')) return data({ membership_id: 'worker', organization_id: company, display_name: 'A组张师傅', role_code: 'FARMER', scope_mode: 'SCOPED', status: 'SUSPENDED', version: 1 })
    if (path.endsWith('/species')) return data({ items: [{ species_id: 'species', name: 'A型草鱼', category: 'AQUACULTURE', quantity_unit: '尾', status: 'INACTIVE' }], has_more: false })
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '公司与成员' }))
  expect(await screen.findByText('已停用')).toBeVisible()
  expect(screen.getByText('A组张师傅')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '查看与设置' }))
  expect(await within(await screen.findByRole('dialog')).findByText('已停用')).toBeVisible()
  expect(screen.queryByLabelText('成员状态')).not.toBeInTheDocument()
  expect(screen.queryByRole('option', { name: '已暂停' })).not.toBeInTheDocument()
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '关闭编辑' }))
  fireEvent.click(screen.getByRole('button', { name: '物种与模板' }))
  expect(await screen.findByRole('cell', { name: 'A型草鱼' })).toBeVisible()
  expect(screen.getByRole('columnheader', { name: '类别' })).toBeVisible()
  expect(screen.getByRole('cell', { name: '水产' })).toBeVisible()
  expect(screen.getByRole('cell', { name: '已停用' })).toBeVisible()
  expect(screen.queryByText('AQUACULTURE')).not.toBeInTheDocument()
})
it.each(['POND', 'BASE', 'AQUACULTURE', 'ACTIVE'])('真实名称和编号%s与枚举同名时保留原文，原文和中文状态都能搜索', async text => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/species')) return data({ items: [{ species_id: 'registered-species', name: text, code: text, note: text, display_name: text, category: 'AQUACULTURE', status: 'ACTIVE', unit_type: 'POND', warehouse_type: 'BASE', date_issue_codes: ['CYCLE_DATE_OVERLAP'], extra_values: { status: text } }], has_more: false })
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, species: [{ species_id: 'registered-species', name: '已登记品种' }] })
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '物种与模板' }))
  const section = within(screen.getByRole('region', { name: '物种目录' }))
  expect(await section.findByRole('cell', { name: text })).toBeVisible()
  const search = section.getByRole('searchbox')
  for (const query of [text, '水产', '进行中']) {
    fireEvent.change(search, { target: { value: query } })
    expect(section.getByRole('cell', { name: text })).toBeVisible()
  }
  fireEvent.click(section.getByRole('button', { name: '查看详情' }))
  const dialog = await screen.findByRole('dialog')
  const fact = (label: string) => Array.from(dialog.querySelectorAll('dt')).find(item => item.textContent === label)?.nextElementSibling
  for (const label of ['名称', '编号', '备注', '姓名']) expect(fact(label)).toHaveTextContent(new RegExp(`^${text}$`))
  expect(fact('物种')).toHaveTextContent('已登记品种')
  expect(fact('类别')).toHaveTextContent('水产')
  expect(fact('状态')).toHaveTextContent('进行中')
  expect(fact('单元类型')).toHaveTextContent('塘')
  expect(fact('仓库类型')).toHaveTextContent('基地仓')
  expect(fact('日期矛盾')).toHaveTextContent('养殖轮次重叠')
  expect(fact('extra_values')).toHaveTextContent(text)
})
it('保留真实公司上下文，公开申请设置与生产资料分别授权', async () => {
  await selectCompany()
  expect(calls.some(call => call.path.endsWith('/auth/company-context') && (call.body as { organization_id: string }).organization_id === company)).toBe(true)
  expect(screen.queryByRole('button', { name: '保存复核负责人' })).not.toBeInTheDocument()
  expect(screen.getByLabelText('当前公司').closest('.farm-company')).toHaveTextContent('照片管理人员')
})
it.each([false, true])('服务端塘图能力%s控制新入口，兼容未升级的本地后端', async enabled => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, capabilities: { ...bootstrap.capabilities, ...(enabled ? { pond_maps: true } : {}) } })
    if (path.endsWith('/pond-maps/options')) return data({ stations: [], groups: [], capabilities: { upload: false, analyze: false, resolve: false, create_unit: false, provider_configured: false } })
    return original(path, init)
  }))
  await selectCompany()
  if (enabled) { fireEvent.click(screen.getByRole('button', { name: '基地分布图' })); expect(await screen.findByText('还没有基地图')).toBeVisible() }
  else { expect(screen.queryByRole('button', { name: '基地分布图' })).not.toBeInTheDocument(); expect(calls.some(call => call.path.includes('/pond-maps'))).toBe(false) }
})
it('非塘单元保留旧新增入口及前导零编号，塘使用专门档案表单', async () => {
  const original = globalThis.fetch, posted: unknown[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: ['structure.unit.create'] }, groups: [{ group_id: 'group', station_id: 'base', name: '第一组' }] })
    if (path.endsWith('/units') && init.method === 'POST') { posted.push(JSON.parse(String(init.body))); return data({ unit_id: 'new-unit' }) }
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '基地与生产单元' })); fireEvent.click(screen.getByRole('button', { name: '新增生产单元' }))
  fireEvent.change(screen.getByLabelText('管理组'), { target: { value: 'group' } }); fireEvent.change(screen.getByLabelText('单元名称'), { target: { value: '东侧鸡舍' } }); fireEvent.change(screen.getByLabelText('单元编号（基地内唯一）'), { target: { value: '0034' } }); fireEvent.change(screen.getByLabelText('单元类型'), { target: { value: 'COOP' } })
  expect(within(screen.getByLabelText('单元类型')).queryByRole('option', { name: '塘' })).not.toBeInTheDocument()
  fireEvent.click(within(screen.getByRole('dialog', { name: '新增生产单元' })).getByRole('button', { name: '新增生产单元' }))
  await waitFor(() => expect(posted).toHaveLength(1)); expect(posted[0]).toEqual(expect.objectContaining({ code: '0034', name: '东侧鸡舍', group_id: 'group', unit_type: 'COOP' }))
})
it('成员查看与负责分配分别授权，非最高负责人可分配但不能修改原权限', async () => {
  const original = globalThis.fetch, assignments: unknown[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: ['members.read', 'members.responsibility_manage'] } })
    if (path.endsWith('/responsibility-resources')) return data({ units: [{ unit_id: 'pond', station_id: 'base', group_id: 'group', name: '一号塘', unit_type: 'POND', status: 'ACTIVE' }], members: [{ membership_id: 'worker', user_id: 'private-user-id', display_name: '王师傅' }] })
    if (path.endsWith('/members/worker/responsibilities')) {
      if (init.method === 'PUT') { assignments.push(JSON.parse(String(init.body))); return data({ membership_id: 'worker', version: 1, unit_ids: ['pond'] }) }
      return data({ membership_id: 'worker', version: 0, unit_ids: [] })
    }
    return original(path, init)
  }))
  await selectCompany()
  fireEvent.click(screen.getByRole('button', { name: '公司与成员' }))
  fireEvent.change(await screen.findByLabelText('负责单元的公司成员'), { target: { value: 'worker' } })
  fireEvent.click(await screen.findByRole('checkbox', { name: '一号塘' }))
  fireEvent.click(screen.getByRole('button', { name: '保存负责单元' }))
  expect(await screen.findByText('负责单元已保存。')).toBeVisible()
  expect(assignments).toEqual([{ client_command_id: expect.any(String), expected_version: 0, unit_ids: ['pond'] }])
  expect(screen.queryByRole('button', { name: '保存成员职责' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '配置具体功能权限' })).not.toBeInTheDocument()
  expect(screen.queryByText('private-user-id')).not.toBeInTheDocument()
})
it('只有负责分配动作但没有成员查看权限时不读取人员目录', async () => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: ['members.responsibility_manage'] } })
    return original(path, init)
  }))
  await selectCompany()
  fireEvent.click(screen.getByRole('button', { name: '公司与成员' }))
  expect(screen.queryByLabelText('负责单元的公司成员')).not.toBeInTheDocument()
  expect(calls.some(call => call.path.endsWith('/responsibility-resources'))).toBe(false)
})
it('只授权换组也可打开独立表单，正文不展开技术档案', async () => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: ['structure.unit.read', 'structure.group.read', 'structure.station.read', 'structure.unit.move_group'] }, stations: [{ station_id: 'base', name: '本基地' }], groups: [{ group_id: 'g1', station_id: 'base', name: '一组' }, { group_id: 'g2', station_id: 'base', name: '二组' }], units: [{ unit_id: 'pond', station_id: 'base', group_id: 'g1', name: '一号塘', version: 1, updated_at: 'private-technical-time' }] })
    return original(path, init)
  }))
  await selectCompany()
  fireEvent.click(screen.getByRole('button', { name: '基地与生产单元' }))
  fireEvent.click(screen.getByRole('button', { name: '调整管理组' }))
  const dialog = within(await screen.findByRole('dialog'))
  expect(dialog.getByRole('combobox', { name: '目标管理组' })).toBeVisible()
  expect(dialog.queryByText('private-technical-time')).not.toBeInTheDocument()
  expect(dialog.getByText('当前管理组：一组')).toBeVisible()
  expect(screen.queryByRole('button', { name: '新增生产单元' })).not.toBeInTheDocument()
})
it('照片管理查看身份不能更正或撤销他人的照片', async () => {
  await selectCompany()
  fireEvent.click(screen.getByRole('button', { name: '照片管理' }))
  expect(screen.queryByLabelText('选择上传文件')).not.toBeInTheDocument()
  fireEvent.click(await screen.findByRole('button', { name: '查看详情' }))
  await screen.findByText('仅查看照片')
  expect(screen.queryByRole('button', { name: '更正照片内容与归属' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '撤销照片' })).not.toBeInTheDocument()
  expect(calls.filter(call => call.path.includes('/photos')).every(call => call.body === undefined)).toBe(true)
})
it('照片日期矛盾在列表和详情直接可见，保留归属和普通类别', async () => {
  const original = globalThis.fetch
  const photo = { photo_id: 'photo', unit_name: '一号塘', unit_id: 'pond', assignment_state: 'UNIT_CYCLE', category_code: 'NORMAL', cycle_date_state: 'NEEDS_REVIEW', allowed_actions: [], note: '保留原归档' }
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/photos')) return data({ items: [photo], has_more: false })
    if (path.endsWith('/photos/photo')) return data(photo)
    return original(path, init)
  }))
  await selectCompany()
  fireEvent.click(screen.getByRole('button', { name: '照片管理' }))
  expect(await screen.findByText('所属轮次日期待核对')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '查看详情' }))
  const dialog = await screen.findByRole('dialog')
  expect(await within(dialog).findByText('所属轮次日期待核对', { selector: '[role="status"]' })).toBeVisible()
  expect(within(dialog).getByText('保留原归档')).toBeVisible()
  const audit = within(dialog).getByText('完整照片资料与版本历史').closest('details')!
  expect(audit).not.toHaveAttribute('open')
  expect(within(audit).getByText('所属轮次日期', { exact: true })).not.toBeVisible()
  expect(calls.filter(call => call.path.includes('/photos')).every(call => call.body === undefined)).toBe(true)
})
it('原关联轮次作废在照片列表和详情明确显示，恢复后自然消失且不改原照片信息', async () => {
  const original = globalThis.fetch
  const photo = { photo_id: 'photo', unit_name: '一号塘', unit_id: 'pond', cycle_id: 'original-cycle', assignment_state: 'UNIT_CYCLE', category_code: 'NORMAL', cycle_date_state: 'NEEDS_REVIEW', cycle_date_issue_codes: ['CYCLE_VOIDED'], capture_at: '2026-10-28T16:06:12.123456Z', capture_local_date: '2026-10-29', time_zone: 'Asia/Shanghai', capture_date_basis: 'BASE_CAPTURE_TIME', allowed_actions: [], note: '保留原照片信息' }
  const frozen = JSON.stringify(photo), photoRequests: RequestInit[] = []; let current = photo
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/photos') || path.endsWith('/photos/photo')) { photoRequests.push(init); return data(path.endsWith('/photos') ? { items: [current], has_more: false } : current) }
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '照片管理' }))
  expect(await screen.findByText('原关联轮次已作废')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '查看详情' })); let dialog = await screen.findByRole('dialog')
  expect(within(dialog).getByRole('status')).toHaveTextContent('原关联轮次已作废'); expect(within(dialog).getByText('2026-10-29', { selector: 'strong' })).toBeVisible(); expect(within(dialog).getByText('保留原照片信息')).toBeVisible()
  fireEvent.click(within(dialog).getByText('完整照片资料与版本历史')); expect(within(dialog).queryByText('CYCLE_VOIDED', { exact: true })).not.toBeInTheDocument()
  fireEvent.click(within(dialog).getByRole('button', { name: '关闭编辑' })); current = { ...photo, cycle_date_state: 'CLEAR', cycle_date_issue_codes: [] }
  fireEvent.click(screen.getByRole('button', { name: '批次与作业' })); fireEvent.click(screen.getByRole('button', { name: '照片管理' })); await screen.findByRole('button', { name: '查看详情' })
  expect(screen.queryByText('原关联轮次已作废')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '查看详情' })); dialog = await screen.findByRole('dialog'); expect(within(dialog).queryByRole('status')).not.toBeInTheDocument(); expect(within(dialog).getByText('2026-10-29', { selector: 'strong' })).toBeVisible()
  expect(JSON.stringify(photo)).toBe(frozen); expect(photoRequests.length).toBeGreaterThan(0); expect(photoRequests.every(init => (!init.method || init.method === 'GET') && init.body === undefined)).toBe(true)
})
it.each([
  { cycle_date_state: 'NEEDS_REVIEW', cycle_date_issue_codes: ['ASSIGNMENT_TIME_OUTSIDE_CURRENT_CYCLE'], expected: '所属轮次日期待核对' },
  { cycle_date_state: 'CLEAR', cycle_date_issue_codes: [], expected: '' },
])('照片只依据服务端派生码显示轮次作废，其他核对状态保持原提示：$cycle_date_state', async ({ expected, ...state }) => {
  const original = globalThis.fetch, photo = { photo_id: 'photo', assignment_state: 'UNIT_CYCLE', cycle_id: null, balance_count: 0, state: 'VOIDED', allowed_actions: [], ...state }
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => path.endsWith('/photos') ? data({ items: [photo], has_more: false }) : path.endsWith('/photos/photo') ? data(photo) : original(path, init)))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '照片管理' })); fireEvent.click(await screen.findByRole('button', { name: '查看详情' })); const dialog = await screen.findByRole('dialog')
  expect(within(dialog).queryByText('原关联轮次已作废', { selector: '[role="status"]' })).not.toBeInTheDocument()
  if (expected) expect(within(dialog).getByRole('status')).toHaveTextContent(expected); else expect(within(dialog).queryByRole('status')).not.toBeInTheDocument()
})
it('点数服务不可用时不伪造结果，按钮不可提交', async () => {
  await selectCompany()
  fireEvent.click(screen.getByRole('button', { name: '资料与点数' }))
  await waitFor(() => expect(screen.getByRole('button', { name: '创建AI点数任务' })).toBeDisabled())
  expect(screen.getByText('推理服务未接入，AI点数当前不可用。')).toBeVisible()
})
it('列表读取失败后点击重试重新GET并显示恢复结果', async () => {
  const original = globalThis.fetch
  let attempts = 0
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/photos')) {
      attempts += 1
      return attempts === 1 ? data({ reason_code: 'SERVICE_UNAVAILABLE', message: '照片列表暂时不可读取' }, 503) : data({ items: [{ photo_id: 'recovered-photo', assignment_status: 'UNASSIGNED', note: '重试恢复的照片' }], has_more: false, next_cursor: null })
    }
    return original(path, init)
  }))
  await selectCompany()
  fireEvent.click(screen.getByRole('button', { name: '照片管理' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('照片列表暂时不可读取')
  fireEvent.click(screen.getByRole('button', { name: '重试' }))
  expect(await screen.findByRole('button', { name: '查看详情' })).toBeVisible()
  expect(attempts).toBe(2)
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})
it('超时重试先读取已存在的原回执，不重发生产作业', async () => {
  const bodies: Array<Record<string, unknown>> = []
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, role_code: 'FARMER' }, units: [{ unit_id: 'unit-a', name: '一号塘', version: 1 }], species: [{ species_id: 'species-a', name: '草鱼' }] })
    if (path.includes('/sync/receipts/')) {
      expect(path.endsWith(String(bodies[0].client_command_id))).toBe(true)
      expect(new Headers(init.headers).get('X-Farm-Expected-Actor')).toBe(bootstrap.member.user_id)
      return data({ record_id: 'record-a', revision: 1, effect_status: 'POSTED', review_status: 'PENDING' })
    }
    if (path.endsWith('/production/events') && init.method === 'POST') {
      bodies.push(JSON.parse(String(init.body)))
      if (bodies.length === 1) throw new TypeError('connection lost after send')
      return data({ record_id: 'record-a', revision: 1, effect_status: 'POSTED', review_status: 'PENDING', discrepancies: [] })
    }
    return original(path, init)
  }))
  await selectCompany()
  fireEvent.click(screen.getByRole('button', { name: '记一笔生产作业' }))
  fireEvent.change(screen.getByLabelText(/作业类型/), { target: { value: 'STOCK' } })
  fireEvent.change(screen.getByLabelText(/生产单元/), { target: { value: 'unit-a' } })
  fireEvent.change(screen.getByLabelText(/物种（首次放养必填）/), { target: { value: 'species-a' } })
  fireEvent.change(screen.getByLabelText('数量'), { target: { value: '1000' } })
  fireEvent.click(screen.getByRole('dialog').querySelector('button[type=submit]')!)
  fireEvent.click(await screen.findByRole('button', { name: '用原操作重试' }))
  await screen.findByText(/已记录，正式生效/)
  expect(bodies).toHaveLength(1)
  expect(bodies[0]).toMatchObject({ event_type: 'STOCK', unit_id: 'unit-a', count: '1000', species_id: 'species-a' })
})
it('普通公司成员可读其它塘和未归档照片，查看不会取得更正撤销权限', async () => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, role_code: 'FARMER', permissions: ['photos.read'] } })
    if (path.endsWith('/photos/photo')) return data({ photo_id: 'photo', unit_id: 'other-unit', current_version: 1, assignment_version: 1, allowed_actions: [], note: '同公司其它塘照片', assignment_state: 'UNIT_CYCLE' })
    return original(path, init)
  }))
  await selectCompany()
  fireEvent.click(screen.getByRole('button', { name: '照片管理' }))
  expect(screen.queryByLabelText('选择上传文件')).not.toBeInTheDocument()
  fireEvent.click(await screen.findByRole('button', { name: '查看详情' }))
  expect(await screen.findByText('同公司其它塘照片')).toBeVisible()
  expect(screen.queryByRole('button', { name: '更正照片内容与归属' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '撤销照片' })).not.toBeInTheDocument()
})
it('作业详情先展示人员数量和时间，完整版本资料折叠保留', async () => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/production/events')) return data({ items: [{ record_id: 'record', event_type: 'MORTALITY', occurred_at: '2026-10-15T08:00:00Z' }], has_more: false })
    if (path.endsWith('/records/record')) return data({ record: { record_id: 'record', original_author_id: 'author-id', original_author_name: '王师傅', record_kind: 'MORTALITY' }, current_revision: { submitted_by: 'submitter-id', submitted_by_name: '李负责人', occurred_at: '2026-10-15T08:00:00Z', received_at: '2026-10-15T08:01:00Z', operation: 'CORRECT' }, revision: 2, review_status: 'PENDING', allowed_actions: [], payload: { event_type: 'MORTALITY', count: '23', measurement_basis: 'REPORTED' }, inventory_lines: [], production_lines: [] })
    return original(path, init)
  }))
  await selectCompany()
  fireEvent.click(await screen.findByRole('button', { name: '查看详情' }))
  const major = await screen.findByRole('region', { name: '作业主要信息' })
  expect(major).toHaveTextContent('王师傅')
  expect(major).toHaveTextContent('李负责人')
  expect(major).toHaveTextContent('23')
  expect(major).toHaveTextContent('发生时间')
  expect(major).not.toHaveTextContent('submitter-id')
  const audit = screen.getByText('完整审计信息与版本历史').closest('details')!
  expect(audit).not.toHaveAttribute('open')
  fireEvent.click(screen.getByText('完整审计信息与版本历史'))
  expect(audit).toHaveTextContent('submitter-id')
})
it('转塘作业摘要读取真实count_value，按34转出和35转入逐行显示原精确数量', async () => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: ['production.read', 'structure.unit.read'] }, units: [{ unit_id: 'pond-a', name: '34号塘' }, { unit_id: 'pond-b', name: '35号塘' }] })
    if (path.endsWith('/production/events')) return data({ items: [{ record_id: 'transfer', event_type: 'TRANSFER' }], has_more: false })
    if (path.endsWith('/records/transfer')) return data({ record: { record_id: 'transfer', record_kind: 'TRANSFER' }, current_revision: { operation: 'CREATE' }, revision: 1, review_status: 'EXEMPT', allowed_actions: [], payload: { event_type: 'TRANSFER', source: { count: '10.125' }, destinations: [{ count: '10.125' }] }, inventory_lines: [], production_lines: [{ unit_id: 'pond-a', cycle_id: 'source-cycle', direction: 'OUT', count_value: '10.125', weight_kg: null, measurement_basis: 'ESTIMATED' }, { unit_id: 'pond-b', cycle_id: 'target-cycle', direction: 'IN', count_value: '10.125', weight_kg: null, measurement_basis: 'ESTIMATED' }] })
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '批次与作业' })); fireEvent.click(await screen.findByRole('button', { name: '查看详情' }))
  const rows = within(await screen.findByRole('region', { name: '作业主要信息' })).getAllByRole('listitem')
  expect(rows).toHaveLength(2)
  expect(rows[0]).toHaveTextContent('34号塘'); expect(rows[0]).toHaveTextContent('转出'); expect(rows[0]).toHaveTextContent('尾数10.125'); expect(rows[0]).toHaveTextContent('估数')
  expect(rows[1]).toHaveTextContent('35号塘'); expect(rows[1]).toHaveTextContent('转入'); expect(rows[1]).toHaveTextContent('尾数10.125'); expect(rows[1]).toHaveTextContent('估数')
  expect(rows[0]).not.toHaveTextContent('source-cycle'); expect(rows[1]).not.toHaveTextContent('target-cycle')
})
it.each([null, '0'])('数量明细count_value=%s时保留未知与零的区别，不做零值填充', async quantity => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/production/events')) return data({ items: [{ record_id: 'observation', event_type: 'OBSERVATION' }], has_more: false })
    if (path.endsWith('/records/observation')) return data({ record: { record_id: 'observation', record_kind: 'OBSERVATION' }, current_revision: { operation: 'CREATE' }, revision: 1, allowed_actions: [], payload: { event_type: 'OBSERVATION' }, inventory_lines: [], production_lines: [{ unit_id: 'pond-a', unit_name: '34号塘', direction: 'OBSERVATION', count_value: quantity, weight_kg: null, measurement_basis: 'REPORTED' }] })
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(await screen.findByRole('button', { name: '查看详情' }))
  const row = within(await screen.findByRole('region', { name: '作业主要信息' })).getByRole('listitem')
  expect(row).toHaveTextContent(quantity === null ? '数量未报数量' : '数量0'); expect(row).toHaveTextContent('观察')
  if (quantity === null) expect(row).not.toHaveTextContent('数量0')
  else expect(row).not.toHaveTextContent('未报数量')
})
it('库存摘要继续按原quantity_kg显示公斤和饲料批号，不新增生产数量或方向', async () => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: ['inventory.read'] }, feed_lots: [{ lot_id: 'feed-lot', lot_number: '饲料2026' }] })
    if (path.endsWith('/inventory/documents')) return data({ items: [{ record_id: 'issue', document_type: 'ISSUE' }], has_more: false })
    if (path.endsWith('/records/issue')) return data({ record: { record_id: 'issue', record_kind: 'ISSUE' }, current_revision: { operation: 'CREATE' }, revision: 1, allowed_actions: [], payload: { document_type: 'ISSUE' }, production_lines: [], inventory_lines: [{ lot_id: 'feed-lot', quantity_kg: '12.500', line_role: 'ISSUE' }] })
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '饲料与仓库' })); fireEvent.click(within(screen.getByRole('navigation', { name: '仓库资料分类' })).getByRole('button', { name: '仓库单据' })); fireEvent.click(await screen.findByRole('button', { name: '查看详情' }))
  const row = within(await screen.findByRole('region', { name: '作业主要信息' })).getByRole('listitem')
  expect(row).toHaveTextContent('饲料2026'); expect(row).toHaveTextContent('公斤12.5'); expect(row).toHaveTextContent('行用途领料')
  expect(within(row).queryByText('数量', { exact: true })).not.toBeInTheDocument(); expect(within(row).queryByText('方向', { exact: true })).not.toBeInTheDocument()
})
it('最高负责人按姓名纳入本公司IAM员工，默认SCOPED且提交真实后台用户ID', async () => {
  const original = globalThis.fetch, submitted: unknown[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, is_company_permission_owner: true, permissions: ['members.read', 'members.permission_manage', 'members.update'] } })
    if (path.includes('/function-users?')) return data({ items: [{ user_id: 'real-admin-id', display_name: '张三', login_name: 'zhangsan' }], next_cursor: null, has_more: false })
    if (path.endsWith('/members/from-admin')) { submitted.push(JSON.parse(String(init.body))); return data({ membership_id: 'new-member', user_id: 'farm-identity', version: 1, identity_kind: 'IAM_SEPARATE' }) }
    return original(path, init)
  }))
  await selectCompany()
  fireEvent.click(screen.getByRole('button', { name: '公司与成员' }))
  fireEvent.click(await screen.findByRole('button', { name: '纳入现有后台员工' }))
  const employee = await screen.findByLabelText(/本公司后台员工/)
  fireEvent.change(employee, { target: { value: 'real-admin-id' } })
  expect(screen.getByLabelText(/生产资源模式/)).toHaveValue('SCOPED')
  expect(screen.getByText(/不合并其微信身份/)).toBeVisible()
  fireEvent.click(screen.getByRole('dialog').querySelector('button[type=submit]')!)
  await waitFor(() => expect(submitted).toHaveLength(1))
  expect(submitted[0]).toEqual({ client_command_id: expect.any(String), admin_user_id: 'real-admin-id', role_code: 'FARMER', scope_mode: 'SCOPED' })
})
it('参考计算与人工校正随作业保存，参考值不会替换本次实际数量', async () => {
  const original = globalThis.fetch, posted: unknown[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, templates: [{ template_id: 'template', name: '本公司参考模板', current_version: 1 }], units: [{ unit_id: 'pond', name: '一号塘' }] })
    if (path.includes('/templates/template/versions')) return data({ items: [{ template_id: 'template', version: 1, required_attachments: 0, fields: [{ key: 'manual', label: '人工测量', value_type: 'NUMBER', required: true }, { key: 'reference', label: '参考计算量', value_type: 'NUMBER', compute: { expression: 'm * 10', scope: 'RECORD', precision: 2, inputs: [{ name: 'm', source: 'EXTRA_VALUE', field_key: 'manual' }] } }] }], has_more: false })
    if (path.endsWith('/calculate')) { const body = JSON.parse(String(init.body)); const correction = body.calculation_corrections[0]; return data({ reference_only: true, source_intakes: [], calculation_snapshots: [{ field_key: 'reference', scope: 'RECORD', intake_id: null, calculated_value: '100', corrected_value: correction?.corrected_value ?? null, correction_reason: correction?.reason ?? null, effective_value: correction?.corrected_value ?? '100', state: correction ? 'CORRECTED' : 'CALCULATED' }] }) }
    if (path.endsWith('/production/events') && init.method === 'POST') { posted.push(JSON.parse(String(init.body))); return data({ record_id: 'r', revision: 1, effect_status: 'POSTED', review_status: 'PENDING' }) }
    return original(path, init)
  }))
  await selectCompany()
  fireEvent.click(screen.getByRole('button', { name: '记一笔生产作业' }))
  fireEvent.change(screen.getByLabelText('作业类型 *'), { target: { value: 'MORTALITY' } })
  fireEvent.change(screen.getByLabelText('生产单元 *'), { target: { value: 'pond' } })
  fireEvent.change(screen.getByLabelText('数量'), { target: { value: '5' } })
  fireEvent.change(templateSelection(), { target: { value: 'template' } })
  fireEvent.change(await screen.findByLabelText('人工测量 *'), { target: { value: '10' } })
  expect(screen.queryByLabelText('参考计算量')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '计算参考值' }))
  fireEvent.change(await screen.findByLabelText('参考项1校正值'), { target: { value: '90' } })
  fireEvent.change(screen.getByLabelText('参考项1校正原因'), { target: { value: '参考测量校正' } })
  const submit = screen.getByRole('dialog').querySelector('button[type=submit]')!
  expect(submit).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '校验人工校正并重新预览' }))
  await waitFor(() => expect(submit).toBeEnabled())
  fireEvent.click(submit)
  await waitFor(() => expect(posted).toHaveLength(1))
  expect(posted[0]).toMatchObject({ count: '5', extra_values: { manual: '10' }, calculation_corrections: [{ field_key: 'reference', intake_id: null, corrected_value: '90', reason: '参考测量校正' }] })
})
it('超过50个版本时读完分页并准确使用当前发布版本', async () => {
  const original = globalThis.fetch, pages: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, templates: [{ template_id: 'template', name: '模板', current_version: 51 }], units: [{ unit_id: 'pond', name: '一号塘' }] })
    if (path.includes('/templates/template/versions')) { pages.push(path); return path.includes('cursor=next') ? data({ items: [{ version: 51, fields: [{ key: 'new', label: '新版人工字段', value_type: 'NUMBER' }] }], has_more: false }) : data({ items: Array.from({ length: 50 }, (_, index) => ({ version: index + 1, fields: [] })), has_more: true, next_cursor: 'next' }) }
    return original(path, init)
  }))
  await selectCompany()
  fireEvent.click(screen.getByRole('button', { name: '记一笔生产作业' }))
  fireEvent.change(templateSelection(), { target: { value: 'template' } })
  expect(await screen.findByLabelText('新版人工字段')).toBeVisible()
  expect(pages).toHaveLength(2)
})
it('更正的原模板版本缺失时阻提交，不能静默改用其它版本', async () => {
  const original = globalThis.fetch, mutations: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: [...bootstrap.member.permissions, 'records.correct'] }, templates: [{ template_id: 'template', name: '模板', current_version: 1 }], units: [{ unit_id: 'pond', name: '一号塘' }] })
    if (path.endsWith('/production/events')) return data({ items: [{ record_id: 'record', event_type: 'MORTALITY' }], has_more: false })
    if (path.endsWith('/records/record')) return data({ record: { record_id: 'record', record_kind: 'MORTALITY' }, current_revision: {}, revision: 1, review_status: 'PENDING', allowed_actions: ['CORRECT'], payload: { event_type: 'MORTALITY', occurred_at: '2026-10-15T08:00:00Z', unit_id: 'pond', count: '5', measurement_basis: 'REPORTED', template_ref: { template_id: 'template', version: 99 } } })
    if (path.includes('/templates/template/versions')) return data({ items: [{ version: 1, fields: [] }], has_more: false })
    if (path.endsWith('/corrections')) mutations.push(path)
    return original(path, init)
  }))
  await selectCompany()
  fireEvent.click(await screen.findByRole('button', { name: '查看详情' }))
  fireEvent.click(await screen.findByRole('button', { name: '更正作业内容' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('不能自动改用其他模板版本')
  expect(screen.getByRole('dialog').querySelector('button[type=submit]')).toBeDisabled()
  expect(mutations).toHaveLength(0)
})
it('农事预警分区通过新GET显示未保存状态，不调用旧大屏水质推进接口', async () => {
  const original = globalThis.fetch, monitorCalls: Array<{ path: string; method: string; body: unknown }> = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: ['iot.alerts.read'] }, units: [{ unit_id: 'pond', station_id: 'base', name: '一号塘' }], stations: [{ station_id: 'base', name: '本基地' }] })
    if (path.includes('/water-monitor')) { monitorCalls.push({ path, method: init.method ?? 'GET', body: init.body }); return data({ state: 'NOT_CONFIGURED', reason_code: 'MONITOR_NOT_CONFIGURED', unit_id: 'pond', station_id: 'base', source_type: 'DEVICE', data_truth: 'FIELD_UNVERIFIED', purpose: 'COMMISSIONING', evaluation_mode: 'ON_REFRESH', read_only: true, config_version: null, state_version: null, saved_at: null, items: [], retention_limit: 100, history_complete: false, has_more: false, next_cursor: null }) }
    return original(path, init)
  }))
  await selectCompany()
  fireEvent.click(screen.getByRole('button', { name: '物联网与预警' }))
  fireEvent.change(screen.getByLabelText('水质联调生产单元'), { target: { value: 'pond' } })
  expect(await screen.findByText(/大屏尚未保存该基地/)).toBeVisible()
  expect(monitorCalls).toEqual([{ path: `/api/iot/farm/v1/organizations/${company}/units/pond/water-monitor`, method: 'GET', body: undefined }])
})

it('照片列表采用冻结的基地拍摄日和时区，旧图不从原时间或电脑日期推算', async () => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/photos')) return data({ items: [
      { photo_id: 'shanghai', capture_at: '2026-10-15T16:30:00.123456Z', capture_local_date: '2026-10-16', time_zone: 'Asia/Shanghai', capture_date_basis: 'BASE_CAPTURE_TIME', unit_name: '上海塘' },
      { photo_id: 'new-york', capture_at: '2026-10-15T16:30:00.123456Z', capture_local_date: '2026-10-15', time_zone: 'America/New_York', capture_date_basis: 'BASE_CAPTURE_TIME', unit_name: '纽约塘' },
      { photo_id: 'legacy', capture_at: '2026-10-15T16:30:00.123456Z', capture_local_date: null, time_zone: null, capture_date_basis: 'LEGACY_UNCONFIRMED', unit_name: '旧照片' },
    ], has_more: false, next_cursor: null })
    return original(path, init)
  }))
  await selectCompany()
  fireEvent.click(screen.getByRole('button', { name: '照片管理' }))
  expect(await screen.findByText('上海塘')).toBeVisible()
  const table = within(screen.getByRole('table'))
  expect(table.getByRole('columnheader', { name: '基地拍摄日' })).toBeVisible()
  expect(table.getByText('2026-10-16')).toBeVisible()
  expect(table.getByText('2026-10-15')).toBeVisible()
  expect(table.getByText('北京时间')).toBeVisible()
  expect(table.getByText('纽约时间')).toBeVisible()
  expect(table.getByText('未知拍摄日期')).toBeVisible()
  expect(table.getByText('时区未识别')).toBeVisible()
  expect(table.queryByText('2026-10-15T16:30:00.123456Z')).not.toBeInTheDocument()
})

it('拍摄日期未知仍显示照片已冻结的时区，不从当前基地配置补算旧照片', async () => {
  const original = globalThis.fetch, photo = { photo_id: 'known-zone', unit_id: 'pond-a', unit_name: '确认归属塘', assignment_state: 'UNIT_ONLY', capture_at: null, capture_local_date: null, capture_date_basis: 'CAPTURE_TIME_UNKNOWN', time_zone: 'Asia/Shanghai', allowed_actions: [] }
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => path.endsWith('/bootstrap') && path.includes('/organizations/') ? data({ ...bootstrap, business_timezones: { base: 'America/New_York' } }) : path.endsWith('/photos') ? data({ items: [photo], has_more: false }) : path.endsWith('/photos/known-zone') ? data(photo) : original(path, init)))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '照片管理' })); const row = (await screen.findByText('确认归属塘')).closest('tr')!
  expect(within(row).getByText('未知拍摄日期')).toBeVisible(); expect(within(row).getByText('北京时间')).toBeVisible(); expect(within(row).queryByText('时区未识别')).not.toBeInTheDocument(); expect(within(row).queryByText('纽约时间')).not.toBeInTheDocument()
  fireEvent.click(within(row).getByRole('button', { name: '查看详情' })); const basis = within(await screen.findByRole('region', { name: '照片拍摄日期依据' }))
  expect(basis.getByText('未知拍摄日期')).toBeVisible(); expect(basis.getByText('北京时间')).toBeVisible(); expect(photo.capture_local_date).toBeNull(); expect(photo.time_zone).toBe('Asia/Shanghai')
})

it('按日期及未知日期在服务端筛选，分页保留日期与归档筛选且不截取电脑日期', async () => {
  const original = globalThis.fetch, requested: URL[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (/\/photos(?:\?|$)/.test(path)) {
      const url = new URL(path, window.location.origin); requested.push(url)
      return data({ items: [{ photo_id: 'filtered', unit_name: '筛选照片' }], next_cursor: url.searchParams.has('cursor') ? null : 'next-photo', has_more: !url.searchParams.has('cursor') })
    }
    return original(path, init)
  }))
  await selectCompany()
  fireEvent.click(screen.getByRole('button', { name: '照片管理' }))
  await screen.findByText('筛选照片')
  fireEvent.change(screen.getByLabelText('基地拍摄日'), { target: { value: '2026-10-16' } })
  await waitFor(() => expect(requested.at(-1)?.searchParams.get('capture_date')).toBe('2026-10-16'))
  fireEvent.change(screen.getByLabelText('归档状态'), { target: { value: 'UNASSIGNED' } })
  await waitFor(() => expect(requested.at(-1)?.searchParams.get('assignment_state')).toBe('UNASSIGNED'))
  const next = await screen.findByRole('button', { name: '下一页' })
  await waitFor(() => expect(next).toBeEnabled())
  fireEvent.click(next)
  await waitFor(() => expect(requested.at(-1)?.searchParams.get('cursor')).toBe('next-photo'))
  expect(requested.at(-1)?.searchParams.get('capture_date')).toBe('2026-10-16')
  expect(requested.at(-1)?.searchParams.get('assignment_state')).toBe('UNASSIGNED')
  fireEvent.click(screen.getByLabelText('仅未知拍摄日期'))
  await waitFor(() => expect(requested.at(-1)?.searchParams.get('capture_date')).toBe('UNKNOWN'))
  expect(requested.at(-1)?.searchParams.has('cursor')).toBe(false)
  expect(screen.getByLabelText('基地拍摄日')).toBeDisabled()
  expect(screen.getByLabelText('基地拍摄日')).toHaveValue('')
  fireEvent.click(screen.getByLabelText('仅未知拍摄日期'))
  await waitFor(() => expect(requested.at(-1)?.searchParams.has('capture_date')).toBe(false))
})

it('空塘照片显示归塘状态和基地拍摄日，已归档筛选同时保留有轮次照片', async () => {
  const original = globalThis.fetch, requested: URL[] = []
  const emptyPondPhoto = { photo_id: 'empty-pond-photo', unit_id: 'empty-pond', unit_name: '空塘', station_id: 'base', cycle_id: null, assignment_state: 'UNIT_ONLY', cycle_date_state: 'UNASSIGNED', category_code: 'NORMAL', capture_local_date: '2026-10-28', time_zone: 'Asia/Shanghai', capture_date_basis: 'BASE_CAPTURE_TIME', allowed_actions: [], note: '空塘巡查照片' }
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (/\/photos(?:\?|$)/.test(path)) { requested.push(new URL(path, window.location.origin)); return data({ items: [emptyPondPhoto, { ...emptyPondPhoto, photo_id: 'cycle-photo', unit_name: '在养塘', cycle_id: 'cycle', assignment_state: 'UNIT_CYCLE' }], has_more: false }) }
    if (path.endsWith('/photos/empty-pond-photo')) return data(emptyPondPhoto)
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '照片管理' }))
  const table = await screen.findByRole('region', { name: '照片' })
  expect(await within(table).findByText('已归档到塘')).toBeVisible(); expect(within(table).getByText('已归档')).toBeVisible()
  const emptyPondRow = within(table).getByText('已归档到塘').closest('tr')!
  expect(within(emptyPondRow).getByText('不关联养殖轮次')).toBeVisible(); expect(within(emptyPondRow).queryByText('未归档')).not.toBeInTheDocument()
  await act(async () => { fireEvent.change(screen.getByLabelText('归档状态'), { target: { value: 'ASSIGNED' } }) })
  await waitFor(() => expect(requested.at(-1)?.searchParams.get('assignment_state')).toBe('ASSIGNED'))
  expect(requested.some(url => url.searchParams.get('assignment_state') === 'UNIT_CYCLE')).toBe(false)
  const filteredTable = await screen.findByRole('region', { name: '照片' })
  fireEvent.click((await within(filteredTable).findAllByRole('button', { name: '查看详情' }))[0])
  const detail = await screen.findByRole('dialog')
  expect(within(detail).getByText('已归档到塘')).toBeVisible(); expect(within(detail).getByText('空塘')).toBeVisible(); expect(within(within(detail).getByRole('region', { name: '照片拍摄日期依据' })).getByText('2026-10-28')).toBeVisible()
  expect(within(detail).queryByText('UNIT_ONLY')).not.toBeInTheDocument(); expect(emptyPondPhoto.cycle_id).toBeNull()
  expect(within(detail).queryByRole('button', { name: '更正照片内容与归属' })).not.toBeInTheDocument()
})

it.each([
  { name: '空塘不填写轮次', unit: 'empty-pond', cycle: '', error: '' },
  { name: '有轮次沿用人工编号', unit: 'active-pond', cycle: 'original-cycle', error: '' },
  { name: '有轮次未填时保留草稿并显示服务端要求', unit: 'active-pond', cycle: '', error: '拍摄时点已有养殖轮次，请选择对应轮次' },
])('照片手工更正归属：$name', async ({ unit, cycle, error }) => {
  const original = globalThis.fetch, saved: Record<string, unknown>[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/bootstrap') && path.includes('/organizations/')) return data({ ...bootstrap, stations: [{ station_id: 'base', name: '清水基地' }], groups: [{ group_id: 'group', name: '一组', station_id: 'base' }], units: [{ unit_id: unit, name: cycle ? '在养塘' : '空塘', station_id: 'base', group_id: 'group' }], member: { ...bootstrap.member, permissions: [...bootstrap.member.permissions, 'photos.correct', 'photos.rearchive'] } })
    if (path.endsWith('/photos/photo')) return data({ photo_id: 'photo', current_version: 2, assignment_version: 3, allowed_actions: ['CORRECT'], assignment_state: 'UNASSIGNED', note: '待归属照片', capture_at: '2026-10-15T08:30:27.123456Z', time_source: 'EXIF' })
    if (path.includes('/photo-assignment-units?')) return data({ items: [photoAssignmentUnit(unit, { name: cycle ? '在养塘' : '空塘' })], has_more: false })
    if (path.includes('/photo-assignment-options?')) return data({ items: unit === 'empty-pond' ? [] : [{ cycle_id: 'original-cycle', opened_at: '2026-10-01T00:00:00Z', closed_at: null, state: 'OPEN' }], has_more: false, next_cursor: null })
    if (path.endsWith('/photos/photo/corrections')) { saved.push(JSON.parse(String(init.body))); return error ? data({ reason_code: 'VALIDATION_FAILED', message: error }, 422) : data({ photo_id: 'photo', current_version: 3, assignment_version: 4 }) }
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '照片管理' }))
  fireEvent.click(await within(await screen.findByRole('region', { name: '照片' })).findByRole('button', { name: '查看详情' }))
  fireEvent.click(await screen.findByRole('button', { name: '更正照片内容与归属' }))
  const form = within(await screen.findByRole('dialog', { name: '更正照片内容与归属' })), cycleField = form.getByRole('combobox', { name: '拍摄时的养殖轮次' })
  expect(cycleField).not.toBeRequired()
  await within(form.getByLabelText('更正归属单元')).findByRole('option', { name: cycle ? /在养塘/ : /空塘/ })
  fireEvent.change(form.getByLabelText('更正归属单元'), { target: { value: unit } }); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '核对拍摄位置和实际养殖情况' } })
  await waitFor(() => expect(cycleField).toBeEnabled())
  if (cycle) fireEvent.change(cycleField, { target: { value: cycle } })
  fireEvent.click(form.getByRole('button', { name: '更正照片内容与归属' }))
  await waitFor(() => expect(saved).toHaveLength(1))
  expect(saved[0]).toMatchObject({ unit_id: unit, expected_version: 2, expected_assignment_version: 3, reason: '核对拍摄位置和实际养殖情况' })
  expect(saved[0].client_command_id).toEqual(expect.any(String))
  expect(saved[0]).not.toHaveProperty('capture_at'); expect(saved[0]).not.toHaveProperty('time_source')
  if (cycle) expect(saved[0].cycle_id).toBe(cycle)
  else expect(saved[0]).not.toHaveProperty('cycle_id')
  if (error) { expect(await form.findByText(error)).toBeVisible(); expect(form.getByLabelText('更正归属单元')).toHaveValue(unit); expect(form.getByLabelText('更正／撤销原因')).toHaveValue('核对拍摄位置和实际养殖情况') }
  expect(calls.some(call => /\/units\/.*\/cycles|\/production\/events/.test(call.path) && call.body)).toBe(false)
})

const photoAssignmentUnit = (id: string, changed: Record<string, unknown> = {}) => ({ unit_id: id, code: id === 'pond-a' ? '001' : null, name: id === 'pond-a' ? 'A塘' : 'B塘', station_id: 'base', station_name: '清水基地', group_id: 'group', group_name: '一组', unit_type: 'POND', status: 'ACTIVE', business_timezone: 'Asia/Shanghai', ...changed })
function photoAssignmentFixture(read: (url: URL) => Response | Promise<Response>, readUnits: (url: URL) => Response | Promise<Response> = () => data({ items: [photoAssignmentUnit('pond-a'), photoAssignmentUnit('pond-b')], has_more: false }), captureAt: string | null = '2026-10-15T08:30:27.123456Z') {
  const original = globalThis.fetch, reads: URL[] = [], unitReads: URL[] = [], writes: Record<string, unknown>[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/bootstrap') && path.includes('/organizations/')) return data({ ...bootstrap, stations: [], groups: [], units: [], member: { ...bootstrap.member, permissions: ['photos.read', 'photos.correct', 'photos.rearchive'] } })
    if (path.includes('/sync/receipts/')) return data({ reason_code: 'RESOURCE_NOT_FOUND', message: '原照片更正尚无回执' }, 404)
    if (path.endsWith('/photos/photo')) return data({ photo_id: 'photo', current_version: 4, assignment_version: 6, allowed_actions: ['CORRECT'], category_code: 'NORMAL', capture_at: captureAt })
    if (path.includes('/photo-assignment-options?')) { const url = new URL(path, window.location.origin); reads.push(url); return read(url) }
    if (path.includes('/photo-assignment-units?')) { const url = new URL(path, window.location.origin); unitReads.push(url); return readUnits(url) }
    if (path.endsWith('/photos/photo/corrections')) { writes.push(JSON.parse(String(init.body))); return data({ photo_id: 'photo', record_id: 'photo-record', revision: 5, revision_id: 'photo-revision-5' }) }
    return original(path, init)
  }))
  return { reads, unitReads, writes }
}
async function photoAssignmentForm(waitUnits = true) {
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '照片管理' })); fireEvent.click(await within(await screen.findByRole('region', { name: '照片' })).findByRole('button', { name: '查看详情' })); fireEvent.click(await screen.findByRole('button', { name: '更正照片内容与归属' }))
  const form = within(await screen.findByRole('dialog', { name: '更正照片内容与归属' }))
  if (waitUnits) await form.findByRole('option', { name: /A塘/ })
  return form
}
it('照片日期未知时仅确认所属单元，不读取轮次或猜测拍摄时间', async () => {
  const h = photoAssignmentFixture(() => { throw new Error('日期未知不应读取轮次') }, undefined, null), form = await photoAssignmentForm()
  expect(form.getByLabelText('拍摄时间（本机时区）')).toHaveValue('')
  fireEvent.change(form.getByLabelText('更正归属单元'), { target: { value: 'pond-a' } }); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '确认塘口，拍摄日期记不清' } }); fireEvent.change(form.getByLabelText('备注'), { target: { value: '先保留现场记录' } })
  expect(form.queryByRole('combobox', { name: '拍摄时的养殖轮次' })).not.toBeInTheDocument(); expect(form.getByRole('button', { name: '更正照片内容与归属' })).toBeEnabled(); fireEvent.click(form.getByRole('button', { name: '更正照片内容与归属' }))
  await waitFor(() => expect(h.writes).toHaveLength(1)); expect(h.reads).toHaveLength(0); expect(h.writes[0]).toMatchObject({ unit_id: 'pond-a', expected_version: 4, expected_assignment_version: 6, note: '先保留现场记录' }); for (const key of ['cycle_id', 'capture_at', 'time_source']) expect(h.writes[0]).not.toHaveProperty(key)
})
it('照片补入唯一有效拍摄时间后才读取轮次，完整读取后也不自动选择', async () => {
  const clock = vi.spyOn(Intl.DateTimeFormat.prototype, 'resolvedOptions').mockReturnValue({ ...new Intl.DateTimeFormat().resolvedOptions(), timeZone: 'America/New_York' })
  try {
    let finish!: (value: Response) => void
    const h = photoAssignmentFixture(() => new Promise(resolve => { finish = resolve }), undefined, null), form = await photoAssignmentForm()
    fireEvent.change(form.getByLabelText('更正归属单元'), { target: { value: 'pond-a' } }); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '补上核实后的拍摄时间' } })
    fireEvent.change(form.getByLabelText('拍摄时间（本机时区）'), { target: { value: '2026-03-08T02:30' } }); expect(h.reads).toHaveLength(0); expect(form.queryByRole('combobox', { name: '拍摄时的养殖轮次' })).not.toBeInTheDocument()
    fireEvent.change(form.getByLabelText('拍摄时间（本机时区）'), { target: { value: '2026-10-20T08:30' } }); await waitFor(() => expect(h.reads).toHaveLength(1)); expect(form.getByRole('button', { name: '更正照片内容与归属' })).toBeDisabled()
    await act(async () => finish(data({ items: [{ cycle_id: 'known-cycle', opened_at: '2026-10-01T00:00:00Z', closed_at: null, state: 'OPEN' }], has_more: false })))
    const cycle = form.getByRole('combobox', { name: '拍摄时的养殖轮次' }); expect(cycle).toHaveValue(''); fireEvent.change(cycle, { target: { value: 'known-cycle' } }); fireEvent.click(form.getByRole('button', { name: '更正照片内容与归属' }))
    await waitFor(() => expect(h.writes).toHaveLength(1)); expect(h.writes[0]).toMatchObject({ unit_id: 'pond-a', cycle_id: 'known-cycle', capture_at: '2026-10-20T12:30:00.000Z', time_source: 'USER_REPORTED' })
  } finally { clock.mockRestore() }
})
it('原已知拍摄时间清空输入仍保留原值，不能借此跳过轮次读取失败', async () => {
  const h = photoAssignmentFixture(() => data({ reason_code: 'NETWORK_UNAVAILABLE', message: '轮次暂不可读取' }, 503)), form = await photoAssignmentForm()
  fireEvent.change(form.getByLabelText('更正归属单元'), { target: { value: 'pond-a' } }); await form.findByRole('button', { name: '重新读取养殖轮次' }); fireEvent.change(form.getByLabelText('拍摄时间（本机时区）'), { target: { value: '' } }); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '仍保留原拍摄时刻' } })
  expect(form.getByRole('combobox', { name: '拍摄时的养殖轮次' })).toBeInTheDocument(); expect(form.getByRole('button', { name: '更正照片内容与归属' })).toBeDisabled(); expect(h.writes).toHaveLength(0); expect(h.reads).toHaveLength(1)
})
it('未知日期临时填入后清空，旧轮次响应不能挂入仅归属单元的更正', async () => {
  let finish!: (value: Response) => void
  const h = photoAssignmentFixture(() => new Promise(resolve => { finish = resolve }), undefined, null), form = await photoAssignmentForm()
  fireEvent.change(form.getByLabelText('更正归属单元'), { target: { value: 'pond-a' } }); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '日期仍待核实' } }); fireEvent.change(form.getByLabelText('拍摄时间（本机时区）'), { target: { value: '2026-10-20T08:30' } }); await waitFor(() => expect(h.reads).toHaveLength(1))
  fireEvent.change(form.getByLabelText('拍摄时间（本机时区）'), { target: { value: '' } }); await act(async () => finish(data({ items: [{ cycle_id: 'late-cycle', opened_at: '2026-10-01T00:00:00Z', closed_at: null, state: 'OPEN' }], has_more: false })))
  expect(form.queryByRole('combobox', { name: '拍摄时的养殖轮次' })).not.toBeInTheDocument(); expect(form.getByRole('button', { name: '更正照片内容与归属' })).toBeEnabled(); fireEvent.click(form.getByRole('button', { name: '更正照片内容与归属' }))
  await waitFor(() => expect(h.writes).toHaveLength(1)); expect(h.writes[0]).not.toHaveProperty('cycle_id'); expect(h.writes[0]).not.toHaveProperty('capture_at')
})

it.each([null, '2026-10-15T08:30:27.123456Z'])('照片原时间%s只有点击标为未知才显式发送null，私有标记不入接口', async originalTime => {
  const h = photoAssignmentFixture(() => { throw new Error('明确未知不应读轮次') }, undefined, originalTime), form = await photoAssignmentForm()
  fireEvent.click(form.getByRole('button', { name: '标为未知' })); expect(form.getByRole('button', { name: '已标为未知' })).toBeDisabled(); expect(form.getByLabelText('拍摄时间（本机时区）')).toHaveValue('')
  fireEvent.change(form.getByLabelText('更正归属单元'), { target: { value: 'pond-a' } }); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '核对后原日期不能确认' } }); fireEvent.click(form.getByRole('button', { name: '更正照片内容与归属' }))
  await waitFor(() => expect(h.writes).toHaveLength(1)); expect(h.writes[0]).toMatchObject({ unit_id: 'pond-a', capture_at: null, time_source: 'UNKNOWN', expected_version: 4, expected_assignment_version: 6 }); expect(h.writes[0]).not.toHaveProperty('_photo_time_unknown'); expect(h.writes[0]).not.toHaveProperty('cycle_id'); expect(h.reads).toHaveLength(0)
})
it('照片标未知后重输有效时间会取消标记并按原严格时间流程提交', async () => {
  const value = '2026-10-20T08:30', h = photoAssignmentFixture(() => data({ items: [], has_more: false })), form = await photoAssignmentForm()
  fireEvent.click(form.getByRole('button', { name: '标为未知' })); fireEvent.change(form.getByLabelText('拍摄时间（本机时区）'), { target: { value } }); expect(form.getByRole('button', { name: '标为未知' })).toBeEnabled()
  fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '重新核实到唯一时刻' } }); fireEvent.click(form.getByRole('button', { name: '更正照片内容与归属' }))
  await waitFor(() => expect(h.writes).toHaveLength(1)); expect(h.writes[0]).toMatchObject({ capture_at: new Date(value).toISOString(), time_source: 'USER_REPORTED' }); expect(h.writes[0]).not.toHaveProperty('_photo_time_unknown'); expect(h.reads).toHaveLength(0)
})
it('标未知后输入DST空档仍拒绝，不把无效输入暗中保存为未知', async () => {
  const clock = vi.spyOn(Intl.DateTimeFormat.prototype, 'resolvedOptions').mockReturnValue({ ...new Intl.DateTimeFormat().resolvedOptions(), timeZone: 'America/New_York' })
  try {
    const h = photoAssignmentFixture(() => data({ items: [], has_more: false })), form = await photoAssignmentForm(); fireEvent.click(form.getByRole('button', { name: '标为未知' })); fireEvent.change(form.getByLabelText('拍摄时间（本机时区）'), { target: { value: '2026-03-08T02:30' } }); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '不能默认未知忽略错误时间' } }); fireEvent.click(form.getByRole('button', { name: '更正照片内容与归属' }))
    expect(await form.findByText(/拍摄时间不存在或出现两次/)).toBeVisible(); expect(h.writes).toHaveLength(0); expect(form.getByLabelText('拍摄时间（本机时区）')).toHaveValue('2026-03-08T02:30')
  } finally { clock.mockRestore() }
})
it('标未知保留本机显式轮次直到用户取消，不能默清或暗挂周期', async () => {
  const h = photoAssignmentFixture(() => data({ items: [{ cycle_id: 'chosen-cycle', opened_at: '2026-10-01T00:00:00Z', closed_at: null, state: 'OPEN' }], has_more: false })), form = await photoAssignmentForm()
  fireEvent.change(form.getByLabelText('更正归属单元'), { target: { value: 'pond-a' } }); const select = form.getByRole('combobox', { name: '拍摄时的养殖轮次' }); await waitFor(() => expect(select).toBeEnabled()); fireEvent.change(select, { target: { value: 'chosen-cycle' } }); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '需要先处理原轮次选择' } }); fireEvent.click(form.getByRole('button', { name: '标为未知' }))
  expect(form.getByRole('combobox', { name: '拍摄时的养殖轮次' })).toHaveValue('chosen-cycle'); expect(form.getByRole('button', { name: '更正照片内容与归属' })).toBeDisabled(); expect(h.writes).toHaveLength(0)
  fireEvent.click(form.getByRole('button', { name: '取消本次轮次选择' })); expect(form.queryByRole('combobox', { name: '拍摄时的养殖轮次' })).not.toBeInTheDocument(); fireEvent.click(form.getByRole('button', { name: '更正照片内容与归属' }))
  await waitFor(() => expect(h.writes).toHaveLength(1)); expect(h.writes[0]).toMatchObject({ unit_id: 'pond-a', capture_at: null, time_source: 'UNKNOWN' }); expect(h.writes[0]).not.toHaveProperty('cycle_id')
})
it('标未知写入结果不确定后控件不能改原body和UUID，原操作重试保持null', async () => {
  const h = photoAssignmentFixture(() => data({ items: [], has_more: false })), original = globalThis.fetch, commands: unknown[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => { if (path.endsWith('/photos/photo/corrections')) { commands.push(JSON.parse(String(init.body))); if (commands.length === 1) return data({ reason_code: 'NETWORK_UNAVAILABLE', message: '原结果待核对' }, 503) } return original(path, init) }))
  const form = await photoAssignmentForm(); fireEvent.click(form.getByRole('button', { name: '标为未知' })); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '不重造未知原命令' } }); fireEvent.click(form.getByRole('button', { name: '更正照片内容与归属' })); const retry = await form.findByRole('button', { name: '用原操作重试' })
  expect(form.getByLabelText('拍摄时间（本机时区）')).toBeDisabled(); expect(form.getByRole('button', { name: '已标为未知' })).toBeDisabled(); fireEvent.change(form.getByLabelText('拍摄时间（本机时区）'), { target: { value: '2026-10-20T08:30' } }); fireEvent.click(retry)
  await waitFor(() => expect(commands).toHaveLength(2)); expect(commands[1]).toEqual(commands[0]); expect(commands[1]).toMatchObject({ capture_at: null, time_source: 'UNKNOWN' }); expect(commands[1]).not.toHaveProperty('_photo_time_unknown'); expect(h.writes).toHaveLength(1); expect(h.reads).toHaveLength(0)
})

it('照片归档冷启动无结构目录也能读取专用单元分页，完整成功前不发布部分单元', async () => {
  let finish!: (value: Response) => void
  const h = photoAssignmentFixture(() => data({ items: [], has_more: false }), url => url.searchParams.has('cursor') ? new Promise(resolve => { finish = resolve }) : data({ items: [photoAssignmentUnit('pond-a')], has_more: true, next_cursor: 'next-unit+/' }))
  const form = await photoAssignmentForm(false); await waitFor(() => expect(h.unitReads).toHaveLength(2))
  expect(form.queryByRole('option', { name: /A塘/ })).not.toBeInTheDocument(); expect(h.reads).toHaveLength(0)
  await act(async () => finish(data({ items: [photoAssignmentUnit('coop', { name: '历史鸡舍', unit_type: 'COOP', status: 'INACTIVE', business_timezone: null })], has_more: false })))
  expect(await form.findByRole('option', { name: /A塘.*编号 001/ })).toHaveValue('pond-a'); expect(form.getByRole('option', { name: /历史鸡舍.*已停用/ })).toHaveValue('coop')
  expect(h.unitReads[0].searchParams.get('limit')).toBe('200'); expect(h.unitReads[1].searchParams.get('cursor')).toBe('next-unit+/'); expect(calls.filter(call => /\/units(?:\?|$)|\/stations(?:\?|$)|\/production\//.test(call.path))).toEqual([])
})
it.each(['失权', '字段缺失', '字段越界'])('照片归属单元目录%s不当成无塘，备注更正仍可独立保存', async mode => {
  const row = photoAssignmentUnit('pond-a')
  const h = photoAssignmentFixture(() => data({ items: [], has_more: false }), () => mode === '失权' ? data({ reason_code: 'SCOPE_FORBIDDEN', message: '照片归档范围已变化' }, 403) : data({ items: [mode === '字段越界' ? { ...row, quantity: 5000 } : { ...row, business_timezone: undefined }], has_more: false }))
  const form = await photoAssignmentForm(false); await form.findByRole('button', { name: '重新读取照片归属单元' })
  expect(form.queryByRole('option', { name: /A塘/ })).not.toBeInTheDocument(); expect(form.queryByText('授权范围内暂无可选单元')).not.toBeInTheDocument(); expect(h.reads).toHaveLength(0)
  fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '只核对照片说明' } }); fireEvent.change(form.getByLabelText('备注'), { target: { value: '归属目录失败也保留说明' } }); expect(form.getByRole('button', { name: '更正照片内容与归属' })).toBeEnabled(); fireEvent.click(form.getByRole('button', { name: '更正照片内容与归属' }))
  await waitFor(() => expect(h.writes).toHaveLength(1)); expect(h.writes[0]).not.toHaveProperty('unit_id'); expect(h.writes[0]).not.toHaveProperty('cycle_id')
})
it('照片归档失权后不展示旧单元，重读新范围不复活原选择', async () => {
  let initial = true
  const h = photoAssignmentFixture(() => data({ reason_code: 'SCOPE_FORBIDDEN', message: '原塘已不在当前范围' }, 403), () => { const items = initial ? [photoAssignmentUnit('pond-a'), photoAssignmentUnit('pond-b')] : [photoAssignmentUnit('pond-b')]; initial = false; return data({ items, has_more: false }) })
  const form = await photoAssignmentForm(); fireEvent.change(form.getByLabelText('更正归属单元'), { target: { value: 'pond-a' } }); const retry = await form.findByRole('button', { name: '重新读取照片归属单元' })
  expect(form.queryByRole('option', { name: /A塘|B塘/ })).not.toBeInTheDocument(); expect(form.getByRole('button', { name: '更正照片内容与归属' })).toBeDisabled()
  fireEvent.click(retry); await form.findByRole('option', { name: /B塘/ }); expect(form.queryByRole('option', { name: /A塘/ })).not.toBeInTheDocument(); expect(form.getByRole('option', { name: '原选择单元（待核对）' })).toBeDisabled(); expect(form.getByRole('button', { name: '更正照片内容与归属' })).toBeDisabled(); expect(h.writes).toHaveLength(0)
})
it.each(['Asia/Shanghai', null, 'Invalid/Zone'])('照片轮次按明确基地时区%s显示，不用UTC日期冒充基地日期', async timeZone => {
  const raw = '2026-10-20T23:30:13.123456Z', h = photoAssignmentFixture(() => data({ items: [{ cycle_id: 'dated-cycle', opened_at: raw, closed_at: null, state: 'OPEN' }], has_more: false }), () => data({ items: [photoAssignmentUnit('pond-a', { business_timezone: timeZone })], has_more: false }))
  const form = await photoAssignmentForm(); fireEvent.change(form.getByLabelText('更正归属单元'), { target: { value: 'pond-a' } }); await waitFor(() => expect(form.getByRole('combobox', { name: '拍摄时的养殖轮次' })).toBeEnabled())
  const choice = form.getByRole('option', { name: /养殖中/ }); expect(choice).toHaveValue('dated-cycle'); expect(choice).toHaveAttribute('title', expect.stringContaining(raw)); expect(h.reads[0].searchParams.get('unit_id')).toBe('pond-a')
  if (timeZone === 'Asia/Shanghai') expect(choice).toHaveTextContent('2026-10-21 07:30 北京时间')
  else { expect(choice).toHaveTextContent(raw); expect(choice).toHaveTextContent('基地时区待核对'); expect(choice).not.toHaveTextContent('2026-10-21') }
})

it('照片归档仅取专用轮次目录，分页保留塘口并完整读取后按开始时间展示', async () => {
  const h = photoAssignmentFixture(url => data(url.searchParams.has('cursor') ? { items: [{ cycle_id: 'new-cycle', opened_at: '2026-10-20T01:00:00+00:00', closed_at: null, state: 'OPEN' }, { cycle_id: 'conflict-cycle', opened_at: '2026-10-15T01:00:00+00:00', closed_at: null, state: 'CONFLICT' }, { cycle_id: 'void-cycle', opened_at: '2026-10-10T01:00:00+00:00', closed_at: null, state: 'VOIDED' }], has_more: false, next_cursor: null } : { items: [{ cycle_id: 'old-cycle', opened_at: '2026-09-01T01:00:00+00:00', closed_at: '2026-09-20T01:00:00+00:00', state: 'CLOSED' }], has_more: true, next_cursor: 'next/photo+=' }))
  const form = await photoAssignmentForm(); expect(h.reads).toHaveLength(0)
  fireEvent.change(form.getByLabelText('更正归属单元'), { target: { value: 'pond-a' } })
  const cycles = form.getByRole('combobox', { name: '拍摄时的养殖轮次' }); await waitFor(() => expect(cycles).toBeEnabled())
  expect(h.reads).toHaveLength(2); expect(h.reads.every(url => url.searchParams.get('unit_id') === 'pond-a' && url.searchParams.get('limit') === '200')).toBe(true); expect(h.reads[1].searchParams.get('cursor')).toBe('next/photo+=')
  const choices = within(cycles).getAllByRole('option'); expect(choices[0]).toHaveTextContent('未选轮次'); expect(choices[1]).toHaveValue('new-cycle'); expect(choices.at(-1)).toHaveValue('old-cycle')
  expect(form.getByRole('option', { name: /日期冲突/ })).toHaveValue('conflict-cycle'); expect(form.getByRole('option', { name: /已作废/ })).toBeDisabled()
  fireEvent.change(cycles, { target: { value: 'new-cycle' } }); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '核对拍摄时的养殖轮次' } }); fireEvent.click(form.getByRole('button', { name: '更正照片内容与归属' }))
  await waitFor(() => expect(h.writes).toHaveLength(1)); expect(h.writes[0]).toMatchObject({ unit_id: 'pond-a', cycle_id: 'new-cycle', expected_version: 4, expected_assignment_version: 6 })
  expect(calls.some(call => /\/units\/.*\/cycles/.test(call.path))).toBe(false)
})
it('照片轮次快速换塘时丢弃旧响应，读取期间不允许提交', async () => {
  let finish!: (value: Response) => void
  const h = photoAssignmentFixture(url => url.searchParams.get('unit_id') === 'pond-a' ? new Promise(resolve => { finish = resolve }) : data({ items: [{ cycle_id: 'cycle-b', opened_at: '2026-10-20T01:00:00Z', closed_at: null, state: 'OPEN' }], has_more: false }))
  const form = await photoAssignmentForm(); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '改为正确塘口' } }); fireEvent.change(form.getByLabelText('更正归属单元'), { target: { value: 'pond-a' } })
  await waitFor(() => expect(h.reads).toHaveLength(1)); expect(form.getByRole('button', { name: '更正照片内容与归属' })).toBeDisabled(); fireEvent.submit(form.getByRole('button', { name: '更正照片内容与归属' }).closest('form')!); expect(h.writes).toHaveLength(0)
  fireEvent.change(form.getByLabelText('更正归属单元'), { target: { value: 'pond-b' } }); await waitFor(() => expect(form.getByRole('combobox', { name: '拍摄时的养殖轮次' })).toBeEnabled())
  fireEvent.change(form.getByRole('combobox', { name: '拍摄时的养殖轮次' }), { target: { value: 'cycle-b' } }); await act(async () => finish(data({ items: [{ cycle_id: 'late-a', opened_at: '2026-10-21T01:00:00Z', closed_at: null, state: 'OPEN' }], has_more: false })))
  expect(form.queryByRole('option', { name: /2026-10-21/ })).not.toBeInTheDocument(); expect(form.getByRole('combobox', { name: '拍摄时的养殖轮次' })).toHaveValue('cycle-b')
})
it.each(['失权', '分页未完成', '目录字段越界', '缺少结束字段', '重复轮次'])('照片轮次目录%s不能当空塘；取消改塘后仍可单独更正备注', async mode => {
  const row = { cycle_id: 'partial', opened_at: '2026-10-20T01:00:00Z', closed_at: null, state: 'OPEN' }
  const h = photoAssignmentFixture(() => mode === '失权' ? data({ reason_code: 'SCOPE_FORBIDDEN', message: '当前没有照片归档权限' }, 403) : data({ items: mode === '目录字段越界' ? [{ ...row, count: 5000, batch_name: '不得展示的批次' }] : mode === '缺少结束字段' ? [{ cycle_id: row.cycle_id, opened_at: row.opened_at, state: row.state }] : mode === '重复轮次' ? [row, row] : [row], has_more: mode === '分页未完成', next_cursor: null }))
  const form = await photoAssignmentForm(); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '保留原更正原因' } }); fireEvent.change(form.getByLabelText('更正归属单元'), { target: { value: 'pond-a' } })
  await form.findByRole('button', { name: mode === '失权' ? '重新读取照片归属单元' : '重新读取养殖轮次' }); expect(form.getByRole('button', { name: '更正照片内容与归属' })).toBeDisabled(); expect(form.queryByRole('option', { name: /2026-10-20/ })).not.toBeInTheDocument(); expect(h.writes).toHaveLength(0)
  if (mode === '失权') expect(form.queryByRole('option', { name: /A塘|B塘/ })).not.toBeInTheDocument()
  fireEvent.change(form.getByLabelText('更正归属单元'), { target: { value: '' } }); fireEvent.change(form.getByLabelText('备注'), { target: { value: '只改说明' } }); await waitFor(() => expect(form.getByRole('button', { name: '更正照片内容与归属' })).toBeEnabled()); fireEvent.click(form.getByRole('button', { name: '更正照片内容与归属' }))
  await waitFor(() => expect(h.writes).toHaveLength(1)); expect(h.writes[0]).toMatchObject({ note: '只改说明' }); expect(h.writes[0]).not.toHaveProperty('unit_id'); expect(h.writes[0]).not.toHaveProperty('cycle_id')
})
it('照片轮次目录跨公司迟到后不恢复原表单', async () => {
  let finish!: (value: Response) => void
  const other = '20000000-0000-4000-8000-000000000002', h = photoAssignmentFixture(() => new Promise(resolve => { finish = resolve })), original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => path.split('?')[0].endsWith('/me/companies') ? data({ items: [{ organization_id: company, name: '测试公司' }, { organization_id: other, name: '第二公司' }], has_more: false }) : path.includes(other) && path.endsWith('/bootstrap') ? data({ ...bootstrap, organization: { organization_id: other, name: '第二公司' } }) : original(path, init)))
  const form = await photoAssignmentForm(); fireEvent.change(form.getByLabelText('更正归属单元'), { target: { value: 'pond-a' } }); await waitFor(() => expect(h.reads).toHaveLength(1))
  fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: other } }); expect(screen.queryByRole('dialog', { name: '更正照片内容与归属' })).not.toBeInTheDocument()
  await act(async () => finish(data({ items: [{ cycle_id: 'old-company-cycle', opened_at: '2026-10-20T01:00:00Z', closed_at: null, state: 'OPEN' }], has_more: false })))
  await waitFor(() => expect(screen.getByLabelText('当前公司')).toHaveValue(other))
  expect(screen.queryByRole('dialog', { name: '更正照片内容与归属' })).not.toBeInTheDocument(); expect(screen.queryByRole('option', { name: /old-company-cycle/ })).not.toBeInTheDocument(); expect(h.writes).toHaveLength(0)
})
it('照片归属写入结果未知时按原body和UUID重试，不因目录重复读取重造命令', async () => {
  const h = photoAssignmentFixture(() => data({ items: [], has_more: false })), original = globalThis.fetch, commands: unknown[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/photos/photo/corrections')) { commands.push(JSON.parse(String(init.body))); if (commands.length === 1) return data({ reason_code: 'NETWORK_UNAVAILABLE', message: '回执尚未取得' }, 503) }
    return original(path, init)
  }))
  const form = await photoAssignmentForm(); fireEvent.change(form.getByLabelText('更正归属单元'), { target: { value: 'pond-a' } }); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '核对空塘现场' } }); await waitFor(() => expect(form.getByRole('button', { name: '更正照片内容与归属' })).toBeEnabled()); fireEvent.click(form.getByRole('button', { name: '更正照片内容与归属' }))
  const retry = await form.findByRole('button', { name: '用原操作重试' }); expect(form.getByLabelText('更正归属单元')).toBeDisabled(); fireEvent.click(retry)
  await waitFor(() => expect(commands).toHaveLength(2)); expect(commands[1]).toEqual(commands[0]); expect(h.reads).toHaveLength(1); expect(h.writes).toHaveLength(1)
})

it.each([
  { name: '未改时间保留原微秒精度与原时间来源', captureAt: '2026-10-15T08:30:27.123456Z', changed: '' },
  { name: '已知重复小时的原时刻不改时仍保留精确值', captureAt: '2026-11-01T06:30:13.123456789Z', changed: '' },
  { name: '原时间未知且未填写时不默认当前时间', captureAt: null, changed: '' },
  { name: '实际更正原拍摄时间', captureAt: '2026-10-15T08:30:27.123456Z', changed: '2026-10-16T09:45' },
  { name: '原时间未知后补充真实时间', captureAt: null, changed: '2026-10-16T09:45' },
])('照片更正拍摄时间：$name', async ({ captureAt, changed }) => {
  const original = globalThis.fetch, saved: Record<string, unknown>[] = []
  const photo = { photo_id: 'photo', current_version: 4, assignment_version: 6, allowed_actions: ['CORRECT'], assignment_state: 'UNIT_ONLY', category_code: 'NORMAL', note: '原备注', capture_at: captureAt, time_source: captureAt ? 'EXIF' : 'UNKNOWN' }, unchanged = { ...photo }
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/bootstrap') && path.includes('/organizations/')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: [...bootstrap.member.permissions, 'photos.correct'] } })
    if (path.endsWith('/photos/photo')) return data(photo)
    if (path.endsWith('/photos/photo/corrections')) { saved.push(JSON.parse(String(init.body))); return data({ photo_id: 'photo', current_version: 5 }) }
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '照片管理' }))
  fireEvent.click(await within(await screen.findByRole('region', { name: '照片' })).findByRole('button', { name: '查看详情' }))
  fireEvent.click(await screen.findByRole('button', { name: '更正照片内容与归属' }))
  const form = within(await screen.findByRole('dialog', { name: '更正照片内容与归属' })), time = form.getByLabelText('拍摄时间（本机时区）')
  expect(time).toHaveAttribute('type', 'datetime-local'); expect(time).not.toBeRequired()
  const expectedInitial = captureAt ? new Date(new Date(captureAt).getTime() - new Date(captureAt).getTimezoneOffset() * 60000).toISOString().slice(0, 16) : ''
  expect(time).toHaveValue(expectedInitial)
  fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '核对原图和现场记录' } }); fireEvent.change(form.getByLabelText('备注'), { target: { value: '只保留实际更正' } })
  if (changed) fireEvent.change(time, { target: { value: changed } })
  fireEvent.click(form.getByRole('button', { name: '更正照片内容与归属' }))
  await waitFor(() => expect(saved).toHaveLength(1))
  expect(saved[0]).toMatchObject({ expected_version: 4, reason: '核对原图和现场记录', note: '只保留实际更正' })
  if (changed) expect(saved[0]).toMatchObject({ capture_at: new Date(changed).toISOString(), time_source: 'USER_REPORTED' })
  else { expect(saved[0]).not.toHaveProperty('capture_at'); expect(saved[0]).not.toHaveProperty('time_source') }
  expect(photo).toEqual(unchanged); expect(saved[0]).not.toHaveProperty('unit_id')
  expect(calls.some(call => call.path.includes('/photo-assignment-options'))).toBe(false)
})

it.each(['2026-03-08T02:30', '2026-11-01T01:30'])('照片更正拒绝不存在或重复的本机时间%s，不POST且保留输入', async captureAt => {
  const clock = vi.spyOn(Intl.DateTimeFormat.prototype, 'resolvedOptions').mockReturnValue({ ...new Intl.DateTimeFormat().resolvedOptions(), timeZone: 'America/New_York' })
  try {
    const original = globalThis.fetch, writes: unknown[] = []
    vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
      if (path.endsWith('/bootstrap') && path.includes('/organizations/')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: [...bootstrap.member.permissions, 'photos.correct'] } })
      if (path.endsWith('/photos/photo')) return data({ photo_id: 'photo', current_version: 4, assignment_version: 6, allowed_actions: ['CORRECT'], category_code: 'NORMAL', capture_at: '2026-10-15T08:30:27.123456Z' })
      if (path.endsWith('/photos/photo/corrections')) { writes.push(JSON.parse(String(init.body))); return data({ photo_id: 'photo', current_version: 5 }) }
      return original(path, init)
    }))
    await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '照片管理' })); fireEvent.click(await within(await screen.findByRole('region', { name: '照片' })).findByRole('button', { name: '查看详情' })); fireEvent.click(await screen.findByRole('button', { name: '更正照片内容与归属' }))
    const form = within(await screen.findByRole('dialog', { name: '更正照片内容与归属' }))
    fireEvent.change(form.getByLabelText('拍摄时间（本机时区）'), { target: { value: captureAt } }); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '核对原图时间' } }); fireEvent.change(form.getByLabelText('备注'), { target: { value: '保留本次说明' } }); fireEvent.click(form.getByRole('button', { name: '更正照片内容与归属' }))
    expect(await form.findByText(/拍摄时间不存在或出现两次/)).toBeVisible(); expect(writes).toHaveLength(0)
    expect(form.getByLabelText('拍摄时间（本机时区）')).toHaveValue(captureAt); expect(form.getByLabelText('更正／撤销原因')).toHaveValue('核对原图时间'); expect(form.getByLabelText('备注')).toHaveValue('保留本次说明'); expect(form.getByRole('button', { name: '更正照片内容与归属' })).toBeEnabled()
  } finally { clock.mockRestore() }
})

it('基地业务时区标签使用中文且保留原配置值', async () => {
  const original = globalThis.fetch, settings = { station_id: 'base', business_timezone: 'Asia/Shanghai', version: 0 }
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => path.endsWith('/bootstrap') && path.includes('/organizations/') ? data({ ...bootstrap, stations: [{ station_id: 'base', name: '清水基地' }], member: { ...bootstrap.member, permissions: [...bootstrap.member.permissions, 'structure.station.configure'] } }) : path.endsWith('/stations/base/settings') ? data(settings) : original(path, init)))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '基地与生产单元' })); fireEvent.click(await screen.findByRole('button', { name: '业务时区设置' }))
  const detail = within(await screen.findByRole('dialog', { name: '基地业务时区' }))
  expect(detail.getByText('基地业务时区', { selector: 'dt' })).toBeVisible(); expect(detail.getByText('北京时间')).toBeVisible(); expect(detail.queryByText('business_timezone')).not.toBeInTheDocument(); expect(settings.business_timezone).toBe('Asia/Shanghai')
})

it.each([['Asia/Shanghai', '北京时间'], ['America/New_York', '纽约时间'], ['Invalid/Zone', '时区未识别']])('照片列表与详情只翻译冻结时区%s，不借当前基地重算日期', async (zone, label) => {
  const original = globalThis.fetch, photo = { photo_id: 'photo', current_version: 2, allowed_actions: [], station_id: 'base', assignment_state: 'UNIT_CYCLE', capture_at: '2026-10-15T16:30:00.123456Z', capture_local_date: '2026-10-16', time_zone: zone, capture_date_basis: 'BASE_CAPTURE_TIME' }, frozen = JSON.stringify(photo), reads: RequestInit[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/bootstrap') && path.includes('/organizations/')) return data({ ...bootstrap, business_timezones: { base: 'America/Los_Angeles' } })
    if (path.endsWith('/photos') || path.endsWith('/photos/photo')) { reads.push(init); return data(path.endsWith('/photos') ? { items: [photo], has_more: false } : photo) }
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '照片管理' })); expect(await within(await screen.findByRole('table', { name: '照片' })).findByText(label)).toBeVisible(); fireEvent.click(screen.getByRole('button', { name: '查看详情' })); const dialog = within(await screen.findByRole('dialog'))
  expect(dialog.getByRole('region', { name: '照片拍摄日期依据' })).toHaveTextContent('2026-10-16'); expect(dialog.getByRole('region', { name: '照片拍摄日期依据' })).toHaveTextContent(label); fireEvent.click(dialog.getByText('完整照片资料与版本历史')); expect(dialog.queryByText(zone, { exact: true })).not.toBeInTheDocument(); expect(JSON.stringify(photo)).toBe(frozen); expect(reads.length).toBeGreaterThan(0); expect(reads.every(init => (!init.method || init.method === 'GET') && init.body === undefined)).toBe(true)
})
it('照片详情同时保留内容、归属和日期依据历史，不增加更正或撤销权限', async () => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/photos/photo')) return data({ photo_id: 'photo', current_version: 2, allowed_actions: [], note: '当前照片说明', capture_at: '2026-10-15T16:30:00.123456Z', capture_local_date: '2026-10-16', time_zone: 'Asia/Shanghai', capture_date_basis: 'BASE_CAPTURE_TIME' })
    if (path.endsWith('/assignment-history')) return data({ items: [{ assignment_version: 1, reason: '唯一位置归属依据' }] })
    if (path.endsWith('/content-history')) return data({ items: [{ revision_no: 2, reason: '原内容修订原因' }] })
    if (path.endsWith('/capture-date-history')) return data({ items: [{ capture_date_id: 'frozen-date', date_version: 1, captured_at: '2026-10-15T16:30:00.123456Z', time_zone: 'Asia/Shanghai', capture_local_date: '2026-10-16', basis: 'BASE_CAPTURE_TIME', cause: 'CREATE' }], has_more: true, next_cursor: 'date-next' })
    if (path.endsWith('/capture-date-history?cursor=date-next')) return data({ items: [{ capture_date_id: 'corrected-date', date_version: 2, captured_at: '2026-10-15T16:30:00.123456Z', time_zone: 'America/New_York', capture_local_date: '2026-10-15', basis: 'BASE_CAPTURE_TIME', cause: 'EXPLICIT_CORRECTION' }], has_more: false, next_cursor: null })
    return original(path, init)
  }))
  await selectCompany()
  fireEvent.click(screen.getByRole('button', { name: '照片管理' }))
  fireEvent.click(await screen.findByRole('button', { name: '查看详情' }))
  const dialog = within(await screen.findByRole('dialog'))
  expect(dialog.getByRole('region', { name: '照片拍摄日期依据' })).toHaveTextContent('2026-10-16'); expect(dialog.getByRole('region', { name: '照片拍摄日期依据' })).toHaveTextContent('北京时间')
  expect(dialog.getByText('当前照片说明')).toBeVisible()
  const summary = dialog.getByText('完整照片资料与版本历史')
  expect(summary.closest('details')).not.toHaveAttribute('open')
  expect(dialog.getByText('唯一位置归属依据')).not.toBeVisible()
  fireEvent.click(summary)
  expect(dialog.getByText('唯一位置归属依据')).toBeVisible()
  expect(dialog.getByText('原内容修订原因')).toBeVisible()
  expect(dialog.getByText('拍摄日期依据历史')).toBeVisible()
  expect(dialog.getAllByText('冻结拍摄时刻')).toHaveLength(2)
  expect(dialog.getByText('corrected-date')).toBeVisible()
  expect(dialog.getByText('人工明确更正')).toBeVisible()
  expect(dialog.getAllByText('2026-10-15T16:30:00.123456Z')).toHaveLength(3)
  expect(dialog.queryByRole('button', { name: '更正照片内容与归属' })).not.toBeInTheDocument()
  expect(dialog.queryByRole('button', { name: '撤销照片' })).not.toBeInTheDocument()
})

it('切换公司清除拍摄日期筛选，旧公司的日期历史迟到响应不能打开详情', async () => {
  const other = '20000000-0000-4000-8000-000000000002', original = globalThis.fetch, photoRequests: URL[] = []
  let releaseHistory: ((value: Response) => void) | undefined
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.split('?')[0].endsWith('/me/companies')) return data({ items: [{ organization_id: company, name: '测试公司' }, { organization_id: other, name: '第二公司' }], has_more: false, next_cursor: null })
    if (path.includes(other) && path.endsWith('/bootstrap')) return data({ ...bootstrap, organization: { organization_id: other, name: '第二公司' } })
    if (path.endsWith('/capture-date-history')) return new Promise<Response>(resolve => { releaseHistory = resolve })
    if (/\/photos(?:\?|$)/.test(path)) { photoRequests.push(new URL(path, window.location.origin)); return data({ items: [{ photo_id: 'photo', unit_name: path.includes(other) ? '第二公司照片' : '原公司照片' }], has_more: false }) }
    return original(path, init)
  }))
  await selectCompany()
  fireEvent.click(screen.getByRole('button', { name: '照片管理' }))
  await screen.findByText('原公司照片')
  fireEvent.change(screen.getByLabelText('基地拍摄日'), { target: { value: '2026-10-16' } })
  fireEvent.click(await screen.findByRole('button', { name: '查看详情' }))
  await waitFor(() => expect(releaseHistory).toBeDefined())
  fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: other } })
  // 原后台会话写锁等待读取结束；模拟已发出的旧响应在切换开始后才到达。
  releaseHistory!(data({ items: [{ capture_date_id: 'old-private-date', date_version: 99 }] }))
  await screen.findByText('第二公司照片')
  expect(screen.getByLabelText('基地拍摄日')).toHaveValue('')
  expect(photoRequests.at(-1)?.searchParams.has('capture_date')).toBe(false)
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(screen.queryByText('old-private-date')).not.toBeInTheDocument()
})

it('日期历史游标重复时明确报错，不把残缺首段当成完整历史', async () => {
  const original = globalThis.fetch
  let historyCalls = 0
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/capture-date-history')) { historyCalls += 1; return data({ items: [{ capture_date_id: 'partial-date', date_version: 1 }], has_more: true, next_cursor: 'repeated' }) }
    return original(path, init)
  }))
  await selectCompany()
  fireEvent.click(screen.getByRole('button', { name: '照片管理' }))
  fireEvent.click(await screen.findByRole('button', { name: '查看详情' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('照片日期历史分页未完成')
  expect(historyCalls).toBe(2)
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  expect(screen.queryByText('partial-date')).not.toBeInTheDocument()
})

it.each([['IN', '转入'], ['OUT', '转出'], ['OBSERVATION', '观察'], ['UNRECOGNIZED_DIRECTION', '方向待核对']])('日汇总方向%s显示中文，不修改真实塘名', async (direction, expected) => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, units: [{ unit_id: 'pond', name: 'IN' }] })
    if (path.endsWith('/units/pond/daily-totals')) return data({ items: [{ business_date: '2026-11-08', direction, event_type: 'TRANSFER', event_count: 2, count: null, known_count: '200', count_is_complete: false, weight_kg: '5', feed_kg: null }], has_more: false })
    return original(path, init)
  }))
  await selectCompany()
  fireEvent.click(screen.getByRole('button', { name: '批次与作业' }))
  expect(screen.getByText('IN', { exact: true })).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '日汇总' }))
  const dialog = await screen.findByRole('dialog')
  const table = within(await within(dialog).findByRole('table', { name: '按日作业汇总' }))
  expect(await table.findByText(expected, { exact: true })).toBeVisible()
  expect(table.queryByText(direction, { exact: true })).not.toBeInTheDocument()
})

it('初次公司目录读取失败后，刷新工作台可重试并进入公司', async () => {
  const original = globalThis.fetch
  let attempts = 0
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.split('?')[0].endsWith('/me/companies') && ++attempts === 1) return data({ reason_code: 'SERVICE_UNAVAILABLE', message: '公司目录暂不可用' }, 503)
    return original(path, init)
  }))
  render(<FarmWorkspace />)
  await screen.findByRole('alert')
  expect(screen.queryByText(/当前没有可选公司/)).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '刷新工作台' }))
  await screen.findByRole('option', { name: '测试公司' })
  expect(attempts).toBe(2)
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } })
  await screen.findByRole('navigation', { name: '生产管理分区' })
})

it('公司目录读完后续页才显示全部公司并去重，第二页公司可正常选择', async () => {
  const original = globalThis.fetch, pages: URL[] = []
  const other = '995c6e76-73fa-46e4-a143-53759566b21a'
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    const url = new URL(path, window.location.origin)
    if (url.pathname.endsWith('/me/companies')) {
      pages.push(url)
      return data(url.searchParams.has('cursor') ? { items: [{ organization_id: company, name: '测试公司' }, { organization_id: other, name: '第二页演练公司' }], has_more: false, next_cursor: null } : { items: [{ organization_id: company, name: '测试公司' }], has_more: true, next_cursor: 'next+company/=' })
    }
    if (path.includes(other) && path.endsWith('/bootstrap')) return data({ ...bootstrap, organization: { organization_id: other, name: '第二页演练公司' } })
    return original(path, init)
  }))
  render(<FarmWorkspace />)
  await screen.findByRole('option', { name: '第二页演练公司' })
  expect(pages).toHaveLength(2)
  expect(pages.map(url => url.searchParams.get('limit'))).toEqual(['200', '200'])
  expect(pages[1].searchParams.get('cursor')).toBe('next+company/=')
  expect(screen.getAllByRole('option', { name: '测试公司' })).toHaveLength(1)
  fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: other } })
  await screen.findByRole('navigation', { name: '生产管理分区' })
  expect(calls.some(call => call.path.endsWith('/auth/company-context') && (call.body as { organization_id: string }).organization_id === other)).toBe(true)
})

it.each(['缺失游标', '重复游标', '后续页失败', '列表格式错误'])('公司目录%s时明确失败且不把首段公司当完整清单', async mode => {
  const original = globalThis.fetch
  let pages = 0
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.split('?')[0].endsWith('/me/companies')) {
      pages++
      if (mode === '列表格式错误') return data({ items: null, has_more: false, next_cursor: null })
      if (mode === '后续页失败' && pages === 2) return data({ reason_code: 'SERVICE_UNAVAILABLE', message: '公司目录后续页暂不可用' }, 503)
      return data({ items: [{ organization_id: company, name: '首段公司不应显示' }], has_more: true, next_cursor: mode === '缺失游标' ? null : 'same-cursor' })
    }
    return original(path, init)
  }))
  render(<FarmWorkspace />)
  expect(await screen.findByRole('alert')).toHaveTextContent(/公司目录/)
  expect(screen.getByLabelText('当前公司')).toBeDisabled()
  expect(screen.queryByRole('option', { name: '首段公司不应显示' })).not.toBeInTheDocument()
  expect(pages).toBe(['缺失游标', '列表格式错误'].includes(mode) ? 1 : 2)
})

it('公司目录在身份重登录重挂载后丢弃旧分页，不覆盖新身份或继续请求旧页', async () => {
  const original = globalThis.fetch, pageRequests: URL[] = []
  let identity = 'old', releaseOld: ((response: Response) => void) | undefined
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    const url = new URL(path, window.location.origin)
    if (url.pathname.endsWith('/me/companies')) {
      pageRequests.push(url)
      if (identity === 'new') return data({ items: [{ organization_id: company, name: '新身份公司' }], has_more: false, next_cursor: null })
      if (url.searchParams.get('cursor') === 'old-page-2') return new Promise<Response>(resolve => { releaseOld = resolve })
      return data({ items: [{ organization_id: company, name: '旧身份公司' }], has_more: true, next_cursor: 'old-page-2' })
    }
    return original(path, init)
  }))
  const old = render(<FarmWorkspace />)
  await waitFor(() => expect(releaseOld).toBeDefined())
  expect(screen.queryByRole('option', { name: '旧身份公司' })).not.toBeInTheDocument()
  old.unmount(); identity = 'new'
  render(<FarmWorkspace />)
  await screen.findByRole('option', { name: '新身份公司' })
  await act(async () => { releaseOld!(data({ items: [{ organization_id: 'old-only', name: '迟到旧公司' }], has_more: true, next_cursor: 'old-page-3' })) })
  expect(screen.getByRole('option', { name: '新身份公司' })).toBeVisible()
  expect(screen.queryByRole('option', { name: '迟到旧公司' })).not.toBeInTheDocument()
  expect(pageRequests.some(url => url.searchParams.get('cursor') === 'old-page-3')).toBe(false)
})

it('无结构或库存读取权的投喂详情采用已授权行塘名，按feeds逐行显示原精度公斤，不显示鱼数量或合计', async () => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: ['production.read', 'production.feed', 'records.review'], is_reviewer: true }, units: [], warehouses: [], feed_lots: [] })
    if (path.endsWith('/production/events')) return data({ items: [{ record_id: 'feed', event_type: 'FEED', unit_id: 'pond-a', unit_name: '塘A-同组' }], has_more: false })
    if (path.endsWith('/records/feed')) return data({ record: { record_id: 'feed', record_kind: 'FEED', original_author_name: '仅投喂员工' }, current_revision: { operation: 'CREATE' }, revision: 1, review_status: 'PENDING', allowed_actions: ['REVIEW'], payload: { event_type: 'FEED', count: null, weight_kg: null, measurement_basis: 'REPORTED', note: '投喂离线补传验收', feeds: [{ lot_id: 'hidden-feed-a', quantity_kg: '2.000' }, { lot_id: 'hidden-feed-b', quantity_kg: '3.125' }] }, production_lines: [{ unit_id: 'pond-a', unit_name: '塘A-同组', count_value: null, direction: 'OBSERVATION' }], inventory_lines: [] })
    return original(path, init)
  }))
  await selectCompany(); expect(await within(screen.getByRole('region', { name: '最近作业' })).findByText('塘A-同组')).toBeVisible(); expect(screen.getByRole('region', { name: '最近作业' })).not.toHaveTextContent('pond-a'); fireEvent.click(await screen.findByRole('button', { name: '查看详情' })); const major = await screen.findByRole('region', { name: '作业主要信息' }), rows = within(major).getAllByRole('listitem')
  expect(major).toHaveTextContent('塘A-同组'); expect(major).toHaveTextContent('投喂离线补传验收'); expect(rows).toHaveLength(2); expect(rows[0]).toHaveTextContent('实际投喂（公斤）2.000'); expect(rows[1]).toHaveTextContent('实际投喂（公斤）3.125')
  expect(major).not.toHaveTextContent('未报数量'); expect(major).not.toHaveTextContent('5.125'); expect(major).not.toHaveTextContent('名称未提供'); expect(major).not.toHaveTextContent('hidden-feed'); expect(within(major).queryByText('方向', { exact: true })).not.toBeInTheDocument()
  expect(calls.some(call => /\/(units|warehouses|feed-lots)(\?|$)/.test(call.path))).toBe(false); expect(screen.getByRole('region', { name: '事后复核' })).toBeVisible()
})

it.each([null, '0'])('投喂明细公斤=%s时分别显示未报或真实零，不从鱼数量补值', async quantity => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/production/events')) return data({ items: [{ record_id: 'feed-quantity', event_type: 'FEED' }], has_more: false })
    if (path.endsWith('/records/feed-quantity')) return data({ record: { record_id: 'feed-quantity', record_kind: 'FEED' }, current_revision: { operation: 'CREATE' }, revision: 1, allowed_actions: [], payload: { event_type: 'FEED', count: '99', feeds: [{ quantity_kg: quantity }] }, production_lines: [], inventory_lines: [] })
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(await screen.findByRole('button', { name: '查看详情' })); const major = await screen.findByRole('region', { name: '作业主要信息' }), row = within(major).getByRole('listitem')
  expect(row).toHaveTextContent(quantity === null ? '实际投喂（公斤）未报公斤' : '实际投喂（公斤）0'); expect(major).not.toHaveTextContent('99'); if (quantity === null) expect(row).not.toHaveTextContent('公斤）0')
})

it('没有feeds的投喂版本明确缺少明细，不假定为零或用生产行观察数量代替', async () => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/production/events')) return data({ items: [{ record_id: 'feed-missing', event_type: 'FEED' }], has_more: false })
    if (path.endsWith('/records/feed-missing')) return data({ record: { record_id: 'feed-missing', record_kind: 'FEED' }, current_revision: { operation: 'VOID' }, revision: 2, allowed_actions: [], payload: null, production_lines: [{ unit_id: 'pond-a', unit_name: '塘A', direction: 'OBSERVATION', count_value: null }], inventory_lines: [] })
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(await screen.findByRole('button', { name: '查看详情' })); const major = await screen.findByRole('region', { name: '作业主要信息' })
  expect(major).toHaveTextContent('本版本未提供投喂明细'); expect(major).toHaveTextContent('已撤销'); expect(major).not.toHaveTextContent('未报数量'); expect(within(major).queryAllByRole('listitem')).toHaveLength(0)
})

it.each([null, '分给A塘的现场说明'])('分料payload保持null，按授权allocation投影显示塘组饲料公斤与已保存说明=%s，不增加更正入口', async note => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: ['inventory.read', 'allocations.create', 'records.review', 'records.correct'], is_reviewer: true }, units: [], groups: [], feed_lots: [], warehouses: [] })
    if (path.split('?')[0].endsWith('/material-allocations')) return data({ items: [{ allocation_id: 'allocation-record', to_unit_id: 'pond-a', lot_id: 'feed-lot', quantity_kg: '15.125' }], has_more: false, next_cursor: null })
    if (path.endsWith('/records/allocation-record')) return data({ record: { record_id: 'allocation-record', record_kind: 'ALLOCATION', original_author_name: '仅分料员工' }, current_revision: { operation: 'CREATE', occurred_at: '2026-10-25T03:20:11.123456+00:00', submitted_by_name: '仅分料员工' }, revision: 1, review_status: 'PENDING', allowed_actions: ['CORRECT', 'REVIEW'], payload: null, production_lines: [], inventory_lines: [], allocation: { allocation_id: 'allocation-record', revision_id: 'allocation-revision', source_issue_line_id: 'original-issue-id', source_binding_revision_id: 'original-issue-revision', from_group_id: 'group-a', from_group_name: '原领料一组', unit_id: 'pond-a', unit_name: '合成塘-A', station_id: 'base-a', lot_id: 'feed-lot', lot_number: '十月批号', feed_name: '育成料', brand: '品牌甲', quantity_kg: '15.125', note } })
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '饲料与仓库' })); fireEvent.click(within(screen.getByRole('navigation', { name: '仓库资料分类' })).getByRole('button', { name: '组分料' })); fireEvent.click(await within(screen.getByRole('region', { name: '组分料记录' })).findByRole('button', { name: '查看详情' }))
  const major = await screen.findByRole('region', { name: '作业主要信息' })
  expect(major).toHaveTextContent('分给各塘'); expect(major).toHaveTextContent('合成塘-A'); expect(major).toHaveTextContent('原领料一组'); expect(major).toHaveTextContent('品牌甲 / 育成料'); expect(major).toHaveTextContent('十月批号'); expect(major).toHaveTextContent('实际分料（公斤）15.125'); expect(major).toHaveTextContent(note === null ? '暂无已保存说明' : note); expect(major).toHaveTextContent('内容版本1'); expect(major).toHaveTextContent('待复核'); expect(major).toHaveTextContent('发生时间')
  expect(major).not.toHaveTextContent('未报数量'); expect(major).not.toHaveTextContent('未填写'); expect(major).not.toHaveTextContent('original-issue-id'); expect(screen.queryByRole('button', { name: '更正作业内容' })).not.toBeInTheDocument(); expect(screen.getByRole('region', { name: '事后复核' })).toBeVisible()
  const audit = screen.getByText('完整审计信息与版本历史').closest('details')!; expect(audit).not.toHaveAttribute('open'); fireEvent.click(screen.getByText('完整审计信息与版本历史')); expect(audit).toHaveTextContent('original-issue-id'); expect(audit).toHaveTextContent('2026-10-25T03:20:11.123456+00:00'); expect(calls.some(call => /\/(units|groups|feed-lots)(\?|$)/.test(call.path))).toBe(false)
})


it.each([
  { inventory: true, kind: 'WAREHOUSE_TRANSFER', payload: { document_type: 'TRANSFER' }, label: '调拨', other: '分塘／转塘' },
  { inventory: false, kind: 'TRANSFER', payload: { event_type: 'TRANSFER' }, label: '分塘／转塘', other: '调拨' },
])('库存调拨与生产转塘使用各自语义 inventory=$inventory', async ({ inventory, kind, payload, label, other }) => {
  const original = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: ['inventory.read', 'production.read'] } })
    if (path.split('?')[0].endsWith(inventory ? '/inventory/documents' : '/production/events')) return data({ items: [{ record_id: 'transfer-label', ...payload }], has_more: false, next_cursor: null })
    if (path.endsWith('/records/transfer-label')) return data({ record: { record_id: 'transfer-label', record_kind: kind }, current_revision: { operation: 'CREATE' }, revision: 1, allowed_actions: [], payload, production_lines: [], inventory_lines: [] })
    return original(path, init)
  }))
  await selectCompany()
  if (inventory) {
    fireEvent.click(screen.getByRole('button', { name: '饲料与仓库' }))
    fireEvent.click(within(screen.getByRole('navigation', { name: '仓库资料分类' })).getByRole('button', { name: '仓库单据' }))
    const list = screen.getByRole('region', { name: '仓库单据' })
    expect(await within(list).findByText('调拨', { exact: true })).toBeVisible()
    expect(list).not.toHaveTextContent(other)
    fireEvent.click(await within(list).findByRole('button', { name: '查看详情' }))
  } else fireEvent.click(await screen.findByRole('button', { name: '查看详情' }))
  const major = await screen.findByRole('region', { name: '作业主要信息' })
  expect(major).toHaveTextContent(label); expect(major).not.toHaveTextContent(other)
  const audit = screen.getByText('完整审计信息与版本历史').closest('details')!
  fireEvent.click(screen.getByText('完整审计信息与版本历史'))
  expect(audit).toHaveTextContent(label); expect(audit).not.toHaveTextContent(other)
})


it('差异原因和未知任务状态用中文提示，原错误码与任务数据不改写', async () => {
  const original = globalThis.fetch
  const difference = { reason_code: 'UNIT_BALANCE_NEGATIVE', record_id: 'r', status: 'FUTURE_STATE', created_at: '2026-10-25T00:00:00Z' }, job = { job_id: 'job', name: 'PDF-TIMEOUT-01', state: 'FAILED', error_code: 'UNHANDLED_MODEL_RESULT' }
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => path.endsWith('/discrepancies') ? data({ items: [difference, { ...difference, reason_code: 'ALLOCATION_EXCEEDS_ISSUE', record_id: 'r4', status: 'ACTIVE' }, { ...difference, reason_code: 'constructor', record_id: 'r2', status: '__proto__' }, { ...difference, reason_code: '__proto__', record_id: 'r3', status: 'constructor' }], has_more: false }) : path.endsWith('/document-jobs') ? data({ items: [job], has_more: false }) : original(path, init)))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '复核与差异' }))
  expect(await screen.findByText('塘内账面数量不足')).toBeVisible(); expect(screen.getByText('分料与组退料合计超过原领料量')).toBeVisible(); expect(screen.getAllByText('状态待核对')).toHaveLength(3); expect(screen.getAllByText('原因待核对')).toHaveLength(2); expect(screen.queryByText('UNIT_BALANCE_NEGATIVE')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '资料与点数' })); expect(await screen.findByText('PDF-TIMEOUT-01')).toBeVisible(); expect(screen.getByText('原因待核对')).toBeVisible()
  expect(difference.reason_code).toBe('UNIT_BALANCE_NEGATIVE'); expect(job.error_code).toBe('UNHANDLED_MODEL_RESULT'); expect(calls.filter(call => call.body).every(call => String(call.path).endsWith('/auth/company-context'))).toBe(true)
})


it('PDF任务详情关联标签使用中文，原任务与文件编号及脱敏保持', async () => {
  const original = globalThis.fetch, detailPaths: string[] = []
  const job = { job_id: 'pdf-job-cn', organization_id: company, created_by: 'pdf-creator-cn', client_job_id: 'client-pdf-cn', result_asset_id: 'result-pdf-cn', name: '中文PDF任务', state: 'SUCCEEDED', created_at: '2026-10-28T13:00:00Z', error_code: null, client_command_id: 'hidden-command', access_token: 'hidden-token', result_hash: 'hidden-hash' }
  const unchanged = { ...job }
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/document-jobs')) return data({ items: [job], has_more: false })
    if (path.endsWith('/document-jobs/pdf-job-cn')) { detailPaths.push(path); return data(job) }
    return original(path, init)
  }))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '资料与点数' }))
  const tasks = await screen.findByRole('region', { name: 'PDF整理任务' })
  fireEvent.click(await within(tasks).findByRole('button', { name: '查看详情' }))
  const detail = await screen.findByRole('dialog', { name: 'PDF任务进度与结果' }), fields = within(detail)
  const main = fields.getByRole('region', { name: '任务主要信息' }), audit = fields.getByText('任务编号与原始资料').closest('details')!
  expect(within(main).getByText('中文PDF任务')).toBeVisible(); expect(within(main).getByText('已完成')).toBeVisible(); expect(within(main).getByText(job.created_at)).toBeVisible()
  expect(fields.getByRole('button', { name: '获取整理结果' })).toBeVisible()
  expect(audit).not.toHaveAttribute('open')
  for (const id of [job.job_id, job.created_by, job.client_job_id, job.result_asset_id]) { expect(fields.getByText(id)).not.toBeVisible(); expect(main).not.toHaveTextContent(id) }
  expect(fields.getByText('测试公司')).not.toBeVisible(); expect(fields.queryByText('失败原因', { selector: 'dt' })).not.toBeInTheDocument()
  fireEvent.click(fields.getByText('任务编号与原始资料'))
  for (const label of ['任务编号', '公司', '本机任务编号', '结果文件编号']) expect(fields.getByText(label, { selector: 'dt' })).toBeVisible()
  for (const id of [job.job_id, job.client_job_id, job.result_asset_id]) expect(fields.getByText(id)).toBeVisible()
  expect(fields.getByText('测试公司')).toBeVisible()
  expect(fields.queryByText(/^(?:job|organization|client_job|result_asset)关联$/)).not.toBeInTheDocument()
  expect(detail).not.toHaveTextContent(/hidden-command|hidden-token|hidden-hash/)
  expect(job).toEqual(unchanged); expect(detailPaths).toEqual(['/api/iot/farm/v1/organizations/' + company + '/document-jobs/pdf-job-cn'])
})

it('PDF失败任务的非空错误仍在主要信息显示', async () => {
  const original = globalThis.fetch, job = { job_id: 'pdf-failed', name: '失败PDF任务', state: 'FAILED', error_code: 'UNHANDLED_MODEL_RESULT' }
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => path.endsWith('/document-jobs') ? data({ items: [job], has_more: false }) : path.endsWith('/document-jobs/pdf-failed') ? data(job) : original(path, init)))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '资料与点数' }))
  fireEvent.click(await within(await screen.findByRole('region', { name: 'PDF整理任务' })).findByRole('button', { name: '查看详情' }))
  const detail = await screen.findByRole('dialog', { name: 'PDF任务进度与结果' }), main = within(within(detail).getByRole('region', { name: '任务主要信息' }))
  expect(main.getByText('失败')).toBeVisible(); expect(main.getByText('失败原因', { selector: 'dt' })).toBeVisible(); expect(main.getByText('原因待核对')).toBeVisible()
  expect(within(detail).queryByRole('button', { name: '获取整理结果' })).not.toBeInTheDocument(); expect(job.error_code).toBe('UNHANDLED_MODEL_RESULT')
})

it('点数任务的结果和标注图操作不随技术编号一起折叠', async () => {
  const original = globalThis.fetch, job = { job_id: 'count-job', created_by: 'count-creator', name: '点数结果', state: 'SUCCEEDED', result: { count: 37 }, output_asset_id: 'count-image' }
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => path.endsWith('/counting-jobs') ? data({ items: [job], has_more: false }) : path.endsWith('/counting-jobs/count-job') ? data(job) : original(path, init)))
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '资料与点数' }))
  fireEvent.click(await within(await screen.findByRole('region', { name: '点数任务' })).findByRole('button', { name: '查看详情' }))
  const detail = await screen.findByRole('dialog', { name: '点数任务结果' }), main = within(within(detail).getByRole('region', { name: '任务主要信息' }))
  expect(main.getByText('结果', { selector: 'dt' })).toBeVisible(); expect(main.getByText('37')).toBeVisible()
  expect(within(detail).getByRole('button', { name: '查看点数标注图' })).toBeVisible(); expect(within(detail).getByText(job.job_id)).not.toBeVisible()
  expect(job.result).toEqual({ count: 37 })
})

it('照片原件Blob在关闭及权限变化时回收，不把旧副本留在详情', async () => {
  class MediaURL extends URL {}
  const revoke = vi.fn(); MediaURL.revokeObjectURL = revoke; vi.stubGlobal('URL', MediaURL)
  const original = globalThis.fetch
  const photo = { photo_id: 'photo', asset_id: 'asset-a', content_type: 'image/png', current_version: 1, assignment_version: 1, assignment_state: 'UNASSIGNED', category_code: 'OTHER', operation: 'POST', allowed_actions: [], note: '只读原图' }
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => path.endsWith('/photos') ? data({ items: [photo], has_more: false, next_cursor: null }) : path.endsWith('/photos/photo') ? data(photo) : original(path, init)))
  let count = 0
  const media = vi.spyOn(FarmClient.prototype, 'mediaUrl').mockImplementation(async () => 'blob:http://localhost/photo-' + (++count))
  try {
    await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '照片管理' })); fireEvent.click(await screen.findByRole('button', { name: '查看详情' }))
    fireEvent.click(await screen.findByRole('button', { name: '查看照片原件' }))
    const first = await screen.findByAltText('当前授权照片原件'); expect(first).toHaveAttribute('src', 'blob:http://localhost/photo-1')
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '关闭编辑' }))
    expect(revoke).toHaveBeenCalledWith('blob:http://localhost/photo-1')
    fireEvent.click(screen.getByRole('button', { name: '查看详情' })); fireEvent.click(await screen.findByRole('button', { name: '查看照片原件' })); await screen.findByAltText('当前授权照片原件')
    act(() => window.dispatchEvent(new Event('huahai-permissions-changed')))
    expect(screen.queryByAltText('当前授权照片原件')).not.toBeInTheDocument(); expect(revoke).toHaveBeenCalledWith('blob:http://localhost/photo-2')
  } finally { cleanup(); media.mockRestore() }
})
it('照片详情关闭后迟到副本回收，不恢复已关闭的详情', async () => {
  class MediaURL extends URL {}
  const revoke = vi.fn(); MediaURL.revokeObjectURL = revoke; vi.stubGlobal('URL', MediaURL)
  const original = globalThis.fetch
  const photo = { photo_id: 'photo', asset_id: 'asset-a', content_type: 'image/png', current_version: 1, assignment_version: 1, assignment_state: 'UNASSIGNED', operation: 'POST', allowed_actions: [] }
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => path.endsWith('/photos') ? data({ items: [photo], has_more: false, next_cursor: null }) : path.endsWith('/photos/photo') ? data(photo) : original(path, init)))
  let finish!: (url: string) => void
  const media = vi.spyOn(FarmClient.prototype, 'mediaUrl').mockImplementation(() => new Promise(resolve => { finish = resolve }))
  try {
    await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '照片管理' })); fireEvent.click(await screen.findByRole('button', { name: '查看详情' })); fireEvent.click(await screen.findByRole('button', { name: '查看照片原件' }))
    await waitFor(() => expect(finish).toBeTypeOf('function')); fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '关闭编辑' }))
    await act(async () => finish('blob:http://localhost/late-photo'))
    expect(revoke).toHaveBeenCalledWith('blob:http://localhost/late-photo'); expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  } finally { cleanup(); media.mockRestore() }
})

function photoNoteFixture(note: string | null = '原错误备注', failFirst = false) {
  const original = globalThis.fetch, commands: Record<string, unknown>[] = []
  const photo = { photo_id: 'photo', current_version: 4, assignment_version: 6, allowed_actions: ['CORRECT'], category_code: 'OTHER', note, unit_id: 'original-pond', cycle_id: 'opaque-cycle', capture_at: '2026-10-15T08:30:27.123456Z', time_source: 'EXIF' }
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return data({ ...bootstrap, member: { ...bootstrap.member, permissions: ['photos.read', 'photos.correct'] } })
    if (path.includes('/sync/receipts/')) return data({ reason_code: 'RESOURCE_NOT_FOUND', message: '原照片更正尚无回执' }, 404)
    if (path.endsWith('/photos/photo')) return data(photo)
    if (path.endsWith('/photos/photo/corrections')) {
      commands.push(JSON.parse(String(init.body)))
      if (failFirst && commands.length === 1) return data({ reason_code: 'NETWORK_UNAVAILABLE', message: '原回执待核对' }, 503)
      return data({ photo_id: 'photo', record_id: 'photo-record', revision: 5, revision_id: 'photo-revision-5' })
    }
    return original(path, init)
  }))
  return { photo, commands }
}

it('照片备注清空：预填原值，主动删除发送空串，其他未改字段不被清空', async () => {
  const h = photoNoteFixture(), form = await photoAssignmentForm(false)
  expect(form.getByLabelText('备注')).toHaveValue('原错误备注')
  fireEvent.change(form.getByLabelText('备注'), { target: { value: '' } })
  fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '删除原错误备注' } })
  fireEvent.click(form.getByRole('button', { name: '更正照片内容与归属' }))
  await waitFor(() => expect(h.commands).toHaveLength(1))
  expect(h.commands[0]).toMatchObject({ note: '', expected_version: 4, reason: '删除原错误备注' })
  for (const key of ['category_code', 'capture_at', 'time_source', 'unit_id', 'cycle_id']) expect(h.commands[0]).not.toHaveProperty(key)
  expect(h.photo.note).toBe('原错误备注')
})

it.each(['原错误备注', '', null])('照片备注未编辑保持原%s：仅原因/时间更正不重写note', async note => {
  const h = photoNoteFixture(note), form = await photoAssignmentForm(false)
  expect(form.getByLabelText('备注')).toHaveValue(note ?? '')
  fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '只核对真实拍摄时间' } })
  fireEvent.change(form.getByLabelText('拍摄时间（本机时区）'), { target: { value: '2026-10-16T09:45' } })
  fireEvent.click(form.getByRole('button', { name: '更正照片内容与归属' }))
  await waitFor(() => expect(h.commands).toHaveLength(1))
  expect(h.commands[0]).not.toHaveProperty('note')
  for (const key of ['category_code', 'unit_id', 'cycle_id']) expect(h.commands[0]).not.toHaveProperty(key)
  expect(h.commands[0]).toMatchObject({ capture_at: new Date('2026-10-16T09:45').toISOString(), time_source: 'USER_REPORTED' })
})

it('照片备注清空未知结果按原空串和UUID继续，不能恢复旧值或新造命令', async () => {
  const h = photoNoteFixture('原错误备注', true), form = await photoAssignmentForm(false)
  fireEvent.change(form.getByLabelText('备注'), { target: { value: '' } })
  fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '清空已核实错误备注' } })
  fireEvent.click(form.getByRole('button', { name: '更正照片内容与归属' }))
  const retry = await form.findByRole('button', { name: '用原操作重试' })
  expect(form.getByLabelText('备注')).toBeDisabled()
  fireEvent.click(retry)
  await waitFor(() => expect(h.commands).toHaveLength(2))
  expect(h.commands[0]).toHaveProperty('note', ''); expect(h.commands[1]).toEqual(h.commands[0])
})


it('明确清空公司只移除本地资料，不以空UUID申请上下文，之后仍能重选', async () => {
  await selectCompany()
  expect(calls.filter(call => call.path.endsWith('/auth/company-context'))).toHaveLength(1)
  fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: '' } })
  expect(await screen.findByText('请先选择公司。')).toBeVisible()
  expect(screen.queryByRole('navigation', { name: '生产管理分区' })).not.toBeInTheDocument()
  expect(calls.filter(call => call.path.endsWith('/auth/company-context'))).toHaveLength(1)
  fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } })
  await screen.findByRole('navigation', { name: '生产管理分区' })
  expect(calls.filter(call => call.path.endsWith('/auth/company-context')).map(call => call.body)).toEqual([{ organization_id: company }, { organization_id: company }])
})

it('全量库存权限领料仅可选已知基地仓，不能选择公司仓或类型未知仓库',async()=>{
 const original=globalThis.fetch
 vi.stubGlobal('fetch',vi.fn(async(path:string,init:RequestInit={})=>{
  if(path.includes('/organizations/')&&path.endsWith('/bootstrap'))return data({...bootstrap,member:{...bootstrap.member,permissions:['inventory.read','inventory.issue']},warehouses:[{warehouse_id:'company-wh',name:'公司总仓',warehouse_type:'COMPANY'},{warehouse_id:'base-wh',name:'塘口基地仓',warehouse_type:'BASE',station_id:'base'},{warehouse_id:'unknown-wh',name:'类型待核仓库'}],feed_lots:[{lot_id:'lot',lot_number:'已授权批号'}]})
  return original(path,init)
 }))
 render(<FarmWorkspace/>);await screen.findByRole('option',{name:'测试公司'});fireEvent.change(screen.getByLabelText('当前公司'),{target:{value:company}})
 fireEvent.click(await screen.findByRole('button',{name:'饲料与仓库'}));fireEvent.click(await screen.findByRole('button',{name:'记录仓库单据'}))
 const warehouse=screen.getByLabelText('发出仓库')
 expect(within(warehouse).getByRole('option',{name:'塘口基地仓'})).toHaveValue('base-wh')
 expect(within(warehouse).queryByRole('option',{name:'公司总仓'})).not.toBeInTheDocument();expect(within(warehouse).queryByRole('option',{name:'类型待核仓库'})).not.toBeInTheDocument()
 fireEvent.change(warehouse,{target:{value:'base-wh'}});expect(warehouse).toHaveValue('base-wh')
 expect(within(screen.getByLabelText('批号')).getByRole('option',{name:'已授权批号'})).toHaveValue('lot')
 expect(calls.some(call=>call.path.includes('/inventory/documents')&&call.body)).toBe(false)
})

function templateSelection() { if (!screen.queryByLabelText('公司字段模板（选填）')) fireEvent.change(screen.getByLabelText('作业类型'), {target:{value:'STOCK'}}); return screen.getByLabelText('公司字段模板（选填）') }

it('结构深链未知公司不扩大名单或换取公司上下文',async()=>{
 window.history.replaceState(null,'','/?workspace=farm&company_id=foreign&station_id=foreign-base&farm-section=structure');const view=render(<FarmWorkspace/>);await screen.findByRole('option',{name:'测试公司'});expect(screen.getByLabelText('当前公司')).toHaveValue('');expect(calls.some(call=>call.path.endsWith('/auth/company-context'))).toBe(false);expect(calls.some(call=>call.path.includes('/organizations/foreign/'))).toBe(false);view.unmount();window.history.replaceState(null,'','/')
})
