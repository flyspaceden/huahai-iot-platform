import { act, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import CommandScreen from './CommandScreen'
import fixtures from './test/aeration-fixtures.json'

vi.mock('./api/http', () => ({ request: vi.fn().mockResolvedValue({}) }))
vi.mock('./WaterMonitor', () => ({ useWaterMonitor: () => ({ snapshot: { station_id: fixtures.high.station_id, aeration_advice: fixtures.high }, error: '', refresh: vi.fn() }) }))
vi.mock('./PondAlertCenter', () => ({ default: () => null }))
vi.mock('./CommandDiseasePreview', () => ({ default: () => null }))
vi.mock('./RemoteSensing', () => ({ default: () => null, useRemoteCatalog: () => ({ items: [], jobs: [], status: 'ready' }) }))
vi.mock('./ScreenMap', () => ({ default: () => null }))
vi.mock('./ScreenCapabilities', () => ({ default: () => null }))
vi.mock('./PlatformTelemetry', () => ({ default: () => null }))
vi.mock('./PathogenKnowledge', () => ({ default: () => null }))
vi.mock('./AquaticFeedKnowledge', () => ({ default: () => null }))
vi.mock('./ScreenLunarCalendar', () => ({ default: () => null }))

const id = fixtures.high.station_id
const stations = [{ station_id: id, station_name: '阳江永兴水产', source_type: 'DEVICE' },
  { station_id: 'another-base', station_name: '其他基地', source_type: 'DEVICE' }]
afterEach(() => { vi.useRealTimers() })

it('mounts the one-line card only for the selected Yongxing base and clears it on navigation', async () => {
  vi.useFakeTimers(); vi.setSystemTime(new Date(fixtures.high.generated_at))
  const view = render(<CommandScreen scope="base" title="阳江永兴" stations={stations} selectedId={id} data={null} />)
  await act(async () => {})
  expect(screen.getByRole('heading', { name: '现在建议开5台' })).toBeVisible()
  view.rerender(<CommandScreen scope="company" title="公司" stations={stations} selectedId="another-base" data={null} />)
  expect(screen.queryByRole('region', { name: '增氧建议' })).not.toBeInTheDocument()
})

it('does not inject field predictions into a configuration preview', () => {
  render(<CommandScreen scope="base" title="预览" stations={stations} selectedId={id} data={null} preview />)
  expect(screen.queryByRole('region', { name: '增氧建议' })).not.toBeInTheDocument()
})
