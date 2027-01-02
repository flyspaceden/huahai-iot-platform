// 保险公司页面的纯展示函数：权限包说明、范围文字、授权状态、一句话总结、默认有效期。
import { compareValues, type Tone } from '../design'
import type { AiReport, AiReportGrant, Catalog, Grant, GrantBody, GrantOptions } from './insurers.api'

const labelOf = (catalog: Catalog, code: string) => catalog.categories.find(item => item.code === code)?.label ?? code

/** 和勾选的种类差异（多出的 + 缺少的）最少的权限包；差异相同取靠前的。输出“承保核验，另加：预警”“全部可看，去掉：养殖记录”。 */
export function presetLabel(categories: readonly string[], catalog: Catalog): string {
  let best: { label: string; add: string[]; remove: string[] } | null = null
  for (const preset of catalog.presets) {
    const add = catalog.categories.map(item => item.code).filter(code => categories.includes(code) && !preset.categories.includes(code))
    const remove = catalog.categories.map(item => item.code).filter(code => preset.categories.includes(code) && !categories.includes(code))
    if (!best || add.length + remove.length < best.add.length + best.remove.length) best = { label: preset.label, add, remove }
  }
  if (!best) return categories.map(code => labelOf(catalog, code)).join('、')
  return best.label
    + (best.add.length ? `，另加：${best.add.map(code => labelOf(catalog, code)).join('、')}` : '')
    + (best.remove.length ? `，去掉：${best.remove.map(code => labelOf(catalog, code)).join('、')}` : '')
}

/** 范围文字：整个基地写“示例基地（整个基地）”，用顿号连接；指定的塘按基地分组“示例基地：3 号塘、4 号塘”，基地之间用分号。 */
export function scopeText(grant: Pick<Grant, 'scope'>): string {
  if (grant.scope.mode === 'STATIONS') return grant.scope.stations.map(station => `${station.name}（整个基地）`).join('、')
  return scopeGroups(grant.scope.units).map(group => `${group.name}：${group.units.join('、')}`).join('；')
}

/** 名字里的数字按大小排：2号塘在 10号塘前面。 */
export const byName = <T extends { name: string }>(units: readonly T[]): T[] => [...units].sort((a, b) => compareValues(a.name, b.name, 'asc'))

/** 指定的塘按基地分组。 */
export function scopeGroups(units: Grant['scope']['units']): Array<{ id: string; name: string; units: string[] }> {
  const groups: Array<{ id: string; name: string; units: string[] }> = []
  for (const unit of byName(units)) {
    const group = groups.find(item => item.id === unit.station_id)
    if (group) group.units.push(unit.name)
    else groups.push({ id: unit.station_id, name: unit.station_name, units: [unit.name] })
  }
  return groups.sort((a, b) => compareValues(a.name, b.name, 'asc'))
}

/** 剩余天数的颜色：最后 30 天（含）警示，其余正常。授权卡片和保险公司列表卡片共用。 */
export const EXPIRY_WARN_DAYS = 30
export const daysLeftTone = (days: number): Tone => (days <= EXPIRY_WARN_DAYS ? 'warn' : 'ok')

/** 保险公司列表卡片的到期一行：“最近到期 2027-11-16 · 还剩 352 天”；没有生效中的授权照旧。 */
export function nextExpiryLabel(insurer: { next_expiry: string | null; next_expiry_in_days: number | null }): { text: string; tone: Tone } {
  if (!insurer.next_expiry) return { text: '没有生效中的授权', tone: 'neutral' }
  if (insurer.next_expiry_in_days == null) return { text: `最近到期 ${insurer.next_expiry}`, tone: 'neutral' }
  return { text: `最近到期 ${insurer.next_expiry} · 还剩 ${insurer.next_expiry_in_days} 天`, tone: daysLeftTone(insurer.next_expiry_in_days) }
}

/** 授权状态：已收回 / 未开始 / 已到期 / 生效中（一直带剩余天数；最后 30 天用警示色，用户 2026-11-29 定）。 */
export function grantStateLabel(grant: Pick<Grant, 'state' | 'expires_in_days'>): { text: string; tone: Tone } {
  if (grant.state === 'REVOKED') return { text: '已收回', tone: 'neutral' }
  if (grant.state === 'PENDING') return { text: '未开始', tone: 'neutral' }
  if (grant.state === 'EXPIRED') return { text: '已到期', tone: 'neutral' }
  if (grant.expires_in_days == null) return { text: '生效中', tone: 'ok' }
  return { text: `生效中 · 还剩 ${grant.expires_in_days} 天到期`, tone: daysLeftTone(grant.expires_in_days) }
}

/** 把请求体里的范围换成带名称的范围（按可选项的顺序）。 */
export function draftScope(draft: Pick<GrantBody, 'scope'>, options: GrantOptions | ScopeOptions | null): Grant['scope'] {
  const stations = options?.stations ?? []
  if (draft.scope.mode === 'STATIONS') {
    return { mode: 'STATIONS', units: [], stations: stations.filter(station => draft.scope.station_ids.includes(station.station_id)).map(station => ({ station_id: station.station_id, name: station.name })) }
  }
  return {
    mode: 'UNITS', stations: [],
    units: stations.flatMap(station => station.units.filter(unit => draft.scope.unit_ids.includes(unit.unit_id))
      .map(unit => ({ unit_id: unit.unit_id, name: unit.name, unit_type: unit.unit_type, station_id: station.station_id, station_name: station.name }))),
  }
}

/** 勾得多时先说有多少。 */
function scopeCount(scope: Grant['scope']): string {
  if (scope.mode === 'STATIONS') return `${scope.stations.length} 个基地（整个基地）`
  const bases = new Set(scope.units.map(unit => unit.station_id)).size
  return `${bases > 1 ? `${bases} 个基地的 ` : ''}${scope.units.length} ${scope.units.every(unit => unit.unit_type === 'POND') ? '口塘' : '个塘和地块'}`
}

/**
 * 抽屉底部的一句话总结；还没勾范围时提示先勾。
 * 超过 few 个时名字另放 names：几十个塘名排在前面，看哪些数据、到哪天就被挤得看不见了。
 */
export function grantSummary(insurerName: string, draft: GrantBody, options: GrantOptions | ScopeOptions | null, catalog: Catalog, few: number): { text: string; names?: string } {
  const scope = draftScope(draft, options), count = scope.mode === 'STATIONS' ? scope.stations.length : scope.units.length
  if (!options || count === 0) return { text: '请先勾选要给看的基地、塘或地块。' }
  const names = scopeText({ scope }), many = count > few
  return {
    text: `${insurerName} 可以看 ${options.organization.name} 的 ${many ? scopeCount(scope) : names}；数据：${presetLabel(draft.categories, catalog)}；${draft.valid_from} 至 ${draft.valid_until}。`,
    ...(many && { names }),
  }
}

const parseDay = (value: string) => {
  const [year, month, day] = value.split('-').map(Number)
  return new Date(Date.UTC(year, month - 1, day))
}
const formatDay = (date: Date) => date.toISOString().slice(0, 10)

/** 默认结束日：从开始日起一年减一天（2026-11-29 → 2027-11-28）。 */
export function defaultValidUntil(from: string): string {
  const date = parseDay(from)
  date.setUTCFullYear(date.getUTCFullYear() + 1)
  date.setUTCDate(date.getUTCDate() - 1)
  return formatDay(date)
}

/** 延期一年：结束日加一年（2027-11-16 → 2028-11-16）。 */
export function addOneYear(day: string): string {
  const date = parseDay(day)
  date.setUTCFullYear(date.getUTCFullYear() + 1)
  return formatDay(date)
}

/** 授权现在的内容换回请求体（修改、延期用；范围原样保留，含已停用的基地 / 塘）。 */
export function grantBody(grant: Grant): GrantBody {
  return {
    organization_id: grant.organization.id,
    scope: {
      mode: grant.scope.mode,
      station_ids: grant.scope.mode === 'STATIONS' ? grant.scope.stations.map(station => station.station_id) : [],
      unit_ids: grant.scope.mode === 'UNITS' ? grant.scope.units.map(unit => unit.unit_id) : [],
    },
    categories: [...grant.categories], valid_from: grant.valid_from, valid_until: grant.valid_until, note: grant.note ?? '',
  }
}

/** 塘和地块的类型名（与小程序 services/labels.js 同一套）。 */
const UNIT_TYPE_LABELS: Record<string, string> = { POND: '塘口', COOP: '养殖舍', FIELD: '地块', OTHER: '其他' }
export const unitTypeLabel = (unitType: string) => UNIT_TYPE_LABELS[unitType] ?? '其他'

/** 停用的基地 / 塘在名字后加的标记。 */
export const STOPPED_MARK = '（已停用）'

/** 勾选树的可选项：在用的基地和塘，外加原授权里已停用的（stopped=true，名字后带“（已停用）”）。 */
export interface ScopeOptions {
  organization: GrantOptions['organization']
  stations: Array<{ station_id: string; name: string; stopped?: boolean; units: Array<{ unit_id: string; name: string; code: string; unit_type: string; stopped?: boolean }> }>
}

/**
 * 修改授权时把原授权里已停用的基地 / 塘并进可选项（可选项只列在用的）：照样显示、照样勾着，可以取消勾选。
 * 停用期间保险公司看不到它，重新启用后自动恢复；保存时原样提交，服务端允许保留原授权里已有的。
 */
export function withStopped(options: GrantOptions, grant: Pick<Grant, 'scope'> | null): ScopeOptions {
  const stations: ScopeOptions['stations'] = options.stations.map(station => ({ ...station, units: [...station.units] }))
  if (!grant) return { organization: options.organization, stations }
  for (const station of grant.scope.stations) {
    if (!stations.some(item => item.station_id === station.station_id)) stations.push({ station_id: station.station_id, name: station.name + STOPPED_MARK, stopped: true, units: [] })
  }
  for (const unit of grant.scope.units) {
    if (stations.some(item => item.units.some(known => known.unit_id === unit.unit_id))) continue
    let station = stations.find(item => item.station_id === unit.station_id)
    if (!station) {
      station = { station_id: unit.station_id, name: unit.station_name + STOPPED_MARK, stopped: true, units: [] }
      stations.push(station)
    }
    station.units.push({ unit_id: unit.unit_id, name: unit.name + STOPPED_MARK, code: '', unit_type: unit.unit_type, stopped: true })
  }
  return { organization: options.organization, stations }
}

/** 手机号分段显示：138 0013 5501。 */
export const phoneText = (phone: string) => /^\d{11}$/.test(phone) ? `${phone.slice(0, 3)} ${phone.slice(3, 7)} ${phone.slice(7)}` : phone

/**
 * 写操作的 Idempotency-Key：同一内容在结果不确定后重试时沿用原来的 key（服务端不会重复写），
 * 内容变了或已有确定结果时换新的。
 */
export function createCommandKeys(newKey: () => string) {
  const kept = new Map<string, { body: string; key: string }>()
  return {
    keyFor(slot: string, body: unknown): string {
      const text = JSON.stringify(body), prior = kept.get(slot)
      if (prior && prior.body === text) return prior.key
      const key = newKey()
      kept.set(slot, { body: text, key })
      return key
    },
    /** 有了确定结果（成功或明确失败）：下一次换新 key。 */
    settle(slot: string) { kept.delete(slot) },
  }
}

/** 大屏幕账号的登录账号规则（同后端）：4–32 位小写字母、数字或下划线，不以 sms_ / released_ 开头。 */
export const DISPLAY_LOGIN_RULE = '4–32 位小写字母、数字或下划线'
export const displayLoginProblem = (value: string) =>
  /^[a-z0-9_]{4,32}$/.test(value) && !/^(sms_|released_)/.test(value) ? '' : `登录账号只能用${DISPLAY_LOGIN_RULE}，不能以 sms_ 或 released_ 开头`
/** 密码的指纹（长度 + FNV-1a 32 位）：幂等键只记指纹判断“是不是同样内容”，内存里不留明文密码。 */
export function secretFingerprint(value: string): string {
  let hash = 0x811c9dc5
  for (let i = 0; i < value.length; i += 1) {
    hash ^= value.charCodeAt(i)
    hash = Math.imul(hash, 0x01000193) >>> 0
  }
  return `${value.length}:${hash.toString(16)}`
}
/** 大屏幕账号的密码规则（同后端）：至少 8 位、不含空格；不去首尾空格。 */
export const DISPLAY_PASSWORD_MIN = 8
export const displayPasswordProblem = (value: string) =>
  value.length < DISPLAY_PASSWORD_MIN ? `密码至少 ${DISPLAY_PASSWORD_MIN} 位` : /\s/.test(value) ? '密码不能包含空格' : ''

/* ———————— AI 分析报告 ———————— */

/** 授权卡片上的保险期一行：有保险期“保险期 2026-11-17 至 2027-11-16”，没有时提醒不会出报告。 */
export function insuredText(grant: Pick<AiReportGrant, 'insured_from' | 'insured_until'>): string {
  return grant.insured_from && grant.insured_until ? `保险期 ${grant.insured_from} 至 ${grant.insured_until}` : '还没填保险期，不会出 AI 分析报告'
}

/** 授权没开“报告和检测资料”时的提醒。 */
export const NO_DOCUMENTS_TEXT = '没开‘报告和检测资料’，不会出 AI 分析报告'

/** 报告状态的中文。 */
export function reportStateText(report: Pick<AiReport, 'state'>): string {
  switch (report.state) {
    case 'READY': return '已生成'
    case 'PENDING': return '生成中'
    case 'EMPTY': return '本期没有数据，没有出报告'
    case 'FAILED': return '没有生成成功'
    default: return '—'
  }
}

/** 报告期：“2026-11-17 至 2026-12-16（保险期第 1 个月）”，与报告里的写法一致。 */
export function reportPeriodText(report: Pick<AiReport, 'kind' | 'index' | 'period_start' | 'period_end'>): string {
  const unit = report.kind === 'QUARTER' ? '个季度' : report.kind === 'YEAR' ? '年' : '个月'
  return `${report.period_start} 至 ${report.period_end}（保险期第 ${report.index} ${unit}）`
}

/** 保险期结束日不早于授权最后一天时要提醒：授权到期后保险公司就看不到最后一期报告。 */
export const insuredOutlastsGrant = (insuredUntil: string, grantValidUntil: string) => Boolean(insuredUntil && grantValidUntil && insuredUntil >= grantValidUntil)
