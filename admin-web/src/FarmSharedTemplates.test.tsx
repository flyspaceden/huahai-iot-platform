import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import FarmSharedTemplates from './FarmSharedTemplates'
import type { FarmClient } from './api/farm'

const template = { template_id: 'shared', name: '共享水产', organization_id: null, current_version: 1 }
const version = { template_id: 'shared', organization_id: null, version: 1, sections: ['水质'], fields: [{ key: 'ph', label: 'pH', value_type: 'NUMBER', section: '水质' }], required_attachments: 0 }
const clientFor = (request: ReturnType<typeof vi.fn>) => ({ request }) as unknown as FarmClient

it('公司账号不显示共享模板写入口，也不请求平台目录', async () => {
  const request = vi.fn().mockResolvedValue({ allowed: false })
  render(<FarmSharedTemplates client={clientFor(request)} />)
  await waitFor(() => expect(request).toHaveBeenCalledTimes(1))
  expect(screen.queryByRole('button', { name: '创建共享模板' })).not.toBeInTheDocument()
})

it('平台维护共享模板分组，以原版本发布，不写公司路径', async () => {
  const request = vi.fn(async (path: string, method = 'GET') => path.endsWith('template-access') ? { allowed: true } : method === 'POST' ? { ...version, version: 2 } : path.includes('/versions') ? { items: [version], has_more: false } : { items: [template], has_more: false })
  render(<FarmSharedTemplates client={clientFor(request)} />)
  fireEvent.click(await screen.findByText('平台共享模板', { exact: true }))
  await screen.findByRole('option', { name: '共享水产 · 版本1' })
  fireEvent.change(screen.getByLabelText('编辑共享模板'), { target: { value: 'shared' } })
  await waitFor(() => expect(screen.getByLabelText('共享模板分组')).toHaveValue('水质'))
  expect(screen.getByLabelText('共享模板字段')).toHaveValue('ph,pH,数字,,否,水质')
  fireEvent.change(screen.getByLabelText('共享模板分组'), { target: { value: '现场\n水质' } })
  fireEvent.change(screen.getByLabelText('共享模板字段'), { target: { value: 'ph,pH,数字,,否,现场' } })
  fireEvent.click(screen.getByRole('button', { name: '发布共享模板新版本' }))
  await waitFor(() => expect(request.mock.calls.some(call => call[1] === 'POST')).toBe(true))
  expect(request.mock.calls.find(call => call[1] === 'POST')).toEqual(['/platform/templates/shared/versions', 'POST', expect.objectContaining({ expected_version: 1, sections: ['现场', '水质'], fields: [expect.objectContaining({ key: 'ph', value_type: 'NUMBER', section: '现场' })] })])
  expect(request.mock.calls.every(call => !call[0].includes('/organizations/'))).toBe(true)
})

it('空回执锁定原发布内容，同命令重试，不当作成功', async () => {
  const writes: unknown[] = []
  const request = vi.fn(async (path: string, method = 'GET', body?: unknown) => {
    if (path.endsWith('template-access')) return { allowed: true }
    if (method === 'POST') { writes.push(body); return writes.length === 1 ? null : { ...version, version: 2 } }
    return path.includes('/versions') ? { items: [version], has_more: false } : { items: [template], has_more: false }
  })
  render(<FarmSharedTemplates client={clientFor(request)} />)
  fireEvent.click(await screen.findByText('平台共享模板', { exact: true }))
  await screen.findByRole('option', { name: '共享水产 · 版本1' })
  fireEvent.change(screen.getByLabelText('编辑共享模板'), { target: { value: 'shared' } })
  await waitFor(() => expect(screen.getByLabelText('共享模板分组')).toHaveValue('水质'))
  fireEvent.click(screen.getByRole('button', { name: '发布共享模板新版本' }))
  fireEvent.click(await screen.findByRole('button', { name: '用原操作重试共享模板保存' }))
  await waitFor(() => expect(writes).toHaveLength(2))
  expect(writes[1]).toEqual(writes[0])
})

it('平台表单默认收起，展开填写后再次收起不会丢失输入', async () => {
  const request = vi.fn(async (path: string) => path.endsWith('template-access') ? { allowed: true } : { items: [], has_more: false })
  render(<FarmSharedTemplates client={clientFor(request)} />)
  const summary = await screen.findByText('平台共享模板', { exact: true })
  expect(screen.getByRole('button', { name: '创建共享模板' })).not.toBeVisible()
  fireEvent.click(summary)
  expect(screen.getByRole('button', { name: '创建共享模板' })).toBeVisible()
  fireEvent.change(screen.getByLabelText('共享模板名称'), { target: { value: '现场记录' } })
  fireEvent.click(summary)
  expect(screen.getByRole('button', { name: '创建共享模板' })).not.toBeVisible()
  fireEvent.click(summary)
  expect(screen.getByLabelText('共享模板名称')).toHaveValue('现场记录')
  expect(request.mock.calls.map(([path]) => path)).toEqual(['/platform/template-access', '/platform/templates?limit=200'])
})
