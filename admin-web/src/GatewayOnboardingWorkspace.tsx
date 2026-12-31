import { usePondApi } from './AdminPondContext'
import { usePermissionCheck } from './PermissionContext'
import { useEffect, useRef, useState } from 'react'
import { adminApi } from './api'
import type { Station } from './types'
import { GatewaySerial } from './gatewaySerial'
import type { DeviceProbe, Installation } from './gatewaySerial'
import { UNREVIEWED_BOX, bundlesFor, choosesLink, legacyEd1, matchModel, type BoxModel } from './boxModels'
import { NO_WIFI, wifiFailure, wifiProblem, type Wifi } from './boxWifi'
import { networkProblem, type Link } from './boxNetwork'
import { lteFailure } from './networkUsb'
import { devicesApi, lookupQuery, type BoxLookup } from './devices/devices.api'
import { uiError } from './uiError'
import { noPortChosen } from './SerialPortHelp'
import {gatewayCreateStorageKey,parseGatewayCreateRecovery,readGatewayCreateRecovery,type GatewayCreateRecovery,type GatewayCreateScope} from './gatewayOnboardingRecovery'

/** 盒子只连这一个平台，盒子程序里也写死了；新盒子还没有配置，试 4G 时从这里给。 */
const BOX_HOST = 'iot-admin.huahainongke.com'

async function readWithDeadline<T>(read:(signal:AbortSignal)=>Promise<T>):Promise<T>{
 const controller=new AbortController(),timer=window.setTimeout(()=>controller.abort(),12000)
 let cancel!:()=>void
 const expired=new Promise<never>((_,reject)=>{cancel=()=>reject(controller.signal.reason);controller.signal.addEventListener('abort',cancel,{once:true})})
 try{return await Promise.race([read(controller.signal),expired])}
 finally{window.clearTimeout(timer);controller.signal.removeEventListener('abort',cancel)}
}

export type OnboardingSession = Session
type Session = {initial_access?:boolean;unit_id:string;control_eligible:false;assignment_basis:string; id: string; gateway_id: string; station_id: string; phase: string; version: number; name: string; install_position: string; error_code: string | null; ready_at: string | null }
/** 从列表点“接着装”的那台；session_id 是它最近一次安装。 */
export type WantedBox = { gateway_id: string; session_id: string | null; name: string }
/**
 * 先认盒子（detect）认出来的一台。verdict：INSTALL 可以装或接着装；NO_PROGRAM 这个型号没有安装程序；
 * OTHER_BOX 接上的不是正在装的那台；BLOCKED 已经登记过等，看 lookup。只有 INSTALL 时串口还开着。
 */
export type DetectedBox = { uid: string; model: BoxModel; lookup: BoxLookup; verdict: 'INSTALL' | 'NO_PROGRAM' | 'OTHER_BOX' | 'BLOCKED' }
const phases = new Set(['DRAFT', 'DETECTED', 'PROVISIONING', 'INSTALL_READY', 'INSTALLING', 'WAITING_DEVICE', 'READY', 'CANCEL_PENDING', 'CANCELLED', 'EXPIRED'])
export const onboardingFinal = new Set(['READY', 'CANCELLED', 'EXPIRED'])
const final = onboardingFinal
const onboardingErrors: Record<string, string> = { GATEWAY_CREATE_STORAGE_UNAVAILABLE: '浏览器存不了记录，还没有登记。先别关页面，再点一次。', GATEWAY_CREATE_PENDING: '上一台还不确定登记上没有，请先接着装那一台。', ONBOARDING_NOT_CONFIGURED: '平台还没开通装盒子，请联系平台。', ONBOARDING_DELIVERY_DISABLED: '平台还没开通装盒子，请联系平台。', ONBOARDING_DELIVERY_EXPIRED: '安装包已过期，请再点一次安装。', ONBOARDING_EXISTING_GATEWAY: '这台盒子已经登记过，不能当新盒子装，请联系平台。', ONBOARDING_HARDWARE_ALREADY_BOUND: '这台盒子已经登记在别处，请联系平台。', ONBOARDING_ALREADY_STARTED: '这台盒子有人正在装，或上一次还在收尾，请过一会儿重新连接。', ONBOARDING_DEVICE_NOT_COMPATIBLE: '接上的和登记的不是同一台盒子，请换回原来那台。', RATE_LIMITED: '查得太频繁了，请过几分钟再试。', VERSION_CONFLICT: '安装进度刚变过，看一下现在到哪一步，再接着装。', ONBOARDING_SESSION_CLOSED: '这次安装已经结束，请刷新页面看结果。' }
// 这几种是服务端明确没给安装包，旧 token 再发也不会成功；其余结果未知，旧 token 要留着重放
const deliveryRefused = new Set(['ONBOARDING_DELIVERY_EXPIRED', 'VERSION_CONFLICT', 'ONBOARDING_PHASE_INVALID'])
const codeOf = (e: unknown) => e && typeof e === 'object' && 'reasonCode' in e ? String(e.reasonCode) : ''
const SERIAL_LOST = '盒子连接已中断，请重新连接盒子。'
const NO_PROGRAM = '这个型号还没有安装程序，请联系平台。'
const reason = (e: unknown, fallback = '还不确定做成没有，请再点一次。') => {
  const code = e && typeof e === 'object' && 'reasonCode' in e ? String(e.reasonCode) : ''
  if (code.startsWith('AUTH_SESSION_')) { window.dispatchEvent(new Event('huahai-admin-session-ended')); return '登录已失效，请重新登录后继续。' }
  const name = e && typeof e === 'object' && 'name' in e ? String(e.name) : ''
  if (['SecurityError', 'NotAllowedError'].includes(name)) return '浏览器不让连盒子，请在浏览器里允许使用串口，再点一次。'
  if (['NetworkError', 'NotReadableError', 'InvalidStateError'].includes(name)) return '连不上盒子，请检查 USB 线和电源，再重新连接。'
  return Object.prototype.hasOwnProperty.call(onboardingErrors, code) ? onboardingErrors[code] : uiError(e, fallback)
}
const token = () => btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(48)))).replaceAll('+', '-').replaceAll('/', '_').replaceAll('=', '')

export type GatewayOnboardingProps={ station?: Pick<Station, 'id' | 'code' | 'name' | 'organizationId'>; roles: string[]; accountId?:string }
/**
 * 新盒子接入的状态与操作（串口、接口、幂等、恢复记录都在这里），界面在“加盒子”。必须在塘口范围内使用。
 */
export function useGatewayOnboarding({ station, roles, accountId }: GatewayOnboardingProps) {
  const pondApi=usePondApi()
  const createScope:GatewayCreateScope|null=accountId&&station?.organizationId&&station.id&&pondApi.context?.unit?{accountId,organizationId:station.organizationId,stationId:station.id,unitId:pondApi.context.unit.unit_id}:null
  const [recovery,setRecovery]=useState(()=>{try{return {pending:createScope?readGatewayCreateRecovery(createScope):null,error:''}}catch{return {pending:null,error:'上次盒子创建记录无法核对，请保留此页面并联系管理员'}}})
  const pendingCreate=useRef<GatewayCreateRecovery|null>(recovery.pending)
  const [sessions, setSessions] = useState<Session[]>([]), [session, setSession] = useState<Session | null>(null)
  const [probe, setProbe] = useState<DeviceProbe | null>(null), [busy, setBusy] = useState(false)
  // 正在跑的是连接还是安装；界面据此停在对应的步骤
  const [action, setAction] = useState<'connect' | 'install' | null>(null)
  const [error, setError] = useState(''), [progress, setProgress] = useState(''), [loading, setLoading] = useState(true)
  // 串口选择窗口被取消 / 没选到串口：界面给排查清单与“重新选择”（不改串口行为）
  const [portMissing, setPortMissing] = useState(false)
  const [readError, setReadError] = useState('')
  const [detected, setDetected] = useState<BoxModel | null>(null), model = probe ? detected : null
  // WiFi 名称和密码只在这里和串口之间走；盒子断开、停止、取消、装完都清掉
  const [wifi, setWifi] = useState<Wifi>(NO_WIFI), [wifiError, setWifiError] = useState('')
  const changeWifi = (value: Wifi) => { setWifi(value); setWifiError('') }
  // 能选的盒子用哪种网、4G 接入点；不是秘密，断开再接上还在
  const [link, setLink] = useState<Link>('WIFI'), [lteApn, setLteApn] = useState('')
  const changeLink = (value: Link) => { setLink(value); setWifiError('') }
  const changeLteApn = (value: string) => { setLteApn(value); setWifiError('') }
  const picksLte = !!model && choosesLink(model) && link === 'LTE'
  const linkProblem = (of: BoxModel) => of.network_mode !== 'WIFI' ? null
    : picksLte ? networkProblem({ primary: 'LTE', backup: false, lteApn, wifiSsid: '', wifiPassword: '' }, null) : wifiProblem(wifi)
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
    setProbe(null)
  }, [closedPhase, busy])
  const permission = usePermissionCheck()
  const legacyWrite=roles.some(r=>['PLATFORM_SUPER_ADMIN','ORG_ADMIN','STATION_OPERATOR'].includes(r))
  const canCreate=permission('/gateway-onboardings','POST',legacyWrite),canRead=permission('/gateway-onboardings','GET',true),canMaintain=permission('/gateways/object','PATCH',legacyWrite)
  const ownCreated=useRef(new Set<string>()),loads=useRef(0),activations=useRef(0),readInFlight=useRef<Promise<void>|null>(null)
  const isInitial=(value:Session|null)=>!!value&&(value.initial_access===true||ownCreated.current.has(value.id))
  const initialPath=(path:string)=>path+(path.includes('?')?'&':'?')+'initial=true'
  const state = useRef(session); state.current = session
  const validSession=(value:unknown):value is Session=>{if(!value||typeof value!=='object'||Array.isArray(value))return false;const row=value as Record<string,unknown>;return typeof row.id==='string'&&!!row.id&&typeof row.gateway_id==='string'&&!!row.gateway_id&&row.station_id===station?.id&&row.unit_id===pondApi.context?.unit?.unit_id&&row.control_eligible===false&&Number.isSafeInteger(row.version)&&Number(row.version)>=1&&typeof row.phase==='string'&&phases.has(row.phase)&&typeof row.name==='string'&&typeof row.install_position==='string'}
  const clearCreate=(record:GatewayCreateRecovery)=>{
    if(!alive.current)return
    try{
      if(createScope){const key=gatewayCreateStorageKey(createScope);if(sessionStorage.getItem(key)===JSON.stringify(record))sessionStorage.removeItem(key)}
    }catch{/* 记录没清掉：下次仍按原编号确认，不会多登记 */}
    pendingCreate.current=null;setRecovery({pending:null,error:''})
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
      if(!validSession(result))throw new Error('平台的回应不对，还不确定做成没有，请再点一次。')
      // 登记成功后这个编号就用完了：同一口塘再装一台同名的盒子要用新编号，否则会拿回上一台
      if(record){if(result.name!==record.body.name||result.install_position!==record.body.install_position)throw new Error('平台的回应不对，还不确定做成没有，请再点一次。');clearCreate(record);keys.current.delete(identity)}
      return value as T
    }catch(error){
      const code=error&&typeof error==='object'&&'reasonCode'in error?String(error.reasonCode):''
      if(record&&!hadPending&&/^(VALIDATION_FAILED|VALIDATION_ERROR|REQUEST_VALIDATION_FAILED|ROLE_FORBIDDEN|FUNCTION_FORBIDDEN|SCOPE_FORBIDDEN)$/.test(code))clearCreate(record)
      throw error
    }
  }
  const refresh = async (afterWrite=false):Promise<void> => {
    const pending=readInFlight.current
    if(pending){await pending;if(afterWrite&&alive.current)await refresh();return}
    if (!station?.id || adminApi.mode !== 'api') { setLoading(false); return }
    const ticket=++loads.current
    const task=(async()=>{
    const controller=new AbortController(),deadline=window.setTimeout(()=>controller.abort(),12000)
    const read=async<T,>(path:string):Promise<T>=>{
      controller.signal.throwIfAborted();let cancel!:()=>void
      const cancelled=new Promise<never>((_,reject)=>{cancel=()=>reject(controller.signal.reason);controller.signal.addEventListener('abort',cancel,{once:true})})
      try{return await Promise.race([pondApi.read<T>(path,controller.signal),cancelled])}
      finally{controller.signal.removeEventListener('abort',cancel)}
    }
    try {
      const path=`/gateway-onboardings?station_id=${station.id}`
      const [normal,initial]=await Promise.all([
        canRead?read<Session[]>(path):Promise.resolve([]),
        canCreate?read<Session[]>(initialPath(path)):Promise.resolve([]),
      ])
      if (!alive.current||ticket!==loads.current) return
      if(!Array.isArray(normal)||!Array.isArray(initial)||[...normal,...initial].some(row=>!validSession(row))||initial.some(row=>row.initial_access!==true))throw new Error('安装记录没有读对，请刷新页面。')
      const list=[...new Map([...normal,...initial].map(row=>[row.id,row])).values()]
      setReadError('')
      setSessions(list)
      if(state.current){const fresh=list.find(s=>s.id===state.current?.id);if(fresh&&fresh.version>=state.current.version){setSession(fresh);state.current=fresh}}
    } catch (e) { if (alive.current&&ticket===loads.current) setReadError(reason(e, '安装记录没有读出来，请刷新页面。')) }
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
  const act = async (work: () => Promise<void>,kind:'connect'|'install'|null=null) => {
    const current=state.current,allowed=current?(isInitial(current)?canCreate:canMaintain):canCreate
    if (running.current || adminApi.mode!=='api'||!pondApi.context?.canWrite||!allowed||current&&(final.has(current.phase)||current.phase==='CANCEL_PENDING')) return
    // 开始任何一步现场操作都先收起“没选到串口”的清单：之后的报错照常显示（连接盒子时没选到会再打开）
    running.current = true; setBusy(true); setAction(kind); setError(''); setPortMissing(false)
    try { await work() } catch (e) { if (alive.current) setError(reason(e)) }
    finally { running.current = false; if (alive.current) { setBusy(false); setAction(null); await refresh(true) } }
  }
  const change = async (kind: string, body: Record<string, unknown> = {}) => {
    const current = state.current
    if (!current) throw new Error('还没有选要装的盒子，请重新连接盒子。')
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
      driver.current = null; void serial.close(); setProbe(null); setHeld(false); setProgress(''); setError(SERIAL_LOST)
    }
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
      if (!alive.current || activations.current !== ticket || state.current && (final.has(state.current.phase) || state.current.phase === 'CANCEL_PENDING')) throw new Error('安装进度变过了，请重新连接盒子。')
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
        const lookup = await devicesApi.lookupBox(unitId, lookupQuery(found, value), crypto.randomUUID())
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
          if (!validSession(fresh) || fresh.id !== lookup.session_id || fresh.initial_access !== true) throw new Error('平台的回应不对，请重新连接盒子。')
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
    }, 'connect')
  }
  /** 装：登记（或重新开始、接着原来的会话）→ 提交检测 → 写入 → 回报，一口气做完；断在哪一步，再点就从哪一步接着。 */
  const start = (displayName: string) => void act(async () => {
    const serial = driver.current, ticket = activations.current, title = displayName.trim()
    if (!serial || !probe || !model || box?.verdict !== 'INSTALL') return
    const problem = linkProblem(model)
    if (problem) { setWifiError(problem); return }
    const lookup = box.lookup
    const assertCurrent = () => {
      pondApi.assert(true)
      if (!alive.current || activations.current !== ticket || driver.current !== serial) throw new Error('安装已经停下，请重新连接盒子。')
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
  }, 'install')
  /** 从会话现在的阶段装到“等上线”。chosen：还没准备过时要装的安装包。 */
  const writeBox = async (starting: Session, serial: GatewaySerial, model: BoxModel, chosen: string | null) => {
    const needsWifi = model.network_mode === 'WIFI' && !picksLte, problem = linkProblem(model)
    if (problem) { setWifiError(problem); return }
    let keepConnection = false
    const ticket = activations.current, initial = isInitial(starting)
    let current = starting
    const assertCurrent = () => {
      pondApi.assert(true)
      if (!alive.current || activations.current !== ticket || driver.current !== serial
        || state.current?.id !== starting.id || state.current.gateway_id !== starting.gateway_id
        || ['CANCEL_PENDING','CANCELLED','EXPIRED'].includes(state.current.phase)) throw new Error('安装已经停下，请重新连接盒子，再接着装。')
    }
    const assertPlugged = () => { if (!serial.connected) throw new Error(SERIAL_LOST) }
    const accept = (next: Session) => {
      assertCurrent()
      if (!validSession(next) || next.id !== starting.id || next.gateway_id !== starting.gateway_id
        || next.version < current.version || initial && next.initial_access !== true) throw new Error('平台的回应不对，请重新连接盒子，再接着装。')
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
      } else if (picksLte) {
        setWifiError(''); setProgress('盒子正在试连 4G，可能要几分钟。')
        const result = await serial.tryLte(lteApn, BOX_HOST)
        assertCurrent(); setProgress('')
        if (result !== 'OK') { keepConnection = true; setWifiError(lteFailure[result]); return }
      }
      // 从这里到开始写盒子之前只有网络请求：失败就留着串口和已填的内容，直接重试
      keepConnection = true
      if (current.phase === 'DETECTED' || current.phase === 'PROVISIONING') {
        if (current.phase === 'DETECTED') current = await changeInstall('prepare', {bundle_id:chosen})
        for (let attempt=0;current.phase==='PROVISIONING'&&attempt<15;attempt++) {
          setProgress('正在给盒子办登记，好了会接着装。')
          await new Promise(resolve=>window.setTimeout(resolve,2000)); assertCurrent()
          const next = await readWithDeadline(signal=>pondApi.read<Session>(initial?initialPath('/gateway-onboardings/'+encodeURIComponent(starting.id)):'/gateway-onboardings/'+encodeURIComponent(starting.id),signal))
          accept(next); current = next
        }
        assertCurrent()
        if (current.phase !== 'INSTALL_READY') { setProgress('登记还没办好，程序还没开始装。过一会儿再点“接着装”。');keepConnection=serial.connected;return }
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
      await serial.install(payload.installation, text=>{if(alive.current&&activations.current===ticket&&driver.current===serial)setProgress(text)}, {model,wifi:needsWifi?wifi:undefined,lteApn:picksLte?lteApn:undefined})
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
        if(alive.current&&activations.current===ticket){setProbe(null)}
      }
    }
  }
  const cancel = () => void act(async () => { await driver.current?.close(); driver.current = null; setProbe(null); await change('cancel') })
  const selectSession = (s: Session | null) => { activations.current++; void driver.current?.close(); driver.current = null; setProbe(null); setProgress(''); setBox(null); setHeld(false); setSession(s); state.current = s; if (s) void refresh() }
  const serialSupported = GatewaySerial.supported()
  return { busy, action, loading, error, readError, session, sessions, recovery, probe, model, wifi, wifiError, changeWifi, link, changeLink, lteApn, changeLteApn, progress, cancel, selectSession, serialSupported, portMissing, canDetect, detect, start, box }
}
