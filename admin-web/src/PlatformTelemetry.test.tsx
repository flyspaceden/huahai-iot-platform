import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import PlatformTelemetry from './PlatformTelemetry'
const read = vi.hoisted(() => vi.fn())
vi.mock('./api', () => ({ adminApi: { read } }))
const rows = [{ gateway_id: 'g', channel_id: 'c', metric_code: 41301, value: 28, observed_at: '2026-09-25T10:00:00Z' }]
const props = { slug: 'a', revision: 'r', observations: rows, metrics: [{ code: 41301, name: '土壤温度', unit: '℃' }], channels: [{ gateway_id: 'g', channel_id: 'c', point_name: '测点甲' }], trendEnabled: true }
beforeEach(() => { read.mockReset() })
it('keeps missing and invalid buckets out of the curve and exposes hover values', async () => {
  const t = Date.now() - 1000000
  read.mockResolvedValue({ revision_id: 'r', items: [
    { time_from_ms: t, time_to_ms: t + 100, value: 28 },
    { time_from_ms: t + 100, time_to_ms: t + 200, value: null },
    { time_from_ms: t + 200, time_to_ms: t + 300, value: 29, quality: 'BAD' },
    { time_from_ms: t + 300, time_to_ms: t + 400, value: 30 },
  ] })
  render(<PlatformTelemetry {...props}/>)
  await screen.findByRole('img', { name: '当前基地六小时物理通道趋势' })
  expect(document.querySelectorAll('.command-series circle')).toHaveLength(2)
  expect(document.querySelectorAll('.command-series polyline')).toHaveLength(0)
  fireEvent.mouseEnter(document.querySelector('.command-series circle')!)
  expect(document.querySelector('.command-chart-tooltip')).toHaveTextContent('28.00 ℃')
  expect(document.querySelectorAll('.command-crosshair line')).toHaveLength(2)
})
it('never fetches history when the published configuration has trends disabled', () => {
  render(<PlatformTelemetry {...props} trendEnabled={false}/>)
  expect(read).not.toHaveBeenCalled()
  expect(screen.getByText('当前基地未启用历史趋势')).toBeInTheDocument()
})
it('rejects history from a different published revision', async () => {
  read.mockResolvedValue({ revision_id: 'wrong', items: [{ time_from_ms: 0, time_to_ms: 1, value: 999 }] })
  render(<PlatformTelemetry {...props}/>)
  await waitFor(() => expect(screen.getByText('历史暂不可用，请重试')).toBeInTheDocument())
  expect(document.querySelector('.command-series')).toBeNull()
})
it('serializes multiple physical channels to leave a slot for snapshot polling', async () => {
  const releases: Array<() => void> = []
  read.mockImplementation(() => new Promise(resolve => releases.push(() => resolve({ revision_id: 'r', items: [] }))))
  render(<PlatformTelemetry {...props} observations={[rows[0], { ...rows[0], channel_id: 'second' }, { ...rows[0], channel_id: 'third' }]}/>)
  await waitFor(() => expect(read).toHaveBeenCalledTimes(1))
  releases[0]()
  await waitFor(() => expect(read).toHaveBeenCalledTimes(2))
  releases[1]()
  await waitFor(() => expect(read).toHaveBeenCalledTimes(3))
  releases[2]()
  await screen.findByText('时间窗内暂无可绘制观测')
})
