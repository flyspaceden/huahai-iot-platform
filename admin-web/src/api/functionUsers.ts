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
