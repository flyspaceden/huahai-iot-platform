import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { ListFrame, Table, compareValues, forgetListPlaces, timeRange, useListView, useServerList, type ServerQuery, type TableColumn } from './index'

interface Row { id: string; name: string; base: string; kg: number | null }
const rows: Row[] = Array.from({ length: 45 }, (_, index) => ({ id: `r${index + 1}`, name: `${index + 1}号塘`, base: index % 3 ? '东区' : '西区', kg: index === 0 ? null : index }))
const columns: TableColumn<Row>[] = [{ key: 'name', title: '塘' }, { key: 'base', title: '基地' }, { key: 'kg', title: '公斤', align: 'right' }]

function Local({ data = rows, scope = 'a', brought }: { data?: Row[]; scope?: string; brought?: string }) {
  const list = useListView(data, {
    id: 'test.local', scope, initial: brought ? { filters: { base: brought } } : undefined, text: row => [row.name, row.base],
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

  it('从别处带着条件点进来的，离开后不带给下一次打开；自己改过的才记', () => {
    render(<Local brought="西区" />).unmount()
    const plain = render(<Local />)
    expect(screen.getByLabelText('基地')).toHaveValue('')
    plain.unmount()
    const changed = render(<Local brought="西区" />)
    fireEvent.change(screen.getByLabelText('基地'), { target: { value: '东区' } })
    changed.unmount()
    render(<Local />)
    expect(screen.getByLabelText('基地')).toHaveValue('东区')
  })

  it('退出登录或换人后，上一个人搜了什么、翻到第几页都不留；还没关掉的列表也不会再写回来', () => {
    const open = render(<Local />)
    fireEvent.change(screen.getByLabelText('搜索塘'), { target: { value: '1号塘' } })
    forgetListPlaces()
    open.unmount()
    render(<Local />)
    expect(screen.getByLabelText('搜索塘')).toHaveValue('')
  })

  it('列表放在别的表单里：跳转、搜索框里按回车，都不会把外面的表单交出去', () => {
    const submit = vi.fn(event => event.preventDefault())
    const many = Array.from({ length: 160 }, (_, index) => ({ ...rows[0], id: `m${index}`, name: `${index + 1}号塘` }))
    render(<form onSubmit={submit}><Local data={many} scope="form" /></form>)
    const jump = screen.getByLabelText(/跳到第几页/)
    fireEvent.change(jump, { target: { value: '3' } })
    fireEvent.click(screen.getByRole('button', { name: '跳转' }))
    expect(names()[0]).toBe('41号塘')
    fireEvent.change(jump, { target: { value: '5' } })
    expect(fireEvent.keyDown(jump, { key: 'Enter' })).toBe(false)
    expect(names()[0]).toBe('81号塘')
    expect(fireEvent.keyDown(screen.getByLabelText('搜索塘'), { key: 'Enter' })).toBe(false)
    expect(submit).not.toHaveBeenCalled()
  })

  it('每一行都是同一项的筛选不摆出来；有一行不是就摆', () => {
    const view = render(<Local data={rows.map(row => ({ ...row, base: '东区' }))} />)
    expect(screen.queryByLabelText('基地')).not.toBeInTheDocument()
    view.rerender(<Local data={rows.map((row, index) => ({ ...row, base: index ? '东区' : '' }))} />)
    fireEvent.change(screen.getByLabelText('基地'), { target: { value: '东区' } })
    // 正在筛的那一项一直在，随时能改回来
    view.rerender(<Local data={rows.map(row => ({ ...row, base: '东区' }))} />)
    expect(screen.getByLabelText('基地')).toHaveValue('东区')
  })

  it('手机上没选过条数时一页 10 条；下拉多时有“筛选”按钮，写着选了几项', () => {
    const wide = window.innerWidth
    window.innerWidth = 390
    try {
      function Many() {
        const list = useListView(rows, { id: 'test.phone', filters: { base: { all: '全部基地', of: row => row.base }, kg: { all: '全部公斤', of: row => String(row.kg ?? '无') }, name: { all: '全部塘', of: row => row.name } } })
        return <ListFrame list={list} label="塘"><Table label="塘列表" columns={columns} rows={list.rows} rowKey="id" list={list} /></ListFrame>
      }
      render(<Many />)
      expect(names()).toHaveLength(10)
      const more = screen.getByRole('button', { name: '筛选' })
      expect(more).toHaveAttribute('aria-expanded', 'false')
      fireEvent.click(more)
      fireEvent.change(screen.getByLabelText('基地'), { target: { value: '西区' } })
      expect(screen.getByRole('button', { name: /^筛选\s*1$/ })).toHaveAttribute('aria-expanded', 'true')
    } finally { window.innerWidth = wide }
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
  function Remote({ load, cursorOnly, every }: { load: (query: ServerQuery) => Promise<{ items: Row[]; total?: number; next_cursor?: string | null }>; cursorOnly?: boolean; every?: number }) {
    const list = useServerList({ id: 'test.remote', load, cursorOnly, every, filters: { base: { all: '全部基地', options: [{ value: '东区', label: '东区' }] } }, sorts: { kg: { label: '公斤' } } })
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

  it('自动刷新：偶尔没读到不动眼前的内容；没有权限了马上收起来', async () => {
    vi.useFakeTimers()
    try {
      const load = vi.fn(async (_query: ServerQuery) => page(0))
      render(<Remote load={load} every={1000} />)
      await act(async () => { await vi.advanceTimersByTimeAsync(0) })
      load.mockRejectedValueOnce(new Error('网络中断'))
      await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
      expect(names()[0]).toBe('1号塘')
      load.mockRejectedValueOnce(Object.assign(new Error('没有查看权限'), { status: 403 }))
      await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
      expect(screen.getByRole('alert')).toHaveTextContent('没有查看权限')
      expect(screen.queryByText('1号塘')).not.toBeInTheDocument()
    } finally { vi.useRealTimers() }
  })

  it('这一页的行都看不到时照样停在这一页；后面几条被处理掉、这一页没了才退回最后一页', async () => {
    let total = 45, last = [] as Row[]
    const load = vi.fn(async ({ offset }: ServerQuery) => ({ items: offset === 40 ? last : rows.slice(offset, offset + 20), total }))
    render(<Remote load={load} />)
    await waitFor(() => expect(names()[0]).toBe('1号塘'))
    fireEvent.click(screen.getByRole('button', { name: '第 3 页' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '第 3 页' })).toHaveAttribute('aria-current', 'page'))
    await waitFor(() => expect(load.mock.calls.at(-1)![0].offset).toBe(40))
    expect(load.mock.calls.some(([query]) => query.offset === 20)).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: '第 2 页' }))
    await waitFor(() => expect(names()[0]).toBe('21号塘'))
    total = 38; last = []
    fireEvent.click(screen.getByRole('button', { name: '第 3 页' }))
    await waitFor(() => expect(screen.queryByRole('button', { name: '第 3 页' })).not.toBeInTheDocument())
    expect(screen.getByRole('button', { name: '第 2 页' })).toHaveAttribute('aria-current', 'page')
  })

  it('塘口跟着基地走：选了基地只列这个基地的；换到别的基地，原来选的塘口不再算数', async () => {
    const ponds: Record<string, string[]> = { 东区: ['1号塘', '2号塘'], 西区: ['3号塘'] }
    const load = vi.fn(async (_: ServerQuery) => page(0))
    function Places() {
      const list = useServerList({ id: 'test.places', load, filters: { base: { all: '全部基地', options: Object.keys(ponds).map(value => ({ value, label: value })) }, pond: { all: '全部塘口', options: ({ base }) => (ponds[base] ?? Object.values(ponds).flat()).map(value => ({ value, label: value })) } } })
      return <ListFrame list={list} label="塘"><Table label="塘列表" columns={columns} rows={list.rows} rowKey="id" list={list} /></ListFrame>
    }
    render(<Places />)
    await screen.findByText('1号塘', { selector: 'td *, td' })
    const choices = () => within(screen.getByLabelText('塘口')).getAllByRole('option').map(option => option.textContent)
    expect(choices()).toEqual(['全部塘口', '1号塘', '2号塘', '3号塘'])
    fireEvent.change(screen.getByLabelText('基地'), { target: { value: '东区' } })
    fireEvent.change(screen.getByLabelText('塘口'), { target: { value: '2号塘' } })
    await waitFor(() => expect(load.mock.calls.at(-1)![0].filters).toEqual({ base: '东区', pond: '2号塘' }))
    fireEvent.change(screen.getByLabelText('基地'), { target: { value: '西区' } })
    await waitFor(() => expect(load.mock.calls.at(-1)![0].filters).toEqual({ base: '西区', pond: '' }))
    expect(choices()).toEqual(['全部塘口', '3号塘'])
    expect(screen.getByLabelText('塘口')).toHaveValue('')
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

it('名字里的数字按大小排，中文数字也认得；不是编号的“三角塘”照原样', () => {
  const order = (names: string[]) => [...names].sort((a, b) => compareValues(a, b, 'asc'))
  expect(order(['东湾十组', '东湾二组', '东湾一组', '东湾二十一组', '东湾十二组'])).toEqual(['东湾一组', '东湾二组', '东湾十组', '东湾十二组', '东湾二十一组'])
  expect(order(['10号塘', '三号塘', '2号塘'])).toEqual(['2号塘', '三号塘', '10号塘']); expect(order(['三角塘', '1号塘'])).toEqual(['1号塘', '三角塘'])
})
