import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import FarmUnitRegistry from './FarmUnitRegistry'
import { FarmRequestError, type FarmClient } from './api/farm'
import { useState } from 'react'

const unit = { unit_id: 'pond-a', station_id: 'base', group_id: 'group', unit_type: 'POND', code: '0034', name: '0034号塘', area_value: '24.000' as string | null, area_unit: '亩' as string | null, status: 'ACTIVE', version: 1 }
const permissions = ['structure.unit.read', 'structure.unit.create', 'structure.unit.update']
// 超过 5 口塘才出现搜索和筛选
const others = Array.from({ length: 5 }, (_, index) => ({ ...unit, unit_id: 'more-' + index, code: '1' + index, name: '1' + index + '号塘' }))
function fixture(custom?: (path: string, method: string, body?: Record<string, unknown>) => unknown, original = unit) {
  const request = vi.fn().mockImplementation(async (path: string, method = 'GET', body?: Record<string, unknown>) => {
    const value = custom?.(path, method, body); if (value !== undefined) return value
    if (path.endsWith('/pond-maps/options')) return { stations: [{ station_id: 'base', name: '青禾基地' }], groups: [{ group_id: 'group', station_id: 'base', name: '一组' }] }
    if (path.endsWith('/units?limit=200')) return { items: [original, { ...original, unit_id: 'coop', unit_type: 'COOP', name: '鸡舍' }], has_more: false, next_cursor: null }
    if (path.endsWith('/units/pond-a') && method === 'GET') return original
    if (path.endsWith('/profile-history')) return { items: [], has_more: false, next_cursor: null }
    throw new Error('unexpected ' + path)
  })
  return { request, client: { request, organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient }
}
async function open() { fireEvent.click(await screen.findByRole('button', { name: '0034 青禾基地 / 一组 24.000 亩 在用' })); await screen.findByRole('heading', { name: '0034 · 在用' }) }
const change = (name: string, value: string) => fireEvent.change(screen.getByLabelText(name), { target: { value } })

it.each(['bad', '0', '-1', '1.2345', '1234567890123'])('面积%s在当前字段提示既有格式要求，保留草稿且不提交', async area => {
  const h = fixture((_, method) => { if (method === 'PATCH') throw new FarmRequestError('VALIDATION_FAILED', '请求字段不符合契约', 422) })
  render(<FarmUnitRegistry client={h.client} company="A" permissions={permissions} />); await open()
  change('塘面积', area); change('塘档案修改原因', '核对面积')
  fireEvent.click(screen.getByRole('button', { name: '保存塘档案' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('面积须大于0，最多12位整数、3位小数。')
  expect(screen.getByLabelText('塘面积')).toHaveValue(area)
  expect(screen.getByLabelText('塘面积')).toHaveFocus()
  expect(h.request.mock.calls.some(([, method]) => method === 'PATCH')).toBe(false)
})
it('新建塘沿用同一面积校验，不以通用契约错误代替字段提示', async () => {
  const h = fixture(); render(<FarmUnitRegistry client={h.client} company="A" permissions={permissions} />)
  await waitFor(() => expect(screen.getByRole('button', { name: '新增塘' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: '新增塘' }))
  change('塘号', '0009'); change('塘面积', 'bad'); change('塘面积单位', '亩'); change('塘所属管理组', 'group')
  fireEvent.click(screen.getByRole('button', { name: '确认新增塘' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('面积须大于0，最多12位整数、3位小数。')
  expect(h.request.mock.calls.some(([, method]) => method === 'POST')).toBe(false)
})

it.each(['', '0009'])('新增塘输入为%s时都能取消，不发送建档请求', async code => {
  const h = fixture()
  render(<FarmUnitRegistry client={h.client} company="A" permissions={['structure.unit.create']} />)
  await waitFor(() => expect(screen.getByRole('button', { name: '新增塘' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: '新增塘' }))
  if (code) change('塘号', code)
  fireEvent.click(screen.getByRole('button', { name: '取消新增塘' }))
  expect(screen.queryByLabelText('塘号')).not.toBeInTheDocument()
  expect(screen.getByText('未保存的修改已放弃。')).toBeVisible()
  expect(h.request.mock.calls.some(([, method]) => method && method !== 'GET')).toBe(false)
})

function Workspace({ client }: { client: FarmClient }) {
  const [pending, setPending] = useState(false)
  return <><button disabled={pending}>切换工作区</button><FarmUnitRegistry client={client} company="A" permissions={permissions} onPendingChange={setPending} /></>
}
it('明确保存未变化档案后清空无效原因和旧校验错误，恢复切页且不新增修订', async () => {
  const h = fixture(); render(<Workspace client={h.client} />); await open()
  change('塘面积', 'bad'); change('塘档案修改原因', '核对后没有改动')
  fireEvent.click(screen.getByRole('button', { name: '保存塘档案' }))
  await screen.findByRole('alert')
  change('塘面积', '24.000')
  fireEvent.click(screen.getByRole('button', { name: '保存塘档案' }))
  expect(screen.getByText('档案内容没有变化。')).toBeVisible()
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  expect(screen.getByLabelText('塘档案修改原因')).toHaveValue('')
  expect(screen.getByRole('button', { name: '切换工作区' })).toBeEnabled()
  expect(h.request.mock.calls.some(([, method]) => method === 'PATCH')).toBe(false)
})
it('编辑塘档案时通知外层保护草稿，明确放弃后才恢复切页', async () => {
  const h = fixture()
  render(<Workspace client={h.client} />); await open()
  expect(screen.getByRole('button', { name: '切换工作区' })).toBeEnabled()
  change('塘面积', '28')
  expect(screen.getByRole('button', { name: '切换工作区' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '放弃未保存修改' }))
  expect(screen.getByRole('button', { name: '切换工作区' })).toBeEnabled()
  expect(h.request.mock.calls.some(([, method]) => method === 'PATCH')).toBe(false)
})
it('保存结果未知期间保持外层锁定，原操作确认成功后解除', async () => {
  let calls = 0
  const h = fixture((_, method, body) => {
    if (method === 'PATCH') { if (++calls === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '网络中断'); return { ...unit, ...body, version: 2 } }
  })
  render(<Workspace client={h.client} />); await open()
  change('塘面积', '28'); change('塘档案修改原因', '核对面积')
  fireEvent.click(screen.getByRole('button', { name: '保存塘档案' }))
  fireEvent.click(await screen.findByRole('button', { name: '继续确认原请求' }))
  expect(screen.getByRole('button', { name: '切换工作区' })).toBeDisabled()
  await screen.findByText('塘档案已保存。')
  await waitFor(() => expect(screen.getByRole('button', { name: '切换工作区' })).toBeEnabled())
  const writes = h.request.mock.calls.filter(([, method]) => method === 'PATCH')
  expect(writes).toHaveLength(2); expect(writes[0][2]).toEqual(writes[1][2])
})

it('静态只读查看不访问生产，写入口和非塘对象不显示', async () => {
  const h = fixture(); render(<FarmUnitRegistry client={h.client} company="A" permissions={['structure.unit.read']} />); await open()
  expect(screen.queryByRole('button', { name: '新增塘' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '保存塘档案' })).not.toBeInTheDocument()
  expect(screen.getByLabelText('塘号')).toBeDisabled()
  expect(screen.queryByRole('button', { name: /鸡舍/ })).not.toBeInTheDocument()
  expect(h.request.mock.calls.some(([path]) => /workspace|cycles|telemetry/.test(path))).toBe(false)
})
it('独立新增权限选择授权父级并保留前导零', async () => {
  const saved = vi.fn()
  const h = fixture((path, method, body) => path.endsWith('/units') && method === 'POST' ? { ...unit, ...body, unit_id: 'new-pond' } : undefined)
  render(<FarmUnitRegistry client={h.client} company="A" permissions={['structure.unit.create']} onSaved={saved} />)
  await waitFor(() => expect(screen.getByRole('button', { name: '新增塘' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: '新增塘' }))
  change('塘号', '0009'); change('塘面积', '18'); change('塘面积单位', '亩'); change('塘所属管理组', 'group')
  fireEvent.click(screen.getByRole('button', { name: '确认新增塘' }))
  await waitFor(() => expect(h.request).toHaveBeenCalledWith('/organizations/A/units', 'POST', expect.objectContaining({ code: '0009', name: '0009号塘', area_value: '18', area_unit: '亩', unit_type: 'POND', group_id: 'group' })))
  await screen.findByText('塘档案已保存。')
  expect(screen.queryByRole('button', { name: '重新读取档案' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '查看修改历史' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: /0009 青禾基地/ })).toBeDisabled()
  expect(saved).toHaveBeenCalledOnce()
  expect(h.request.mock.calls.some(([path]) => path.includes('/units?'))).toBe(false)
})
it.each(['0009#', '0009＃'])('末尾号标记%s不重复进入默认名称，原塘号仍交服务端核验', async code => {
  const h = fixture((path, method, body) => path.endsWith('/units') && method === 'POST' ? { ...unit, ...body, code: '0009', unit_id: 'new-pond' } : undefined)
  render(<FarmUnitRegistry client={h.client} company="A" permissions={['structure.unit.create']} />)
  await waitFor(() => expect(screen.getByRole('button', { name: '新增塘' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: '新增塘' }))
  change('塘号', code); change('塘面积', '18'); change('塘面积单位', '亩'); change('塘所属管理组', 'group')
  fireEvent.click(screen.getByRole('button', { name: '确认新增塘' }))
  await waitFor(() => expect(h.request).toHaveBeenCalledWith('/organizations/A/units', 'POST', expect.objectContaining({ code, name: '0009号塘' })))
})
it('仅改面积只提交面积配对、原因与版本，不提交其它旧值', async () => {
  const saved = vi.fn()
  const h = fixture((_, method, body) => method === 'PATCH' ? { ...unit, ...body, version: 2 } : undefined)
  render(<FarmUnitRegistry client={h.client} company="A" permissions={permissions} onSaved={saved} />); await open()
  change('塘面积', '28'); change('塘档案修改原因', '核对面积'); fireEvent.click(screen.getByRole('button', { name: '保存塘档案' }))
  await waitFor(() => expect(h.request.mock.calls.some(([, method]) => method === 'PATCH')).toBe(true))
  const body = h.request.mock.calls.find(([, method]) => method === 'PATCH')![2]
  expect(body).toMatchObject({ expected_version: 1, area_value: '28', area_unit: '亩', reason: '核对面积' })
  for (const key of ['code', 'name', 'status']) expect(body).not.toHaveProperty(key)
  await waitFor(() => expect(saved).toHaveBeenCalledOnce())
})
it('409重读仅保留真实dirty字段，不借新CAS覆盖别人改过的编号名称', async () => {
  let gets = 0, patches = 0
  const h = fixture((path, method, body) => {
    if (path.endsWith('/units/pond-a') && method === 'GET') return ++gets === 1 ? unit : { ...unit, code: '0099', name: '已更名塘', version: 2 }
    if (method === 'PATCH') { if (++patches === 1) throw new FarmRequestError('VERSION_CONFLICT', '版本冲突', 409); return { ...unit, code: '0099', name: '已更名塘', ...body, version: 3 } }
  })
  render(<FarmUnitRegistry client={h.client} company="A" permissions={permissions} />); await open()
  change('塘面积', '28'); change('塘档案修改原因', '核对面积'); fireEvent.click(screen.getByRole('button', { name: '保存塘档案' }))
  await screen.findByRole('alert'); fireEvent.click(screen.getByRole('button', { name: '重新读取档案' }))
  await waitFor(() => expect(screen.getByLabelText('塘号')).toHaveValue('0099'))
  expect(screen.getByLabelText('塘名称')).toHaveValue('已更名塘'); expect(screen.getByLabelText('塘面积')).toHaveValue('28')
  fireEvent.click(screen.getByRole('button', { name: '保存塘档案' })); await waitFor(() => expect(patches).toBe(2))
  const body = h.request.mock.calls.filter(([, method]) => method === 'PATCH')[1][2]
  expect(body).toMatchObject({ expected_version: 2, area_value: '28' }); expect(body).not.toHaveProperty('code'); expect(body).not.toHaveProperty('name')
})
it('旧缺面积塘也可status-only停用，保原ID并提供恢复', async () => {
  const saved = vi.fn()
  const original = { ...unit, area_value: null, area_unit: null }
  const h = fixture((_, method, body) => method === 'PATCH' ? { ...original, ...body, version: Number(body!.expected_version) + 1 } : undefined, original)
  render(<FarmUnitRegistry client={h.client} company="A" permissions={permissions} onSaved={saved} />)
  fireEvent.click(await screen.findByRole('button', { name: '0034 青禾基地 / 一组 面积未填写 在用' })); await screen.findByRole('heading', { name: '0034 · 在用' })
  change('塘档案修改原因', '暂停使用'); fireEvent.click(screen.getByRole('button', { name: '停用塘' }))
  expect(await screen.findByRole('button', { name: '恢复塘' })).toBeEnabled()
  const body = h.request.mock.calls.find(([, method]) => method === 'PATCH')![2]
  expect(body).toMatchObject({ expected_version: 1, status: 'INACTIVE' }); expect(body).not.toHaveProperty('area_value'); expect(body).not.toHaveProperty('code')
  expect(screen.getByText('塘已停用，历史与关联保留。')).toBeVisible()
  expect(saved).toHaveBeenCalledOnce()
  change('塘档案修改原因', '恢复使用'); fireEvent.click(screen.getByRole('button', { name: '恢复塘' }))
  await screen.findByText('塘档案已保存。')
  expect(saved).toHaveBeenCalledTimes(2)
})

it.each(['NETWORK_UNAVAILABLE', 'VERSION_CONFLICT', 'SCOPE_FORBIDDEN', 'invalid_receipt'])('保存%s不刷新外层目录', async failure => {
  const saved = vi.fn(), h = fixture((_, method) => {
    if (method !== 'PATCH') return
    if (failure === 'invalid_receipt') return { ...unit, unit_id: 'another-pond' }
    throw new FarmRequestError(failure, '未保存', failure === 'SCOPE_FORBIDDEN' ? 403 : 409)
  })
  render(<FarmUnitRegistry client={h.client} company="A" permissions={permissions} onSaved={saved} />); await open()
  change('塘面积', '28'); change('塘档案修改原因', '核对面积')
  fireEvent.click(screen.getByRole('button', { name: '保存塘档案' }))
  await screen.findByRole('alert')
  expect(saved).not.toHaveBeenCalled()
})

it('切公司后旧保存回包不触发新公司的父目录刷新', async () => {
  let finish!: (value: unknown) => void
  const saved = vi.fn(), h = fixture((_, method) => method === 'PATCH' ? new Promise(resolve => { finish = resolve }) : undefined)
  const view = render(<FarmUnitRegistry client={h.client} company="A" permissions={permissions} onSaved={saved} />); await open()
  change('塘档案修改原因', '暂停使用'); fireEvent.click(screen.getByRole('button', { name: '停用塘' }))
  view.rerender(<FarmUnitRegistry client={h.client} company="B" permissions={permissions} onSaved={saved} />)
  await act(async () => finish({ ...unit, status: 'INACTIVE', version: 2 }))
  expect(saved).not.toHaveBeenCalled()
})
it('读取期间禁写，读取完成后才使用其新版本保存', async () => {
  let done!: (value: unknown) => void, gets = 0
  const h = fixture((path, method, body) => {
    if (path.endsWith('/units/pond-a') && method === 'GET') return ++gets === 1 ? unit : new Promise(resolve => { done = resolve })
    if (method === 'PATCH') return { ...unit, ...body, version: 3 }
  })
  render(<FarmUnitRegistry client={h.client} company="A" permissions={permissions} />); await open()
  fireEvent.click(screen.getByRole('button', { name: '重新读取档案' }))
  expect(screen.getByRole('button', { name: '保存塘档案' })).toBeDisabled(); expect(screen.getByRole('button', { name: '停用塘' })).toBeDisabled()
  await act(async () => done({ ...unit, version: 2 }))
  change('塘面积', '28'); change('塘档案修改原因', '新核对'); fireEvent.click(screen.getByRole('button', { name: '保存塘档案' }))
  await screen.findByText('塘档案已保存。')
  expect(h.request.mock.calls.find(([, method]) => method === 'PATCH')![2]).toMatchObject({ expected_version: 2 })
})
it('网络不明重试相同命令，撤权后清除读副本与所有写入口', async () => {
  let attempts = 0
  const h = fixture((_, method) => { if (method === 'PATCH') { attempts++; throw new FarmRequestError(attempts === 1 ? 'NETWORK_UNAVAILABLE' : 'SCOPE_FORBIDDEN', attempts === 1 ? '网络中断' : '权限已撤销', attempts === 1 ? undefined : 403) } })
  render(<FarmUnitRegistry client={h.client} company="A" permissions={permissions} />); await open()
  change('塘档案修改原因', '暂停使用'); fireEvent.click(screen.getByRole('button', { name: '停用塘' }))
  fireEvent.click(await screen.findByRole('button', { name: '继续确认原请求' })); await waitFor(() => expect(screen.queryByLabelText('塘号')).not.toBeInTheDocument())
  const calls = h.request.mock.calls.filter(([, method]) => method === 'PATCH'); expect(calls[0][2]).toEqual(calls[1][2])
  expect(screen.queryByRole('button', { name: '新增塘' })).not.toBeInTheDocument()
})
it('有未保存元数据时停用不能静默丢弃，明确放弃后恢复原草稿', async () => {
  const h = fixture(); render(<FarmUnitRegistry client={h.client} company="A" permissions={permissions} />); await open()
  change('塘面积', '30'); fireEvent.click(screen.getByRole('button', { name: '停用塘' }))
  expect(screen.getByRole('alert')).toHaveTextContent('先保存或放弃'); expect(screen.getByLabelText('塘面积')).toHaveValue('30')
  expect(h.request.mock.calls.some(([, method]) => method === 'PATCH')).toBe(false)
  fireEvent.click(screen.getByRole('button', { name: '放弃未保存修改' })); expect(screen.getByLabelText('塘面积')).toHaveValue('24.000')
})
it('不同基地的同号塘展示完整归属并可按基地查找，不读取生产资料', async () => {
  const h = fixture(path => {
    if (path.endsWith('/pond-maps/options')) return { stations: [{ station_id: 'base', name: '青禾基地' }, { station_id: 'base-b', name: '江湾基地' }], groups: [{ group_id: 'group', station_id: 'base', name: '一组' }, { group_id: 'group-b', station_id: 'base-b', name: '二组' }] }
    if (path.endsWith('/units?limit=200')) return { items: [unit, { ...unit, unit_id: 'pond-b', station_id: 'base-b', group_id: 'group-b' }, ...others], has_more: false, next_cursor: null }
  })
  render(<FarmUnitRegistry client={h.client} company="A" permissions={['structure.unit.read']} />)
  expect(await screen.findByRole('button', { name: '0034 青禾基地 / 一组 24.000 亩 在用' })).toBeVisible()
  expect(screen.getByRole('button', { name: '0034 江湾基地 / 二组 24.000 亩 在用' })).toBeVisible()
  change('搜索塘档案', '江湾')
  expect(screen.queryByRole('button', { name: /0034 青禾基地/ })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: /0034 江湾基地/ })).toBeVisible()
  expect(h.request.mock.calls.some(([path]) => /workspace|cycles|telemetry/.test(path))).toBe(false)
})

it('旧号检索展示当前塘并保同一ID，不读取生产资料', async () => {
  const renamed = { ...unit, code: '0013', name: '0013号塘', code_aliases: ['0012'] }
  const h = fixture(path => path.endsWith('/units?limit=200') ? { items: [renamed, ...others], has_more: false, next_cursor: null } : undefined, renamed)
  render(<FarmUnitRegistry client={h.client} company="A" permissions={['structure.unit.read']} />)
  await screen.findByRole('button', { name: /0013.*青禾基地/ })
  change('搜索塘档案', '0012')
  const found = screen.getByRole('button', { name: /0013.*青禾基地/ })
  fireEvent.click(found)
  await screen.findByRole('heading', { name: '0013 · 在用' })
  expect(h.request.mock.calls.some(([path]) => path.endsWith('/units/pond-a'))).toBe(true)
  expect(h.request.mock.calls.some(([path]) => /workspace|cycles|telemetry/.test(path))).toBe(false)
})

it('首次parents仍在读取时不可新增，完成后才允许编辑且不被初始化覆盖',async()=>{
 let finish!:(value:unknown)=>void;const h=fixture(path=>path.endsWith('/pond-maps/options')?new Promise(resolve=>{finish=resolve}):undefined);render(<FarmUnitRegistry client={h.client} company="A" permissions={permissions}/>);await waitFor(()=>expect(finish).toBeTypeOf('function'));const add=screen.getByRole('button',{name:'新增塘'});expect(add).toBeDisabled();fireEvent.click(add);expect(screen.queryByLabelText('塘号')).not.toBeInTheDocument();await act(async()=>finish({stations:[{station_id:'base',name:'青禾基地'}],groups:[{group_id:'group',station_id:'base',name:'一组'}]}));await waitFor(()=>expect(add).toBeEnabled());fireEvent.click(add);change('塘号','0009');expect(screen.getByLabelText('塘号')).toHaveValue('0009');expect(h.request.mock.calls.some(([,method])=>method==='POST')).toBe(false)
})

it('目录分几次读全后每页 20 口、2 号在 10 号前；翻页和筛选不丢草稿，新加的塘翻到它那一页', async () => {
  const ponds = Array.from({ length: 45 }, (_, index) => ({ ...unit, unit_id: 'p' + (45 - index), code: String(45 - index), name: `${45 - index}号塘`, status: index === 0 ? 'INACTIVE' : 'ACTIVE' }))
  const h = fixture((path, method, body) => {
    if (path.endsWith('/units?limit=200')) return { items: ponds.slice(0, 25), has_more: true, next_cursor: 'n' }
    if (path.endsWith('/units?limit=200&cursor=n')) return { items: ponds.slice(25), has_more: false, next_cursor: null }
    if (path.endsWith('/units/p2')) return ponds.find(row => row.unit_id === 'p2')
    if (path.endsWith('/units') && method === 'POST') return { ...unit, ...body, unit_id: 'new' }
  })
  render(<FarmUnitRegistry client={h.client} company="A" permissions={permissions} />)
  const shown = () => screen.getAllByRole('button', { name: /青禾基地 \/ 一组/ }).map(row => row.querySelector('strong')!.textContent)
  await screen.findByRole('button', { name: /^2 青禾/ })
  expect(shown()).toEqual(Array.from({ length: 20 }, (_, index) => String(index + 1)))
  fireEvent.click(screen.getByRole('button', { name: /^2 青禾/ })); await screen.findByRole('heading', { name: '2 · 在用' })
  change('塘面积', '28')
  fireEvent.click(screen.getByRole('radio', { name: /^停用/ }))
  expect(shown()).toEqual(['45'])
  expect(screen.getByLabelText('塘面积')).toHaveValue('28')
  fireEvent.click(screen.getByRole('button', { name: '回到这口塘' }))
  await waitFor(() => expect(shown()).toContain('2'))
  expect(screen.getByLabelText('塘面积')).toHaveValue('28')
  fireEvent.click(screen.getByRole('button', { name: '放弃未保存修改' })); fireEvent.click(screen.getByRole('button', { name: '新增塘' }))
  change('塘号', '30'); change('塘面积', '18'); change('塘面积单位', '亩'); change('塘所属管理组', 'group')
  fireEvent.click(screen.getByRole('button', { name: '确认新增塘' }))
  await screen.findByText('塘档案已保存。')
  await waitFor(() => expect(screen.getByRole('button', { name: '第 2 页' })).toHaveAttribute('aria-current', 'page'))
  expect(shown().filter(code => code === '30')).toHaveLength(2)
})
