// 加盒子三步：放在哪 → 连接盒子 → 安装。串口和登记在 useGatewayOnboarding，这里定流程和界面。
// 连接盒子和安装在同一个组件里：组件一卸载就会关掉串口。
import { useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { AdminPondContext, usePondApi, type AdminPondValue } from '../../AdminPondContext'
import type { FarmClient } from '../../api/farm'
import { useUnsavedGuard } from '../../companySelection'
import WifiFields from '../../deviceBoard/WifiFields'
import { choosesLink } from '../../boxModels'
import { linkName, type Link } from '../../boxNetwork'
import { Button, ErrorState, FormRow, Loading, Segmented, TextField } from '../../design'
import { companyFunctionAccess } from '../../functionPermissions'
import { onboardingFinal, useGatewayOnboarding, type WantedBox } from '../../GatewayOnboardingWorkspace'
import { PermissionContext } from '../../PermissionContext'
import { useFarmCompany } from '../../pondBoard/useFarmCompany'
import { SerialPortHint, SerialPortTroubleshoot } from '../../SerialPortHelp'
import type { AuthenticatedUser } from '../../types'
import { uiError } from '../../uiError'
import { useCommand } from '../../useCommand'
import { canDo, devicesApi, isPlatformStaff, openDevice, openInstall, useDeviceAccess, type BoxDetail, type DetachedBox, type DeviceAccess, type Disposition, type Replacement } from '../devices.api'
import { useAutoRefresh } from '../useAutoRefresh'
import { InstallIcon as Icon, InstallShell, Ticks } from './InstallShell'
import { basePlace, findPlace, ON_BASE, onBase, PickPlace, placeName, type InstallPlace } from './PickPlace'

const STEPS = ['放在哪', '连接盒子', '安装'] as const
const DOING = ['写入程序', '连上网络', '平台收到盒子'] as const
/** 装完一直没上线，多久以后给“重新连接”。 */
const LATE_MS = 3 * 60_000
const POLL_MS = 5000
const goBack = () => window.history.length > 1 ? window.history.back() : openDevice(null)

/** 装在哪、哪台盒子从地址栏读：station_id、unit_id、place（STATION：直接装在基地上）、device_id（接着装的那台）、replace（要换掉的旧盒子）、order_id（换新时一起做完的维修单）、old_disposition（旧盒子拆回还是报废）。template 原样带去加探头。 */
export function AddBox({ user }: { user: AuthenticatedUser }) {
  const [attempt, setAttempt] = useState(0)
  return <AddBoxPage key={attempt} user={user} onRetry={() => setAttempt(value => value + 1)} />
}

type Old = { id: string; name: string; orderId: string | null; disposition: Disposition }
function AddBoxPage({ user, onRetry }: { user: AuthenticatedUser; onRetry: () => void }) {
  const company = useFarmCompany(), access = useDeviceAccess(company.permissions)
  const { client, org } = company
  const [query] = useState(() => new URLSearchParams(window.location.search))
  const replaceId = query.get('replace')
  // undefined：还在读；null：要自己选
  const [place, setPlace] = useState<InstallPlace | null | undefined>(undefined), [old, setOld] = useState<Old | null>(null), [problem, setProblem] = useState('')
  const [wanted, setWanted] = useState<WantedBox | null>(null)
  // 登记以后不能换地方；busy 时也不让走
  const [current, setCurrent] = useState(1), [fixed, setFixed] = useState(false), [busy, setBusy] = useState(false)
  // 刚装回原来那口塘：换到那里以后还要提示再连一次
  const [note, setNote] = useState('')
  const allowed = !!org && canDo(access, org, replaceId ? 'REPLACE_BOX' : 'ADD_BOX')
  const mine = useMemo(() => isPlatformStaff(access) ? access.functions : companyFunctionAccess(access.functions, org), [access, org])

  useEffect(() => {
    if (!allowed) return
    let live = true
    void (async () => {
      const deviceId = replaceId ? null : query.get('device_id'), from = replaceId ?? deviceId
      const box: BoxDetail | null = from ? await devicesApi.box(client, org, from) : null
      if (replaceId && box && !box.unit) throw new Error('旧盒子没有装在塘或地块上，不能从这里换新。')
      const unitId = box?.unit?.unit_id ?? query.get('unit_id')
      const base = box?.unit ? box.unit.unit_type === 'STATION' && box.unit.station_id : query.get('place') === 'STATION' && query.get('station_id')
      const found = base ? await basePlace(client, org, base) : unitId ? await findPlace(client, org, unitId, box?.unit?.station_id ?? query.get('station_id')) : null
      if (replaceId && !found) throw new Error('没有找到旧盒子所在的塘或地块。')
      if (!live) return
      if (replaceId && box) setOld({ id: replaceId, name: box.box.name, orderId: query.get('order_id'), disposition: query.get('old_disposition') === 'SCRAPPED' ? 'SCRAPPED' : 'DETACHED' })
      if (deviceId && box) setWanted({ gateway_id: deviceId, session_id: box.box.onboarding?.session_id ?? null, name: box.box.name })
      setPlace(found)
    })().catch(error => { if (live) setProblem(uiError(error, '资料没有读出来，请重试。')) })
    return () => { live = false }
  }, [allowed, client, org, query, replaceId])

  // 点过“再装一台”：等上线的那些让它们自己等，不接回。只记在页面里，刷新就照常接回
  const [another, setAnother] = useState(false), [near, setNear] = useState<string | null>(null)
  /** 不再找列表里点的那台；change 顺带改地址栏别的参数。 */
  const forget = (change?: (params: URLSearchParams) => void) => {
    const params = new URLSearchParams(window.location.search)
    params.delete('device_id'); change?.(params)
    window.history.replaceState(null, '', window.location.pathname + '?' + params + window.location.hash)
    setWanted(null)
  }
  const go = (next: InstallPlace | null) => {
    forget(params => {
      if (next) { params.set('station_id', next.station.id!); params.set('unit_id', next.unit.unit_id) }
      else { params.delete('station_id'); params.delete('unit_id') }
      params.delete('place')
      if (next && onBase(next)) { params.delete('unit_id'); params.set('place', 'STATION') }
    })
    setCurrent(1); setFixed(false); setBusy(false); setNote(''); setPlace(next)
  }
  const addAnother = () => {
    const stationId = place!.station.id!
    go(null); setAnother(true); setNear(stationId)
    const params = new URLSearchParams(window.location.search)
    params.set('station_id', stationId)
    window.history.replaceState(null, '', window.location.pathname + '?' + params + window.location.hash)
  }
  const open = place && place.unit.status === 'ACTIVE' && place.station.status === 'ACTIVE'
  const shell = (step: number, children: ReactNode) => <InstallShell title={replaceId ? '换一台新盒子' : '加盒子'} steps={STEPS} current={step} onBack={busy ? undefined : goBack}
    place={place ? <><span>{place.station.name} / {placeName(place)}</span>{!replaceId && !fixed && !busy && <Button variant="text" size="sm" onClick={() => go(null)}>换</Button>}</> : null}>{children}</InstallShell>

  if (company.error || problem) return shell(0, <ErrorState message={company.error || problem} onRetry={onRetry} compact />)
  if (org && !allowed) return shell(0, <p role="alert">当前账号不能{replaceId ? '换新盒子' : '加盒子'}，请联系公司负责人。</p>)
  if (!org || place === undefined) return shell(0, <Loading compact />)
  if (!place) return shell(0, <PickPlace client={client} org={org} stationId={near} onPick={go} onBase={id => { setPlace(undefined); basePlace(client, org, id).then(go, error => setProblem(uiError(error, '资料没有读出来，请重试。'))) }} />)
  if (!open) return shell(0, <p role="alert">{place.station.status === 'ACTIVE' ? placeName(place) : place.station.name}停用了，不能装盒子。</p>)
  return shell(current, <PermissionContext.Provider value={mine}>
    <PlaceScope key={place.unit.unit_id} place={place} onRetry={onRetry}>
      <InstallBox client={client} org={org} user={user} access={access} place={place} old={old} wanted={wanted} onForget={forget} another={another} onAnother={addAnother} note={note} onNote={setNote}
        onStep={setCurrent} onFixed={setFixed} onBusy={setBusy}
        onMove={async (unitId, unitName) => {
          let found = await findPlace(client, org, unitId, place.station.id)
          // 装在基地上的不在塘的名单里
          if (!found && unitName === ON_BASE) { const base = await basePlace(client, org, place.station.id!); if (base.unit.unit_id === unitId) found = base }
          if (found) go(found)
          return !!found
        }} />
    </PlaceScope>
  </PermissionContext.Provider>)
}

let serial = 0
/** 已经选好放在哪：直接填塘上下文，不画选塘的条。权限或登录变了就停住，重新读取后再来。 */
function PlaceScope({ place, children, onRetry }: { place: InstallPlace; children: ReactNode; onRetry: () => void }) {
  const permission = JSON.stringify(useContext(PermissionContext))
  const scope = useMemo(() => ({ key: `install-${++serial}` }), [place, permission])
  const latest = useRef(scope), alive = useRef(true), stopped = useRef(false), [stop, setStop] = useState(false)
  latest.current = scope
  const end = () => { stopped.current = true; setStop(true) }
  useEffect(() => {
    alive.current = true
    const events = ['huahai-admin-session-ended', 'huahai-permissions-changed']
    for (const name of events) window.addEventListener(name, end)
    return () => { alive.current = false; for (const name of events) window.removeEventListener(name, end) }
  }, [])
  const value: AdminPondValue = {
    unit: place.unit, station: place.station, gateways: [], gatewaysLoading: false, gatewaysError: '', canWrite: !stop, scope, scopeKey: scope.key,
    isCurrent: () => alive.current && !stopped.current && latest.current === scope, refresh: () => {}, invalidate: end,
  }
  if (stop) return <ErrorState title="权限或资料变了" message="请重新读取后再接着装。" onRetry={onRetry} retryLabel="重新读取" compact />
  return <AdminPondContext.Provider value={value}>{children}</AdminPondContext.Provider>
}

/** 别人在这口塘装到一半的盒子；没有编号，接上盒子才能重新开始。 */
type OtherInstall = { actor_name: string | null; display_name: string; phase: string; expires_at: string; restartable: boolean }
const isOther = (row: unknown): row is OtherInstall => !!row && typeof row === 'object' && !('id' in row) && 'display_name' in row && 'phase' in row
const installing = (name: string | null) => `${name || '别人'}正在装`
// 安卓的 Chrome 也可能报告支持串口，但接不了盒子
const usable = (supported: boolean) => supported && !/Android|iPhone|iPad|Mobile/i.test(navigator.userAgent)
const beforeWaiting = ['DRAFT', 'DETECTED', 'PROVISIONING', 'INSTALL_READY', 'INSTALLING']

function InstallBox({ client, org, user, access, place, old, wanted, onForget, another, onAnother, note, onNote, onStep, onFixed, onBusy, onMove }: {
  client: FarmClient; org: string; user: AuthenticatedUser; access: DeviceAccess; place: InstallPlace; old: Old | null
  /** 从列表点“接着装”带来的那台。 */
  wanted: WantedBox | null; onForget: () => void
  /** 点过“再装一台”。 */
  another: boolean; onAnother: () => void
  note: string; onNote: (note: string) => void
  onStep: (step: number) => void; onFixed: (fixed: boolean) => void; onBusy: (busy: boolean) => void
  /** 换到另一口塘接着装；找不到那口塘返回 false。 */
  onMove: (unitId: string, unitName: string) => Promise<boolean>
}) {
  const flow = useGatewayOnboarding({ station: place.station, roles: user.roles, accountId: user.userId })
  const { session, sessions, box, probe, model, action, busy, error, progress, recovery, portMissing } = flow
  const pondApi = usePondApi()
  const phase = session?.phase ?? '', lookup = box?.lookup
  const [typed, setTyped] = useState<{ uid?: string; text: string } | null>(null), [nameError, setNameError] = useState(''), [lost, setLost] = useState(false)
  // 不用写程序就有了着落的盒子：拆回的装回来，或直接顶替旧盒子
  const [placed, setPlaced] = useState<string | null>(null)
  const [others, setOthers] = useState<OtherInstall[]>([])
  const ready = placed ?? (phase === 'READY' ? session!.gateway_id : null)

  // 有“查看盒子”的人名单里还有别人的，只认本人的
  const own = sessions.filter(item => item.initial_access === true)
  const unfinished = own.filter(item => !onboardingFinal.has(item.phase) && item.phase !== 'CANCEL_PENDING')
  // 离开过页面：接回没结束的那条，等上线的先接。anew：说过要装新的这台，就不再接回
  const [anew, setAnew] = useState(!!note), [agreed, setAgreed] = useState(false)
  // agreed：换新前那次确认（点了“安装”）；重新连接就作废，要再点一次
  const resume = session || busy || box || anew || recovery.pending || recovery.error ? undefined
    : wanted ? unfinished.find(item => item.gateway_id === wanted.gateway_id)
      : (!another && unfinished.find(item => item.phase === 'WAITING_DEVICE')) || unfinished.find(item => item.phase !== 'WAITING_DEVICE')
  // 接回和通知外框都赶在画面出来之前，免得先闪一下上一步的样子
  useLayoutEffect(() => { if (resume) { setAgreed(false); flow.selectSession(resume) } }, [resume?.id])
  const detect = () => { setAgreed(false); flow.detect(wanted) }
  function installThis() { setAnew(true); setAgreed(false); setTyped(null); onForget(); flow.selectSession(null); flow.detect() }
  // 已经登记的、上次结果不明的用原来的名称，不能改；别的情况同一台断开再连也留着填过的
  const registered = session?.name ?? (lookup?.state === 'RESTARTABLE' ? undefined : recovery.pending?.body.name)
  const name = registered ?? (typed && typed.uid === (box?.uid ?? typed.uid) ? typed.text : null) ?? (lookup?.state === 'RESTARTABLE' ? lookup.name : old?.name ?? placeName(place).slice(0, 118) + '盒子')
  useEffect(() => { if (box) onNote('') }, [box, onNote])

  useEffect(() => {
    let live = true
    // 只是提示，读不到不挡着装
    pondApi.read<unknown[]>('/gateway-onboardings?' + new URLSearchParams({ station_id: place.station.id!, initial: 'true', others: 'true' }))
      .then(rows => { if (live) setOthers(Array.isArray(rows) ? rows.filter(isOther) : []) }, () => {})
    return () => { live = false }
  }, [place, box])

  const running = action === 'install'
  const onlyLte = !!model && choosesLink(model) && flow.link === 'LTE'
  const form = !running && !!probe && box?.verdict === 'INSTALL'
  const waiting = phase === 'WAITING_DEVICE'
  const closed = phase === 'CANCEL_PENDING' || phase === 'CANCELLED' || phase === 'EXPIRED'
  const step = ready ? 3 : running || form || waiting && action !== 'connect' ? 2 : 1
  useLayoutEffect(() => { onStep(step) }, [step, onStep])
  useLayoutEffect(() => { onFixed(!!session || !!recovery.pending || !!ready) }, [session, recovery.pending, ready, onFixed])
  useLayoutEffect(() => { onBusy(busy) }, [busy, onBusy])
  useUnsavedGuard(!ready && (busy || !!probe || waiting))

  const [late, setLate] = useState(false)
  useEffect(() => {
    setLate(false)
    if (!waiting) return
    const timer = window.setTimeout(() => setLate(true), LATE_MS)
    return () => window.clearTimeout(timer)
  }, [waiting, session?.id])

  function submit(event: FormEvent) {
    event.preventDefault()
    if (!name.trim()) { setNameError('请填盒子名称'); return }
    setNameError(''); setAgreed(true)
    flow.start(name)
  }
  const supported = usable(flow.serialSupported)
  const connect = (label: string, primary = true) => <Button variant={primary ? 'primary' : 'secondary'} loading={action === 'connect'} disabled={busy || !flow.canDetect} onClick={detect}>{action === 'connect' ? '正在连接' : label}</Button>
  const cancel = session && !closed && !busy && <Button variant="text" disabled={!flow.canDetect} onClick={flow.cancel}>取消安装</Button>
  const messages = <>
    {error && !portMissing && <p className="add-box-error" role="alert">{error}</p>}
    {flow.readError && <p className="add-box-error" role="alert">{flow.readError}</p>}
    {recovery.error && <p className="add-box-error" role="alert">{recovery.error}</p>}
  </>
  const actions = (children: ReactNode) => <div className="add-box-actions">{children}</div>

  const scrap = old?.disposition === 'SCRAPPED' && <p className="add-box-error">旧盒子会报废，不能恢复</p>
  // 没点过就自己上线的（接回来的、刚插上的），不一定是为换新装的，问过再换
  if (old && !placed && ready && !agreed) return <>
    <p role="status">“{session?.name}”装好了</p>
    {scrap}
    {actions(<Button variant="primary" onClick={() => setPlaced(ready)}>用这台换</Button>)}
  </>
  if (ready) return old ? <Replace client={client} org={org} old={old} boxId={ready} />
    : <>
      <Ticks steps={DOING} done={3} />
      {actions(<>
        <Button onClick={() => openDevice(ready)}>先不加探头</Button>
        {canDo(access, org, 'ADD_PROBE') && <Button variant="primary" onClick={() => openInstall('add-probe', { station_id: place.station.id, unit_id: onBase(place) ? undefined : place.unit.unit_id, device_id: ready, template: new URLSearchParams(window.location.search).get('template') ?? undefined })}>加探头</Button>}
      </>)}
    </>

  if (running) return <>
    <Ticks steps={DOING} done={waiting ? 1 : 0} />
    {progress && <p role="status">{progress}</p>}
    <p>别拔 USB。断了也没关系，重新接上会从断的地方接着装。</p>
  </>

  if (form) return <form className="add-box-form" onSubmit={submit} noValidate>
    {messages}
    <dl className="add-box-facts"><dt>型号</dt><dd>{box.model.display_name}</dd><dt>机身编号</dt><dd>{box.uid}</dd></dl>
    <TextField label="盒子名称" required maxLength={120} value={name} error={nameError} disabled={busy || registered !== undefined} onChange={event => setTyped({ uid: box.uid, text: event.target.value })} />
    {model && choosesLink(model) && <FormRow label="联网方式"><Segmented label="联网方式" value={flow.link} options={(['LTE', 'WIFI'] as const).map(value => ({ value, label: linkName[value], disabled: busy }))} onChange={value => flow.changeLink(value as Link)} /></FormRow>}
    {onlyLte && <TextField label="4G 接入点" placeholder="一般不用填" autoComplete="off" spellCheck={false} maxLength={100} value={flow.lteApn} disabled={busy} onChange={event => flow.changeLteApn(event.target.value.trim())} />}
    {onlyLte && flow.wifiError && <p className="add-box-error" role="alert">{flow.wifiError}</p>}
    {model?.network_mode === 'WIFI' && !onlyLte && <WifiFields value={flow.wifi} error={flow.wifiError} disabled={busy} onChange={flow.changeWifi} />}
    {progress && <p role="status">{progress}</p>}
    {scrap}
    {actions(<>{cancel}<Button type="submit" variant="primary" disabled={busy}>{session || lookup?.state === 'RESTARTABLE' ? '接着装' : '安装'}</Button></>)}
  </form>

  if (closed) return <>
    {messages}
    {phase === 'CANCEL_PENDING' ? <p role="status">正在收尾</p> : <>
      <p role="status">{phase === 'EXPIRED' ? '这次安装过期了' : '这次安装取消了'}</p>
      {actions(<Button variant="primary" disabled={busy} onClick={() => flow.selectSession(null)}>重新开始</Button>)}
    </>}
  </>

  const canSwap = !!old && lookup?.state === 'INSTALLED' && old.id !== lookup.gateway_id && own.some(item => item.gateway_id === lookup.gateway_id && item.phase === 'READY')
  if (box && lookup && box.verdict !== 'INSTALL' && action !== 'connect') return <>
    {messages}
    {portMissing && <SerialPortTroubleshoot onRetry={detect} disabled={busy} />}
    {box.verdict === 'NO_PROGRAM' ? <p role="alert">这个型号还没有安装程序，请联系平台。</p>
      : box.verdict === 'OTHER_BOX' ? <p role="alert">插的不是“{session?.name ?? wanted?.name}”</p>
        : lookup.state === 'INSTALLED' ? <p role="status">这台是“{lookup.name}”，在{lookup.place}</p>
          : lookup.state === 'SCRAPPED' ? <p role="alert">这台盒子已报废，不能再装。</p>
            : lookup.state === 'DETACHED_OTHER_BASE' ? <p role="alert">“{lookup.name}”属于{lookup.station_name}，不能装到这里。</p>
              : lookup.state === 'IN_PROGRESS_OTHER' ? <p role="status">{ending(lookup, others) ? '正在收尾' : installing(lookup.actor_name)}</p>
                : lookup.state === 'IN_PROGRESS_MINE' || lookup.state === 'RESTARTABLE' ? <p role="status">这台盒子上次是给{lookup.unit_name}装的{lost && '，没有找到那里'}</p>
                  : lookup.state === 'DETACHED_SAME_BASE' ? null
                    : <p role="alert">这台盒子已经登记过，请联系平台。</p>}
    {box.verdict === 'OTHER_BOX' ? actions(<><Button disabled={busy || !flow.canDetect} onClick={installThis}>改装这一台</Button>{connect('换一台插上')}</>)
      : lookup.state === 'DETACHED_SAME_BASE' ? <>{scrap}<PutBack client={client} org={org} access={access} place={place} box={lookup} replacing={!!old} onDone={setPlaced} again={connect('重新连接', false)}
        onReturned={async (unitId, unitName) => {
          // 选串口要人点一下，所以装回以后请人再连一次；再认就是“重新开始”
          const again = `已经装回“${unitName}”，再点一次“连接盒子”接着装。`
          if (unitId === place.unit.unit_id) { setAnew(true); onForget(); flow.selectSession(null); onNote(again) }
          else if (await onMove(unitId, unitName)) onNote(again)
          else throw new Error(`已经装回“${unitName}”，请到那里点“加盒子”接着装。`)
        }} /></>
      : <>{canSwap && scrap}{actions(<>
        {connect('重新连接', false)}
        {lookup.state === 'INSTALLED' && (canSwap
          // 上次装好了新盒子、还没换完就离开了：不用重装，接着换
          ? <Button variant="primary" disabled={busy} onClick={() => setPlaced(lookup.gateway_id)}>接着换</Button>
          : <Button variant="primary" disabled={busy} onClick={() => openDevice(lookup.gateway_id)}>打开这台盒子</Button>)}
        {box.verdict === 'BLOCKED' && !old && (lookup.state === 'IN_PROGRESS_MINE' || lookup.state === 'RESTARTABLE')
          && <Button variant="primary" disabled={busy || lost} onClick={() => void onMove(lookup.unit_id, lookup.unit_name).then(found => setLost(!found), () => setLost(true))}>去{lookup.unit_name}接着装</Button>}
      </>)}</>}
  </>

  if (waiting && action !== 'connect') return <>
    {messages}
    <Ticks steps={DOING} done={1} />
    {portMissing && <SerialPortTroubleshoot onRetry={detect} disabled={busy} />}
    {late && <p role="status">盒子没连上？{!box ? '' : box.model.network_mode === 'LTE' || choosesLink(box.model) && flow.link === 'LTE' ? '先看 SIM 卡和 4G 天线。' : '先看 WiFi 有没有信号。'}</p>}
    {actions(<>{cancel}{!old && supported && <Button disabled={busy} onClick={onAnother}>再装一台</Button>}{late && supported && connect('重新连接')}</>)}
  </>

  if (flow.loading) return <Loading compact />
  return <>
    {messages}
    {note ? <p className="add-box-note" role="status">{note}</p> : session && <p className="add-box-note" role="status">“{session.name}”要装到{placeName(place)}，上次做到“{beforeWaiting.includes(session.phase) ? '写入程序' : '连上网络'}”，接上原来那台盒子就能接着装。</p>}
    {!note && !session && others.map((item, index) => {
      const text = item.restartable ? `“${item.display_name}”没装完，接上它就能重新开始。`
        : item.phase === 'CANCEL_PENDING' || expired(item) && !onboardingFinal.has(item.phase) ? `“${item.display_name}”正在收尾`
          : onboardingFinal.has(item.phase) ? '' : `${installing(item.actor_name)}“${item.display_name}”`
      return text && <p key={index} className="add-box-note">{text}</p>
    })}
    <div className="add-box-how">
      <div><Icon path="M9 3v6M15 3v6M6 9h12v3a6 6 0 0 1-12 0zM12 18v3" />接上电源</div>
      <div><Icon path="M12 3v14M9 6l3-3 3 3M7 10v3l5 3M17 9v3l-5 3M12 17a2 2 0 1 0 0 4 2 2 0 0 0 0-4" />USB 接到这台电脑</div>
    </div>
    {supported ? <>
      <SerialPortHint />
      {portMissing && <SerialPortTroubleshoot onRetry={detect} disabled={busy} />}
      {actions(<>{cancel}{!portMissing && connect('连接盒子')}</>)}
    </> : <><p role="alert">装盒子要在电脑的 Chrome 或 Edge 里做</p>{cancel && actions(cancel)}</>}
  </>
}

const expired = (item: { expires_at: string }) => Date.parse(item.expires_at) <= Date.now()
/** 那个人取消了或过期了，后台还在收尾：认盒子时只说“别人在装”，阶段要对着列表看。 */
const ending = (item: { actor_name: string | null; expires_at: string }, others: OtherInstall[]) =>
  expired(item) || others.some(other => other.phase === 'CANCEL_PENDING' && other.actor_name === item.actor_name && Date.parse(other.expires_at) === Date.parse(item.expires_at))

/** 拆回的盒子装回同一个基地：只登记换地方，不重写程序。换新时由换新单去装。 */
function PutBack({ client, org, access, place, box, replacing, onDone, onReturned, again }: {
  client: FarmClient; org: string; access: DeviceAccess; place: InstallPlace; box: DetachedBox; replacing: boolean; onDone: (gatewayId: string) => void
  /** 没装完的已经装回原来那口塘。 */
  onReturned: (unitId: string, unitName: string) => Promise<void>; again: ReactNode
}) {
  const command = useCommand<{ change_id: string }>(), [reading, setReading] = useState(false), [problem, setProblem] = useState('')
  const back = box.unfinished && box.unit_id ? { id: box.unit_id, name: box.unit_name ?? '' } : null
  // 换新时不能改去别的塘装；没装完的只有原来就在这口塘才行
  const possible = !box.unfinished || !!back && (!replacing || back.id === place.unit.unit_id)
  async function put() {
    if (replacing && !back) { onDone(box.gateway_id); return }
    setReading(true); setProblem('')
    try {
      const { box: { expected }, probes } = await devicesApi.box(client, org, box.gateway_id), target = back?.id ?? place.unit.unit_id
      if (onBase(place) && target === place.unit.unit_id && probes.some(probe => probe.use_kind !== 'WEATHER')) throw new Error('水质和土壤探头要装在塘或地块的盒子上')
      if (!expected) throw new Error('这台盒子要由能换地方的人装回')
      const body = { target_unit_id: target, occurred_at: new Date().toISOString(), reason: '在加盒子页装回', expected }
      if (await command.run(key => devicesApi.moveBox(client, org, box.gateway_id, body, key))) {
        if (back) await onReturned(back.id, back.name)
        else onDone(box.gateway_id)
      }
    } catch (error) { setProblem(uiError(error, '盒子资料没有读出来，请重试。')) }
    finally { setReading(false) }
  }
  return <>
    <p role="status">{box.unfinished ? `这台盒子上次没装完，要先装回「${box.unit_name ?? ''}」再接着装` : `这台是拆回来的“${box.name}”`}</p>
    {(problem || command.error) && <p className="add-box-error" role="alert">{problem || command.error}</p>}
    {canDo(access, org, 'MOVE_BOX')
      ? <div className="add-box-actions">{!command.uncertain && again}{possible && <Button variant="primary" loading={reading || command.busy} onClick={() => void put()}>{back ? '装回并接着装' : replacing ? '用这台换' : '装到这里'}</Button>}</div>
      : <><p role="alert">这台盒子要由能换地方的人装回</p><div className="add-box-actions">{again}</div></>}
  </>
}

/** pending_reason：换好了，盒子的设置还没存上的原因。 */
type Swap = Replacement & { pending_reason?: string | null }
/** 新盒子有了：建换新单，把探头和设置搬过去。旧盒子拆回还是报废照进来时选的。 */
function Replace({ client, org, old, boxId }: { client: FarmClient; org: string; old: Old; boxId: string }) {
  const command = useCommand<Swap>(), started = useRef(false), [result, setResult] = useState<Swap | null>(null)
  async function run() {
    const open = result
    const next = await command.run(key => open ? devicesApi.continueReplacement(client, org, open.replacement_id, key)
      : devicesApi.replaceBox(client, org, { old_gateway_id: old.id, new_gateway_id: boxId, old_disposition: old.disposition, ...(old.orderId ? { order_id: old.orderId } : {}) }, key))
    if (next) setResult(next)
  }
  useEffect(() => { if (!started.current) { started.current = true; void run() } }, [])
  // 换好了就等新盒子收到设置，收到后那句话自己消失；新盒子又被拆走、报废的等不到
  const waiting = result?.state === 'DONE' && result.pending_reason && result.new_place !== null ? result.replacement_id : ''
  const live = useRef(true)
  useEffect(() => { live.current = true; return () => { live.current = false } }, [])
  useAutoRefresh(!!waiting, POLL_MS, () => { devicesApi.replacement(client, org, waiting).then(value => { if (live.current) setResult(value) }, () => {}) })
  // 一进来就自动提交，还没发出去的那一下也算在做
  const busy = command.busy || !result && !command.error
  const done = result?.state === 'DONE'
  return <>
    <Ticks steps={[...DOING, '探头和设置已搬到新盒子']} done={done ? 4 : 3} idle={!busy} />
    {command.error && <p className="add-box-error" role="alert">{command.error}</p>}
    {result?.state === 'OPEN' && result.blocked && <p className="add-box-error" role="alert">{result.blocked.text}</p>}
    {result?.pending_reason && <p role="status">{result.pending_reason}</p>}
    {result?.state === 'CANCELLED' && <p className="add-box-error" role="alert">这次换新取消了</p>}
    <div className="add-box-actions">
      {!done && result?.state !== 'CANCELLED' && <Button variant="primary" loading={busy} onClick={() => void run()}>{result ? '接着做' : '再试一次'}</Button>}
      {!busy && !command.uncertain && <Button variant={done ? 'primary' : 'secondary'} onClick={() => openDevice(boxId)}>看新盒子</Button>}
    </div>
  </>
}
