import { useAdminPond,usePondApi } from './AdminPondContext'
import { usePermissionCheck } from './PermissionContext'
import { useEffect, useRef, useState } from 'react'
import { adminApi } from './api'
import type { Station } from './types'
import { GatewaySerial } from './gatewaySerial'
import type { DeviceProbe, Installation } from './gatewaySerial'
import { UNREVIEWED_BOX, bundleLabel, bundlesFor, legacyEd1, matchModel, modelSummary, type BoxModel } from './boxModels'
import { NO_WIFI, wifiFailure, wifiProblem, type Wifi } from './boxWifi'
import WifiFields from './deviceBoard/WifiFields'
import { devicesApi, type BoxLookup } from './devices/devices.api'
import { uiError } from './uiError'
import { SerialPortHint, SerialPortTroubleshoot, noPortChosen } from './SerialPortHelp'
import {gatewayCreateStorageKey,parseGatewayCreateRecovery,readGatewayCreateRecovery,type GatewayCreateRecovery,type GatewayCreateScope} from './gatewayOnboardingRecovery'
import './gateway-onboarding.css'
import { Button, PageHeader, Select, Table, TextField } from './design'

async function readWithDeadline<T>(read:(signal:AbortSignal)=>Promise<T>):Promise<T>{
 const controller=new AbortController(),timer=window.setTimeout(()=>controller.abort(),12000)
 let cancel!:()=>void
 const expired=new Promise<never>((_,reject)=>{cancel=()=>reject(controller.signal.reason);controller.signal.addEventListener('abort',cancel,{once:true})})
 try{return await Promise.race([read(controller.signal),expired])}
 finally{window.clearTimeout(timer);controller.signal.removeEventListener('abort',cancel)}
}

export type OnboardingSession = Session
type Session = {initial_access?:boolean;unit_id:string;control_eligible:false;assignment_basis:string; id: string; gateway_id: string; station_id: string; phase: string; version: number; name: string; install_position: string; error_code: string | null; ready_at: string | null }
type Bundle = BoxModel & { bundle_id: string; version: string; latest?: boolean }
/**
 * 先认盒子（detect）认出来的一台。verdict：INSTALL 可以装或接着装；NO_PROGRAM 这个型号没有安装程序；
 * OTHER_BOX 接上的不是正在装的那台；BLOCKED 已经登记过等，看 lookup。只有 INSTALL 时串口还开着。
 */
/** 从列表点“接着装”的那台；session_id 是它最近一次安装。 */
export type WantedBox = { gateway_id: string; session_id: string | null; name: string }
export type DetectedBox = { uid: string; model: BoxModel; lookup: BoxLookup; verdict: 'INSTALL' | 'NO_PROGRAM' | 'OTHER_BOX' | 'BLOCKED' }
export const onboardingLabels: Record<string, string> = { DRAFT: '等待连接盒子', DETECTED: '设备检测通过', PROVISIONING: '正在准备设备身份', INSTALL_READY: '可以开始安装', INSTALLING: '安装尚待确认', WAITING_DEVICE: '等待盒子上线', READY: '网关已就绪', CANCEL_PENDING: '正在取消接入', CANCELLED: '已取消', EXPIRED: '接入会话已过期' }
export const onboardingFinal = new Set(['READY', 'CANCELLED', 'EXPIRED'])
const labels = onboardingLabels, final = onboardingFinal
const onboardingErrors: Record<string, string> = { GATEWAY_CREATE_STORAGE_UNAVAILABLE: '恢复记录暂不能保存，本次未提交。请保持页面并重试。', GATEWAY_CREATE_PENDING: '上次创建结果待确认，请继续原请求。', ONBOARDING_NOT_CONFIGURED: '网关自助接入服务尚未配置。', ONBOARDING_DELIVERY_DISABLED: '安装服务尚未配置。', ONBOARDING_DELIVERY_EXPIRED: '安装包已过期，请再点一次安装。', ONBOARDING_EXISTING_GATEWAY: '这台网关已有接入身份，请使用维护流程。', ONBOARDING_HARDWARE_ALREADY_BOUND: '盒子已有绑定，请核对目标设备。', ONBOARDING_ALREADY_STARTED: '这台盒子有人正在装，或上一次还在收尾，请过一会儿重新连接。', ONBOARDING_DEVICE_NOT_COMPATIBLE: '接上的和登记的不是同一台盒子，请换回原来那台。', RATE_LIMITED: '查得太频繁了，请过几分钟再试。', VERSION_CONFLICT: '接入进度已变化，正在刷新，请核对后继续。', ONBOARDING_SESSION_CLOSED: '会话已完成、取消或过期，请刷新查看。' }
// 这几种是服务端明确没给安装包，旧 token 再发也不会成功；其余结果未知，旧 token 要留着重放
const deliveryRefused = new Set(['ONBOARDING_DELIVERY_EXPIRED', 'VERSION_CONFLICT', 'ONBOARDING_PHASE_INVALID'])
const codeOf = (e: unknown) => e && typeof e === 'object' && 'reasonCode' in e ? String(e.reasonCode) : ''
const SERIAL_LOST = '盒子连接已中断，请重新连接盒子。'
const NO_PROGRAM = '这个型号还没有安装程序，请联系平台。'
const isUuid = (value: unknown): value is string => typeof value === 'string' && /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value)
const reason = (e: unknown, fallback = '操作结果尚未确认，请保留接入档案并使用原步骤重试。') => {
  const code = e && typeof e === 'object' && 'reasonCode' in e ? String(e.reasonCode) : ''
  if (code.startsWith('AUTH_SESSION_')) { window.dispatchEvent(new Event('huahai-admin-session-ended')); return '登录已失效，请重新登录后继续。' }
  const name = e && typeof e === 'object' && 'name' in e ? String(e.name) : ''
  if (['SecurityError', 'NotAllowedError'].includes(name)) return '浏览器未允许访问盒子串口，请检查浏览器权限后重试。'
  if (['NetworkError', 'NotReadableError', 'InvalidStateError'].includes(name)) return '盒子连接已中断或暂时不可用，请检查连接与供电后使用原步骤重试。'
  return Object.prototype.hasOwnProperty.call(onboardingErrors, code) ? onboardingErrors[code] : uiError(e, fallback)
}
const token = () => btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(48)))).replaceAll('+', '-').replaceAll('/', '_').replaceAll('=', '')

export type GatewayOnboardingProps={ station?: Pick<Station, 'id' | 'code' | 'name' | 'organizationId'>; roles: string[]; onReady: () => void;accountId?:string }
export default function GatewayOnboardingWorkspace({ station, roles, onReady, accountId }: GatewayOnboardingProps) {
  const pond=useAdminPond();if(adminApi.mode==='api'&&!pond?.unit)return <p className="boundary-note">请先选择塘口</p>
  return <Onboarding key={(accountId??'')+':'+(pond?.scopeKey ?? station?.id ?? 'none')} station={station} roles={roles} onReady={onReady} accountId={accountId} />
}
/**
 * 新盒子接入的状态与操作（串口、接口、幂等、恢复记录都在这里）。旧“新增网关接入”技术页面与设备中心的安装向导共用，
 * 只换界面不换逻辑；必须在 AdminPondScope（已选塘口）内使用。
 */
export function useGatewayOnboarding({ station, roles, accountId }: GatewayOnboardingProps) {
  const pondApi=usePondApi()
  const createScope:GatewayCreateScope|null=accountId&&station?.organizationId&&station.id&&pondApi.context?.unit?{accountId,organizationId:station.organizationId,stationId:station.id,unitId:pondApi.context.unit.unit_id}:null
  const [recovery,setRecovery]=useState(()=>{try{return {pending:createScope?readGatewayCreateRecovery(createScope):null,error:''}}catch{return {pending:null,error:'上次盒子创建记录无法核对，请保留此页面并联系管理员'}}})
  const pendingCreate=useRef<GatewayCreateRecovery|null>(recovery.pending)
  const [storageWarning,setStorageWarning]=useState('')
  const [sessions, setSessions] = useState<Session[]>([]), [session, setSession] = useState<Session | null>(null)
  const [bundles, setBundles] = useState<Bundle[]>([]), [bundleId, setBundleId] = useState('')
  const [name, setName] = useState(recovery.pending?.body.name??''), [position, setPosition] = useState(recovery.pending?.body.install_position??''), [sn, setSn] = useState(recovery.pending?.body.serial_no??'')
  const [probe, setProbe] = useState<DeviceProbe | null>(null), [busy, setBusy] = useState(false)
  // 正在跑的是连接还是安装；界面据此停在对应的步骤
  const [action, setAction] = useState<'connect' | 'install' | null>(null)
  const [error, setError] = useState(''), [progress, setProgress] = useState(''), [loading, setLoading] = useState(true)
  // 串口选择窗口被取消 / 没选到串口：界面给排查清单与“重新选择”（不改串口行为）
  const [portMissing, setPortMissing] = useState(false)
  const [readError, setReadError] = useState('')
  const [bundleError,setBundleError]=useState('')
  const [confirmed, setConfirmed] = useState(false)
  const [detected, setDetected] = useState<BoxModel | null>(null), model = probe ? detected : null
  // WiFi 名称和密码只在这里和串口之间走；盒子断开、停止、取消、装完都清掉
  const [wifi, setWifi] = useState<Wifi>(NO_WIFI), [wifiError, setWifiError] = useState('')
  const changeWifi = (value: Wifi) => { setWifi(value); setWifiError('') }
  // 先认盒子、后登记：认出来到点“安装”之间还没有会话，串口要留着
  const [box, setBox] = useState<DetectedBox | null>(null), [pick, setPick] = useState<string | null>(null), [held, setHeld] = useState(false)
  /** 这个页面里登记（或重新开始）的会话 → 当时接着的盒子。 */
  const registeredFor = useRef(new Map<string, string>())
  const closedPhase = session ? final.has(session.phase) || session.phase === 'CANCEL_PENDING' : !held
  useEffect(() => { if (!probe || closedPhase) { setWifi(NO_WIFI); setWifiError('') } }, [probe, closedPhase])
  const driver = useRef<GatewaySerial | null>(null), alive = useRef(true), running = useRef(false)
  const keys = useRef(new Map<string, string>()), delivery = useRef<{ session: string; token: string; version: number } | null>(null)
  // 会话已结束或正在取消、又没有操作在跑：不再占着串口（操作进行中由它自己收尾）
  useEffect(() => {
    if (!closedPhase || busy || running.current) return
    const serial = driver.current
    if (serial) { driver.current = null; void serial.close(); setProgress('') }
    setProbe(null); setConfirmed(false)
  }, [closedPhase, busy])
  const permission = usePermissionCheck()
  const legacyWrite=roles.some(r=>['PLATFORM_SUPER_ADMIN','ORG_ADMIN','STATION_OPERATOR'].includes(r))
  const canCreate=permission('/gateway-onboardings','POST',legacyWrite),canRead=permission('/gateway-onboardings','GET',true),canMaintain=permission('/gateways/object','PATCH',legacyWrite)
  const enabled=adminApi.mode==='api'&&pondApi.context?.canWrite===true&&!!station?.id&&canCreate
  const ownCreated=useRef(new Set<string>()),loads=useRef(0),activations=useRef(0),readInFlight=useRef<Promise<void>|null>(null)
  const isInitial=(value:Session|null)=>!!value&&(value.initial_access===true||ownCreated.current.has(value.id))
  const initialPath=(path:string)=>path+(path.includes('?')?'&':'?')+'initial=true'
  const canOperate=adminApi.mode==='api'&&pondApi.context?.canWrite===true&&!recovery.pending&&!recovery.error&&(isInitial(session)?canCreate:canMaintain)
  const canAddSensors=permission('/sensors','POST',legacyWrite)
  const readyUnit=pondApi.context?.unit
  const sensorHref=station?.id&&readyUnit?.organization_id&&session?.gateway_id?'/sensor-onboarding?'+new URLSearchParams({initial:'true',organization_id:readyUnit.organization_id,station_id:station.id,unit_id:readyUnit.unit_id,gateway_id:session.gateway_id}):null
  const state = useRef(session); state.current = session
  const validSession=(value:unknown):value is Session=>{if(!value||typeof value!=='object'||Array.isArray(value))return false;const row=value as Record<string,unknown>;return typeof row.id==='string'&&!!row.id&&typeof row.gateway_id==='string'&&!!row.gateway_id&&row.station_id===station?.id&&row.unit_id===pondApi.context?.unit?.unit_id&&row.control_eligible===false&&Number.isSafeInteger(row.version)&&Number(row.version)>=1&&typeof row.phase==='string'&&Object.prototype.hasOwnProperty.call(labels,row.phase)&&typeof row.name==='string'&&typeof row.install_position==='string'}
  const clearCreate=(record:GatewayCreateRecovery)=>{
    if(!alive.current)return
    try{
      if(createScope){const key=gatewayCreateStorageKey(createScope);if(sessionStorage.getItem(key)===JSON.stringify(record))sessionStorage.removeItem(key)}
      pendingCreate.current=null;setRecovery({pending:null,error:''});setStorageWarning('')
    }catch{pendingCreate.current=null;setRecovery({pending:null,error:''});setStorageWarning('创建结果已确认，但恢复记录尚未清理；刷新后可确认原请求，不会重复创建。')}
  }
  const request = async <T,>(path: string, body: Record<string, unknown>, version?: number, beforeWrite?: () => void) => {
    const creating=path==='/gateway-onboardings'&&!body.gateway_id&&body.station_id===station?.id
    if(creating)body={station_id:body.station_id,unit_id:pondApi.context?.unit?.unit_id,name:body.name,install_position:body.install_position,serial_no:body.serial_no}
    const encoded = new TextEncoder().encode(JSON.stringify(body))
    const digest = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', encoded))).map(v => v.toString(16).padStart(2, '0')).join('')
    const target=path.startsWith('/gateway-onboardings/')&&isInitial(state.current)?initialPath(path):path
    const identity = target + digest
    if (!keys.current.has(identity)) keys.current.set(identity, crypto.randomUUID())
    let record:GatewayCreateRecovery|null=null
    const hadPending=!!pendingCreate.current
    if(creating){
      const prior=pendingCreate.current
      if(prior&&JSON.stringify(prior.body)!==JSON.stringify(body))throw Object.assign(new Error(),{reasonCode:'GATEWAY_CREATE_PENDING'})
      record=createScope?parseGatewayCreateRecovery({scope:createScope,key:prior?.key??keys.current.get(identity),body},createScope):{scope:{accountId:'',organizationId:station?.organizationId??'',stationId:station?.id??'',unitId:pondApi.context?.unit?.unit_id??''},key:prior?.key??keys.current.get(identity)!,body:body as GatewayCreateRecovery['body']}
      try{if(createScope)sessionStorage.setItem(gatewayCreateStorageKey(createScope),JSON.stringify(record))}catch{throw Object.assign(new Error(),{reasonCode:'GATEWAY_CREATE_STORAGE_UNAVAILABLE'})}
      pendingCreate.current=record;setRecovery({pending:record,error:''})
    }
    try{
      beforeWrite?.()
      const value=await pondApi.mutate<unknown>(target, 'POST', body, { version, idempotencyKey: record?.key??keys.current.get(identity) });const result=value&&typeof value==='object'&&'session'in value?(value as {session:unknown}).session:value
      if(!validSession(result))throw new Error('接入回执尚未核实，请保留原步骤重试')
      // 登记成功后这个编号就用完了：同一口塘再装一台同名的盒子要用新编号，否则会拿回上一台
      if(record){if(result.name!==record.body.name||result.install_position!==record.body.install_position)throw new Error('接入回执尚未核实，请保留原步骤重试');clearCreate(record);keys.current.delete(identity)}
      return value as T
    }catch(error){
      const code=error&&typeof error==='object'&&'reasonCode'in error?String(error.reasonCode):''
      if(record&&!hadPending&&/^(VALIDATION_FAILED|VALIDATION_ERROR|REQUEST_VALIDATION_FAILED|ROLE_FORBIDDEN|FUNCTION_FORBIDDEN|SCOPE_FORBIDDEN)$/.test(code))clearCreate(record)
      throw error
    }
  }
  const readBundles=(selected:Session,read:<T>(path:string,scoped?:boolean)=>Promise<T>)=>isInitial(selected)?read<Bundle[]>(initialPath('/gateway-install-bundles?session_id='+encodeURIComponent(selected.id))):read<Bundle[]>('/gateway-install-bundles',false)
  const refresh = async (afterWrite=false):Promise<void> => {
    const pending=readInFlight.current
    if(pending){await pending;if(afterWrite&&alive.current)await refresh();return}
    if (!station?.id || adminApi.mode !== 'api') { setLoading(false); return }
    const ticket=++loads.current,current=state.current,currentId=current?.id
    const task=(async()=>{
    const controller=new AbortController(),deadline=window.setTimeout(()=>controller.abort(),12000)
    const read=async<T,>(path:string,scoped=true):Promise<T>=>{
      controller.signal.throwIfAborted();let cancel!:()=>void
      const cancelled=new Promise<never>((_,reject)=>{cancel=()=>reject(controller.signal.reason);controller.signal.addEventListener('abort',cancel,{once:true})})
      try{return await Promise.race([scoped?pondApi.read<T>(path,controller.signal):adminApi.read<T>(path,controller.signal),cancelled])}
      finally{controller.signal.removeEventListener('abort',cancel)}
    }
    try {
      const path=`/gateway-onboardings?station_id=${station.id}`
      const [normal,initial]=await Promise.all([
        canRead?read<Session[]>(path):Promise.resolve([]),
        canCreate?read<Session[]>(initialPath(path)):Promise.resolve([]),
      ])
      if (!alive.current||ticket!==loads.current) return
      if(!Array.isArray(normal)||!Array.isArray(initial)||[...normal,...initial].some(row=>!validSession(row))||initial.some(row=>row.initial_access!==true))throw new Error('接入会话归属核验未通过，请重新读取')
      const list=[...new Map([...normal,...initial].map(row=>[row.id,row])).values()]
      setReadError('')
      setSessions(list)
      if(state.current){const fresh=list.find(s=>s.id===state.current?.id);if(fresh&&fresh.version>=state.current.version){setSession(fresh);state.current=fresh}}
      if(state.current?.id===currentId){
        const selected=state.current
        if(!selected||final.has(selected.phase)){setBundles([]);setBundleError('')}
        else try{const releases=await readBundles(selected,read);if(alive.current&&ticket===loads.current&&state.current?.id===selected.id&&!final.has(state.current.phase)){setBundles(releases);setBundleError('')}}catch{if(alive.current&&ticket===loads.current)setBundleError('安装版本暂未读取，接入进度仍可核对。请刷新后再准备安装。')}
      }
    } catch (e) { if (alive.current&&ticket===loads.current) setReadError(reason(e, '接入进度读取失败，请刷新进度。')) }
    finally { window.clearTimeout(deadline); if (alive.current&&ticket===loads.current) setLoading(false) }
    })()
    readInFlight.current=task
    try{await task}finally{if(readInFlight.current===task)readInFlight.current=null}
  }
  useEffect(() => {
    alive.current = true; void refresh()
    const timer = setInterval(() => { if (!running.current) void refresh() }, 5000)
    return () => { alive.current = false; activations.current++; clearInterval(timer); void driver.current?.close(); driver.current = null; delivery.current = null; keys.current.clear();ownCreated.current.clear();loads.current++;readInFlight.current=null }
  }, [])
  const act = async (work: () => Promise<void>,maintenance=false,kind:'connect'|'install'|null=null) => {
    const current=state.current,allowed=maintenance?canMaintain:current?(isInitial(current)?canCreate:canMaintain):canCreate
    if (running.current || adminApi.mode!=='api'||!pondApi.context?.canWrite||!allowed||(!maintenance&&current&&(final.has(current.phase)||current.phase==='CANCEL_PENDING'))) return
    // 开始任何一步现场操作都先收起“没选到串口”的清单：之后的报错照常显示（连接盒子时没选到会再打开）
    running.current = true; setBusy(true); setAction(kind); setError(''); setPortMissing(false)
    try { await work() } catch (e) { if (alive.current) setError(reason(e)) }
    finally { running.current = false; if (alive.current) { setBusy(false); setAction(null); await refresh(true) } }
  }
  const change = async (kind: string, body: Record<string, unknown> = {}) => {
    const current = state.current
    if (!current) throw new Error('请先选择接入会话。')
    const next = await request<Session>(`/gateway-onboardings/${current.id}/${kind}`, { expected_version: current.version, ...body }, current.version)
    if (alive.current) { setSession(next); state.current = next }
    return next
  }
  const submitProbe = (found: BoxModel, value: DeviceProbe) => change('probe', { hardware: value.hardware, vendor_firmware: value.vendor_firmware, uid: value.uid, free_bytes: value.free_bytes, existing_identity: value.existing_identity, previous_session_id: value.identity_session ?? value.marker ?? null, ...(found.uname_machine ? { uname_machine: found.uname_machine } : {}) })
  // 连着时意外断开：回到连接这一步，不留密码（安装进行中的断开由安装流程自己收尾）
  const watchLoss = (serial: GatewaySerial) => {
    serial.onLost = () => {
      if (!alive.current || driver.current !== serial) return
      setWifi(NO_WIFI)
      if (running.current) return
      driver.current = null; void serial.close(); setProbe(null); setConfirmed(false); setHeld(false); setProgress(''); setError(SERIAL_LOST)
    }
  }
  const connect = () => {
    if (!canOperate || busy || running.current || !state.current) return
    const selectedSession = state.current, ticket = ++activations.current
    const assertCurrent = () => {
      pondApi.assert(true)
      if (!alive.current || activations.current !== ticket || state.current?.id !== selectedSession.id || state.current.gateway_id !== selectedSession.gateway_id || final.has(state.current.phase) || state.current.phase === 'CANCEL_PENDING') throw new Error('接入状态已变化，请重新核对后连接')
    }
    // 选择器保留点击手势；此步骤不打开串口，也不停止设备程序。
    setPortMissing(false)
    const selected = GatewaySerial.choosePort()
    selected.catch(reason => { if (alive.current && noPortChosen(reason)) setPortMissing(true) })
    void act(async () => {
      const serial = await selected
      let connected = false
      try {
        assertCurrent()
        await driver.current?.close(); driver.current = null
        const fresh = await pondApi.read<Session>(isInitial(selectedSession) ? initialPath('/gateway-onboardings/' + encodeURIComponent(selectedSession.id)) : '/gateway-onboardings/' + encodeURIComponent(selectedSession.id))
        assertCurrent()
        if (!validSession(fresh) || fresh.id !== selectedSession.id || fresh.gateway_id !== selectedSession.gateway_id || fresh.version < (state.current?.version ?? selectedSession.version) || isInitial(selectedSession) && fresh.initial_access !== true) throw new Error('接入状态尚未核实，请刷新后继续')
        setSession(fresh); state.current = fresh
        if (final.has(fresh.phase) || fresh.phase === 'CANCEL_PENDING') { setProgress('接入状态已更新，请查看当前进度'); return }
        // 型号名单随安装包列表带回；页面上还没读到就现在读一次
        let known = bundles, unread = false
        if (!known.length) try { known = await readWithDeadline(signal => readBundles(fresh, (path, scoped = true) => scoped ? pondApi.read(path, signal) : adminApi.read(path, signal))) } catch { unread = true }
        assertCurrent()
        driver.current = serial
        await serial.activate(assertCurrent)
        assertCurrent()
        const machine = await serial.identify()
        assertCurrent()
        const found = matchModel(machine, known) ?? legacyEd1(machine)
        if (!found) throw new Error(unread ? '盒子型号名单暂未读取，请刷新进度后重试。' : UNREVIEWED_BOX)
        const value = await serial.probe(found)
        assertCurrent()
        if (state.current?.phase === 'DRAFT' && value.free_bytes < found.min_free_bytes) throw new Error('盒子剩余存储不够，不能安装。')
        setDetected(found)
        if (!bundlesFor(found, known).some(b => b.bundle_id === bundleId)) setBundleId('')
        setProbe(value)
        if (value.slot_recovery_required) throw new Error('盒子应用槽需要维护恢复，普通接入已暂停。')
        if (value.hardware !== found.hardware || value.vendor_firmware !== found.vendor_firmware) throw new Error(UNREVIEWED_BOX)
        if (state.current?.phase === 'DRAFT') {
          await submitProbe(found, value)
        }
        setProgress('盒子已连接，请核对型号和所属基地。'); connected = true
        if (found.network_mode === 'WIFI') watchLoss(serial)
      } finally {
        // 未完成激活或已失效的选择不保留任何端口；已连接端口留给后续安装步骤。
        if (!connected || driver.current !== serial || !alive.current || activations.current !== ticket) { await serial.close(); if (driver.current === serial) driver.current = null }
      }
    }, false, 'connect')
  }
  /**
   * 连接并认盒子：不登记、不写盒子。认出来以后问后台登记过没有；能装就留着串口等“安装”，不能装就放开。
   * 手里已经有会话时（等待中重新连接），接上的必须是同一台；wanted：从列表点名要装的那台，接上别的也先停下。
   */
  const canDetect = adminApi.mode === 'api' && pondApi.context?.canWrite === true && !!station?.id && canCreate
  const detect = (wanted: WantedBox | null = null) => {
    if (!canDetect || busy || running.current) return
    const ticket = ++activations.current, unitId = pondApi.context!.unit!.unit_id
    const assertCurrent = () => {
      pondApi.assert(true)
      if (!alive.current || activations.current !== ticket || state.current && (final.has(state.current.phase) || state.current.phase === 'CANCEL_PENDING')) throw new Error('接入状态已变化，请重新连接盒子。')
    }
    setPortMissing(false)
    const selected = GatewaySerial.choosePort()
    selected.catch(reason => { if (alive.current && noPortChosen(reason)) setPortMissing(true) })
    void act(async () => {
      const serial = await selected
      let connected = false
      try {
        assertCurrent()
        await driver.current?.close(); driver.current = null
        setBox(null); setPick(null); setProbe(null); setHeld(false); setProgress('')
        // 名单先读好再碰盒子：读不到就不用打断盒子现在的程序
        const known = await readWithDeadline(() => devicesApi.installBundles()).catch(error => { throw codeOf(error).startsWith('AUTH_') ? error : new Error('安装程序名单没有读到，请再连接一次。') })
        assertCurrent()
        driver.current = serial
        await serial.activate(assertCurrent)
        const machine = await serial.identify()
        assertCurrent()
        const found = matchModel(machine, known) ?? legacyEd1(machine)
        if (!found) throw new Error(known.length ? UNREVIEWED_BOX : NO_PROGRAM)
        const value = await serial.probe(found)
        assertCurrent()
        if (value.hardware !== found.hardware || value.vendor_firmware !== found.vendor_firmware) throw new Error(UNREVIEWED_BOX)
        const marker = [value.identity_session, value.marker].find(isUuid)
        // 有旧身份却读不出会话编号也要说明，否则后台会答“新的”
        const lookup = await devicesApi.lookupBox(unitId, { uid: value.uid, model: found.hardware, ...(marker ? { session_id: marker } : {}), ...(value.existing_identity ? { existing_identity: true } : {}) }, crypto.randomUUID())
        assertCurrent()
        const own = state.current
        const isWanted = (gatewayId: string | undefined, sessionId?: string) => !wanted || gatewayId === wanted.gateway_id || !!sessionId && sessionId === wanted.session_id
        const other = lookup.state === 'NEW' ? !!wanted && !own
          : lookup.state === 'IN_PROGRESS_MINE' || lookup.state === 'RESTARTABLE' ? !isWanted([...(own ? [own] : []), ...sessions].find(item => item.id === lookup.session_id)?.gateway_id, lookup.session_id)
            : lookup.state === 'DETACHED_SAME_BASE' && !isWanted(lookup.gateway_id)
        let verdict: DetectedBox['verdict'] = 'BLOCKED'
        if (other) verdict = 'OTHER_BOX'
        else if (lookup.state === 'IN_PROGRESS_MINE' && lookup.unit_id === unitId) {
          const fresh = await pondApi.read<Session>(initialPath('/gateway-onboardings/' + encodeURIComponent(lookup.session_id)))
          assertCurrent()
          if (!validSession(fresh) || fresh.id !== lookup.session_id || fresh.initial_access !== true) throw new Error('接入状态尚未核实，请重新连接盒子。')
          setSession(fresh); state.current = fresh
          // 已经在收尾或已完成：照会话显示，不再占着盒子
          if (final.has(fresh.phase) || fresh.phase === 'CANCEL_PENDING') return
          verdict = 'INSTALL'
        } else if (lookup.state === 'NEW' || lookup.state === 'RESTARTABLE' && lookup.unit_id === unitId) {
          // 登记了还没检测的会话没绑硬件，新盒子可以接着用；重开另走原来那条
          if (own && own.phase !== 'DRAFT' && !(lookup.state === 'RESTARTABLE' && lookup.session_id === own.id)) verdict = 'OTHER_BOX'
          else { verdict = 'INSTALL'; if (own && lookup.state === 'RESTARTABLE') { setSession(null); state.current = null } }
        } else if (lookup.state === 'INSTALLED' && own?.gateway_id === lookup.gateway_id) return
        const before = !state.current || ['DRAFT', 'DETECTED'].includes(state.current.phase)
        // “最新”按型号标；厂家固件不止一种时，只剩一个能用的就用它，多个分不出先后就不装
        const usable = bundlesFor(found, known), chosen = usable.find(item => item.latest) ?? (usable.length === 1 ? usable[0] : undefined)
        if (verdict === 'INSTALL') {
          if (before && !chosen) verdict = 'NO_PROGRAM'
          else if (value.slot_recovery_required) throw new Error('这台盒子里的程序坏了，请联系平台处理。')
          // 名单外的旧 ED1 自己不带存储要求，用同型号安装包的
          else if ((!state.current || state.current.phase === 'DRAFT') && value.free_bytes < Math.max(found.min_free_bytes, ...usable.map(item => item.min_free_bytes))) throw new Error('盒子剩余存储不够，不能安装。')
        }
        setBox({ uid: value.uid, model: found, lookup, verdict })
        if (verdict !== 'INSTALL') return
        setPick(chosen?.bundle_id ?? null); setDetected(found); setProbe(value); setHeld(true)
        connected = true; watchLoss(serial)
      } finally {
        if (!connected || driver.current !== serial || !alive.current || activations.current !== ticket) { await serial.close(); if (driver.current === serial) driver.current = null }
      }
    }, false, 'connect')
  }
  /** 装：登记（或重新开始、接着原来的会话）→ 提交检测 → 写入 → 回报，一口气做完；断在哪一步，再点就从哪一步接着。 */
  const start = (displayName: string) => void act(async () => {
    const serial = driver.current, ticket = activations.current, title = displayName.trim()
    if (!serial || !probe || !model || box?.verdict !== 'INSTALL') return
    const problem = model.network_mode === 'WIFI' ? wifiProblem(wifi) : null
    if (problem) { setWifiError(problem); return }
    const lookup = box.lookup
    const assertCurrent = () => {
      pondApi.assert(true)
      if (!alive.current || activations.current !== ticket || driver.current !== serial) throw new Error('现场操作已停止或接入范围已变化，请重新连接盒子。')
    }
    const registerThis = (next: Session) => { registeredFor.current.set(next.id, box.uid); adopt(next) }
    const adopt = (next: Session) => { assertCurrent(); ownCreated.current.add(next.id); setSession(next); state.current = next }
    const register = async () => {
      if (lookup.state === 'RESTARTABLE') return registerThis(await request<Session>(initialPath(`/gateway-onboardings/${lookup.session_id}/restart`), { display_name: title, install_position: '' }))
      if (recovery.error) throw new Error(recovery.error)
      // 上次登记结果不明：原样重发当时那份，不会多出一台
      const pending = pendingCreate.current?.body
      registerThis(await request<Session>('/gateway-onboardings', pending ? { ...pending } : { station_id: station!.id!, name: title, install_position: '', serial_no: null }))
    }
    try {
      assertCurrent()
      if (!serial.connected) throw new Error(SERIAL_LOST)
      // 上次只登记了、还没检测就断开的那条（离开过页面）：名称没改就接着用
      const draft = !state.current && lookup.state === 'NEW' && !pendingCreate.current ? sessions.find(item => item.phase === 'DRAFT' && item.initial_access === true && item.name === title) : undefined
      if (draft) adopt(draft)
      else if (!state.current) { setProgress('正在登记盒子'); await register() }
      if (state.current?.phase === 'DRAFT') {
        try { await submitProbe(model, probe) }
        catch (error) {
          // 那条其实是给另一台重新开始的，绑着别的硬件：另外登记
          if (!draft || codeOf(error) !== 'ONBOARDING_DEVICE_NOT_COMPATIBLE') throw error
          setSession(null); state.current = null
          await register()
          if (state.current && (state.current as Session).phase === 'DRAFT') await submitProbe(model, probe)
        }
      }
      assertCurrent()
    } catch (error) {
      setProgress('')
      // 后台对“不是同一台”和“型号、存储没通过”报同一个代码；就是给这台登记的，只能是后一种
      if (codeOf(error) === 'ONBOARDING_DEVICE_NOT_COMPATIBLE' && state.current && registeredFor.current.get(state.current.id) === box.uid) throw new Error('盒子的型号或剩余存储没有通过核对，不能安装，请联系平台。')
      // 登记的那条绑着另一台：什么都还没写，放开这台，由人决定换一台还是改装这一台
      if (codeOf(error) === 'ONBOARDING_DEVICE_NOT_COMPATIBLE') {
        if (driver.current === serial) driver.current = null
        await serial.close().catch(() => {})
        if (alive.current && activations.current === ticket) { setProbe(null); setHeld(false); setBox({ ...box, verdict: 'OTHER_BOX' }) }
        return
      }
      // 这一段只有网络请求：串口还在就留着，直接再点；拔了就收尾
      if (!serial.connected && driver.current === serial) { driver.current = null; await serial.close().catch(() => {}); if (alive.current) { setProbe(null); setHeld(false) } }
      throw error
    }
    const ready = state.current as Session | null
    if (!ready || final.has(ready.phase) || ready.phase === 'CANCEL_PENDING') return
    await writeBox(ready, serial, model, pick)
  }, false, 'install')
  const install = () => void act(async () => {
    const starting = state.current, serial = driver.current
    if (!starting || !serial || !confirmed || !model) return
    await writeBox(starting, serial, model, bundlesFor(model, bundles).some(b => b.bundle_id === bundleId) ? bundleId : null)
  }, false, 'install')
  /** 从会话现在的阶段装到“等上线”；旧页面和新流程共用。chosen：还没准备过时要装的安装包。 */
  const writeBox = async (starting: Session, serial: GatewaySerial, model: BoxModel, chosen: string | null) => {
    const needsWifi = model.network_mode === 'WIFI', problem = needsWifi ? wifiProblem(wifi) : null
    if (problem) { setWifiError(problem); return }
    let keepConnection = false
    const ticket = activations.current, initial = isInitial(starting)
    let current = starting
    const assertCurrent = () => {
      pondApi.assert(true)
      if (!alive.current || activations.current !== ticket || driver.current !== serial
        || state.current?.id !== starting.id || state.current.gateway_id !== starting.gateway_id
        || ['CANCEL_PENDING','CANCELLED','EXPIRED'].includes(state.current.phase)) throw new Error('现场操作已停止或接入范围已变化，请核对原会话后继续。')
    }
    const assertPlugged = () => { if (!serial.connected) throw new Error(SERIAL_LOST) }
    const accept = (next: Session) => {
      assertCurrent()
      if (!validSession(next) || next.id !== starting.id || next.gateway_id !== starting.gateway_id
        || next.version < current.version || initial && next.initial_access !== true) throw new Error('设备身份进度未核实，请保留本次接入')
      current = next; state.current = next; setSession(next)
    }
    const changeInstall = async (kind: string, body: Record<string,unknown>) => {
      assertCurrent()
      const next = await request<Session>(`/gateway-onboardings/${starting.id}/${kind}`, {expected_version:current.version,...body}, current.version, assertCurrent)
      accept(next); return next
    }
    try {
      assertCurrent(); assertPlugged()
      if (current.phase === 'DETECTED' && !chosen) return
      if (needsWifi) {
        setWifiError(''); setProgress('盒子正在试连 WiFi，最多半分钟。')
        const result = await serial.tryWifi(wifi)
        assertCurrent(); setProgress('')
        // 连不上就停在这一步：盒子里什么都还没写，连接保留，改好就能接着装
        if (result !== 'OK') { keepConnection = true; setWifiError(wifiFailure[result]); return }
      }
      // 从这里到开始写盒子之前只有网络请求：失败就留着串口和已填的内容，直接重试
      keepConnection = true
      if (current.phase === 'DETECTED' || current.phase === 'PROVISIONING') {
        if (current.phase === 'DETECTED') current = await changeInstall('prepare', {bundle_id:chosen})
        for (let attempt=0;current.phase==='PROVISIONING'&&attempt<15;attempt++) {
          setProgress('正在准备独立设备身份，完成后将继续安装。')
          await new Promise(resolve=>window.setTimeout(resolve,2000)); assertCurrent()
          const next = await readWithDeadline(signal=>pondApi.read<Session>(initial?initialPath('/gateway-onboardings/'+encodeURIComponent(starting.id)):'/gateway-onboardings/'+encodeURIComponent(starting.id),signal))
          accept(next); current = next
        }
        assertCurrent()
        if (current.phase !== 'INSTALL_READY') { setProgress('身份仍在准备，自动安装尚未开始。保留本次会话，状态就绪后继续即可。');keepConnection=serial.connected;return }
      }
      assertCurrent(); assertPlugged()
      if (!delivery.current || delivery.current.session !== starting.id) delivery.current = {session:starting.id,token:token(),version:current.version}
      const attempt = delivery.current
      const payload = await request<{session:Session;installation:Installation}>(`/gateway-onboardings/${starting.id}/delivery`, {expected_version:attempt.version,delivery_token:attempt.token}, attempt.version, assertCurrent)
        .catch(error => { if (deliveryRefused.has(codeOf(error))) delivery.current = null; throw error })
      accept(payload.session)
      // 仅确认交付回执后释放本次token；未知结果重试保持原版本、内容和key。
      delivery.current = null
      keepConnection = false
      await serial.install(payload.installation, text=>{if(alive.current&&activations.current===ticket&&driver.current===serial)setProgress(text)}, {model,wifi:needsWifi?wifi:undefined})
      assertCurrent()
      await serial.close(); assertCurrent()
      await changeInstall('installation-report', {success:true})
    } catch (error) {
      if (keepConnection) {
        try { assertCurrent(); keepConnection = serial.connected && codeOf(error) !== 'ONBOARDING_SESSION_CLOSED' } catch { keepConnection = false }
        if (keepConnection) setProgress('')
      }
      throw error
    } finally {
      if (!keepConnection) {
        await serial.close().catch(()=>{})
        if(driver.current===serial)driver.current=null
        if(alive.current&&activations.current===ticket){setProbe(null);setConfirmed(false)}
      }
    }
  }
  // 向导与旧页面共用的高层动作（行为与旧页面里的内联写法一致）
  const createSession = (fields: { name: string; position: string; serial: string }) => void act(async () => {
    const s = await request<Session>('/gateway-onboardings', { station_id: station!.id!, name: fields.name.trim(), install_position: fields.position.trim(), serial_no: fields.serial.trim() || null })
    if (alive.current) { ownCreated.current.add(s.id); setBundles([]); setSession(s); state.current = s }
  })
  const stop = () => { activations.current++; const serial = driver.current; driver.current = null; void serial?.close(); setProbe(null); setConfirmed(false); setProgress('现场操作正在停止；保留本次会话后可继续。') }
  const cancel = () => void act(async () => { await driver.current?.close(); driver.current = null; setProbe(null); await change('cancel') })
  const selectSession = (s: Session | null) => { activations.current++; void driver.current?.close(); driver.current = null; setProbe(null); setProgress(''); setConfirmed(false); setBundles([]); setBundleId(''); setBox(null); setHeld(false); setSession(s); state.current = s; if (s) void refresh() }
  const serialSupported = GatewaySerial.supported()
  return { station, accountId, busy, action, loading, refresh, enabled, canOperate, error, readError, bundleError, session, recovery, storageWarning, act, request, name, setName, position, setPosition, sn, setSn, alive, ownCreated, setBundles, setSession, state, pondApi, activations, driver, setProbe, setConfirmed, setProgress, connect, probe, model, wifi, wifiError, changeWifi, bundles: model ? bundlesFor(model, bundles) : bundles, bundleId, setBundleId, confirmed, install, progress, change, canAddSensors, sensorHref, canMaintain, canCreate, sessions, createSession, stop, cancel, selectSession, serialSupported, portMissing, canDetect, detect, start, box }
}

function Onboarding(props: GatewayOnboardingProps) {
  const { station, accountId, busy, loading, refresh, enabled, canOperate, error, readError, bundleError, session, recovery, storageWarning, act, request, name, setName, position, setPosition, sn, setSn, alive, ownCreated, setBundles, setSession, state, pondApi, activations, driver, setProbe, setConfirmed, setProgress, connect, probe, model, wifi, wifiError, changeWifi, bundles, bundleId, setBundleId, confirmed, install, progress, cancel, canAddSensors, sensorHref, canMaintain, sessions, portMissing } = useGatewayOnboarding(props)
  return <section className="page-section gateway-onboarding">
    <PageHeader title="新增网关接入" description={`${station?.name ?? '请先选择基地'}：连接一次 USB，后台引导安装；完成一次初始化后，新增探头配置可通过网络下发。`} actions={<Button disabled={busy || loading} onClick={() => void refresh()}>刷新进度</Button>} />
    {!enabled&&!canOperate&&<p className="boundary-note">当前仅可查看接入记录</p>}
    {loading && <p role="status">正在读取接入会话…</p>}
    {error && !portMissing && <p role="alert" className="form-error">{error}</p>}{readError && <p role="alert" className="form-error">{readError}</p>}
    {bundleError&&session&&!final.has(session.phase)&&<p role="status">{bundleError}</p>}
    {recovery.error&&<p role="alert">{recovery.error}</p>}{storageWarning&&<p role="status">{storageWarning}</p>}
    {recovery.pending&&<p role="status">上次创建结果待确认，资料已锁定。确认原请求不会重复创建，也不会自动安装盒子程序。</p>}
    {!accountId&&!session&&<p className="help">此入口尚未取得账号恢复标识，请保持页面；如需离开，请先确认创建结果。</p>}
    {enabled && !session && <form onSubmit={e => { e.preventDefault(); void act(async () => { const s = await request<Session>('/gateway-onboardings', { station_id: station!.id!, name: name.trim(), install_position: position.trim(), serial_no: sn.trim() || null }); if (alive.current) {ownCreated.current.add(s.id);setBundles([]);setSession(s); state.current = s } }) }}>
      <div className="onboarding-fields"><TextField label="网关名称" required maxLength={120} value={name} disabled={busy||!!recovery.pending||!!recovery.error} onChange={e => setName(e.target.value)} /><TextField label="塘口内安装位置（选填）" maxLength={200} placeholder="如：塘边设备柜" value={position} disabled={busy||!!recovery.pending||!!recovery.error} onChange={e => setPosition(e.target.value)} /><TextField label="机身序列号（选填）" maxLength={128} value={sn} disabled={busy||!!recovery.pending||!!recovery.error} onChange={e => setSn(e.target.value)} /></div><Button type="submit" variant="primary" disabled={busy || !name.trim()||!!recovery.error}>{recovery.pending?'确认上次创建':'创建接入档案'}</Button>
    </form>}
    {session && <div className="onboarding-current"><h2>{session.name}</h2><p>所属基地：{station?.name}；塘口：{pondApi.context?.unit?.name}；位置：{session.install_position || '尚未填写'}</p><p role="status" className="onboarding-state">{labels[session.phase] ?? '状态待核对'}</p>
      <ol className="onboarding-steps"><li>创建档案</li><li>连接并检测盒子</li><li>准备独立身份</li><li>安装并自动上线</li></ol>
      {session.error_code && <p role="alert">上一步尚未完成，请保留本次会话继续处理。</p>}{session.phase === 'WAITING_DEVICE' && <div className="boundary-note" role="status"><strong>安装已提交，正在自动核对盒子上线</strong><p>请保持盒子供电和网络。每5秒读取一次进度；未收到平台确认前，不会显示已就绪，也不会自动重复安装。</p></div>}
      {busy && <Button onClick={() => { activations.current++; const serial=driver.current;driver.current=null;void serial?.close();setProbe(null);setConfirmed(false); setProgress('现场操作正在停止；保留本次会话后可继续。') }}>停止现场操作</Button>}
      {!final.has(session.phase) && session.phase !== 'CANCEL_PENDING' && <><details open={session.phase !== 'WAITING_DEVICE'}><summary>{session.phase === 'WAITING_DEVICE' ? '长时间未上线？检查连接或继续原安装' : '首次初始化操作'}</summary>
        <p>给盒子接上电源。选择串口前关闭 Thonny 的设备连接；检测会短暂停止盒子当前程序。</p>
        {GatewaySerial.supported() && !probe && <SerialPortHint />}
        <Button disabled={busy || !canOperate || !GatewaySerial.supported()} onClick={connect}>连接并检测盒子</Button>
        {GatewaySerial.supported() && !probe && ['DRAFT', 'DETECTED'].includes(session.phase) && <p>点击后，请在 Chrome 的设备选择窗口中选中盒子串口，再点击“连接”。没有看到窗口时可退出浏览器全屏检查；此时无需重新创建档案。</p>}
        {portMissing && <SerialPortTroubleshoot onRetry={connect} disabled={busy || !canOperate} />}
        {!GatewaySerial.supported() && <p>当前浏览器不支持设备串口，请使用桌面 Chrome 打开后台。</p>}
        {probe && model && <p>已检测：{modelSummary(model)}，厂商固件 {probe.vendor_firmware}；剩余存储 {Math.floor(probe.free_bytes / 1024)} KiB。{model.network_mode === 'LTE' && '请装好 SIM 卡和 4G 天线。'}</p>}
        {probe && model?.network_mode === 'WIFI' && <WifiFields value={wifi} error={wifiError} disabled={busy} onChange={changeWifi} />}
        {session.phase==='DETECTED'&&!bundles.length&&!loading&&<p>暂无已核验的安装版本，请联系管理员</p>}
        {session.phase === 'DETECTED' && <div className="onboarding-fields"><Select label="安装版本" value={bundleId} disabled={busy} onChange={e => setBundleId(e.target.value)} placeholder="请选择已核验版本" options={bundles.map(b => ({ value: b.bundle_id, label: bundleLabel(b) }))} /></div>}
        {['DETECTED', 'INSTALL_READY', 'INSTALLING', 'WAITING_DEVICE'].includes(session.phase) && <><label className="onboarding-confirm"><input type="checkbox" checked={confirmed} disabled={busy} onChange={e => setConfirmed(e.target.checked)} />已核对目标盒子及所属基地、塘口，同意安装通用程序。</label><Button variant="primary" disabled={busy || !probe || !confirmed || session.phase === 'DETECTED' && !bundleId} onClick={install}>安装并接入</Button></>}
        {progress && <p role="status">{progress}</p>}
        <Button variant="text" disabled={busy || !canOperate} onClick={cancel}>取消本次接入</Button></details>
      </>}
      {session.phase === 'READY' && <><p>平台已确认网关身份及程序健康。本塘归属以有效采样入库为准，尚无传感器时不会生成读数。</p>{canAddSensors&&sensorHref&&<a className="ds-btn ds-btn--primary" href={sensorHref}><span className="ds-btn__label">添加传感器</span></a>}</>}
      {final.has(session.phase) && <><Button onClick={() => { setSession(null); state.current = null }}>返回接入列表</Button>{canMaintain&&['CANCELLED','EXPIRED'].includes(session.phase) && <Button variant="primary" disabled={busy || !canMaintain} onClick={() => void act(async () => { const s = await request<Session>('/gateway-onboardings', { gateway_id: session.gateway_id, name: session.name, install_position: session.install_position }); if (alive.current) { setSession(s); state.current = s } },true)}>重新开始本台接入</Button>}</>}
    </div>}
    {!!sessions.length && <Table caption="接入会话" rows={sessions} rowKey="id" columns={[{ key: 'name', title: '网关', minWidth: 160 }, { key: 'pos', title: '位置', minWidth: 160, render: s => s.install_position || '—' }, { key: 'phase', title: '接入状态', minWidth: 140, render: s => labels[s.phase] ?? '状态待核对' }, { key: 'act', title: '操作', width: 140, render: s => <Button disabled={busy||!!recovery.pending||!!recovery.error} onClick={() => { activations.current++; void driver.current?.close(); driver.current = null; setProbe(null); setProgress(''); setConfirmed(false);setBundles([]);setBundleId(''); setSession(s); state.current = s;void refresh() }}>查看并继续</Button> }]} />}
  </section>
}
