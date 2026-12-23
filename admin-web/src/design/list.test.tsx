import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { ListFrame, Table, timeRange, useListView, useServerList, type ServerQuery, type TableColumn } from './index'

interface Row { id: string; name: string; base: string; kg: number | null }
const rows: Row[] = Array.from({ length: 45 }, (_, index) => ({ id: `r${index + 1}`, name: `${index + 1}号塘`, base: index % 3 ? '东区' : '西区', kg: index === 0 ? null : index }))
const columns: TableColumn<Row>[] = [{ key: 'name', title: '塘' }, { key: 'base', title: '基地' }, { key: 'kg', title: '公斤', align: 'right' }]

function Local({ data = rows, scope = 'a' }: { data?: Row[]; scope?: string }) {
  const list = useListView(data, {
    id: 'test.local', scope, text: row => [row.name, row.base],
    filters: { base: { all: '全部基地', of: row => row.base } },
    sorts: { name: { label: '塘', of: row => row.name }, kg: { label: '公斤', of: row => row.kg, first: 'desc' } },
  })
  return <ListFrame list={list} label="塘" unit="口" search="塘名"><Table label="塘列表" columns={columns} rows={list.rows} rowKey="id" list={list} /></ListFrame>
}
const names = () => screen.getAllByRole('row').slice(1).map(row => within(row).getAllByRole('cell')[0].textContent)

describe('网页里分页的列表', () => {
  it('翻页、改每页条数、搜索、筛选、点表头排序，条件改了回到第一页', () => {
    render(<Local />)
    expect(names()).toHaveLength(20)
    fireEvent.click(screen.getByRole('button', { name: '下一页' }))
    expect(names()[0]).toBe('21号塘')
    // 改成每页 10 条：刚才这一页的第一条还在眼前
    fireEvent.click(screen.getByRole('radio', { name: '10' }))
    expect(names()[0]).toBe('21号塘')
    expect(screen.getByRole('button', { name: '第 3 页' })).toHaveAttribute('aria-current', 'page')

    const header = screen.getByRole('columnheader', { name: '公斤' })
    fireEvent.click(within(header).getByRole('button'))
    expect(header).toHaveAttribute('aria-sort', 'descending')
    expect(names()[0]).toBe('45号塘')
    fireEvent.click(within(header).getByRole('button'))
    // 从小到大：没有数的仍排在最后，不冒到最前面
    expect(names()[0]).toBe('2号塘')

    fireEvent.change(screen.getByLabelText('基地'), { target: { value: '西区' } })
    expect(screen.getByRole('status')).toHaveTextContent('15 / 45 口')
    fireEvent.change(screen.getByLabelText('搜索塘'), { target: { value: '没有这口' } })
    expect(screen.getByText('没有符合条件的塘')).toBeInTheDocument()
    fireEvent.click(screen.getAllByRole('button', { name: '清空筛选' })[0])
    expect(names()).toHaveLength(10)
  })

  it('打了星号的手机号：输入完整号码、后四位都找得到，看不见的几位不拿来对', () => {
    const phones = Array.from({ length: 12 }, (_, index) => ({ ...rows[index], base: `139****00${10 + index}` }))
    render(<Local data={phones} />)
    const search = (value: string) => fireEvent.change(screen.getByLabelText('搜索塘'), { target: { value } })
    search('13912340013')
    expect(names()).toEqual(['4号塘'])
    search('0015')
    expect(names()).toEqual(['6号塘'])
    search('13812340013')
    expect(screen.getByText('没有符合条件的塘')).toBeInTheDocument()
  })

  it('离开再回来接着原来的条件和页码；换公司从头开始；几条数据时不摆工具条和翻页条', () => {
    const first = render(<Local />)
    fireEvent.change(screen.getByLabelText('基地'), { target: { value: '东区' } })
    fireEvent.click(screen.getByRole('button', { name: '下一页' }))
    first.unmount()
    const back = render(<Local />)
    expect(screen.getByLabelText('基地')).toHaveValue('东区')
    expect(screen.getByRole('button', { name: '第 2 页' })).toHaveAttribute('aria-current', 'page')
    back.rerender(<Local scope="b" />)
    expect(screen.getByLabelText('基地')).toHaveValue('')
    expect(names()[0]).toBe('1号塘')
    back.rerender(<Local scope="c" data={rows.slice(0, 3)} />)
    expect(screen.queryByRole('group', { name: '塘筛选' })).not.toBeInTheDocument()
    expect(screen.queryByRole('navigation')).not.toBeInTheDocument()
  })

  it('近 7 天从六天前的零点（北京时间）算起，自选日期包含最后一天', () => {
    const now = Date.parse('2026-12-23T01:00:00+08:00')
    expect(new Date(timeRange('7d', now).from!).toISOString()).toBe('2026-12-16T16:00:00.000Z')
    expect(timeRange('2026-12-01~2026-12-02', now)).toEqual({ from: Date.parse('2026-12-01T00:00:00+08:00'), to: Date.parse('2026-12-03T00:00:00+08:00') })
    expect(timeRange('', now)).toEqual({})
  })
})

describe('接口分页的列表', () => {
  const page = (offset: number, total = 45) => ({ items: rows.slice(offset, offset + 20), total })
  function Remote({ load, cursorOnly }: { load: (query: ServerQuery) => Promise<{ items: Row[]; total?: number; next_cursor?: string | null }>; cursorOnly?: boolean }) {
    const list = useServerList({ id: 'test.remote', load, cursorOnly, filters: { base: { all: '全部基地', options: [{ value: '东区', label: '东区' }] } }, sorts: { kg: { label: '公斤' } } })
    return <ListFrame list={list} label="塘" search="塘名"><Table label="塘列表" columns={columns} rows={list.rows} rowKey="id" list={list} /></ListFrame>
  }

  it('翻页时旧的行先留着，晚到的旧结果不会盖住新的；没读出来可以重试', async () => {
    const waiting: Array<{ query: ServerQuery; done: (value: ReturnType<typeof page>) => void; fail: (error: Error) => void }> = []
    const load = vi.fn((query: ServerQuery) => new Promise<ReturnType<typeof page>>((done, fail) => { waiting.push({ query, done, fail }) }))
    render(<Remote load={load} />)
    expect(screen.getByText('正在读取塘…')).toBeInTheDocument()
    await act(async () => waiting.at(-1)!.done(page(0)))
    expect(names()[0]).toBe('1号塘')

    fireEvent.click(screen.getByRole('button', { name: '下一页' }))
    expect(names()[0]).toBe('1号塘')
    const second = waiting.at(-1)!
    expect(second.query).toMatchObject({ offset: 20, limit: 20 })
    fireEvent.change(screen.getByLabelText('基地'), { target: { value: '东区' } })
    const filtered = waiting.at(-1)!
    expect(filtered.query).toMatchObject({ offset: 0, filters: { base: '东区' } })
    await act(async () => filtered.done({ items: rows.slice(40, 42), total: 2 }))
    await act(async () => second.done(page(20)))
    expect(names()).toEqual(['41号塘', '42号塘'])

    fireEvent.change(screen.getByLabelText('基地'), { target: { value: '' } })
    await act(async () => waiting.at(-1)!.fail(new Error('网络中断')))
    expect(screen.getByRole('alert')).toHaveTextContent('网络中断')
    fireEvent.click(screen.getByRole('button', { name: '重试' }))
    await act(async () => waiting.at(-1)!.done(page(0)))
    expect(names()[0]).toBe('1号塘')
  })

  it('只有游标的接口：往后翻带上一页给的游标，往回翻用走过的', async () => {
    const load = vi.fn(async ({ cursor }: ServerQuery) => cursor === 'c2' ? { items: rows.slice(20, 40), next_cursor: null } : { items: rows.slice(0, 20), next_cursor: 'c2' })
    render(<Remote load={load} cursorOnly />)
    await waitFor(() => expect(names()[0]).toBe('1号塘'))
    fireEvent.click(screen.getByRole('button', { name: '下一页' }))
    await waitFor(() => expect(names()[0]).toBe('21号塘'))
    expect(screen.getByRole('button', { name: '下一页' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '上一页' }))
    await waitFor(() => expect(names()[0]).toBe('1号塘'))
    expect(load.mock.calls.at(-1)![0].cursor).toBeUndefined()
  })
})
