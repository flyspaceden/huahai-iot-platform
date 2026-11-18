import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import ActionPermissions, { samePermissionGrants, type PermissionGrant } from './ActionPermissions'
import { FarmRequestError } from './api/farm'

it('隐藏已废止权限开关，保存时仍完整保留其现有覆盖', async () => {
  const saved = vi.fn().mockResolvedValue(undefined)
  render(<ActionPermissions catalog={[{ code: 'photos.read', label: '照片 · 查看', group: 'photos' }, { code: 'photos.manage_unarchived', label: '照片 · 查看未归档照片', group: 'photos', deprecated: true, delegable: false }]} current={{ version: 2, grants: [{ permission_code: 'photos.manage_unarchived', allowed: true }], effective_permissions: ['photos.read'] }} onSave={saved} />)
  expect(screen.queryByLabelText('照片 · 查看未归档照片')).not.toBeInTheDocument()
  expect(screen.queryByText('照片 · 查看未归档照片')).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('照片 · 查看'), { target: { value: 'allow' } })
  fireEvent.click(screen.getByRole('button', { name: '保存功能权限' }))
  await waitFor(() => expect(saved).toHaveBeenCalledWith([{ permission_code: 'photos.manage_unarchived', allowed: true }, { permission_code: 'photos.read', allowed: true }], expect.any(String)))
})

const catalog = [{ code: 'inventory.issue', group: 'inventory', label: '仓库饲料 · 领料' }, { code: 'sensor.configure', group: 'sensor', label: '传感器 · 修改配置' }]
it('单独开放饲料权限，不改变未编辑的传感器权限', async () => {
  const save = vi.fn(async (_grants: PermissionGrant[], _commandId: string) => {})
  render(<ActionPermissions catalog={catalog} current={{ version: 2, grants: [{ permission_code: 'sensor.configure', allowed: false }], effective_permissions: [] }} onSave={save} />)
  fireEvent.change(screen.getByLabelText('仓库饲料 · 领料'), { target: { value: 'allow' } })
  fireEvent.click(screen.getByRole('button', { name: '保存功能权限' }))
  await screen.findByRole('button', { name: '保存功能权限' })
  expect(save.mock.calls[0][0]).toEqual([{ permission_code: 'sensor.configure', allowed: false }, { permission_code: 'inventory.issue', allowed: true }])
})
it('同一权限内容失败重试保留命令编号，恢复基线不写额外允许', async () => {
  const save = vi.fn(async (_grants: PermissionGrant[], _commandId: string) => { throw new Error('网络暂不可用') })
  render(<ActionPermissions catalog={catalog} current={{ version: 2, grants: [{ permission_code: 'inventory.issue', allowed: true }], effective_permissions: ['inventory.issue'] }} onSave={save} />)
  fireEvent.change(screen.getByLabelText('仓库饲料 · 领料'), { target: { value: 'baseline' } })
  fireEvent.click(screen.getByRole('button', { name: '保存功能权限' }))
  await screen.findByText('网络暂不可用')
  fireEvent.click(screen.getByRole('button', { name: '用原操作重试权限' }))
  await screen.findByRole('button', { name: '用原操作重试权限' })
  expect(save.mock.calls[0][0]).toEqual([])
  expect(save.mock.calls[0][1]).toBe(save.mock.calls[1][1])
})
it('身份限定权限不能编辑，保存时不会作为普通功能授权转授', async () => {
  const save = vi.fn(async (_grants: PermissionGrant[], _commandId: string) => {})
  render(<ActionPermissions catalog={[...catalog, { code: 'iam:permissions:manage', label: '公司最高负责人', group: 'iam', delegable: false }]} current={{ version: 1, grants: [{ permission_code: 'iam:permissions:manage', allowed: true }], effective_permissions: ['iam:permissions:manage'] }} onSave={save} />)
  expect(screen.queryByLabelText('公司最高负责人')).not.toBeInTheDocument(); expect(screen.getByText('公司最高负责人：当前可用')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '保存功能权限' }))
  await screen.findByRole('button', { name: '保存功能权限' })
  expect(save.mock.calls[0][0]).toEqual([])
})

it('未保存权限报告父锁，查找不丢隐藏项，明确放弃才解除且不写接口', () => {
  const save = vi.fn(), pending = vi.fn(), mutation = vi.fn()
  render(<ActionPermissions catalog={catalog} current={{ version: 1, grants: [], effective_permissions: [] }} onSave={save} onPendingChange={pending} onMutationPendingChange={mutation} />)
  fireEvent.change(screen.getByLabelText('仓库饲料 · 领料'), { target: { value: 'allow' } }); expect(pending).toHaveBeenLastCalledWith(true); expect(mutation).toHaveBeenLastCalledWith(false)
  fireEvent.change(screen.getByLabelText('查找功能权限'), { target: { value: '传感器' } }); expect(screen.queryByLabelText('仓库饲料 · 领料')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '放弃未保存权限' })); expect(pending).toHaveBeenLastCalledWith(false); expect(save).not.toHaveBeenCalled()
})

it('外层原因和界面变更也报告草稿，明确放弃通知调用者恢复外层字段', () => {
  const discard = vi.fn(), pending = vi.fn(), props = { catalog, current: { version: 1, grants: [], effective_permissions: [] }, onSave: vi.fn(), onDiscard: discard, onPendingChange: pending }
  const view = render(<ActionPermissions {...props} mutationContext="original" />)
  view.rerender(<ActionPermissions {...props} mutationContext="changed" />); expect(pending).toHaveBeenLastCalledWith(true)
  fireEvent.click(screen.getByRole('button', { name: '放弃未保存权限' })); expect(discard).toHaveBeenCalledOnce()
  view.rerender(<ActionPermissions {...props} mutationContext="original" />); expect(pending).toHaveBeenLastCalledWith(false)
})

it('未知结果冻结首次grants、UUID和保存回调，外层闭包变化不能把重试写到另一目标', async () => {
  let attempts = 0
  const first = vi.fn(async (_grants: PermissionGrant[], _id: string) => { if (++attempts === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '断线') }), later = vi.fn(), pending = vi.fn()
  const props = { catalog, current: { version: 1, grants: [], effective_permissions: [] }, onPendingChange: pending }
  const view = render(<ActionPermissions {...props} mutationContext="A" onSave={first} />)
  fireEvent.change(screen.getByLabelText('仓库饲料 · 领料'), { target: { value: 'allow' } }); fireEvent.click(screen.getByRole('button', { name: '保存功能权限' }))
  await screen.findByRole('button', { name: '用原操作重试权限' }); expect(screen.getByRole('button', { name: '放弃未保存权限' })).toBeDisabled()
  view.rerender(<ActionPermissions {...props} mutationContext="B" onSave={later} />)
  fireEvent.click(screen.getByRole('button', { name: '用原操作重试权限' })); await waitFor(() => expect(first).toHaveBeenCalledTimes(2))
  expect(first.mock.calls[0]).toEqual(first.mock.calls[1]); expect(later).not.toHaveBeenCalled()
})

it.each([new FarmRequestError('SERVICE_UNAVAILABLE', '服务错误', 503), new FarmRequestError('HTTP_204', '回执缺失', 204), new FarmRequestError('TIMEOUT', '超时', 408), new FarmRequestError('RATE_LIMITED', '受限', 429)])('未知失败%s锁原命令而非允许丢弃', async failure => {
  const save = vi.fn().mockRejectedValueOnce(failure).mockResolvedValueOnce(undefined)
  render(<ActionPermissions catalog={catalog} current={{ version: 1, grants: [], effective_permissions: [] }} onSave={save} />)
  fireEvent.change(screen.getByLabelText('仓库饲料 · 领料'), { target: { value: 'allow' } }); fireEvent.click(screen.getByRole('button', { name: '保存功能权限' })); fireEvent.click(await screen.findByRole('button', { name: '用原操作重试权限' }))
  await waitFor(() => expect(save).toHaveBeenCalledTimes(2)); expect(save.mock.calls[0]).toEqual(save.mock.calls[1])
})

it('调用者typed校验前失败不进入未知锁，用户可补原因或更改权限', async () => {
  const save = vi.fn().mockRejectedValue(new FarmRequestError('VALIDATION_FAILED', '请填写原因'))
  render(<ActionPermissions catalog={catalog} current={{ version: 1, grants: [], effective_permissions: [] }} onSave={save} />)
  fireEvent.change(screen.getByLabelText('仓库饲料 · 领料'), { target: { value: 'allow' } }); fireEvent.click(screen.getByRole('button', { name: '保存功能权限' })); await screen.findByText('请填写原因')
  expect(screen.queryByRole('button', { name: '用原操作重试权限' })).not.toBeInTheDocument(); expect(screen.getByLabelText('仓库饲料 · 领料')).toBeEnabled(); expect(screen.getByRole('button', { name: '放弃未保存权限' })).toBeEnabled()
})

it('授权回执比较仅核permission code及布尔值，顺序无关、重复或不严格值均拒绝', () => {
  const expected = [{ permission_code: 'a.read', allowed: true }, { permission_code: 'b:write', allowed: false }], before = JSON.stringify(expected)
  expect(samePermissionGrants([...expected].reverse(), expected)).toBe(true); expect(JSON.stringify(expected)).toBe(before)
  for (const actual of [null, {}, [{ permission_code: 'a.read', allowed: 'true' }], [expected[0], expected[0]], [{ permission_code: ' a.read', allowed: true }], [{ permission_code: '', allowed: false }], [{ permission_code: 'a.read', allowed: false }, expected[1]]]) expect(samePermissionGrants(actual, expected)).toBe(false)
  expect(samePermissionGrants([], [])).toBe(true); expect(samePermissionGrants([], [{ permission_code: 'a', allowed: 1 }])).toBe(false)
})

it('搜索仅筛选显示，摘要与保存保留隐藏功能的选择',async()=>{
 const save=vi.fn().mockResolvedValue(undefined)
 render(<ActionPermissions catalog={catalog} current={{version:1,grants:[{permission_code:'sensor.configure',allowed:false}],effective_permissions:[]}} onSave={save}/>)
 fireEvent.change(screen.getByLabelText('仓库饲料 · 领料'),{target:{value:'allow'}})
 fireEvent.change(screen.getByRole('searchbox',{name:'查找功能权限'}),{target:{value:'领料'}})
 expect(screen.queryByLabelText('传感器 · 修改配置')).not.toBeInTheDocument()
 expect(screen.getByLabelText('功能授权摘要')).toHaveTextContent('单独允许 1')
 expect(screen.getByLabelText('功能授权摘要')).toHaveTextContent('单独禁止 1')
 fireEvent.click(screen.getByRole('button',{name:'保存功能权限'}))
 await waitFor(()=>expect(save).toHaveBeenCalledWith([{permission_code:'sensor.configure',allowed:false},{permission_code:'inventory.issue',allowed:true}],expect.any(String)))
})

it('目录默认按业务折叠，搜索展开定位；身份能力和重复入口不出现普通授权下拉', () => {
  render(<ActionPermissions catalog={[{ code: 'iam:role:read', label: '人员与权限 · 查看', group: 'iam' }, { code: 'iam:user:read', label: '人员与权限 · 查看', group: 'iam', delegable: false }, { code: 'surface.backend.access', label: '进入管理后台', group: 'surface' }, { code: 'change_request:read', label: 'change_request · 查看', group: 'change_request' }]} hiddenCodes={['surface.backend.access']} current={{ version: 1, grants: [], effective_permissions: ['iam:role:read'] }} onSave={vi.fn()} />)
  expect(screen.getByLabelText('后台角色目录 · 查看').closest('details')).not.toHaveAttribute('open')
  expect(screen.queryByLabelText('后台账号资料 · 查看')).not.toBeInTheDocument(); expect(screen.getByText('后台账号资料 · 查看：当前不可用')).toBeInTheDocument()
  expect(screen.queryByLabelText('进入管理后台')).not.toBeInTheDocument(); expect(screen.queryByText('change_request · 查看')).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('查找功能权限'), { target: { value: '变更申请' } })
  expect(screen.getByLabelText('变更申请 · 查看').closest('details')).toHaveAttribute('open')
})
