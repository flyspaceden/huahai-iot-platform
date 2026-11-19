import { render, screen, within } from '@testing-library/react'
import { AdvicePage, IngressPage } from './GovernancePages'

const { adminApi } = vi.hoisted(() => ({ adminApi: { mode: 'api', readPage: vi.fn() } }))
vi.mock('./api', () => ({ adminApi }))

it('接入消息：刷新与分页在标题下方，接收时间显示为短格式（完整时间悬停可看）', async () => {
  adminApi.readPage.mockResolvedValue({ data: [{ message_id: 'm-1', station_id: 'st-1', gateway_code: 'GW-1', received_at: '2026-11-20T02:57:59.141244+08:00', outcome: 'ACCEPTED', reason_code: 'OK', source_type: 'DEVICE' }], nextCursor: null })
  render(<IngressPage stationId="st-1" messages={[]} onDetail={vi.fn()} />)
  const heading = screen.getByRole('heading', { level: 1, name: '接入消息与拒绝' })
  const refresh = screen.getByRole('button', { name: '刷新消息' })
  // 标题在前、刷新/分页在后（文档顺序）
  expect(heading.compareDocumentPosition(refresh) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  expect(within(screen.getByRole('group', { name: '接入消息分页' })).getByRole('button', { name: '下一页' })).toBeInTheDocument()
  const time = await screen.findByTitle('2026-11-20T02:57:59.141244+08:00')
  expect(time.textContent).toMatch(/^(2026-)?11-20 02:57:59$/)
})

it('建议审核“有效期”与其他表格同为短时间格式（完整时间悬停可看）', () => {
  render(<AdvicePage roles={['REVIEWER']} onDetail={vi.fn()} advice={[{ id: 'adv-1', title: '增氧建议', stationCode: 'S1', generatedBy: 'AI', validUntil: '2026-11-21T08:00:00+08:00', reviewStatus: 'PENDING_REVIEW', source: 'AI_DERIVED', evidence: [] } as never]} />)
  const cell = screen.getByTitle('2026-11-21T08:00:00+08:00')
  expect(cell.textContent).toMatch(/^(2026-)?11-21 08:00:00$/)
})
