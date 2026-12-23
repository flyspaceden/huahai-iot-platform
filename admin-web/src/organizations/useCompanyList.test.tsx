import { fireEvent, render, screen } from '@testing-library/react'
import { adminApi } from '../api'
import { AdminRequestError } from '../api/http'
import { useCompanyList } from './useCompanyList'

vi.mock('../api', () => ({ adminApi: { mode: 'api', read: vi.fn() } }))
const row = { organization_id: 'o1', name: '甲公司', version: 1, status: 'ACTIVE', management_summary: { permission_owners: [{ user_id: 'u1', display_name: '负责人甲', identity_kind: 'WECHAT' }], active_member_count: 3, station_count: 2, public_join_enabled: true } }

function Probe({ enabled = true, frame = 'a' }: { enabled?: boolean; frame?: string }) {
  const list = useCompanyList(enabled, 'same', frame)
  return <><span>{list.denied ? '无权读取' : list.items?.[0]?.management_summary.permission_owners[0]?.display_name ?? '没有名单'}</span>{list.error && <p role="alert">{list.error}</p>}<button onClick={list.reload}>重读</button></>
}
afterEach(() => vi.restoreAllMocks())

it('读过名单后变成没有权限：已显示的收回；取消管理资格、权限换了，旧名单立即不见', async () => {
  let deny = false
  vi.spyOn(adminApi, 'read').mockImplementation(async () => {
    if (deny) throw new AdminRequestError('FORBIDDEN', undefined, '无权限', 403)
    return { items: [row], next_cursor: null, has_more: false } as never
  })
  const { rerender } = render(<Probe />)
  await screen.findByText('负责人甲')
  rerender(<Probe enabled={false} />)
  expect(screen.queryByText('负责人甲')).not.toBeInTheDocument()
  rerender(<Probe />)
  await screen.findByText('负责人甲')
  rerender(<Probe frame="b" />)
  expect(screen.queryByText('负责人甲')).not.toBeInTheDocument()
  await screen.findByText('负责人甲')
  deny = true
  fireEvent.click(screen.getByRole('button', { name: '重读' }))
  await screen.findByText('无权读取')
  expect(screen.queryByText('负责人甲')).not.toBeInTheDocument()
})

it('缺字段的公司当作没读到，不拿半份名单当全部', async () => {
  vi.spyOn(adminApi, 'read').mockResolvedValue({ items: [row, { ...row, organization_id: 'o2', management_summary: null }], next_cursor: null, has_more: false } as never)
  render(<Probe />)
  await screen.findByRole('alert')
  expect(screen.getByText('没有名单')).toBeInTheDocument()
})
