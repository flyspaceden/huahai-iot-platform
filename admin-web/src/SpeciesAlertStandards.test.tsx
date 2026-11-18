import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { FarmRequestError, type FarmClient } from './api/farm'
import { CompanySpeciesAlertStandards, PondSpeciesAlertStandards } from './SpeciesAlertStandards'
import PondAlertRules from './PondAlertRules'
import { announceSpeciesAlertChange } from './speciesAlertEvents'
import type { PondAlertSettings } from './pondAlertTypes'
import { compareAlertBounds, validAlertBound, type PondSpeciesProtection, type SpeciesAlertCatalog, type SpeciesAlertStandard } from './speciesAlertTypes'

const species = [{ species_id: 'fish-a', name: '草鱼' }, { species_id: 'fish-b', name: '鲈鱼' }]
const metrics = [{ code: 41206, label: '溶氧', unit: 'mg/L' }, { code: 41207, label: '亚硝酸盐', unit: 'mg/L' }]
const standards: SpeciesAlertStandard[] = [
  { standard_id: 'stage-a', species_id: 'fish-a', species_name: '草鱼', stage_name: '鱼苗', version: 1, limits: [{ metric_code: 41206, lower: '4', upper: null }] },
  { standard_id: 'stage-b', species_id: 'fish-a', species_name: '草鱼', stage_name: '成鱼', version: 1, limits: [{ metric_code: 41206, lower: '5', upper: null }] },
  { standard_id: 'stage-c', species_id: 'fish-b', species_name: '鲈鱼', stage_name: '鱼苗', version: 1, limits: [{ metric_code: 41207, lower: null, upper: '0.1' }] },
]
const unitOptions = [{ unit_id: 'pond-a', station_id: 'base-a', code: '34', name: '34号塘', base_name: '甲基地' }]
const catalog: SpeciesAlertCatalog = { unit_options: unitOptions, version: 3, standards, species_options: species, metric_options: metrics, permissions: { can_manage_standards: true, can_manage_species: true } }
it('公司配置历史的NONE明确显示无需复核，不冒充未知复核状态', async () => {
  const request = vi.fn(async (path: string) => path.endsWith('/history') ? { items: [{ record_id: 'configuration', version: 3, changed_at: '2026-11-08T12:00:00Z', reason: '本地标准配置', review_state: 'NONE', standards }] } : catalog)
  const client = { request, organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient
  render(<CompanySpeciesAlertStandards client={client} company="company-a" canManage />)
  fireEvent.click(await screen.findByText('查看版本历史'))
  expect(await screen.findByText(/本地标准配置.*无需复核/)).toBeVisible()
  expect(screen.queryByText(/复核状态待核对/)).not.toBeInTheDocument()
})
const pond: PondSpeciesProtection = {
  unit_id: 'pond-a', cycle_id: 'cycle-a', version: 2, current_protection: [
    { entry_id: 'source-a', species_id: 'fish-a', species_name: '草鱼', source_record_id: 'record-a', source_label: '10月1日放苗', arrival_at: '2026-10-01T00:00:00Z', standard_id: 'stage-a', stage_name: '鱼苗', standard_version: 1, active: true, origin: 'PRODUCTION' },
    { entry_id: 'source-b', species_id: 'fish-a', species_name: '草鱼', source_record_id: 'record-b', source_label: '10月3日补苗', arrival_at: '2026-10-03T00:00:00Z', standard_id: 'stage-b', stage_name: '成鱼', standard_version: 1, active: true, origin: 'PRODUCTION' },
  ], standard_catalog: standards, species_options: species, metric_options: metrics, effective_ranges: [{ metric_code: 41206, label: '溶氧', unit: 'mg/L', lower: '5', upper: null, state: 'COMPLETE', lower_basis: [{ species_name: '草鱼', stage_name: '成鱼', standard_id: 'stage-b' }], upper_basis: [] }], missing: [], conflicts: [], permissions: catalog.permissions, review_state: 'PENDING',
}
const units = [{ unit_id: 'pond-a', name: '34号塘', unit_type: 'POND' }, { unit_id: 'coop', name: '鸡舍', unit_type: 'COOP' }]
const clientFor = (request: ReturnType<typeof vi.fn>) => ({ request, organizationPath: (company: string, path: string) => `/organizations/${company}${path}` }) as unknown as FarmClient
const pondClientFor = (request: ReturnType<typeof vi.fn>) => clientFor(vi.fn((path, ...args) => path.endsWith('/species-alert-standards') ? Promise.resolve(catalog) : request(path, ...args)))
async function choosePond() { await screen.findByRole('option', { name: '甲基地 · 34号塘' }); await waitFor(() => expect(screen.getByRole('combobox', { name: '鱼种标准塘口' })).toBeEnabled()); fireEvent.change(screen.getByRole('combobox', { name: '鱼种标准塘口' }), { target: { value: 'pond-a' } }); await screen.findByRole('button', { name: '手动添加塘内鱼种' }) }
const protectionReply = (initial: PondSpeciesProtection, body: Record<string, unknown>) => ({ ...initial, version: Number(body.expected_version) + 1, current_protection: initial.current_protection.map(row => ({ ...row, ...(body.entries as PondSpeciesProtection['current_protection']).find(entry => entry.entry_id === row.entry_id), active_intent: undefined })) })
it('只改已停止来源的阶段明确提交KEEP，不把既有false或旧intent当本次人工停用', async () => {
  const initial = { ...pond, current_protection: pond.current_protection.map((row, index) => ({ ...row, active: index !== 0, active_intent: 'DEACTIVATE' as const })) }
  const request = vi.fn().mockResolvedValueOnce(initial).mockImplementationOnce(async (_path, _method, body) => protectionReply(initial, body))
  render(<PondSpeciesAlertStandards client={pondClientFor(request)} company="company-a" units={units} canManage />); await choosePond()
  fireEvent.change(screen.getByRole('combobox', { name: '来源1生长阶段' }), { target: { value: 'stage-b' } }); fireEvent.change(screen.getByRole('textbox', { name: '塘内鱼种维护原因' }), { target: { value: '仅更新来源阶段' } }); fireEvent.click(screen.getByRole('button', { name: '保存塘内鱼种与阶段' }))
  expect(await screen.findByText('本塘鱼种与阶段已保存。')).toBeVisible(); expect(request.mock.calls[1][2].entries[0]).toMatchObject({ active: false, active_intent: null, standard_id: 'stage-b' }); expect(request.mock.calls[1][2].entries[1]).toHaveProperty('active_intent', null)
})
it.each([true, false])('实际切换来源开关才提交对应意图，改阶段保留本次意图，保存后不沿用：$0', async active => {
  const initial = { ...pond, current_protection: pond.current_protection.map(row => ({ ...row, active })) }
  const request = vi.fn().mockResolvedValueOnce(initial).mockImplementation(async (_path, _method, body) => protectionReply(initial, body))
  render(<PondSpeciesAlertStandards client={pondClientFor(request)} company="company-a" units={units} canManage />); await choosePond()
  fireEvent.click(screen.getByRole('checkbox', { name: '来源1仍在塘内' })); fireEvent.change(screen.getByRole('combobox', { name: '来源1生长阶段' }), { target: { value: 'stage-b' } }); fireEvent.change(screen.getByRole('textbox', { name: '塘内鱼种维护原因' }), { target: { value: '明确核对本来源是否仍在塘' } }); fireEvent.click(screen.getByRole('button', { name: '保存塘内鱼种与阶段' }))
  await screen.findByText('本塘鱼种与阶段已保存。'); const first = request.mock.calls[1][2]
  expect(first.entries[0]).toMatchObject({ active: !active, active_intent: active ? 'DEACTIVATE' : 'ACTIVATE' }); expect(first.entries[1]).toHaveProperty('active_intent', null)
  fireEvent.change(await screen.findByRole('textbox', { name: '塘内鱼种维护原因' }), { target: { value: '新编辑只修改维护原因' } }); fireEvent.click(screen.getByRole('button', { name: '保存塘内鱼种与阶段' })); await waitFor(() => expect(request).toHaveBeenCalledTimes(3))
  expect(request.mock.calls[2][2].entries.every((entry: { active_intent: unknown }) => entry.active_intent === null)).toBe(true); expect(request.mock.calls[2][2].client_command_id).not.toBe(first.client_command_id)
})
it('来源保护保存结果未知仍冻结同一个body和命令，不重建开关意图且回执无需回显意图', async () => {
  const request = vi.fn().mockResolvedValueOnce(pond).mockRejectedValueOnce(new FarmRequestError('NETWORK_UNAVAILABLE', '网络中断')).mockImplementationOnce(async (_path, _method, body) => protectionReply(pond, body))
  render(<PondSpeciesAlertStandards client={pondClientFor(request)} company="company-a" units={units} canManage />); await choosePond()
  fireEvent.click(screen.getByRole('checkbox', { name: '来源1仍在塘内' })); fireEvent.change(screen.getByRole('textbox', { name: '塘内鱼种维护原因' }), { target: { value: '原操作保留本次停用意图' } }); fireEvent.click(screen.getByRole('button', { name: '保存塘内鱼种与阶段' }))
  const retry = await screen.findByRole('button', { name: '用原操作重试塘内鱼种' }), first = structuredClone(request.mock.calls[1][2]); expect(screen.getByRole('checkbox', { name: '来源1仍在塘内' })).toBeDisabled(); expect(first.entries[0]).toHaveProperty('active_intent', 'DEACTIVATE')
  fireEvent.click(retry); await screen.findByText('本塘鱼种与阶段已保存。'); expect(request.mock.calls[2][2]).toEqual(first)
})
it('保护边界按精确十进制比较与校验，不能把不同低位数当同一回执', () => {
  expect(compareAlertBounds('999999999999999999.000000000001', '999999999999999999.000000000002')).toBe(-1)
  expect(compareAlertBounds('-0.000000000001', '0')).toBe(-1); expect(compareAlertBounds('6.0', '6')).toBe(0)
  expect(validAlertBound('1e3')).toBe(false); expect(validAlertBound(' 4 ')).toBe(false)
})

it('公司标准按鱼种阶段编辑，整份CAS提交不夹带行版本，保存回执接受等价十进制', async () => {
  const request = vi.fn().mockResolvedValueOnce(catalog).mockImplementationOnce(async (_path, _method, body) => ({ ...catalog, version: 4, standards: body.standards.map((item: SpeciesAlertStandard) => ({ ...item, version: 2, species_name: '草鱼', limits: item.limits.map(limit => ({ ...limit, lower: limit.lower === '6.0' ? '6' : limit.lower })) })) }))
  render(<CompanySpeciesAlertStandards client={clientFor(request)} company="company-a" canManage />)
  const lower = await screen.findByRole('spinbutton', { name: '标准1指标1最低要求' })
  fireEvent.change(lower, { target: { value: '6.0' } }); fireEvent.change(screen.getByRole('textbox', { name: '公司标准设置原因' }), { target: { value: '更新鱼苗保护要求' } }); fireEvent.click(screen.getByRole('button', { name: '保存公司鱼种标准' }))
  expect(await screen.findByText('公司鱼种标准已保存，引用塘口已更新。')).toBeVisible()
  expect(request.mock.calls[1][2]).toMatchObject({ expected_version: 3, client_command_id: expect.any(String), reason: '更新鱼苗保护要求', standards: [{ standard_id: 'stage-a', species_id: 'fish-a', stage_name: '鱼苗', limits: [{ lower: '6.0', upper: null, metric_code: 41206 }] }, expect.anything(), expect.anything()] })
  expect(request.mock.calls[1][2].standards[0]).not.toHaveProperty('version'); expect(request.mock.calls[1][2].standards[0]).not.toHaveProperty('species_name')
})
it('新增标准不预填阈值；缺边界、重复阶段和缺原因均不发送写操作', async () => {
  const request = vi.fn().mockResolvedValue({ ...catalog, standards: [] })
  render(<CompanySpeciesAlertStandards client={clientFor(request)} company="company-a" canManage />)
  fireEvent.click(await screen.findByRole('button', { name: '新增鱼种阶段' })); fireEvent.change(screen.getByRole('combobox', { name: '标准1鱼种' }), { target: { value: 'fish-a' } }); fireEvent.change(screen.getByRole('textbox', { name: '标准1生长阶段' }), { target: { value: '鱼苗' } }); fireEvent.click(screen.getByRole('button', { name: '添加指标' }))
  expect(screen.getByRole('spinbutton', { name: '标准1指标1最低要求' })).toHaveValue(null)
  fireEvent.change(screen.getByRole('textbox', { name: '公司标准设置原因' }), { target: { value: '新增' } }); fireEvent.click(screen.getByRole('button', { name: '保存公司鱼种标准' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('至少填写一个有效上下限'); expect(request).toHaveBeenCalledTimes(1)
})
it('只读与服务端写能力分别约束编辑，不以原预警权限开放保存', async () => {
  const request = vi.fn().mockResolvedValue({ ...catalog, permissions: { ...catalog.permissions, can_manage_standards: false } })
  render(<CompanySpeciesAlertStandards client={clientFor(request)} company="company-a" canManage />)
  expect(await screen.findByRole('button', { name: '新增鱼种阶段' })).toBeDisabled(); expect(screen.queryByRole('button', { name: '保存公司鱼种标准' })).not.toBeInTheDocument(); expect(screen.queryByText('查看版本历史')).not.toBeInTheDocument()
})
it('塘标准查看账号不读取管理历史，保留保护范围和来源查看', async () => {
  const request = vi.fn().mockResolvedValue({ ...pond, permissions: { ...pond.permissions, can_manage_species: false } })
  render(<PondSpeciesAlertStandards client={pondClientFor(request)} company="company-a" units={units} canManage={false} />); await choosePond()
  expect(screen.getByRole('cell', { name: '不低于 5' })).toBeVisible(); expect(screen.getByText('10月1日放苗')).toBeVisible(); expect(screen.queryByText('查看版本历史')).not.toBeInTheDocument(); expect(request).toHaveBeenCalledTimes(1)
})
it('仅鱼种阶段配置权限通过必要塘目录选择塘口和来源阶段，不读取生产或结构目录', async () => {
  const metadata = [{ unit_id: 'pond-a', station_id: 'base-a', code: '34', name: '34号塘', base_name: '甲基地' }]
  const request = vi.fn().mockImplementation(async path => {
    if (path.endsWith('/species-alert-standards')) return { ...catalog, unit_options: metadata, permissions: { can_manage_standards: false, can_manage_species: true } }
    if (path.endsWith('/species-alerts')) return pond
    if (path.endsWith('/species-stage-changes')) return { unit_id: 'pond-a', version: 2, sources: pond.current_protection.map(source => ({ ...source, actual_stage: { resolution: 'ACTUAL_TIME_REQUIRED' }, changes: [] })), permissions: { can_manage_species: true } }
    throw Error('不得读取无关资料：' + path)
  })
  render(<PondSpeciesAlertStandards client={clientFor(request)} company="company-a" units={[]} canManage />)
  expect(await screen.findByRole('option', { name: '甲基地 · 34号塘' })).toBeVisible()
  expect(screen.queryByText('10月1日放苗')).not.toBeInTheDocument()
  await choosePond(); fireEvent.click(screen.getByText('查看或补记实际阶段变化'))
  expect((await screen.findAllByRole('button', { name: '记录阶段变化' }))[0]).toBeEnabled()
  expect(request.mock.calls.map(call => call[0])).toEqual(['/organizations/company-a/species-alert-standards', '/organizations/company-a/units/pond-a/species-alerts', '/organizations/company-a/units/pond-a/species-stage-changes'])
  expect(request.mock.calls.every(call => call[1] === 'GET')).toBe(true)
})
it('配置塘目录损坏不回退已有结构目录或读取塘事实，撤权后清空目录', async () => {
  const request = vi.fn().mockResolvedValueOnce({ ...catalog, unit_options: [{ unit_id: 'pond-a', name: '残缺塘目录' }] }).mockResolvedValueOnce({ ...catalog, unit_options: [{ unit_id: 'pond-a', station_id: 'base-a', code: '34', name: '34号塘', base_name: '甲基地' }] })
  render(<PondSpeciesAlertStandards client={clientFor(request)} company="company-a" units={[{ unit_id: 'cached-other', name: '陈旧目录塘', unit_type: 'POND' }]} canManage />)
  expect(await screen.findByRole('alert')).toHaveTextContent('未完整读取')
  expect(screen.queryByRole('option', { name: /残缺塘|陈旧目录塘/ })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '重新读取塘目录' }))
  expect(await screen.findByRole('option', { name: '甲基地 · 34号塘' })).toBeVisible()
  await act(async () => window.dispatchEvent(new Event('huahai-permissions-changed')))
  expect(screen.queryByRole('option', { name: '甲基地 · 34号塘' })).not.toBeInTheDocument()
  expect(screen.getByRole('combobox', { name: '鱼种标准塘口' })).toBeDisabled()
  expect(request).toHaveBeenCalledTimes(2)
})
it('公司标准版本冲突锁定保存且允许重新读取', async () => {
  const request = vi.fn().mockResolvedValueOnce(catalog).mockRejectedValueOnce(new FarmRequestError('VERSION_CONFLICT', '版本冲突')).mockResolvedValueOnce({ ...catalog, version: 4 })
  render(<CompanySpeciesAlertStandards client={clientFor(request)} company="company-a" canManage />)
  fireEvent.change(await screen.findByRole('textbox', { name: '公司标准设置原因' }), { target: { value: '核对标准' } }); fireEvent.click(screen.getByRole('button', { name: '保存公司鱼种标准' }))
  expect(await screen.findByText('标准已被他人修改，请重新读取后核对。')).toBeVisible(); expect(screen.getByRole('button', { name: '保存公司鱼种标准' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '重新读取公司标准' })); expect(await screen.findByRole('button', { name: '保存公司鱼种标准' })).toBeEnabled()
})
it.each(['network', 'receipt'])('公司标准%s结果未知锁定输入，原命令重试，不误报成功', async kind => {
  const request = vi.fn().mockResolvedValueOnce(catalog)
  if (kind === 'network') request.mockRejectedValueOnce(new FarmRequestError('NETWORK_UNAVAILABLE', '网络中断'))
  else request.mockResolvedValueOnce({ ...catalog, version: 4, standards: [] })
  request.mockResolvedValueOnce({ ...catalog, version: 4 })
  render(<CompanySpeciesAlertStandards client={clientFor(request)} company="company-a" canManage />)
  fireEvent.change(await screen.findByRole('textbox', { name: '公司标准设置原因' }), { target: { value: '核对标准' } }); fireEvent.click(screen.getByRole('button', { name: '保存公司鱼种标准' }))
  const retry = await screen.findByRole('button', { name: '用原操作重试公司标准' }); expect(screen.getByRole('textbox', { name: '标准1生长阶段' })).toBeDisabled(); expect(screen.queryByText('公司鱼种标准已保存，引用塘口已更新。')).not.toBeInTheDocument()
  fireEvent.click(retry); expect(await screen.findByText('公司鱼种标准已保存，引用塘口已更新。')).toBeVisible(); expect(request.mock.calls[1][2]).toEqual(request.mock.calls[2][2])
})
it('公司切换与权限失效阻止迟到目录回显', async () => {
  let finish!: (value: SpeciesAlertCatalog) => void
  const request = vi.fn().mockImplementationOnce(() => new Promise(resolve => { finish = resolve })).mockResolvedValueOnce({ ...catalog, standards: [] }), client = clientFor(request)
  const view = render(<CompanySpeciesAlertStandards client={client} company="company-a" canManage />)
  view.rerender(<CompanySpeciesAlertStandards client={client} company="company-b" canManage />)
  await act(async () => finish(catalog)); expect(await screen.findByText('尚未设置鱼种标准。')).toBeVisible(); expect(screen.queryByDisplayValue('鱼苗')).not.toBeInTheDocument()
  await act(async () => window.dispatchEvent(new Event('huahai-permissions-changed')))
  expect(screen.queryByRole('button', { name: '新增鱼种阶段' })).not.toBeInTheDocument(); expect(screen.getByRole('button', { name: '重新读取公司标准' })).toBeDisabled()
})
it('塘内同鱼种多个来源各自选阶段，不修改自动来源鱼种；保存仅提交受控字段', async () => {
  const request = vi.fn().mockResolvedValueOnce(pond).mockImplementationOnce(async (_path, _method, body) => ({ ...pond, version: 3, current_protection: pond.current_protection.map(item => ({ ...item, ...body.entries.find((row: { entry_id: string }) => row.entry_id === item.entry_id) })) }))
  render(<PondSpeciesAlertStandards client={pondClientFor(request)} company="company-a" units={units} canManage />); await choosePond()
  expect(screen.queryByRole('option', { name: '鸡舍' })).not.toBeInTheDocument(); expect(screen.getByRole('combobox', { name: '来源1鱼种' })).toBeDisabled(); expect(screen.getByRole('combobox', { name: '来源1生长阶段' })).toHaveValue('stage-a'); expect(screen.getByRole('combobox', { name: '来源2生长阶段' })).toHaveValue('stage-b')
  fireEvent.change(screen.getByRole('combobox', { name: '来源1生长阶段' }), { target: { value: 'stage-b' } }); fireEvent.click(screen.getByRole('checkbox', { name: '来源2仍在塘内' })); fireEvent.change(screen.getByRole('textbox', { name: '塘内鱼种维护原因' }), { target: { value: '首批已长成，第二来源已捕完' } }); fireEvent.click(screen.getByRole('button', { name: '保存塘内鱼种与阶段' }))
  expect(await screen.findByText('本塘鱼种与阶段已保存。')).toBeVisible()
  expect(request.mock.calls[1][2]).toMatchObject({ expected_version: 2, entries: [{ entry_id: 'source-a', species_id: 'fish-a', standard_id: 'stage-b', active: true }, { entry_id: 'source-b', species_id: 'fish-a', standard_id: 'stage-b', active: false }] })
  expect(request.mock.calls[1][2].entries[0]).not.toHaveProperty('source_record_id'); expect(request.mock.calls[1][2].entries[0]).not.toHaveProperty('stage_name')
})
it('目录已删除的本塘原阶段引用可原样停用或随其它来源维护保留，不复活旧阈值', async () => {
  const historical = { ...pond, standard_catalog: standards.filter(item => item.standard_id !== 'stage-a'), current_protection: pond.current_protection.map(entry => entry.entry_id === 'source-a' ? { ...entry, stage_name: null, standard_version: null } : entry), missing: [{ code: 'STAGE_STANDARD_MISSING', message: '原来源阶段标准已移除' }] }
  const request = vi.fn().mockResolvedValueOnce(historical).mockImplementationOnce(async (_path, _method, body) => ({ ...historical, version: 3, effective_ranges: [], missing: [{ code: 'STAGE_STANDARD_MISSING', message: '第二来源阶段未设置' }], current_protection: historical.current_protection.map(entry => ({ ...entry, ...body.entries.find((item: { entry_id: string }) => item.entry_id === entry.entry_id), stage_name: null, standard_version: null })) }))
  render(<PondSpeciesAlertStandards client={pondClientFor(request)} company="company-a" units={units} canManage />); await choosePond()
  expect(screen.getByRole('combobox', { name: '来源1生长阶段' })).toHaveValue('stage-a'); expect(screen.getByRole('option', { name: '原阶段（标准待核对）' })).toHaveValue('stage-a')
  fireEvent.click(screen.getByRole('checkbox', { name: '来源1仍在塘内' })); fireEvent.change(screen.getByRole('combobox', { name: '来源2生长阶段' }), { target: { value: '' } }); fireEvent.change(screen.getByRole('textbox', { name: '塘内鱼种维护原因' }), { target: { value: '原来源已无，另一来源阶段待补' } }); fireEvent.click(screen.getByRole('button', { name: '保存塘内鱼种与阶段' }))
  expect(await screen.findByText('本塘鱼种与阶段已保存。')).toBeVisible(); expect(request.mock.calls[1][2].entries).toEqual([{ entry_id: 'source-a', species_id: 'fish-a', standard_id: 'stage-a', active: false, active_intent: 'DEACTIVATE' }, { entry_id: 'source-b', species_id: 'fish-a', standard_id: null, active: true, active_intent: null }]); expect(await screen.findByText('第二来源阶段未设置')).toBeVisible(); expect(screen.queryByRole('cell', { name: '不低于 5' })).not.toBeInTheDocument()
})
it('人工添加鱼种可选本鱼种阶段，缺失与冲突并列展示，不能出现已齐', async () => {
  const incomplete = { ...pond, missing: [{ code: 'MISSING', message: '鲈鱼阶段未设置' }], conflicts: [{ code: 'CONFLICT', message: '水温没有共同范围' }], effective_ranges: [{ ...pond.effective_ranges[0], state: 'CONFLICT' }] }
  const request = vi.fn().mockResolvedValue(incomplete)
  render(<PondSpeciesAlertStandards client={pondClientFor(request)} company="company-a" units={units} canManage />); await choosePond()
  expect(screen.getByText('鲈鱼阶段未设置')).toBeVisible(); expect(screen.getByText('水温没有共同范围')).toBeVisible(); expect(screen.queryByText('当前保护标准已齐')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '手动添加塘内鱼种' })); fireEvent.change(screen.getByRole('combobox', { name: '来源3鱼种' }), { target: { value: 'fish-b' } }); const select = screen.getByRole('combobox', { name: '来源3生长阶段' }); expect(within(select).getByRole('option', { name: '鱼苗' })).toHaveValue('stage-c'); expect(within(select).queryByRole('option', { name: '成鱼' })).not.toBeInTheDocument()
})
it.each(['empty', 'incomplete'])('保护范围%s不能显示标准已齐，即使摘要事项列表为空', async mode => {
  const response = mode === 'empty' ? { ...pond, current_protection: [], effective_ranges: [] } : { ...pond, effective_ranges: [{ ...pond.effective_ranges[0], state: 'INCOMPLETE' }] }
  const request = vi.fn().mockResolvedValue(response)
  render(<PondSpeciesAlertStandards client={pondClientFor(request)} company="company-a" units={units} canManage />); await choosePond()
  expect(screen.queryByText('当前保护标准已齐')).not.toBeInTheDocument(); expect(screen.getAllByText('标准未齐').length).toBeGreaterThan(0)
})
it('塘内保存403清空保护资料，迟到保存不能重现旧塘数据', async () => {
  let finish!: (value: PondSpeciesProtection) => void
  const request = vi.fn().mockResolvedValueOnce(pond).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  render(<PondSpeciesAlertStandards client={pondClientFor(request)} company="company-a" units={units} canManage />); await choosePond()
  fireEvent.change(screen.getByRole('textbox', { name: '塘内鱼种维护原因' }), { target: { value: '切阶段' } }); fireEvent.click(screen.getByRole('button', { name: '保存塘内鱼种与阶段' }))
  await act(async () => window.dispatchEvent(new Event('huahai-permissions-changed'))); await act(async () => finish({ ...pond, version: 3 }))
  expect(screen.queryByText('本塘鱼种与阶段已保存。')).not.toBeInTheDocument(); expect(screen.queryByText('10月1日放苗')).not.toBeInTheDocument(); expect(screen.getByRole('combobox', { name: '鱼种标准塘口' })).toBeDisabled()
})
it('历史按需读取并显示阶段快照、原因和复核，不请求写接口', async () => {
  const request = vi.fn().mockResolvedValueOnce(pond).mockResolvedValueOnce({ items: [{ version: 2, current_protection: pond.current_protection, changed_at: '2026-10-20T00:00:00Z', changed_by: '负责人', reason: '调整本塘阶段', review_state: 'VERIFIED', record_id: 'history-record' }] })
  render(<PondSpeciesAlertStandards client={pondClientFor(request)} company="company-a" units={units} canManage />); await choosePond()
  expect(request).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByText('查看版本历史')); expect(await screen.findByText(/调整本塘阶段/)).toBeVisible(); expect(screen.getByText('草鱼 / 鱼苗 / 在塘 / 10月1日放苗')).toBeVisible(); expect(request.mock.calls[1][0]).toBe('/organizations/company-a/units/pond-a/species-alerts/history'); expect(screen.getByRole('button', { name: '保存塘内鱼种与阶段' })).toBeVisible()
})
it('公司历史中的各阈值标明指标名称和单位', async () => {
  const request = vi.fn().mockResolvedValueOnce(catalog).mockResolvedValueOnce({ items: [{ version: 3, standards: [standards[0]], changed_at: '2026-10-20T00:00:00Z', changed_by: '负责人', reason: '专业资料确认', review_state: 'VERIFIED', record_id: 'standard-history' }] })
  render(<CompanySpeciesAlertStandards client={clientFor(request)} company="company-a" canManage />)
  fireEvent.click(await screen.findByText('查看版本历史')); expect(await screen.findByText('草鱼 / 鱼苗：溶氧：不低于 4 mg/L')).toBeVisible()
})
it.each([401, 403])('历史读取%s清空主编辑资料和写入口，外部更新不能重新打开失权视图', async status => {
  const request = vi.fn().mockResolvedValueOnce(catalog).mockRejectedValueOnce(new FarmRequestError('SCOPE_FORBIDDEN', '权限已取消', status))
  render(<CompanySpeciesAlertStandards client={clientFor(request)} company="company-a" canManage />)
  fireEvent.click(await screen.findByText('查看版本历史')); expect(await screen.findByRole('alert')).toBeVisible()
  expect(screen.queryByRole('button', { name: '保存公司鱼种标准' })).not.toBeInTheDocument(); expect(screen.queryByRole('spinbutton', { name: '标准1指标1最低要求' })).not.toBeInTheDocument()
  await act(async () => announceSpeciesAlertChange({ company: 'company-a', kind: 'STANDARDS', source: 'other' })); expect(request).toHaveBeenCalledTimes(2)
})
it('历史多个版本共用记录ID时仍分别显示，已有标准鱼种固定、新标准可选择', async () => {
  const request = vi.fn().mockResolvedValueOnce(catalog).mockResolvedValueOnce({ items: [2, 3].map(version => ({ version, standards: [standards[0]], changed_at: '2026-10-20T00:00:00Z', changed_by: '负责人', reason: '原因' + version, review_state: 'VERIFIED', record_id: 'same-record' })) })
  render(<CompanySpeciesAlertStandards client={clientFor(request)} company="company-a" canManage />)
  expect(await screen.findByRole('combobox', { name: '标准1鱼种' })).toBeDisabled(); fireEvent.click(screen.getByRole('button', { name: '新增鱼种阶段' })); expect(screen.getByRole('combobox', { name: '标准4鱼种' })).toBeEnabled()
  fireEvent.click(screen.getByText('查看版本历史')); expect(await screen.findByText(/原因2/)).toBeVisible(); expect(screen.getByText(/原因3/)).toBeVisible()
})
function linkedScene() {
  const formal = { rule_id: 'formal', metric_code: 41206, enabled: true, lower: '5', upper: null, recovery_lower: null, recovery_upper: null, severity: 'WARNING' as const, sustain_seconds: 10, recovery_seconds: 20, stale_after_seconds: 180 }
  let currentPond = structuredClone(pond), currentRules: PondAlertSettings = { unit_id: 'pond-a', version: 1, rules: [formal], base_rules: [{ ...formal, rule_id: 'manual', lower: null }], notification_policy: { mode: 'DISABLED', recipient_user_ids: [], repeat_seconds: null }, metric_options: metrics, channels: { screen: 'AVAILABLE', miniapp: 'CONFIGURATION_REQUIRED' }, protection_summary: { state: 'COMPLETE', missing: [], conflicts: [], effective_ranges: pond.effective_ranges } }
  const request = vi.fn(async (path: string, method = 'GET', body?: Record<string, unknown>) => {
    if (path.endsWith('/species-alert-standards')) {
      if (method === 'PUT') {
        const submitted = body!.standards as SpeciesAlertStandard[]
        currentPond = { ...currentPond, effective_ranges: [{ ...pond.effective_ranges[0], lower: '6' }] }
        currentRules = { ...currentRules, rules: [{ ...formal, lower: '6' }], protection_summary: { ...currentRules.protection_summary!, effective_ranges: currentPond.effective_ranges } }
        return { ...catalog, version: 4, standards: submitted.map(item => ({ ...item, species_name: species.find(option => option.species_id === item.species_id)!.name, version: 2 })) }
      }
      return catalog
    }
    if (path.endsWith('/species-alerts')) {
      if (method === 'PUT') {
        const submitted = body!.entries as Array<{ entry_id: string }>
        currentPond = { ...currentPond, version: 3, current_protection: currentPond.current_protection.map(entry => ({ ...entry, ...submitted.find(row => row.entry_id === entry.entry_id) })) }
        currentRules = { ...currentRules, rules: [{ ...formal, lower: '7' }] }
      }
      return currentPond
    }
    if (path.endsWith('/alert-rules')) return currentRules
    throw new Error('unexpected request ' + path)
  })
  const client = clientFor(request)
  render(<><CompanySpeciesAlertStandards client={client} company="company-a" canManage /><PondSpeciesAlertStandards client={client} company="company-a" units={units} canManage /><PondAlertRules client={client} company="company-a" units={units} canConfigure /></>)
  return { request }
}
async function chooseLinkedPond() { await choosePond(); fireEvent.change(screen.getByRole('combobox', { name: '规则塘口' }), { target: { value: 'pond-a' } }); await screen.findByRole('button', { name: '添加指标规则' }) }
async function publishLinkedStandard() { fireEvent.change(screen.getByRole('spinbutton', { name: '标准1指标1最低要求' }), { target: { value: '6' } }); fireEvent.change(screen.getByRole('textbox', { name: '公司标准设置原因' }), { target: { value: '公司标准更新' } }); fireEvent.click(screen.getByRole('button', { name: '保存公司鱼种标准' })); await screen.findByText('公司鱼种标准已保存，引用塘口已更新。') }
it('公司标准发布后，已选塘口保护范围和真实执行界限自动重读', async () => {
  const { request } = linkedScene(); await chooseLinkedPond(); await publishLinkedStandard()
  const pondPanel = within(screen.getByRole('region', { name: '塘内鱼种与预警标准' })), rulesPanel = within(screen.getByRole('region', { name: '塘口预警规则' }))
  expect(await pondPanel.findByRole('cell', { name: '不低于 6' })).toBeVisible(); expect(await rulesPanel.findByRole('cell', { name: '低于 6' })).toBeVisible()
  expect(request.mock.calls.filter(([path, method]) => path.endsWith('/species-alerts') && method === 'GET')).toHaveLength(2); expect(request.mock.calls.filter(([path, method]) => path.endsWith('/alert-rules') && method === 'GET')).toHaveLength(2)
})
it('外部公司或其他塘更新不刷新；同公司发布时保留塘阶段和规则草稿、禁提交并撤下旧执行值', async () => {
  const { request } = linkedScene(); await chooseLinkedPond()
  await act(async () => { announceSpeciesAlertChange({ company: 'company-b', kind: 'STANDARDS', source: 'other' }); announceSpeciesAlertChange({ company: 'company-a', unitId: 'pond-b', kind: 'PROTECTION', source: 'other' }) })
  expect(request.mock.calls.filter(([path]) => path.endsWith('/species-alerts'))).toHaveLength(1)
  fireEvent.change(screen.getByRole('combobox', { name: '来源1生长阶段' }), { target: { value: 'stage-b' } }); fireEvent.change(screen.getByRole('spinbutton', { name: '规则1异常下限' }), { target: { value: '7' } }); await publishLinkedStandard()
  expect(screen.getByRole('combobox', { name: '来源1生长阶段' })).toHaveValue('stage-b'); expect(screen.getByRole('spinbutton', { name: '规则1异常下限' })).toHaveValue(7)
  expect(screen.getByRole('button', { name: '保存塘内鱼种与阶段' })).toBeDisabled(); expect(screen.getByRole('button', { name: '保存本塘预警规则' })).toBeDisabled(); expect(screen.queryByRole('table', { name: '当前执行界限' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '放弃草稿并重新读取本塘标准' })).toBeEnabled(); expect(screen.getByRole('button', { name: '放弃草稿并重新读取规则' })).toBeEnabled()
  expect(screen.getAllByText('标准已更新，请重新读取核对。你的未保存输入已保留。')).toHaveLength(2)
  expect(request.mock.calls.filter(([path]) => path.endsWith('/species-alerts'))).toHaveLength(1)
})
it('塘内阶段保存后使本塘执行规则重读，不刷新无关公司主数据', async () => {
  const { request } = linkedScene(); await chooseLinkedPond(); const catalogReads = request.mock.calls.filter(([path]) => path.endsWith('/species-alert-standards')).length
  fireEvent.change(screen.getByRole('combobox', { name: '来源1生长阶段' }), { target: { value: 'stage-b' } }); fireEvent.change(screen.getByRole('textbox', { name: '塘内鱼种维护原因' }), { target: { value: '长成成鱼' } }); fireEvent.click(screen.getByRole('button', { name: '保存塘内鱼种与阶段' }))
  expect(await screen.findByText('本塘鱼种与阶段已保存。')).toBeVisible(); expect(await screen.findByRole('cell', { name: '低于 7' })).toBeVisible()
  await waitFor(() => expect(request.mock.calls.filter(([path, method]) => path.endsWith('/alert-rules') && method === 'GET')).toHaveLength(2)); expect(request.mock.calls.filter(([path]) => path.endsWith('/species-alert-standards'))).toHaveLength(catalogReads)
})
