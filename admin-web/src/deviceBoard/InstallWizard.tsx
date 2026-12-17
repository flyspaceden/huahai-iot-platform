// 加盒子向导（设备中心）：选公司/基地/塘 → 连接盒子（浏览器串口）→ 自动检测 → 确认绑定 → 完成（看是否已开始上报）。
// 串口、接口、幂等与恢复记录全部复用 useGatewayOnboarding（与旧“新增网关接入”技术页面同一套逻辑），这里只做流程与界面。
// 向导覆盖不了的情况（已有身份的盒子维护、取消/过期后重开、应用槽恢复、新建基地等）走“技术接入页面”。
import { useContext, useEffect, useMemo, useState, type FormEvent } from 'react'
import { AdminPondScope, type AdminPondValue } from '../AdminPondContext'
import { useGatewayOnboarding, onboardingFinal, onboardingLabels, type OnboardingSession } from '../GatewayOnboardingWorkspace'
import { readOnboardingStations } from '../api/http'
import { adminApi } from '../api'
import { isPlatformAdmin } from '../companyContext'
import { CompanyIdContext, useUnsavedGuard } from '../companySelection'
import { companyFunctionAccess, operationAllowed } from '../functionPermissions'
import { PermissionContext } from '../PermissionContext'
import type { AuthenticatedUser } from '../types'
import { bundleLabel, modelSummary } from '../boxModels'
import WifiFields from './WifiFields'
import { announceCompany, dropParams, useCompanyLabels } from './companyScope'
import { Button, Checkbox, EmptyState, ErrorState, Loading, PageHeader, Pill, Select, TextField, cx } from '../design'
import { SerialPortHint, SerialPortTroubleshoot } from '../SerialPortHelp'
import './install-wizard.css'

type Row = Record<string, unknown>
type Base = { id: string; code: string; name: string; organizationId: string; status: 'ACTIVE' | 'INACTIVE' | 'MAINTENANCE' }
const text = (v: unknown) => (typeof v === 'string' ? v : '')

export const INSTALL_STEPS = ['选择塘口或地块', '连接盒子', '自动检测', '确认绑定', '完成'] as const
export type InstallStep = 1 | 2 | 3 | 4 | 5

/** 技术接入页面（旧“新增网关接入”）：向导覆盖不了的情况由运维在这里处理。 */
export function classicOnboardingHref(stationId?: string, unitId?: string) {
  const q = new URLSearchParams({ classic: '1' })
  if (stationId) q.set('station_id', stationId)
  if (stationId && unitId) q.set('unit_id', unitId)
  return '/gateway-onboarding?' + q
}

function StepBar({ step }: { step: InstallStep }) {
  return (
    <ol className="install-steps" aria-label="安装步骤">
      {INSTALL_STEPS.map((label, index) => {
        const n = index + 1
        const state = n < step ? 'done' : n === step ? 'current' : 'todo'
        return (
          <li key={label} className="install-steps__item" data-state={state} aria-current={n === step ? 'step' : undefined}>
            <span className="install-steps__num" aria-hidden="true">{n < step ? '✓' : n}</span>
            <span className="install-steps__label">{label}</span>
          </li>
        )
      })}
    </ol>
  )
}

function Fallback({ stationId, unitId }: { stationId?: string; unitId?: string }) {
  return (
    <p className="install-fallback">
      遇到向导处理不了的情况（盒子已有其他身份需要维护、应用槽需要恢复、取消或过期后要重开同一台、需要新建基地）：
      <a href={classicOnboardingHref(stationId, unitId)}>使用技术接入页面</a>
    </p>
  )
}

/** 第 2–5 步：在已选塘口的范围内，用 useGatewayOnboarding 驱动。 */
/** 盒子已上线后“接着加探头”需要带过去的上下文。 */
export type BoxReady = { base: Base; unitId: string; unitName: string; gatewayId: string; gatewayName: string }
export type InstallBase = Base

function InstallFlow({ user, base, companyName, pond, onStep, onBack, onDone, onBoxReady }: {
  user: AuthenticatedUser; base: Base; companyName: string; pond: AdminPondValue
  onStep: (step: InstallStep) => void; onBack: () => void; onDone?: () => void
  /** 盒子上线后可选的“接着给这个盒子加探头”（加探头是独立的一件事）。 */
  onBoxReady?: (ready: BoxReady) => void
}) {
  const flow = useGatewayOnboarding({ station: base, roles: user.roles, accountId: user.userId, onReady: () => pond.refresh() })
  const { session, sessions, probe, busy, action, loading, error, readError, bundleError, recovery, storageWarning, model, wifi, wifiError, changeWifi, bundles, bundleId, setBundleId,
    confirmed, setConfirmed, progress, canOperate, enabled, serialSupported, portMissing } = flow
  // 登记字段用 hook 的状态：上次创建结果待确认时，已从恢复记录预填并锁定（与技术接入页面一致），确认时发出与原请求相同的内容
  const { name, setName, position, setPosition, sn, setSn } = flow
  const locked = busy || !!recovery.pending || !!recovery.error
  const [nameError, setNameError] = useState('')
  const [confirmStep, setConfirmStep] = useState(false)
  const phase = session?.phase ?? ''
  const unfinished = sessions.filter(s => !onboardingFinal.has(s.phase) && s.phase !== 'CANCEL_PENDING')

  // 步骤由接入进度决定；只有“检测完 → 确认绑定”这一步需要用户点“下一步”
  useEffect(() => { if (!probe) setConfirmStep(false) }, [probe])
  const view: 'connect' | 'detect' | 'confirm' | 'done' | 'ended' =
    !session ? 'connect'
      : ['WAITING_DEVICE', 'READY'].includes(phase) ? 'done'
        : onboardingFinal.has(phase) || phase === 'CANCEL_PENDING' ? 'ended'
          : probe ? (confirmStep ? 'confirm' : 'detect')
            : action === 'install' && ['PROVISIONING', 'INSTALL_READY', 'INSTALLING'].includes(phase) ? 'confirm' : 'connect'
  const step: InstallStep = view === 'connect' || view === 'ended' ? 2 : view === 'detect' ? 3 : view === 'confirm' ? 4 : 5
  useEffect(() => { onStep(step) }, [step, onStep])

  const gateway = session ? pond.gateways.find(g => g.id === session.gateway_id) : undefined
  const reporting = gateway?.lastSeen && gateway.lastSeen !== '—' ? `已开始上报，最近一次 ${gateway.lastSeen}` : '还没有收到数据'

  function create(event: FormEvent) {
    event.preventDefault()
    if (!name.trim()) { setNameError('请给盒子起个名字，例如“1号塘设备柜”'); return }
    setNameError('')
    flow.createSession({ name, position, serial: sn })
  }

  const messages = (
    <>
      {/* 没选到串口时用下面的排查清单代替这句报错 */}
      {error && !(portMissing && view === 'connect') && <p className="install-error" role="alert">{error}</p>}
      {readError && <p className="install-error" role="alert">{readError}</p>}
      {recovery.error && <p className="install-error" role="alert">{recovery.error}</p>}
      {recovery.pending && <p className="install-muted" role="status">上次登记的结果还没确认，下面是当时填写的内容（已锁定）；点“确认上次创建”核对上次结果，不会重复创建。</p>}
      {storageWarning && <p className="install-muted" role="status">{storageWarning}</p>}
      {session?.error_code && <p className="install-error" role="alert">上一步没有完成，请保留本次安装继续处理。</p>}
    </>
  )
  const serialMissing = !serialSupported && (
    <ErrorState title="这个浏览器不能连接盒子" compact
      message="连接盒子要用浏览器的串口功能（Web Serial）。请在电脑上用最新版 Chrome 或 Edge 打开后台（地址须以 https 开头），手机和其他浏览器不支持。" />
  )

  if (loading && !session) return <Loading label="正在读取安装进度…" compact />

  if (view === 'connect') return (
    <div className="install-panel">
      {messages}
      {!session && (
        <>
          {!!unfinished.length && (
            <div className="install-resume">
              <p className="install-panel__title">这口塘还有没装完的盒子</p>
              <ul className="install-resume__list">
                {unfinished.map((s: OnboardingSession) => (
                  <li key={s.id}><span className="install-resume__name">{s.name}</span><Pill dot={false}>{onboardingLabels[s.phase] ?? '状态待核对'}</Pill>
                    <Button size="sm" disabled={busy || !!recovery.pending} onClick={() => flow.selectSession(s)}>{`继续安装：${s.name}`}</Button></li>
                ))}
              </ul>
            </div>
          )}
          {enabled ? (
            <form className="install-form" onSubmit={create} noValidate>
              <p className="install-panel__title">给新盒子登记一下</p>
              <TextField label="盒子名称" required maxLength={120} value={name} error={nameError} disabled={locked}
                onChange={e => setName(e.target.value)} placeholder="例如：1号塘设备柜" />
              <TextField label="安装位置（选填）" maxLength={200} value={position} disabled={locked}
                onChange={e => setPosition(e.target.value)} placeholder="例如：塘边设备柜" />
              <TextField label="机身序列号（选填）" maxLength={128} value={sn} disabled={locked}
                onChange={e => setSn(e.target.value)} />
              <div className="install-actions">
                <Button onClick={onBack} disabled={busy}>上一步</Button>
                <Button type="submit" variant="primary" loading={busy} disabled={!!recovery.error}>{recovery.pending ? '确认上次创建' : '下一步：连接盒子'}</Button>
              </div>
            </form>
          ) : <EmptyState title="没有新增盒子的权限" description="这口塘停用了，或你的账号不能在这里新增盒子。请联系公司负责人。" compact action={<Button onClick={onBack}>上一步</Button>} />}
        </>
      )}
      {session && (
        <>
          <p className="install-panel__title">{`连接盒子：${session.name}`}</p>
          <ol className="install-howto">
            <li>给盒子接上电源。</li>
            <li>用 USB 线把盒子接到这台电脑；如果开着 Thonny，先断开它的连接。</li>
            <li>点下面的“连接盒子”，在浏览器弹出的窗口里选中盒子的串口，再点“连接”。</li>
          </ol>
          {serialSupported && <SerialPortHint />}
          {serialMissing}
          {['PROVISIONING', 'INSTALL_READY', 'INSTALLING'].includes(phase) && <p className="install-muted" role="status">这台盒子的安装还没做完，重新连接后可以接着装。</p>}
          {progress && <p className="install-muted" role="status">{progress}</p>}
          <div className="install-actions">
            <Button variant="primary" loading={busy} disabled={!serialSupported || !canOperate} onClick={flow.connect}>{action === 'connect' ? '正在连接…' : '连接盒子'}</Button>
            <Button variant="text" disabled={busy || !canOperate} onClick={flow.cancel}>取消本次安装</Button>
          </div>
          {portMissing && serialSupported && <SerialPortTroubleshoot onRetry={flow.connect} disabled={busy || !canOperate} />}
        </>
      )}
    </div>
  )

  if (view === 'detect' && probe) return (
    <div className="install-panel">
      {messages}
      <p className="install-panel__title">已检测到盒子</p>
      <dl className="install-facts">
        <div><dt>型号</dt><dd>{model ? modelSummary(model) : probe.hardware}</dd></div>
        <div><dt>厂商固件</dt><dd>{probe.vendor_firmware}</dd></div>
        <div><dt>盒子编号</dt><dd className="install-mono">{probe.uid}</dd></div>
        <div><dt>剩余存储</dt><dd>{`${Math.floor(probe.free_bytes / 1024)} KiB`}</dd></div>
        <div><dt>探头</dt><dd>盒子上线后，在“添加探头”里自动识别已接好的探头（型号、测点、地址）。</dd></div>
      </dl>
      {model?.network_mode === 'LTE' && <p className="install-muted">安装前装好 SIM 卡和 4G 天线。</p>}
      {probe.existing_identity && <p className="install-muted" role="status">这台盒子装过程序，安装时会核对是不是同一次安装；不是的话请用技术接入页面维护。</p>}
      <div className="install-actions">
        <Button onClick={flow.stop} disabled={busy}>上一步</Button>
        <Button variant="primary" disabled={busy} onClick={() => setConfirmStep(true)}>下一步：确认绑定</Button>
      </div>
    </div>
  )

  if (view === 'confirm') return (
    <div className="install-panel">
      {messages}
      <p className="install-panel__title">确认把这台盒子绑定到下面这口塘</p>
      <dl className="install-facts">
        <div><dt>公司</dt><dd>{companyName}</dd></div>
        <div><dt>基地</dt><dd>{base.name}</dd></div>
        <div><dt>塘口</dt><dd>{pond.unit?.name || pond.unit?.code || '—'}</dd></div>
        <div><dt>盒子</dt><dd>{session?.name}{session?.install_position ? `（${session.install_position}）` : ''}</dd></div>
        {probe && <div><dt>型号与编号</dt><dd><span>{model ? modelSummary(model) : probe.hardware} · </span><span className="install-mono">{probe.uid}</span></dd></div>}
      </dl>
      {probe && model?.network_mode === 'WIFI' && <WifiFields value={wifi} error={wifiError} disabled={busy} onChange={changeWifi} />}
      {phase === 'DETECTED' && (
        <>
          {!bundles.length && !loading && <p className="install-muted" role="status">还没有可用的安装版本，请联系管理员。</p>}
          {bundleError && <p className="install-muted" role="status">{bundleError}</p>}
          <Select label="安装版本" value={bundleId} disabled={busy} placeholder="请选择已核验的版本" onChange={e => setBundleId(e.target.value)}
            options={bundles.map(b => ({ value: b.bundle_id, label: bundleLabel(b) }))} />
        </>
      )}
      <Checkbox label="我已核对盒子、基地和塘口，同意安装通用程序并绑定" checked={confirmed} disabled={busy} onChange={e => setConfirmed(e.target.checked)} />
      {progress && <p className="install-muted" role="status">{progress}</p>}
      <div className="install-actions">
        {busy ? <Button onClick={flow.stop}>停止安装</Button> : <Button onClick={() => setConfirmStep(false)}>上一步</Button>}
        <Button variant="primary" loading={busy} disabled={!probe || !confirmed || (phase === 'DETECTED' && !bundleId)} onClick={flow.install}>安装并绑定</Button>
      </div>
    </div>
  )

  if (view === 'done' && session) return (
    <div className="install-panel">
      {messages}
      <div className="install-result" data-tone={phase === 'READY' ? 'ok' : 'info'} role="status">
        <p className="install-panel__title">{phase === 'READY' ? '盒子已上线，安装完成' : '程序已装好，正在等盒子上线'}</p>
        <p>{phase === 'READY' ? '平台已确认盒子身份和程序正常。' : '请保持盒子通电和网络；每 5 秒自动刷新一次，一般几分钟内上线。'}</p>
      </div>
      <dl className="install-facts">
        <div><dt>盒子</dt><dd>{session.name}</dd></div>
        <div><dt>接入状态</dt><dd>{onboardingLabels[phase] ?? '状态待核对'}</dd></div>
        <div><dt>数据上报</dt><dd>{pond.gatewaysLoading ? '正在读取…' : gateway ? reporting : '还没有收到数据（盒子上线后才会出现）'}</dd></div>
      </dl>
      <p className="install-muted">本塘的数据以探头实际上报为准；还没装探头时不会有读数。</p>
      <div className="install-actions">
        <Button disabled={busy || loading} onClick={() => { void flow.refresh(); pond.refresh() }}>刷新</Button>
        {/* 加探头是另一件事：这里只是顺手的可选入口，不是必经步骤 */}
        {phase === 'READY' && onBoxReady && pond.unit && flow.canAddSensors && (
          <Button onClick={() => onBoxReady({ base, unitId: pond.unit!.unit_id, unitName: pond.unit!.name || pond.unit!.code || '', gatewayId: session.gateway_id, gatewayName: session.name })}>接着给这个盒子加探头</Button>
        )}
        {phase === 'READY' && !onBoxReady && flow.canAddSensors && flow.sensorHref && <a className="ds-btn ds-btn--secondary" href={flow.sensorHref}><span className="ds-btn__label">添加探头</span></a>}
        {onDone && <Button variant="primary" onClick={onDone}>完成</Button>}
      </div>
    </div>
  )

  return (
    <div className="install-panel">
      {messages}
      <EmptyState title={phase === 'EXPIRED' ? '这次安装已过期' : phase === 'CANCEL_PENDING' ? '正在取消这次安装' : '这次安装已取消'}
        description="可以给新盒子重新登记；同一台盒子要重开，请用技术接入页面。" compact
        action={<Button onClick={() => flow.selectSession(null)}>重新开始</Button>} />
    </div>
  )
}

export default function InstallWizard({ user, onExit, exitLabel = '返回设备中心', embedded = false, onBoxReady, companyId }: { user: AuthenticatedUser; onExit?: () => void; exitLabel?: string
  /** 没有顶栏可选公司的地方（本地样张）预填的公司；不传时读地址栏 company_id。平台管理员仍可改。 */
  companyId?: string
  /** 嵌在设备中心里：不显示自己的页头。 */
  embedded?: boolean
  onBoxReady?: (ready: BoxReady) => void }) {
  const access = useContext(PermissionContext)
  // 后台里公司由顶栏定，只列这家公司的基地
  const fixed = useContext(CompanyIdContext)
  const [bases, setBases] = useState<Base[] | null>(null)
  const [loadError, setLoadError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [company, setCompany] = useState('')
  const [baseId, setBaseId] = useState(() => new URLSearchParams(window.location.search).get('station_id') ?? '')
  const [picked, setPicked] = useState(false)
  const [step, setStep] = useState<InstallStep>(1)
  useUnsavedGuard(picked && step < 5)

  useEffect(() => {
    let live = true
    setLoadError('')
    if (adminApi.mode !== 'api') { setBases([]); return }
    readOnboardingStations(access, 'gateway:create')
      .then(rows => {
        if (!live) return
        const list = (rows as Row[]).filter(r => text(r.station_id) && text(r.organization_id)).map(r => ({
          id: text(r.station_id), code: text(r.station_code), name: text(r.name) || text(r.station_code), organizationId: text(r.organization_id),
          status: (r.status === 'ACTIVE' ? 'ACTIVE' : r.status === 'MAINTENANCE' ? 'MAINTENANCE' : 'INACTIVE') as Base['status'],
        })).filter(b => !fixed || b.organizationId === fixed)
        setBases(list)
        const requested = list.find(b => b.id === new URLSearchParams(window.location.search).get('station_id'))
        const companies = [...new Set(list.map(b => b.organizationId))]
        // 公司按当前上下文预填：所选基地的公司 → 设备中心 / 地址栏的公司 → 只有一家时就是它
        const wanted = fixed || companyId || new URLSearchParams(window.location.search).get('company_id') || ''
        setCompany(requested?.organizationId ?? (companies.includes(wanted) ? wanted : companies.length === 1 ? companies[0] : ''))
        setBaseId(requested?.id ?? (list.length === 1 ? list[0].id : ''))
        // 地址栏没有基地、只残留塘口参数时，对不上，去掉（带基地的由塘口范围自己核对）
        if (!new URLSearchParams(window.location.search).get('station_id')) dropParams(['unit_id'])
        // 地址栏的基地不是顶栏这家公司的：去掉
        else if (fixed && !requested) dropParams(['station_id', 'unit_id'])
      })
      .catch(() => { if (live) setLoadError('授权基地暂时没有读取成功，请稍后重试。') })
    return () => { live = false }
  }, [access, attempt, companyId, fixed])

  const companies = useMemo(() => [...new Set((bases ?? []).map(b => b.organizationId))], [bases])
  // 公司定下来（预填或改选）时同步到地址栏并通知顶栏
  useEffect(() => { if (company) announceCompany(company) }, [company])
  const companyLabel = useCompanyLabels(companies)
  // 先按权限定范围：平台管理员先选公司 → 基地 → 塘；公司账号（只有自己公司）直接选基地 → 塘
  const chooseCompany = !fixed && (isPlatformAdmin(user.roles) || companies.length > 1)
  const inCompany = (bases ?? []).filter(b => (company ? b.organizationId === company : !chooseCompany))
  const base = inCompany.find(b => b.id === baseId)
  // 按所选基地所属公司收窄权限（与旧技术页面一致）
  const baseAccess = base ? companyFunctionAccess(access, base.organizationId) : access
  const canStart = base ? operationAllowed(baseAccess, '/gateway-onboardings', 'POST', user.roles.some(r => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR'].includes(r))) : false
  const shownStep: InstallStep = picked ? step : 1

  const pickers = (
    <>
      {chooseCompany && (
        <Select label="公司" value={company} placeholder="请选择公司" disabled={picked}
          onChange={e => { setCompany(e.target.value); setBaseId('') }} options={companies.map(id => ({ value: id, label: companyLabel(id) }))} />
      )}
      <Select label="基地" value={base ? base.id : ''} placeholder={chooseCompany && !company ? '先选公司' : inCompany.length ? '请选择基地' : '没有可选的基地'} disabled={picked || !inCompany.length}
        onChange={e => setBaseId(e.target.value)} options={inCompany.map(b => ({ value: b.id, label: b.name + (b.status === 'ACTIVE' ? '' : '（未启用）') }))} />
    </>
  )

  return (
    <section className={cx('install-wizard', picked && 'install-wizard--locked')} aria-label="加盒子">
      {!embedded && <PageHeader title="加盒子" description="五步：选塘口，用 USB 连接盒子，自动检测型号，确认绑定，等它上线开始上报数据。只装盒子也可以，探头之后随时再加。"
        actions={onExit ? <Button onClick={onExit}>{exitLabel}</Button> : undefined} />}
      <StepBar step={shownStep} />
      {loadError && <ErrorState title="没有读取成功" message={loadError} onRetry={() => setAttempt(n => n + 1)} compact />}
      {!bases && !loadError && <Loading label="正在读取可安装的基地…" compact />}
      {bases && !bases.length && <EmptyState title="没有可以安装盒子的基地" description="请先在“基地”里建好基地，或请管理员给你开通新增盒子的权限。" compact />}
      {bases && !!bases.length && !base && (
        <div className="install-pickers">{pickers}
          <p className="install-muted">{chooseCompany && !company ? '先选公司，再选基地和塘口。' : '先选基地，再选塘口。'}</p>
        </div>
      )}
      {base && (
        <PermissionContext.Provider value={baseAccess}>
        <AdminPondScope station={base} account={user} operation={canStart ? 'gateway_create' : 'gateways'} leading={pickers}>
          {pond => !picked ? (
            <div className="install-panel">
              <p className="install-panel__title">{pond.unit ? `装在：${base.name} · ${pond.unit.name || pond.unit.code || '未命名塘'}` : '请在上方选塘口'}</p>
              {pond.unit && !pond.canWrite && <p className="install-error" role="alert">这口塘或基地停用了，不能装新盒子。</p>}
              <div className="install-actions">
                <Button variant="primary" disabled={!pond.unit || !pond.canWrite} onClick={() => { setPicked(true); setStep(2) }}>下一步：连接盒子</Button>
              </div>
            </div>
          ) : pond.unit ? (
            <InstallFlow key={pond.scopeKey} user={user} base={base} companyName={companyLabel(base.organizationId)} pond={pond}
              onStep={setStep} onBack={() => { setPicked(false); setStep(1) }} onDone={onExit} onBoxReady={onBoxReady} />
          ) : <p className="install-error" role="alert">塘口已变化，请返回上一步重新选择。</p>}
        </AdminPondScope>
        </PermissionContext.Provider>
      )}
      <Fallback stationId={base?.id} unitId={new URLSearchParams(window.location.search).get('unit_id') ?? undefined} />
    </section>
  )
}
