// 分层侧栏：一级分组（图标、可折叠、记住展开）→ 页面；窄栏只显示一级图标并弹出该组页面。
import { readFileSync } from 'node:fs'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import AdminSidebar, { adminNavGroups, adminPageAllowed, adminPageHref, initialAdminPage, type NavMemberAuthority } from './AdminSidebar'
import { PermissionContext } from './PermissionContext'
import { focusables } from './design/overlay'
import type { FunctionAccess } from './functionPermissions'

const pinnedKey = 'huahai.admin.navigation.pinned'
const groupsKey = 'huahai.admin.navigation.groups.v2'
const clear = () => { window.localStorage.removeItem(pinnedKey); window.localStorage.removeItem(groupsKey) }
beforeEach(clear)
afterEach(() => { vi.restoreAllMocks(); clear() })
const sidebar = () => screen.getByRole('complementary', { name: '管理导航' })
const nav = () => screen.getByRole('navigation', { name: '主导航' })
const head = (name: string) => within(nav()).getByRole('button', { name: new RegExp(`^${name}(（|$)`) })
const route = (path: string, method: string, code: string) => ({ path: '/api/iot/admin/v1' + path, method, permission_code: code, surface: 'BACKEND' as const })
const ALL = ['首页', '养殖生产', '预警', '基地与设备', '平台运维', '审核', '数据', '人员与公司', '系统']
// 公司账号没有“平台运维”
const ORDER = ALL.filter(name => name !== '平台运维')
const menu = () => Object.fromEntries([...nav().querySelectorAll('.admin-nav-group')].map(group => [group.querySelector('.admin-nav-group-head')!.getAttribute('title'), [...group.querySelectorAll('.admin-nav-entry')].map(entry => entry.getAttribute('title'))]))

describe('结构与默认展开', () => {
  it('一级分组按顺序、各带图标', () => {
    expect(adminNavGroups.map(g => g.group)).toEqual(ALL)
    render(<AdminSidebar page="overview" platformAdmin />)
    const heads = [...nav().querySelectorAll('.admin-nav-group-head')]
    expect(heads.map(h => h.getAttribute('title'))).toEqual(ALL)
    for (const h of heads) expect(h.querySelector('svg.admin-nav-icon')).not.toBeNull()
    expect(adminNavGroups.find(g => g.group === '人员与公司')!.entries.map(([key]) => key)).toEqual(['organizations', 'insurers', 'crops', 'billing', 'people', 'roles', 'company-settings', 'ai-membership'])
  })

  it('默认只显示一级分组、全部收起，只有当前页所在的组展开', () => {
    render(<AdminSidebar page="overview" stationId="base-1" />)
    expect(head('首页')).toHaveAttribute('aria-expanded', 'true')
    for (const name of ORDER.slice(1)) expect(head(name)).toHaveAttribute('aria-expanded', 'false')
    expect(within(nav()).queryByRole('link', { name: '设备' })).not.toBeInTheDocument()
    expect(window.localStorage.getItem(groupsKey)).toBeNull()
    fireEvent.click(head('基地与设备'))
    expect(within(nav()).getByRole('link', { name: '设备' })).toHaveAttribute('href', '/?station_id=base-1&workspace=devices')
    expect(within(nav()).queryByRole('link', { name: '待审批' })).not.toBeInTheDocument()
  })

  it('当前页所在分组展开并高亮分组标题；当前页高亮', () => {
    render(<AdminSidebar page="health" platformAdmin />)
    expect(head('系统')).toHaveAttribute('aria-expanded', 'true')
    expect(head('系统')).toHaveClass('has-current')
    expect(within(nav()).getByRole('link', { name: '系统健康' })).toHaveAttribute('aria-current', 'page')
  })
})

describe('五种账号的菜单', () => {
  const codes = { GET: { '/overview': 'station:read', '/stations': 'station:read', '/inspections': 'inspection:read', '/gateways': 'gateway:read', '/gateway-onboardings': 'gateway:read', '/telemetry/latest': 'sensor:read' }, POST: { '/gateway-onboardings': 'gateway:create', '/sensors': 'sensor:create' } }
  const routes = Object.entries(codes).flatMap(([method, paths]) => Object.entries(paths).map(([path, code]) => route(path, method, code)))
  const can = (...more: string[]): FunctionAccess => ({ surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'station:read', 'gateway:read', 'sensor:read', 'inspection:read', ...more], route_permissions: routes })
  it.each<[string, FunctionAccess, NavMemberAuthority['kind']]>([
    ['公司负责人', can('gateway:create', 'sensor:create'), 'SUPER_ADMIN'], ['场长', can(), 'STATION_MANAGER'],
    ['设备员', can('gateway:create', 'sensor:create'), 'NONE'], ['养殖员', can(), 'NONE'],
  ])('%s：“基地与设备”只有基地、设备，没有平台运维', (_name, access, kind) => {
    render(<PermissionContext.Provider value={access}><AdminSidebar page="overview" memberAuthority={{ kind, pending_count: 0 }} /></PermissionContext.Provider>)
    expect(menu()['基地与设备']).toEqual(['基地', '设备'])
    expect(menu()).not.toHaveProperty('平台运维')
  })
  it('平台人员：“基地与设备”之后是“平台运维”三页', () => {
    render(<AdminSidebar page="overview" platformAdmin />)
    expect(menu()['基地与设备']).toEqual(['基地', '设备', '进出库'])
    expect(menu()['平台运维']).toEqual(['探头型号', '程序版本', '接入排查'])
  })
})

describe('折叠与记住', () => {
  it('点标题折叠展开并记在本机，重新打开按记住的显示', () => {
    const view = render(<AdminSidebar page="overview" />)
    fireEvent.click(head('养殖生产'))
    expect(within(nav()).getByRole('link', { name: '塘/地块总览' })).toBeInTheDocument()
    fireEvent.click(head('养殖生产'))
    expect(head('养殖生产')).toHaveAttribute('aria-expanded', 'false')
    expect(within(nav()).queryByRole('link', { name: '塘/地块总览' })).not.toBeInTheDocument()
    fireEvent.click(head('首页'))
    expect(head('首页')).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(head('系统'))
    expect(JSON.parse(window.localStorage.getItem(groupsKey)!)).toEqual({ 养殖生产: false, 首页: false, 系统: true })
    view.unmount()
    render(<AdminSidebar page="overview" />)
    // 当前页所在的组仍自动展开；用户点开的组按记住的显示
    expect(head('首页')).toHaveAttribute('aria-expanded', 'true')
    expect(head('养殖生产')).toHaveAttribute('aria-expanded', 'false')
    expect(head('系统')).toHaveAttribute('aria-expanded', 'true')
  })

  it('换到另一组里的页面时那一组自动展开、原来自动展开的组收起；自动展开不写进本机记录', () => {
    const view = render(<AdminSidebar page="overview" onSelect={vi.fn()} />)
    view.rerender(<AdminSidebar page="telemetry" onSelect={vi.fn()} />)
    expect(head('数据')).toHaveAttribute('aria-expanded', 'true')
    expect(head('首页')).toHaveAttribute('aria-expanded', 'false')
    expect(window.localStorage.getItem(groupsKey)).toBeNull()
    view.rerender(<AdminSidebar page="devices" onSelect={vi.fn()} />)
    expect(head('基地与设备')).toHaveAttribute('aria-expanded', 'true')
    expect(head('数据')).toHaveAttribute('aria-expanded', 'false')
  })

  it('本机存储不可用时照常折叠，不碰其他本机资料；损坏的记录按默认显示', () => {
    window.localStorage.setItem('其他业务草稿', '保留')
    window.localStorage.setItem(groupsKey, '{坏')
    render(<AdminSidebar page="alerts" />)
    expect(head('预警')).toHaveAttribute('aria-expanded', 'true')
    const set = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('full') })
    fireEvent.click(head('预警'))
    expect(head('预警')).toHaveAttribute('aria-expanded', 'false')
    set.mockRestore()
    expect(window.localStorage.getItem('其他业务草稿')).toBe('保留')
    window.localStorage.removeItem('其他业务草稿')
  })
})

describe('按账号记住', () => {
  afterEach(() => { for (const key of Object.keys(localStorage)) if (key.startsWith('huahai.admin.navigation.')) localStorage.removeItem(key) })
  it('分组展开与收起导航按账号分开记：换人登录各看各的，换回来按原账号记住的显示', () => {
    const view = render(<AdminSidebar userId="u-a" page="overview" />)
    fireEvent.click(head('系统'))
    fireEvent.click(screen.getByRole('button', { name: '收起导航' }))
    expect(sidebar()).toHaveAttribute('data-state', 'collapsed')
    expect(localStorage.getItem(groupsKey + ':u-a')).toContain('"系统":true')
    expect(localStorage.getItem(pinnedKey + ':u-a')).toBe('false')
    expect(localStorage.getItem(groupsKey)).toBeNull()
    expect(localStorage.getItem(pinnedKey)).toBeNull()
    // 同一个侧栏换账号：改读新账号的记录（默认宽栏、分组收起）
    view.rerender(<AdminSidebar userId="u-b" page="overview" />)
    expect(sidebar()).toHaveAttribute('data-state', 'pinned')
    expect(head('系统')).toHaveAttribute('aria-expanded', 'false')
    view.unmount()
    render(<AdminSidebar userId="u-a" page="overview" />)
    expect(sidebar()).toHaveAttribute('data-state', 'collapsed')
  })
})

describe('红点上浮与权限隐藏', () => {
  it('分组收起时组内角标数上浮到组标题；展开时显示在页面上', () => {
    render(<AdminSidebar page="overview" badges={{ alerts: 3 }} onSelect={vi.fn()} />)
    expect(head('预警')).toHaveAccessibleName('预警（3 条进行中）')
    expect(head('预警').querySelector('.admin-nav-dot')).not.toBeNull()
    fireEvent.click(head('预警'))
    expect(within(nav()).getByRole('button', { name: '预警列表（3 条进行中）' })).toHaveTextContent('3')
    expect(head('预警').querySelector('.admin-nav-dot')).toBeNull()
  })

  it('没有任何可见页面的分组整组隐藏；只有一个页面的分组照常显示', () => {
    const access: FunctionAccess = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'overview:read', 'gateway:create'],
      route_permissions: [route('/overview', 'GET', 'overview:read'), route('/gateway-onboardings', 'POST', 'gateway:create')] }
    render(<PermissionContext.Provider value={access}><AdminSidebar page="overview" /></PermissionContext.Provider>)
    const titles = [...nav().querySelectorAll('.admin-nav-group-head')].map(h => h.getAttribute('title'))
    expect(titles).toContain('首页')
    expect(titles).not.toContain('系统')
    expect(titles).not.toContain('审核')
    expect(within(nav()).getByRole('link', { name: '运营总览' })).toBeInTheDocument()
    fireEvent.click(head('基地与设备'))
    expect(menu()['基地与设备']).toEqual(['设备'])
  })

  it('加盒子、加探头、加气象站只认能新增的权限；只能看的人没有', () => {
    const boxOnly = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'gateway:create'], route_permissions: [route('/gateway-onboardings', 'POST', 'gateway:create')] } as FunctionAccess
    expect(adminPageAllowed('add-box', boxOnly)).toBe(true)
    expect(adminPageAllowed('add-probe', boxOnly)).toBe(false)
    const probeOnly = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'sensor:create'], route_permissions: [route('/sensors', 'POST', 'sensor:create')] } as FunctionAccess
    expect(adminPageAllowed('add-probe', probeOnly)).toBe(true)
    expect(adminPageAllowed('add-box', probeOnly)).toBe(false)
    const initialOnly = { ...probeOnly, route_permissions: [route('/sensor-initializations', 'POST', 'sensor:create')] } as FunctionAccess
    for (const page of ['add-probe', 'add-weather'] as const) expect(adminPageAllowed(page, initialOnly)).toBe(true)
    const viewer = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'gateway:read', 'sensor:read'], route_permissions: [route('/gateway-onboardings', 'GET', 'gateway:read'), route('/sensor-model-templates', 'GET', 'sensor:read')] } as FunctionAccess
    for (const page of ['add-box', 'add-probe', 'add-weather'] as const) expect(adminPageAllowed(page, viewer)).toBe(false)
  })

  it('尚未核实上下文时没有菜单，之后按当前权限过滤并保留高亮', () => {
    const access: FunctionAccess = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'sensor:create'], route_permissions: [route('/sensors', 'POST', 'sensor:create')] }
    const view = render(<AdminSidebar page="devices" ready={false} />)
    expect(within(nav()).queryAllByRole('link')).toHaveLength(0)
    view.rerender(<PermissionContext.Provider value={access}><AdminSidebar page="devices" /></PermissionContext.Provider>)
    expect(screen.getByRole('link', { name: '设备' })).toHaveAttribute('aria-current', 'page')
    expect(screen.queryByRole('link', { name: '基地' })).not.toBeInTheDocument()
  })

  it('本地体验只显示可体验页面', () => {
    const onSelect = vi.fn()
    render(<AdminSidebar page="devices" onSelect={onSelect} availablePages={['health', 'devices']} platformAdmin />)
    expect([...nav().querySelectorAll('.admin-nav-group-head')].map(h => h.getAttribute('title'))).toEqual(['基地与设备', '系统'])
    fireEvent.click(head('系统'))
    fireEvent.click(screen.getByRole('button', { name: '系统健康' }))
    expect(onSelect).toHaveBeenCalledWith('health')
  })
})

describe('人员与公司按“我能管谁”显示（§7.2）', () => {
  const entries = () => [...nav().querySelectorAll('.admin-nav-entry')].map(node => node.getAttribute('title'))
  const peopleGroup = ['公司', '保险公司', '作物管理', 'AI 用量与成本', '人员', '职责设置', '公司设置', 'AI 会员', '人员（待批准 2）', '人员（待批准 1）']
  const shown = () => entries().filter(title => title && peopleGroup.includes(title))
  it('平台超级管理员：公司 · 保险公司 · 作物管理 · AI 用量与成本 · 人员 · 职责设置，没有公司设置和 AI 会员', () => {
    render(<AdminSidebar page="people" platformAdmin memberAuthority={{ kind: 'NONE', pending_count: 0 }} />)
    expect(shown()).toEqual(['公司', '保险公司', '作物管理', 'AI 用量与成本', '人员', '职责设置'])
    expect(adminPageAllowed('insurers', undefined, true)).toBe(true)
    expect(adminPageAllowed('crops', undefined, true)).toBe(true)
    expect(adminPageAllowed('billing', undefined, true)).toBe(true)
    // 直接打开地址也不放行
    expect(adminPageAllowed('ai-membership', undefined, true)).toBe(false)
  })
  it('公司超级管理员：人员（待批准 N） · 公司设置 · AI 会员', () => {
    render(<AdminSidebar page="people" memberAuthority={{ kind: 'SUPER_ADMIN', pending_count: 2 }} badges={{ people: 2 }} />)
    expect(shown()).toEqual(['人员（待批准 2）', '公司设置', 'AI 会员'])
    expect(adminPageAllowed('insurers', undefined, false)).toBe(false)
    expect(adminPageAllowed('crops', undefined, false)).toBe(false)
    expect(adminPageAllowed('billing', undefined, false)).toBe(false)
    expect(within(nav()).queryByRole('link', { name: 'AI 用量与成本' })).not.toBeInTheDocument()
    expect(within(nav()).getByRole('link', { name: '人员（待批准 2）' })).toHaveTextContent('待批准 2')
  })
  it('场长：人员 · AI 会员；其他职责：只有 AI 会员（只看总览）', () => {
    const { rerender } = render(<AdminSidebar page="people" memberAuthority={{ kind: 'STATION_MANAGER', pending_count: 1 }} badges={{ people: 1 }} />)
    expect(shown()).toEqual(['人员（待批准 1）', 'AI 会员'])
    rerender(<AdminSidebar page="overview" memberAuthority={{ kind: 'NONE', pending_count: 0 }} />)
    fireEvent.click(head('人员与公司'))
    expect(shown()).toEqual(['AI 会员'])
  })
  it('保险查看账号：没有 AI 会员', () => {
    const insurer: FunctionAccess = { surface_mode: 'INSURER_SCREEN', effective_permissions: [] }
    expect(adminPageAllowed('ai-membership', insurer)).toBe(false)
    expect(adminPageAllowed('ai-membership', { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: [] })).toBe(true)
  })
})

describe('链接与旧地址', () => {
  it('所有页面链接只用已知页面，旧地址恢复页面', () => {
    for (const [page] of adminNavGroups.flatMap(group => group.entries)) {
      const url = new URL(adminPageHref(page, 'base-1'), 'https://iot-admin.huahainongke.com')
      expect(url.searchParams.get('station_id')).toBe('base-1')
      if (url.pathname === '/') expect(initialAdminPage(url.search)).toBe(page)
    }
    expect(initialAdminPage('?workspace=made-up')).toBe('overview')
    expect(initialAdminPage('?workspace=https%3A%2F%2Fevil.test')).toBe('overview')
  })

  it('盒子页、加盒子、加探头、加气象站不在菜单里，按地址能打开，打开时高亮“设备”', () => {
    const view = render(<AdminSidebar page="overview" />)
    for (const page of ['device', 'add-box', 'add-probe', 'add-weather'] as const) {
      expect(initialAdminPage('?workspace=' + page)).toBe(page)
      expect(adminNavGroups.flatMap(group => group.entries).some(([key]) => key === page)).toBe(false)
      view.rerender(<AdminSidebar page={page} />)
      expect(within(nav()).getByRole('link', { name: '设备' })).toHaveAttribute('aria-current', 'page')
      expect(head('基地与设备')).toHaveAttribute('aria-expanded', 'true')
    }
  })

  it('平台运维三页按地址只给平台人员', () => {
    for (const page of ['probe-models', 'app-versions', 'access-check'] as const) expect([adminPageAllowed(page, undefined, true), adminPageAllowed(page, undefined, false)]).toEqual([true, false])
  })

  it('进出库排在“设备”后面，只给平台超级管理员', () => {
    expect(adminNavGroups.find(group => group.group === '基地与设备')!.entries.map(([key]) => key)).toEqual(['stations', 'devices', 'stock'])
    expect([adminPageAllowed('stock', undefined, true), adminPageAllowed('stock', undefined, false)]).toEqual([true, false])
  })

  it('首页组里有基地大屏外链（有大屏权限时）', () => {
    render(<AdminSidebar page="overview" />)
    expect(within(nav()).getByRole('link', { name: '基地大屏目录' })).toHaveAttribute('href', '/screens')
  })
})

describe('窄栏：只显示一级图标，弹出该组页面', () => {
  it('收起后记住窄栏；点图标弹出列表，选中页面后收起；Esc 关闭并把焦点还给图标', () => {
    const select = vi.fn()
    render(<AdminSidebar page="overview" onSelect={select} badges={{ alerts: 2 }} />)
    expect(sidebar()).toHaveAttribute('data-state', 'pinned')
    fireEvent.click(screen.getByRole('button', { name: '收起导航' }))
    expect(window.localStorage.getItem(pinnedKey)).toBe('false')
    expect(sidebar()).toHaveAttribute('data-expanded', 'false')
    expect(within(nav()).queryByRole('button', { name: '运营总览' })).not.toBeInTheDocument()
    const icons = [...nav().querySelectorAll('.admin-nav-rail-icon')]
    expect(icons.map(i => i.getAttribute('title'))).toEqual(ORDER)
    expect(within(nav()).getByRole('button', { name: '预警（2 条进行中）' }).querySelector('.admin-nav-dot')).not.toBeNull()
    const device = within(nav()).getByRole('button', { name: '基地与设备' })
    fireEvent.click(device)
    expect(device).toHaveAttribute('aria-expanded', 'true')
    const flyout = screen.getByRole('group', { name: '基地与设备' })
    fireEvent.click(within(flyout).getByRole('button', { name: '设备' }))
    expect(select).toHaveBeenCalledWith('devices')
    expect(screen.queryByRole('group', { name: '基地与设备' })).not.toBeInTheDocument()
    fireEvent.click(device)
    fireEvent.keyDown(within(screen.getByRole('group', { name: '基地与设备' })).getByRole('button', { name: '设备' }), { key: 'Escape' })
    expect(screen.queryByRole('group', { name: '基地与设备' })).not.toBeInTheDocument()
    expect(device).toHaveFocus()
  })

  it('悬停弹出、移开收起；键盘方向键打开并聚焦第一项', () => {
    vi.useFakeTimers()
    window.localStorage.setItem(pinnedKey, 'false')
    try {
      render(<AdminSidebar page="overview" onSelect={vi.fn()} />)
      const section = within(nav()).getByRole('button', { name: '数据' }).closest('section')!
      fireEvent.pointerEnter(section, { pointerType: 'mouse' })
      expect(screen.getByRole('group', { name: '数据' })).toBeInTheDocument()
      fireEvent.pointerLeave(section, { pointerType: 'mouse' })
      act(() => { vi.advanceTimersByTime(300) })
      expect(screen.queryByRole('group', { name: '数据' })).not.toBeInTheDocument()
      const system = within(nav()).getByRole('button', { name: '系统' })
      fireEvent.keyDown(system, { key: 'ArrowRight' })
      act(() => { vi.runAllTimers() })
      expect(screen.getByRole('group', { name: '系统' })).toBeInTheDocument()
    } finally { vi.useRealTimers() }
  })

  it('窄屏（≤1100）不采用已保存的固定展开，只用窄栏和弹出', () => {
    window.localStorage.setItem(pinnedKey, 'true')
    const original = window.matchMedia
    window.matchMedia = ((query: string) => ({ matches: query === '(max-width: 1100px)', media: query, addEventListener: () => {}, removeEventListener: () => {} })) as unknown as typeof window.matchMedia
    try {
      render(<AdminSidebar page="overview" />)
      expect(sidebar()).toHaveAttribute('data-pinned', 'false')
      expect(sidebar()).toHaveAttribute('data-state', 'collapsed')
      fireEvent.click(within(nav()).getByRole('button', { name: '预警' }))
      expect(screen.getByRole('group', { name: '预警' })).toBeInTheDocument()
      expect(window.localStorage.getItem(pinnedKey)).toBe('true')
    } finally { window.matchMedia = original }
  })

  it('其他页面存储事件同步固定状态，不触发第二次写入', () => {
    render(<AdminSidebar page="overview" />)
    const store = vi.spyOn(Storage.prototype, 'setItem')
    act(() => window.dispatchEvent(new StorageEvent('storage', { key: pinnedKey, newValue: 'false' })))
    expect(sidebar()).toHaveAttribute('data-state', 'collapsed')
    act(() => window.dispatchEvent(new StorageEvent('storage', { key: '其他业务', newValue: 'true' })))
    expect(sidebar()).toHaveAttribute('data-state', 'collapsed')
    act(() => window.dispatchEvent(new StorageEvent('storage', { key: pinnedKey, newValue: 'true' })))
    expect(sidebar()).toHaveAttribute('data-state', 'pinned')
    expect(store).not.toHaveBeenCalled()
  })
})

it('手机抽屉：菜单按钮打开完整分层菜单，选中页面、Esc 或点遮罩关闭，焦点回到菜单按钮', () => {
  const select = vi.fn()
  window.localStorage.setItem(pinnedKey, 'false')
  const { container } = render(<AdminSidebar page="overview" onSelect={select} />)
  const aside = () => container.querySelector('aside.admin-sidebar')!
  const trigger = screen.getByRole('button', { name: '打开导航菜单' })
  fireEvent.click(trigger)
  expect(aside()).toHaveAttribute('data-mobile-open', 'true')
  expect(aside()).toHaveAttribute('data-expanded', 'true')
  expect(screen.getByRole('dialog', { name: '管理导航' })).toHaveAttribute('aria-modal', 'true')
  expect(nav().querySelector('a, button')).toHaveFocus()
  const inside = focusables(aside() as HTMLElement)
  act(() => inside[inside.length - 1].focus())
  fireEvent.keyDown(inside[inside.length - 1], { key: 'Tab' })
  expect(inside[0]).toHaveFocus()
  fireEvent.click(head('基地与设备'))
  fireEvent.click(screen.getByRole('button', { name: '设备' }))
  expect(select).toHaveBeenCalledWith('devices')
  expect(aside()).toHaveAttribute('data-mobile-open', 'false')
  fireEvent.click(trigger)
  fireEvent.keyDown(screen.getByRole('button', { name: '运营总览' }), { key: 'Escape' })
  expect(aside()).toHaveAttribute('data-mobile-open', 'false')
  expect(trigger).toHaveFocus()
  fireEvent.click(trigger)
  fireEvent.click(container.querySelector('.admin-nav-scrim')!)
  expect(aside()).toHaveAttribute('data-mobile-open', 'false')
  expect(aside()).not.toHaveAttribute('role')
})

describe('样式约束', () => {
  const css = readFileSync('src/AdminSidebar.css', 'utf8')
  const rules = (selector: string) => { const start = css.indexOf(selector + ' {'); expect(start).toBeGreaterThanOrEqual(0); return css.slice(start + selector.length + 2).split('}')[0] }
  it('只用设计断点；窄屏正文列固定为窄栏，手机为抽屉', () => {
    expect(css).toContain('.app-shell:has(> .admin-sidebar[data-pinned="true"])')
    expect(css).toContain('grid-template-columns: var(--admin-nav-wide) minmax(0, 1fr)')
    expect(css).toContain('@media (max-width: 1100px)')
    expect(css).toContain('@media (max-width: 640px)')
    expect(css).not.toMatch(/@media[^{]*max-width:\s*(?!1100px|640px)\d+px/)
  })
  it('菜单文字单行省略带全文提示；品牌与页脚高度固定', () => {
    const label = rules('.app-shell .admin-sidebar .admin-nav-label')
    expect(label).toContain('white-space: nowrap'); expect(label).toContain('text-overflow: ellipsis')
    expect(rules('.app-shell .admin-sidebar .brand')).toContain('height: 48px')
    expect(rules('.app-shell .admin-sidebar .sidebar-source')).toContain('height: 48px')
    expect(rules('.app-shell .admin-sidebar nav .admin-nav-group-list')).toContain('padding-left')
  })
  it('菜单名有全文提示；品牌统一', () => {
    render(<AdminSidebar page="overview" onSelect={vi.fn()} />)
    for (const name of ORDER) expect(screen.getByTitle(name, { exact: true })).toBeInTheDocument()
    expect(within(sidebar()).getByText('华海AI农业物联网')).toHaveAttribute('title', '华海AI农业物联网')
  })
})
