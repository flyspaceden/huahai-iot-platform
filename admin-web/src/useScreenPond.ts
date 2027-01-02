import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { request } from './api/http'
import { sessionCoordinator } from './api/sessionCoordinator'
import { forgetScreenPond, isFieldUnit, rememberScreenPond, restoreScreenPond, screenPondMemoKey, screenPondStore } from './screenPondSelection'
import { parseScreenFieldSnapshot, type ScreenFieldSnapshot } from './screenFieldData'
import { parseScreenPondCatalog, parseScreenPondCritical, parseScreenPondSnapshot, type ScreenPondCatalog, type ScreenPondCritical, type ScreenPondSnapshot } from './screenPondData'
import type { AuthenticatedUser } from './types'
const failed = (error: unknown) => error instanceof Error && error.message!=='SCREEN_POND_SCOPE_CHANGED' && /AUTH|FORBIDDEN|SCOPE|HTTP_40[134]/.test(error.message)
export const screenPondError = (error: unknown, field = false) => error instanceof Error && /SOURCE.*(AMBIGUOUS|REQUIRED)|PHYSICAL.*REQUIRED/.test(error.message) ? '请选择明确的探头来源后重试' : error instanceof Error && /SCOPE_CHANGED/.test(error.message) ? (field ? '权限或配置已变化，正在重新读取目录' : '权限或配置已变化，正在重新读取目录') : failed(error) ? '当前范围已无权查看，请重新进入授权目录' : error instanceof Error && /RESPONSE_INVALID/.test(error.message) ? '数据核验未通过，请重新读取' : '读取暂未成功，请重试'
/** 地块快照 60 秒刷一次（土壤探头几分钟才报一次）；塘口仍 5 秒。 */
export const FIELD_POLL_MS = 60_000
export function useScreenPond({ station, organization, account, permissionVersion, enabled }: { station: string; organization?: string; account?: AuthenticatedUser; permissionVersion: string; enabled: boolean }) {
 const scope=useMemo(()=>({station,organization,account,permissionVersion,epoch:sessionCoordinator.epoch}),[station,organization,account,permissionVersion,enabled])
 const scopeRef=useRef(scope);scopeRef.current=scope
 const [catalogState,setCatalog]=useState<{scope:typeof scope;data:ScreenPondCatalog}|null>(null),[selection,setSelection]=useState<{scope:typeof scope;id:string}|null>(null),[snapshotState,setSnapshot]=useState<{scope:typeof scope;unit:string;data:ScreenPondSnapshot}|null>(null),[criticalState,setCritical]=useState<{scope:typeof scope;excluded:string;data:ScreenPondCritical}|null>(null),[fieldState,setField]=useState<{scope:typeof scope;unit:string;data:ScreenFieldSnapshot}|null>(null)
 const [blocked,setBlocked]=useState<typeof scope|null>(null),[retry,setRetry]=useState(0),[directoryError,setDirectoryError]=useState(''),[snapshotError,setSnapshotError]=useState(''),[criticalError,setCriticalError]=useState(''),[catalogBusy,setCatalogBusy]=useState(false)
 const catalogRef=useRef<ScreenPondCatalog|null>(null),memoKey=useRef(''),mismatch=useRef('')
 const catalog=enabled && blocked!==scope && catalogState?.scope===scope ? catalogState.data : null
 const selected=catalog && selection?.scope===scope && catalog.items.some(unit=>unit.unit_id===selection.id) ? selection.id : ''
 const fingerprint=catalog?.scope_fingerprint
 // 选中的是地块：快照走地块结构、60 秒刷新；严重预警不带排除参数（排除参数只认塘口）
 const selectedField=Boolean(selected&&isFieldUnit(catalog?.items.find(unit=>unit.unit_id===selected)))
 const field=catalog && fieldState?.scope===scope && fieldState.unit===selected && fieldState.data.scope_fingerprint===fingerprint ? fieldState.data : null
 const snapshot=catalog && snapshotState?.scope===scope && snapshotState.unit===selected && snapshotState.data.scope_fingerprint===fingerprint ? snapshotState.data : null
 const critical=catalog && criticalState?.scope===scope && criticalState.excluded===selected && criticalState.data.scope_fingerprint===fingerprint ? criticalState.data : null
 useEffect(()=>{ const stop=(event:Event)=>{const current=scopeRef.current;catalogRef.current=null;setBlocked(current);setCatalog(null);setSnapshot(null);setField(null);setCritical(null);if(event.type==='huahai-screen-access-ended')forgetScreenPond(screenPondStore(),memoKey.current)};for(const name of ['huahai-admin-session-ended','huahai-screen-access-ended','huahai-permissions-changed'])window.addEventListener(name,stop);return()=>{for(const name of ['huahai-admin-session-ended','huahai-screen-access-ended','huahai-permissions-changed'])window.removeEventListener(name,stop)}},[])
 useEffect(()=>{
  let active=true,timer:ReturnType<typeof setTimeout>|undefined;const controller=new AbortController();catalogRef.current=null;memoKey.current='';setCatalog(null);setSelection(previous=>previous?.scope===scope?previous:null);setSnapshot(null);setField(null);setCritical(null);setDirectoryError('');setSnapshotError('');setCriticalError('')
  if(!enabled || blocked===scope)return()=>{active=false;controller.abort()}
  const current=()=>active&&scopeRef.current===scope
  const load=async()=>{if(document.hidden){timer=setTimeout(()=>void load(),30000);return}setCatalogBusy(true);try{const next=parseScreenPondCatalog(await request<unknown>('/screens/'+encodeURIComponent(station)+'/ponds',{signal:controller.signal}),station,organization);if(!current())return;catalogRef.current=next;memoKey.current=screenPondMemoKey(next.viewer_id,next.organization_id,next.station_id);const remembered=restoreScreenPond(screenPondStore(),memoKey.current,next.items);setCatalog({scope,data:next});setSelection(previous=>{
    if(previous?.scope===scope)return {scope,id:next.items.some(unit=>unit.unit_id===previous.id)?previous.id:''}
    return {scope,id:remembered}
   });setDirectoryError('')}catch(error){if(current()){catalogRef.current=null;setCatalog(null);setSnapshot(null);setCritical(null);setDirectoryError(screenPondError(error));if(failed(error)){forgetScreenPond(screenPondStore(),memoKey.current);setBlocked(scope)}}}finally{if(current()){setCatalogBusy(false);timer=setTimeout(()=>void load(),30000)}}};void load();return()=>{active=false;controller.abort();if(timer)clearTimeout(timer)}
 },[scope,enabled,retry,blocked])
 useEffect(()=>{
  let active=true,timer:ReturnType<typeof setTimeout>|undefined;const controller=new AbortController(),delay=selectedField?FIELD_POLL_MS:5000;setSnapshot(null);setField(null);setSnapshotError('');if(!catalog||!selected)return()=>{active=false;controller.abort()}
  const current=()=>active&&scopeRef.current===scope&&catalogRef.current?.scope_fingerprint===catalog.scope_fingerprint
  const load=async()=>{if(document.hidden){timer=setTimeout(()=>void load(),delay);return}try{const raw=await request<unknown>('/screens/'+encodeURIComponent(station)+'/ponds/'+encodeURIComponent(selected)+'/snapshot?include_history=false',{signal:controller.signal});if(selectedField){const next=parseScreenFieldSnapshot(raw,catalog,selected);if(current()){setField({scope,unit:selected,data:next});setSnapshotError('')}}else{const next=parseScreenPondSnapshot(raw,catalog,selected);if(current()){setSnapshot({scope,unit:selected,data:next});setSnapshotError('')}}}catch(error){if(current()){setSnapshot(null);setField(null);setSnapshotError(screenPondError(error,selectedField));if(error instanceof Error&&error.message==='SCREEN_POND_SCOPE_CHANGED'&&mismatch.current!==catalog.scope_fingerprint){mismatch.current=catalog.scope_fingerprint;catalogRef.current=null;setCatalog(null);setCritical(null);setRetry(value=>value+1)}else if(failed(error)){forgetScreenPond(screenPondStore(),memoKey.current);setBlocked(scope)}}}finally{if(current())timer=setTimeout(()=>void load(),delay)}};void load();return()=>{active=false;controller.abort();if(timer)clearTimeout(timer)}
 },[scope,station,selected,selectedField,fingerprint,catalog?.revision_id])
 useEffect(()=>{
  let active=true,timer:ReturnType<typeof setTimeout>|undefined;const controller=new AbortController();setCritical(null);setCriticalError('');if(!catalog)return()=>{active=false;controller.abort()}
  const current=()=>active&&scopeRef.current===scope&&catalogRef.current?.scope_fingerprint===catalog.scope_fingerprint
  const load=async()=>{if(document.hidden){timer=setTimeout(()=>void load(),5000);return}try{const excluded=selectedField?'':selected,query=excluded?'?exclude_unit_id='+encodeURIComponent(excluded):'',next=parseScreenPondCritical(await request<unknown>('/screens/'+encodeURIComponent(station)+'/pond-critical-alerts'+query,{signal:controller.signal}),catalog,excluded);if(current()){setCritical({scope,excluded:selected,data:next});setCriticalError('')}}catch(error){if(current()){setCritical(null);setCriticalError(screenPondError(error,selectedField));if(error instanceof Error&&error.message==='SCREEN_POND_SCOPE_CHANGED'&&mismatch.current!==catalog.scope_fingerprint){mismatch.current=catalog.scope_fingerprint;catalogRef.current=null;setCatalog(null);setSnapshot(null);setField(null);setRetry(value=>value+1)}else if(failed(error)){forgetScreenPond(screenPondStore(),memoKey.current);setBlocked(scope)}}}finally{if(current())timer=setTimeout(()=>void load(),5000)}};void load();return()=>{active=false;controller.abort();if(timer)clearTimeout(timer)}
 },[scope,station,selected,selectedField,fingerprint,catalog?.revision_id])
 const invalidate=useCallback((expectedFingerprint:string)=>{
  if(!enabled||scopeRef.current!==scope||catalogRef.current?.scope_fingerprint!==expectedFingerprint||mismatch.current===expectedFingerprint)return
  mismatch.current=expectedFingerprint;catalogRef.current=null;setCatalog(null);setSnapshot(null);setField(null);setCritical(null);setRetry(value=>value+1)
 },[scope,enabled])
 const select=(id:string)=>{if(!catalog||catalogState?.scope!==scope||blocked===scope||id&&!catalog.items.some(unit=>unit.unit_id===id))return;if(id)rememberScreenPond(screenPondStore(),memoKey.current,id,catalog.items);else forgetScreenPond(screenPondStore(),memoKey.current);setSelection({scope,id});setSnapshot(null);setField(null);setCritical(null)}
 // 基地里有地块时提示改成“塘口或地块”（只有地块时只说地块）；只有塘口时保持原文
 const kinds=!catalog?.items.some(isFieldUnit)?'塘口':catalog.items.some(unit=>!isFieldUnit(unit))?'塘口或地块':'地块'
 const message=!enabled?'大屏尚未发布':blocked===scope?'当前范围已无权查看，请重新进入授权目录':!catalog?directoryError||'正在读取塘口和地块…':!catalog.items.length?'本基地暂无获授权的塘口或地块':!selected?'请选择'+kinds+'查看数据':snapshotError||(selectedField?(!field?'正在读取本地块数据…':''):!snapshot?'正在读取本塘数据…':'')
 return {catalog,selected,selectedField,field,snapshot,critical,snapshotError,criticalError,message,catalogBusy,select,invalidate,refresh:()=>{mismatch.current='';setRetry(value=>value+1)},scope}
}
