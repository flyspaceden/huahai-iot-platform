// 人员名单的共用类型与显示小工具；接口封装在 people.api.ts（第四期 F1–F13）。
import type { RoleCode } from '../roles/roles.api'

/** 8 个职责；PHOTO_MANAGER 只出现在旧数据里（显示为养殖员，不再可选）。 */
export type Role = RoleCode | 'PHOTO_MANAGER'
export { roleLabel } from '../roles/roles.api'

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

/** 同公司里手机号相同、或姓名相同但登录方式不同的人，提示“可能是同一个人”。 */
export function possibleDuplicates(members: Member[]) {
  // 先按手机号、姓名归堆再比，上千人时也不卡
  const phones = new Map<string, Member[]>(), names = new Map<string, Member[]>()
  const put = (map: Map<string, Member[]>, key: string, member: Member) => { if (key) map.set(key, [...(map.get(key) ?? []), member]) }
  const phoneOf = (m: Member) => (m.contact_phone ?? '').replace(/\D/g, ''), nameOf = (m: Member) => m.applicant_name || m.display_name
  for (const m of members) { put(phones, phoneOf(m), m); put(names, nameOf(m), m) }
  const result = new Map<string, Member[]>()
  for (const a of members) {
    const same = new Set([...(phones.get(phoneOf(a)) ?? []), ...(names.get(nameOf(a)) ?? []).filter(b => b.identity_kind !== a.identity_kind)])
    for (const b of same) if (b.membership_id === a.membership_id) same.delete(b)
    if (same.size) result.set(a.membership_id, [...same])
  }
  return result
}
