import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import FarmWorkspace from './FarmWorkspace'

const company = 'material-company'
const direct = { line_id: 'issue-direct', revision_id: 'issue-v1', recipient_unit_id: 'pond-a', recipient_group_id: null, lot_id: 'lot', quantity_kg: '100', from_warehouse_id: 'warehouse' }
const group = { line_id: 'issue-group', revision_id: 'group-v1', recipient_unit_id: null, recipient_group_id: 'group-a', lot_id: 'lot', quantity_kg: '200', from_warehouse_id: 'warehouse' }
const allocation = { allocation_id: 'allocation-a', revision_id: 'allocation-v3', source_issue_line_id: 'issue-group', source_binding_revision_id: 'group-v1', from_group_id: 'group-a', to_unit_id: 'pond-a', lot_id: 'lot', quantity_kg: '50' }
const bootstrap = {
  organization: { organization_id: company, name: '操作验收公司' }, member: { user_id: 'worker', role_code: 'FARMER', scope_mode: 'SCOPED', permissions: ['inventory.read', 'inventory.purchase', 'inventory.issue', 'inventory.return', 'inventory.transfer', 'allocations.create', 'production.feed', 'records.correct', 'production.read'] },
  stations: [{ station_id: 'base-a', name: '海湾基地' }, { station_id: 'base-b', name: '河口基地' }], groups: [{ group_id: 'group-a', station_id: 'base-a', name: '一组' }, { group_id: 'group-b', station_id: 'base-b', name: '一组' }],
  units: [{ unit_id: 'pond-a', station_id: 'base-a', group_id: 'group-a', name: '1号塘' }, { unit_id: 'pond-b', station_id: 'base-a', group_id: 'group-a', name: '2号塘' }, { unit_id: 'pond-c', station_id: 'base-b', group_id: 'group-b', name: '1号塘' }],
  warehouses: [{ warehouse_id: 'warehouse', name: '海湾基地仓' }], feed_lots: [{ lot_id: 'lot', lot_number: '六月饲料' }], feed_products: [], species: [], templates: [], business_timezones: {}, capabilities: {},
}
const response = (value: unknown, status = 200) => new Response(JSON.stringify(status < 400 ? { data: value } : { error: value }), { status, headers: { 'Content-Type': 'application/json' } })
const page = (items: unknown[], next: string | null = null) => response({ items, has_more: Boolean(next), next_cursor: next })
let posts: Array<{ path: string; body: Record<string, unknown> }>, paths: string[]
let handle: (path: string, init: RequestInit) => Response | Promise<Response> | undefined
beforeEach(() => {
  sessionStorage.clear()
  posts = []; paths = []; handle = () => undefined
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    paths.push(path)
    const custom = handle(path, init); if (custom) return custom
    if (path.includes('/sync/receipts/')) return response({ reason_code: 'RESOURCE_NOT_FOUND', message: '尚无回执' }, 404)
    if (path.endsWith('/auth/session/bootstrap')) return response({ csrf_token: 'test-only' })
    if (path.split('?')[0].endsWith('/me/companies')) return page([{ organization_id: company, name: '操作验收公司' }])
    if (path.endsWith('/auth/company-context')) return response({ access_token: 'test-only' })
    if (path.endsWith('/bootstrap')) return response(bootstrap)
    if (path.split('?')[0].endsWith('/production/feed-unit-options')) return page(bootstrap.units.map(unit => ({ ...unit, unit_type: 'POND', status: 'ACTIVE', station_name: unit.station_id === 'base-a' ? '海湾基地' : '河口基地', group_name: '一组' })))
    if (path.split('?')[0].endsWith('/production/feed-sources')) { const unit = new URL(path, 'http://127.0.0.1').searchParams.get('unit_id'); return feedPage(unit === 'pond-a' ? [direct, allocation] : [], unit || '') }
    if (path.includes('/inventory/operation-options?')) {
      const query = new URL(path, 'http://127.0.0.1').searchParams, operation = query.get('operation'), kind = query.get('kind')
      return response({ operation, kind, items: kind === 'units' ? operationUnits : [operationSources[1]], has_more: false, next_cursor: null })
    }
    if (path.split('?')[0].endsWith('/material-issues')) return page([direct, group])
    if (path.split('?')[0].endsWith('/material-allocations')) return init.method === 'POST' ? save(path, init) : page([allocation])
    if (init.method === 'POST' && /\/(production\/events|inventory\/documents)$/.test(path)) return save(path, init)
    return page([])
  }))
})
afterEach(() => vi.unstubAllGlobals())
function feedPage(rows: Array<Record<string, unknown>>, unitId = 'pond-a', next: string | null = null) { return response({ unit_id: unitId, items: rows.map(row => ({ issue_line_id: row.source_issue_line_id ?? row.line_id, source_binding_revision_id: row.source_binding_revision_id ?? row.revision_id, allocation_id: row.allocation_id ?? null, allocation_revision_id: row.allocation_id ? row.revision_id : null, lot_id: row.lot_id, feed_name: '配合饲料', brand: '品牌甲', lot_number: '六月饲料', source_quantity_kg: row.quantity_kg, occurred_at: '2026-10-23T10:00:00Z' })), has_more: Boolean(next), next_cursor: next }) }
function save(path: string, init: RequestInit) { const body = JSON.parse(String(init.body)); posts.push({ path, body }); const record = path.match(/\/records\/([^/]+)\/corrections$/); return response(record ? { record_id: record[1], revision: body.expected_version + 1, revision_id: 'saved-revision', effect_status: 'POSTED', review_status: 'PENDING' } : path.endsWith('/material-allocations') ? { records: body.allocations.map((_: unknown, index: number) => ({ record_id: index ? 'saved-' + index : 'saved', revision_id: 'saved-v1-' + index, revision: 1, effect_status: 'POSTED', review_status: 'PENDING' })) } : { record_id: 'saved', revision: 1, effect_status: 'POSTED', review_status: 'PENDING' }) }
async function open(tab: string, action: string) {
  render(<FarmWorkspace />)
  await screen.findByRole('option', { name: '操作验收公司' }); fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } })
  await screen.findByRole('navigation', { name: '生产管理分区' }); fireEvent.click(screen.getByRole('button', { name: tab })); fireEvent.click(screen.getByRole('button', { name: action }))
  return within(screen.getByRole('dialog', { name: action }))
}
async function feed() { const form = await open('批次与作业', '记录实际投喂'); await form.findByRole('option', { name: '海湾基地 / 一组 / 1号塘' }); fireEvent.change(form.getByLabelText('生产单元'), { target: { value: 'pond-a' } }); await waitFor(() => expect(form.getByLabelText('领料来源')).toBeEnabled()); return form }

it('未来实际投喂不发请求，保留输入并可改为真实时间再保存', async () => {
  const form = await feed()
  fireEvent.change(form.getByLabelText('领料来源'), { target: { value: 'issue:issue-direct' } })
  fireEvent.change(form.getByLabelText('实际投喂（公斤）'), { target: { value: '5' } })
  fireEvent.change(form.getByLabelText('发生时间'), { target: { value: '2099-10-25T12:30' } })
  fireEvent.click(form.getByRole('button', { name: '记录实际投喂' }))
  await form.findByText('实际发生时间不能晚于当前时间，请核对后再提交')
  expect(posts).toHaveLength(0)
  expect(form.getByLabelText('实际投喂（公斤）')).toHaveValue('5')
  expect(form.getByLabelText('发生时间')).toHaveValue('2099-10-25T12:30')
  fireEvent.change(form.getByLabelText('发生时间'), { target: { value: '2020-10-25T12:30' } })
  fireEvent.click(form.getByRole('button', { name: '记录实际投喂' }))
  await waitFor(() => expect(posts).toHaveLength(1))
})

it('按基地与管理组区分同名塘；选择分料后自动携带绑定版本，只填写实际投喂量', async () => {
  const form = await feed()
  expect(form.getByRole('option', { name: '海湾基地 / 一组 / 1号塘' })).toBeVisible(); expect(form.getByRole('option', { name: '河口基地 / 一组 / 1号塘' })).toBeVisible()
  expect(form.queryByLabelText('原领料行编号')).not.toBeInTheDocument(); expect(form.queryByLabelText('组分料版本编号')).not.toBeInTheDocument(); expect(form.queryByLabelText('饲料批号')).not.toBeInTheDocument()
  fireEvent.change(form.getByLabelText('领料来源'), { target: { value: 'allocation:allocation-a' } }); fireEvent.change(form.getByLabelText('实际投喂（公斤）'), { target: { value: '12.125' } })
  fireEvent.click(form.getByRole('button', { name: '记录实际投喂' })); await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0].body).toMatchObject({ event_type: 'FEED', unit_id: 'pond-a', feeds: [{ issue_line_id: 'issue-group', source_binding_revision_id: 'group-v1', allocation_id: 'allocation-a', allocation_revision_id: 'allocation-v3', lot_id: 'lot', quantity_kg: '12.125' }] })
  expect(JSON.stringify(posts[0].body)).not.toContain('_material_source')
})

it('切换塘口清掉上一个塘的来源，不能继续提交旧绑定', async () => {
  const form = await feed(); fireEvent.change(form.getByLabelText('领料来源'), { target: { value: 'issue:issue-direct' } })
  fireEvent.change(form.getByLabelText('生产单元'), { target: { value: 'pond-c' } }); expect(form.getByLabelText('领料来源')).toHaveValue('')
  expect(within(form.getByLabelText('领料来源')).queryByRole('option', { name: /领料 100/ })).not.toBeInTheDocument()
  fireEvent.submit(form.getByRole('button', { name: '记录实际投喂' }).closest('form')!); await screen.findByText('请选择本次使用的领料或分料来源。'); expect(posts).toHaveLength(0)
})

it('完整读取来源所有分页后才开放选择，后页来源不漏掉', async () => {
  let release: ((value: Response) => void) | undefined
  handle = path => path.includes('/production/feed-sources?') ? path.includes('cursor=next') ? new Promise(resolve => { release = resolve }) : feedPage([], 'pond-a', 'next') : undefined
  const form = await open('批次与作业', '记录实际投喂'); await form.findByRole('option', { name: '海湾基地 / 一组 / 1号塘' }); fireEvent.change(form.getByLabelText('生产单元'), { target: { value: 'pond-a' } }); await waitFor(() => expect(release).toBeDefined())
  expect(form.getByLabelText('领料来源')).toBeDisabled(); await act(async () => { release!(feedPage([direct])) })
  await waitFor(() => expect(form.getByLabelText('领料来源')).toBeEnabled()); expect(form.getByRole('option', { name: /领料 100/ })).toBeVisible()
})

it('来源分页失败不使用首段列表，不要求复制编号作为绕行', async () => {
  handle = path => path.includes('/production/feed-sources?') ? path.includes('cursor=again') ? feedPage([], 'pond-a', 'again') : feedPage([direct], 'pond-a', 'again') : undefined
  const form = await open('批次与作业', '记录实际投喂'); await form.findByRole('option', { name: '海湾基地 / 一组 / 1号塘' }); fireEvent.change(form.getByLabelText('生产单元'), { target: { value: 'pond-a' } }); await screen.findByText('领料来源分页未完成，请重试。'); expect(form.getByLabelText('领料来源')).toBeDisabled(); expect(posts).toHaveLength(0)
})

it('退料自动带入原仓与来源；改成采购后不夹带旧退料或发出仓字段', async () => {
  const form = await open('饲料与仓库', '记录仓库单据'); fireEvent.change(form.getByLabelText('单据类型'), { target: { value: 'RETURN' } }); await waitFor(() => expect(form.getByLabelText('领料来源')).toBeEnabled())
  fireEvent.change(form.getByLabelText('领料来源'), { target: { value: 'allocation:allocation-a' } }); expect(form.getByLabelText('接收仓库')).toHaveValue('海湾基地仓'); expect(form.queryByLabelText('发出仓库')).not.toBeInTheDocument()
  fireEvent.change(form.getByLabelText('公斤'), { target: { value: '4' } }); fireEvent.click(form.getByRole('button', { name: '记录仓库单据' })); await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0].body).toMatchObject({ document_type: 'RETURN', lines: [{ lot_id: 'lot', quantity_kg: '4', to_warehouse_id: 'warehouse', return_issue_line_id: 'issue-group', return_issue_revision_id: 'group-v1', return_allocation_id: 'allocation-a', return_allocation_revision_id: 'allocation-v3' }] })
})

it('仓库单据只显示当前类型的方向字段，类型切换清掉不再适用的数据', async () => {
  const form = await open('饲料与仓库', '记录仓库单据'); fireEvent.change(form.getByLabelText('单据类型'), { target: { value: 'ISSUE' } }); fireEvent.change(form.getByLabelText('发出仓库'), { target: { value: 'warehouse' } }); fireEvent.change(form.getByLabelText('领用塘'), { target: { value: 'pond-a' } })
  fireEvent.change(form.getByLabelText('单据类型'), { target: { value: 'PURCHASE' } }); expect(form.queryByLabelText('发出仓库')).not.toBeInTheDocument(); expect(form.queryByLabelText('领用塘')).not.toBeInTheDocument()
  fireEvent.change(form.getByLabelText('批号'), { target: { value: 'lot' } }); fireEvent.change(form.getByLabelText('接收仓库'), { target: { value: 'warehouse' } }); fireEvent.change(form.getByLabelText('公斤'), { target: { value: '10' } }); fireEvent.click(form.getByRole('button', { name: '记录仓库单据' })); await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0].body.lines).toEqual([{ lot_id: 'lot', quantity_kg: '10', to_warehouse_id: 'warehouse' }])
})

it('组分料用塘与公斤多行填写，列出本基地授权塘并由服务器核验实际发生时的组，数量保留十进制', async () => {
  const form = await open('饲料与仓库', '记录组向各塘分料'); await waitFor(() => expect(form.getByLabelText('领料来源')).toBeEnabled())
  fireEvent.change(form.getByLabelText('领料来源'), { target: { value: 'issue:issue-group' } }); expect(form.queryByLabelText('实际分配（每行：单元编号,公斤）')).not.toBeInTheDocument()
  expect(within(form.getByLabelText('分料塘口1')).queryByRole('option', { name: /河口基地/ })).not.toBeInTheDocument()
  fireEvent.change(form.getByLabelText('分料塘口1'), { target: { value: 'pond-a' } }); fireEvent.change(form.getByLabelText('分料公斤1'), { target: { value: '20.125' } }); fireEvent.click(form.getByRole('button', { name: '增加分料塘口' })); fireEvent.change(form.getByLabelText('分料塘口2'), { target: { value: 'pond-b' } }); fireEvent.change(form.getByLabelText('分料公斤2'), { target: { value: '30' } }); fireEvent.click(form.getByRole('button', { name: '记录组向各塘分料' })); await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0].body).toMatchObject({ issue_line_id: 'issue-group', source_binding_revision_id: 'group-v1', allocations: [{ unit_id: 'pond-a', quantity_kg: '20.125' }, { unit_id: 'pond-b', quantity_kg: '30' }] })
})

it('网络结果未知时锁定来源与数量，用原body和命令重试', async () => {
  const sent: unknown[] = []
  handle = (path, init) => path.endsWith('/production/events') && init.method === 'POST' ? (sent.push(JSON.parse(String(init.body))), sent.length === 1 ? response({ reason_code: 'HTTP_503', message: '暂时不可用' }, 503) : save(path, init)) : undefined
  const form = await feed(); fireEvent.change(form.getByLabelText('领料来源'), { target: { value: 'issue:issue-direct' } }); fireEvent.change(form.getByLabelText('实际投喂（公斤）'), { target: { value: '8' } }); fireEvent.click(form.getByRole('button', { name: '记录实际投喂' })); await form.findByRole('button', { name: '用原操作重试' }); expect(form.getByLabelText('领料来源')).toBeDisabled(); expect(form.getByLabelText('实际投喂（公斤）')).toBeDisabled()
  expect(screen.getByLabelText('当前公司')).toBeDisabled(); expect(screen.getByRole('button', { name: '刷新工作台' })).toBeDisabled(); expect(screen.getByRole('button', { name: '饲料与仓库' })).toBeDisabled(); expect(form.getByRole('button', { name: /^关闭$/ })).toBeDisabled(); expect(form.getByRole('button', { name: '关闭编辑' })).toBeDisabled(); const unload = new Event('beforeunload', { cancelable: true }); window.dispatchEvent(unload); expect(unload.defaultPrevented).toBe(true); fireEvent.click(form.getByRole('button', { name: '用原操作重试' })); await waitFor(() => expect(posts).toHaveLength(1)); expect(sent[1]).toEqual(sent[0]); await waitFor(() => expect(screen.getByLabelText('当前公司')).toBeEnabled())
})

it('更正投喂保留原历史来源；切回原来源不覆盖刚修改的数量', async () => {
  const old = { event_type: 'FEED', occurred_at: '2026-10-23T10:00:00Z', cycle_id: 'cycle-a', feeds: [{ lot_id: 'lot', quantity_kg: '10', issue_line_id: 'issue-old', source_binding_revision_id: 'old-v1', allocation_id: null, allocation_revision_id: null }] }
  handle = (path, init) => {
    if (path.endsWith('/production/events') && init.method !== 'POST') return page([{ record_id: 'existing', event_type: 'FEED', occurred_at: old.occurred_at, unit_id: 'pond-a' }])
    if (path.endsWith('/records/existing')) return response({ record: { record_id: 'existing', record_kind: 'FEED' }, current_revision: { occurred_at: old.occurred_at }, payload: old, production_lines: [{ unit_id: 'pond-a', cycle_id: 'cycle-a' }], revision: 2, allowed_actions: ['CORRECT'] })
    if (path.endsWith('/records/existing/corrections')) return save(path, init)
    return undefined
  }
  render(<FarmWorkspace />); await screen.findByRole('option', { name: '操作验收公司' }); fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } }); await screen.findByRole('navigation', { name: '生产管理分区' }); fireEvent.click(screen.getByRole('button', { name: '批次与作业' })); fireEvent.click(await screen.findByRole('button', { name: '查看详情' })); fireEvent.click(await screen.findByRole('button', { name: '更正作业内容' }))
  const form = within(await screen.findByRole('dialog', { name: '提交完整记录更正' }))
  expect(form.getByLabelText('领料来源')).toHaveValue('original'); expect(form.queryByLabelText('第1行 领料行编号')).not.toBeInTheDocument()
  fireEvent.change(form.getByLabelText('第1行 公斤'), { target: { value: '15' } }); await waitFor(() => expect(form.getByRole('option', { name: /领料 100/ })).toBeVisible()); fireEvent.change(form.getByLabelText('领料来源'), { target: { value: 'issue:issue-direct' } }); fireEvent.change(form.getByLabelText('领料来源'), { target: { value: 'original' } }); expect(form.getByLabelText('第1行 公斤')).toHaveValue('15')
  fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '核对实际投喂量' } }); fireEvent.click(form.getByRole('button', { name: '提交完整记录更正' })); await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0].body).toMatchObject({ expected_version: 2, production: { feeds: [{ lot_id: 'lot', quantity_kg: '15', issue_line_id: 'issue-old', source_binding_revision_id: 'old-v1', allocation_id: null, allocation_revision_id: null }] } })
})

it('退料历史来源不能核实原仓时明确提示，保留人工核对入口', async () => {
  handle = path => path.split('?')[0].endsWith('/material-issues') ? page([direct, { ...group, revision_id: 'new-group-version' }]) : undefined
  const form = await open('饲料与仓库', '记录仓库单据'); fireEvent.change(form.getByLabelText('单据类型'), { target: { value: 'RETURN' } }); await waitFor(() => expect(form.getByLabelText('领料来源')).toBeEnabled()); fireEvent.change(form.getByLabelText('领料来源'), { target: { value: 'allocation:allocation-a' } }); expect(form.getByLabelText('接收仓库')).toHaveValue(''); expect(form.getByText('请核对原领料仓库后，选择退回仓库。')).toBeVisible()
})

it('成功状态却缺少保存回执时仍锁定原操作，不把可能已生效的记录当成未提交', async () => {
  const sent: unknown[] = []
  handle = (path, init) => path.endsWith('/production/events') && init.method === 'POST' ? (sent.push(JSON.parse(String(init.body))), sent.length === 1 ? response(null) : save(path, init)) : undefined
  const form = await feed(); fireEvent.change(form.getByLabelText('领料来源'), { target: { value: 'issue:issue-direct' } }); fireEvent.change(form.getByLabelText('实际投喂（公斤）'), { target: { value: '8' } }); fireEvent.click(form.getByRole('button', { name: '记录实际投喂' })); await form.findByText('保存回执尚未确认，请用原操作重试。'); expect(form.getByLabelText('领料来源')).toBeDisabled(); expect(screen.getByLabelText('当前公司')).toBeDisabled(); fireEvent.click(form.getByRole('button', { name: '用原操作重试' })); await waitFor(() => expect(posts).toHaveLength(1)); expect(sent[1]).toEqual(sent[0])
})

it('公司设置结果未知时不能从父工作台切页、切公司或刷新，成功后恢复操作', async () => {
  const parentPending = vi.fn(); let attempts = 0; const sent: unknown[] = []
  handle = (path, init) => {
    if (path.endsWith('/bootstrap') && path.includes('/organizations/')) return response({ ...bootstrap, member: { ...bootstrap.member, is_company_permission_owner: true, permissions: [...bootstrap.member.permissions, 'members.read', 'members.permission_manage', 'company.directory.update'] } })
    if (path.endsWith('/directory-settings')) {
      if (init.method === 'PATCH') { attempts++; sent.push(JSON.parse(String(init.body))); return attempts === 1 ? response({ reason_code: 'HTTP_503', message: '稍后核对' }, 503) : response({ organization_id: company, version: 4, public_join_enabled: false, public_summary: '关闭申请' }) }
      return response({ organization_id: company, version: 3, public_join_enabled: true, public_summary: '原简介' })
    }
    return undefined
  }
  render(<FarmWorkspace onPendingChange={parentPending} />); await screen.findByRole('option', { name: '操作验收公司' }); fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } }); await screen.findByRole('navigation', { name: '生产管理分区' }); fireEvent.click(screen.getByRole('button', { name: '公司与成员' })); fireEvent.click(await screen.findByLabelText('公开公司并接受加入申请')); fireEvent.change(screen.getByLabelText('公司公开简介'), { target: { value: '关闭申请' } }); fireEvent.click(screen.getByRole('button', { name: '保存公开申请设置' })); await screen.findByRole('button', { name: '用原操作重试公开设置' })
  expect(parentPending).toHaveBeenLastCalledWith(true); expect(screen.getByRole('button', { name: '批次与作业' })).toBeDisabled(); expect(screen.getByRole('button', { name: '刷新工作台' })).toBeDisabled(); expect(screen.getByLabelText('当前公司')).toBeDisabled(); fireEvent.click(screen.getByRole('button', { name: '用原操作重试公开设置' })); await screen.findByText('公开申请设置已保存。'); expect(sent[1]).toEqual(sent[0]); await waitFor(() => { expect(screen.getByRole('button', { name: '批次与作业' })).toBeEnabled(); expect(parentPending).toHaveBeenLastCalledWith(false) })
})

it('仅投喂权限使用本塘专用来源名称批号，不请求仓库或采购目录', async () => {
  handle = path => path.endsWith('/bootstrap') && path.includes('/organizations/') ? response({ ...bootstrap, member: { ...bootstrap.member, permissions: ['production.feed'] }, feed_lots: [], feed_products: [], warehouses: [], units: [], groups: [], stations: [] }) : undefined
  const form = await feed(); expect(form.getAllByRole('option', { name: /品牌甲.*配合饲料.*六月饲料/ })).toHaveLength(2); fireEvent.change(form.getByLabelText('领料来源'), { target: { value: 'allocation:allocation-a' } }); fireEvent.change(form.getByLabelText('实际投喂（公斤）'), { target: { value: '6' } }); fireEvent.click(form.getByRole('button', { name: '记录实际投喂' })); await waitFor(() => expect(posts).toHaveLength(1)); expect(paths.some(path => /\/(warehouses|feed-lots|feed-products|material-issues|material-allocations)(\?|$)/.test(path))).toBe(false)
})

it('专用来源接口回错塘时拒绝使用，不把其他塘的来源拿来投喂', async () => {
  handle = path => path.includes('/production/feed-sources?') ? feedPage([direct], 'pond-c') : undefined
  const form = await open('批次与作业', '记录实际投喂'); await form.findByRole('option', { name: '海湾基地 / 一组 / 1号塘' }); fireEvent.change(form.getByLabelText('生产单元'), { target: { value: 'pond-a' } }); await form.findByText('来源所属塘口未确认，请重新读取。'); expect(form.getByLabelText('领料来源')).toBeDisabled(); expect(posts).toHaveLength(0)
})

it('另一域保存触发父bootstrap失权时仍挂载未知负责人操作，恢复同身份权限后原命令重试', async () => {
  let owner = true, reviewerWrites = 0, directoryVersion = 3
  const bodies: Record<string, unknown>[] = [], parentPending = vi.fn()
  const permissions = [...bootstrap.member.permissions, 'members.read', 'members.permission_manage', 'members.reviewer_manage', 'company.directory.update']
  handle = (path, init) => {
    const base = path.split('?')[0]
    if (base.endsWith('/bootstrap') && path.includes('/organizations/')) return response({ ...bootstrap, member: { ...bootstrap.member, is_company_permission_owner: owner, permissions: owner ? permissions : [] } })
    if (base.endsWith('/members')) return page([{ user_id: 'a', display_name: '张三', status: 'ACTIVE' }, { user_id: 'b', display_name: '李四', status: 'ACTIVE' }])
    if (base.endsWith('/reviewers')) {
      if (init.method === 'PUT') { bodies.push(JSON.parse(String(init.body))); reviewerWrites++; return reviewerWrites === 1 ? response({ reason_code: 'HTTP_503', message: '上次结果未知' }, 503) : response({ user_ids: bodies[0].user_ids }) }
      return page([{ user_id: 'a' }])
    }
    if (base.endsWith('/directory-settings')) {
      if (init.method === 'PATCH') { owner = false; directoryVersion++; return response({ organization_id: company, version: directoryVersion, public_join_enabled: false, public_summary: '关闭申请' }) }
      return response({ organization_id: company, version: directoryVersion, public_join_enabled: directoryVersion === 3, public_summary: directoryVersion === 3 ? '原简介' : '关闭申请' })
    }
    return undefined
  }
  render(<FarmWorkspace onPendingChange={parentPending} />); await screen.findByRole('option', { name: '操作验收公司' }); fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } }); await screen.findByRole('navigation', { name: '生产管理分区' }); fireEvent.click(screen.getByRole('button', { name: '公司与成员' })); fireEvent.click(await screen.findByRole('checkbox', { name: '李四' })); fireEvent.click(screen.getByRole('button', { name: '保存复核负责人' })); await screen.findByRole('button', { name: '用原操作重试负责人设置' })
  fireEvent.click(screen.getByLabelText('公开公司并接受加入申请')); fireEvent.change(screen.getByLabelText('公司公开简介'), { target: { value: '关闭申请' } }); fireEvent.click(screen.getByRole('button', { name: '保存公开申请设置' }))
  await screen.findByRole('button', { name: '重新读取负责人权限' }); expect(screen.getByRole('checkbox', { name: '李四' })).toBeChecked(); expect(screen.getByRole('button', { name: '用原操作重试负责人设置' })).toBeDisabled(); expect(screen.getByRole('button', { name: '放弃负责人修改' })).toBeDisabled(); expect(screen.getByLabelText('当前公司')).toBeDisabled(); expect(parentPending).toHaveBeenLastCalledWith(true); expect(reviewerWrites).toBe(1)
  fireEvent.click(screen.getByRole('button', { name: '重新读取负责人权限' })); await screen.findByText('当前账号没有此项设置权限，原内容已保留。'); expect(screen.getByRole('button', { name: '用原操作重试负责人设置' })).toBeDisabled()
  owner = true; fireEvent.click(screen.getByRole('button', { name: '重新读取负责人权限' })); await waitFor(() => expect(screen.getByRole('button', { name: '用原操作重试负责人设置' })).toBeEnabled()); fireEvent.click(screen.getByRole('button', { name: '用原操作重试负责人设置' })); await screen.findByText('复核负责人已保存。'); expect(bodies).toHaveLength(2); expect(bodies[1]).toEqual(bodies[0]); await waitFor(() => expect(parentPending).toHaveBeenLastCalledWith(false))
})

it('库存只读人员保留查看列表，不显示没有可选类型的仓库写入口', async () => {
  handle = path => path.endsWith('/bootstrap') && path.includes('/organizations/') ? response({ ...bootstrap, member: { ...bootstrap.member, permissions: ['inventory.read'] } }) : undefined
  render(<FarmWorkspace />); await screen.findByRole('option', { name: '操作验收公司' }); fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } }); await screen.findByRole('navigation', { name: '生产管理分区' }); fireEvent.click(screen.getByRole('button', { name: '饲料与仓库' }))
  expect(screen.queryByRole('button', { name: '记录仓库单据' })).not.toBeInTheDocument(); expect(screen.queryByRole('dialog', { name: '记录仓库单据' })).not.toBeInTheDocument(); await waitFor(() => expect(paths.some(path => path.split('?')[0].endsWith('/inventory/balances'))).toBe(true)); expect(posts).toHaveLength(0)
})

it.each([['purchase', '采购入库'], ['issue', '领料'], ['return', '退料'], ['transfer', '调拨']])('仅有inventory.%s写职责时直接显示唯一动作，不增加其他操作', async (permission, label) => {
  handle = path => path.endsWith('/bootstrap') && path.includes('/organizations/') ? response({ ...bootstrap, member: { ...bootstrap.member, permissions: ['inventory.' + permission] }, warehouses: [], feed_lots: [], feed_products: [] }) : undefined
  const form = await open('饲料与仓库', '记录仓库单据')
  expect(form.getByLabelText('单据类型')).toHaveValue(label); expect(form.getByLabelText('单据类型')).toHaveAttribute('readonly'); expect(form.queryByRole('combobox', { name: '单据类型' })).not.toBeInTheDocument(); expect(posts).toHaveLength(0)
})

const operationWarehouses = [
  { warehouse_id: 'company-store', name: '公司总仓', warehouse_type: 'COMPANY', station_id: null, station_name: null, business_timezone: null },
  { warehouse_id: 'warehouse', name: '海湾基地仓', warehouse_type: 'BASE', station_id: 'base-a', station_name: '海湾基地', business_timezone: 'Asia/Shanghai' },
]
const operationUnits = bootstrap.units.map(unit => ({ ...unit, unit_type: 'POND', station_name: unit.station_id === 'base-a' ? '海湾基地' : '河口基地', group_name: '一组', business_timezone: 'Asia/Shanghai' }))
const operationSources = [direct, group].map(row => ({ source_kind: 'ISSUE', source_id: row.line_id, issue_line_id: row.line_id, source_binding_revision_id: row.revision_id, allocation_id: null, allocation_revision_id: null, lot_id: 'lot', feed_name: '配合饲料', brand: '品牌甲', lot_number: '六月饲料', source_quantity_kg: row.quantity_kg, occurred_at: '2026-10-25T02:00:00Z', recipient_unit_id: row.recipient_unit_id, recipient_unit_name: row.recipient_unit_id ? '1号塘' : null, recipient_group_id: row.recipient_group_id, recipient_group_name: row.recipient_group_id ? '一组' : null, station_id: 'base-a', station_name: '海湾基地', business_timezone: 'Asia/Shanghai', from_warehouse_id: 'warehouse', from_warehouse_name: '海湾基地仓' }))
const operationAllocation = { ...operationSources[0], source_kind: 'ALLOCATION', source_id: 'allocation-a', issue_line_id: 'issue-group', source_binding_revision_id: 'group-v1', allocation_id: 'allocation-a', allocation_revision_id: 'allocation-v3', recipient_unit_id: 'pond-a', recipient_unit_name: '1号塘', recipient_group_id: 'group-a', recipient_group_name: '一组', source_quantity_kg: '50' }
function pureInventory(permissions: string[], override?: typeof handle) {
  handle = (path, init) => {
    const custom = override?.(path, init); if (custom) return custom
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return response({ ...bootstrap, member: { ...bootstrap.member, permissions }, units: [], stations: [], groups: [], warehouses: [], feed_lots: [], feed_products: [] })
    if (path.includes('/inventory/operation-options?')) {
      const query = new URL(path, 'http://127.0.0.1').searchParams, operation = query.get('operation')!, kind = query.get('kind')!
      const catalogs: Record<string, unknown[]> = { warehouses: operationWarehouses, lots: [{ lot_id: 'lot', lot_number: '六月饲料', product_id: 'product', feed_name: '配合饲料', brand: '品牌甲' }], products: [{ product_id: 'product', name: '配合饲料', brand: '品牌甲' }], stations: [{ station_id: 'base-a', name: '海湾基地', business_timezone: 'Asia/Shanghai' }], groups: bootstrap.groups.map(row => ({ ...row, station_name: row.station_id === 'base-a' ? '海湾基地' : '河口基地', business_timezone: 'Asia/Shanghai' })), units: operationUnits, sources: operation === 'ALLOCATE' ? [{ ...operationSources[1], from_warehouse_id: null, from_warehouse_name: null }] : [...operationSources, operationAllocation] }
      return response({ operation, kind, items: catalogs[kind], has_more: false, next_cursor: null })
    }
    return undefined
  }
}
function expectNoInventoryHistory() { expect(paths.some(path => /\/(inventory\/(balances|documents)|material-issues|material-allocations|material-destination-summary|feed-lots|feed-products|warehouses)(\?|$)/.test(path) && !posts.some(post => post.path === path))).toBe(false); expect(paths.some(path => /\/production\/events/.test(path))).toBe(false) }

it('纯采购直接显示唯一动作，只读取必要仓批号，不自动选第一项；采购body仍保存真实code', async () => {
  pureInventory(['inventory.purchase']); const form = await open('饲料与仓库', '记录仓库单据')
  expect(form.getByLabelText('单据类型')).toHaveValue('采购入库'); expect(form.getByLabelText('单据类型')).toHaveAttribute('readonly'); await form.findByRole('option', { name: '品牌甲 / 配合饲料 / 六月饲料' }); expect(form.getByLabelText('批号')).toHaveValue(''); expect(form.getByLabelText('接收仓库')).toHaveValue('')
  fireEvent.change(form.getByLabelText('批号'), { target: { value: 'lot' } }); fireEvent.change(form.getByLabelText('接收仓库'), { target: { value: 'warehouse' } }); fireEvent.change(form.getByLabelText('公斤'), { target: { value: '10.125' } }); fireEvent.click(form.getByRole('button', { name: '记录仓库单据' })); await waitFor(() => expect(posts).toHaveLength(1)); expect(posts[0].body).toMatchObject({ document_type: 'PURCHASE', lines: [{ lot_id: 'lot', to_warehouse_id: 'warehouse', quantity_kg: '10.125' }] }); expectNoInventoryHistory()
})
it('纯调拨可选择总仓至基地仓，保持实际公斤，不请求余额或采购历史', async () => {
  pureInventory(['inventory.transfer']); const form = await open('饲料与仓库', '记录仓库单据'); await form.findByRole('option', { name: /六月饲料/ }); fireEvent.change(form.getByLabelText('批号'), { target: { value: 'lot' } }); fireEvent.change(form.getByLabelText('发出仓库'), { target: { value: 'company-store' } }); expect(within(form.getByLabelText('接收仓库')).queryByRole('option', { name: '公司总仓' })).not.toBeInTheDocument(); fireEvent.change(form.getByLabelText('接收仓库'), { target: { value: 'warehouse' } }); fireEvent.change(form.getByLabelText('公斤'), { target: { value: '5' } }); fireEvent.click(form.getByRole('button', { name: '记录仓库单据' })); await waitFor(() => expect(posts).toHaveLength(1)); expect(posts[0].body).toMatchObject({ document_type: 'TRANSFER', lines: [{ from_warehouse_id: 'company-store', to_warehouse_id: 'warehouse', lot_id: 'lot', quantity_kg: '5' }] }); expectNoInventoryHistory()
})
it('纯领料只选基地仓和同基地授权组塘，换来源仓清旧去向，不需要结构读取', async () => {
  pureInventory(['inventory.issue']); const form = await open('饲料与仓库', '记录仓库单据'); await form.findByRole('option', { name: /六月饲料/ }); expect(within(form.getByLabelText('发出仓库')).queryByRole('option', { name: '公司总仓' })).not.toBeInTheDocument(); fireEvent.change(form.getByLabelText('发出仓库'), { target: { value: 'warehouse' } }); expect(within(form.getByLabelText('领用塘')).queryByRole('option', { name: /河口基地/ })).not.toBeInTheDocument(); fireEvent.change(form.getByLabelText('领用组（与塘二选一）'), { target: { value: 'group-a' } }); fireEvent.change(form.getByLabelText('领用塘'), { target: { value: 'pond-a' } }); expect(form.getByLabelText('领用组（与塘二选一）')).toHaveValue(''); fireEvent.change(form.getByLabelText('批号'), { target: { value: 'lot' } }); fireEvent.change(form.getByLabelText('公斤'), { target: { value: '20' } }); fireEvent.click(form.getByRole('button', { name: '记录仓库单据' })); await waitFor(() => expect(posts).toHaveLength(1)); expect(posts[0].body).toMatchObject({ document_type: 'ISSUE', lines: [{ from_warehouse_id: 'warehouse', recipient_unit_id: 'pond-a', lot_id: 'lot', quantity_kg: '20' }] }); expectNoInventoryHistory()
})
it('纯退料使用窄分料来源及原版本，直接显示原仓名称而不用再次选仓', async () => {
  pureInventory(['inventory.return']); const form = await open('饲料与仓库', '记录仓库单据'); await waitFor(() => expect(form.getByLabelText('领料来源')).toBeEnabled()); fireEvent.change(form.getByLabelText('领料来源'), { target: { value: 'allocation:allocation-a' } }); expect(form.getByLabelText('接收仓库')).toHaveValue('海湾基地仓'); expect(form.getByLabelText('接收仓库')).toHaveAttribute('readonly'); fireEvent.change(form.getByLabelText('公斤'), { target: { value: '4.125' } }); await waitFor(() => expect(form.getByRole('button', { name: '记录仓库单据' })).toBeEnabled()); fireEvent.click(form.getByRole('button', { name: '记录仓库单据' })); await waitFor(() => expect(posts).toHaveLength(1)); expect(posts[0].body).toMatchObject({ document_type: 'RETURN', lines: [{ lot_id: 'lot', quantity_kg: '4.125', to_warehouse_id: 'warehouse', return_issue_line_id: 'issue-group', return_issue_revision_id: 'group-v1', return_allocation_id: 'allocation-a', return_allocation_revision_id: 'allocation-v3' }] }); expectNoInventoryHistory()
})
it('纯分料原仓不可见时仍按组来源分给授权塘，不把仓字段null视作错误或新增库存', async () => {
  pureInventory(['allocations.create']); const form = await open('饲料与仓库', '记录组向各塘分料'); await waitFor(() => expect(form.getByLabelText('领料来源')).toBeEnabled()); fireEvent.change(form.getByLabelText('领料来源'), { target: { value: 'issue:issue-group' } }); expect(within(form.getByLabelText('分料塘口1')).queryByRole('option', { name: /河口基地/ })).not.toBeInTheDocument(); fireEvent.change(form.getByLabelText('分料塘口1'), { target: { value: 'pond-a' } }); fireEvent.change(form.getByLabelText('分料公斤1'), { target: { value: '10.125' } }); await waitFor(() => expect(form.getByRole('button', { name: '记录组向各塘分料' })).toBeEnabled()); fireEvent.click(form.getByRole('button', { name: '记录组向各塘分料' })); await waitFor(() => expect(posts).toHaveLength(1)); expect(posts[0].body).toMatchObject({ issue_line_id: 'issue-group', source_binding_revision_id: 'group-v1', allocations: [{ unit_id: 'pond-a', quantity_kg: '10.125' }] }); expectNoInventoryHistory()
})

it('混合纯操作切换类型不混入旧目录迟到响应，原公斤与发生时间保留', async () => {
  let finish!: (result: Response) => void
  pureInventory(['inventory.purchase', 'inventory.transfer'], path => path.includes('/inventory/operation-options?') && path.includes('operation=PURCHASE') && path.includes('kind=lots') ? new Promise(resolve => { finish = resolve }) : undefined)
  const form = await open('饲料与仓库', '记录仓库单据'); fireEvent.change(form.getByLabelText('单据类型'), { target: { value: 'PURCHASE' } }); fireEvent.change(form.getByLabelText('公斤'), { target: { value: '8.125' } }); fireEvent.change(form.getByLabelText('发生时间'), { target: { value: '2026-10-25T10:30' } }); await waitFor(() => expect(finish).toBeTypeOf('function')); fireEvent.change(form.getByLabelText('单据类型'), { target: { value: 'TRANSFER' } }); await form.findByRole('option', { name: /六月饲料/ }); await act(async () => finish(response({ operation: 'PURCHASE', kind: 'lots', items: [{ lot_id: 'stale', lot_number: '旧采购候选', product_id: 'product', feed_name: '旧采购候选', brand: '' }], has_more: false, next_cursor: null }))); expect(form.queryByRole('option', { name: /旧采购候选/ })).not.toBeInTheDocument(); expect(form.getByLabelText('公斤')).toHaveValue('8.125'); expect(form.getByLabelText('发生时间')).toHaveValue('2026-10-25T10:30'); expect(form.getByLabelText('批号')).toHaveValue('')
})
it('必要目录403或错误操作回包时禁用新保存，不回退bootstrap或要求抄内部编号', async () => {
  pureInventory(['inventory.purchase'], path => path.includes('/inventory/operation-options?') ? response({ reason_code: 'SCOPE_FORBIDDEN', message: '目录已撤权' }, 403) : undefined)
  const form = await open('饲料与仓库', '记录仓库单据'); await form.findByRole('alert'); expect(form.getByRole('button', { name: '记录仓库单据' })).toBeDisabled(); expect(within(form.getByLabelText('批号')).getAllByRole('option')).toHaveLength(1); expect(posts).toHaveLength(0); expectNoInventoryHistory()
})
it('纯操作保存未知后即使403也保持原body和UUID，不因目录重读而另起命令', async () => {
  const sent: unknown[] = []; let attempts = 0
  pureInventory(['inventory.purchase'], (path, init) => path.endsWith('/inventory/documents') && init.method === 'POST' ? (sent.push(JSON.parse(String(init.body))), ++attempts === 1 ? response({ reason_code: 'HTTP_503', message: '结果未知' }, 503) : attempts === 2 ? response({ reason_code: 'SCOPE_FORBIDDEN', message: '权限已变' }, 403) : save(path, init)) : undefined)
  const form = await open('饲料与仓库', '记录仓库单据'); await form.findByRole('option', { name: /六月饲料/ }); fireEvent.change(form.getByLabelText('批号'), { target: { value: 'lot' } }); fireEvent.change(form.getByLabelText('接收仓库'), { target: { value: 'warehouse' } }); fireEvent.change(form.getByLabelText('公斤'), { target: { value: '7.125' } }); fireEvent.click(form.getByRole('button', { name: '记录仓库单据' })); fireEvent.click(await form.findByRole('button', { name: '用原操作重试' })); await waitFor(() => expect(sent).toHaveLength(2)); expect(form.getByLabelText('公斤')).toBeDisabled(); expect(form.getByRole('button', { name: '用原操作重试' })).toBeEnabled(); fireEvent.click(form.getByRole('button', { name: '用原操作重试' })); await waitFor(() => expect(posts).toHaveLength(1)); expect(sent).toHaveLength(3); expect(sent[1]).toEqual(sent[0]); expect(sent[2]).toEqual(sent[0])
})

it('纯采购建档用必要产品和基地选项新增批号及基地仓，不先授目录查看', async () => {
  pureInventory(['inventory.purchase'], (path, init) => /\/(feed-lots|warehouses)$/.test(path) && init.method === 'POST' ? save(path, init) : undefined)
  const form = await open('饲料与仓库', '新增批号'); await form.findByRole('option', { name: '品牌甲 / 配合饲料' }); expect(form.getByLabelText('产品')).toHaveValue(''); fireEvent.change(form.getByLabelText('产品'), { target: { value: 'product' } }); fireEvent.change(form.getByLabelText('批号'), { target: { value: '新批号' } }); fireEvent.click(form.getByRole('button', { name: '新增批号' })); await waitFor(() => expect(posts).toHaveLength(1)); expect(posts[0].body).toMatchObject({ product_id: 'product', lot_number: '新批号' })
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '新增批号' })).not.toBeInTheDocument()); await waitFor(() => expect(screen.getByRole('button', { name: '新建仓库' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: '新建仓库' })); const warehouseForm = within(await screen.findByRole('dialog', { name: '新建仓库' })); await warehouseForm.findByRole('option', { name: '海湾基地' }); fireEvent.change(warehouseForm.getByLabelText('仓库名称'), { target: { value: '新基地仓' } }); fireEvent.change(warehouseForm.getByLabelText('仓库类型'), { target: { value: 'BASE' } }); fireEvent.change(warehouseForm.getByLabelText('所属基地（基地仓必填）'), { target: { value: 'base-a' } }); fireEvent.click(warehouseForm.getByRole('button', { name: '新建仓库' })); await waitFor(() => expect(posts).toHaveLength(2)); expect(posts[1].body).toMatchObject({ name: '新基地仓', warehouse_type: 'BASE', station_id: 'base-a' }); expectNoInventoryHistory()
})
it('混合操作收到另一动作的窄目录时拒绝使用，不以同名候选或旧目录继续提交', async () => {
  pureInventory(['inventory.purchase', 'inventory.transfer'], path => path.includes('/inventory/operation-options?') ? response({ operation: 'RETURN', kind: new URL(path, 'http://127.0.0.1').searchParams.get('kind'), items: [], has_more: false, next_cursor: null }) : undefined)
  const form = await open('饲料与仓库', '记录仓库单据'); fireEvent.change(form.getByLabelText('单据类型'), { target: { value: 'PURCHASE' } }); await form.findByRole('alert'); expect(form.getByRole('button', { name: '记录仓库单据' })).toBeDisabled(); expect(posts).toHaveLength(0)
})


it('仓库资料按分类就地切换，余额与历史各自保留且不增加写入', async () => {
  render(<FarmWorkspace />)
  await screen.findByRole('option', { name: '操作验收公司' }); fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } })
  await screen.findByRole('navigation', { name: '生产管理分区' }); fireEvent.click(screen.getByRole('button', { name: '饲料与仓库' }))
  const nav = await screen.findByRole('navigation', { name: '仓库资料分类' })
  const balances = within(nav).getByRole('button', { name: '库存余额' }), documents = within(nav).getByRole('button', { name: '仓库单据' })
  expect(balances).toHaveAttribute('aria-current', 'page')
  const panel = document.getElementById(documents.getAttribute('aria-controls')!)!
  expect(panel).toHaveAttribute('hidden')
  fireEvent.click(documents); expect(documents).toHaveAttribute('aria-current', 'page'); expect(panel).not.toHaveAttribute('hidden')
  fireEvent.click(balances); expect(panel).toHaveAttribute('hidden'); expect(document.getElementById(panel.id)).toBe(panel)
  expect(posts).toHaveLength(0)
})


it('完整库存用户补记旧组分料采用必要来源，并能选择已换组的授权塘', async () => {
  handle = path => {
    if (!path.includes('/inventory/operation-options?')) return undefined
    const kind = new URL(path, 'http://127.0.0.1').searchParams.get('kind')
    return response({ operation: 'ALLOCATE', kind, items: kind === 'sources' ? [operationSources[1]] : [{ ...operationUnits[0], group_id: 'new-group', group_name: '新组' }, operationUnits[2]], has_more: false, next_cursor: null })
  }
  const form = await open('饲料与仓库', '记录组向各塘分料'); await waitFor(() => expect(form.getByLabelText('领料来源')).toBeEnabled())
  fireEvent.change(form.getByLabelText('领料来源'), { target: { value: 'issue:issue-group' } })
  expect(within(form.getByLabelText('分料塘口1')).getByRole('option', { name: /1号塘/ })).toHaveValue('pond-a')
  expect(within(form.getByLabelText('分料塘口1')).queryByRole('option', { name: /河口基地/ })).not.toBeInTheDocument()
  expect(paths.some(path => path.includes('/inventory/operation-options?operation=ALLOCATE&kind=sources'))).toBe(true)
  fireEvent.change(form.getByLabelText('分料塘口1'), { target: { value: 'pond-a' } }); fireEvent.change(form.getByLabelText('分料公斤1'), { target: { value: '6.25' } }); fireEvent.click(form.getByRole('button', { name: '记录组向各塘分料' }))
  await screen.findByText('已记录，正式生效；待事后复核。')
  expect(posts[0].body).toMatchObject({ issue_line_id: 'issue-group', source_binding_revision_id: 'group-v1', allocations: [{ unit_id: 'pond-a', quantity_kg: '6.25' }] })
})

function allocationCorrectionFixture(reply?: (attempt: number) => Response, unavailableSource = false, originalNote: string | null = '原备注', duplicateRows = false) {
  const payload = { client_command_id: 'original-command', issue_line_id: 'issue-group', source_binding_revision_id: 'group-v1', occurred_at: '2026-10-23T10:00:00.123Z', note: originalNote, allocations: duplicateRows ? [{ unit_id: 'pond-a', quantity_kg: '50' }, { unit_id: 'pond-b', quantity_kg: '5' }] : [{ unit_id: 'pond-a', quantity_kg: '50' }] }
  const sent: Record<string, unknown>[] = []
  handle = (path, init) => {
    if (path.endsWith('/production/events') && init.method !== 'POST') return page([{ record_id: 'allocation-record', event_type: 'ALLOCATION', occurred_at: payload.occurred_at, unit_id: 'pond-a' }])
    if (path.endsWith('/records/allocation-record')) return response({ record: { record_id: 'allocation-record', record_kind: 'ALLOCATION' }, allocation: { ...allocation, unit_id: 'pond-a', station_id: 'base-a', from_group_id: 'group-a', brand: '旧品牌', feed_name: '旧饲料', lot_number: '冻结批号' }, current_revision: { occurred_at: payload.occurred_at }, payload, production_lines: [], revision: 2, allowed_actions: ['CORRECT'] })
    if (path.includes('/inventory/operation-options?')) { const query = new URL(path, 'http://127.0.0.1').searchParams, kind = query.get('kind'); return kind === 'sources' && unavailableSource ? response({ reason_code: 'SCOPE_FORBIDDEN', message: '无权读取' }, 403) : response({ operation: 'ALLOCATE', kind, items: kind === 'units' ? operationUnits : [{ ...operationSources[1], source_binding_revision_id: 'group-v2', lot_id: 'lot-new', lot_number: '新版批号' }], has_more: false, next_cursor: null }) }
    if (path.includes('/sync/receipts/')) return response({ reason_code: 'RESOURCE_NOT_FOUND', message: '尚无回执' }, 404)
    if (path.endsWith('/records/allocation-record/corrections') && init.method === 'POST') { sent.push(JSON.parse(String(init.body))); return reply ? reply(sent.length) : sent.length === 1 ? response({ reason_code: 'HTTP_503', message: '暂时不可用' }, 503) : response({ record_id: 'allocation-record', revision: 3, revision_id: 'revision-3', effect_status: 'POSTED', review_status: 'PENDING' }) }
    return undefined
  }
  return { payload, sent }
}
async function openAllocationCorrection() {
  render(<FarmWorkspace />); await screen.findByRole('option', { name: '操作验收公司' }); fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } }); await screen.findByRole('navigation', { name: '生产管理分区' }); fireEvent.click(screen.getByRole('button', { name: '批次与作业' })); fireEvent.click(await screen.findByRole('button', { name: '查看详情' })); fireEvent.click(await screen.findByRole('button', { name: '更正作业内容' })); return within(await screen.findByRole('dialog', { name: '提交完整记录更正' }))
}
it('未来采购保留仓库数量输入，不形成库存请求', async () => {
  pureInventory(['inventory.purchase']); const form = await open('饲料与仓库', '记录仓库单据')
  await form.findByRole('option', { name: '品牌甲 / 配合饲料 / 六月饲料' })
  fireEvent.change(form.getByLabelText('批号'), { target: { value: 'lot' } })
  fireEvent.change(form.getByLabelText('接收仓库'), { target: { value: 'warehouse' } })
  fireEvent.change(form.getByLabelText('公斤'), { target: { value: '10.125' } })
  fireEvent.change(form.getByLabelText('发生时间'), { target: { value: '2099-10-25T12:30' } })
  fireEvent.click(form.getByRole('button', { name: '记录仓库单据' }))
  await form.findByText('实际发生时间不能晚于当前时间，请核对后再提交')
  expect(posts).toHaveLength(0); expect(form.getByLabelText('公斤')).toHaveValue('10.125'); expect(form.getByLabelText('接收仓库')).toHaveValue('warehouse')
})
it('未来分料更正保留原来源和数量，不生成待核对命令', async () => {
  const { sent } = allocationCorrectionFixture(), form = await openAllocationCorrection()
  await waitFor(() => expect(form.getByLabelText('领料来源')).toHaveValue('original'))
  fireEvent.change(form.getByLabelText('分料公斤1'), { target: { value: '8' } })
  fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '实际日期填错' } })
  fireEvent.change(form.getByLabelText('发生时间'), { target: { value: '2099-10-25T12:30' } })
  fireEvent.click(form.getByRole('button', { name: '提交完整记录更正' }))
  await form.findByText('实际发生时间不能晚于当前时间，请核对后再提交')
  expect(sent).toHaveLength(0); expect(form.getByLabelText('分料公斤1')).toHaveValue('8'); expect(form.getByLabelText('领料来源')).toHaveValue('original'); expect(form.queryByRole('button', { name: '用原操作重试' })).not.toBeInTheDocument()
})
it('单笔分料更正保留冻结来源和时间，未知结果以原命令重试', async () => {
  const { payload, sent } = allocationCorrectionFixture(), form = await openAllocationCorrection()
  await waitFor(() => expect(form.getByLabelText('领料来源')).toHaveValue('original')); expect(form.getByRole('option', { name: '保留原来源 / 旧品牌 / 旧饲料 / 冻结批号' })).toBeInTheDocument(); expect(form.getByLabelText('分料塘口1')).toHaveValue('pond-a'); expect(form.queryByRole('button', { name: '增加分料塘口' })).not.toBeInTheDocument()
  fireEvent.change(form.getByLabelText('分料公斤1'), { target: { value: '45.125' } }); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '核对数量' } }); fireEvent.click(form.getByRole('button', { name: '提交完整记录更正' })); await form.findByRole('button', { name: '用原操作重试' }); expect(form.getByLabelText('领料来源')).toBeDisabled(); expect(form.getByLabelText('分料公斤1')).toBeDisabled()
  expect(sent[0]).toMatchObject({ expected_version: 2, reason: '核对数量', allocation: { issue_line_id: 'issue-group', source_binding_revision_id: 'group-v1', occurred_at: payload.occurred_at, note: '原备注', allocations: [{ unit_id: 'pond-a', quantity_kg: '45.125' }] } }); expect(sent[0]).not.toHaveProperty('production'); expect(sent[0]).not.toHaveProperty('inventory'); expect(typeof sent[0].client_command_id).toBe('string'); expect((sent[0].allocation as Record<string, unknown>).client_command_id).toBe(sent[0].client_command_id)
  fireEvent.click(form.getByRole('button', { name: '用原操作重试' })); await waitFor(() => expect(sent).toHaveLength(2)); expect(sent[1]).toEqual(sent[0]); await screen.findByText(/已记录/)
})
it('明确重选来源后才采用新绑定版本', async () => {
  const { sent } = allocationCorrectionFixture(), form = await openAllocationCorrection(); await form.findByRole('option', { name: /领料 200/ }); fireEvent.change(form.getByLabelText('领料来源'), { target: { value: 'issue:issue-group' } }); fireEvent.change(form.getByLabelText('分料塘口1'), { target: { value: 'pond-a' } }); fireEvent.change(form.getByLabelText('分料公斤1'), { target: { value: '12' } }); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '更换来源' } }); fireEvent.click(form.getByRole('button', { name: '提交完整记录更正' })); await waitFor(() => expect(sent).toHaveLength(1)); expect(sent[0]).toMatchObject({ allocation: { issue_line_id: 'issue-group', source_binding_revision_id: 'group-v2', allocations: [{ unit_id: 'pond-a', quantity_kg: '12' }] } })
})

it('分料回执指向其他记录时锁定原请求，重试必须得到对应新版本', async () => {
  const { sent } = allocationCorrectionFixture(attempt => response({ record_id: attempt === 1 ? 'other-record' : 'allocation-record', revision: 3, revision_id: 'revision-3', effect_status: 'POSTED', review_status: 'PENDING' })), form = await openAllocationCorrection()
  await waitFor(() => expect(form.getByLabelText('领料来源')).toHaveValue('original')); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '核对回执' } }); fireEvent.click(form.getByRole('button', { name: '提交完整记录更正' })); await form.findByRole('button', { name: '用原操作重试' }); expect(form.getByLabelText('分料塘口1')).toBeDisabled(); fireEvent.click(form.getByRole('button', { name: '用原操作重试' })); await waitFor(() => expect(sent).toHaveLength(2)); expect(sent[1]).toEqual(sent[0]); await screen.findByText(/已记录/)
})
it('分料版本冲突保留输入并禁止按旧版本再次提交', async () => {
  const { sent } = allocationCorrectionFixture(() => response({ reason_code: 'VERSION_CONFLICT', message: '版本已变化' }, 409)), form = await openAllocationCorrection()
  await waitFor(() => expect(form.getByLabelText('领料来源')).toHaveValue('original')); fireEvent.change(form.getByLabelText('分料公斤1'), { target: { value: '42' } }); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '核对数量' } }); fireEvent.click(form.getByRole('button', { name: '提交完整记录更正' })); await form.findByText('服务器当前版本；上方输入已保留。'); expect(form.getByLabelText('分料公斤1')).toHaveValue('42'); expect(form.getByRole('button', { name: '提交完整记录更正' })).toBeDisabled(); expect(sent).toHaveLength(1)
})

it('新来源目录不可读时保留记录原来源，不声称新来源已确认', async () => {
  const { sent } = allocationCorrectionFixture(undefined, true), form = await openAllocationCorrection()
  await form.findByText(/当前账号没有此公司或资源的操作权限/); expect(form.getByLabelText('领料来源')).toHaveValue('original'); expect(form.getByRole('option', { name: '保留原来源 / 旧品牌 / 旧饲料 / 冻结批号' })).toBeInTheDocument()
  fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '仅改数量' } }); fireEvent.change(form.getByLabelText('分料公斤1'), { target: { value: '49' } }); fireEvent.click(form.getByRole('button', { name: '提交完整记录更正' })); await waitFor(() => expect(sent).toHaveLength(1)); expect(sent[0]).toMatchObject({ allocation: { issue_line_id: 'issue-group', source_binding_revision_id: 'group-v1', allocations: [{ unit_id: 'pond-a', quantity_kg: '49' }] } })
})

it('切换后选回原来源恢复冻结版本，未修改的空备注保持为空', async () => {
  const { sent } = allocationCorrectionFixture(undefined, false, null), form = await openAllocationCorrection(); await form.findByRole('option', { name: /领料 200/ }); fireEvent.change(form.getByLabelText('领料来源'), { target: { value: 'issue:issue-group' } }); fireEvent.change(form.getByLabelText('领料来源'), { target: { value: 'original' } }); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '核对原记录' } }); fireEvent.click(form.getByRole('button', { name: '提交完整记录更正' })); await waitFor(() => expect(sent).toHaveLength(1)); expect(sent[0]).toMatchObject({ allocation: { issue_line_id: 'issue-group', source_binding_revision_id: 'group-v1', note: null, allocations: [{ unit_id: 'pond-a', quantity_kg: '50' }] } })
})

it('多行历史载荷不进入单笔更正，也不发送请求', async () => {
  const { sent } = allocationCorrectionFixture(undefined, false, '原备注', true)
  render(<FarmWorkspace />); await screen.findByRole('option', { name: '操作验收公司' }); fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } }); await screen.findByRole('navigation', { name: '生产管理分区' }); fireEvent.click(screen.getByRole('button', { name: '批次与作业' })); fireEvent.click(await screen.findByRole('button', { name: '查看详情' })); fireEvent.click(await screen.findByRole('button', { name: '更正作业内容' })); await screen.findByText('分料原记录不完整，请重新读取。'); expect(screen.queryByRole('dialog', { name: '提交完整记录更正' })).not.toBeInTheDocument(); expect(sent).toHaveLength(0)
})

it.each([
  ['错记录', { record_id: 'other', revision: 3, revision_id: 'revision-3' }],
  ['错版本', { record_id: 'allocation-record', revision: 4, revision_id: 'revision-3' }],
  ['缺版本编号', { record_id: 'allocation-record', revision: 3 }],
  ['批量回执', { records: [{ record_id: 'allocation-record', revision: 3, revision_id: 'revision-3' }] }],
])('分料更正收到%s时锁定原请求，正确原回执才能完成', async (_name, bad) => {
  const { sent } = allocationCorrectionFixture(() => response(bad)), previous = handle
  let lookup = 0
  handle = (path, init) => { if (path.includes('/sync/receipts/')) { lookup++; return response({ record_id: 'allocation-record', revision: 3, revision_id: 'revision-3', effect_status: 'POSTED', review_status: 'PENDING' }) } return previous(path, init) }
  const form = await openAllocationCorrection(); await waitFor(() => expect(form.getByLabelText('领料来源')).toHaveValue('original')); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '核对回执' } }); fireEvent.click(form.getByRole('button', { name: '提交完整记录更正' }))
  await form.findByRole('button', { name: '用原操作重试' }); expect(form.getByLabelText('分料公斤1')).toBeDisabled(); expect(form.getByRole('button', { name: '关闭编辑' })).toBeDisabled(); expect(sent).toHaveLength(1); fireEvent.click(form.getByRole('button', { name: '用原操作重试' })); await waitFor(() => expect(lookup).toBe(1)); await screen.findByText(/已记录/); expect(sent).toHaveLength(1)
})

const malformedCorrectionReceipts = [
  ['错记录', { record_id: 'other-record', revision: 3, revision_id: 'revision-3' }],
  ['错版本', { record_id: 'record-a', revision: 4, revision_id: 'revision-3' }],
  ['缺版本编号', { record_id: 'record-a', revision: 3 }],
  ['空版本编号', { record_id: 'record-a', revision: 3, revision_id: '   ' }],
  ['批量格式', { record_id: 'record-a', revision: 3, revision_id: 'revision-3', records: [] }],
] as const
function receiptCorrectionFixture(kind: 'production' | 'inventory' | 'attachment', bad: unknown) {
  const feed = { event_type: 'FEED', occurred_at: '2026-10-23T10:00:00Z', cycle_id: 'cycle-a', ...(kind === 'attachment' ? { attachments: ['original-asset'] } : {}), feeds: [{ lot_id: 'lot', quantity_kg: '10', issue_line_id: 'issue-old', source_binding_revision_id: 'old-v1', allocation_id: null, allocation_revision_id: null }] }
  const inventory = { document_type: 'PURCHASE', occurred_at: feed.occurred_at, note: '', lines: [{ lot_id: 'lot', quantity_kg: '10', to_warehouse_id: 'warehouse' }] }, sent: Record<string, unknown>[] = [], lookups: string[] = []
  handle = (path, init) => {
    if (path.endsWith('/production/events') && init.method !== 'POST') return page([{ record_id: 'record-a', event_type: kind === 'inventory' ? 'PURCHASE' : 'FEED', occurred_at: feed.occurred_at, unit_id: 'pond-a' }])
    if (path.endsWith('/records/record-a')) return response({ record: { record_id: 'record-a', record_kind: kind === 'inventory' ? 'PURCHASE' : 'FEED' }, current_revision: { occurred_at: feed.occurred_at }, payload: kind === 'inventory' ? inventory : feed, production_lines: [{ unit_id: 'pond-a', cycle_id: 'cycle-a' }], revision: 2, allowed_actions: ['CORRECT'] })
    if (path.endsWith('/records/record-a/corrections') && init.method === 'POST') { sent.push(JSON.parse(String(init.body))); return response(bad) }
    if (path.includes('/sync/receipts/')) { lookups.push(path); return response(lookups.length === 1 ? bad : { record_id: 'record-a', revision: 3, revision_id: 'revision-3', effect_status: 'POSTED', review_status: 'PENDING' }) }
    return undefined
  }
  return { sent, lookups }
}
async function openReceiptCorrection() {
  render(<FarmWorkspace />); await screen.findByRole('option', { name: '操作验收公司' }); fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } }); await screen.findByRole('navigation', { name: '生产管理分区' }); fireEvent.click(screen.getByRole('button', { name: '批次与作业' })); fireEvent.click(await screen.findByRole('button', { name: '查看详情' })); fireEvent.click(await screen.findByRole('button', { name: '更正作业内容' })); return within(await screen.findByRole('dialog', { name: '提交完整记录更正' }))
}
for (const kind of ['production', 'inventory', 'attachment'] as const) it.each(malformedCorrectionReceipts)('%s回执异常保留原操作（'+kind+'）', async (_label, bad) => {
  const { sent, lookups } = receiptCorrectionFixture(kind, bad), form = await openReceiptCorrection(); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '保留原输入' } }); fireEvent.click(form.getByRole('button', { name: '提交完整记录更正' })); const retry = await form.findByRole('button', { name: '用原操作重试' }); expect(form.getByLabelText('更正／撤销原因')).toBeDisabled(); expect(form.getByRole('button', { name: '关闭编辑' })).toBeDisabled(); expect(sent).toHaveLength(1)
  if (kind === 'attachment') expect((sent[0].production as Record<string, unknown>).attachments).toContain('original-asset')
  fireEvent.click(retry); await waitFor(() => expect(lookups).toHaveLength(1)); expect(form.getByRole('button', { name: '用原操作重试' })).toBeEnabled(); expect(sent).toHaveLength(1); expect(lookups[0]).toContain(String(sent[0].client_command_id)); fireEvent.click(form.getByRole('button', { name: '用原操作重试' })); await screen.findByText(/已记录/); expect(lookups).toHaveLength(2); expect(sent).toHaveLength(1)
})

it.each(['身份变化', '权限撤销', '记录不可更正'])('查无原回执后%s时不重发且保留原操作', async kind => {
  const { sent } = allocationCorrectionFixture(), previous = handle; let missing = false
  handle = (path, init) => {
    if (path.includes('/sync/receipts/')) { missing = true; return response({ reason_code: 'RESOURCE_NOT_FOUND', message: '尚无回执' }, 404) }
    if (missing && path.endsWith('/bootstrap')) return response({ ...bootstrap, member: { ...bootstrap.member, user_id: kind === '身份变化' ? 'other-user' : bootstrap.member.user_id, permissions: kind === '权限撤销' ? bootstrap.member.permissions.filter(value => value !== 'records.correct') : bootstrap.member.permissions } })
    if (missing && kind === '记录不可更正' && path.endsWith('/records/allocation-record')) return response({ allowed_actions: [] })
    return previous(path, init)
  }
  const form = await openAllocationCorrection(); await waitFor(() => expect(form.getByLabelText('领料来源')).toHaveValue('original')); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '保留原操作' } }); fireEvent.click(form.getByRole('button', { name: '提交完整记录更正' })); fireEvent.click(await form.findByRole('button', { name: '用原操作重试' })); await form.findByRole('alert'); expect(sent).toHaveLength(1); expect(form.getByLabelText('分料公斤1')).toBeDisabled(); expect(form.getByRole('button', { name: '关闭编辑' })).toBeDisabled()
})
it('查无原回执后重发遇版本冲突，可关闭并保留原提交，不重复重试', async () => {
  const { sent } = allocationCorrectionFixture(attempt => response({ reason_code: attempt === 1 ? 'HTTP_503' : 'VERSION_CONFLICT', message: '暂不能确认' }, attempt === 1 ? 503 : 409)), form = await openAllocationCorrection(); await waitFor(() => expect(form.getByLabelText('领料来源')).toHaveValue('original')); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '冲突后保留' } }); fireEvent.click(form.getByRole('button', { name: '提交完整记录更正' })); fireEvent.click(await form.findByRole('button', { name: '用原操作重试' })); await waitFor(() => expect(sent).toHaveLength(2)); expect(sent[1]).toEqual(sent[0]); await form.findByRole('button', { name: '用原操作重试' }); expect(form.getByLabelText('分料公斤1')).toBeDisabled(); expect(form.getByRole('button', { name: '用原操作重试' })).toBeDisabled(); fireEvent.click(form.getByRole('button', { name: '关闭编辑' })); fireEvent.click(await screen.findByRole('button', { name: '保留原操作并关闭' })); expect(await screen.findByText(/上次未保存的原提交/)).toBeInTheDocument(); expect(sent).toHaveLength(2); expect(screen.queryByText(/已记录/)).not.toBeInTheDocument()
})

it.each([[401, 'AUTH_REQUIRED'], [403, 'SCOPE_FORBIDDEN'], [503, 'HTTP_503']])('查询原回执收到%d时不当作不存在或重新提交', async (status, reason_code) => {
  const { sent } = allocationCorrectionFixture(), previous = handle; let lookup = 0
  handle = (path, init) => { if (path.includes('/sync/receipts/')) { lookup++; return response({ reason_code, message: '当前无法核对回执' }, status) } return previous(path, init) }
  const form = await openAllocationCorrection(); await waitFor(() => expect(form.getByLabelText('领料来源')).toHaveValue('original')); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '保留原请求' } }); fireEvent.click(form.getByRole('button', { name: '提交完整记录更正' })); fireEvent.click(await form.findByRole('button', { name: '用原操作重试' })); await waitFor(() => expect(lookup).toBe(1)); await form.findByRole('alert'); expect(sent).toHaveLength(1); expect(form.getByRole('button', { name: '关闭编辑' })).toBeDisabled(); expect(form.getByLabelText('分料公斤1')).toBeDisabled()
})

it('明确版本冲突后关闭并重开，只有重新读取的新版本才可另行提交', async () => {
  let changed = false
  const { sent, payload } = allocationCorrectionFixture(attempt => { if (attempt === 1) { changed = true; return response({ reason_code: 'VERSION_CONFLICT', message: '版本已变化' }, 409) } return response({ record_id: 'allocation-record', revision: 4, revision_id: 'revision-4', effect_status: 'POSTED', review_status: 'PENDING' }) }), previous = handle
  handle = (path, init) => changed && path.endsWith('/records/allocation-record') ? response({ record: { record_id: 'allocation-record', record_kind: 'ALLOCATION' }, allocation: { ...allocation, unit_id: 'pond-a', station_id: 'base-a', from_group_id: 'group-a', brand: '旧品牌', feed_name: '旧饲料', lot_number: '冻结批号' }, current_revision: { occurred_at: payload.occurred_at }, payload, production_lines: [], revision: 3, allowed_actions: ['CORRECT'] }) : previous(path, init)
  const form = await openAllocationCorrection(); await waitFor(() => expect(form.getByLabelText('领料来源')).toHaveValue('original')); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '旧版输入' } }); fireEvent.click(form.getByRole('button', { name: '提交完整记录更正' })); await form.findByText('服务器当前版本；上方输入已保留。'); expect(form.getByRole('button', { name: '提交完整记录更正' })).toBeDisabled(); expect(sent[0].expected_version).toBe(2); fireEvent.click(form.getByRole('button', { name: '关闭' }))
  fireEvent.click(await screen.findByRole('button', { name: '查看详情' })); fireEvent.click(await screen.findByRole('button', { name: '更正作业内容' })); const fresh = within(await screen.findByRole('dialog', { name: '提交完整记录更正' })); await waitFor(() => expect(fresh.getByLabelText('领料来源')).toHaveValue('original')); expect(fresh.getByLabelText('更正／撤销原因')).toHaveValue(''); fireEvent.change(fresh.getByLabelText('更正／撤销原因'), { target: { value: '核对新版后提交' } }); fireEvent.click(fresh.getByRole('button', { name: '提交完整记录更正' })); await waitFor(() => expect(sent).toHaveLength(2)); expect(sent[1].expected_version).toBe(3); expect(sent[1].client_command_id).not.toBe(sent[0].client_command_id); await screen.findByText(/已记录/)
})

it.each([
  ['另一记录', { record: { record_id: 'other-record' }, allowed_actions: ['CORRECT'] }],
  ['缺少记录', { allowed_actions: ['CORRECT'] }],
  ['另一公司', { record: { record_id: 'allocation-record', organization_id: 'other-company' }, allowed_actions: ['CORRECT'] }],
  ['顶层另一公司', { record: { record_id: 'allocation-record' }, organization_id: 'other-company', allowed_actions: ['CORRECT'] }],
])('查无回执后目标读取为%s时不得授权重发', async (_label, target) => {
  const { sent } = allocationCorrectionFixture(), previous = handle; let lookup = false
  handle = (path, init) => { if (path.includes('/sync/receipts/')) { lookup = true; return response({ reason_code: 'RESOURCE_NOT_FOUND', message: '尚无回执' }, 404) } if (lookup && path.endsWith('/records/allocation-record')) return response(target); return previous(path, init) }
  const form = await openAllocationCorrection(); await waitFor(() => expect(form.getByLabelText('领料来源')).toHaveValue('original')); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '目标必须匹配' } }); fireEvent.click(form.getByRole('button', { name: '提交完整记录更正' })); fireEvent.click(await form.findByRole('button', { name: '用原操作重试' })); await form.findByRole('alert'); expect(sent).toHaveLength(1); expect(form.getByLabelText('分料公斤1')).toBeDisabled(); expect(form.getByRole('button', { name: '关闭编辑' })).toBeDisabled()
})
it('更正回执版本超出安全整数范围时保留原操作', async () => {
  const unsafe = Number.MAX_SAFE_INTEGER + 1, { sent } = receiptCorrectionFixture('inventory', { record_id: 'record-a', revision: unsafe, revision_id: 'revision-unsafe' }), previous = handle
  handle = (path, init) => path.endsWith('/records/record-a') ? response({ record: { record_id: 'record-a', record_kind: 'PURCHASE' }, current_revision: { occurred_at: '2026-10-23T10:00:00Z' }, payload: { document_type: 'PURCHASE', occurred_at: '2026-10-23T10:00:00Z', note: '', lines: [{ lot_id: 'lot', quantity_kg: '10', to_warehouse_id: 'warehouse' }] }, production_lines: [], revision: Number.MAX_SAFE_INTEGER, allowed_actions: ['CORRECT'] }) : previous(path, init)
  const form = await openReceiptCorrection(); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '版本溢出' } }); fireEvent.click(form.getByRole('button', { name: '提交完整记录更正' })); await form.findByRole('button', { name: '用原操作重试' }); expect(sent).toHaveLength(1); expect(form.getByRole('button', { name: '关闭编辑' })).toBeDisabled(); expect(screen.queryByText(/已记录/)).not.toBeInTheDocument()
})

it('查无回执后同一目标和公司完整匹配时仍可重发原命令', async () => {
  const { sent, payload } = allocationCorrectionFixture(), previous = handle; let lookup = false
  handle = (path, init) => { if (path.includes('/sync/receipts/')) { lookup = true; return response({ reason_code: 'RESOURCE_NOT_FOUND', message: '尚无回执' }, 404) } if (lookup && path.endsWith('/records/allocation-record')) return response({ record: { record_id: 'allocation-record', organization_id: company }, payload, revision: 2, allowed_actions: ['CORRECT'] }); return previous(path, init) }
  const form = await openAllocationCorrection(); await waitFor(() => expect(form.getByLabelText('领料来源')).toHaveValue('original')); fireEvent.change(form.getByLabelText('更正／撤销原因'), { target: { value: '核对原命令' } }); fireEvent.click(form.getByRole('button', { name: '提交完整记录更正' })); fireEvent.click(await form.findByRole('button', { name: '用原操作重试' })); await waitFor(() => expect(sent).toHaveLength(2)); expect(sent[1]).toEqual(sent[0]); await screen.findByText(/已记录/)
})


it('强制重挂工作台后从原回执恢复普通作业，不重复提交', async () => {
  let original: Record<string, unknown> | undefined
  const receiptPaths: string[] = []
  handle = (path, init) => {
    if (path.endsWith('/production/events') && init.method === 'POST') {
      expect(original).toBeUndefined()
      original = JSON.parse(String(init.body))
      return response({ reason_code: 'HTTP_503', message: '结果未知' }, 503)
    }
    if (path.includes('/sync/receipts/')) {
      receiptPaths.push(path)
      return response({ record_id: 'feed-original', revision: 1, effect_status: 'POSTED', review_status: 'PENDING' })
    }
  }
  const form = await feed()
  fireEvent.change(form.getByLabelText('领料来源'), { target: { value: 'issue:issue-direct' } })
  fireEvent.change(form.getByLabelText('实际投喂（公斤）'), { target: { value: '5' } })
  fireEvent.click(form.getByRole('button', { name: '记录实际投喂' }))
  await form.findByRole('button', { name: '用原操作重试' })
  expect(original?.event_type).toBe('FEED')
  cleanup()
  render(<FarmWorkspace />)
  await screen.findByRole('option', { name: '操作验收公司' })
  fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } })
  expect(receiptPaths).toEqual([])
  fireEvent.click(await screen.findByRole('button', { name: '核对原操作回执' }))
  await screen.findByText(/已记录，正式生效/)
  expect(receiptPaths).toHaveLength(1)
  expect(receiptPaths[0]).toContain('/sync/receipts/' + original?.client_command_id)
  expect(screen.queryByRole('button', { name: '继续本次保存' })).not.toBeInTheDocument()
  expect(posts).toHaveLength(0)
})

it('本机不能保留待核对命令时不发送作业，输入仍可重试', async () => {
  const form = await feed()
  fireEvent.change(form.getByLabelText('领料来源'), { target: { value: 'issue:issue-direct' } })
  fireEvent.change(form.getByLabelText('实际投喂（公斤）'), { target: { value: '5' } })
  const original = Storage.prototype.setItem
  const failStore = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key, value) {
    if (key.startsWith('farm:ordinary-pending:')) throw new DOMException('quota', 'QuotaExceededError')
    original.call(this, key, value)
  })
  try {
    fireEvent.click(form.getByRole('button', { name: '记录实际投喂' }))
    await form.findByText(/本机暂无法保留原操作/)
    expect(posts).toHaveLength(0)
    expect(form.getByLabelText('实际投喂（公斤）')).toHaveValue('5')
  } finally {
    failStore.mockRestore()
  }
  fireEvent.click(form.getByRole('button', { name: '记录实际投喂' }))
  await waitFor(() => expect(posts).toHaveLength(1))
})
