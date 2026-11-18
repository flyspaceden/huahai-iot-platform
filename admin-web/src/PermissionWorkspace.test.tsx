import { fireEvent, render, screen } from '@testing-library/react'
import PermissionWorkspace from './PermissionWorkspace'
vi.mock('./ManagedJoinRequests', () => ({ default: ({ onSaved }: { onSaved: (companyId?:string) => void }) => <div>待处理加入申请<button onClick={()=>onSaved('beta')}>申请处理回执</button></div> }))
vi.mock('./api', () => ({ adminApi: { mode: 'api' } }))
vi.mock('./FarmWorkspace', () => ({ default: ({ onPendingChange, externalRefresh }: { onPendingChange: (pending: boolean) => void; externalRefresh: number }) => <div><select aria-label="当前公司" defaultValue={new URLSearchParams(window.location.search).get('company_id')??'alpha'}><option value="alpha">甲公司</option><option value="beta">乙公司</option></select><output data-testid="company-refresh">{externalRefresh}</output><button onClick={() => onPendingChange(true)}>农事存在未保存或未知设置</button><button onClick={() => onPendingChange(false)}>农事已保存或明确放弃</button></div> }))
vi.mock('./IamFunctionPermissions', () => ({ default: ({ onPendingChange }: { onPendingChange: (pending: boolean) => void }) => <div><button onClick={() => onPendingChange(true)}>物联网存在未保存或未知权限</button><button onClick={() => onPendingChange(false)}>物联网已保存或明确放弃</button></div> }))
beforeEach(()=>window.history.replaceState({},'', '/?workspace=permissions'))
it('农事子工作台待保存时外层页签不能卸载它，保存或明确放弃后恢复', () => {
  window.history.replaceState({},'', '/?workspace=permissions&company_id=alpha&people_section=requests'); render(<PermissionWorkspace />); fireEvent.click(screen.getByRole('button', {name:'公司成员与工作范围'})); fireEvent.click(screen.getByRole('button', { name: '农事存在未保存或未知设置' })); expect(screen.getByRole('button', { name: '后台账号与高级授权' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '后台账号与高级授权' })); expect(screen.getByRole('button', { name: '农事已保存或明确放弃' })).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '农事已保存或明确放弃' })); fireEvent.click(screen.getByRole('button', { name: '后台账号与高级授权' })); expect(screen.getByRole('button', { name: '物联网存在未保存或未知权限' })).toBeVisible()
})
it('物联网子工作台的待保存状态同样阻止反向切走', () => {
  window.history.replaceState({},'', '/?workspace=permissions&company_id=alpha&people_section=requests'); render(<PermissionWorkspace />); fireEvent.click(screen.getByRole('button', {name:'公司成员与工作范围'})); fireEvent.click(screen.getByRole('button', { name: '后台账号与高级授权' })); fireEvent.click(screen.getByRole('button', { name: '物联网存在未保存或未知权限' })); expect(screen.getByRole('button', { name: '公司成员与工作范围' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '公司成员与工作范围' })); expect(screen.getByRole('button', { name: '物联网已保存或明确放弃' })).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '物联网已保存或明确放弃' })); fireEvent.click(screen.getByRole('button', { name: '公司成员与工作范围' })); expect(screen.getByRole('button', { name: '农事存在未保存或未知设置' })).toBeVisible()
})

it('默认直接看待办，批准后进入目标公司成员并刷新一次',()=>{
 window.history.replaceState({},'', '/?workspace=permissions&people_section=requests&company_id=alpha&people_member_id=old-member');render(<PermissionWorkspace/>);expect(screen.getByText('待处理加入申请')).toBeVisible();expect(screen.queryByLabelText('当前公司')).not.toBeInTheDocument();fireEvent.click(screen.getByRole('button',{name:'申请处理回执'}));expect(screen.getByLabelText('当前公司')).toHaveValue('beta');expect(new URLSearchParams(window.location.search).get('people_member_id')).toBeNull();expect(screen.getByTestId('company-refresh')).toHaveTextContent('1');expect(screen.getByText('加入申请已通过。')).toBeVisible()
})
