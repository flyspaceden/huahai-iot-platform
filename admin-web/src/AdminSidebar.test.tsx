import { fireEvent, render, screen, within } from '@testing-library/react'
import AdminSidebar, { adminNavGroups, adminPageHref, initialAdminPage } from './AdminSidebar'
import { PermissionContext } from './PermissionContext'
import type { FunctionAccess } from './functionPermissions'

it('独立接入页保留完整菜单顺序、高亮及当前基地跳转', () => {
  render(<AdminSidebar page="sensor-templates" stationId="base-1" />)
  const nav = screen.getByRole('navigation', { name: '主导航' })
  expect(within(nav).getAllByRole('link').slice(1).map(link => link.textContent)).toEqual(adminNavGroups.flatMap(group => group.entries.map(([, label]) => label)))
  expect(within(nav).getByRole('link', { name: '接入新传感器' })).toHaveAttribute('aria-current', 'page')
  expect(within(nav).getByRole('link', { name: '传感器' })).toHaveAttribute('href', '/?station_id=base-1&workspace=sensors')
  expect(within(nav).getByRole('link', { name: '传感器采集配置' })).toHaveAttribute('href', '/?station_id=base-1&workspace=sensor-config')
  expect(within(nav).getByRole('link', { name: '新增网关接入' })).toHaveAttribute('href', '/gateway-onboarding?station_id=base-1')
})

it('普通后台复用同一菜单，点击仍由原页面状态处理', () => {
  const select = vi.fn()
  render(<AdminSidebar page="overview" onSelect={select} />)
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
it('水质基地读取权保留水产入口，明确禁止和仅大屏均隐藏后台入口', () => {
  const access: FunctionAccess = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'station:read'], route_permissions: [
    { path: '/api/iot/admin/v1/aquaculture', method: 'GET', permission_code: 'alert:read', surface: 'BACKEND' },
    { path: '/api/iot/admin/v1/water-monitor', method: 'GET', permission_code: 'station:read', surface: 'BACKEND' },
    { path: '/api/iot/admin/v1/disease-demo', method: 'GET', permission_code: 'station:read', surface: 'BACKEND' },
  ] }
  const view = render(<PermissionContext.Provider value={access}><AdminSidebar page="aquaculture" /></PermissionContext.Provider>)
  expect(screen.getByRole('link', { name: '水体观测与历史' })).toBeInTheDocument()
  view.rerender(<PermissionContext.Provider value={{ ...access, effective_permissions: ['surface.backend.access'] }}><AdminSidebar page="aquaculture" /></PermissionContext.Provider>)
  expect(screen.queryByRole('link', { name: '水体观测与历史' })).not.toBeInTheDocument()
  view.rerender(<PermissionContext.Provider value={{ ...access, surface_mode: 'SCREEN_ONLY' }}><AdminSidebar page="aquaculture" /></PermissionContext.Provider>)
  expect(screen.queryByRole('link', { name: '水体观测与历史' })).not.toBeInTheDocument()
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
