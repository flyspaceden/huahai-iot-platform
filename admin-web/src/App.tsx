import {abbreviateIdentifier} from './identifierText'
import {isOpaqueIdentifier} from './identifierText'
import OverviewPage from './overview/OverviewPage'
import OrganizationPage from './organizations/OrganizationPage'
import './people-management.css'
import './asset-workspace.css'
import Identifier from './Identifier'
import { sourceLabel, uiText } from './uiText'
import {AdminPondScope,usePondApi,type AdminPondValue} from './AdminPondContext'
import { companyFunctionAccess, operationAllowed } from './functionPermissions'
import { PermissionContext } from './PermissionContext'
import { Component, Suspense, lazy, useCallback, useContext, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type React from 'react'
import { adminApi } from './api'
import { stationActivity } from './stationActivity'
import { AdminRoleContext, ActionAvailabilityContext, MutationPanel, RelationContext, SESSION_ENDED_EVENT, ServerBindingContext, canRole, errorText, sessionEnded, sourceSummary, type Detail } from './governanceShared'
import { AdvicePage, CorrectionPage, InspectionPage, IngressPage, ProtocolPage } from './GovernancePages'
import { AuditPage, HealthPage, RecoveryPage } from './system/SystemPages'
import PhoneLogin from './PhoneLogin'
import QrLogin from './QrLogin'
import { httpQrClient, createDemoQrClient } from './api/qrLogin'
import PasswordInput from './PasswordInput'
import AdminTopbar from './AdminTopbar'
import CompanyScope from './CompanyScope'
import { accessibleCompanyIds, companyPages, isPlatformAdmin, platformPages, rememberCompanyNames, resetCompanyNames, soleCompanyOf, topbarCompany, useCompanyNames } from './companyContext'
import { openBase } from './places/places.api'
import { CompanyIdContext, FARM_COMPANY_EVENT, resetCompanySelection, switchCompany, useCompanyChoice, type MyCompany } from './companySelection'
import { resetTopbarContext } from './AdminTopbar'
import { ScopeBar, StationSelect, defaultStation, rememberStation, rememberedStation, resetPondProbe, stationScopedPages, stationWithPonds, type PondProbeOperation } from './stationScope'
import { GUIDE_QUERY_KEYS, clearProbeProgress } from './deviceBoard/addProbeProgress'
import { cellSearchText } from './formValues'
import DemoCapabilities from './DemoCapabilities'
import AdminSidebar, { adminNavGroups, adminPageHref, adminPageAllowed, farmSidePages, hiddenPages, initialAdminPage, retiredAdminPage, type AdminPage } from './AdminSidebar'
import RetiredFeature from './RetiredFeature'
import type { BoxReady } from './deviceBoard/InstallWizard'
import { useOnboardingCompanies, useStationCompany } from './deviceBoard/companyScope'
import { useAlertBadge } from './alerts/useAlertBadge'
import { useMemberAuthority } from './peopleBoard/useMemberAuthority'
import './shell.css'
import { Button, FormRow, TextField } from './design'
import { sessionCoordinator, sessionTabId } from './api/sessionCoordinator'
import { HISTORY_FOCUS_EVENT } from './api/readQueue'
import type { AdminSnapshot, AdminSnapshotOptions, AuthenticatedUser, Gateway, Sensor, Station } from './types'

const routeCode = {
  ScreenWorkspace: () => import('./ScreenWorkspace'),
  AssetWorkspace: () => import('./AssetWorkspace').then(module => ({ default: module.AssetWorkspace })),
  TelemetryExplorer: () => import('./TelemetryExplorer'),
  ApprovalWorkspace: () => import('./ApprovalWorkspace'),
  AlertWorkspace: () => import('./AlertWorkspace').then(module => ({ default: module.AlertWorkspace })),
  MqttWorkspace: () => import('./MqttWorkspace'),
  SensorConfigurationWorkspace: () => import('./SensorConfigurationWorkspace'),
  SensorInventoryWorkspace: () => import('./SensorInventoryWorkspace'),
  SensorOnboardingWorkspace: () => import('./SensorOnboardingWorkspace'),
  SensorOnboardingPortal: () => import('./SensorOnboardingPortal'),
  GatewayApplicationWorkspace: () => import('./GatewayApplicationWorkspace'),
  GatewayOnboardingWorkspace: () => import('./GatewayOnboardingWorkspace'),
  GatewayOnboardingPortal: () => import('./GatewayOnboardingPortal'),
  FarmWorkspace: () => import('./FarmWorkspace'),
  PlacesWorkspace: () => import('./places/PlacesWorkspace'),
  PondBoardWorkspace: () => import('./pondBoard/PondBoardWorkspace'),
  DeviceBoardWorkspace: () => import('./deviceBoard/DeviceBoardWorkspace'),
  DevicesWorkspace: () => import('./devices/DevicesWorkspace').then(module => ({ default: module.DevicesWorkspace })),
  AddWeather: () => import('./devices/install/AddWeather').then(module => ({ default: module.AddWeather })),
  ProbeModels: () => import('./platformOps/ProbeModels').then(module => ({ default: module.ProbeModels })),
  AppVersions: () => import('./platformOps/AppVersions').then(module => ({ default: module.AppVersions })),
  AccessCheck: () => import('./platformOps/AccessCheck').then(module => ({ default: module.AccessCheck })),
  AddProbeGuide: () => import('./deviceBoard/AddProbeGuide'),
  InstallWizard: () => import('./deviceBoard/InstallWizard'),
  PeopleWorkspace: () => import('./peopleBoard/PeopleWorkspace'),
  RoleSettingsPage: () => import('./roles/RoleSettingsPage'),
  PlatformSettingsPage: () => import('./platform/PlatformSettingsPage'),
  InsurersPage: () => import('./insurers/InsurersPage'),
  CropsPage: () => import('./crops/CropsPage'),
  BillingPage: () => import('./billing/BillingPage'),
  CompanySettingsPage: () => import('./company/CompanySettingsPage'),
  AiMembershipPage: () => import('./aiMembership/AiMembershipPage'),
  AlertList: () => import('./alerts/AlertList'),
  AlertSettings: () => import('./alerts/AlertSettings'),
  ProtocolWorkspace: () => import('./ProtocolWorkspace'),
  CalibrationWorkspace: () => import('./CalibrationWorkspace').then(module => ({ default: module.CalibrationWorkspace })),
  ReviewWorkspace: () => import('./ReviewWorkspace').then(module => ({ default: module.ReviewWorkspace })),
}
const ScreenWorkspace = lazy(routeCode.ScreenWorkspace)
const AssetWorkspace = lazy(routeCode.AssetWorkspace)
const TelemetryExplorer = lazy(routeCode.TelemetryExplorer)
const ApprovalWorkspace = lazy(routeCode.ApprovalWorkspace)
const AlertWorkspace = lazy(routeCode.AlertWorkspace)
const MqttWorkspace = lazy(routeCode.MqttWorkspace)
const SensorConfigurationWorkspace = lazy(routeCode.SensorConfigurationWorkspace)
const SensorInventoryWorkspace = lazy(routeCode.SensorInventoryWorkspace)
const SensorOnboardingWorkspace = lazy(routeCode.SensorOnboardingWorkspace)
const SensorOnboardingPortal = lazy(routeCode.SensorOnboardingPortal)
const GatewayApplicationWorkspace = lazy(routeCode.GatewayApplicationWorkspace)
const GatewayOnboardingWorkspace = lazy(routeCode.GatewayOnboardingWorkspace)
const GatewayOnboardingPortal = lazy(routeCode.GatewayOnboardingPortal)
const FarmWorkspace = lazy(routeCode.FarmWorkspace)
const PlacesWorkspace = lazy(routeCode.PlacesWorkspace)
const PondBoardWorkspace = lazy(routeCode.PondBoardWorkspace)
const DeviceBoardWorkspace = lazy(routeCode.DeviceBoardWorkspace)
const DevicesWorkspace = lazy(routeCode.DevicesWorkspace)
const AddWeather = lazy(routeCode.AddWeather)
const ProbeModels = lazy(routeCode.ProbeModels)
const AppVersions = lazy(routeCode.AppVersions)
const AccessCheck = lazy(routeCode.AccessCheck)
const AddProbeGuide = lazy(routeCode.AddProbeGuide)
const InstallWizard = lazy(routeCode.InstallWizard)
const PeopleWorkspace = lazy(routeCode.PeopleWorkspace)
const RoleSettingsPage = lazy(routeCode.RoleSettingsPage)
const PlatformSettingsPage = lazy(routeCode.PlatformSettingsPage)
const InsurersPage = lazy(routeCode.InsurersPage)
const CropsPage = lazy(routeCode.CropsPage)
const BillingPage = lazy(routeCode.BillingPage)
const CompanySettingsPage = lazy(routeCode.CompanySettingsPage)
const AiMembershipPage = lazy(routeCode.AiMembershipPage)
const AlertList = lazy(routeCode.AlertList)
const AlertSettings = lazy(routeCode.AlertSettings)
const ProtocolWorkspace = lazy(routeCode.ProtocolWorkspace)
const CalibrationWorkspace = lazy(routeCode.CalibrationWorkspace)
const ReviewWorkspace = lazy(routeCode.ReviewWorkspace)

class RouteChunkBoundary extends Component<{ children: React.ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() { return { failed: true } }
  render() {
    return this.state.failed ? <section className="page-section" role="alert"><p>页面加载失败，请重新加载后重试。</p><Button onClick={() => window.location.reload()}>重新加载页面</Button></section> : this.props.children
  }
}
function RouteContent({ children }: { children: React.ReactNode }) {
  return <RouteChunkBoundary><Suspense fallback={<p className="loading" role="status">正在加载页面…</p>}>{children}</Suspense></RouteChunkBoundary>
}

type Page = AdminPage
const pageCode: Partial<Record<Page, Array<() => Promise<unknown>>>> = {
  farm: [routeCode.FarmWorkspace], ponds: [routeCode.PondBoardWorkspace], devices: [routeCode.DeviceBoardWorkspace], device: [routeCode.DevicesWorkspace], 'add-weather': [routeCode.AddWeather], 'probe-models': [routeCode.ProbeModels], 'app-versions': [routeCode.AppVersions], 'access-check': [routeCode.AccessCheck], 'add-box': [routeCode.InstallWizard], 'add-probe': [routeCode.AddProbeGuide], people: [routeCode.PeopleWorkspace], 'company-settings': [routeCode.CompanySettingsPage], 'ai-membership': [routeCode.AiMembershipPage], roles: [routeCode.RoleSettingsPage], 'platform-settings': [routeCode.PlatformSettingsPage], insurers: [routeCode.InsurersPage], crops: [routeCode.CropsPage], billing: [routeCode.BillingPage],
  alerts: [routeCode.AlertList], 'alert-settings': [routeCode.AlertSettings],
  stations: [routeCode.PlacesWorkspace], gateways: [routeCode.AssetWorkspace],
  'gateway-onboarding': [routeCode.GatewayOnboardingWorkspace], mqtt: [routeCode.MqttWorkspace],
  'sensor-config': [routeCode.SensorConfigurationWorkspace], 'sensor-templates': [routeCode.SensorOnboardingWorkspace],
  'gateway-apps': [routeCode.GatewayApplicationWorkspace], sensors: [routeCode.SensorInventoryWorkspace],
  telemetry: [routeCode.TelemetryExplorer], security: [routeCode.AlertWorkspace], corrections: [routeCode.ReviewWorkspace],
  protocol: [routeCode.ProtocolWorkspace], approvals: [routeCode.ApprovalWorkspace], advice: [routeCode.ReviewWorkspace],
}
const snapshotRefreshMs = 30_000
const pagesUsingStationSummary = new Set<Page>(['overview', 'protocol', 'audit', 'recovery', 'approvals', 'ingress'])
const pageSnapshotModules: Partial<Record<Page, AdminSnapshotOptions['modules']>> = {
  overview: ['approvals', 'advice'],
  gateways: ['approvals'], sensors: ['protocol'], 'sensor-config': ['protocol'], 'sensor-templates': ['protocol'],
  inspections: ['inspections', 'batches', 'approvals'],
  approvals: ['approvals', 'batches'],
  telemetry: ['protocol'], ingress: [], security: ['security'], corrections: ['corrections'],
  protocol: ['protocol'], health: ['health'], recovery: ['recovery'], advice: ['advice'], audit: ['audit'],
}
export function loginDestination(user: AuthenticatedUser, preservePath: boolean) {
  const access = user.functionAccess
  // 保险电脑账号只能进保险大屏：不论从哪个地址进来、要不要保留原地址，一律落到这里
  if (access?.surface_mode === 'INSURER_SCREEN') return '/screens/insurer'
  const backend = access?.route_permissions
    ? access.surface_mode === 'BACKEND_AND_SCREEN' && access.effective_permissions.includes('surface.backend.access')
    : !user.roles.every(role => ['VIEWER', 'STATION_OPERATOR'].includes(role))
  const deviceRole = user.roles.some(role => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR'].includes(role))
  const screen = access?.route_permissions ? access.effective_permissions.includes('surface.screen.access')
    : user.roles.some(role => ['PLATFORM_SUPER_ADMIN', 'AUDITOR', 'ORG_ADMIN', 'STATION_OPERATOR', 'VIEWER'].includes(role))
  const { pathname, search, hash } = window.location
  if (preservePath && (
    pathname === '/gateway-onboarding' && (access?.route_permissions ? adminPageAllowed('gateway-onboarding', access) : deviceRole)
    || pathname === '/sensor-onboarding' && (access?.route_permissions ? adminPageAllowed('sensor-templates', access) : deviceRole)
    || /^\/(screens|screen-settings)(\/|$)/.test(pathname) && screen
    || pathname === '/' && new URLSearchParams(search).has('workspace') && backend && adminPageAllowed(initialAdminPage(search), access, isPlatformAdmin(user.roles))
  )) return pathname + search + hash
  if (backend) {
    // 农事侧页面（需公司成员身份）不抢默认落点，保持原有优先进入后台已授权功能的行为。
    const entries = adminNavGroups.flatMap(group => group.entries)
    const farmSide = farmSidePages
    // “加盒子”“加探头”是轻量引导页，也不抢默认落点（只能新增盒子的账号仍落到原接入入口）
    const platform = isPlatformAdmin(user.roles)
    const first = (entries.find(([page]) => !farmSide.includes(page) && !['add-box', 'add-probe'].includes(page) && adminPageAllowed(page, access, platform))
      ?? entries.find(([page]) => adminPageAllowed(page, access, platform)))?.[0]
    if (first && first !== 'overview') return adminPageHref(first)
  }
  return '/'
}

/**
 * 顶栏 AI 额度细线“查看额度”：切到 AI 会员页后把地址栏 company_id 写成细线那家公司，
 * AI 会员页按地址栏选公司，打开的就是弹窗里写的那家。切页被拦下（地址栏不是 AI 会员页）时不改。
 */
function pinAiMembershipCompany(company: string) {
  const q = new URLSearchParams(window.location.search)
  if (!company || q.get('workspace') !== 'ai-membership' || q.get('company_id') === company) return
  q.set('company_id', company)
  window.history.replaceState(window.history.state, '', window.location.pathname + '?' + q + window.location.hash)
}

/** 菜单“基地”总是回到列表：去掉打开着的基地和别的页面带来的 station_id。切页被拦下时不改地址栏。 */
function openBaseList(page: Page, navigate: (page: Page) => void) {
  if (page !== 'stations') navigate('stations')
  if (new URLSearchParams(window.location.search).get('workspace') === 'stations') openBase(null, page !== 'stations')
}

/** 加盒子完成后“接着给这个盒子加探头”：把基地 / 塘 / 盒子写进地址栏，再切到加探头（加探头从地址栏读这台盒子）。 */
function continueToProbes(ready: BoxReady, navigate: (page: Page) => void) {
  const q = new URLSearchParams(window.location.search)
  q.set('station_id', ready.base.id); q.set('unit_id', ready.unitId); q.set('gateway_id', ready.gatewayId)
  window.history.replaceState(null, '', window.location.pathname + '?' + q)
  navigate('add-probe')
}

function serverBindings(data: AdminSnapshot): Record<string, Record<string, unknown>> {
  const result: Record<string, Record<string, unknown>> = {}
  for (const item of data.gateways) result[`resource:gateway:${item.code}`] = { version: item.version, status: item.rawStatus }
  for (const item of data.batches) result[`resource:batch:${item.name}`] = { version: item.version, status: item.rawStatus }
  for (const item of data.inspections) result[`resource:inspection:${item.id}`] = { version: item.version, status: item.rawStatus, payload_hash: item.payloadHash }
  for (const item of data.approvals) {
    result[`/change-requests/${item.id}/reviews`] = { payload_hash: item.payloadHash }
    result[`/change-requests/${item.id}/apply`] = { payload_hash: item.payloadHash }
    if (item.rawStatus !== 'APPROVED') continue
    const apply = { change_request_id: item.id, payload_hash: item.payloadHash }
    if (item.action === 'gateway.activate') result[`/gateways/${item.objectId}/activate`] = apply
    if (item.action === 'gateway.revoke') result[`/gateways/${item.objectId}/revoke`] = apply
    if (item.action === 'inspection.finalize') result[`/inspections/${item.objectId}/finalize`] = apply
    if (item.action === 'batch.cancel') result[`/batches/${item.objectId}/cancel`] = apply
  }
  for (const item of data.advice) result[`/decision-advice/${item.id}/review`] = { evidence_set_hash: item.evidenceSetHash }
  for (const item of data.telemetryCorrections) result[`/telemetry-corrections/${item.id}/review`] = {
    payload_hash: item.payloadHash,
    object_hash: item.objectHash,
    scope_hash: item.scopeHash,
    leaf_hash: item.leafHash,
  }
  for (const item of data.protocolChanges) {
    result[`/metric-change-requests/${item.id}/review`] = { payload_hash: item.payloadHash, object_hash: item.objectHash, scope_hash: item.scopeHash, base_version: item.baseVersion }
    result[`/metric-change-requests/${item.id}/apply`] = { payload_hash: item.payloadHash, object_hash: item.objectHash, scope_hash: item.scopeHash }
  }
  return result
}

function actionAvailability(data: AdminSnapshot): Record<string, boolean> {
  const result: Record<string, boolean> = {}
  for (const item of data.advice) {
    result[`/decision-advice/${item.id}/review`] = item.rawStatus === 'PENDING_REVIEW'
    result[`/decision-advice/${item.id}/expire`] = ['PENDING_REVIEW', 'APPROVED'].includes(item.rawStatus ?? '') && Date.parse(item.validUntil) <= Date.now()
  }
  for (const item of data.telemetryCorrections) {
    result[`/telemetry-corrections/${item.id}/review`] = item.rawStatus === 'PENDING_REVIEW'
    result[`/telemetry-corrections/${item.id}/revoke`] = item.rawStatus === 'APPROVED' && item.operation === 'APPLY'
  }
  for (const item of data.protocolChanges) {
    result[`/metric-change-requests/${item.id}/review`] = item.rawStatus === 'PENDING_REVIEW'
    result[`/metric-change-requests/${item.id}/apply`] = item.rawStatus === 'APPROVED'
  }
  return result
}

function SourceTag({ source }: { source: string }) {
  const title = source === 'TEST_GENERATOR'
    ? '当前界面使用测试生成数据，并非现场设备接入'
    : source === 'ADMIN_MANAGED'
      ? '记录由管理后台建档，现场传感器数据尚未验收'
      : `数据来源：${sourceLabel(source)}`
  return <span className="source-tag" title={title}>{sourceLabel(source)}</span>
}

function Status({ children }: { children: string }) {
  const label = uiText(children)
  const tone = label === '高' || label.includes('拒绝') || label.includes('离线') || label.includes('隔离') || label.includes('故障') ? 'danger' : label === '中' || label.includes('测试') || label.includes('待') || label === '数据较早' || label.includes('关注') || label.includes('维护') ? 'warn' : label.includes('正常') || label.includes('在线') || label.includes('批准') || label.includes('启用') || label.includes('缓解') || label.includes('通过') ? 'good' : 'muted'
  return <span className={`status ${tone}`}><i aria-hidden="true" />{label}</span>
}

function Drawer({ detail, onClose }: { detail: Detail; onClose: () => void }) {
  const drawerRef = useRef<HTMLElement>(null)
  useEffect(() => {
    if (!detail) return
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const drawer = drawerRef.current
    drawer?.focus()
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        onClose()
        return
      }
      if (event.key !== 'Tab' || !drawer) return
      const focusable = Array.from(
        drawer.querySelectorAll<HTMLElement>('button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])'),
      )
      if (focusable.length === 0) return
      const first = focusable[0]
      const last = focusable[focusable.length - 1]
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault()
        last.focus()
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault()
        first.focus()
      }
    }
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('keydown', onKeyDown)
      previous?.focus()
    }
  }, [detail, onClose])
  if (!detail) return null
  return <div className="drawer-layer" role="presentation" onMouseDown={onClose}>
    <aside ref={drawerRef} className="evidence-drawer" role="dialog" aria-modal="true" aria-labelledby="evidence-drawer-title" tabIndex={-1} onMouseDown={(event) => event.stopPropagation()}>
      <div className="drawer-head"><div><h2 id="evidence-drawer-title">{detail.title}</h2><span>{isOpaqueIdentifier(detail.subtitle)?<Identifier value={detail.subtitle}/>:detail.subtitle}</span></div><button className="icon-button" onClick={onClose} aria-label="关闭证据抽屉">×</button></div>
      <dl>{detail.facts.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{/(?:编号|标识|校验值|记录号|序列号)$/.test(label)||isOpaqueIdentifier(value) ? <Identifier value={String(value ?? '未提供')} label={label}/> : uiText(value)}</dd></div>)}</dl>
      {detail.technicalFacts&&<details><summary>资料来源</summary><dl>{detail.technicalFacts.map(([label,value])=><div key={label}><dt>{label}</dt><dd><Identifier value={value} label={label}/></dd></div>)}</dl></details>}
      {detail.actions&&<div className="drawer-actions">{detail.actions}</div>}
      {detail.note && <div className="boundary-note"><strong>操作边界</strong><p>{detail.note}</p></div>}
      <div className="drawer-actions"><Button onClick={onClose}>返回列表</Button></div>
    </aside>
  </div>
}

/** 登录页与侧栏共用的品牌标记。 */
function BrandMark() {
  return <span className="admin-nav-mark" aria-hidden="true"><svg viewBox="0 0 48 48"><circle cx="24" cy="24" r="21" /><path d="M12 29c8-1 14-6 19-14 2 9-2 17-12 21M18 31c5-7 10-11 17-14" /></svg></span>
}

function Login({ onDone }: { onDone: (user: AuthenticatedUser) => void }) {
  // 在线模式默认微信扫码；演示模式默认仍是演示账号密码（扫码页同样可进，用假数据）
  const [mode, setMode] = useState<'qr' | 'sms' | 'password'>(adminApi.mode === 'api' ? 'qr' : 'password')
  const qrClient = useMemo(() => adminApi.mode === 'api' ? httpQrClient : createDemoQrClient(), [])
  // 只有密码一步；服务端仍要求身份验证器（开关打开的环境）时才出现验证码一步，不再提供恢复码入口
  const [phase, setPhase] = useState<'password' | 'mfa'>('password')
  const [loginName, setLoginName] = useState(adminApi.mode === 'demo' ? 'reviewer' : '')
  const [password, setPassword] = useState(adminApi.mode === 'demo' ? 'demo-only' : '')
  const [code, setCode] = useState('')
  const [error, setError] = useState('')
  const passwordId = useId()
  const submit = async (event: React.FormEvent) => {
    event.preventDefault(); setError('')
    try {
      if (phase === 'password') {
        const result = await adminApi.login({ loginName, password })
        if (result.mfaRequired) { setPhase('mfa'); return }
        if (!result.user) throw new Error('AUTH_RESPONSE_INVALID')
        onDone(result.user)
        return
      }
      onDone(await adminApi.verifyMfa(code))
    } catch (reason) {
      const invalid = reason instanceof Error && /AUTH_MFA_INVALID|AUTH_INVALID_CREDENTIALS/.test(reason.message)
      setError(invalid ? (phase === 'password' ? '账号或密码不正确' : '验证码不正确，请重试') : errorText(reason, '登录没有成功，请检查后重试'))
    }
  }
  if (mode === 'qr') return <QrLogin client={qrClient} onDone={onDone} onSms={adminApi.mode === 'api' ? () => setMode('sms') : undefined} onPassword={() => setMode('password')} />
  if (mode === 'sms') return <PhoneLogin onDone={onDone} onPassword={() => setMode('password')} onQr={() => setMode('qr')} />
  return <main className="login-page admin-app"><section className="login-panel" aria-labelledby="login-title">
    <div className="login-brand"><BrandMark /><div><b>华海AI农业物联网</b><span>管理后台</span></div></div>
    <h1 id="login-title">{phase === 'password' ? '登录管理后台' : '验证身份'}</h1>
    {adminApi.mode === 'demo' ? <div className="source-banner"><SourceTag source="TEST_GENERATOR" /> <span>本演示仅使用隔离测试数据。</span></div> : <div className="source-banner"><strong>在线管理模式</strong><span>登录后只显示当前账户获授权的组织与基地。</span></div>}
    <form className="login-form" onSubmit={submit} noValidate>
      {phase === 'password' ? <>
        <TextField label="账号或手机号" autoFocus value={loginName} onChange={(e) => setLoginName(e.target.value)} autoComplete="username" />
        <FormRow label="密码" htmlFor={passwordId}><PasswordInput id={passwordId} className="ds-control ds-input" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" /></FormRow>
        {adminApi.mode === 'demo' && <p className="help">隔离演示账号：reviewer（审核）或 controller（控制）；演示密码 demo-only。</p>}
      </> : <>
        <TextField label="6 位验证代码" autoFocus inputMode="numeric" maxLength={6} value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))} />
      </>}
      {error && <p className="form-error" role="alert">{error}</p>}
      <Button variant="primary" type="submit" block>{phase === 'password' ? '登录并进入' : '验证并进入'}</Button>
    </form>
    <div className="qr-login__switch"><Button variant="text" onClick={() => setMode('qr')}>微信扫码登录</Button>{adminApi.mode === 'api' && <Button variant="text" onClick={() => setMode('sms')}>短信验证码登录</Button>}</div>
  </section></main>
}

const pondSelectionRequired = (data: AdminSnapshot, module: keyof AdminSnapshot['moduleAvailability']) => !data.moduleAvailability[module] && data.moduleReasons?.[module] === '请先选择塘口'

function EmptyState({ title, description, onRetry }: { title: string; description: string; onRetry?: () => void }) {
  return <main className="empty-state"><h1>{title}</h1><p>{description}</p>{onRetry && <Button variant="primary" onClick={onRetry}>重新加载</Button>}</main>
}

function ModuleUnavailable({ name, reason = '模块暂不可用' }: { name: string; reason?: '无权限' | '模块暂不可用' | '请先选择塘口' | '当前页面未读取' }) {
  const denied = reason === '无权限'
  return <section className="page-section"><header className="page-title"><div><h1>{name}</h1><span>{denied ? '当前账号无权查看此模块。' : reason === '当前页面未读取' ? '资料尚未读取，暂不能判断当前状态。' : '此模块暂未接入。'}</span></div><SourceTag source="UNAVAILABLE" /></header><div className="boundary-note"><strong>{reason}</strong><p>{denied ? '请联系公司负责人核对查看权限。' : '请检查当前基地及服务状态。'}</p></div></section>
}

export function StationPage({ stations, roles, onRefresh, onDetail }: { stations: Station[]; roles?: string[]; onRefresh?: () => void; onDetail: (detail: Detail) => void }) {
  const contextRoles = useContext(AdminRoleContext)
  const canManage = canRole(roles ?? contextRoles, ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR'])
  return <><ListPage title="基地" source={stations[0]?.source ?? 'UNAVAILABLE'} headers={['基地', '组织', '状态', '数据来源', '最新事实']} rows={stations.map((item) => [<span className="identified-row" ><button className="row-link" onClick={() => onDetail({ title: item.name, subtitle: item.code, facts: [['组织', item.organization], ['状态', item.status], ['版本', String(item.version ?? '待提供')], ['网关 / 传感器', `${item.gatewayCount ?? '未提供'} / ${item.sensorCount ?? '未提供'}`], ['数据来源', sourceLabel(item.source)], ['最新事实', item.freshness]], note: '基地对象不能物理删除；状态变更需要服务端状态机与审计。' })}>{item.name}<small>{abbreviateIdentifier(String(item.code??'—'))}</small></button><Identifier className="identifier-tools-only" value={String(item.code??'—')}/></span>, item.organization, <Status>{item.status}</Status>, <SourceTag source={item.source} />, item.freshness])} /><section className="mutation-stack"><MutationPanel title="新建基地" path="/stations" fields={[{ name: 'organization_id', label: '组织 ID', required: true }, { name: 'station_code', label: '基地编码', required: true }, { name: 'name', label: '名称', required: true }, { name: 'station_type', label: '类型', kind: 'select', required: true, options: ['CROP', 'LIVESTOCK', 'POULTRY', 'AQUACULTURE', 'LAB', 'MIXED'] }, { name: 'subtype', label: '子类型' }, { name: 'province', label: '省' }, { name: 'city', label: '市' }, { name: 'district', label: '区县' }, { name: 'latitude', label: '纬度', kind: 'number' }, { name: 'longitude', label: '经度', kind: 'number' }]} impact="新增一个基地并进入受控状态机" enabled={canManage} onSuccess={onRefresh} />{stations.map((item) => <div key={`station-${item.code}`} className="mutation-pair"><MutationPanel title={`修改 ${item.name}`} path={`/stations/${item.code}`} method="PATCH" version={item.version} fields={[{ name: 'name', label: '名称' }, { name: 'subtype', label: '子类型' }, { name: 'province', label: '省' }, { name: 'city', label: '市' }, { name: 'district', label: '区县' }, { name: 'latitude', label: '纬度', kind: 'number' }, { name: 'longitude', label: '经度', kind: 'number' }]} impact={`仅修改 ${item.name} 的允许元数据`} enabled={canManage} onSuccess={onRefresh} /><MutationPanel title={`变更 ${item.name} 状态`} path={`/stations/${item.code}/transition`} version={item.version} fields={[{ name: 'target_status', label: '目标状态', kind: 'select', required: true, options: ['INACTIVE', 'ACTIVE', 'MAINTENANCE'] }]} highRisk impact={`${item.name} 的生产接入状态`} enabled={canManage} onSuccess={onRefresh} /></div>)}</section></>
}

export function GatewayPage({ gateways, roles, onRefresh, onDetail }: { gateways: Gateway[]; roles?: string[]; onRefresh?: () => void; onDetail: (detail: Detail) => void }) {
  const contextRoles = useContext(AdminRoleContext)
  const canManage = canRole(roles ?? contextRoles, ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR'])
  return <><ListPage title="网关" source={sourceSummary(gateways)} intro="网关激活、凭证轮换和永久撤销均需变更申请；此页面不显示任何密钥。" headers={['网关', '所属基地', '设备序列号', '状态', '数据来源', '最后数据']} rows={gateways.map((item) => [<span className="identified-row" ><button className="row-link" onClick={() => onDetail({ title: item.name, subtitle: item.code, facts: [['所属基地', item.stationCode], ['序列号', item.serialNo], ['固件', item.firmware], ['版本', String(item.version ?? '待提供')], ['状态', item.status], ['数据来源', sourceLabel(item.source)], ['最后数据', item.lastSeen]], note: '管理端不展示网关密钥。激活与撤销应通过已批准、哈希一致的变更申请。' })}>{item.name}<small>{abbreviateIdentifier(String(item.code??'—'))}</small></button><Identifier className="identifier-tools-only" value={String(item.code??'—')}/></span>, item.stationCode, item.serialNo, <Status>{item.status}</Status>, <SourceTag source={item.source} />, item.lastSeen])} /><section className="mutation-stack"><MutationPanel title="新建网关" path="/gateways" fields={[{ name: 'station_id', label: '基地 ID', required: true }, { name: 'gateway_code', label: '网关编码', required: true }, { name: 'node_id', label: '节点 ID', required: true }, { name: 'serial_no', label: '序列号' }, { name: 'firmware_version', label: '固件版本' }]} impact="新增待激活网关建档" enabled={canManage} onSuccess={onRefresh} />{gateways.map((item) => <div key={`gateway-${item.code}`} className="mutation-pair"><MutationPanel title={`更新 ${item.name}`} path={`/gateways/${item.code}`} method="PATCH" version={item.version} fields={[{ name: 'serial_no', label: '序列号' }, { name: 'firmware_version', label: '固件版本' }]} impact={`修改 ${item.name} 的允许元数据`} enabled={canManage} onSuccess={onRefresh} /><MutationPanel title={`隔离 ${item.name}`} path={`/gateways/${item.code}/quarantine`} method="POST" version={item.version} fields={[{ name: 'reason', label: '原因', required: true }]} highRisk impact={`暂停 ${item.name} 的接入解释`} enabled={canManage} onSuccess={onRefresh} /><MutationPanel title={`激活 ${item.name}`} path={`/gateways/${item.code}/activate`} version={item.version} fields={[{ name: 'change_request_id', label: '已批准变更申请 ID', required: true }, { name: 'payload_hash', label: '申请 内容校验码（64位）', required: true }]} highRisk impact={`按批准申请激活 ${item.name}`} enabled={canManage} onSuccess={onRefresh} /><MutationPanel title={`撤销 ${item.name}`} path={`/gateways/${item.code}/revoke`} version={item.version} fields={[{ name: 'change_request_id', label: '已批准变更申请 ID', required: true }, { name: 'payload_hash', label: '申请 内容校验码（64位）', required: true }]} highRisk impact={`永久撤销 ${item.name}，不可恢复`} enabled={canManage} onSuccess={onRefresh} /></div>)}</section></>
}

function ListPage({ title, source, intro, headers, rows, loading = false }: { title: string; source: string; intro?: string; headers: string[]; rows: React.ReactNode[][]; loading?: boolean }) {
  const [query, setQuery] = useState('')
  const [page, setPage] = useState(0)
  const filtered = rows.filter(row => cellSearchText(row).toLocaleLowerCase().includes(query.toLocaleLowerCase()))
  const pages = Math.max(1, Math.ceil(filtered.length / 20))
  const current = Math.min(page, pages - 1)
  return <section className="page-section"><header className="page-title"><div><h1>{title}</h1>{intro && <span>{intro}</span>}</div><SourceTag source={source} /></header><div className="asset-toolbar"><label>搜索{title}<input aria-label={`搜索${title}`} placeholder="名称、状态或编号" value={query} onChange={e => { setQuery(e.target.value); setPage(0) }} /></label>{query && <Button type="button" onClick={() => { setQuery(''); setPage(0) }}>清除搜索</Button>}<span role="status">{query ? '本次加载匹配 ' : '已加载 '}{filtered.length} 条</span></div><div className="table-frame"><table><thead><tr>{headers.map((header) => <th key={header}>{header}</th>)}</tr></thead><tbody>{filtered.slice(current * 20, current * 20 + 20).map((row, index) => <tr key={index}>{row.map((cell, cellIndex) => <td key={cellIndex} data-label={headers[cellIndex]}>{typeof cell==='string'&&isOpaqueIdentifier(cell)?<Identifier value={cell} label={headers[cellIndex]}/>:cell}</td>)}</tr>)}</tbody></table></div>{!loading && !filtered.length && <p className="boundary-note">{query ? '没有匹配结果，请调整搜索条件。' : '当前范围暂无记录。'}</p>}{pages > 1 && <div className="asset-pagination"><Button disabled={current === 0} onClick={() => setPage(current - 1)}>上一页</Button><span>第 {current + 1}/{pages} 页</span><Button disabled={current === pages - 1} onClick={() => setPage(current + 1)}>下一页</Button></div>}</section>
}

// 公司管理页“更多”里的启用/停用面板（页面已拆到 organizations/OrganizationPage.tsx）。
export const organizationTransition = (item: AdminSnapshot['organizations'][number], onSuccess: () => void, enabled: boolean) => <MutationPanel title={item.status==='INACTIVE'?'启用公司':'停用公司'} path={'/organizations/'+encodeURIComponent(item.id)+'/transition'} version={item.version} fields={[]} fixedPayload={{target_status:item.status==='INACTIVE'?'ACTIVE':'INACTIVE'}} enabled={enabled} stateAllowed={['ACTIVE','INACTIVE'].includes(item.status)} submitLabel={item.status==='INACTIVE'?'启用':'确认停用'} highRisk={item.status==='ACTIVE'} confirmationText={'我确认停用“'+item.name+'”，公司成员将无法访问，历史资料保留。'} impact={'变更“'+item.name+'”的启用状态'} onSuccess={onSuccess}/>

export function SensorPage({ sensors, roles, onRefresh, onDetail }: { sensors: Sensor[]; roles?: string[]; onRefresh?: () => void; onDetail: (detail: Detail) => void }) {
  const contextRoles = useContext(AdminRoleContext)
  const activeRoles = roles ?? contextRoles
  const canManage = canRole(activeRoles, ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR'])
  const canCalibrate = canRole(activeRoles, ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN'])
  const [selectedCode, setSelectedCode] = useState(sensors[0]?.code ?? '')
  const selected = sensors.find((item) => item.code === selectedCode) ?? sensors[0]
  const displayName = (item: Sensor) => {
    const metricName = (item.metric.split('·')[1] ?? item.metric).trim().split(/\s+/)[0]
    return item.name.includes('演示数据源') && metricName ? metricName + '传感器' : item.name
  }
  return <><ListPage title="传感器" source={sourceSummary(sensors)} headers={['传感器', '指标', '当前值', '标定', '状态', '数据来源']} rows={sensors.map((item) => [<span className="identified-row" ><button className="row-link" onClick={() => onDetail({ title: displayName(item), subtitle: item.code, facts: [['所属基地', item.stationCode], ['指标', item.metric], ['当前值', item.value], ['标定', item.calibration], ['状态', item.status], ['数据来源', sourceLabel(item.source)]] })}>{displayName(item)}<small>{abbreviateIdentifier(String(item.code??'—'))}</small></button><Identifier className="identifier-tools-only" value={String(item.code??'—')}/></span>, item.metric, item.value, item.calibration, <Status>{item.status}</Status>, <SourceTag source={item.source} />])} /><section className="mutation-stack"><MutationPanel title="新建传感器" path="/sensors" fields={[{ name: 'gateway_id', label: '网关编号', required: true }, { name: 'sensor_code', label: '传感器编号', required: true }, { name: 'metric_code', label: '指标编码', kind: 'number', required: true }, { name: 'modbus_address', label: '通信地址', kind: 'number' }, { name: 'install_position', label: '安装位置' }]} impact="新增未启用传感器档案" enabled={canManage} onSuccess={onRefresh} />{selected && <div className="workspace-block"><label>选择需要维护的传感器<select value={selected.code} onChange={(event) => setSelectedCode(event.target.value)}>{sensors.map((item) => <option key={item.code} value={item.code}>{displayName(item)}（{abbreviateIdentifier(String(item.code??'—'))}）</option>)}</select></label><div className="mutation-pair"><MutationPanel title="修改传感器资料" path={'/sensors/' + selected.code} method="PATCH" version={selected.version} fields={[{ name: 'metric_code', label: '指标编码', kind: 'number' }, { name: 'modbus_address', label: '通信地址', kind: 'number' }, { name: 'install_position', label: '安装位置' }]} impact="修改所选传感器资料" enabled={canManage} onSuccess={onRefresh} /><MutationPanel title="变更传感器状态" path={'/sensors/' + selected.code + '/transition'} version={selected.version} fields={[{ name: 'target_status', label: '目标状态', kind: 'select', required: true, options: ['INACTIVE', 'ACTIVE', 'CALIBRATION_DUE', 'FAULT'] }]} highRisk impact="变更所选传感器生产状态" enabled={canManage} onSuccess={onRefresh} /><MutationPanel title="登记传感器标定" path={'/sensors/' + selected.code + '/calibrations'} fields={[{ name: 'version_label', label: '标定版本', required: true }, { name: 'calibrated_by', label: '标定人员', required: true }, { name: 'calibrated_at', label: '标定时间', required: true }, { name: 'valid_from', label: '生效时间', required: true }, { name: 'source_type', label: '标定来源', kind: 'select', required: true, options: ['LAB', 'MANUAL', 'LEGACY_IMPORT'] }, { name: 'calibration_purpose', label: '标定用途', kind: 'select', required: true, options: ['SENSOR_MEASUREMENT', 'FEEDER_DURATION_TO_KG'] }, { name: 'quality_status', label: '标定质量', kind: 'select', required: true, options: ['VERIFIED', 'UNVERIFIED', 'REJECTED'] }, { name: 'evidence_hash', label: '证据校验码', required: true }, { name: 'parameters', label: '标定参数', kind: 'json', required: true, placeholder: '{"offset":0}' }]} highRisk impact="建立不可变标定版本" enabled={canCalibrate} onSuccess={onRefresh} /></div></div>}</section></>
}

export function LegacyApprovals({ approvals, roles, onRefresh, onDetail }: { approvals: AdminSnapshot['approvals']; roles: string[]; onRefresh: () => void; onDetail: (detail: Detail) => void }) {
  const canCreate = canRole(roles, ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR', 'INSPECTOR'])
  const canReview = canRole(roles, ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'REVIEWER'])
  return <><ListPage title="待审批" source={sourceSummary(approvals)} intro="申请人和审核人必须为不同人员，系统保留完整审批证据。" headers={['申请', '对象', '申请人', '状态', '来源']} rows={approvals.map((item) => [<span className="identified-row" ><button className="row-link" onClick={() => onDetail({ title: uiText(item.type), subtitle: item.id, facts: [['对象', item.target], ['申请人', item.applicant], ['状态', item.status], ['审批规则', item.policy]] })}>{uiText(item.type)}<small>{abbreviateIdentifier(String(item.id??'—'))}</small></button><Identifier className="identifier-tools-only" value={String(item.id??'—')}/></span>, item.target, item.applicant, <Status>{item.status}</Status>, <SourceTag source={item.source} />])} /><section className="mutation-stack">{approvals.map((item) => <div className="mutation-pair" key={item.id}><MutationPanel title={'提交申请 ' + item.id} path={'/change-requests/' + item.id + '/submit'} fields={[]} highRisk impact="提交申请并冻结内容" enabled={canCreate} stateAllowed={item.rawStatus === 'DRAFT'} onSuccess={onRefresh} /><MutationPanel title={'审核申请 ' + item.id} path={'/change-requests/' + item.id + '/reviews'} fields={[{ name: 'decision', label: '审核决定', kind: 'select', required: true, options: ['APPROVE', 'REJECT'] }]} highRisk impact="审核该申请" enabled={canReview} stateAllowed={item.rawStatus === 'PENDING_REVIEW'} onSuccess={onRefresh} /><MutationPanel title={'应用申请 ' + item.id} path={'/change-requests/' + item.id + '/apply'} fields={[]} highRisk impact="应用已批准申请" enabled={canReview} stateAllowed={item.rawStatus === 'APPROVED'} onSuccess={onRefresh} /></div>)}</section></>
}

export function TelemetryPage({ telemetry, onDetail }: { telemetry: AdminSnapshot['telemetry']; onDetail: (detail: Detail) => void }) {
  return <ListPage title="实时与历史遥测" source={sourceSummary(telemetry)} intro="遥测原值只读。发现错误时请提交更正申请；批准更正不会覆盖原值。" headers={['指标', '传感器', '数值', '时间', '类型', '来源']} rows={telemetry.map((item) => [<span className="identified-row" ><button className="row-link" onClick={() => onDetail({ title: item.metric, subtitle: item.id, facts: [['基地', item.stationCode], ['传感器', item.sensorCode], ['原始数值', item.value], ['观测时间', item.observedAt], ['记录类型', item.kind], ['来源', sourceLabel(item.source)]], note: '当前记录为只读原始事实。任何校正都必须指向此 ID，保留原值并经过不同人员审批。' })}>{item.metric}<small>{abbreviateIdentifier(String(item.id??'—'))}</small></button><Identifier className="identifier-tools-only" value={String(item.id??'—')}/></span>, item.sensorCode, item.value, item.observedAt, item.kind, <SourceTag source={item.source} />])} />
}

export function LegacySecurityPage({ alerts, roles, onRefresh, onDetail }: { alerts: AdminSnapshot['securityAlerts']; roles?: string[]; onRefresh?: () => void; onDetail: (detail: Detail) => void }) {
  const contextRoles = useContext(AdminRoleContext)
  const canAck = canRole(roles ?? contextRoles, ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR', 'CONTROL_OPERATOR'])
  const canResolve = canRole(roles ?? contextRoles, ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'REVIEWER'])
  return <><ListPage title="系统安全事件" source={sourceSummary(alerts)} intro="告警处理必须核验影响范围与证据；前端只展示状态，不伪造确认、封禁或远程设备操作。" headers={['告警', '级别', '状态', '发现时间', '来源']} rows={alerts.map((item) => [<span className="identified-row" ><button className="row-link" onClick={() => onDetail({ title: item.title, subtitle: item.id, facts: [['基地范围', item.stationCode ?? '系统范围'], ['级别', item.severity], ['状态', item.status], ['版本', String(item.version ?? '待提供')], ['发现时间', item.detectedAt], ['来源', sourceLabel(item.source)]], note: '高风险处理需申请、影响分析、证据和确认；本系统不执行封禁、急停或设备指令。' })}>{item.title}<small>{abbreviateIdentifier(String(item.id??'—'))}</small></button><Identifier className="identifier-tools-only" value={String(item.id??'—')}/></span>, <Status>{item.severity}</Status>, <Status>{item.status}</Status>, item.detectedAt, <SourceTag source={item.source} />])} /><section className="mutation-stack">{alerts.map((item) => <div key={`alert-${item.id}`} className="mutation-pair"><MutationPanel title={`确认 ${item.id}`} path={`/alerts/${item.id}/ack`} version={item.version} fields={[{ name: 'conclusion', label: '确认结论' }, { name: 'evidence_ref', label: '证据引用' }]} highRisk impact={`记录 ${item.id} 已被人工确认`} enabled={canAck} onSuccess={onRefresh} /><MutationPanel title={`处置 ${item.id}`} path={`/alerts/${item.id}/resolve`} version={item.version} fields={[{ name: 'conclusion', label: '处置结论', required: true }, { name: 'evidence_ref', label: '证据引用', required: true }]} highRisk impact={`将 ${item.id} 标记为已解决`} enabled={canResolve} onSuccess={onRefresh} /><MutationPanel title={`抑制 ${item.id}`} path={`/alerts/${item.id}/suppress`} version={item.version} fields={[{ name: 'conclusion', label: '抑制结论', required: true }, { name: 'evidence_ref', label: '证据引用', required: true }]} highRisk impact={`抑制 ${item.id} 的后续告警`} enabled={canResolve} onSuccess={onRefresh} /></div>)}</section></>
}

const pondPages=new Set<Page>(['gateways','gateway-onboarding','mqtt','sensor-config','sensor-templates','gateway-apps','sensors','telemetry'])
function PondDeviceContent({page,station,data,user,pond,onPage,onRefresh}:{page:Page;station?:Station;data:AdminSnapshot;user:AuthenticatedUser;pond:AdminPondValue;onPage:(page:Page)=>void;onRefresh:()=>void}){
 const api=usePondApi(),[legacy,setLegacy]=useState<Sensor[]>([]),[legacyError,setLegacyError]=useState(''),[legacyScope,setLegacyScope]=useState<AdminPondValue['scope']|null>(null),[legacyLoading,setLegacyLoading]=useState(false),[legacyRefresh,setLegacyRefresh]=useState(0)
 const refresh=()=>{pond.refresh();onRefresh()}
 const refreshLegacy=()=>{setLegacyLoading(true);setLegacyRefresh(v=>v+1)}
 useEffect(()=>setLegacyScope(null),[page])
 useEffect(()=>{let active=true;const controller=new AbortController();setLegacy([]);setLegacyError('');setLegacyLoading(false);if(page!=='sensors'||!station?.id||!pond.unit||legacyScope!==pond.scope)return()=>controller.abort();setLegacyLoading(true);void api.read<Record<string,unknown>[]>(`/sensors?station_id=${encodeURIComponent(station.id)}`,controller.signal).then(rows=>{if(!active)return;if(!Array.isArray(rows))throw new Error('ADMIN_RESPONSE_INVALID');const str=(v:unknown)=>typeof v==='string'?v:'';setLegacy(rows.map(row=>({id:str(row.sensor_id),code:str(row.sensor_code),unitId:pond.unit!.unit_id,gatewayId:str(row.gateway_id),stationCode:station.code,name:str(row.install_position)||str(row.sensor_code),metricCode:typeof row.metric_code==='number'?row.metric_code:undefined,metric:data.protocolMetrics.find(m=>m.code===String(row.metric_code))?.name??String(row.metric_code),modbusAddress:typeof row.modbus_address==='number'?row.modbus_address:undefined,installPosition:str(row.install_position),rawStatus:str(row.status),value:'未读取历史值',status:'需关注',calibration:'查看标定资料',freshness:'时间未记录',source:'UNKNOWN',version:typeof row.version==='number'?row.version:undefined}))) }).catch(()=>{if(active){setLegacy([]);setLegacyError('旧版档案读取失败，请重试')}}).finally(()=>{if(active)setLegacyLoading(false)});return()=>{active=false;controller.abort()}},[page,pond.scope,legacyScope,legacyRefresh])
 if(!pond.unit)return <p className="boundary-note">请先选择塘口</p>
 const scoped={...data,gateways:pond.gateways,sensors:legacy,telemetry:[]},navigate=(next:Page,gatewayId?:string)=>{if(['gateway-onboarding','sensor-templates'].includes(next))window.location.assign(adminPageHref(next,station?.id,pond.unit!.unit_id,gatewayId));else onPage(next)}
 const role=(roles:string[])=>user.roles.some(r=>roles.includes(r))
 return <>{pond.gatewaysLoading&&<p role="status">正在读取本塘设备…</p>}{pond.gatewaysError&&<p role="alert">{pond.gatewaysError}</p>}{page==='gateways'?<AssetWorkspace kind="gateways" data={scoped} currentStationCode={station?.code} roles={user.roles} onRefresh={refresh} createAction={()=>navigate('gateway-onboarding')} maintenance={key=><><MutationPanel title="隔离网关" path={`/gateways/${encodeURIComponent(key)}/quarantine`} version={pond.gateways.find(g=>g.code===key)?.version} fields={[{name:'reason',label:'隔离原因',required:true}]} highRisk impact="暂停所选网关接入解释" enabled={role(['PLATFORM_SUPER_ADMIN','ORG_ADMIN','STATION_OPERATOR'])} onSuccess={refresh}/>{['activate','revoke'].map(action=><MutationPanel key={action} title={action==='activate'?'应用网关激活申请':'应用网关撤销申请'} path={`/gateways/${encodeURIComponent(key)}/${action}`} version={pond.gateways.find(g=>g.code===key)?.version} fields={[{name:'change_request_id',label:'批准申请',required:true},{name:'payload_hash',label:'系统内容绑定',required:true}]} highRisk impact="执行已有批准申请" enabled={role(['PLATFORM_SUPER_ADMIN','ORG_ADMIN','REVIEWER'])} onSuccess={refresh}/>)}</>}/>:page==='gateway-onboarding'?<GatewayOnboardingWorkspace accountId={user.userId} station={station} roles={user.roles} onReady={()=>{refresh();onPage('sensor-config')}}/>:page==='mqtt'?<MqttWorkspace station={station} gateways={pond.gateways} roles={user.roles}/>:page==='sensor-config'?<SensorConfigurationWorkspace station={station} gateways={pond.gateways} roles={user.roles} metrics={data.protocolMetrics}/>:page==='sensor-templates'?<SensorOnboardingWorkspace accountId={user.userId} station={station} gateways={pond.gateways} roles={user.roles} metrics={data.protocolMetrics} onInventory={()=>onPage('sensors')}/>:page==='gateway-apps'?<GatewayApplicationWorkspace station={station} gateways={pond.gateways} roles={user.roles}/>:page==='sensors'?<SensorInventoryWorkspace station={station} data={scoped} roles={user.roles} onAdd={gatewayId=>navigate('sensor-templates',gatewayId)} onRefresh={refreshLegacy} legacyLoading={legacyLoading} legacyError={legacyError} onLegacyViewChange={show=>{setLegacyScope(show?pond.scope:null);if(show)setLegacyLoading(true)}} legacyMaintenance={key=>{const sensor=legacy.find(s=>s.code===key);return sensor&&<><MutationPanel title="变更传感器状态" path={`/sensors/${encodeURIComponent(key)}/transition`} version={sensor.version} fields={[{name:'target_status',label:'目标状态',kind:'select',required:true,options:['INACTIVE','ACTIVE','CALIBRATION_DUE','FAULT']}]} highRisk impact="改变所选传感器档案状态" enabled={role(['PLATFORM_SUPER_ADMIN','ORG_ADMIN','STATION_OPERATOR'])} onSuccess={refreshLegacy}/><CalibrationWorkspace sensor={sensor} roles={user.roles} onRefresh={refreshLegacy}/></>}}/>:page==='telemetry'?<TelemetryExplorer stations={station?[station]:[]} telemetry={[]} metrics={data.protocolMetrics} currentStationCode={station?.code}/>:null}</>
}

/**
 * 公司级页面（塘总览/设备中心/人员/预警/提醒设置/更多农事功能/人员高级设置）在外壳与侧栏层按合并权限放行；
 * 每家公司的权限由页面自己判断（无权限只显示在页面里，用户可以从顶栏切回别的公司）。
 * 不能按地址栏 company_id 收窄：选中一家没有权限的公司后，侧栏入口和整页都会被换成“无权限”。
 */
const companyLevelPage = (page: Page) => companyPages.includes(page)
/** 不需要管理数据的页面：直接用精简外壳，不读管理快照。 */
const companyShellPages: readonly Page[] = [...farmSidePages, 'stations', 'roles', 'platform-settings', 'insurers', 'crops', 'billing', 'add-box', 'add-probe', 'add-weather', 'probe-models', 'app-versions', 'access-check']
/** 选地方、加设备的引导页：没有基地数据也能打开，公司可以不是自己加入的。 */
const guidePages: readonly Page[] = ['add-box', 'add-probe', 'add-weather']

/** 有基地可看的公司；名字取公司资料或基地行，都没有时不显示编号。 */
function companiesOfStations(data: AdminSnapshot): MyCompany[] {
  const named = new Map<string, string>()
  for (const { organizationId: id, organization } of data.stations) {
    if (!id || named.get(id)) continue
    named.set(id, [data.organizations.find(item => item.id === id)?.name, organization].find(name => name && name !== id && !isOpaqueIdentifier(name)) ?? '')
  }
  return [...named].map(([organization_id, name], index) => ({ organization_id, name: name || `公司名暂未读取（第 ${index + 1} 家）` }))
}

function Shell({ data, user, page, onPage: setPage, onSelectCompany, onLogout, onPasswordChanged, refreshError, onDismissRefreshError, onRefresh, stationDirectoryComplete = false }: { /** 这次快照读的是管理目录（含停用/维护中基地）：目录里没有的基地就是当前账号无权访问 */ stationDirectoryComplete?: boolean; data: AdminSnapshot; user: AuthenticatedUser; page: Page; onPage: (page: Page) => void; /** 切公司；没切成返回 false */ onSelectCompany: (id: string) => boolean; onLogout: () => Promise<void>; onPasswordChanged: () => void; refreshError: string; onDismissRefreshError: () => void; onRefresh: () => void }) {
  const inheritedAccess = useContext(PermissionContext)
  // 旧版功能（已下线）的旧地址：进入后正文先显示“该功能已下线”；离开运营总览后不再显示
  const [retiredFeature, setRetiredFeature] = useState(() => retiredAdminPage(window.location.search))
  useEffect(() => { if (page !== 'overview') setRetiredFeature(null) }, [page])
  // 默认基地：地址栏 station_id > 本用户上次选择 > 第一个有网关或探头的基地 > 第一个基地
  const [stationCode, setStationCode] = useState(() => defaultStation(data.stations, new URLSearchParams(window.location.search).get('station_id'), rememberedStation(user.userId))?.code ?? '')
  const [pondId,setPondId]=useState('')
  const [detail, setDetail] = useState<Detail>(null)
  const detailAuthority=JSON.stringify([user.userId,user.roles,inheritedAccess])
  useLayoutEffect(()=>setDetail(null),[detailAuthority,page,stationCode])
  useEffect(()=>{const clear=()=>setDetail(null);window.addEventListener('huahai-permissions-changed',clear);return()=>window.removeEventListener('huahai-permissions-changed',clear)},[])
  const [notice, setNotice] = useState('')
  const [activityNow, setActivityNow] = useState(Date.now)
  useEffect(() => { const timer = setInterval(() => setActivityNow(Date.now()), 30000); return () => clearInterval(timer) }, [])
  const closeDetail = useCallback(() => setDetail(null), [])
  const platformAdmin = isPlatformAdmin(user.roles)
  // 当前公司跟顶栏；地址栏只有基地时用那个基地的公司。平台管理员的平台页面看全部公司
  const allCompanies = platformAdmin && platformPages.includes(page)
  const urlStation = new URLSearchParams(window.location.search).get('station_id')
  const stationCompanies = useMemo(() => companiesOfStations(data), [data])
  const { companyId: company, pending: companyPending, options: companies } = useCompanyChoice({ hold: allCompanies, stationCompanies, stationCompany: allCompanies ? undefined : data.stations.find(station => station.id === urlStation)?.organizationId, userId: user.userId })
  // 公司列表读不到时不按公司收窄，保持能看到全部授权基地
  const byCompany = !allCompanies && Boolean(company) && companies.length > 0
  const companyStations = useMemo(() => byCompany ? data.stations.filter(station => station.organizationId === company) : data.stations, [data.stations, byCompany, company])
  const selectedStation = useMemo(() => companyStations.find((station) => station.code === stationCode) ?? defaultStation(companyStations, urlStation, rememberedStation(user.userId)), [companyStations, stationCode, urlStation, user.userId])
  const globalContext=platformPages.includes(page)
  const companyNames = useCompanyNames()
  const access = platformAdmin||globalContext||companyLevelPage(page)?inheritedAccess:companyFunctionAccess(inheritedAccess,selectedStation?.organizationId??(company||undefined))
  const alertBadge = useAlertBadge(adminApi.mode === 'api' && adminPageAllowed('alerts', access))
  const memberAuthority = useMemberAuthority(adminApi.mode === 'api' && adminPageAllowed('people', inheritedAccess, platformAdmin))
  useEffect(() => rememberCompanyNames(data.organizations), [data.organizations])
  // 选定的公司直接用列表里的名字，顶栏、额度细线和下拉框是同一家
  const chosen = allCompanies ? undefined : companies.find(item => item.organization_id === company)
  const topbarCurrent = chosen ? { id: chosen.organization_id, name: chosen.name } : topbarCompany({ page, platformAdmin, companyId: company, station: companyPending ? null : selectedStation, names: companyNames, soleCompanyId: soleCompanyOf(user.roles, inheritedAccess, data.organizations), allowedCompanyIds: accessibleCompanyIds(inheritedAccess, data.organizations) })
  const topbarContext = topbarCurrent.name
  // 换公司后重新挂载页面内容（填到一半的表单属于原来的公司）
  const [contentKey, setContentKey] = useState(0)
  const chooseCompany = (id: string) => {
    if (id === company || !onSelectCompany(id)) return
    setPondId(''); setDetail(null); setProbing(true); setContentKey(value => value + 1)
    // 摘要目录只有在用基地：这家公司一个都没有时读管理目录再确认
    if (!stationDirectoryComplete && !data.stations.some(station => station.organizationId === id)) onRefresh()
  }
  // 切换基地：清掉塘口，地址栏同步 station_id，并记住本用户的选择
  const selectStation = (code: string) => {
    const next = data.stations.find(station => station.code === code)
    setPondId('')
    const q = new URLSearchParams(window.location.search)
    q.delete('unit_id')
    q.set('station_id', next?.id ?? '')
    window.history.replaceState(null, '', window.location.pathname + '?' + q)
    rememberStation(user.userId, next?.id)
    setStationCode(code)
  }
  const showStationScope = !globalContext && !companyPending && stationScopedPages.includes(page)
  // 落地（地址栏没有基地、也没有上次选择）：后台探测一个“在用且有可访问塘”的基地，找到就切过去；探测期间不写地址栏
  const probeOperation: PondProbeOperation | null = operationAllowed(inheritedAccess, '/gateways') ? 'gateways' : operationAllowed(inheritedAccess, '/sensors') ? 'sensors' : operationAllowed(inheritedAccess, '/telemetry/latest') ? 'telemetry' : null
  const [probing, setProbing] = useState(true)
  useEffect(() => {
    if (!probing || companyPending) return
    const remembered = rememberedStation(user.userId)
    const needed = adminApi.mode === 'api' && showStationScope && probeOperation && !new URLSearchParams(window.location.search).has('station_id')
      && !companyStations.some(station => station.id === remembered) && companyStations.filter(station => station.status === 'ACTIVE').length > 1
    if (!needed) { setProbing(false); return }
    let alive = true
    const probePath = ({ gateways: '/gateways', sensors: '/sensors', telemetry: '/telemetry/latest' } as const)[probeOperation!]
    const eligible = (station: Station) => {
      if (platformAdmin) return true
      const company = companyFunctionAccess(inheritedAccess, station.organizationId)
      return adminPageAllowed(page, company) && operationAllowed(company, probePath)
    }
    void stationWithPonds(companyStations, selectedStation, probeOperation!, path => adminApi.read(path), user.userId ?? user.displayName, eligible).then(id => {
      if (!alive) return
      const next = id ? companyStations.find(station => station.id === id) : undefined
      // 用户在探测期间自己选过基地（地址栏已有 station_id）时不改
      if (next && !new URLSearchParams(window.location.search).has('station_id')) setStationCode(next.code)
    }).finally(() => { if (alive) setProbing(false) })
    return () => { alive = false }
  }, [probing, showStationScope, companyPending, company])
  // 默认基地算出来后写回地址栏 station_id：之后切页都沿用同一个基地，不会因各页读到的基地资料不同而悄悄换基地
  useEffect(() => {
    const id = selectedStation?.id, q = new URLSearchParams(window.location.search)
    // 只在用到基地的页面、且地址栏还没有基地时写；已有的 station_id（含停用/维护中的基地）一律不覆盖
    if (probing || !showStationScope || !id || q.has('station_id')) return
    q.set('station_id', id)
    window.history.replaceState(window.history.state, '', window.location.pathname + '?' + q + window.location.hash)
  }, [selectedStation?.id, showStationScope, probing])
  // 地址栏的基地属于别家公司，或管理目录已确认当前账号无权访问：换成实际显示的基地，并去掉不属于它的塘
  useEffect(() => {
    const id = selectedStation?.id, q = new URLSearchParams(window.location.search), requested = q.get('station_id')
    if (!showStationScope || !requested || requested === id || !data.stations.length) return
    const known = data.stations.some(station => station.id === requested)
    if (known ? !byCompany : !stationDirectoryComplete || !id) return
    if (id) q.set('station_id', id); else q.delete('station_id')
    q.delete('unit_id')
    window.history.replaceState(window.history.state, '', window.location.pathname + '?' + q + window.location.hash)
  }, [selectedStation?.id, showStationScope, stationDirectoryComplete, data.stations, byCompany])
  const stationSelect = <StationSelect stations={companyStations} value={selectedStation?.code ?? ''} onChange={selectStation} />
  const scopedData = useMemo<AdminSnapshot>(() => selectedStation ? {
    ...data,
    organizations: data.organizations,
    stations: [selectedStation],
    gateways: data.gateways.filter((item) => item.stationCode === selectedStation.code),
    sensors: data.sensors.filter((item) => item.stationCode === selectedStation.code),
    approvals: data.approvals.filter(item => item.stationCode === selectedStation.code || (!item.stationCode && ['iam.role.assign','iam.access.maintain'].includes(item.action??'') && (!item.organizationId || item.organizationId === selectedStation.organizationId))),
    advice: data.advice.filter((item) => item.stationCode === selectedStation.code),
    feedingPlans: data.feedingPlans.filter((item) => item.stationCode === selectedStation.code),
    audit: data.audit.filter((item) => !item.stationCode || item.stationCode === selectedStation.code),
    identityUsers: data.identityUsers.filter((item) => !item.stationCode || item.stationCode === selectedStation.code),
    batches: data.batches.filter((item) => item.stationCode === selectedStation.code),
    inspections: data.inspections.filter((item) => item.stationCode === selectedStation.code),
    telemetry: data.telemetry.filter((item) => item.stationCode === selectedStation.code),
    ingressMessages: data.ingressMessages.filter(item => item.stationId ? item.stationId === selectedStation.id : item.stationCode === selectedStation.code),
    securityAlerts: data.securityAlerts.filter((item) => !item.stationCode || item.stationCode === selectedStation.code),
    telemetryCorrections: data.telemetryCorrections.filter((item) => item.stationCode === selectedStation.code),
    protocolMetrics: data.protocolMetrics,
    protocolChanges: data.protocolChanges.filter((item) => !item.stationCode || item.stationCode === selectedStation.code),
    systemHealth: data.systemHealth,
    adminJobs: data.adminJobs,
    recoveryIntegrations: data.recoveryIntegrations,
  } : { ...data, organizations: data.organizations, stations: [], gateways: [], sensors: [], approvals: [], advice: [], feedingPlans: [], audit: [], identityUsers: [], batches: [], inspections: [], telemetry: [], ingressMessages: [], securityAlerts: [], telemetryCorrections: [], protocolMetrics: [], protocolChanges: [], systemHealth: [], adminJobs: [], recoveryIntegrations: [] }, [data, selectedStation])
  const unavailableName = page === 'gateways' && !data.moduleAvailability.gateways ? '网关' : page === 'sensors' && !data.moduleAvailability.sensors ? '传感器' : page === 'inspections' && !data.moduleAvailability.inspections ? '检测档案与附件隔离' : page === 'telemetry' && !data.moduleAvailability.telemetry ? '实时与历史遥测' : page === 'ingress' && adminApi.mode !== 'api' && !data.moduleAvailability.ingress ? '接入消息与拒绝' : page === 'security' && !data.moduleAvailability.security ? '系统安全事件' : page === 'corrections' && !data.moduleAvailability.corrections ? '遥测更正申请' : page === 'protocol' && !data.moduleAvailability.protocol ? '协议指标与变更' : page === 'health' && !data.moduleAvailability.health ? '系统健康' : page === 'recovery' && !data.moduleAvailability.recovery ? '备份恢复与外部对接' : page === 'approvals' && !data.moduleAvailability.approvals ? '待审批' : page === 'advice' && !data.moduleAvailability.advice ? 'AI 建议审核' : page === 'audit' && !data.moduleAvailability.audit ? '系统审计' : null
  const unavailableModule: Partial<Record<Page, keyof AdminSnapshot['moduleAvailability']>> = { gateways: 'gateways', sensors: 'sensors', inspections: 'inspections', telemetry: 'telemetry', ingress: 'ingress', security: 'security', corrections: 'corrections', protocol: 'protocol', health: 'health', recovery: 'recovery', approvals: 'approvals', advice: 'advice', audit: 'audit' }
  // 旧版功能（已下线）的旧地址：落在运营总览，但正文显示“该功能已下线”并引导到塘总览
  const retired = page === 'overview' ? retiredFeature : null
  const pondsAllowed = adminPageAllowed('ponds', access)
  const contentBody = retired ? <RetiredFeature name={retired} pondsLabel={pondsAllowed ? '前往塘总览' : '回到运营总览'} onPonds={() => { setRetiredFeature(null); setPage(pondsAllowed ? 'ponds' : 'overview') }} /> : !adminPageAllowed(page, access, platformAdmin) ? <ModuleUnavailable name="当前功能" reason="无权限" /> : unavailableName ? (
    <ModuleUnavailable name={unavailableName} reason={data.moduleReasons?.[unavailableModule[page]!]} />
  ) : page === 'overview' ? (
    <OverviewPage data={scopedData} hasStation={Boolean(selectedStation)} canCreateStation={operationAllowed(access, '/stations', 'POST', canRole(user.roles, ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN']))} onPage={setPage} onDetail={setDetail} />
  ) : page === 'roles' ? (
    <RoleSettingsPage />
  ) : page === 'platform-settings' ? (
    <PlatformSettingsPage />
  ) : page === 'insurers' ? (
    <InsurersPage />
  ) : page === 'crops' ? (
    <CropsPage />
  ) : page === 'billing' ? (
    <BillingPage companyNames={companyNames} />
  ) : page === 'people' ? (
    adminApi.mode === 'api' ? <CompanyScope><PeopleWorkspace platformAdmin={platformAdmin} /></CompanyScope> : <section className="page-section"><h1>人员</h1><p>请使用在线管理模式。</p></section>
  ) : page === 'company-settings' ? (
    adminApi.mode === 'api' ? <CompanyScope><CompanySettingsPage platformAdmin={platformAdmin} /></CompanyScope> : <section className="page-section"><h1>公司设置</h1><p>请使用在线管理模式。</p></section>
  ) : page === 'ai-membership' ? (
    adminApi.mode === 'api' ? <CompanyScope><AiMembershipPage /></CompanyScope> : <section className="page-section"><h1>AI 会员</h1><p>请使用在线管理模式。</p></section>
  ) : hiddenPages.some(([key]) => key === page) ? (
    /* 在线模式走精简外壳，只有演示模式会到这里 */
    <section className="page-section"><h1>{hiddenPages.find(([key]) => key === page)![1]}</h1><p>请使用在线管理模式。</p></section>
  ) : page === 'devices' ? (
    adminApi.mode === 'api' ? <CompanyScope><DeviceBoardWorkspace user={user} onOpen={setPage} /></CompanyScope> : <section className="page-section"><h1>设备中心</h1><p>请使用在线管理模式。</p></section>
  ) : page === 'add-box' || page === 'add-probe' ? (
    adminApi.mode !== 'api' ? <section className="page-section"><h1>{page === 'add-box' ? '加盒子' : '加探头'}</h1><p>请使用在线管理模式（需要真实接口与浏览器串口）。</p></section>
      : page === 'add-box' ? <InstallWizard user={user} onExit={() => setPage('devices')} onBoxReady={ready => continueToProbes(ready, setPage)} /> : <AddProbeGuide user={user} onExit={() => setPage('devices')} onAddBox={() => setPage('add-box')} />
  ) : page === 'ponds' ? (
    adminApi.mode === 'api' ? <CompanyScope><PondBoardWorkspace /></CompanyScope> : <section className="page-section"><h1>塘总览</h1><p>请使用在线管理模式。</p></section>
  ) : page === 'alerts' ? (
    adminApi.mode === 'api' ? <CompanyScope><AlertList /></CompanyScope> : <section className="page-section"><h1>预警列表</h1><p>请使用在线管理模式。</p></section>
  ) : page === 'alert-settings' ? (
    adminApi.mode === 'api' ? <CompanyScope><AlertSettings /></CompanyScope> : <section className="page-section"><h1>提醒设置</h1><p>请使用在线管理模式。</p></section>
  ) : page === 'farm' ? (
    adminApi.mode === 'api' ? <CompanyScope><FarmWorkspace platformAdmin={platformAdmin} /></CompanyScope> : <section className="page-section"><h1>更多农事功能</h1><p>请使用在线管理模式，或显式启用的本地演练入口。</p></section>
  ) : page === 'organizations' ? (
    <OrganizationPage actorId={user.userId} organizations={scopedData.organizations} roles={user.roles} onRefresh={onRefresh} onDetail={setDetail} renderTransition={organizationTransition} onPeople={id=>{const url=new URL(window.location.href);url.searchParams.set('company_id',id);url.searchParams.delete('people_member_id');window.history.replaceState(window.history.state,'',url.pathname+url.search);setPage('people')}} onStations={id=>{const url=new URL(window.location.href);url.searchParams.set('company_id',id);for(const key of ['people_member_id','base_id','station_id','unit_id'])url.searchParams.delete(key);window.history.replaceState(window.history.state,'',url.pathname+url.search);setPage('stations')}} />
  ) : page === 'stations' ? (
    /* 在线模式走精简外壳，只有演示模式会到这里 */
    <section className="page-section"><h1>基地</h1><p>请使用在线管理模式。</p></section>
  ) : page === 'gateways' ? (
    <AssetWorkspace key={`gateways-${selectedStation?.code}`} kind="gateways" data={data} currentStationCode={selectedStation?.code} roles={user.roles} onRefresh={onRefresh} maintenance={key => <><p>真实设备认证接入仍需单独配置。已有批准申请由系统关联，不手填申请编号或校验码。</p><MutationPanel title="隔离网关" path={`/gateways/${encodeURIComponent(key)}/quarantine`} version={data.gateways.find(g => g.code === key)?.version} fields={[{ name: 'reason', label: '隔离原因', required: true }]} highRisk impact="暂停所选网关接入解释" enabled={canRole(user.roles, ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR'])} onSuccess={onRefresh} />{['activate', 'revoke'].map(action => <MutationPanel key={action} title={action === 'activate' ? '应用网关激活申请' : '应用网关撤销申请'} path={`/gateways/${key}/${action}`} version={data.gateways.find(g => g.code === key)?.version} fields={[{ name: 'change_request_id', label: '批准申请', required: true }, { name: 'payload_hash', label: '系统内容绑定', required: true }]} highRisk impact="执行已有批准申请" enabled={canRole(user.roles, ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'REVIEWER'])} onSuccess={onRefresh} />)}</>} />
  ) : page === 'gateway-onboarding' ? (
    <GatewayOnboardingWorkspace accountId={user.userId} station={selectedStation} roles={user.roles} onReady={() => { onRefresh(); setPage('sensor-config') }} />
  ) : page === 'mqtt' ? (
    <MqttWorkspace station={selectedStation} gateways={scopedData.gateways} roles={user.roles} />
  ) : page === 'sensor-config' ? (
    <SensorConfigurationWorkspace station={selectedStation} gateways={scopedData.gateways} roles={user.roles} metrics={data.protocolMetrics} />
  ) : page === 'sensor-templates' ? (
    <SensorOnboardingWorkspace key={`onboarding-${user.userId}-${selectedStation?.id}`} accountId={user.userId} station={selectedStation} metrics={data.protocolMetrics} roles={user.roles} gateways={scopedData.gateways} onInventory={() => setPage('sensors')} />
  ) : page === 'gateway-apps' ? (
    <GatewayApplicationWorkspace station={selectedStation} gateways={scopedData.gateways} roles={user.roles} />
  ) : page === 'sensors' ? (
    <><DemoCapabilities key={selectedStation?.code} station={selectedStation} telemetry={scopedData.telemetry} />
    <SensorInventoryWorkspace onAdd={gatewayId => { if (adminApi.mode === 'api') window.location.assign(adminPageHref('sensor-templates', selectedStation?.id, undefined, gatewayId)); else setPage('sensor-templates') }} key={`sensors-${selectedStation?.code}`} station={selectedStation} data={data} roles={user.roles} onRefresh={onRefresh} legacyMaintenance={key => { const sensor = data.sensors.find(s => s.code === key); return sensor && <><MutationPanel title="变更传感器状态" path={`/sensors/${encodeURIComponent(key)}/transition`} version={sensor.version} fields={[{ name: 'target_status', label: '目标状态', kind: 'select', required: true, options: ['INACTIVE', 'ACTIVE', 'CALIBRATION_DUE', 'FAULT'] }]} highRisk impact="改变所选传感器档案状态" enabled={canRole(user.roles, ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR'])} onSuccess={onRefresh} /><CalibrationWorkspace sensor={sensor} roles={user.roles} onRefresh={onRefresh} /></> }} />
    </>
  ) : page === 'inspections' ? (
    <InspectionPage records={scopedData.inspections} roles={user.roles} onRefresh={onRefresh} onDetail={setDetail} />
  ) : page === 'telemetry' ? (
    <TelemetryExplorer stations={companyStations} telemetry={data.telemetry} metrics={data.protocolMetrics} currentStationCode={selectedStation?.code} />
  ) : page === 'ingress' ? (
    <IngressPage key={selectedStation?.id ?? ''} stationId={selectedStation?.id} messages={scopedData.ingressMessages} onDetail={setDetail} />
  ) : page === 'security' ? (
    <AlertWorkspace alerts={scopedData.securityAlerts} roles={user.roles} onRefresh={onRefresh} />
  ) : page === 'corrections' ? (
    adminApi.mode === 'api' ? <ReviewWorkspace kind="corrections" data={scopedData} roles={user.roles} onRefresh={onRefresh} /> : <CorrectionPage corrections={scopedData.telemetryCorrections} roles={user.roles} onRefresh={onRefresh} onDetail={setDetail} />
  ) : page === 'protocol' ? (
    adminApi.mode === 'api' ? <ProtocolWorkspace data={scopedData} roles={user.roles} onRefresh={onRefresh} /> : <ProtocolPage metrics={scopedData.protocolMetrics} changes={scopedData.protocolChanges} roles={user.roles} onRefresh={onRefresh} onDetail={setDetail} />
  ) : page === 'health' ? (
    <HealthPage health={scopedData.systemHealth} />
  ) : page === 'recovery' ? (
    <RecoveryPage items={scopedData.recoveryIntegrations} jobs={scopedData.adminJobs} roles={user.roles} onRefresh={onRefresh} onDetail={setDetail} />
  ) : page === 'approvals' ? (
    <ApprovalWorkspace data={{ ...scopedData, identityUsers: data.identityUsers }} roles={user.roles} onRefresh={onRefresh} />
  ) : page === 'advice' ? (
    adminApi.mode === 'api' ? <ReviewWorkspace kind="advice" data={scopedData} roles={user.roles} onRefresh={onRefresh} /> : <AdvicePage advice={scopedData.advice} roles={user.roles} onRefresh={onRefresh} onDetail={setDetail} />
  ) : (
    <AuditPage audit={scopedData.audit} users={data.identityUsers} />
  )
  const previewWindow = data.collectionWindows?.[page === 'ingress' ? 'ingress' : page === 'audit' ? 'audit' : 'jobs']
  const content = <>{adminApi.mode === 'api' && sessionCoordinator.coordinationScope === 'tab' && <p className="boundary-note" role="status">当前浏览器不支持跨标签会话协调，请只保留一个管理后台标签页。</p>}{['audit','recovery'].includes(page) && previewWindow && <p className="boundary-note" role="status">此页面仅预载最新 {previewWindow.limit} 条以内的记录窗口，当前已加载 {previewWindow.loaded} 条（再按授权基地筛选）。{previewWindow.hasMore ? '还有更早记录未加载；本页搜索和分页不是全历史查询。' : '不会在打开后台时自动扫描全部历史。'}</p>}{adminApi.mode==='api'&&pondPages.has(page)&&adminPageAllowed(page,access)?<AdminPondScope leading={showStationScope?stationSelect:undefined} station={selectedStation} account={user} operation={page==='telemetry'?'telemetry':page==='gateway-onboarding'?'gateway_create':page==='sensor-templates'&&!operationAllowed(access,'/sensors')?'sensor_create':['sensors','sensor-config','sensor-templates'].includes(page)?'sensors':'gateways'} loadGateways={page!=='gateway-onboarding'} onUnitChange={setPondId}>{pond=><PondDeviceContent key={pond.scopeKey} page={page} station={selectedStation} data={data} user={user} pond={pond} onPage={setPage} onRefresh={onRefresh}/>}</AdminPondScope>:<>{showStationScope&&<ScopeBar>{stationSelect}</ScopeBar>}{contentBody}</>}</>
  if (!data.stations.length && companyShellPages.includes(page)) return <AuthenticatedDataShell initialPage={page} page={page} onPage={setPage} onSelectCompany={onSelectCompany} user={user} error="" onRetry={onRefresh} onLogout={onLogout} onPasswordChanged={onPasswordChanged} />
  // 只是这家公司还没有基地时照常显示外壳，能从顶栏换公司
  if (!data.stations.length && !access?.route_permissions && !globalContext) return user.roles.some(role => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN'].includes(role)) ? <main className="page-section"><h1>首次建档</h1><p>先建公司，再建基地。</p><OrganizationPage actorId={user.userId} organizations={data.organizations} roles={user.roles} onRefresh={onRefresh} onDetail={setDetail} renderTransition={organizationTransition} /><Button variant="primary" onClick={() => setPage('stations')}>去建基地</Button><Button onClick={() => { void onLogout() }}>退出</Button></main> : <EmptyState title="尚无授权基地" description="当前账户范围内没有可查看的基地，请联系组织管理员分配范围。" />
  const deviceContextPending = (['gateways', 'telemetry'] as const).some(module => pondSelectionRequired(data, module)) && (['gateways', 'telemetry'] as const).every(module => data.moduleAvailability[module] || pondSelectionRequired(data, module))
  const activity = selectedStation?.status === 'ACTIVE' && deviceContextPending ? { label: pondId ? '按塘查看' : '请选择塘口', detail: '进入设备或采样页面选择塘口后查看数据。' } : selectedStation ? stationActivity(selectedStation, scopedData.gateways, scopedData.telemetry, data.moduleAvailability, activityNow) : { detail: '当前没有可访问的基地', label: '无可访问基地' }
  return <PermissionContext.Provider value={access}><div className="app-shell admin-app"><a className="skip-link" href="#main">跳到主内容</a><AdminSidebar userId={user.userId} platformAdmin={platformAdmin} page={page} stationId={selectedStation?.id} unitId={pondId} companyAccess={inheritedAccess} memberAuthority={memberAuthority} badges={{ alerts: alertBadge, people: memberAuthority?.pending_count ?? null }} onSelect={key => { if (['gateway-onboarding', 'sensor-templates'].includes(key) && adminApi.mode === 'api') { window.location.assign(adminPageHref(key, selectedStation?.id ?? new URLSearchParams(window.location.search).get('station_id') ?? undefined,pondId || new URLSearchParams(window.location.search).get('unit_id') || undefined)); return }; setRetiredFeature(null); if (key === 'stations') openBaseList(page, setPage); else setPage(key) }} footer={<><span>{adminApi.mode === 'demo' ? '隔离演示环境' : '在线管理模式'}</span></>} /><div className="main-wrap"><AdminTopbar user={user} context={topbarContext} companyId={topbarCurrent.id} selectedCompanyId={company} companies={companies} onSelectCompany={chooseCompany} platformAdmin={platformAdmin} onLogout={onLogout} onPasswordChanged={onPasswordChanged} onNotice={setNotice} onOpenAiMembership={company => { setRetiredFeature(null); setPage('ai-membership'); pinAiMembershipCompany(company) }} />{showStationScope && <div className="status-band"><span title={activity.detail}><Status>{activity.label}</Status>{selectedStation?.freshness && !pondSelectionRequired(data, 'telemetry') && <span>{selectedStation.freshness}</span>}<SourceTag source={selectedStation ? selectedStation.source : 'UNAVAILABLE'} /></span></div>}<main id="main" tabIndex={-1}>{refreshError && <div className="toast" role="status">数据刷新失败，当前仍保留上一次数据：{refreshError}<button onClick={onDismissRefreshError}>关闭</button></div>}{notice && <div className="toast" role="status">{notice}<button onClick={() => setNotice('')}>关闭</button></div>}<RouteContent key={`${page}-${contentKey}`}>{companyPending ? <p className="loading" role="status">正在读取公司…</p> : content}</RouteContent></main></div><Drawer detail={detail} onClose={closeDetail} /></div></PermissionContext.Provider>
}

function AuthenticatedDataShell({ user, error, page, onPage: setPage, onSelectCompany, onRetry, onLogout, onPasswordChanged, loading = false }: { initialPage?: AdminPage; page: Page; onPage: (page: Page) => void; onSelectCompany: (id: string) => boolean; user: AuthenticatedUser; error: string; onRetry: () => void; onLogout: () => Promise<void>; onPasswordChanged: () => void; /** 切页时管理数据还在读：顶栏沿用上一次的上下文 */ loading?: boolean }) {
  const inheritedAccess = useContext(PermissionContext)
  const [notice, setNotice] = useState('')
  const companyNames = useCompanyNames()
  const platformAdmin = isPlatformAdmin(user.roles)
  // 按基地取数的页面等管理数据读到后由完整外壳选；加盒子、加探头要先知道地址栏的基地属于哪家公司
  const shellPage = companyShellPages.includes(page)
  const onboarding = useOnboardingCompanies(inheritedAccess, !adminPageAllowed(page, inheritedAccess, platformAdmin) ? null : page === 'add-box' ? 'gateway:create' : guidePages.includes(page) ? 'sensor:create' : null)
  const linked = useStationCompany(page === 'stations')
  const companyHeld = !shellPage || platformPages.includes(page) || onboarding.pending || linked.pending
  const { companyId: company, pending, options: companies } = useCompanyChoice({ hold: companyHeld, stationCompany: onboarding.stationCompany ?? linked.companyId, stationCompanies: onboarding.companies, userId: user.userId })
  const companyPending = pending || onboarding.pending || linked.pending
  // 顶栏没有公司可选时（一家都没读到），加盒子、加探头自己选公司
  const scopedCompany = companies.length ? company : ''
  // 换公司后重新挂载页面，页面按地址栏的公司重新读取
  const [contentKey, setContentKey] = useState(0)
  // 列表和盒子页之间切换不重新挂载
  const contentId = `${page === 'device' ? 'devices' : page}-${contentKey}`
  const chooseCompany = (id: string) => {
    if (id === company || !onSelectCompany(id)) return
    setContentKey(value => value + 1)
    // 盒子、加设备时选的基地属于原来的公司：回到设备列表；列表只认成员公司，加设备时选了别的公司就留在原页重选基地
    if (page === 'device' || guidePages.includes(page) && !onboarding.companies.some(item => item.organization_id === id)) setPage('devices')
    if (!shellPage && error) onRetry()
  }
  // 公司级页面在外壳层按合并权限放行（与完整外壳同一规则），每家公司的权限由页面自己判断
  const access = inheritedAccess
  const alertBadge = useAlertBadge(adminApi.mode === 'api' && adminPageAllowed('alerts', access))
  const memberAuthority = useMemberAuthority(adminApi.mode === 'api' && adminPageAllowed('people', inheritedAccess, platformAdmin))
  // 定下来的公司直接用列表里的名字；加盒子、加探头只显示页面用的那一家，还没定下来时不猜
  const chosen = companyHeld ? undefined : companies.find(item => item.organization_id === company)
  const onboardingName = companyNames.get(company) ?? ''
  const topbarCurrent = chosen ? { id: chosen.organization_id, name: chosen.name } : guidePages.includes(page) ? { id: onboardingName && company, name: onboardingName }
    : topbarCompany({ page, platformAdmin, companyId: company, names: companyNames, soleCompanyId: soleCompanyOf(user.roles, inheritedAccess), allowedCompanyIds: accessibleCompanyIds(inheritedAccess) })
  const topbarContext = topbarCurrent.name
  const stationId = new URLSearchParams(window.location.search).get('station_id') ?? undefined
  // 已在“加探头”时再点菜单里的“加探头”：重新进入（有上次的进度就先问继续还是加一只新探头），不是原地不动
  const [probeEntry, setProbeEntry] = useState(0)
  const selectPage = (next: AdminPage) => {
    if (next === 'add-probe') {
      // 从菜单进“加探头”不带盒子：去掉引导专用参数（带进来的盒子、看原因的探头），不会按残留参数直接进去或再发一次试读
      const q = new URLSearchParams(window.location.search)
      for (const key of GUIDE_QUERY_KEYS) q.delete(key)
      window.history.replaceState(window.history.state, '', window.location.pathname + (q.size ? '?' + q : '') + window.location.hash)
      if (page === 'add-probe') setProbeEntry(value => value + 1)
    }
    const href = adminPageHref(next, stationId, new URLSearchParams(window.location.search).get('unit_id') ?? undefined)
    if (['gateway-onboarding', 'sensor-templates'].includes(next) && adminApi.mode === 'api') {
      window.location.assign(href)
      return
    }
    if (next === 'stations') openBaseList(page, setPage)
    else setPage(next)
  }
  return <PermissionContext.Provider value={access}><div className="app-shell admin-app">
    <a className="skip-link" href="#main">跳到主内容</a>
    <AdminSidebar userId={user.userId} platformAdmin={platformAdmin} page={page} stationId={stationId} companyAccess={inheritedAccess} memberAuthority={memberAuthority} badges={{ alerts: alertBadge, people: memberAuthority?.pending_count ?? null }} onSelect={selectPage} />
    <div className="main-wrap">
      <AdminTopbar user={user} context={topbarContext} companyId={topbarCurrent.id} selectedCompanyId={company} companies={companies} onSelectCompany={chooseCompany} platformAdmin={platformAdmin} holdPrevious={loading} onLogout={onLogout} onPasswordChanged={onPasswordChanged} onNotice={() => setNotice('退出未完成，请重试。')} onOpenAiMembership={company => { selectPage('ai-membership'); pinAiMembershipCompany(company) }} />
      <main id="main" tabIndex={-1} className={shellPage ? '' : 'empty-state'} aria-busy={!shellPage && !error}>
        {/* 退出失败等提示在所有页面都显示（包括农事/预警页面） */}
        {notice && <div className="toast" role="status">{notice}<button type="button" onClick={() => setNotice('')}>关闭</button></div>}
        {!adminPageAllowed(page, access, platformAdmin) ? <p role="alert">当前账号没有此功能的查看权限，请从导航选择已授权功能。</p> : companyPending ? <p className="loading" role="status">正在读取公司…</p> : page === 'roles' ? <RouteContent key={contentId}><RoleSettingsPage /></RouteContent> : page === 'platform-settings' ? <RouteContent key={contentId}><PlatformSettingsPage /></RouteContent> : page === 'insurers' ? <RouteContent key={contentId}><InsurersPage /></RouteContent> : page === 'crops' ? <RouteContent key={contentId}><CropsPage /></RouteContent> : page === 'billing' ? <RouteContent key={contentId}><BillingPage companyNames={companyNames} /></RouteContent> : page === 'people' ? <RouteContent key={contentId}><CompanyScope><PeopleWorkspace platformAdmin={platformAdmin} /></CompanyScope></RouteContent> : page === 'company-settings' ? <RouteContent key={contentId}><CompanyScope><CompanySettingsPage platformAdmin={platformAdmin} /></CompanyScope></RouteContent> : page === 'ai-membership' ? <RouteContent key={contentId}><CompanyScope><AiMembershipPage /></CompanyScope></RouteContent> : page === 'devices' ? <RouteContent key={contentId}><CompanyScope><DeviceBoardWorkspace user={user} onOpen={setPage} /></CompanyScope></RouteContent> : page === 'add-box' ? <RouteContent key={contentId}><CompanyIdContext.Provider key={scopedCompany} value={scopedCompany}><InstallWizard user={user} onExit={() => setPage('devices')} onBoxReady={ready => continueToProbes(ready, setPage)} /></CompanyIdContext.Provider></RouteContent> : page === 'device' ? <RouteContent key={contentId}><CompanyScope><DevicesWorkspace page="device" user={user} /></CompanyScope></RouteContent> : page === 'add-weather' ? <RouteContent key={contentId}><CompanyIdContext.Provider key={scopedCompany} value={scopedCompany}><AddWeather user={user} /></CompanyIdContext.Provider></RouteContent> : page === 'probe-models' ? <RouteContent key={contentId}><ProbeModels /></RouteContent> : page === 'app-versions' ? <RouteContent key={contentId}><AppVersions /></RouteContent> : page === 'access-check' ? <RouteContent key={contentId}><AccessCheck /></RouteContent> : page === 'add-probe' ? <RouteContent key={contentId}><CompanyIdContext.Provider key={scopedCompany} value={scopedCompany}><AddProbeGuide key={probeEntry} user={user} onExit={() => setPage('devices')} onAddBox={() => setPage('add-box')} /></CompanyIdContext.Provider></RouteContent> : page === 'stations' ? <RouteContent key={contentId}><CompanyScope><PlacesWorkspace roles={user.roles} onOpen={setPage} /></CompanyScope></RouteContent> : page === 'ponds' ? <RouteContent key={contentId}><CompanyScope><PondBoardWorkspace /></CompanyScope></RouteContent> : page === 'alerts' ? <RouteContent key={contentId}><CompanyScope><AlertList /></CompanyScope></RouteContent> : page === 'alert-settings' ? <RouteContent key={contentId}><CompanyScope><AlertSettings /></CompanyScope></RouteContent> : page === 'farm' ? <RouteContent key={contentId}><CompanyScope><FarmWorkspace /></CompanyScope></RouteContent> : <>
        <h1>{error ? '管理数据暂不可用' : '已登录，正在更新管理数据'}</h1>
        <p role={error ? 'alert' : 'status'}>{error ? `登录已完成，数据读取失败：${error}` : '正在读取你有权限查看的资料。完成后自动显示，不需要重新登录。'}</p>
        {error && <Button variant="primary" onClick={onRetry}>重新加载数据</Button>}</>}
      </main>
    </div>
  </div></PermissionContext.Provider>
}

/** 打开一台盒子时由设备页发出（和 places.api 的 huahai-place-changed 同一做法）；这里不引用设备页，免得外壳首屏带上它。 */
const DEVICE_EVENT = 'huahai-device-changed'
const devicePages: readonly Page[] = ['devices', 'device']
/** 地址栏现在是哪一页、哪家公司；设备列表和盒子页算同一处。 */
const currentPlace = () => `${window.location.pathname}|${initialAdminPage(window.location.search).replace(/^device$/, 'devices')}|${new URLSearchParams(window.location.search).get('company_id') ?? ''}`

export default function App() {
  const [user, setUser] = useState<AuthenticatedUser | null>(null)
  const currentUser = useRef(user)
  currentUser.current = user
  const [page, setPage] = useState<Page>(() => initialAdminPage(window.location.search))
  const gatewayRoute = window.location.pathname === '/gateway-onboarding'
  const sensorOnboardingRoute = window.location.pathname === '/sensor-onboarding'
  const lightweightPage = initialAdminPage(window.location.search)
  const lightweightRoute = adminApi.mode === 'api' && companyShellPages.includes(lightweightPage)
  const insurerScreenAccount = user?.functionAccess?.surface_mode === 'INSURER_SCREEN'
  const screenRoute = insurerScreenAccount || /^\/(screens|screen-settings)(\/|$)/.test(window.location.pathname) || (adminApi.mode === 'api' && Boolean(user?.functionAccess ? user.functionAccess.surface_mode === 'SCREEN_ONLY' || user.functionAccess.route_permissions && !user.functionAccess.effective_permissions.includes('surface.backend.access') : !gatewayRoute && !sensorOnboardingRoute && user?.roles.every(role => role === 'VIEWER' || role === 'STATION_OPERATOR')))
  const forbiddenEntry = Boolean(user && !user.functionAccess?.route_permissions && (
    ((gatewayRoute || sensorOnboardingRoute) && !user.roles.some(role => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR'].includes(role)))
    || (/^\/(screens|screen-settings)(\/|$)/.test(window.location.pathname) && user.roles.length > 0 && !user.roles.some(role => ['PLATFORM_SUPER_ADMIN', 'AUDITOR', 'ORG_ADMIN', 'STATION_OPERATOR', 'VIEWER'].includes(role)))
  ))
  const [snapshot, setSnapshot] = useState<{ page: Page; data: AdminSnapshot; management?: boolean } | null>(null)
  const currentSnapshot = useRef(snapshot)
  currentSnapshot.current = snapshot
  const [loadError, setLoadError] = useState('')
  const [refreshError, setRefreshError] = useState('')
  const [historyFocused, setHistoryFocused] = useState(false)
  const [loadAttempt, setLoadAttempt] = useState(0)
  const [navigationNotice,setNavigationNotice]=useState('')
  const personnelPendingUrl = useRef<string|null>(null)
  /** 正在显示的页和公司；前进后退时和新地址比较。 */
  const shownPlace = useRef(currentPlace())
  useEffect(() => {
    const note = () => { shownPlace.current = currentPlace() }
    window.addEventListener(FARM_COMPANY_EVENT, note)
    return () => window.removeEventListener(FARM_COMPANY_EVENT, note)
  }, [])
  /** 不在摘要目录里的基地（停用/维护中）：切页与刷新时改读管理目录。 */
  const managementStations = useRef(new Set<string>())
  useEffect(()=>{const pending=(event:Event)=>{personnelPendingUrl.current=(event as CustomEvent<string|null>).detail;if(!personnelPendingUrl.current)setNavigationNotice('')};window.addEventListener('huahai-personnel-pending',pending);return()=>window.removeEventListener('huahai-personnel-pending',pending)},[])
  const [sessionChecked, setSessionChecked] = useState(adminApi.mode === 'demo')
  useEffect(() => {
    // 只并行读取当前路由代码，授权完成前不挂载页面或预取业务数据。
    const loaders = gatewayRoute ? [routeCode.GatewayOnboardingPortal] : sensorOnboardingRoute ? [routeCode.SensorOnboardingPortal]
      : screenRoute ? [routeCode.ScreenWorkspace] : pageCode[page] ?? []
    for (const load of loaders) void load().catch(() => { /* 挂载时由路由边界显示下载失败。 */ })
  }, [page, screenRoute, gatewayRoute, sensorOnboardingRoute])
  const selectPage = useCallback((next: Page) => {
    if(personnelPendingUrl.current){setNavigationNotice('请先保存、放弃修改或核对本次操作，再切换页面。');return}
    const params = new URLSearchParams(window.location.search)
    params.set('workspace', next)
    if (next !== 'stations') params.delete('base_id')
    // 给哪台盒子加探头也写在 device_id 里
    if (next !== 'device' && next !== 'add-probe') params.delete('device_id')
    const target = '/?' + params.toString() + window.location.hash
    if (target !== window.location.pathname + window.location.search + window.location.hash) window.history.pushState(null, '', target)
    shownPlace.current = currentPlace()
    // 在基地页会建、改、停用基地：之前读的管理数据不再用，离开时重读
    if (next === 'stations') setSnapshot(null)
    setPage(next); setLoadError(''); setRefreshError('')
  }, [])
  const selectCompany = useCallback((id: string) => {
    if(personnelPendingUrl.current){setNavigationNotice('请先保存、放弃修改或核对本次操作，再切换公司。');return false}
    return switchCompany(id, currentUser.current?.userId)
  }, [])
  const clearSessionState = useCallback(() => {
    // 顶栏公司名与上一次上下文属于本账号：登出/会话结束时清掉
    resetCompanySelection(); resetCompanyNames(); resetTopbarContext(); resetPondProbe(); clearProbeProgress()
    adminApi.clearLocalSession()
    setUser(null)
    setSnapshot(null)
    setLoadError('')
    setRefreshError('')
  }, [])
  const acceptNewUser = useCallback((next: AuthenticatedUser, preservePath = true) => {
    // 加探头进度只留这个账号自己的（换账号登录时清掉别人的）
    resetCompanySelection(); resetCompanyNames(); resetTopbarContext(); resetPondProbe(); clearProbeProgress(next.userId)
    window.history.replaceState(null, '', loginDestination(next, preservePath))
    shownPlace.current = currentPlace()
    setSnapshot(null); setLoadError(''); setRefreshError('')
    setPage(initialAdminPage(window.location.search))
    setUser({ ...next, roles: [...next.roles] })
  }, [])
  useEffect(() => { if (forbiddenEntry && user) acceptNewUser(user, false) }, [forbiddenEntry, user, acceptNewUser])
  useEffect(() => {
    const synchronizePage = () => {
      if(personnelPendingUrl.current){window.history.replaceState(null,'',personnelPendingUrl.current);setNavigationNotice('当前人员操作尚未结束，请先保存、放弃或核对结果。');return}
      if (currentUser.current) {
        const target = loginDestination(currentUser.current, true)
        if (target !== window.location.pathname + window.location.search + window.location.hash) window.history.replaceState(null, '', target)
      }
      const place = currentPlace(), before = shownPlace.current
      shownPlace.current = place
      // 基地、设备不用管理数据：同一家公司的列表和详情之间前进后退，由页面自己按地址栏切换
      const next = initialAdminPage(window.location.search)
      if (place === before && adminApi.mode === 'api' && (next === 'stations' || devicePages.includes(next))) { setPage(next); return }
      // 后退可能只改变同页基地／塘口，必须重新核验，不能复用旧范围和表单。
      setSnapshot(null); setLoadError(''); setRefreshError('')
      setPage(initialAdminPage(window.location.search))
      setLoadAttempt(value => value + 1)
    }
    const openDevicePage = () => { shownPlace.current = currentPlace(); setPage(initialAdminPage(window.location.search)) }
    window.addEventListener('popstate', synchronizePage)
    window.addEventListener(DEVICE_EVENT, openDevicePage)
    return () => { window.removeEventListener('popstate', synchronizePage); window.removeEventListener(DEVICE_EVENT, openDevicePage) }
  }, [])
  useEffect(() => {
    const channel = typeof BroadcastChannel !== 'undefined' ? new BroadcastChannel('huahai-session-state') : null
    let active = true
    if (channel) channel.onmessage = event => {
      if (event.data === 'logout') clearSessionState()
      if (event.data?.type === 'auth-changed' && event.data.tabId !== sessionTabId) {
        clearSessionState()
        void adminApi.restoreSession().then(restored => { if(active && restored) acceptNewUser(restored, false) }).catch(() => { /* Authentication stays cleared when restore fails. */ })
      }
    }
    window.addEventListener(SESSION_ENDED_EVENT, clearSessionState)
    return () => { active = false; window.removeEventListener(SESSION_ENDED_EVENT, clearSessionState); channel?.close() }
  }, [clearSessionState, acceptNewUser])
  useEffect(() => {
    if (adminApi.mode === 'demo') return
    let active = true
    void adminApi.restoreSession().then((restored) => {
      if (active && restored) acceptNewUser(restored)
    }).catch((reason) => {
      if (active) setLoadError(errorText(reason, '无法恢复管理会话'))
    }).finally(() => { if (active) setSessionChecked(true) })
    return () => { active = false }
  }, [acceptNewUser])
  useEffect(() => {
    const onFocus = (event: Event) => setHistoryFocused((event as CustomEvent<boolean>).detail === true)
    window.addEventListener(HISTORY_FOCUS_EVENT, onFocus)
    return () => window.removeEventListener(HISTORY_FOCUS_EVENT, onFocus)
  }, [])
  useEffect(() => {
    if (!user || screenRoute || gatewayRoute || sensorOnboardingRoute || lightweightRoute) return
    if (historyFocused) return
    let active = true
    let inFlight = false
    let lastRequestedAt = -Infinity
    const controller = new AbortController()
    const loadSnapshot = async () => {
      if (!active || inFlight || document.visibilityState === 'hidden') return
      inFlight = true
      lastRequestedAt = Date.now()
      try {
        // 摘要目录只有在用基地：地址栏没有基地（要算默认基地，需要设备计数），或地址栏的基地不在摘要目录里（停用/维护中），
        // 都改读管理目录，保证切页与 30 秒刷新不会把基地悄悄换掉
        const urlStation = new URLSearchParams(window.location.search).get('station_id')
        const management = !pagesUsingStationSummary.has(page) || !urlStation || managementStations.current.has(urlStation)
        let reloaded = false
        let data = await adminApi.getSnapshot(adminApi.mode === 'api' ? { modules: pageSnapshotModules[page] ?? [], stationDetails: management ? 'management' : false, directory: page === 'health' ? 'none' : page === 'organizations' ? 'organizations' : page === 'ingress' ? 'station-only' : 'stations', includeSetupStations: false, includeUserNames: page === 'approvals' || page === 'audit', scopedIngress: page === 'ingress', historicalStations: page === 'approvals' || page === 'ingress', signal: controller.signal } : undefined)
        if (adminApi.mode === 'api' && !management && urlStation && !data.stations.some(station => station.id === urlStation)) {
          // 地址栏的基地不在摘要目录里：记住它，本次与之后的刷新都读管理目录，不显示被换掉的基地
          managementStations.current.add(urlStation)
          if (!active) return
          reloaded = true
          data = await adminApi.getSnapshot(adminApi.mode === 'api' ? { modules: pageSnapshotModules[page] ?? [], stationDetails: 'management', directory: page === 'health' ? 'none' : page === 'organizations' ? 'organizations' : page === 'ingress' ? 'station-only' : 'stations', includeSetupStations: false, includeUserNames: page === 'approvals' || page === 'audit', scopedIngress: page === 'ingress', historicalStations: page === 'approvals' || page === 'ingress', signal: controller.signal } : undefined)
        }
        if (active) {
          setSnapshot({ page, data, management: adminApi.mode === 'api' && (management || reloaded) })
          setLoadError('')
          setRefreshError('')
        }
      } catch (reason) {
        if (active) {
          if (sessionEnded(reason)) {
            clearSessionState()
            return
          }
          const status = reason && typeof reason === 'object' && 'status' in reason ? reason.status : undefined
          const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''
          if (status === 403 || status === 404 || ['SCOPE_FORBIDDEN', 'ROLE_FORBIDDEN', 'FUNCTION_PERMISSION_FORBIDDEN', 'FUNCTION_FORBIDDEN', 'PERMISSION_DENIED', 'RESOURCE_NOT_FOUND'].includes(code)) {
            setSnapshot(null); setRefreshError('')
            setLoadError('当前公司或基地访问范围已变化，请重新读取当前授权资料。')
            return
          }
          const message = errorText(reason, '管理数据暂时无法读取')
          if (currentSnapshot.current?.page === page) setRefreshError(message)
          else setLoadError(message)
        }
      } finally {
        inFlight = false
      }
    }
    void loadSnapshot()
    if (adminApi.mode !== 'api') return () => { active = false; controller.abort() }
    const timer = window.setInterval(() => { void loadSnapshot() }, snapshotRefreshMs)
    const onVisibilityChange = () => {
      if (document.visibilityState === 'visible' && Date.now() - lastRequestedAt >= snapshotRefreshMs) {
        void loadSnapshot()
      }
    }
    document.addEventListener('visibilitychange', onVisibilityChange)
    return () => {
      active = false
      controller.abort()
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisibilityChange)
    }
  }, [clearSessionState, loadAttempt, user, page, screenRoute, gatewayRoute, sensorOnboardingRoute, lightweightRoute, historyFocused])
  useEffect(() => {
    if (!user || adminApi.mode !== 'api') return
    let active = true
    const timer = window.setInterval(() => {
      void adminApi.refreshSession().catch((reason) => {
        if (!active || (reason && typeof reason === 'object' && 'reasonCode' in reason && reason.reasonCode === 'ADMIN_SESSION_EPOCH_CHANGED')) return
        if (sessionEnded(reason)) {
          clearSessionState()
          return
        }
        setRefreshError(errorText(reason, '管理会话续期暂时失败，请检查网络'))
      })
    }, 5 * 60 * 1000)
    return () => { active = false; window.clearInterval(timer) }
  }, [clearSessionState, user])
  if (!sessionChecked) return <main className="loading">正在核验管理会话…</main>
  if (!user) return <Login onDone={acceptNewUser} />
  if (forbiddenEntry) return <main className="loading">正在打开当前账号有权限的页面…</main>
  const logout = async () => {
    try { await adminApi.logout() } finally { clearSessionState(); if (typeof BroadcastChannel !== 'undefined') { const channel = new BroadcastChannel('huahai-session-state'); channel.postMessage('logout'); channel.close() } }
  }
  const protectedView = (content: React.ReactNode) => <PermissionContext.Provider value={user.functionAccess}>{navigationNotice && <div className="toast" role="status">{navigationNotice}</div>}{content}</PermissionContext.Provider>
  if (!insurerScreenAccount && user.functionAccess?.route_permissions && !(user.functionAccess.surface_mode === 'BACKEND_AND_SCREEN' && user.functionAccess.effective_permissions.includes('surface.backend.access')) && !user.functionAccess.effective_permissions.includes('surface.screen.access')) return <main role="alert">当前账号尚未获授权进入后台或大屏，请联系公司超级管理员。</main>
  if (screenRoute) return !insurerScreenAccount && user.functionAccess?.route_permissions && !user.functionAccess.effective_permissions.includes('surface.screen.access') ? <main role="alert">当前账号没有基地大屏的查看权限。</main> : protectedView(<RouteContent key={loadAttempt}><ScreenWorkspace user={user} onLogout={logout} /></RouteContent>)
  if (gatewayRoute) return protectedView(<RouteContent key={loadAttempt}><GatewayOnboardingPortal user={user} onLogout={logout} /></RouteContent>)
  if (sensorOnboardingRoute) return protectedView(<RouteContent key={loadAttempt}><SensorOnboardingPortal user={user} onLogout={logout} /></RouteContent>)
  if (lightweightRoute) return protectedView(<AuthenticatedDataShell key={loadAttempt} initialPage={lightweightPage} page={page} onPage={selectPage} onSelectCompany={selectCompany} user={user} error="" onLogout={logout} onPasswordChanged={clearSessionState} onRetry={() => {}} />)
  if (snapshot?.page !== page) return protectedView(<AuthenticatedDataShell loading={!loadError} page={page} onPage={selectPage} onSelectCompany={selectCompany} user={user} error={loadError} onLogout={logout} onPasswordChanged={clearSessionState} onRetry={() => { setLoadError(''); setLoadAttempt(value => value + 1) }} />)
  const { data, management: stationDirectoryComplete } = snapshot
  return protectedView(<RelationContext.Provider value={data}><AdminRoleContext.Provider value={user.roles}><ServerBindingContext.Provider value={serverBindings(data)}><ActionAvailabilityContext.Provider value={actionAvailability(data)}><Shell stationDirectoryComplete={stationDirectoryComplete} data={data} user={user} page={page} onPage={selectPage} onSelectCompany={selectCompany} onLogout={logout} onPasswordChanged={clearSessionState} refreshError={refreshError} onDismissRefreshError={() => setRefreshError('')} onRefresh={() => setLoadAttempt((value) => value + 1)} /></ActionAvailabilityContext.Provider></ServerBindingContext.Provider></AdminRoleContext.Provider></RelationContext.Provider>)
}
