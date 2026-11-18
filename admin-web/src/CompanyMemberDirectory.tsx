import { useEffect, useRef, useState } from 'react'
import { FarmClient, farmError } from './api/farm'
import type { FarmPage, FarmResource } from './farmTypes'

export type DirectoryMember = FarmResource & { membership_id: string; display_name: string; role_code: string; status: string; is_company_permission_owner?: boolean; scope_mode?: string; farm_access_summary?:{state:string;scope:string;active_scope_count:number;inactive_reason?:string}; joined_at?: string; created_at?: string }
const roles: Record<string,string> = { FARMER:'成员', MANAGER:'生产管理员', PHOTO_MANAGER:'照片管理人员', COMPANY_ADMIN:'业务管理人员' }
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
  return <section className="farm-section" aria-label="公司成员"><div className="asset-toolbar">
    <label>查找成员<input type="search" maxLength={200} value={query} placeholder={company?'姓名或人员编号':'姓名、公司或人员编号'} onChange={e=>setQuery(e.target.value)}/></label>
    <label>状态<select value={status} onChange={e=>setStatus(e.target.value)}><option value="">全部状态</option><option value="ACTIVE">正常使用</option><option value="SUSPENDED">已停用</option><option value="LEFT">已离开</option></select></label>
    <label>职责<select value={role} onChange={e=>setRole(e.target.value)}><option value="">全部职责</option>{Object.entries(roles).map(([value,label])=><option value={value} key={value}>{label}</option>)}</select></label>
    {Boolean(stations.length)&&<label>基地<select value={station} onChange={e=>{setStation(e.target.value);setUnit('')}}><option value="">全部基地</option>{stations.map(row=><option key={String(row.station_id)} value={String(row.station_id)}>{String(row.name)}</option>)}</select></label>}
    {Boolean(units.length)&&<label>塘口／地块<select value={unit} onChange={e=>setUnit(e.target.value)}><option value="">全部塘口／地块</option>{units.filter(row=>!station||row.station_id===station).map(row=><option key={String(row.unit_id)} value={String(row.unit_id)}>{String(stations.find(item=>item.station_id===row.station_id)?.name??'')} / {String(row.name)}</option>)}</select></label>}
    <label>账号关联<select value={identity} onChange={e=>setIdentity(e.target.value)}><option value="">全部成员</option><option value="APP_SEPARATE">未关联后台账号</option><option value="IAM_SEPARATE">已关联后台账号</option></select></label>
    <label>排序<select value={sort} onChange={e=>setSort(e.target.value)}><option value="-joined_at">最近加入</option><option value="joined_at">最早加入</option><option value="name">姓名升序</option><option value="-name">姓名降序</option></select></label>
  </div>{loading&&<p role="status">正在读取成员…</p>}{error&&<p role="alert" className="form-error">{error}<button onClick={()=>setRetry(v=>v+1)}>重新读取</button></p>}
  {active&&<><div className="table-frame"><table><caption>公司成员</caption><thead><tr><th>姓名</th>{!company&&<th>公司</th>}<th>职责</th><th>可访问范围</th><th>状态</th><th>操作</th></tr></thead><tbody>{active.items.map(row=><tr key={row.membership_id}><td data-label="姓名">{row.display_name||'未填写姓名'}{typeof row.applicant_name==='string'&&row.applicant_name&&row.applicant_name!==row.display_name&&<small>申请名：{row.applicant_name}</small>}</td>{!company&&<td data-label="公司">{String(row.organization_name??'公司名称待核对')}</td>}<td data-label="职责">{row.is_company_permission_owner?'公司总管理员':roles[row.role_code]||'成员'}</td><td data-label="可访问范围">{row.farm_access_summary?.inactive_reason==='COMPANY_INACTIVE'?'公司已停用':row.status!=='ACTIVE'||row.farm_access_summary?.state==='INACTIVE'?'已停止访问':row.farm_access_summary?.scope==='UNCONFIGURED'?'未配置工作范围':row.is_company_permission_owner||row.scope_mode==='ALL_COMPANY'?'公司全部范围':`指定范围${row.farm_access_summary?.active_scope_count ? ' · '+row.farm_access_summary.active_scope_count+' 项':''}`}</td><td data-label="状态">{row.status==='ACTIVE'?(row.farm_access_summary?.inactive_reason==='COMPANY_INACTIVE'?'公司已停用':row.farm_access_summary?.state==='INACTIVE'?'访问已停止':'正常使用'):row.status==='LEFT'?'已离开':'已停用'}</td><td data-label="操作"><button className="secondary" disabled={loading||Boolean(error)} onClick={()=>onSelect(row)}>查看与设置</button></td></tr>)}</tbody></table></div>{!active.items.length&&<p>没有匹配的成员。</p>}
  <div className="farm-pagination"><button disabled={!back.length||loading} onClick={()=>{setCursor(back.at(-1)??'');setBack(v=>v.slice(0,-1))}}>上一页</button><span>本页 {active.items.length} 人</span><button disabled={!active.has_more||loading} onClick={()=>{if(cursor!==active.next_cursor)setBack(v=>[...v,cursor]);setCursor(active.next_cursor??'');setRetry(value=>value+1)}}>下一页</button></div></>}
  </section>
}
