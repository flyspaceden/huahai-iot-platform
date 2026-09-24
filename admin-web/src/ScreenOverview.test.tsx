import { render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import ScreenWorkspace from './ScreenWorkspace'

const api = vi.hoisted(() => ({ mode: 'api', read: vi.fn() }))
vi.mock('./api', () => ({ adminApi: api }))
beforeEach(() => {
  api.read.mockReset()
  window.history.replaceState({}, '', '/screens/overview')
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
    ok: true,
    json: async () => ({ features: Array.from({ length: 34 }, (_, index) => ({
      properties: { name: index ? `地区-${index}` : '广东省' },
      geometry: { type: 'Polygon', coordinates: [[[110, 20], [116, 20], [116, 25], [110, 25], [110, 20]]] },
    })) }),
  }))
})
afterEach(() => vi.unstubAllGlobals())

it('uses only the intersected authorized page for the platform wallboard', async () => {
  api.read.mockImplementation((path: string) => Promise.resolve(path.startsWith('/screens?')
    ? { items: [{ station_id: 'a', slug: 'a', published_revision_id: 'r' }], total: 1 }
    : { items: [
      { station_id: 'a', station_name: '甲基地', province: '广东省', station_type: 'CROP', latitude: 22.1, longitude: 113.2 },
      { station_id: 'unexpected', station_name: '目录外基地', province: '广东省', latitude: 23, longitude: 114 },
    ], total: 1, station_count: 1, test_station_count: 0, field_station_count: 0,
      unknown_station_count: 1, gateway_count: 1, sensor_count: 2 }))
  render(<ScreenWorkspace user={{ displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] }} onLogout={vi.fn()} />)
  expect(await screen.findByRole('heading', { name: '全国基地网络' })).toBeInTheDocument()
  expect(screen.getByLabelText('当前页平台基地统计')).toHaveTextContent('已发布大屏1')
  expect(screen.getByRole('navigation', { name: '已发布基地大屏快捷入口' }).querySelector('a')).toHaveAttribute('href', '/screens/base/a')
  await waitFor(() => expect(document.querySelectorAll('.screen-map-marker')).toHaveLength(1))
  expect(screen.queryByText('目录外基地')).not.toBeInTheDocument()
  expect(api.read).toHaveBeenCalledWith('/screens?limit=100&offset=0')
  expect(api.read).toHaveBeenCalledWith('/screen-overview?limit=100&offset=0')
})

it('does not fetch a platform wallboard for a viewer', () => {
  render(<ScreenWorkspace user={{ displayName: '查看者', roles: ['VIEWER'] }} onLogout={vi.fn()} />)
  expect(screen.getByRole('alert')).toHaveTextContent('无权查看平台总屏')
  expect(api.read).not.toHaveBeenCalled()
})
