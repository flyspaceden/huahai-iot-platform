import type { FarmClient } from '../api/farm'
import { submit } from '../pondBoard/api'
import type { RoleCode } from '../roles/roles.api'

/** 7 个职责；PHOTO_MANAGER 只出现在旧数据里（显示为养殖员，不再可选）。 */
export type Role = RoleCode | 'PHOTO_MANAGER'
export { roleLabel } from '../roles/roles.api'
export const identityLabels: Record<string, string> = { APP_SEPARATE: '微信小程序', IAM_SEPARATE: '电脑后台账号' }

export interface Member {
  membership_id: string; user_id: string; display_name: string; applicant_name: string | null; contact_phone: string | null
  role_code: Role; status: 'ACTIVE' | 'SUSPENDED' | 'LEFT'; scope_mode: 'SCOPED' | 'ALL_COMPANY'; version: number
  identity_kind: string; admin_user_id: string | null; is_company_permission_owner: boolean
  farm_access_summary?: { active_scope_count?: number; state?: string }
  /** 个人调整的项数（Task 4 接口提供后显示为“养殖员 · 已调整 N 项”；没有该字段时不显示）。 */
  adjusted_count?: number
}
export interface JoinRequest {
  request_id: string; user_id: string; display_name?: string | null; applicant_name: string | null; contact_phone: string | null; note: string | null
  status: string; version: number; created_at: string
}

export const peopleApi = {
  members: async (c: FarmClient, org: string) => {
    const items: Member[] = []
    let cursor = ''
    for (let page = 0; page < 50; page += 1) {
      const q = new URLSearchParams()
      if (cursor) q.set('cursor', cursor)
      const result = await c.request<{ items: Member[]; has_more: boolean; next_cursor: string | null }>(
        c.organizationPath(org, '/members' + (q.size ? '?' + q : '')))
      items.push(...result.items)
      if (!result.has_more || !result.next_cursor) break
      cursor = result.next_cursor
    }
    return items
  },
  joinRequests: (c: FarmClient, org: string) =>
    c.request<{ items: JoinRequest[] }>(c.organizationPath(org, '/join-requests?status=PENDING')),
  approve: (c: FarmClient, org: string, req: JoinRequest, role: Role, units: string[] | 'ALL') =>
    submit(c, c.organizationPath(org, `/join-requests/${req.request_id}/decision`), {
      expected_version: req.version, decision: 'APPROVED', role_code: role,
      ...(units === 'ALL' ? { scope_mode: 'ALL_COMPANY', scopes: [], reason: '负责全公司' } : { scope_mode: 'SCOPED', scopes: units.map(unit_id => ({ unit_id })) }),
    }),
  reject: (c: FarmClient, org: string, req: JoinRequest, reason: string) =>
    submit(c, c.organizationPath(org, `/join-requests/${req.request_id}/decision`), { expected_version: req.version, decision: 'REJECTED', reason }),
  configure: (c: FarmClient, org: string, member: Member, role: Role, units: string[] | 'ALL') =>
    submit(c, c.organizationPath(org, `/members/${member.membership_id}/configuration`), {
      expected_version: member.version, role_code: role,
      ...(units === 'ALL' ? { scope_mode: 'ALL_COMPANY', scopes: [], reason: '负责全公司' } : { scope_mode: 'SCOPED', scopes: units.map(unit_id => ({ unit_id })) }),
    }),
  scopes: (c: FarmClient, org: string, member: Member) =>
    c.request<{ items?: Array<{ unit_id?: string | null }> } | Array<{ unit_id?: string | null }>>(c.organizationPath(org, `/members/${member.membership_id}/scopes`)),
  setStatus: (c: FarmClient, org: string, member: Member, status: 'ACTIVE' | 'SUSPENDED') =>
    submit(c, c.organizationPath(org, `/members/${member.membership_id}`), { expected_version: member.version, status }, 'PATCH'),
}

/** 同公司里手机号相同、或姓名相同但登录方式不同的人，提示“可能是同一个人”。 */
export function possibleDuplicates(members: Member[]) {
  const result = new Map<string, Member[]>()
  for (const a of members) {
    const same = members.filter(b => b.membership_id !== a.membership_id && (
      (a.contact_phone && b.contact_phone && a.contact_phone.replace(/\D/g, '') === b.contact_phone.replace(/\D/g, ''))
      || (a.identity_kind !== b.identity_kind && (a.applicant_name || a.display_name) === (b.applicant_name || b.display_name))
    ))
    if (same.length) result.set(a.membership_id, same)
  }
  return result
}
