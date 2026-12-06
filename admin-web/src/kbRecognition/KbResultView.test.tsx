import { render, screen } from '@testing-library/react'
import { vi } from 'vitest'
import { KbResultView } from './KbResultView'
import { kbJob } from './testFixtures'

const disclaimer = 'AI 识别结果仅供参考，请结合现场检查确认'
it('候选只显示文字可能性、不出现百分比，小字在最下方', () => {
  const { container } = render(<KbResultView job={kbJob()} disclaimer={disclaimer} />)
  expect(screen.getByText('可能性较高')).toBeVisible(); expect(container.textContent).not.toMatch(/%|％/)
  expect(container.querySelector('.kb-disclaimer')).toHaveTextContent(disclaimer)
  expect(screen.getByText('显微照片')).toBeVisible()
})
it('detail_available=false 不能点', () => {
  render(<KbResultView job={kbJob({ result: { ...kbJob().result!, candidates: [{ ...kbJob().result!.candidates[0], detail_available: false }] } })} disclaimer={disclaimer} onOpenEntry={vi.fn()} />)
  expect(screen.queryByRole('button', { name: /查看条目/ })).toBeNull(); expect(screen.getByText(/已不在知识库/)).toBeVisible()
})
it('列表形状（无 reason）也能渲染', () => {
  const { reason: _reason, ...candidate } = kbJob().result!.candidates[0]
  render(<KbResultView job={kbJob({ result: { ...kbJob().result!, candidates: [candidate] } })} disclaimer={disclaimer} onOpenEntry={vi.fn()} />)
  expect(screen.getByRole('button', { name: '查看条目：小瓜虫' })).toBeVisible()
})
it.each([['NO_MATCH', '库里没有匹配的'], ['UNCLEAR', '照片看不清或不像病害照片，建议重拍']] as const)('%s', (outcome, text) => {
  render(<KbResultView job={kbJob({ result: { ...kbJob().result!, outcome, candidates: [], no_match_reason: '原因' } })} disclaimer={disclaimer} />)
  expect(screen.getByText(text)).toBeVisible(); expect(screen.getByText('原因')).toBeVisible()
})
it('识别中用 aria-live 播报状态', () => {
  render(<KbResultView job={kbJob({ state: 'RUNNING', state_label: '识别中', result: null })} disclaimer={disclaimer} />)
  expect(screen.getByRole('status')).toHaveTextContent('识别中…'); expect(screen.queryByText(disclaimer)).toBeNull()
})
it('排队中带 message（自动换后备模型）时显示在状态下面', () => {
  render(<KbResultView job={kbJob({ state: 'QUEUED', state_label: '排队中', message: '主模型没成功，正在换后备模型', result: null })} disclaimer={disclaimer} />)
  expect(screen.getByRole('status')).toHaveTextContent('排队中…'); expect(screen.getByText('主模型没成功，正在换后备模型')).toBeVisible()
})
it('只有 showModel 且有 model 才显示模型', () => {
  const { rerender } = render(<KbResultView job={kbJob({ model: 'qwen3.8-flash' })} disclaimer={disclaimer} />)
  expect(screen.queryByText(/模型：/)).toBeNull()
  rerender(<KbResultView job={kbJob({ model: 'qwen3.8-flash' })} disclaimer={disclaimer} showModel />)
  expect(screen.getByText('模型：qwen3.8-flash')).toBeVisible()
})

const notice = '疑似二类动物疫病：照片只能提示疑似，确诊须送检（如 PCR）。疑似时请先向当地农业农村主管部门报告，不要自行用药，不要转移鱼和水。'
it('有 report_notice 时在候选列表之前显示黄框', () => {
  const { container } = render(<KbResultView job={kbJob({ result: { ...kbJob().result!, report_notice: notice } })} disclaimer={disclaimer} />)
  const box = screen.getByRole('note'); expect(box).toHaveTextContent(notice)
  expect(box.compareDocumentPosition(container.querySelector('.kb-candidates')!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
})
it('report_notice 为 null、缺键或不是 CANDIDATES 时不显示黄框', () => {
  const { rerender } = render(<KbResultView job={kbJob({ result: { ...kbJob().result!, report_notice: null } })} disclaimer={disclaimer} />)
  expect(screen.queryByRole('note')).toBeNull()
  rerender(<KbResultView job={kbJob()} disclaimer={disclaimer} />)
  expect(screen.queryByRole('note')).toBeNull()
  rerender(<KbResultView job={kbJob({ result: { ...kbJob().result!, outcome: 'NO_MATCH', candidates: [], no_match_reason: '原因', report_notice: notice } })} disclaimer={disclaimer} />)
  expect(screen.queryByRole('note')).toBeNull()
})
