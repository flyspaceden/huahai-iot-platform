import {fireEvent,render,screen,waitFor} from '@testing-library/react'
import {FarmRequestError} from './api/farm'
afterEach(()=>vi.restoreAllMocks())
it('创建公司未知结果保留原操作与资料，确认后给出真实公司状态',async()=>{
 const {default:CompanyCreateForm}=await import('./CompanyCreateForm');const {adminApi}=await import('./api');const created=vi.fn(),states=vi.fn();const sent:unknown[]=[]
 vi.spyOn(adminApi,'mutate').mockImplementation(async(...args)=>{sent.push(args);if(sent.length===1)throw new FarmRequestError('NETWORK','连接中断');return {organization_id:'new-company',name:'新公司',version:1,status:'INACTIVE'} as never})
 render(<CompanyCreateForm onCreated={created} onPendingChange={states}/>);fireEvent.change(screen.getByRole('textbox',{name:'公司名称'}),{target:{value:'新公司'}});fireEvent.click(screen.getByRole('button',{name:'创建公司'}));await screen.findByRole('button',{name:'核对本次创建结果'});expect(screen.getByRole('textbox',{name:'公司名称'})).toBeDisabled();expect(states).toHaveBeenLastCalledWith(true,true);fireEvent.click(screen.getByRole('button',{name:'核对本次创建结果'}));await waitFor(()=>expect(created).toHaveBeenCalledWith(expect.objectContaining({organization_id:'new-company',status:'INACTIVE'})));expect(sent[1]).toEqual(sent[0]);await waitFor(()=>expect(states).toHaveBeenLastCalledWith(false,false))
})
it('创建公司2xx缺回执不解除原操作；失去创建资格清除活动资料',async()=>{
 const {default:CompanyCreateForm}=await import('./CompanyCreateForm');const{adminApi}=await import('./api');const{AdminRequestError}=await import('./api/http');const pending=vi.fn()
 vi.spyOn(adminApi,'mutate').mockRejectedValue(new AdminRequestError('ADMIN_HTTP_200',undefined,'回执未完整读取',200));const{rerender}=render(<CompanyCreateForm actorId="actor" onCreated={vi.fn()} onPendingChange={pending}/>);fireEvent.change(screen.getByRole('textbox',{name:'公司名称'}),{target:{value:'测试秘密草稿'}});fireEvent.click(screen.getByRole('button',{name:'创建公司'}));await screen.findByRole('button',{name:'核对本次创建结果'});expect(screen.getByRole('textbox',{name:'公司名称'})).toBeDisabled();rerender(<CompanyCreateForm actorId="actor" enabled={false} onCreated={vi.fn()} onPendingChange={pending}/>);expect(screen.queryByRole('textbox',{name:'公司名称'})).not.toBeInTheDocument();expect(screen.queryByDisplayValue('测试秘密草稿')).not.toBeInTheDocument();expect(screen.getByRole('button',{name:'验证原管理员身份并核对结果'})).toBeVisible()
})
it('首次创建明确403清除草稿且不允许继续提交',async()=>{
 const{default:CompanyCreateForm}=await import('./CompanyCreateForm');const{adminApi}=await import('./api');const{AdminRequestError}=await import('./api/http')
 const write=vi.spyOn(adminApi,'mutate').mockRejectedValue(new AdminRequestError('FORBIDDEN',undefined,'权限已撤销',403));render(<CompanyCreateForm actorId="actor" onCreated={vi.fn()} onPendingChange={vi.fn()}/>);fireEvent.change(screen.getByRole('textbox',{name:'公司名称'}),{target:{value:'应清理的公司'}});fireEvent.click(screen.getByRole('button',{name:'创建公司'}));await screen.findByRole('alert');expect(screen.queryByDisplayValue('应清理的公司')).not.toBeInTheDocument();expect(screen.queryByRole('button',{name:'创建公司'})).not.toBeInTheDocument();expect(write).toHaveBeenCalledOnce()
})

