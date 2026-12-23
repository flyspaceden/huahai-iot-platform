import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { FarmClient } from './api/farm'
import { Discrepancies, FarmEvents, FarmStructure, MaterialDestinations } from './FarmLists'
import type { FarmBootstrap, FarmResource } from './farmTypes'

const units = Array.from({ length: 25 }, (_, index) => ({ unit_id: 'u' + (index + 1), name: index + 1 + ' 号塘', unit_type: 'POND', status: 'ACTIVE', station_id: 's', group_id: index < 3 ? 'g1' : 'g2' }))
const boot = { organization: { organization_id: 'A', name: '甲公司' }, member: { user_id: 'me' }, stations: [{ station_id: 's', name: '一基地' }], groups: [{ group_id: 'g1', station_id: 's', name: '一组' }, { group_id: 'g2', station_id: 's', name: '二组' }], units, species: [], warehouses: [], feed_products: [], feed_lots: [] } as unknown as FarmBootstrap
const names = new Map(units.map(unit => [unit.unit_id, unit.name])); names.set('g1', '一组'); names.set('g2', '二组'); names.set('s', '一基地')
function setup(answer: (query: URLSearchParams) => unknown) {
  const queries: URLSearchParams[] = []
  const request = vi.fn(async (path: string) => { const query = new URLSearchParams(path.split('?')[1]); queries.push(query); return answer(query) })
  const client = { request, organizationPath: (company: string, path: string) => `/organizations/${company}${path}` } as unknown as FarmClient
  return { queries, props: { client, data: boot, names, onOpen: vi.fn() } }
}

it('作业：一行写清做了什么、哪口塘、多少、什么时候；换页、筛选都交给接口，刷新后还在这一页', async () => {
  const row: FarmResource = { record_id: 'r', event_type: 'MORTALITY', unit_id: 'u1', unit_name: '1 号塘', count: '12.000', weight_kg: '3.500', occurred_at: '2026-12-20T02:05:00Z', effect_status: 'POSTED', review_status: 'PENDING' }
  const { queries, props } = setup(() => ({ items: [row, { ...row, record_id: 'f', event_type: 'FEED', count: null, weight_kg: null, feed_kg: '40.000', effect_status: 'VOIDED' }], total: 45, has_more: true }))
  const { rerender } = render(<FarmEvents {...props} refresh={0} />)
  const [, first, second] = within(await screen.findByRole('table', { name: '逐次作业' })).getAllByRole('row')
  for (const text of ['2026-12-20 10:05', '死亡', '1 号塘', '12 尾 · 3.5 公斤', '待复核']) expect(first).toHaveTextContent(text)
  for (const text of ['40 公斤', '已撤销']) expect(second).toHaveTextContent(text)
  expect(queries[0].get('sort')).toBe('-occurred_at')
  fireEvent.click(screen.getByRole('button', { name: '下一页' }))
  await waitFor(() => expect(queries.at(-1)?.get('offset')).toBe('20'))
  const before = queries.length
  rerender(<FarmEvents {...props} refresh={1} />)
  await waitFor(() => expect(queries.length).toBeGreaterThan(before)); expect(queries.at(-1)?.get('offset')).toBe('20')
  const state = screen.getByLabelText('状态')
  // 撤销了的不在这张列表里，不能给一个筛出来永远是空的选项
  expect(within(state).getAllByRole('option').map(option => option.textContent)).toEqual(['全部状态', '待复核', '需更正', '复核无误', '已生效'])
  fireEvent.change(state, { target: { value: 'PENDING' } })
  await waitFor(() => expect(queries.at(-1)?.get('review_status')).toBe('PENDING')); expect(queries.at(-1)?.get('offset')).toBe('0')
})

it('差异一打开只看没解决的，能切到全部；领用去向能只看用超了的，并说明有几条不能看', async () => {
  const wrong = setup(() => ({ items: [], total: 0, has_more: false }))
  const { unmount } = render(<Discrepancies {...wrong.props} refresh={0} />)
  expect(await screen.findByText('没有要解决的差异')).toBeVisible(); expect(wrong.queries[0].get('status')).toBe('OPEN')
  fireEvent.click(within(screen.getByRole('radiogroup', { name: '状态' })).getByRole('radio', { name: /全部/ }))
  await waitFor(() => expect(wrong.queries.at(-1)?.has('status')).toBe(false))
  unmount()
  const feed = setup(() => ({ items: [{ issue_line_id: 'i', unit_id: 'u2', issued_kg: '100', used_kg: '120', returned_kg: '0', unused_kg: '-20', unallocated_kg: null, occurred_at: '2026-12-20T02:05:00Z' }], total: 8, withheld: 2, has_more: false }))
  render(<MaterialDestinations {...feed.props} refresh={0} />)
  expect(await screen.findByRole('cell', { name: '-20' })).toBeVisible(); expect(screen.getByText(/另有 2 条牵涉你没有权限查看的塘/)).toBeVisible()
  fireEvent.click(screen.getByRole('radio', { name: '用超了的' }))
  await waitFor(() => expect(feed.queries.at(-1)?.get('unused')).toBe('over'))
})

it('结构：点一个管理组，右边只列这一组的塘；再点一次回到全部；其余操作在“更多”里', () => {
  const bind = vi.fn()
  render(<FarmStructure data={boot} names={names} tools={null} stationActions={() => []} groupActions={() => []} unitActions={() => [{ label: '调整管理组', onSelect: vi.fn() }, { label: '测点绑定', onSelect: bind }]} onOpen={vi.fn()} />)
  const rows = () => within(screen.getByRole('list', { name: '生产单元' })).getAllByRole('listitem').length
  expect(rows()).toBe(20)
  const group = screen.getByRole('button', { name: '一组（3）' })
  fireEvent.click(group); expect(rows()).toBe(3)
  fireEvent.click(group); expect(rows()).toBe(20)
  fireEvent.click(screen.getAllByRole('button', { name: /^更多：/ })[0]); fireEvent.click(screen.getByRole('menuitem', { name: '测点绑定' }))
  expect(bind).toHaveBeenCalledOnce()
})
