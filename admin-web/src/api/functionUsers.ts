import { request } from './http'

export type FunctionUser = { user_id: string; display_name: string; login_name?: string; organization_scopes?: string[]; roles?: string[] }
export async function companyUsers(company: string, signal: AbortSignal): Promise<FunctionUser[]> {
  const users: FunctionUser[] = [], seen = new Set<string>(); let cursor = ''
  for (let page = 0; page < 100; page += 1) {
    const query = new URLSearchParams({ limit: '200' }); if (cursor) query.set('cursor', cursor)
    const result = await request<{ items: FunctionUser[]; next_cursor?: string; has_more?: boolean }>(`/organizations/${encodeURIComponent(company)}/function-users?${query}`, { signal })
    users.push(...result.items); if (users.length > 10000) throw new Error('人员数量超出本页安全加载范围，请联系平台管理员缩小范围。')
    if (!result.has_more || !result.next_cursor) return users
    if (seen.has(result.next_cursor)) throw new Error('人员分页游标重复，请刷新后重试。')
    cursor = result.next_cursor; seen.add(cursor)
  }
  throw new Error('人员分页过多，请刷新后重试。')
}

export type FunctionUserQuery = { q?: string; status?: string; roleCode?: string; sort?: 'name' | '-name' | 'created_at' | '-created_at' | 'user_id' | '-user_id'; cursor?: string }
export type FunctionUserPage = { items: FunctionUser[]; next_cursor: string | null; has_more: boolean }
export async function companyUsersPage(company: string, filters: FunctionUserQuery, signal?: AbortSignal): Promise<FunctionUserPage> {
  const query = new URLSearchParams({ limit: '20', sort: filters.sort ?? 'name' })
  for (const [key, value] of Object.entries({ q: filters.q?.trim(), status: filters.status, role_code: filters.roleCode, cursor: filters.cursor })) if (value) query.set(key, value)
  const result = await request<FunctionUserPage>(`/organizations/${encodeURIComponent(company)}/function-users?${query}`, { signal })
  if (!result || !Array.isArray(result.items) || result.items.length > 20 || result.items.some(row => !row || typeof row.user_id !== 'string' || !row.user_id || typeof row.display_name !== 'string') || new Set(result.items.map(row => row.user_id)).size !== result.items.length || typeof result.has_more !== 'boolean' || result.has_more && (typeof result.next_cursor !== 'string' || !result.next_cursor || result.next_cursor === filters.cursor)) throw new Error('人员分页资料不完整，请重新读取。')
  return { ...result, next_cursor: result.has_more ? result.next_cursor : null }
}
