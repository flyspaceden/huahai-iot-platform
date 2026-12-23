import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { vi } from 'vitest'
import { FarmClient } from '../api/farm'
import KbRecognitionPage from './KbRecognitionPage'
import type { KbConfig, KbJob } from './kbRecognition.api'
import { kbConfig, kbJob } from './testFixtures'

vi.mock('../FarmFiles', () => ({ default: ({ onUploaded }: { onUploaded: (file: unknown) => void }) =>
  <button type="button" onClick={() => onUploaded({ asset_id: 'a1', name: '1.jpg', content_type: 'image/jpeg' })}>测试照片已校验</button> }))

// jsdom 没有 revokeObjectURL，抽屉里的照片卸载时会调用
beforeEach(() => { Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, writable: true, value: () => {} }) })
afterEach(() => { cleanup(); vi.useRealTimers() })

/** 按路径回包的假客户端；照片地址一直不回，避免干扰 */
function client(config: KbConfig, routes: { list?: KbJob[]; getJob?: (id: string) => KbJob; createJob?: () => KbJob } = {}) {
  const request = vi.fn(async (path: string, method = 'GET') => {
    if (path.endsWith('/kb-recognition/config')) return config
    if (method === 'POST' && path.endsWith('/kb-recognition-jobs')) return routes.createJob!()
    const one = path.match(/\/kb-recognition-jobs\/([^/?]+)$/)
    if (one) return routes.getJob ? routes.getJob(decodeURIComponent(one[1])) : (routes.list ?? []).find(job => job.job_id === one[1])
    if (path.includes('/kb-recognition-jobs')) return { items: routes.list ?? [], next_cursor: null }
    throw new Error('未预期的请求 ' + path)
  })
  return Object.assign(new FarmClient(), { request, mediaUrl: vi.fn(() => new Promise(() => {})) })
}

it('平台超管按 config.caps 只读+判断：没有开始/重新识别', async () => {
  // 这条记录本身 caps.retry=true，仍不能出现「重新识别」：页面只认 config.caps.create
  const row = kbJob({ review: null, caps: { retry: true, review: true } })
  render(<KbRecognitionPage client={client(kbConfig({ caps: { create: false, review: true } }), { list: [row] })} company="A" userId="p" platformAdmin units={[]} />)
  expect(await screen.findByText('平台账号只能查看和判断识别记录，不能发起或重新识别。')).toBeVisible()
  expect(screen.queryByRole('button', { name: '开始识别' })).toBeNull(); expect(screen.queryByRole('region', { name: '发起识别' })).toBeNull()
  fireEvent.click(await screen.findByText('小瓜虫 · 可能性较高'))
  const drawer = within(await screen.findByRole('dialog', { name: '识别详情' }))
  expect(await drawer.findByRole('button', { name: '说对了' })).toBeVisible()
  expect(screen.queryByRole('button', { name: '重新识别' })).toBeNull()
})

it('enabled=false 显示暂未开放，记录照常', async () => {
  render(<KbRecognitionPage client={client(kbConfig({ enabled: false }), { list: [kbJob()] })} company="A" userId="u" platformAdmin={false} units={[]} />)
  expect(await screen.findByText('AI 识别暂未开放')).toBeVisible()
  expect(screen.getByText('开放后可在这里上传照片识别病虫害；以前的识别记录仍可查看。')).toBeVisible()
  expect(screen.queryByRole('button', { name: '开始识别' })).toBeNull()
  expect(await screen.findByText('小瓜虫 · 可能性较高')).toBeVisible()
})

it('caps.create=false、非平台：显示「当前账号只能查看和判断识别记录。」且有范围选择、默认全公司', async () => {
  const farm = client(kbConfig({ caps: { create: false, review: true } }))
  render(<KbRecognitionPage client={farm} company="A" userId="u" platformAdmin={false} units={[]} />)
  expect(await screen.findByText('当前账号只能查看和判断识别记录。')).toBeVisible()
  expect(screen.queryByRole('region', { name: '发起识别' })).toBeNull()
  expect(within(screen.getByLabelText('范围')).getByRole('option', { name: '全公司' })).toHaveProperty('selected', true)
  expect(await screen.findByText('还没有识别记录')).toBeVisible()
  expect(farm.request.mock.calls.some(([path]) => String(path).includes('/kb-recognition-jobs?') && String(path).includes('scope=all'))).toBe(true)
})

it('caps.create=true 才出现发起区', async () => {
  render(<KbRecognitionPage client={client(kbConfig({ caps: { create: true, review: false } }))} company="A" userId="u" platformAdmin={false} units={[]} />)
  expect(await screen.findByRole('region', { name: '发起识别' })).toBeVisible()
  expect(screen.queryByLabelText('范围')).toBeNull()
})

it('发起成功后右侧开始轮询、记录表出现新行', async () => {
  vi.useFakeTimers()
  const queued = kbJob({ job_id: 'j9', state: 'QUEUED', state_label: '排队中', result: null, review: null, created_by: { name: '赵六', is_me: false } })
  const getJob = vi.fn(() => ({ ...queued, state: 'RUNNING' as const, state_label: '识别中' }))
  render(<KbRecognitionPage client={client(kbConfig(), { createJob: () => queued, getJob })} company="A" userId="u" platformAdmin={false} units={[]} />)
  await act(() => vi.advanceTimersByTimeAsync(0))
  fireEvent.click(screen.getByText('测试照片已校验'))
  fireEvent.click(screen.getByRole('button', { name: '开始识别' }))
  await act(() => vi.advanceTimersByTimeAsync(0))
  expect(within(screen.getByRole('table', { name: '识别记录' })).getByText('赵六')).toBeVisible()
  await act(() => vi.advanceTimersByTimeAsync(1000))
  expect(getJob).toHaveBeenCalledWith('j9')
})

it('点候选打开条目预览，内容来自打包知识库', async () => {
  const done = kbJob({ job_id: 'j1' })
  render(<KbRecognitionPage client={client(kbConfig(), { createJob: () => done })} company="A" userId="u" platformAdmin={false} units={[]} />)
  fireEvent.click(await screen.findByText('测试照片已校验'))
  fireEvent.click(screen.getByRole('button', { name: '开始识别' }))
  fireEvent.click(await within(await screen.findByRole('region', { name: '识别结果' })).findByRole('button', { name: '查看条目：小瓜虫' }))
  const dialog = await screen.findByRole('dialog', { name: '小瓜虫' })
  expect(await within(dialog).findByText('用药与详细资料请在大屏「病虫害知识库」查看', {}, { timeout: 5000 })).toBeVisible()
})
