import { useContext, useEffect, useId, useRef, useState, useSyncExternalStore, type ReactNode } from 'react'
import { focusables } from './design/overlay'
import { PermissionContext } from './PermissionContext'
import { operationAllowed, type FunctionAccess } from './functionPermissions'
import './AdminSidebar.css'

export type AdminPage = 'permissions' | 'people' | 'ponds' | 'devices' | 'add-box' | 'add-probe' | 'farm' | 'alerts' | 'alert-settings' | 'gateway-onboarding' | 'overview' | 'identity' | 'organizations' | 'stations' | 'gateways' | 'mqtt' | 'sensor-config' | 'sensor-templates' | 'gateway-apps' | 'sensors' | 'inspections' | 'telemetry' | 'ingress' | 'security' | 'corrections' | 'protocol' | 'health' | 'recovery' | 'approvals' | 'advice' | 'audit'

export const adminNavGroups: Array<{ group: string; entries: Array<[AdminPage, string]>; collapsible?: boolean }> = [
  { group: '运营', entries: [['overview', '运营总览']] },
  { group: '预警', entries: [['alerts', '预警列表'], ['alert-settings', '提醒设置']] },
  { group: '组织与权限', entries: [['people', '人员'], ['organizations', '公司管理'], ['permissions', '人员高级设置'], ['identity', '后台登录账号']] },
  { group: '基地设备', entries: [['devices', '设备中心'], ['add-box', '加盒子'], ['add-probe', '加探头'], ['stations', '基地']] },
  // 技术页：默认收起，按实际使用先后排；日常安装走“安装设备”，这里给运维处理特殊情况
  { group: '运维工具', collapsible: true, entries: [['gateway-onboarding', '新增网关接入'], ['sensor-templates', '接入新传感器'], ['gateways', '网关'], ['sensors', '传感器'], ['sensor-config', '传感器采集配置'], ['mqtt', 'MQTT 接入'], ['gateway-apps', '采集程序升级']] },
  { group: '生产管理', entries: [['ponds', '塘总览'], ['farm', '更多农事功能']] },
  { group: '生产质量', entries: [['inspections', '检测档案'], ['approvals', '待审批']] },
  { group: 'AI 与控制', entries: [['advice', '建议审核']] },
  { group: '数据治理', entries: [['telemetry', '实时与历史遥测'], ['ingress', '接入消息与拒绝'], ['corrections', '遥测更正申请'], ['protocol', '协议指标与变更']] },
  { group: '系统', entries: [['security', '系统安全事件'], ['health', '系统健康'], ['recovery', '备份恢复与外部对接'], ['audit', '系统审计']] },
]

/** 运维工具每一项“什么时候用”（菜单里的一行小字）。 */
export const adminNavHints: Partial<Record<AdminPage, string>> = {
  'gateway-onboarding': '向导处理不了的盒子接入（看页面底部的技术接入）',
  'sensor-templates': '维护探头型号模板、批量核对接入记录时用',
  gateways: '查看或修改盒子档案、停用盒子时用',
  sensors: '查看探头清单、地址和状态时用',
  'sensor-config': '改采集间隔、地址或停用探头时用，新装不用',
  mqtt: '盒子改用 MQTT 上报或更换接入凭据时用',
  'gateway-apps': '给盒子升级采集程序时用',
}

const pageReadPaths: Partial<Record<AdminPage, string>> = {
  overview: '/overview', identity: '/users', organizations: '/organizations', stations: '/stations', gateways: '/gateways',
  'gateway-onboarding': '/gateway-onboardings', mqtt: '/mqtt/stations/{station_id}', 'sensor-config': '/gateways/{gateway_id}/configuration',
  'sensor-templates': '/sensor-model-templates', 'gateway-apps': '/gateway-app-releases', sensors: '/sensors', inspections: '/inspections',
  telemetry: '/telemetry/latest', ingress: '/ingest/messages', security: '/alerts', corrections: '/telemetry-corrections', protocol: '/metrics',
  health: '/system/health', recovery: '/system/jobs', approvals: '/change-requests', advice: '/decision-advice', audit: '/audit-logs', permissions: '/function-permissions',
}
/** 农事侧页面（按公司读取，需公司成员身份）：只看是否允许进入后台，具体功能由业务服务按公司权限判断。 */
export const farmSidePages: readonly AdminPage[] = ['farm', 'ponds', 'devices', 'people', 'alerts', 'alert-settings']
export function adminPageAllowed(page: AdminPage, access?: FunctionAccess): boolean {
  if (!access?.route_permissions) return true
  if (page === 'permissions' && access.is_company_permission_owner && access.surface_mode === 'BACKEND_AND_SCREEN') return true
  if (page === 'sensor-templates') return operationAllowed(access, '/sensor-model-templates') || operationAllowed(access, '/sensors', 'POST')
  if (page === 'gateway-onboarding') return operationAllowed(access, '/gateway-onboardings') || operationAllowed(access, '/gateway-onboardings', 'POST')
  // 加盒子 / 加探头：与原“新增网关接入”“接入新传感器”同一权限
  if (page === 'add-box') return adminPageAllowed('gateway-onboarding', access)
  if (page === 'add-probe') return adminPageAllowed('sensor-templates', access)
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
  return adminNavGroups.flatMap(group => group.entries).find(([key]) => key === requested)?.[0] ?? 'overview'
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
const shortLabels: Record<AdminPage, string> = {
  overview: '总览', people: '人员', permissions: '高级', identity: '账号', organizations: '公司', stations: '基地',
  gateways: '网关', 'gateway-onboarding': '新增', 'add-box': '加盒', 'add-probe': '加探', mqtt: 'MQTT', sensors: '探头', 'sensor-config': '采集',
  'sensor-templates': '接入', 'gateway-apps': '升级', ponds: '塘', devices: '设备', farm: '农事', inspections: '检测',
  approvals: '审批', advice: '建议',
  telemetry: '遥测', ingress: '消息', corrections: '更正', protocol: '协议', security: '安全',
  alerts: '预警', 'alert-settings': '提醒',
  health: '健康', recovery: '恢复', audit: '审计',
}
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
function storedPinned() {
  try { return window.localStorage.getItem(pinnedKey) === 'true' } catch { return false }
}

/** 菜单角标：例如 alerts = 进行中（无人认领）的预警数；0 或未知时不显示。 */
export type AdminNavBadges = Partial<Record<AdminPage, number | null>>
const badgeText = (n: number) => (n > 99 ? '99+' : String(n))

/** companyAccess：公司级页面（农事页面与人员高级设置）入口按所选公司的权限显示，不受当前基地影响；不传时与其他入口同用 PermissionContext。 */
export default function AdminSidebar({ page, stationId, unitId, onSelect, footer, ready = true, availablePages, badges, companyAccess }: { companyAccess?: FunctionAccess; page: AdminPage; stationId?: string; unitId?:string; onSelect?: (page: AdminPage) => void; footer?: ReactNode; ready?: boolean; availablePages?: readonly AdminPage[]; badges?: AdminNavBadges }) {
  const access = useContext(PermissionContext)
  const [storedPin, setPinned] = useState(storedPinned), [hovered, setHovered] = useState(false)
  const compact = useSyncExternalStore(subscribeCompact, compactNow, () => false)
  const pinned = storedPin && !compact
  const [focusPreview, setFocusPreview] = useState(false), [suppressed, setSuppressed] = useState(false)
  const pointerFocus = useRef(false), toggle = useRef<HTMLButtonElement>(null), navId = useId()
  // 手机（≤640）上导航是抽屉：由页面左上角的“菜单”按钮打开，选中页面、点遮罩或按 Esc 关闭。
  const [mobileOpen, setMobileOpen] = useState(false)
  const mobileTrigger = useRef<HTMLButtonElement>(null), asideRef = useRef<HTMLElement>(null)
  const expanded = pinned || mobileOpen || !suppressed && (hovered || focusPreview)
  const state = pinned ? 'pinned' : suppressed ? 'suppressed' : expanded ? 'preview' : 'collapsed'
  const persist = (next: boolean) => {
    setPinned(next)
    try { window.localStorage.setItem(pinnedKey, String(next)) } catch { /* 本页仍可使用，不改变其他本机资料。 */ }
  }
  const collapsePreview = () => {
    pointerFocus.current = true
    setHovered(false); setFocusPreview(false); setSuppressed(true)
  }
  useEffect(() => {
    const synchronize = (event: StorageEvent) => {
      if (event.key !== pinnedKey && event.key !== null) return
      setPinned(event.newValue === 'true')
      if (event.newValue !== 'true') collapsePreview()
    }
    window.addEventListener('storage', synchronize)
    return () => window.removeEventListener('storage', synchronize)
  }, [])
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
  const groups = ready ? adminNavGroups.map(group => ({ ...group, entries: group.entries.filter(([key]) => (!availablePages || availablePages.includes(key)) && adminPageAllowed(key, companyAccess && (farmSidePages.includes(key) || key === 'permissions') ? companyAccess : access)) })).filter(group => group.entries.length) : []
  // 可折叠的组（运维工具）默认收起；当前页面在组里时自动展开
  const [openGroups, setOpenGroups] = useState<Record<string, boolean>>({})
  const groupOpen = (group: { group: string; entries: Array<[AdminPage, string]> }) => openGroups[group.group] ?? group.entries.some(([key]) => key === page)
  // 进到组里的页面后保持展开（离开到别的页面也不自动收起），用户自己点标题才收起
  useEffect(() => {
    const group = adminNavGroups.find(item => item.collapsible && item.entries.some(([key]) => key === page))
    if (group) setOpenGroups(current => (current[group.group] === undefined ? { ...current, [group.group]: true } : current))
  }, [page])
  return <><button type="button" ref={mobileTrigger} className="admin-nav-mobile-trigger" aria-label="打开导航菜单" title="打开导航菜单" aria-expanded={mobileOpen} aria-controls={navId} onClick={() => setMobileOpen(true)}>
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M4 12h16M4 17h16" /></svg>
    </button>
    {mobileOpen && <div className="admin-nav-scrim" aria-hidden="true" onClick={() => closeMobile(true)} />}
    <aside ref={asideRef} aria-label="管理导航" className="sidebar admin-sidebar" role={mobileOpen ? 'dialog' : undefined} aria-modal={mobileOpen || undefined} data-state={state} data-expanded={expanded} data-pinned={pinned} data-mobile-open={mobileOpen}
    onPointerEnter={event => { if (event.pointerType !== 'touch') { setHovered(true); setSuppressed(false) } }}
    onPointerLeave={() => { pointerFocus.current = false; setHovered(false); setSuppressed(false) }}
    onPointerDownCapture={() => { pointerFocus.current = true; setFocusPreview(false) }}
    onFocusCapture={() => { if (!pointerFocus.current) { setFocusPreview(true); setSuppressed(false) } }}
    onBlurCapture={event => { if (!(event.relatedTarget instanceof Node) || !event.currentTarget.contains(event.relatedTarget)) { setFocusPreview(false); pointerFocus.current = false } }}
    onKeyDownCapture={event => {
      if (event.key === 'Tab') pointerFocus.current = false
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
      if (event.key === 'Escape' && !pinned && expanded) {
        event.preventDefault(); event.stopPropagation(); collapsePreview(); toggle.current?.focus()
      }
    }}>
    <div className="admin-sidebar-head"><div className="brand"><span className="admin-nav-mark" aria-hidden="true"><svg viewBox="0 0 48 48"><circle cx="24" cy="24" r="21" /><path d="M12 29c8-1 14-6 19-14 2 9-2 17-12 21M18 31c5-7 10-11 17-14" /></svg></span><div className="admin-nav-brand-copy"><b title="华海AI农业物联网">华海AI农业物联网</b><span>管理后台</span></div></div>
      <button type="button" ref={toggle} className="admin-nav-toggle" aria-label={pinned ? '收起导航' : '固定展开导航'} title={pinned ? '收起导航' : '固定展开导航'} aria-expanded={expanded} aria-pressed={pinned} aria-controls={navId} onClick={() => { if (pinned) { persist(false); collapsePreview() } else { persist(true); setSuppressed(false) } }}>
        <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M8 4v16" /><path d={pinned ? 'm16 9-3 3 3 3' : 'm13 9 3 3-3 3'} /></svg><span className="admin-nav-label">{pinned ? '收起导航' : '固定展开导航'}</span><span className="admin-nav-short" aria-hidden="true">{pinned ? '收起' : '展开'}</span>
      </button></div>
    <nav id={navId} aria-label="主导航">{ready && operationAllowed(access, '/screens') && <a className="screen-directory-link" href="/screens" aria-label="基地大屏目录" title="基地大屏目录"><span className="admin-nav-short" aria-hidden="true">大屏</span><span className="admin-nav-label">基地大屏目录</span></a>}{groups.map(group => { const open = !group.collapsible || groupOpen(group), listId = navId + '-' + group.group; return <section key={group.group} data-collapsible={group.collapsible || undefined}>{group.collapsible
      ? <button type="button" className="admin-nav-group-toggle" aria-expanded={open} aria-controls={listId} title={group.group} onClick={() => setOpenGroups(current => ({ ...current, [group.group]: !open }))}><span className="admin-nav-short" aria-hidden="true">运维</span><span className="admin-nav-label">{group.group}</span><svg viewBox="0 0 24 24" aria-hidden="true"><path d={open ? 'm6 15 6-6 6 6' : 'm6 9 6 6 6-6'} /></svg></button>
      : <p title={group.group}>{group.group}</p>}<div id={listId} className="admin-nav-group" hidden={!open}>{group.entries.map(([key, label]) => {
      const badge = badges?.[key]
      const named = badge ? `${label}（${badge} 条进行中）` : label
      const hint = group.collapsible ? adminNavHints[key] : undefined
      const content = <><span className="admin-nav-short" aria-hidden="true">{shortLabels[key]}</span><span className="admin-nav-label">{label}{hint && <span className="admin-nav-hint">{hint}</span>}</span>{badge ? <span className="admin-nav-badge" aria-hidden="true">{badgeText(badge)}</span> : null}</>
      return onSelect ? <button type="button" className={page === key ? 'active' : ''} aria-label={named} title={named} aria-current={page === key ? 'page' : undefined} key={key} onClick={event => { if (mobileOpen) closeMobile(false); else if (!pinned && event.detail > 0) collapsePreview(); onSelect(key) }}>{content}</button> : <a className={'admin-nav-entry' + (page === key ? ' active' : '')} aria-label={named} title={named} aria-current={page === key ? 'page' : undefined} href={adminPageHref(key, stationId, unitId)} key={key} onClick={() => setMobileOpen(false)}>{content}</a>
    })}</div></section> })}</nav><div className="sidebar-source">{footer ?? <span>在线管理模式</span>}</div></aside></>
}
