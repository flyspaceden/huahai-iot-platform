// 加探头三步：哪种探头 → 接到盒子 → 看到数据。存和读在 probeInstall，这里定流程和界面，两类账号看到的一样。
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { usePondApi } from '../../AdminPondContext'
import type { FarmClient } from '../../api/farm'
import { useUnsavedGuard } from '../../companySelection'
import { Button, EmptyState, ErrorState, Loading, NumberField, Segmented, TextField } from '../../design'
import { useFarmCompany } from '../../pondBoard/useFarmCompany'
import SensorAddressMaintenance from '../../SensorAddressMaintenance'
import type { AuthenticatedUser } from '../../types'
import { uiError } from '../../uiError'
import { notFound, useCommand } from '../../useCommand'
import BoxPondProvider, { useBoxPondStopped } from '../BoxPondProvider'
import { canDo, devicesApi, isPlatformStaff, openDevice, useDeviceAccess, useOpenDeviceId, type BoxDetail, type DeviceAccess, type ModelRequest, type UseKind } from '../devices.api'
import { DialogForm, freeAddress, portName, validAddress } from '../dialogs/shared'
import { unitText } from '../../insurerScreen/model'
import { WEATHER } from './AddWeather'
import { InstallShell, Ticks } from './InstallShell'
import { currentModels, modelKey, probeInstaller, type ProbeDraft, type ProbeInstaller, type ProbeModel, type ProbeOptions, type ProbeProgress } from './probeInstall'
import { WiringDiagram } from './WiringDiagram'

const STEPS = ['哪种探头', '接到盒子', '看到数据'] as const
const POLL_MS = 5000
/** 盒子 30 秒读一次，加上传的时间：这么久还没数就算没读到。 */
const LATE_MS = 90_000
const KINDS: Array<[UseKind, string]> = [['WATER', '水质'], ['SOIL', '土壤'], ['WEATHER', '气象']]

/** 哪台盒子从地址栏读 device_id；template 是先选好的型号（型号编号@版本），或 WEATHER 表示先列气象类。 */
export function AddProbe(_: { user: AuthenticatedUser }) {
  const deviceId = useOpenDeviceId(), [attempt, setAttempt] = useState(0)
  return <AddProbePage key={`${deviceId}:${attempt}`} deviceId={deviceId} onRestart={() => setAttempt(value => value + 1)} />
}

function AddProbePage({ deviceId, onRestart }: { deviceId: string; onRestart: () => void }) {
  const { client, org, error, permissions } = useFarmCompany(), access = useDeviceAccess(permissions)
  const [detail, setDetail] = useState<BoxDetail | null>(null), [problem, setProblem] = useState(''), [missing, setMissing] = useState(false)
  const allowed = !!org && canDo(access, org, 'ADD_PROBE')
  useEffect(() => {
    if (!allowed || !deviceId) return
    let live = true
    devicesApi.box(client, org, deviceId).then(value => { if (live) setDetail(value) }, reason => { if (live) { if (notFound(reason)) setMissing(true); else setProblem(uiError(reason, '这台盒子没有读出来，请重试。')) } })
    return () => { live = false }
  }, [allowed, client, org, deviceId])

  const shell = (children: ReactNode) => <InstallShell title="加探头" place={detail && whereIs(detail)} steps={STEPS} current={0} onBack={() => openDevice(deviceId || null)}>{children}</InstallShell>
  if (!deviceId || missing) return shell(<EmptyState title={missing ? '没有这台盒子' : '先选一台盒子'} compact action={<Button variant="primary" onClick={() => openDevice(null)}>去选盒子</Button>} />)
  if (error || problem) return shell(<ErrorState message={error || problem} onRetry={onRestart} compact />)
  if (org && !allowed) return shell(<p role="alert">当前账号不能加探头，请联系公司负责人。</p>)
  if (!detail) return shell(<Loading compact />)
  const { box, unit, station } = detail
  const why = box.state === 'SCRAPPED' ? '这台盒子已报废，不能加探头。' : box.state === 'INSTALLING' ? '这台盒子还没装好，装好后再加探头。' : box.state === 'ACCESS_STOPPED' ? '这台盒子的接入停了，请联系平台。'
    : !unit || !box.installed ? '这台盒子还没装到塘或地块上，装好后再加探头。' : unit.status !== 'ACTIVE' ? `${unit.name}停用了，不能加探头。` : station.status !== 'ACTIVE' ? `${station.name}停用了，不能加探头。` : ''
  if (why) return shell(<><p role="alert">{why}</p><div className="add-box-actions"><Button variant="primary" onClick={() => openDevice(deviceId)}>打开这台盒子</Button></div></>)
  return <BoxPondProvider detail={detail}><Steps client={client} org={org} access={access} detail={detail} onRestart={onRestart} /></BoxPondProvider>
}
const whereIs = ({ station, unit, box }: BoxDetail) => [station.name, unit?.name, box.name].filter(Boolean).join(' / ')

function Steps({ client, org, access, detail, onRestart }: { client: FarmClient; org: string; access: DeviceAccess; detail: BoxDetail; onRestart: () => void }) {
  const api = usePondApi(), stopped = useBoxPondStopped()
  // 一只探头从头到尾用同一个：重发要用上次组好的内容
  const [installer] = useState<ProbeInstaller>(() => probeInstaller(access, detail, { client, org, api }))
  const [template] = useState(() => new URLSearchParams(window.location.search).get('template') ?? '')
  const [options, setOptions] = useState<ProbeOptions | null>(null), [problem, setProblem] = useState('')
  // undefined：还没挑过，用带来的型号
  const [picked, setPicked] = useState<ProbeModel | null | undefined>(undefined), [saved, setSaved] = useState<ProbeDraft | null>(null), [busy, setBusy] = useState(false)
  const ticket = useRef(0)
  // 结果不明时先等重发的结果，不明的了结以后才认重读到的
  const added = saved ?? (busy ? null : options?.added)
  const load = useCallback(async () => {
    const mine = ++ticket.current
    try {
      const next = await installer.options()
      if (mine === ticket.current) { setOptions(next); setProblem('') }
    } catch (reason) { if (mine === ticket.current) setProblem(uiError(reason, '资料没有读出来，请重试。')) }
  }, [installer])
  useEffect(() => { void load(); return () => { ticket.current++ } }, [load])
  const waiting = !added && !busy && options?.readiness === 'WAITING'
  useEffect(() => {
    if (!waiting) return
    const timer = window.setInterval(() => { void load() }, POLL_MS)
    return () => window.clearInterval(timer)
  }, [waiting, load])

  const deviceId = detail.box.device_id, leave = () => openDevice(deviceId)
  // 换探头带来的是旧探头的版本，名单里可能只剩新版本：取最大的
  const newest = options?.models.filter(item => template.startsWith(item.template_id + '@')).sort((a, b) => b.version - a.version)[0]
  const model = picked === undefined ? options?.models.find(item => modelKey(item) === template) ?? newest ?? null : picked
  const again = () => {
    const query = new URLSearchParams(window.location.search)
    query.delete('template')
    window.history.replaceState(null, '', `${window.location.pathname}?${query}${window.location.hash}`)
    onRestart()
  }
  const shell = (current: number, place: ReactNode, children: ReactNode) => <InstallShell title="加探头" steps={STEPS} current={current} place={place} onBack={busy ? undefined : leave}>{children}</InstallShell>
  if (stopped) return shell(0, whereIs(detail), <ErrorState title="权限或资料变了" message="请重新读取后再接着加。" onRetry={onRestart} retryLabel="重新读取" compact />)
  if (added) return <SeeData installer={installer} draft={added} detail={detail} onAgain={again} onLeave={leave} />
  if (!options) return shell(0, whereIs(detail), problem ? <ErrorState message={problem} onRetry={() => { setProblem(''); void load() }} compact /> : <Loading compact />)
  if (!model) return shell(0, whereIs(detail), <PickModel org={org} models={options.models} staff={isPlatformStaff(access)} onPick={setPicked}
    only={detail.unit!.unit_type === 'STATION'} first={template === WEATHER || detail.unit!.unit_type === 'STATION' ? 'WEATHER' : detail.unit!.unit_type === 'FIELD' ? 'SOIL' : 'WATER'} />)
  return shell(1, <><span>{detail.box.name} / {model.display_name}</span>{!busy && <Button variant="text" size="sm" onClick={() => setPicked(null)}>换</Button>}</>,
    <Connect key={modelKey(model)} gatewayId={detail.box.gateway_id} installer={installer} model={model} options={options} onBusy={setBusy} onReload={load} onAdded={setSaved} onLeave={leave} />)
}

/** only：装在基地上的盒子只接气象类。 */
function PickModel({ org, models, first, only, staff, onPick }: { org: string; models: ProbeModel[]; first: UseKind; only: boolean; staff: boolean; onPick: (model: ProbeModel) => void }) {
  const [asking, setAsking] = useState(false)
  const listed = currentModels(models), of = (kind: UseKind | null) => listed.filter(model => model.use_kind === kind)
  const group = (kind: UseKind | null, title: string) => of(kind).length > 0 && <section key={title} className="add-probe-kind" aria-label={title}><h2 className="add-probe-title">{title}</h2>
    <ul className="add-probe-models">{of(kind).map(model => <li key={modelKey(model)}><button type="button" className="add-box-unit" onClick={() => onPick(model)}>
      <span><b>{model.display_name}</b>{model.model_name !== model.display_name && <><br /><span className="devices-muted">{model.model_name}</span></>}</span>
    </button></li>)}</ul></section>
  const toModels = () => { window.history.pushState(null, '', '/?workspace=probe-models'); window.dispatchEvent(new PopStateEvent('popstate')) }
  if (asking) return <AskPlatform org={org} onBack={() => setAsking(false)} />
  return <>
    {group(first, KINDS.find(([kind]) => kind === first)![1])}
    <details className="add-probe-more" open={!of(first).length || undefined}><summary>别的探头</summary>
      {!only && KINDS.filter(([kind]) => kind !== first).map(([kind, title]) => group(kind, title))}
      {!only && group(null, '其他')}
      <section className="add-probe-kind"><h2 className="add-probe-title">找不到型号</h2>
        <div><Button onClick={staff ? toModels : () => setAsking(true)}>{staff ? '新增探头型号' : '请平台加上这个型号'}</Button></div></section>
    </details>
  </>
}

function AskPlatform({ org, onBack }: { org: string; onBack: () => void }) {
  const [form, setForm] = useState({ model_name: '', manufacturer: '', note: '' }), [missing, setMissing] = useState(''), [sent, setSent] = useState(false)
  const { run, busy, uncertain, error } = useCommand<ModelRequest>()
  useUnsavedGuard(busy || uncertain)
  const submit = async () => {
    if (!form.model_name.trim()) { setMissing('请填型号'); return }
    const body = { organization_id: org, model_name: form.model_name.trim(), ...(form.manufacturer.trim() ? { manufacturer: form.manufacturer.trim() } : {}), ...(form.note.trim() ? { note: form.note.trim() } : {}) }
    if (await run(key => devicesApi.requestModel(body, key))) setSent(true)
  }
  const field = (key: keyof typeof form, label: string, maxLength: number) => <TextField label={label} maxLength={maxLength} required={key === 'model_name'} error={key === 'model_name' ? missing : ''} value={form[key]} disabled={busy || uncertain}
    onChange={event => { setMissing(''); setForm({ ...form, [key]: event.target.value }) }} />
  if (sent) return <><p role="status">已经发给平台</p><div className="add-box-actions"><Button variant="primary" onClick={onBack}>好</Button></div></>
  return <form className="add-box-form" noValidate onSubmit={event => { event.preventDefault(); void submit() }}>
    {field('model_name', '探头上写的型号', 128)}{field('manufacturer', '厂家', 128)}{field('note', '测什么', 500)}
    {error && <p className="add-box-error" role="alert">{error}</p>}
    <div className="add-box-actions"><Button disabled={busy || uncertain} onClick={onBack}>返回</Button><Button type="submit" variant="primary" loading={busy}>发给平台</Button></div>
  </form>
}

/** 还不能存时为什么：盒子收到上一份设置以后才能接着加。 */
const NOT_READY: Record<Exclude<ProbeOptions['readiness'], 'READY'>, string> = {
  WAITING: '等盒子收到上一只的设置', REJECTED: '盒子没有接受最新设置，请先到盒子页点“再发一次”。',
  UNPROVEN: '这台盒子的安装记录要先核对，请联系公司负责人。', BLOCKED: '这台盒子现在不能加探头，请联系平台。',
}

function Connect({ gatewayId, installer, model, options, onBusy, onReload, onAdded, onLeave }: {
  gatewayId: string; installer: ProbeInstaller; model: ProbeModel; options: ProbeOptions
  onBusy: (busy: boolean) => void; onReload: () => Promise<void>; onAdded: (draft: ProbeDraft) => void; onLeave: () => void
}) {
  const { ports, readiness, configuration } = options
  const [chosen, setChosen] = useState(''), [typed, setTyped] = useState(String(model.factory_address ?? ''))
  const [changing, setChanging] = useState<{ busId: string; from: number; to: number } | null>(null), [changed, setChanged] = useState('')
  const command = useCommand<ProbeDraft>(), locked = command.busy || command.uncertain
  useEffect(() => { onBusy(locked); return () => onBusy(false) }, [locked, onBusy])
  useUnsavedGuard(locked || !!changing)

  const port = ports.length === 1 ? ports[0] : ports.find(item => item.bus_id === chosen)
  const address = validAddress(typed) ? Number(typed) : 0
  // 同一个地址两只都登记过时，说在用的那只
  const at = (item = port) => item?.used.filter(entry => entry.address === address).sort((a, b) => Number(b.enabled) - Number(a.enabled))[0]
  const taken = at(), free = ports.filter(item => item !== port && !at(item))
  const next = port && freeAddress(port.used.map(entry => entry.address))
  // 汇控的改完要断电才生效，原地址还有别的探头在用时读数会记错
  const changeable = !!taken && !!next && !!model.address_profile && port!.standard && !(model.address_profile === 'HK_TH_ID_000A_V1' && taken.enabled)
  const name = (busId: string) => portName(busId, ports)
  const submit = async () => {
    if (!command.uncertain && (!port || !address || taken || readiness !== 'READY')) return
    const draft = { model, busId: port!.bus_id, address }
    const saved = await command.run(key => installer.submit(draft, key), installer.recheck)
    if (saved) onAdded(saved)
    else void onReload()
  }
  return <>
    <WiringDiagram port={port ? name(port.bus_id) : ''} />
    <fieldset className="add-probe-fields" disabled={locked}>
      {ports.length > 1 && <div className="add-probe-port"><span aria-hidden="true">接在哪一路</span><Segmented label="接在哪一路" value={chosen} onChange={setChosen} options={ports.map(item => ({ value: item.bus_id, label: name(item.bus_id) }))} /></div>}
      <NumberField label="探头标签上的地址" inputMode="numeric" value={typed} error={typed.trim() && !address ? '地址要在 1 到 247 之间' : ''} onChange={event => { setTyped(event.target.value); setChanged('') }} />
    </fieldset>
    {taken && !command.uncertain && <div className="add-probe-taken">
      <p role="alert">{name(port!.bus_id) && name(port!.bus_id) + '上'}地址 {address} 已经被{taken.name ? `“${taken.name}”` : '另一只探头'}用了。</p>
      {(free.length > 0 || changeable && options.applied) && <div>
        {free.map(item => <Button key={item.bus_id} size="sm" onClick={() => setChosen(item.bus_id)}>接到{name(item.bus_id)}</Button>)}
        {changeable && options.applied && <Button size="sm" onClick={() => setChanging({ busId: port!.bus_id, from: address, to: next! })}>把新探头改成地址 {next}</Button>}
      </div>}
      {!changeable && !free.length && <p>这种探头不能在这里改地址，请联系平台。</p>}
    </div>}
    {changed && <p role="status" className="add-box-note">{changed}</p>}
    {readiness !== 'READY' && !locked && <p role="status" className="add-box-note">{NOT_READY[readiness]}</p>}
    {command.error && <p role="alert" className="add-box-error">{command.error}</p>}
    <div className="add-box-actions">
      {readiness === 'REJECTED' && !locked && <Button onClick={onLeave}>打开这台盒子</Button>}
      <Button variant="primary" loading={command.busy} disabled={!command.uncertain && (!port || !address || !!taken || readiness !== 'READY')} onClick={() => { void submit() }}>接好了</Button>
    </div>
    {changing && <ChangeNewAddress gatewayId={gatewayId} configuration={configuration} ready={options.applied} profile={model.address_profile!} {...changing}
      onDone={to => { setChanging(null); setTyped(String(to)); setChanged(`新探头现在是地址 ${to}，把拔下的探头接回去。`) }}
      onLeave={sent => { setChanging(null); if (sent) setChanged(`新探头可能已经是地址 ${changing.to} 了，读不到时改填 ${changing.to}。`) }} />}
  </>
}

/** 地址撞了：先拔下占用的那只，把新探头改成空地址。写进探头以后才存设置，所以这里只改探头。 */
function ChangeNewAddress({ gatewayId, configuration, ready, profile, busId, from, to, onDone, onLeave }: {
  gatewayId: string; configuration: ProbeOptions['configuration']; ready: boolean; profile: string; busId: string; from: number; to: number
  onDone: (address: number) => void; /** sent：写入已经发出，还不知道结果。 */ onLeave: (sent: boolean) => void
}) {
  const [sent, setSent] = useState(false), [asking, setAsking] = useState(false), warn = asking && sent
  return <DialogForm title="改新探头的地址" submitLabel={warn ? '仍然关掉' : undefined} closeLabel={warn ? '先不关' : '关闭'} danger={warn} onSubmit={() => onLeave(true)} onClose={() => warn ? setAsking(false) : sent ? setAsking(true) : onLeave(false)}>
    {warn && <p><strong>探头地址可能已经改了，还没有核对。</strong></p>}
    {/* 只藏起来：还在等写入的结果 */}
    <div hidden={warn}><SensorAddressMaintenance gatewayId={gatewayId} configuration={configuration} ready={ready} preset={{ profile, busId, oldAddress: from, newAddress: to }} onApplied={onDone} onSent={now => { setSent(now); if (!now) setAsking(false) }} /></div>
  </DialogForm>
}

function SeeData({ installer, draft, detail, onAgain, onLeave }: { installer: ProbeInstaller; draft: ProbeDraft; detail: BoxDetail; onAgain: () => void; onLeave: () => void }) {
  const [seen, setSeen] = useState<ProbeProgress | null>(null), [late, setLate] = useState(false)
  /** ignore：点“再读一次”时盒子已经报过的那次失败，不算新的。 */
  const [round, setRound] = useState<{ n: number; ignore: string | null }>({ n: 0, ignore: null })
  const applied = !!seen?.applied, got = !!seen?.readings.some(item => item.observed_at !== null), all = got && seen!.readings.every(item => item.value !== null)
  useEffect(() => {
    if (all) return
    let live = true, timer = 0
    const read = async () => {
      // 读不到进度就下次再读，太久了有“以后再查”
      const next = await installer.progress().catch(() => null)
      if (!live) return
      if (next) setSeen(next)
      timer = window.setTimeout(() => { void read() }, POLL_MS)
    }
    void read()
    return () => { live = false; window.clearTimeout(timer) }
  }, [installer, all, round])
  useEffect(() => {
    setLate(false)
    if (got) return
    const timer = window.setTimeout(() => setLate(true), LATE_MS)
    return () => window.clearTimeout(timer)
  }, [got, applied, round])

  const silent = applied && !got && (late || !!seen!.failedAt && seen!.failedAt !== round.ignore)
  const stuck = !applied && (late || !!seen?.rejected)
  return <InstallShell title="加探头" steps={STEPS} current={got ? 3 : 2} place={`${detail.box.name} / ${draft.model.display_name}`} onBack={onLeave}>
    <Ticks steps={['设置已存好', '盒子收到设置', '读到数值']} done={got ? 3 : applied ? 2 : 1} idle={silent || stuck} />
    {got && <dl className="add-probe-readings">{seen!.readings.map(item => <div key={item.channel_id}><dt>{item.label}{item.reference && !item.label.includes('参考值') && '（参考值）'}</dt>
      <dd className="ds-num">{item.value === null ? '—' : Number(item.value.toFixed(2))}{item.value !== null && unitText(item.unit) && <small>{unitText(item.unit)}</small>}</dd></div>)}</dl>}
    {silent && <div className="add-probe-silent" role="status"><strong>探头没有回应，按顺序看</strong><ol>
      <li>探头单独接了 10–30V 电源</li><li>A 接 A、B 接 B，读不到就对调再试</li><li>探头电源的负极和盒子的地接在一起</li><li>探头标签上的地址是 {draft.address}。地址填错了，<Button variant="text" size="sm" onClick={onLeave}>到盒子页</Button>取下，再加一次</li>
    </ol></div>}
    {stuck && <p role="status" className="add-box-note">{seen?.rejected ? '盒子没有接受设置，请到盒子页点“再发一次”。' : '盒子还没收到设置，先看盒子的电源和网络。'}</p>}
    {(got || silent || stuck) && <div className="add-box-actions">
      {got ? <><Button onClick={onAgain}>再加一只</Button><Button variant="primary" onClick={onLeave}>完成</Button></>
        : <><Button onClick={onLeave}>先这样，以后再查</Button>{silent && <Button variant="primary" onClick={() => setRound({ n: round.n + 1, ignore: seen!.failedAt })}>弄好了，再读一次</Button>}</>}
    </div>}
  </InstallShell>
}
