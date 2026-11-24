// 职责设置 / 个人调整：接口形状（设计稿 Task 4 Interfaces）、演示用假数据与内置的职责默认表都集中在这个文件，
// 后端接好后只需核对这里。
//   GET  /api/iot/admin/v1/permission-items                         权限清单（任何登录者可读）
//   GET  /api/iot/admin/v1/role-definitions                         8 个职责与各自默认项
//   PUT  /api/iot/admin/v1/role-definitions/{role_code}             改默认与名称 / 说明（只平台；Idempotency-Key + expected_version；name / who / device 可选）
//   GET  /api/iot/admin/v1/role-definitions/{role_code}/events?limit=20   修改记录（只平台）
//   POST /api/iot/admin/v1/role-definitions/{role_code}/preview     同上，只算影响范围不写入
//   GET/PUT /api/iot/farm/v1/organizations/{org}/members/{membership_id}/adjustments   个人调整（公司超级管理员 / 进入公司的平台）
import { useEffect, useState } from 'react'
import { adminApi } from '../api'
import type { FarmClient } from '../api/farm'
import { submit } from '../pondBoard/api'

export type RoleCode = 'COMPANY_ADMIN' | 'MANAGER' | 'TECHNICIAN' | 'FARMER' | 'WAREHOUSE' | 'EQUIPMENT' | 'OBSERVER' | 'SCREEN_VIEWER'
export type Tier = 'd' | 'a' | 'o'

export interface PermissionCategory { id: number; name: string; icon: string }
export interface PermissionItem {
  key: string
  category: number
  label: string
  tier: Tier
  /** 背后的码与另一项完全相同（或被它包含）：不单独开关，跟随那一项。后端可不返回，前端有兜底表。 */
  follows?: string
}
export interface PermissionCatalog { categories: PermissionCategory[]; items: PermissionItem[] }

export interface RoleDefinition {
  role_code: RoleCode
  name: string
  who: string
  device: string
  editable: boolean
  version: number
  item_keys: string[]
  people_count: number
  company_count: number
}
/** 职责名称与两行说明（现实里是谁 / 主要用）；只带改了的字段。 */
export interface RoleInfo { name?: string; who?: string; device?: string }
export const ROLE_INFO_FIELDS = ['name', 'who', 'device'] as const
export const ROLE_INFO_LIMITS: Record<keyof RoleInfo, number> = { name: 32, who: 128, device: 64 }
/** 修改记录一条：added / removed 是项名；改名时带 renamed。 */
export interface RoleChangeEvent { at: string; actor_name: string; added: string[]; removed: string[]; renamed?: { from: string; to: string } }
export interface RoleChangeResult { version: number; added: string[]; removed: string[]; people_count: number; company_count: number }

export interface AdjustmentItem { key: string; on: boolean; by_role: boolean; adjusted: boolean }
export interface MemberAdjustments { role_code: string; items: AdjustmentItem[]; version: number }

export const TIER_LABELS: Record<Tier, string> = { d: '日常', a: '进阶', o: '运维' }
export const ROLE_ORDER: readonly RoleCode[] = ['COMPANY_ADMIN', 'MANAGER', 'TECHNICIAN', 'FARMER', 'WAREHOUSE', 'EQUIPMENT', 'OBSERVER', 'SCREEN_VIEWER']
/** 改职责、通过申请时可选的职责（公司超级管理员只能在“公司”里设置）。 */
export const SELECTABLE_ROLES: readonly RoleCode[] = ROLE_ORDER.filter(code => code !== 'COMPANY_ADMIN')
export const ROLE_LABELS: Record<RoleCode, string> = {
  COMPANY_ADMIN: '公司超级管理员', MANAGER: '场长', TECHNICIAN: '技术员', FARMER: '养殖员', WAREHOUSE: '仓管员', EQUIPMENT: '设备员', OBSERVER: '只看', SCREEN_VIEWER: '只看大屏',
}
/** 固定职责：不能改默认项。公司超级管理员恒为全部功能；只看大屏恒为只能看大屏。 */
export const LOCKED_ROLE_NOTES: Partial<Record<RoleCode, string>> = {
  COMPANY_ADMIN: '公司超级管理员恒为本公司全部功能，这里不能修改。', SCREEN_VIEWER: '固定：只能看大屏',
}
export const isLockedRole = (code: string): code is RoleCode => code in LOCKED_ROLE_NOTES
/** 显示用职责名；旧数据里的照片管理员已并入养殖员。 */
export function roleLabel(code: string | null | undefined): string {
  if (code === 'PHOTO_MANAGER') return ROLE_LABELS.FARMER
  return code && code in ROLE_LABELS ? ROLE_LABELS[code as RoleCode] : '成员'
}
export const isRoleCode = (code: unknown): code is RoleCode => typeof code === 'string' && (ROLE_ORDER as readonly string[]).includes(code)

/* ———————— 内置清单：与 src/huahai_iot_farm/permission_items.py 一致（接口不可用时的兜底与演示数据） ———————— */

export const BUILTIN_CATALOG: PermissionCatalog = {
  categories: [
    { id: 1, name: '查看', icon: 'eye' }, { id: 2, name: '日常养殖记录', icon: 'notebook' }, { id: 3, name: '生产决定', icon: 'fish' },
    { id: 4, name: '记录管理', icon: 'check' }, { id: 5, name: '预警', icon: 'bell' }, { id: 6, name: '检测与报告', icon: 'report' },
    { id: 7, name: '仓库饲料', icon: 'warehouse' }, { id: 8, name: '基地与塘', icon: 'pond' }, { id: 9, name: '养殖配置（全公司共用）', icon: 'settings' },
    { id: 10, name: '设备', icon: 'device' }, { id: 11, name: '设备运维', icon: 'tool' }, { id: 12, name: '数据与大屏', icon: 'screen' },
    { id: 13, name: '系统与建议', icon: 'shield' },
  ],
  items: ([
    ['view_readings', 1, '看读数和曲线', 'd'], ['view_alerts', 1, '看预警', 'd'], ['view_screen', 1, '看大屏', 'd'], ['view_records', 1, '看养殖记录', 'd'],
    ['view_reports', 1, '看报告和检测资料', 'd'], ['view_advice', 1, '看建议、知识库和天气', 'd'], ['view_devices', 1, '看设备状态', 'd'], ['view_stock', 1, '看仓库库存', 'd'],
    ['feed', 2, '喂料', 'd'], ['mortality', 2, '记死鱼', 'd'], ['observation', 2, '记观察', 'd'], ['photo_upload', 2, '拍照上传', 'd'], ['ai_counting', 2, 'AI 点数', 'd'], ['pdf_documents', 2, '整理 PDF 资料', 'd'],
    ['stock', 3, '放苗（含期初建账）', 'd'], ['supplement', 3, '补苗', 'd'], ['transfer_pond', 3, '转塘', 'd'], ['harvest', 3, '捕捞', 'd'], ['close_cycle', 3, '结束本轮', 'd'],
    ['daily_review', 4, '每日确认', 'd'], ['correct_record', 4, '更正记录', 'd'], ['void_record', 4, '撤销记录', 'd'], ['correct_photo', 4, '更正照片归属', 'd'], ['void_photo', 4, '撤销照片', 'd'],
    ['handle_alert', 5, '处理预警（认领、处理、备注）', 'd'], ['alert_settings', 5, '改提醒设置', 'd'], ['alert_rules', 5, '公司预警规则', 'a'], ['alert_baselines', 5, '塘口固定基线', 'a'],
    ['alert_points', 5, '测点水层与深度', 'a'], ['alert_simulation', 5, '预警方案试算', 'a'], ['weather_settings', 5, '基地天气设置', 'a'], ['species_standards', 5, '鱼种阶段标准', 'a'],
    ['lab_upload', 6, '上传检测资料', 'd'], ['report_generate', 6, '生成报告', 'd'], ['report_download', 6, '下载报告', 'd'], ['report_standards', 6, '报告标准依据', 'a'],
    ['lab_recognition', 6, '配置图片识别', 'a'], ['inspection', 6, '检验（新建、完成）', 'a'],
    ['purchase', 7, '采购入库', 'd'], ['warehouse_transfer', 7, '调拨', 'd'], ['issue', 7, '领料', 'd'], ['return_material', 7, '退料', 'd'], ['allocate_to_pond', 7, '分料到塘', 'd'], ['feed_reconcile', 7, '饲料核销', 'd'],
    ['pond_edit', 8, '建和改塘', 'd'], ['group_edit', 8, '建和改管理组', 'd'], ['pond_move_group', 8, '调整塘所属的组', 'd'], ['station_settings', 8, '基地设置', 'd'],
    ['pond_maps', 8, '上传和核对塘图', 'd'], ['pond_code_correct', 8, '更正塘号', 'd'], ['pond_geometry', 8, '维护塘的地理范围', 'a'], ['point_binding', 8, '绑定测点', 'a'],
    ['species', 9, '物种', 'd'], ['templates', 9, '模板', 'd'], ['formulas', 9, '参考公式', 'a'], ['overview_metrics', 9, '首页重点指标', 'a'],
    ['repair', 10, '报修', 'd'], ['add_box', 10, '加盒子', 'd'], ['add_probe', 10, '加探头与接入新传感器', 'd'], ['box_move', 10, '盒子换塘与处理报修单', 'd'],
    ['probe_move', 10, '探头换盒', 'd'], ['probe_confirm', 10, '确认实物探头', 'd'], ['device_correct', 10, '更正或撤销设备登记', 'd'],
    ['gateway_config', 11, '网关与采集配置', 'o'], ['gateway_activate', 11, '网关启用和撤销', 'o'], ['gateway_credentials', 11, '轮换网关凭据', 'o'], ['sensor_calibrate', 11, '传感器标定', 'o'],
    ['control_relation', 11, '暂停或重新确认控制关系', 'a'], ['smart_feeding', 11, '智能饲喂', 'a'],
    ['telemetry_correct', 12, '遥测更正', 'o'], ['ingest_messages', 12, '查看接入消息与拒绝', 'o'], ['screen_configure', 12, '大屏配置', 'o'], ['screen_publish', 12, '大屏发布', 'o'], ['screen_templates', 12, '大屏模板', 'o'],
    ['system_health', 13, '系统健康', 'o'], ['security_events', 13, '系统安全事件', 'o'], ['ai_advice', 13, 'AI 建议', 'o'],
  ] as Array<[string, number, string, Tier]>).map(([key, category, label, tier]) => ({ key, category, label, tier })),
}

/** “查看接入消息与拒绝”背后只有 telemetry:read，与“看读数和曲线”相同：个人调整里跟随它，不单独开关。 */
export const BUILTIN_FOLLOWS: Readonly<Record<string, string>> = { ingest_messages: 'view_readings' }
export const followedBy = (item: PermissionItem): string | undefined => item.follows ?? BUILTIN_FOLLOWS[item.key]

const keysOf = (category: number, tier?: Tier) => BUILTIN_CATALOG.items.filter(item => item.category === category && (!tier || item.tier === tier)).map(item => item.key)
const VIEW = keysOf(1)
/** §5.3 初始职责默认（“恢复默认”回到这张表）。 */
export const FACTORY_ROLE_ITEMS: Readonly<Record<RoleCode, readonly string[]>> = {
  COMPANY_ADMIN: BUILTIN_CATALOG.items.map(item => item.key),
  MANAGER: [...VIEW, ...keysOf(2), ...keysOf(3), ...keysOf(4), ...keysOf(5, 'd'), ...keysOf(6, 'd'), ...keysOf(8, 'd'), 'repair'],
  TECHNICIAN: [...VIEW, 'mortality', 'observation', 'photo_upload', ...keysOf(5, 'd'), ...keysOf(6, 'd'), 'repair'],
  FARMER: [...VIEW, 'feed', 'mortality', 'observation', 'photo_upload', 'handle_alert', 'repair'],
  WAREHOUSE: [...VIEW, ...keysOf(7), 'repair'],
  EQUIPMENT: [...VIEW, ...keysOf(10)],
  OBSERVER: [...VIEW],
  SCREEN_VIEWER: ['view_screen'],
}
const ROLE_TEXT: Record<RoleCode, [string, string]> = {
  COMPANY_ADMIN: ['老板、总经理（可多位，至少一位）', '电脑 + 手机'], MANAGER: ['基地负责人、生产主管', '电脑 + 手机'], TECHNICIAN: ['水质员、病害技术员', '手机为主'],
  FARMER: ['塘头工、投喂工', '手机'], WAREHOUSE: ['饲料和物资管理', '手机 + 电脑'], EQUIPMENT: ['电工、设备运维', '手机 + 电脑'], OBSERVER: ['财务、来访领导、合作方', '大屏或手机'],
  SCREEN_VIEWER: ['只看大屏的来访者、办公室值班', '大屏'],
}
export const BUILTIN_ROLES: RoleDefinition[] = ROLE_ORDER.map(code => ({
  role_code: code, name: ROLE_LABELS[code], who: ROLE_TEXT[code][0], device: ROLE_TEXT[code][1], editable: !isLockedRole(code),
  version: 1, item_keys: [...FACTORY_ROLE_ITEMS[code]], people_count: 0, company_count: 0,
}))

/* ———————— 传输层：默认走 adminApi；本机样张可换成演示实现 ———————— */

export interface RolesTransport {
  read<T>(path: string): Promise<T>
  write<T>(path: string, method: 'POST' | 'PUT', payload: Record<string, unknown>, idempotencyKey: string): Promise<T>
}
export const adminRolesTransport: RolesTransport = {
  read: path => adminApi.read(path),
  write: (path, method, payload, idempotencyKey) => adminApi.mutate(path, method, payload, { idempotencyKey }),
}
let transport: RolesTransport | null = null
/** 本机样张 / 测试：换成别的实现；传 null 恢复默认。 */
export function setRolesTransport(next: RolesTransport | null) { transport = next }
const current = () => transport ?? (adminApi.mode === 'demo' ? demoRolesTransport : adminRolesTransport)

/** 演示模式与本机样张用的内存实现：同一 Idempotency-Key 重放第一次结果；版本旧时 409。 */
export function createDemoRolesTransport(): RolesTransport {
  const demoCounts: Record<RoleCode, [number, number]> = { COMPANY_ADMIN: [3, 5], MANAGER: [3, 9], TECHNICIAN: [2, 6], FARMER: [3, 42], WAREHOUSE: [2, 4], EQUIPMENT: [2, 3], OBSERVER: [1, 7], SCREEN_VIEWER: [1, 2] }
  const roles = new Map(BUILTIN_ROLES.map(role => [role.role_code, { ...role, item_keys: [...role.item_keys], company_count: demoCounts[role.role_code][0], people_count: demoCounts[role.role_code][1] }]))
  const replays = new Map<string, unknown>()
  const events = new Map<string, RoleChangeEvent[]>()
  const labelOf = (key: string) => BUILTIN_CATALOG.items.find(item => item.key === key)?.label ?? key
  const fail = (code: string, message: string, status: number) => Object.assign(new Error(message), { reasonCode: code, status })
  const change = (code: string, payload: Record<string, unknown>, write: boolean): RoleChangeResult => {
    const role = roles.get(code as RoleCode)
    if (!role) throw fail('ROLE_NOT_FOUND', '没有这个职责。', 404)
    if (!role.editable) throw fail('ROLE_NOT_EDITABLE', '公司超级管理员恒为本公司全部功能，不能修改。', 409)
    if (payload.expected_version !== role.version) throw fail('VERSION_CONFLICT', '这个职责刚被别人改过。', 409)
    const next = Array.isArray(payload.item_keys) ? payload.item_keys.map(String) : []
    const added = next.filter(key => !role.item_keys.includes(key)), removed = role.item_keys.filter(key => !next.includes(key))
    if (write) {
      const rename = typeof payload.name === 'string' && payload.name !== role.name ? { from: role.name, to: payload.name } : undefined
      for (const field of ROLE_INFO_FIELDS) if (typeof payload[field] === 'string') role[field] = payload[field] as string
      role.item_keys = [...next]; role.version += 1
      const event: RoleChangeEvent = { at: new Date().toISOString(), actor_name: '平台超级管理员', added: added.map(labelOf), removed: removed.map(labelOf), ...(rename ? { renamed: rename } : {}) }
      events.set(code, [event, ...(events.get(code) ?? [])])
    }
    return { version: write ? role.version : role.version, added, removed, people_count: role.people_count, company_count: role.company_count }
  }
  return {
    async read<T>(path: string) {
      if (path === '/permission-items') return structuredClone(BUILTIN_CATALOG) as T
      if (path === '/role-definitions') return { items: [...roles.values()].map(role => structuredClone(role)) } as T
      const history = path.match(/^\/role-definitions\/([A-Z_]+)\/events/)
      if (history) return { items: structuredClone(events.get(history[1]) ?? []) } as T
      throw new Error('DEMO_READ_UNAVAILABLE')
    },
    async write<T>(path: string, method: 'POST' | 'PUT', payload: Record<string, unknown>, key: string) {
      const preview = path.match(/^\/role-definitions\/([A-Z_]+)\/preview$/)
      if (method === 'POST' && preview) return change(preview[1], payload, false) as T
      const save = path.match(/^\/role-definitions\/([A-Z_]+)$/)
      if (method === 'PUT' && save) {
        const replayKey = `${path}|${key}`
        if (replays.has(replayKey)) return structuredClone(replays.get(replayKey)) as T
        const result = change(save[1], payload, true)
        replays.set(replayKey, result)
        return structuredClone(result) as T
      }
      throw new Error('DEMO_WRITE_DISABLED')
    },
  }
}
/** 演示模式（VITE_ADMIN_MODE=demo）共用的一份内存数据。 */
export const demoRolesTransport = createDemoRolesTransport()

/* ———————— 接口 ———————— */

const rolePath = (code: string) => `/role-definitions/${encodeURIComponent(code)}`
const isCatalog = (value: unknown): value is PermissionCatalog => Boolean(value && typeof value === 'object'
  && Array.isArray((value as PermissionCatalog).categories) && Array.isArray((value as PermissionCatalog).items)
  && (value as PermissionCatalog).items.every(item => item && typeof item.key === 'string' && typeof item.label === 'string' && typeof item.category === 'number'))
const isRoleList = (value: unknown): value is { items: RoleDefinition[] } => Boolean(value && typeof value === 'object'
  && Array.isArray((value as { items?: unknown }).items)
  && (value as { items: RoleDefinition[] }).items.length > 0
  && (value as { items: RoleDefinition[] }).items.every(role => role && typeof role.role_code === 'string' && Array.isArray(role.item_keys)))

export const rolesApi = {
  async permissionItems(): Promise<PermissionCatalog> {
    const data = await current().read<PermissionCatalog>('/permission-items')
    if (!isCatalog(data)) throw new Error('ROLE_RESPONSE_INVALID')
    return data
  },
  async roleDefinitions(): Promise<RoleDefinition[]> {
    const data = await current().read<{ items: RoleDefinition[] }>('/role-definitions')
    if (!isRoleList(data)) throw new Error('ROLE_RESPONSE_INVALID')
    return [...data.items].sort((a, b) => ROLE_ORDER.indexOf(a.role_code) - ROLE_ORDER.indexOf(b.role_code))
  },
  preview: (code: RoleCode, itemKeys: string[], expectedVersion: number) =>
    current().write<RoleChangeResult>(`${rolePath(code)}/preview`, 'POST', { item_keys: itemKeys, expected_version: expectedVersion }, newKey()),
  /** 改职责默认（可同时改名称 / 说明）；结果不确定时用同一个 idempotencyKey 重试，服务端不会重复写。 */
  save: (code: RoleCode, itemKeys: string[], expectedVersion: number, idempotencyKey: string, info: RoleInfo = {}) =>
    current().write<RoleChangeResult>(rolePath(code), 'PUT', { item_keys: itemKeys, expected_version: expectedVersion, ...info }, idempotencyKey),
  /** 修改记录（新的在前）。 */
  async events(code: RoleCode, limit = 20): Promise<RoleChangeEvent[]> {
    const data = await current().read<{ items?: unknown }>(`${rolePath(code)}/events?limit=${limit}`)
    if (!data || !Array.isArray(data.items)) throw new Error('ROLE_RESPONSE_INVALID')
    return (data.items as RoleChangeEvent[]).filter(event => event && typeof event.at === 'string')
      .map(event => ({ ...event, added: Array.isArray(event.added) ? event.added : [], removed: Array.isArray(event.removed) ? event.removed : [] }))
  },
  adjustments: (client: FarmClient, org: string, membershipId: string) =>
    client.request<MemberAdjustments>(client.organizationPath(org, `/members/${encodeURIComponent(membershipId)}/adjustments`)),
  /** adjust：与职责默认不同的全部项（整体替换）；空对象 = 全部恢复按职责。 */
  saveAdjustments: (client: FarmClient, org: string, membershipId: string, adjust: Record<string, boolean>, expectedVersion: number) =>
    submit<MemberAdjustments>(client, client.organizationPath(org, `/members/${encodeURIComponent(membershipId)}/adjustments`), { adjust, expected_version: expectedVersion }, 'PUT'),
}

export function newKey() {
  return typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function' ? crypto.randomUUID() : `roles-${Date.now()}-${Math.random().toString(36).slice(2)}`
}

/**
 * 读权限清单与职责默认；读不到时用内置表（选职责时的“能做 / 不能做”仍可显示）。
 * platform=false（已知不是平台超管，如人员页里的公司超管 / 场长）：不碰平台专属的 /admin/v1/role-definitions
 * （只会 403、白占读队列拖慢名单），直接读农事侧的只读职责；platform 不传时保持原来的“先平台、再农事”。
 * roles=false：只要权限清单（如“个人调整”抽屉），不读职责。
 */
export function useRoleCatalog(client?: FarmClient, { platform, roles: withRoles = true }: { platform?: boolean; roles?: boolean } = {}) {
  const [state, setState] = useState<{ catalog: PermissionCatalog; roles: RoleDefinition[] }>({ catalog: BUILTIN_CATALOG, roles: BUILTIN_ROLES })
  useEffect(() => {
    let alive = true
    const fromFarm = async () => {
      if (!client) throw new Error('ROLE_DEFINITIONS_UNAVAILABLE')
      const data = await client.request<{ items: RoleDefinition[] }>('/role-definitions')
      if (!isRoleList(data)) throw new Error('ROLE_RESPONSE_INVALID')
      return data.items
    }
    const roles = !withRoles ? Promise.reject(new Error('ROLES_NOT_REQUESTED'))
      : platform === false ? fromFarm() : rolesApi.roleDefinitions().catch(fromFarm)
    void Promise.allSettled([rolesApi.permissionItems(), roles]).then(([catalog, list]) => {
      if (!alive) return
      setState(prior => ({ catalog: catalog.status === 'fulfilled' ? catalog.value : prior.catalog, roles: list.status === 'fulfilled' ? list.value : prior.roles }))
    })
    return () => { alive = false }
  }, [client, platform, withRoles])
  return state
}
