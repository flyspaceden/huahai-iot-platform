// 平台开关：接口形状（计划 PLATFORM_DRUG_DETAIL_SWITCH_PLAN_20261128 Global Constraints）与演示实现集中在这里。
//   GET /api/iot/admin/v1/platform-settings                               当前开关 + 最近 20 条修改记录（只平台超管）
//   PUT /api/iot/admin/v1/platform-settings/pathogen-drug-detail          { enabled, expected_version, reason }（CSRF + Idempotency-Key）
// 两个接口都返回 { items: [...], events: [...] }。
import { adminApi } from '../api'

export type PlatformSettingKey = 'pathogen_drug_detail'
export interface PlatformSetting { key: string; enabled: boolean; version: number; updated_at: string | null; updated_by_name: string | null }
export interface PlatformSettingEvent { enabled_from: boolean; enabled_to: boolean; version: number; reason: string; actor_name: string | null; created_at: string }
export interface PlatformSettings { items: PlatformSetting[]; events: PlatformSettingEvent[] }

export const REASON_MAX = 200
export const DRUG_DETAIL_KEY: PlatformSettingKey = 'pathogen_drug_detail'
const settingPath: Record<PlatformSettingKey, string> = { pathogen_drug_detail: '/platform-settings/pathogen-drug-detail' }

/* ———————— 传输层：默认走 adminApi；演示模式 / 本机样张用内存实现 ———————— */

export interface PlatformSettingsTransport {
  read<T>(path: string): Promise<T>
  write<T>(path: string, method: 'PUT', payload: Record<string, unknown>, idempotencyKey: string): Promise<T>
}
export const adminPlatformSettingsTransport: PlatformSettingsTransport = {
  read: path => adminApi.read(path),
  write: (path, method, payload, idempotencyKey) => adminApi.mutate(path, method, payload, { idempotencyKey }),
}
let transport: PlatformSettingsTransport | null = null
/** 本机样张 / 测试：换成别的实现；传 null 恢复默认。 */
export function setPlatformSettingsTransport(next: PlatformSettingsTransport | null) { transport = next }
const current = () => transport ?? (adminApi.mode === 'demo' ? demoPlatformSettingsTransport : adminPlatformSettingsTransport)

/** 演示实现：同一 Idempotency-Key 重放第一次结果；版本不对 409 VERSION_CONFLICT；值没变 SETTING_UNCHANGED。 */
export function createDemoPlatformSettingsTransport(): PlatformSettingsTransport {
  const setting: PlatformSetting = { key: DRUG_DETAIL_KEY, enabled: false, version: 1, updated_at: null, updated_by_name: null }
  const events: PlatformSettingEvent[] = []
  const replays = new Map<string, unknown>()
  const fail = (reasonCode: string, status: number) => Object.assign(new Error(reasonCode), { reasonCode, status })
  const snapshot = (): PlatformSettings => structuredClone({ items: [setting], events: events.slice(0, 20) })
  return {
    async read<T>(path: string) {
      if (path === '/platform-settings') return snapshot() as T
      throw new Error('DEMO_READ_UNAVAILABLE')
    },
    async write<T>(path: string, method: 'PUT', payload: Record<string, unknown>, key: string) {
      if (method !== 'PUT' || path !== settingPath.pathogen_drug_detail) throw new Error('DEMO_WRITE_DISABLED')
      const replayKey = `${path}|${key}`
      if (replays.has(replayKey)) return structuredClone(replays.get(replayKey)) as T
      const reason = typeof payload.reason === 'string' ? payload.reason.trim() : ''
      if (typeof payload.enabled !== 'boolean' || !reason || reason.length > REASON_MAX) throw fail('VALIDATION_FAILED', 422)
      if (payload.expected_version !== setting.version) throw fail('VERSION_CONFLICT', 409)
      if (payload.enabled === setting.enabled) throw fail('SETTING_UNCHANGED', 409)
      const at = new Date().toISOString()
      events.unshift({ enabled_from: setting.enabled, enabled_to: payload.enabled, version: setting.version + 1, reason, actor_name: '平台超级管理员', created_at: at })
      Object.assign(setting, { enabled: payload.enabled, version: setting.version + 1, updated_at: at, updated_by_name: '平台超级管理员' })
      const result = snapshot()
      replays.set(replayKey, result)
      return structuredClone(result) as T
    },
  }
}
/** 演示模式（VITE_ADMIN_MODE=demo）共用的一份内存数据。 */
export const demoPlatformSettingsTransport = createDemoPlatformSettingsTransport()

/* ———————— 接口 ———————— */

const isSettings = (value: unknown): value is PlatformSettings => Boolean(value && typeof value === 'object'
  && Array.isArray((value as PlatformSettings).items) && Array.isArray((value as PlatformSettings).events)
  && (value as PlatformSettings).items.every(item => item && typeof item.key === 'string' && typeof item.enabled === 'boolean' && typeof item.version === 'number'))

function checked(data: unknown): PlatformSettings {
  if (!isSettings(data)) throw new Error('PLATFORM_SETTINGS_RESPONSE_INVALID')
  return { items: data.items, events: data.events.filter(event => event && typeof event.enabled_to === 'boolean') }
}

export const platformSettingsApi = {
  async get(): Promise<PlatformSettings> {
    return checked(await current().read<unknown>('/platform-settings'))
  },
  /** 切换开关；结果不确定时用同一个 idempotencyKey 重试，服务端不会重复记。 */
  async set(key: PlatformSettingKey, enabled: boolean, expectedVersion: number, reason: string, idempotencyKey: string): Promise<PlatformSettings> {
    return checked(await current().write<unknown>(settingPath[key], 'PUT', { enabled, expected_version: expectedVersion, reason }, idempotencyKey))
  },
}

export function newKey() {
  return typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function' ? crypto.randomUUID() : `platform-${Date.now()}-${Math.random().toString(36).slice(2)}`
}
