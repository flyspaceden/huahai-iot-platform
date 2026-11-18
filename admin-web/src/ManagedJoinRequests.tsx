import { useEffect, useState } from 'react'
import JoinApprovalEditor from './JoinApprovalEditor'
import {AssetDialog} from './AssetWorkspace'
import Identifier from './Identifier'
import { FarmClient, farmError } from './api/farm'
import type { FarmPage, FarmResource } from './farmTypes'
import { joinApplicantName, joinRequestTime } from './joinRequestDisplay'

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
  if (forbidden && !selected) return <p role="status">当前账号不能查看公司加入申请。</p>
  const visibleRows=loadedKey===key?rows:null
  return <section className="managed-join-inbox" aria-label="加入申请"><header><h2>{status==='PENDING'?'待处理加入申请':'申请处理记录'}{visibleRows && <span className="join-count">本页 {visibleRows.length} 条</span>}</h2><button className="secondary" disabled={disabled || Boolean(selected) || loading} onClick={() => { setNotice(''); reload() }}>刷新申请</button></header>
  <fieldset disabled={disabled||Boolean(selected)} className="asset-fields"><div className="asset-toolbar"><label>申请状态<select value={status} onChange={event=>{setNotice('');setStatus(event.target.value)}}><option value="PENDING">待处理</option><option value="PROCESSED">处理记录</option></select></label><label>查找申请<input type="search" maxLength={200} value={query} placeholder="姓名、公司、电话或申请编号" onChange={event=>setQuery(event.target.value)}/></label><label>排序<select value={sort} onChange={event=>setSort(event.target.value)}><option value="-created_at">最新申请</option><option value="created_at">最早申请</option></select></label></div></fieldset>
  {loading && <p role="status">正在读取加入申请…</p>}{error && <p className="form-error" role="alert">{error}</p>}{notice && <p role="status">{notice}</p>}{visibleRows && <>{visibleRows.length ? <div className="farm-table-scroll"><table><thead><tr><th>申请人姓名</th><th>所属公司</th><th>联系电话</th><th>申请编号</th><th>申请时间</th>{status==='PROCESSED'&&<th>处理结果</th>}<th>操作</th></tr></thead><tbody>{visibleRows.map(row => <tr key={row.request_id}><td data-label="申请人姓名">{joinApplicantName(row.applicant_name)}</td><td data-label="所属公司">{row.organization_name}</td><td data-label="联系电话">{row.contact_phone || '未填写'}</td><td data-label="申请编号"><Identifier value={row.request_id} label="申请编号" /></td><td data-label="申请时间">{joinRequestTime(row.created_at)}</td>{status==='PROCESSED'&&<td data-label="处理结果">{stateNames[row.status]}</td>}<td data-label="操作"><button className={row.status==='PENDING'?'primary':'secondary'} disabled={disabled || Boolean(selected)} onClick={() => { setNotice(''); setSelected(row) }}>{row.status==='PENDING'?'处理申请':'查看记录'}</button></td></tr>)}</tbody></table></div> : <p>{status==='PENDING'?'暂无待处理加入申请。':'暂无匹配的处理记录。'}</p>}{pagination && (pagination.cursor || pagination.hasMore) && <div className="farm-pagination">{back.length>0&&<button className="secondary" disabled={disabled || Boolean(selected) || loading} onClick={() => { setCursor(back.at(-1)??'');setBack(value=>value.slice(0,-1)) }}>上一页</button>}{pagination.cursor&&<button className="secondary" disabled={disabled || Boolean(selected) || loading} onClick={()=>{setBack([]);setCursor('')}}>返回首页</button>}{pagination.hasMore && <button className="secondary" disabled={disabled || Boolean(selected) || loading} onClick={() => {if(cursor!==pagination.nextCursor)setBack(value=>[...value,cursor]);setCursor(pagination.nextCursor!);setRefresh(value=>value+1)}}>下一页</button>}</div>}</>}
  {selected&&(selected.status==='PENDING'?<JoinApprovalEditor key={selected.request_id} request={selected} client={client} onPendingChange={onPendingChange} onClose={() => setSelected(null)} onSaved={result => { setSelected(null); setNotice('申请已处理，成员配置已保存。'); reload(); onSaved(result?.status==='APPROVED'?selected.organization_id:undefined) }} />:<AssetDialog title="申请处理记录" onClose={()=>setSelected(null)}><dl>{[['申请人',joinApplicantName(selected.applicant_name)],['所属公司',selected.organization_name],['申请时间',joinRequestTime(selected.created_at)],['处理结果',stateNames[selected.status]],['处理时间',typeof selected.decided_at==='string'?joinRequestTime(selected.decided_at):'未记录'],['联系电话',selected.contact_phone||'未填写'],['申请说明',String(selected.note||'未填写')],['处理说明',String(selected.decision_note||'未记录')]].map(([label,value])=><div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl><p>申请编号：<Identifier value={selected.request_id}/></p><button className="secondary" onClick={()=>setSelected(null)}>关闭记录</button></AssetDialog>)}
  </section>
}
