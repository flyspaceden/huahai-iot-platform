// 保险大屏的数据：全部来自农事侧 /api/iot/farm/v1/insurer/…（身份级会话、只读；换文件凭据是唯一的 POST）。
// 字段名与第 2 期“数据结构”、第 3 期“新增的农事接口”一致；后端接好后只需核对这里。
//   GET  /insurer/home                                         首页（按公司 · 基地分组的可见单元）
//   GET  /insurer/stations/{station_id}/geometries             这个基地可见单元的地理范围
//   GET  /insurer/units/{unit_id}                              档案
//   GET  /insurer/units/{unit_id}/readings                     当前读数
//   GET  /insurer/units/{unit_id}/readings/series?channel_key=&range=24h|7d   曲线
//   GET  /insurer/units/{unit_id}/devices                      设备状态
//   GET  /insurer/alerts?state=open                            跨公司未结束的预警（最多 50 条）
//   GET  /insurer/units/{unit_id}/alerts/{alert_id}            预警详情（带曲线）
//   GET  /insurer/units/{unit_id}/ai                           AI 分析和建议
//   GET  /insurer/units/{unit_id}/documents                    报告和检测资料
//   POST /insurer/units/{unit_id}/media/{asset_id}/access      换文件凭据
//   GET  /insurer/media/{asset_id}/download（带 X-Farm-Media-Grant）  文件本身
// 平台预览：每个请求都带 as_insurer=<保险公司编号>（只有平台超级管理员能用，后端判）。
import { adminApi } from '../api'
import { AdminRequestError, requestFarm } from '../api/http'

export type Category = 'PROFILE' | 'READINGS' | 'DEVICES' | 'ALERTS' | 'AI' | 'RECORDS' | 'PHOTOS' | 'DOCUMENTS' | 'WEATHER'
export type UnitStatus = 'ALERTING' | 'OFFLINE' | null
export interface Geometry { shape: unknown; coordinate_system: string }

export interface HomeUnit {
  unit_id: string; name: string; code: string; unit_type: string; categories: string[]; valid_until: string
  status: UnitStatus
  /** 开了“设备状态”的塘口按离线口径给真或假，其余 null；又预警又离线时 status=ALERTING、offline 仍为真。 */
  offline: boolean | null
  readings: Array<{ metric_code: number; metric_name: string; value_text: string; unit: string }> | null
}
export interface Home {
  insurer: { insurer_id: string; name: string }
  stats: { units: number; alerting: number; offline: number }
  groups: Array<{ organization: { id: string; name: string }; station: { station_id: string; name: string }; units: HomeUnit[] }>
}
export interface Profile {
  unit_id: string; name: string; code: string; unit_type: string; area_value: number | string | null; area_unit: string | null
  station: { station_id: string; name: string }; organization: { id: string; name: string }
  categories: string[]; valid_until: string
  /** 单元本身的状态（farm.production_units.status），不是预警 / 离线。 */
  status: 'ACTIVE' | 'INACTIVE'; species: string[]; geometry: Geometry | null
}
export interface Reading { channel_key: string; metric_code: number; metric_name: string; unit: string; value_text: string; observed_at: string; probe_name: string }
export interface SeriesPoint { t: string; v: number }
/** 后端曲线点的数值是十进制字符串（如 "6.5"，见 alert_settings._num），也可能为 null。 */
export interface RawSeriesPoint { t: string; v: number | string | null }
/** 接收时把曲线点的值转成数字；空值、非数字的点丢掉。 */
export function toPoints(raw: RawSeriesPoint[] | null | undefined): SeriesPoint[] {
  const points: SeriesPoint[] = []
  for (const point of raw ?? []) {
    const v = point.v === null || point.v === '' ? NaN : Number(point.v)
    if (Number.isFinite(v)) points.push({ t: point.t, v })
  }
  return points
}
export type SeriesRange = '24h' | '7d'
export interface Series { range: SeriesRange; points: SeriesPoint[] }
export interface Device {
  name: string; status: string; status_label: string; last_data_at: string | null
  probes: Array<{ name: string; metric_name: string; status: string; status_label: string; last_data_at: string | null }>
}
export interface Alert {
  alert_id: string; unit_id: string; unit_name: string; station_name: string; organization_name: string
  metric_name: string; unit: string; severity: string; condition: string; handling: string; display_state: string
  last_value: string | number | null; peak_value: string | number | null
  opened_at: string; recovered_at: string | null; duration_minutes: number | null
}
export interface AlertDetail extends Alert { series: SeriesPoint[] | null }
export interface AnalysisItem { key?: string; label?: string; unit?: string; grade?: string; value_text?: string; low_text?: string; high_text?: string; extra_text?: string }
export interface Analysis {
  status: string; level: 'LOW' | 'MEDIUM' | 'HIGH' | null; analyzed_at: string
  conclusion: string | null; advice: string | null; limitation: string
  items: AnalysisItem[]; inputs: Array<{ label: string; value_text: string; observed_at: string | null }> | null
}
export interface Advice { title: string; content: string; severity: string; generated_at: string; valid_until: string | null }
export interface Report { report_id: string; title: string; report_type: string; date_from: string; date_to: string; updated_at: string; asset_id: string }
// category：资质证照 QUALIFICATION / 检测报告 LAB_REPORT / 其他 OTHER（062 起后端返回；保险只拿得到塘级资料）
export interface LabDocument { document_id: string; title: string; category?: 'QUALIFICATION' | 'LAB_REPORT' | 'OTHER'; updated_at: string; asset_id: string; content_type: string }
export interface GeometryItem { unit_id: string; name: string; unit_type: string; geometry: Geometry | null }
export interface MediaAccess { url: string; headers: { 'X-Farm-Media-Grant': string }; expires_at: string }

/* ———————— 传输层：默认走农事接口（Cookie 凭据、写请求带 CSRF）；演示模式换成内存实现 ———————— */

export interface InsurerScreenTransport {
  /** path 不带 /api/iot/farm/v1 前缀，带查询串。 */
  get<T>(path: string): Promise<T>
  post<T>(path: string, body: Record<string, unknown>): Promise<T>
  /** 带凭据头取文件；path 不带前缀。 */
  blob(path: string, headers: Record<string, string>): Promise<Blob>
}
const FARM_PREFIX = '/api/iot/farm/v1'
export const farmInsurerTransport: InsurerScreenTransport = {
  get: path => requestFarm(path),
  post: (path, body) => requestFarm(path, { method: 'POST', body: JSON.stringify(body) }),
  async blob(path, headers) {
    let response: Response
    try { response = await fetch(FARM_PREFIX + path, { method: 'GET', credentials: 'include', redirect: 'error', headers: { Accept: 'image/*, application/pdf', ...headers } }) }
    catch { throw new AdminRequestError('ADMIN_NETWORK_UNAVAILABLE', undefined, '文件暂时无法读取，请重试。') }
    if (response.status !== 200) {
      const payload = await response.json().catch(() => ({})) as { error?: { reason_code?: string } }
      if (response.status === 401) window.dispatchEvent(new Event('huahai-admin-session-ended'))
      throw new AdminRequestError(payload.error?.reason_code ?? `ADMIN_HTTP_${response.status}`, undefined, undefined, response.status)
    }
    return response.blob()
  },
}
let transport: InsurerScreenTransport | null = null
/** 本机样张 / 测试：换成别的实现；传 null 恢复默认。 */
export function setInsurerScreenTransport(next: InsurerScreenTransport | null) { transport = next }
const current = () => transport ?? (adminApi.mode === 'demo' ? demoInsurerScreenTransport : farmInsurerTransport)

const enc = encodeURIComponent
/** 拿不到（不是保险人员、授权收回、保险公司停用等一律 404）：这时不能再显示旧内容。网络错误、5xx 不算。 */
export function isGone(reason: unknown): boolean {
  const value = reason && typeof reason === 'object' ? reason as { status?: unknown; reasonCode?: unknown } : null
  return value?.status === 404 || value?.reasonCode === 'RESOURCE_NOT_FOUND'
}
const DOWNLOAD = /^\/api\/iot\/farm\/v1(\/insurer\/media\/[A-Za-z0-9_-]{1,128}\/download)$/

/** 每个接口一个函数；asInsurer 有值时每个请求都带 as_insurer（平台预览）。 */
export function insurerScreenApi(asInsurer?: string | null) {
  const withAs = (path: string) => asInsurer ? `${path}${path.includes('?') ? '&' : '?'}as_insurer=${enc(asInsurer)}` : path
  const get = <T,>(path: string) => current().get<T>(withAs(path))
  const unit = (id: string) => `/insurer/units/${enc(id)}`
  const mediaAccess = (unitId: string, assetId: string) => current().post<MediaAccess>(withAs(`${unit(unitId)}/media/${enc(assetId)}/access`), {})
  return {
    home: () => get<Home>('/insurer/home'),
    geometries: (stationId: string) => get<{ items: GeometryItem[] }>(`/insurer/stations/${enc(stationId)}/geometries`),
    profile: (unitId: string) => get<Profile>(unit(unitId)),
    readings: (unitId: string) => get<{ available: boolean; items: Reading[] }>(`${unit(unitId)}/readings`),
    series: (unitId: string, channelKey: string, range: SeriesRange) => get<Omit<Series, 'points'> & { points: RawSeriesPoint[] }>(`${unit(unitId)}/readings/series?channel_key=${enc(channelKey)}&range=${range}`)
      .then((data): Series => ({ ...data, points: toPoints(data.points) })),
    devices: (unitId: string) => get<{ available: boolean; items: Device[] }>(`${unit(unitId)}/devices`),
    openAlerts: () => get<{ items: Alert[]; more: boolean }>('/insurer/alerts?state=open'),
    alert: (unitId: string, alertId: string) => get<Omit<AlertDetail, 'series'> & { series: RawSeriesPoint[] | null }>(`${unit(unitId)}/alerts/${enc(alertId)}`)
      .then((data): AlertDetail => ({ ...data, series: data.series === null ? null : toPoints(data.series) })),
    ai: (unitId: string) => get<{ available: boolean; analysis: Analysis | null; advice: Advice[] }>(`${unit(unitId)}/ai`),
    documents: (unitId: string) => get<{ available: boolean; reports: Report[]; lab_documents: LabDocument[] }>(`${unit(unitId)}/documents`),
    mediaAccess,
    /** 换凭据 → 带凭据头取文件 → 新标签页打开。标签页在点击时同步打开，避免被浏览器拦下。 */
    async openDocument(unitId: string, assetId: string) {
      const tab = typeof window.open === 'function' ? window.open('', '_blank') : null
      try {
        const access = await mediaAccess(unitId, assetId)
        const match = typeof access?.url === 'string' ? DOWNLOAD.exec(access.url) : null
        const grant = access?.headers?.['X-Farm-Media-Grant']
        if (!match || typeof grant !== 'string' || !grant) throw new AdminRequestError('MEDIA_ACCESS_INVALID')
        const blob = await current().blob(withAs(match[1]), { 'X-Farm-Media-Grant': grant })
        const url = URL.createObjectURL(blob)
        if (tab) { tab.opener = null; tab.location.href = url }
        else { const anchor = document.createElement('a'); anchor.href = url; anchor.target = '_blank'; anchor.rel = 'noopener'; anchor.click() }
        window.setTimeout(() => URL.revokeObjectURL(url), 60_000)
      } catch (reason) {
        tab?.close()
        throw reason
      }
    },
  }
}
export type InsurerScreenApi = ReturnType<typeof insurerScreenApi>

/* ———————— 演示数据（VITE_ADMIN_MODE=demo）：公司、塘、读数都是示例 ———————— */

const HOUR = 3_600_000
const iso = (ms: number) => new Date(ms).toISOString()
const ring = (lon: number, lat: number, w: number, h: number) => [[lon, lat], [lon + w, lat], [lon + w, lat + h], [lon, lat + h], [lon, lat]]
const ALL: Category[] = ['PROFILE', 'READINGS', 'DEVICES', 'ALERTS', 'AI', 'DOCUMENTS', 'WEATHER']
const DEMO_UNITS = [
  { unit_id: 'demo-u1', name: '3 号塘', code: 'P3', unit_type: 'POND', station: 0, categories: ALL, status: 'ALERTING' as UnitStatus, offline: true, shape: ring(113.3000, 22.1000, 0.0012, 0.0008), dissolved: '3.1' },
  { unit_id: 'demo-u2', name: '4 号塘', code: 'P4', unit_type: 'POND', station: 0, categories: ALL, status: null, offline: false, shape: ring(113.3015, 22.1000, 0.0010, 0.0008), dissolved: '6.4' },
  { unit_id: 'demo-u3', name: '5 号塘', code: 'P5', unit_type: 'POND', station: 0, categories: ['PROFILE', 'READINGS', 'DEVICES'] as Category[], status: 'OFFLINE' as UnitStatus, offline: true, shape: ring(113.3000, 22.1011, 0.0025, 0.0007), dissolved: '5.8' },
  { unit_id: 'demo-u4', name: '东边地块', code: 'F1', unit_type: 'FIELD', station: 0, categories: ['PROFILE'] as Category[], status: null, offline: null, shape: null, dissolved: '' },
  { unit_id: 'demo-u5', name: '1 号塘', code: 'P1', unit_type: 'POND', station: 1, categories: ['PROFILE', 'READINGS'] as Category[], status: null, offline: null, shape: null, dissolved: '7.0' },
]
const DEMO_STATIONS = [
  { organization: { id: 'demo-o1', name: '华海公司' }, station: { station_id: 'demo-s1', name: '永兴基地' } },
  { organization: { id: 'demo-o2', name: '南沙水产' }, station: { station_id: 'demo-s2', name: '万顷沙基地' } },
]
function demoSeries(range: SeriesRange, base: number): RawSeriesPoint[] {
  const count = range === '24h' ? 48 : 84, step = range === '24h' ? HOUR / 2 : 2 * HOUR, now = Date.now()
  return Array.from({ length: count }, (_, index) => ({ t: iso(now - (count - 1 - index) * step), v: String(Math.round((base + Math.sin(index / 5) * 0.8) * 100) / 100) }))
}

export const demoInsurerScreenTransport: InsurerScreenTransport = {
  async get<T>(raw: string): Promise<T> {
    const [path, query = ''] = raw.split('?')
    const params = new URLSearchParams(query)
    const now = Date.now()
    const found = (id: string) => { const item = DEMO_UNITS.find(u => u.unit_id === id); if (!item) throw new AdminRequestError('RESOURCE_NOT_FOUND', undefined, undefined, 404); return item }
    const answer = (value: unknown) => value as T
    if (path === '/insurer/home') return answer({
      insurer: { insurer_id: params.get('as_insurer') ?? 'demo-i1', name: '保险公司甲' },
      stats: { units: DEMO_UNITS.length, alerting: 1, offline: 1 },
      groups: DEMO_STATIONS.map((station, index) => ({ ...station, units: DEMO_UNITS.filter(u => u.station === index).map(u => ({
        unit_id: u.unit_id, name: u.name, code: u.code, unit_type: u.unit_type, categories: u.categories, valid_until: '2027-11-16', status: u.status, offline: u.offline,
        readings: u.unit_type === 'POND' && u.categories.includes('READINGS') ? [{ metric_code: 41206, metric_name: '溶解氧', value_text: u.dissolved, unit: 'mg/L' }] : null,
      })) })),
    } satisfies Home)
    let match = /^\/insurer\/stations\/([^/]+)\/geometries$/.exec(path)
    if (match) {
      const index = DEMO_STATIONS.findIndex(s => s.station.station_id === decodeURIComponent(match![1]))
      return answer({ items: DEMO_UNITS.filter(u => u.station === index).map(u => ({ unit_id: u.unit_id, name: u.name, unit_type: u.unit_type, geometry: u.shape ? { shape: u.shape, coordinate_system: 'GCJ02' } : null })) })
    }
    if (path === '/insurer/alerts') return answer({ more: false, items: [{
      alert_id: 'demo-a1', unit_id: 'demo-u1', unit_name: '3 号塘', station_name: '永兴基地', organization_name: '华海公司', metric_name: '溶解氧', unit: 'mg/L',
      severity: 'WARNING', condition: 'ACTIVE', handling: 'CLAIMED', display_state: 'CLAIMED', last_value: '3.1', peak_value: '2.8',
      opened_at: iso(now - 2 * HOUR), recovered_at: null, duration_minutes: 120,
    }] })
    match = /^\/insurer\/units\/([^/]+)(\/.*)?$/.exec(path)
    if (!match) throw new AdminRequestError('RESOURCE_NOT_FOUND', undefined, undefined, 404)
    const u = found(decodeURIComponent(match[1])), rest = match[2] ?? ''
    const pond = u.unit_type === 'POND'
    if (rest === '') return answer({
      unit_id: u.unit_id, name: u.name, code: u.code, unit_type: u.unit_type, area_value: pond ? 12 : 30, area_unit: '亩',
      station: DEMO_STATIONS[u.station].station, organization: DEMO_STATIONS[u.station].organization, categories: u.categories, valid_until: '2027-11-16',
      status: 'ACTIVE', species: pond ? ['南美白对虾'] : [], geometry: u.shape ? { shape: u.shape, coordinate_system: 'GCJ02' } : null,
    } satisfies Profile)
    if (rest === '/readings') return answer({ available: pond, items: pond ? [
      { channel_key: 'demo-g1~do', metric_code: 41206, metric_name: '溶解氧', unit: 'mg/L', value_text: u.dissolved, observed_at: iso(now - 5 * 60_000), probe_name: '溶氧探头' },
      { channel_key: 'demo-g1~temp', metric_code: 41201, metric_name: '水温', unit: '℃', value_text: '24.6', observed_at: iso(now - 5 * 60_000), probe_name: '溶氧探头' },
      { channel_key: 'demo-g1~ph', metric_code: 41202, metric_name: 'pH', unit: '', value_text: '7.8', observed_at: iso(now - 5 * 60_000), probe_name: 'pH 探头' },
    ] : [] })
    if (rest === '/readings/series') { const range = params.get('range') === '7d' ? '7d' : '24h'; return answer({ range, points: demoSeries(range, params.get('channel_key')?.endsWith('temp') ? 24 : params.get('channel_key')?.endsWith('ph') ? 7.8 : Number(u.dissolved) || 6) }) }
    if (rest === '/devices') return answer({ available: pond, items: pond ? [{
      name: '1 号采集盒', status: u.status === 'OFFLINE' ? 'OFFLINE' : 'NORMAL', status_label: u.status === 'OFFLINE' ? '离线' : '正常', last_data_at: iso(now - (u.status === 'OFFLINE' ? 9 * HOUR : 5 * 60_000)),
      probes: [{ name: '溶氧探头', metric_name: '溶解氧', status: u.status === 'OFFLINE' ? 'OFFLINE' : 'NORMAL', status_label: u.status === 'OFFLINE' ? '离线' : '正常', last_data_at: iso(now - (u.status === 'OFFLINE' ? 9 * HOUR : 5 * 60_000)) }],
    }] : [] })
    match = /^\/alerts\/([^/]+)$/.exec(rest)
    if (match) return answer({
      alert_id: 'demo-a1', unit_id: u.unit_id, unit_name: u.name, station_name: '永兴基地', organization_name: '华海公司', metric_name: '溶解氧', unit: 'mg/L',
      severity: 'WARNING', condition: 'ACTIVE', handling: 'CLAIMED', display_state: 'CLAIMED', last_value: '3.1', peak_value: '2.8',
      opened_at: iso(now - 2 * HOUR), recovered_at: null, duration_minutes: 120, series: demoSeries('24h', 4),
    } satisfies Omit<AlertDetail, 'series'> & { series: RawSeriesPoint[] })
    if (rest === '/ai') return answer({ available: pond, analysis: pond ? {
      status: 'OK', level: 'MEDIUM', analyzed_at: iso(now - HOUR), conclusion: '夜间溶氧偏低，氨氮有上升趋势。', advice: '凌晨开足增氧，减少一次投喂。', limitation: '按溶氧、水温、pH 推算，未做化验。',
      items: [{ key: 'tan', label: '总氨氮', unit: 'mg/L', grade: 'ROUGH', low_text: '0.4', high_text: '0.9' }, { key: 'no2', label: '亚硝酸盐', unit: 'mg/L', grade: 'ROUGH', value_text: '0.12' }], inputs: null,
    } : null, advice: pond ? [{ title: '凌晨增氧', content: '02:00–06:00 开增氧机。', severity: 'MEDIUM', generated_at: iso(now - HOUR), valid_until: null }] : [] })
    if (rest === '/documents') return answer({ available: pond, reports: pond ? [{ report_id: 'demo-r1', title: '11 月养殖报告', report_type: 'MONTHLY', date_from: '2026-11-01', date_to: '2026-11-30', updated_at: iso(now - 24 * HOUR), asset_id: 'demo-asset-1' }] : [],
      lab_documents: pond ? [
        { document_id: 'demo-d1', title: '水质检测报告', category: 'LAB_REPORT', updated_at: iso(now - 72 * HOUR), asset_id: 'demo-asset-2', content_type: 'application/pdf' },
        { document_id: 'demo-d2', title: '水产养殖证', category: 'QUALIFICATION', updated_at: iso(now - 240 * HOUR), asset_id: 'demo-asset-3', content_type: 'application/pdf' },
        { document_id: 'demo-d3', title: '苗种来源说明', category: 'OTHER', updated_at: iso(now - 120 * HOUR), asset_id: 'demo-asset-4', content_type: 'application/pdf' },
      ] satisfies LabDocument[] : [] })
    throw new AdminRequestError('RESOURCE_NOT_FOUND', undefined, undefined, 404)
  },
  async post<T>(raw: string): Promise<T> {
    const match = /^\/insurer\/units\/[^/]+\/media\/([^/?]+)\/access/.exec(raw)
    if (!match) throw new AdminRequestError('RESOURCE_NOT_FOUND', undefined, undefined, 404)
    return { url: `/api/iot/farm/v1/insurer/media/${match[1]}/download`, headers: { 'X-Farm-Media-Grant': 'demo' }, expires_at: iso(Date.now() + 120_000) } as T
  },
  async blob() { return new Blob(['演示文件：这里在正式环境里是报告或检测资料原件。'], { type: 'text/plain;charset=utf-8' }) },
}
