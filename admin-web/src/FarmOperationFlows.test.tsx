import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import FarmWorkspace from './FarmWorkspace'

vi.mock('./FarmFiles', () => ({ default: ({ onUploaded, disabled }: { onUploaded: (file: unknown) => void; disabled?: boolean }) => <div><button type="button" disabled={disabled} onClick={() => onUploaded({ asset_id: 'image-a', name: '照片甲.jpg', content_type: 'image/jpeg' })}>选择照片甲</button><button type="button" disabled={disabled} onClick={() => onUploaded({ asset_id: 'image-b', name: '照片乙.jpg', content_type: 'image/jpeg' })}>选择照片乙</button></div> }))
const company = 'flow-company'
const unit = (id: string) => ({ unit_id: id, name: id === 'pond-a' ? '1号塘' : '2号塘', station_id: 'base', station_name: '海湾基地', group_id: 'group', group_name: '一组', unit_type: 'POND', status: 'ACTIVE', business_timezone: 'Asia/Shanghai' })
const permissions = ['production.read', 'production.stock', 'production.supplement', 'photos.read', 'photos.submit', 'templates.read', 'templates.publish', 'formulas.configure', 'records.review', 'records.correct', 'records.void', 'members.read', 'members.permission_manage', 'members.update', 'members.scope_manage', 'members.responsibility_manage', 'members.join_review']
const bootstrap = { organization: { organization_id: company, name: '连续操作验收公司' }, member: { user_id: 'actor', role_code: 'COMPANY_ADMIN', scope_mode: 'ALL_COMPANY', is_company_permission_owner: true, is_reviewer: true, permissions }, stations: [{ station_id: 'base', name: '海湾基地' }], groups: [{ group_id: 'group', station_id: 'base', name: '一组' }], units: [unit('pond-a'), unit('pond-b')], species: [{ species_id: 'fish', name: '草鱼' }], templates: [{ template_id: 'template', name: '养殖记录', organization_id: company, current_version: 2 }], warehouses: [], feed_products: [], feed_lots: [], permission_catalog: [{ code: 'inventory.issue', label: '仓库饲料 · 领料', group: 'inventory', delegable: true }], capabilities: {}, business_timezones: { base: 'Asia/Shanghai' } }
const json = (value: unknown, status = 200) => new Response(JSON.stringify(status < 400 ? { data: value } : { error: value }), { status, headers: { 'Content-Type': 'application/json' } })
const page = (items: unknown[]) => json({ items, has_more: false, next_cursor: null })
const member = () => ({ membership_id: 'worker', organization_id: company, user_id: 'worker-user', display_name: '王师傅', role_code: role, status: 'ACTIVE', scope_mode: 'SCOPED', version: memberVersion })
const cycle = (id: string, unitId: string, state = 'OPEN') => ({ cycle_id: id, unit_id: unitId, station_id: 'base', state, opened_at: '2026-10-01T00:00:00Z', closed_at: state === 'CLOSED' ? '2026-10-10T00:00:00Z' : null })
const batch = { batch_id: 'batch-old', station_id: 'base', species_id: 'fish', species: '草鱼', batch_code: 'FARM-readable123', start_date: '2026-09-01', end_date: '2026-09-30', status: 'COMPLETED' }
let role: string, memberVersion: number, reviewStatus: string, templateVersion: number, scopes: Record<string, unknown>[]
let writes: Array<{ path: string; body: Record<string, unknown> }>, custom: (path: string, init: RequestInit) => Response | Promise<Response> | undefined
beforeEach(() => {
  role = 'FARMER'; memberVersion = 1; reviewStatus = 'PENDING'; templateVersion = 2; scopes = []; writes = []; custom = () => undefined
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    const override = custom(path, init); if (override) return override
    const base = path.split('?')[0]
    if (path.endsWith('/auth/session/bootstrap')) return json({ csrf_token: 'test-only' })
    if (base.endsWith('/me/companies')) return page([{ organization_id: company, name: '连续操作验收公司' }])
    if (path.endsWith('/auth/company-context')) return json({ access_token: 'test-only' })
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) return json({ ...bootstrap, templates: [{ ...bootstrap.templates[0], current_version: templateVersion }] })
    if (init.method && !['GET', 'HEAD'].includes(init.method)) writes.push({ path, body: JSON.parse(String(init.body)) })
    if (base.endsWith('/production/supplement-unit-options')) return page([unit('pond-a'), unit('pond-b')])
    if (base.endsWith('/production/supplement-options')) { const id = new URL(path, 'http://127.0.0.1').searchParams.get('unit_id')!; return json({ unit_id: id, cycles: [cycle(id + '-old', id, 'CLOSED'), cycle(id + '-current', id)], items: [batch], has_more: false, next_cursor: null }) }
    if (base.endsWith('/species-alert-standards')) return json({ version: 1, standards: [], species_options: [{ species_id: 'fish', name: '草鱼' }], metric_options: [], permissions: {} })
    if (base.endsWith('/templates')) return page([{ ...bootstrap.templates[0], current_version: templateVersion }])
    if (base.endsWith('/templates/template/versions')) {
      if (init.method === 'POST') { templateVersion++; return json({ template_id: 'template', version: templateVersion }) }
      return page([{ template_id: 'template', version: templateVersion, fields: [{ key: 'note', label: '现场备注', value_type: 'STRING', unit: null, required: false }], sections: [], required_attachments: 0 }])
    }
    if (base.endsWith('/photos') && init.method === 'POST') return json({ photo_id: 'photo-' + writes.length, revision: 1 })
    if (base.endsWith('/members')) return page([member()])
    if (base.endsWith('/members/worker')) { if (init.method === 'PATCH') { memberVersion++; role = String(JSON.parse(String(init.body)).role_code) } return json(member()) }
    if (base.endsWith('/members/worker/scopes')) { if (init.method === 'PUT') { scopes = JSON.parse(String(init.body)).scopes; memberVersion++; return json({ membership_id: 'worker', version: memberVersion, scopes }) } return page(scopes) }
    if (base.endsWith('/members/worker/permissions')) { if (init.method === 'PUT') { memberVersion++; return json({ membership_id: 'worker', version: memberVersion, grants: JSON.parse(String(init.body)).grants, effective_permissions: ['inventory.issue'] }) } return json({ membership_id: 'worker', version: memberVersion, grants: [], effective_permissions: [] }) }
    if (base.endsWith('/permission-resources')) return json({ stations: [], groups: [], units: [], warehouses: [] })
    if (base.endsWith('/responsibility-resources')) return json({ units: bootstrap.units, members: [{ membership_id: 'worker', user_id: 'worker-user', display_name: '王师傅' }] })
    if (base.endsWith('/members/worker/responsibilities')) return json({ membership_id: 'worker', version: 0, unit_ids: [] })
    if (base.endsWith('/join-requests')) return page([{ request_id: 'join', user_id: 'worker-user', display_name: '王师傅', status: 'PENDING', version: 1 }])
    if (base.endsWith('/join-requests/join/decision')) return json({ request_id: 'join', user_id: 'worker-user', status: 'APPROVED', membership_id: 'worker', version: 2 })
    if (base.endsWith('/review-queue')) return page(reviewStatus === 'PENDING' ? [{ record_id: 'record', record_kind: 'OBSERVATION', revision: 1, review_status: reviewStatus }] : [])
    if (base.endsWith('/records/record')) return json({ record: { record_id: 'record', record_kind: 'OBSERVATION', original_author_name: '其他员工' }, current_revision: { occurred_at: '2026-10-23T10:00:00Z' }, revision: 1, review_status: reviewStatus, allowed_actions: ['CORRECT', 'VOID'], payload: { event_type: 'OBSERVATION', unit_id: 'pond-a', occurred_at: '2026-10-23T10:00:00Z', note: '' }, production_lines: [{ unit_id: 'pond-a' }] })
    if (base.endsWith('/records/record/reviews')) { reviewStatus = JSON.parse(String(init.body)).decision; return json({ record_id: 'record', revision: 1, review_status: reviewStatus, review_id: 'review' }) }
    if (base.endsWith('/production/events') && init.method === 'POST') return json({ record_id: 'new-event', revision: 1, effect_status: 'POSTED', review_status: 'PENDING' })
    return page([])
  }))
})
afterEach(() => vi.unstubAllGlobals())
async function start() { render(<FarmWorkspace />); await screen.findByRole('option', { name: '连续操作验收公司' }); fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } }); await screen.findByRole('navigation', { name: '生产管理分区' }) }
async function openMember() { fireEvent.click(screen.getByRole('button', { name: '公司与成员' })); fireEvent.click(await within(screen.getByRole('region', { name: '公司成员' })).findByRole('button', { name: '查看详情' })); return within(await screen.findByRole('dialog', { name: '成员设置：王师傅' })) }

it('模板从列表直接行式编辑，未保存防误离开，明确放弃后仍可继续操作', async () => {
  await start(); fireEvent.click(screen.getByRole('button', { name: '物种与模板' })); fireEvent.click(await within(screen.getByRole('region', { name: '物种字段模板' })).findByRole('button', { name: '查看详情' })); fireEvent.click(await screen.findByRole('button', { name: '保存模板新版本' })); const name = await screen.findByLabelText('字段1名称'); fireEvent.change(name, { target: { value: '巡塘，备注' } }); await waitFor(() => expect(screen.getByLabelText('当前公司')).toBeDisabled()); fireEvent.keyDown(document, { key: 'Escape' }); expect(screen.getByLabelText('字段1名称')).toHaveValue('巡塘，备注'); fireEvent.click(screen.getByRole('button', { name: '放弃修改并关闭' })); await waitFor(() => expect(screen.queryByLabelText('字段1名称')).not.toBeInTheDocument()); expect(writes).toHaveLength(0); expect(screen.getByLabelText('当前公司')).toBeEnabled()
})

it('照片在同区登记，保存第一张后第二张的类别、原时间和备注都保留', async () => {
  await start(); fireEvent.click(screen.getByRole('button', { name: '照片管理' })); fireEvent.click(screen.getByRole('button', { name: '选择照片甲' })); fireEvent.click(screen.getByRole('button', { name: '选择照片乙' })); fireEvent.change(screen.getByLabelText('待登记照片'), { target: { value: 'image-b' } }); fireEvent.change(screen.getByLabelText('照片类别'), { target: { value: 'MORTALITY' } }); fireEvent.change(screen.getByLabelText('原拍摄时间'), { target: { value: '2026-10-23T08:10' } }); fireEvent.change(screen.getByLabelText('照片备注'), { target: { value: '保留第二张草稿' } }); fireEvent.change(screen.getByLabelText('待登记照片'), { target: { value: 'image-a' } }); fireEvent.change(screen.getByLabelText('照片类别'), { target: { value: 'NORMAL' } }); fireEvent.click(screen.getByRole('button', { name: '保存照片' })); await waitFor(() => expect(screen.getByLabelText('待登记照片')).toHaveValue('image-b')); expect(screen.getByLabelText('照片类别')).toHaveValue('MORTALITY'); expect(screen.getByLabelText('原拍摄时间')).toHaveValue('2026-10-23T08:10'); expect(screen.getByLabelText('照片备注')).toHaveValue('保留第二张草稿'); const photos = writes.filter(row => row.path.endsWith('/photos')); expect(photos).toHaveLength(1); expect(photos[0].body).toMatchObject({ asset_id: 'image-a', capture_kind: 'ALBUM', time_source: 'UNKNOWN' }); expect(photos[0].body).not.toHaveProperty('capture_at'); expect(screen.getByLabelText('当前公司')).toBeDisabled()
})

it('复核就在记录详情，未知时Esc、更正、撤销均不能丢原请求', async () => {
  let attempts = 0; const sent: unknown[] = []
  custom = (path, init) => path.endsWith('/records/record/reviews') && init.method === 'POST' ? (attempts++, sent.push(JSON.parse(String(init.body))), attempts === 1 ? json({ reason_code: 'SERVICE_UNAVAILABLE', message: '稍后核对' }, 503) : (reviewStatus = 'VERIFIED', json({ record_id: 'record', revision: 1, review_status: 'VERIFIED', review_id: 'review' }))) : undefined
  await start(); fireEvent.click(screen.getByRole('button', { name: '复核与差异' })); fireEvent.click(await within(screen.getByRole('region', { name: '待事后复核' })).findByRole('button', { name: '查看详情' })); const dialog = within(await screen.findByRole('dialog', { name: '作业详情与版本' })); fireEvent.change(dialog.getByLabelText('复核结论'), { target: { value: 'VERIFIED' } }); fireEvent.click(dialog.getByRole('button', { name: '提交事后复核' })); await dialog.findByRole('button', { name: '用原操作重试复核' }); fireEvent.keyDown(document, { key: 'Escape' }); expect(screen.getAllByRole('dialog')).toHaveLength(1); expect(dialog.getByRole('button', { name: '更正作业内容' })).toBeDisabled(); expect(dialog.getByRole('button', { name: '撤销记录' })).toBeDisabled(); fireEvent.click(dialog.getByRole('button', { name: '用原操作重试复核' })); await waitFor(() => expect(dialog.queryByRole('button', { name: '用原操作重试复核' })).not.toBeInTheDocument()); expect(sent[1]).toEqual(sent[0]); expect(screen.getAllByRole('dialog')).toHaveLength(1)
})

it('修改职责及资源范围后仍停在同一成员，后续保存带最新成员版本，不重复选人', async () => {
  await start(); let dialog = await openMember(); fireEvent.click(dialog.getByRole('button', { name: '保存成员职责' })); const roleDialog = within(await screen.findByRole('dialog', { name: '保存成员职责' })); fireEvent.change(roleDialog.getByLabelText('公司职责'), { target: { value: 'MANAGER' } }); fireEvent.click(roleDialog.getByRole('button', { name: '保存成员职责' })); dialog = within(await screen.findByRole('dialog', { name: '成员设置：王师傅' })); expect(dialog.getByText('生产管理员')).toBeVisible(); await waitFor(() => expect(dialog.getByRole('button', { name: '配置成员资源范围' })).toBeEnabled()); fireEvent.click(dialog.getByRole('button', { name: '配置成员资源范围' })); const scopeDialog = within(await screen.findByRole('dialog', { name: '资源范围：王师傅' }));
  // 已完整读取的空资源范围也允许明确保存。
  await scopeDialog.findByRole('button', { name: '保存成员资源范围' }); await waitFor(() => expect(scopeDialog.getByRole('button', { name: '保存成员资源范围' })).toBeEnabled()); fireEvent.click(scopeDialog.getByRole('button', { name: '保存成员资源范围' })); dialog = within(await screen.findByRole('dialog', { name: '成员设置：王师傅' })); expect(dialog.queryByLabelText('负责单元的公司成员')).not.toBeInTheDocument(); expect(writes.find(row => row.path.endsWith('/members/worker/scopes'))?.body.expected_version).toBe(2)
})

it('批准申请直接进入该成员设置，但不自动授功能、资源范围或负责塘', async () => {
  await start(); fireEvent.click(screen.getByRole('button', { name: '公司与成员' })); fireEvent.click(await within(screen.getByRole('region', { name: '加入申请' })).findByRole('button', { name: '查看详情' })); const dialog = within(await screen.findByRole('dialog', { name: '处理公司加入申请' })); fireEvent.change(dialog.getByLabelText('处理决定'), { target: { value: 'APPROVED' } }); fireEvent.change(dialog.getByLabelText('更正／撤销原因'), { target: { value: '核对后批准' } }); fireEvent.click(dialog.getByRole('button', { name: '处理公司加入申请' })); await screen.findByRole('dialog', { name: '成员设置：王师傅' }); expect(writes.filter(row => /\/(permissions|scopes|responsibilities)$/.test(row.path))).toHaveLength(0)
})

it('补苗从同基地授权批次选择，结束批次仍可用；不要求手填编号，允许按实际时间匹配轮次', async () => {
  await start(); fireEvent.click(screen.getByRole('button', { name: '批次与作业' })); fireEvent.click(screen.getByRole('button', { name: '记录生产作业' })); const dialog = within(screen.getByRole('dialog', { name: '记录生产作业' })); fireEvent.change(dialog.getByLabelText('作业类型'), { target: { value: 'SUPPLEMENT' } }); await dialog.findByRole('option', { name: '海湾基地 / 一组 / 1号塘' }); fireEvent.change(dialog.getByLabelText('补苗塘口'), { target: { value: 'pond-a' } }); await dialog.findByRole('option', { name: /草鱼.*2026-09-01.*已结束/ }); fireEvent.change(dialog.getByLabelText('对应原批次'), { target: { value: 'batch-old' } }); fireEvent.change(dialog.getByLabelText('数量'), { target: { value: '100' } }); fireEvent.click(dialog.getByRole('button', { name: '记录生产作业' })); await waitFor(() => expect(writes.some(row => row.path.endsWith('/production/events'))).toBe(true)); expect(writes.find(row => row.path.endsWith('/production/events'))?.body).toMatchObject({ event_type: 'SUPPLEMENT', unit_id: 'pond-a', batch_id: 'batch-old', count: '100', cycle_id: null })
})
