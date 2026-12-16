import { useContext, useEffect, useState, type ReactNode } from 'react'
import CompanyAiReportSwitch, { useAiReportAccess } from './CompanyAiReportSwitch'
import CompanyRename from './CompanyRename'
import CompanyTypeChange from './CompanyTypeChange'
import OpenCompanyDrawer, { type PendingOpening } from './OpenCompanyDrawer'
import SuperAdminsDrawer, { type PendingSuperAdmin } from './SuperAdminsDrawer'
import { businessTypeLabel, type OpenCompanyResult } from './companyOpening.api'
import { adminApi } from '../api'
import { Button, PageHeader, Pill, Select, Table, TextField, Toolbar, type TableColumn } from '../design'
import { companyFunctionAccess, operationAllowed } from '../functionPermissions'
import { PermissionContext } from '../PermissionContext'
import type { AdminSnapshot } from '../types'
import { useManagedCompanies } from '../useManagedCompanies'
import { reloadMyCompanies } from '../companySelection'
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

export default function OrganizationPage({ organizations, roles, onRefresh, onDetail, onPeople, onStations, renderTransition }: OrganizationPageProps) {
  const currentRoles = roles
  const canManage = canRole(currentRoles, ['PLATFORM_SUPER_ADMIN'])
  const [locateCompany,setLocateCompany]=useState(''),[query,setQuery]=useState(''),[status,setStatus]=useState(''),[sort,setSort]=useState('name'),[renamed,setRenamed]=useState('')
  // 开通公司抽屉、超级管理员抽屉、刚开通的公司（名单里高亮 2 秒）
  const [opening,setOpening]=useState(false),[superAdminsFor,setSuperAdminsFor]=useState<{id:string;name:string}|null>(null),[fresh,setFresh]=useState<{id:string;at:number}|null>(null),[lastOpened,setLastOpened]=useState('')
  // 结果未定的开通 / 添加（编号 + 填写内容）：关掉抽屉再打开时接着核对，绝不换新编号重发
  const [openPending,setOpenPending]=useState<PendingOpening|null>(null),[superAdminPending,setSuperAdminPending]=useState<PendingSuperAdmin|null>(null)
  useEffect(()=>{if(!fresh)return;const timer=window.setTimeout(()=>setFresh(null),2000);return()=>window.clearTimeout(timer)},[fresh])
  // 新开通的公司出现在名单里时滚到可见处（名单不加筛选，靠高亮找到它）
  useEffect(()=>{if(fresh)document.querySelector<HTMLElement>('.org-page .org-link[data-fresh]')?.scrollIntoView?.({block:'nearest'})})
  // 按公司开通 AI 分析报告：只有平台超级管理员读取和修改
  const aiAccess=useAiReportAccess(currentRoles)
  const companyAccess=useContext(PermissionContext)
  const managedAllowed=canManage||Boolean(companyAccess?.is_company_permission_owner||companyAccess?.organization_permissions?.some(item=>item.is_company_permission_owner))
  const authorizationFrame=JSON.stringify([currentRoles,companyAccess])
  const management=useManagedCompanies(managedAllowed,locateCompany||query,status,sort,organizations,authorizationFrame)
  const managed=(id:string)=>!management.denied&&(canManage||Boolean(companyAccess?.is_company_permission_owner&&companyAccess.organization_id===id||companyAccess?.organization_permissions?.some(item=>item.organization_id===id&&item.is_company_permission_owner)))
  const readable=(id:string)=>operationAllowed(companyFunctionAccess(companyAccess,id),'/organizations','GET',!companyAccess?.route_permissions)
  const companyRows:CompanyRow[]=management.denied?[]:management.page?management.page.items.filter(row=>managed(row.organization_id)).map(row=>({id:row.organization_id,name:row.name,status:row.status,version:row.version,creditSubjectRef:row.credit_subject_ref,source:(row.source_type??'ADMIN_MANAGED') as CompanyRow['source'],businessType:row.business_type})):organizations.filter(item=>managedAllowed?managed(item.id):readable(item.id))
  const summary=(id:string)=>managed(id)?management.page?.items.find(row=>row.organization_id===id)?.management_summary:undefined

  const locatedRows=locateCompany?companyRows.filter(item=>item.id===locateCompany):companyRows
  const shown=management.page?locatedRows:locatedRows.filter(item=>(!status||item.status===status)&&`${item.name} ${item.id}`.includes(query.trim())).sort((a,b)=>sort==='name'?a.name.localeCompare(b.name,'zh-CN'):b.name.localeCompare(a.name,'zh-CN'))
  const refreshCompanies=()=>{management.reload();reloadMyCompanies();onRefresh?.()}
  const openedRow=(result:OpenCompanyResult):CompanyRow=>({id:result.organizationId,name:result.name,status:result.status,version:result.version,source:'ADMIN_MANAGED',businessType:result.businessType})
  // 开通成功：刷新名单并高亮这一行（不改查找框）
  const opened=(result:OpenCompanyResult)=>{setFresh({id:result.organizationId,at:Date.now()});setLastOpened(result.organizationId);refreshCompanies()}
  const people=(id:string)=>{ if(onPeople){onPeople(id);return}; const url=new URL(window.location.href);url.searchParams.set('workspace','people');url.searchParams.set('company_id',id);url.searchParams.delete('people_member_id');url.searchParams.delete('unit_id');window.location.assign(url.pathname+url.search) }
  const bases=(id:string)=>{if(onStations){onStations(id);return};const url=new URL(window.location.href);url.searchParams.set('workspace','stations');url.searchParams.set('company_id',id);url.searchParams.delete('people_member_id');url.searchParams.delete('unit_id');window.location.assign(url.pathname+url.search)}
  // 超级管理员：一位显示姓名，多位显示“示例负责人 等 3 位”
  const ownerText=(item:CompanyRow)=>{const owners=summary(item.id)?.permission_owners??[];return owners.length===0?'':owners.length===1?owners[0].display_name:`${owners[0].display_name} 等 ${owners.length} 位`}
  const ownerNames=(item:CompanyRow)=>summary(item.id)?.permission_owners.map(person=>person.display_name).join('、')
  const openDetail=(item:CompanyRow)=>onDetail({title:item.name,subtitle:'公司资料',facts:[['状态',item.status],['类型',businessTypeLabel(item.businessType)],['超级管理员',ownerNames(item)||(item.status==='INACTIVE'?'—':management.page?'还没有':'概况未读取')],['成员',summary(item.id)?String(summary(item.id)!.active_member_count)+' 人':'未读取'],['基地',summary(item.id)?String(summary(item.id)!.station_count)+' 个':'未读取'],['加入申请',summary(item.id)?summary(item.id)!.public_join_enabled?'接受申请':'未开放':'未读取']],technicalFacts:[['确权引用',item.creditSubjectRef??'未提供'],['来源',sourceLabel(item.source)]],actions:managed(item.id)?<><Button variant="primary" onClick={()=>{onDetail(null);people(item.id)}}>人员与权限</Button><Button onClick={()=>{onDetail(null);bases(item.id)}}>管理基地</Button>{canManage&&<CompanyRename id={item.id} name={item.name} version={item.version} onRenamed={name=>{onDetail(null);setRenamed(`已把“${item.name}”改名为“${name}”。`);refreshCompanies()}}/>}</>:undefined})
  const columns:TableColumn<CompanyRow>[]=[
    {key:'name',title:'公司名称',minWidth:200,render:item=><button type="button" className="org-link" data-fresh={fresh?.id===item.id||undefined} onClick={()=>openDetail(item)}><span>{item.name}</span></button>},
    {key:'owner',title:'超级管理员',minWidth:150,render:item=>{const text=ownerText(item);return text?<span title={ownerNames(item)}>{text}</span>:item.status==='INACTIVE'?'—':management.page?<span className="org-sa-count">还没有</span>:'—'}},
    {key:'type',title:'类型',width:100,render:item=>businessTypeLabel(item.businessType)},
    {key:'size',title:'成员／基地',width:150,render:item=>summary(item.id)?<span className="acc-num">{`${summary(item.id)!.active_member_count} 人 / ${summary(item.id)!.station_count} 个基地`}</span>:'—'},
    {key:'join',title:'加入申请',width:110,render:item=>summary(item.id)?summary(item.id)!.public_join_enabled?'接受申请':'未开放':'—'},
    {key:'status',title:'状态',width:110,render:item=><Pill tone={statusTone(uiText(item.status))}>{uiText(item.status)}</Pill>},
    {key:'action',title:'操作',width:420,render:item=><div className="org-actions"><Button size="sm" disabled={!managed(item.id)} onClick={()=>people(item.id)}>人员与权限</Button>{managed(item.id)&&<Button size="sm" onClick={()=>setSuperAdminsFor({id:item.id,name:item.name})}>超级管理员</Button>}{canManage&&<CompanyTypeChange id={item.id} name={item.name} businessType={item.businessType} version={item.version} onChanged={type=>{setRenamed(`已把“${item.name}”改为${businessTypeLabel(type)}。`);refreshCompanies()}}/>}<CompanyAiReportSwitch roles={currentRoles} organizationId={item.id} name={item.name} access={aiAccess}/><details className="org-more"><summary aria-label={`更多：${item.name}`}>更多</summary>{renderTransition(item,refreshCompanies,canManage)}</details></div>},
  ]
  return <section className="acc-page org-page">
    <PageHeader title="公司" actions={canManage?<Button variant="primary" disabled={management.denied} onClick={()=>setOpening(true)}>开通公司</Button>:undefined}/>
    <Toolbar label="公司筛选" end={<span className="acc-muted acc-num">{`${management.page?'当前页':'已加载档案'} ${shown.length} 家`}</span>}><TextField label="查找公司" value={query} placeholder="公司名称" onChange={e=>{setLocateCompany('');setQuery(e.target.value)}}/><Select label="状态" value={status} onChange={e=>{setLocateCompany('');setStatus(e.target.value)}} options={[{value:'',label:'全部状态'},{value:'ACTIVE',label:'已启用'},{value:'INACTIVE',label:'已停用'}]}/><Select label="排序" value={sort} onChange={e=>setSort(e.target.value)} options={[{value:'name',label:'名称升序'},{value:'-name',label:'名称降序'}]}/></Toolbar>
    {renamed&&<p className="acc-notice" role="status">{renamed}</p>}
    {management.loading&&<p className="acc-muted" role="status">正在读取公司概况…</p>}{management.error&&<p className="acc-error" role="alert">{management.error}<Button size="sm" onClick={management.reload}>重新读取概况</Button></p>}
    {(shown.length>0||!management.loading)&&<Table columns={columns} rows={shown} rowKey="id" emptyText={query.trim()||status?'没有匹配的公司。':canManage?'还没有公司。点“开通公司”开通第一家。':'没有公司。'}/>}
    {management.page&&(management.hasPrevious||management.page.has_more)&&<div className="acc-pagination"><Button disabled={!management.hasPrevious||management.loading} onClick={management.previous}>上一页</Button><span className="acc-muted">{`本页 ${management.page.items.length} 家`}</span><Button disabled={!management.page.has_more||management.loading} onClick={management.next}>下一页</Button></div>}
    <OpenCompanyDrawer open={opening} existingNames={companyRows.map(item=>item.name)} pending={openPending} onPendingChange={setOpenPending} onClose={()=>{setOpening(false);if(lastOpened)setFresh({id:lastOpened,at:Date.now()});setLastOpened('');refreshCompanies()}} onOpened={opened} onEnter={result=>{setOpening(false);setLastOpened('');openDetail(openedRow(result))}}/>
    <SuperAdminsDrawer open={superAdminsFor!==null} organization={superAdminsFor} canAdd={superAdminsFor!==null&&managed(superAdminsFor.id)} pending={superAdminPending} onPendingChange={setSuperAdminPending} onClose={()=>{setSuperAdminsFor(null);refreshCompanies()}} onChanged={refreshCompanies}/>
  </section>
}
