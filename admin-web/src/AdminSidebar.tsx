import { useContext, useEffect, useId, useRef, useState, useSyncExternalStore, type ReactNode } from 'react'
import { focusables } from './design/overlay'
import { cx } from './design/cx'
import { PermissionContext } from './PermissionContext'
import { operationAllowed, type FunctionAccess } from './functionPermissions'
import './AdminSidebar.css'

export type AdminPage = 'roles' | 'platform-settings' | 'insurers' | 'crops' | 'billing' | 'people' | 'company-settings' | 'ai-membership' | 'ponds' | 'devices' | 'device' | 'add-box' | 'add-probe' | 'add-weather' | 'probe-models' | 'app-versions' | 'access-check' | 'farm' | 'alerts' | 'alert-settings' | 'gateway-onboarding' | 'overview' | 'organizations' | 'stations' | 'gateways' | 'mqtt' | 'sensor-config' | 'sensor-templates' | 'gateway-apps' | 'sensors' | 'inspections' | 'telemetry' | 'ingress' | 'security' | 'corrections' | 'protocol' | 'health' | 'recovery' | 'approvals' | 'advice' | 'audit'

export type NavIcon = 'home' | 'farm' | 'bell' | 'device' | 'review' | 'data' | 'people' | 'system'
/**
 * 一级分组 → 二级页面 → 少数三级折叠（sub）。entries 按显示顺序列出组内全部页面（含三级），
 * sub.pages 标出哪些页面收在三级里。页面 key 与旧地址不变。
 */
export type AdminNavGroup = { group: string; icon: NavIcon; entries: Array<[AdminPage, string]>; sub?: { group: string; pages: readonly AdminPage[] } }
export const adminNavGroups: AdminNavGroup[] = [
  { group: '首页', icon: 'home', entries: [['overview', '运营总览']] },
  { group: '养殖生产', icon: 'farm', entries: [['ponds', '塘总览'], ['farm', '更多农事功能'], ['inspections', '检测档案']] },
  { group: '预警', icon: 'bell', entries: [['alerts', '预警列表'], ['alert-settings', '提醒设置']] },
  {
    group: '设备', icon: 'device',
    entries: [['devices', '设备中心'], ['add-box', '加盒子'], ['add-probe', '加探头'], ['stations', '基地'],
      ['gateways', '网关'], ['sensors', '传感器'], ['sensor-config', '传感器采集配置'], ['mqtt', 'MQTT 接入'], ['gateway-apps', '采集程序升级'], ['gateway-onboarding', '新增网关接入'], ['sensor-templates', '接入新传感器']],
    // 技术页：默认收起，按实际使用先后排；日常装设备走“加盒子”“加探头”
    sub: { group: '运维工具', pages: ['gateways', 'sensors', 'sensor-config', 'mqtt', 'gateway-apps', 'gateway-onboarding', 'sensor-templates'] },
  },
  { group: '审核', icon: 'review', entries: [['approvals', '待审批'], ['advice', '建议审核']] },
  { group: '数据', icon: 'data', entries: [['telemetry', '实时与历史遥测'], ['corrections', '遥测更正申请'], ['ingress', '接入消息与拒绝'], ['protocol', '协议指标与变更']] },
  { group: '人员与公司', icon: 'people', entries: [['organizations', '公司'], ['insurers', '保险公司'], ['crops', '作物管理'], ['billing', 'AI 用量与成本'], ['people', '人员'], ['roles', '职责设置'], ['company-settings', '公司设置'], ['ai-membership', 'AI 会员']] },
  { group: '系统', icon: 'system', entries: [['health', '系统健康'], ['security', '系统安全事件'], ['audit', '系统审计'], ['recovery', '备份恢复与外部对接'], ['platform-settings', '平台开关']] },
]
/** 不在菜单里、只能从别的页面或地址打开的页面。 */
export const hiddenPages: Array<[AdminPage, string]> = [['device', '设备'], ['add-weather', '加气象站'], ['probe-models', '探头型号'], ['app-versions', '程序版本'], ['access-check', '接入排查']]
/** 已被“加盒子”“加探头”取代、只给运维处理特殊情况的旧接入页：菜单上标“旧版”（页面名称不变）。 */
export const legacyNavPages: readonly AdminPage[] = ['gateway-onboarding', 'sensor-templates']

/** 运维工具每一项“什么时候用”（菜单里的一行小字）。 */
export const adminNavHints: Partial<Record<AdminPage, string>> = {
  'gateway-onboarding': '加盒子处理不了的盒子接入（已有身份、重开同一台）',
  'sensor-templates': '维护探头型号模板、核对接入记录时用',
  gateways: '查看或修改盒子档案、停用盒子时用',
  sensors: '查看探头清单、地址和状态时用',
  'sensor-config': '改采集间隔、地址或停用探头时用，新装不用',
  mqtt: '盒子改用 MQTT 上报或更换接入凭据时用',
  'gateway-apps': '给盒子升级采集程序时用',
}

const pageReadPaths: Partial<Record<AdminPage, string>> = {
  overview: '/overview', organizations: '/organizations', stations: '/stations', gateways: '/gateways',
  'gateway-onboarding': '/gateway-onboardings', mqtt: '/mqtt/stations/{station_id}', 'sensor-config': '/gateways/{gateway_id}/configuration',
  'sensor-templates': '/sensor-model-templates', 'gateway-apps': '/gateway-app-releases', sensors: '/sensors', inspections: '/inspections',
  telemetry: '/telemetry/latest', ingress: '/ingest/messages', security: '/alerts', corrections: '/telemetry-corrections', protocol: '/metrics',
  health: '/system/health', recovery: '/system/jobs', approvals: '/change-requests', advice: '/decision-advice', audit: '/audit-logs',
}
/** 农事侧页面（按公司读取，需公司成员身份）：只看是否允许进入后台，具体功能由业务服务按公司权限判断。 */
export const farmSidePages: readonly AdminPage[] = ['farm', 'ponds', 'devices', 'device', 'people', 'company-settings', 'ai-membership', 'alerts', 'alert-settings']
/** 只给平台超级管理员的页面（设计稿 §6.6、§7.2）：公司、保险公司、作物管理、AI 用量与成本、职责设置、平台开关、平台运维三页。 */
export const platformOnlyPages: readonly AdminPage[] = ['organizations', 'insurers', 'crops', 'billing', 'roles', 'platform-settings', 'probe-models', 'app-versions', 'access-check']
/**
 * platformAdmin：当前账号是平台超级管理员。platformOnlyPages 只看这一条。
 * 系统审计按平台专属权限（audit:*）显示。
 */
export function adminPageAllowed(page: AdminPage, access?: FunctionAccess, platformAdmin = false): boolean {
  // “公司”另外还要看公司资料的读取权限
  if (platformOnlyPages.includes(page) && (page !== 'organizations' || !platformAdmin)) return platformAdmin
  // AI 会员只给公司成员：平台超级管理员用平台的“AI 用量与成本”，保险查看账号一律不显示（后端也回 404）
  if (page === 'ai-membership' && (platformAdmin || access?.surface_mode === 'INSURER_SCREEN')) return false
  if (!access?.route_permissions) return true
  if (page === 'sensor-templates') return operationAllowed(access, '/sensor-model-templates') || operationAllowed(access, '/sensors', 'POST')
  if (page === 'gateway-onboarding') return operationAllowed(access, '/gateway-onboardings') || operationAllowed(access, '/gateway-onboardings', 'POST')
  // 只能看接入记录、型号的人不能加
  if (page === 'add-box') return operationAllowed(access, '/gateway-onboardings', 'POST')
  if (page === 'add-probe' || page === 'add-weather') return operationAllowed(access, '/sensors', 'POST') || operationAllowed(access, '/sensor-initializations', 'POST')
  return farmSidePages.includes(page) ? access.surface_mode === 'BACKEND_AND_SCREEN' : operationAllowed(access, pageReadPaths[page] ?? '')
}

/** 已下线的“旧版功能（待下线）”页面：旧地址打开时显示“该功能已下线”，引导到塘总览。数据库里的数据不动。 */
export const retiredAdminPages: Readonly<Record<string, string>> = { batches: '生产批次', feeding: '投喂计划', aquaculture: '水体观测与历史', aquacultureReal: '补充配置草稿' }

/** 地址里的 workspace 是已下线页面时返回它的名称，否则 null。 */
export function retiredAdminPage(search: string): string | null {
  const requested = new URLSearchParams(search).get('workspace')
  return requested && Object.prototype.hasOwnProperty.call(retiredAdminPages, requested) ? retiredAdminPages[requested] : null
}

export function initialAdminPage(search: string): AdminPage {
  const requested = new URLSearchParams(search).get('workspace')
  return [...adminNavGroups.flatMap(group => group.entries), ...hiddenPages].find(([key]) => key === requested)?.[0] ?? 'overview'
}

export function adminPageHref(page: AdminPage, stationId?: string, unitId?: string, gatewayId?: string): string {
  const params = new URLSearchParams()
  if (stationId) params.set('station_id', stationId)
  if (stationId && unitId) params.set('unit_id',unitId)
  if (page === 'sensor-templates' && gatewayId) params.set('gateway_id', gatewayId)
  const path = page === 'sensor-templates' ? '/sensor-onboarding' : page === 'gateway-onboarding' ? '/gateway-onboarding' : '/'
  if (path === '/') params.set('workspace', page)
  return path + (params.size ? '?' + params.toString() : '')
}

const pinnedKey = 'huahai.admin.navigation.pinned'
// 窄屏（≤1100）不采用“固定展开”偏好：只保留窄栏 + 临时展开，避免固定的侧栏长期盖住正文。
const compactQuery = '(max-width: 1100px)'
function subscribeCompact(notify: () => void) {
  // 同时听 resize：部分浏览器（含开发者工具的尺寸模拟）不一定派发媒体查询 change 事件
  window.addEventListener('resize', notify)
  const list = typeof window.matchMedia === 'function' ? window.matchMedia(compactQuery) : null
  list?.addEventListener?.('change', notify)
  return () => { window.removeEventListener('resize', notify); list?.removeEventListener?.('change', notify) }
}
const compactNow = () => typeof window.matchMedia === 'function' && window.matchMedia(compactQuery).matches
/** 桌面宽度默认展开（分层菜单一眼能看到层次）；用户点“收起导航”后记住窄栏。 */
// 侧栏收起 / 分组展开按账号记（同一台电脑换人登录各看各的）；没有账号编号时（登录前、旧调用）用不带账号的键
const accountKey = (key: string, userId?: string) => (userId ? `${key}:${encodeURIComponent(userId)}` : key)
function storedPinned(key: string) {
  try { return window.localStorage.getItem(key) !== 'false' } catch { return true }
}
// 一级 / 三级分组的展开状态：默认全部收起，只有当前页所在的组（含三级）自动展开（不记）；
// 用户点过的展开 / 收起按账号记在本机。v2：v1 里混有旧版自动记下的展开，不再沿用。
const groupsKey = 'huahai.admin.navigation.groups.v2'
type OpenState = Record<string, boolean>
function storedGroups(key: string): OpenState {
  try {
    const value = JSON.parse(window.localStorage.getItem(key) ?? '{}')
    return value && typeof value === 'object' && !Array.isArray(value) ? Object.fromEntries(Object.entries(value).filter(([, v]) => typeof v === 'boolean')) as OpenState : {}
  } catch { return {} }
}
function saveGroups(key: string, value: OpenState) {
  try { window.localStorage.setItem(key, JSON.stringify(value)) } catch { /* 记不住只是下次按默认收起 */ }
}
const subKey = (group: AdminNavGroup) => `${group.group}/${group.sub?.group}`
/** 当前页所在的一级组（页面在三级里时连同三级）。 */
function autoKeys(page: AdminPage): ReadonlySet<string> {
  const group = adminNavGroups.find(item => item.entries.some(([key]) => key === page))
  return new Set(group ? [group.group, ...(group.sub?.pages.includes(page) ? [subKey(group)] : [])] : [])
}

/**
 * 人员与公司菜单按“我能管谁”显示（§7.2）：平台超级管理员 = 公司 · 人员 · 职责设置（不显示“公司设置”）；
 * 公司超级管理员 = 人员 · 公司设置；场长 = 人员；其他职责不显示这个分组。
 * authority 为 null（还不知道）时“人员”照旧，“公司设置”不显示。
 * “AI 会员”：公司成员都显示（普通成员只看总览）；平台超级管理员不显示（用平台的“AI 用量与成本”）。
 */
export interface NavMemberAuthority { kind: 'SUPER_ADMIN' | 'STATION_MANAGER' | 'NONE'; pending_count: number }
export function memberPageVisible(page: AdminPage, authority: NavMemberAuthority | null | undefined, platformAdmin: boolean): boolean {
  if (platformAdmin) return page !== 'company-settings' && page !== 'ai-membership'
  if (page === 'people') return authority?.kind !== 'NONE'
  if (page === 'company-settings') return authority?.kind === 'SUPER_ADMIN'
  return true
}

/** 菜单角标：例如 alerts = 进行中（无人认领）的预警数、people = 待批准数；0 或未知时不显示。 */
export type AdminNavBadges = Partial<Record<AdminPage, number | null>>
const badgeText = (n: number) => (n > 99 ? '99+' : String(n))

/** 一级分组的线性图标（同一套 24×24 描边，不用 emoji）。 */
const iconPaths: Record<NavIcon, string> = {
  home: 'M4 11 12 4l8 7M6 9.5V20h4.5v-5h3v5H18V9.5',
  farm: 'M3 17c3-2 6-2 9 0s6 2 9 0M3 12c3-2 6-2 9 0s6 2 9 0M12 3v5M9 5l3 3 3-3',
  bell: 'M6 16V11a6 6 0 1 1 12 0v5l1.5 2h-15L6 16ZM10 20.5a2 2 0 0 0 4 0',
  device: 'M7 7h10v10H7zM9.5 3v4M14.5 3v4M9.5 17v4M14.5 17v4M3 9.5h4M3 14.5h4M17 9.5h4M17 14.5h4',
  review: 'M8 4h8l1 2h2v15H5V6h2l1-2ZM8.5 13l2.5 2.5 4.5-5',
  data: 'M4 20V4M4 20h16M8 16v-4M12 16V8M16 16v-6',
  people: 'M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7ZM3 20c.5-3.5 3-5.5 6-5.5s5.5 2 6 5.5M16 11a3 3 0 1 0 0-6M18 14.5c1.7.6 2.8 2.5 3 5.5',
  system: 'M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6ZM19.4 13.5a7.5 7.5 0 0 0 0-3l2-1.6-2-3.4-2.4 1a7.5 7.5 0 0 0-2.6-1.5L14 2.5h-4l-.4 2.5A7.5 7.5 0 0 0 7 6.5l-2.4-1-2 3.4 2 1.6a7.5 7.5 0 0 0 0 3l-2 1.6 2 3.4 2.4-1a7.5 7.5 0 0 0 2.6 1.5l.4 2.5h4l.4-2.5a7.5 7.5 0 0 0 2.6-1.5l2.4 1 2-3.4-2-1.6Z',
}
function NavIconSvg({ icon }: { icon: NavIcon }) {
  return <svg className="admin-nav-icon" viewBox="0 0 24 24" aria-hidden="true"><path d={iconPaths[icon]} /></svg>
}
const Chevron = ({ open }: { open: boolean }) => <svg className="admin-nav-chevron" viewBox="0 0 24 24" aria-hidden="true"><path d={open ? 'm6 15 6-6 6 6' : 'm6 9 6 6 6-6'} /></svg>

/**
 * 侧栏导航：一级分组（图标 + 可折叠）→ 二级页面 → 少数三级折叠（运维工具）。
 * 桌面默认展开；“收起导航”后为窄栏，只显示一级图标，点击或悬停弹出该组页面列表（键盘可达，Esc 关闭）。
 * ≤1100 始终窄栏；≤640 为抽屉。companyAccess：公司级页面（农事页面）入口按所选公司的权限显示。
 */
export default function AdminSidebar({ page: openPage, stationId, unitId, onSelect, footer, ready = true, availablePages, badges, companyAccess, userId, platformAdmin = false, memberAuthority }: { companyAccess?: FunctionAccess
  /** 当前公司里“我能管谁”：决定“人员”“公司设置”是否显示。 */
  memberAuthority?: NavMemberAuthority | null
  /** 平台超级管理员：显示“职责设置” */
  platformAdmin?: boolean
  /** 登录账号编号：侧栏收起与分组展开按账号记 */
  userId?: string
  page: AdminPage; stationId?: string; unitId?:string; onSelect?: (page: AdminPage) => void; footer?: ReactNode; ready?: boolean; availablePages?: readonly AdminPage[]; badges?: AdminNavBadges }) {
  // 盒子页不在菜单里，菜单上算在“设备”
  const page = openPage === 'device' ? 'devices' : openPage
  const access = useContext(PermissionContext)
  const pinKey = accountKey(pinnedKey, userId), openKeyName = accountKey(groupsKey, userId)
  const [storedPin, setPinned] = useState(() => storedPinned(pinKey))
  const compact = useSyncExternalStore(subscribeCompact, compactNow, () => false)
  const pinned = storedPin && !compact
  const toggle = useRef<HTMLButtonElement>(null), navId = useId()
  // 手机（≤640）上导航是抽屉：由页面左上角的“菜单”按钮打开，选中页面、点遮罩或按 Esc 关闭。
  const [mobileOpen, setMobileOpen] = useState(false)
  const mobileTrigger = useRef<HTMLButtonElement>(null), asideRef = useRef<HTMLElement>(null)
  const expanded = pinned || mobileOpen
  const state = pinned ? 'pinned' : mobileOpen ? 'drawer' : 'collapsed'
  // 窄栏弹出：哪一组的页面列表正弹出（null = 都没弹出）
  const [flyout, setFlyout] = useState<string | null>(null)
  const flyoutTimer = useRef(0)
  const iconRefs = useRef(new Map<string, HTMLButtonElement>())
  const [opened, setOpened] = useState<OpenState>(() => storedGroups(openKeyName))
  // 换账号（同一个侧栏实例）时改读新账号的记录
  useEffect(() => { setPinned(storedPinned(pinKey)); setOpened(storedGroups(openKeyName)) }, [pinKey, openKeyName])
  const persist = (next: boolean) => {
    setPinned(next)
    try { window.localStorage.setItem(pinKey, String(next)) } catch { /* 本页仍可使用，不改变其他本机资料。 */ }
  }
  useEffect(() => {
    const synchronize = (event: StorageEvent) => {
      if (event.key === pinKey || event.key === null) setPinned(event.newValue !== 'false')
      if (event.key === openKeyName) setOpened(storedGroups(openKeyName))
    }
    window.addEventListener('storage', synchronize)
    return () => window.removeEventListener('storage', synchronize)
  }, [pinKey, openKeyName])
  const closeMobile = (returnFocus: boolean) => {
    setMobileOpen(false)
    if (returnFocus) mobileTrigger.current?.focus()
  }
  useEffect(() => {
    if (!mobileOpen) return
    asideRef.current?.querySelector<HTMLElement>('nav :is(a, button)')?.focus()
    // 抽屉开着时把窗口拉宽到桌面宽度，自动收起，避免残留遮罩。
    const onResize = () => { if (window.innerWidth > 640) setMobileOpen(false) }
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [mobileOpen])
  // 离开窄栏（固定展开或打开抽屉）时收掉弹出
  useEffect(() => { if (expanded) setFlyout(null) }, [expanded])
  const groups = ready ? adminNavGroups.map(group => ({ ...group, entries: group.entries.filter(([key]) => (!availablePages || availablePages.includes(key)) && memberPageVisible(key, memberAuthority, platformAdmin) && adminPageAllowed(key, companyAccess && farmSidePages.includes(key) ? companyAccess : access, platformAdmin)) })).filter(group => group.entries.length) : []
  const current = groups.find(group => group.entries.some(([key]) => key === page))
  // 当前页所在分组（含三级）自动展开，不写进本机记录；换页时换成新页所在的组。用户点标题后以用户的为准。
  const [auto, setAuto] = useState<ReadonlySet<string>>(() => autoKeys(page))
  useEffect(() => { setAuto(autoKeys(page)) }, [page])
  const openKey = (key: string) => auto.has(key) || (opened[key] ?? false)
  const isOpen = (group: AdminNavGroup) => openKey(group.group)
  const subOpen = (group: AdminNavGroup) => openKey(subKey(group))
  const setOpen = (key: string, value: boolean) => {
    setAuto(prior => { if (!prior.has(key)) return prior; const next = new Set(prior); next.delete(key); return next })
    setOpened(prior => { const next = { ...prior, [key]: value }; saveGroups(openKeyName, next); return next })
  }
  const badgeSum = (pages: ReadonlyArray<[AdminPage, string]>) => pages.reduce((sum, [key]) => sum + (badges?.[key] ?? 0), 0)

  const openFlyout = (name: string, focusFirst = false) => {
    window.clearTimeout(flyoutTimer.current)
    setFlyout(name)
    if (focusFirst) requestAnimationFrame(() => document.getElementById(`${navId}-flyout`)?.querySelector<HTMLElement>('a, button')?.focus())
  }
  const closeFlyout = (returnFocus = false) => {
    window.clearTimeout(flyoutTimer.current)
    const name = flyout
    setFlyout(null)
    if (returnFocus && name) iconRefs.current.get(name)?.focus()
  }
  const leaveSoon = () => { window.clearTimeout(flyoutTimer.current); flyoutTimer.current = window.setTimeout(() => setFlyout(null), 200) }
  useEffect(() => () => window.clearTimeout(flyoutTimer.current), [])

  const entry = (key: AdminPage, label: string, inSub: boolean, afterSelect?: () => void) => {
    const badge = badges?.[key]
    // 人员旁是“待批准 N”，其他页是进行中的条数
    const pending = key === 'people'
    const named = badge ? pending ? `${label}（待批准 ${badge}）` : `${label}（${badge} 条进行中）` : label
    const hint = inSub ? adminNavHints[key] : undefined
    const legacy = legacyNavPages.includes(key)
    const content = <><span className="admin-nav-label">{label}{legacy && <span className="admin-nav-tag">旧版</span>}{hint && <span className="admin-nav-hint">{hint}</span>}</span>{badge ? <span className={cx('admin-nav-badge', pending && 'admin-nav-badge--pending')} aria-hidden="true">{pending ? `待批准 ${badgeText(badge)}` : badgeText(badge)}</span> : null}</>
    const className = cx('admin-nav-entry', inSub && 'admin-nav-entry--sub', page === key && 'active')
    return onSelect
      ? <button type="button" className={className} aria-label={named} title={named} aria-current={page === key ? 'page' : undefined} key={key} onClick={() => { if (mobileOpen) closeMobile(false); afterSelect?.(); onSelect(key) }}>{content}</button>
      : <a className={className} aria-label={named} title={named} aria-current={page === key ? 'page' : undefined} href={adminPageHref(key, stationId, unitId)} key={key} onClick={() => { setMobileOpen(false); afterSelect?.() }}>{content}</a>
  }
  /** 组内页面（二级 + 三级折叠）；弹出列表里三级直接平铺在小标题下。 */
  const pages = (group: typeof groups[number], inFlyout: boolean) => {
    const subPages = group.entries.filter(([key]) => group.sub?.pages.includes(key))
    const direct = group.entries.filter(([key]) => !group.sub?.pages.includes(key))
    const after = inFlyout ? () => closeFlyout() : undefined
    const screens = group.icon === 'home' && operationAllowed(access, '/screens')
      ? <a className="admin-nav-entry admin-nav-entry--external" href="/screens" aria-label="基地大屏目录" title="基地大屏目录（大屏页面）"><span className="admin-nav-label">基地大屏</span><svg className="admin-nav-external" viewBox="0 0 24 24" aria-hidden="true"><path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5" /></svg></a> : null
    const subId = `${navId}-${group.group}-${group.sub?.group}${inFlyout ? '-flyout' : ''}`
    const open = inFlyout || subOpen(group)
    const subBadge = badgeSum(subPages)
    return <>
      {direct.map(([key, label]) => entry(key, label, false, after))}
      {screens}
      {group.sub && subPages.length > 0 && <div className="admin-nav-sub" data-open={open}>
        {inFlyout
          ? <p className="admin-nav-sub-title">{group.sub.group}</p>
          : <button type="button" className={cx('admin-nav-sub-head', subPages.some(([key]) => key === page) && 'has-current')} aria-expanded={open} aria-controls={subId} title={group.sub.group}
            aria-label={!open && subBadge ? `${group.sub.group}（${subBadge} 条进行中）` : group.sub.group} onClick={() => setOpen(subKey(group), !open)}>
            <span className="admin-nav-label">{group.sub.group}</span>{!open && subBadge > 0 && <span className="admin-nav-dot" aria-hidden="true" />}<Chevron open={open} /></button>}
        <div id={subId} className="admin-nav-sub-list" hidden={!open}>{subPages.map(([key, label]) => entry(key, label, true, after))}</div>
      </div>}
    </>
  }

  return <><button type="button" ref={mobileTrigger} className="admin-nav-mobile-trigger" aria-label="打开导航菜单" title="打开导航菜单" aria-expanded={mobileOpen} aria-controls={navId} onClick={() => setMobileOpen(true)}>
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M4 12h16M4 17h16" /></svg>
    </button>
    {mobileOpen && <div className="admin-nav-scrim" aria-hidden="true" onClick={() => closeMobile(true)} />}
    <aside ref={asideRef} aria-label="管理导航" className="sidebar admin-sidebar" role={mobileOpen ? 'dialog' : undefined} aria-modal={mobileOpen || undefined} data-state={state} data-expanded={expanded} data-pinned={pinned} data-mobile-open={mobileOpen}
    onKeyDownCapture={event => {
      if (event.key === 'Escape' && flyout) { event.preventDefault(); event.stopPropagation(); closeFlyout(true); return }
      if (event.key === 'Escape' && mobileOpen) {
        event.preventDefault(); event.stopPropagation(); closeMobile(true); return
      }
      // 手机抽屉打开时 Tab 只在抽屉内循环
      if (event.key === 'Tab' && mobileOpen) {
        const items = focusables(event.currentTarget)
        const first = items[0], last = items[items.length - 1]
        if (items.length && event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus() }
        else if (items.length && !event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus() }
      }
    }}
    onBlurCapture={event => { if (flyout && (!(event.relatedTarget instanceof Node) || !event.currentTarget.contains(event.relatedTarget))) setFlyout(null) }}>
    <div className="admin-sidebar-head"><div className="brand"><span className="admin-nav-mark" aria-hidden="true"><svg viewBox="0 0 48 48"><circle cx="24" cy="24" r="21" /><path d="M12 29c8-1 14-6 19-14 2 9-2 17-12 21M18 31c5-7 10-11 17-14" /></svg></span><div className="admin-nav-brand-copy"><b title="华海AI农业物联网">华海AI农业物联网</b><span>管理后台</span></div></div>
      <button type="button" ref={toggle} className="admin-nav-toggle" aria-label={pinned ? '收起导航' : '固定展开导航'} title={pinned ? '收起导航' : '固定展开导航'} aria-expanded={expanded} aria-pressed={pinned} aria-controls={navId} onClick={() => persist(!pinned)}>
        <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M8 4v16" /><path d={pinned ? 'm16 9-3 3 3 3' : 'm13 9 3 3-3 3'} /></svg><span className="admin-nav-label">{pinned ? '收起导航' : '固定展开导航'}</span>
      </button></div>
    <nav id={navId} aria-label="主导航">{groups.map(group => {
      const sum = badgeSum(group.entries), active = current?.group === group.group
      if (!expanded) {
        // 窄栏：只显示一级图标；点击 / 悬停弹出该组页面列表
        const showing = flyout === group.group
        const label = sum ? `${group.group}（${sum} 条进行中）` : group.group
        return <section key={group.group} className="admin-nav-rail-group" data-active={active || undefined}
          onPointerEnter={event => { if (event.pointerType !== 'touch') openFlyout(group.group) }} onPointerLeave={event => { if (event.pointerType !== 'touch') leaveSoon() }}>
          <button type="button" ref={node => { if (node) iconRefs.current.set(group.group, node); else iconRefs.current.delete(group.group) }} className={cx('admin-nav-rail-icon', active && 'has-current')}
            aria-label={label} title={group.group} aria-haspopup="true" aria-expanded={showing} aria-controls={showing ? `${navId}-flyout` : undefined}
            onClick={() => (showing ? closeFlyout() : openFlyout(group.group, true))}
            onKeyDown={event => { if (event.key === 'ArrowRight' || event.key === 'ArrowDown') { event.preventDefault(); openFlyout(group.group, true) } }}>
            <NavIconSvg icon={group.icon} />{sum > 0 && <span className="admin-nav-dot" aria-hidden="true" />}
          </button>
          {showing && <div id={`${navId}-flyout`} className="admin-nav-flyout" role="group" aria-label={group.group}
            style={{ top: Math.max(8, Math.min((iconRefs.current.get(group.group)?.getBoundingClientRect().top ?? 8), (typeof window === 'undefined' ? 600 : window.innerHeight) - 320)) }}
            onPointerEnter={() => window.clearTimeout(flyoutTimer.current)}>
            <p className="admin-nav-flyout-title">{group.group}</p>
            {pages(group, true)}
          </div>}
        </section>
      }
      const open = isOpen(group), listId = `${navId}-${group.group}`
      return <section key={group.group} className="admin-nav-group" data-open={open} data-active={active || undefined}>
        <button type="button" className={cx('admin-nav-group-head', active && 'has-current')} aria-expanded={open} aria-controls={listId} title={group.group}
          aria-label={!open && sum ? `${group.group}（${sum} 条进行中）` : group.group} onClick={() => setOpen(group.group, !open)}>
          <NavIconSvg icon={group.icon} /><span className="admin-nav-label">{group.group}</span>{!open && sum > 0 && <span className="admin-nav-dot" aria-hidden="true" />}<Chevron open={open} />
        </button>
        <div id={listId} className="admin-nav-group-list" hidden={!open}>{pages(group, false)}</div>
      </section>
    })}</nav><div className="sidebar-source">{footer ?? <span>在线管理模式</span>}</div></aside></>
}
