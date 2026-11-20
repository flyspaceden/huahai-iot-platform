import { useCallback, useContext, useRef, useState, type ReactNode } from 'react'
import CompanyCreateForm from '../CompanyCreateForm'
import CompanyRename from './CompanyRename'
import { adminApi } from '../api'
import { Button, PageHeader, Pill, Select, Table, TextField, Toolbar, type TableColumn } from '../design'
import { companyFunctionAccess, operationAllowed } from '../functionPermissions'
import { PermissionContext } from '../PermissionContext'
import type { AdminSnapshot } from '../types'
import { useManagedCompanies } from '../useManagedCompanies'
import { sourceLabel, uiText } from '../uiText'
import { statusTone } from '../statusTone'
import '../org-access.css'
import './organizations.css'

/** 与 App 证据抽屉相同的结构（App 传入 setDetail）。 */
type OrganizationDetail = { title: string; subtitle: string; facts: Array<[string, string]>; technicalFacts?: Array<[string, string]>; actions?: ReactNode; note?: string } | null
type CompanyRow = AdminSnapshot['organizations'][number]

const canRole = (roles: string[], allowed: string[]) => adminApi.mode === 'api' && allowed.some((role) => roles.includes(role))

type OrganizationPageProps = {
  actorId?: string
  organizations: AdminSnapshot['organizations']
  roles: string[]
  onRefresh?: () => void
  onDetail: (detail: OrganizationDetail) => void
  onPeople?: (id: string) => void
  onStations?: (id: string) => void
  /** 启用/停用公司的变更面板（App 的 MutationPanel，渲染为 details.ds-mutation）。 */
  renderTransition: (item: CompanyRow, onSuccess: () => void, enabled: boolean) => ReactNode
}

export default function OrganizationPage({ organizations, roles, onRefresh, onDetail, onPeople, onStations, actorId, renderTransition }: OrganizationPageProps) {
  const currentRoles = roles
  const canManage = canRole(currentRoles, ['PLATFORM_SUPER_ADMIN'])
  const [locateCompany,setLocateCompany]=useState(''),[query,setQuery]=useState(''),[status,setStatus]=useState(''),[sort,setSort]=useState('name'),[creating,setCreating]=useState(false),[creationKey,setCreationKey]=useState(0),[creationPending,setCreationPending]=useState(false),[creationLocked,setCreationLocked]=useState(false),[createdCompany,setCreatedCompany]=useState<{organization_id:string;status:string;name:string}|null>(null),[renamed,setRenamed]=useState('')
  const createdCompanyActions=useRef<HTMLDivElement>(null)
  const companyAccess=useContext(PermissionContext)
  const managedAllowed=canManage||Boolean(companyAccess?.is_company_permission_owner||companyAccess?.organization_permissions?.some(item=>item.is_company_permission_owner))
  const authorizationFrame=JSON.stringify([currentRoles,companyAccess])
  const management=useManagedCompanies(managedAllowed,locateCompany||query,status,sort,organizations,authorizationFrame)
  const managed=(id:string)=>!management.denied&&(canManage||Boolean(companyAccess?.is_company_permission_owner&&companyAccess.organization_id===id||companyAccess?.organization_permissions?.some(item=>item.organization_id===id&&item.is_company_permission_owner)))
  const readable=(id:string)=>operationAllowed(companyFunctionAccess(companyAccess,id),'/organizations','GET',!companyAccess?.route_permissions)
  const companyRows:CompanyRow[]=management.denied?[]:management.page?management.page.items.filter(row=>managed(row.organization_id)).map(row=>({id:row.organization_id,name:row.name,status:row.status,version:row.version,creditSubjectRef:row.credit_subject_ref,source:(row.source_type??'ADMIN_MANAGED') as CompanyRow['source']})):organizations.filter(item=>managedAllowed?managed(item.id):readable(item.id))
  const summary=(id:string)=>managed(id)?management.page?.items.find(row=>row.organization_id===id)?.management_summary:undefined

  const locatedRows=locateCompany?companyRows.filter(item=>item.id===locateCompany):companyRows
  const shown=management.page?locatedRows:locatedRows.filter(item=>(!status||item.status===status)&&`${item.name} ${item.id}`.includes(query.trim())).sort((a,b)=>sort==='name'?a.name.localeCompare(b.name,'zh-CN'):b.name.localeCompare(a.name,'zh-CN'))
  const createdRow=management.loading||management.error?undefined:management.page?.items.find(row=>row.organization_id===createdCompany?.organization_id)
  const createdStatus=createdRow?.status
  const enableCreatedCompany=()=>{
    if(!canManage||createdStatus!=='INACTIVE')return
    const more=createdCompanyActions.current?.querySelector<HTMLDetailsElement>('details')
    const panel=more?.querySelector<HTMLDetailsElement>('.ds-mutation')
    if(!more||!panel)return
    more.open=true;panel.open=true
    const submit=panel.querySelector<HTMLButtonElement>('button[type="submit"]')
    submit?.scrollIntoView?.({block:'nearest'});submit?.focus()
  }
  const refreshCompanies=()=>{management.reload();onRefresh?.()}
  const creationState=useCallback((pending:boolean,locked?:boolean)=>{setCreationPending(pending);setCreationLocked(Boolean(locked))},[])
  const people=(id:string)=>{ if(onPeople){onPeople(id);return}; const url=new URL(window.location.href);url.searchParams.set('workspace','permissions');url.searchParams.set('company_id',id);url.searchParams.delete('people_member_id');url.searchParams.delete('unit_id');window.location.assign(url.pathname+url.search) }
  const bases=(id:string)=>{if(onStations){onStations(id);return};const url=new URL(window.location.href);url.searchParams.set('workspace','stations');url.searchParams.set('company_id',id);url.searchParams.delete('people_member_id');url.searchParams.delete('unit_id');window.location.assign(url.pathname+url.search)}
  const ownerText=(item:CompanyRow)=>summary(item.id)?.permission_owners.map(person=>person.display_name).join('、')
  const openDetail=(item:CompanyRow)=>onDetail({title:item.name,subtitle:'公司资料',facts:[['状态',item.status],['负责人',ownerText(item)||(item.status==='INACTIVE'?'—':management.page?'未指定负责人':'概况未读取')],['成员',summary(item.id)?String(summary(item.id)!.active_member_count)+' 人':'未读取'],['基地',summary(item.id)?String(summary(item.id)!.station_count)+' 个':'未读取'],['加入申请',summary(item.id)?summary(item.id)!.public_join_enabled?'接受申请':'未开放':'未读取']],technicalFacts:[['公司编号',item.id],['确权引用',item.creditSubjectRef??'未提供'],['来源',sourceLabel(item.source)]],actions:managed(item.id)?<><Button variant="primary" onClick={()=>{onDetail(null);people(item.id)}}>人员与权限</Button><Button onClick={()=>{onDetail(null);bases(item.id)}}>管理基地</Button>{canManage&&<CompanyRename id={item.id} name={item.name} version={item.version} onRenamed={name=>{onDetail(null);setRenamed(`已把“${item.name}”改名为“${name}”。`);refreshCompanies()}}/>}</>:undefined})
  const columns:TableColumn<CompanyRow>[]=[
    {key:'name',title:'公司名称',minWidth:200,render:item=><button type="button" className="org-link" onClick={()=>openDetail(item)}><span>{item.name}</span></button>},
    {key:'owner',title:'负责人',minWidth:140,render:item=>ownerText(item)||(item.status==='INACTIVE'?'—':management.page?'未指定负责人':'—')},
    {key:'size',title:'成员／基地',width:150,render:item=>summary(item.id)?<span className="acc-num">{`${summary(item.id)!.active_member_count} 人 / ${summary(item.id)!.station_count} 个基地`}</span>:'—'},
    {key:'join',title:'加入申请',width:110,render:item=>summary(item.id)?summary(item.id)!.public_join_enabled?'接受申请':'未开放':'—'},
    {key:'status',title:'状态',width:110,render:item=><Pill tone={statusTone(uiText(item.status))}>{uiText(item.status)}</Pill>},
    {key:'action',title:'操作',width:280,render:item=><div className="org-actions" ref={item.id===createdCompany?.organization_id?createdCompanyActions:undefined}><Button size="sm" disabled={!managed(item.id)} onClick={()=>people(item.id)}>人员与权限</Button><details className="org-more"><summary aria-label={`更多：${item.name}`}>更多</summary>{renderTransition(item,refreshCompanies,canManage)}</details></div>},
  ]
  return <section className="acc-page org-page">
    <PageHeader title="公司管理" actions={canManage?<Button variant="primary" disabled={creationLocked||management.denied} onClick={()=>{if(creating&&creationPending){if(!window.confirm('放弃尚未保存的公司资料？'))return;setCreationKey(value=>value+1)}setCreating(value=>!value)}}>{creating?'收起新建':'新建公司'}</Button>:undefined}/>
    <div hidden={!creating}><CompanyCreateForm key={creationKey} enabled={canManage&&!management.denied} actorId={actorId} onPendingChange={creationState} onCreated={row=>{setCreatedCompany(row);setCreating(false);setLocateCompany(row.organization_id);setQuery(row.name);setStatus('');refreshCompanies()}}/></div>
    {createdCompany&&managed(createdCompany.organization_id)&&<div className="acc-card org-created" role="status"><strong className="org-created__title">{createdCompany.name}已创建</strong>{!createdStatus&&<p className="acc-muted">新公司状态暂未读取。</p>}<div className="acc-actions">{!createdStatus&&!management.loading&&<Button onClick={management.reload}>重新读取新公司状态</Button>}{createdStatus==='INACTIVE'&&canManage&&<Button variant="primary" onClick={enableCreatedCompany}>启用公司</Button>}{createdStatus==='ACTIVE'&&(createdRow?.management_summary.station_count===0?<><Button variant="primary" onClick={()=>bases(createdCompany.organization_id)}>创建基地</Button><Button onClick={()=>people(createdCompany.organization_id)}>人员与权限</Button></>:<><Button variant="primary" onClick={()=>people(createdCompany.organization_id)}>人员与权限</Button><Button onClick={()=>bases(createdCompany.organization_id)}>管理基地</Button></>)}</div></div>}
    <Toolbar label="公司筛选" end={<span className="acc-muted acc-num">{`${management.page?'当前页':'已加载档案'} ${shown.length} 家`}</span>}><TextField label="查找公司" value={query} placeholder="公司名称或编号" onChange={e=>{setCreatedCompany(null);setLocateCompany('');setQuery(e.target.value)}}/><Select label="状态" value={status} onChange={e=>{setCreatedCompany(null);setLocateCompany('');setStatus(e.target.value)}} options={[{value:'',label:'全部状态'},{value:'ACTIVE',label:'已启用'},{value:'INACTIVE',label:'已停用'}]}/><Select label="排序" value={sort} onChange={e=>setSort(e.target.value)} options={[{value:'name',label:'名称升序'},{value:'-name',label:'名称降序'}]}/></Toolbar>
    {renamed&&<p className="acc-notice" role="status">{renamed}</p>}
    {management.loading&&<p className="acc-muted" role="status">正在读取公司概况…</p>}{management.error&&<p className="acc-error" role="alert">{management.error}<Button size="sm" onClick={management.reload}>重新读取概况</Button></p>}
    {(shown.length>0||!management.loading)&&<Table columns={columns} rows={shown} rowKey="id" emptyText="没有匹配的公司。"/>}
    {management.page&&(management.hasPrevious||management.page.has_more)&&<div className="acc-pagination"><Button disabled={!management.hasPrevious||management.loading} onClick={management.previous}>上一页</Button><span className="acc-muted">{`本页 ${management.page.items.length} 家`}</span><Button disabled={!management.page.has_more||management.loading} onClick={management.next}>下一页</Button></div>}
  </section>
}
