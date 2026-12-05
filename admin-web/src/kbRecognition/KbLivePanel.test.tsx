import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { vi } from 'vitest'
import { FarmRequestError, type FarmClient } from '../api/farm'
import { KbLivePanel } from './KbLivePanel'
import type { KbApi, KbJob } from './kbRecognition.api'
import { kbJob } from './testFixtures'

const disclaimer = 'AI 识别结果仅供参考，请结合现场检查确认'
// 照片地址一直不回，避免照片请求干扰轮询计数
const client = { mediaUrl: vi.fn(() => new Promise(() => {})) } as unknown as FarmClient
function apiWith(patch: Partial<Record<keyof KbApi, unknown>>): KbApi {
  return { config: vi.fn(), listJobs: vi.fn(), getJob: vi.fn(), createJob: vi.fn(), retryJob: vi.fn(), reviewJob: vi.fn(), ...patch } as unknown as KbApi
}
function panel(api: KbApi, job: KbJob | null, extra: { retryAllowed?: boolean; onJobChanged?: (job: KbJob) => void } = {}) {
  return <KbLivePanel api={api} client={client} company="A" job={job} disclaimer={disclaimer} retryAllowed={extra.retryAllowed ?? true} onJobChanged={extra.onJobChanged ?? vi.fn()} onOpenEntry={vi.fn()} />
}
const waiting = () => kbJob({ state: 'QUEUED', state_label: '排队中', result: null, review: null })

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { cleanup(); vi.useRealTimers() })

it('没有任务时显示提示', () => {
  render(panel(apiWith({}), null))
  expect(screen.getByText('上传照片并点“开始识别”后，结果会显示在这里。')).toBeVisible()
})

it('前 60 秒每秒、之后每 3 秒，满 180 秒停止并提示', async () => {
  const getJob = vi.fn().mockResolvedValue(kbJob({ state: 'RUNNING', state_label: '识别中', result: null }))
  render(panel(apiWith({ getJob }), waiting()))
  await act(() => vi.advanceTimersByTimeAsync(60_000)); expect(getJob).toHaveBeenCalledTimes(60)
  await act(() => vi.advanceTimersByTimeAsync(120_000)); expect(getJob).toHaveBeenCalledTimes(100)
  await act(() => vi.advanceTimersByTimeAsync(30_000)); expect(getJob).toHaveBeenCalledTimes(100)
  expect(screen.getByText('仍在识别，可稍后在识别记录里查看')).toBeVisible()
  // 「刷新结果」只发一次，不重启自动轮询
  fireEvent.click(screen.getByRole('button', { name: '刷新结果' }))
  await act(() => vi.advanceTimersByTimeAsync(10_000)); expect(getJob).toHaveBeenCalledTimes(101)
})

it('RUNNING 回到 QUEUED 并带 message 属正常，继续轮询并显示这句话', async () => {
  const getJob = vi.fn()
    .mockResolvedValueOnce(kbJob({ state: 'RUNNING', state_label: '识别中', result: null }))
    .mockResolvedValue(kbJob({ state: 'QUEUED', state_label: '排队中', message: '主模型没成功，正在换后备模型', result: null }))
  render(panel(apiWith({ getJob }), waiting()))
  await act(() => vi.advanceTimersByTimeAsync(3_000))
  expect(getJob).toHaveBeenCalledTimes(3)
  expect(screen.getByText('主模型没成功，正在换后备模型')).toBeVisible()
})

it('终态即停', async () => {
  const onJobChanged = vi.fn()
  const getJob = vi.fn()
    .mockResolvedValueOnce(kbJob({ state: 'RUNNING', state_label: '识别中', result: null }))
    .mockResolvedValueOnce(kbJob({ state: 'RUNNING', state_label: '识别中', result: null }))
    .mockResolvedValue(kbJob({ review: null }))
  render(panel(apiWith({ getJob }), waiting(), { onJobChanged }))
  await act(() => vi.advanceTimersByTimeAsync(3_000))
  await act(() => vi.advanceTimersByTimeAsync(10_000))
  expect(getJob).toHaveBeenCalledTimes(3)
  expect(screen.getByText('可能性较高')).toBeVisible()
  expect(onJobChanged).toHaveBeenCalledTimes(3)
})

it('上一次未返回不发下一次', async () => {
  const getJob = vi.fn(() => new Promise(() => {}))
  render(panel(apiWith({ getJob }), waiting()))
  await act(() => vi.advanceTimersByTimeAsync(10_000))
  expect(getJob).toHaveBeenCalledTimes(1)
})

it('卸载后不再轮询', async () => {
  const errors = vi.spyOn(console, 'error')
  const getJob = vi.fn().mockResolvedValue(kbJob({ state: 'RUNNING', state_label: '识别中', result: null }))
  const view = render(panel(apiWith({ getJob }), waiting()))
  await act(() => vi.advanceTimersByTimeAsync(2_000))
  const calls = getJob.mock.calls.length
  view.unmount()
  await act(() => vi.advanceTimersByTimeAsync(10_000))
  expect(getJob).toHaveBeenCalledTimes(calls)
  expect(errors).not.toHaveBeenCalled()
  errors.mockRestore()
})

it('重新识别沿用同一 client_job_id 直到成功，新任务接着轮询', async () => {
  const onJobChanged = vi.fn()
  const retryJob = vi.fn()
    .mockRejectedValueOnce(new FarmRequestError('NETWORK_UNAVAILABLE', '网络', 0))
    .mockResolvedValue(kbJob({ job_id: 'j2', state: 'QUEUED', state_label: '排队中', result: null, retry_of: 'j1' }))
  const getJob = vi.fn().mockResolvedValue(kbJob({ job_id: 'j2', state: 'RUNNING', state_label: '识别中', result: null, retry_of: 'j1' }))
  render(panel(apiWith({ retryJob, getJob }), kbJob({ job_id: 'j1', state: 'UNKNOWN', state_label: '结果未知', result: null, review: null, caps: { retry: true, review: false } }), { onJobChanged }))
  fireEvent.click(screen.getByRole('button', { name: '重新识别' }))
  await act(() => vi.advanceTimersByTimeAsync(0))
  expect(screen.getByRole('alert')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '重新识别' }))
  await act(() => vi.advanceTimersByTimeAsync(0))
  expect(retryJob).toHaveBeenCalledTimes(2)
  expect(retryJob.mock.calls[0][0]).toBe('j1')
  expect(retryJob.mock.calls[0][1]).toBe(retryJob.mock.calls[1][1])
  expect(onJobChanged).toHaveBeenLastCalledWith(expect.objectContaining({ job_id: 'j2' }))
  await act(() => vi.advanceTimersByTimeAsync(1_000))
  expect(getJob).toHaveBeenCalledWith('j2', expect.anything())
})

it('retryAllowed=false 或 caps.retry=false 都不显示重新识别', () => {
  const failed = kbJob({ state: 'UNKNOWN', state_label: '结果未知', result: null, caps: { retry: true, review: false } })
  const { rerender } = render(panel(apiWith({}), failed, { retryAllowed: false }))
  expect(screen.queryByRole('button', { name: '重新识别' })).toBeNull()
  rerender(panel(apiWith({}), { ...failed, caps: { retry: false, review: false } }))
  expect(screen.queryByRole('button', { name: '重新识别' })).toBeNull()
})
