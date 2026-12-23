// 地块画面点读数看走势、走势图鼠标移上去在坐标轴上标数值（2026-12-19）
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { beforeEach, expect, it, vi } from 'vitest'
import PlatformTelemetry from './PlatformTelemetry'
import ScreenFieldView, { FieldTrendPanel } from './ScreenFieldView'
import { catalogWith, fieldIds, fieldSnapshotFixture } from './screenField.fixtures'
import { pondCatalog, pondIds, pondSnapshot } from './screenPond.fixtures'
import { parseScreenFieldSnapshot } from './screenFieldData'
const api = vi.hoisted(() => ({ request: vi.fn() }))
vi.mock('./api/http', () => ({ request: api.request }))
vi.mock('./api', () => ({ adminApi: { read: vi.fn() } }))

const pondFrame = pondCatalog(), snapshot = pondSnapshot()
function pondDirectory(path: string) { const q = new URLSearchParams(path.split('?')[1]); return { ...pondFrame, unit_id: pondIds.a, time_from: q.get('time_from'), time_to: q.get('time_to'), retrieved_at: new Date().toISOString(), items: snapshot.channels, complete: true, read_only: true, module_status: 'OK' } }
function pondSeries(path: string) { const q = new URLSearchParams(path.split('?')[1]); const end = Date.parse(q.get('time_to')!); return { ...pondFrame, unit_id: pondIds.a, requested_identity: { point_id: pondIds.point, gateway_id: pondIds.gateway, channel_id: pondIds.channel, metric_code: 41206, output_unit: 'mg/L', unregistered_source: false, physical_asset_id: pondIds.asset, asset_id: pondIds.asset }, items: [{ ...snapshot.observations[0], observed_at: new Date(end - 3600000).toISOString(), value: 7 }, { ...snapshot.observations[0], observed_at: new Date(end).toISOString(), value: 8.25 }], aggregated: false, module_status: 'OK', aggregation_method: 'LAST_OBSERVATION_PER_BUCKET', sampling: 'LAST_OBSERVATION_PER_BUCKET' } }

const fieldFrame = catalogWith(['POND', 'FIELD'])
function weatherSeries(path: string) {
  const q = new URLSearchParams(path.split('?')[1]); const end = Date.parse(q.get('time_to')!)
  return { ...fieldFrame, unit_id: fieldIds.a, item: q.get('item'), unit: '℃', aggregated: false, sampling: 'LAST_OBSERVATION_PER_BUCKET', module_status: 'OK', read_only: true,
    items: [{ observed_at: new Date(end - 7200000).toISOString(), value: '21.5', quality: 'GOOD', source_type: 'DEVICE' }, { observed_at: new Date(end - 60000).toISOString(), value: '24.4', quality: 'GOOD', source_type: 'DEVICE' }] }
}
function emptyDirectory(path: string) { const q = new URLSearchParams(path.split('?')[1]); return { ...fieldFrame, unit_id: fieldIds.a, time_from: q.get('time_from'), time_to: q.get('time_to'), retrieved_at: new Date().toISOString(), items: [], complete: true, read_only: true, module_status: 'NO_DATA' } }

beforeEach(() => { api.request.mockReset() })

it('鼠标移到点上：纵坐标标出这一点的数值，横坐标标出时间', async () => {
  api.request.mockImplementation(path => Promise.resolve(String(path).includes('/history-channels?') ? pondDirectory(String(path)) : pondSeries(String(path))))
  render(<PlatformTelemetry slug={pondIds.base} revision={pondIds.revision} screenPond={{ frame: pondFrame, unit_id: pondIds.a }} observations={snapshot.observations} channels={snapshot.channels} metrics={snapshot.metrics} trendEnabled />)
  await screen.findByRole('img', { name: '所选物理通道历史趋势' })
  expect(document.querySelector('.trend-axis-marks')).toBeNull()
  const points = document.querySelectorAll('.trend-point')
  fireEvent.mouseEnter(points[points.length - 1])
  const marks = document.querySelector('.trend-axis-marks')!
  expect(marks).not.toBeNull()
  const [value, time] = [...marks.querySelectorAll('text')].map(node => node.textContent)
  expect(value).toBe('8.25')
  expect(time).toMatch(/^\d{2}\/\d{2} \d{2}:\d{2}$/)
  fireEvent.mouseLeave(document.querySelector('.trend-chart-wrap')!)
  expect(document.querySelector('.trend-axis-marks')).toBeNull()
})

it('地块：探头、气象站和氮磷钾各格都能点', () => {
  const field = parseScreenFieldSnapshot(fieldSnapshotFixture(), fieldFrame, fieldIds.a)
  const open = vi.fn()
  render(<ScreenFieldView field={field} unitName="" stationName="" testOnly={false} message="" map={null} alerts={null} onOpenReport={vi.fn()} onOpenTrend={open} />)
  fireEvent.click(screen.getByRole('button', { name: '查看土壤温度走势' }))
  expect(open).toHaveBeenLastCalledWith('metric:41301')
  fireEvent.click(screen.getByRole('button', { name: '查看空气温度走势' }))
  expect(open).toHaveBeenLastCalledWith('weather:air_temp')
  fireEvent.click(screen.getByRole('button', { name: '查看有效磷走势' }))
  expect(open).toHaveBeenLastCalledWith('nutrient:P')
})

it('没开趋势栏目时格子不是按钮', () => {
  const field = parseScreenFieldSnapshot(fieldSnapshotFixture(), fieldFrame, fieldIds.a)
  render(<ScreenFieldView field={field} unitName="" stationName="" testOnly={false} message="" map={null} alerts={null} onOpenReport={vi.fn()} />)
  expect(screen.queryByRole('button', { name: /走势/ })).toBeNull()
})

const soil = { ...(pondSnapshot().channels[0] as Record<string, unknown>), organization_id: fieldFrame.organization_id, station_id: fieldFrame.station_id, test_only: fieldFrame.test_only, control_eligible: false, unit_id: fieldIds.a, channel_id: 'soil-t', metric_code: 41301, unit: '℃', name: '土壤温度', last_observed_at: new Date().toISOString() }
function fieldDirectory(path: string, items: unknown[] = [soil]) { return { ...emptyDirectory(path), items, module_status: items.length ? 'OK' : 'NO_DATA' } }
function soilSeries(path: string) {
  const q = new URLSearchParams(path.split('?')[1]); const end = Date.parse(q.get('time_to')!)
  return { ...fieldFrame, unit_id: fieldIds.a, requested_identity: { point_id: q.get('point_id'), gateway_id: q.get('gateway_id'), channel_id: q.get('channel_id'), metric_code: Number(q.get('metric_code')), output_unit: q.get('output_unit'), unregistered_source: q.get('unregistered_source') === 'true', physical_asset_id: q.get('physical_asset_id'), asset_id: q.get('asset_id') },
    items: [{ ...soil, observed_at: new Date(end - 60000).toISOString(), value: 21.9, value_text: '21.9', quality: 'GOOD', source_type: 'DEVICE' }], aggregated: false, module_status: 'OK', aggregation_method: 'LAST_OBSERVATION_PER_BUCKET', sampling: 'LAST_OBSERVATION_PER_BUCKET' }
}
function Panel({ start }: { start: string }) {
  const [focus, setFocus] = useState(start)
  const field = parseScreenFieldSnapshot(fieldSnapshotFixture(), fieldFrame, fieldIds.a)
  return <FieldTrendPanel field={field} focus={focus} onFocus={setFocus} frame={fieldFrame} unitId={fieldIds.a} slug={pondIds.base} hours={6} metrics={[]} />
}
const calls = (part: string) => api.request.mock.calls.map(([path]) => String(path)).filter(path => path.includes(part))

it('地块走势窗口：气象格子查本基地气象站，探头格子查这个探头的历史', async () => {
  api.request.mockImplementation(path => Promise.resolve(String(path).includes('/weather-series?') ? weatherSeries(String(path)) : String(path).includes('/series?') ? soilSeries(String(path)) : fieldDirectory(String(path))))
  render(<Panel start="weather:air_temp" />)
  await screen.findByRole('img', { name: '所选物理通道历史趋势' })
  expect(calls('/weather-series?')[0]).toContain(`/screens/${encodeURIComponent(fieldFrame.station_id)}/ponds/${fieldIds.a}/weather-series?`)
  expect(new URLSearchParams(calls('/weather-series?')[0].split('?')[1]).get('item')).toBe('air_temp')
  expect(screen.getByLabelText('所选通道趋势统计')).toHaveTextContent('最新瞬时值 24.40 ℃')
  expect(screen.getByRole('button', { name: /空气温度/ })).toHaveAttribute('aria-pressed', 'true')
  fireEvent.click(screen.getByRole('button', { name: /土壤温度/ }))
  await waitFor(() => expect(screen.getByLabelText('所选通道趋势统计')).toHaveTextContent('最新瞬时值 21.90 ℃'))
  expect(new URLSearchParams(calls('/series?').filter(path => !path.includes('weather-series')).at(-1)!.split('?')[1]).get('metric_code')).toBe('41301')
  expect(screen.getByRole('button', { name: /土壤温度/ })).toHaveAttribute('aria-pressed', 'true')
})

it('手动换了通道后格子跟着亮；再点原来那格能选回来', async () => {
  api.request.mockImplementation(path => Promise.resolve(String(path).includes('/weather-series?') ? weatherSeries(String(path)) : fieldDirectory(String(path), [])))
  render(<Panel start="weather:air_temp" />)
  await screen.findByRole('img', { name: '所选物理通道历史趋势' })
  fireEvent.change(screen.getByLabelText('本站通道'), { target: { value: 'weather:humidity' } })
  expect(screen.getByRole('button', { name: /相对湿度/ })).toHaveAttribute('aria-pressed', 'true')
  expect(screen.getByRole('button', { name: /空气温度/ })).toHaveAttribute('aria-pressed', 'false')
  fireEvent.click(screen.getByRole('button', { name: /空气温度/ }))
  await waitFor(() => expect(screen.getByLabelText('本站通道')).toHaveValue('weather:air_temp'))
})

it('所选时段没有这项探头读数时说清楚，不只写“选择通道”', async () => {
  api.request.mockImplementation(path => Promise.resolve(fieldDirectory(String(path), [])))
  render(<Panel start="metric:41301" />)
  expect(await screen.findByText('所选时段没有这项读数')).toBeInTheDocument()
})

it('雨量走势叫分段雨量，统计不写瞬时值', async () => {
  api.request.mockImplementation(path => Promise.resolve(String(path).includes('/weather-series?') ? { ...weatherSeries(String(path)), unit: 'mm', sampling: 'RAIN_PER_BUCKET' } : fieldDirectory(String(path), [])))
  render(<Panel start="weather:rain_24h" />)
  await screen.findByRole('img', { name: '所选物理通道历史趋势' })
  expect(screen.getByLabelText('所选通道趋势统计')).toHaveTextContent('最近一段雨量')
  expect(screen.getByLabelText('所选通道趋势统计')).not.toHaveTextContent('瞬时值')
  expect(screen.getByRole('option', { name: /分段雨量/ })).toBeInTheDocument()
})
