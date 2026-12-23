import {fireEvent,render,screen,waitFor,within} from '@testing-library/react'
import FarmWorkspace from './FarmWorkspace'
import {readFarmOperation} from './FarmOperationRecovery'
const company='10000000-0000-4000-8000-000000000001'
const response=(value:unknown,status=200)=>new Response(JSON.stringify(status<400?{data:value}:{error:value}),{status,headers:{'Content-Type':'application/json'}})
afterEach(()=>{vi.unstubAllGlobals();window.history.replaceState(null,'','/');sessionStorage.clear()})
async function start(options:{noGroupPermission?:boolean;readFailure?:boolean;malformedRead?:boolean;unknownForbidden?:boolean;wrongBaseOnce?:boolean;networkOnce?:boolean;multipleBases?:boolean;lateOptions?:Promise<void>}={}){
 let created=false,failedRead=false,actor='member',unitAllowed=true,groupAllowed=true;const bodies:Record<string,unknown>[]=[]
 const rights=['structure.unit.read','structure.unit.create','structure.station.read','structure.group.read',...(options.noGroupPermission?[]:['structure.group.create'])]
 const stations=[{station_id:'base',name:'本基地'},...(options.multipleBases?[{station_id:'other-base',name:'同公司另一基地'}]:[])]
 const group={organization_id:company,group_id:'10000000-0000-4000-8000-000000000010',station_id:'base',name:'新组',version:1,status:'ACTIVE',created_by:'member'}
 vi.stubGlobal('fetch',vi.fn(async(input:string,init:RequestInit={})=>{
  const path=String(input)
  if(path.endsWith('/auth/session/bootstrap'))return response({csrf_token:'csrf'})
  if(path.split('?')[0].endsWith('/me/companies'))return response({items:[{organization_id:company,name:'本公司'}],has_more:false,next_cursor:null})
  if(path.endsWith('/auth/company-context'))return response({access_token:'scoped'})
  if(path.endsWith('/bootstrap'))return response({organization:{organization_id:company,name:'本公司'},member:{user_id:actor,role_code:'FARMER',scope_mode:'ALL',is_reviewer:false,permissions:rights.filter(code=>(unitAllowed||code!=='structure.unit.create')&&(groupAllowed||code!=='structure.group.create'))},stations,groups:created?[group]:[],units:[],species:[],warehouses:[],feed_products:[],feed_lots:[],capabilities:{},business_timezones:{}})
  if(path.endsWith('/pond-maps/options')){if(created&&options.lateOptions)await options.lateOptions;if(created&&options.readFailure&&!failedRead){failedRead=true;return options.malformedRead?response({stations:[null],groups:[null]}):response({reason_code:'TEMPORARY_UNAVAILABLE',message:'只读刷新失败'},500)}return response({stations,groups:created?[group]:[]})}
  if(path.includes('/sync/receipts/'))return created?response(group):response({reason_code:'RESOURCE_NOT_FOUND',message:'尚未查到回执'},404)
  if(path.endsWith('/groups')&&init.method==='POST'){bodies.push(JSON.parse(String(init.body)));if((options.unknownForbidden||options.networkOnce)&&bodies.length===1)throw new TypeError('synthetic lost response');if(options.unknownForbidden&&bodies.length===2)return response({reason_code:'SCOPE_FORBIDDEN',message:'资格已撤回'},403);created=true;return response(options.wrongBaseOnce&&bodies.length===1?{...group,station_id:'other-base'}:group)}
  return response({items:[],has_more:false,next_cursor:null})
 }))
 window.history.replaceState(null,'','/?workspace=farm&company_id='+company+'&station_id=base&farm-section=structure');const view=render(<FarmWorkspace/>);await waitFor(()=>expect(screen.getByRole('button',{name:'新增塘'})).toBeEnabled());fireEvent.click(screen.getByRole('button',{name:'新增塘'}));for(const[name,value]of[['塘号','0009'],['塘名称','保留原塘名'],['塘面积','2.500'],['塘面积单位','亩']])fireEvent.change(screen.getByLabelText(name),{target:{value}})
 return {bodies,view,setActor:(next:string)=>{actor=next},setUnitCreate:(allowed:boolean)=>{unitAllowed=allowed},setGroupCreate:(allowed:boolean)=>{groupAllowed=allowed}}
}
async function groupDialog(name='新组'){fireEvent.click(within(screen.getByRole('region',{name:'塘档案管理'})).getByRole('button',{name:'新增管理组'}));const dialog=within(await screen.findByRole('dialog',{name:'新增管理组'}));expect(dialog.getByLabelText('基地')).toHaveValue('base');fireEvent.change(dialog.getByLabelText('管理组名称'),{target:{value:name}});fireEvent.click(dialog.getByRole('button',{name:'新增管理组'}));return dialog}
it.each([false,true])('空管理组从塘草稿开原表单，创建后刷新失败只重读并保留塘号名称面积（畸形回包=%s）',async malformedRead=>{
 const f=await start({readFailure:true,malformedRead});await groupDialog('  新组  ');await screen.findByRole('button',{name:'重新读取选项'});expect(screen.getByLabelText('塘号')).toHaveValue('0009');expect(screen.getByLabelText('塘名称')).toHaveValue('保留原塘名');expect(screen.getByLabelText('塘面积')).toHaveValue('2.500');expect(screen.getByLabelText('塘面积单位')).toHaveValue('亩');expect(f.bodies).toHaveLength(1);expect(f.bodies[0]).toMatchObject({station_id:'base',name:'  新组  ',client_command_id:expect.any(String)});expect(within(screen.getByRole('region',{name:'塘档案管理'})).queryByRole('button',{name:'新增管理组'})).not.toBeInTheDocument();fireEvent.click(screen.getByRole('button',{name:'重新读取选项'}));await waitFor(()=>expect(screen.getByLabelText('塘所属管理组')).toHaveValue('10000000-0000-4000-8000-000000000010'));expect(f.bodies).toHaveLength(1);f.view.unmount()
})
it('只有新增塘权限但没有group.create时不提供补建管理组入口',async()=>{
 const f=await start({noGroupPermission:true});expect(within(screen.getByRole('region',{name:'塘档案管理'})).queryByRole('button',{name:'新增管理组'})).not.toBeInTheDocument();expect(f.bodies).toHaveLength(0);f.view.unmount()
})
it('补建管理组未知后403清资料，换操作者不重放；原操作者恢复仅原UUID和body',async()=>{
 const f=await start({unknownForbidden:true});let dialog=await groupDialog();fireEvent.click(await dialog.findByRole('button',{name:'用原操作重试'}));await screen.findByRole('button',{name:'重新核验新增管理组权限'});expect(screen.queryByDisplayValue('保留原塘名')).not.toBeInTheDocument();expect(screen.queryByDisplayValue('新组')).not.toBeInTheDocument();expect(f.bodies[1]).toEqual(f.bodies[0]);f.setActor('other-actor');fireEvent.click(screen.getByRole('button',{name:'重新核验新增管理组权限'}));await waitFor(()=>expect(screen.getByRole('button',{name:'重新核验新增管理组权限'})).toBeEnabled());expect(f.bodies).toHaveLength(2);f.setActor('member');fireEvent.click(screen.getByRole('button',{name:'重新核验新增管理组权限'}));dialog=within(await screen.findByRole('dialog',{name:'新增管理组'}));fireEvent.click(await dialog.findByRole('button',{name:'用原操作重试'}));await waitFor(()=>expect(f.bodies).toHaveLength(3));expect(f.bodies[2]).toEqual(f.bodies[0]);await waitFor(()=>expect(screen.queryByRole('dialog',{name:'新增管理组'})).not.toBeInTheDocument());f.view.unmount()
})

it('补建管理组收到其他基地回执不报成功，用原UUID/body核对正确回执',async()=>{
 const f=await start({wrongBaseOnce:true});const dialog=await groupDialog();expect(await dialog.findByRole('button',{name:'用原操作重试'})).toBeEnabled();expect(screen.getByLabelText('塘所属管理组')).toHaveValue('');f.setUnitCreate(false);fireEvent.click(dialog.getByRole('button',{name:'用原操作重试'}));await waitFor(()=>expect(screen.queryByRole('dialog',{name:'新增管理组'})).not.toBeInTheDocument());expect(f.bodies).toHaveLength(1);expect(screen.queryByRole('button',{name:'新增塘'})).not.toBeInTheDocument();f.view.unmount()
})

it('补建组未知卸载后不同actor不可见，原actor即使unit.create撤回也能同UUID/body恢复',async()=>{
 const f=await start({networkOnce:true});const dialog=await groupDialog();await dialog.findByRole('button',{name:'用原操作重试'});const original=f.bodies[0],scope={company,actorId:'member',local:false};expect(readFarmOperation(scope)?.body).toEqual(original);f.view.unmount();f.setUnitCreate(false);f.setActor('other');let view=render(<FarmWorkspace/>);await screen.findByRole('region',{name:'塘档案管理'});expect(screen.queryByText('新增管理组 · 保存结果待核对')).not.toBeInTheDocument();expect(readFarmOperation(scope)?.body).toEqual(original);view.unmount();f.setActor('member');view=render(<FarmWorkspace/>);await screen.findByText('新增管理组 · 保存结果待核对');expect(screen.queryByRole('button',{name:'新增塘'})).not.toBeInTheDocument();fireEvent.click(screen.getByRole('button',{name:'核对原操作回执'}));await screen.findByRole('button',{name:'继续本次保存'});expect(f.bodies).toHaveLength(1);fireEvent.click(screen.getByRole('button',{name:'继续本次保存'}));await waitFor(()=>expect(readFarmOperation(scope)).toBeNull());expect(f.bodies).toHaveLength(2);expect(f.bodies[1]).toEqual(original);view.unmount()
})
it('补建组未知后group.create撤回隐藏原资料且不重放，原操作仍保留',async()=>{
 const f=await start({networkOnce:true});const dialog=await groupDialog();await dialog.findByRole('button',{name:'用原操作重试'});const original=f.bodies[0];f.view.unmount();f.setGroupCreate(false);const view=render(<FarmWorkspace/>);await screen.findByText('新增管理组 · 保存结果待核对');expect(screen.queryByText('新组')).not.toBeInTheDocument();fireEvent.click(screen.getByRole('button',{name:'核对原操作回执'}));await screen.findByRole('alert');expect(screen.queryByRole('button',{name:'继续本次保存'})).not.toBeInTheDocument();expect(f.bodies).toHaveLength(1);expect(readFarmOperation({company,actorId:'member',local:false})?.body).toEqual(original);view.unmount()
})
it('分标签看：先看到塘档案，没点开的不读不显示；填着塘草稿时切不走，放弃后才能切',async()=>{
 const f=await start();const groups=document.getElementById(company+'-structure-view-groups')!,tab=()=>screen.getByRole('button',{name:'管理组与采样位置'});expect(groups).toBeEmptyDOMElement();expect(within(screen.getByRole('region',{name:'塘档案管理'})).getByRole('button',{name:'新增管理组'})).toBeVisible();expect(tab()).toBeDisabled()
 fireEvent.click(screen.getByRole('button',{name:'取消新增塘'}));await waitFor(()=>expect(tab()).toBeEnabled());fireEvent.click(tab());expect(within(groups).getByRole('button',{name:'新增管理组'})).toBeVisible();expect(screen.queryByRole('region',{name:'塘档案管理'})).not.toBeInTheDocument();expect(f.bodies).toHaveLength(0);f.view.unmount()
})

it('补建的管理组晚一步自动填进塘草稿时，页面回到塘档案，不会锁在别的标签里',async()=>{
 let arrive=()=>{};const f=await start({lateOptions:new Promise<void>(done=>{arrive=done})});fireEvent.click(screen.getByRole('button',{name:'取消新增塘'}));fireEvent.click(await screen.findByRole('button',{name:'新增塘'}));await groupDialog();await waitFor(()=>expect(screen.queryByRole('dialog',{name:'新增管理组'})).not.toBeInTheDocument())
 const fields=()=>screen.getByRole('button',{name:'地块'});await waitFor(()=>expect(fields()).toBeEnabled());fireEvent.click(fields());expect(screen.queryByRole('region',{name:'塘档案管理'})).not.toBeInTheDocument();arrive();await waitFor(()=>expect(screen.getByLabelText('塘所属管理组')).toBeVisible());expect(screen.getByLabelText('塘所属管理组')).toHaveValue('10000000-0000-4000-8000-000000000010');expect(fields()).toBeDisabled();f.view.unmount()
})

it.each([false,true])('重进新塘草稿恢复旧group：同权保稿，unit权限撤回不沿旧权（撤回=%s）',async revokeUnit=>{
 const f=await start({networkOnce:true});const dialog=await groupDialog();await dialog.findByRole('button',{name:'用原操作重试'});const original=f.bodies[0];f.view.unmount();const view=render(<FarmWorkspace/>);await screen.findByText('新增管理组 · 保存结果待核对');await waitFor(()=>expect(screen.getByRole('button',{name:'新增塘'})).toBeEnabled());fireEvent.click(screen.getByRole('button',{name:'新增塘'}));for(const[name,value]of[['塘号','0022'],['塘名称','重进后新草稿'],['塘面积','5.250'],['塘面积单位','亩']])fireEvent.change(screen.getByLabelText(name),{target:{value}});if(revokeUnit)f.setUnitCreate(false);fireEvent.click(screen.getByRole('button',{name:'核对原操作回执'}));await screen.findByRole('button',{name:'继续本次保存'});fireEvent.click(screen.getByRole('button',{name:'继续本次保存'}));await waitFor(()=>expect(f.bodies).toHaveLength(2));expect(f.bodies[1]).toEqual(original);await waitFor(()=>expect(readFarmOperation({company,actorId:'member',local:false})).toBeNull());if(revokeUnit){await waitFor(()=>expect(screen.queryByRole('button',{name:'新增塘'})).not.toBeInTheDocument());expect(screen.queryByDisplayValue('重进后新草稿')).not.toBeInTheDocument()}else{await waitFor(()=>expect(screen.getByLabelText('塘所属管理组')).toHaveValue('10000000-0000-4000-8000-000000000010'));expect(screen.getByLabelText('塘号')).toHaveValue('0022');expect(screen.getByLabelText('塘名称')).toHaveValue('重进后新草稿');expect(screen.getByLabelText('塘面积')).toHaveValue('5.250');expect(screen.getByLabelText('塘面积单位')).toHaveValue('亩')}view.unmount()
})

it('A基地塘草稿补建组只能选择A，不能先向B提交再用回执判未知',async()=>{
 const f=await start({multipleBases:true});fireEvent.click(within(screen.getByRole('region',{name:'塘档案管理'})).getByRole('button',{name:'新增管理组'}));const dialog=within(await screen.findByRole('dialog',{name:'新增管理组'}));expect(dialog.queryByRole('option',{name:'同公司另一基地'})).not.toBeInTheDocument();expect(dialog.getByLabelText('基地')).toHaveValue('base');expect(f.bodies).toHaveLength(0);f.view.unmount()
})
