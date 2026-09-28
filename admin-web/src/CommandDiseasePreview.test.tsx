import { fireEvent, render, screen } from '@testing-library/react'
import { adminApi } from './api'
import CommandDiseasePreview from './CommandDiseasePreview'

vi.mock('./api', () => ({ adminApi: { mode: 'api', read: vi.fn() } }))

const fixture = () => ({ source_type: 'TEST_GENERATOR', data_truth: 'TEST_ONLY', sector: 'plant', step: 2, scenario: { id:'plant_irrigation', label: '灌溉水参数越界' }, host:'番茄', metrics:[{key:'irrigation_ph',label:'灌溉用水pH',unit:'',value:9.07,quality:'GOOD'}], signals:[{id:'tylcv',title:'番茄黄化曲叶病毒环境线索',level:'watch',reason:'粉虱数量上升；没有植株检测结果。',probability:null}], rules: [{ id: 'ph', label:'灌溉水pH', status: 'breach', detail: 'pH 9.07；允许5.5–8.5' }], events: [{ id: 'event-1', status: 'OPEN' }] })

it('shows a separate model preview inside the new screen without merging base alerts', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => fixture() }))
  const showModal = vi.fn(function (this: HTMLDialogElement) { this.open = true }), close = vi.fn(function (this: HTMLDialogElement) { this.open = false })
  HTMLDialogElement.prototype.showModal = showModal
  HTMLDialogElement.prototype.close = close
  render(<CommandDiseasePreview previewEnabled />)
  expect((await screen.findAllByText(/灌溉水参数越界/)).length).toBeGreaterThan(0)
  expect(screen.getAllByText(/pH 9.07；允许5.5–8.5/).length).toBeGreaterThan(0)
  expect(screen.getByText(/TEST_ONLY 模拟数据，不代表当前基地现场；不计入本站待处置数/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '查看预警详情' }))
  expect(showModal).toHaveBeenCalledTimes(1)
  expect(screen.getByText(/概率：未校准/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '返回大屏' }))
  expect(close).toHaveBeenCalledTimes(1)
})

it('refuses a production-source payload in the isolated preview', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({ ...fixture(), source_type: 'DEVICE' }) }))
  render(<CommandDiseasePreview previewEnabled />)
  expect(await screen.findByText('演示数据来源或格式无效')).toBeInTheDocument()
  expect(screen.queryByText(/pH 9.07/)).not.toBeInTheDocument()
})

it('reads production demos through the authenticated same-origin API with the selected station scope', async () => {
  const remote = {
    station_id: '00000000-0000-4000-8000-000000000001',
    source_type: 'TEST_GENERATOR', data_truth: 'TEST_ONLY', scenarios: [],
    states: { plant: { version: 1, snapshot: fixture() } },
  }
  vi.mocked(adminApi.read).mockResolvedValue(remote)
  vi.stubGlobal('location', { hostname: 'iot-admin.huahainongke.com' })
  const fetcher = vi.fn()
  vi.stubGlobal('fetch', fetcher)
  render(<CommandDiseasePreview stationId={remote.station_id} remoteEnabled />)
  expect((await screen.findAllByText(/灌溉水参数越界/)).length).toBeGreaterThan(0)
  expect(adminApi.read).toHaveBeenCalledWith(`/disease-demo?station_id=${remote.station_id}`)
  expect(fetcher).not.toHaveBeenCalled()
  expect(document.querySelector('iframe')).toBeNull()
  vi.unstubAllGlobals()
})

it('marks an unacknowledged severe event for a brief visual pulse', async () => {
  const severe = { ...fixture(), events: [{ id: 'event-1', status: 'OPEN', severity: '严重预警', ack: null }] }
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => severe }))
  render(<CommandDiseasePreview previewEnabled />)
  const heading = await screen.findByText('水产与种植病害预警')
  expect(heading.closest('section')).toHaveAttribute('data-risk', 'critical')
})

it('omits the local preview when the development flag is absent', () => {
  const fetcher = vi.fn()
  vi.stubGlobal('fetch', fetcher)
  render(<CommandDiseasePreview />)
  expect(screen.queryByText('水产与种植病害预警')).not.toBeInTheDocument()
  expect(fetcher).not.toHaveBeenCalled()
})
