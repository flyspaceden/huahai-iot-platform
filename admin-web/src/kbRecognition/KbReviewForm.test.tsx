import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { vi } from 'vitest'
import { KbReviewForm } from './KbReviewForm'
import type { KbCandidate } from './kbRecognition.api'
import { kbConfig, kbJob } from './testFixtures'

const species = kbConfig().species
const first = kbJob().result!.candidates[0]
const second: KbCandidate = { ...first, entry_id: 'trichodina', name: '车轮虫', latin: 'Trichodina', likelihood: 'MEDIUM', likelihood_label: '可能性中等' }

it('说错了可选其他品种的条目', async () => {
  const onSubmit = vi.fn()
  render(<KbReviewForm job={kbJob()} species={species} onSubmit={onSubmit} busy={false} />)
  fireEvent.click(screen.getByRole('button', { name: '说错了' })); fireEvent.click(screen.getByLabelText('是知识库里的另一个条目'))
  fireEvent.change(screen.getByLabelText('品种'), { target: { value: 'tilapia' } })
  const entry = await screen.findByLabelText('条目'); fireEvent.change(entry, { target: { value: (entry as HTMLSelectElement).options[1].value } })
  fireEvent.click(screen.getByRole('button', { name: '提交判断' }))
  expect(onSubmit).toHaveBeenCalledWith({ verdict: 'WRONG', answer: { type: 'ENTRY', species_key: 'tilapia', entry_id: expect.any(String) } })
})

it('库里没有：名称 1～60 字', () => {
  const onSubmit = vi.fn()
  render(<KbReviewForm job={kbJob()} species={species} onSubmit={onSubmit} busy={false} />)
  fireEvent.click(screen.getByRole('button', { name: '说错了' })); fireEvent.click(screen.getByLabelText('库里没有'))
  const submit = screen.getByRole('button', { name: '提交判断' })
  expect(submit).toBeDisabled()
  fireEvent.change(screen.getByLabelText('名称'), { target: { value: '病'.repeat(61) } })
  expect(screen.getByText('名称需 1～60 字')).toBeVisible(); expect(submit).toBeDisabled()
  fireEvent.change(screen.getByLabelText('名称'), { target: { value: ' 烂鳃病 ' } })
  fireEvent.click(submit)
  expect(onSubmit).toHaveBeenCalledWith({ verdict: 'WRONG', answer: { type: 'NOT_IN_LIBRARY', name: '烂鳃病' } })
})

it('照片看不清', () => {
  const onSubmit = vi.fn()
  render(<KbReviewForm job={kbJob()} species={species} onSubmit={onSubmit} busy={false} />)
  fireEvent.click(screen.getByRole('button', { name: '说错了' })); fireEvent.click(screen.getByLabelText('照片看不清，判不了'))
  fireEvent.click(screen.getByRole('button', { name: '提交判断' }))
  expect(onSubmit).toHaveBeenCalledWith({ verdict: 'WRONG', answer: { type: 'UNCLEAR' } })
})

// 裁定：说对了一律显式带用户看到/选中的候选，不依赖服务端默认
it('说对了：一个候选直接带它；多个候选必须先选', () => {
  const onSubmit = vi.fn()
  const { unmount } = render(<KbReviewForm job={kbJob()} species={species} onSubmit={onSubmit} busy={false} />)
  fireEvent.click(screen.getByRole('button', { name: '说对了' })); fireEvent.click(screen.getByRole('button', { name: '提交判断' }))
  expect(onSubmit).toHaveBeenLastCalledWith({ verdict: 'CORRECT', answer: { type: 'ENTRY', species_key: 'fish', entry_id: 'ich' } })
  unmount()
  render(<KbReviewForm job={kbJob({ result: { ...kbJob().result!, candidates: [first, second] } })} species={species} onSubmit={onSubmit} busy={false} />)
  fireEvent.click(screen.getByRole('button', { name: '说对了' }))
  expect(screen.getByRole('button', { name: '说对了' })).toHaveAttribute('aria-pressed', 'true')
  expect(screen.getByRole('button', { name: '提交判断' })).toBeDisabled()
  fireEvent.click(screen.getByLabelText('车轮虫'))
  fireEvent.click(screen.getByRole('button', { name: '提交判断' }))
  expect(onSubmit).toHaveBeenLastCalledWith({ verdict: 'CORRECT', answer: { type: 'ENTRY', species_key: 'fish', entry_id: 'trichodina' } })
})

it('库里没有匹配的结果判说对了不带 answer', () => {
  const onSubmit = vi.fn()
  render(<KbReviewForm job={kbJob({ result: { ...kbJob().result!, outcome: 'NO_MATCH', candidates: [], no_match_reason: '原因' } })} species={species} onSubmit={onSubmit} busy={false} />)
  fireEvent.click(screen.getByRole('button', { name: '说对了' })); fireEvent.click(screen.getByRole('button', { name: '提交判断' }))
  expect(onSubmit).toHaveBeenCalledWith({ verdict: 'CORRECT' })
})

it('品种清单只有锦鲤一项：说错了不显示品种下拉，旧鱼类记录也只能选锦鲤条目', async () => {
  const onSubmit = vi.fn()
  render(<KbReviewForm job={kbJob()} species={[{ key: 'koi', name: '锦鲤' }]} onSubmit={onSubmit} busy={false} />)
  fireEvent.click(screen.getByRole('button', { name: '说错了' })); fireEvent.click(screen.getByLabelText('是知识库里的另一个条目'))
  // 条目目录是动态加载的大文件，冷启动时给足等待时间
  const entry = await screen.findByLabelText('条目', undefined, { timeout: 5000 })
  expect(screen.queryByLabelText('品种')).toBeNull()
  await waitFor(() => expect((entry as HTMLSelectElement).options.length).toBeGreaterThan(1))
  fireEvent.change(entry, { target: { value: 'khv' } })
  fireEvent.click(screen.getByRole('button', { name: '提交判断' }))
  expect(onSubmit).toHaveBeenCalledWith({ verdict: 'WRONG', answer: { type: 'ENTRY', species_key: 'koi', entry_id: 'khv' } })
})
