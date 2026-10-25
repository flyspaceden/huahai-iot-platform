import { fireEvent, render, screen } from '@testing-library/react'
import PermissionWorkspace from './PermissionWorkspace'
vi.mock('./api', () => ({ adminApi: { mode: 'api' } }))
vi.mock('./FarmWorkspace', () => ({ default: ({ onPendingChange }: { onPendingChange: (pending: boolean) => void }) => <div><button onClick={() => onPendingChange(true)}>农事存在未保存或未知设置</button><button onClick={() => onPendingChange(false)}>农事已保存或明确放弃</button></div> }))
vi.mock('./IamFunctionPermissions', () => ({ default: ({ onPendingChange }: { onPendingChange: (pending: boolean) => void }) => <div><button onClick={() => onPendingChange(true)}>物联网存在未保存或未知权限</button><button onClick={() => onPendingChange(false)}>物联网已保存或明确放弃</button></div> }))
it('农事子工作台待保存时外层页签不能卸载它，保存或明确放弃后恢复', () => {
  render(<PermissionWorkspace />); fireEvent.click(screen.getByRole('button', { name: '农事存在未保存或未知设置' })); expect(screen.getByRole('button', { name: '物联网后台权限' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '物联网后台权限' })); expect(screen.getByRole('button', { name: '农事已保存或明确放弃' })).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '农事已保存或明确放弃' })); fireEvent.click(screen.getByRole('button', { name: '物联网后台权限' })); expect(screen.getByRole('button', { name: '物联网存在未保存或未知权限' })).toBeVisible()
})
it('物联网子工作台的待保存状态同样阻止反向切走', () => {
  render(<PermissionWorkspace />); fireEvent.click(screen.getByRole('button', { name: '物联网后台权限' })); fireEvent.click(screen.getByRole('button', { name: '物联网存在未保存或未知权限' })); expect(screen.getByRole('button', { name: '农事人员与权限' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '农事人员与权限' })); expect(screen.getByRole('button', { name: '物联网已保存或明确放弃' })).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '物联网已保存或明确放弃' })); fireEvent.click(screen.getByRole('button', { name: '农事人员与权限' })); expect(screen.getByRole('button', { name: '农事存在未保存或未知设置' })).toBeVisible()
})
