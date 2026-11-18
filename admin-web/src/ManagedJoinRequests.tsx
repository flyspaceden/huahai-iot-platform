import { useEffect, useState } from 'react'
import JoinApprovalEditor from './JoinApprovalEditor'
import {AssetDialog} from './AssetWorkspace'
import Identifier from './Identifier'
import { FarmClient, farmError } from './api/farm'
import type { FarmPage, FarmResource } from './farmTypes'
import { joinApplicantName, joinRequestTime } from './joinRequestDisplay'
import { Button, Pill, Select, Table, TextField, Toolbar, type TableColumn } from './design'
import './org-access.css'

type JoinRequest = FarmResource & { request_id: string; organization_id: string; organization_name: string; user_id: string; applicant_name: string | null; contact_phone: string | null; created_at: string; version: number; status: 'PENDING'|'APPROVED'|'REJECTED'|'WITHDRAWN' }
const stateNames={PENDING:'待处理',APPROVED:'已通过',REJECTED:'未通过',WITHDRAWN:'已撤回'}
const isForbidden = (error: unknown) => Boolean(error && typeof error === 'object' && 'status' in error && [401,403].includes(Number(error.status)))
export default function ManagedJoinRequests({ disabled, onPendingChange, onSaved,actorId='' }: { actorId?:string;disabled: boolean; onPendingChange: (pending: boolean) => void; onSaved: (companyId?: string) => void }) {
  const preferences=window.history.state?.huahaiJoinView, saved=actorId&&preferences?.actorId===actorId?preferences:null
  const [status,setStatus]=useState(saved?.status==='PROCESSED'?'PROCESSED':'PENDING'),[query,setQuery]=useState(String(saved?.query??'')),[search,setSearch]=useState(String(saved?.query??'')),[sort,setSort]=useState(saved?.sort==='created_at'?'created_at':'-created_at')
  const [client] = useState(() => new FarmClient()), [rows, setRows] = useState<JoinRequest[] | null>(null), [error, setError] = useState(''), [loading, setLoading] = useState(true), [forbidden, setForbidden] = useState(false), [refresh, setRefresh] = useState(0), [selected, setSelected] = useState<JoinRequest | null>(null), [notice, setNotice] = useState('')
  const [cursor, setCursor] = useState(''),[back,setBack]=useState<string[]>([]), [pagination, setPagination] = useState<{ cursor: string; nextCursor: string | null; hasMore: boolean } | null>(null)
  const key=JSON.stringify([status,search,sort]),[loadedKey,setLoadedKey]=useState('')
  const pending=selected?.status==='PENDING'
  const reload = () => { setRows(null); setPagination(null); setCursor('');setBack([]); setRefresh(value => value + 1) }
  useEffect(()=>{const timer=setTimeout(()=>setSearch(query.trim()),300);return()=>clearTimeout(timer)},[query])
  useEffect(()=>{if(actorId)window.history.replaceState({...window.history.state,huahaiJoinView:{actorId,status,query,sort}},'',window.location.href)},[actorId,status,query,sort])
  useEffect(()=>{setRows(null);setPagination(null);setCursor('');setBack([])},[key])
  useEffect(() => { onPendingChange(pending); return () => onPendingChange(false) }, [pending, onPendingChange])
  useEffect(() => {
    const controller = new AbortController(); setLoading(true); setError(''); setForbidden(false)
    const currentCursor=loadedKey===key?cursor:''
    async function load() {
      const q = new URLSearchParams({ status, limit: '10',sort }); if (currentCursor) q.set('cursor', currentCursor);if(search)q.set('q',search)
      const result = await client.request<FarmPage<JoinRequest>>('/me/managed-join-requests?' + q, 'GET', undefined, controller.signal)
      if (controller.signal.aborted) return
      if (!Array.isArray(result?.items) || typeof result.has_more !== 'boolean' || result.items.some(row => !row || ['request_id', 'organization_id', 'organization_name', 'user_id'].some(key => typeof row[key] !== 'string' || !String(row[key]).trim()) || !(status==='PENDING'?['PENDING']:['APPROVED','REJECTED','WITHDRAWN']).includes(row.status) || !Number.isSafeInteger(row.version) || row.version < 1 || !['applicant_name', 'contact_phone'].every(key => row[key] === null || typeof row[key] === 'string') || typeof row.created_at !== 'string' || joinRequestTime(row.created_at) === '时间待核对')) throw new Error('申请资料未完整读取，请重试。')
      if (new Set(result.items.map(row => row.request_id)).size !== result.items.length) throw new Error('申请列表已变化，请刷新。')
      if (result.has_more && (typeof result.next_cursor !== 'string' || !result.next_cursor || result.next_cursor === currentCursor)) throw new Error('申请分页未完成，请重试。')
      setRows(result.items);setLoadedKey(key); setPagination({ cursor:currentCursor, nextCursor: result.next_cursor, hasMore: result.has_more })
    }
    void load().catch(failure => { if (!controller.signal.aborted) { if (isForbidden(failure)) { setRows(null); setPagination(null); setForbidden(true);setSelected(row=>row?.status==='PENDING'?row:null) } setError(isForbidden(failure) ? '' : farmError(failure)) } }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [client, refresh, cursor,key])
  useEffect(() => {
    const clear = () => { setRows(null); setPagination(null); setCursor('');setBack([]); setNotice('');setSelected(row=>row?.status==='PENDING'?row:null); setRefresh(value => value + 1) }
    window.addEventListener('huahai-join-requests-changed', clear); window.addEventListener('huahai-permissions-changed', clear); window.addEventListener('huahai-admin-session-ended', clear)
    return () => { window.removeEventListener('huahai-join-requests-changed', clear); window.removeEventListener('huahai-permissions-changed', clear); window.removeEventListener('huahai-admin-session-ended', clear) }
  }, [])
  if (forbidden && !selected) return <p className="acc-muted" role="status">当前账号不能查看公司加入申请。</p>
  const visibleRows=loadedKey===key?rows:null
  const columns:TableColumn<JoinRequest>[]=[
    {key:'applicant',title:'申请人姓名',minWidth:120,render:row=>joinApplicantName(row.applicant_name)},
    {key:'company',title:'所属公司',minWidth:180,render:row=>row.organization_name},
    {key:'phone',title:'联系电话',width:140,render:row=>row.contact_phone||'未填写'},
    {key:'id',title:'申请编号',minWidth:150,render:row=><Identifier value={row.request_id} label="申请编号" />},
    {key:'time',title:'申请时间',width:170,render:row=><span className="acc-num">{joinRequestTime(row.created_at)}</span>},
    ...(status==='PROCESSED'?[{key:'result',title:'处理结果',width:110,render:(row:JoinRequest)=><Pill tone={row.status==='APPROVED'?'ok':row.status==='REJECTED'?'crit':'neutral'}>{stateNames[row.status]}</Pill>}]:[]),
    {key:'action',title:'操作',width:120,render:row=><Button size="sm" variant={row.status==='PENDING'?'primary':'secondary'} disabled={disabled || Boolean(selected)} onClick={() => { setNotice(''); setSelected(row) }}>{row.status==='PENDING'?'处理申请':'查看记录'}</Button>},
  ]
  return <section className="acc-card" aria-label="加入申请"><header className="acc-card__head"><h2 className="acc-card__title"><span>{status==='PENDING'?'待处理加入申请':'申请处理记录'}</span>{visibleRows && <Pill tone="info" dot={false}>{`本页 ${visibleRows.length} 条`}</Pill>}</h2><Button disabled={disabled || Boolean(selected) || loading} onClick={() => { setNotice(''); reload() }}>刷新申请</Button></header>
  <fieldset disabled={disabled||Boolean(selected)} className="acc-fieldset"><Toolbar label="申请筛选"><Select label="申请状态" value={status} onChange={event=>{setNotice('');setStatus(event.target.value)}} options={[{value:'PENDING',label:'待处理'},{value:'PROCESSED',label:'处理记录'}]}/><TextField label="查找申请" type="search" maxLength={200} value={query} placeholder="姓名、公司、电话或申请编号" onChange={event=>setQuery(event.target.value)}/><Select label="排序" value={sort} onChange={event=>setSort(event.target.value)} options={[{value:'-created_at',label:'最新申请'},{value:'created_at',label:'最早申请'}]}/></Toolbar></fieldset>
  {loading && <p className="acc-muted" role="status">正在读取加入申请…</p>}{error && <p className="acc-error" role="alert">{error}</p>}{notice && <p className="acc-notice" role="status">{notice}</p>}{visibleRows && <>{visibleRows.length ? <Table columns={columns} rows={visibleRows} rowKey="request_id" /> : <p className="acc-muted">{status==='PENDING'?'暂无待处理加入申请。':'暂无匹配的处理记录。'}</p>}{pagination && (pagination.cursor || pagination.hasMore) && <div className="acc-pagination">{back.length>0&&<Button disabled={disabled || Boolean(selected) || loading} onClick={() => { setCursor(back.at(-1)??'');setBack(value=>value.slice(0,-1)) }}>上一页</Button>}{pagination.cursor&&<Button disabled={disabled || Boolean(selected) || loading} onClick={()=>{setBack([]);setCursor('')}}>返回首页</Button>}{pagination.hasMore && <Button disabled={disabled || Boolean(selected) || loading} onClick={() => {if(cursor!==pagination.nextCursor)setBack(value=>[...value,cursor]);setCursor(pagination.nextCursor!);setRefresh(value=>value+1)}}>下一页</Button>}</div>}</>}
  {selected&&(selected.status==='PENDING'?<JoinApprovalEditor key={selected.request_id} request={selected} client={client} onPendingChange={onPendingChange} onClose={() => setSelected(null)} onSaved={result => { setSelected(null); setNotice('申请已处理，成员配置已保存。'); reload(); onSaved(result?.status==='APPROVED'?selected.organization_id:undefined) }} />:<AssetDialog title="申请处理记录" onClose={()=>setSelected(null)}><dl className="acc-facts">{[['申请人',joinApplicantName(selected.applicant_name)],['所属公司',selected.organization_name],['申请时间',joinRequestTime(selected.created_at)],['处理结果',stateNames[selected.status]],['处理时间',typeof selected.decided_at==='string'?joinRequestTime(selected.decided_at):'未记录'],['联系电话',selected.contact_phone||'未填写'],['申请说明',String(selected.note||'未填写')],['处理说明',String(selected.decision_note||'未记录')]].map(([label,value])=><div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl><p className="acc-muted">申请编号：<Identifier value={selected.request_id}/></p><div className="acc-actions"><Button onClick={()=>setSelected(null)}>关闭记录</Button></div></AssetDialog>)}
  </section>
}
