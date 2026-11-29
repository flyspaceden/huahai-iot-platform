import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import CommandScreen from './CommandScreen'
import fixtures from './test/aeration-fixtures.json'

vi.mock('./WaterMonitor', () => ({ default: () => null, useWaterMonitor: () => ({ snapshot: { station_id: fixtures.high.station_id, aeration_advice: fixtures.high, metrics: [], events: [] }, error: '', refresh: vi.fn() }) }))
vi.mock('./CommandDiseasePreview', () => ({ default: () => null }))
vi.mock('./RemoteSensing', () => ({ default: () => null, useRemoteCatalog: () => ({ items: [], jobs: [], status: 'ready' }) }))
vi.mock('./ScreenMap', () => ({ default: () => null }))
vi.mock('./ScreenCapabilities', () => ({ default: () => null }))
vi.mock('./PlatformTelemetry', () => ({ default: () => null, buildReadings: () => [] }))
vi.mock('./PathogenKnowledge', () => ({ KnowledgeWorkspace: () => <p>病原详情</p> }))
vi.mock('./AquaticFeedKnowledge', () => ({ FeedKnowledgeWorkspace: () => <p>营养详情</p> }))
vi.mock('./ScreenLunarCalendar', () => ({ default: () => null }))

const id = fixtures.high.station_id
const stations = [{ station_id: id, station_name: '阳江永兴水产', source_type: 'DEVICE' },
  { station_id: 'another-base', station_name: '其他基地', source_type: 'DEVICE' }]
afterEach(() => { vi.useRealTimers() })

it('opens aeration advice on demand and clears it immediately on base navigation', async () => {
  vi.useFakeTimers(); vi.setSystemTime(new Date(fixtures.high.generated_at))
  const view = render(<CommandScreen scope="base" title="阳江永兴" stations={stations} selectedId={id} data={null} />)
  await act(async () => {})
  expect(screen.queryByRole('heading', { name: '现在建议开5台' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '增氧／投喂建议' }))
  expect(screen.getByRole('heading', { name: '现在建议开5台' })).toBeVisible()
  view.rerender(<CommandScreen scope="company" title="公司" stations={stations} selectedId="another-base" data={null} />)
  expect(screen.queryByRole('region', { name: '增氧建议' })).not.toBeInTheDocument()
})

it('does not inject field predictions into a configuration preview', () => {
  render(<CommandScreen scope="base" title="预览" stations={stations} selectedId={id} data={null} preview />)
  fireEvent.click(screen.getByRole('button', { name: '增氧／投喂建议' }))
  expect(screen.queryByRole('region', { name: '增氧建议' })).not.toBeInTheDocument()
})

it('combines alerts into one visible overview, removes the decisions panel and switches knowledge details', () => {
  render(<CommandScreen scope="base" title="预览" stations={stations} selectedId={id} data={null} />)
  expect(screen.getByRole('region', { name: 'AI预警与处置' })).toBeVisible()
  expect(screen.queryByText('决策与处置')).not.toBeInTheDocument()
  expect(screen.queryByText('当班工作')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '农事知识库' }))
  expect(screen.getByText('病原详情')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '水产饲料营养' }))
  expect(screen.getByText('营养详情')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '关闭详情，返回大屏' }))
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})
