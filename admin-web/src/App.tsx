import {abbreviateIdentifier} from './identifierText'
import {isOpaqueIdentifier} from './identifierText'
import {useManagedCompanies} from './useManagedCompanies'
import CompanyCreateForm from './CompanyCreateForm'
import './people-management.css'
import './asset-workspace.css'
import Identifier from './Identifier'
import { timeZoneLabel } from './timeZoneLabel'
import { uiError } from './uiError'
import {AdminPondScope,usePondApi,type AdminPondValue} from './AdminPondContext'
import { companyFunctionAccess, operationAllowed } from './functionPermissions'
import { PermissionContext, usePermissionCheck } from './PermissionContext'
import { Component, Suspense, createContext, lazy, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type React from 'react'
import { adminApi } from './api'
import { mapIngressMessage } from './api/http'
import { stationActivity } from './stationActivity'
import PhoneLogin from './PhoneLogin'
import PhoneChange from './PhoneChange'
import PasswordInput from './PasswordInput'
import { cellSearchText, dateFieldNames, isoToLocalInput, localInputToIso } from './formValues'
import DemoCapabilities from './DemoCapabilities'
import AdminSidebar, { adminNavGroups, adminPageHref, adminPageAllowed, initialAdminPage, type AdminPage } from './AdminSidebar'
import { sessionCoordinator, sessionTabId } from './api/sessionCoordinator'
import { HISTORY_FOCUS_EVENT } from './api/readQueue'
import type { Advice, AdminJob, AdminSnapshot, AdminSnapshotOptions, AuthenticatedUser, FeedingPlan, Gateway, IngressMessage, Sensor, Station } from './types'

const routeCode = {
  ScreenWorkspace: () => import('./ScreenWorkspace'),
  AssetWorkspace: () => import('./AssetWorkspace').then(module => ({ default: module.AssetWorkspace })),
  TelemetryExplorer: () => import('./TelemetryExplorer'),
  ApprovalWorkspace: () => import('./ApprovalWorkspace'),
  AlertWorkspace: () => import('./AlertWorkspace').then(module => ({ default: module.AlertWorkspace })),
  AquacultureWorkspace: () => import('./AquacultureWorkspace').then(module => ({ default: module.AquacultureWorkspace })),
  MqttWorkspace: () => import('./MqttWorkspace'),
  SensorConfigurationWorkspace: () => import('./SensorConfigurationWorkspace'),
  SensorInventoryWorkspace: () => import('./SensorInventoryWorkspace'),
  SensorOnboardingWorkspace: () => import('./SensorOnboardingWorkspace'),
  SensorOnboardingPortal: () => import('./SensorOnboardingPortal'),
  GatewayApplicationWorkspace: () => import('./GatewayApplicationWorkspace'),
  GatewayOnboardingWorkspace: () => import('./GatewayOnboardingWorkspace'),
  GatewayOnboardingPortal: () => import('./GatewayOnboardingPortal'),
  PermissionWorkspace: () => import('./PermissionWorkspace'),
  FarmWorkspace: () => import('./FarmWorkspace'),
  PondBoardWorkspace: () => import('./pondBoard/PondBoardWorkspace'),
  DeviceBoardWorkspace: () => import('./deviceBoard/DeviceBoardWorkspace'),
  PeopleWorkspace: () => import('./peopleBoard/PeopleWorkspace'),
  UserWorkspace: () => import('./UserWorkspace').then(module => ({ default: module.UserWorkspace })),
  ProtocolWorkspace: () => import('./ProtocolWorkspace'),
  CalibrationWorkspace: () => import('./CalibrationWorkspace').then(module => ({ default: module.CalibrationWorkspace })),
  ReviewWorkspace: () => import('./ReviewWorkspace').then(module => ({ default: module.ReviewWorkspace })),
  RealAquacultureWorkspace: () => import('./RealAquacultureWorkspace').then(module => ({ default: module.RealAquacultureWorkspace })),
}
const ScreenWorkspace = lazy(routeCode.ScreenWorkspace)
const AssetWorkspace = lazy(routeCode.AssetWorkspace)
const TelemetryExplorer = lazy(routeCode.TelemetryExplorer)
const ApprovalWorkspace = lazy(routeCode.ApprovalWorkspace)
const AlertWorkspace = lazy(routeCode.AlertWorkspace)
const AquacultureWorkspace = lazy(routeCode.AquacultureWorkspace)
const MqttWorkspace = lazy(routeCode.MqttWorkspace)
const SensorConfigurationWorkspace = lazy(routeCode.SensorConfigurationWorkspace)
const SensorInventoryWorkspace = lazy(routeCode.SensorInventoryWorkspace)
const SensorOnboardingWorkspace = lazy(routeCode.SensorOnboardingWorkspace)
const SensorOnboardingPortal = lazy(routeCode.SensorOnboardingPortal)
const GatewayApplicationWorkspace = lazy(routeCode.GatewayApplicationWorkspace)
const GatewayOnboardingWorkspace = lazy(routeCode.GatewayOnboardingWorkspace)
const GatewayOnboardingPortal = lazy(routeCode.GatewayOnboardingPortal)
const PermissionWorkspace = lazy(routeCode.PermissionWorkspace)
const FarmWorkspace = lazy(routeCode.FarmWorkspace)
const PondBoardWorkspace = lazy(routeCode.PondBoardWorkspace)
const DeviceBoardWorkspace = lazy(routeCode.DeviceBoardWorkspace)
const PeopleWorkspace = lazy(routeCode.PeopleWorkspace)
const UserWorkspace = lazy(routeCode.UserWorkspace)
const ProtocolWorkspace = lazy(routeCode.ProtocolWorkspace)
const CalibrationWorkspace = lazy(routeCode.CalibrationWorkspace)
const ReviewWorkspace = lazy(routeCode.ReviewWorkspace)
const RealAquacultureWorkspace = lazy(routeCode.RealAquacultureWorkspace)

class RouteChunkBoundary extends Component<{ children: React.ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() { return { failed: true } }
  render() {
    return this.state.failed ? <section className="page-section" role="alert"><p>页面加载失败，请重新加载后重试。</p><button className="secondary" onClick={() => window.location.reload()}>重新加载页面</button></section> : this.props.children
  }
}
function RouteContent({ children }: { children: React.ReactNode }) {
  return <RouteChunkBoundary><Suspense fallback={<p className="loading" role="status">正在加载页面…</p>}>{children}</Suspense></RouteChunkBoundary>
}

type Page = AdminPage
const pageCode: Partial<Record<Page, Array<() => Promise<unknown>>>> = {
  permissions: [routeCode.PermissionWorkspace], farm: [routeCode.FarmWorkspace], ponds: [routeCode.PondBoardWorkspace], devices: [routeCode.DeviceBoardWorkspace], people: [routeCode.PeopleWorkspace],
  identity: [routeCode.UserWorkspace], stations: [routeCode.AssetWorkspace], gateways: [routeCode.AssetWorkspace], batches: [routeCode.AssetWorkspace],
  'gateway-onboarding': [routeCode.GatewayOnboardingWorkspace], mqtt: [routeCode.MqttWorkspace],
  'sensor-config': [routeCode.SensorConfigurationWorkspace], 'sensor-templates': [routeCode.SensorOnboardingWorkspace],
  'gateway-apps': [routeCode.GatewayApplicationWorkspace], sensors: [routeCode.SensorInventoryWorkspace],
  telemetry: [routeCode.TelemetryExplorer], security: [routeCode.AlertWorkspace], corrections: [routeCode.ReviewWorkspace],
  protocol: [routeCode.ProtocolWorkspace], approvals: [routeCode.ApprovalWorkspace], advice: [routeCode.ReviewWorkspace], feeding: [routeCode.ReviewWorkspace],
  aquaculture: [routeCode.AquacultureWorkspace], aquacultureReal: [routeCode.RealAquacultureWorkspace],
}
const snapshotRefreshMs = 30_000
const pagesUsingStationSummary = new Set<Page>(['overview', 'protocol', 'audit', 'recovery', 'approvals', 'ingress'])
const pageSnapshotModules: Partial<Record<Page, AdminSnapshotOptions['modules']>> = {
  overview: ['approvals', 'advice'], identity: [],
  gateways: ['approvals'], sensors: ['protocol'], 'sensor-config': ['protocol'], 'sensor-templates': ['protocol'],
  batches: ['batches', 'approvals'], inspections: ['inspections', 'batches', 'approvals'],
  approvals: ['approvals', 'batches'], feeding: ['feeding', 'batches'],
  telemetry: ['protocol'], ingress: [], security: ['security'], corrections: ['corrections'],
  protocol: ['protocol'], health: ['health'], recovery: ['recovery'], advice: ['advice'], audit: ['audit'],
}
function loginDestination(user: AuthenticatedUser, preservePath: boolean) {
  const access = user.functionAccess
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
    || pathname === '/' && new URLSearchParams(search).has('workspace') && backend && adminPageAllowed(initialAdminPage(search), access)
  )) return pathname + search + hash
  if (backend) {
    // 农事侧页面（需公司成员身份）不抢默认落点，保持原有优先进入后台已授权功能的行为。
    const entries = adminNavGroups.flatMap(group => group.entries)
    const farmSide: AdminPage[] = ['farm', 'ponds', 'devices', 'people']
    const first = (entries.find(([page]) => !farmSide.includes(page) && adminPageAllowed(page, access))
      ?? entries.find(([page]) => adminPageAllowed(page, access)))?.[0]
    if (first && first !== 'overview') return adminPageHref(first)
  }
  return '/'
}
type Detail = { title: string; subtitle: string; facts: Array<[string, string]>; technicalFacts?: Array<[string,string]>; actions?: React.ReactNode; note?: string } | null
const AdminRoleContext = createContext<string[]>([])
const ServerBindingContext = createContext<Record<string, Record<string, unknown>>>({})
const ActionAvailabilityContext = createContext<Record<string, boolean>>({})
const RelationContext = createContext<AdminSnapshot | null>(null)
const SESSION_ENDED_EVENT = 'huahai-admin-session-ended'
const SESSION_END_REASONS = new Set(['AUTH_SESSION_REQUIRED', 'AUTH_SESSION_EXPIRED', 'AUTH_SESSION_REVOKED', 'AUTH_SESSION_INVALID', 'AUTH_SESSION_TOKEN_REUSED'])
const sessionEnded = (reason: unknown) => {
  if (!reason || typeof reason !== 'object' || !('reasonCode' in reason)) return false
  return SESSION_END_REASONS.has(String((reason as { reasonCode?: unknown }).reasonCode ?? ''))
}


const UI_TEXT: Record<string, string> = {
  TEST_GENERATOR: '测试生成数据',
  DEVICE: '现场设备',
  MANUAL: '人工录入',
  LAB: '实验室检测',
  AI_DERIVED: 'AI分析结果',
  ADMIN_MANAGED: '管理建档',
  LEGACY_IMPORT: '历史数据导入',
  UNKNOWN: '来源待补充',
  UNAVAILABLE: '当前不适用',
  ACTIVE: '已启用',
  INACTIVE: '未启用',
  MAINTENANCE: '维护中',
  PENDING: '待处理',
  PLANNED: '计划中',
  COMPLETED: '已完成',
  CANCELLED: '已取消',
  LOCKED: '已锁定',
  DISABLED: '已停用',
  CALIBRATION_DUE: '待标定',
  FAULT: '故障',
  QUARANTINED: '已隔离',
  REVOKED: '已撤销',
  PASS: '通过',
  FAIL: '不通过',
  INCONCLUSIVE: '结论不确定',
  APPROVED: '已批准',
  REJECTED: '已拒绝',
  APPROVE: '批准',
  REJECT: '拒绝',
  DRAFT: '草稿',
  PENDING_REVIEW: '待审核',
  APPLIED: '已应用',
  GOOD: '正常',
  SUSPECT: '',
  BAD: '异常',
  MISSING: '缺失',
  ADD: '新增',
  CHANGE: '修改',
  DEPRECATE: '停用',
  DISPLAY: '展示数据',
  CONTROL: '控制指令',
  STATION_REPORT: '基地上报',
  TERMINAL_REPORT: '终端上报',
  RUNNING: '执行中',
  SUCCEEDED: '已成功',
  SUCCESS: '成功',
  FAILED: '已失败',
  EXPIRED: '已过期',
  AUDIT_EXPORT: '审计导出',
  TEST_DATA_CLEANUP: '测试数据清理',
  INVALIDATE: '标记无效',
  RECLASSIFY_QUALITY: '重新判定质量',
  REPLACE_DISPLAY_VALUE: '替换展示值',
  AUDIT: '审计导出',
  CREDIT_EVIDENCE: '确权证据',
  CROP: '种植',
  LIVESTOCK: '畜牧',
  POULTRY: '禽类养殖',
  AQUACULTURE: '水产养殖',
  MIXED: '综合种养',
  SENSOR_MEASUREMENT: '传感器测量',
  FEEDER_DURATION_TO_KG: '投喂时长换算重量',
  VERIFIED: '已核验',
  UNVERIFIED: '待核验',
  PLATFORM_SUPER_ADMIN: '平台超级管理员',
  ORG_ADMIN: '机构管理员',
  STATION_OPERATOR: '基地操作员',
  INSPECTOR: '检测人员',
  AI_ANALYST: 'AI分析人员',
  REVIEWER: '审核人员',
  CONTROL_OPERATOR: '设备控制员',
  AUDITOR: '审计人员',
  VIEWER: '只读用户',
}
const uiText = (value: string) => UI_TEXT[value] ?? value
const ERROR_TEXT: Record<string, string> = {
  ADMIN_NETWORK_UNAVAILABLE: '无法连接管理服务，请检查网络后重试',
  ADMIN_RESPONSE_INVALID: '管理服务返回内容异常，请稍后重试',
  ADMIN_CAPABILITY_DISABLED: '该功能尚未启用',
  ROLE_FORBIDDEN: '当前账号没有执行此操作的权限',
  AUTH_INVALID_CREDENTIALS: '登录名或密码不正确，请核对后重新输入',
  AUTH_LOGIN_TEMPORARILY_LOCKED: '登录尝试过多，已临时锁定。请稍后重试或联系管理员解除锁定',
  AUTH_MFA_TEMPORARILY_LOCKED: '验证码尝试过多，已临时锁定。请稍后重试',
  AUTH_SESSION_REQUIRED: '管理会话已结束，请重新登录',
  AUTH_SESSION_EXPIRED: '管理会话已过期，请重新登录',
  AUTH_SESSION_REVOKED: '管理会话已失效，请重新登录',
  AUTH_SESSION_INVALID: '管理会话无效，请重新登录',
  AUTH_SESSION_TOKEN_REUSED: '检测到已失效会话，请重新登录',
  ADMIN_SNAPSHOT_UNAVAILABLE: '管理数据暂时无法读取',
  AUTH_SESSION_BOOTSTRAP_FAILED: '无法恢复管理会话',
  AUTH_SESSION_REFRESH_FAILED: '管理会话刷新失败',
  AUTH_LOGOUT_FAILED: '退出失败，请刷新页面后重试',
  FEEDING_PLAN_BINDING_UNAVAILABLE: '投喂计划缺少必要的审批绑定',
}
const errorText = (reason: unknown, fallback = '操作失败，请稍后重试') => {
  const raw = reason instanceof Error ? reason.message : String(reason ?? '')
  const code = raw.match(/\b[A-Z][A-Z0-9_]{2,63}\b/)?.[0]
  return code ? (ERROR_TEXT[code] ?? uiError(reason, fallback)) : uiError(reason, fallback)
}
const sourceLabel = (source: string | undefined) => {
  const normalized = source || 'UNKNOWN'
  return normalized === 'MIXED' ? '多种数据来源' : uiText(normalized)
}
const sourceSummary = (items: Array<{ source: string }>) => {
  const sources = new Set(items.map((item) => item.source))
  return sources.size === 0 ? 'UNAVAILABLE' : sources.size === 1 ? [...sources][0] : 'MIXED'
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
  for (const item of data.feedingPlans) {
    result[`/feeding-plans/${item.id}/submit`] = { evidence_set_hash: item.evidenceSetHash }
    result[`/feeding-plans/${item.id}/review`] = { review_request_id: item.reviewRequestId, evidence_set_hash: item.evidenceSetHash }
    result[`/feeding-plans/${item.id}/prepare-command`] = { evidence_set_hash: item.evidenceSetHash }
  }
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
  for (const item of data.feedingPlans) {
    result[`/feeding-plans/${item.id}/submit`] = item.rawStatus === 'DRAFT'
    result[`/feeding-plans/${item.id}/review`] = item.rawStatus === 'PENDING_REVIEW'
    result[`/feeding-plans/${item.id}/prepare-command`] = item.rawStatus === 'APPROVED'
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
      {detail.technicalFacts&&<details><summary>档案编号与来源</summary><dl>{detail.technicalFacts.map(([label,value])=><div key={label}><dt>{label}</dt><dd><Identifier value={value} label={label}/></dd></div>)}</dl></details>}
      {detail.actions&&<div className="drawer-actions">{detail.actions}</div>}
      {detail.note && <div className="boundary-note"><strong>操作边界</strong><p>{detail.note}</p></div>}
      <div className="drawer-actions"><button className="secondary" onClick={onClose}>返回列表</button></div>
    </aside>
  </div>
}

function PrepareConfirmation({ plan, onCancel, onConfirm }: { plan: FeedingPlan | null; onCancel: () => void; onConfirm: () => void }) {
  const dialogRef = useRef<HTMLElement>(null)
  useEffect(() => {
    if (!plan) return
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const dialog = dialogRef.current
    const focusable = () => Array.from(dialog?.querySelectorAll<HTMLElement>('button:not([disabled]), [href], [tabindex]:not([tabindex="-1"])') ?? [])
    focusable()[0]?.focus()
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { event.preventDefault(); onCancel(); return }
      if (event.key !== 'Tab') return
      const items = focusable()
      if (items.length === 0) return
      const first = items[0]
      const last = items[items.length - 1]
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus() }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus() }
    }
    document.addEventListener('keydown', onKeyDown)
    return () => { document.removeEventListener('keydown', onKeyDown); previous?.focus() }
  }, [plan, onCancel])
  if (!plan) return null
  return <div className="drawer-layer" role="presentation" onMouseDown={onCancel}>
    <aside ref={dialogRef} className="evidence-drawer" role="dialog" aria-modal="true" aria-labelledby="prepare-confirm-title" tabIndex={-1} onMouseDown={(event) => event.stopPropagation()}>
      <div className="drawer-head"><div><p>高风险操作确认</p><h2 id="prepare-confirm-title">准备投喂命令草案</h2><span><Identifier value={String(plan.id??'—')}/> · {plan.stationCode}</span></div><button className="icon-button" onClick={onCancel} aria-label="关闭确认页">×</button></div>
      <dl><div><dt>批次</dt><dd>{plan.batch}</dd></div><div><dt>当前状态</dt><dd>{plan.status}</dd></div><div><dt>日台账</dt><dd>{plan.dailyLimit}</dd></div><div><dt>冻结证据</dt><dd>{plan.evidence}</dd></div><div><dt>数据来源</dt><dd>{sourceLabel(plan.source)}</dd></div></dl>
      <div className="boundary-note"><strong>不会下发设备</strong><p>本操作只在隔离演示状态中准备草案。正式API仍须重新校验角色、范围、审批哈希、对象版本、日限额、安全锁和幂等键，并在同一事务记录审计。</p></div>
      <div className="drawer-actions"><button className="secondary" onClick={onCancel}>取消</button><button className="primary" onClick={onConfirm}>确认准备草案</button></div>
    </aside>
  </div>
}

function Login({ onDone }: { onDone: (user: AuthenticatedUser) => void }) {
  const [phoneMode, setPhoneMode] = useState(adminApi.mode === 'api')
  const [phase, setPhase] = useState<'password' | 'mfa' | 'recovery'>('password')
  const [loginName, setLoginName] = useState(adminApi.mode === 'demo' ? 'reviewer' : '')
  const [password, setPassword] = useState(adminApi.mode === 'demo' ? 'demo-only' : '')
  const [code, setCode] = useState('')
  const [error, setError] = useState('')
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
      onDone(phase === 'recovery' ? await adminApi.verifyMfaRecovery(code) : await adminApi.verifyMfa(code))
    } catch (reason) {
      const invalid = reason instanceof Error && /AUTH_MFA_(?:RECOVERY_)?INVALID/.test(reason.message)
      setError(invalid ? '验证失败，请检查凭据或验证码后重试' : errorText(reason, '验证失败，请检查凭据或验证码后重试'))
    }
  }
  if (phoneMode) return <PhoneLogin onDone={onDone} onPassword={() => setPhoneMode(false)} />
  return <main className="login-page admin-app"><section className="login-panel" aria-labelledby="login-title">
    <div className="field-line"><span>华海AI农业物联网</span><b>管理后台</b></div>
    <h1 id="login-title">{phase === 'password' ? '登录管理后台' : phase === 'mfa' ? '验证身份' : '使用恢复码'}</h1>
    {adminApi.mode === 'demo' ? <div className="source-banner"><SourceTag source="TEST_GENERATOR" /> <span>本演示仅使用隔离测试数据。</span></div> : <div className="source-banner"><strong>在线管理模式</strong><span>登录后只显示当前账户获授权的组织与基地。</span></div>}
    <form onSubmit={submit} noValidate>
      {phase === 'password' ? <><label>登录名<input autoFocus value={loginName} onChange={(e) => setLoginName(e.target.value)} autoComplete="username" /></label><label>密码<PasswordInput value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" /></label>{adminApi.mode === 'demo' && <p className="help">隔离演示账号：reviewer（审核）或 controller（控制）；演示密码 demo-only。</p>}</> : phase === 'mfa' ? <><label>6 位验证代码<input autoFocus inputMode="numeric" maxLength={6} value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))} aria-describedby="mfa-help" /></label><p id="mfa-help" className="help">请输入身份验证器当前显示的六位代码；同一时间片代码不能重复使用。</p>{adminApi.mode === 'api' && <button className="text-button" type="button" onClick={() => { setCode(''); setError(''); setPhase('recovery') }}>改用恢复码</button>}</> : <><label>一次性恢复码<input autoFocus value={code} onChange={(e) => setCode(e.target.value)} autoComplete="one-time-code" aria-describedby="mfa-help" /></label><p id="mfa-help" className="help">请输入尚未使用的一次性恢复码。</p><button className="text-button" type="button" onClick={() => { setCode(''); setError(''); setPhase('mfa') }}>改用身份验证器</button></>}
      {error && <p className="form-error" role="alert">{error}</p>}
      <button className="primary" type="submit">{phase === 'password' ? (adminApi.mode === 'api' ? '登录并进入' : '继续验证') : '验证并进入'}</button>
    </form>
    {adminApi.mode === 'api' && <button className="text-button" onClick={() => setPhoneMode(true)}>手机号验证码登录</button>}
  </section></main>
}

function PasswordChangeDialog({ open, onClose, onChanged }: { open: boolean; onClose: () => void; onChanged: () => void }) {
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    if (!open) { setCurrentPassword(''); setNewPassword(''); setConfirmation(''); setError(''); setBusy(false) }
  }, [open])
  if (!open) return null
  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    setError('')
    if (newPassword.length < 6 || newPassword.length > 1024 || /\s/.test(newPassword)) {
      setError('新密码至少6位，最多1024位，不能含空格')
      return
    }
    if (newPassword === currentPassword) { setError('新密码不能与当前密码相同'); return }
    if (newPassword !== confirmation) { setError('两次输入的新密码不一致'); return }
    setBusy(true)
    try {
      await adminApi.changePassword({ currentPassword, newPassword })
      onChanged()
    } catch (reason) {
      setError(reason instanceof Error && reason.message.includes('AUTH_INVALID_CREDENTIALS') ? '当前密码不正确' : '密码修改失败，请检查密码规则后重试')
    } finally { setBusy(false) }
  }
  return <div className="drawer-layer" role="presentation" onMouseDown={onClose}>
    <aside className="evidence-drawer password-dialog" role="dialog" aria-modal="true" aria-labelledby="password-dialog-title" onMouseDown={(event) => event.stopPropagation()}>
      <div className="drawer-head"><div><h2 id="password-dialog-title">修改密码</h2><span>修改成功后，所有设备上的管理会话都会退出。</span></div><button className="icon-button" onClick={onClose} aria-label="关闭修改密码">×</button></div>
      <form onSubmit={submit} noValidate>
        <label>当前密码<PasswordInput autoFocus value={currentPassword} onChange={(event) => setCurrentPassword(event.target.value)} autoComplete="current-password" /></label>
        <label>新密码<PasswordInput value={newPassword} onChange={(event) => setNewPassword(event.target.value)} autoComplete="new-password" aria-describedby="new-password-help" /></label>
        <p className="help" id="new-password-help">至少6位，最多1024位，不能含空格。</p>
        <label>再次输入新密码<PasswordInput value={confirmation} onChange={(event) => setConfirmation(event.target.value)} autoComplete="new-password" /></label>
        {error && <p className="form-error" role="alert">{error}</p>}
        <div className="drawer-actions"><button className="secondary" type="button" onClick={onClose}>取消</button><button className="primary" type="submit" disabled={busy}>{busy ? '正在修改…' : '修改密码'}</button></div>
      </form>
    </aside>
  </div>
}

const pondSelectionRequired = (data: AdminSnapshot, module: keyof AdminSnapshot['moduleAvailability']) => !data.moduleAvailability[module] && data.moduleReasons?.[module] === '请先选择塘口'

function Overview({ data, onPage, onDetail }: { data: AdminSnapshot; onPage: (page: Page) => void; onDetail: (detail: Detail) => void }) {
  const station = data.stations[0]
  const pendingApprovals = data.moduleAvailability.approvals ? data.approvals.filter(item => item.rawStatus === 'PENDING_REVIEW') : []
  const pendingCount = data.moduleAvailability.approvals ? pendingApprovals.length : '—'
  const normalGateways = data.gateways.filter((item) => item.status === '正常').length
  const isolatedGateways = data.gateways.filter((item) => item.status === '已隔离').length
  const needsAttention = data.sensors.find((item) => item.status === '需关注')
  const source = station?.source ?? 'UNAVAILABLE'
  const hasObservations = data.moduleAvailability.telemetry && data.telemetry.length > 0
  const gatewayNeedsPond = pondSelectionRequired(data, 'gateways'), telemetryNeedsPond = pondSelectionRequired(data, 'telemetry')
  const gatewayUnavailable = data.moduleReasons?.gateways === '无权限' ? '无权查看' : '详情模块暂不可用'
  const telemetryUnavailable = data.moduleReasons?.telemetry === '无权限' ? '无权查看观测' : '观测暂不可用'
  if (!station) return <EmptyState title="尚无授权基地" description="当前账户范围内没有可查看的基地，请联系组织管理员分配范围。" />
  return <section className="page-section"><header className="page-title"><div><h1>运营总览</h1></div><SourceTag source={source} /></header>
    <div className="fact-strip" aria-label="当前状态"><button onClick={() => onPage('stations')}><span>当前基地</span><strong>{station.name}</strong><em>{uiText(station.status)}</em></button><button onClick={() => onPage('gateways')}><span>网关状态</span><strong>{gatewayNeedsPond ? '请先选择塘口' : !data.moduleAvailability.gateways ? gatewayUnavailable : data.gateways.length === 0 ? '尚未接入' : `${normalGateways} 正常 / ${isolatedGateways} 已隔离`}</strong><em>{gatewayNeedsPond ? '进入设备页选塘查看' : !data.moduleAvailability.gateways ? data.moduleReasons?.gateways === '无权限' ? '当前账号无网关查看权限' : `站点元数据：${station.gatewayCount ?? '未提供'} 台，待核验` : `网关 ${data.gateways.length} 台`}</em></button><button onClick={() => onPage('approvals')}><span>待审批</span><strong>{pendingCount}</strong><em>{data.moduleAvailability.approvals ? '需要双人复核' : '审批模块暂不可用'}</em></button><button onClick={() => onPage('telemetry')}><span>数据新鲜度</span><strong>{telemetryNeedsPond ? '请先选择塘口' : data.moduleAvailability.telemetry ? station.freshness : data.moduleReasons?.telemetry === '无权限' ? '无权查看' : '新鲜度不可用'}</strong><em>{telemetryNeedsPond ? '进入采样页选塘查看' : `来源：${sourceLabel(source)}`}</em></button></div>
    <div className="workspace-grid"><section className="workspace-block"><div className="section-heading"><div><h2>{station.name}</h2></div><button className="text-button" onClick={() => onDetail({ title: station.name, subtitle: station.code, facts: [['组织', station.organization], ['状态', station.status], ['数据来源', sourceLabel(source)], ['最新观测', telemetryNeedsPond ? '选塘后查看' : !data.moduleAvailability.telemetry ? telemetryUnavailable : station.freshness]], note: source === 'TEST_GENERATOR' ? '当前仅为隔离测试数据，不能据此认定为现场设备接入。' : '所有操作仍需服务端权限、范围和状态机校验。' })}>查看基地证据</button></div>
      <ol className="thread"><li><b>基地</b><span><Identifier value={String(station.code??'—')}/></span></li><li><b>网关</b><span>{gatewayNeedsPond ? '选塘后查看设备' : !data.moduleAvailability.gateways ? gatewayUnavailable : data.gateways.length === 0 ? '尚未建档或接入' : `${data.gateways.length} 台已建档`}</span></li><li><b>事实</b><span>{telemetryNeedsPond ? '选塘后查看采样' : !data.moduleAvailability.telemetry ? telemetryUnavailable : `${data.telemetry.length} 项已读取观测 · ${station.freshness} · ${sourceLabel(source)}`}</span></li><li><b>建议</b><span>{data.advice.length} 项建议记录</span></li><li><b>审批</b><span>{pendingCount} 个申请待审核</span></li></ol>
    </section><section className="workspace-block"><div className="section-heading"><div><h2>{telemetryNeedsPond ? '塘口采样' : !data.moduleAvailability.telemetry ? telemetryUnavailable : hasObservations ? '数据已接入' : '等待观测接入'}</h2></div></div>{telemetryNeedsPond ? <button className="text-button" onClick={() => onPage('telemetry')}>选择塘口查看采样</button> : !data.moduleAvailability.telemetry ? <p className="empty-copy">{data.moduleReasons?.telemetry === '无权限' ? '当前账号无采样查看权限。' : '当前未完整读取采样模块，请核对权限或稍后刷新。'}</p> : !hasObservations ? <p className="empty-copy">当前尚未读取到本站观测，请在传感器采集配置中核对通道和采样情况。</p> : <><p className="empty-copy">本站已读取 {data.telemetry.length} 项观测，可在传感器或采样数据页面查看测点与质量详情。</p><ul className="next-list">{needsAttention && <li><Status>需关注</Status><span>{needsAttention.name}：{needsAttention.calibration}</span><button className="text-button" onClick={() => onPage('sensors')}>查看</button></li>}{pendingApprovals.length > 0 && <li><Status>待审批</Status><span>{pendingApprovals[0].type}需要按审批策略处理</span><button className="text-button" onClick={() => onPage('approvals')}>查看</button></li>}{data.advice.length > 0 && <li><Status>待审批</Status><span>AI 建议证据集尚未审核</span><button className="text-button" onClick={() => onPage('advice')}>核验</button></li>}</ul></>}</section></div>
  </section>
}

function EmptyState({ title, description, onRetry }: { title: string; description: string; onRetry?: () => void }) {
  return <main className="empty-state"><h1>{title}</h1><p>{description}</p>{onRetry && <button className="primary" onClick={onRetry}>重新加载</button>}</main>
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
  return <section className="page-section"><header className="page-title"><div><h1>{title}</h1>{intro && <span>{intro}</span>}</div><SourceTag source={source} /></header><div className="asset-toolbar"><label>搜索{title}<input aria-label={`搜索${title}`} placeholder="名称、状态或编号" value={query} onChange={e => { setQuery(e.target.value); setPage(0) }} /></label>{query && <button className="secondary" type="button" onClick={() => { setQuery(''); setPage(0) }}>清除搜索</button>}<span role="status">{query ? '本次加载匹配 ' : '已加载 '}{filtered.length} 条</span></div><div className="table-frame"><table><thead><tr>{headers.map((header) => <th key={header}>{header}</th>)}</tr></thead><tbody>{filtered.slice(current * 20, current * 20 + 20).map((row, index) => <tr key={index}>{row.map((cell, cellIndex) => <td key={cellIndex} data-label={headers[cellIndex]}>{typeof cell==='string'&&isOpaqueIdentifier(cell)?<Identifier value={cell} label={headers[cellIndex]}/>:cell}</td>)}</tr>)}</tbody></table></div>{!loading && !filtered.length && <p className="boundary-note">{query ? '没有匹配结果，请调整搜索条件。' : '当前范围暂无记录。'}</p>}{pages > 1 && <div className="asset-pagination"><button className="secondary" disabled={current === 0} onClick={() => setPage(current - 1)}>上一页</button><span>第 {current + 1}/{pages} 页</span><button className="secondary" disabled={current === pages - 1} onClick={() => setPage(current + 1)}>下一页</button></div>}</section>
}

type MutationField = { name: string; label: string; kind?: 'text' | 'password' | 'number' | 'json' | 'select'; required?: boolean; options?: string[]; placeholder?: string }
type MutationPanelProps = { initialOpen?: boolean; title: string; path: string | ((values: Record<string, string>) => string); method?: 'POST' | 'PATCH'; fields: MutationField[]; fixedPayload?: Record<string, unknown>; buildPayload?: (values: Record<string, string>) => Record<string, unknown>; version?: number; highRisk?: boolean; impact: string; enabled: boolean; stateAllowed?: boolean; submitLabel?: string; confirmationText?: string; onSuccess?: () => void }

function MutationPanel({ initialOpen = false, title, path, method = 'POST', fields, fixedPayload = {}, buildPayload, version, highRisk = false, impact, enabled, stateAllowed = true, submitLabel, confirmationText, onSuccess }: MutationPanelProps) {
  const permission = usePermissionCheck()
  const pondApi=usePondApi(),pondManaged=!!pondApi.context&&typeof path==='string'&&/^\/(gateways|sensors)\//.test(path)
  enabled=enabled&&(!pondManaged||pondApi.context?.canWrite===true)
  const relations = useContext(RelationContext)
  const serverBinding = useContext(ServerBindingContext)
  const currentRoles = useContext(AdminRoleContext)
  const availability = useContext(ActionAvailabilityContext)
  const boundPath = typeof path === 'string' ? path : ''
  const automatic = boundPath === '/metric-change-requests'
    ? { schema_change_required: false, ...(serverBinding[boundPath] ?? {}) }
    : boundPath ? (serverBinding[boundPath] ?? {}) : {}
  const mergedFixedPayload = { ...automatic, ...fixedPayload }
  const gatewayApproval = /\/gateways\/[^/]+\/(activate|revoke)$/.test(boundPath)
  const requiresVersion = gatewayApproval || method === 'PATCH'
    || /\/(transition|quarantine|ack|resolve|suppress|expire|review|revoke|prepare-command)$/.test(boundPath)
    || /\/feeding-plans\/[^/]+\/submit$/.test(boundPath)
  const highRiskRoleAllowed = !gatewayApproval
    || ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'REVIEWER'].some((role) => currentRoles.includes(role))
  const [values, setValues] = useState<Record<string, string>>({})
  const [confirmed, setConfirmed] = useState(false)
  const [error, setError] = useState('')
  const [success, setSuccess] = useState('')
  const [busy, setBusy] = useState(false)
  const submitting = useRef(false)
  const retry = useRef<{ body: string; key: string } | null>(null)
  const choices = (field: MutationField): Array<{ value: string; label: string }> | undefined => {
    if (!relations) return undefined
    const stationId = values.station_id
    if (field.name === 'organization_id') return relations.organizations.filter(o => o.id).map(o => ({ value: o.id, label: o.name }))
    if (field.name === 'station_id') return relations.stations.filter(s => s.id && (!values.organization_id || s.organizationId === values.organization_id)).map(s => ({ value: s.id!, label: s.name }))
    if (field.name === 'batch_id') return relations.batches.filter(b => b.internalId && (!stationId || b.stationId === stationId)).map(b => ({ value: b.internalId!, label: `${b.name} · ${b.species}` }))
    if (field.name === 'gateway_id') return relations.gateways.filter(g => g.id && (!stationId || g.stationId === stationId)).map(g => ({ value: g.id!, label: g.code }))
    if (field.name === 'observation_event_id') return relations.telemetry.filter(t => t.correctionEligible && t.observationEventId).map(t => ({ value: t.observationEventId!, label: `${t.metric} · ${t.value} · ${t.observedAt}` }))
    return undefined
  }
  if (!stateAllowed || !permission(boundPath || (typeof path === 'function' ? path(values) : ''), method, enabled && highRiskRoleAllowed) || availability[boundPath] === false || adminApi.mode !== 'api') return null
  if (requiresVersion && (typeof version !== 'number' || !Number.isSafeInteger(version) || version < 1)) return <div className="boundary-note"><strong>对象版本不可用</strong><p>请刷新列表后重试。</p></div>
  if (fields.some(field => field.required && ['payload_hash', 'object_hash', 'scope_hash', 'leaf_hash'].includes(field.name) && !/^[0-9a-f]{64}$/.test(String(mergedFixedPayload[field.name] ?? '')))) return <div className="boundary-note"><strong>{title}暂不可执行</strong><p>尚未取得完整的审批绑定信息。请先完成申请或刷新详情；无需手动填写校验码。</p></div>
  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    if (submitting.current || !stateAllowed || availability[boundPath] === false || !permission(typeof path === 'function' ? path(values) : path, method, enabled && highRiskRoleAllowed)) return
    setError('')
    setSuccess('')
    for (const field of fields) {
      if (field.required && mergedFixedPayload[field.name] === undefined && !values[field.name]?.trim()) {
        setError(field.label + '不能为空')
        return
      }
      const allowed = choices(field)
      if (allowed && values[field.name] && !allowed.some(option => option.value === values[field.name])) { setError(`${field.label}已失效，请重新选择`); return }
    }
    if (highRisk && !confirmed) {
      setError(confirmationText ? '请先确认本次操作的影响范围' : '请先确认影响范围和审批责任')
      return
    }
    try {
      const payload: Record<string, unknown> = { ...mergedFixedPayload }
      if (buildPayload) Object.assign(payload, buildPayload(values))
      else {
        for (const field of fields) {
          if (mergedFixedPayload[field.name] !== undefined) continue
          const value = values[field.name]?.trim() ?? ''
          if (!value) continue
          payload[field.name] = field.kind === 'number' ? Number(value) : field.kind === 'json' ? JSON.parse(value) : value
        }
      }
      if (version !== undefined && !gatewayApproval) payload.version = version
      const body = JSON.stringify(payload)
      if (!retry.current || retry.current.body !== body) retry.current = { body, key: crypto.randomUUID() }
      submitting.current = true
      setBusy(true)
      await (pondManaged?pondApi:adminApi).mutate(typeof path === 'function' ? path(values) : path, method, payload, { version, idempotencyKey: retry.current.key })
      setSuccess(title + '已提交')
      setConfirmed(false)
      onSuccess?.()
    } catch (reason) {
      if (sessionEnded(reason)) {
        window.dispatchEvent(new Event(SESSION_ENDED_EVENT))
        return
      }
      setError(errorText(reason, '提交失败，请检查填写内容'))
    } finally {
      submitting.current = false
      setBusy(false)
    }
  }
  return <details className="mutation-panel" open={initialOpen || undefined}><summary>{title}</summary><form onSubmit={submit} noValidate><div className="mutation-grid">{fields.map((field) => {
    const fixed = mergedFixedPayload[field.name]
    if (fixed !== undefined) return null
    const display = fixed === undefined ? (values[field.name] ?? '') : String(fixed)
    if (dateFieldNames.has(field.name)) return <label key={field.name}>{field.label}<input type="datetime-local" aria-label={field.label} disabled={busy} value={isoToLocalInput(display)} onChange={event => setValues(current => ({ ...current, [field.name]: localInputToIso(event.target.value) }))} /><small>时区：{timeZoneLabel(Intl.DateTimeFormat().resolvedOptions().timeZone)}</small></label>
    const options = choices(field)
    if (options) return <label key={field.name}>{({ station_id: '所属基地', organization_id: '经营主体', batch_id: '生产批次', gateway_id: '采集网关', observation_event_id: '可更正的原始观测' } as Record<string, string>)[field.name]}<select disabled={busy} value={display} onChange={event => setValues(current => ({ ...current, [field.name]: event.target.value, ...(field.name === 'organization_id' ? { station_id: '', gateway_id: '', batch_id: '' } : field.name === 'station_id' ? { gateway_id: '', batch_id: '' } : {}) }))}><option value="">请选择</option>{options.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}</select>{!options.length && <small>当前没有可选对象，请先完成相关建档或检查权限。</small>}</label>
    return <label key={field.name}>{field.label}{field.kind === 'select' ? <select disabled={fixed !== undefined} value={display} onChange={(event) => setValues((current) => ({ ...current, [field.name]: event.target.value }))}><option value="">请选择</option>{field.options?.map((option) => <option key={option} value={option}>{uiText(option)}</option>)}</select> : <input readOnly={fixed !== undefined} type={field.kind === 'number' ? 'number' : field.kind === 'password' ? 'password' : 'text'} value={display} placeholder={field.placeholder} onChange={(event) => setValues((current) => ({ ...current, [field.name]: event.target.value }))} />}</label>
  })}</div>{highRisk && <label className="confirm-line"><input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} />{confirmationText ?? `我确认本次操作影响范围为：${impact}，并接受相应审批与审计要求。`}</label>}<div className="mutation-footer"><button className="primary" type="submit" disabled={busy}>{busy ? '正在提交…' : submitLabel ?? `提交${method === 'PATCH' ? '修改' : '申请'}`}</button>{error && <span className="form-error" role="alert">{error}</span>}{success && <span className="success-copy" role="status">{success}</span>}</div></form></details>
}

const canRole = (roles: string[], allowed: string[]) => adminApi.mode === 'api' && allowed.some((role) => roles.includes(role))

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

function OrganizationPage({ organizations, roles, onRefresh, onDetail, onPeople, onStations, actorId }: { actorId?:string;onPeople?:(id:string)=>void;onStations?:(id:string)=>void; organizations: AdminSnapshot['organizations']; roles?: string[]; onRefresh?: () => void; onDetail: (detail: Detail) => void }) {
  const currentRoles = roles ?? useContext(AdminRoleContext)
  const canManage = canRole(currentRoles, ['PLATFORM_SUPER_ADMIN'])
  const [locateCompany,setLocateCompany]=useState(''),[query,setQuery]=useState(''),[status,setStatus]=useState(''),[sort,setSort]=useState('name'),[creating,setCreating]=useState(false),[creationKey,setCreationKey]=useState(0),[creationPending,setCreationPending]=useState(false),[creationLocked,setCreationLocked]=useState(false),[createdCompany,setCreatedCompany]=useState<{organization_id:string;status:string;name:string}|null>(null)
  const createdCompanyActions=useRef<HTMLDivElement>(null)
  const companyAccess=useContext(PermissionContext)
  const managedAllowed=canManage||Boolean(companyAccess?.is_company_permission_owner||companyAccess?.organization_permissions?.some(item=>item.is_company_permission_owner))
  const authorizationFrame=JSON.stringify([currentRoles,companyAccess])
  const management=useManagedCompanies(managedAllowed,locateCompany||query,status,sort,organizations,authorizationFrame)
  const managed=(id:string)=>!management.denied&&(canManage||Boolean(companyAccess?.is_company_permission_owner&&companyAccess.organization_id===id||companyAccess?.organization_permissions?.some(item=>item.organization_id===id&&item.is_company_permission_owner)))
  const readable=(id:string)=>operationAllowed(companyFunctionAccess(companyAccess,id),'/organizations','GET',!companyAccess?.route_permissions)
  const companyRows=management.denied?[]:management.page?management.page.items.filter(row=>managed(row.organization_id)).map(row=>({id:row.organization_id,name:row.name,status:row.status,version:row.version,creditSubjectRef:row.credit_subject_ref,source:(row.source_type??'ADMIN_MANAGED') as AdminSnapshot['organizations'][number]['source']})):organizations.filter(item=>managedAllowed?managed(item.id):readable(item.id))
  const summary=(id:string)=>managed(id)?management.page?.items.find(row=>row.organization_id===id)?.management_summary:undefined

  const locatedRows=locateCompany?companyRows.filter(item=>item.id===locateCompany):companyRows
  const shown=management.page?locatedRows:locatedRows.filter(item=>(!status||item.status===status)&&`${item.name} ${item.id}`.includes(query.trim())).sort((a,b)=>sort==='name'?a.name.localeCompare(b.name,'zh-CN'):b.name.localeCompare(a.name,'zh-CN'))
  const createdRow=management.loading||management.error?undefined:management.page?.items.find(row=>row.organization_id===createdCompany?.organization_id)
  const createdStatus=createdRow?.status
  const enableCreatedCompany=()=>{
    if(!canManage||createdStatus!=='INACTIVE')return
    const more=createdCompanyActions.current?.querySelector<HTMLDetailsElement>('details')
    const panel=more?.querySelector<HTMLDetailsElement>('.mutation-panel')
    if(!more||!panel)return
    more.open=true;panel.open=true
    const submit=panel.querySelector<HTMLButtonElement>('button[type="submit"]')
    submit?.scrollIntoView?.({block:'nearest'});submit?.focus()
  }
  const refreshCompanies=()=>{management.reload();onRefresh?.()}
  const creationState=useCallback((pending:boolean,locked?:boolean)=>{setCreationPending(pending);setCreationLocked(Boolean(locked))},[])
  const people=(id:string)=>{ if(onPeople){onPeople(id);return}; const url=new URL(window.location.href);url.searchParams.set('workspace','permissions');url.searchParams.set('company_id',id);url.searchParams.delete('people_member_id');url.searchParams.delete('unit_id');window.location.assign(url.pathname+url.search) }
  const bases=(id:string)=>{if(onStations){onStations(id);return};const url=new URL(window.location.href);url.searchParams.set('workspace','stations');url.searchParams.set('company_id',id);url.searchParams.delete('people_member_id');url.searchParams.delete('unit_id');window.location.assign(url.pathname+url.search)}
  return <section className="page-section company-management"><header className="page-title"><h1>公司管理</h1>{canManage&&<button className="primary" disabled={creationLocked||management.denied} onClick={()=>{if(creating&&creationPending){if(!window.confirm('放弃尚未保存的公司资料？'))return;setCreationKey(value=>value+1)}setCreating(value=>!value)}}>{creating?'收起新建':'新建公司'}</button>}</header>
    <div hidden={!creating}><CompanyCreateForm key={creationKey} enabled={canManage&&!management.denied} actorId={actorId} onPendingChange={creationState} onCreated={row=>{setCreatedCompany(row);setCreating(false);setLocateCompany(row.organization_id);setQuery(row.name);setStatus('');refreshCompanies()}}/></div>
    {createdCompany&&managed(createdCompany.organization_id)&&<div className="workspace-block" role="status"><strong>{createdCompany.name}已创建</strong>{!createdStatus&&<p>新公司状态暂未读取。</p>}{!createdStatus&&!management.loading&&<button onClick={management.reload}>重新读取新公司状态</button>}{createdStatus==='INACTIVE'&&canManage&&<button className="primary" onClick={enableCreatedCompany}>启用公司</button>}{createdStatus==='ACTIVE'&&<div className="farm-actions">{createdRow?.management_summary.station_count===0?<><button className="primary" onClick={()=>bases(createdCompany.organization_id)}>创建基地</button><button className="secondary" onClick={()=>people(createdCompany.organization_id)}>人员与权限</button></>:<><button className="primary" onClick={()=>people(createdCompany.organization_id)}>人员与权限</button><button className="secondary" onClick={()=>bases(createdCompany.organization_id)}>管理基地</button></>}</div>}</div>}
    <div className="asset-toolbar"><label>查找公司<input value={query} placeholder="公司名称或编号" onChange={e=>{setCreatedCompany(null);setLocateCompany('');setQuery(e.target.value)}}/></label><label>状态<select value={status} onChange={e=>{setCreatedCompany(null);setLocateCompany('');setStatus(e.target.value)}}><option value="">全部状态</option><option value="ACTIVE">已启用</option><option value="INACTIVE">已停用</option></select></label><label>排序<select value={sort} onChange={e=>setSort(e.target.value)}><option value="name">名称升序</option><option value="-name">名称降序</option></select></label><span>{management.page?'当前页':'已加载档案'} {shown.length} 家</span></div>
    {management.loading&&<p role="status">正在读取公司概况…</p>}{management.error&&<p role="alert">{management.error}<button onClick={management.reload}>重新读取概况</button></p>}<div className="table-frame"><table><thead><tr><th>公司名称</th><th>负责人</th><th>成员／基地</th><th>加入申请</th><th>状态</th><th>操作</th></tr></thead><tbody>{shown.map(item=><tr key={item.id}><td><button className="row-link" onClick={()=>onDetail({title:item.name,subtitle:'公司资料',facts:[['状态',item.status],['负责人',summary(item.id)?.permission_owners.map(person=>person.display_name).join('、')||(item.status==='INACTIVE'?'—':management.page?'未指定负责人':'概况未读取')],['成员',summary(item.id)?String(summary(item.id)!.active_member_count)+' 人':'未读取'],['基地',summary(item.id)?String(summary(item.id)!.station_count)+' 个':'未读取'],['加入申请',summary(item.id)?summary(item.id)!.public_join_enabled?'接受申请':'未开放':'未读取']],technicalFacts:[['公司编号',item.id],['确权引用',item.creditSubjectRef??'未提供'],['来源',sourceLabel(item.source)]],actions:managed(item.id)?<><button className="primary" onClick={()=>{onDetail(null);people(item.id)}}>人员与权限</button><button className="secondary" onClick={()=>{onDetail(null);bases(item.id)}}>管理基地</button></>:undefined})}>{item.name}</button></td><td>{summary(item.id)?.permission_owners.map(person=>person.display_name).join('、')||(item.status==='INACTIVE'?'—':management.page?'未指定负责人':'—')}</td><td>{summary(item.id)?`${summary(item.id)!.active_member_count} 人 / ${summary(item.id)!.station_count} 个基地`:'—'}</td><td>{summary(item.id)?summary(item.id)!.public_join_enabled?'接受申请':'未开放':'—'}</td><td><Status>{item.status}</Status></td><td><div className="farm-actions" ref={item.id===createdCompany?.organization_id?createdCompanyActions:undefined}><button className="secondary" disabled={!managed(item.id)} onClick={()=>people(item.id)}>人员与权限</button><details><summary>更多</summary><MutationPanel title={item.status==='INACTIVE'?'启用公司':'停用公司'} path={'/organizations/'+encodeURIComponent(item.id)+'/transition'} version={item.version} fields={[]} fixedPayload={{target_status:item.status==='INACTIVE'?'ACTIVE':'INACTIVE'}} enabled={canManage} stateAllowed={['ACTIVE','INACTIVE'].includes(item.status)} submitLabel={item.status==='INACTIVE'?'启用':'确认停用'} highRisk={item.status==='ACTIVE'} confirmationText={'我确认停用“'+item.name+'”，公司成员将无法访问，历史资料保留。'} impact={'变更“'+item.name+'”的启用状态'} onSuccess={refreshCompanies}/></details></div></td></tr>)}</tbody></table></div>{!shown.length&&!management.loading&&<p>没有匹配的公司。</p>}
    {management.page&&(management.hasPrevious||management.page.has_more)&&<div className="asset-pagination"><button disabled={!management.hasPrevious||management.loading} onClick={management.previous}>上一页</button><span>本页 {management.page.items.length} 家</span><button disabled={!management.page.has_more||management.loading} onClick={management.next}>下一页</button></div>}
  </section>
}

export function LegacyApprovals({ approvals, roles, onRefresh, onDetail }: { approvals: AdminSnapshot['approvals']; roles: string[]; onRefresh: () => void; onDetail: (detail: Detail) => void }) {
  const canCreate = canRole(roles, ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR', 'INSPECTOR'])
  const canReview = canRole(roles, ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'REVIEWER'])
  return <><ListPage title="待审批" source={sourceSummary(approvals)} intro="申请人和审核人必须为不同人员，系统保留完整审批证据。" headers={['申请', '对象', '申请人', '状态', '来源']} rows={approvals.map((item) => [<span className="identified-row" ><button className="row-link" onClick={() => onDetail({ title: uiText(item.type), subtitle: item.id, facts: [['对象', item.target], ['申请人', item.applicant], ['状态', item.status], ['审批规则', item.policy]] })}>{uiText(item.type)}<small>{abbreviateIdentifier(String(item.id??'—'))}</small></button><Identifier className="identifier-tools-only" value={String(item.id??'—')}/></span>, item.target, item.applicant, <Status>{item.status}</Status>, <SourceTag source={item.source} />])} /><section className="mutation-stack">{approvals.map((item) => <div className="mutation-pair" key={item.id}><MutationPanel title={'提交申请 ' + item.id} path={'/change-requests/' + item.id + '/submit'} fields={[]} highRisk impact="提交申请并冻结内容" enabled={canCreate} stateAllowed={item.rawStatus === 'DRAFT'} onSuccess={onRefresh} /><MutationPanel title={'审核申请 ' + item.id} path={'/change-requests/' + item.id + '/reviews'} fields={[{ name: 'decision', label: '审核决定', kind: 'select', required: true, options: ['APPROVE', 'REJECT'] }]} highRisk impact="审核该申请" enabled={canReview} stateAllowed={item.rawStatus === 'PENDING_REVIEW'} onSuccess={onRefresh} /><MutationPanel title={'应用申请 ' + item.id} path={'/change-requests/' + item.id + '/apply'} fields={[]} highRisk impact="应用已批准申请" enabled={canReview} stateAllowed={item.rawStatus === 'APPROVED'} onSuccess={onRefresh} /></div>)}</section></>
}

function AdvicePage({ advice, roles, onRefresh, onDetail }: { advice: Advice[]; roles?: string[]; onRefresh?: () => void; onDetail: (detail: Detail) => void }) {
  const currentRoles = roles ?? useContext(AdminRoleContext)
  const canReview = canRole(currentRoles, ['PLATFORM_SUPER_ADMIN', 'REVIEWER'])
  return <><ListPage title="建议审核" source={sourceSummary(advice)} intro="AI建议必须绑定证据并经人工审核，未经批准不会进入执行流程。" headers={['建议', '基地', '审核状态', '有效期', '来源']} rows={advice.map((item) => [<span className="identified-row" ><button className="row-link" onClick={() => onDetail({ title: item.title, subtitle: item.id, facts: [['基地', item.stationCode], ['审核状态', item.reviewStatus], ['有效期', item.validUntil], ['来源', sourceLabel(item.source)]] })}>{item.title}<small>{abbreviateIdentifier(String(item.id??'—'))}</small></button><Identifier className="identifier-tools-only" value={String(item.id??'—')}/></span>, item.stationCode, <Status>{item.reviewStatus}</Status>, item.validUntil, <SourceTag source={item.source} />])} /><section className="mutation-stack">{advice.map((item) => <MutationPanel key={item.id} title={'审核建议 ' + item.id} path={'/decision-advice/' + item.id + '/review'} version={item.version} fields={[{ name: 'decision', label: '审核决定', kind: 'select', required: true, options: ['APPROVED', 'REJECTED'] }, { name: 'comment', label: '审核意见' }]} highRisk impact="决定该建议是否生效" enabled={canReview} stateAllowed={item.rawStatus === 'PENDING_REVIEW'} onSuccess={onRefresh} />)}</section></>
}

function FeedingPage({ plans, roles, onRefresh, canPrepare, onRequestPrepare, onDetail }: { plans: FeedingPlan[]; roles: string[]; onRefresh: () => void; canPrepare: boolean; onRequestPrepare: (plan: FeedingPlan) => void; onDetail: (detail: Detail) => void }) {
  const canCreate = canRole(roles, ['PLATFORM_SUPER_ADMIN', 'AI_ANALYST'])
  return <section className="page-section"><header className="page-title"><div><p>只准备，不下发</p><h1>投喂计划</h1><span>当前协议只生成待审核草案，不直接控制设备。</span></div><SourceTag source={sourceSummary(plans)} /></header><section className="mutation-stack"><MutationPanel title="新建投喂计划" path="/feeding-plans" fields={[{ name: 'station_id', label: '基地编号', required: true }, { name: 'batch_id', label: '批次编号', required: true }, { name: 'gateway_code', label: '网关编码', required: true }, { name: 'species', label: '品种', required: true }, { name: 'growth_stage', label: '生长阶段', required: true }, { name: 'policy_version', label: '策略版本', required: true }, { name: 'remaining_windows', label: '剩余投喂次数', kind: 'number', required: true }, { name: 'machine_and_batch_limit_kg', label: '设备及批次限额（公斤）', kind: 'number', required: true }, { name: 'evidence_ids', label: '证据编号（多个用逗号分隔）', required: true }, { name: 'valid_until', label: '有效期', required: true }]} buildPayload={(values) => ({ ...values, remaining_windows: Number(values.remaining_windows), machine_and_batch_limit_kg: Number(values.machine_and_batch_limit_kg), evidence_ids: values.evidence_ids.split(',').map((item) => item.trim()).filter(Boolean) })} highRisk impact="根据冻结证据创建投喂草案" enabled={canCreate} onSuccess={onRefresh} /></section><div className="feeding-grid">{plans.map((plan) => <article className="feeding-row" key={plan.id}><div><Status>{plan.status}</Status><h2><Identifier value={String(plan.id??'—')}/></h2><p>{plan.stationCode} · 批次 {plan.batch}</p></div><div><span>{plan.dailyLimit}</span><span>{plan.evidence}</span><SourceTag source={plan.source} /></div><div className="plan-actions"><button className="secondary" onClick={() => onDetail({ title: '投喂计划', subtitle: plan.id, facts: [['基地', plan.stationCode], ['批次', plan.batch], ['状态', plan.status], ['证据', plan.evidence]] })}>查看证据</button><button className="primary" disabled={!canPrepare || plan.status !== '已批准'} onClick={() => onRequestPrepare(plan)}>准备命令草案</button></div></article>)}</div>{!canPrepare && <p className="boundary-note"><strong>当前角色只读</strong>：仅设备控制员可以准备命令草案；审核和审计人员不能执行该操作。</p>}<p className="boundary-note"><strong>未注册下发路由</strong>：所有结果保持待下发状态，不连接设备、不发送指令。</p></section>
}

function AuditPage({ audit }: { audit: AdminSnapshot['audit'] }) {
  return <ListPage title="系统审计" source={sourceSummary(audit)} headers={['时间', '操作', '操作人', '对象', '结果', '来源']} rows={audit.map((item) => [item.at, uiText(item.action), item.actor, item.target, <Status>{item.result}</Status>, <SourceTag source={item.source} />])} />
}

export function LegacyIdentityPage({ users, roles, onRefresh }: { users: AdminSnapshot['identityUsers']; roles: string[]; onRefresh: () => void; onDetail: (detail: Detail) => void; onMfaCompleted: () => void }) {
  const canManage = canRole(roles, ['PLATFORM_SUPER_ADMIN'])
  const parseIds = (value: string) => value.split(',').map((item) => item.trim()).filter(Boolean)
  return <section className="page-section"><header className="page-title"><div><h1>用户、角色与会话</h1></div><SourceTag source="UNAVAILABLE" /></header><div className="table-frame"><table><thead><tr><th>姓名</th><th>登录名</th><th>角色</th><th>账户状态</th></tr></thead><tbody>{users.map((item) => <tr key={item.id}><td>{item.name}</td><td>{item.login}</td><td>{(item.roles ?? []).map(uiText).join(' / ') || '尚未分配'}</td><td><Status>{item.status ?? '状态待补充'}</Status></td></tr>)}</tbody></table></div><section className="mutation-stack"><MutationPanel title="创建管理用户" path="/users" fields={[{ name: 'login_name', label: '登录名', required: true }, { name: 'display_name', label: '姓名', required: true }, { name: 'password', label: '初始密码（至少12位）', kind: 'password', required: true }, { name: 'organization_ids', label: '机构编号（多个用逗号分隔）' }, { name: 'station_ids', label: '基地编号（多个用逗号分隔）' }]} buildPayload={(values) => ({ login_name: values.login_name, display_name: values.display_name, password: values.password, organization_ids: parseIds(values.organization_ids ?? ''), station_ids: parseIds(values.station_ids ?? '') })} highRisk impact="创建待授权管理用户" enabled={canManage} onSuccess={onRefresh} /></section></section>
}

export function BatchPage({ batches, roles, onRefresh, onDetail }: { batches: AdminSnapshot['batches']; roles?: string[]; onRefresh?: () => void; onDetail: (detail: Detail) => void }) {
  const currentRoles = roles ?? useContext(AdminRoleContext)
  const canManage = canRole(currentRoles, ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR'])
  return <><ListPage title="生产批次" source={sourceSummary(batches)} headers={['批次', '品种或用途', '状态', '开始时间', '来源']} rows={batches.map((item) => [<span className="identified-row" ><button className="row-link" onClick={() => onDetail({ title: item.name, subtitle: item.id, facts: [['基地', item.stationCode], ['品种或用途', item.species], ['状态', item.status]] })}>{item.name}<small>{abbreviateIdentifier(String(item.id??'—'))}</small></button><Identifier className="identifier-tools-only" value={String(item.id??'—')}/></span>, item.species, <Status>{item.status}</Status>, item.startedAt, <SourceTag source={item.source} />])} /><section className="mutation-stack"><MutationPanel title="新建生产批次" path="/batches" fields={[{ name: 'station_id', label: '基地编号', required: true }, { name: 'batch_code', label: '批次编号', required: true }, { name: 'commodity', label: '品种或用途', required: true }, { name: 'planned_started_at', label: '计划开始时间' }]} impact="新增计划中的生产批次" enabled={canManage} onSuccess={onRefresh} /></section></>
}

const inspectionCreateFields: MutationField[] = [
  { name: 'batch_id', label: '生产批次编号', required: true },
  { name: 'inspection_item', label: '检测项目', kind: 'select', required: true, options: ['水质检测', '病毒病菌检测', '动物DNA检测', '植物DNA检测', '无抗检测', '药物残留检测', '饲料检测', '其他检测'] },
  { name: 'result', label: '检测结论', kind: 'select', required: true, options: ['PASS', 'FAIL', 'INCONCLUSIVE'] },
  { name: 'conclusion', label: '结论说明', required: true },
  { name: 'testing_organization', label: '检测机构' },
  { name: 'report_number', label: '报告编号' },
  { name: 'sampled_at', label: '采样时间', placeholder: '例如：2026-09-04 10:30' },
  { name: 'source_type', label: '结果来源', kind: 'select', required: true, options: ['LAB', 'MANUAL', 'TEST_GENERATOR'] },
]
const buildInspectionPayload = (values: Record<string, string>) => ({ batch_id: values.batch_id.trim(), source_type: values.source_type, result_payload: { item: values.inspection_item, result: values.result, conclusion: values.conclusion.trim(), testing_organization: values.testing_organization?.trim() || undefined, report_number: values.report_number?.trim() || undefined, sampled_at: values.sampled_at?.trim() || undefined } })

function InspectionPage({ records, roles, onRefresh, onDetail }: { records: AdminSnapshot['inspections']; roles?: string[]; onRefresh?: () => void; onDetail: (detail: Detail) => void }) {
  const currentRoles = roles ?? useContext(AdminRoleContext)
  const canInspect = canRole(currentRoles, ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'INSPECTOR'])
  return <section className="page-section"><header className="page-title"><div><h1>检测档案与报告</h1></div><SourceTag source={sourceSummary(records)} /></header><div className="table-frame"><table><thead><tr><th>检测项目</th><th>批次</th><th>档案状态</th><th>报告文件</th><th>安全检查</th><th>来源</th></tr></thead><tbody>{records.map((item) => <tr key={item.id}><td data-label="检测项目"><span className="identified-row" ><button className="row-link" onClick={() => onDetail({ title: item.item, subtitle: item.id, facts: [['基地', item.stationCode], ['批次', item.batchId], ['档案状态', item.status], ['报告文件', item.attachment], ['安全检查', item.quarantine]] })}>{item.item}<small>{abbreviateIdentifier(String(item.id??'—'))}</small></button><Identifier className="identifier-tools-only" value={String(item.id??'—')}/></span></td><td data-label="批次"><Identifier value={String(item.batchId??'—')}/></td><td data-label="档案状态"><Status>{item.status}</Status></td><td data-label="报告文件">{item.attachment}</td><td data-label="安全检查"><Status>{item.quarantine}</Status></td><td data-label="来源"><SourceTag source={item.source} /></td></tr>)}</tbody></table></div><section className="mutation-stack"><MutationPanel title="新建检测档案" path="/inspections" fields={inspectionCreateFields} buildPayload={buildInspectionPayload} impact="新增待复核检测档案" enabled={canInspect} onSuccess={onRefresh} /><div className="boundary-note"><strong>检测报告文件上传暂未启用</strong><p>正确流程应直接上传 PDF、JPG 或 PNG 报告。当前服务器还没有配置文件存储与病毒隔离扫描，所以系统暂不接收文件内容，也不会再要求你手工填写JSON、文件名或哈希。完成文件安全链路后将在这里开放上传。</p></div></section></section>
}

export function TelemetryPage({ telemetry, onDetail }: { telemetry: AdminSnapshot['telemetry']; onDetail: (detail: Detail) => void }) {
  return <ListPage title="实时与历史遥测" source={sourceSummary(telemetry)} intro="遥测原值只读。发现错误时请提交更正申请；批准更正不会覆盖原值。" headers={['指标', '传感器', '数值', '时间', '类型', '来源']} rows={telemetry.map((item) => [<span className="identified-row" ><button className="row-link" onClick={() => onDetail({ title: item.metric, subtitle: item.id, facts: [['基地', item.stationCode], ['传感器', item.sensorCode], ['原始数值', item.value], ['观测时间', item.observedAt], ['记录类型', item.kind], ['来源', sourceLabel(item.source)]], note: '当前记录为只读原始事实。任何校正都必须指向此 ID，保留原值并经过不同人员审批。' })}>{item.metric}<small>{abbreviateIdentifier(String(item.id??'—'))}</small></button><Identifier className="identifier-tools-only" value={String(item.id??'—')}/></span>, item.sensorCode, item.value, item.observedAt, item.kind, <SourceTag source={item.source} />])} />
}

function IngressPage({ messages, onDetail, stationId }: { messages: AdminSnapshot['ingressMessages']; onDetail: (detail: Detail) => void; stationId?: string }) {
  const [cursor, setCursor] = useState<string | null>(null)
  const [previous, setPrevious] = useState<Array<string | null>>([])
  const [result, setResult] = useState<{ cursor: string | null; rows: IngressMessage[]; next: string | null } | null>(null)
  const [loading, setLoading] = useState(false), [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    if (adminApi.mode !== 'api' || !stationId) return
    const controller = new AbortController()
    let active = true, inFlight = false
    const load = async () => {
      if (inFlight || document.visibilityState === 'hidden') return
      inFlight = true
      setLoading(true)
      try {
        const query = new URLSearchParams({ station_id: stationId, limit: '20' })
        if (cursor) query.set('cursor', cursor)
        const page = await adminApi.readPage<Record<string, unknown>[]>(`/ingest/messages?${query}`,controller.signal)
        if (!Array.isArray(page.data) || page.data.some(row => row.station_id !== stationId)) throw new Error('接入消息的基地归属无法确认，请重新读取。')
        if (active) {
          setResult({ cursor, rows: page.data.map(mapIngressMessage), next: page.nextCursor })
          setError('')
        }
      } catch (reason) {
        if (active) {
          if (reason && typeof reason === 'object' && 'status' in reason && [401, 403, 404].includes(Number(reason.status))) setResult(null)
          setError(uiError(reason, '接入消息暂时无法读取，请重试。'))
        }
      } finally {
        inFlight = false
        if (active) setLoading(false)
      }
    }
    void load()
    const timer = window.setInterval(() => { void load() }, snapshotRefreshMs)
    return () => { active = false; controller.abort(); window.clearInterval(timer) }
  }, [stationId, cursor, attempt])
  const current = result?.cursor === cursor ? result : null
  const rows = adminApi.mode === 'api' ? current?.rows ?? [] : messages

  return <>{adminApi.mode === 'api' && <div className="asset-toolbar">
    <button className="secondary" disabled={loading || !stationId} onClick={() => setAttempt(value => value + 1)}>刷新消息</button>
    <span role="status">{loading || stationId && !current && !error ? '正在读取本基地消息…' : current ? `本页 ${rows.length} 条` : error ? '读取失败' : '请选择基地'}</span>
    <button className="secondary" disabled={loading || !previous.length} onClick={() => { setCursor(previous[previous.length - 1]); setPrevious(items => items.slice(0, -1)) }}>上一页</button>
    <span>第 {previous.length + 1} 页</span>
    <button className="secondary" disabled={loading || !current?.next} onClick={() => { setPrevious(items => [...items, cursor]); setCursor(current!.next) }}>下一页</button>
  </div>}{error && <p role="alert">{error}<button className="text-button" disabled={loading} onClick={() => setAttempt(value => value + 1)}>重试读取</button></p>}
  <ListPage title="接入消息与拒绝" loading={adminApi.mode === 'api' && !current && (loading || !error)} source={sourceSummary(rows)} intro="只读显示已接收与被拒绝的接入事实及稳定原因码；不包含原始凭证或报文密钥。" headers={['消息', '网关', '接收时间', '结果', '原因码', '来源']} rows={rows.map((item) => [<span className="identified-row" ><button className="row-link" onClick={() => onDetail({ title: '接入消息', subtitle: item.id, facts: [['基地', item.stationCode], ['网关', item.gateway], ['接收时间', item.receivedAt], ['结果', item.outcome], ['原因码', item.reasonCode], ['来源', sourceLabel(item.source)]], note: '拒绝记录是安全证据；此页面不提供重新投递或绕过隔离的操作。' })}>{abbreviateIdentifier(String(item.id??'—'))}</button><Identifier className="identifier-tools-only" value={String(item.id??'—')}/></span>, item.gateway, item.receivedAt, <Status>{item.outcome}</Status>, <code>{item.reasonCode}</code>, <SourceTag source={item.source} />])} /></>
}

export function LegacySecurityPage({ alerts, roles, onRefresh, onDetail }: { alerts: AdminSnapshot['securityAlerts']; roles?: string[]; onRefresh?: () => void; onDetail: (detail: Detail) => void }) {
  const contextRoles = useContext(AdminRoleContext)
  const canAck = canRole(roles ?? contextRoles, ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR', 'CONTROL_OPERATOR'])
  const canResolve = canRole(roles ?? contextRoles, ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'REVIEWER'])
  return <><ListPage title="安全告警" source={sourceSummary(alerts)} intro="告警处理必须核验影响范围与证据；前端只展示状态，不伪造确认、封禁或远程设备操作。" headers={['告警', '级别', '状态', '发现时间', '来源']} rows={alerts.map((item) => [<span className="identified-row" ><button className="row-link" onClick={() => onDetail({ title: item.title, subtitle: item.id, facts: [['基地范围', item.stationCode ?? '系统范围'], ['级别', item.severity], ['状态', item.status], ['版本', String(item.version ?? '待提供')], ['发现时间', item.detectedAt], ['来源', sourceLabel(item.source)]], note: '高风险处理需申请、影响分析、证据和确认；本系统不执行封禁、急停或设备指令。' })}>{item.title}<small>{abbreviateIdentifier(String(item.id??'—'))}</small></button><Identifier className="identifier-tools-only" value={String(item.id??'—')}/></span>, <Status>{item.severity}</Status>, <Status>{item.status}</Status>, item.detectedAt, <SourceTag source={item.source} />])} /><section className="mutation-stack">{alerts.map((item) => <div key={`alert-${item.id}`} className="mutation-pair"><MutationPanel title={`确认 ${item.id}`} path={`/alerts/${item.id}/ack`} version={item.version} fields={[{ name: 'conclusion', label: '确认结论' }, { name: 'evidence_ref', label: '证据引用' }]} highRisk impact={`记录 ${item.id} 已被人工确认`} enabled={canAck} onSuccess={onRefresh} /><MutationPanel title={`处置 ${item.id}`} path={`/alerts/${item.id}/resolve`} version={item.version} fields={[{ name: 'conclusion', label: '处置结论', required: true }, { name: 'evidence_ref', label: '证据引用', required: true }]} highRisk impact={`将 ${item.id} 标记为已解决`} enabled={canResolve} onSuccess={onRefresh} /><MutationPanel title={`抑制 ${item.id}`} path={`/alerts/${item.id}/suppress`} version={item.version} fields={[{ name: 'conclusion', label: '抑制结论', required: true }, { name: 'evidence_ref', label: '证据引用', required: true }]} highRisk impact={`抑制 ${item.id} 的后续告警`} enabled={canResolve} onSuccess={onRefresh} /></div>)}</section></>
}

function CorrectionPage({ corrections, roles, onRefresh, onDetail }: { corrections: AdminSnapshot['telemetryCorrections']; roles?: string[]; onRefresh?: () => void; onDetail: (detail: Detail) => void }) {
  const contextRoles = useContext(AdminRoleContext)
  const canReview = canRole(roles ?? contextRoles, ['PLATFORM_SUPER_ADMIN', 'REVIEWER'])
  return <><ListPage title="遥测更正申请" source={sourceSummary(corrections)} intro="更正是追加式申请：原始遥测永远保留，发起人与审批人必须不同。" headers={['申请', '原始记录', '原值', '建议值', '状态', '来源']} rows={corrections.map((item) => [<span className="identified-row" ><button aria-label={item.id} className="row-link" onClick={() => onDetail({ title: '遥测更正申请', subtitle: item.id, facts: [['基地', item.stationCode], ['原始记录', item.telemetryId], ['不可覆盖的原值', item.originalValue], ['建议校正值', item.proposedValue], ['依据', item.reason], ['申请人', item.applicant], ['状态', item.status], ['版本', String(item.version ?? '待提供')], ['来源', sourceLabel(item.source)]], note: '确认流程：冻结原始事实与证据 → 不同人员复核 → 管理服务 追加更正链。前端不会将建议值写回原值。' })}>{abbreviateIdentifier(String(item.id??'—'))}<small>版本 {item.version ?? '待提供'}</small></button><Identifier className="identifier-tools-only" value={String(item.id??'—')}/></span>, item.telemetryId, item.originalValue, item.proposedValue, <Status>{item.status}</Status>, <SourceTag source={item.source} />])} /><section className="mutation-stack"><MutationPanel title="新建遥测更正申请" path="/telemetry-corrections" fields={[{ name: 'observation_event_id', label: '原始观测 ID', required: true }, { name: 'correction_type', label: '更正类型', kind: 'select', required: true, options: ['INVALIDATE', 'RECLASSIFY_QUALITY', 'REPLACE_DISPLAY_VALUE'] }, { name: 'replacement_quality', label: '替代质量', kind: 'select', options: ['GOOD', 'SUSPECT', 'BAD', 'MISSING'] }, { name: 'corrected_value', label: '展示替代值' }, { name: 'reason', label: '原因', required: true }, { name: 'evidence_hash', label: '证据哈希（64位十六进制）', required: true }, { name: 'supersedes_correction_id', label: '替代的更正 ID' }, { name: 'base_version', label: '原始版本', kind: 'number', required: true }]} highRisk impact="追加更正层，不覆盖 TDengine 原始值" enabled={canReview} onSuccess={onRefresh} />{corrections.map((item) => <div key={`correction-${item.id}`} className="mutation-pair"><MutationPanel title={`审核 ${item.id}`} path={`/telemetry-corrections/${item.id}/review`} method="POST" version={item.version} fields={[{ name: 'decision', label: '审核决定', kind: 'select', required: true, options: ['APPROVED', 'REJECTED'] }, { name: 'payload_hash', label: '内容校验码（64位）', required: true }, { name: 'object_hash', label: '对象校验码（64位）', required: true }, { name: 'scope_hash', label: '范围校验码（64位）', required: true }, { name: 'leaf_hash', label: '记录校验码（64位）', required: true }]} highRisk impact={`审核 ${item.id} 的更正层是否生效`} enabled={canReview} onSuccess={onRefresh} /><MutationPanel title={`撤销 ${item.id}`} path={`/telemetry-corrections/${item.id}/revoke`} version={item.version} fields={[{ name: 'reason', label: '撤销原因', required: true }, { name: 'evidence_hash', label: '证据哈希（64位十六进制）', required: true }]} highRisk impact={`撤销 ${item.id} 当前有效更正叶子`} enabled={canReview} onSuccess={onRefresh} /></div>)}</section></>
}

function ProtocolPage({ metrics, changes, roles, onRefresh, onDetail }: { metrics: AdminSnapshot['protocolMetrics']; changes: AdminSnapshot['protocolChanges']; roles?: string[]; onRefresh?: () => void; onDetail: (detail: Detail) => void }) {
  const contextRoles = useContext(AdminRoleContext)
  roles = roles ?? contextRoles
  const canChange = canRole(roles ?? contextRoles, ['PLATFORM_SUPER_ADMIN', 'REVIEWER'])
  return <section className="page-section"><header className="page-title"><div><h1>协议指标与变更</h1><span>指标编码和协议变更均需版本、影响范围与审批证据；前端不修改运行中协议。</span></div><SourceTag source={sourceSummary(metrics)} /></header><ListPage title="已登记指标" source={sourceSummary(metrics)} intro="编码只读，变更不会改写历史遥测的解释上下文。" headers={['指标编码', '名称', '单位', '协议版本', '状态', '来源']} rows={metrics.map((item) => [<span className="identified-row" ><button className="row-link" onClick={() => onDetail({ title: item.name, subtitle: item.code, facts: [['单位', item.unit], ['当前版本', item.version], ['状态', item.status], ['来源', sourceLabel(item.source)]], note: '协议指标由受控版本发布。历史数据继续关联采集时的协议版本。' })}>{abbreviateIdentifier(String(item.code??'—'))}</button><Identifier className="identifier-tools-only" value={String(item.code??'—')}/></span>, item.name, item.unit, item.version, <Status>{item.status}</Status>, <SourceTag source={item.source} />])} /><section className="mutation-stack"><MutationPanel title="提交协议指标变更申请" path="/metric-change-requests" fields={[{ name: 'action', label: '变更动作', kind: 'select', required: true, options: ['ADD', 'CHANGE', 'DEPRECATE'] }, { name: 'code', label: '指标编码', kind: 'number', required: true }, { name: 'direction_domain', label: '数据方向', kind: 'select', required: true, options: ['DISPLAY', 'CONTROL', 'STATION_REPORT', 'TERMINAL_REPORT'] }, { name: 'name', label: '名称', required: true }, { name: 'unit', label: '单位' }, { name: 'value_type', label: '值类型', required: true }, { name: 'recommended_interval_seconds', label: '推荐采样秒', kind: 'number' }, { name: 'display_interval_seconds', label: '展示刷新秒', kind: 'number' }, { name: 'valid_min', label: '最小值', kind: 'number' }, { name: 'valid_max', label: '最大值', kind: 'number' }, { name: 'allowed_station_types', label: '适用基地类型列表', kind: 'json', placeholder: '["AQUACULTURE"]' }, { name: 'registry_status', label: '注册状态', required: true }, { name: 'protocol_version', label: '协议版本', required: true }, { name: 'metadata', label: '附加信息', kind: 'json', placeholder: '{}' }, { name: 'source_document_ref', label: '资料引用', required: true }, { name: 'compatibility_plan', label: '兼容计划' }, { name: 'base_version', label: '基线版本', kind: 'number', required: true }]} highRisk impact="通过双人复核变更受控协议指标目录" enabled={canChange} onSuccess={onRefresh} /></section><div className="section-gap" /><ListPage title="协议变更申请" source={sourceSummary(changes)} intro="仅展示申请和证据，批准流程必须由不同人员在服务端完成。" headers={['申请', '版本变化', '状态', '来源']} rows={changes.map((item) => [<span className="identified-row" ><button className="row-link" onClick={() => onDetail({ title: item.title, subtitle: item.id, facts: [['范围', item.stationCode ?? '全局'], ['原版本', item.fromVersion], ['目标版本', item.toVersion], ['状态', item.status], ['对象版本', String(item.version ?? '待提供')], ['来源', sourceLabel(item.source)]], note: '确认流程：提交影响评估 → 冻结协议草案和兼容性证据 → 双人审批 → 受控发布。不会从前端直接生效。' })}>{item.title}<small>{abbreviateIdentifier(String(item.id??'—'))}</small></button><Identifier className="identifier-tools-only" value={String(item.id??'—')}/></span>, `${item.fromVersion} → ${item.toVersion}`, <Status>{item.status}</Status>, <SourceTag source={item.source} />])} /><section className="mutation-stack">{changes.map((item) => <div key={`protocol-${item.id}`} className="mutation-pair"><MutationPanel title={`审核 ${item.id}`} path={`/metric-change-requests/${item.id}/review`} version={item.version} fields={[{ name: 'decision', label: '审核决定', kind: 'select', required: true, options: ['APPROVED', 'REJECTED'] }, { name: 'payload_hash', label: '内容校验码（64位）', required: true }, { name: 'object_hash', label: '对象校验码（64位）', required: true }, { name: 'scope_hash', label: '范围校验码（64位）', required: true }, { name: 'base_version', label: '基线版本', kind: 'number', required: true }]} highRisk impact={`审核 ${item.id} 的协议变更`} enabled={canChange} onSuccess={onRefresh} /><MutationPanel title={`应用 ${item.id}`} path={`/metric-change-requests/${item.id}/apply`} version={item.version} fields={[{ name: 'payload_hash', label: '内容校验码（64位）', required: true }, { name: 'object_hash', label: '对象校验码（64位）', required: true }, { name: 'scope_hash', label: '范围校验码（64位）', required: true }]} highRisk impact={`应用 ${item.id} 到协议目录；不执行数据库结构变更`} enabled={canRole(roles, ['PLATFORM_SUPER_ADMIN'])} onSuccess={onRefresh} /></div>)}</section></section>
}

function HealthPage({ health }: { health: AdminSnapshot['systemHealth'] }) {
  return <ListPage title="系统健康" source={sourceSummary(health)} intro="健康状态只作为管理观察；演示快照不构成生产可用性、备份成功或真实设备在线证明。" headers={['组件', '状态', '检查时间', '证据', '来源']} rows={health.map((item) => [item.component, <Status>{item.status}</Status>, item.checkedAt, item.evidence, <SourceTag source={item.source} />])} />
}

function RecoveryPage({ items, jobs, roles, onRefresh, onDetail }: { items: AdminSnapshot['recoveryIntegrations']; jobs: AdminJob[]; roles: string[]; onRefresh: () => void; onDetail: (detail: Detail) => void }) {
  const canExport = canRole(roles, ['PLATFORM_SUPER_ADMIN', 'AUDITOR'])
  return <><ListPage title="备份恢复与外部对接" source={sourceSummary(items)} intro="只读展示验证证据；导出只能创建候选任务，恢复、凭证轮换或外部连接仍须独立审批。" headers={['类型', '对象', '状态', '检查时间', '来源']} rows={items.map((item) => [<span className="identified-row" ><button className="row-link" onClick={() => onDetail({ title: item.type, subtitle: item.id, facts: [['对象', item.target], ['状态', item.status], ['检查时间', item.checkedAt], ['来源', sourceLabel(item.source)]], note: '高风险流程：申请 → 隔离环境/恢复点证据 → 人工确认 → 管理服务 执行并审计。此页面没有恢复、导出密钥或连通生产设备的按钮。' })}>{item.type}<small>{abbreviateIdentifier(String(item.id??'—'))}</small></button><Identifier className="identifier-tools-only" value={String(item.id??'—')}/></span>, item.target, <Status>{item.status}</Status>, item.checkedAt, <SourceTag source={item.source} />])} /><section className="mutation-stack"><MutationPanel title="创建审计/确权证据导出任务" path="/audit-exports" fields={[{ name: 'export_kind', label: '导出类型', kind: 'select', required: true, options: ['AUDIT', 'CREDIT_EVIDENCE'] }, { name: 'organization_id', label: '组织 ID', required: true }, { name: 'station_id', label: '基地 ID' }, { name: 'time_from', label: '开始时间（带时区）', required: true, placeholder: '2026-09-01T00:00:00+00:00' }, { name: 'time_to', label: '结束时间（带时区）', required: true, placeholder: '2026-09-02T00:00:00+00:00' }]} highRisk impact="创建带范围和时间窗的候选导出任务" enabled={canExport} onSuccess={onRefresh} /></section><section className="workspace-block"><div className="section-heading"><div><h2>导出任务状态</h2></div></div><div className="table-frame"><table><thead><tr><th>任务</th><th>类型</th><th>状态</th><th>创建时间</th><th>来源</th><th>操作</th></tr></thead><tbody>{jobs.map((job) => <tr key={job.id}><td data-label="任务"><code><Identifier value={String(job.id??'—')}/></code></td><td data-label="类型">{job.type}</td><td data-label="状态"><Status>{job.status}</Status></td><td data-label="创建时间">{job.createdAt}</td><td data-label="来源"><SourceTag source={job.source} /></td><td data-label="操作"><button className="secondary" onClick={() => { void adminApi.read<Record<string, unknown>>(`/system/jobs/${job.id}`).then((detail) => onDetail({ title: '任务详情', subtitle: job.id, facts: [['类型', job.type], ['状态', String(detail.status ?? job.status)], ['输入哈希', String(detail.input_hash ?? '未提供')], ['版本', String(detail.version ?? job.version ?? '待提供')], ['来源', sourceLabel(job.source)]], note: '任务详情只展示服务端返回的受控摘要；不会下载永久密钥或直接执行恢复。' })).catch((reason) => onDetail({ title: '任务详情读取失败', subtitle: job.id, facts: [['错误', uiError(reason, '暂时无法读取任务，请重试。')]], note: '请检查当前账户的任务读取权限。' })) }}>查看详情</button></td></tr>)}</tbody></table></div></section></>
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

function Shell({ data, user, page, onPage: setPage, onLogout, onPasswordChanged, refreshError, onDismissRefreshError, onRefresh }: { data: AdminSnapshot; user: AuthenticatedUser; page: Page; onPage: (page: Page) => void; onLogout: () => Promise<void>; onPasswordChanged: () => void; refreshError: string; onDismissRefreshError: () => void; onRefresh: () => void; onMfaCompleted: () => void }) {
  const inheritedAccess = useContext(PermissionContext)
  const [stationCode, setStationCode] = useState(() => data.stations.find(station => station.id === new URLSearchParams(window.location.search).get('station_id'))?.code ?? data.stations[0]?.code ?? '')
  const [pondId,setPondId]=useState('')
  const [contextCompany,setContextCompany]=useState(()=>new URLSearchParams(window.location.search).get('company_id')??'')
  const [accountPending,setAccountPending]=useState(false)
  useEffect(() => { window.dispatchEvent(new CustomEvent('huahai-personnel-pending',{detail:accountPending ? window.location.pathname+window.location.search : null})); return()=>{window.dispatchEvent(new CustomEvent('huahai-personnel-pending',{detail:null}))} },[accountPending])
  const [detail, setDetail] = useState<Detail>(null)
  const detailAuthority=JSON.stringify([user.userId,user.roles,inheritedAccess])
  useLayoutEffect(()=>setDetail(null),[detailAuthority,page,stationCode])
  useEffect(()=>{const clear=()=>setDetail(null);window.addEventListener('huahai-permissions-changed',clear);return()=>window.removeEventListener('huahai-permissions-changed',clear)},[])
  const [plans, setPlans] = useState(data.feedingPlans)
  const [confirmPlan, setConfirmPlan] = useState<FeedingPlan | null>(null)
  const [notice, setNotice] = useState('')
  const [passwordOpen, setPasswordOpen] = useState(false)
  const [activityNow, setActivityNow] = useState(Date.now)
  useEffect(() => { const timer = setInterval(() => setActivityNow(Date.now()), 30000); return () => clearInterval(timer) }, [])
  useEffect(() => setPlans(data.feedingPlans), [data.feedingPlans])
  const closeDetail = useCallback(() => setDetail(null), [])
  const closeConfirm = useCallback(() => setConfirmPlan(null), [])
  const selectedStation = useMemo(() => data.stations.find((station) => station.code === stationCode) ?? data.stations[0], [data.stations, stationCode])
  const companyBases=page==='stations'&&Boolean(contextCompany)
  const globalContext=['identity','organizations','health','audit','recovery','approvals'].includes(page)||companyBases
  const access = user.roles.includes('PLATFORM_SUPER_ADMIN')?inheritedAccess:companyBases?companyFunctionAccess(inheritedAccess,contextCompany):globalContext?inheritedAccess:companyFunctionAccess(inheritedAccess,selectedStation?.organizationId)
  const permission = (path: string, method: string, legacy: boolean) => operationAllowed(access, path, method, legacy)
  const canPrepare = permission('/feeding-plans/plan/prepare-command', 'POST', user.roles.includes('CONTROL_OPERATOR') || user.roles.includes('PLATFORM_SUPER_ADMIN'))
  const scopedData = useMemo<AdminSnapshot>(() => selectedStation ? {
    ...data,
    organizations: data.organizations,
    stations: [selectedStation],
    gateways: data.gateways.filter((item) => item.stationCode === selectedStation.code),
    sensors: data.sensors.filter((item) => item.stationCode === selectedStation.code),
    approvals: data.approvals.filter(item => item.stationCode === selectedStation.code || (!item.stationCode && ['iam.role.assign','iam.access.maintain'].includes(item.action??'') && (!item.organizationId || item.organizationId === selectedStation.organizationId))),
    advice: data.advice.filter((item) => item.stationCode === selectedStation.code),
    feedingPlans: plans.filter((item) => item.stationCode === selectedStation.code),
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
  } : { ...data, organizations: data.organizations, stations: [], gateways: [], sensors: [], approvals: [], advice: [], feedingPlans: [], audit: [], identityUsers: [], batches: [], inspections: [], telemetry: [], ingressMessages: [], securityAlerts: [], telemetryCorrections: [], protocolMetrics: [], protocolChanges: [], systemHealth: [], adminJobs: [], recoveryIntegrations: [] }, [data, plans, selectedStation])
  const prepare = async () => {
    const plan = confirmPlan
    setConfirmPlan(null)
    if (!plan) return
    if (!canPrepare) { setNotice('准备失败：当前账号没有操作权限'); return }
    try {
      const updated = await adminApi.prepareFeedingCommand(plan)
      setPlans((items) => items.map((item) => item.id === updated.id ? updated : item))
      setNotice(`${updated.id} 已准备命令草案；未下发。`)
    } catch (reason) {
      setNotice(`准备失败：${errorText(reason)}`)
    }
  }
  const unavailableName = page === 'gateways' && !data.moduleAvailability.gateways ? '网关' : page === 'sensors' && !data.moduleAvailability.sensors ? '传感器' : page === 'batches' && !data.moduleAvailability.batches ? '生产批次' : page === 'inspections' && !data.moduleAvailability.inspections ? '检测档案与附件隔离' : page === 'telemetry' && !data.moduleAvailability.telemetry ? '实时与历史遥测' : page === 'ingress' && adminApi.mode !== 'api' && !data.moduleAvailability.ingress ? '接入消息与拒绝' : page === 'security' && !data.moduleAvailability.security ? '安全告警' : page === 'corrections' && !data.moduleAvailability.corrections ? '遥测更正申请' : page === 'protocol' && !data.moduleAvailability.protocol ? '协议指标与变更' : page === 'health' && !data.moduleAvailability.health ? '系统健康' : page === 'recovery' && !data.moduleAvailability.recovery ? '备份恢复与外部对接' : page === 'approvals' && !data.moduleAvailability.approvals ? '待审批' : page === 'advice' && !data.moduleAvailability.advice ? 'AI 建议审核' : page === 'feeding' && !data.moduleAvailability.feeding ? '投喂计划' : page === 'audit' && !data.moduleAvailability.audit ? '系统审计' : null
  const unavailableModule: Partial<Record<Page, keyof AdminSnapshot['moduleAvailability']>> = { gateways: 'gateways', sensors: 'sensors', batches: 'batches', inspections: 'inspections', telemetry: 'telemetry', ingress: 'ingress', security: 'security', corrections: 'corrections', protocol: 'protocol', health: 'health', recovery: 'recovery', approvals: 'approvals', advice: 'advice', feeding: 'feeding', audit: 'audit' }
  const contentBody = !adminPageAllowed(page, access) ? <ModuleUnavailable name="当前功能" reason="无权限" /> : unavailableName ? (
    <ModuleUnavailable name={unavailableName} reason={data.moduleReasons?.[unavailableModule[page]!]} />
  ) : page === 'overview' ? (
    selectedStation ? <Overview data={scopedData} onPage={setPage} onDetail={setDetail} /> : <section className="page-section"><h1>运营总览</h1><p>当前暂无基地</p>{operationAllowed(access, '/stations', 'POST', canRole(user.roles, ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN'])) && <button className="primary" onClick={() => setPage('stations')}>创建基地</button>}</section>
  ) : page === 'permissions' ? (
    <PermissionWorkspace key={user.userId} actorId={user.userId}/>
  ) : page === 'people' ? (
    adminApi.mode === 'api' ? <PeopleWorkspace /> : <section className="page-section"><h1>人员</h1><p>请使用在线管理模式。</p></section>
  ) : page === 'devices' ? (
    adminApi.mode === 'api' ? <DeviceBoardWorkspace /> : <section className="page-section"><h1>设备中心</h1><p>请使用在线管理模式。</p></section>
  ) : page === 'ponds' ? (
    adminApi.mode === 'api' ? <PondBoardWorkspace /> : <section className="page-section"><h1>塘总览</h1><p>请使用在线管理模式。</p></section>
  ) : page === 'farm' ? (
    adminApi.mode === 'api' ? <FarmWorkspace /> : <section className="page-section"><h1>生产管理</h1><p>请使用在线管理模式，或显式启用的本地演练入口。</p></section>
  ) : page === 'identity' ? (
    <UserWorkspace accountId={user.userId} data={data} roles={user.roles} onRefresh={onRefresh} onPendingChange={setAccountPending} />
  ) : page === 'organizations' ? (
    <OrganizationPage actorId={user.userId} organizations={scopedData.organizations} roles={user.roles} onRefresh={onRefresh} onDetail={setDetail} onPeople={id=>{const url=new URL(window.location.href);url.searchParams.set('company_id',id);url.searchParams.delete('people_member_id');url.searchParams.set('people_section','farm');window.history.replaceState(window.history.state,'',url.pathname+url.search);setPage('permissions')}} onStations={id=>{const url=new URL(window.location.href);url.searchParams.set('company_id',id);url.searchParams.delete('people_member_id');url.searchParams.delete('unit_id');window.history.replaceState(window.history.state,'',url.pathname+url.search);setContextCompany(id);setPage('stations')}} />
  ) : page === 'stations' ? (
    <AssetWorkspace key={`stations-${selectedStation?.code}`} kind="stations" data={data} onStructure={(companyId,stationId)=>{const station=data.stations.find(row=>row.id===stationId&&row.organizationId===companyId);if(!station)return;const url=new URL(window.location.href);url.searchParams.set('company_id',companyId);url.searchParams.set('station_id',stationId);url.searchParams.set('farm-section','structure');url.searchParams.delete('unit_id');url.searchParams.delete('people_member_id');setStationCode(station.code);setPondId('');window.history.replaceState(window.history.state,'',url.pathname+url.search);setPage('farm')}} organizationId={contextCompany||undefined} onCompanyClear={()=>setContextCompany('')} currentStationCode={selectedStation?.code} roles={user.roles} onRefresh={onRefresh} maintenance={key => <MutationPanel title="变更基地状态" path={`/stations/${encodeURIComponent(key)}/transition`} version={data.stations.find(s => s.code === key)?.version} fields={[{ name: 'target_status', label: '目标状态', kind: 'select', required: true, options: ['INACTIVE', 'ACTIVE', 'MAINTENANCE'] }]} highRisk impact="更改所选基地档案状态，不代表设备已在线" enabled={canRole(user.roles, ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR'])} onSuccess={onRefresh} />} />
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
  ) : page === 'batches' ? (
    <AssetWorkspace key={`batches-${selectedStation?.code}`} kind="batches" data={data} currentStationCode={selectedStation?.code} roles={user.roles} onRefresh={onRefresh} />
  ) : page === 'inspections' ? (
    <InspectionPage records={scopedData.inspections} roles={user.roles} onRefresh={onRefresh} onDetail={setDetail} />
  ) : page === 'telemetry' ? (
    <TelemetryExplorer stations={data.stations} telemetry={data.telemetry} metrics={data.protocolMetrics} currentStationCode={selectedStation?.code} />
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
  ) : page === 'aquacultureReal' ? (
    <Suspense fallback={<p role="status">正在加载真实养殖配置…</p>}>
      <RealAquacultureWorkspace key={selectedStation?.id ?? selectedStation?.code} station={selectedStation} roles={user.roles} />
    </Suspense>
  ) : page === 'aquaculture' ? (
    <AquacultureWorkspace key={selectedStation?.id ?? selectedStation?.code} station={selectedStation} roles={user.roles} />
  ) : page === 'advice' ? (
    adminApi.mode === 'api' ? <ReviewWorkspace kind="advice" data={scopedData} roles={user.roles} onRefresh={onRefresh} /> : <AdvicePage advice={scopedData.advice} roles={user.roles} onRefresh={onRefresh} onDetail={setDetail} />
  ) : page === 'feeding' ? (
    adminApi.mode === 'api' ? <ReviewWorkspace kind="feeding" data={scopedData} roles={user.roles} onRefresh={onRefresh} /> : <FeedingPage plans={scopedData.feedingPlans} roles={user.roles} onRefresh={onRefresh} canPrepare={canPrepare} onRequestPrepare={setConfirmPlan} onDetail={setDetail} />
  ) : (
    <AuditPage audit={scopedData.audit} />
  )
  const previewWindow = data.collectionWindows?.[page === 'ingress' ? 'ingress' : page === 'audit' ? 'audit' : 'jobs']
  const content = <>{adminApi.mode === 'api' && sessionCoordinator.coordinationScope === 'tab' && <p className="boundary-note" role="status">当前浏览器不支持跨标签会话协调，请只保留一个管理后台标签页。</p>}{['audit','recovery'].includes(page) && previewWindow && <p className="boundary-note" role="status">此页面仅预载最新 {previewWindow.limit} 条以内的记录窗口，当前已加载 {previewWindow.loaded} 条（再按授权基地筛选）。{previewWindow.hasMore ? '还有更早记录未加载；本页搜索和分页不是全历史查询。' : '不会在打开后台时自动扫描全部历史。'}</p>}{adminApi.mode==='api'&&pondPages.has(page)&&adminPageAllowed(page,access)?<AdminPondScope station={selectedStation} account={user} operation={page==='telemetry'?'telemetry':page==='gateway-onboarding'?'gateway_create':page==='sensor-templates'&&!operationAllowed(access,'/sensors')?'sensor_create':['sensors','sensor-config','sensor-templates'].includes(page)?'sensors':'gateways'} loadGateways={page!=='gateway-onboarding'} onUnitChange={setPondId}>{pond=><PondDeviceContent key={pond.scopeKey} page={page} station={selectedStation} data={data} user={user} pond={pond} onPage={setPage} onRefresh={onRefresh}/>}</AdminPondScope>:contentBody}</>
  if (!selectedStation && ['farm', 'ponds', 'devices', 'people', 'permissions'].includes(page)) return <AuthenticatedDataShell initialPage={page} page={page} onPage={setPage} user={user} error="" onRetry={onRefresh} onLogout={onLogout} />
  if (!selectedStation && !access?.route_permissions && !globalContext) return user.roles.some(role => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN'].includes(role)) ? <main className="page-section"><h1>首次建档</h1><p>先建立经营主体，再创建基地。尚未连接任何设备。</p><OrganizationPage actorId={user.userId} organizations={data.organizations} roles={user.roles} onRefresh={onRefresh} onDetail={setDetail} /><RouteContent><AssetWorkspace kind="stations" data={data} roles={user.roles} onRefresh={onRefresh} /></RouteContent><button onClick={() => { void onLogout() }}>退出</button></main> : <EmptyState title="尚无授权基地" description="当前账户范围内没有可查看的基地，请联系组织管理员分配范围。" />
  const deviceContextPending = (['gateways', 'telemetry'] as const).some(module => pondSelectionRequired(data, module)) && (['gateways', 'telemetry'] as const).every(module => data.moduleAvailability[module] || pondSelectionRequired(data, module))
  const activity = selectedStation?.status === 'ACTIVE' && deviceContextPending ? { label: pondId ? '按塘查看' : '请选择塘口', detail: '进入设备或采样页面选择塘口后查看数据。' } : selectedStation ? stationActivity(selectedStation, scopedData.gateways, scopedData.telemetry, data.moduleAvailability, activityNow) : { detail: '当前没有可访问的基地', label: '无可访问基地' }
  return <PermissionContext.Provider value={access}><div className="app-shell admin-app"><a className="skip-link" href="#main">跳到主内容</a><AdminSidebar page={page} stationId={selectedStation?.id} unitId={pondId} onSelect={key => { if (accountPending && key !== page) { setNotice('请先保存或放弃当前账号修改；结果未确认时先核对原操作。'); return }; if (['gateway-onboarding', 'sensor-templates'].includes(key) && adminApi.mode === 'api') { window.location.assign(adminPageHref(key, selectedStation?.id ?? new URLSearchParams(window.location.search).get('station_id') ?? undefined,pondId || new URLSearchParams(window.location.search).get('unit_id') || undefined)); return }; setPage(key) }} footer={<><span>{adminApi.mode === 'demo' ? '隔离演示环境' : '在线管理模式'}</span></>} /><div className="main-wrap"><header className="topbar"><div className="context"><span>华海AI农业</span>{!globalContext && <><span aria-hidden="true">/</span><select aria-label="当前基地" value={stationCode} onChange={(event) => {setPondId('');const q=new URLSearchParams(window.location.search);q.delete('unit_id');q.set('station_id',data.stations.find(s=>s.code===event.target.value)?.id??'');window.history.replaceState(null,'',window.location.pathname+'?'+q);setStationCode(event.target.value)}}>{data.stations.length === 0 && <option value="" disabled>暂无基地</option>}{data.stations.map((station) => <option key={station.code} value={station.code}>{station.name}</option>)}</select></>}</div><div className="user-menu"><span>{user.displayName}</span>{adminApi.mode === 'api' && <PhoneChange />}{adminApi.mode === 'api' && <button className="text-button" onClick={() => setPasswordOpen(true)}>修改密码</button>}<button className="text-button" onClick={() => { void onLogout().catch((reason) => setNotice(`退出失败：${uiError(reason, '退出未完成，请重试。')}`)) }}>退出</button></div></header>{!globalContext && <div className="status-band"><span title={activity.detail}><Status>{activity.label}</Status>{selectedStation?.freshness && !pondSelectionRequired(data, 'telemetry') && <span>{selectedStation.freshness}</span>}{page !== 'aquaculture' && <SourceTag source={selectedStation ? selectedStation.source : 'UNAVAILABLE'} />}</span></div>}<main id="main" tabIndex={-1}>{refreshError && <div className="toast" role="status">数据刷新失败，当前仍保留上一次数据：{refreshError}<button onClick={onDismissRefreshError}>关闭</button></div>}{notice && <div className="toast" role="status">{notice}<button onClick={() => setNotice('')}>关闭</button></div>}<RouteContent key={page}>{content}</RouteContent></main></div><Drawer detail={detail} onClose={closeDetail} /><PrepareConfirmation plan={confirmPlan} onCancel={closeConfirm} onConfirm={() => { void prepare() }} /><PasswordChangeDialog open={passwordOpen} onClose={() => setPasswordOpen(false)} onChanged={onPasswordChanged} /></div></PermissionContext.Provider>
}

function AuthenticatedDataShell({ user, error, page, onPage: setPage, onRetry, onLogout }: { initialPage?: AdminPage; page: Page; onPage: (page: Page) => void; user: AuthenticatedUser; error: string; onRetry: () => void; onLogout: () => Promise<void> }) {
  const access = useContext(PermissionContext)
  const [notice, setNotice] = useState('')
  const stationId = new URLSearchParams(window.location.search).get('station_id') ?? undefined
  const selectPage = (next: AdminPage) => {
    const href = adminPageHref(next, stationId, new URLSearchParams(window.location.search).get('unit_id') ?? undefined)
    if (['gateway-onboarding', 'sensor-templates'].includes(next) && adminApi.mode === 'api') {
      window.location.assign(href)
      return
    }
    setPage(next)
  }
  return <div className="app-shell admin-app">
    <a className="skip-link" href="#main">跳到主内容</a>
    <AdminSidebar page={page} stationId={stationId} onSelect={selectPage} />
    <div className="main-wrap">
      <header className="topbar"><div className="context"><span>华海AI农业</span><strong>已登录</strong></div><div className="user-menu"><span>{user.displayName}</span><button className="text-button" onClick={() => { void onLogout().catch(() => setNotice('退出未完成，请重试。')) }}>退出</button></div></header>
      <main id="main" tabIndex={-1} className={['farm', 'ponds', 'devices', 'people', 'permissions'].includes(page) ? '' : 'empty-state'} aria-busy={!['farm', 'ponds', 'devices', 'people', 'permissions'].includes(page) && !error}>
        {!adminPageAllowed(page, access) ? <p role="alert">当前账号没有此功能的查看权限，请从导航选择已授权功能。</p> : page === 'permissions' ? <RouteContent key={page}><PermissionWorkspace key={user.userId} actorId={user.userId}/></RouteContent> : page === 'people' ? <RouteContent key={page}><PeopleWorkspace /></RouteContent> : page === 'devices' ? <RouteContent key={page}><DeviceBoardWorkspace /></RouteContent> : page === 'ponds' ? <RouteContent key={page}><PondBoardWorkspace /></RouteContent> : page === 'farm' ? <RouteContent key={page}><FarmWorkspace /></RouteContent> : <>{notice && <p role="alert">{notice}</p>}
        <h1>{error ? '管理数据暂不可用' : '已登录，正在更新管理数据'}</h1>
        <p role={error ? 'alert' : 'status'}>{error ? `登录已完成，数据读取失败：${error}` : '正在读取你有权限查看的资料。完成后自动显示，不需要重新登录。'}</p>
        {error && <button className="primary" onClick={onRetry}>重新加载数据</button>}</>}
      </main>
    </div>
  </div>
}

export default function App() {
  const [user, setUser] = useState<AuthenticatedUser | null>(null)
  const currentUser = useRef(user)
  currentUser.current = user
  const [page, setPage] = useState<Page>(() => initialAdminPage(window.location.search))
  const gatewayRoute = window.location.pathname === '/gateway-onboarding'
  const sensorOnboardingRoute = window.location.pathname === '/sensor-onboarding'
  const lightweightPage = initialAdminPage(window.location.search)
  const lightweightRoute = adminApi.mode === 'api' && ['permissions', 'farm', 'ponds', 'devices', 'people'].includes(lightweightPage)
  const screenRoute = /^\/(screens|screen-settings)(\/|$)/.test(window.location.pathname) || (adminApi.mode === 'api' && Boolean(user?.functionAccess ? user.functionAccess.surface_mode === 'SCREEN_ONLY' || user.functionAccess.route_permissions && !user.functionAccess.effective_permissions.includes('surface.backend.access') : !gatewayRoute && !sensorOnboardingRoute && user?.roles.every(role => role === 'VIEWER' || role === 'STATION_OPERATOR')))
  const forbiddenEntry = Boolean(user && !user.functionAccess?.route_permissions && (
    ((gatewayRoute || sensorOnboardingRoute) && !user.roles.some(role => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR'].includes(role)))
    || (/^\/(screens|screen-settings)(\/|$)/.test(window.location.pathname) && user.roles.length > 0 && !user.roles.some(role => ['PLATFORM_SUPER_ADMIN', 'AUDITOR', 'ORG_ADMIN', 'STATION_OPERATOR', 'VIEWER'].includes(role)))
  ))
  const [snapshot, setSnapshot] = useState<{ page: Page; data: AdminSnapshot } | null>(null)
  const currentSnapshot = useRef(snapshot)
  currentSnapshot.current = snapshot
  const [loadError, setLoadError] = useState('')
  const [refreshError, setRefreshError] = useState('')
  const [historyFocused, setHistoryFocused] = useState(false)
  const [loadAttempt, setLoadAttempt] = useState(0)
  const [navigationNotice,setNavigationNotice]=useState('')
  const personnelPendingUrl = useRef<string|null>(null)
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
    const target = '/?' + params.toString() + window.location.hash
    if (target !== window.location.pathname + window.location.search + window.location.hash) window.history.pushState(null, '', target)
    setPage(next); setLoadError(''); setRefreshError('')
  }, [])
  const clearSessionState = useCallback(() => {
    adminApi.clearLocalSession()
    setUser(null)
    setSnapshot(null)
    setLoadError('')
    setRefreshError('')
  }, [])
  const acceptNewUser = useCallback((next: AuthenticatedUser, preservePath = true) => {
    window.history.replaceState(null, '', loginDestination(next, preservePath))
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
      // 后退可能只改变同页基地／塘口，必须重新核验，不能复用旧范围和表单。
      setSnapshot(null); setLoadError(''); setRefreshError('')
      setPage(initialAdminPage(window.location.search))
      setLoadAttempt(value => value + 1)
    }
    window.addEventListener('popstate', synchronizePage)
    return () => window.removeEventListener('popstate', synchronizePage)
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
        const data = await adminApi.getSnapshot(adminApi.mode === 'api' ? { modules: pageSnapshotModules[page] ?? [], stationDetails: page === 'stations' || !pagesUsingStationSummary.has(page) ? 'management' : false, directory: page === 'health' ? 'none' : page === 'organizations' ? 'organizations' : page === 'ingress' ? 'station-only' : 'stations', includeSetupStations: false, includeUserNames: page === 'approvals', scopedIngress: page === 'ingress', historicalStations: page === 'approvals' || page === 'ingress', signal: controller.signal } : undefined)
        if (active) {
          setSnapshot({ page, data })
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
  if (user.functionAccess?.route_permissions && !(user.functionAccess.surface_mode === 'BACKEND_AND_SCREEN' && user.functionAccess.effective_permissions.includes('surface.backend.access')) && !user.functionAccess.effective_permissions.includes('surface.screen.access')) return <main role="alert">当前账号尚未获授权进入后台或大屏，请联系公司最高权限负责人。</main>
  if (screenRoute) return user.functionAccess?.route_permissions && !user.functionAccess.effective_permissions.includes('surface.screen.access') ? <main role="alert">当前账号没有基地大屏的查看权限。</main> : protectedView(<RouteContent key={loadAttempt}><ScreenWorkspace user={user} onLogout={logout} /></RouteContent>)
  if (gatewayRoute) return protectedView(<RouteContent key={loadAttempt}><GatewayOnboardingPortal user={user} onLogout={logout} /></RouteContent>)
  if (sensorOnboardingRoute) return protectedView(<RouteContent key={loadAttempt}><SensorOnboardingPortal user={user} onLogout={logout} /></RouteContent>)
  if (lightweightRoute) return protectedView(<AuthenticatedDataShell key={loadAttempt} initialPage={lightweightPage} page={page} onPage={selectPage} user={user} error="" onLogout={logout} onRetry={() => {}} />)
  if (snapshot?.page !== page) return protectedView(<AuthenticatedDataShell page={page} onPage={selectPage} user={user} error={loadError} onLogout={logout} onRetry={() => { setLoadError(''); setLoadAttempt(value => value + 1) }} />)
  const mfaCompleted = () => {
    adminApi.clearLocalSession()
    setUser(null)
    setSnapshot(null)
    setLoadError('')
    setRefreshError('')
  }
  const { data } = snapshot
  return protectedView(<RelationContext.Provider value={data}><AdminRoleContext.Provider value={user.roles}><ServerBindingContext.Provider value={serverBindings(data)}><ActionAvailabilityContext.Provider value={actionAvailability(data)}><Shell data={data} user={user} page={page} onPage={selectPage} onLogout={logout} onPasswordChanged={clearSessionState} refreshError={refreshError} onDismissRefreshError={() => setRefreshError('')} onRefresh={() => setLoadAttempt((value) => value + 1)} onMfaCompleted={mfaCompleted} /></ActionAvailabilityContext.Provider></ServerBindingContext.Provider></AdminRoleContext.Provider></RelationContext.Provider>)
}
