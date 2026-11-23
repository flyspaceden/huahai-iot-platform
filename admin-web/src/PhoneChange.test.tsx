import { act, fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import PhoneChange from './PhoneChange'
const mocks=vi.hoisted(()=>({request:vi.fn(),clear:vi.fn()}))
vi.mock('./api/http',()=>({request:mocks.request}))
vi.mock('./api',()=>({adminApi:{clearLocalSession:mocks.clear}}))
it('requests a CHANGE_PHONE challenge and clears the session after confirmed replacement; no dynamic-code field unless the server asks',async()=>{
 mocks.request.mockResolvedValueOnce({challenge_id:'bound-change'}).mockResolvedValueOnce({status:'SIGN_IN_REQUIRED'})
 const ended=vi.fn();window.addEventListener('huahai-admin-session-ended',ended)
 render(<PhoneChange/>);fireEvent.click(screen.getByText('绑定/更换手机号'));fireEvent.change(screen.getByLabelText('新手机号'),{target:{value:'13800000000'}})
 // 服务端不要求时看不到动态验证码一栏，也看不到“验证器”
 expect(screen.queryByLabelText('六位动态验证码')).toBeNull()
 expect(document.body.textContent).not.toMatch(/验证器/)
 await act(async()=>{fireEvent.click(screen.getByText('获取换绑验证码'))})
 expect(mocks.request).toHaveBeenNthCalledWith(1,'/auth/sms/challenges',{method:'POST',body:JSON.stringify({phone:'+8613800000000',purpose:'CHANGE_PHONE'})})
 fireEvent.change(screen.getByLabelText('新手机号验证码'),{target:{value:'123456'}})
 await act(async()=>{fireEvent.click(screen.getByText('确认换绑并重新登录'))})
 expect(mocks.request).toHaveBeenNthCalledWith(2,'/auth/phone/change',{method:'POST',body:JSON.stringify({challenge_id:'bound-change',code:'123456'})})
 expect(mocks.clear).toHaveBeenCalled();expect(ended).toHaveBeenCalled();window.removeEventListener('huahai-admin-session-ended',ended)
})

it('server asks for a dynamic code: field appears (no 验证器 wording), session kept, retry sends it',async()=>{
 mocks.request.mockReset();mocks.clear.mockClear()
 mocks.request.mockResolvedValueOnce({challenge_id:'change'}).mockRejectedValueOnce(new Error('MFA_CODE_REQUIRED')).mockResolvedValueOnce({status:'SIGN_IN_REQUIRED'})
 render(<PhoneChange/>);fireEvent.click(screen.getByText('绑定/更换手机号'));fireEvent.change(screen.getByLabelText('新手机号'),{target:{value:'13800000000'}})
 await act(async()=>{fireEvent.click(screen.getByText('获取换绑验证码'))})
 fireEvent.change(screen.getByLabelText('新手机号验证码'),{target:{value:'123456'}})
 await act(async()=>{fireEvent.click(screen.getByText('确认换绑并重新登录'))})
 expect(screen.getByRole('alert')).toHaveTextContent('请输入六位动态验证码后重试。')
 expect(document.body.textContent).not.toMatch(/验证器/)
 expect(mocks.clear).not.toHaveBeenCalled()
 fireEvent.change(screen.getByLabelText('六位动态验证码'),{target:{value:'654321'}})
 await act(async()=>{fireEvent.click(screen.getByText('确认换绑并重新登录'))})
 expect(mocks.request).toHaveBeenNthCalledWith(3,'/auth/phone/change',{method:'POST',body:JSON.stringify({challenge_id:'change',code:'123456',mfa_code:'654321'})})
 expect(mocks.clear).toHaveBeenCalled()
})
