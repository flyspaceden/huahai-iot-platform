// “加探头”引导：① 选塘和盒子（只列已绑定在这口塘的盒子；没有盒子时先加盒子）→ ② 加探头（原“接入新传感器”三步，
// 自动带上选好的盒子与塘，可连续加多只）→ ③ 确认收到数据 → 完成。与“加盒子”互相独立，不是必经流程。
// 串口、接口、幂等与恢复记录都沿用原流程；这里只串起顺序、带上下文、记住进度（中途离开再进来可以接着做）。
// 有保存的进度时一律先问“继续上次”还是“加一只新探头”；已收到数据或点“完成”后清掉进度（含嵌入流程自己的进度）。
import { probeReferenceName } from '../probeReference'
import { useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { AdminPondScope, parsePondGateways, parsePonds, usePondApi, type AdminPondValue } from '../AdminPondContext'
import { PermissionContext, usePermissionCheck } from '../PermissionContext'
import SensorOnboardingWorkspace, { onboardingReading, type TaskProgress } from '../SensorOnboardingWorkspace'
import { clearTask, pendingSave, restoreTask, sensorTaskKey } from '../sensorOnboardingTask'
import { readStatusText, usableConfiguration, type CollectionConfig, type Point, type Reading, type RuntimeStatus, type Snapshot } from '../SensorConfigurationWorkspace'
import { readAuthorizedCollection, readOnboardingStations } from '../api/http'
import { adminApi } from '../api'
import { isPlatformAdmin, soleCompanyOf } from '../companyContext'
import { CompanyIdContext, useUnsavedGuard } from '../companySelection'
import { companyFunctionAccess, operationAllowed } from '../functionPermissions'
import type { AuthenticatedUser, ProtocolMetric, Station } from '../types'
import { Button, EmptyState, ErrorState, Loading, PageHeader, Pill, Select, cx } from '../design'
import type { InstallBase } from './InstallWizard'
import { GUIDE_QUERY_KEYS, readProbeProgress, writeProbeProgress } from './addProbeProgress'
import { announceCompany, dropParams, useCompanyLabels } from './companyScope'
import { busName } from '../busName'
import ProbeDiagnosis, { findConfigured, type ProbeTarget } from './ProbeDiagnosis'
import { BOX_BUSY_HINT } from '../sensorDiagnosticRead'
import './install-wizard.css'

type Row = Record<string, unknown>
const text = (v: unknown) => (typeof v === 'string' ? v : typeof v === 'number' ? String(v) : '')

export type GuideStage = 'pick' | 'probes' | 'data' | 'done'
/** 预设：从设备中心盒子行“加探头”（probes）或探头行“查看为什么没数据”（check）带进来，也可以由“加盒子”完成后带进来。 */
export type GuidePreset = { mode: 'probes' | 'check'; stationId: string; unitId: string; gatewayId: string; gatewayName?: string
  /** “查看为什么没数据”点的那只探头（check 时）：进来就让盒子对它当场读一次 */
  sensorBus?: string; sensorAddress?: number; sensorName?: string }
type Context = { base: InstallBase; unitId: string; unitName: string; gatewayId: string; gatewayName: string }
/** probe：嵌入的“接入新传感器”做到哪（第几小步、型号名），给“继续上次”说清楚是哪只探头。 */
type Saved = { stage: GuideStage; ctx: Context | null; at: number; probe?: { step: number; modelName: string } }

const PROGRESS = ['选塘口或地块和盒子', '加探头', '确认收到数据', '完成']
const stageIndex: Record<GuideStage, number> = { pick: 1, probes: 2, data: 3, done: 4 }
/** 嵌入的“接入新传感器”三小步（task.step 0–1 / 2 / 3） */
const TASK_STEPS = ['选择探头', '检查并接入', '接收数据']
const taskStepLabel = (step: number) => TASK_STEPS[step === 3 ? 2 : step === 2 ? 1 : 0]

/** “继续上次”卡片上的一句话：盒子名 · 探头型号 · 第 N 步（加探头进度条的步数，括号里是这只探头做到哪）。 */
export function resumeLabel(saved: { stage: GuideStage; ctx: { gatewayName?: string } | null; probe?: { step: number; modelName: string } }): string {
  const box = saved.ctx?.gatewayName || '上次的盒子'
  const n = stageIndex[saved.stage]
  const detail = saved.stage === 'probes' && saved.probe ? `${PROGRESS[n - 1]}：${taskStepLabel(saved.probe.step)}` : PROGRESS[n - 1]
  // 没记下型号（还没选，或只是在确认数据）时不写型号，免得像是“没选型号”
  return `继续上次：${box}${saved.probe?.modelName ? ` · ${saved.probe.modelName}` : ''} · 第 ${n} 步（${detail}）`
}

/** 从地址栏读预设（“加盒子”完成后点“接着给这个盒子加探头”会带上基地 / 塘 / 盒子）。 */
export function presetFromLocation(search: string): GuidePreset | undefined {
  const q = new URLSearchParams(search)
  const stationId = q.get('station_id'), unitId = q.get('unit_id'), gatewayId = q.get('gateway_id')
  // 看原因的那只探头按“总线 + 地址”认（设备中心的探头编号是实物编号，配置里用的是技术编号，二者不同）
  const sensorBus = q.get('sensor_bus'), sensorAddress = Number(q.get('sensor_address'))
  if (!stationId || !unitId || !gatewayId) return undefined
  const check = q.get('check') === '1'
  return { mode: check ? 'check' : 'probes', stationId, unitId, gatewayId, ...(check && Number.isInteger(sensorAddress) && sensorAddress >= 1 && sensorAddress <= 247 ? { sensorAddress, ...(sensorBus ? { sensorBus } : {}) } : {}) }
}

/** 每一步页面顶部的一句话：现在在做什么、下一步是什么。 */
export function guideHint(stage: GuideStage, gatewayName = ''): string {
  const box = gatewayName ? `“${gatewayName}”` : '这个盒子'
  if (stage === 'pick') return '现在：选塘口，再选这口塘里的盒子（探头要接在盒子上）。下一步：按型号添加探头。'
  if (stage === 'probes') return `现在：给${box}加探头，可以连续加多只。下一步：确认每只探头都收到数据。`
  if (stage === 'data') return `现在：确认${box}上每只探头都收到数据。都有读数后点“完成”。`
  return '探头加好了。可以回到设备中心查看，或接着给别的盒子加探头。'
}

// 进度记在本机（按账号 + 公司），关掉标签页再进来会问“继续还是重新开始”；完成、退出登录、换账号时清掉。
function readSaved(userId: string, organizationId: string): Saved | null {
  const found = readProbeProgress<Saved>(userId, organizationId)
  const value = found?.value
  return value && value.stage in stageIndex && value.ctx?.base?.id ? value : null
}
function writeSaved(userId: string, value: Saved | null) {
  writeProbeProgress(userId, value?.ctx?.base.organizationId ?? null, value)
}

/** 嵌入的原流程从地址栏读基地 / 塘口 / 盒子：进入这一步前写好，离开引导时清掉。 */
function setLocation(params: Record<string, string | null>) {
  const q = new URLSearchParams(window.location.search)
  for (const [key, value] of Object.entries(params)) { if (value) q.set(key, value); else q.delete(key) }
  window.history.replaceState(null, '', window.location.pathname + (q.size ? '?' + q : ''))
}
const GUIDE_PARAMS = Object.fromEntries(GUIDE_QUERY_KEYS.map(key => [key, null])) as Record<(typeof GUIDE_QUERY_KEYS)[number], null>
const SENSOR_PARAMS = { sensor_id: null, sensor_bus: null, sensor_address: null } as const

function toStation(base: InstallBase): Station {
  return { id: base.id, code: base.code, name: base.name, organizationId: base.organizationId, organization: '', status: base.status, source: 'UNKNOWN', freshness: '' }
}
/**
 * 核对地址栏 / 续做记录里的“基地 + 塘 + 盒子”是否真的对得上（按服务端返回的授权塘口与塘里的盒子）：
 * 对得上时带回服务端给的塘名、盒子名；任何一项对不上返回 null（调用方忽略这些参数，回到正常选择）。
 */
async function verifyBox(base: InstallBase, unitId: string, gatewayId: string): Promise<Context | null> {
  const station = toStation(base)
  const ponds = parsePonds(await adminApi.read<unknown>('/ponds?' + new URLSearchParams({ station_id: base.id, operation: 'sensor_create' })), station)
  const unit = ponds.find(item => item.unit_id === unitId)
  if (!unit) return null
  const boxes = parsePondGateways(await adminApi.read<unknown>('/ponds/' + encodeURIComponent(unit.unit_id) + '/gateways?operation=sensor_create'), unit, station, 'sensor_create')
  const box = boxes.find(item => item.id === gatewayId)
  if (!box?.id) return null
  return { base, unitId: unit.unit_id, unitName: unit.name || unit.code || '', gatewayId: box.id, gatewayName: box.name || box.code || '' }
}
function parseBases(rows: Row[]): InstallBase[] {
  return rows.filter(r => text(r.station_id) && text(r.organization_id)).map(r => ({
    id: text(r.station_id), code: text(r.station_code), name: text(r.name) || text(r.station_code), organizationId: text(r.organization_id),
    status: (r.status === 'ACTIVE' ? 'ACTIVE' : r.status === 'MAINTENANCE' ? 'MAINTENANCE' : 'INACTIVE') as InstallBase['status'],
  }))
}
function useMetrics(enabled: boolean) {
  const access = useContext(PermissionContext)
  const [metrics, setMetrics] = useState<ProtocolMetric[]>([])
  useEffect(() => {
    let live = true
    if (!enabled || adminApi.mode !== 'api' || !operationAllowed(access, '/metrics')) return
    readAuthorizedCollection<Row>('/metrics').then(rows => {
      if (live) setMetrics(rows.map(r => ({ code: text(r.code), name: text(r.name), unit: text(r.unit), version: text(r.protocol_version), status: r.registry_status === 'ACTIVE' ? '生效' : '待变更', source: 'UNKNOWN' })))
    }).catch(() => { /* 指标名只用于显示，读不到时显示编号 */ })
    return () => { live = false }
  }, [enabled, access])
  return metrics
}

function Progress({ stage }: { stage: GuideStage }) {
  const current = stageIndex[stage]
  return (
    <ol className="install-steps install-progress" aria-label="加探头进度">
      {PROGRESS.map((label, index) => {
        const n = index + 1
        const state = n < current ? 'done' : n === current ? 'current' : 'todo'
        return (
          <li key={label} className="install-steps__item" data-state={state} aria-current={n === current ? 'step' : undefined}>
            <span className="install-steps__num" aria-hidden="true">{n < current ? '✓' : n}</span>
            <span className="install-steps__label">{label}</span>
          </li>
        )
      })}
    </ol>
  )
}

// ———————————————————————————————— 第 1 步：选塘和盒子

function PickBox({ user, initial, onPicked, onAddBox, onCompany, companyId }: { user: AuthenticatedUser; initial?: { stationId?: string; gatewayId?: string }; onPicked: (ctx: Context) => void; onAddBox?: () => void
  /** 没有顶栏可选公司的地方预填的公司；平台管理员仍可改 */
  companyId?: string
  /** 公司定下来（自动或手选）时告诉引导：只接续这家公司的进度 */
  onCompany?: (organizationId: string) => void }) {
  const access = useContext(PermissionContext)
  // 后台里公司由顶栏定，只列这家公司的基地
  const fixed = useContext(CompanyIdContext)
  const [bases, setBases] = useState<InstallBase[] | null>(null)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [company, setCompany] = useState('')
  const [baseId, setBaseId] = useState(initial?.stationId ?? '')
  const [gatewayId, setGatewayId] = useState(initial?.gatewayId ?? '')
  useEffect(() => {
    let live = true
    setError('')
    if (adminApi.mode !== 'api') { setBases([]); return }
    readOnboardingStations(access, 'sensor:create').then(rows => {
      if (!live) return
      const list = parseBases(rows as Row[]).filter(b => !fixed || b.organizationId === fixed)
      setBases(list)
      const requested = list.find(b => b.id === (initial?.stationId ?? new URLSearchParams(window.location.search).get('station_id')))
      const companies = [...new Set(list.map(b => b.organizationId))]
      const wanted = fixed || companyId || new URLSearchParams(window.location.search).get('company_id') || ''
      setCompany(requested?.organizationId ?? (companies.includes(wanted) ? wanted : companies.length === 1 ? companies[0] : ''))
      setBaseId(requested?.id ?? (list.length === 1 ? list[0].id : ''))
      // 地址栏没有基地、只残留塘口 / 盒子参数时，对不上，去掉（带基地的由预设核对或塘口范围自己核对）
      if (!initial?.stationId && !new URLSearchParams(window.location.search).get('station_id')) dropParams(['unit_id', 'gateway_id', 'check'])
      // 地址栏的基地不是顶栏这家公司的：去掉
      else if (fixed && !requested) dropParams(['station_id', 'unit_id', 'gateway_id', 'check'])
    }).catch(() => { if (live) setError('授权基地暂时没有读取成功，请稍后重试。') })
    return () => { live = false }
  }, [access, attempt, initial?.stationId, companyId, fixed])
  const companies = useMemo(() => [...new Set((bases ?? []).map(b => b.organizationId))], [bases])
  const companyLabel = useCompanyLabels(companies)
  useEffect(() => { if (company) onCompany?.(company) }, [company, onCompany])
  // 先按权限定范围：平台管理员先选公司 → 基地 → 塘；公司账号（只有自己公司）直接选基地 → 塘
  const chooseCompany = !fixed && (isPlatformAdmin(user.roles) || companies.length > 1)
  const inCompany = (bases ?? []).filter(b => (company ? b.organizationId === company : !chooseCompany))
  const base = inCompany.find(b => b.id === baseId)
  const baseAccess = base ? companyFunctionAccess(access, base.organizationId) : access
  const pickers = (
    <>
      {chooseCompany && <Select label="公司" value={company} placeholder="请选择公司" onChange={e => { setCompany(e.target.value); setBaseId(''); setGatewayId('') }}
        options={companies.map(id => ({ value: id, label: companyLabel(id) }))} />}
      <Select label="基地" value={base ? base.id : ''} placeholder={chooseCompany && !company ? '先选公司' : inCompany.length ? '请选择基地' : '没有可选的基地'} disabled={!inCompany.length}
        onChange={e => { setBaseId(e.target.value); setGatewayId('') }} options={inCompany.map(b => ({ value: b.id, label: b.name }))} />
    </>
  )
  if (error) return <ErrorState title="没有读取成功" message={error} onRetry={() => setAttempt(n => n + 1)} compact />
  if (!bases) return <Loading label="正在读取可加探头的基地…" compact />
  if (!bases.length) return <EmptyState title="没有可以加探头的基地" description="请先加盒子，或请管理员开通新增探头的权限。" compact action={onAddBox ? <Button onClick={onAddBox}>先加盒子</Button> : undefined} />
  if (!base) return <div className="install-pickers">{pickers}<p className="install-muted">{chooseCompany && !company ? '先选公司，再选基地、塘口和盒子。' : '先选基地，再选塘口和盒子。'}</p></div>
  return (
    <PermissionContext.Provider value={baseAccess}>
      <AdminPondScope station={base} account={user} operation={operationAllowed(baseAccess, '/sensors') ? 'sensors' : 'sensor_create'} leading={pickers}>
        {pond => <BoxChoice pond={pond} base={base} gatewayId={gatewayId} onGateway={setGatewayId} onPicked={onPicked} onAddBox={onAddBox} />}
      </AdminPondScope>
    </PermissionContext.Provider>
  )
}

function BoxChoice({ pond, base, gatewayId, onGateway, onPicked, onAddBox }: { pond: AdminPondValue; base: InstallBase; gatewayId: string; onGateway: (id: string) => void; onPicked: (ctx: Context) => void; onAddBox?: () => void }) {
  const boxes = pond.gateways.filter(g => g.id)
  const chosen = boxes.find(g => g.id === gatewayId) ?? (boxes.length === 1 ? boxes[0] : undefined)
  if (!pond.unit) return <div className="install-panel"><p className="install-panel__title">请在上方选塘口</p></div>
  if (pond.gatewaysLoading) return <Loading label="正在读取这口塘的盒子…" compact />
  return (
    <div className="install-panel">
      {pond.gatewaysError && <p className="install-error" role="alert">{pond.gatewaysError}</p>}
      {!boxes.length
        ? <EmptyState title="这口塘还没有盒子" description="探头要接在盒子上：先给这口塘加盒子，装好后再回来加探头。" compact action={onAddBox ? <Button variant="primary" onClick={onAddBox}>先加盒子</Button> : undefined} />
        : <Select label="盒子" value={chosen?.id ?? ''} placeholder="请选择盒子" onChange={e => onGateway(e.target.value)}
          options={boxes.map(g => ({ value: g.id!, label: `${g.name || g.code}${g.status ? `（${g.status}）` : ''}` }))} />}
      <div className="install-actions">
        <Button variant="primary" disabled={!chosen || !pond.canWrite || !boxes.length} onClick={() => chosen && onPicked({ base, unitId: pond.unit!.unit_id, unitName: pond.unit!.name || pond.unit!.code || '', gatewayId: chosen.id!, gatewayName: chosen.name || chosen.code })}>下一步：加探头</Button>
      </div>
      {pond.unit && !pond.canWrite && <p className="install-error" role="alert">这口塘或基地停用了，不能加探头。</p>}
    </div>
  )
}

// ———————————————————————————————— ③ 确认收到数据

const noRuntime: RuntimeStatus = { app_version: null, queue_pending: null, clock_valid: null, reported_at: null, channels: [] }
const ago = (ms: number, now: number) => { const m = Math.max(0, Math.round((now - ms) / 60000)); return m < 1 ? '刚刚' : m < 60 ? `${m} 分钟前` : `${Math.floor(m / 60)} 小时前` }
type Pack = { snapshot: Snapshot; config: CollectionConfig; points: Point[]; readings: Reading[]; runtime: RuntimeStatus }

/** 盒子上每只启用的探头都收到了新数据 */
function allReceived(pack: Pack, now: number) {
  const devices = pack.config.devices.filter(d => d.enabled)
  return devices.length > 0 && devices.every(device => {
    const channels = device.channels.filter(c => c.enabled)
    return channels.length > 0 && channels.every(channel => onboardingReading(pack, device, channel, now))
  })
}

/** 每只探头最新读数 / 等待中，并说明可能的原因；每 15 秒自动刷新，也可以手动刷新。都收到数据时告诉引导（清掉进度）。 */
export function DataCheck({ gatewayId, stationId, metrics, onAllReceived, focus, roles = [] }: { gatewayId: string; stationId: string; metrics: ProtocolMetric[]; onAllReceived?: () => void
  /** 从设备中心“查看为什么没数据”点进来的那只探头（总线 + 地址）：有诊断读权限时让盒子当场读一次 */
  focus?: { target: ProbeTarget; sensorName?: string }; roles?: string[] }) {
  const pondApi = usePondApi(), permission = usePermissionCheck()
  // 与“检查连接”发起试读所需权限一致；没有权限时只显示下面的通用原因，不显示会报错的按钮
  const legacy = roles.some(role => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR'].includes(role))
  const canProbe = adminApi.mode === 'api' && permission('/gateways/object/diagnostic-reads', 'POST', legacy) && permission('/gateways/object/diagnostic-reads/object', 'GET', legacy)
  const canSamples = permission('/gateways/object/channel-telemetry', 'GET', true)
  const canRuntime = permission('/gateways/object/runtime-status', 'GET', true)
  const [pack, setPack] = useState<Pack | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [checkedAt, setCheckedAt] = useState(0)
  // 第 3 步点了“当场读一次”的探头（按配置里的设备编号）
  const [reading, setReading] = useState<string[]>([])
  // 正在试读的是哪一处（顶部 'focus' 或探头行的设备编号）：服务端一台盒子同一时间只接一个试读，其余先等
  const [runningAt, setRunningAt] = useState<string[]>([])
  const reportRunning = useCallback((id: string, running: boolean) => setRunningAt(list => running ? (list.includes(id) ? list : [...list, id]) : list.filter(x => x !== id)), [])
  const busyOther = (id: string) => runningAt.some(x => x !== id)
  const pondRef = useRef(pondApi); pondRef.current = pondApi
  const receivedRef = useRef(onAllReceived); receivedRef.current = onAllReceived
  const load = useCallback(async () => {
    const api = pondRef.current
    if (!api.context?.unit) return
    setLoading(true); setError('')
    try {
      const path = `/gateways/${encodeURIComponent(gatewayId)}`
      const snapshot = await api.read<Snapshot>(`${path}/configuration`)
      const parsed: unknown = snapshot.payload ? JSON.parse(snapshot.payload) : null
      if (parsed && !usableConfiguration(parsed)) throw new Error('CONFIG_UNREADABLE')
      const config: CollectionConfig = usableConfiguration(parsed) ? parsed : { node_id: snapshot.node_id, buses: [], devices: [] }
      const [readings, runtime, points] = await Promise.allSettled([
        canSamples ? api.read<Reading[]>(`${path}/channel-telemetry?limit=200&latest_only=true`) : Promise.resolve([] as Reading[]),
        canRuntime ? api.read<RuntimeStatus>(`${path}/runtime-status`) : Promise.resolve(noRuntime),
        api.read<Point[]>(`/measurement-points?station_id=${encodeURIComponent(stationId)}`),
      ])
      const next: Pack = {
        snapshot, config,
        readings: readings.status === 'fulfilled' && Array.isArray(readings.value) ? readings.value : [],
        runtime: runtime.status === 'fulfilled' && runtime.value ? runtime.value : noRuntime,
        points: points.status === 'fulfilled' && Array.isArray(points.value) ? points.value : [],
      }
      const at = Date.now()
      setPack(next)
      setCheckedAt(at)
      if (allReceived(next, at)) receivedRef.current?.()
    } catch (reason) {
      setError(reason instanceof Error && reason.message === 'CONFIG_UNREADABLE' ? '这个盒子的采集配置暂时读不懂，请到“运维工具 → 传感器采集配置”核对。' : '探头情况没有读取成功，请稍后刷新。')
    } finally { setLoading(false) }
  }, [gatewayId, stationId, canSamples, canRuntime])
  useEffect(() => {
    void load()
    const timer = window.setInterval(() => { if (document.visibilityState !== 'hidden') void load() }, 15000)
    return () => window.clearInterval(timer)
  }, [load])

  if (!pack) return error ? <ErrorState title="没有读取成功" message={error} onRetry={() => void load()} compact /> : <Loading label="正在读取探头情况…" compact />
  const now = checkedAt || Date.now()
  const synced = pack.snapshot.binding_current && pack.snapshot.reported_revision === pack.snapshot.desired_revision && ['APPLIED', 'APPLIED_WITH_WARNINGS'].includes(pack.snapshot.sync_status)
  const devices = pack.config.devices.filter(d => d.enabled)
  const metricName = (code: number | undefined, source = 'DEVICE') => probeReferenceName(code, source) ?? metrics.find(m => m.code === String(code))?.name ?? (code ? `指标 ${code}` : '读数')
  const rows = devices.map(device => {
    const point = pack.points.find(p => p.point_id === device.point_id)
    const channels = device.channels.filter(c => c.enabled).map(channel => {
      const output = device.template.outputs.find(o => o.channel_key === channel.channel_key)
      const reading = onboardingReading(pack, device, channel, now)
      const runtime = pack.runtime.channels.find(c => c.channel_id === channel.channel_id)
      return { channel, name: metricName(output?.metric_code, reading?.source_type), reading, runtime }
    })
    const ok = channels.length > 0 && channels.every(c => c.reading)
    const reasons: string[] = []
    if (!ok) {
      if (!synced) reasons.push('新配置还没同步到盒子：盒子联网后会自动同步，一般 1–2 分钟。')
      const failing = channels.find(c => c.runtime && ['TIMEOUT', 'READ_ERROR'].includes(c.runtime.status))
      if (failing) reasons.push(`盒子${readStatusText[failing.runtime!.status] ?? '读不到这只探头'}：检查 485 接线（A/B 不要接反）、探头地址是不是 ${device.modbus_address}、探头有没有通电。`)
      if (channels.some(c => c.runtime?.status === 'DISABLED')) reasons.push('这只探头被停用了，请到“传感器采集配置”里启用。')
      if (canRuntime && !pack.runtime.reported_at) reasons.push('盒子最近没有报告运行状态：检查盒子供电和网络。')
      if (synced && !failing) reasons.push(`还没到下一次采集（每 ${device.interval_seconds} 秒一次），稍等后点“刷新”。`)
      if (!canSamples) reasons.push('当前账号不能查看读数，请联系管理员确认数据。')
    }
    return { device, title: `${point?.name ?? '测点'}${pack.config.buses.length > 1 ? ` · ${busName(device.bus_id, pack.config.buses.length)}` : ''} · 地址 ${device.modbus_address}`, channels, ok, reasons }
  })
  const okCount = rows.filter(r => r.ok).length
  // 地址栏带来的探头没有名称时，用它的测点名称说是哪只
  const focusDevice = focus ? findConfigured(pack.config, focus.target) : undefined
  const focusPoint = focusDevice ? `${pack.points.find(p => p.point_id === focusDevice.point_id)?.name ?? '测点'}的探头` : undefined
  return (
    <div className="install-panel install-data" aria-live="polite">
      <div className="install-data__head">
        <p className="install-panel__title">{rows.length ? `已收到 ${okCount} / ${rows.length} 只探头的数据` : '这个盒子还没有探头'}</p>
        <Button disabled={loading} onClick={() => void load()}>{loading ? '正在刷新…' : '刷新'}</Button>
      </div>
      {error && <p className="install-error" role="alert">{error}</p>}
      {focus && canProbe && <ProbeDiagnosis gatewayId={gatewayId} target={focus.target} sensorName={focus.sensorName || focusPoint} snapshot={pack.snapshot} config={pack.config} metrics={metrics} blocked={busyOther('focus')} onRunning={running => reportRunning('focus', running)} />}
      <p className="install-muted">{`上次检查：${new Date(now).toLocaleTimeString()}；每 15 秒自动刷新。`}{!synced && rows.length ? ' 盒子还在同步新配置。' : ''}</p>
      {!rows.length && <p className="install-muted">回到上一步“加探头”添加探头后，再回来确认数据。</p>}
      <ul className="install-data__list" aria-label="探头数据">
        {rows.map(row => (
          <li key={row.device.asset_id} className="install-data__item" data-tone={row.ok ? 'ok' : 'warn'}>
            <div className="install-data__title"><span>{row.title}</span><Pill tone={row.ok ? 'ok' : 'warn'}>{row.ok ? '已收到数据' : '等待数据'}</Pill></div>
            <ul className="install-data__channels">
              {row.channels.map(c => (
                <li key={c.channel.channel_id}><span className="install-data__metric">{c.name}</span>
                  <span className="install-data__value">{c.reading ? `${Number(c.reading.value.toPrecision(6))} ${c.reading.unit} · ${ago(c.reading.observed_at_ms, now)}` : '等待中'}</span></li>
              ))}
            </ul>
            {!row.ok && !!row.reasons.length && (
              <div className="install-data__why"><p className="install-muted">可能的原因：</p><ul>{row.reasons.map(r => <li key={r}>{r}</li>)}</ul></div>
            )}
            {/* 等数据的探头：让盒子当场读一次（与“查看为什么没数据”同一套，需诊断读权限） */}
            {!row.ok && canProbe && (reading.includes(row.device.asset_id)
              ? <>
                <ProbeDiagnosis compact gatewayId={gatewayId} target={{ busId: row.device.bus_id, address: row.device.modbus_address }} sensorName={row.title} snapshot={pack.snapshot} config={pack.config} metrics={metrics} blocked={busyOther(row.device.asset_id)} onRunning={running => reportRunning(row.device.asset_id, running)} />
                <div className="install-actions"><Button size="sm" variant="text" onClick={() => setReading(list => list.filter(id => id !== row.device.asset_id))}>收起</Button></div>
              </>
              : <div className="install-actions"><Button size="sm" aria-label={`当场读一次：${row.title}`} disabled={runningAt.length > 0} onClick={() => setReading(list => [...list, row.device.asset_id])}>当场读一次</Button>{runningAt.length > 0 && <span className="install-muted">{BOX_BUSY_HINT}</span>}</div>)}
          </li>
        ))}
      </ul>
    </div>
  )
}

// ———————————————————————————————— 引导本体

export default function AddProbeGuide({ user, onExit, exitLabel = '返回设备中心', preset, onAddBox, companyId }: { user: AuthenticatedUser; onExit?: () => void; exitLabel?: string
  /** 没有顶栏可选公司的地方（本地样张）的当前公司；不传时读地址栏 company_id */
  companyId?: string
  /** 带进来的盒子；不传时从地址栏读（“加盒子”完成后跳过来）。 */
  preset?: GuidePreset
  /** 选的塘没有盒子时“先加盒子”。 */
  onAddBox?: () => void }) {
  const access = useContext(PermissionContext)
  const fixed = useContext(CompanyIdContext)
  const uid = user.userId ?? 'anonymous'
  const start = useMemo(() => preset ?? presetFromLocation(window.location.search), [preset])
  // “查看为什么没数据”只是看一眼，不算一次加探头：不问继续、不写进度、不动已有进度（转去“加探头”后才算）
  const [checking, setChecking] = useState(start?.mode === 'check')
  // 只接续同一家公司的进度：公司由地址栏、公司账号自己的公司，或第 1 步里定下的公司决定（平台管理员选了公司才问）
  const [scopeCompany, setScopeCompany] = useState(() => fixed || companyId || new URLSearchParams(window.location.search).get('company_id') || soleCompanyOf(user.roles, user.functionAccess) || '')
  const [dismissed, setDismissed] = useState(start?.mode === 'check')
  const [stage, setStage] = useState<GuideStage>('pick')
  const [ctx, setCtx] = useState<Context | null>(null)
  const [presetError, setPresetError] = useState('')
  const [presetLoading, setPresetLoading] = useState(Boolean(start))
  // 带盒子进来但本机有上次的进度：先问，选“加一只新探头”时用这台（地址栏的）盒子预填
  const [heldPreset, setHeldPreset] = useState<Context | null>(null)
  // 第 1 步预选：只用核对过的部分（基地对、塘或盒子不对时只预选基地）
  const [pickInitial, setPickInitial] = useState<{ stationId?: string; gatewayId?: string } | undefined>(() => (start ? { stationId: start.stationId, gatewayId: start.gatewayId } : undefined))
  const metrics = useMetrics(stage === 'probes' || stage === 'data')
  // “查看为什么没数据”点的那只探头；换盒子或转去加探头后不再针对它
  const [focus, setFocus] = useState(() => (start?.mode === 'check' && start.sensorAddress ? { target: { busId: start.sensorBus, address: start.sensorAddress }, sensorName: start.sensorName } : undefined))
  // 这台盒子上刚加的探头已经收到数据：之后去“确认收到数据”不再记进度（不会被当成没做完）
  const [doneBox, setDoneBox] = useState<string | null>(null)
  // 正在给盒子加探头（这只还没收到数据）时，换公司先问
  useUnsavedGuard(stage === 'probes' && ctx?.gatewayId !== doneBox)
  const resume = useMemo(() => {
    if (dismissed || !scopeCompany || stage !== 'pick' || presetLoading) return null
    const saved = readSaved(uid, scopeCompany)
    return saved && (saved.stage === 'probes' || saved.stage === 'data') && saved.ctx ? saved : null
  }, [dismissed, scopeCompany, stage, uid, presetLoading])

  /** 嵌入的“接入新传感器”自己的进度（同一标签页内）；和引导的进度一起清。 */
  const taskKey = (c: Context | null | undefined) => (c && user.userId ? sensorTaskKey(user.userId, c.base.organizationId, c.base.id, c.unitId, c.gatewayId) : undefined)
  const clearTaskOf = (c: Context | null | undefined) => clearTask(taskKey(c))
  /** 从头加探头时清掉这台盒子的嵌入进度，只保留“上次保存结果未确认”的记录（原流程靠它用同一请求核对，避免重复保存）。 */
  const clearFresh = (c: Context | null | undefined) => { const key = taskKey(c); if (!pendingSave(restoreTask(key))) clearTask(key) }

  function go(next: GuideStage, nextCtx: Context | null = ctx) {
    if (nextCtx && (next === 'probes' || next === 'data')) setLocation({ station_id: nextCtx.base.id, unit_id: nextCtx.unitId, gateway_id: nextCtx.gatewayId, initial: null, check: null, ...SENSOR_PARAMS })
    setCtx(nextCtx); setStage(next)
    if (next !== 'data') setFocus(undefined)
    if (next === 'probes') setChecking(false)
    else if (checking) return
    if (next === 'done') { writeSaved(uid, null); clearTaskOf(nextCtx); return }
    if (next === 'pick' || !nextCtx || (next === 'data' && doneBox === nextCtx.gatewayId)) { writeSaved(uid, null); return }
    // 保留已记下的这只探头做到哪、哪个型号（同一台盒子时）
    const prior = readSaved(uid, nextCtx.base.organizationId)
    writeSaved(uid, { stage: next, ctx: nextCtx, at: Date.now(), ...(prior?.probe && prior.ctx?.gatewayId === nextCtx.gatewayId ? { probe: prior.probe } : {}) })
  }
  /**
   * 从头加探头（第 1 步选好盒子、带盒子进来且没有上次的进度）：嵌入流程从“选择探头”开始，不自动接着上一只探头。
   * 唯一保留的是“上次保存结果未确认”的记录（原流程靠它用同一请求核对，避免重复保存）。
   */
  function freshProbes(next: Context) {
    // 从“查看为什么没数据”转来时，本机若还留着加探头进度（含别的盒子的），先问继续还是加新探头，不悄悄覆盖
    const saved = checking ? readSaved(uid, next.base.organizationId) : null
    if (saved && (saved.stage === 'probes' || saved.stage === 'data') && saved.ctx) {
      setChecking(false); setFocus(undefined); setScopeCompany(next.base.organizationId)
      setHeldPreset(next); setPickInitial({ stationId: next.base.id, gatewayId: next.gatewayId }); setDismissed(false); setCtx(null); setStage('pick')
      return
    }
    clearFresh(next)
    setDoneBox(null)
    go('probes', next)
  }

  // 带着盒子进来：核对基地后直接到“加探头”或“确认收到数据”；本机有上次的进度时先问
  useEffect(() => {
    if (!start) return
    let live = true
    if (adminApi.mode !== 'api') { setPresetLoading(false); return }
    // 地址栏的基地 / 塘 / 盒子 / 公司要彼此对得上（按服务端数据核对）；对不上就忽略这些参数，回到正常选择，
    // 不显示对不上的塘名，也不写进续做记录
    const ignore = (message: string) => { setPresetError(message); setLocation({ unit_id: null, gateway_id: null, check: null, ...SENSOR_PARAMS }); setPickInitial(undefined) }
    readOnboardingStations(access, 'sensor:create').then(async rows => {
      if (!live) return
      const base = parseBases(rows as Row[]).find(b => b.id === start.stationId)
      const company = fixed || companyId || new URLSearchParams(window.location.search).get('company_id')
      if (!base || (company && base.organizationId !== company)) { ignore('找不到这个盒子所在的基地，或你没有给它加探头的权限。请在下面重新选择。'); return }
      setPickInitial({ stationId: base.id })
      if (start.mode !== 'check') setScopeCompany(current => current || base.organizationId)
      let checked: Context | null = null
      try { checked = await verifyBox(base, start.unitId, start.gatewayId) } catch { if (live) ignore('这个盒子暂时没有核对成功，请在下面重新选择。'); return }
      if (!live) return
      if (!checked) { ignore('地址里的塘或盒子与基地对不上，已忽略。请在下面重新选择。'); return }
      if (start.mode === 'check') { go('data', checked); return }
      const saved = readSaved(uid, base.organizationId)
      if (saved && (saved.stage === 'probes' || saved.stage === 'data') && saved.ctx) { setPickInitial({ stationId: checked.base.id, gatewayId: checked.gatewayId }); setHeldPreset(checked); return }
      freshProbes(checked)
    }).catch(() => { if (live) ignore('授权基地暂时没有读取成功，请在下面重新选择。') })
      .finally(() => { if (live) setPresetLoading(false) })
    return () => { live = false }
    // 预设只在打开时用一次
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // 续做前再按服务端数据核对一次盒子还在不在那口塘（记录可能是旧的）
  const [resuming, setResuming] = useState(false)
  async function continueSaved(saved: Saved) {
    if (!saved.ctx || resuming) return
    setResuming(true)
    try {
      const checked = await verifyBox(saved.ctx.base, saved.ctx.unitId, saved.ctx.gatewayId)
      setDismissed(true); setHeldPreset(null)
      if (checked) { go(saved.stage, checked); return }
      writeSaved(uid, null); clearTaskOf(saved.ctx)
      setPresetError('上次的盒子已经不在那口塘，或你没有权限了。请在下面重新选择。')
    } catch {
      setPresetError('上次的盒子暂时没有核对成功，请稍后再点“继续上次”，或点“加一只新探头”。')
    } finally { setResuming(false) }
  }
  /**
   * “加一只新探头”：清掉上次的进度（含嵌入流程的，只留“上次保存结果未确认”的记录）。
   * 带着盒子来的（设备中心盒子行等）直接到“加探头”；从菜单来的回到第 1 步，按上次的盒子预填。
   */
  function startNew(saved: Saved) {
    writeSaved(uid, null); clearFresh(saved.ctx)
    if (heldPreset) { const box = heldPreset; setPresetError(''); setHeldPreset(null); setDismissed(true); freshProbes(box); return }
    const from = saved.ctx
    if (from) {
      setLocation({ station_id: from.base.id, unit_id: from.unitId, gateway_id: null, initial: null, check: null })
      setPickInitial({ stationId: from.base.id, gatewayId: from.gatewayId })
    }
    setPresetError(''); setHeldPreset(null); setDismissed(true); setCtx(null); setStage('pick')
  }

  function exit() { setLocation(GUIDE_PARAMS); onExit?.() }
  function restart() { if (!checking) { writeSaved(uid, null); clearTaskOf(ctx) } setLocation(GUIDE_PARAMS); setDismissed(true); setFocus(undefined); setCtx(null); setStage('pick') }
  /** 嵌入流程报告进度：收到这只探头的数据就算做完（清掉进度）；否则记下做到哪、哪个型号。 */
  const onTask = useCallback((progress: TaskProgress) => {
    if (checking || !ctx) return
    if (progress.complete) { writeSaved(uid, null); setDoneBox(ctx.gatewayId); return }
    // 已收到数据后又点“加一只新探头”：选型号之前不算新进度
    if (progress.step === 0 && !progress.modelName && doneBox === ctx.gatewayId) return
    if (progress.step > 0) setDoneBox(null)
    writeSaved(uid, { stage: 'probes', ctx, at: Date.now(), probe: { step: progress.step, modelName: progress.modelName } })
  }, [checking, ctx, uid, doneBox])
  /** 确认收到数据：这台盒子的探头都有数据了，进度清掉（不再当成没做完） */
  const onAllReceived = useCallback(() => {
    if (checking || !ctx) return
    const saved = readSaved(uid, ctx.base.organizationId)
    if (saved?.ctx?.gatewayId === ctx.gatewayId) writeSaved(uid, null)
    setDoneBox(ctx.gatewayId)
    clearTaskOf(ctx)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [checking, ctx, uid])

  const scoped = (children: (pond: AdminPondValue) => ReactNode) => {
    if (!ctx) return null
    const baseAccess = companyFunctionAccess(access, ctx.base.organizationId)
    return (
      <PermissionContext.Provider value={baseAccess}>
        <AdminPondScope station={ctx.base} account={user} operation={operationAllowed(baseAccess, '/sensors') ? 'sensors' : 'sensor_create'}>{children}</AdminPondScope>
      </PermissionContext.Provider>
    )
  }
  const gatewayName = (pond: AdminPondValue) => ctx?.gatewayName || pond.gateways.find(g => g.id === ctx?.gatewayId)?.name || ''
  const newFrom = heldPreset ?? resume?.ctx
  /** 加探头 / 确认收到数据：页面上一直写着是哪台盒子，可以换 */
  const boxLine = (name: string, unit: string) => (
    <div className="install-boxline" role="group" aria-label="当前盒子">
      <span>{`当前盒子：${name || '（未命名盒子）'}${unit ? `（${unit}）` : ''}`}</span>
      <Button size="sm" onClick={restart}>换一个盒子</Button>
    </div>
  )

  return (
    <section className={cx('install-guide', stage !== 'pick' && 'install-guide--scoped')} aria-label="加探头">
      <PageHeader title="加探头" description={guideHint(stage, ctx?.gatewayName)}
        actions={onExit ? <Button onClick={exit}>{exitLabel}</Button> : undefined} />
      <Progress stage={stage} />
      {presetError && <p className="install-error" role="alert">{presetError}</p>}
      {resume && (
        <div className="install-panel install-resume-card" role="group" aria-label="上次加探头还没做完">
          <p className="install-panel__title">上次加探头还没做完，接着做还是加一只新探头？</p>
          <div className="install-choices">
            <button type="button" className="install-choice" disabled={resuming} aria-busy={resuming || undefined} onClick={() => void continueSaved(resume)}>
              <span className="install-choice__title">{resumeLabel(resume)}</span>
              <span className="install-choice__desc">{resuming ? '正在核对这个盒子…' : '回到上次停下的地方接着做（会先核对盒子还在不在那口塘）。'}</span>
            </button>
            <button type="button" className="install-choice" disabled={resuming} onClick={() => startNew(resume)}>
              <span className="install-choice__title">加一只新探头</span>
              <span className="install-choice__desc">{heldPreset ? `清掉上次的进度，直接给“${heldPreset.gatewayName || '这台盒子'}”加探头。` : `清掉上次的进度，从第 1 步开始${newFrom?.gatewayName ? `，预选“${newFrom.gatewayName}”` : ''}。`}</span>
            </button>
          </div>
        </div>
      )}

      {stage === 'pick' && !resume && (presetLoading ? <Loading label="正在打开这个盒子…" compact />
        : <PickBox user={user} initial={pickInitial} onPicked={next => freshProbes(next)} onAddBox={onAddBox} onCompany={id => { setScopeCompany(id); announceCompany(id) }} companyId={companyId} />)}

      {stage === 'probes' && ctx && scoped(pond => (
        <div className="install-stage">
          {pond.unit ? (
            <>
              {boxLine(gatewayName(pond), ctx.unitName || pond.unit.name)}
              <SensorOnboardingWorkspace key={pond.scopeKey + ':' + ctx.gatewayId} accountId={user.userId} station={toStation(ctx.base)} gateways={pond.gateways.filter(g => g.id === ctx.gatewayId)} metrics={metrics} roles={user.roles} onProgress={onTask} boxId={ctx.gatewayId} />
              <div className="install-panel install-next">
                <p className="install-muted">{`探头都加好了（可以在上面点“加一只新探头”继续加）？下一步确认${gatewayName(pond) ? `“${gatewayName(pond)}”上` : ''}每只探头都收到数据。`}</p>
                <div className="install-actions">
                  <Button variant="primary" onClick={() => go('data', { ...ctx, gatewayName: gatewayName(pond), unitName: ctx.unitName || pond.unit!.name })}>下一步：确认收到数据</Button>
                </div>
              </div>
            </>
          ) : <Loading label="正在读取塘口…" compact />}
        </div>
      ))}

      {stage === 'data' && ctx && scoped(pond => (
        <div className="install-stage">
          {boxLine(gatewayName(pond), ctx.unitName || pond.unit?.name || '')}
          {pond.unit ? <DataCheck key={ctx.gatewayId} gatewayId={ctx.gatewayId} stationId={ctx.base.id} metrics={metrics} onAllReceived={onAllReceived} focus={focus} roles={user.roles} /> : <Loading label="正在读取塘口…" compact />}
          <div className="install-actions">
            {/* 从“查看为什么没数据”进来时没有“上一只探头”可接着做：从头加 */}
            <Button onClick={() => (checking ? freshProbes(ctx) : go('probes'))}>上一步：加探头</Button>
            {/* 给同一台盒子再加一只：嵌入流程从“选择探头”开始，盒子已预选 */}
            <Button onClick={() => freshProbes(ctx)}>加一只新探头</Button>
            <Button variant="primary" onClick={() => go('done')}>完成</Button>
          </div>
        </div>
      ))}

      {stage === 'done' && (
        <div className="install-panel">
          <div className="install-result" data-tone="ok" role="status">
            <p className="install-panel__title">探头加好了</p>
            <p>{ctx?.gatewayName ? `“${ctx.gatewayName}”上的探头已经接好。` : '探头已经接好。'}设备中心里可以随时查看有没有在传数据。</p>
          </div>
          <div className="install-actions">
            {onExit && <Button variant="primary" onClick={exit}>{exitLabel}</Button>}
            <Button onClick={restart}>给别的盒子加探头</Button>
          </div>
        </div>
      )}
    </section>
  )
}
