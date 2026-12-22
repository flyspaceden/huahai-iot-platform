import { render, screen } from '@testing-library/react'
import { AiConclusion } from './AiConclusion'
import type { AiPass, AiResult, PhotoAi } from './api'

const none = { level: 'NONE', where: '' } as const
const RESULT: AiResult = { usable: true, unusable_reason: null, phenology: 'GREEN_FRUIT', flower: null, fruit: 'MEDIUM', leaf_drop: { level: 'SUSPECTED', where: '左下角' }, dieback: none, fruit_drop: none, wind_damage: none, diseases: [{ entry_id: 'd1', name: '示例病害' }], summary: '树冠完整。' }
const pass = (role: AiPass['role'], change: Partial<AiPass> = {}): AiPass => ({ role, status: 'SUCCEEDED', error_code: null, model: role === 'SCREEN' ? 'qwen3.8-flash' : 'qwen3.8-max-0902', created_at: '2026-12-21T11:10:00+08:00', result: RESULT, ...change })
const done = (change: Partial<PhotoAi>): PhotoAi => ({ state: 'DONE', reason: null, final: 'SCREEN', review: null, passes: [pass('SCREEN')], ...change })
const text = () => screen.getByRole('region', { name: 'AI 分析' }).textContent ?? ''

it('只经初筛的结论标出来', () => {
  render(<AiConclusion ai={done({})} />)
  expect(screen.getByText('只经初筛')).toBeInTheDocument()
  expect(text()).toContain('大面积落叶 疑似（左下角）')
  expect(text()).not.toContain('已复核')
})

it('没有异常和病害时写没看出，不说成没有', () => {
  render(<AiConclusion ai={done({ passes: [pass('SCREEN', { result: { ...RESULT, leaf_drop: none, diseases: [] } })] })} />)
  expect(text()).toContain('异常没看出')
  expect(text()).toContain('可能的病害没看出')
})

it('复核和初筛分开写并标模型名', () => {
  render(<AiConclusion ai={done({ final: 'REVIEW', passes: [pass('SCREEN'), pass('REVIEW', { result: { ...RESULT, phenology: 'COLORING' } })] })} />)
  expect(screen.getByText('已复核')).toBeInTheDocument()
  expect(screen.getAllByRole('heading', { level: 5 }).map(node => node.textContent)).toEqual(['复核 · qwen3.8-max-0902', '初筛 · qwen3.8-flash'])
  expect(text().indexOf('转色成熟')).toBeLessThan(text().indexOf('青果'))
})

it('额度用完写未分析：本周额度已用完', () => {
  render(<AiConclusion ai={{ state: 'NOT_RUN', reason: 'CAMERA_AI_QUOTA_EXHAUSTED', final: null, review: null, passes: [] }} />)
  expect(screen.getByText('未分析：本周额度已用完')).toBeInTheDocument()
})

it('初筛有结论、复核被拒时写明只经初筛和原因', () => {
  render(<AiConclusion ai={done({ passes: [pass('SCREEN'), pass('REVIEW', { status: 'NOT_RUN', error_code: 'CAMERA_AI_QUOTA_EXHAUSTED', model: null, result: null })] })} />)
  expect(screen.getByText('只经初筛，没有复核：本周额度已用完')).toBeInTheDocument()
})

it('初筛没成、复核被拒时写出原因', () => {
  render(<AiConclusion ai={{ state: 'FAILED', reason: null, final: null, review: null, passes: [pass('SCREEN', { status: 'FAILED', result: null }), pass('REVIEW', { status: 'NOT_RUN', error_code: 'CAMERA_AI_QUOTA_EXHAUSTED', model: null, result: null })] }} />)
  expect(screen.getByText('没分析成，没有复核：本周额度已用完')).toBeInTheDocument()
})

it('不能用的照片写原因，不写物候', () => {
  render(<AiConclusion ai={done({ passes: [pass('SCREEN', { result: { ...RESULT, usable: false, unusable_reason: 'BACKLIGHT', phenology: null, fruit: null, leaf_drop: null, dieback: null, fruit_drop: null, wind_damage: null, diseases: [], summary: '' } })] })} />)
  expect(text()).toContain('逆光')
  expect(text()).not.toContain('物候期')
})
