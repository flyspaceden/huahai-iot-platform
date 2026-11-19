import './org-access.css'
import { useEffect, useState } from 'react'
import IamFunctionPermissions from './IamFunctionPermissions'
import { adminApi } from './api'
import FarmWorkspace from './FarmWorkspace'
import ManagedJoinRequests from './ManagedJoinRequests'
import CompanyMemberDirectory from './CompanyMemberDirectory'
import {FarmClient} from './api/farm'
import { Button, PageHeader, Tabs, tabPanelProps } from './design'
type Section='requests'|'farm'|'iot'
const sections:Array<[Section,string]>=[['requests','加入申请'],['farm','公司成员与工作范围'],['iot','后台账号与高级授权']]
export default function PermissionWorkspace({actorId=''}:{actorId?:string}){
 const [client]=useState(()=>new FarmClient()),[companyView,setCompanyView]=useState(()=>new URLSearchParams(window.location.search).get('company_id')??'')
 const openCompany=(id:string,member?:string)=>{const url=new URL(window.location.href);url.searchParams.set('company_id',id);if(member)url.searchParams.set('people_member_id',member);else url.searchParams.delete('people_member_id');window.history.replaceState(window.history.state,'',url.pathname+url.search);setCompanyView(id)}
 const [section,setSection]=useState<Section>(()=>{const params=new URLSearchParams(window.location.search),section=params.get('people_section');return section==='requests'||section==='farm'||section==='iot'?section:params.has('company_id')?'farm':'requests'})
 const [farmPending,setFarmPending]=useState(false),[iamPending,setIamPending]=useState(false),[inboxPending,setInboxPending]=useState(false),[companyRefresh,setCompanyRefresh]=useState(0),[notice,setNotice]=useState('')
 const pending=farmPending||iamPending||inboxPending
 useEffect(()=>{window.dispatchEvent(new CustomEvent('huahai-personnel-pending',{detail:pending?window.location.pathname+window.location.search:null}));return()=>{window.dispatchEvent(new CustomEvent('huahai-personnel-pending',{detail:null}))}},[pending])
 const saved=(companyId?:string)=>{
  setCompanyRefresh(value=>value+1)
  if(companyId){const url=new URL(window.location.href);url.searchParams.delete('people_member_id');url.searchParams.set('company_id',companyId);url.searchParams.set('people_section','farm');window.history.replaceState(window.history.state,'',url.pathname+url.search);setCompanyView(companyId);setNotice('加入申请已通过。');setSection('farm')}
 }
 const changeSection=(key:string)=>{if(pending)return;setNotice('');const url=new URL(window.location.href);url.searchParams.set('people_section',key);window.history.replaceState(window.history.state,'',url.pathname+url.search);setSection(key as Section)}
 return <section className="acc-page access-workspace"><PageHeader title="人员高级设置"/>
 <Tabs label="人员管理分区" idPrefix="people-section" value={section} onChange={changeSection} onReselect={changeSection} items={sections.map(([key,label])=>({key,label,disabled:pending}))}/>
 {notice&&<p className="acc-notice" role="status">{notice}</p>}
 <div className="acc-panel" {...tabPanelProps('people-section',section)}>
 {adminApi.mode!=='api'?<p className="acc-muted">请连接在线服务。</p>:section==='requests'?<ManagedJoinRequests key={actorId} actorId={actorId} disabled={pending} onPendingChange={setInboxPending} onSaved={saved}/>:section==='farm'?<>{companyView?<><div className="acc-actions"><Button variant="text" disabled={pending} onClick={()=>{const url=new URL(window.location.href);url.searchParams.delete('company_id');url.searchParams.delete('people_member_id');window.history.replaceState(window.history.state,'',url.pathname+url.search);setCompanyView('')}}>查看所有公司成员</Button></div><FarmWorkspace key={companyView} initialMemberId={new URLSearchParams(window.location.search).get('people_member_id')??undefined} externalRefresh={companyRefresh} permissionMode onManageAccount={id=>{const url=new URL(window.location.href);url.searchParams.set('people_section','iot');url.searchParams.set('people_user_id',id);url.searchParams.set('people_owner_view','1');window.history.replaceState(window.history.state,'',url.pathname+url.search);setSection('iot')}} onPendingChange={setFarmPending}/></>:<><div className="acc-actions"><Button onClick={()=>setCompanyView('select')}>选择公司管理</Button></div><CompanyMemberDirectory key={actorId} client={client} company="" refresh={companyRefresh} historyActorId={actorId} onSelect={row=>openCompany(String(row.organization_id),row.membership_id)}/></>}</>:<IamFunctionPermissions onPendingChange={setIamPending}/>}
 </div>
 </section>
}
