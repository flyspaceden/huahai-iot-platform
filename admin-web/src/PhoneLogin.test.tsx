import { act, fireEvent, render, screen } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import PhoneLogin from './PhoneLogin'
const http=vi.hoisted(()=>({request:vi.fn()}))
vi.mock('./api/http',()=>http)
vi.mock('./api',()=>({adminApi:{verifyMfa:vi.fn(),verifyMfaRecovery:vi.fn()}}))
beforeEach(()=>{http.request.mockReset()})
it('keeps onboarding out of the business session and requires explicit invitation acceptance',async()=>{http.request.mockResolvedValueOnce({challenge_id:'c'}).mockResolvedValueOnce({status:'ONBOARDING_REQUIRED',invitations:[{invitation_id:'i',status:'DRAFT',accepted:false}]}).mockResolvedValueOnce({status:'ONBOARDING_REQUIRED'});const done=vi.fn();render(<PhoneLogin onDone={done} onPassword={vi.fn()}/>);fireEvent.change(screen.getByLabelText('手机号（中国大陆 +86）'),{target:{value:'13800000000'}});fireEvent.click(screen.getByText('获取短信验证码'));await screen.findByRole('status');fireEvent.change(screen.getByLabelText('短信验证码'),{target:{value:'123456'}});fireEvent.click(screen.getByText('验证并进入'));await screen.findByText('确认本人邀请');expect(done).not.toHaveBeenCalled();await act(async()=>{fireEvent.click(screen.getByText('确认本人邀请'))});expect(http.request).toHaveBeenLastCalledWith('/auth/phone-invitations/i/accept',{method:'POST',body:'{}'});expect(done).not.toHaveBeenCalled()})
it('does not claim success when provider is unavailable',async()=>{http.request.mockRejectedValue(new Error('SMS_UNAVAILABLE'));render(<PhoneLogin onDone={vi.fn()} onPassword={vi.fn()}/>);fireEvent.change(screen.getByLabelText('手机号（中国大陆 +86）'),{target:{value:'13800000000'}});fireEvent.click(screen.getByText('获取短信验证码'));expect(await screen.findByRole('alert')).toHaveTextContent('短信服务暂不可用');expect(screen.getByRole('button',{name:'验证并进入'})).toBeDisabled()})
it('本人确认已配置邀请后自动完成开通，仍以后端签发会话为准', async () => {
 http.request.mockResolvedValueOnce({ challenge_id: 'c' })
  .mockResolvedValueOnce({ status: 'ONBOARDING_REQUIRED', invitations: [{ invitation_id: 'i', status: 'DRAFT', accepted: false }] })
  .mockResolvedValueOnce({ status: 'READY' })
  .mockResolvedValueOnce({ status: 'AUTHENTICATED', user: { user_id: 'viewer-id', display_name: '查看人员', roles: ['VIEWER'] } })
 const done=vi.fn();render(<PhoneLogin onDone={done} onPassword={vi.fn()}/>)
 fireEvent.change(screen.getByLabelText('手机号（中国大陆 +86）'),{target:{value:'13800000000'}})
 fireEvent.click(screen.getByText('获取短信验证码'));await screen.findByRole('status')
 fireEvent.change(screen.getByLabelText('短信验证码'),{target:{value:'123456'}})
 fireEvent.click(screen.getByText('验证并进入'));await screen.findByText('确认本人邀请')
 await act(async()=>{fireEvent.click(screen.getByText('确认本人邀请'))})
 expect(http.request).toHaveBeenLastCalledWith('/auth/phone-onboarding/complete',{method:'POST',body:'{}'})
 expect(done).toHaveBeenCalledWith({userId:'viewer-id',displayName:'查看人员',roles:['VIEWER']})
})
