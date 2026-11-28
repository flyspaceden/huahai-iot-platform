import { render, screen, within } from '@testing-library/react'
import { WaterAnalysisDetail, WaterAnalysisPanel, validWaterAnalysis } from './WaterAnalysisPanel'
import { noDataAnalysis, okAnalysis } from './screenPond.fixtures'

it('显示四个数、风险等级和 AI 分析标签', () => {
  render(<WaterAnalysisPanel value={okAnalysis} onDetails={vi.fn()} />)
  const panel = screen.getByRole('region', { name: 'AI 水质分析' })
  expect(within(panel).getByText('AI 分析')).toBeInTheDocument()
  expect(within(panel).getByText('风险：低')).toBeInTheDocument()
  for (const label of ['氨氮', '亚硝酸盐', '有毒氨（非离子氨）', '氨氮警戒线']) expect(within(panel).getByText(label)).toBeInTheDocument()
  expect(within(panel).getByText('范围 0.1–0.4')).toBeInTheDocument()
  expect(panel.textContent).not.toContain('估算')
})
it('暂无分析时四格显示横线，不显示风险等级', () => {
  render(<WaterAnalysisPanel value={noDataAnalysis} onDetails={vi.fn()} />)
  expect(screen.getAllByText('暂无分析').length).toBeGreaterThan(0)
  expect(screen.queryByText(/^风险：/)).toBeNull()
})
it('没有分析或结构不对时不渲染', () => {
  const { container } = render(<WaterAnalysisPanel value={null} onDetails={vi.fn()} />)
  expect(container).toBeEmptyDOMElement()
  expect(validWaterAnalysis({ status: 'OK' })).toBe(false)
})
it('依据内容包含可靠程度、用到的读数和限制说明', () => {
  if (!validWaterAnalysis(okAnalysis)) throw new Error('fixture invalid')
  render(<WaterAnalysisDetail value={okAnalysis} />)
  expect(screen.getAllByText('粗估').length).toBe(3)
  expect(screen.getAllByText('较准').length).toBe(2)
  expect(screen.getByText(/不是探头实测/)).toBeInTheDocument()
})
