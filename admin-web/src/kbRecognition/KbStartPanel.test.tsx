import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { vi } from 'vitest'
import { FarmRequestError, type FarmClient } from '../api/farm'
import { KbStartPanel } from './KbStartPanel'
import type { KbApi } from './kbRecognition.api'
import { kbConfig, kbJob } from './testFixtures'

vi.mock('../FarmFiles', () => ({ default: ({ onUploaded, onBusyChange }: { onUploaded: (file: unknown) => void; onBusyChange?: (busy: boolean) => void }) => <>
  <button type="button" onClick={() => onUploaded({ asset_id: 'a1', name: '1.jpg', content_type: 'image/jpeg' })}>测试照片1已校验</button>
  <button type="button" onClick={() => onUploaded({ asset_id: 'a2', name: '2.jpg', content_type: 'image/jpeg' })}>测试照片2已校验</button>
  <button type="button" onClick={() => onBusyChange?.(true)}>测试上传开始</button>
</> }))

const client = {} as FarmClient
const units = [{ unit_id: 'u1', name: '1 号塘' }]
afterEach(() => cleanup())
function setup(createJob: ReturnType<typeof vi.fn>, extra: { units?: typeof units } = {}) {
  const onCreated = vi.fn(), onPendingChange = vi.fn()
  const api = { createJob } as unknown as KbApi
  render(<KbStartPanel api={api} client={client} company="A" userId="u" config={kbConfig()} units={extra.units ?? []} onCreated={onCreated} onPendingChange={onPendingChange} />)
  return { onCreated, onPendingChange }
}
function uploadTwo() { fireEvent.click(screen.getByText('测试照片1已校验')); fireEvent.click(screen.getByText('测试照片2已校验')) }
const start = () => fireEvent.click(screen.getByRole('button', { name: '开始识别' }))

it('网络失败后重试沿用同一 client_job_id', async () => {
  const createJob = vi.fn().mockRejectedValueOnce(new FarmRequestError('NETWORK_UNAVAILABLE', '网络', 0)).mockResolvedValue(kbJob({ state: 'QUEUED', result: null }))
  const { onCreated } = setup(createJob)
  uploadTwo(); start()
  expect(await screen.findByRole('alert')).toBeVisible()
  start()
  await waitFor(() => expect(onCreated).toHaveBeenCalledOnce())
  expect(createJob.mock.calls[0][0].client_job_id).toBe(createJob.mock.calls[1][0].client_job_id)
  expect(createJob.mock.calls[1][0]).toEqual({ client_job_id: expect.any(String), species_key: 'fish', asset_ids: ['a1', 'a2'] })
  // 成功后清照片，回到“请上传”
  expect(screen.getByText('请上传 1～3 张照片并完成校验。')).toBeVisible()
})

it('改了品种后视为新请求，换新编号', async () => {
  const createJob = vi.fn().mockRejectedValueOnce(new FarmRequestError('NETWORK_UNAVAILABLE', '网络', 0)).mockResolvedValue(kbJob({ state: 'QUEUED', result: null }))
  const { onCreated } = setup(createJob)
  uploadTwo(); start()
  await screen.findByRole('alert')
  fireEvent.change(screen.getByLabelText('品种'), { target: { value: 'tilapia' } })
  start()
  await waitFor(() => expect(onCreated).toHaveBeenCalledOnce())
  expect(createJob.mock.calls[1][0].species_key).toBe('tilapia')
  expect(createJob.mock.calls[0][0].client_job_id).not.toBe(createJob.mock.calls[1][0].client_job_id)
})

it('没有照片时禁用并说明原因；上传中另有说明并上报占用', () => {
  const { onPendingChange } = setup(vi.fn())
  expect(screen.getByRole('button', { name: '开始识别' })).toBeDisabled()
  expect(screen.getByText('请上传 1～3 张照片并完成校验。')).toBeVisible()
  fireEvent.click(screen.getByText('测试照片1已校验')); fireEvent.click(screen.getByText('测试上传开始'))
  expect(screen.getByRole('note')).toHaveTextContent('照片还在上传，请稍候。')
  expect(onPendingChange).toHaveBeenLastCalledWith(true)
})

it('备注 201 个字禁用，200 个字可发且原样带上', async () => {
  const createJob = vi.fn().mockResolvedValue(kbJob({ state: 'QUEUED', result: null }))
  setup(createJob)
  uploadTwo()
  fireEvent.change(screen.getByLabelText('备注（选填）'), { target: { value: '虫'.repeat(201) } })
  expect(screen.getByText('备注最多 200 字。')).toBeVisible()
  expect(screen.getByRole('button', { name: '开始识别' })).toBeDisabled()
  fireEvent.change(screen.getByLabelText('备注（选填）'), { target: { value: '🐟'.repeat(200) } })
  start()
  await waitFor(() => expect(createJob).toHaveBeenCalledOnce())
  expect(createJob.mock.calls[0][0].note).toBe('🐟'.repeat(200))
})

it('选了塘才带 unit_id', async () => {
  const createJob = vi.fn().mockResolvedValue(kbJob({ state: 'QUEUED', result: null }))
  const { onCreated } = setup(createJob, { units })
  uploadTwo(); start()
  await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1))
  expect(createJob.mock.calls[0][0]).not.toHaveProperty('unit_id')
  uploadTwo()
  fireEvent.change(screen.getByLabelText('关联塘或地块（选填）'), { target: { value: 'u1' } })
  start()
  await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(2))
  expect(createJob.mock.calls[1][0].unit_id).toBe('u1')
})

it('双击只发一次', () => {
  const createJob = vi.fn(() => new Promise(() => {}))
  setup(createJob)
  uploadTwo()
  const button = screen.getByRole('button', { name: '开始识别' })
  fireEvent.click(button); fireEvent.click(button)
  expect(createJob).toHaveBeenCalledTimes(1)
})

it('品种清单只有锦鲤一项时不显示品种下拉，直接提交 species_key=koi', async () => {
  const createJob = vi.fn().mockResolvedValue(kbJob({ state: 'QUEUED', result: null }))
  const onCreated = vi.fn()
  const config = kbConfig({ species: [{ key: 'koi', name: '锦鲤' }] })
  render(<KbStartPanel api={{ createJob } as unknown as KbApi} client={client} company="A" userId="u" config={config} units={[]} onCreated={onCreated} onPendingChange={vi.fn()} />)
  expect(screen.queryByLabelText('品种')).toBeNull()
  uploadTwo(); start()
  await waitFor(() => expect(onCreated).toHaveBeenCalledOnce())
  expect(createJob.mock.calls[0][0].species_key).toBe('koi')
})
