import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { ReviewWorkspace } from './ReviewWorkspace'
import type { AdminSnapshot } from './types'
const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read, mutate } }))
const data = { advice: [{ id: 'a1', title: '核对水温', source: 'DEVICE', rawStatus: 'PENDING_REVIEW' }], feedingPlans: [{ id: 'f1', batch: '鲈鱼批次', source: 'DEVICE', rawStatus: 'APPROVED' }], telemetryCorrections: [{ id: 'c1', originalValue: '1', proposedValue: '2', source: 'DEVICE', rawStatus: 'PENDING_REVIEW' }], batches: [] } as unknown as AdminSnapshot
beforeEach(() => { read.mockReset(); mutate.mockReset(); mutate.mockResolvedValue({}) })
it('建议从详情绑定版本和证据，缺失绑定不能审核', async () => {
  read.mockResolvedValue({ advice_id: 'a1', version: 2, review_status: 'PENDING_REVIEW', title: '水温建议', content: '请核对', evidence_set_hash: 'a'.repeat(64), evidence: [] })
  render(<ReviewWorkspace kind="advice" data={data} roles={['REVIEWER']} onRefresh={vi.fn()} />)
  fireEvent.click(screen.getByText('查看与处理'))
  await screen.findByText('水温建议')
  fireEvent.click(screen.getByRole('checkbox'))
  fireEvent.click(screen.getByRole('button', { name: '提交审核决定' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledWith('/decision-advice/a1/review', 'POST', { version: 2, decision: 'REJECTED', comment: '', evidence_set_hash: 'a'.repeat(64) }, expect.objectContaining({ version: 2 })))
})
it('投喂只准备命令草案，不注册实际下发', async () => {
  read.mockResolvedValue({ plan_id: 'f1', version: 3, status: 'APPROVED', evidence_set_hash: 'a'.repeat(64), valid_until: '2099-01-01T00:00:00Z' })
  render(<ReviewWorkspace kind="feeding" data={data} roles={['CONTROL_OPERATOR']} onRefresh={vi.fn()} />)
  fireEvent.click(screen.getByText('查看与处理'))
  await screen.findByText('证据摘要')
  fireEvent.click(screen.getByRole('checkbox'))
  fireEvent.click(screen.getByRole('button', { name: '准备命令草案（不下发）' }))
  await waitFor(() => expect(mutate.mock.calls[0][0]).toBe('/feeding-plans/f1/prepare-command'))
})
it('不完整更正绑定拒绝操作，切换范围关闭详情', async () => {
  read.mockResolvedValue({ correction_id: 'c1', version: 1, status: 'PENDING_REVIEW', payload_hash: 'a'.repeat(64) })
  const { rerender } = render(<ReviewWorkspace kind="corrections" data={data} roles={['REVIEWER']} onRefresh={vi.fn()} />)
  fireEvent.click(screen.getByText('查看与处理'))
  await screen.findByText(/缺少完整的服务端证据/)
  expect(screen.queryByRole('button', { name: '提交审核决定' })).not.toBeInTheDocument()
  rerender(<ReviewWorkspace kind="corrections" data={{ ...data, telemetryCorrections: [] }} roles={['REVIEWER']} onRefresh={vi.fn()} />)
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})
