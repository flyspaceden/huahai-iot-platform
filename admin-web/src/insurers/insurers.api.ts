// 保险公司查看授权（第 1 期）：接口形状、演示数据与错误文字集中在这个文件，后端接好后只需核对这里。
// 平台后台前缀 /api/iot/admin/v1，全部只给平台超级管理员；写操作带 Idempotency-Key。
//   GET   /insurers/catalog                              九类数据与四套权限包
//   GET   /insurers                                      保险公司列表
//   POST  /insurers                                      新建 {name, note?}
//   PATCH /insurers/{insurer_id}                         改名称 / 备注 / 状态 {…, expected_version}
//   GET   /insurers/{insurer_id}/members                 人员
//   POST  /insurers/{insurer_id}/members                 添加 {display_name, phone}
//   PATCH /insurers/{insurer_id}/members/{member_id}     改姓名 / 停用 / 恢复 {display_name?, status?}
//   POST  /insurers/{insurer_id}/members/{member_id}/unbind-wechat   解除微信绑定 {}（第 2 期）
//   GET   /insurers/{insurer_id}/grants                  授权
//   POST  /insurers/{insurer_id}/grants                  新建授权（授权请求体）
//   PATCH /insurers/{insurer_id}/grants/{grant_id}       整条替换（授权请求体 + expected_version）
//   POST  /insurers/{insurer_id}/grants/{grant_id}/revoke   收回 {expected_version}
//   GET   /insurers/{insurer_id}/unit-matrix             按塘看
//   GET   /insurers/grant-options?organization_id=       某家养殖公司可选的基地和塘
//   GET   /organizations                                 现有公司列表（只用水产养殖、在用的）
//   GET   /insurers/{insurer_id}/display-accounts                 大屏幕账号（第 5 期）
//   POST  /insurers/{insurer_id}/display-accounts                 新建 {name, login_name, password}
//   PATCH /insurers/{insurer_id}/display-accounts/{id}            改名 / 停用 / 恢复 {name?, status?, expected_version}
//   POST  /insurers/{insurer_id}/display-accounts/{id}/password   重设密码 {password}
//   GET   /insurers/{insurer_id}/ai-reports                        AI 分析报告：各授权的保险期与各期报告
//   PUT   /insurers/{insurer_id}/grants/{grant_id}/insured-period  设保险期 {insured_from, insured_until}
//   POST  /insurers/{insurer_id}/ai-reports/{report_id}/regenerate 重新生成 {}
//   PUT   /insurers/{insurer_id}/camera-access                     摄像头照片总开关 {enabled, expected_version, reason}（迁移 148）
import { adminApi } from '../api'
import { byName } from './model'

export type CategoryCode = 'PROFILE' | 'READINGS' | 'DEVICES' | 'ALERTS' | 'AI' | 'RECORDS' | 'PHOTOS' | 'CAMERA' | 'DOCUMENTS' | 'WEATHER'
export type ScopeMode = 'STATIONS' | 'UNITS'
export type GrantState = 'PENDING' | 'ACTIVE' | 'EXPIRED' | 'REVOKED'

export interface Insurer {
  insurer_id: string
  name: string
  status: 'ACTIVE' | 'SUSPENDED'
  note: string | null
  version: number
  member_count: number
  grant_count: number
  unit_count: number
  next_expiry: string | null
  /** 与 next_expiry 同一条授权的剩余天数（算法同 Grant.expires_in_days）；没有生效中的授权时为 null。 */
  next_expiry_in_days: number | null
  /** 摄像头照片总开关：开着时这家保险公司在所有有效授权的地块上都能看摄像头照片（塘不适用）。 */
  camera_enabled: boolean
  /** 总开关的版本；没有开关记录时为 0。 */
  camera_version: number
}
/** 改总开关的请求体（原因 1–200 字）与返回。 */
export interface CameraAccessBody { enabled: boolean; expected_version: number; reason: string }
export interface CameraAccess { insurer_id: string; enabled: boolean; version: number; updated_at: string | null }
/** 原因的字数上限（同后端）。 */
export const CAMERA_REASON_MAX = 200
/** 保险公司的大屏幕账号：办公室长期挂着的屏幕用账号密码登录，看到的和这家保险公司的人一样。 */
export interface DisplayAccount {
  display_account_id: string
  insurer_id: string
  name: string
  login_name: string
  status: 'ACTIVE' | 'SUSPENDED'
  last_login_at: string | null
  version: number
}
export interface Member {
  insurer_member_id: string
  user_id: string
  display_name: string
  /** 11 位，不带 +86。 */
  phone: string
  status: 'ACTIVE' | 'SUSPENDED'
  wechat_bound: boolean
  /** 本人在小程序里设的预警提醒开关；后台只显示，不能替人开关。 */
  alert_push: boolean
  /** 是否已绑定服务号（能收服务号提醒）。 */
  oa_bound: boolean
}
export interface GrantUnit { unit_id: string; name: string; unit_type: string; station_id: string; station_name: string }
export interface Grant {
  grant_id: string
  organization: { id: string; name: string }
  scope: { mode: ScopeMode; stations: Array<{ station_id: string; name: string }>; units: GrantUnit[] }
  categories: string[]
  /** 界面上的开始日 / 结束日（含当天），YYYY-MM-DD。 */
  valid_from: string
  valid_until: string
  state: GrantState
  expires_in_days: number | null
  note: string | null
  version: number
}
export interface MatrixGroup {
  organization: { id: string; name: string }
  station: { station_id: string; name: string }
  units: Array<{ unit_id: string; name: string; unit_type: string; active: string[]; pending: string[]; valid_until: string }>
}
export interface GrantOptions {
  organization: { id: string; name: string }
  stations: Array<{ station_id: string; name: string; units: Array<{ unit_id: string; name: string; code: string; unit_type: string }> }>
}
export interface Catalog {
  categories: Array<{ code: string; label: string; hint: string; required: boolean }>
  presets: Array<{ code: string; label: string; use: string; categories: string[] }>
}
/** 新建 / 修改授权的请求体。 */
export interface GrantBody {
  organization_id: string
  scope: { mode: ScopeMode; station_ids: string[]; unit_ids: string[] }
  categories: string[]
  valid_from: string
  valid_until: string
  note: string
}
/** 授权里可选的养殖公司（GET /organizations 里水产养殖、在用的）。 */
export interface GrantableCompany { id: string; name: string }

/** AI 分析报告接口里的一条授权：保险期（YYYY-MM-DD，两头都含；没填时都是 null）。 */
export interface AiReportGrant {
  grant_id: string
  organization_name: string
  insured_from: string | null
  insured_until: string | null
  status: GrantState
  /** 授权的最后一天（含）。 */
  valid_until: string
}
export type AiReportKind = 'MONTH' | 'QUARTER' | 'YEAR'
export type AiReportState = 'PENDING' | 'READY' | 'EMPTY' | 'FAILED'
/** 一期报告（一条授权 × 一个基地 × 一期）。 */
export interface AiReport {
  report_id: string
  grant_id: string
  organization_name: string
  station_name: string
  kind: AiReportKind
  index: number
  period_start: string
  period_end: string
  state: AiReportState
  latest_version: number | null
  generated_at: string | null
  job_status: string | null
  job_error: string | null
  has_company_version: boolean
}
export interface AiReportList { grants: AiReportGrant[]; reports: AiReport[] }
export interface InsuredPeriodBody { insured_from: string; insured_until: string }
export interface InsuredPeriod extends InsuredPeriodBody { grant_id: string }

/* ———————— 内置清单：与后端 /insurers/catalog 一致（读不到时兜底，演示模式也用它） ———————— */

const BASIC = ['PROFILE', 'READINGS', 'DEVICES', 'WEATHER']
export const BUILTIN_CATALOG: Catalog = {
  categories: [
    { code: 'PROFILE', label: '基本档案', hint: '名称、面积、位置、品种（必选）', required: true },
    { code: 'READINGS', label: '读数和曲线', hint: '探头当前读数、历史曲线（塘口水质、地块土壤）', required: false },
    { code: 'DEVICES', label: '设备状态', hint: '盒子和探头是否在线', required: false },
    { code: 'ALERTS', label: '预警', hint: '预警内容和处理情况，并收到提醒', required: false },
    { code: 'AI', label: 'AI 分析和建议', hint: 'AI 水质分析、增氧建议', required: false },
    { code: 'RECORDS', label: '养殖记录', hint: '放苗、投喂、死亡、转塘、捕捞', required: false },
    { code: 'PHOTOS', label: '现场照片', hint: '农事照片', required: false },
    // 摄像头照片另收费：任何权限包（含“全部可看”）都不带；只对地块有效
    { code: 'CAMERA', label: '摄像头照片', hint: '地块摄像头定时拍的照片；也可由这家保险公司的总开关统一开通', required: false },
    { code: 'DOCUMENTS', label: '报告和检测资料', hint: '养殖报告、检测报告、资质证照、地块的土壤化验值', required: false },
    { code: 'WEATHER', label: '天气', hint: '塘或地块所在基地的天气和预报；基地有气象站时还有气象站实测', required: false },
  ],
  presets: [
    { code: 'BASIC', label: '基础监测', use: '只确认塘和地块在、数据正常', categories: BASIC },
    { code: 'UNDERWRITING', label: '承保核验', use: '保前验标', categories: [...BASIC, 'RECORDS', 'PHOTOS', 'DOCUMENTS'] },
    { code: 'RISK', label: '风险预警', use: '保险期内盯风险', categories: [...BASIC, 'ALERTS', 'AI'] },
    { code: 'ALL', label: '全部可看', use: '查勘定损', categories: ['PROFILE', 'READINGS', 'DEVICES', 'ALERTS', 'AI', 'RECORDS', 'PHOTOS', 'DOCUMENTS', 'WEATHER'] },
  ],
}

/* ———————— 错误文字（“错误码”表） ———————— */

const ERROR_TEXT: Record<string, string> = {
  ROLE_FORBIDDEN: '只有平台超级管理员可以操作',
  VALIDATION_FAILED: '填写的内容不完整或格式不对',
  RESOURCE_NOT_FOUND: '没有找到，可能已被删除',
  VERSION_CONFLICT: '内容已被别人修改，请刷新后再试',
  INSURER_NAME_TAKEN: '已经有同名的保险公司',
  COMPANY_NOT_GRANTABLE: '这家公司现在不能授权（已停用，或不是水产养殖公司）',
  GRANT_SCOPE_INVALID: '选的基地、塘或地块不属于这家公司，或已停用',
  PHONE_BELONGS_TO_FARM: '这个手机号已经是养殖公司的人，不能再加为保险公司的人',
  PHONE_BELONGS_TO_OTHER_INSURER: '这个手机号已经是另一家保险公司的人',
  PHONE_ACTIVE_HERE: '这个人已经在这家保险公司里',
  PHONE_BELONGS_TO_DISABLED: '这个手机号对应的人已被平台停用',
  PHONE_BELONGS_TO_INSURER: '这个手机号已经是保险公司的人',
  PHONE_NOT_ADDABLE: '这个手机号不能添加，请联系平台',
  LOGIN_NAME_TAKEN: '这个登录账号已经被占用',
  LOGIN_NAME_INVALID: '登录账号只能用 4–32 位小写字母、数字或下划线',
  PASSWORD_TOO_SHORT: '密码至少 8 位',
  PASSWORD_POLICY: '密码不能包含空格',
  INSURER_SUSPENDED: '这家保险公司已停用，先恢复保险公司',
  // 设保险期：授权已收回；重新生成：这一期正在生成
  CONFLICT: '现在不能这样操作，请刷新后再试',
}
const reasonCodeOf = (reason: unknown): string => {
  if (typeof reason === 'string') return reason
  const value = reason && typeof reason === 'object' ? reason as { reasonCode?: unknown; reason_code?: unknown } : null
  return typeof value?.reasonCode === 'string' ? value.reasonCode : typeof value?.reason_code === 'string' ? value.reason_code : ''
}
const statusOf = (reason: unknown): number => {
  const value = reason && typeof reason === 'object' ? (reason as { status?: unknown }).status : undefined
  return typeof value === 'number' ? value : 0
}
/** 保存结果是否不确定（网络断了、服务端 5xx）：这时应当用同一个 Idempotency-Key 重试。 */
export function insurerErrorUncertain(reason: unknown): boolean {
  const code = reasonCodeOf(reason), status = statusOf(reason)
  if (ERROR_TEXT[code]) return false
  return status === 0 || status >= 500 || /NETWORK|TIMEOUT|HTTP_5/.test(code)
}
/** 按错误码出中文；不在表里的按大类兜底。 */
export function insurerErrorText(reason: unknown): string {
  const code = reasonCodeOf(reason), status = statusOf(reason)
  if (ERROR_TEXT[code]) return `${ERROR_TEXT[code]}。`
  if (status === 401 || /AUTH|SESSION|HTTP_401/.test(code)) return '登录已过期，请重新登录后再试。'
  if (status === 403 || /FORBIDDEN|HTTP_403/.test(code)) return `${ERROR_TEXT.ROLE_FORBIDDEN}。`
  if (status === 404 || /NOT_FOUND|HTTP_404/.test(code)) return `${ERROR_TEXT.RESOURCE_NOT_FOUND}。`
  if (status === 409 || /CONFLICT|HTTP_409/.test(code)) return `${ERROR_TEXT.VERSION_CONFLICT}。`
  if (status === 422 || status === 400 || /VALIDATION|INVALID|HTTP_4(00|22)/.test(code)) return `${ERROR_TEXT.VALIDATION_FAILED}。`
  return '服务暂未连接，结果没有确认，请稍后再点一次（不会重复保存）。'
}

/* ———————— 传输层：默认走 adminApi；演示模式换成内存实现 ———————— */

export type WriteMethod = 'POST' | 'PATCH' | 'PUT'
export interface InsurersTransport {
  read<T>(path: string): Promise<T>
  /** 一页，连同下一页的游标（接口写在响应头里）；没有下一页为 null。 */
  readPage<T>(path: string): Promise<{ data: T; nextCursor: string | null }>
  write<T>(path: string, method: WriteMethod, payload: Record<string, unknown>, idempotencyKey: string): Promise<T>
}
export const adminInsurersTransport: InsurersTransport = {
  read: path => adminApi.read(path),
  readPage: path => adminApi.readPage(path),
  write: (path, method, payload, idempotencyKey) => adminApi.mutate(path, method, payload, { idempotencyKey }),
}
let transport: InsurersTransport | null = null
/** 本机样张 / 测试：换成别的实现；传 null 恢复默认。 */
export function setInsurersTransport(next: InsurersTransport | null) { transport = next }
const current = () => transport ?? (adminApi.mode === 'demo' ? demoInsurersTransport : adminInsurersTransport)

/* ———————— 演示数据（VITE_ADMIN_MODE=demo）：公司、塘、读数都是示例 ———————— */

interface DemoDisplay extends DisplayAccount { password: string }
interface DemoGrant { grant_id: string; insurer_id: string; body: GrantBody; revoked: boolean; version: number; insured?: InsuredPeriodBody | null }
const DAY = 86_400_000
/** 北京时间的今天（YYYY-MM-DD）。 */
export function beijingToday(now = Date.now()): string { return new Date(now + 8 * 3_600_000).toISOString().slice(0, 10) }
const dayNumber = (date: string) => Date.parse(`${date}T00:00:00Z`) / DAY

/** 演示与测试用的内存实现：同一 Idempotency-Key 重放第一次结果；版本旧时 409。 */
export function createDemoInsurersTransport(today: () => string = () => beijingToday()): InsurersTransport {
  const companies = [
    { organization_id: 'demo-hh', name: '华海公司', status: 'ACTIVE', business_type: 'AQUACULTURE' },
    { organization_id: 'demo-x', name: 'X 养殖公司', status: 'ACTIVE', business_type: 'AQUACULTURE' },
    { organization_id: 'demo-koi', name: '锦鲤园（不是水产养殖公司，不出现在授权里）', status: 'ACTIVE', business_type: 'KOI' },
  ]
  const P = 'POND', F = 'FIELD'
  const options: Record<string, GrantOptions> = {
    'demo-hh': { organization: { id: 'demo-hh', name: '华海公司' }, stations: [{ station_id: 'yx', name: '示例基地', units: [
      { unit_id: 'yx1', name: '1 号塘', code: 'YX-01', unit_type: P }, { unit_id: 'yx2', name: '2 号塘', code: 'YX-02', unit_type: P },
      { unit_id: 'yx3', name: '3 号塘', code: 'YX-03', unit_type: P }, { unit_id: 'yx4', name: '4 号塘', code: 'YX-04', unit_type: P },
      { unit_id: 'yxf1', name: '东 1 号地块', code: 'YX-F1', unit_type: F }] }] },
    'demo-x': { organization: { id: 'demo-x', name: 'X 养殖公司' }, stations: [
      { station_id: 'y', name: 'Y 基地', units: [{ unit_id: 'y1', name: 'Y-01 塘', code: 'Y-01', unit_type: P }, { unit_id: 'y2', name: 'Y-02 塘', code: 'Y-02', unit_type: P }, { unit_id: 'y3', name: 'Y-03 塘', code: 'Y-03', unit_type: P }] },
      { station_id: 'z', name: 'Z 基地', units: [{ unit_id: 'z1', name: 'Z-01 塘', code: 'Z-01', unit_type: P }, { unit_id: 'z2', name: 'Z-02 塘', code: 'Z-02', unit_type: P }, { unit_id: 'zf1', name: 'Z 北地块', code: 'Z-F1', unit_type: F }] }] },
  }
  const insurers: Insurer[] = [
    { insurer_id: 'demo-a', name: '保险公司甲', status: 'ACTIVE', note: '对虾养殖险示范', version: 1, member_count: 0, grant_count: 0, unit_count: 0, next_expiry: null, next_expiry_in_days: null, camera_enabled: false, camera_version: 0 },
    { insurer_id: 'demo-b', name: '保险公司乙', status: 'ACTIVE', note: '', version: 1, member_count: 0, grant_count: 0, unit_count: 0, next_expiry: null, next_expiry_in_days: null, camera_enabled: false, camera_version: 0 },
  ]
  const members: Record<string, Member[]> = {
    'demo-a': [
      { insurer_member_id: 'm1', user_id: 'du1', display_name: '陈经理', phone: '13800135501', status: 'ACTIVE', wechat_bound: true, alert_push: true, oa_bound: true },
      { insurer_member_id: 'm2', user_id: 'du2', display_name: '林查勘', phone: '13900207742', status: 'ACTIVE', wechat_bound: false, alert_push: true, oa_bound: false },
    ],
    'demo-b': [{ insurer_member_id: 'm3', user_id: 'du3', display_name: '周主任', phone: '13700319028', status: 'ACTIVE', wechat_bound: true, alert_push: false, oa_bound: true }],
  }
  const displays: Record<string, DemoDisplay[]> = {
    'demo-a': [{ display_account_id: 'dd1', insurer_id: 'demo-a', name: '理赔中心大屏', login_name: 'ins_a_hall', status: 'ACTIVE', last_login_at: '2026-11-28T09:12:30+08:00', version: 1, password: 'demo-only' }],
    'demo-b': [],
  }
  const ALL = BUILTIN_CATALOG.presets[3].categories
  const grants: DemoGrant[] = [
    { grant_id: 'dg1', insurer_id: 'demo-a', revoked: false, version: 1, body: { organization_id: 'demo-hh', scope: { mode: 'UNITS', station_ids: [], unit_ids: ['yx3', 'yx4'] }, categories: [...ALL], valid_from: '2026-11-17', valid_until: '2027-11-16', note: '对虾养殖险 示范' }, insured: { insured_from: '2026-09-17', insured_until: '2027-11-16' } },
    { grant_id: 'dg2', insurer_id: 'demo-a', revoked: false, version: 1, body: { organization_id: 'demo-hh', scope: { mode: 'UNITS', station_ids: [], unit_ids: ['yxf1'] }, categories: [...BASIC], valid_from: '2026-11-17', valid_until: '2027-11-16', note: '种植险 示范' } },
    { grant_id: 'dg3', insurer_id: 'demo-b', revoked: false, version: 1, body: { organization_id: 'demo-x', scope: { mode: 'STATIONS', station_ids: ['y', 'z'], unit_ids: [] }, categories: ['PROFILE', 'READINGS', 'DEVICES', 'ALERTS', 'RECORDS', 'PHOTOS', 'DOCUMENTS', 'WEATHER'], valid_from: '2026-11-20', valid_until: '2026-12-20', note: '' } },
  ]
  // 演示用的 AI 分析报告（只给 dg1 的示例基地）：第 1 个月已生成，第 2 个月没有数据
  const reports: Array<AiReport & { insurer_id: string }> = [
    { insurer_id: 'demo-a', report_id: 'dr2', grant_id: 'dg1', organization_name: options['demo-hh'].organization.name, station_name: options['demo-hh'].stations[0].name, kind: 'MONTH', index: 2, period_start: '2026-10-17', period_end: '2026-11-16',
      state: 'EMPTY', latest_version: null, generated_at: null, job_status: 'SUCCEEDED', job_error: null, has_company_version: false },
    { insurer_id: 'demo-a', report_id: 'dr1', grant_id: 'dg1', organization_name: options['demo-hh'].organization.name, station_name: options['demo-hh'].stations[0].name, kind: 'MONTH', index: 1, period_start: '2026-09-17', period_end: '2026-10-16',
      state: 'READY', latest_version: 2, generated_at: '2026-10-17T06:00:12+08:00', job_status: 'SUCCEEDED', job_error: null, has_company_version: true },
  ]
  const replays = new Map<string, unknown>()
  let serial = 1
  const fail = (code: string, status: number) => Object.assign(new Error(code), { reasonCode: code, status })
  const stateOf = (g: DemoGrant): GrantState => {
    const now = today()
    return g.revoked ? 'REVOKED' : now < g.body.valid_from ? 'PENDING' : now > g.body.valid_until ? 'EXPIRED' : 'ACTIVE'
  }
  // 按九类加摄像头照片的固定顺序排（ALL 是“全部可看”权限包，不含摄像头照片）
  const ORDER = BUILTIN_CATALOG.categories.map(item => item.code)
  const order = (codes: string[]) => ORDER.filter(code => codes.includes(code))
  const toGrant = (g: DemoGrant): Grant => {
    const opt = options[g.body.organization_id], state = stateOf(g)
    const stations = opt.stations.filter(s => g.body.scope.mode === 'STATIONS' && g.body.scope.station_ids.includes(s.station_id)).map(s => ({ station_id: s.station_id, name: s.name }))
    const units = g.body.scope.mode === 'UNITS' ? opt.stations.flatMap(s => s.units.filter(u => g.body.scope.unit_ids.includes(u.unit_id))
      .map(u => ({ unit_id: u.unit_id, name: u.name, unit_type: u.unit_type, station_id: s.station_id, station_name: s.name }))) : []
    return {
      grant_id: g.grant_id, organization: { ...opt.organization }, scope: { mode: g.body.scope.mode, stations, units },
      categories: order(g.body.categories), valid_from: g.body.valid_from, valid_until: g.body.valid_until, state,
      expires_in_days: state === 'ACTIVE' ? dayNumber(g.body.valid_until) + 1 - dayNumber(today()) : null, note: g.body.note, version: g.version,
    }
  }
  const unitsOf = (g: DemoGrant) => options[g.body.organization_id].stations.flatMap(s => s.units
    .filter(u => g.body.scope.mode === 'STATIONS' ? g.body.scope.station_ids.includes(s.station_id) : g.body.scope.unit_ids.includes(u.unit_id))
    .map(u => ({ station: s, unit: u })))
  const matrix = (insurerId: string): { groups: MatrixGroup[] } => {
    const live = grants.filter(g => g.insurer_id === insurerId && ['ACTIVE', 'PENDING'].includes(stateOf(g)))
    const groups: MatrixGroup[] = []
    for (const company of companies) for (const station of options[company.organization_id]?.stations ?? []) {
      const units = station.units.flatMap(unit => {
        const covering = live.filter(g => unitsOf(g).some(row => row.unit.unit_id === unit.unit_id))
        if (!covering.length) return []
        const active = order(covering.filter(g => stateOf(g) === 'ACTIVE').flatMap(g => g.body.categories))
        const pending = order(covering.filter(g => stateOf(g) === 'PENDING').flatMap(g => g.body.categories)).filter(code => !active.includes(code))
        const until = covering.map(g => g.body.valid_until).sort().at(-1)!
        return [{ unit_id: unit.unit_id, name: unit.name, unit_type: unit.unit_type, active, pending, valid_until: until }]
      })
      if (units.length) groups.push({ organization: { id: company.organization_id, name: company.name }, station: { station_id: station.station_id, name: station.name }, units })
    }
    return { groups }
  }
  const summary = (insurer: Insurer): Insurer => {
    const mine = grants.filter(g => g.insurer_id === insurer.insurer_id && !g.revoked)
    const live = mine.filter(g => ['ACTIVE', 'PENDING'].includes(stateOf(g)))
    const units = new Set(live.flatMap(g => unitsOf(g).map(row => row.unit.unit_id)))
    const next = live.map(g => g.body.valid_until).sort()[0] ?? null
    const nextDays = next ? dayNumber(next) + 1 - dayNumber(today()) : null
    return { ...insurer, member_count: (members[insurer.insurer_id] ?? []).filter(m => m.status === 'ACTIVE').length, grant_count: mine.length, unit_count: units.size, next_expiry: next, next_expiry_in_days: nextDays }
  }
  const findInsurer = (id: string) => { const row = insurers.find(item => item.insurer_id === id); if (!row) throw fail('RESOURCE_NOT_FOUND', 404); return row }
  const displayOut = ({ password: _password, ...row }: DemoDisplay): DisplayAccount => ({ ...row })
  const findDisplay = (insurerId: string, id: string) => {
    findInsurer(insurerId)
    const row = (displays[insurerId] ?? []).find(item => item.display_account_id === id)
    if (!row) throw fail('RESOURCE_NOT_FOUND', 404)
    return row
  }
  /** 密码规则同后端：8–1024 位、不含空白，不去首尾空格。 */
  const checkPassword = (value: unknown): string => {
    const password = typeof value === 'string' ? value : ''
    if (password.length < 8) throw fail('PASSWORD_TOO_SHORT', 422)
    if (password.length > 1024) throw fail('VALIDATION_FAILED', 422)
    if (/\s/.test(password)) throw fail('PASSWORD_POLICY', 422)
    return password
  }
  const checkBody = (payload: Record<string, unknown>): GrantBody => {
    const body = payload as unknown as GrantBody
    const opt = options[body.organization_id]
    if (!opt) throw fail('COMPANY_NOT_GRANTABLE', 422)
    if (!body.scope || !['STATIONS', 'UNITS'].includes(body.scope.mode) || !Array.isArray(body.categories) || !body.categories.includes('PROFILE')
      || !/^\d{4}-\d{2}-\d{2}$/.test(body.valid_from) || !/^\d{4}-\d{2}-\d{2}$/.test(body.valid_until) || body.valid_until < body.valid_from) throw fail('VALIDATION_FAILED', 422)
    const ids = body.scope.mode === 'STATIONS' ? body.scope.station_ids : body.scope.unit_ids
    const known = body.scope.mode === 'STATIONS' ? opt.stations.map(s => s.station_id) : opt.stations.flatMap(s => s.units.map(u => u.unit_id))
    if (!ids.length || ids.some(id => !known.includes(id))) throw fail('GRANT_SCOPE_INVALID', 422)
    return { organization_id: body.organization_id, scope: { mode: body.scope.mode, station_ids: body.scope.mode === 'STATIONS' ? [...ids] : [], unit_ids: body.scope.mode === 'UNITS' ? [...ids] : [] },
      categories: order(body.categories), valid_from: body.valid_from, valid_until: body.valid_until, note: typeof body.note === 'string' ? body.note : '' }
  }
  const apply = (path: string, method: WriteMethod, payload: Record<string, unknown>): unknown => {
    if (method === 'POST' && path === '/insurers') {
      const name = String(payload.name ?? '').trim()
      if (!name || name.length > 64) throw fail('VALIDATION_FAILED', 422)
      if (insurers.some(item => item.name === name)) throw fail('INSURER_NAME_TAKEN', 409)
      const row: Insurer = { insurer_id: `demo-new-${serial++}`, name, status: 'ACTIVE', note: String(payload.note ?? ''), version: 1, member_count: 0, grant_count: 0, unit_count: 0, next_expiry: null, next_expiry_in_days: null, camera_enabled: false, camera_version: 0 }
      insurers.push(row); members[row.insurer_id] = []; displays[row.insurer_id] = []
      return summary(row)
    }
    let m = path.match(/^\/insurers\/([^/]+)$/)
    if (method === 'PATCH' && m) {
      const row = findInsurer(m[1])
      if (payload.expected_version !== row.version) throw fail('VERSION_CONFLICT', 409)
      if (typeof payload.name === 'string') {
        const name = payload.name.trim()
        if (!name || name.length > 64) throw fail('VALIDATION_FAILED', 422)
        if (insurers.some(item => item !== row && item.name === name)) throw fail('INSURER_NAME_TAKEN', 409)
        row.name = name
      }
      if (typeof payload.note === 'string') row.note = payload.note
      if (payload.status === 'ACTIVE' || payload.status === 'SUSPENDED') row.status = payload.status
      row.version += 1
      return summary(row)
    }
    m = path.match(/^\/insurers\/([^/]+)\/camera-access$/)
    if (method === 'PUT' && m) {
      const row = findInsurer(m[1])
      const reason = String(payload.reason ?? '').trim()
      if (typeof payload.enabled !== 'boolean' || !reason || reason.length > CAMERA_REASON_MAX) throw fail('VALIDATION_FAILED', 422)
      if (payload.expected_version !== row.camera_version) throw fail('VERSION_CONFLICT', 409)
      if (payload.enabled === row.camera_enabled) throw fail('SETTING_UNCHANGED', 409)
      row.camera_enabled = payload.enabled; row.camera_version += 1
      const out: CameraAccess = { insurer_id: row.insurer_id, enabled: row.camera_enabled, version: row.camera_version, updated_at: new Date().toISOString() }
      return out
    }
    m = path.match(/^\/insurers\/([^/]+)\/members$/)
    if (method === 'POST' && m) {
      findInsurer(m[1])
      const name = String(payload.display_name ?? '').trim(), phone = String(payload.phone ?? '')
      if (!name || !/^1\d{10}$/.test(phone)) throw fail('VALIDATION_FAILED', 422)
      if (phone === '13800000001') throw fail('PHONE_BELONGS_TO_FARM', 409)
      const owner = Object.entries(members).find(([, list]) => list.some(item => item.phone === phone))
      if (owner && owner[0] !== m[1]) throw fail('PHONE_BELONGS_TO_OTHER_INSURER', 409)
      const existing = members[m[1]].find(item => item.phone === phone)
      if (existing?.status === 'ACTIVE') throw fail('PHONE_ACTIVE_HERE', 409)
      if (existing) { existing.status = 'ACTIVE'; existing.display_name = name; return { ...existing } }
      const row: Member = { insurer_member_id: `dm-${serial++}`, user_id: `du-${serial++}`, display_name: name, phone, status: 'ACTIVE', wechat_bound: false, alert_push: true, oa_bound: false }
      members[m[1]].push(row)
      return { ...row }
    }
    m = path.match(/^\/insurers\/([^/]+)\/members\/([^/]+)$/)
    if (method === 'PATCH' && m) {
      const row = (members[m[1]] ?? []).find(item => item.insurer_member_id === m![2])
      if (!row) throw fail('RESOURCE_NOT_FOUND', 404)
      if (typeof payload.display_name === 'string') { if (!payload.display_name.trim()) throw fail('VALIDATION_FAILED', 422); row.display_name = payload.display_name.trim() }
      if (payload.status === 'ACTIVE' || payload.status === 'SUSPENDED') row.status = payload.status
      return { ...row }
    }
    m = path.match(/^\/insurers\/([^/]+)\/members\/([^/]+)\/unbind-wechat$/)
    if (method === 'POST' && m) {
      const row = (members[m[1]] ?? []).find(item => item.insurer_member_id === m![2])
      if (!row) throw fail('RESOURCE_NOT_FOUND', 404)
      row.wechat_bound = false
      return { ...row }
    }
    m = path.match(/^\/insurers\/([^/]+)\/display-accounts$/)
    if (method === 'POST' && m) {
      findInsurer(m[1])
      const name = String(payload.name ?? '').trim(), login = String(payload.login_name ?? '')
      if (!name || name.length > 32) throw fail('VALIDATION_FAILED', 422)
      if (!/^[a-z0-9_]{4,32}$/.test(login) || /^(sms_|released_)/.test(login)) throw fail('LOGIN_NAME_INVALID', 422)
      const password = checkPassword(payload.password)
      // 演示：admin 当作已被平台账号占用
      if (login === 'admin' || Object.values(displays).flat().some(item => item.login_name.toLowerCase() === login.toLowerCase())) throw fail('LOGIN_NAME_TAKEN', 409)
      const row: DemoDisplay = { display_account_id: `dd-${serial++}`, insurer_id: m[1], name, login_name: login, status: 'ACTIVE', last_login_at: null, version: 1, password }
      ;(displays[m[1]] ??= []).push(row)
      return displayOut(row)
    }
    m = path.match(/^\/insurers\/([^/]+)\/display-accounts\/([^/]+)$/)
    if (method === 'PATCH' && m) {
      const row = findDisplay(m[1], m[2])
      if (payload.expected_version !== row.version) throw fail('VERSION_CONFLICT', 409)
      if (typeof payload.name === 'string') {
        const name = payload.name.trim()
        if (!name || name.length > 32) throw fail('VALIDATION_FAILED', 422)
        row.name = name
      }
      if (payload.status === 'ACTIVE' && row.status !== 'ACTIVE' && findInsurer(m[1]).status !== 'ACTIVE') throw fail('INSURER_SUSPENDED', 409)
      if (payload.status === 'ACTIVE' || payload.status === 'SUSPENDED') row.status = payload.status
      row.version += 1
      return displayOut(row)
    }
    m = path.match(/^\/insurers\/([^/]+)\/display-accounts\/([^/]+)\/password$/)
    if (method === 'POST' && m) {
      const row = findDisplay(m[1], m[2])
      row.password = checkPassword(payload.password)
      row.version += 1
      return displayOut(row)
    }
    m = path.match(/^\/insurers\/([^/]+)\/grants$/)
    if (method === 'POST' && m) {
      findInsurer(m[1])
      const row: DemoGrant = { grant_id: `dg-${serial++}`, insurer_id: m[1], body: checkBody(payload), revoked: false, version: 1 }
      grants.push(row)
      return toGrant(row)
    }
    m = path.match(/^\/insurers\/([^/]+)\/grants\/([^/]+)(\/revoke)?$/)
    if (m) {
      const row = grants.find(item => item.insurer_id === m![1] && item.grant_id === m![2])
      if (!row) throw fail('RESOURCE_NOT_FOUND', 404)
      if (payload.expected_version !== row.version) throw fail('VERSION_CONFLICT', 409)
      if (method === 'POST' && m[3]) { row.revoked = true; row.version += 1; return toGrant(row) }
      if (method === 'PATCH' && !m[3]) {
        if (row.revoked) throw fail('VALIDATION_FAILED', 422)
        const body = checkBody(payload)
        if (body.organization_id !== row.body.organization_id) throw fail('VALIDATION_FAILED', 422)
        row.body = body; row.version += 1
        return toGrant(row)
      }
    }
    m = path.match(/^\/insurers\/([^/]+)\/grants\/([^/]+)\/insured-period$/)
    if (method === 'PUT' && m) {
      const row = grants.find(item => item.insurer_id === m![1] && item.grant_id === m![2])
      if (!row) throw fail('RESOURCE_NOT_FOUND', 404)
      const from = String(payload.insured_from ?? ''), until = String(payload.insured_until ?? '')
      if (!/^\d{4}-\d{2}-\d{2}$/.test(from) || !/^\d{4}-\d{2}-\d{2}$/.test(until) || until < from) throw fail('VALIDATION_FAILED', 422)
      if (row.revoked) throw fail('CONFLICT', 409)
      row.insured = { insured_from: from, insured_until: until }
      return { grant_id: row.grant_id, ...row.insured }
    }
    m = path.match(/^\/insurers\/([^/]+)\/ai-reports\/([^/]+)\/regenerate$/)
    if (method === 'POST' && m) {
      const row = reports.find(item => item.insurer_id === m![1] && item.report_id === m![2])
      if (!row) throw fail('RESOURCE_NOT_FOUND', 404)
      if (row.state === 'PENDING') throw fail('CONFLICT', 409)
      row.state = 'PENDING'
      return { report_id: row.report_id, state: 'PENDING', job_id: `dj-${serial++}` }
    }
    throw fail('DEMO_WRITE_DISABLED', 400)
  }
  return {
    async readPage<T>(path: string) { return { data: await this.read<T>(path), nextCursor: null } },
    async read<T>(path: string) {
      if (path === '/insurers/catalog') return structuredClone(BUILTIN_CATALOG) as T
      if (path === '/insurers') return { items: insurers.map(summary) } as T
      if (path.startsWith('/organizations')) return structuredClone(companies) as T
      const ai = path.match(/^\/insurers\/([^/]+)\/ai-reports$/)
      if (ai) {
        findInsurer(ai[1])
        const out: AiReportList = {
          grants: grants.filter(g => g.insurer_id === ai[1]).map(g => {
            const state = stateOf(g)
            return { grant_id: g.grant_id, organization_name: options[g.body.organization_id].organization.name, insured_from: g.insured?.insured_from ?? null,
              insured_until: g.insured?.insured_until ?? null, status: state, valid_until: g.body.valid_until }
          }),
          reports: reports.filter(r => r.insurer_id === ai[1]).map(({ insurer_id: _insurer, ...row }) => ({ ...row })),
        }
        return out as T
      }
      const opt = path.match(/^\/insurers\/grant-options\?organization_id=(.+)$/)
      if (opt) { const found = options[decodeURIComponent(opt[1])]; if (!found) throw fail('COMPANY_NOT_GRANTABLE', 422); return structuredClone(found) as T }
      const sub = path.match(/^\/insurers\/([^/]+)\/(members|grants|unit-matrix|display-accounts)$/)
      if (sub) {
        findInsurer(sub[1])
        if (sub[2] === 'display-accounts') return { items: (displays[sub[1]] ?? []).map(displayOut) } as T
        if (sub[2] === 'members') return { items: structuredClone(members[sub[1]] ?? []) } as T
        if (sub[2] === 'grants') return { items: grants.filter(g => g.insurer_id === sub[1]).map(toGrant) } as T
        return matrix(sub[1]) as T
      }
      throw fail('RESOURCE_NOT_FOUND', 404)
    },
    async write<T>(path: string, method: WriteMethod, payload: Record<string, unknown>, key: string) {
      const replayKey = `${method} ${path}|${key}`
      if (replays.has(replayKey)) return structuredClone(replays.get(replayKey)) as T
      const result = apply(path, method, payload)
      replays.set(replayKey, result)
      return structuredClone(result) as T
    },
  }
}
/** 演示模式共用的一份内存数据。 */
export const demoInsurersTransport = createDemoInsurersTransport()

/* ———————— 接口 ———————— */

const seg = (value: string) => encodeURIComponent(value)
const items = <T>(value: unknown): T[] => {
  if (!value || typeof value !== 'object' || !Array.isArray((value as { items?: unknown }).items)) throw new Error('INSURER_RESPONSE_INVALID')
  return (value as { items: T[] }).items
}
/** 按游标一页一页读到底；中间断了就整个报错，不拿一部分当全部。第一页不是数组时原样给回去。 */
async function readAllPages(path: string): Promise<unknown> {
  const rows: unknown[] = [], seen = new Set<string>()
  for (let cursor = ''; ;) {
    const { data, nextCursor } = await current().readPage<unknown>(path + (cursor ? `&cursor=${seg(cursor)}` : ''))
    if (!Array.isArray(data)) { if (!cursor) return data; throw new Error('公司没有读全') }
    rows.push(...data)
    if (!nextCursor) return rows
    if (seen.has(nextCursor)) throw new Error('公司没有读全')
    seen.add(nextCursor); cursor = nextCursor
  }
}
const isCatalog = (value: unknown): value is Catalog => Boolean(value && typeof value === 'object'
  && Array.isArray((value as Catalog).categories) && Array.isArray((value as Catalog).presets)
  && (value as Catalog).categories.every(item => item && typeof item.code === 'string' && typeof item.label === 'string')
  && (value as Catalog).presets.every(item => item && typeof item.code === 'string' && Array.isArray(item.categories)))

export const insurersApi = {
  async catalog(): Promise<Catalog> {
    const data = await current().read<unknown>('/insurers/catalog')
    if (!isCatalog(data)) throw new Error('INSURER_RESPONSE_INVALID')
    return data
  },
  list: async () => items<Insurer>(await current().read('/insurers')),
  create: (body: { name: string; note?: string }, key: string) => current().write<Insurer>('/insurers', 'POST', body, key),
  update: (insurerId: string, patch: { name?: string; note?: string; status?: Insurer['status'] }, expectedVersion: number, key: string) =>
    current().write<Insurer>(`/insurers/${seg(insurerId)}`, 'PATCH', { ...patch, expected_version: expectedVersion }, key),
  /** 摄像头照片总开关（只有平台超级管理员能改；原因 1–200 字）。 */
  setCameraAccess: (insurerId: string, body: CameraAccessBody, key: string) =>
    current().write<CameraAccess>(`/insurers/${seg(insurerId)}/camera-access`, 'PUT', { ...body }, key),
  members: async (insurerId: string) => items<Member>(await current().read(`/insurers/${seg(insurerId)}/members`)),
  addMember: (insurerId: string, body: { display_name: string; phone: string }, key: string) =>
    current().write<Member>(`/insurers/${seg(insurerId)}/members`, 'POST', body, key),
  updateMember: (insurerId: string, memberId: string, patch: { display_name?: string; status?: Member['status'] }, key: string) =>
    current().write<Member>(`/insurers/${seg(insurerId)}/members/${seg(memberId)}`, 'PATCH', patch, key),
  unbindWechat: (insurerId: string, memberId: string, key: string) =>
    current().write<Member>(`/insurers/${seg(insurerId)}/members/${seg(memberId)}/unbind-wechat`, 'POST', {}, key),
  displays: async (insurerId: string) => items<DisplayAccount>(await current().read(`/insurers/${seg(insurerId)}/display-accounts`)),
  createDisplay: (insurerId: string, body: { name: string; login_name: string; password: string }, key: string) =>
    current().write<DisplayAccount>(`/insurers/${seg(insurerId)}/display-accounts`, 'POST', body, key),
  updateDisplay: (insurerId: string, accountId: string, patch: { name?: string; status?: DisplayAccount['status'] }, expectedVersion: number, key: string) =>
    current().write<DisplayAccount>(`/insurers/${seg(insurerId)}/display-accounts/${seg(accountId)}`, 'PATCH', { ...patch, expected_version: expectedVersion }, key),
  setDisplayPassword: (insurerId: string, accountId: string, password: string, key: string) =>
    current().write<DisplayAccount>(`/insurers/${seg(insurerId)}/display-accounts/${seg(accountId)}/password`, 'POST', { password }, key),
  grants: async (insurerId: string) => items<Grant>(await current().read(`/insurers/${seg(insurerId)}/grants`)),
  createGrant: (insurerId: string, body: GrantBody, key: string) =>
    current().write<Grant>(`/insurers/${seg(insurerId)}/grants`, 'POST', { ...body }, key),
  updateGrant: (insurerId: string, grantId: string, body: GrantBody, expectedVersion: number, key: string) =>
    current().write<Grant>(`/insurers/${seg(insurerId)}/grants/${seg(grantId)}`, 'PATCH', { ...body, expected_version: expectedVersion }, key),
  revokeGrant: (insurerId: string, grantId: string, expectedVersion: number, key: string) =>
    current().write<Grant>(`/insurers/${seg(insurerId)}/grants/${seg(grantId)}/revoke`, 'POST', { expected_version: expectedVersion }, key),
  /** 某家保险公司各授权的保险期与各期 AI 分析报告。 */
  async aiReports(insurerId: string): Promise<AiReportList> {
    const data = await current().read<Partial<AiReportList> | null>(`/insurers/${seg(insurerId)}/ai-reports`)
    if (!data || !Array.isArray(data.grants) || !Array.isArray(data.reports)) throw new Error('INSURER_RESPONSE_INVALID')
    return { grants: data.grants, reports: data.reports }
  },
  setInsuredPeriod: (insurerId: string, grantId: string, body: InsuredPeriodBody, key: string) =>
    current().write<InsuredPeriod>(`/insurers/${seg(insurerId)}/grants/${seg(grantId)}/insured-period`, 'PUT', { ...body }, key),
  regenerateAiReport: (insurerId: string, reportId: string, key: string) =>
    current().write<{ report_id: string; state: AiReportState }>(`/insurers/${seg(insurerId)}/ai-reports/${seg(reportId)}/regenerate`, 'POST', {}, key),
  async unitMatrix(insurerId: string): Promise<MatrixGroup[]> {
    const data = await current().read<{ groups?: unknown }>(`/insurers/${seg(insurerId)}/unit-matrix`)
    if (!data || !Array.isArray(data.groups)) throw new Error('INSURER_RESPONSE_INVALID')
    return data.groups as MatrixGroup[]
  },
  async grantOptions(organizationId: string): Promise<GrantOptions> {
    const data = await current().read<GrantOptions>(`/insurers/grant-options?organization_id=${seg(organizationId)}`)
    if (!data || !Array.isArray(data.stations)) throw new Error('INSURER_RESPONSE_INVALID')
    return { ...data, stations: byName(data.stations).map(station => ({ ...station, units: byName(station.units) })) }
  },
  /** 可授权的养殖公司：现有 GET /organizations 里水产养殖、在用的。 */
  async grantableCompanies(): Promise<GrantableCompany[]> {
    const data = await readAllPages('/organizations?status=ACTIVE&limit=200')
    const rows = Array.isArray(data) ? data : data && typeof data === 'object' && Array.isArray((data as { items?: unknown }).items) ? (data as { items: unknown[] }).items : null
    if (!rows) throw new Error('INSURER_RESPONSE_INVALID')
    return (rows as Array<{ organization_id?: unknown; name?: unknown; status?: unknown; business_type?: unknown }>)
      .filter(row => row && row.business_type === 'AQUACULTURE' && row.status === 'ACTIVE' && typeof row.organization_id === 'string' && typeof row.name === 'string')
      .map(row => ({ id: row.organization_id as string, name: row.name as string }))
  },
}

export function newKey() {
  return typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function' ? crypto.randomUUID() : `insurer-${Date.now()}-${Math.random().toString(36).slice(2)}`
}
