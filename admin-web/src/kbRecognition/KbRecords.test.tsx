import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { ComponentProps } from 'react'
import { beforeEach, vi } from 'vitest'
import { FarmClient, FarmRequestError } from '../api/farm'
import { KbRecords } from './KbRecords'
import type { KbApi, KbJob, KbReview } from './kbRecognition.api'
import { kbConfig, kbJob } from './testFixtures'

// jsdom 没有 revokeObjectURL，抽屉里的照片卸载时会调用
beforeEach(() => { Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, writable: true, value: () => {} }) })

type Props = ComponentProps<typeof KbRecords>
function setup(api: Partial<Record<keyof KbApi, unknown>>, patch: Partial<Props> = {}) {
  const client = Object.assign(new FarmClient(), { mediaUrl: vi.fn().mockResolvedValue('blob:1') })
  const props: Props = {
    api: api as unknown as KbApi, client, company: 'A', config: kbConfig(), units: [],
    retryAllowed: true, refreshKey: 0, updatedJob: null, onRetried: vi.fn(), onOpenEntry: vi.fn(), ...patch,
  }
  const view = render(<KbRecords {...props} />)
  return { ...view, props, rerenderWith: (next: Partial<Props>) => view.rerender(<KbRecords {...props} {...next} />) }
}

it('有判断权限默认看全公司，筛选拼进查询', async () => {
  const listJobs = vi.fn().mockResolvedValue({ items: [kbJob()], next_cursor: 'c2' })
  setup({ listJobs }, { config: kbConfig({ caps: { create: true, review: true } }) })
  await screen.findByText('小瓜虫 · 可能性较高'); expect(listJobs).toHaveBeenLastCalledWith({ scope: 'all', limit: 20 }, expect.any(AbortSignal))
  fireEvent.click(within(screen.getByRole('group', { name: '识别记录筛选' })).getByText('待判断'))
  await waitFor(() => expect(listJobs).toHaveBeenLastCalledWith({ scope: 'all', reviewed: 'no', state: 'SUCCEEDED', limit: 20 }, expect.any(AbortSignal)))
})

it('caps.review=false 不显示范围、只查 mine', async () => {
  const listJobs = vi.fn().mockResolvedValue({ items: [], next_cursor: null })
  setup({ listJobs }, { config: kbConfig({ caps: { create: true, review: false } }) })
  expect(await screen.findByText('还没有识别记录')).toBeVisible()
  expect(screen.queryByLabelText('范围')).toBeNull()
  expect(listJobs).toHaveBeenCalledWith({ scope: 'mine', limit: 20 }, expect.any(AbortSignal))
})

it('下一页带 cursor、只看这一页，能翻回来；不写总数', async () => {
  const listJobs = vi.fn(async ({ cursor }: { cursor?: string }) => cursor ? { items: [kbJob({ job_id: 'x2', created_by: { name: '王五', is_me: false } })], next_cursor: null } : { items: [kbJob()], next_cursor: 'c2' })
  setup({ listJobs })
  fireEvent.click(await screen.findByRole('button', { name: '下一页' }))
  expect(await screen.findByText('王五')).toBeVisible(); expect(screen.queryByText('我')).toBeNull()
  expect(listJobs).toHaveBeenLastCalledWith({ scope: 'mine', cursor: 'c2', limit: 20 }, expect.any(AbortSignal))
  expect(screen.getByRole('button', { name: '下一页' })).toBeDisabled(); expect(screen.queryByText(/共.*条|\/ \d+ 条/)).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '上一页' })); expect(await screen.findByText('我')).toBeVisible()
})

it('自选日期换成 from / to；开始日期晚于结束日期不发请求', async () => {
  const listJobs = vi.fn().mockResolvedValue({ items: [kbJob()], next_cursor: null })
  setup({ listJobs })
  await screen.findByText('小瓜虫 · 可能性较高')
  fireEvent.change(screen.getByLabelText('日期'), { target: { value: 'custom' } })
  fireEvent.change(screen.getByLabelText('日期从'), { target: { value: '2026-12-05' } })
  await waitFor(() => expect(listJobs).toHaveBeenLastCalledWith({ scope: 'mine', from: '2026-12-05', limit: 20 }, expect.any(AbortSignal)))
  const calls = listJobs.mock.calls.length
  fireEvent.change(screen.getByLabelText('日期到'), { target: { value: '2026-12-01' } })
  expect(await screen.findByText('开始日期不能晚于结束日期')).toBeVisible(); expect(listJobs).toHaveBeenCalledTimes(calls)
})

it('行带 model 才多一列模型', async () => {
  const withModel = setup({ listJobs: vi.fn().mockResolvedValue({ items: [kbJob({ model: 'qwen3.8-flash' })], next_cursor: null }) })
  expect(await screen.findByRole('cell', { name: 'qwen3.8-flash' })).toBeVisible(); expect(screen.getByRole('columnheader', { name: '模型' })).toBeVisible()
  withModel.unmount()
  setup({ listJobs: vi.fn().mockResolvedValue({ items: [kbJob()], next_cursor: null }) })
  await screen.findByText('小瓜虫 · 可能性较高'); expect(screen.queryByRole('columnheader', { name: '模型' })).toBeNull()
})

it('迟到的详情不覆盖当前抽屉', async () => {
  let resolveA!: (job: KbJob) => void
  const getJob = vi.fn((id: string) => id === 'a' ? new Promise<KbJob>(r => { resolveA = r }) : Promise.resolve(kbJob({ job_id: 'b', note: 'B 的备注' })))
  const rows = [kbJob({ job_id: 'a', created_by: { name: '甲', is_me: false } }), kbJob({ job_id: 'b', created_by: { name: '乙', is_me: false } })]
  setup({ listJobs: vi.fn().mockResolvedValue({ items: rows, next_cursor: null }), getJob })
  fireEvent.click(await screen.findByText('甲'))
  fireEvent.click(within(screen.getByRole('dialog', { name: '识别详情' })).getByRole('button', { name: '关闭' }))
  fireEvent.click(screen.getByText('乙'))
  await act(async () => { resolveA(kbJob({ job_id: 'a', note: 'A 的备注' })) })
  expect(await screen.findByText('B 的备注')).toBeVisible(); expect(screen.queryByText('A 的备注')).toBeNull()
})

it('抽屉里没有 caps.review 时不出现判断按钮，判断行显示最新判断', async () => {
  const job = kbJob({ caps: { retry: false, review: false } })
  setup({ listJobs: vi.fn().mockResolvedValue({ items: [job], next_cursor: null }), getJob: vi.fn().mockResolvedValue(job) })
  fireEvent.click(await screen.findByText('小瓜虫 · 可能性较高'))
  const dialog = await screen.findByRole('dialog', { name: '识别详情' })
  expect(await within(dialog).findByText(/^李四（公司）.*判断：说错了，正确答案：车轮虫$/)).toBeVisible()
  expect(within(dialog).queryByRole('button', { name: '说对了' })).toBeNull(); expect(within(dialog).queryByRole('button', { name: '重新识别' })).toBeNull()
})

it('抽屉里识别中的记录即使 caps.retry=true 也不出现重新识别', async () => {
  const job = kbJob({ state: 'RUNNING', state_label: '识别中', result: null, created_by: { name: '丙', is_me: false }, caps: { retry: true, review: false } })
  setup({ listJobs: vi.fn().mockResolvedValue({ items: [job], next_cursor: null }), getJob: vi.fn().mockResolvedValue(job) })
  fireEvent.click(await screen.findByText('丙'))
  const dialog = await screen.findByRole('dialog', { name: '识别详情' })
  expect(await within(dialog).findByRole('button', { name: '刷新' })).toBeVisible(); expect(within(dialog).queryByRole('button', { name: '重新识别' })).toBeNull()
})

// 约定补充：说对了 + 库里没有（name=null）只显示「库里没有」；看不清显示「照片看不清」
it.each([
  [{ verdict: 'CORRECT', answer: { type: 'NOT_IN_LIBRARY', name: null } }, '判断：说对了，正确答案：库里没有'],
  [{ verdict: 'WRONG', answer: { type: 'NOT_IN_LIBRARY', name: '烂鳃病' } }, '判断：说错了，正确答案：库里没有（烂鳃病）'],
  [{ verdict: 'WRONG', answer: { type: 'UNCLEAR' } }, '判断：说错了，正确答案：照片看不清'],
] as const)('判断行答案文字 %#', async (patch, text) => {
  const job = kbJob({ review: { ...kbJob().review!, ...patch } as KbReview })
  setup({ listJobs: vi.fn().mockResolvedValue({ items: [job], next_cursor: null }), getJob: vi.fn().mockResolvedValue(job) })
  fireEvent.click(await screen.findByText('小瓜虫 · 可能性较高'))
  expect(await screen.findByText(content => content.endsWith(text) && content.startsWith('李四'))).toBeVisible()
})

it('updatedJob 就地替换行', async () => {
  const { rerenderWith } = setup({ listJobs: vi.fn().mockResolvedValue({ items: [kbJob()], next_cursor: null }) })
  await screen.findByText('说错了')
  rerenderWith({ updatedJob: kbJob({ review: null }) })
  expect(screen.getByText('未判断')).toBeVisible(); expect(screen.queryByText('说错了')).toBeNull()
  rerenderWith({ updatedJob: kbJob({ job_id: 'new', created_by: { name: '赵六', is_me: false } }) })
  const rows = screen.getAllByRole('row'); expect(within(rows[1]).getByText('赵六')).toBeVisible(); expect(rows).toHaveLength(3)
})

it('判断网络失败后再提交沿用同一 client_command_id', async () => {
  const job = kbJob({ review: null })
  const reviewJob = vi.fn().mockRejectedValueOnce(new FarmRequestError('NETWORK_ERROR', '网络不通', 0)).mockResolvedValueOnce(kbJob())
  setup({ listJobs: vi.fn().mockResolvedValue({ items: [job], next_cursor: null }), getJob: vi.fn().mockResolvedValue(job), reviewJob })
  fireEvent.click(await screen.findByText('小瓜虫 · 可能性较高'))
  const dialog = await screen.findByRole('dialog', { name: '识别详情' })
  fireEvent.click(await within(dialog).findByRole('button', { name: '说对了' })); fireEvent.click(within(dialog).getByRole('button', { name: '提交判断' }))
  expect(await within(dialog).findByRole('alert')).toBeVisible()
  fireEvent.click(within(dialog).getByRole('button', { name: '提交判断' }))
  expect(await within(dialog).findByRole('status')).toHaveTextContent('已保存判断')
  expect(reviewJob).toHaveBeenCalledTimes(2)
  expect(reviewJob.mock.calls[1][1].client_command_id).toBe(reviewJob.mock.calls[0][1].client_command_id)
})
