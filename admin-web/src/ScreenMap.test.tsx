import { render, screen, waitFor } from '@testing-library/react'
import { afterEach, it, expect, vi } from 'vitest'
import ScreenMap from './ScreenMap'

afterEach(() => vi.unstubAllGlobals())

it('highlights a known region without inventing a base coordinate', async () => {
  const features = Array.from({ length: 34 }, (_, index) => ({ properties: { name: index ? `地区-${index}` : '广东省' }, geometry: { type: 'Polygon', coordinates: [[[110, 20], [116, 20], [116, 25], [110, 25], [110, 20]]] } }))
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({ features }) }))
  const { container } = render(<ScreenMap scope="base" stations={[{ station_id: 'yangjiang', station_name: '阳江设备联调点', province: '广东省', city: '阳江', latitude: null, longitude: null }]} />)
  await waitFor(() => expect(container.querySelectorAll('.screen-map-region.is-authorized')).toHaveLength(1))
  expect(container.querySelectorAll('.screen-map-marker')).toHaveLength(0)
  expect(screen.getByText('仅显示行政区域，基地坐标未登记')).toBeInTheDocument()
})

it('marks only authorized stations with recorded coordinates', async () => {
  const features = Array.from({ length: 34 }, (_, index) => ({ properties: { name: index ? `地区-${index}` : '广东省' }, geometry: { type: 'Polygon', coordinates: [[[110, 20], [116, 20], [116, 25], [110, 25], [110, 20]]] } }))
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({ features }) }))
  const { container } = render(<ScreenMap scope="company" stations={[{ station_id: 'a', station_name: '甲基地', province: '广东省', latitude: 22.1, longitude: 113.2 }, { station_id: 'b', station_name: '乙基地', province: '广东省', latitude: null, longitude: null }]} />)
  await waitFor(() => expect(container.querySelectorAll('.screen-map-marker')).toHaveLength(1))
  expect(container.querySelector('.screen-map-marker')?.getAttribute('aria-label')).toContain('甲基地')
  expect(screen.getByText('1 个基地未登记坐标，未在地图上放置点位。')).toBeInTheDocument()
})
