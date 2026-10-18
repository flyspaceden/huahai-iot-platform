import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import FormulaWorkspace from './FormulaWorkspace'
import type { FarmClient } from './api/farm'

const compute = { expression: 'base * 2', scope: 'RECORD', inputs: [{ name: 'base', source: 'EXTRA_VALUE', field_key: 'manual' }], precision: 2 }
const version = { version: 3, fields: [{ key: 'manual', label: '人工测量', value_type: 'NUMBER', required: true, unit: '克', event_types: ['OBSERVATION'] }, { key: 'reference', label: '参考重量', value_type: 'NUMBER', required: false, unit: '克', event_types: ['OBSERVATION'], compute }], sections: ['原分组'], required_attachments: 2 }
function fixture() {
  const request = vi.fn(async (path: string, _method = 'GET', body?: unknown) => path.includes('/versions?') ? { items: [version], next_cursor: null, has_more: false } : path.endsWith('/validate') ? { valid: true, errors: [], samples: [{ field_key: 'reference', calculated_value: '6', state: 'CALCULATED' }], engine_version: '1' } : { ...(body as object), version: 4 })
  const client = { request, organizationPath: (company: string, path: string) => `/organizations/${company}${path}` } as unknown as FarmClient
  return { request, client }
}
const templates = [{ template_id: 'template', name: '公司空白规则模板' }]
it('公式配置和模板发布分别授权，只读不能改定义或保存版本', async () => {
  const { client } = fixture()
  render(<FormulaWorkspace client={client} company="A" templates={templates} units={[]} permissions={['templates.read', 'templates.publish']} onTemplates={vi.fn()} />)
  fireEvent.change(screen.getByLabelText('公式所属模板'), { target: { value: 'template' } })
  await screen.findByText('base * 2')
  expect(screen.queryByLabelText('公式表达式')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '保存公司公式新版本' })).not.toBeInTheDocument()
})
it('公式默认空，服务端校验后新版本保存完整原字段、分组和附件要求', async () => {
  const { client, request } = fixture()
  render(<FormulaWorkspace client={client} company="A" templates={templates} units={[]} permissions={['templates.read', 'templates.publish', 'formulas.configure']} onTemplates={vi.fn()} />)
  fireEvent.change(screen.getByLabelText('公式所属模板'), { target: { value: 'template' } })
  expect(await screen.findByLabelText('公式表达式')).toHaveValue('')
  fireEvent.change(screen.getByLabelText('编辑数字字段'), { target: { value: 'reference' } })
  expect(screen.getByLabelText('公式表达式')).toHaveValue('base * 2')
  fireEvent.change(screen.getByLabelText('公式表达式'), { target: { value: 'base * 3' } })
  fireEvent.change(screen.getByLabelText('变量1样例值'), { target: { value: '2' } })
  fireEvent.click(screen.getByRole('button', { name: '校验公式并预览样例' }))
  await screen.findByText(/公式定义校验通过/)
  expect(screen.getByText('样例 reference：6 · 已计算')).toBeVisible()
  expect(screen.queryByText(/CALCULATED/)).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '保存公司公式新版本' }))
  await waitFor(() => expect(request.mock.calls.some(call => call[0] === '/organizations/A/templates/template/versions')).toBe(true))
  expect(request.mock.calls.find(call => call[0].endsWith('/validate'))?.[2]).toMatchObject({ sample_inputs: { reference: { base: '2' } } })
  expect(request.mock.calls.find(call => call[0] === '/organizations/A/templates/template/versions')?.[2]).toEqual({ client_command_id: expect.any(String), expected_version: 3, sections: ['原分组'], required_attachments: 2, fields: [version.fields[0], { ...version.fields[1], compute: { ...compute, expression: 'base * 3' } }] })
})
it('切公司卸载后，旧模板版本回包不会出现在新公司', async () => {
  let resolve!: (value: unknown) => void
  const request = vi.fn(() => new Promise(complete => { resolve = complete }))
  const client = { request, organizationPath: (company: string, path: string) => `/organizations/${company}${path}` } as unknown as FarmClient
  const props = { client, units: [], permissions: ['templates.read'], onTemplates: vi.fn() }
  const page = render(<FormulaWorkspace key="A" {...props} company="A" templates={templates} />)
  fireEvent.change(screen.getByLabelText('公式所属模板'), { target: { value: 'template' } })
  page.rerender(<FormulaWorkspace key="B" {...props} company="B" templates={[{ template_id: 'other', name: 'B公司模板' }]} />)
  resolve({ items: [version], has_more: false })
  await waitFor(() => expect(screen.getByLabelText('公式所属模板')).toHaveValue(''))
  expect(screen.queryByText('base * 2')).not.toBeInTheDocument()
  expect(screen.queryByRole('option', { name: '公司空白规则模板' })).not.toBeInTheDocument()
})
it('平台共享模板保持只读，不作为公司公式编辑候选', () => {
  const { client } = fixture()
  render(<FormulaWorkspace client={client} company="A" templates={[...templates, { template_id: 'shared', name: '平台共享', organization_id: null }, { template_id: 'B-template', name: '其它公司模板', organization_id: 'B' }]} units={[]} permissions={['templates.read', 'templates.publish', 'formulas.configure']} onTemplates={vi.fn()} />)
  expect(screen.queryByRole('option', { name: '平台共享' })).not.toBeInTheDocument()
  expect(screen.queryByRole('option', { name: '其它公司模板' })).not.toBeInTheDocument()
  expect(screen.getByRole('option', { name: '公司空白规则模板' })).toBeInTheDocument()
})
