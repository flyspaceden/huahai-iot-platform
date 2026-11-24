import {fireEvent,render,screen,waitFor} from '@testing-library/react'
import JoinApprovalEditor from './JoinApprovalEditor'
import {FarmClient,FarmRequestError} from './api/farm'
const request={request_id:'r1',organization_id:'o1',organization_name:'甲公司',applicant_name:'张师傅',created_at:'2026-11-14T09:00:00+08:00',version:2,note:'负责东区'}
afterEach(()=>vi.restoreAllMocks())
it('审批未知锁原命令，必要范围一次保存；拒绝不带开通字段',async()=>{
 const bodies:Record<string,unknown>[]=[];const saved=vi.fn()
 vi.spyOn(FarmClient.prototype,'request').mockImplementation(async(path,method,body)=>{if(method==='POST'){bodies.push(body as Record<string,unknown>);if(bodies.length===1)throw new FarmRequestError('NETWORK','连接中断',0);return {request_id:'r1',status:'APPROVED',version:3,onboarding_result:{membership_id:'m1',version:2,status:'ACTIVE',role_code:'FARMER',scope_mode:'SCOPED',configured:['scopes','scope_mode'],farm_access_summary:{state:'ACTIVE'}}}}if(path.endsWith('/bootstrap'))return {member:{user_id:'actor',is_company_permission_owner:true},permission_catalog:[]};return {stations:[],groups:[],units:[{unit_id:'u1',station_id:'s1',name:'1号塘'}],warehouses:[]}})
 render(<JoinApprovalEditor client={new FarmClient()} request={request} onSaved={saved} onClose={vi.fn()} onPendingChange={vi.fn()}/>);expect(screen.getByText('负责东区')).toBeVisible();fireEvent.click(await screen.findByRole('checkbox',{name:/1号塘/}));fireEvent.click(screen.getByRole('button',{name:'通过并开通'}));await screen.findByRole('button',{name:'核对本次结果'});expect(screen.getByRole('radio',{name:'场长'})).toBeDisabled();fireEvent.click(screen.getByRole('button',{name:'核对本次结果'}));await waitFor(()=>expect(saved).toHaveBeenCalledOnce());expect(bodies[1]).toEqual(bodies[0]);expect(bodies[0]).toMatchObject({scopes:[{unit_id:'u1'}],scope_mode:'SCOPED'});expect(bodies[0]).not.toHaveProperty('role_code')
})
it('拒绝隐藏职责和范围，仅发拒绝原因',async()=>{
 const sent=vi.fn();vi.spyOn(FarmClient.prototype,'request').mockImplementation(async(path,method,body)=>{if(method==='POST'){sent(body);return {request_id:'r1',status:'REJECTED',version:3}}if(path.endsWith('/bootstrap'))return {member:{user_id:'actor',is_company_permission_owner:true}};return {stations:[],groups:[],units:[],warehouses:[]}})
 render(<JoinApprovalEditor client={new FarmClient()} request={request} onSaved={vi.fn()} onClose={vi.fn()} onPendingChange={vi.fn()}/>);fireEvent.change(screen.getByRole('combobox',{name:'处理决定'}),{target:{value:'REJECTED'}});expect(screen.queryByRole('radiogroup',{name:'职责'})).not.toBeInTheDocument();fireEvent.change(screen.getByRole('textbox',{name:'未通过原因'}),{target:{value:'公司选错'}});await waitFor(()=>expect(screen.getByRole('button',{name:'确认未通过'})).toBeEnabled());fireEvent.click(screen.getByRole('button',{name:'确认未通过'}));await waitFor(()=>expect(sent).toHaveBeenCalledOnce());expect(sent.mock.calls[0][0]).not.toHaveProperty('scopes')
})
it('重新加入只调整一项时保留其他已配置权限；未知审批阻止离开',async()=>{
 const bodies:Record<string,unknown>[]=[]
 vi.spyOn(FarmClient.prototype,'request').mockImplementation(async(path,method,body)=>{
 if(method==='POST'){bodies.push(body as Record<string,unknown>);throw new FarmRequestError('NETWORK','结果未知',0)}
 if(path.endsWith('/bootstrap'))return {member:{user_id:'actor',is_company_permission_owner:true},permission_catalog:[{code:'photos.submit',label:'上传照片',delegable:true},{code:'production.feed',label:'记录投喂',delegable:true}]}
 if(path.includes('/members?q='))return {items:[{membership_id:'prior',user_id:'user1',role_code:'MANAGER',version:7,status:'LEFT',access_reset_at:'2026-11-13T00:00:00Z'}]}
 if(path.endsWith('/scopes'))return {items:[],has_more:false};if(path.endsWith('/permissions'))return {grants:[{permission_code:'photos.submit',allowed:false}]}
 return {stations:[],groups:[],units:[],warehouses:[]}
 })
 render(<JoinApprovalEditor client={new FarmClient()} request={{...request,user_id:'user1'}} onSaved={vi.fn()} onClose={vi.fn()} onPendingChange={vi.fn()}/>);
 await screen.findByText('尚未调整范围：首次加入暂无指定生产范围，重新加入保留已配置范围。');fireEvent.click(screen.getByText('调整具体功能'));fireEvent.change(screen.getByRole('combobox',{name:'记录投喂'}),{target:{value:'allow'}});fireEvent.change(screen.getByRole('textbox',{name:'补充说明（选填）'}),{target:{value:'增加现场投喂职责'}});fireEvent.click(screen.getByRole('button',{name:'通过并开通'}));await screen.findByRole('button',{name:'核对本次结果'});
 expect(bodies[0].grants).toEqual([{permission_code:'photos.submit',allowed:false},{permission_code:'production.feed',allowed:true}]);expect(bodies[0]).not.toHaveProperty('role_code');const event=new Event('beforeunload',{cancelable:true});window.dispatchEvent(event);expect(event.defaultPrevented).toBe(true)
})
it('在线AdminRequestError明确拒绝可退出；未知后失权隐藏资料且不重建命令',async()=>{
 const {AdminRequestError}=await import('./api/http');let mode='known';let writes=0;const bodies:unknown[]=[]
 vi.spyOn(FarmClient.prototype,'request').mockImplementation(async(path,method,body)=>{
 if(method==='POST'){writes++;bodies.push(body);if(mode==='known')throw new AdminRequestError('VERSION_CONFLICT',undefined,'资料已有新版本',409);if(writes===2)throw new AdminRequestError('NETWORK',undefined,'连接中断',0);throw new AdminRequestError('FORBIDDEN',undefined,'权限已撤销',403)}
 if(path.endsWith('/bootstrap'))return{member:{user_id:'actor1',is_company_permission_owner:true},permission_catalog:[]};return{stations:[],groups:[],units:[],warehouses:[]}
 })
 render(<JoinApprovalEditor client={new FarmClient()} request={request} onSaved={vi.fn()} onClose={vi.fn()} onPendingChange={vi.fn()}/>);await waitFor(()=>expect(screen.getByRole('button',{name:'通过并开通'})).toBeEnabled());fireEvent.click(screen.getByRole('button',{name:'通过并开通'}));await screen.findByRole('alert');expect(screen.getByRole('button',{name:/^关闭$/})).toBeEnabled();mode='unknown';fireEvent.click(screen.getByRole('button',{name:'通过并开通'}));await screen.findByRole('button',{name:'核对本次结果'});fireEvent.click(screen.getByRole('button',{name:'核对本次结果'}));await screen.findByRole('dialog',{name:'权限已变化'});expect(screen.queryByText('张师傅')).not.toBeInTheDocument();expect(bodies[2]).toEqual(bodies[1])
})
it('停用成员配置新岗位不激活、不清空未改范围和权限，使用原成员版本',async()=>{
 const saved=vi.fn(),sent=vi.fn();const member={membership_id:'m1',organization_id:'o1',user_id:'u1',display_name:'老张',version:7,status:'SUSPENDED',access_reset_at:'2026-11-13T00:00:00Z'}
 vi.spyOn(FarmClient.prototype,'request').mockImplementation(async(path,method,body)=>{
 if(method==='POST'){sent(path,body);return{...member,version:8,role_code:'MANAGER',scope_mode:'SCOPED',configured:['role'],farm_access_summary:{state:'INACTIVE',scope:'UNCONFIGURED'}}}
 if(path.endsWith('/bootstrap'))return{member:{user_id:'actor',is_company_permission_owner:true},permission_catalog:[]}
 if(path.includes('/members?q='))return{items:[{...member,role_code:'FARMER'}]}
 if(path.endsWith('/permissions'))return{grants:[{permission_code:'photos.submit',allowed:false}]}
 if(path.endsWith('/scopes'))return{items:[{unit_id:'u1',valid_from:'2026-01-01T00:00:00Z',valid_until:null}],has_more:false}
 return{stations:[],groups:[],units:[{unit_id:'u1',name:'1号塘'}],warehouses:[]}
 });render(<JoinApprovalEditor client={new FarmClient()} existingMember={member} request={member} onSaved={saved} onClose={vi.fn()} onPendingChange={vi.fn()}/>);await screen.findByText('未调整工作范围，保留原有配置。');expect(screen.getByRole('button',{name:'保存成员配置'})).toBeDisabled();fireEvent.click(screen.getByRole('radio',{name:'场长'}));fireEvent.click(screen.getByRole('button',{name:'保存成员配置'}));await waitFor(()=>expect(saved).toHaveBeenCalledOnce());expect(sent.mock.calls[0][0]).toBe('/organizations/o1/members/m1/configuration');expect(sent.mock.calls[0][1]).toMatchObject({expected_version:7,role_code:'MANAGER'});expect(sent.mock.calls[0][1]).not.toHaveProperty('scopes');expect(sent.mock.calls[0][1]).not.toHaveProperty('grants');expect(sent.mock.calls[0][1]).not.toHaveProperty('decision')
})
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

