import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi } from 'vitest'
import CompanyOwnerIdentity from './CompanyOwnerIdentity'
import type { FarmClient } from './api/farm'
const member = { membership_id: 'member-a', display_name: '曾尉', profile_version: 5 }
const owner = { membership_id: 'member-a', user_id: 'user-a', version: 0, member_version: 1, state: 'REVOKED', is_company_permission_owner: false, appointment_kind: 'WECHAT', can_manage_appointment: true, can_manage_profile: true }
function client(request: unknown, contextVersion = () => 'context-a') { return { request, contextVersion, organizationPath: (company: string, path: string) => `/organizations/${company}${path}` } as FarmClient }
describe('company owner identity', () => {
  it('uses current versions and existing ActionForm without sending a write', async () => {
    const request = vi.fn().mockResolvedValue(owner), onAction = vi.fn()
    render(<CompanyOwnerIdentity client={client(request)} company="company-a" member={member} disabled={false} onAction={onAction} />)
    fireEvent.click(await screen.findByText('任命公司总管理员'))
    const action = onAction.mock.calls[0][0]
    expect(() => action.validateReceipt({ok:true}, {state:'ACTIVE',expected_version:0})).toThrow();expect(() => action.validateReceipt({...owner,state:'ACTIVE',version:1}, {state:'ACTIVE',expected_version:0})).not.toThrow(); expect(action.method).toBe('PUT'); expect(action.payload({ reason: '公司授权' })).toEqual({ reason: '公司授权', expected_version: 0, expected_member_version: 1, state: 'ACTIVE' })
    fireEvent.click(screen.getByText('更正成员姓名'))
    expect(onAction.mock.calls[1][0].payload({ display_name: '曾尉峰', reason: '本人更正' })).toMatchObject({ expected_profile_version: 5 })
    expect(request).toHaveBeenCalledTimes(1)
  })
  it('shows full company identity without offering unsafe actions', async () => {
    const request = vi.fn().mockResolvedValue({ ...owner, is_company_permission_owner: true, can_manage_appointment: false, can_manage_profile: false })
    render(<CompanyOwnerIdentity client={client(request)} company="company-a" member={member} disabled={false} onAction={vi.fn()} />)
    expect(await screen.findByText('本公司全部功能与全部资源权限')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '任命公司总管理员' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '更正成员姓名' })).not.toBeInTheDocument()
  })
  it('rejects malformed appointment state', async () => {
    const request = vi.fn().mockResolvedValue({ ...owner, state: 'UNKNOWN' })
    render(<CompanyOwnerIdentity client={client(request)} company="company-a" member={member} disabled={false} onAction={vi.fn()} />)
    expect(await screen.findByRole('alert')).toHaveTextContent('公司管理员身份未完整读取')
    await waitFor(() => expect(screen.queryByRole('button', { name: '任命公司总管理员' })).not.toBeInTheDocument())
  })
})
it('关联后台账号时引导正确最高身份入口，独立按权限显示资料更正',async()=>{
 const request=vi.fn().mockResolvedValue({...owner,appointment_kind:'IAM',can_manage_appointment:false,can_manage_profile:true});const jump=vi.fn();render(<CompanyOwnerIdentity client={client(request)} company="company-a" member={member} disabled={false} onAction={vi.fn()} onManageIam={jump}/>);expect(await screen.findByText('此成员关联后台账号，最高身份在后台账号授权中管理。')).toBeVisible();expect(screen.getByRole('button',{name:'更正成员姓名'})).toBeEnabled();fireEvent.click(screen.getByRole('button',{name:'管理后台账号最高身份'}));expect(jump).toHaveBeenCalledOnce();expect(screen.queryByRole('button',{name:'任命公司总管理员'})).not.toBeInTheDocument()
})
