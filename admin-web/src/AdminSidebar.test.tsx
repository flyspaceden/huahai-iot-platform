import { fireEvent, render, screen, within } from '@testing-library/react'
import AdminSidebar, { adminNavGroups, adminPageHref, initialAdminPage } from './AdminSidebar'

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
