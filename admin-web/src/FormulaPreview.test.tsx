import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import FormulaPreview, { CalculationResults, type CalculationCorrection } from './FormulaPreview'
import type { FarmClient } from './api/farm'

it('混塘两来源逐项展示，人工校正必须有原因并仅传参考校正列表', async () => {
  const request = vi.fn(async (_path: string, _method: string, body: { calculation_corrections: CalculationCorrection[] }) => ({ reference_only: true, source_intakes: [{ intake_id: 'intake-a', arrival_at: '2026-10-14T00:00:00Z', age_days: 2, initial_count: '100', initial_weight_kg: '20' }, { intake_id: 'intake-b', arrival_at: '2026-10-15T00:00:00Z', age_days: 1, initial_count: '50', initial_weight_kg: '8' }], calculation_snapshots: ['intake-a', 'intake-b'].map((intake_id, index) => { const correction = body.calculation_corrections.find(item => item.intake_id === intake_id); return { field_key: 'reference', scope: 'SOURCE_INTAKE', intake_id, calculated_value: String(10 + index), corrected_value: correction?.corrected_value ?? null, correction_reason: correction?.reason ?? null, effective_value: correction?.corrected_value ?? String(10 + index), state: 'CALCULATED' } }) }))
  const client = { request, organizationPath: (company: string, path: string) => `/organizations/${company}${path}` } as unknown as FarmClient
  const changed = vi.fn(), pending = vi.fn()
  render(<FormulaPreview client={client} company="A" templateId="t" version={2} fields={[{ key: 'reference', label: '来源参考量' }]} context={{ event_type: 'FEED', occurred_at: '2026-10-15T08:00:00Z', unit_id: 'pond', extra_values: {} }} onCorrectionsChange={changed} onPendingChange={pending} />)
  fireEvent.click(screen.getByRole('button', { name: '计算参考值' }))
  await screen.findByRole('region', { name: '参考计算结果' })
  expect(screen.getAllByText('来源1').length).toBeGreaterThan(0)
  expect(screen.getAllByText('来源2').length).toBeGreaterThan(0)
  expect(screen.getAllByText('10')[0].closest('td')).toHaveAttribute('data-label', '计算值')
  expect(screen.getByText('100').closest('td')).toHaveAttribute('data-label', '来源原始入塘数量')
  fireEvent.change(screen.getByLabelText('参考项1校正值'), { target: { value: '12.5' } })
  fireEvent.click(screen.getByRole('button', { name: '校验人工校正并重新预览' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('校正原因')
  expect(request).toHaveBeenCalledTimes(1)
  fireEvent.change(screen.getByLabelText('参考项1校正原因'), { target: { value: '人工复测参考值' } })
  fireEvent.click(screen.getByRole('button', { name: '校验人工校正并重新预览' }))
  await waitFor(() => expect(changed).toHaveBeenCalledWith([{ field_key: 'reference', intake_id: 'intake-a', corrected_value: '12.5', reason: '人工复测参考值' }]))
  expect(request.mock.calls[1][2]).toEqual({ version: 2, event_type: 'FEED', occurred_at: '2026-10-15T08:00:00Z', unit_id: 'pond', extra_values: {}, calculation_corrections: [{ field_key: 'reference', intake_id: 'intake-a', corrected_value: '12.5', reason: '人工复测参考值' }] })
  expect(pending).toHaveBeenCalledWith(true)
})

it('部分来源断链必须显示未计算提示，不能把已知来源当作完整汇总', () => {
  render(<CalculationResults result={{ reference_only: true, source_intakes: [], source_context: { state: 'PARTIAL_UNKNOWN', unknown_evidence: [{ record_id: 'missing-source-proof' }] }, calculation_snapshots: [] }} />)
  expect(screen.getByRole('status')).toHaveTextContent('未知部分未计算，不表示数量为零')
  expect(screen.getByText('来源完整性与依据').closest('details')).toHaveTextContent('missing-source-proof')
  expect(screen.getByText(/不分摊，各来源不合计/)).toBeVisible()
})

it.each([['NOT_COMPUTABLE', 'FORMULA_INPUT_INVALID', '暂不能计算', '输入格式不正确'], ['NEW_STATE', 'NEW_ERROR', '计算状态待核对', '计算异常待核对']])('状态%s和错误显示中文，技术审计及实际字段编号保持原样', (state, error, stateText, errorText) => {
  render(<CalculationResults result={{ reference_only: true, source_intakes: [], calculation_snapshots: [{ field_key: 'custom_reference', scope: 'RECORD', intake_id: null, calculated_value: null, corrected_value: null, correction_reason: null, effective_value: null, state, error_code: error }] }} />)
  const row = within(screen.getByRole('cell', { name: 'custom_reference' }).closest('tr')!)
  expect(row.getByRole('cell', { name: new RegExp(stateText) })).toHaveTextContent(errorText)
  expect(row.queryByText(state, { exact: true })).not.toBeInTheDocument()
  expect(row.queryByText(error, { exact: true })).not.toBeInTheDocument()
  expect(screen.getByText('计算版本与来源审计信息').closest('details')).toHaveTextContent(error)
})
