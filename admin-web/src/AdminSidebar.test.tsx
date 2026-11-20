import { readFileSync } from 'node:fs'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import AdminSidebar, { adminNavGroups, adminPageAllowed, adminPageHref, initialAdminPage } from './AdminSidebar'
import { PermissionContext } from './PermissionContext'
import { focusables } from './design/overlay'
import type { FunctionAccess } from './functionPermissions'

const pinnedKey = 'huahai.admin.navigation.pinned'
beforeEach(() => window.localStorage.removeItem(pinnedKey))
afterEach(() => { vi.restoreAllMocks(); window.localStorage.removeItem(pinnedKey) })
const sidebar = () => screen.getByRole('complementary', { name: '管理导航' })
function pointer(type: 'pointerover' | 'pointerout' | 'pointerdown', target = sidebar(), pointerType = 'mouse') {
  const event = new MouseEvent(type, { bubbles: true, relatedTarget: document.body })
  Object.defineProperty(event, 'pointerType', { value: pointerType })
  fireEvent(target, event)
}

it('独立接入页保留完整菜单顺序、高亮及当前基地跳转', () => {
  render(<AdminSidebar page="sensor-templates" stationId="base-1" />)
  const nav = screen.getByRole('navigation', { name: '主导航' })
  expect(within(nav).getAllByRole('link').slice(1).map(link => link.getAttribute('aria-label'))).toEqual(adminNavGroups.flatMap(group => group.entries.map(([, label]) => label)))
  expect(within(nav).getByRole('link', { name: '接入新传感器' })).toHaveAttribute('aria-current', 'page')
  expect(within(nav).getByRole('link', { name: '传感器' })).toHaveAttribute('href', '/?station_id=base-1&workspace=sensors')
  expect(within(nav).getByRole('link', { name: '传感器采集配置' })).toHaveAttribute('href', '/?station_id=base-1&workspace=sensor-config')
  expect(within(nav).getByRole('link', { name: '新增网关接入' })).toHaveAttribute('href', '/gateway-onboarding?station_id=base-1')
})

it('普通后台复用同一菜单，点击仍由原页面状态处理', () => {
  const select = vi.fn()
  render(<AdminSidebar page="overview" onSelect={select} />)
  fireEvent.click(screen.getByRole('button', { name: '运维工具' }))
  fireEvent.click(screen.getByRole('button', { name: '传感器' }))
  expect(select).toHaveBeenCalledWith('sensors')
  expect(screen.getByRole('button', { name: '运营总览' })).toHaveAttribute('aria-current', 'page')
})

it('链接只使用已知页面，URL恢复页面不丢失菜单目标', () => {
  for (const [page] of adminNavGroups.flatMap(group => group.entries)) {
    const url = new URL(adminPageHref(page, 'base-1'), 'https://iot-admin.huahainongke.com')
    expect(url.searchParams.get('station_id')).toBe('base-1')
    if (url.pathname === '/') expect(initialAdminPage(url.search)).toBe(page)
  }
  expect(initialAdminPage('?workspace=made-up')).toBe('overview')
  expect(initialAdminPage('?workspace=https%3A%2F%2Fevil.test')).toBe('overview')
})
it('仅新增网关权限可以进入本人首次接入，不因此显示网关管理或采集配置', () => {
  const access:FunctionAccess={surface_mode:'BACKEND_AND_SCREEN',effective_permissions:['surface.backend.access','gateway:create'],route_permissions:[{path:'/api/iot/admin/v1/gateway-onboardings',method:'POST',permission_code:'gateway:create',surface:'BACKEND'},{path:'/api/iot/admin/v1/gateways',method:'GET',permission_code:'gateway:read',surface:'BACKEND'},{path:'/api/iot/admin/v1/gateways/{id}/configuration',method:'GET',permission_code:'gateway:read',surface:'BACKEND'}]}
  const view=render(<PermissionContext.Provider value={access}><AdminSidebar page="gateway-onboarding"/></PermissionContext.Provider>)
  expect(screen.getByRole('link',{name:'新增网关接入'})).toBeInTheDocument()
  expect(screen.queryByRole('link',{name:/^网关$/})).not.toBeInTheDocument()
  expect(screen.queryByRole('link',{name:'传感器采集配置'})).not.toBeInTheDocument()
  view.rerender(<PermissionContext.Provider value={{...access,surface_mode:'SCREEN_ONLY'}}><AdminSidebar page="gateway-onboarding"/></PermissionContext.Provider>)
  expect(screen.queryByRole('link',{name:'新增网关接入'})).not.toBeInTheDocument()
})
it('只有新增探头权限可进入接入向导，不出现全型号资料或配置入口',()=>{
  const access:FunctionAccess={surface_mode:'BACKEND_AND_SCREEN',effective_permissions:['surface.backend.access','sensor:create'],route_permissions:[{path:'/api/iot/admin/v1/sensors',method:'POST',permission_code:'sensor:create',surface:'BACKEND'},{path:'/api/iot/admin/v1/sensor-model-templates',method:'GET',permission_code:'template.read',surface:'BACKEND'},{path:'/api/iot/admin/v1/gateways/{id}/configuration',method:'GET',permission_code:'gateway:read',surface:'BACKEND'}]}
  render(<PermissionContext.Provider value={access}><AdminSidebar page="sensor-templates"/></PermissionContext.Provider>)
  expect(screen.getByRole('link',{name:'接入新传感器'})).toHaveAttribute('href','/sensor-onboarding')
  expect(screen.queryByRole('link',{name:'传感器采集配置'})).not.toBeInTheDocument()
  expect(screen.queryByRole('link',{name:/^传感器$/})).not.toBeInTheDocument()
})

it('默认窄栏，悬停只临时覆盖展开，离开立即回窄栏且不存临时态', () => {
  const store = vi.spyOn(Storage.prototype, 'setItem')
  render(<AdminSidebar page="overview" />)
  expect(sidebar()).toHaveAttribute('data-state', 'collapsed')
  expect(screen.getByRole('button', { name: '固定展开导航' })).toHaveAttribute('aria-expanded', 'false')
  pointer('pointerover')
  expect(sidebar()).toHaveAttribute('data-state', 'preview')
  expect(screen.getByRole('button', { name: '固定展开导航' })).toHaveAttribute('aria-expanded', 'true')
  expect(screen.getByRole('button', { name: '固定展开导航' })).toHaveAttribute('aria-pressed', 'false')
  pointer('pointerout')
  expect(sidebar()).toHaveAttribute('data-state', 'collapsed')
  expect(store).not.toHaveBeenCalled()
})

it('同一按钮固定展开，再点时即使鼠标还在栏内也立即收起，离开重入才恢复悬停', () => {
  render(<AdminSidebar page="overview" />)
  pointer('pointerover')
  const toggle = screen.getByRole('button', { name: '固定展开导航' })
  pointer('pointerdown', toggle)
  act(() => toggle.focus())
  fireEvent.click(toggle)
  expect(sidebar()).toHaveAttribute('data-state', 'pinned')
  expect(window.localStorage.getItem(pinnedKey)).toBe('true')
  fireEvent.click(screen.getByRole('button', { name: '收起导航' }))
  expect(sidebar()).toHaveAttribute('data-state', 'suppressed')
  expect(sidebar()).toHaveAttribute('data-expanded', 'false')
  expect(window.localStorage.getItem(pinnedKey)).toBe('false')
  fireEvent.pointerMove(sidebar())
  expect(sidebar()).toHaveAttribute('data-expanded', 'false')
  pointer('pointerout')
  pointer('pointerover')
  expect(sidebar()).toHaveAttribute('data-state', 'preview')
  expect(window.localStorage.getItem(pinnedKey)).toBe('false')
})

it('固定偏好跨普通页面和独立接入页重挂载共用，菜单点击本身不改偏好或基地塘链接', () => {
  const select = vi.fn()
  const view = render(<AdminSidebar page="overview" stationId="base-a" unitId="pond-a" onSelect={select} />)
  fireEvent.click(screen.getByRole('button', { name: '固定展开导航' }))
  const store = vi.spyOn(Storage.prototype, 'setItem')
  fireEvent.click(screen.getByRole('button', { name: '运维工具' }))
  fireEvent.click(screen.getByRole('button', { name: '传感器' }))
  expect(select).toHaveBeenCalledWith('sensors')
  expect(store).not.toHaveBeenCalled()
  view.rerender(<AdminSidebar page="sensors" stationId="base-b" unitId="pond-b" onSelect={select} />)
  expect(sidebar()).toHaveAttribute('data-state', 'pinned')
  expect(screen.getByRole('button', { name: '传感器' })).toHaveAttribute('aria-current', 'page')
  view.unmount()
  render(<AdminSidebar page="sensor-templates" stationId="base-b" unitId="pond-b" />)
  expect(sidebar()).toHaveAttribute('data-state', 'pinned')
  expect(screen.getByRole('link', { name: '新增网关接入' })).toHaveAttribute('href', '/gateway-onboarding?station_id=base-b&unit_id=pond-b')
  expect(screen.getByRole('link', { name: '传感器' })).toHaveAttribute('href', '/?station_id=base-b&unit_id=pond-b&workspace=sensors')
})

it('鼠标点菜单后焦点不把临时导航粘住，未固定时只保留本页选择', () => {
  const select = vi.fn(), store = vi.spyOn(Storage.prototype, 'setItem')
  render(<AdminSidebar page="overview" onSelect={select} />)
  pointer('pointerover')
  fireEvent.click(screen.getByRole('button', { name: '运维工具' }))
  const item = screen.getByRole('button', { name: '传感器' })
  pointer('pointerdown', item)
  act(() => item.focus())
  fireEvent.click(item, { detail: 1 })
  expect(sidebar()).toHaveAttribute('data-expanded', 'false')
  pointer('pointerout')
  expect(select).toHaveBeenCalledWith('sensors')
  expect(sidebar()).toHaveAttribute('data-expanded', 'false')
  expect(store).not.toHaveBeenCalled()
})

it('键盘焦点展开，Escape只收临时态并回按钮，下一次Tab仍能进入导航', () => {
  const store = vi.spyOn(Storage.prototype, 'setItem')
  render(<><AdminSidebar page="overview" /><button>正文</button></>)
  const toggle = screen.getByRole('button', { name: '固定展开导航' })
  act(() => toggle.focus())
  expect(sidebar()).toHaveAttribute('data-state', 'preview')
  fireEvent.keyDown(toggle, { key: 'Escape' })
  expect(sidebar()).toHaveAttribute('data-state', 'suppressed')
  expect(toggle).toHaveFocus()
  expect(store).not.toHaveBeenCalled()
  fireEvent.keyDown(toggle, { key: 'Tab' })
  act(() => screen.getByRole('link', { name: '运营总览' }).focus())
  expect(sidebar()).toHaveAttribute('data-state', 'preview')
  act(() => screen.getByRole('button', { name: '正文' }).focus())
  expect(sidebar()).toHaveAttribute('data-state', 'collapsed')
})

it('固定态Escape不意外改掉用户偏好，只有显式收起按钮写回', () => {
  window.localStorage.setItem(pinnedKey, 'true')
  const store = vi.spyOn(Storage.prototype, 'setItem')
  render(<AdminSidebar page="overview" />)
  const toggle = screen.getByRole('button', { name: '收起导航' })
  fireEvent.keyDown(toggle, { key: 'Escape' })
  expect(sidebar()).toHaveAttribute('data-state', 'pinned')
  expect(store).not.toHaveBeenCalled()
  fireEvent.click(toggle)
  expect(store).toHaveBeenCalledExactlyOnceWith(pinnedKey, 'false')
})

it('触屏不触发假悬停，同一中文按钮可完成展开和收起', () => {
  render(<AdminSidebar page="overview" />)
  pointer('pointerover', sidebar(), 'touch')
  expect(sidebar()).toHaveAttribute('data-expanded', 'false')
  fireEvent.click(screen.getByRole('button', { name: '固定展开导航' }))
  expect(sidebar()).toHaveAttribute('data-expanded', 'true')
  fireEvent.click(screen.getByRole('button', { name: '收起导航' }))
  expect(sidebar()).toHaveAttribute('data-expanded', 'false')
})

it.each(['{损坏', '1', '"true"', 'false'])('损坏或非布尔存储%s不会意外展开', value => {
  window.localStorage.setItem(pinnedKey, value)
  render(<AdminSidebar page="overview" />)
  expect(sidebar()).toHaveAttribute('data-state', 'collapsed')
})

it('存储读取和写入不可用时仍能操作，且不访问其他本机业务资料', () => {
  window.localStorage.setItem('其他业务草稿', '保留')
  const get = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked') })
  const set = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('full') })
  const view = render(<AdminSidebar page="overview" />)
  fireEvent.click(screen.getByRole('button', { name: '固定展开导航' }))
  expect(sidebar()).toHaveAttribute('data-state', 'pinned')
  view.rerender(<AdminSidebar page="farm" />)
  expect(sidebar()).toHaveAttribute('data-state', 'pinned')
  fireEvent.click(screen.getByRole('button', { name: '收起导航' }))
  expect(sidebar()).toHaveAttribute('data-expanded', 'false')
  get.mockRestore(); set.mockRestore()
  expect(window.localStorage.getItem('其他业务草稿')).toBe('保留')
  window.localStorage.removeItem('其他业务草稿')
})

it('其他页面存储事件同步固定状态，不触发第二次持久写入', () => {
  render(<AdminSidebar page="overview" />)
  const store = vi.spyOn(Storage.prototype, 'setItem')
  act(() => window.dispatchEvent(new StorageEvent('storage', { key: pinnedKey, newValue: 'true' })))
  expect(sidebar()).toHaveAttribute('data-state', 'pinned')
  act(() => window.dispatchEvent(new StorageEvent('storage', { key: '其他业务', newValue: 'false' })))
  expect(sidebar()).toHaveAttribute('data-state', 'pinned')
  act(() => window.dispatchEvent(new StorageEvent('storage', { key: pinnedKey, newValue: 'false' })))
  expect(sidebar()).toHaveAttribute('data-state', 'suppressed')
  expect(store).not.toHaveBeenCalled()
})

it('尚未核实上下文时没有菜单，之后仍按当前权限过滤并保留高亮', () => {
  const access: FunctionAccess = { surface_mode: 'BACKEND_AND_SCREEN',
    effective_permissions: ['surface.backend.access', 'sensor:create'], route_permissions: [
      { path: '/api/iot/admin/v1/sensors', method: 'POST', permission_code: 'sensor:create', surface: 'BACKEND' },
    ] }
  const view = render(<AdminSidebar page="sensor-templates" ready={false} />)
  expect(within(screen.getByRole('navigation', { name: '主导航' })).queryAllByRole('link')).toHaveLength(0)
  view.rerender(<PermissionContext.Provider value={access}><AdminSidebar page="sensor-templates" /></PermissionContext.Provider>)
  fireEvent.click(screen.getByRole('button', { name: '固定展开导航' }))
  expect(screen.getByRole('link', { name: '接入新传感器' })).toHaveAttribute('aria-current', 'page')
  expect(screen.queryByRole('link', { name: '传感器采集配置' })).not.toBeInTheDocument()
  view.rerender(<PermissionContext.Provider value={{ ...access, surface_mode: 'SCREEN_ONLY' }}><AdminSidebar page="sensor-templates" /></PermissionContext.Provider>)
  expect(screen.queryByRole('link', { name: '接入新传感器' })).not.toBeInTheDocument()
})

it('窄屏与覆盖样式只作用直接含共享导航的shell，固定窄屏仍保留正文宽度', () => {
  const css = readFileSync('src/AdminSidebar.css', 'utf8')
  expect(css).toContain('.app-shell:has(> .admin-sidebar)')
  expect(css).toContain('.app-shell:has(> .admin-sidebar[data-pinned="true"])')
  expect(css).toContain('grid-template-columns: var(--admin-nav-wide) minmax(0, 1fr)')
  expect(css).toContain('width: min(var(--admin-nav-wide, 240px), calc(100vw - 16px))')
  // 只用设计断点：≤1100 正文列固定为窄栏、展开时覆盖；≤640 改为抽屉
  expect(css).toContain('@media (max-width: 1100px)')
  expect(css).toContain('@media (max-width: 640px)')
  expect(css).not.toMatch(/@media[^{]*max-width:\s*(?!1100px|640px)\d+px/)
  expect(css).toContain('.app-shell:has(> .admin-sidebar[data-pinned])')
  expect(css).not.toMatch(/(?:hover|focus-within)[^{]*\{[^}]*\bwidth\s*:/)
})

it('悬停只横向展开，品牌、分组标题和页脚占位不改变菜单纵向位置', () => {
  const css = readFileSync('src/AdminSidebar.css', 'utf8')
  const rules = (selector: string) => { const start = css.indexOf(selector + ' {'); expect(start).toBeGreaterThanOrEqual(0); return css.slice(start + selector.length + 2).split('}')[0] }
  expect(rules('.app-shell .admin-sidebar .brand')).toContain('height: 48px')
  const group = rules('.app-shell .admin-sidebar nav p')
  expect(group).toContain('height: 18px'); expect(group).toContain('line-height: 18px'); expect(group).toContain('white-space: nowrap')
  expect(rules('.app-shell .admin-sidebar[data-expanded="false"] nav p')).toContain('visibility: hidden')
  expect(rules('.app-shell .admin-sidebar .sidebar-source')).toContain('height: 48px')
  expect(rules('.app-shell .admin-sidebar[data-expanded="false"] .sidebar-source')).toContain('visibility: hidden')
})
it('本地体验只显示可体验页面，默认完整导航不受影响',()=>{
 const onSelect=vi.fn()
 render(<AdminSidebar page="sensor-templates" onSelect={onSelect} availablePages={['identity','sensor-templates']}/>)
 const nav=screen.getByRole('navigation',{name:'主导航'})
 expect(within(nav).getAllByRole('button').filter(button=>!button.classList.contains('admin-nav-group-toggle')).map(button=>button.getAttribute('aria-label'))).toEqual(['后台登录账号','接入新传感器'])
 fireEvent.click(screen.getByRole('button',{name:'后台登录账号'}))
 expect(onSelect).toHaveBeenCalledWith('identity')
 expect(screen.queryByRole('button',{name:'权限管理'})).not.toBeInTheDocument()
})

it('手机抽屉：菜单按钮打开，选中页面、按 Esc 或点遮罩都会关闭，焦点回到菜单按钮', () => {
  const select = vi.fn()
  const { container } = render(<AdminSidebar page="overview" onSelect={select} />)
  const sidebar = () => container.querySelector('aside.admin-sidebar')!
  const trigger = screen.getByRole('button', { name: '打开导航菜单' })
  expect(trigger).toHaveAttribute('aria-expanded', 'false')
  expect(sidebar()).toHaveAttribute('data-mobile-open', 'false')
  fireEvent.click(trigger)
  expect(sidebar()).toHaveAttribute('data-mobile-open', 'true')
  expect(sidebar()).toHaveAttribute('data-expanded', 'true')
  expect(trigger).toHaveAttribute('aria-expanded', 'true')
  expect(screen.getByRole('navigation', { name: '主导航' }).querySelector('a, button')).toHaveFocus()
  // 打开时是模态对话框，Tab 在抽屉内循环
  expect(screen.getByRole('dialog', { name: '管理导航' })).toHaveAttribute('aria-modal', 'true')
  const inside = focusables(sidebar() as HTMLElement)
  act(() => inside[inside.length - 1].focus())
  fireEvent.keyDown(inside[inside.length - 1], { key: 'Tab' })
  expect(inside[0]).toHaveFocus()
  fireEvent.keyDown(inside[0], { key: 'Tab', shiftKey: true })
  expect(inside[inside.length - 1]).toHaveFocus()
  fireEvent.click(screen.getByRole('button', { name: '运维工具' }))
  fireEvent.click(screen.getByRole('button', { name: '传感器' }))
  expect(select).toHaveBeenCalledWith('sensors')
  expect(sidebar()).toHaveAttribute('data-mobile-open', 'false')
  fireEvent.click(trigger)
  fireEvent.keyDown(screen.getByRole('button', { name: '运营总览' }), { key: 'Escape' })
  expect(sidebar()).toHaveAttribute('data-mobile-open', 'false')
  expect(trigger).toHaveFocus()
  fireEvent.click(trigger)
  fireEvent.click(container.querySelector('.admin-nav-scrim')!)
  expect(sidebar()).toHaveAttribute('data-mobile-open', 'false')
  expect(container.querySelector('.admin-nav-scrim')).toBeNull()
  expect(window.localStorage.getItem(pinnedKey)).toBeNull()
  expect(sidebar()).not.toHaveAttribute('role')
  expect(sidebar()).not.toHaveAttribute('aria-modal')
})

it('窄屏（≤1100）不采用已保存的固定展开，只保留窄栏和临时展开', () => {
  window.localStorage.setItem(pinnedKey, 'true')
  const original = window.matchMedia
  window.matchMedia = ((query: string) => ({ matches: query === '(max-width: 1100px)', media: query, addEventListener: () => {}, removeEventListener: () => {} })) as unknown as typeof window.matchMedia
  try {
    render(<AdminSidebar page="overview" />)
    expect(sidebar()).toHaveAttribute('data-pinned', 'false')
    expect(sidebar()).toHaveAttribute('data-state', 'collapsed')
    pointer('pointerover')
    expect(sidebar()).toHaveAttribute('data-state', 'preview')
    pointer('pointerout')
    expect(sidebar()).toHaveAttribute('data-state', 'collapsed')
    expect(window.localStorage.getItem(pinnedKey)).toBe('true')
  } finally { window.matchMedia = original }
})

it('菜单文字单行省略并保留全文提示，分组标题也有全文提示', () => {
  render(<AdminSidebar page="overview" onSelect={vi.fn()} />)
  for (const group of adminNavGroups) expect(screen.getByTitle(group.group, { exact: true })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '备份恢复与外部对接' })).toHaveAttribute('title', '备份恢复与外部对接')
  const css = readFileSync('src/AdminSidebar.css', 'utf8')
  const label = css.slice(css.indexOf('.app-shell .admin-sidebar .admin-nav-label {')).split('}')[0]
  expect(label).toContain('white-space: nowrap'); expect(label).toContain('text-overflow: ellipsis'); expect(label).toContain('overflow: hidden')
})

it('侧栏品牌统一为“华海AI农业物联网”', () => {
  render(<AdminSidebar page="overview" />)
  expect(within(sidebar()).getByText('华海AI农业物联网')).toHaveAttribute('title', '华海AI农业物联网')
  expect(within(sidebar()).getByText('管理后台')).toBeInTheDocument()
})

describe('菜单整理：基地设备与运维工具', () => {
  it('“基地设备”只有设备中心、加盒子、加探头、基地；技术页收进默认收起的“运维工具”，每项一行说明，旧地址照常', () => {
    render(<AdminSidebar page="overview" stationId="base-1" />)
    const nav = screen.getByRole('navigation', { name: '主导航' })
    const device = within(nav).getByText('基地设备').closest('section') as HTMLElement
    expect(within(device).getAllByRole('link').map(a => a.getAttribute('aria-label'))).toEqual(['设备中心', '加盒子', '加探头', '基地'])
    expect(within(device).getByRole('link', { name: '加盒子' })).toHaveAttribute('href', '/?station_id=base-1&workspace=add-box')
    expect(within(device).getByRole('link', { name: '加探头' })).toHaveAttribute('href', '/?station_id=base-1&workspace=add-probe')
    const toggle = within(nav).getByRole('button', { name: '运维工具' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(within(nav).queryByRole('link', { name: '传感器采集配置' })).not.toBeInTheDocument()
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    const tools = toggle.closest('section') as HTMLElement
    expect(within(tools).getAllByRole('link').map(a => a.getAttribute('aria-label'))).toEqual(['新增网关接入', '接入新传感器', '网关', '传感器', '传感器采集配置', 'MQTT 接入', '采集程序升级'])
    expect(within(tools).getByRole('link', { name: '传感器采集配置' })).toHaveTextContent('改采集间隔、地址或停用探头时用，新装不用')
    // 旧地址不变
    expect(within(tools).getByRole('link', { name: '传感器采集配置' })).toHaveAttribute('href', '/?station_id=base-1&workspace=sensor-config')
    expect(within(tools).getByRole('link', { name: '接入新传感器' })).toHaveAttribute('href', '/sensor-onboarding?station_id=base-1')
    expect(initialAdminPage('?workspace=sensor-config')).toBe('sensor-config')
    expect(initialAdminPage('?workspace=add-probe')).toBe('add-probe')
    fireEvent.click(toggle)
    expect(within(nav).queryByRole('link', { name: '传感器' })).not.toBeInTheDocument()
  })

  it('当前页面在运维工具里时自动展开，离开后仍保持展开', () => {
    const view = render(<AdminSidebar page="mqtt" onSelect={vi.fn()} />)
    expect(screen.getByRole('button', { name: '运维工具' })).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByRole('button', { name: 'MQTT 接入' })).toHaveAttribute('aria-current', 'page')
    view.rerender(<AdminSidebar page="overview" onSelect={vi.fn()} />)
    expect(screen.getByRole('button', { name: '运维工具' })).toHaveAttribute('aria-expanded', 'true')
  })

  it('加盒子 / 加探头与原“新增网关接入”“接入新传感器”同一权限', () => {
    const route = (path: string, method: string, code: string) => ({ path: '/api/iot/admin/v1' + path, method, permission_code: code, surface: 'BACKEND' })
    const boxOnly = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'gateway:create'], route_permissions: [route('/gateway-onboardings', 'POST', 'gateway:create')] } as unknown as FunctionAccess
    expect(adminPageAllowed('add-box', boxOnly)).toBe(true)
    expect(adminPageAllowed('add-probe', boxOnly)).toBe(false)
    const probeOnly = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'sensor:create'], route_permissions: [route('/sensors', 'POST', 'sensor:create')] } as unknown as FunctionAccess
    expect(adminPageAllowed('add-probe', probeOnly)).toBe(true)
    expect(adminPageAllowed('add-box', probeOnly)).toBe(false)
  })
})
