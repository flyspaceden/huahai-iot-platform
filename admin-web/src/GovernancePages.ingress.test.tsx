import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { AdvicePage, IngressPage, InspectionPage } from './GovernancePages'

const { adminApi } = vi.hoisted(() => ({ adminApi: { mode: 'api', readPage: vi.fn() } }))
vi.mock('./api', () => ({ adminApi }))

it('接入消息：刷新在标题下方，按结果筛交给接口，接收时间显示为短格式（完整时间悬停可看）', async () => {
  adminApi.readPage.mockResolvedValue({ data: [{ message_id: 'm-1', station_id: 'st-1', gateway_code: 'GW-1', received_at: '2026-11-20T02:57:59.141244+08:00', outcome: 'ACCEPTED', reason_code: 'OK', source_type: 'DEVICE' }], nextCursor: null })
  render(<IngressPage stationId="st-1" messages={[]} onDetail={vi.fn()} />)
  const heading = screen.getByRole('heading', { level: 1, name: '接入消息与拒绝' })
  const refresh = screen.getByRole('button', { name: '刷新消息' })
  // 标题在前、刷新在后（文档顺序）
  expect(heading.compareDocumentPosition(refresh) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  const time = await screen.findByTitle('2026-11-20T02:57:59.141244+08:00')
  expect(time.textContent).toMatch(/^(2026-)?11-20 02:57:59$/)
  fireEvent.change(screen.getByLabelText('结果'), { target: { value: 'REJECTED' } })
  await waitFor(() => expect(adminApi.readPage).toHaveBeenLastCalledWith('/ingest/messages?station_id=st-1&limit=20&status=REJECTED', expect.anything()))
  // 没有访问权时旧消息收起来
  adminApi.readPage.mockRejectedValue({ status: 403, reasonCode: 'SCOPE_FORBIDDEN' })
  fireEvent.click(screen.getByRole('button', { name: '刷新消息' }))
  expect(await screen.findByText('没有读出来')).toBeInTheDocument()
  expect(screen.queryByTitle('2026-11-20T02:57:59.141244+08:00')).not.toBeInTheDocument()
})

it('建议审核“有效期”与其他表格同为短时间格式（完整时间悬停可看）', () => {
  render(<AdvicePage roles={['REVIEWER']} onDetail={vi.fn()} advice={[{ id: 'adv-1', title: '增氧建议', stationCode: 'S1', generatedBy: 'AI', validUntil: '2026-11-21T08:00:00+08:00', reviewStatus: 'PENDING_REVIEW', source: 'AI_DERIVED', evidence: [] } as never]} />)
  const cell = screen.getByTitle('2026-11-21T08:00:00+08:00')
  expect(cell.textContent).toMatch(/^(2026-)?11-21 08:00:00$/)
})

it('检测档案：最新建档的在前，每页 20 份，可筛状态', () => {
  const records = Array.from({ length: 25 }, (_, i) => ({ id: `ins-${i}`, stationCode: 'S1', batchId: 'B1', item: '水质检测', status: i === 2 ? '未通过' : '待复核', attachment: '', quarantine: '扫描通过', source: 'LAB', createdAt: `2026-11-${String(i + 1).padStart(2, '0')}T08:00:00+08:00` }))
  render(<InspectionPage records={records as never} roles={['VIEWER']} onDetail={vi.fn()} />)
  const times = () => screen.getAllByTitle(/^2026-11-/).map(node => node.title.slice(8, 10))
  expect(times()).toHaveLength(20)
  expect(times()[0]).toBe('25')
  fireEvent.change(screen.getByLabelText('状态'), { target: { value: '未通过' } })
  expect(times()).toEqual(['03'])
})
