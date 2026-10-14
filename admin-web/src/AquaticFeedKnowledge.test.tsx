import { fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import AquaticFeedKnowledge, { FeedKnowledgeWorkspace } from './AquaticFeedKnowledge'
import catalog from '../../src/huahai_iot_admin/data/aquatic_feed_knowledge.json'

afterEach(() => vi.unstubAllGlobals())

it('filters standards by fish species and code without treating metadata as numeric clauses', () => {
  render(<FeedKnowledgeWorkspace stationName="真实基地甲"/>)
  expect(screen.getByText(/12 项依据/)).toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('养殖鱼种'), { target: { value: 'tilapia' } })
  expect(screen.getByRole('heading', { name: 'GB/T 22919.10-2024' })).toBeInTheDocument()
  expect(screen.queryByRole('heading', { name: 'GB/T 36205-2018' })).not.toBeInTheDocument()
  expect(screen.getByRole('heading', { name: 'GB 13078-2017' })).toBeInTheDocument()
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: '22919.10' } })
  expect(screen.getByText(/1 项依据/)).toBeInTheDocument()
  expect(screen.getAllByText(/完整采样、方法、允差和产品验收需另核验/).length).toBeGreaterThan(0)
  const national = screen.getByRole('table', { name: '罗非鱼国标理化条款摘录（原表单位 %）' })
  expect(within(national).getByRole('columnheader', { name: '成鱼 ≥50g' })).toBeInTheDocument()
  expect(within(national).getByRole('row', { name: '粗蛋白质 28.0—36.0 26.0—34.0 25.0—34.0' })).toBeInTheDocument()
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: '不存在的标准' } })
  expect(screen.getByText(/没有匹配资料/)).toBeInTheDocument()
})

it('keeps dry-diet protein and amino-acid bases separate and never substitutes another fish species', () => {
  render(<FeedKnowledgeWorkspace stationName="真实基地甲"/>)
  fireEvent.click(screen.getByRole('button', { name: '营养与文献' }))
  const table = screen.getByRole('table')
  expect(within(table).getByRole('row', { name: '粗蛋白 原表Adults（>200g） >200g 28—30% 干饲料质量；不是饲喂率' })).toBeInTheDocument()
  expect(within(table).getByRole('row', { name: /赖氨酸.*1.43%.*日粮质量/ })).toBeInTheDocument()
  expect(within(table).getByRole('row', { name: /赖氨酸.*5.12%.*饲料蛋白质量/ })).toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('养殖鱼种'), { target: { value: 'grass-carp' } })
  expect(screen.queryByRole('table')).not.toBeInTheDocument()
  expect(screen.getByRole('status')).toHaveTextContent('不套用其他鱼种的需求')
})

it('opens a separate feed library, explains required site evidence and sends no requests or controls', () => {
  const fetch = vi.fn()
  vi.stubGlobal('fetch', fetch)
  const originalShow = Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, 'showModal')
  const originalClose = Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, 'close')
  Object.defineProperty(HTMLDialogElement.prototype, 'showModal', { configurable: true, value: function (this: HTMLDialogElement) { this.setAttribute('open', '') } })
  Object.defineProperty(HTMLDialogElement.prototype, 'close', { configurable: true, value: function (this: HTMLDialogElement) { this.removeAttribute('open'); this.dispatchEvent(new Event('close')) } })
  try {
  render(<AquaticFeedKnowledge appearance="dark" stationName="真实基地甲"/>)
  const opener = screen.getByRole('button', { name: '打开饲料营养知识库' })
  fireEvent.click(opener)
  expect(screen.getByRole('dialog')).toHaveClass('kb-dark')
  fireEvent.click(screen.getByRole('button', { name: '现场分析参考' }))
  expect(screen.getAllByText('待审核 · 未启用')).toHaveLength(4)
  expect(screen.getByText(/尚未读取上述现场证据/)).toBeInTheDocument()
  expect(screen.getByRole('heading', { name: '真实基地甲' })).toBeInTheDocument()
  expect(fetch).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '返回指挥大屏' }))
  expect(opener).toHaveFocus()
  } finally {
    if (originalShow) Object.defineProperty(HTMLDialogElement.prototype, 'showModal', originalShow)
    else Reflect.deleteProperty(HTMLDialogElement.prototype, 'showModal')
    if (originalClose) Object.defineProperty(HTMLDialogElement.prototype, 'close', originalClose)
    else Reflect.deleteProperty(HTMLDialogElement.prototype, 'close')
  }
})

it('has traceable, disabled references and only partially reviewed national clauses', () => {
  const ids = catalog.sources.map(s => s.id)
  expect(new Set(ids).size).toBe(ids.length)
  const species = new Set(catalog.species.map(s => s.id))
  expect(catalog.policy.enabled).toBe(false)
  expect(catalog.policy.standard_limits_status).toBe('PARTIALLY_REVIEWED_DISABLED')
  for (const source of catalog.sources) {
    expect(source.url).toMatch(/^https:\/\//)
    expect(source.locator).not.toBe('')
    expect(source.reviewed_on).toBe(catalog.reviewed_on)
    expect(source.scope.every(id => id === 'all' || species.has(id))).toBe(true)
  }
  for (const profile of catalog.nutrition_profiles) {
    expect(species.has(profile.species)).toBe(true)
    expect(ids).toContain(profile.source)
    expect(profile.value_min).toBeLessThanOrEqual(profile.value_max)
    expect(profile.status).toBe('RESEARCH_REFERENCE')
    expect(profile.enabled).toBe(false)
    expect(profile.basis).not.toBe('')
  }
  for (const item of [...catalog.topics, ...catalog.reference_rules]) expect(item.sources.every(id => ids.includes(id))).toBe(true)
  for (const table of catalog.national_tables) {
    expect(ids).toContain(table.source)
    expect(table.enabled).toBe(false)
    expect(table.status).toBe('PARTIAL_CLAUSE_REVIEWED')
    for (const row of table.rows) {
      expect(row.limits).toHaveLength(table.stages.length)
      for (const limit of row.limits) {
        expect(limit.min !== null || limit.max !== null).toBe(true)
        if (limit.min !== null && limit.max !== null) expect(limit.min).toBeLessThanOrEqual(limit.max)
      }
    }
  }
  for (const rule of catalog.reference_rules) {
    expect(rule.status).toBe('DRAFT_REVIEW_REQUIRED')
    expect(rule.enabled).toBe(false)
  }
})
