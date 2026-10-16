import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import ActionPermissions, { type PermissionGrant } from './ActionPermissions'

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
  fireEvent.click(screen.getByRole('button', { name: '保存功能权限' }))
  await screen.findByRole('button', { name: '保存功能权限' })
  expect(save.mock.calls[0][0]).toEqual([])
  expect(save.mock.calls[0][1]).toBe(save.mock.calls[1][1])
})
it('身份限定权限不能编辑，保存时不会作为普通功能授权转授', async () => {
  const save = vi.fn(async (_grants: PermissionGrant[], _commandId: string) => {})
  render(<ActionPermissions catalog={[...catalog, { code: 'iam:permissions:manage', label: '公司最高负责人', group: 'iam', delegable: false }]} current={{ version: 1, grants: [{ permission_code: 'iam:permissions:manage', allowed: true }], effective_permissions: ['iam:permissions:manage'] }} onSave={save} />)
  expect(screen.getByLabelText('公司最高负责人')).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '保存功能权限' }))
  await screen.findByRole('button', { name: '保存功能权限' })
  expect(save.mock.calls[0][0]).toEqual([])
})
