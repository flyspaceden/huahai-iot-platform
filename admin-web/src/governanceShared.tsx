// 治理页与 App 共用的叶子模块（不得 import App）：角色上下文、变更面板、错误文案等。
import { createContext, useContext, useRef, useState } from 'react'
import type React from 'react'
import { adminApi } from './api'
import { Button, Checkbox, NumberField, Select, Textarea, TextField } from './design'
import './mutation-panel.css'
import { usePondApi } from './AdminPondContext'
import { usePermissionCheck } from './PermissionContext'
import { dateFieldNames, isoToLocalInput, localInputToIso } from './formValues'
import { timeZoneLabel } from './timeZoneLabel'
import { uiError } from './uiError'
import { uiText } from './uiText'
import type { AdminSnapshot } from './types'

export type Detail = { title: string; subtitle: string; facts: Array<[string, string]>; technicalFacts?: Array<[string,string]>; actions?: React.ReactNode; note?: string } | null
export const AdminRoleContext = createContext<string[]>([])
export const ServerBindingContext = createContext<Record<string, Record<string, unknown>>>({})
export const ActionAvailabilityContext = createContext<Record<string, boolean>>({})
export const RelationContext = createContext<AdminSnapshot | null>(null)
export const SESSION_ENDED_EVENT = 'huahai-admin-session-ended'
const SESSION_END_REASONS = new Set(['AUTH_SESSION_REQUIRED', 'AUTH_SESSION_EXPIRED', 'AUTH_SESSION_REVOKED', 'AUTH_SESSION_INVALID', 'AUTH_SESSION_TOKEN_REUSED'])
export const sessionEnded = (reason: unknown) => {
  if (!reason || typeof reason !== 'object' || !('reasonCode' in reason)) return false
  return SESSION_END_REASONS.has(String((reason as { reasonCode?: unknown }).reasonCode ?? ''))
}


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
export const errorText = (reason: unknown, fallback = '操作失败，请稍后重试') => {
  const raw = reason instanceof Error ? reason.message : String(reason ?? '')
  const code = raw.match(/\b[A-Z][A-Z0-9_]{2,63}\b/)?.[0]
  return code ? (ERROR_TEXT[code] ?? uiError(reason, fallback)) : uiError(reason, fallback)
}
export const sourceSummary = (items: Array<{ source: string }>) => {
  const sources = new Set(items.map((item) => item.source))
  return sources.size === 0 ? 'UNAVAILABLE' : sources.size === 1 ? [...sources][0] : 'MIXED'
}

export type MutationField = { name: string; label: string; kind?: 'text' | 'password' | 'number' | 'json' | 'select'; required?: boolean; options?: string[]; placeholder?: string }
type MutationPanelProps = { initialOpen?: boolean; title: string; path: string | ((values: Record<string, string>) => string); method?: 'POST' | 'PATCH'; fields: MutationField[]; fixedPayload?: Record<string, unknown>; buildPayload?: (values: Record<string, string>) => Record<string, unknown>; version?: number; highRisk?: boolean; impact: string; enabled: boolean; stateAllowed?: boolean; submitLabel?: string; confirmationText?: string; onSuccess?: () => void }

export function MutationPanel({ initialOpen = false, title, path, method = 'POST', fields, fixedPayload = {}, buildPayload, version, highRisk = false, impact, enabled, stateAllowed = true, submitLabel, confirmationText, onSuccess }: MutationPanelProps) {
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
  const relationLabels: Record<string, string> = { station_id: '所属基地', organization_id: '经营主体', batch_id: '生产批次', gateway_id: '采集网关', observation_event_id: '可更正的原始观测' }
  const set = (name: string, value: string) => setValues(current => ({ ...current, [name]: value }))
  // 设计底子：字段用 design 表单组件（标签单行省略带全文、说明可换行），提交用 design Button；外框与间距见 mutation-panel.css
  return <details className="ds-mutation" open={initialOpen || undefined}><summary className="ds-mutation__summary">{title}</summary><form className="ds-mutation__form" onSubmit={submit} noValidate><div className="ds-mutation__grid">{fields.map((field) => {
    const fixed = mergedFixedPayload[field.name]
    if (fixed !== undefined) return null
    const display = values[field.name] ?? ''
    if (dateFieldNames.has(field.name)) return <TextField key={field.name} label={field.label} type="datetime-local" disabled={busy} value={isoToLocalInput(display)}
      hint={`时区：${timeZoneLabel(Intl.DateTimeFormat().resolvedOptions().timeZone)}`} onChange={event => set(field.name, localInputToIso(event.target.value))} />
    const options = choices(field)
    if (options) return <Select key={field.name} label={relationLabels[field.name] ?? field.label} disabled={busy} value={display} placeholder="请选择" options={options}
      hint={!options.length ? '当前没有可选对象，请先完成相关建档或检查权限。' : undefined}
      onChange={event => setValues(current => ({ ...current, [field.name]: event.target.value, ...(field.name === 'organization_id' ? { station_id: '', gateway_id: '', batch_id: '' } : field.name === 'station_id' ? { gateway_id: '', batch_id: '' } : {}) }))} />
    if (field.kind === 'select') return <Select key={field.name} label={field.label} value={display} placeholder="请选择"
      options={(field.options ?? []).map(option => ({ value: option, label: uiText(option) }))} onChange={event => set(field.name, event.target.value)} />
    if (field.kind === 'number') return <NumberField key={field.name} label={field.label} value={display} placeholder={field.placeholder} onChange={event => set(field.name, event.target.value)} />
    if (field.kind === 'json') return <Textarea key={field.name} label={field.label} value={display} placeholder={field.placeholder} rows={4} onChange={event => set(field.name, event.target.value)} />
    return <TextField key={field.name} label={field.label} type={field.kind === 'password' ? 'password' : 'text'} value={display} placeholder={field.placeholder} onChange={event => set(field.name, event.target.value)} />
  })}</div>{highRisk && <Checkbox fieldClassName="ds-mutation__confirm" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)}
    label={confirmationText ?? `我确认本次操作影响范围为：${impact}，并接受相应审批与审计要求。`} />}
    <div className="ds-mutation__footer"><Button variant="primary" type="submit" loading={busy}>{busy ? '正在提交…' : submitLabel ?? `提交${method === 'PATCH' ? '修改' : '申请'}`}</Button>{error && <span className="ds-mutation__error" role="alert">{error}</span>}{success && <span className="ds-mutation__success" role="status">{success}</span>}</div></form></details>
}

export const canRole = (roles: string[], allowed: string[]) => adminApi.mode === 'api' && allowed.some((role) => roles.includes(role))
