import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ProtocolWorkspace from './ProtocolWorkspace'
import type { AdminSnapshot } from './types'
const { adminApi } = vi.hoisted(() => ({ adminApi: { mode: 'api', read: vi.fn(), mutate: vi.fn() } }))
vi.mock('./api', () => ({ adminApi }))
const metric = { code: 41201, version_no: 7, effective: true, direction_domain: 'STATION_REPORT', name: '水温', unit: '℃', value_type: 'NUMBER', recommended_interval_seconds: 600, display_interval_seconds: 60, valid_min: 0, valid_max: 50, allowed_station_types: ['AQUACULTURE'], registry_status: 'ACTIVE', protocol_version: '2.1', metadata: { note: '保留规则' }, source_document_ref: '水质协议第2章', compatibility_plan: '设备兼容' }
const detail = { request_id: 'change-1', action: 'CHANGE', code: 41201, status: 'PENDING_REVIEW', version: 3, base_version: 7, payload_hash: 'a'.repeat(64), object_hash: 'b'.repeat(64), scope_hash: 'c'.repeat(64), proposed_version: metric }
const data = { protocolMetrics: [{ code: '41201', name: '水温', unit: '℃' }], protocolChanges: [{ id: 'change-1', title: '水温修改', rawStatus: 'PENDING_REVIEW' }], moduleAvailability: { protocol: true } } as unknown as AdminSnapshot
function renderPage(roles = ['REVIEWER'], snapshot = data) { return render(<ProtocolWorkspace data={snapshot} roles={roles} onRefresh={vi.fn()} />) }
describe('协议目录交互', () => {
  it('基地类型只作为推荐场景，不声称限制采集', async () => {
    renderPage()
    expect(screen.getByText(/基地类别和推荐场景不限制传感器采集/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '修改指标' }))
    expect(await screen.findByText('推荐基地类型（仅场景说明，不限制传感器采集）')).toBeInTheDocument()
  })
  beforeEach(() => { adminApi.read.mockReset(); adminApi.mutate.mockReset(); adminApi.read.mockImplementation((path: string) => Promise.resolve(path.includes('/versions') ? [metric] : detail)); adminApi.mutate.mockResolvedValue({}); adminApi.mode = 'api' })
  afterEach(() => { cleanup(); vi.restoreAllMocks() })
  it('修改使用服务端唯一生效版本，不让人填写基线，保留附加规则', async () => {
    renderPage(); fireEvent.click(screen.getByRole('button', { name: '修改指标' }))
    expect(await screen.findByDisplayValue('水温')).toBeInTheDocument()
    expect(adminApi.read).toHaveBeenCalledWith('/metrics/41201/versions?limit=200')
    expect(screen.queryByLabelText('基线版本')).not.toBeInTheDocument()
    fireEvent.change(screen.getByLabelText(/^指标名称/), { target: { value: '池塘水温' } })
    fireEvent.click(screen.getByLabelText('已核对权威资料及现有设备影响，本次不执行数据库结构变更'))
    fireEvent.click(screen.getByRole('button', { name: '提交指标变更审批' }))
    await waitFor(() => expect(adminApi.mutate).toHaveBeenCalledOnce())
    expect(adminApi.mutate.mock.calls[0][2]).toMatchObject({ action: 'CHANGE', code: 41201, base_version: 7, name: '池塘水温', metadata: { note: '保留规则' }, allowed_station_types: ['AQUACULTURE'], schema_change_required: false })
  })
  it('没有唯一有效版本或历史分页不完整时禁止提交', async () => {
    adminApi.read.mockResolvedValueOnce(Array.from({ length: 200 }, () => metric))
    renderPage(); fireEvent.click(screen.getByRole('button', { name: '修改指标' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('无法核实唯一生效版本')
    expect(screen.queryByRole('button', { name: '提交指标变更审批' })).not.toBeInTheDocument()
  })
  it('新增先核实不存在才绑定base0，编码和权威资料均由人据实提供', async () => {
    adminApi.read.mockResolvedValueOnce([])
    renderPage(); fireEvent.click(screen.getByRole('button', { name: '依据协议新增指标' }))
    expect(screen.getByLabelText('协议指标编码')).toHaveValue('')
    fireEvent.change(screen.getByLabelText('协议指标编码'), { target: { value: '41215' } })
    fireEvent.click(screen.getByRole('button', { name: '核验编码与基线' }))
    await screen.findByLabelText(/^指标名称/)
    fireEvent.change(screen.getByLabelText(/^指标名称/), { target: { value: '资料确认的指标' } })
    fireEvent.change(screen.getByLabelText(/^值类型/), { target: { value: 'NUMBER' } })
    fireEvent.change(screen.getByLabelText(/^目录状态/), { target: { value: 'PENDING_CONFIRMATION' } })
    fireEvent.change(screen.getByLabelText(/^权威协议版本/), { target: { value: '2.1' } })
    fireEvent.change(screen.getByLabelText(/^权威资料引用/), { target: { value: '协议正文第5章' } })
    fireEvent.click(screen.getByLabelText('水产养殖'))
    fireEvent.click(screen.getByLabelText('已核对权威资料及现有设备影响，本次不执行数据库结构变更'))
    fireEvent.click(screen.getByRole('button', { name: '提交指标变更审批' }))
    await waitFor(() => expect(adminApi.mutate).toHaveBeenCalledOnce())
    expect(adminApi.mutate.mock.calls[0][2]).toMatchObject({ action: 'ADD', base_version: 0, direction_domain: 'STATION_REPORT', allowed_station_types: ['AQUACULTURE'], source_document_ref: '协议正文第5章' })
  })
  it('审核绑定详情所有哈希、基线和If-Match版本，不暴露hash输入', async () => {
    renderPage(); fireEvent.click(screen.getByRole('button', { name: '查看变更' }))
    await screen.findByRole('button', { name: '提交协议审核' })
    expect(screen.queryByDisplayValue(detail.payload_hash)).not.toBeInTheDocument()
    expect(screen.getByText('600秒')).toBeInTheDocument()
    fireEvent.click(screen.getByLabelText('已核对冻结内容、资料与变更影响'))
    fireEvent.click(screen.getByRole('button', { name: '提交协议审核' }))
    await waitFor(() => expect(adminApi.mutate).toHaveBeenCalledWith('/metric-change-requests/change-1/review', 'POST', { version: 3, payload_hash: detail.payload_hash, object_hash: detail.object_hash, scope_hash: detail.scope_hash, base_version: 7, decision: 'APPROVED' }, { version: 3, idempotencyKey: expect.any(String) }))
  })
  it('应用只限超管，未知状态和缺哈希均禁止处理', async () => {
    adminApi.read.mockResolvedValue({ ...detail, status: 'APPROVED' })
    const view = renderPage(); fireEvent.click(screen.getByRole('button', { name: '查看变更' })); await screen.findByText('修改指标：水温')
    expect(screen.queryByRole('button', { name: '应用协议目录变更' })).not.toBeInTheDocument()
    view.rerender(<ProtocolWorkspace data={data} roles={['PLATFORM_SUPER_ADMIN']} onRefresh={vi.fn()} />)
    expect(screen.getByRole('button', { name: '应用协议目录变更' })).toBeInTheDocument()
    adminApi.read.mockResolvedValueOnce({ ...detail, payload_hash: '' })
    fireEvent.click(screen.getByRole('button', { name: '重新读取申请' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('校验信息不完整')
    expect(screen.queryByRole('button', { name: '提交协议审核' })).not.toBeInTheDocument()
    adminApi.read.mockResolvedValueOnce({ ...detail, status: 'UNKNOWN_STATUS' })
    fireEvent.click(screen.getByRole('button', { name: '重新读取申请' }))
    await screen.findByText('状态待核验')
    expect(screen.queryByRole('button', { name: '提交协议审核' })).not.toBeInTheDocument()
  })
  it('网络不确定写入后锁定决定，重读失败不得解锁', async () => {
    adminApi.mutate.mockRejectedValueOnce({ reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' })
    renderPage(); fireEvent.click(screen.getByRole('button', { name: '查看变更' })); await screen.findByRole('button', { name: '提交协议审核' })
    fireEvent.click(screen.getByLabelText('已核对冻结内容、资料与变更影响')); fireEvent.click(screen.getByRole('button', { name: '提交协议审核' }))
    await screen.findByText(/上次操作未确认/)
    expect(screen.queryByLabelText('协议审核决定')).not.toBeInTheDocument()
    adminApi.read.mockRejectedValueOnce({ reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' })
    fireEvent.click(screen.getByRole('button', { name: '重新读取申请' }))
    await screen.findByText('无法读取完整申请详情，不能审批，请重试。')
    expect(screen.queryByRole('button', { name: '提交协议审核' })).not.toBeInTheDocument()
    expect(adminApi.mutate).toHaveBeenCalledOnce()
  })
  it('目录范围移除记录时关闭抽屉并忽略旧异步详情', async () => {
    let done!: (value: typeof detail) => void
    adminApi.read.mockImplementationOnce(() => new Promise(resolve => { done = resolve }))
    const view = renderPage(); fireEvent.click(screen.getByRole('button', { name: '查看变更' }))
    view.rerender(<ProtocolWorkspace data={{ ...data, protocolChanges: [] }} roles={['REVIEWER']} onRefresh={vi.fn()} />)
    await act(async () => done(detail))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })
  it('停用锁定原指标属性并固定DEPRECATED，不能更改编码', async () => {
    renderPage(); fireEvent.click(screen.getByRole('button', { name: '停用指标' }))
    expect(await screen.findByLabelText(/^指标名称/)).toBeDisabled()
    expect(screen.getByLabelText('协议指标编码')).toBeDisabled()
    fireEvent.click(screen.getByLabelText('已核对权威资料及现有设备影响，本次不执行数据库结构变更'))
    fireEvent.click(screen.getByRole('button', { name: '提交指标变更审批' }))
    await waitFor(() => expect(adminApi.mutate).toHaveBeenCalledOnce())
    expect(adminApi.mutate.mock.calls[0][2]).toMatchObject({ action: 'DEPRECATE', registry_status: 'DEPRECATED', code: 41201, base_version: 7 })
  })
  it('新增4码用结构化五字段登记口径，只提交审批而不自动应用', async () => {
    adminApi.read.mockResolvedValueOnce([])
    renderPage(); fireEvent.click(screen.getByRole('button', { name: '依据协议新增指标' })); fireEvent.change(screen.getByLabelText('协议指标编码'), { target: { value: '41255' } }); fireEvent.click(screen.getByRole('button', { name: '核验编码与基线' })); await screen.findByLabelText(/^指标名称/)
    expect(screen.getByText('当前未具备受支持的数值采集适配，仅登记档案，不可执行。')).toBeVisible()
    for (const [label, value] of [['指标名称', '专库合成数值'], ['计量单位', 'synthetic-unit'], ['值类型', 'NUMBER'], ['目录状态', 'PENDING_CONFIRMATION'], ['权威协议版本', '2.1'], ['权威资料引用（文档名称、章节或链接）', 'synthetic:catalog-review']]) fireEvent.change(screen.getByLabelText(new RegExp('^' + label)), { target: { value } })
    fireEvent.click(screen.getByLabelText('登记数值采集与预警口径')); fireEvent.change(screen.getByLabelText(/^测量对象/), { target: { value: 'SYNTHETIC_ONLY' } }); fireEvent.change(screen.getByLabelText(/^计量基准/), { target: { value: 'SYNTHETIC_BASIS' } }); fireEvent.change(screen.getByLabelText(/^数据来源/), { target: { value: 'WATER' } }); fireEvent.change(screen.getByLabelText(/^采集协议与解码/), { target: { value: 'V2_NUMERIC' } })
    fireEvent.click(screen.getByLabelText('已核对权威资料及现有设备影响，本次不执行数据库结构变更')); fireEvent.click(screen.getByRole('button', { name: '提交指标变更审批' })); await waitFor(() => expect(adminApi.mutate).toHaveBeenCalledOnce())
    expect(adminApi.mutate.mock.calls[0][2]).toMatchObject({ action: 'ADD', base_version: 0, metadata: { execution_contract: { measurement_object: 'SYNTHETIC_ONLY', measurement_basis: 'SYNTHETIC_BASIS', source_family: 'WATER', wire_schema: 'HH-MQTT-v2', decoder: 'MODBUS_RTU_NUMERIC_V1' } } }); expect(Object.keys(adminApi.mutate.mock.calls[0][2].metadata.execution_contract)).toHaveLength(5); expect(adminApi.mutate.mock.calls[0][0]).toBe('/metric-change-requests')
  })
  it('修改保留原单位类型和无口径旧档案，不能就地补计量含义', async () => {
    renderPage(); fireEvent.click(screen.getByRole('button', { name: '修改指标' })); await screen.findByDisplayValue('水温')
    expect(screen.getByLabelText('计量单位')).toBeDisabled(); expect(screen.getByLabelText(/^值类型/)).toBeDisabled(); expect(screen.getByLabelText('登记数值采集与预警口径')).toBeDisabled(); expect(screen.getByLabelText('登记数值采集与预警口径')).not.toBeChecked(); expect(screen.queryByLabelText(/^测量对象/)).not.toBeInTheDocument()
    expect(screen.getByLabelText(/^指标名称/)).not.toBeDisabled(); expect(screen.getByLabelText('建议采样间隔（秒）')).not.toBeDisabled()
  })
  it('已有五字段逐项只读并原样提交，其他元数据不丢失', async () => {
    const contract = { measurement_object: '合成测量对象', measurement_basis: '合成计量基准', source_family: 'WATER', wire_schema: 'HH-MQTT-v2', decoder: 'MODBUS_RTU_NUMERIC_V1' }
    adminApi.read.mockResolvedValueOnce([{ ...metric, metadata: { note: '保留规则', execution_contract: contract } }])
    renderPage(); fireEvent.click(screen.getByRole('button', { name: '修改指标' })); expect(await screen.findByDisplayValue('合成测量对象')).toBeDisabled(); expect(screen.getByLabelText(/^计量基准/)).toBeDisabled(); expect(screen.getByLabelText(/^数据来源/)).toBeDisabled(); expect(screen.getByLabelText(/^采集协议与解码/)).toBeDisabled()
    fireEvent.change(screen.getByLabelText(/^指标名称/), { target: { value: '新展示名称' } }); fireEvent.click(screen.getByLabelText('已核对权威资料及现有设备影响，本次不执行数据库结构变更')); fireEvent.click(screen.getByRole('button', { name: '提交指标变更审批' })); await waitFor(() => expect(adminApi.mutate).toHaveBeenCalledOnce()); expect(adminApi.mutate.mock.calls[0][2]).toMatchObject({ unit: '℃', value_type: 'NUMBER', name: '新展示名称', metadata: { note: '保留规则', execution_contract: contract } })
  })
  it('显示或控制编码沿旧登记流程，不出现数值采集口径设置', async () => {
    adminApi.read.mockResolvedValueOnce([])
    renderPage(); fireEvent.click(screen.getByRole('button', { name: '依据协议新增指标' })); fireEvent.change(screen.getByLabelText('协议指标编码'), { target: { value: '31255' } }); fireEvent.click(screen.getByRole('button', { name: '核验编码与基线' })); await screen.findByLabelText(/^指标名称/); expect(screen.queryByLabelText('登记数值采集与预警口径')).not.toBeInTheDocument(); expect(screen.getByLabelText('计量单位')).not.toBeDisabled()
  })
  it('已有未适配协议明确不可执行，修改展示名不会悄悄转成当前解码', async () => {
    const contract = { measurement_object: '合成对象', measurement_basis: '合成基准', source_family: 'WATER', wire_schema: 'FUTURE_PROTOCOL', decoder: 'MODBUS_RTU_NUMERIC_V1' }
    adminApi.read.mockResolvedValueOnce([{ ...metric, metadata: { execution_contract: contract } }])
    renderPage(); fireEvent.click(screen.getByRole('button', { name: '修改指标' })); expect(await screen.findByText('已有协议解码（当前未适配）')).toBeInTheDocument(); expect(screen.getByLabelText(/^采集协议与解码/)).toHaveValue('UNSUPPORTED'); expect(screen.getByText('当前未具备受支持的数值采集适配，仅登记档案，不可执行。')).toBeVisible()
    fireEvent.change(screen.getByLabelText(/^指标名称/), { target: { value: '更新展示名' } }); fireEvent.click(screen.getByLabelText('已核对权威资料及现有设备影响，本次不执行数据库结构变更')); fireEvent.click(screen.getByRole('button', { name: '提交指标变更审批' })); await waitFor(() => expect(adminApi.mutate).toHaveBeenCalledOnce()); expect(adminApi.mutate.mock.calls[0][2].metadata.execution_contract).toEqual(contract)
  })
  it('不能核实旧口径完整结构时不开放编辑提交', async () => {
    adminApi.read.mockResolvedValueOnce([{ ...metric, metadata: { execution_contract: { measurement_object: '缺字段' } } }])
    renderPage(); fireEvent.click(screen.getByRole('button', { name: '修改指标' })); expect(await screen.findByRole('alert')).toHaveTextContent('无法核实唯一生效版本'); expect(screen.queryByRole('button', { name: '提交指标变更审批' })).not.toBeInTheDocument(); expect(adminApi.mutate).not.toHaveBeenCalled()
  })
  it('非4编码修改仍保留原单位类型兼容流程，不按新数值合同解释旧metadata', async () => {
    const controls = { ...data, protocolMetrics: [{ code: '31255', name: '合成控制档案', unit: 'old-unit' }] } as unknown as AdminSnapshot
    adminApi.read.mockResolvedValueOnce([{ ...metric, code: 31255, direction_domain: 'CONTROL', unit: 'old-unit', metadata: { execution_contract: { legacy_domain_setting: true } } }])
    renderPage(['REVIEWER'], controls); fireEvent.click(screen.getByRole('button', { name: '修改指标' })); await screen.findByDisplayValue('old-unit'); expect(screen.getByLabelText('计量单位')).not.toBeDisabled(); expect(screen.getByLabelText(/^值类型/)).not.toBeDisabled(); expect(screen.queryByLabelText('登记数值采集与预警口径')).not.toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('计量单位'), { target: { value: 'new-unit' } }); fireEvent.change(screen.getByLabelText(/^值类型/), { target: { value: 'STRING' } }); fireEvent.click(screen.getByLabelText('已核对权威资料及现有设备影响，本次不执行数据库结构变更')); fireEvent.click(screen.getByRole('button', { name: '提交指标变更审批' })); await waitFor(() => expect(adminApi.mutate).toHaveBeenCalledOnce()); expect(adminApi.mutate.mock.calls[0][2]).toMatchObject({ code: 31255, unit: 'new-unit', value_type: 'STRING', metadata: { execution_contract: { legacy_domain_setting: true } } })
  })
})
