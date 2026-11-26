// 开通公司、公司超级管理员名单与添加、短信账号设置登录密码（不需要旧密码）。
// 写操作都带 Idempotency-Key：同一个编号在服务端只执行一次，结果不确定时用同一个编号重放即可核对。
import { adminApi } from '../api'
import { uiError } from '../uiError'

export interface SuperAdminResult { userId: string; displayName: string; phoneMasked: string; reused: boolean }
export interface SuperAdmin { userId: string; displayName: string; phoneMasked: string; wechatBound: boolean; status: string }
export interface OpenCompanyResult { organizationId: string; name: string; status: string; version: number; businessType: BusinessType; superAdmin: SuperAdminResult }

/** 公司类型：水产养殖（默认）/ 锦鲤。锦鲤公司的人在小程序里看到锦鲤专用界面。 */
export type BusinessType = 'AQUACULTURE' | 'KOI'
export const BUSINESS_TYPES: BusinessType[] = ['AQUACULTURE', 'KOI']
const BUSINESS_TYPE_LABELS: Record<BusinessType, string> = { AQUACULTURE: '水产养殖', KOI: '锦鲤' }
/** 服务端值规范成已知类型；读不到或不认识时返回 null（界面显示“—”）。 */
export const asBusinessType = (value: unknown): BusinessType | null => value === 'AQUACULTURE' || value === 'KOI' ? value : null
export const businessTypeLabel = (value: unknown): string => { const type = asBusinessType(value); return type ? BUSINESS_TYPE_LABELS[type] : '—' }

type RawAdminResult = { user_id: string; display_name: string; phone_masked?: string | null; reused?: boolean }
type RawOpenResult = { organization_id: string; name: string; status: string; version: number; business_type?: string; super_admin: RawAdminResult }
type RawSuperAdmin = RawAdminResult & { wechat_bound?: boolean; status?: string }

const adminResult = (raw: RawAdminResult): SuperAdminResult => ({ userId: raw.user_id, displayName: raw.display_name, phoneMasked: raw.phone_masked ?? '', reused: raw.reused === true })
const orgPath = (orgId: string) => `/organizations/${encodeURIComponent(orgId)}/super-admins`

/** 新的操作编号：一次打开（一次填写）用一个，重试沿用。 */
export function newOperationKey(): string {
  return typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function' ? crypto.randomUUID() : `op-${Date.now()}-${Math.random().toString(36).slice(2)}`
}

export async function openCompany(input: { name: string; superAdminName: string; superAdminPhone: string; businessType: BusinessType }, key: string): Promise<OpenCompanyResult> {
  const raw = await adminApi.mutate<RawOpenResult>('/organizations/open', 'POST', { name: input.name, super_admin_name: input.superAdminName, super_admin_phone: input.superAdminPhone, business_type: input.businessType }, { idempotencyKey: key })
  // 旧服务端不返回类型时按本次提交的类型显示
  return { organizationId: raw.organization_id, name: raw.name, status: raw.status, version: raw.version, businessType: asBusinessType(raw.business_type) ?? input.businessType, superAdmin: adminResult(raw.super_admin) }
}

export async function listSuperAdmins(orgId: string): Promise<SuperAdmin[]> {
  const raw = await adminApi.read<{ items?: RawSuperAdmin[] }>(orgPath(orgId))
  return (Array.isArray(raw?.items) ? raw.items : []).map(item => ({ ...adminResult(item), wechatBound: item.wechat_bound === true, status: item.status ?? 'ACTIVE' }))
}

export async function addSuperAdmin(orgId: string, input: { name: string; phone: string }, key: string): Promise<SuperAdminResult> {
  return adminResult(await adminApi.mutate<RawAdminResult>(orgPath(orgId), 'POST', { name: input.name, phone: input.phone }, { idempotencyKey: key }))
}

/** 短信账号设置登录密码：本次登录保留，其他电脑上的登录已退出（服务端返回 PASSWORD_SET）。 */
export async function setOwnPassword(newPassword: string): Promise<void> {
  await adminApi.mutate('/auth/password/set', 'POST', { new_password: newPassword }, { idempotencyKey: newOperationKey() })
}

/** 当前账号能否不输旧密码设置登录密码（短信登录开通的账号）。读不到时按“不能”处理。 */
export async function readPasswordSettable(): Promise<boolean> {
  const me = await adminApi.read<{ password_settable?: unknown }>('/me')
  return me?.password_settable === true
}

/** 手机号：去掉空格、横线和 +86 后必须是 11 位大陆手机号；返回规范后的 11 位或 null。 */
export function compactPhone(value: string): string | null {
  const compact = value.replace(/[\s-]/g, '').replace(/^\+86/, '')
  return /^1[3-9]\d{9}$/.test(compact) ? compact : null
}

/** 服务端脱敏手机号是“+86138****0000”，界面只显示“138****0000”。 */
export const displayPhone = (masked: string) => masked.replace(/^\+86/, '')

const code = (error: unknown) => error && typeof error === 'object' && 'reasonCode' in error ? String((error as { reasonCode: unknown }).reasonCode) : ''
const status = (error: unknown) => error && typeof error === 'object' && 'status' in error ? Number((error as { status: unknown }).status) : 0

/** 结果不确定：网络中断、服务端 5xx、上一次同编号请求仍在处理。此时用同一编号重放核对，不会重复执行。 */
export function outcomeUncertain(error: unknown): boolean {
  const reason = code(error)
  // 服务端给出具体原因（例如 503 SMS_UNAVAILABLE）就是明确结论；只有没有原因的 5xx / 网络问题才算不确定
  if (reason === 'IDEMPOTENCY_REQUEST_IN_PROGRESS' || /NETWORK|TIMEOUT|RESPONSE_INVALID|^ADMIN_HTTP_5/.test(reason)) return true
  return !reason && status(error) >= 500
}

/** 开通 / 添加失败的说明：常见情况说人话，其余用服务端说明；不出现错误码与追踪编号。 */
export function openingErrorText(error: unknown): string {
  const reason = code(error)
  if (reason === 'PHONE_BELONGS_TO_DISABLED') return '这个手机号属于已停用的人员，暂时不能直接添加'
  if (reason === 'ADMIN_ACCOUNT_UNAVAILABLE') return '这个手机号对应的账号已停用，暂时不能设为超级管理员'
  if (reason === 'SMS_UNAVAILABLE') return '短信服务未配置，暂时不能开通'
  if (reason === 'IDEMPOTENCY_KEY_REUSED') return '这次填写和上一次提交的不一致，请关闭后重新填写。'
  if (reason.startsWith('IDEMPOTENCY_')) return '提交没有完成，请关闭后重新填写。'
  if (reason === 'PHONE_INVALID') return '请输入 11 位手机号'
  const message = error instanceof Error ? error.message.replace(/\s*·\s*trace_id=.*$/, '').trim() : ''
  if (message && message !== reason && /[㐀-鿿]/.test(message)) return message
  return uiError(error, '操作没有完成，请稍后重试。')
}
