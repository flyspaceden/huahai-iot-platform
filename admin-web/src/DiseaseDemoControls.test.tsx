import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import DiseaseDemoControls from './DiseaseDemoControls'

const scenarios = [
  { id: 'water_baseline', sector: 'aquaculture', label: '池塘日常变化', summary: '水产' },
  { id: 'plant_irrigation', sector: 'plant', label: '灌溉水参数越界', summary: '种植' },
]
const snapshot = (scenario = scenarios[0], step = 0) => ({
  scenario, sector: scenario.sector, step, max_step: 36, seed: 42, source_type: 'TEST_GENERATOR', data_truth: 'TEST_ONLY',
  events: step ? [{ status: 'OPEN' }] : [],
  rules: [{ id:'irrigation-ph', label: '灌溉用水pH', status: step ? 'breach' : 'pass', detail: '表1项目1' }],
  signals: [{ id:'virus-watch', title: '环境线索', level: 'watch', reason: '仅演示' }],
})

it('controls the same local replay using a guarded source contract', async () => {
  const fetcher = vi.fn((url: string, _options?: { body?: string }) => Promise.resolve({
    ok: true,
    json: async () => url.endsWith('/scenarios') ? { scenarios } : url.endsWith('/reset') ? snapshot(scenarios[1]) : url.endsWith('/advance') ? snapshot(scenarios[1], 2) : snapshot(),
  }))
  vi.stubGlobal('fetch', fetcher)
  render(<DiseaseDemoControls />)
  await screen.findByText(/池塘日常变化 · 水产第0小时/)
  fireEvent.change(screen.getByLabelText('演示场景'), { target: { value: 'plant_irrigation' } })
  fireEvent.click(screen.getByText('载入场景'))
  await screen.findByText(/灌溉水参数越界 · 种植第0小时/)
  const reset = fetcher.mock.calls.find(([url]) => url.endsWith('/reset'))
  expect(JSON.parse(reset![1]!.body!)).toEqual({ scenario_id: 'plant_irrigation', seed: 42 })
  fireEvent.click(screen.getByText('前进1小时'))
  await waitFor(() => expect(screen.getByText(/灌溉水参数越界 · 种植第2小时/)).toBeInTheDocument())
  expect(screen.getByText(/灌溉用水pH：越界/)).toBeInTheDocument()
  expect(screen.getByRole('link', { name: '查看新版大屏' })).toHaveAttribute('href', 'http://127.0.0.1:4174/command-preview.html?scope=base')
})

it('rejects a non-test response before presenting it as the demo', async () => {
  vi.stubGlobal('fetch', vi.fn((url: string) => Promise.resolve({ ok: true, json: async () => url.endsWith('/scenarios') ? { scenarios } : { ...snapshot(), source_type: 'DEVICE' } })))
  render(<DiseaseDemoControls />)
  expect(await screen.findByRole('alert')).toHaveTextContent('演示数据来源或格式无效')
})
