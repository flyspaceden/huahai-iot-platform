// 保险大屏的纯计算：基地清单、承保概况、塘轮廓投影、右栏要显示哪几块。
import type { Alert, Geometry, Home, HomeUnit, SoilNutrients } from './insurerScreen.api'

export interface Base { key: string; label: string; stationId: string; stationName: string; units: HomeUnit[] }

/** 只列有可见单元的基地；标签“公司 · 基地”。 */
export function bases(home: Home): Base[] {
  return home.groups.filter(group => group.units.length > 0).map(group => ({
    key: group.station.station_id,
    label: `${group.organization.name} · ${group.station.name}`,
    stationId: group.station.station_id,
    stationName: group.station.name,
    units: group.units,
  }))
}

const has = (unit: HomeUnit, code: string) => unit.categories.includes(code)

/**
 * 承保概况三个数。online：开了“设备状态”的塘口和地块里 offline === false 的个数（又预警又离线的不算在线）；这个基地没有一个塘口或地块开“设备状态”时为 null。
 * alerting：开了“预警”且正在预警的塘口和地块数；一个都没开“预警”时为 null。
 */
export function overview(base: Base): { units: number; online: number | null; alerting: number | null } {
  const devices = base.units.filter(unit => sectionsOf(unit.unit_type).includes('DEVICES') && has(unit, 'DEVICES'))
  const alerts = base.units.filter(unit => has(unit, 'ALERTS'))
  return {
    units: base.units.length,
    online: devices.length ? devices.filter(unit => unit.offline === false).length : null,
    alerting: alerts.length ? alerts.filter(unit => unit.status === 'ALERTING').length : null,
  }
}

/**
 * 哪一类预警（与小程序 miniprogram/insurer/alert-state.js 的 sideOf 同一规则）：优先看接口给的 kind / unit_type；
 * 旧接口没有这两个字段时按 place（只有天气预警有）和标题“土壤预警”推断。
 */
export function sideOf(alert: Partial<Pick<Alert, 'title' | 'place' | 'kind' | 'unit_type'>>): 'WEATHER' | 'FIELD' | 'POND' {
  if (alert.kind === 'WEATHER') return 'WEATHER'
  if (alert.kind === 'WATER' && (alert.unit_type === 'FIELD' || alert.unit_type === 'POND')) return alert.unit_type
  if (alert.place) return 'WEATHER'
  return alert.title === '土壤预警' ? 'FIELD' : 'POND'
}

/**
 * 预警状态的中文（与小程序 miniprogram/insurer/alert-state.js 同一规则）：只看 condition 和 handling，
 * 不用后端的 display_state（那是 OPEN / CLAIMED / HANDLED 等代码，也会透露处理过程）。
 */
export function alertStateText(alert: Pick<Alert, 'condition' | 'handling'> & Partial<Pick<Alert, 'title' | 'place' | 'kind' | 'unit_type'>>): string {
  // 谁在处理（与小程序一致）：塘口“养殖方处理中”（不变）、地块土壤“种植方处理中”、基地天气只写“处理中”
  const who = ({ WEATHER: '', FIELD: '种植方', POND: '养殖方' } as const)[sideOf(alert)]
  if (alert.condition === 'ACTIVE') return alert.handling && alert.handling !== 'NONE' ? `${who}处理中` : '进行中'
  return alert.condition === 'RECOVERED' ? '已恢复' : '已结束'
}

/** 读数单位的显示文字：指标登记里“没有单位”记作“—”（如土壤 pH 41304），后端原样透传；“—”和空白都按没有单位处理（同 ScreenAlertDetails 的 unit()）。 */
export function unitText(value: string | null | undefined): string {
  const text = (value ?? '').trim()
  return text === '—' ? '' : text
}

/** 设备 / 探头状态的颜色：后端取值 NORMAL / DELAYED / OFFLINE / NO_DATA / NOT_INSTALLED（device_board.STATUS_LABELS）。 */
export function deviceTone(status: string): string {
  return status === 'NORMAL' ? 'st-ok' : status === 'DELAYED' ? 'st-warn' : 'st-off'
}

/**
 * 各类单元在右栏能出哪几块、按什么顺序（和后端 insurer_api.UNIT_CATEGORIES 同一份内容；后端那张表不含 WEATHER，因为天气对所有单元都可用，
 * 这里只在地块面板出“气象站实测”）。塘口不变；地块有土壤读数、设备、预警（第 4 期：土壤预警 + 所在基地的天气预警）、
 * 种植记录（第 4 期）、报告和检测资料（第 3 期：氮磷钾化验值 + 资料列表）、气象站实测；摄像头照片（CAMERA）不占右栏一块，
 * 只在地块标题区出“摄像头”按钮（还要有在用视角，见 HomeUnit.has_cameras）。其余类型只有档案。
 */
export type Section = 'PROFILE' | 'READINGS' | 'DEVICES' | 'ALERTS' | 'AI' | 'RECORDS' | 'DOCUMENTS' | 'WEATHER' | 'CAMERA'
export const UNIT_SECTIONS: Record<string, readonly Section[]> = {
  POND: ['READINGS', 'DEVICES', 'ALERTS', 'AI', 'DOCUMENTS'],
  FIELD: ['READINGS', 'DEVICES', 'ALERTS', 'RECORDS', 'DOCUMENTS', 'WEATHER', 'CAMERA'],
}

/**
 * 保险看到的预警标题：天气“某某基地（全基地） · 暴雨预警”；地块“地块名 · 土壤预警 · 土壤湿度”；塘口照旧“塘名 · 溶解氧”。
 * 种类按 sideOf 认（优先 kind / unit_type，旧接口按 place 兜底）。
 */
export function insurerAlertName(alert: Pick<Alert, 'unit_name' | 'metric_name' | 'title' | 'place'> & Partial<Pick<Alert, 'kind' | 'unit_type'>>, withUnit = true): string {
  const side = sideOf(alert)
  if (side === 'WEATHER') return [alert.place, alert.title ?? '天气预警'].filter(Boolean).join(' · ')
  const soil = side === 'FIELD'
  return [withUnit ? alert.unit_name : '', soil ? alert.title : '', alert.metric_name].filter(Boolean).join(' · ')
}
const sectionsOf = (type: string): readonly Section[] => Object.hasOwn(UNIT_SECTIONS, type) ? UNIT_SECTIONS[type] : []
/** 前面总有档案；其余按 UNIT_SECTIONS 的顺序，只留这个单元开放了的种类。 */
export function panelSections(unit: HomeUnit): Section[] {
  return ['PROFILE', ...sectionsOf(unit.unit_type).filter(code => has(unit, code))]
}

/* ———————— 土壤养分（氮磷钾）化验值 ———————— */

export type NutrientTone = 'ok' | 'plain' | 'warn' | 'muted'
export interface NutrientCell { element: string; name: string; valueText: string; unit: string; gradeLabel: string; tone: NutrientTone }
export interface NutrientView {
  available: boolean; dateText: string; institution: string; stale: boolean; basis: string
  cells: NutrientCell[]; lines: string[]; assetId: string | null
}
const NUTRIENT_CODES = [['N', '氮', '碱解氮'], ['P', '磷', '有效磷'], ['K', '钾', '速效钾']] as const
/** 依据一栏是固定文字（与小程序同一裁定）：不显示后端 basis 原值，页面上不可能出现“国家标准”。 */
export const NUTRIENT_BASIS = '依据：全国第二次土壤普查养分分级'
export const toneOf = (grade: number | null | undefined): NutrientTone => !grade ? 'muted' : grade <= 2 ? 'ok' : grade === 3 ? 'plain' : 'warn'
const text = (value: unknown) => typeof value === 'string' ? value.trim() : ''

/**
 * 后端结构 B（soil_nutrient_reads.latest）→ 卡片要显示的内容。固定三格、顺序氮磷钾；没化验的一项写“未检”、不带单位和分级。
 * 采样日期没填写“采样日期未填”；“（已超过一年）”只在有日期时加。结论一行一项，用后端的方向性提示（不含施肥用量）。
 */
export function nutrientView(raw: SoilNutrients | null | undefined): NutrientView {
  const items = Array.isArray(raw?.items) ? raw!.items : []
  const available = raw?.available === true && items.length > 0
  const date = text(raw?.sampled_on)
  const stale = available && raw?.stale === true
  const cells: NutrientCell[] = [], lines: string[] = []
  if (available) for (const [code, element, fallback] of NUTRIENT_CODES) {
    const item = items.find(entry => entry?.code === code)
    const value = text(item?.value_text)
    const grade = value && typeof item?.grade === 'number' ? item.grade : null
    cells.push({
      element, name: text(item?.name) || fallback, valueText: value || '未检', unit: value ? unitText(item?.unit) : '',
      gradeLabel: grade ? text(item?.grade_label) : '', tone: value ? toneOf(grade) : 'muted',
    })
    const hint = text(item?.hint)
    lines.push(!value ? `${element}：这次化验没有这一项` : hint || `${element}：${text(item?.grade_label)}`)
  }
  return {
    available,
    dateText: date ? `采样日期 ${date}${stale ? '（已超过一年）' : ''}` : '采样日期未填',
    institution: text(raw?.institution),
    stale, basis: NUTRIENT_BASIS, cells, lines,
    assetId: available && text(raw?.asset_id) ? text(raw?.asset_id) : null,
  }
}

/* ———————— 轮廓投影 ———————— */

export interface Box { x: number; y: number; w: number; h: number }
export interface Projected { unitId: string; path: string | null; box: Box }
type Point = [number, number]

const isPoint = (value: unknown): value is Point => Array.isArray(value) && value.length >= 2 && Number.isFinite(value[0]) && Number.isFinite(value[1])
const isRing = (value: unknown): value is Point[] => Array.isArray(value) && value.length >= 3 && value.every(isPoint)

/** 地理范围的环：认 [[经度,纬度]…]（农事侧现有写法）、GeoJSON Polygon、MultiPolygon。认不出返回空。 */
export function ringsOf(shape: unknown): Point[][] {
  if (isRing(shape)) return [shape]
  if (!shape || typeof shape !== 'object') return []
  const value = shape as { type?: unknown; coordinates?: unknown }
  if (value.type === 'Polygon' && Array.isArray(value.coordinates)) return value.coordinates.filter(isRing)
  if (value.type === 'MultiPolygon' && Array.isArray(value.coordinates)) return value.coordinates.flatMap(polygon => Array.isArray(polygon) ? polygon.filter(isRing) : [])
  return []
}

const round = (value: number) => Math.round(value * 10) / 10

/** 把方块按网格排进一个区域。 */
function grid(count: number, area: Box, gap = 12): Box[] {
  if (!count) return []
  const columns = Math.max(1, Math.min(count, Math.ceil(Math.sqrt(count * area.w / area.h))))
  const rows = Math.ceil(count / columns)
  const w = Math.min(180, (area.w - gap * (columns + 1)) / columns), h = Math.min(110, (area.h - gap * (rows + 1)) / rows)
  return Array.from({ length: count }, (_, index) => ({
    x: round(area.x + gap + (index % columns) * (w + gap)),
    y: round(area.y + gap + Math.floor(index / columns) * (h + gap)),
    w: round(Math.max(1, w)), h: round(Math.max(1, h)),
  }))
}

/**
 * 把各塘的地理范围按整个基地的外包矩形等比缩放成 SVG 路径（经度按纬度余弦修正，北在上）；
 * 没有地理范围的排成方块网格（和轮廓同在时放在底部一条）。
 */
export function project(items: Array<{ unit_id: string; geometry: Geometry | null }>, size: [number, number], pad = 16): Projected[] {
  const [width, height] = size
  const shaped = items.map(item => ({ unitId: item.unit_id, rings: item.geometry ? ringsOf(item.geometry.shape) : [] }))
  const points = shaped.flatMap(item => item.rings.flat())
  const plain = shaped.filter(item => !item.rings.length)
  const stripHeight = !points.length ? height : plain.length ? Math.min(height * 0.32, 140) : 0
  const shapeArea: Box = { x: pad, y: pad, w: width - pad * 2, h: height - stripHeight - pad * 2 }
  const boxes = grid(plain.length, { x: 0, y: height - stripHeight, w: width, h: stripHeight })
  let project: (point: Point) => Point = point => point
  if (points.length) {
    const lat0 = points.reduce((sum, point) => sum + point[1], 0) / points.length
    const k = Math.cos(lat0 * Math.PI / 180)
    const xs = points.map(point => point[0] * k), ys = points.map(point => point[1])
    const minX = Math.min(...xs), maxX = Math.max(...xs), minY = Math.min(...ys), maxY = Math.max(...ys)
    const spanX = maxX - minX || 1e-9, spanY = maxY - minY || 1e-9
    const scale = Math.min(shapeArea.w / spanX, shapeArea.h / spanY)
    const offsetX = shapeArea.x + (shapeArea.w - spanX * scale) / 2, offsetY = shapeArea.y + (shapeArea.h - spanY * scale) / 2
    project = point => [round(offsetX + (point[0] * k - minX) * scale), round(offsetY + (maxY - point[1]) * scale)]
  }
  let next = 0
  return shaped.map(item => {
    if (!item.rings.length) return { unitId: item.unitId, path: null, box: boxes[next++] }
    const rings = item.rings.map(r => r.map(project))
    const flat = rings.flat(), xs = flat.map(p => p[0]), ys = flat.map(p => p[1])
    const box = { x: Math.min(...xs), y: Math.min(...ys), w: round(Math.max(...xs) - Math.min(...xs)), h: round(Math.max(...ys) - Math.min(...ys)) }
    return { unitId: item.unitId, path: rings.map(r => 'M' + r.map(p => `${p[0]},${p[1]}`).join(' L') + ' Z').join(' '), box }
  })
}
