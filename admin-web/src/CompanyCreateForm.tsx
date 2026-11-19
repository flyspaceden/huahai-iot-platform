import { useEffect, useRef, useState } from 'react'
import { adminApi } from './api'
import { AdminRequestError } from './api/http'
import { uiError } from './uiError'
import { Button, TextField } from './design'
import './org-access.css'
type CompanyReceipt={organization_id:string;status:string;name:string}
export default function CompanyCreateForm({onCreated,onPendingChange,enabled=true,actorId}:{enabled?:boolean;actorId?:string;onCreated:(row:CompanyReceipt)=>void;onPendingChange:(pending:boolean,locked?:boolean)=>void}){
 const [name,setName]=useState(''),[reference,setReference]=useState(''),[busy,setBusy]=useState(false),[unknown,setUnknown]=useState(false),[error,setError]=useState(''),[notice,setNotice]=useState(''),[denied,setDenied]=useState(false)
 const command=useRef(crypto.randomUUID()),frozen=useRef<Record<string,unknown>|null>(null),lock=useRef(false),alive=useRef(true),operationActor=useRef(actorId),confirmedReceipt=useRef<CompanyReceipt|null>(null),access=useRef(enabled)
 access.current=enabled
 useEffect(()=>{alive.current=true;return()=>{alive.current=false}},[])
 useEffect(()=>{if(!enabled||operationActor.current&&actorId!==operationActor.current){setDenied(true);setName('');setReference('');if(!lock.current&&!unknown)frozen.current=null}},[enabled,actorId])
 const pending=Boolean(name.trim()||reference.trim()||busy||unknown)
 useEffect(()=>{onPendingChange(pending,busy||unknown);window.dispatchEvent(new CustomEvent('huahai-personnel-pending',{detail:pending?window.location.pathname+window.location.search:null}));return()=>{onPendingChange(false);window.dispatchEvent(new CustomEvent('huahai-personnel-pending',{detail:null}))}},[pending,busy,unknown,onPendingChange])
 useEffect(()=>{if(!pending)return;const guard=(event:BeforeUnloadEvent)=>{event.preventDefault();event.returnValue=''};window.addEventListener('beforeunload',guard);return()=>window.removeEventListener('beforeunload',guard)},[pending])
 async function deliver(result:CompanyReceipt){try{await onCreated(result)}catch{if(alive.current)setNotice('公司已创建，列表尚未刷新，请重新读取。')}}
 async function reauthorize(){
  if(lock.current)return;lock.current=true;setBusy(true);setError('')
  try{const me=await adminApi.read<{user_id:string;roles:string[]}>('/me');if(!operationActor.current||me.user_id!==operationActor.current||!me.roles?.includes('PLATFORM_SUPER_ADMIN')||!access.current)throw new Error('请使用原管理员账号恢复权限后再核对。');setDenied(false);if(confirmedReceipt.current){const result=confirmedReceipt.current;confirmedReceipt.current=null;setUnknown(false);await deliver(result)}else if(frozen.current){setName(String(frozen.current.name));setReference(String(frozen.current.credit_subject_ref??''))}}
  catch(reason){if(alive.current)setError(uiError(reason,'当前身份尚不能继续核对。'))}finally{lock.current=false;if(alive.current)setBusy(false)}
 }
 async function save(event:React.FormEvent){
  event.preventDefault();if(lock.current||!enabled||denied)return;setError('')
  if(!frozen.current){if(!name.trim()){setError('请填写公司名称。');return};operationActor.current=actorId;frozen.current={name:name.trim(),...(reference.trim()?{credit_subject_ref:reference.trim()}: {})}}
  lock.current=true;setBusy(true);let confirmed:CompanyReceipt|null=null
  try{
   const result=await adminApi.mutate<CompanyReceipt&{version:number}>('/organizations','POST',frozen.current,{idempotencyKey:command.current})
   if(!result||typeof result.organization_id!=='string'||!result.organization_id.trim()||result.name!==frozen.current.name||!['ACTIVE','INACTIVE'].includes(result.status)||!Number.isSafeInteger(result.version)||result.version<1)throw new AdminRequestError('RESPONSE_INVALID',undefined,'公司创建结果尚未确认。')
   if(alive.current){setUnknown(false);setName('');setReference('');frozen.current=null;command.current=crypto.randomUUID();confirmedReceipt.current=result;if(access.current&&!denied){setNotice('公司已创建。');confirmed=result}else setDenied(true)}
  }catch(reason){
   if(alive.current){
    const code=reason&&typeof reason==='object'&&'reasonCode'in reason?String(reason.reasonCode):'',status=reason&&typeof reason==='object'&&'status'in reason?Number(reason.status):0
    if(/^AUTH_SESSION_/.test(code)||status===401){window.dispatchEvent(new Event('huahai-admin-session-ended'));return}
    const uncertain=unknown||!code||!status||status>=500||[408,429].includes(status)||/NETWORK|HTTP_(?:2|5|408|429)|RESPONSE_INVALID/.test(code)
    setUnknown(uncertain);if(!uncertain)frozen.current=null
    if(status===403){setDenied(true);setName('');setReference('')}
    setError(uiError(reason,'创建未完成，请检查内容。'))
   }
  }finally{lock.current=false;if(alive.current)setBusy(false)}
  if(confirmed&&alive.current){confirmedReceipt.current=null;await deliver(confirmed)}
 }
 if(!enabled||denied)return <section className="acc-create"><p className="acc-error" role="alert">{error||'当前身份不能创建公司。'}</p>{enabled||unknown||confirmedReceipt.current?<div className="acc-actions"><Button disabled={busy} onClick={()=>{void reauthorize()}}>验证原管理员身份并核对结果</Button></div>:null}</section>
 return <form className="acc-create" onSubmit={save}><fieldset className="acc-fieldset acc-stack" disabled={busy||unknown}><TextField label="公司名称" aria-label="公司名称" maxLength={256} required value={name} onChange={e=>{setNotice('');setName(e.target.value)}}/><details className="acc-create__more"><summary>补充资料（选填）</summary><TextField label="确权引用（选填）" maxLength={256} value={reference} onChange={e=>{setNotice('');setReference(e.target.value)}}/></details></fieldset>{error&&<p className="acc-error" role="alert">{error}</p>}{notice&&<p className="acc-notice" role="status">{notice}</p>}<div className="acc-actions"><Button variant="primary" type="submit" disabled={busy}>{busy?'正在创建…':unknown?'核对本次创建结果':'创建公司'}</Button></div></form>
}
