import { act, fireEvent, render, screen } from '@testing-library/react'
import FarmUnitGroupMove from './FarmUnitGroupMove'
import { FarmRequestError, type FarmClient } from './api/farm'
const unit = { unit_id: 'pond', station_id: 'base', group_id: 'old', name: '一号塘', version: 2 }
const groups = [{ group_id: 'old', station_id: 'base', name: '一组' }, { group_id: 'new', station_id: 'base', name: '二组' }, { group_id: 'foreign', station_id: 'other', name: '其他基地组' }]
const result = { unit: { ...unit, group_id: 'new', version: 3 }, change: { from_group_id: 'old', to_group_id: 'new' } }
const clientFor = (request: ReturnType<typeof vi.fn>) => ({ request, organizationPath: (company: string, path: string) => `/organizations/${company}${path}` }) as unknown as FarmClient
function fill() { fireEvent.change(screen.getByLabelText('目标管理组'), { target: { value: 'new' } }); fireEvent.change(screen.getByLabelText('调整原因'), { target: { value: '调整分工' } }) }
it('独立换组动作控制入口，只列同基地其他组，保存带原版本及原因', async () => {
 const request = vi.fn().mockResolvedValue(result), client = clientFor(request), moved = vi.fn()
 const page = render(<FarmUnitGroupMove client={client} company="A" unit={unit} groups={groups} allowed={false} />)
 expect(screen.queryByText('调整所属管理组')).not.toBeInTheDocument(); expect(request).not.toHaveBeenCalled()
 page.rerender(<FarmUnitGroupMove client={client} company="A" unit={unit} groups={groups} allowed onMoved={moved} />)
 expect(screen.queryByRole('option', { name: '其他基地组' })).not.toBeInTheDocument(); fill(); fireEvent.click(screen.getByRole('button', { name: '确认调整管理组' }))
 expect(await screen.findByText('所属管理组已调整。')).toBeVisible(); expect(moved).toHaveBeenCalledOnce()
 expect(request.mock.calls[0]).toEqual(['/organizations/A/units/pond/group-moves', 'POST', { client_command_id: expect.any(String), expected_version: 2, group_id: 'new', reason: '调整分工' }])
})
it('结果不确定或缺回执锁住输入，以原UUID原内容重试', async () => {
 const request = vi.fn().mockResolvedValueOnce(null).mockRejectedValueOnce(new FarmRequestError('NETWORK_UNAVAILABLE', '网络中断')).mockResolvedValueOnce(result)
 render(<FarmUnitGroupMove client={clientFor(request)} company="A" unit={unit} groups={groups} allowed />)
 fill(); fireEvent.click(screen.getByRole('button', { name: '确认调整管理组' })); fireEvent.click(await screen.findByRole('button', { name: '用原操作重试调整' }))
 expect(screen.getByLabelText('目标管理组')).toBeDisabled(); await screen.findByText('网络中断'); fireEvent.click(screen.getByRole('button', { name: '用原操作重试调整' }))
 await screen.findByText('所属管理组已调整。'); expect(request.mock.calls[0][2]).toEqual(request.mock.calls[1][2]); expect(request.mock.calls[1][2]).toEqual(request.mock.calls[2][2])
})
it('切公司后丢弃旧保存回包，不覆盖新公司或触发旧刷新', async () => {
 let finish!: (value: typeof result) => void
 const request = vi.fn().mockImplementation(() => new Promise(resolve => { finish = resolve })), client = clientFor(request), moved = vi.fn()
 const page = render(<FarmUnitGroupMove client={client} company="A" unit={unit} groups={groups} allowed onMoved={moved} />)
 fill(); fireEvent.click(screen.getByRole('button', { name: '确认调整管理组' }))
 page.rerender(<FarmUnitGroupMove client={client} company="B" unit={{ ...unit, name: 'B公司塘' }} groups={groups} allowed onMoved={moved} />)
 await act(async () => finish(result)); expect(screen.queryByText('所属管理组已调整。')).not.toBeInTheDocument(); expect(screen.getByLabelText('调整原因')).toHaveValue(''); expect(moved).not.toHaveBeenCalled()
})
it('A到B再回A也不复活先前保存回包', async () => {
 let finish!: (value: typeof result) => void
 const request = vi.fn().mockImplementation(() => new Promise(resolve => { finish = resolve })), client = clientFor(request), moved = vi.fn()
 const page = render(<FarmUnitGroupMove client={client} company="A" unit={unit} groups={groups} allowed onMoved={moved} />)
 fill(); fireEvent.click(screen.getByRole('button', { name: '确认调整管理组' }))
 page.rerender(<FarmUnitGroupMove client={client} company="B" unit={unit} groups={groups} allowed onMoved={moved} />)
 page.rerender(<FarmUnitGroupMove client={client} company="A" unit={unit} groups={groups} allowed onMoved={moved} />)
 await act(async () => finish(result)); expect(screen.queryByText('所属管理组已调整。')).not.toBeInTheDocument(); expect(moved).not.toHaveBeenCalled()
})
it('关闭面板后旧保存回包不触发外部刷新', async () => {
 let finish!: (value: typeof result) => void
 const request = vi.fn().mockImplementation(() => new Promise(resolve => { finish = resolve })), moved = vi.fn()
 const page = render(<FarmUnitGroupMove client={clientFor(request)} company="A" unit={unit} groups={groups} allowed onMoved={moved} />)
 fill(); fireEvent.click(screen.getByRole('button', { name: '确认调整管理组' })); page.unmount()
 await act(async () => finish(result)); expect(moved).not.toHaveBeenCalled()
})
it('版本冲突不覆盖，交回重新读取；空输入不发请求', async () => {
 const request = vi.fn().mockRejectedValue(new FarmRequestError('VERSION_CONFLICT', '旧版本')), refresh = vi.fn()
 render(<FarmUnitGroupMove client={clientFor(request)} company="A" unit={unit} groups={groups} allowed onRefresh={refresh} />)
 fireEvent.click(screen.getByRole('button', { name: '确认调整管理组' })); expect(request).not.toHaveBeenCalled(); fill(); fireEvent.click(screen.getByRole('button', { name: '确认调整管理组' }))
 expect(await screen.findByRole('alert')).toHaveTextContent('你的输入已保留'); expect(screen.getByRole('button', { name: '确认调整管理组' })).toBeDisabled(); fireEvent.click(screen.getByRole('button', { name: '重新读取单元' })); expect(refresh).toHaveBeenCalledOnce()
})

it('停用组标清状态且可选择，换组请求不更改启停状态', async () => {
 const request = vi.fn().mockResolvedValue(result)
 render(<FarmUnitGroupMove client={clientFor(request)} company="A" unit={unit} groups={groups.map(group => group.group_id === 'new' ? { ...group, status: 'INACTIVE' } : group)} allowed />)
 expect(screen.getByRole('option', { name: '二组（停用）' })).toBeInTheDocument(); fill(); fireEvent.click(screen.getByRole('button', { name: '确认调整管理组' }))
 await screen.findByText('所属管理组已调整。'); expect(request.mock.calls[0][2]).not.toHaveProperty('status')
})
