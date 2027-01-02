// 人员（第四期）：按“接口”一节 F1–F13 封装。前缀 /api/iot/farm/v1，ORG = /organizations/{org}。
//   F1  GET  ORG/me/member-authority                   我能管谁（超管 / 场长 / 不能管人）+ 待批准数
//   F2  GET  ORG/members                               名单（场长只看到本基地的人）
//   F3  GET  ORG/members/{id}                          一个人
//   F4  POST ORG/members/phone-check                   添加前查手机号（只读）
//   F5  POST ORG/members                               添加人员
//   F6  PUT  ORG/members/{id}/assignment               改职责和范围
//   F7  PATCH ORG/members/{id}                         停用 / 恢复（恢复无号时带新手机号）
//   F8  POST ORG/members/{id}/wechat-unbind            解除微信绑定
//   F12 GET  ORG/join-requests?status=PENDING          待批准（带申请的基地）
//   F13 POST ORG/join-requests/{id}/decision           通过（带 scope）/ 不通过
// 第六期·大屏幕账号（办公室大屏用的账号密码账号，不是人，不在名单里）：
//   GET ORG/screen-accounts · POST ORG/screen-accounts · PATCH ORG/screen-accounts/{id} · POST ORG/screen-accounts/{id}/password
// 写操作带 client_command_id：同一次填写（内容不变）重交用同一个编号，服务端不会重复执行。
import type { FarmClient } from '../api/farm'
import { newCommandId, plainError } from '../pondBoard/api'
import { ROLE_ORDER, type RoleCode } from '../roles/roles.api'
import type { JoinRequest, Member } from './api'

export type ScopeMode = 'ALL_COMPANY' | 'STATIONS' | 'UNITS'
export type ScopeInput = { mode: 'ALL_COMPANY' } | { mode: 'STATIONS'; station_ids: string[] } | { mode: 'UNITS'; unit_ids: string[] }
export interface ScopeView { mode: ScopeMode | 'CUSTOM' | 'NONE'; station_ids: string[]; unit_ids: string[]; label: string }

export interface MemberItem extends Member {
  phone_masked?: string | null
  /** 完整手机号：只返回给平台超级管理员 */
  phone?: string | null
  phone_verified?: boolean
  wechat_bound?: boolean
  scope?: ScopeView
  can_manage?: boolean
  is_self?: boolean
}
export interface PendingRequest extends JoinRequest { station_id?: string | null; station_name?: string | null; phone_masked?: string | null }

export type AuthorityKind = 'SUPER_ADMIN' | 'STATION_MANAGER' | 'NONE'
export interface MemberAuthority {
  kind: AuthorityKind
  station_ids: string[]
  all_company: boolean
  can_adjust: boolean
  assignable_roles: RoleCode[]
  pending_count: number
}
/** NOT_ADDABLE：这个号不能加进养殖公司；接口不说原因，界面只提示“联系平台”。 */
export type PhoneOutcome = 'NEW' | 'SAME_PERSON' | 'ACTIVE_HERE' | 'STOPPED' | 'NOT_ADDABLE'
export interface PhoneCheck { outcome: PhoneOutcome; display_name?: string; member?: MemberItem; stopped_here?: boolean; can_be_new_person?: boolean
  /** 当前人能否选“是另一个人”（旧主人没在本公司待过时只有公司超管能选）；旧服务不返回时按 can_be_new_person。 */
  new_person_allowed?: boolean }
export interface AddResult { outcome: 'CREATED' | 'ADDED_EXISTING' | 'RESTORED' | 'NEW_PERSON'; member: MemberItem }
export interface AddInput { display_name: string; phone: string; role_code: RoleCode; scope?: ScopeInput; if_stopped?: 'RESTORE' | 'NEW_PERSON' }

/** 服务端在页面打开期间不会变的“不能管人”。 */
export const NO_AUTHORITY: MemberAuthority = { kind: 'NONE', station_ids: [], all_company: false, can_adjust: false, assignable_roles: [], pending_count: 0 }

const enc = encodeURIComponent
const isKind = (value: unknown): value is AuthorityKind => value === 'SUPER_ADMIN' || value === 'STATION_MANAGER' || value === 'NONE'
function normalizeAuthority(raw: Partial<MemberAuthority> | null | undefined): MemberAuthority {
  if (!raw || !isKind(raw.kind)) return NO_AUTHORITY
  return {
    kind: raw.kind,
    station_ids: Array.isArray(raw.station_ids) ? raw.station_ids.map(String) : [],
    all_company: raw.all_company === true,
    can_adjust: raw.can_adjust === true,
    assignable_roles: (Array.isArray(raw.assignable_roles) ? raw.assignable_roles : []).filter((code): code is RoleCode => (ROLE_ORDER as readonly string[]).includes(code)),
    pending_count: Number.isSafeInteger(raw.pending_count) && Number(raw.pending_count) > 0 ? Number(raw.pending_count) : 0,
  }
}

/** 11 位大陆手机号（可带空格、横线、+86）→ “+861XXXXXXXXXX”；不合格返回 null。 */
export function normalizePhone(value: string): string | null {
  const compact = value.replace(/[\s-]/g, '').replace(/^\+?86/, '')
  return /^1[3-9]\d{9}$/.test(compact) ? `+86${compact}` : null
}
/** 界面上的手机号：“+86138****0000”→“138****0000”。 */
export const showPhone = (value?: string | null) => (value ? value.replace(/^\+86/, '') : '')
/** 名单 / 资料里显示的手机号：平台超级管理员拿到完整号，其他人是打星号的号 */
export const memberPhone = (m: { phone?: string | null; phone_masked?: string | null; contact_phone?: string | null }) =>
  showPhone(m.phone) || showPhone(m.phone_masked) || m.contact_phone || ''
/** 从没登录过（没验证手机号、没绑微信）：管理员还能改他的手机号 */
export const neverLoggedIn = (m: MemberItem) => !m.wechat_bound && !m.phone_verified

/** 同一次填写（同一路径 + 同一内容）沿用同一个操作编号；内容变了换新编号。 */
const commandIds = new Map<string, string>()
function commandFor(path: string, body: Record<string, unknown>) {
  const key = path + '|' + JSON.stringify(body)
  let id = commandIds.get(key)
  if (!id) { id = newCommandId(); commandIds.set(key, id) }
  return { id, done: () => commandIds.delete(key) }
}
const RETRYABLE = /^(?:ADMIN_)?(?:NETWORK_UNAVAILABLE|RETRYABLE_UNAVAILABLE|HTTP_50[234])$/
async function send<T>(client: FarmClient, path: string, method: string, body: Record<string, unknown>): Promise<T> {
  const command = commandFor(path + method, body)
  let last: unknown
  for (let attempt = 0; attempt < 3; attempt += 1) {
    try {
      const result = await client.request<T>(path, method, { client_command_id: command.id, ...body })
      command.done()
      return result
    } catch (reason) {
      last = reason
      if (!RETRYABLE.test(codeOf(reason))) { command.done(); throw reason }
      await new Promise(resolve => setTimeout(resolve, 600 * (attempt + 1)))
    }
  }
  throw last // 结果不确定：编号保留，再点一次用同一编号核对
}

export const codeOf = (reason: unknown) => (reason && typeof reason === 'object' && 'reasonCode' in reason ? String((reason as { reasonCode: unknown }).reasonCode).replace(/^ADMIN_(?=[A-Z])/, '') : '')

/** 人员接口自己的中文原因（越界、职责不可选、手机号冲突…）原样给人看，不换成笼统的“没有权限”。 */
const PEOPLE_REASONS = new Set([
  'MEMBER_OUTSIDE_STATION', 'ROLE_NOT_ASSIGNABLE', 'SCOPE_OUTSIDE_STATION', 'CANNOT_CHANGE_SELF', 'LAST_SUPER_ADMIN', 'SUPER_ADMIN_ROLE_RESERVED',
  'PHONE_ACTIVE_HERE', 'PHONE_STOPPED_CHOICE_REQUIRED', 'NEW_PERSON_NOT_ALLOWED', 'PHONE_REQUIRED_FOR_RESTORE', 'PHONE_BELONGS_TO_OTHER',
  'SCOPE_MODE_NOT_ALLOWED', 'SCOPE_REQUIRED', 'PHONE_LOCKED_AFTER_LOGIN', 'PERSON_ACTIVE_ELSEWHERE', 'MEMBER_NOT_ACTIVE',
])
export function peopleError(reason: unknown, fallback = '操作没有成功，请稍后再试。') {
  const code = codeOf(reason)
  const message = reason instanceof Error ? reason.message.replace(/\s*·\s*trace_id=\S+$/, '').trim() : ''
  if (PEOPLE_REASONS.has(code) && /[㐀-鿿]/.test(message)) return message
  if (code === 'VERSION_CONFLICT') return '这个人的资料刚被别人改过，已显示最新内容，请核对后再保存。'
  return plainError(reason, fallback)
}

export function scopeBody(scope: ScopeInput): ScopeInput {
  if (scope.mode === 'STATIONS') return { mode: 'STATIONS', station_ids: [...scope.station_ids] }
  if (scope.mode === 'UNITS') return { mode: 'UNITS', unit_ids: [...scope.unit_ids] }
  return { mode: 'ALL_COMPANY' }
}

export interface ScreenScope { mode: 'ALL_COMPANY' | 'STATIONS'; station_ids: string[]; label: string }
export interface ScreenAccount {
  screen_account_id: string; name: string; login_name: string; scope: ScreenScope
  status: 'ACTIVE' | 'SUSPENDED'; last_login_at: string | null; can_manage: boolean
}
export interface ScreenAccountInput { name: string; login_name: string; password: string; scope: { mode: 'ALL_COMPANY' } | { mode: 'STATIONS'; station_ids: string[] } }
/** 登录账号：小写字母、数字、下划线，4–32 位，不能以 sms_ / released_ 开头（服务端为准，这里只先拦明显的）。 */
export const LOGIN_NAME_RULE = '小写字母、数字、下划线，4–32 位'
export const loginNameProblem = (value: string) => (/^[a-z0-9_]{4,32}$/.test(value) && !/^(sms_|released_)/.test(value) ? '' : `登录账号要用${LOGIN_NAME_RULE}，不能以 sms_ 或 released_ 开头`)
export const SCREEN_PASSWORD_MIN = 8
const SCREEN_REASONS: Record<string, string> = {
  LOGIN_NAME_TAKEN: '这个登录账号已被使用', LOGIN_NAME_INVALID: `登录账号要用${LOGIN_NAME_RULE}，不能以 sms_ 或 released_ 开头`,
  PASSWORD_TOO_SHORT: `密码至少 ${SCREEN_PASSWORD_MIN} 位`, SCOPE_OUTSIDE_STATION: '只能选你负责的基地',
  PASSWORD_POLICY: '密码不能包含空格',
  SCREEN_ACCOUNT_ROLE_DRIFT: '这个大屏幕账号被加了别的权限，暂时不能修改，请联系平台处理',
  SCREEN_ACCOUNT_UNAVAILABLE: '暂时不能建大屏幕账号，请联系平台处理',
}
/** 大屏幕账号接口的错误码 → 大白话；其他沿用人员页的说法。 */
export function screenError(reason: unknown, fallback = '操作没有成功，请稍后再试。') {
  return SCREEN_REASONS[codeOf(reason)] ?? peopleError(reason, fallback)
}
const screenScopeBody = (scope: ScreenAccountInput['scope']) => (scope.mode === 'STATIONS' ? { mode: 'STATIONS', station_ids: [...scope.station_ids] } : { mode: 'ALL_COMPANY' })

/** 按游标一直读到最后一页：名单、查重、待批准都要用全部，不能只看第一页。 */
async function readAll<T>(c: FarmClient, org: string, path: string) {
  const items: T[] = []
  let cursor = ''
  for (;;) {
    const page = await c.request<{ items: T[]; has_more?: boolean; next_cursor?: string | null }>(c.organizationPath(org, `${path}limit=200${cursor ? `&cursor=${enc(cursor)}` : ''}`))
    items.push(...page.items)
    if (!page.has_more || !page.next_cursor || page.next_cursor === cursor) return items
    cursor = page.next_cursor
  }
}

export const peopleApi = {
  screenAccounts: async (c: FarmClient, org: string) => (await c.request<{ items: ScreenAccount[] }>(c.organizationPath(org, '/screen-accounts'))).items,
  createScreenAccount: (c: FarmClient, org: string, input: ScreenAccountInput) =>
    c.request<ScreenAccount>(c.organizationPath(org, '/screen-accounts'), 'POST', { name: input.name, login_name: input.login_name, password: input.password, scope: screenScopeBody(input.scope) }),
  updateScreenAccount: (c: FarmClient, org: string, id: string, change: { name?: string; scope?: ScreenAccountInput['scope']; status?: 'ACTIVE' | 'SUSPENDED' }) =>
    c.request<ScreenAccount>(c.organizationPath(org, `/screen-accounts/${enc(id)}`), 'PATCH', { ...(change.name !== undefined ? { name: change.name } : {}), ...(change.scope ? { scope: screenScopeBody(change.scope) } : {}), ...(change.status ? { status: change.status } : {}) }),
  resetScreenPassword: (c: FarmClient, org: string, id: string, password: string) =>
    c.request<unknown>(c.organizationPath(org, `/screen-accounts/${enc(id)}/password`), 'POST', { password }),
  authority: async (c: FarmClient, org: string) => normalizeAuthority(await c.request<Partial<MemberAuthority>>(c.organizationPath(org, '/me/member-authority'))),
  members: (c: FarmClient, org: string) => readAll<MemberItem>(c, org, '/members?'),
  member: (c: FarmClient, org: string, id: string) => c.request<MemberItem>(c.organizationPath(org, `/members/${enc(id)}`)),
  joinRequests: (c: FarmClient, org: string) => readAll<PendingRequest>(c, org, '/join-requests?status=PENDING&'),
  phoneCheck: (c: FarmClient, org: string, phone: string) => c.request<PhoneCheck>(c.organizationPath(org, '/members/phone-check'), 'POST', { phone }),
  add: (c: FarmClient, org: string, input: AddInput) =>
    send<AddResult>(c, c.organizationPath(org, '/members'), 'POST', { ...input, ...(input.scope ? { scope: scopeBody(input.scope) } : {}) }),
  assign: (c: FarmClient, org: string, member: MemberItem, role: RoleCode, scope: ScopeInput) =>
    send<{ member: MemberItem }>(c, c.organizationPath(org, `/members/${enc(member.membership_id)}/assignment`), 'PUT', { expected_version: member.version, role_code: role, scope: scopeBody(scope) }),
  setStatus: (c: FarmClient, org: string, member: MemberItem, status: 'ACTIVE' | 'SUSPENDED' | 'LEFT', phone?: string) =>
    send<MemberItem>(c, c.organizationPath(org, `/members/${enc(member.membership_id)}`), 'PATCH', { expected_version: member.version, status, ...(phone ? { phone } : {}) }),
  editProfile: (c: FarmClient, org: string, member: MemberItem, change: { display_name?: string; phone?: string }) =>
    send<{ member: MemberItem }>(c, c.organizationPath(org, `/members/${enc(member.membership_id)}/name-phone`), 'PATCH', { expected_version: member.version, ...change }),
  unbindWechat: (c: FarmClient, org: string, member: MemberItem) =>
    send<{ member: MemberItem }>(c, c.organizationPath(org, `/members/${enc(member.membership_id)}/wechat-unbind`), 'POST', { expected_version: member.version }),
  approve: (c: FarmClient, org: string, request: PendingRequest, role: RoleCode, scope: ScopeInput) =>
    send<{ member?: MemberItem }>(c, c.organizationPath(org, `/join-requests/${enc(request.request_id)}/decision`), 'POST', { expected_version: request.version, decision: 'APPROVED', role_code: role, scope: scopeBody(scope) }),
  reject: (c: FarmClient, org: string, request: PendingRequest, reason: string) =>
    send<unknown>(c, c.organizationPath(org, `/join-requests/${enc(request.request_id)}/decision`), 'POST', { expected_version: request.version, decision: 'REJECTED', reason }),
}

/** 人员有变化（添加、通过、停用…）时派发：菜单上的“待批准 N”立即重读。 */
export const PEOPLE_CHANGED_EVENT = 'huahai-people-changed'
