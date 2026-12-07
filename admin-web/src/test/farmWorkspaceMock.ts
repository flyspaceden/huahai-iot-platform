// 仅本机开发样张（farm-local.html?mock=1）：用超长中文名称的假数据渲染农事工作台全部分区，
// 供人工检查与 scripts/dev/layout_audit.js 版面审计。不进入生产构建。
const ORG = 'org-mock-1'
const LONG_COMPANY = '示例养殖合作社（东区高位池与育苗车间联合运营公司）'
const LONG_STATION = '永兴基地东区高位养殖区（含三号育苗车间与循环水处理站）'
const LONG_POND = '永兴基地东区三号高位养殖塘（南美白对虾标粗池，2026 年春季第二批）'
const NOTE = '下午投喂时发现塘边增氧机二号叶轮有异响，已通知维修班，投喂量比计划少了约百分之十五，请夜班继续观察溶氧变化并及时记录。'
const iso = (m: number) => new Date(Date.now() - m * 60_000).toISOString()
const uid = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`

const permissions = ['allocations.create', 'collection.read', 'collection.transfer', 'company.directory.update', 'counting.create', 'counting.read', 'documents.create', 'documents.read', 'formulas.configure', 'inventory.issue', 'inventory.purchase', 'inventory.read', 'inventory.return', 'inventory.transfer', 'iot.alert_points.configure', 'iot.alert_rules.edit', 'iot.alerts.read', 'iot.alerts.standard_configure', 'iot.telemetry.read', 'iot.weather.configure', 'lab.edit', 'lab.external_configure', 'lab.read', 'members.join_review', 'members.permission_manage', 'members.read', 'members.responsibility_manage', 'members.reviewer_manage', 'members.scope_manage', 'members.update', 'overview.configure', 'photos.correct', 'photos.read', 'photos.rearchive', 'photos.submit', 'photos.void', 'pond_maps.analyze', 'pond_maps.correct_code', 'pond_maps.resolve', 'production.close_cycle', 'production.feed', 'production.harvest', 'production.mortality', 'production.observation', 'production.read', 'production.stock', 'production.supplement', 'production.transfer', 'records.correct', 'records.review', 'records.void', 'report_standards.configure', 'report_standards.read', 'reports.download', 'reports.generate', 'reports.read', 'species.create', 'structure.group.create', 'structure.group.read', 'structure.group.update', 'structure.station.configure', 'structure.station.read', 'structure.unit.create', 'structure.unit.geometry', 'structure.unit.move_group', 'structure.unit.point_binding', 'structure.unit.read', 'structure.unit.update', 'templates.create', 'templates.publish', 'templates.read']

const stations = [{ station_id: uid(11), name: LONG_STATION, code: 'YX-E', status: 'ACTIVE', business_timezone: 'Asia/Shanghai' }, { station_id: uid(12), name: '河口试验站', code: null, status: 'ACTIVE', business_timezone: 'Asia/Shanghai' }]
const groups = [{ group_id: uid(21), station_id: uid(11), name: '东区高位池管理组（含育苗车间与循环水处理站联合运营）', status: 'ACTIVE' }]
const units = [
  { unit_id: uid(31), station_id: uid(11), group_id: uid(21), name: LONG_POND, code: 'YX-E-03', unit_type: 'POND', status: 'ACTIVE', business_timezone: 'Asia/Shanghai', station_name: LONG_STATION, group_name: groups[0].name },
  { unit_id: uid(32), station_id: uid(12), group_id: null, name: '2 号塘', code: null, unit_type: 'POND', status: 'ACTIVE', business_timezone: 'Asia/Shanghai', station_name: '河口试验站', group_name: null },
]
const FIELD = { unit_id: uid(33), station_id: uid(11), group_id: uid(21), name: '荔枝一区', code: null, unit_type: 'FIELD', status: 'ACTIVE', area_value: '12.500', area_unit: '亩', version: 1 }
/** 第二块地：它的作物已被平台停用（编辑时下拉里仍显示，标“已停用”）。 */
const FIELD2 = { ...FIELD, unit_id: uid(34), name: '东坡二区', area_value: '8.000' }
const species = [{ species_id: uid(41), name: '南美白对虾（凡纳滨对虾，耐低盐品系 SIS-2026）', category_code: 'AQUACULTURE', status: 'ACTIVE' }]
const warehouses = [{ warehouse_id: uid(51), name: '东区饲料总仓（含冷链与防潮分区）', warehouse_type: 'BASE', status: 'ACTIVE' }]
const feedProducts = [{ product_id: uid(61), name: '示例饲料南美白对虾膨化配合饲料 3 号（40% 蛋白）', brand: '示例饲料' }]
const feedLots = [{ lot_id: uid(71), product_id: uid(61), lot_number: 'SL-2026-1118-0034-A', name: '示例饲料 3 号 2026 年 11 月第一批' }]

const row = (i: number) => ({
  record_id: uid(100 + i), photo_id: uid(200 + i), user_id: uid(300 + i), unit_id: units[i % 2].unit_id, batch_id: uid(400 + i), request_id: uid(500 + i), membership_id: uid(600 + i),
  name: i % 2 ? '二号塘第一批南美白对虾标粗记录' : LONG_POND, display_name: '示例负责人（东区高位池夜班负责人兼设备维护）', applicant_name: '示例申请人', contact_phone: '13800000000', status: 'ACTIVE',
  event_type: 'FEED', effect_status: 'POSTED', review_status: 'PENDING', occurred_at: iso(30 + i), created_at: iso(60 + i), join_created_at: iso(90 + i), note: NOTE, reason: NOTE,
  role_code: 'MANAGER', scope_mode: 'ALL_COMPANY', category_code: 'AQUACULTURE', capture_local_date: '2026-11-18', time_zone: 'Asia/Shanghai', assignment_state: 'UNIT_ONLY', cycle_date_state: 'CLEAR',
  unit_name: LONG_POND, version: 1, revision: 1, record_kind: 'FEED', code: 'YX-E-03', count: '1286400', quantity_kg: '1234.567', balance_kg: '98765.4', lot_number: 'SL-2026-1118-0034-A', warehouse_type: 'BASE', brand: '示例饲料',
})
const rows = Array.from({ length: 4 }, (_, i) => row(i))

function route(method: string, path: string): unknown {
  if (path === '/auth/local-session' || path === '/auth/company-context') return { access_token: 'mock-token', expires_in: 3600, user: { user_id: 'me', display_name: '示例负责人（样张身份）' } }
  if (path.startsWith('/me/companies')) return { items: [{ organization_id: ORG, name: LONG_COMPANY }, { organization_id: 'org-mock-2', name: '河口试验站' }], has_more: false, next_cursor: null }
  const org = `/organizations/${ORG}`
  if (!path.startsWith(org)) return undefined
  const rest = path.slice(org.length).split('?')[0]
  if (rest === '/bootstrap') return { organization: { organization_id: ORG, name: LONG_COMPANY }, member: { user_id: 'me', membership_id: uid(1), role_code: 'COMPANY_ADMIN', scope_mode: 'ALL_COMPANY', is_reviewer: true, is_company_permission_owner: true, permissions }, stations, groups, units, species, warehouses, feed_products: feedProducts, feed_lots: feedLots, templates: [], capabilities: { counting: true, photo_upload: true, iot_read: true, pond_maps: true }, business_timezones: { [stations[0].station_id]: 'Asia/Shanghai' } }
  // 地块与基地气象站（样张）：一块地块、它的作物档案、基地气象站的可选测点
  if (rest === '/pond-maps/options') return { stations: stations.map(({ station_id, name }) => ({ station_id, name })), groups: groups.map(({ group_id, station_id, name }) => ({ group_id, station_id, name })) }
  if (rest === '/units' && method === 'GET' && path.includes('limit=50')) return { items: [...units.map(unit => ({ ...unit, area_value: '24.000', area_unit: '亩', version: 1 })), FIELD, FIELD2], has_more: false, next_cursor: null }
  if (rest === '/crops') return { items: [{ code: 'lychee', name: '荔枝' }, { code: 'longan', name: '龙眼' }, { code: 'cherry_tomato', name: '圣女果' }, { code: 'agarwood', name: '沉香' }, { code: 'c_000000000001', name: '百香果' }] }
  if (rest === `/units/${FIELD.unit_id}/field-profile`) return { unit_id: FIELD.unit_id, crop_code: 'lychee', crop_name: '荔枝', crop_status: 'ACTIVE', soil_texture: 'LOAM', field_capacity_pct: '32.00', version: 1 }
  if (rest === `/units/${FIELD2.unit_id}/field-profile`) return { unit_id: FIELD2.unit_id, crop_code: 'c_000000000002', crop_name: '火龙果', crop_status: 'DISABLED', soil_texture: null, field_capacity_pct: null, version: 1 }
  if (/^\/stations\/[^/]+\/weather-sources$/.test(rest)) return { station_id: rest.split('/')[2], station_name: '示例基地', version: 1, point_options: [{ point_id: uid(81), name: '气象站测点 A', metric_codes: [41101, 41117] }, { point_id: uid(82), name: '气象站测点 B', metric_codes: [41102] }], observed: { state: 'CONFIGURED', point_ids: [uid(81)], items: [] }, forecast: { state: 'NOT_CONFIGURED', provider: null }, permissions: { can_configure: true, can_read_weather: true } }
  if (rest === '/overview-settings') return { version: 1, metric_codes: [41206], metric_options: [{ code: 41206, label: '溶氧', unit: 'mg/L' }] }
  if (rest === '/members' && method === 'GET') return { items: rows.map(r => ({ ...r, status: 'ACTIVE', is_company_permission_owner: false })), has_more: false, next_cursor: null }
  if (method !== 'GET') return { ok: true }
  if (/^\/(units|stations|groups|species|warehouses|templates|formulas)$/.test(rest)) return { items: rest === '/units' ? units : rest === '/stations' ? stations : rest === '/groups' ? groups : rest === '/species' ? species : rest === '/warehouses' ? warehouses : [], has_more: false, next_cursor: null }
  return { items: rows, has_more: false, next_cursor: null }
}

export function installFarmWorkspaceMock() {
  const original = window.fetch.bind(window)
  const prefix = '/api/iot/farm/v1'
  window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.pathname + input.search : input.url
    if (!url.startsWith(prefix)) return original(input, init)
    await new Promise(resolve => setTimeout(resolve, 40))
    const data = route((init?.method ?? 'GET').toUpperCase(), url.slice(prefix.length))
    if (data === undefined) return new Response(JSON.stringify({ error: { reason_code: 'NOT_FOUND', message: '样张没有这项数据' } }), { status: 404, headers: { 'Content-Type': 'application/json' } })
    return new Response(JSON.stringify({ data }), { status: 200, headers: { 'Content-Type': 'application/json' } })
  }
}
