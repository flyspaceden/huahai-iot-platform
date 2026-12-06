// 平台“作物管理”接口（只平台超级管理员，迁移 081 + crop_admin.py）：
//   GET   /crops                              作物清单 {items:[{crop_code, name, builtin, status, sort_order, version, field_count, has_cold_rule}]}
//   POST  /crops                              新加作物 {name}
//   PATCH /crops/{crop_code}                  改名 / 停用 / 恢复 {expected_version, name?, status?}
//   POST  /crops/{crop_code}/delete           删除 {expected_version}（部署不放行 DELETE 方法）
// 写操作都带 Idempotency-Key；结果不确定时用同一个键重试（写法同保险公司页）。
import { adminApi } from '../api'
import { insurerErrorText, insurerErrorUncertain, newKey } from '../insurers/insurers.api'

export interface Crop {
  crop_code: string
  name: string
  builtin: boolean
  status: 'ACTIVE' | 'DISABLED'
  sort_order: number
  version: number
  /** 用这个作物的地块档案数（所有公司合计）。 */
  field_count: number
  /** 报告有没有低温判断（内置里有国家/行业标准的才有）。 */
  has_cold_rule: boolean
}

export type CropWriteMethod = 'POST' | 'PATCH'
export interface CropsTransport {
  read<T>(path: string): Promise<T>
  write<T>(path: string, method: CropWriteMethod, payload: Record<string, unknown>, idempotencyKey: string): Promise<T>
}
const adminCropsTransport: CropsTransport = {
  read: path => adminApi.read(path),
  write: (path, method, payload, idempotencyKey) => adminApi.mutate(path, method, payload, { idempotencyKey }),
}
let transport: CropsTransport | null = null
/** 测试：换成别的实现；传 null 恢复默认。 */
export function setCropsTransport(next: CropsTransport | null) { transport = next }
const current = () => transport ?? (adminApi.mode === 'demo' ? demoCropsTransport : adminCropsTransport)

/* ———————— 错误文字：优先用后端给的中文；没有时按错误码 ———————— */

const CROP_ERRORS: Record<string, string> = {
  CROP_NAME_TAKEN: '已经有同名作物',
  CROP_BUILTIN: '内置作物不能改名或删除，可以停用',
  CROP_IN_USE: '还有地块在用这个作物，只能停用',
}
const codeOf = (reason: unknown) => reason && typeof reason === 'object' && 'reasonCode' in reason ? String((reason as { reasonCode: unknown }).reasonCode) : ''
/** 后端 error.message（去掉末尾的 trace_id）；没有时返回空。 */
function backendMessage(reason: unknown): string {
  if (!(reason instanceof Error)) return ''
  const text = reason.message.replace(/ · trace_id=.*$/, '').trim()
  return text && text !== codeOf(reason) && /[一-龥]/.test(text) ? text : ''
}
export function cropErrorText(reason: unknown): string {
  const code = codeOf(reason)
  if (CROP_ERRORS[code]) return backendMessage(reason) || `${CROP_ERRORS[code]}。`
  return backendMessage(reason) || insurerErrorText(reason)
}
export function cropErrorUncertain(reason: unknown): boolean {
  return !CROP_ERRORS[codeOf(reason)] && insurerErrorUncertain(reason)
}
export { newKey }

/* ———————— 接口 ———————— */

const seg = (value: string) => encodeURIComponent(value)
export const cropsApi = {
  async list(): Promise<Crop[]> {
    const data = await current().read<{ items?: unknown }>('/crops')
    if (!data || !Array.isArray(data.items)) throw new Error('CROP_RESPONSE_INVALID')
    return data.items as Crop[]
  },
  create: (name: string, key: string) => current().write<Crop>('/crops', 'POST', { name }, key),
  update: (code: string, patch: { name?: string; status?: Crop['status'] }, expectedVersion: number, key: string) =>
    current().write<Crop>(`/crops/${seg(code)}`, 'PATCH', { ...patch, expected_version: expectedVersion }, key),
  remove: (code: string, expectedVersion: number, key: string) =>
    current().write<unknown>(`/crops/${seg(code)}/delete`, 'POST', { expected_version: expectedVersion }, key),
}

/* ———————— 演示数据（VITE_ADMIN_MODE=demo） ———————— */

const fail = (reasonCode: string, status: number) => Object.assign(new Error(reasonCode), { reasonCode, status })
export function createDemoCropsTransport(): CropsTransport {
  const COLD = new Set(['lychee', 'longan', 'cherry_tomato'])
  const rows: Crop[] = [
    ['lychee', '荔枝', 10, 3], ['longan', '龙眼', 20, 1], ['cherry_tomato', '圣女果', 30, 0], ['agarwood', '沉香', 40, 0],
  ].map(([crop_code, name, sort_order, field_count]) => ({ crop_code: String(crop_code), name: String(name), builtin: true, status: 'ACTIVE' as const, sort_order: Number(sort_order), version: 1, field_count: Number(field_count), has_cold_rule: COLD.has(String(crop_code)) }))
  rows.push({ crop_code: 'c_demo00000001', name: '百香果', builtin: false, status: 'ACTIVE', sort_order: 100, version: 1, field_count: 2, has_cold_rule: false })
  rows.push({ crop_code: 'c_demo00000002', name: '火龙果', builtin: false, status: 'DISABLED', sort_order: 100, version: 2, field_count: 0, has_cold_rule: false })
  const replays = new Map<string, unknown>()
  let serial = 3
  const find = (code: string) => { const row = rows.find(item => item.crop_code === code); if (!row) throw fail('RESOURCE_NOT_FOUND', 404); return row }
  const nameOf = (value: unknown) => { const name = String(value ?? '').trim(); if (!name || name.length > 20) throw fail('VALIDATION_FAILED', 422); return name }
  const taken = (name: string, except?: Crop) => rows.some(item => item !== except && item.name.trim() === name)
  const apply = (path: string, method: CropWriteMethod, payload: Record<string, unknown>): unknown => {
    if (method === 'POST' && path === '/crops') {
      const name = nameOf(payload.name)
      if (taken(name)) throw fail('CROP_NAME_TAKEN', 409)
      const row: Crop = { crop_code: `c_demo${String(serial++).padStart(8, '0')}`, name, builtin: false, status: 'ACTIVE', sort_order: 100, version: 1, field_count: 0, has_cold_rule: false }
      rows.push(row)
      return { ...row }
    }
    const m = path.match(/^\/crops\/([^/]+)(\/delete)?$/)
    if (!m) throw fail('RESOURCE_NOT_FOUND', 404)
    const row = find(decodeURIComponent(m[1]))
    if (row.version !== payload.expected_version) throw fail('VERSION_CONFLICT', 409)
    if (m[2]) {
      if (row.builtin) throw fail('CROP_BUILTIN', 409)
      if (row.field_count > 0) throw fail('CROP_IN_USE', 409)
      rows.splice(rows.indexOf(row), 1)
      return { crop_code: row.crop_code, deleted: true }
    }
    if (payload.name !== undefined) {
      if (row.builtin) throw fail('CROP_BUILTIN', 409)
      const name = nameOf(payload.name)
      if (taken(name, row)) throw fail('CROP_NAME_TAKEN', 409)
      row.name = name
    }
    if (payload.status === 'ACTIVE' || payload.status === 'DISABLED') row.status = payload.status
    row.version += 1
    return { ...row }
  }
  return {
    async read<T>(path: string) {
      if (path === '/crops') return { items: [...rows].sort((a, b) => a.sort_order - b.sort_order || a.name.localeCompare(b.name, 'zh')).map(row => ({ ...row })) } as T
      throw fail('RESOURCE_NOT_FOUND', 404)
    },
    async write<T>(path: string, method: CropWriteMethod, payload: Record<string, unknown>, key: string) {
      const replayKey = `${method} ${path}|${key}`
      if (replays.has(replayKey)) return structuredClone(replays.get(replayKey)) as T
      const result = apply(path, method, payload)
      replays.set(replayKey, result)
      return structuredClone(result) as T
    },
  }
}
const demoCropsTransport = createDemoCropsTransport()
