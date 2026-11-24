// 仅本机开发样张使用（pond-local.html / device-local.html / people-local.html 加 ?mock=1）：
// 不连真实业务服务，用超长中文名称的假数据渲染塘总览、设备中心与人员页，供人工检查和 scripts/dev/layout_audit.js 版面审计。
// 不进入生产构建（这两个本地入口本身也不在构建入口里）。

import { alertRoute } from './alertsMock'
import { BUILTIN_CATALOG, FACTORY_ROLE_ITEMS } from '../roles/roles.api'

const ORG = 'org-mock-1'
const LONG_COMPANY = '阳江永兴水产养殖专业合作社（东区高位池与育苗车间联合运营公司）'
const LONG_STATION = '永兴基地东区高位养殖区（含三号育苗车间与循环水处理站）'
const LONG_POND = '永兴基地东区三号高位养殖塘（南美白对虾标粗池，2026 年春季第二批）'
const iso = (minutesAgo: number) => new Date(Date.now() - minutesAgo * 60_000).toISOString()

const stations = [
  { station_id: 'st-1', name: LONG_STATION },
  { station_id: 'st-2', name: '河口试验站' },
]
const units = [
  { unit_id: 'u-1', station_id: 'st-1', name: LONG_POND, status: 'ACTIVE' },
  { unit_id: 'u-2', station_id: 'st-1', name: '2 号塘', status: 'ACTIVE' },
  { unit_id: 'u-3', station_id: 'st-2', name: '育苗车间 A-07 循环水池', status: 'ACTIVE' },
  { unit_id: 'u-4', station_id: 'st-2', name: '4 号塘', status: 'ACTIVE' },
]

const cycle = (over: Record<string, unknown> = {}) => ({
  cycle_id: 'c-1', species: '南美白对虾（凡纳滨对虾，耐低盐品系 SIS-2026）', opened_at: iso(60 * 24 * 41), days: 41, opening_balance: false,
  fish_per_jin: '120', conflict: false, stock: { count: '1286400', weight_kg: '10720.5', basis: 'ESTIMATED' }, unreconciled_feeds: 0, ...over,
})
const cards = [
  { unit_id: 'u-1', station_id: 'st-1', group_id: null, name: LONG_POND, code: 'YX-E-03', responsible: true, status: 'STOCKED',
    cycle: cycle({ conflict: true, unreconciled_feeds: 12 }), today: { date: '2026-11-18', feed_kg: '1234.567', mortality_count: '12850', record_count: 5 } },
  { unit_id: 'u-2', station_id: 'st-1', group_id: null, name: '2 号塘', code: null, responsible: false, status: 'STOCKED',
    cycle: cycle({ cycle_id: 'c-2', species: '草鱼', opening_balance: true, stock: { count: '5000', weight_kg: null, basis: 'EXACT' } }), today: { date: '2026-11-18', feed_kg: null, mortality_count: null, record_count: 0 } },
  { unit_id: 'u-3', station_id: 'st-2', group_id: null, name: '育苗车间 A-07 循环水池', code: null, responsible: false, status: 'EMPTY', cycle: null,
    today: { date: '2026-11-18', feed_kg: null, mortality_count: null, record_count: 0 } },
  { unit_id: 'u-4', station_id: 'st-2', group_id: null, name: '4 号塘', code: null, responsible: true, status: 'STOCKED',
    cycle: cycle({ cycle_id: 'c-4', species: null, stock: { count: null, weight_kg: null, basis: 'UNKNOWN' } }), today: { date: '2026-11-18', feed_kg: '80', mortality_count: '3', record_count: 2 } },
]
const timeline = [
  { record_id: 'r-1', record_kind: 'FEED', revision_no: 1, occurred_at: iso(30), business_date: '2026-11-18', note: '下午投喂时发现塘边增氧机二号叶轮有异响，已通知维修班，投喂量比计划少了约百分之十五。', opening_balance: false, unreconciled: true, has_photo: true, review_required: true, count: null, weight_kg: null, feed_kg: '1234.567' },
  { record_id: 'r-2', record_kind: 'MORTALITY', revision_no: 1, occurred_at: iso(300), business_date: '2026-11-18', note: null, opening_balance: false, unreconciled: false, has_photo: false, review_required: false, count: '12850', weight_kg: '96.4', feed_kg: null },
  { record_id: 'r-3', record_kind: 'STOCK', revision_no: 1, occurred_at: iso(60 * 24 * 41), business_date: '2026-10-08', note: null, opening_balance: true, unreconciled: false, has_photo: false, review_required: false, count: '1300000', weight_kg: null, feed_kg: null },
]
const reviewDays = [
  { unit_id: 'u-1', unit_name: LONG_POND, date: '2026-11-17', flagged_count: 1, records: [
    { record_id: 'r-1', record_kind: 'FEED', revision_id: 'v-1', revision: 1, occurred_at: iso(60 * 20), note: '饲料批号与仓库领料单不一致，请仓管核对后再确认。', count: null, weight_kg: null, feed_kg: '1234.5', flags: [{ code: 'BIG', message: '比前 7 天平均多出 3 倍以上，请核对是否多打了一个零' }] },
    { record_id: 'r-2', record_kind: 'MORTALITY', revision_id: 'v-2', revision: 1, occurred_at: iso(60 * 22), note: null, count: '30', weight_kg: null, feed_kg: null, flags: [] },
  ] },
  { unit_id: 'u-2', unit_name: '2 号塘', date: '2026-11-17', flagged_count: 0, records: [
    { record_id: 'r-5', record_kind: 'FEED', revision_id: 'v-5', revision: 1, occurred_at: iso(60 * 21), note: null, count: null, weight_kg: null, feed_kg: '25', flags: [] },
  ] },
]
const unreconciled = [
  { record_id: 'r-1', current_version: 1, occurred_at: iso(30), business_date: '2026-11-18', unit_id: 'u-1', unit_name: LONG_POND, line_no: 1, product_id: null, feed_name: '海大牌南美白对虾膨化配合饲料 3 号（40% 蛋白）', quantity_kg: '1234.567' },
]
const feedSources = [
  { source_kind: 'ISSUE', source_id: 's-1', issue_line_id: 'il-1', source_binding_revision_id: 'b-1', allocation_id: null, allocation_revision_id: null, lot_id: 'l-1', feed_name: '南美白对虾膨化配合饲料 3 号（40% 蛋白）', brand: '海大', lot_number: 'HD-2026-1108-0032-A', source_quantity_kg: '2000', occurred_at: iso(60 * 30) },
]

const device = (over: Record<string, unknown>) => ({
  kind: 'GATEWAY', kind_label: '盒子', device_id: 'g-1', gateway_id: 'g-1', name: '1 号盒', unit_id: 'u-1', unit_name: LONG_POND,
  station_id: 'st-1', installed: true, last_data_at: iso(2), data_status: 'NORMAL', data_status_label: '正常',
  needs_review: false, open_orders: 0, can_move: true, expected: [], ...over,
})
const deviceBoard = {
  items: [
    device({ device_id: 'g-2', gateway_id: 'g-2', name: '东区三号塘岸边配电箱旁的采集盒（2026 年 3 月更换的新主板）', data_status: 'OFFLINE', data_status_label: '离线', last_data_at: iso(60 * 9), open_orders: 2, needs_review: true, can_retire: true }),
    device({ kind: 'SENSOR', kind_label: '探头', device_id: 's-9', name: '溶解氧探头（底层，含温度补偿）', data_status: 'DELAYED', data_status_label: '数据延迟', last_data_at: iso(45), can_move: false, address: 3, bus_id: 'rs485-2' }),
    device({ kind: 'SENSOR', kind_label: '探头', device_id: 's-11', name: '水温探头（表层）', can_move: false, address: 5, bus_id: 'rs485-1' }),
    // 上次换盒后采集配置还没同步的探头（设备中心标“配置待同步”，盒子换塘时明确列出）
    device({ kind: 'SENSOR', kind_label: '探头', device_id: 's-12', gateway_id: 'g-3', name: '氨氮探头（从 1 号盒换下来，配置还没同步）', can_move: false, address: 6, bus_id: 'rs485-1', data_status: 'NO_DATA', data_status_label: '从未收到数据', last_data_at: null,
      config_pending: true, pending_changes: [{ change_id: 'ch-old', plan: 'SOURCE', gateway_id: 'g-1' }, { change_id: 'ch-old', plan: 'TARGET', gateway_id: 'g-3' }] }),
    device({ kind: 'SENSOR', kind_label: '探头', device_id: 's-10', gateway_id: 'g-3', name: 'pH 探头（东区三号塘岸边配电箱旁，2026 年 3 月新装）', data_status: 'NO_DATA', data_status_label: '从未收到数据', last_data_at: null, can_move: false, address: 4, bus_id: 'rs485-1', expected: [{ kind: 'SENSOR', id: 's-10', version: 1 }, { kind: 'GATEWAY', id: 'g-3', version: 2 }] }),
    device({ device_id: 'g-3', gateway_id: 'g-3', name: '3 号盒', data_status: 'NO_DATA', data_status_label: '从未收到数据', last_data_at: null }),
    device({ config_pending: true, pending_changes: [{ change_id: 'ch-old', plan: 'SOURCE', gateway_id: 'g-1' }], can_retire: true }),
    // 设备中心筛选与分组：别的塘、别的基地、没有基地的未安装盒子
    device({ device_id: 'g-8', gateway_id: 'g-8', name: '2 号塘进水口采集盒', unit_id: 'u-2', unit_name: '2 号塘' }),
    device({ kind: 'SENSOR', kind_label: '探头', device_id: 's-20', gateway_id: 'g-8', name: '气象站（风速风向、雨量、光照一体式） · 地址6', unit_id: 'u-2', unit_name: '2 号塘', can_move: false, address: 6, bus_id: 'rs485-1' }),
    device({ device_id: 'g-9', gateway_id: 'g-9', name: '育苗车间 A-07 循环水池旁的采集盒（备用电源已接）', station_id: 'st-2', unit_id: 'u-3', unit_name: '育苗车间 A-07 循环水池' }),
    // 已拆回（送修）的盒子：灰显、“装到塘”、更多里只有报废
    device({ device_id: 'g-6', gateway_id: 'g-6', name: '西区二号塘增氧机旁的采集盒（送修中，等厂家换主板）', installed: false, unit_id: null, unit_name: null, data_status: 'NOT_INSTALLED', data_status_label: '未安装', last_data_at: iso(60 * 50),
      can_retire: true, retirement: { disposition: 'DETACHED', label: '已拆回', occurred_at: iso(60 * 48) }, expected: [{ kind: 'GATEWAY', id: 'g-6', version: 3 }] }),
    device({ device_id: 'g-10', gateway_id: 'g-10', name: '仓库里新到的盒子（还没分配基地）', station_id: null, installed: false, unit_id: null, unit_name: null, data_status: 'NOT_INSTALLED', data_status_label: '未安装', last_data_at: null, can_move: false }),
    device({ device_id: 'g-5', gateway_id: 'g-5', name: '备用盒', installed: false, unit_id: null, unit_name: null, data_status: 'NOT_INSTALLED', data_status_label: '未安装', last_data_at: null, can_move: false }),
  ],
  summary: { NORMAL: 1, DELAYED: 1, OFFLINE: 1, NO_DATA: 1, NOT_INSTALLED: 2, open_orders: 2, scrapped: 1 },
  status_labels: {},
}
// 打开“显示已报废”：多一台已报废的盒子（排最后、灰显、没有操作按钮）
const scrappedBox = device({ device_id: 'g-7', gateway_id: 'g-7', name: '华海/永兴ED1-V2-0001（烧毁，已换 2 号盒子）', installed: false, unit_id: null, unit_name: null, data_status: 'NOT_INSTALLED', data_status_label: '未安装', last_data_at: iso(60 * 24 * 10),
  can_move: false, can_retire: false, scrapped: true, retirement: { disposition: 'SCRAPPED', label: '已报废', occurred_at: iso(60 * 24 * 3) } })
const workOrders = [
  { order_id: 'o-1', device_kind: 'GATEWAY', device_id: 'g-2', unit_id: 'u-1', title: '盒子不亮灯，溶氧读数一直是 0，重启配电箱后仍然没有恢复', detail: '夜班巡塘时发现，已拍照上传到小程序，请维修班带备用主板过来。', status: 'OPEN', status_label: '待处理', resolution: null, resolution_label: null, resolution_note: null, created_at: iso(60 * 8), closed_at: null, version: 1 },
  { order_id: 'o-2', device_kind: 'GATEWAY', device_id: 'g-2', unit_id: 'u-1', title: '天线松动', detail: null, status: 'IN_PROGRESS', status_label: '维修中', resolution: null, resolution_label: null, resolution_note: null, created_at: iso(60 * 30), closed_at: null, version: 2 },
]

const permissions = ['iot.alerts.read', 'iot.alerts.configure', 'production.feed', 'production.mortality', 'production.harvest', 'production.stock', 'records.review', 'records.correct', 'inventory.read', 'collection.read', 'collection.deploy', 'members.permission_manage', 'members.join_review', 'members.update']

// 人员页（people-local.html）：超长姓名、备注，含停用成员、公司负责人与“可能是同一个人”提示
const LONG_PERSON = '欧阳慕容雪（东区高位池夜班值守负责人，兼三号育苗车间水质巡检）'
const member = (n: number, over: Record<string, unknown> = {}) => ({
  membership_id: `m-${n}`, user_id: `user-${n}`, display_name: n === 1 ? LONG_PERSON : `成员${n}`, applicant_name: null, contact_phone: `138${String(10000000 + n * 7919).slice(0, 8)}`,
  role_code: (['FARMER', 'MANAGER', 'TECHNICIAN', 'COMPANY_ADMIN', 'WAREHOUSE', 'EQUIPMENT', 'OBSERVER', 'SCREEN_VIEWER'] as const)[n % 8], status: 'ACTIVE', scope_mode: n % 3 ? 'SCOPED' : 'ALL_COMPANY', version: 1,
  identity_kind: n % 2 ? 'APP_SEPARATE' : 'IAM_SEPARATE', admin_user_id: null, is_company_permission_owner: n === 2, farm_access_summary: { active_scope_count: n % 5 }, ...over,
})
const members = [
  member(1), member(2, { display_name: '李华（公司负责人，长期驻场）' }), member(3, { status: 'SUSPENDED' }),
  member(4, { display_name: LONG_PERSON, identity_kind: 'IAM_SEPARATE', contact_phone: null }), member(5), member(6, { contact_phone: '13800000006' }), member(7, { contact_phone: '138-0000-0006' }),
]
const joinRequests = [
  { request_id: 'jr-1', user_id: 'user-21', display_name: null, applicant_name: LONG_PERSON, contact_phone: '13912345678', note: '我是东区新来的夜班养殖员，主管让我在小程序里申请加入，负责三号、四号高位池的投喂和巡塘记录', status: 'PENDING', version: 1, created_at: iso(90) },
  { request_id: 'jr-2', user_id: 'user-22', display_name: '王师傅', applicant_name: null, contact_phone: null, note: null, status: 'PENDING', version: 1, created_at: iso(60 * 26) },
]

let boxMoves = 0
function route(method: string, path: string): unknown {
  if (path === '/auth/local-session' || path === '/auth/company-context') return { access_token: 'mock-token', expires_in: 3600 }
  if (path.startsWith('/me/companies')) return { items: [{ organization_id: ORG, name: LONG_COMPANY }, { organization_id: 'org-mock-2', name: '河口试验站' }], has_more: false, next_cursor: null }
  const org = `/organizations/${ORG}`
  if (!path.startsWith(org)) return undefined
  const rest = path.slice(org.length)
  if (rest === '/bootstrap') return { organization: { organization_id: ORG, name: LONG_COMPANY }, member: { user_id: 'me', role_code: 'COMPANY_ADMIN', scope_mode: 'ALL_COMPANY', is_reviewer: true, permissions }, stations, groups: [], units, species: [{ species_id: 'sp-1', name: '南美白对虾' }, { species_id: 'sp-2', name: '草鱼' }], feed_products: [{ product_id: 'p-1', brand: '海大', name: '膨化料 3 号' }] }
  if (rest.startsWith('/pond-board/units/')) { const id = decodeURIComponent(rest.split('/')[3]); const card = cards.find(c => c.unit_id === id) ?? cards[0]; return { ...card, area_value: '8.5', area_unit: '亩', totals: card.cycle ? { stocked_count: '1300000', feed_kg: '48210.25', mortality_count: '13600', harvest_count: null, harvest_kg: '0' } : null, timeline: card.cycle ? timeline : [] } }
  if (rest.startsWith('/pond-board/review-days')) return { items: reviewDays }
  if (rest.startsWith('/pond-board/unreconciled-feeds')) return { items: unreconciled }
  if (rest.startsWith('/pond-board')) return { date: '2026-11-18', items: cards }
  if (rest.startsWith('/production/feed-sources')) return { items: feedSources }
  if (rest === '/device-board') return deviceBoard
  if (rest === '/device-board?include_scrapped=true') return { ...deviceBoard, items: [...deviceBoard.items, scrappedBox] }
  if (method === 'POST' && /\/collection\/gateways\/[^/]+\/(scraps|detachments)$/.test(rest)) return { change_id: 'ch-retire', closed_alerts: 1, quarantined: rest.endsWith('/scraps') }
  // 探头换塘 / 盒子换塘时留在原塘：同一基地的塘与各塘的盒子（超长名称）
  if (rest.startsWith('/collection/options')) {
    const source = new URLSearchParams(rest.split('?')[1]).get('source_id') ?? 's-10'
    const from = (deviceBoard.items.find(d => d.device_id === source)?.gateway_id as string | undefined) ?? 'g-3'
    return {
      kind: 'TRANSFER', source_id: source, expected: [{ kind: 'SENSOR', id: source, version: 1 }, { kind: 'GATEWAY', id: from, version: 2 }],
      source: { config_revision: 3, current_installation: { gateway_id: from } },
      units: units.map(u => ({ unit_id: u.unit_id, station_id: u.station_id, station_name: LONG_STATION, name: u.name, code: '' })),
      gateways: [
        { gateway_id: 'g-7', name: '育苗车间 A-07 循环水池旁的采集盒（备用电源已接）', version: 1, config_revision: 2, buses: [{ bus_id: 'rs485-1' }, { bus_id: 'rs485-2' }], current_deployment: { unit_id: 'u-2' } },
        ...['g-1', 'g-2', 'g-3'].map((id, i) => ({ gateway_id: id, name: id, version: 2, config_revision: 3, buses: i === 1 ? [{ bus_id: 'rs485-1' }, { bus_id: 'rs485-2' }] : [{ bus_id: 'rs485-1' }], current_deployment: { unit_id: 'u-1' } })),
      ],
    }
  }
  if (method === 'POST' && rest.endsWith('/transfers')) return { change_id: 'ch-mock', review_status: 'EXEMPT', configuration_plan: null }
  if (method === 'GET' && rest.endsWith('/configuration-plan')) return { change_id: 'ch-mock', source: { gateway_id: 'g-1', expected_config_revision: 3, plan_hash: 'a'.repeat(64), requires_point_creation: false }, target: { gateway_id: 'g-2', expected_config_revision: 3, plan_hash: 'b'.repeat(64), requires_point_creation: false } }
  // 盒子换塘：第一次登记被拒（版本冲突），用来看“做了一部分”的进度；重试成功
  if (method === 'POST' && rest.endsWith('/deployment-moves')) return (boxMoves += 1) === 1 ? { __error: { reason_code: 'VERSION_CONFLICT', message: '设备刚被改过', status: 409 } } : { change_id: 'ch-move' }
  if (rest === '/members' || rest.startsWith('/members?')) return { items: members, has_more: false, next_cursor: null }
  // 大屏幕账号（人员页第二个标签）：一条超长名称、一条已停用
  if (rest === '/screen-accounts') return method === 'GET'
    ? { items: [
      { screen_account_id: 'sa-1', name: '东平基地一楼接待大厅与二楼会议室联动展示大屏', login_name: 'dongping_hall_screen_01', scope: { mode: 'STATIONS', station_ids: ['st-1'], label: LONG_STATION }, status: 'ACTIVE', last_login_at: iso(90), can_manage: true },
      { screen_account_id: 'sa-2', name: '总部大屏', login_name: 'hq_screen', scope: { mode: 'ALL_COMPANY', station_ids: [], label: '全公司' }, status: 'SUSPENDED', last_login_at: null, can_manage: true },
    ] }
    : { screen_account_id: 'sa-9', name: '新大屏', login_name: 'new_screen', scope: { mode: 'ALL_COMPANY', station_ids: [], label: '全公司' }, status: 'ACTIVE', last_login_at: null, can_manage: true }
  if (/^\/screen-accounts\/[^/]+(\/password)?$/.test(rest)) return { ok: true }
  if (/^\/members\/[^/]+\/scopes$/.test(rest)) return { items: [{ unit_id: 'u-1' }, { unit_id: 'u-3' }] }
  // 个人调整：养殖员默认 + 已多给“捕捞”、收回“喂料”
  if (/^\/members\/[^/]+\/adjustments$/.test(rest)) {
    if (method !== 'GET') return { role_code: 'FARMER', version: 2, items: [] }
    const byRole = new Set(FACTORY_ROLE_ITEMS.FARMER), extra: Record<string, boolean> = { harvest: true, feed: false }
    return { role_code: 'FARMER', version: 1, items: BUILTIN_CATALOG.items.map(item => ({ key: item.key, by_role: byRole.has(item.key), on: extra[item.key] ?? byRole.has(item.key), adjusted: item.key in extra })) }
  }
  if (rest.startsWith('/join-requests')) return method === 'GET' ? { items: joinRequests } : { ok: true }
  if (rest.startsWith('/device-work-orders')) return method === 'GET' ? { items: workOrders } : workOrders[0]
  // 塘卡片预警红点与塘详情“提醒”页签：借用预警样张数据
  const alert = alertRoute(method, rest)
  if (alert !== undefined) return alert
  return method === 'GET' ? { items: [] } : { ok: true }
}

/** 拦截 /api/iot/farm/v1 的请求，返回假数据；其他请求照常发出。 */
export function installFarmBoardMock() {
  const original = window.fetch.bind(window)
  const prefix = '/api/iot/farm/v1'
  window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.pathname + input.search : input.url
    if (!url.startsWith(prefix)) return original(input, init)
    await new Promise(resolve => setTimeout(resolve, 60))
    const data = route((init?.method ?? 'GET').toUpperCase(), url.slice(prefix.length))
    if (data && typeof data === 'object' && '__error' in data) {
      const { status, ...error } = (data as { __error: { status: number; reason_code: string; message: string } }).__error
      return new Response(JSON.stringify({ error }), { status, headers: { 'Content-Type': 'application/json' } })
    }
    if (data === undefined) return new Response(JSON.stringify({ error: { reason_code: 'NOT_FOUND', message: '样张没有这项数据' } }), { status: 404, headers: { 'Content-Type': 'application/json' } })
    return new Response(JSON.stringify({ data }), { status: 200, headers: { 'Content-Type': 'application/json' } })
  }
}
