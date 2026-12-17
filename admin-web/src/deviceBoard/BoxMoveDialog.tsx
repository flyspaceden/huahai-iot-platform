// 盒子换塘：盒子带着上面的探头一起换到同一基地的另一口塘（探头在哪口塘跟着它的盒子走）。
// 不跟着走的探头要先留在原塘：逐只登记接到原塘的另一个盒子（TRANSFER）并更新采集配置，全部成功后才登记盒子换塘。
// 没有采集配置权限也可以留：只登记，配置留给有权限的人在设备中心“同步配置”。
// 这个盒子上次没同步完的换盒配置（后端 pending_changes）重开时明确列出；有权限时先同步再换盒子。
// 每一步有固定的操作编号：网络中断等结果不明时用原编号、原内容重试（服务端按编号去重，不会做两次）；
// 明确被拒的步骤（如设备刚被别人改过）重读最新资料、换新编号再做。已完成的步骤不重做。
import { useEffect, useRef, useState, type FormEvent } from 'react'
import type { FarmClient } from '../api/farm'
import { busName, NO_CONFIG_TARGET, soleBus } from '../busName'
import { Button, Checkbox, Dialog, EmptyState, NumberField, Pill, Select, TextField, type Tone } from '../design'
import { newCommandId, plainError } from '../pondBoard/api'
import { nowInputValue, toInstant } from '../pondBoard/time'
import { deviceApi, deviceName, deviceTitle, syncPending, transferApi, transferErrors, uniquePending, withTarget, type Device, type PendingChange } from './api'
import { uncertainResult } from '../useCommand'

export type MoveUnit = { unit_id: string; name: string; station_id?: string | null; unit_type?: string | null }
/** 次要文字里的“塘 / 地块”：地块（FIELD）说“地块”，其余（含不知道类型）说“塘”。 */
const placeWord = (unit?: { unit_type?: string | null } | null) => unit?.unit_type === 'FIELD' ? '地块' : '塘'
type Stay = { gatewayId: string; busId: string; address: string }
type StepState = 'todo' | 'running' | 'done' | 'failed'
interface Step { key: string; kind: 'sync' | 'transfer' | 'config' | 'move'; probe?: Device; changes?: PendingChange[]; label: string; state: StepState; error?: string }
/** 每一步的执行记录：固定的操作编号与发出的内容（结果不明时原样重发）。 */
interface Memo { commandId?: string; body?: Record<string, unknown>; uncertain?: boolean; changeId?: string; sides?: { SOURCE: string; TARGET: string }; ids?: Map<string, string> }
interface Plan { unit: MoveUnit; moveAt: string; stayAt: string; stays: Record<string, Stay> }

const REASON = '设备中心换塘'
const codeOf = (reason: unknown) => (reason && typeof reason === 'object' && 'reasonCode' in reason ? String((reason as { reasonCode: unknown }).reasonCode) : '')
const explain = (reason: unknown, fallback: string) => transferErrors[codeOf(reason)] ?? plainError(reason, fallback)
const stop = (message: string) => Object.assign(new Error(message), { reasonCode: 'CHECK_FAILED' })
const stateText: Record<StepState, string> = { todo: '待做', running: '进行中', done: '已完成', failed: '没成功' }
const stateTone: Record<StepState, Tone> = { todo: 'neutral', running: 'info', done: 'ok', failed: 'crit' }

export default function BoxMoveDialog({ client, org, device, items, units, canSync, onClose, onDone }: {
  client: FarmClient; org: string
  /** 有采集配置（导入换盒配置）权限：留下的探头当场同步配置；没有时只登记，配置待有权限的人同步 */
  canSync: boolean
  /** 要换塘的盒子 */
  device: Device
  /** 设备中心当前的设备清单：从中找这个盒子上的探头、原塘里的其他盒子 */
  items: Device[]
  units: MoveUnit[]
  onClose: () => void
  /** 有改动（全部完成或做了一部分）后关闭：给设备中心一句提示并刷新 */
  onDone: (message: string) => void
}) {
  // 打开时定下来：这个盒子上的探头、原塘里的其他盒子、同一基地里的其他塘
  const [probes] = useState(() => items.filter(d => d.kind === 'SENSOR' && d.installed && d.gateway_id === device.gateway_id))
  const [otherBoxes] = useState(() => items.filter(d => d.kind === 'GATEWAY' && d.installed && d.unit_id === device.unit_id && d.device_id !== device.device_id))
  // 这个盒子上次没同步完的换盒配置（连同同一次换盒另一侧的盒子）
  const [pending] = useState(() => {
    const own = device.pending_changes ?? []
    const ids = new Set(own.map(c => c.change_id))
    return uniquePending([...own, ...items.flatMap(d => (d.pending_changes ?? []).filter(c => ids.has(c.change_id)))])
  })
  const pendingIds = [...new Set(pending.map(c => c.change_id))]
  const probeOf = (changeId: string) => items.find(d => d.kind === 'SENSOR' && d.pending_changes?.some(c => c.change_id === changeId))
  const pendingNames = pendingIds.map(id => { const p = probeOf(id); return p ? deviceTitle(p) : '一只探头' })
  const targets = units.filter(u => u.unit_id !== device.unit_id && (!u.station_id || !device.station_id || String(u.station_id) === device.station_id))
  // 不在塘里的盒子（含已拆回）：同一流程，叫“装到塘”
  const install = !device.installed
  const verb = install ? '装到塘' : '换塘'
  const [unitId, setUnitId] = useState('')
  const [when, setWhen] = useState(nowInputValue)
  /** 不跟着走、留在原塘的探头（按探头编号） */
  const [stays, setStays] = useState<Record<string, Stay>>({})
  const [buses, setBuses] = useState<Map<string, string[]> | null>(null)
  const [error, setError] = useState('')
  const [steps, setSteps] = useState<Step[] | null>(null)
  const [busy, setBusy] = useState(false)
  const memo = useRef(new Map<string, Memo>())
  const plan = useRef<Plan | null>(null)
  const formId = 'box-move-form'
  const canStay = otherBoxes.length > 0
  // 原来所在的单元、这次选的目标单元：次要文字按它们的类型说“塘”或“地块”
  const from = placeWord(units.find(u => u.unit_id === device.unit_id)), to = placeWord(targets.find(u => u.unit_id === unitId))

  // 原塘其他盒子各有哪几路 485（多路时才让选，不预选）；读不到时，做到这一步再核对
  useEffect(() => {
    if (!probes.length || !canStay) return
    let live = true
    transferApi.options(client, org, probes[0].device_id, new Date().toISOString())
      .then(value => { if (live) setBuses(new Map(value.gateways.map(g => [g.gateway_id, g.buses.map(b => b.bus_id)]))) })
      .catch(() => undefined)
    return () => { live = false }
  }, [client, org, probes, canStay])

  const boxOf = (id: string) => otherBoxes.find(b => b.gateway_id === id)
  function follow(probe: Device, along: boolean) {
    setStays(prev => {
      const next = { ...prev }
      if (along) delete next[probe.device_id]
      else next[probe.device_id] = { gatewayId: otherBoxes.length === 1 ? otherBoxes[0].gateway_id : '', busId: '', address: probe.address != null ? String(probe.address) : '' }
      return next
    })
  }
  const edit = (probe: Device, change: Partial<Stay>) => setStays(prev => ({ ...prev, [probe.device_id]: { ...prev[probe.device_id], ...change } }))

  function submit(event: FormEvent) {
    event.preventDefault()
    const unit = targets.find(u => u.unit_id === unitId)
    if (!unit) { setError(install ? '请选择装到哪口塘' : '请选择搬到哪口塘'); return }
    let moveAt: string
    try { moveAt = toInstant(when) } catch { setError('请填写正确的时间'); return }
    for (const probe of probes) {
      const stay = stays[probe.device_id]
      if (!stay) continue
      const name = deviceTitle(probe), list = buses?.get(stay.gatewayId)
      if (!boxOf(stay.gatewayId)) { setError(`请为“${name}”选择留在原塘接到哪个盒子`); return }
      if (list && !list.length) { setError(`“${name}”要接的${NO_CONFIG_TARGET}`); return }
      if (list && list.length > 1 && !list.includes(stay.busId)) { setError(`请为“${name}”选择接在哪一路`); return }
      const n = Number(stay.address)
      if (!/^\d+$/.test(stay.address) || n < 1 || n > 247) { setError(`请填写“${name}”的探头地址（1–247，和探头上设的地址一致）`); return }
    }
    setError('')
    // 留下的探头比盒子早一秒拆下：时间线上先留在原塘，再登记盒子搬走
    plan.current = { unit, moveAt, stayAt: new Date(Date.parse(moveAt) - 1000).toISOString(), stays }
    const carried = probes.filter(p => !stays[p.device_id]).length
    const list: Step[] = []
    // 上次没同步完的换盒配置：有权限时先补上
    if (canSync) pendingIds.forEach((id, i) => list.push({ key: 'sync:' + id, kind: 'sync', changes: pending.filter(c => c.change_id === id), label: `同步配置：${pendingNames[i]} 上次换盒后的采集配置`, state: 'todo' }))
    for (const probe of probes) {
      const stay = stays[probe.device_id]
      if (!stay) continue
      const box = deviceName(boxOf(stay.gatewayId)!)
      list.push({ key: 'transfer:' + probe.device_id, kind: 'transfer', probe, label: `${deviceTitle(probe)} 留在原塘，接到 ${box}`, state: 'todo' })
      if (canSync) list.push({ key: 'config:' + probe.device_id, kind: 'config', probe, label: `更新采集配置：${deviceName(device)} 不再读这只探头，${box} 开始读它`, state: 'todo' })
    }
    list.push({ key: 'move', kind: 'move', label: `${deviceName(device)} 换到 ${unit.name}${carried ? `，${carried} 只探头跟着一起换过去` : ''}`, state: 'todo' })
    void run(list)
  }

  async function transfer(probe: Device, stay: Stay, at: string, m: Memo) {
    if (!m.body || !m.uncertain) {
      m.body = undefined
      const options = await transferApi.options(client, org, probe.device_id, at)
      const target = options.gateways.find(g => g.gateway_id === stay.gatewayId)
      if (!target) throw stop('原塘的这个盒子现在不能接这只探头（可能刚被换走，或没有权限），请关闭后重新打开再试。')
      if (!target.buses.length) throw stop(NO_CONFIG_TARGET)
      const bus = target.buses.find(b => b.bus_id === (soleBus(target) || stay.busId))
      if (!bus) throw stop('原塘的这个盒子有两路 485，请关闭后重新打开，选好探头接在哪一路。')
      if (![options.source.config_revision, target.config_revision].every(v => Number.isSafeInteger(v) && Number(v) > 0)) throw stop('盒子的配置版本还没确认，请稍后重试。')
      m.commandId = newCommandId()
      m.body = {
        client_command_id: m.commandId, reason: REASON, occurred_at: at, expected: withTarget(options.expected, target),
        target_gateway_id: target.gateway_id, target_bus_id: bus.bus_id, target_modbus_address: Number(stay.address),
        source_config_revision: options.source.config_revision, target_config_revision: target.config_revision,
      }
    }
    m.changeId = (await transferApi.transfer(client, org, probe.device_id, m.body)).change_id
  }

  /** 两个盒子的采集配置：换塘的盒子不再读这只探头，原塘的盒子开始读它。每次重读计划，已导入的一侧不再导入。 */
  async function configure(registered: Memo | undefined, m: Memo) {
    if (!registered?.changeId) throw stop('探头留在原塘的登记还没有完成，不能更新采集配置。')
    m.sides ??= { SOURCE: newCommandId(), TARGET: newCommandId() }
    const current = await transferApi.plan(client, org, registered.changeId)
    if (!current.source.already_configured) await transferApi.importPlan(client, org, current, 'SOURCE', REASON, m.sides.SOURCE)
    if (!current.target.already_configured) await transferApi.importPlan(client, org, current, 'TARGET', REASON, m.sides.TARGET)
  }

  async function move(p: Plan, m: Memo) {
    if (!m.body || !m.uncertain) {
      m.body = undefined
      let expected = device.expected
      // 前面登记过留下的探头、或这是重试：盒子的版本已经变了，重读设备清单拿最新版本
      if (Object.keys(p.stays).length || m.commandId) {
        const fresh = (await deviceApi.board(client, org)).items.find(d => d.kind === 'GATEWAY' && d.device_id === device.device_id)
        if (!fresh || fresh.expected == null) throw stop('读不到这个盒子的最新记录，请关闭后重新打开再试。')
        if (fresh.unit_id === p.unit.unit_id) return
        expected = fresh.expected
      }
      m.commandId = newCommandId()
      m.body = { client_command_id: m.commandId, target_unit_id: p.unit.unit_id, occurred_at: p.moveAt, expected }
    }
    await deviceApi.move(client, org, device.gateway_id, m.body as Parameters<typeof deviceApi.move>[3])
  }

  async function perform(step: Step) {
    const p = plan.current!
    const m = memo.current.get(step.key) ?? {}
    memo.current.set(step.key, m)
    try {
      if (step.kind === 'sync') {
        m.ids ??= new Map((step.changes ?? []).map(c => [`${c.change_id}:${c.plan}`, newCommandId()]))
        await syncPending(client, org, step.changes ?? [], REASON, m.ids)
      } else if (step.kind === 'transfer') await transfer(step.probe!, p.stays[step.probe!.device_id], p.stayAt, m)
      else if (step.kind === 'config') await configure(memo.current.get('transfer:' + step.probe!.device_id), m)
      else await move(p, m)
      m.uncertain = false
    } catch (reason) {
      m.uncertain = uncertainResult(reason)
      throw reason
    }
  }

  /** 按顺序做还没完成的步骤；一步没成功就停下，后面的（包括盒子换塘）都不做。 */
  async function run(list: Step[]) {
    setBusy(true)
    let current = list.map(s => (s.state === 'done' ? s : { ...s, state: 'todo' as const, error: undefined }))
    const put = (index: number, change: Partial<Step>) => { current = current.map((s, i) => (i === index ? { ...s, ...change } : s)); setSteps(current) }
    setSteps(current)
    for (let i = 0; i < current.length; i += 1) {
      if (current[i].state === 'done') continue
      put(i, { state: 'running' })
      try {
        await perform(current[i])
        put(i, { state: 'done' })
      } catch (reason) {
        put(i, { state: 'failed', error: explain(reason, '这一步没有成功，请稍后重试。') })
        setBusy(false)
        return
      }
    }
    setBusy(false)
    const p = plan.current!
    const carried = probes.length - Object.keys(p.stays).length, stayed = Object.keys(p.stays).length
    const unsynced = !canSync && stayed ? '（采集配置待同步：请有采集配置权限的人在设备中心点“同步配置”，同步前它们不会出数据）' : ''
    onDone(`${install ? '已装到塘' : '已换塘'}：${deviceName(device)} → ${p.unit.name}${carried ? `，${carried} 只探头跟着一起换过去` : ''}${stayed ? `；${stayed} 只探头留在原塘${unsynced}` : ''}。`)
  }

  /** 中途关闭：照实说做到哪、哪些探头已接到原塘的盒子但配置还没同步（设备中心会一直标出来）。 */
  function closeUnfinished() {
    const list = steps ?? []
    const done = list.filter(s => s.state === 'done').length
    if (!done) { onClose(); return }
    const synced = (probe?: Device) => list.some(s => s.kind === 'config' && s.probe?.device_id === probe?.device_id && s.state === 'done')
    const waiting = list.filter(s => s.kind === 'transfer' && s.state === 'done' && !synced(s.probe)).map(s => deviceTitle(s.probe!))
    onDone(`换塘没有做完：盒子还在原塘（已完成 ${done} 步）。${waiting.length
      ? `${waiting.join('、')} 已接到原塘的盒子，但采集配置还没同步，同步前不会出数据；设备中心会标“配置待同步”，${canSync ? '可以点“同步配置”，或再点“换塘”接着做。' : '请有采集配置权限的人点“同步配置”。'}`
      : '可以再点“换塘”接着做。'}`)
  }

  const title = `${verb} · ${deviceName(device)}`
  if (steps) {
    const failed = steps.find(s => s.state === 'failed')
    const running = steps.findIndex(s => s.state === 'running')
    const summary = failed ? `第 ${steps.indexOf(failed) + 1} 步没成功，后面的步骤还没做。` : running >= 0 ? `正在做第 ${running + 1} 步，共 ${steps.length} 步。` : `共 ${steps.length} 步。`
    return (
      <Dialog open onClose={() => { if (!busy) closeUnfinished() }} title={title} size="md" closeOnScrim={false} closeDisabled={busy}
        footer={failed && !busy
          ? <><Button onClick={closeUnfinished}>关闭</Button><Button variant="primary" onClick={() => void run(steps)}>重试剩下的步骤</Button></>
          : <Button variant="primary" loading>{`正在${verb}…`}</Button>}>
        <div className="device-move">
          <p className="board-muted" role="status">{summary}</p>
          <ol className="device-move__steps" aria-label="换塘进度">
            {steps.map((s, i) => (
              <li key={s.key} className="device-move__step" data-state={s.state} aria-current={s.state === 'running' ? 'step' : undefined}>
                <span className="device-move__num" aria-hidden="true">{s.state === 'done' ? '✓' : i + 1}</span>
                <span className="device-move__label">{s.label}</span>
                <Pill tone={stateTone[s.state]} dot={false}>{stateText[s.state]}</Pill>
                {s.error && <p className="board-error device-move__error" role="alert">{s.error}</p>}
              </li>
            ))}
          </ol>
          {failed && <p className="board-muted">已完成的步骤不会撤销，重试时也不会重做；留下的探头都登记好之前，盒子不会换塘。</p>}
        </div>
      </Dialog>
    )
  }

  const lockedId = `box-move-locked-${device.device_id}`
  return (
    <Dialog open onClose={onClose} title={title} size="md" description={install ? '盒子只能装到它所属基地里的塘。' : '盒子只能换到同一个基地里的其他塘。'}
      footer={<><Button onClick={onClose}>取消</Button><Button variant="primary" type="submit" form={formId} disabled={!targets.length}>{`确认${verb}`}</Button></>}>
      <form id={formId} className="board-form" onSubmit={submit} noValidate>
        {!targets.length
          ? <EmptyState title={install ? '这个基地没有可用的塘' : '这个基地没有别的塘'} description={install ? '盒子只能装到它所属基地里的塘。' : '盒子只能在同一个基地里换塘。'} compact />
          : <Select label={install ? '装到哪口塘或哪块地' : '搬到哪口塘或哪块地'} value={unitId} placeholder="请选择塘口或地块" onChange={e => setUnitId(e.target.value)}
            options={targets.map(u => ({ value: u.unit_id, label: u.name }))} />}
        <TextField label={install ? '装好的时间' : '搬过去的时间'} type="datetime-local" value={when} onChange={e => setWhen(e.target.value)} />
        <fieldset className="board-choices device-move__probes">
          <legend>盒子上的探头</legend>
          {!probes.length ? <p className="board-muted">这个盒子上还没有探头，只换盒子。</p> : <>
            <p className="board-muted">{`这些探头会跟着盒子一起换到新${to}`}</p>
            {canStay
              ? <p className="board-muted">{`不跟着走的取消勾选：它会留在原${from}，接到原${from}的另一个盒子上。`}</p>
              : <p className="board-muted" id={lockedId}>{`原${from}没有别的盒子，探头只能跟着盒子走`}</p>}
            {probes.map(probe => {
              const stay = stays[probe.device_id]
              const list = stay ? buses?.get(stay.gatewayId) : undefined
              return (
                <div key={probe.device_id} className="device-move__probe">
                  <Checkbox label={deviceTitle(probe)} checked={!stay} disabled={!canStay} aria-describedby={canStay ? undefined : lockedId}
                    onChange={e => follow(probe, e.target.checked)} />
                  {stay && (
                    <div className="device-move__stay" role="group" aria-label={`${deviceTitle(probe)} 留在原塘`}>
                      <Select label="留在原塘：接到哪个盒子" value={stay.gatewayId} placeholder="请选择盒子"
                        onChange={e => edit(probe, { gatewayId: e.target.value, busId: '' })}
                        options={otherBoxes.map(b => ({ value: b.gateway_id, label: deviceName(b) }))} />
                      {list && list.length > 1 && (
                        <Select label="接在哪一路" value={list.includes(stay.busId) ? stay.busId : ''} placeholder="请选择"
                          onChange={e => edit(probe, { busId: e.target.value })} options={list.map(id => ({ value: id, label: busName(id, list.length) }))} />
                      )}
                      <NumberField label="探头地址" value={stay.address} onChange={e => edit(probe, { address: e.target.value })}
                        hint={probe.address != null ? '已按探头现在的地址填好；和探头上设的 485 地址一致（1–247）' : '和探头上设的 485 地址一致（1–247）'} />
                    </div>
                  )}
                </div>
              )
            })}
          </>}
        </fieldset>
        {pending.length > 0 && (
          <p className="device-move__pending" role="note">{`这个盒子还有 ${pendingIds.length} 份换盒后的采集配置没同步（${pendingNames.join('、')}），同步前这些探头不会出数据。${canSync
            ? '确认换塘时会先把它们同步好。'
            : '你没有采集配置权限，请有权限的人在设备中心点“同步配置”；不影响这次换塘。'}`}</p>
        )}
        <p className="board-muted">{!Object.keys(stays).length
          ? `这里只登记盒子已经搬到新${to}，不会远程改设备配置。`
          : canSync
            ? `会先把留下的探头逐只登记到原${from}的盒子上并更新采集配置，全部成功后才登记盒子换塘。`
            : `会先把留下的探头逐只登记到原${from}的盒子上，再登记盒子换塘。你没有采集配置权限：留下的探头的采集配置要由有权限的人在设备中心点“同步配置”，同步前它们不会出数据。`}</p>
        {error && <p className="board-error" role="alert">{error}</p>}
      </form>
    </Dialog>
  )
}
