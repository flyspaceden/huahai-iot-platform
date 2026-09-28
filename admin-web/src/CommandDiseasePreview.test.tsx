import { fireEvent, render, screen } from '@testing-library/react'
import CommandDiseasePreview from './CommandDiseasePreview'

const fixture = () => ({ source_type: 'TEST_GENERATOR', data_truth: 'TEST_ONLY', sector: 'plant', step: 2, scenario: { label: '灌溉水参数越界' }, rules: [{ id: 'ph', status: 'breach', detail: 'pH 9.07；允许5.5–8.5' }], events: [{ id: 'event-1', status: 'OPEN' }] })

it('shows a separate model preview inside the new screen without merging base alerts', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => fixture() }))
  const showModal = vi.fn(function (this: HTMLDialogElement) { this.open = true }), close = vi.fn(function (this: HTMLDialogElement) { this.open = false })
  HTMLDialogElement.prototype.showModal = showModal
  HTMLDialogElement.prototype.close = close
  render(<CommandDiseasePreview previewEnabled />)
  expect(await screen.findByText(/灌溉水参数越界 · 种植第2小时 · 1项演示待处理/)).toBeInTheDocument()
  expect(screen.getByText(/pH 9.07；允许5.5–8.5/)).toBeInTheDocument()
  expect(screen.getByText(/不属于当前基地；不计入顶部待处置数/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '查看预警详情' }))
  expect(showModal).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByRole('button', { name: '返回大屏' }))
  expect(close).toHaveBeenCalledTimes(1)
})

it('refuses a production-source payload in the isolated preview', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({ ...fixture(), source_type: 'DEVICE' }) }))
  render(<CommandDiseasePreview previewEnabled />)
  expect(await screen.findByText('演示来源或数据格式无效')).toBeInTheDocument()
  expect(screen.queryByText(/pH 9.07/)).not.toBeInTheDocument()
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
