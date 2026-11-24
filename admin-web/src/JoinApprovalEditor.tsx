import { useEffect, useRef, useState } from 'react'
import { AssetDialog } from './AssetWorkspace'
import { FarmClient, FarmRequestError, farmError } from './api/farm'
import { joinApplicantName, joinRequestTime } from './joinRequestDisplay'
import type { FarmBootstrap, FarmResource } from './farmTypes'
import { Button } from './design'
import RolePicker from './roles/RolePicker'
import { useRoleCatalog } from './roles/roles.api'
type Row=FarmResource
type Scope={station_id?:string;group_id?:string;unit_id?:string;warehouse_id?:string;valid_from?:string;valid_until?:string|null}
export default function JoinApprovalEditor({client,request,onClose,onSaved,onPendingChange,existingMember}:{existingMember?:Row;client:FarmClient;request:Row;onClose:()=>void;onSaved:(result?:Row)=>void;onPendingChange:(value:boolean)=>void}) {
 const org=String(request.organization_id),id=String(existingMember?existingMember.membership_id:request.request_id)
 const [directory,setDirectory]=useState<{stations:Row[];groups:Row[];units:Row[];warehouses:Row[]}|null>(null),[bootstrap,setBootstrap]=useState<FarmBootstrap|null>(null),[loadError,setLoadError]=useState(''),[load,setLoad]=useState(0)
 const [decision,setDecision]=useState('APPROVED'),[role,setRole]=useState(''),[reason,setReason]=useState(''),[all,setAll]=useState(false),[scopes,setScopes]=useState<Scope[]>([]),[search,setSearch]=useState(''),[grants,setGrants]=useState<Record<string,boolean>>({})
 const [grantsReady,setGrantsReady]=useState(false),[denied,setDenied]=useState(false),[legacyInactive,setLegacyInactive]=useState(false)
 const roleCatalog=useRoleCatalog(client)
 const actor=useRef('')
 const [busy,setBusy]=useState(false),[unknown,setUnknown]=useState(false),[error,setError]=useState('')
 const changed=useRef({role:false,scope:false,grants:false})
 const originalScopes=useRef<Scope[]>([])
 const priorVersion=useRef<number|null>(null),priorMemberId=useRef('')
 const frozen=useRef<Row|null>(null),command=useRef(crypto.randomUUID()),lock=useRef(false),alive=useRef(true)
 useEffect(()=>{alive.current=true;return()=>{alive.current=false}},[])
 useEffect(()=>{if(!busy&&!unknown)return;const guard=(event:BeforeUnloadEvent)=>{event.preventDefault();event.returnValue=''};window.addEventListener('beforeunload',guard);return()=>window.removeEventListener('beforeunload',guard)},[busy,unknown])
 useEffect(()=>{onPendingChange(true);return()=>onPendingChange(false)},[onPendingChange])
 useEffect(()=>{
  const abort=new AbortController();setLoadError('');setDirectory(null);setBootstrap(null);setGrantsReady(false)
  Promise.all([client.request<FarmBootstrap>(`/organizations/${org}/bootstrap`,'GET',undefined,abort.signal),client.request<{stations:Row[];groups:Row[];units:Row[];warehouses:Row[]}>(`/organizations/${org}/permission-resources`,'GET',undefined,abort.signal)]).then(async ([base,resources])=>{
   if(abort.signal.aborted)return
   if(typeof base?.member?.user_id!=='string'||!base.member.user_id)throw new Error('当前登录身份未完整读取，请重新验证。')
   if(actor.current&&actor.current!==base.member.user_id)throw new Error('登录身份已变化，请返回人员列表重新操作。')
   actor.current=base.member.user_id
   if(!base.member.is_company_permission_owner||!resources||!['stations','groups','units','warehouses'].every(key=>Array.isArray(resources[key as keyof typeof resources])))throw new Error('当前身份不能配置本公司成员，请重新读取权限。')
   let existingGrants:Record<string,boolean>={}
   if(request.user_id){
    const members=await client.request<{items:Row[]}>(`/organizations/${org}/members?q=${encodeURIComponent(String(request.user_id))}`,'GET',undefined,abort.signal)
    if(!Array.isArray(members.items))throw new Error('成员身份未完整读取，请重试。')
    const prior=members.items.find(row=>row.user_id===request.user_id)
    if(prior){
     if(!Number.isSafeInteger(prior.version)||Number(prior.version)<1)throw new Error('原成员版本未完整读取，请重试。')
     priorVersion.current=Number(prior.version);priorMemberId.current=String(prior.membership_id)
     const permissions=await client.request<{grants:{permission_code:string;allowed:boolean}[]}>(`/organizations/${org}/members/${prior.membership_id}/permissions`,'GET',undefined,abort.signal)
     if(!Array.isArray(permissions.grants))throw new Error('原成员权限未完整读取，请重试。')
     const scopePage=await client.request<{items:Row[];has_more:boolean}>(`/organizations/${org}/members/${prior.membership_id}/scopes`,'GET',undefined,abort.signal)
     if(!Array.isArray(scopePage.items)||scopePage.has_more)throw new Error('原成员工作范围未完整读取，请重试。')
     const reusable=prior.status==='ACTIVE'||Boolean(prior.access_reset_at)
     setLegacyInactive(!reusable)
     if(reusable){originalScopes.current=scopePage.items.map(row=>Object.fromEntries(Object.entries(row).filter(([key,value])=>['station_id','group_id','unit_id','warehouse_id','valid_from','valid_until'].includes(key)&&value!==null))) as Scope[];setScopes(originalScopes.current)}
     if(reusable)setAll(prior.scope_mode==='ALL_COMPANY')
     if(reusable)existingGrants=Object.fromEntries(permissions.grants.map(row=>[row.permission_code,row.allowed]))
     if(reusable)setRole(String(prior.role_code))
    }
   }
   if(abort.signal.aborted)return
   setDenied(false);setGrants(existingGrants);setGrantsReady(true);setBootstrap(base);setDirectory(resources)
  }).catch(failure=>{if(!abort.signal.aborted){const status=failure&&typeof failure==='object'&&'status' in failure?Number(failure.status):0;if([401,403].includes(status)){setDenied(true);setDirectory(null);setBootstrap(null);setGrants({});setScopes([])}setLoadError(farmError(failure))}})
  return()=>abort.abort()
 },[client,org,load])
 const toggle=(scope:Scope)=>{changed.current.scope=true;setScopes(current=>current.some(value=>Object.entries(scope).every(([key,id])=>value[key as keyof Scope]===id))?current.filter(value=>!Object.entries(scope).every(([key,id])=>value[key as keyof Scope]===id)):[...current,...(originalScopes.current.some(value=>Object.entries(scope).every(([key,id])=>value[key as keyof Scope]===id))?originalScopes.current.filter(value=>Object.entries(scope).every(([key,id])=>value[key as keyof Scope]===id)):[scope])])}
 useEffect(()=>{const invalidate=()=>{setDenied(true);setDirectory(null);setBootstrap(null);setGrants({});setScopes([]);setLoad(value=>value+1)};window.addEventListener('huahai-permissions-changed',invalidate);return()=>window.removeEventListener('huahai-permissions-changed',invalidate)},[])
 const names=new Map((directory?.stations??[]).map(row=>[String(row.station_id),String(row.name)]))
 const permissions=bootstrap?.permission_catalog??[]
 const [preview,setPreview]=useState<Row|null>(null),[previewKey,setPreviewKey]=useState(''),[previewError,setPreviewError]=useState(''),[previewBusy,setPreviewBusy]=useState(false),[previewRetry,setPreviewRetry]=useState(0)
 const proposal={...(!existingMember?{join_request_id:request.request_id}:{}),...(priorMemberId.current?{membership_id:priorMemberId.current,expected_version:priorVersion.current}:{}),...(changed.current.role?{role_code:role}:{}),...(changed.current.scope?{scope_mode:all?'ALL_COMPANY':'SCOPED',scopes:all?[]:scopes}:{}),...(changed.current.grants?{grants:Object.entries(grants).map(([permission_code,allowed])=>({permission_code,allowed}))}:{})}
 const proposalKey=JSON.stringify(proposal)
 useEffect(()=>{
  if(!bootstrap||!directory||decision!=='APPROVED'||denied||busy||unknown)return
  const abort=new AbortController();setPreviewBusy(true);setPreviewError('')
  const timer=setTimeout(()=>{client.request<Row>(`/organizations/${org}/members/configuration-preview`,'POST',JSON.parse(proposalKey),abort.signal,actor.current).then(result=>{if(abort.signal.aborted)return;if(result.is_preview!==true||!Array.isArray(result.effective_permissions)||result.effective_permissions.some(code=>typeof code!=='string')||!result.scope_summary||!result.farm_access_summary||typeof result.farm_access_summary!=='object')throw new Error('权限预览未完整读取。');setPreview(result);setPreviewKey(proposalKey)}).catch(failure=>{if(!abort.signal.aborted){setPreview(null);const status=failure&&typeof failure==='object'&&'status'in failure?Number(failure.status):0;if([401,403].includes(status)){setDenied(true);setDirectory(null);setBootstrap(null);setGrants({});setScopes([])}setPreviewError(farmError(failure))}}).finally(()=>{if(!abort.signal.aborted)setPreviewBusy(false)})},250)
  return()=>{clearTimeout(timer);abort.abort()}
 },[client,org,bootstrap,directory,decision,denied,busy,unknown,proposalKey,previewRetry])
 const currentPreview=previewKey===proposalKey?preview:null
 const previewScopes=(currentPreview?.scope_summary as Row|undefined)?.active_scopes as Scope[]|undefined
 const scopeName=(scope:Scope)=>{if(!directory)return '范围资料待读取';for(const [list,key,label] of [['stations','station_id','基地'],['groups','group_id','管理组'],['units','unit_id','塘口／地块'],['warehouses','warehouse_id','仓库']] as const){if(scope[key]){const row=directory[list].find(row=>row[key]===scope[key]);return label+'：'+(row?String(row.name):'档案待核对')}}return '范围待核对'}

 async function save(event:React.FormEvent){
  event.preventDefault();if(lock.current)return;setError('')
  if(!frozen.current){
   if((decision==='REJECTED'||changed.current.grants||all)&&!reason.trim()){setError(decision==='REJECTED'?'请填写未通过的原因。':'请说明本次特殊授权的原因。');return}
   if(!bootstrap||decision==='APPROVED'&&!directory){setError('请先读取授权范围。');return}
   frozen.current={client_command_id:command.current,expected_version:Number(existingMember?.version??request.version),...(!existingMember?{decision}:{}),reason:reason.trim()||(existingMember?'更新成员工作配置':all?'批准加入，配置本公司全部业务范围':'批准加入，配置所选工作范围'),...(decision==='APPROVED'?{...(!existingMember&&priorVersion.current!==null&&Object.values(changed.current).some(Boolean)?{expected_member_version:priorVersion.current}:{}),...(changed.current.role?{role_code:role}:{}),...(changed.current.scope?{scope_mode:all?'ALL_COMPANY':'SCOPED',scopes:all?[]:scopes}:{}),...(changed.current.grants?{grants:Object.entries(grants).map(([permission_code,allowed])=>({permission_code,allowed}))}:{})}:{})}
  }
  lock.current=true;setBusy(true)
  try{
   const result=await client.request<Row>(existingMember?`/organizations/${org}/members/${id}/configuration`:`/organizations/${org}/join-requests/${id}/decision`,'POST',frozen.current,undefined,actor.current||undefined)
   if(!existingMember&&(result.request_id!==id||result.status!==frozen.current.decision||Number(result.version)!==Number(request.version)+1||Boolean(request.user_id)&&result.user_id!==request.user_id))throw new FarmRequestError('RESPONSE_INVALID','审批结果尚未确认，请核对原操作。')
   if(existingMember||frozen.current.decision==='APPROVED') {
    const configured=(existingMember?result:result.onboarding_result) as Row|undefined
    const required=['role_code','scope_mode','scopes','grants'].filter(key=>Object.hasOwn(frozen.current!,key)).map(key=>key==='role_code'?'role':key)
    if(!configured||configured.status!==(existingMember?existingMember.status:'ACTIVE')||typeof configured.membership_id!=='string'||!Number.isSafeInteger(configured.version)||existingMember&&(configured.membership_id!==id||Number(configured.version)<=Number(existingMember.version))||!Array.isArray(configured.configured)||required.some(key=>!(configured.configured as string[]).includes(key))||!configured.farm_access_summary||Object.hasOwn(frozen.current,'role_code')&&configured.role_code!==frozen.current.role_code||Object.hasOwn(frozen.current,'scope_mode')&&configured.scope_mode!==frozen.current.scope_mode) throw new FarmRequestError('RESPONSE_INVALID','成员开通回执尚未确认，请核对本次结果。')
   }
   if(alive.current){setUnknown(false);onSaved(result)}
  }catch(failure){if(alive.current){const code=failure&&typeof failure==='object'&&'reasonCode' in failure?String(failure.reasonCode):'';const status=failure&&typeof failure==='object'&&'status' in failure?Number(failure.status):0;const uncertain=unknown||!code||status>=500||status===0||[408,429].includes(status)||/RESPONSE_INVALID|NETWORK|HTTP_(?:2|5|408|429)/.test(code);if([401,403].includes(status)){setDenied(true);setDirectory(null);setBootstrap(null);setGrants({});setScopes([])}setUnknown(uncertain);if(!uncertain)frozen.current=null;setError(farmError(failure))}}
  finally{lock.current=false;if(alive.current)setBusy(false)}
 }
 if(denied)return <AssetDialog title="权限已变化" closeDisabled={busy||unknown} onClose={()=>{if(!busy&&!unknown)onClose()}}><p role="alert">{error||loadError||'当前身份无法继续查看此成员资料。'}</p><Button disabled={busy} onClick={()=>setLoad(value=>value+1)}>重新验证权限</Button>{!unknown&&<Button onClick={onClose}>返回人员列表</Button>}</AssetDialog>
 return <AssetDialog title={existingMember?'设置成员权限':'处理公司加入申请'} closeDisabled={busy||unknown} onClose={()=>{if(!busy&&!unknown)onClose()}}>
  <div className="join-applicant"><strong>{joinApplicantName(request.applicant_name??existingMember?.display_name)}</strong><span>{String(request.organization_name??'当前公司')}</span><span>{request.contact_phone?String(request.contact_phone):'未填写电话'} · {joinRequestTime(String(request.created_at??request.joined_at??''))}</span></div>
  {Boolean(request.note)&&<p className="join-applicant-note">{String(request.note)}</p>}{!request.applicant_name&&!existingMember&&<p role="status">姓名尚未填写，可等待申请人补充资料。</p>}
  <form className="join-approval-form" onSubmit={save}><fieldset disabled={busy||unknown} className="asset-fields">{!existingMember&&<label>处理决定<select value={decision} onChange={e=>setDecision(e.target.value)}><option value="APPROVED">通过并配置工作范围</option><option value="REJECTED">暂不通过</option></select></label>}
  {decision==='APPROVED'&&<>{legacyInactive&&<p role="status">旧岗位授权不再沿用，请按本次职责设置。</p>}<RolePicker value={role} onChange={code=>{changed.current.role=true;setRole(code)}} catalog={roleCatalog.catalog} roles={roleCatalog.roles} disabled={!directory}/>{!role&&<p className="role-picker__hint">不选职责则沿用已配置的职责（首次加入为养殖员）。</p>}
  {loadError?<p role="alert">{loadError}<Button type="button" onClick={()=>setLoad(v=>v+1)}>重新读取</Button></p>:!directory?<p role="status">正在读取工作范围…</p>:<><label><input type="checkbox" checked={all} onChange={e=>{changed.current.scope=true;setAll(e.target.checked)}}/>本公司全部业务范围</label>{!all&&<><label>查找范围<input type="search" value={search} onChange={e=>setSearch(e.target.value)} placeholder="基地、塘口或仓库"/></label>
  {(['stations','groups','units','warehouses'] as const).map((list,index)=>{const key=(['station_id','group_id','unit_id','warehouse_id'] as const)[index];return <details className="permission-group" open={list==='units'} key={list}><summary>{['基地（包含其下新增塘口）','管理组（包含其下单元）','指定塘口／地块','指定仓库'][index]}</summary>{directory[list].filter(row=>`${row.name} ${names.get(String(row.station_id))??''}`.includes(search.trim())).map(row=>{const value=String(row[key]);return <label className="farm-scope-choice" key={value}><input type="checkbox" checked={scopes.some(item=>item[key]===value)} onChange={()=>toggle({[key]:value})}/><span>{list==='units'?`${names.get(String(row.station_id))??''} / `:''}{String(row.name)}{scopes.filter(item=>item[key]===value&&item.valid_from).map((period,index)=><small key={index}>授权时段：{joinRequestTime(period.valid_from!)} 至 {period.valid_until?joinRequestTime(period.valid_until):'长期有效'}</small>)}</span></label>})}</details>})}</>}
  <p role="status">{!changed.current.scope?(existingMember?'未调整工作范围，保留原有配置。':'尚未调整范围：首次加入暂无指定生产范围，重新加入保留已配置范围。'):all?'可访问本公司全部业务资源':`已选择 ${scopes.length} 项范围`}</p></>}
  <section className="member-access-preview" aria-label="保存后的权限"><strong>功能与工作范围</strong>{previewBusy&&<p role="status">正在计算权限…</p>}{previewError&&<p role="status">预览暂未读取<Button type="button" onClick={()=>setPreviewRetry(value=>value+1)}>重新读取预览</Button></p>}{currentPreview&&<><p>{(currentPreview.farm_access_summary as Row).inactive_reason==='COMPANY_INACTIVE'?'公司已停用，当前不能访问。':(currentPreview.farm_access_summary as Row).state==='INACTIVE'?'当前账号或成员不可访问，本次配置不会自动恢复访问。':(currentPreview.effective_permissions as string[]).filter(code=>['production.stock','production.feed','production.transfer','inventory.issue','photos.submit','iot.alerts.read','iot.telemetry.read'].includes(code)).map(code=>permissions.find(item=>item.code===code)?.label??'已配置业务功能').join('、')||'可用功能见下方清单'}</p><p>{(currentPreview.scope_summary as Row).mode==='ALL_COMPANY'?'本公司全部资源':(currentPreview.scope_summary as Row).mode==='UNCONFIGURED'?'尚无当前可访问的工作范围':`当前生效 ${(currentPreview.scope_summary as Row).active_scope_count} 项范围`}</p>{(currentPreview.scope_summary as Row).mode!=='ALL_COMPANY'&&Boolean(previewScopes?.length)&&<ul>{previewScopes?.map((scope,index)=><li key={index}>{scopeName(scope)}</li>)}</ul>}<details><summary>全部 {(currentPreview.effective_permissions as string[]).length} 项功能</summary><ul>{(currentPreview.effective_permissions as string[]).map(code=><li key={code}>{permissions.find(item=>item.code===code)?.label??'其他已配置功能'}</li>)}</ul></details></>}</section><details><summary>调整具体功能</summary>{grantsReady&&permissions.filter(item=>item.delegable!==false&&!item.platform_only).map(item=><label key={item.code}>{item.label}<select value={Object.hasOwn(grants,item.code)?grants[item.code]?'allow':'deny':'baseline'} onChange={e=>{changed.current.grants=true;setGrants(current=>{const next={...current};if(e.target.value==='baseline')delete next[item.code];else next[item.code]=e.target.value==='allow';return next})}}><option value="baseline">沿用职责</option><option value="allow">允许</option><option value="deny">禁止</option></select></label>)}</details><p>首次加入默认普通成员；重新加入未调整的项目保留已配置的新岗位。后台登录账号单独开通。</p></>}
  <label>{decision==='REJECTED'?'未通过原因':'补充说明（选填）'}<textarea required={decision==='REJECTED'||changed.current.grants||all} maxLength={1024} value={reason} onChange={e=>setReason(e.target.value)}/></label></fieldset>
  {error&&<p role="alert" className="form-error">{error}</p>}{unknown&&<p role="status">结果尚未确认，请继续核对本次操作。</p>}
  <div className="drawer-actions"><Button type="button" disabled={busy||unknown} onClick={onClose}>关闭</Button><Button variant="primary" disabled={busy||!bootstrap||decision==='APPROVED'&&!directory||Boolean(existingMember)&&!unknown&&!Object.values(changed.current).some(Boolean)} type="submit">{busy?'正在保存…':unknown?'核对本次结果':existingMember?'保存成员配置':decision==='REJECTED'?'确认未通过':'通过并开通'}</Button></div></form>
 </AssetDialog>
}
