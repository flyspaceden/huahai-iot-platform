// 保险大屏的数据：全部来自农事侧 /api/iot/farm/v1/insurer/…（身份级会话、只读；换文件凭据是唯一的 POST）。
// 字段名与第 2 期“数据结构”、第 3 期“新增的农事接口”一致；后端接好后只需核对这里。
//   GET  /insurer/home                                         首页（按公司 · 基地分组的可见单元）
//   GET  /insurer/stations/{station_id}/geometries             这个基地可见单元的地理范围
//   GET  /insurer/units/{unit_id}                              档案
//   GET  /insurer/units/{unit_id}/readings                     当前读数
//   GET  /insurer/units/{unit_id}/readings/series?channel_key=&range=24h|7d   曲线
//   GET  /insurer/units/{unit_id}/devices                      设备状态
//   GET  /insurer/units/{unit_id}/weather                      基地天气、预报和气象站实测（observed）
//   GET  /insurer/alerts?state=open                            跨公司未结束的预警（最多 50 条）
//   GET  /insurer/units/{unit_id}/alerts/{alert_id}            预警详情（带曲线）
//   GET  /insurer/units/{unit_id}/ai                           AI 分析和建议
//   GET  /insurer/units/{unit_id}/records                      记录（地块只用其中的 planting：种植记录；第 4 期）
//   GET  /insurer/units/{unit_id}/documents                    报告和检测资料
//   GET  /insurer/units/{unit_id}/soil-nutrients               地块最近一次土壤化验的氮磷钾（归“报告和检测资料”；第 3 期）
//   GET  /insurer/units/{unit_id}/cameras                      地块相机视角（种类 CAMERA，只有地块）
//   GET  /insurer/units/{unit_id}/cameras/{view_id}/photos?before=&limit=12   一个视角的照片（往前翻页）
//   POST /insurer/units/{unit_id}/media/{asset_id}/access      换文件凭据（报告、资料原件、相机照片共用）
//   GET  /insurer/media/{asset_id}/download（带 X-Farm-Media-Grant）  文件本身
// 平台预览：每个请求都带 as_insurer=<保险公司编号>（只有平台超级管理员能用，后端判）。
import { adminApi } from '../api'
import { AdminRequestError, requestFarm } from '../api/http'

export type Category = 'PROFILE' | 'READINGS' | 'DEVICES' | 'ALERTS' | 'AI' | 'RECORDS' | 'PHOTOS' | 'DOCUMENTS' | 'WEATHER' | 'CAMERA'
export type UnitStatus = 'ALERTING' | 'OFFLINE' | null
export interface Geometry { shape: unknown; coordinate_system: string }

export interface HomeUnit {
  unit_id: string; name: string; code: string; unit_type: string; categories: string[]; valid_until: string
  status: UnitStatus
  /** 开了“设备状态”的塘口按离线口径给真或假，其余 null；又预警又离线时 status=ALERTING、offline 仍为真。 */
  offline: boolean | null
  readings: Array<{ metric_code: number; metric_name: string; value_text: string; unit: string }> | null
  /** 开了“摄像头照片”（CAMERA，只有地块）且有在用视角时为真，其余假。 */
  has_cameras?: boolean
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
  /** 地块的作物（第 2 期起后端给；没填、或是塘口时为 null）。地块的 species 是 [crop.name]。 */
  crop?: { code: string; name: string } | null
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
  /** 天气预警的 unit_id 是这个基地里能看预警的单元中名字排第一的那个（只用于跳详情），unit_name 为 null。 */
  alert_id: string; unit_id: string; unit_name: string | null; station_name: string; organization_name: string
  metric_name: string; unit: string; severity: string; condition: string; handling: string; display_state: string
  last_value: string | number | null; peak_value: string | number | null
  opened_at: string; recovered_at: string | null; duration_minutes: number | null
  /** 第 4 期：水质预警 / 土壤预警 / 暴雨·大风·高温·低温预警；place 只有天气预警有（“某某基地（全基地）”）。 */
  title?: string; place?: string | null
  /** 终审：WATER / WEATHER；unit_type 塘口 POND、地块 FIELD、天气 null。旧接口没有这两个字段，页面按 place / title 推断兜底（见 model.sideOf）。 */
  kind?: 'WATER' | 'WEATHER'; unit_type?: 'POND' | 'FIELD' | null
}
/** 保险看到的一条种植记录（不含作废的；不给照片，只给张数）。 */
export interface InsurerPlanting {
  record_id: string; type_label: string; occurred_at: string; note: string | null
  material_name: string | null; material_amount: string | null; photo_count: number; recorder_name: string | null
}
/** 记录接口：地块只用 planting（cycles / daily / events 为空）；塘口 planting 为 null。 */
export interface UnitRecords { available: boolean; planting: { items: InsurerPlanting[]; next_cursor: string | null } | null }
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
/** 气象站实测的一项（后端 weather_observed.read）：七项顺序固定，标签、单位照平台指标登记，前端不改名。 */
export interface ObservedItem {
  code: string; label: string; value_text: string | null; unit: string | null; observed_at: string | null
  /** 30 分钟内 AVAILABLE；30 分钟到 6 小时 STALE（照样给值和时间）；再早 NO_DATA。 */
  state: 'AVAILABLE' | 'STALE' | 'NO_DATA'
  /** 只有雨量有：近 24 小时里有中断，实际可能更多。 */
  incomplete?: boolean
}
/** 基地没配气象站时 configured=false、items 为空；后端读实测出错时 {configured:true, items:[], error:true}。 */
export interface Observed { configured: boolean; station_name?: string | null; items: ObservedItem[]; error?: boolean }
/** 天气接口：现有的实时天气和预报原样透传（这里不用），加上气象站实测 observed。 */
export interface UnitWeather { station_name: string; current: unknown; forecast: unknown; observed?: Observed }
/** 氮磷钾的一项（后端 soil_nutrients.items）：固定三项、顺序 N/P/K；没化验的项 value_text、grade、grade_label 为 null。 */
export interface SoilNutrientItem {
  code: 'N' | 'P' | 'K'; element: string; name: string; value_text: string | null; unit: string
  grade: number | null; grade_label: string | null; hint: string
}
/** 结构 B（soil_nutrient_reads.latest）：没有化验时只有 {available:false, items:[]}。basis 不直接显示（见 model.NUTRIENT_BASIS）。 */
export interface SoilNutrients {
  available: boolean; sampled_on?: string | null; institution?: string | null; document_id?: string; asset_id?: string
  stale?: boolean; basis?: string; items: SoilNutrientItem[]
}
export interface GeometryItem { unit_id: string; name: string; unit_type: string; geometry: Geometry | null }
export interface MediaAccess { url: string; headers: { 'X-Farm-Media-Grant': string }; expires_at: string }

/* ———————— 传输层：默认走农事接口（Cookie 凭据、写请求带 CSRF）；演示模式换成内存实现 ———————— */

export interface InsurerScreenTransport {
  /** path 不带 /api/iot/farm/v1 前缀，带查询串。signal 只有相机照片面板传（关窗、换视角时中止）。 */
  get<T>(path: string, signal?: AbortSignal): Promise<T>
  post<T>(path: string, body: Record<string, unknown>, signal?: AbortSignal): Promise<T>
  /** 带凭据头取文件；path 不带前缀。 */
  blob(path: string, headers: Record<string, string>, signal?: AbortSignal): Promise<Blob>
}
const FARM_PREFIX = '/api/iot/farm/v1'
export const farmInsurerTransport: InsurerScreenTransport = {
  get: (path, signal) => requestFarm(path, { signal }),
  post: (path, body, signal) => requestFarm(path, { method: 'POST', body: JSON.stringify(body), signal }),
  async blob(path, headers, signal) {
    let response: Response
    try { response = await fetch(FARM_PREFIX + path, { method: 'GET', signal, credentials: 'include', redirect: 'error', headers: { Accept: 'image/*, application/pdf', ...headers } }) }
    catch (error) { if (signal?.aborted) throw error; throw new AdminRequestError('ADMIN_NETWORK_UNAVAILABLE', undefined, '文件暂时无法读取，请重试。') }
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
  const get = <T,>(path: string, signal?: AbortSignal) => current().get<T>(withAs(path), signal)
  const unit = (id: string) => `/insurer/units/${enc(id)}`
  const mediaAccess = (unitId: string, assetId: string, signal?: AbortSignal) => current().post<MediaAccess>(withAs(`${unit(unitId)}/media/${enc(assetId)}/access`), {}, signal)
  /** 换凭据 → 核对下载地址和凭据 → 带凭据头取文件本身。 */
  async function mediaBlob(unitId: string, assetId: string, signal?: AbortSignal): Promise<Blob> {
    const access = await mediaAccess(unitId, assetId, signal)
    const match = typeof access?.url === 'string' ? DOWNLOAD.exec(access.url) : null
    const grant = access?.headers?.['X-Farm-Media-Grant']
    if (!match || typeof grant !== 'string' || !grant) throw new AdminRequestError('MEDIA_ACCESS_INVALID')
    return current().blob(withAs(match[1]), { 'X-Farm-Media-Grant': grant }, signal)
  }
  return {
    home: () => get<Home>('/insurer/home'),
    geometries: (stationId: string) => get<{ items: GeometryItem[] }>(`/insurer/stations/${enc(stationId)}/geometries`),
    profile: (unitId: string) => get<Profile>(unit(unitId)),
    readings: (unitId: string) => get<{ available: boolean; items: Reading[] }>(`${unit(unitId)}/readings`),
    series: (unitId: string, channelKey: string, range: SeriesRange) => get<Omit<Series, 'points'> & { points: RawSeriesPoint[] }>(`${unit(unitId)}/readings/series?channel_key=${enc(channelKey)}&range=${range}`)
      .then((data): Series => ({ ...data, points: toPoints(data.points) })),
    devices: (unitId: string) => get<{ available: boolean; items: Device[] }>(`${unit(unitId)}/devices`),
    weather: (unitId: string) => get<UnitWeather>(`${unit(unitId)}/weather`),
    openAlerts: () => get<{ items: Alert[]; more: boolean }>('/insurer/alerts?state=open'),
    alert: (unitId: string, alertId: string) => get<Omit<AlertDetail, 'series'> & { series: RawSeriesPoint[] | null }>(`${unit(unitId)}/alerts/${enc(alertId)}`)
      .then((data): AlertDetail => ({ ...data, series: data.series === null ? null : toPoints(data.series) })),
    records: (unitId: string) => get<UnitRecords>(`${unit(unitId)}/records`),
    ai: (unitId: string) => get<{ available: boolean; analysis: Analysis | null; advice: Advice[] }>(`${unit(unitId)}/ai`),
    documents: (unitId: string) => get<{ available: boolean; reports: Report[]; lab_documents: LabDocument[] }>(`${unit(unitId)}/documents`),
    soilNutrients: (unitId: string) => get<SoilNutrients>(`${unit(unitId)}/soil-nutrients`),
    mediaAccess,
    /** 地块相机（种类 CAMERA）：视角、一页照片、一张图片（原图或缩略图）的字节。404 只表示这一份看不了，由照片面板显示。 */
    cameras: (unitId: string, signal?: AbortSignal) => get<{ views?: unknown }>(`${unit(unitId)}/cameras`, signal),
    cameraPhotos: (unitId: string, viewId: string, before: string | null, signal?: AbortSignal) => {
      const query = new URLSearchParams({ limit: '12' })
      if (before) query.set('before', before)
      return get<{ items?: unknown; next_before?: unknown }>(`${unit(unitId)}/cameras/${enc(viewId)}/photos?${query}`, signal)
    },
    cameraImage: mediaBlob,
    /** 换凭据 → 带凭据头取文件 → 新标签页打开。标签页在点击时同步打开，避免被浏览器拦下。 */
    async openDocument(unitId: string, assetId: string) {
      const tab = typeof window.open === 'function' ? window.open('', '_blank') : null
      try {
        const blob = await mediaBlob(unitId, assetId)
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
  { unit_id: 'demo-u4', name: '荔枝一区', code: 'F1', unit_type: 'FIELD', station: 0, categories: ['PROFILE', 'READINGS', 'DEVICES', 'ALERTS', 'RECORDS', 'DOCUMENTS', 'WEATHER'] as Category[], status: null, offline: false, shape: ring(113.3030, 22.1000, 0.0010, 0.0016), dissolved: '' },
  { unit_id: 'demo-u6', name: '荔枝二区', code: 'F2', unit_type: 'FIELD', station: 0, categories: ['PROFILE'] as Category[], status: null, offline: null, shape: null, dissolved: '' },
  { unit_id: 'demo-u5', name: '1 号塘', code: 'P1', unit_type: 'POND', station: 1, categories: ['PROFILE', 'READINGS'] as Category[], status: null, offline: null, shape: null, dissolved: '7.0' },
]
const DEMO_STATIONS = [
  { organization: { id: 'demo-o1', name: '华海公司' }, station: { station_id: 'demo-s1', name: '示例基地' } },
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
        readings: !u.categories.includes('READINGS') ? null : u.unit_type === 'POND' ? [{ metric_code: 41206, metric_name: '溶解氧', value_text: u.dissolved, unit: 'mg/L' }]
          : u.unit_type === 'FIELD' ? [{ metric_code: 41302, metric_name: '土壤湿度', value_text: '24.6', unit: '%VWC' }] : null,
      })) })),
    } satisfies Home)
    let match = /^\/insurer\/stations\/([^/]+)\/geometries$/.exec(path)
    if (match) {
      const index = DEMO_STATIONS.findIndex(s => s.station.station_id === decodeURIComponent(match![1]))
      return answer({ items: DEMO_UNITS.filter(u => u.station === index).map(u => ({ unit_id: u.unit_id, name: u.name, unit_type: u.unit_type, geometry: u.shape ? { shape: u.shape, coordinate_system: 'GCJ02' } : null })) })
    }
    if (path === '/insurer/alerts') return answer({ more: false, items: [{
      alert_id: 'demo-a1', unit_id: 'demo-u1', unit_name: '3 号塘', station_name: '示例基地', organization_name: '华海公司', metric_name: '溶解氧', unit: 'mg/L',
      severity: 'WARNING', condition: 'ACTIVE', handling: 'CLAIMED', display_state: 'CLAIMED', last_value: '3.1', peak_value: '2.8',
      opened_at: iso(now - 2 * HOUR), recovered_at: null, duration_minutes: 120, title: '水质预警', place: null,
    }, {
      alert_id: 'demo-a2', unit_id: 'demo-u4', unit_name: '荔枝一区', station_name: '示例基地', organization_name: '华海公司', metric_name: '土壤湿度', unit: '%VWC',
      severity: 'WARNING', condition: 'ACTIVE', handling: 'NONE', display_state: 'OPEN', last_value: '14.8', peak_value: '14.2',
      opened_at: iso(now - 5 * HOUR), recovered_at: null, duration_minutes: 300, title: '土壤预警', place: null,
    }] })
    match = /^\/insurer\/units\/([^/]+)(\/.*)?$/.exec(path)
    if (!match) throw new AdminRequestError('RESOURCE_NOT_FOUND', undefined, undefined, 404)
    const u = found(decodeURIComponent(match[1])), rest = match[2] ?? ''
    const pond = u.unit_type === 'POND', field = u.unit_type === 'FIELD'
    if (rest === '') return answer({
      unit_id: u.unit_id, name: u.name, code: u.code, unit_type: u.unit_type, area_value: pond ? 12 : 30, area_unit: '亩',
      station: DEMO_STATIONS[u.station].station, organization: DEMO_STATIONS[u.station].organization, categories: u.categories, valid_until: '2027-11-16',
      status: 'ACTIVE', species: pond ? ['南美白对虾'] : field ? ['荔枝'] : [], geometry: u.shape ? { shape: u.shape, coordinate_system: 'GCJ02' } : null,
      crop: field ? { code: 'lychee', name: '荔枝' } : null,
    } satisfies Profile)
    if (rest === '/readings' && field) return answer({ available: true, items: [
      { channel_key: 'demo-g4~sm', metric_code: 41302, metric_name: '土壤湿度', unit: '%VWC', value_text: '24.6', observed_at: iso(now - 12 * 60_000), probe_name: '土壤探头' },
      { channel_key: 'demo-g4~st', metric_code: 41301, metric_name: '土壤温度', unit: '℃', value_text: '21.3', observed_at: iso(now - 12 * 60_000), probe_name: '土壤探头' },
      { channel_key: 'demo-g4~ec', metric_code: 41303, metric_name: '土壤电导率', unit: 'mS/cm', value_text: '0.42', observed_at: iso(now - 12 * 60_000), probe_name: '土壤探头' },
      { channel_key: 'demo-g4~ph', metric_code: 41304, metric_name: '土壤pH', unit: '—', value_text: '5.6', observed_at: iso(now - 12 * 60_000), probe_name: '土壤探头' },
    ] satisfies Reading[] })
    if (rest === '/readings') return answer({ available: pond, items: pond ? [
      { channel_key: 'demo-g1~do', metric_code: 41206, metric_name: '溶解氧', unit: 'mg/L', value_text: u.dissolved, observed_at: iso(now - 5 * 60_000), probe_name: '溶氧探头' },
      { channel_key: 'demo-g1~temp', metric_code: 41201, metric_name: '水温', unit: '℃', value_text: '24.6', observed_at: iso(now - 5 * 60_000), probe_name: '溶氧探头' },
      { channel_key: 'demo-g1~ph', metric_code: 41202, metric_name: 'pH', unit: '', value_text: '7.8', observed_at: iso(now - 5 * 60_000), probe_name: 'pH 探头' },
    ] : [] })
    if (rest === '/readings/series') {
      const range = params.get('range') === '7d' ? '7d' : '24h', key = params.get('channel_key') ?? ''
      const base = field ? ({ sm: 24.6, st: 21.3, ec: 0.42, ph: 5.6 } as Record<string, number>)[key.split('~')[1]] ?? 20
        : key.endsWith('temp') ? 24 : key.endsWith('ph') ? 7.8 : Number(u.dissolved) || 6
      return answer({ range, points: demoSeries(range, base) })
    }
    if (rest === '/devices' && field) return answer({ available: true, items: [
      { name: '1 号采集盒', status: 'NORMAL', status_label: '正常', last_data_at: iso(now - 12 * 60_000), probes: [{ name: '土壤探头', metric_name: '土壤湿度', status: 'NORMAL', status_label: '正常', last_data_at: iso(now - 12 * 60_000) }] },
      { name: '气象站', status: 'DELAYED', status_label: '数据延迟', last_data_at: iso(now - 50 * 60_000), probes: [] },
    ] satisfies Device[] })
    if (rest === '/weather') return answer({ station_name: DEMO_STATIONS[u.station].station.name, current: null, forecast: null, observed: {
      configured: true, station_name: '基地气象站', items: [
        { code: 'air_temp', label: '空气温度', value_text: '23.4', unit: '℃', observed_at: iso(now - 3 * 60_000), state: 'AVAILABLE' },
        { code: 'humidity', label: '相对湿度', value_text: '71', unit: '%', observed_at: iso(now - 3 * 60_000), state: 'AVAILABLE' },
        { code: 'pressure', label: '大气压力', value_text: null, unit: 'hPa', observed_at: null, state: 'NO_DATA' },
        { code: 'wind_speed', label: '风速', value_text: '2.1', unit: 'm/s', observed_at: iso(now - 50 * 60_000), state: 'STALE' },
        { code: 'wind_dir', label: '风向', value_text: '东北', unit: null, observed_at: iso(now - 3 * 60_000), state: 'AVAILABLE' },
        { code: 'rain_24h', label: '近 24 小时雨量', value_text: '12.6', unit: 'mm', observed_at: iso(now - 3 * 60_000), state: 'AVAILABLE', incomplete: true },
        { code: 'light', label: '光照强度', value_text: '38200', unit: 'lux', observed_at: iso(now - 3 * HOUR), state: 'STALE' },
      ],
    } } satisfies UnitWeather)
    if (rest === '/devices') return answer({ available: pond, items: pond ? [{
      name: '1 号采集盒', status: u.status === 'OFFLINE' ? 'OFFLINE' : 'NORMAL', status_label: u.status === 'OFFLINE' ? '离线' : '正常', last_data_at: iso(now - (u.status === 'OFFLINE' ? 9 * HOUR : 5 * 60_000)),
      probes: [{ name: '溶氧探头', metric_name: '溶解氧', status: u.status === 'OFFLINE' ? 'OFFLINE' : 'NORMAL', status_label: u.status === 'OFFLINE' ? '离线' : '正常', last_data_at: iso(now - (u.status === 'OFFLINE' ? 9 * HOUR : 5 * 60_000)) }],
    }] : [] })
    if (rest === '/records') return answer({ available: pond || field, planting: field ? { next_cursor: null, items: [
      { record_id: 'demo-p1', type_label: '施肥', occurred_at: iso(now - 26 * HOUR), note: '树盘开沟施肥', material_name: '复合肥', material_amount: '25 公斤', photo_count: 2, recorder_name: '基地管理员' },
      { record_id: 'demo-p2', type_label: '巡园', occurred_at: iso(now - 72 * HOUR), note: '叶片正常，未见虫害', material_name: null, material_amount: null, photo_count: 0, recorder_name: '基地管理员' },
    ] } : null } satisfies UnitRecords)
    match = /^\/alerts\/([^/]+)$/.exec(rest)
    if (match && field) return answer({
      alert_id: 'demo-a2', unit_id: u.unit_id, unit_name: u.name, station_name: '示例基地', organization_name: '华海公司', metric_name: '土壤湿度', unit: '%VWC',
      severity: 'WARNING', condition: 'ACTIVE', handling: 'NONE', display_state: 'OPEN', last_value: '14.8', peak_value: '14.2',
      opened_at: iso(now - 5 * HOUR), recovered_at: null, duration_minutes: 300, title: '土壤预警', place: null, series: demoSeries('24h', 16),
    } satisfies Omit<AlertDetail, 'series'> & { series: RawSeriesPoint[] })
    if (match) return answer({
      alert_id: 'demo-a1', unit_id: u.unit_id, unit_name: u.name, station_name: '示例基地', organization_name: '华海公司', metric_name: '溶解氧', unit: 'mg/L',
      severity: 'WARNING', condition: 'ACTIVE', handling: 'CLAIMED', display_state: 'CLAIMED', last_value: '3.1', peak_value: '2.8',
      opened_at: iso(now - 2 * HOUR), recovered_at: null, duration_minutes: 120, series: demoSeries('24h', 4),
    } satisfies Omit<AlertDetail, 'series'> & { series: RawSeriesPoint[] })
    if (rest === '/ai') return answer({ available: pond, analysis: pond ? {
      status: 'OK', level: 'MEDIUM', analyzed_at: iso(now - HOUR), conclusion: '夜间溶氧偏低，氨氮有上升趋势。', advice: '凌晨开足增氧，减少一次投喂。', limitation: '按溶氧、水温、pH 推算，未做化验。',
      items: [{ key: 'tan', label: '总氨氮', unit: 'mg/L', grade: 'ROUGH', low_text: '0.4', high_text: '0.9' }, { key: 'no2', label: '亚硝酸盐', unit: 'mg/L', grade: 'ROUGH', value_text: '0.12' }], inputs: null,
    } : null, advice: pond ? [{ title: '凌晨增氧', content: '02:00–06:00 开增氧机。', severity: 'MEDIUM', generated_at: iso(now - HOUR), valid_until: null }] : [] })
    if (rest === '/soil-nutrients') return answer(field ? {
      available: true, sampled_on: '2026-12-01', institution: '示例检测中心', document_id: 'demo-d4', asset_id: 'demo-asset-5', stale: false, basis: '全国第二次土壤普查养分分级',
      items: [
        { code: 'N', element: '氮', name: '碱解氮', value_text: '78', unit: 'mg/kg', grade: 4, grade_label: '四级偏低', hint: '氮偏低，建议补充氮肥，具体用量请农技人员确定' },
        { code: 'P', element: '磷', name: '有效磷', value_text: '18.5', unit: 'mg/kg', grade: 3, grade_label: '三级中等', hint: '磷含量中等' },
        { code: 'K', element: '钾', name: '速效钾', value_text: '156', unit: 'mg/kg', grade: 2, grade_label: '二级较丰富', hint: '钾含量充足' },
      ],
    } satisfies SoilNutrients : { available: false, items: [] } satisfies SoilNutrients)
    if (rest === '/documents' && field) return answer({ available: true, reports: [], lab_documents: [
      { document_id: 'demo-d4', title: '荔枝一区土壤化验单', category: 'LAB_REPORT', updated_at: iso(now - 96 * HOUR), asset_id: 'demo-asset-5', content_type: 'application/pdf' },
    ] satisfies LabDocument[] })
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
