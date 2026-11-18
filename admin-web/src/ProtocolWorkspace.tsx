import Identifier from './Identifier'
import { usePermissionCheck } from './PermissionContext'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { adminApi } from './api'
import type { AdminSnapshot } from './types'
import { Button, Drawer, Checkbox, PageHeader, Pill, Select, Table, TextField, Textarea, Toolbar } from './design'
import { statusTone } from './statusTone'
import './governance.css'

type Action = 'ADD' | 'CHANGE' | 'DEPRECATE'
interface MetricVersion {
  code: number; version_no: number; effective: boolean; direction_domain: string; name: string; unit: string | null; value_type: string
  recommended_interval_seconds: number | null; display_interval_seconds: number | null; valid_min: number | null; valid_max: number | null
  allowed_station_types: string[]; registry_status: string; protocol_version: string; metadata: Record<string, unknown>; source_document_ref: string; compatibility_plan: string | null
}
interface MetricRequest { request_id: string; action: Action; code: number; status: string; version: number; base_version: number; payload_hash: string; object_hash: string; scope_hash: string; proposed_version: MetricVersion }
const stationTypes: Record<string, string> = { CROP: '种植', LIVESTOCK: '畜牧', POULTRY: '家禽', AQUACULTURE: '水产养殖', LAB: '实验室', MIXED: '综合农业' }
const valueTypes: Record<string, string> = { NUMBER: '数值', INTEGER: '整数', STRING: '文字', BOOLEAN: '是或否', JSON: '结构化内容' }
const registryStates: Record<string, string> = { ACTIVE: '生效', PENDING_CONFIRMATION: '待确认', TEST_ONLY: '仅用于测试', DEPRECATED: '已停用' }
const actionNames: Record<Action, string> = { ADD: '新增指标', CHANGE: '修改指标', DEPRECATE: '停用指标' }
const stateNames: Record<string, string> = { PENDING_REVIEW: '待审批', APPROVED: '已批准', REJECTED: '已拒绝', APPLIED: '已应用', DRAFT: '草稿', CANCELLED: '已取消', EXPIRED: '已过期' }
const direction = (code: string) => ({ '2': 'DISPLAY', '3': 'CONTROL', '4': 'STATION_REPORT', '6': 'TERMINAL_REPORT' }[code[0]])
const directionNames: Record<string, string> = { DISPLAY: '展示指标', CONTROL: '控制指标', STATION_REPORT: '基地上报', TERMINAL_REPORT: '终端上报' }
interface ExecutionContract { measurement_object: string; measurement_basis: string; source_family: string; wire_schema: string; decoder: string }
const executionKeys = ['measurement_object', 'measurement_basis', 'source_family', 'wire_schema', 'decoder'] as const
const sourceFamilies: Record<string, string> = { WATER: '水质实测', WEATHER_OBSERVED: '气象实测' }
function executionOf(value: unknown): ExecutionContract | null { if (!value || typeof value !== 'object' || Array.isArray(value)) return null; const contract = value as Record<string, unknown>; return Object.keys(contract).length === 5 && executionKeys.every(key => typeof contract[key] === 'string' && String(contract[key]).trim().length > 0 && String(contract[key]).length <= 200) ? contract as unknown as ExecutionContract : null }
function supportedExecution(value: ExecutionContract | null, unit: string | null | undefined, type: string | undefined) { return Boolean(value && unit?.trim() && type === 'NUMBER' && Object.hasOwn(sourceFamilies, value.source_family) && value.wire_schema === 'HH-MQTT-v2' && value.decoder === 'MODBUS_RTU_NUMERIC_V1') }
function codeOf(error: unknown) { return error && typeof error === 'object' && 'reasonCode' in error ? String(error.reasonCode) : error instanceof Error ? error.message : '' }
function sessionEnded(error: unknown) { if (/^AUTH_SESSION_/.test(codeOf(error))) { window.dispatchEvent(new Event('huahai-admin-session-ended')); return true } return false }
function errorText(error: unknown) { return ({ METRIC_BASE_VERSION_CHANGED: '目录版本已变化，请重新读取后核对并发起申请。', METRIC_SELF_REVIEW_FORBIDDEN: '申请人不能审核自己的申请，请由另一位审核人员处理。', METRIC_REVIEW_BINDING_MISMATCH: '申请内容或版本已变化，请重新读取详情。', METRIC_APPLICATION_BINDING_MISMATCH: '申请内容校验不一致，请重新读取详情。', ROLE_FORBIDDEN: '当前账号没有此操作权限。', METRIC_ALREADY_REGISTERED: '该编码已经登记，请选择已有指标修改。', METRIC_COMPATIBILITY_PLAN_REQUIRED: '此变更需要填写兼容性说明，说明对现有设备和历史数据的影响。', METRIC_SEMANTIC_CHANGE_REQUIRES_NEW_CODE: '单位、值类型或计量口径变更须另建编码，不能改写已有编码。', METRIC_EXECUTION_CONTRACT_INVALID: '采集口径须包含完整的测量对象、计量基准、来源与协议解码信息。', METRIC_RANGE_INVALID: '最小值不能大于最大值。', METRIC_DEBUG_DOMAIN_PRODUCTION_FORBIDDEN: '该编码属于测试保留范围，不能设置为正式生效。' }[codeOf(error)] ?? '操作未确认成功，请重新读取核验；不要重复提交或自行填写技术参数。') }
function validVersion(value: MetricVersion) { return value && Number.isInteger(value.version_no) && value.version_no >= 1 && Array.isArray(value.allowed_station_types) && value.metadata && typeof value.metadata === 'object' && !Array.isArray(value.metadata) }
function metadataText(value: unknown, depth = 0): string { if (depth > 4) return '内容层级较深，需进一步核对'; if (Array.isArray(value)) return value.map(item => metadataText(item, depth + 1)).join('、'); if (value && typeof value === 'object') return Object.entries(value).map(([key, item]) => /secret|password|token/i.test(key) ? '安全关联信息：由系统保管' : `${key}：${metadataText(item, depth + 1)}`).join('；'); return value == null ? '未设置' : value === true ? '是' : value === false ? '否' : String(value) }
function useAlive() { const alive = useRef(true); useEffect(() => { alive.current = true; return () => { alive.current = false } }, []); return alive }

export default function ProtocolWorkspace({ data, roles, onRefresh }: { data: AdminSnapshot; roles: string[]; onRefresh: () => void }) {
  const [search, setSearch] = useState(''), [page, setPage] = useState(0), [requestPage, setRequestPage] = useState(0)
  const [opened, setOpened] = useState<{ kind: 'editor'; action: Action; code?: string } | { kind: 'request'; id: string } | null>(null)
  const [notice, setNotice] = useState('')
  const permission = usePermissionCheck()
  const editable = adminApi.mode === 'api' && permission('/metric-change-requests', 'POST', roles.some(role => ['PLATFORM_SUPER_ADMIN', 'REVIEWER'].includes(role))) && data.moduleAvailability.protocol !== false
  useEffect(() => {
    if (data.moduleAvailability.protocol === false) { setOpened(null); return }
    if (opened?.kind === 'request' && !data.protocolChanges.some(item => item.id === opened.id)) setOpened(null)
    if (opened?.kind === 'editor' && opened.code && !data.protocolMetrics.some(item => item.code === opened.code)) setOpened(null)
  }, [data.protocolChanges, data.protocolMetrics, data.moduleAvailability.protocol, opened])
  const metrics = data.protocolMetrics.filter(item => `${item.code} ${item.name}`.toLowerCase().includes(search.toLowerCase()))
  const requests = data.protocolChanges.filter(item => `${item.title} ${stateNames[item.rawStatus ?? ''] ?? ''}`.toLowerCase().includes(search.toLowerCase()))
  const pageCount = Math.max(1, Math.ceil(metrics.length / 20)), rpCount = Math.max(1, Math.ceil(requests.length / 20))
  const activePage = Math.min(page, pageCount - 1), activeRequestPage = Math.min(requestPage, rpCount - 1)
  const metricRows = metrics.slice(activePage * 20, (activePage + 1) * 20), requestRows = requests.slice(activeRequestPage * 20, (activeRequestPage + 1) * 20)
  return <section className="workspace-block"><PageHeader title="协议指标与变更" description="指标编码依据正式协议登记，不由系统随意生成。变更仅更新受控目录，不执行数据库结构变更，也不直接下发设备命令。" />
    <p className="gov-note">基地类别和推荐场景不限制传感器采集；指标登记、单位、协议和权限校验仍保留。</p>
    {notice && <p role="status">{notice}</p>}
    <Toolbar end={editable && <Button variant="primary" onClick={() => setOpened({ kind: 'editor', action: 'ADD' })}>依据协议新增指标</Button>}><TextField label="搜索指标或变更" type="search" value={search} onChange={event => { setSearch(event.target.value); setPage(0); setRequestPage(0) }} placeholder="指标名称或编码" /></Toolbar>
    <Table caption="指标目录" rows={metricRows} rowKey="code" state={metricRows.length ? 'ready' : 'empty'} emptyText="没有符合条件的指标。" columns={[
      { key: 'name', title: '指标', minWidth: 200, render: item => item.name },
      { key: 'code', title: '编码', minWidth: 120, render: item => <Identifier value={String(item.code ?? '—')} /> },
      { key: 'unit', title: '单位', minWidth: 120, render: item => item.unit || '单位未登记' },
      { key: 'op', title: '操作', minWidth: 220, render: item => editable ? <div className="gov-actions"><Button size="sm" onClick={() => setOpened({ kind: 'editor', action: 'CHANGE', code: item.code })}>修改指标</Button><Button size="sm" onClick={() => setOpened({ kind: 'editor', action: 'DEPRECATE', code: item.code })}>停用指标</Button></div> : '只读' },
    ]} />
    {pageCount > 1 && <nav className="gov-pager" aria-label="指标目录分页"><Button size="sm" disabled={!activePage} onClick={() => setPage(activePage - 1)}>上一页</Button><span>第{activePage + 1}/{pageCount}页</span><Button size="sm" disabled={activePage + 1 === pageCount} onClick={() => setPage(activePage + 1)}>下一页</Button></nav>}
    <h2 className="gov-section-title">协议变更申请</h2>
    <Table caption="协议变更申请列表" rows={requestRows} rowKey="id" state={requestRows.length ? 'ready' : 'empty'} emptyText="没有符合条件的变更申请。" columns={[
      { key: 'title', title: '变更内容', minWidth: 260, render: item => item.title },
      { key: 'status', title: '状态', minWidth: 120, render: item => { const label = stateNames[item.rawStatus ?? ''] ?? '状态待核验'; return <Pill tone={statusTone(label)}>{label}</Pill> } },
      { key: 'op', title: '操作', width: 120, render: item => <Button size="sm" disabled={adminApi.mode !== 'api'} onClick={() => setOpened({ kind: 'request', id: item.id })}>查看变更</Button> },
    ]} />
    {rpCount > 1 && <nav className="gov-pager" aria-label="变更申请分页"><Button size="sm" disabled={!activeRequestPage} onClick={() => setRequestPage(activeRequestPage - 1)}>上一页</Button><span>第{activeRequestPage + 1}/{rpCount}页</span><Button size="sm" disabled={activeRequestPage + 1 === rpCount} onClick={() => setRequestPage(activeRequestPage + 1)}>下一页</Button></nav>}
    {opened?.kind === 'editor' && <MetricEditor key={`${opened.action}-${opened.code}`} action={opened.action} initialCode={opened.code} enabled={editable} onClose={() => setOpened(null)} onSaved={() => { setOpened(null); setNotice('指标变更已提交审批，尚未生效。'); onRefresh() }} />}
    {opened?.kind === 'request' && <MetricReview key={opened.id} id={opened.id} roles={roles} enabled={data.moduleAvailability.protocol !== false && adminApi.mode === 'api'} onClose={() => setOpened(null)} onSaved={() => { setNotice('操作已记录，请以重新读取的申请状态为准。'); onRefresh() }} />}
  </section>
}

function MetricEditor({ action, initialCode, enabled, onClose, onSaved }: { action: Action; initialCode?: string; enabled: boolean; onClose: () => void; onSaved: () => void }) {
  const alive = useAlive(), sequence = useRef(0), lock = useRef(false)
  const [code, setCode] = useState(initialCode ?? ''), [base, setBase] = useState<number | null>(null), [original, setOriginal] = useState<MetricVersion | null>(null)
  const [values, setValues] = useState<Record<string, string>>({}), [types, setTypes] = useState<string[]>([])
  const [busy, setBusy] = useState(false), [loading, setLoading] = useState(false), [error, setError] = useState(''), [dirty, setDirty] = useState(false), [uncertain, setUncertain] = useState(false)
  const [confirmed, setConfirmed] = useState(false)
  const [executionEnabled, setExecutionEnabled] = useState(false), [execution, setExecution] = useState<Partial<ExecutionContract>>({})
  const frozen = action === 'DEPRECATE'
  const change = (key: string, value: string) => { setValues(current => ({ ...current, [key]: value })); setDirty(true); setConfirmed(false) }
  async function verify(target: string) {
    if (lock.current || uncertain) return
    if (dirty && base !== null && !window.confirm('重新核验会重置本次未提交的输入，确定继续吗？')) return
    const serial = ++sequence.current; setBase(null); setOriginal(null); setError(''); setLoading(true); setConfirmed(false)
    try {
      if (!/^[2346]\d{4}$/.test(target)) throw new Error('INVALID_CODE')
      const versions = await adminApi.read<MetricVersion[]>(`/metrics/${target}/versions?limit=200`)
      if (!alive.current || serial !== sequence.current) return
      if (!Array.isArray(versions) || versions.length >= 200 || versions.some(item => item.code !== Number(target))) throw new Error('VERSION_UNAVAILABLE')
      if (action === 'ADD') {
        if (versions.length) throw new Error('ALREADY_EXISTS')
        setBase(0); setValues({ name: '', unit: '', value_type: '', registry_status: '', protocol_version: '', source_document_ref: '', compatibility_plan: '' }); setTypes([]); setExecutionEnabled(false); setExecution({})
      } else {
        const effective = versions.filter(item => item.effective === true)
        if (effective.length !== 1 || !validVersion(effective[0])) throw new Error('VERSION_UNAVAILABLE')
        const current = effective[0], contract = target.startsWith('4') ? executionOf(current.metadata.execution_contract) : null; if (target.startsWith('4') && Object.hasOwn(current.metadata, 'execution_contract') && !contract) throw new Error('INVALID_EXECUTION_CONTRACT')
        setBase(current.version_no); setOriginal(current); setTypes(current.allowed_station_types); setExecutionEnabled(Boolean(contract)); setExecution(contract ?? {})
        setValues(Object.fromEntries(['name', 'unit', 'value_type', 'registry_status', 'protocol_version', 'source_document_ref', 'compatibility_plan', 'recommended_interval_seconds', 'display_interval_seconds', 'valid_min', 'valid_max'].map(key => [key, String(current[key as keyof MetricVersion] ?? '')])))
      }
    } catch (reason) { if (sessionEnded(reason)) return; if (alive.current && serial === sequence.current) setError(codeOf(reason) === 'ALREADY_EXISTS' ? '该指标已经存在，请关闭后选择已有指标修改。' : codeOf(reason) === 'INVALID_CODE' ? '请填写正式协议中的五位编码，编码须以2、3、4或6开头。' : '无法核实唯一生效版本或完整版本范围，不能提交。请刷新或联系管理员核对。') }
    finally { if (alive.current && serial === sequence.current) setLoading(false) }
  }
  useEffect(() => { if (initialCode) void verify(initialCode); return () => { sequence.current += 1 } }, [initialCode])
  function close() { if (!lock.current && (!dirty || window.confirm('关闭会放弃未保存的修改，确定关闭吗？'))) onClose() }
  async function save(event: FormEvent) {
    event.preventDefault()
    if (base === null || lock.current || !enabled || uncertain || !confirmed) return
    setError('')
    const optionalNumber = (key: string) => values[key]?.trim() ? Number(values[key]) : null
    const contract = action === 'ADD' && executionEnabled ? executionOf(Object.fromEntries(executionKeys.map(key => [key, execution[key]?.trim() ?? '']))) : null
    if (action === 'ADD' && executionEnabled && (!code.startsWith('4') || !contract)) { setError('请完整填写采集口径，并明确选择来源和现有协议解码。'); return }
    const metadata = action === 'ADD' && contract ? { execution_contract: contract } : original?.metadata ?? {}
    const payload = { action, code: Number(code), direction_domain: direction(code), name: values.name?.trim(), unit: original && code.startsWith('4') ? original.unit : values.unit?.trim() || null, value_type: original && code.startsWith('4') ? original.value_type : values.value_type, recommended_interval_seconds: optionalNumber('recommended_interval_seconds'), display_interval_seconds: optionalNumber('display_interval_seconds'), valid_min: optionalNumber('valid_min'), valid_max: optionalNumber('valid_max'), allowed_station_types: types, registry_status: frozen ? 'DEPRECATED' : values.registry_status, protocol_version: values.protocol_version?.trim(), metadata, source_document_ref: values.source_document_ref?.trim(), compatibility_plan: values.compatibility_plan?.trim() || null, schema_change_required: false, base_version: base }
    if ([payload.valid_min, payload.valid_max, payload.recommended_interval_seconds, payload.display_interval_seconds].some(value => value !== null && !Number.isFinite(value)) || [payload.recommended_interval_seconds, payload.display_interval_seconds].some(value => value !== null && (!Number.isInteger(value) || value <= 0))) { setError('数值必须有效，采样和刷新间隔必须是正整数秒。'); return }
    if (!payload.name || !payload.protocol_version || !payload.source_document_ref || !Object.hasOwn(valueTypes, payload.value_type ?? '') || !Object.hasOwn(registryStates, payload.registry_status ?? '')) { setError('请填写指标名称、值类型、目录状态、协议版本和权威资料引用。'); return }
    if (payload.valid_min !== null && payload.valid_max !== null && payload.valid_min > payload.valid_max) { setError('最小值不能大于最大值。'); return }
    lock.current = true; setBusy(true)
    try { await adminApi.mutate('/metric-change-requests', 'POST', payload, { idempotencyKey: crypto.randomUUID() }); if (alive.current) { setDirty(false); onSaved() } }
    catch (reason) { if (sessionEnded(reason)) return; if (alive.current) { setError(errorText(reason)); setUncertain(true) } }
    finally { lock.current = false; if (alive.current) setBusy(false) }
  }
  const input = (key: string, label: string, opts: { number?: boolean; required?: boolean; editableWhenDeprecated?: boolean; maxLength?: number; positive?: boolean; immutable?: boolean } = {}) => <TextField label={label} type={opts.number ? 'number' : 'text'} step={opts.positive ? '1' : 'any'} min={opts.positive ? 1 : undefined} maxLength={opts.maxLength} required={opts.required} disabled={busy || uncertain || opts.immutable && code.startsWith('4') && action !== 'ADD' || (frozen && !opts.editableWhenDeprecated)} value={values[key] ?? ''} onChange={event => change(key, event.target.value)} />
  const changeExecution = (patch: Partial<ExecutionContract>) => { setExecution(current => ({ ...current, ...patch })); setDirty(true); setConfirmed(false) }
  return <Drawer open size="lg" title={actionNames[action]} closeLabel="关闭编辑" closeDisabled={busy} onClose={close}><p className="gov-note">编号必须来自权威协议，后台不自动创造协议指标。当前生效版本由服务端读取绑定。</p>
    <TextField label="协议指标编码" value={code} disabled={Boolean(initialCode) || busy || uncertain} maxLength={5} onChange={event => { sequence.current += 1; setCode(event.target.value); setBase(null); setOriginal(null); setConfirmed(false); setLoading(false); setDirty(true) }} />
    {!initialCode && <Button size="sm" disabled={loading || busy || uncertain} onClick={() => { void verify(code) }}>核验编码与基线</Button>}
    {loading && <p role="status">正在读取当前版本…</p>}{error && <p role="alert" className="gov-note gov-note--error">{error}</p>}
    {uncertain && <p role="status">本次请求结果需要核验，表单已锁定。请关闭后刷新申请列表，确认是否已经生成申请，不要再次创建同一变更。</p>}
    {base !== null && <form onSubmit={save}><p>已核验：{base === 0 ? '尚无已登记版本，按新增规则处理' : `当前生效版本 ${base}`}；{directionNames[direction(code) ?? ''] ?? '方向待核验'}。</p>
      {input('name', '指标名称', { required: true, maxLength: 200 })}{input('unit', '计量单位', { maxLength: 24, immutable: true })}
      <Select label="值类型" required disabled={busy || uncertain || frozen || code.startsWith('4') && action !== 'ADD'} value={values.value_type ?? ''} placeholder="请选择" options={Object.entries(valueTypes).map(([key, label]) => ({ value: key, label }))} onChange={event => change('value_type', event.target.value)} />
      {code.startsWith('4') && <section><Checkbox label="登记数值采集与预警口径" checked={executionEnabled} disabled={busy || uncertain || action !== 'ADD'} onChange={event => { setExecutionEnabled(event.target.checked); setDirty(true); setConfirmed(false) }} />{executionEnabled && <fieldset className="gov-fieldset" disabled={busy || uncertain || action !== 'ADD'}><legend>固定计量口径</legend><TextField label="测量对象" required maxLength={200} value={execution.measurement_object ?? ''} onChange={event => changeExecution({ measurement_object: event.target.value })} /><TextField label="计量基准" required maxLength={200} value={execution.measurement_basis ?? ''} onChange={event => changeExecution({ measurement_basis: event.target.value })} /><Select label="数据来源" required value={execution.source_family ?? ''} placeholder="请选择" options={[...Object.entries(sourceFamilies).map(([key, label]) => ({ value: key, label })), ...(execution.source_family && !Object.hasOwn(sourceFamilies, execution.source_family) ? [{ value: execution.source_family, label: '已有来源（当前未适配）' }] : [])]} onChange={event => changeExecution({ source_family: event.target.value })} /><Select label="采集协议与解码" required value={execution.wire_schema === 'HH-MQTT-v2' && execution.decoder === 'MODBUS_RTU_NUMERIC_V1' ? 'V2_NUMERIC' : execution.decoder ? 'UNSUPPORTED' : ''} placeholder="请选择" options={[{ value: 'V2_NUMERIC', label: '现有V2 Modbus数值解码' }, ...(execution.decoder && (execution.decoder !== 'MODBUS_RTU_NUMERIC_V1' || execution.wire_schema !== 'HH-MQTT-v2') ? [{ value: 'UNSUPPORTED', label: '已有协议解码（当前未适配）' }] : [])]} onChange={event => changeExecution({ wire_schema: event.target.value ? 'HH-MQTT-v2' : '', decoder: event.target.value ? 'MODBUS_RTU_NUMERIC_V1' : '' })} /></fieldset>}{(action === 'ADD' || executionEnabled) && <p role="status">{supportedExecution(executionOf(execution), values.unit, values.value_type) ? '口径发布后仍须验证配置、设备应用与有效读数。' : '当前未具备受支持的数值采集适配，仅登记档案，不可执行。'}</p>}<p>单位、值类型和计量口径发布后固定；变更须另建编码。登记不表示设备已应用或读数已标定。</p></section>}
      <fieldset className="gov-fieldset" disabled={busy || uncertain || frozen}><legend>推荐基地类型（仅场景说明，不限制传感器采集）</legend>{Array.from(new Set([...Object.keys(stationTypes), ...types])).map(type => <Checkbox key={type} label={stationTypes[type] ?? `已有类型（${type}）`} checked={types.includes(type)} onChange={event => { setTypes(current => event.target.checked ? [...current, type] : current.filter(item => item !== type)); setDirty(true); setConfirmed(false) }} />)}</fieldset>
      {input('recommended_interval_seconds', '建议采样间隔（秒）', { number: true, positive: true })}{input('display_interval_seconds', '展示刷新间隔（秒）', { number: true, positive: true })}{input('valid_min', '有效最小值', { number: true })}{input('valid_max', '有效最大值', { number: true })}
      {!frozen && <Select label="目录状态" required disabled={busy || uncertain} value={values.registry_status ?? ''} placeholder="请选择" options={Object.entries(registryStates).map(([key, label]) => ({ value: key, label }))} onChange={event => change('registry_status', event.target.value)} />}
      {input('protocol_version', '权威协议版本', { required: true, editableWhenDeprecated: true, maxLength: 16 })}{input('source_document_ref', '权威资料引用（文档名称、章节或链接）', { required: true, editableWhenDeprecated: true, maxLength: 2000 })}
      <Textarea label="兼容性说明" maxLength={4000} disabled={busy || uncertain} value={values.compatibility_plan ?? ''} onChange={event => change('compatibility_plan', event.target.value)} placeholder="说明变更对现有设备、采集解析和历史数据的影响" />
      <Checkbox label="已核对权威资料及现有设备影响，本次不执行数据库结构变更" checked={confirmed} disabled={busy || uncertain} onChange={event => setConfirmed(event.target.checked)} />
      <Button variant="primary" disabled={!enabled || !confirmed || busy || uncertain} type="submit">{busy ? '正在提交…' : '提交指标变更审批'}</Button></form>}
  </Drawer>
}

function MetricReview({ id, roles, enabled, onClose, onSaved }: { id: string; roles: string[]; enabled: boolean; onClose: () => void; onSaved: () => void }) {
  const alive = useAlive(), serial = useRef(0), lock = useRef(false)
  const [detail, setDetail] = useState<MetricRequest | null>(null), [error, setError] = useState(''), [busy, setBusy] = useState(false), [loading, setLoading] = useState(false), [confirmed, setConfirmed] = useState(false), [decision, setDecision] = useState('APPROVED')
  const [blocked, setBlocked] = useState(false)
  const retry = useRef<{ signature: string; key: string } | null>(null)
  async function load() {
    if (lock.current) return
    const ticket = ++serial.current; setDetail(null); setConfirmed(false); setError(''); setLoading(true)
    try { const result = await adminApi.read<MetricRequest>(`/metric-change-requests/${encodeURIComponent(id)}`); if (!alive.current || ticket !== serial.current) return; if (!result || result.request_id !== id || !validVersion(result.proposed_version) || result.proposed_version.code !== result.code || typeof result.status !== 'string' || !Number.isInteger(result.version) || result.version < 1 || !Number.isInteger(result.base_version) || result.base_version < 0) throw new Error('INVALID_DETAIL'); setDetail(result); setBlocked(false) }
    catch (reason) { if (!sessionEnded(reason) && alive.current && ticket === serial.current) setError('无法读取完整申请详情，不能审批，请重试。') }
    finally { if (alive.current && ticket === serial.current) setLoading(false) }
  }
  useEffect(() => { void load(); return () => { serial.current += 1 } }, [id])
  const permission = usePermissionCheck()
  const canReview = permission(`/metric-change-requests/${id}/review`, 'POST', roles.some(role => ['PLATFORM_SUPER_ADMIN', 'REVIEWER'].includes(role)))
  const operation = detail?.status === 'PENDING_REVIEW' && canReview ? 'review' : detail?.status === 'APPROVED' && permission(`/metric-change-requests/${id}/apply`, 'POST', roles.includes('PLATFORM_SUPER_ADMIN')) ? 'apply' : null
  const hashes = detail && [detail.payload_hash, detail.object_hash, detail.scope_hash].every(value => /^[0-9a-f]{64}$/.test(value))
  const allowed = Boolean(enabled && operation && hashes && detail && Object.hasOwn(actionNames, detail.action) && !blocked)
  async function submit() {
    if (!detail || !operation || !allowed || !confirmed || lock.current) return
    const payload = { version: detail.version, payload_hash: detail.payload_hash, object_hash: detail.object_hash, scope_hash: detail.scope_hash, ...(operation === 'review' ? { decision, base_version: detail.base_version } : {}) }
    const signature = JSON.stringify([id, operation, payload]); if (retry.current?.signature !== signature) retry.current = { signature, key: crypto.randomUUID() }
    lock.current = true; setBusy(true); setError(''); let success = false
    try { await adminApi.mutate(`/metric-change-requests/${encodeURIComponent(id)}/${operation}`, 'POST', payload, { version: detail.version, idempotencyKey: retry.current.key }); if (alive.current) { success = true; setDetail(null); setConfirmed(false); retry.current = null; onSaved() } }
    catch (reason) { if (!sessionEnded(reason) && alive.current) { setError(errorText(reason)); setBlocked(true); setConfirmed(false) } }
    finally { lock.current = false; if (alive.current) { setBusy(false); if (success) void load() } }
  }
  return <Drawer open size="lg" title="协议变更详情与审批" closeLabel="关闭编辑" closeDisabled={busy} onClose={() => { if (!lock.current) onClose() }}>
    <Button size="sm" disabled={loading || busy} onClick={() => { void load() }}>重新读取申请</Button>{loading && <p role="status">正在读取冻结内容…</p>}{error && <p role="alert" className="gov-note gov-note--error">{error}</p>}
    {detail && <><h3 className="gov-section-title">{actionNames[detail.action] ?? '未知变更'}：{detail.proposed_version.name}</h3><dl className="gov-dl"><dt>指标编码</dt><dd><Identifier value={String(detail.code??'—')}/></dd><dt>当前状态</dt><dd>{stateNames[detail.status] ?? '状态待核验'}</dd><dt>基线版本</dt><dd>{detail.base_version}</dd><dt>拟用协议版本</dt><dd>{detail.proposed_version.protocol_version}</dd><dt>单位与值类型</dt><dd>{detail.proposed_version.unit || '单位未登记'} / {valueTypes[detail.proposed_version.value_type] ?? '类型待核验'}</dd><dt>目录状态</dt><dd>{registryStates[detail.proposed_version.registry_status] ?? '状态待核验'}</dd><dt>推荐基地场景</dt><dd>{detail.proposed_version.allowed_station_types?.map(type => stationTypes[type] ?? type).join('、') || '未注明'}</dd><dt>权威资料引用</dt><dd>{detail.proposed_version.source_document_ref}</dd><dt>兼容性说明</dt><dd>{detail.proposed_version.compatibility_plan || '未提供'}</dd></dl>
      <p>所有审核绑定信息由当前服务端详情携带，无需填写校验码。申请人不能审核自己的变更；应用不执行数据库结构变更。</p>
      <dl className="gov-dl"><dt>建议采样间隔</dt><dd>{detail.proposed_version.recommended_interval_seconds == null ? '未规定' : `${detail.proposed_version.recommended_interval_seconds}秒`}</dd><dt>展示刷新间隔</dt><dd>{detail.proposed_version.display_interval_seconds == null ? '未规定' : `${detail.proposed_version.display_interval_seconds}秒`}</dd><dt>有效值范围</dt><dd>{detail.proposed_version.valid_min ?? '未规定下限'} 至 {detail.proposed_version.valid_max ?? '未规定上限'}</dd><dt>保留的附加规则</dt><dd>{metadataText(detail.proposed_version.metadata) || '无'}</dd></dl>
      {!hashes && <p role="alert" className="gov-note gov-note--error">冻结内容校验信息不完整，不能处理。</p>}{blocked && <p role="status">上次操作未确认，请先重新读取申请核验，不能直接修改决定重试。</p>}
      {allowed ? <>{operation === 'review' && <Select label="协议审核决定" value={decision} disabled={busy} options={[{ value: 'APPROVED', label: '批准' }, { value: 'REJECTED', label: '拒绝' }]} onChange={event => { setDecision(event.target.value); setConfirmed(false) }} />}<Checkbox label="已核对冻结内容、资料与变更影响" checked={confirmed} disabled={busy} onChange={event => setConfirmed(event.target.checked)} /><Button variant="primary" disabled={!confirmed || busy} onClick={() => { void submit() }}>{busy ? '正在处理…' : operation === 'review' ? '提交协议审核' : '应用协议目录变更'}</Button></> : <p>当前状态或权限下没有可执行操作。</p>}</>}
  </Drawer>
}
