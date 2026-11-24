import { useEffect, useRef, useState } from 'react'
import { FarmClient, farmError } from './api/farm'
import type { FarmPage, FarmResource } from './farmTypes'
import { Button, Pill, Select, Table, TextField, Toolbar, type TableColumn } from './design'
import './org-access.css'
import { ROLE_LABELS, ROLE_ORDER, roleLabel } from './roles/roles.api'

export type DirectoryMember = FarmResource & { membership_id: string; display_name: string; role_code: string; status: string; is_company_permission_owner?: boolean; scope_mode?: string; farm_access_summary?:{state:string;scope:string;active_scope_count:number;inactive_reason?:string}; joined_at?: string; created_at?: string }
// 筛选用的职责（7 个）；旧数据 PHOTO_MANAGER 显示为养殖员
const roles: Record<string,string> = Object.fromEntries(ROLE_ORDER.map(code => [code, ROLE_LABELS[code]]))
export default function CompanyMemberDirectory({client,company,refresh,onSelect,stations=[],units=[],actorId='',historyActorId=actorId}:{client:FarmClient;company:string;refresh:number;actorId?:string;historyActorId?:string;stations?:FarmResource[];units?:FarmResource[];onSelect:(row:DirectoryMember)=>void}) {
  const preferenceKey=company?'huahaiCompanyMemberViews':'huahaiGlobalMemberViews'
  const saved=useRef<Record<string,unknown>>((()=>{const value=window.history.state?.[preferenceKey];return historyActorId&&value?.actorId===historyActorId?value.views?.[company]??{}:{}})())
  const savedText=(key:string,fallback='')=>typeof saved.current[key]==='string'?String(saved.current[key]):fallback
  const [query,setQuery]=useState(savedText('query')),[search,setSearch]=useState(savedText('query')),[status,setStatus]=useState(savedText('status')),[role,setRole]=useState(savedText('role')),[sort,setSort]=useState(savedText('sort','-joined_at')),[cursor,setCursor]=useState(savedText('cursor')),[back,setBack]=useState<string[]>(Array.isArray(saved.current.back)?saved.current.back.filter((value):value is string=>typeof value==='string'):[])
  const [station,setStation]=useState(savedText('station')),[unit,setUnit]=useState(savedText('unit')),[identity,setIdentity]=useState(savedText('identity'))
  const [page,setPage]=useState<FarmPage<DirectoryMember>|null>(null),[loading,setLoading]=useState(true),[error,setError]=useState(''),[retry,setRetry]=useState(0)
  useEffect(()=>{const timer=setTimeout(()=>setSearch(query.trim()),300);return()=>clearTimeout(timer)},[query])
  useEffect(()=>{if(!historyActorId)return;const value=window.history.state?.[preferenceKey],views=value?.actorId===historyActorId?value.views??{}:{};window.history.replaceState({...window.history.state,[preferenceKey]:{actorId:historyActorId,views:{...views,[company]:{query,status,role,sort,station,unit,identity,cursor,back}}}},'',window.location.href)},[historyActorId,company,query,status,role,sort,station,unit,identity,cursor,back,preferenceKey])
  const key=JSON.stringify([company,search,status,role,sort,refresh,station,unit,identity])
  const [loadedKey,setLoadedKey]=useState(key),previousKey=useRef(key)
  useEffect(()=>{if(previousKey.current===key)return;previousKey.current=key;setCursor('');setBack([]);setPage(null)},[key])
  useEffect(()=>{
    const controller=new AbortController();setLoading(true);setError('')
    // 新筛选不携带旧游标。
    const currentCursor=loadedKey===key?cursor:''
    const q=new URLSearchParams({limit:'30',sort});if(station)q.set('station_id',station);if(unit)q.set('unit_id',unit);if(identity)q.set('identity_kind',identity);if(search)q.set('q',search);if(status)q.set('status',status);if(role)q.set('role_code',role);if(currentCursor)q.set('cursor',currentCursor)
    client.request<FarmPage<DirectoryMember>>(`${company?'/organizations/'+encodeURIComponent(company)+'/members':'/me/managed-members'}?${q}`,'GET',undefined,controller.signal,actorId||undefined).then(result=>{
      if(controller.signal.aborted)return
      if(!Array.isArray(result?.items)||typeof result.has_more!=='boolean'||result.items.some(row=>!row||typeof row.membership_id!=='string'||!row.membership_id||typeof row.display_name!=='string'||!['ACTIVE','SUSPENDED','LEFT'].includes(row.status)||!company&&(typeof row.organization_id!=='string'||!row.organization_id||typeof row.organization_name!=='string'))||result.has_more&&(typeof result.next_cursor!=='string'||!result.next_cursor||result.next_cursor===currentCursor))throw new Error('成员列表未完整读取，请重试。')
      setPage(result);setLoadedKey(key)
    }).catch(failure=>{if(!controller.signal.aborted){if(currentCursor&&failure&&typeof failure==='object'&&'reasonCode'in failure&&failure.reasonCode==='CURSOR_INVALID'){setCursor('');setBack([]);setPage(null);return}if(failure&&typeof failure==='object'&&'status' in failure&&[401,403].includes(Number(failure.status)))setPage(null);setError(farmError(failure))}}).finally(()=>{if(!controller.signal.aborted)setLoading(false)})
    return()=>controller.abort()
  },[client,company,key,cursor,retry])
  useEffect(()=>{const invalidate=()=>{setPage(null);setLoadedKey('');setRetry(value=>value+1)};window.addEventListener('huahai-permissions-changed',invalidate);return()=>window.removeEventListener('huahai-permissions-changed',invalidate)},[])
  const active=loadedKey===key?page:null
  const scopeText=(row:DirectoryMember)=>row.farm_access_summary?.inactive_reason==='COMPANY_INACTIVE'?'公司已停用':row.status!=='ACTIVE'||row.farm_access_summary?.state==='INACTIVE'?'已停止访问':row.farm_access_summary?.scope==='UNCONFIGURED'?'未配置工作范围':row.is_company_permission_owner||row.scope_mode==='ALL_COMPANY'?'公司全部范围':`指定范围${row.farm_access_summary?.active_scope_count ? ' · '+row.farm_access_summary.active_scope_count+' 项':''}`
  const statusText=(row:DirectoryMember)=>row.status==='ACTIVE'?(row.farm_access_summary?.inactive_reason==='COMPANY_INACTIVE'?'公司已停用':row.farm_access_summary?.state==='INACTIVE'?'访问已停止':'正常使用'):row.status==='LEFT'?'已离开':'已停用'
  const columns:TableColumn<DirectoryMember>[]=[
    {key:'name',title:'姓名',minWidth:160,render:row=><div className="acc-member-name"><span>{row.display_name||'未填写姓名'}</span>{typeof row.applicant_name==='string'&&row.applicant_name&&row.applicant_name!==row.display_name&&<small>申请名：{row.applicant_name}</small>}</div>},
    ...(!company?[{key:'company',title:'公司',minWidth:180,render:(row:DirectoryMember)=>String(row.organization_name??'公司名称待核对')}]:[]),
    {key:'role',title:'职责',width:130,render:row=>row.is_company_permission_owner?ROLE_LABELS.COMPANY_ADMIN:roleLabel(row.role_code)},
    {key:'scope',title:'可访问范围',minWidth:150,render:row=>scopeText(row)},
    {key:'status',title:'状态',width:120,render:row=>{const text=statusText(row);return <Pill tone={text==='正常使用'?'ok':row.status==='LEFT'?'neutral':'warn'}>{text}</Pill>}},
    {key:'action',title:'操作',width:130,render:row=><Button size="sm" disabled={loading||Boolean(error)} onClick={()=>onSelect(row)}>查看与设置</Button>},
  ]
  return <section className="acc-stack" aria-label="公司成员"><Toolbar label="成员筛选">
    <TextField label="查找成员" type="search" maxLength={200} value={query} placeholder={company?'姓名':'姓名或公司'} onChange={e=>setQuery(e.target.value)}/>
    <Select label="状态" value={status} onChange={e=>setStatus(e.target.value)} options={[{value:'',label:'全部状态'},{value:'ACTIVE',label:'正常使用'},{value:'SUSPENDED',label:'已停用'},{value:'LEFT',label:'已离开'}]}/>
    <Select label="职责" value={role} onChange={e=>setRole(e.target.value)} options={[{value:'',label:'全部职责'},...Object.entries(roles).map(([value,label])=>({value,label}))]}/>
    {Boolean(stations.length)&&<Select label="基地" value={station} onChange={e=>{setStation(e.target.value);setUnit('')}} options={[{value:'',label:'全部基地'},...stations.map(row=>({value:String(row.station_id),label:String(row.name)}))]}/>}
    {Boolean(units.length)&&<Select label="塘口／地块" value={unit} onChange={e=>setUnit(e.target.value)} options={[{value:'',label:'全部塘口／地块'},...units.filter(row=>!station||row.station_id===station).map(row=>({value:String(row.unit_id),label:`${String(stations.find(item=>item.station_id===row.station_id)?.name??'')} / ${String(row.name)}`}))]}/>}
    <Select label="账号关联" value={identity} onChange={e=>setIdentity(e.target.value)} options={[{value:'',label:'全部成员'},{value:'APP_SEPARATE',label:'未关联后台账号'},{value:'IAM_SEPARATE',label:'已关联后台账号'}]}/>
    <Select label="排序" value={sort} onChange={e=>setSort(e.target.value)} options={[{value:'-joined_at',label:'最近加入'},{value:'joined_at',label:'最早加入'},{value:'name',label:'姓名升序'},{value:'-name',label:'姓名降序'}]}/>
  </Toolbar>{loading&&<p className="acc-muted" role="status">正在读取成员…</p>}{error&&<p role="alert" className="acc-error">{error}<Button size="sm" onClick={()=>setRetry(v=>v+1)}>重新读取</Button></p>}
  {active&&<><Table label="公司成员" columns={columns} rows={active.items} rowKey="membership_id" emptyText="没有匹配的成员。"/>
  <div className="acc-pagination"><Button disabled={!back.length||loading} onClick={()=>{setCursor(back.at(-1)??'');setBack(v=>v.slice(0,-1))}}>上一页</Button><span className="acc-muted">{`本页 ${active.items.length} 人`}</span><Button disabled={!active.has_more||loading} onClick={()=>{if(cursor!==active.next_cursor)setBack(v=>[...v,cursor]);setCursor(active.next_cursor??'');setRetry(value=>value+1)}}>下一页</Button></div></>}
  </section>
}
