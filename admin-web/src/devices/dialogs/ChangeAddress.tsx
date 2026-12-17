// 改已装探头的地址：先写进探头，写好后自动改盒子的设置。没存上就关掉的，下次打开接着存。
import { useEffect, useRef, useState } from 'react'
import { adminApi } from '../../api'
import { usePondApi } from '../../AdminPondContext'
import type { PublishedModel } from '../../collectionConfig'
import { Button, NumberField } from '../../design'
import SensorAddressMaintenance from '../../SensorAddressMaintenance'
import { diagnosticBlock, diagnosticRequestError, runDiagnosticRead } from '../../sensorDiagnosticRead'
import { TRY_AGAIN, useCommand } from '../../useCommand'
import type { ModelExtras } from '../devices.api'
import { readBoxConfiguration } from './boxConfiguration'
import type { BoxDialogProps } from './dialogProps'
import { DialogForm, explained, freeAddress, InBoxPond, Reading, useLoaded, validAddress } from './shared'

export const ChangeAddressDialog = (props: BoxDialogProps) => <InBoxPond detail={props.detail}><ChangeAddress {...props} /></InBoxPond>

type Task = {
  request_id: string; status: string; profile_id?: string; bus_id?: string; old_address?: number; new_address?: number; reconciled_address?: number | null
  /** 写探头时盒子的设置是第几版。 */
  config_revision?: number
}
/** confirmed：写完以后别人又存过设置，人认过是这只，新地址也读通了。 */
type Written = { address: number; changeId: string; confirmed?: boolean }
const UNSAVED = '探头地址已经改好，盒子设置还没存，现在读不到数'
const MAYBE = '探头地址可能已经改了，盒子设置还没存，请再点“改地址”核对'
const TEXT = { MODBUS_ADDRESS_CONFLICT: '这一路上已经有这个地址的探头。', SCOPE_FORBIDDEN: '没有权限存盒子设置，请联系公司负责人。', ROLE_FORBIDDEN: '没有权限存盒子设置，请联系公司负责人。' }

function ChangeAddress({ org, detail: { box, unit }, probe, onClose, onDone }: BoxDialogProps) {
  const api = usePondApi(), gateway = box.gateway_id, path = `/gateways/${encodeURIComponent(gateway)}/address-changes`
  const loaded = useLoaded(async () => {
    const [saved, task, models] = await Promise.all([
      readBoxConfiguration(api, gateway), api.read<Task | null>(path),
      adminApi.read<{ published: Array<PublishedModel & Partial<ModelExtras>> }>(`/sensor-model-templates?organization_id=${encodeURIComponent(org)}&summary=true`),
    ])
    const profile = models.published.find(model => model.template.template_id === probe?.template_id && model.template.version === probe.template_version)?.address_profile ?? null
    return { saved, task, profile }
  }, [gateway, org, probe?.asset_id])
  const [typed, setTyped] = useState<string | null>(null), [picked, setPicked] = useState<number | null>(null), [invalid, setInvalid] = useState('')
  /** 不接着上次那条，从头挑地址。 */
  const [ignored, setIgnored] = useState('')
  const [written, setWritten] = useState<Written | null>(null), [leaving, setLeaving] = useState(false)
  /** 写入已经发出，还没有结果。 */
  const [sent, setSent] = useState(false)
  /** 在新地址试读；关掉或选了“不是”就作废。 */
  const [reading, setReading] = useState(false), trial = useRef(0)
  useEffect(() => () => { trial.current++ }, [])
  const { run, busy, error } = useCommand<true>(undefined, undefined, TRY_AGAIN)
  if (!probe) return null

  const frame = { title: '改探头地址', description: `${box.name} / ${probe.name}`, onClose }
  if (!loaded.data) return <DialogForm {...frame}><Reading {...loaded} /></DialogForm>
  const { saved: { configuration, revision, applied }, task, profile } = loaded.data
  const device = configuration.devices.find(item => item.asset_id === probe.asset_id)
  if (!profile || !device) return <DialogForm {...frame}><p>{profile ? '盒子的设置里没有这只探头。' : '这种探头不能在这里改地址。'}</p></DialogForm>

  const restart = () => { trial.current++; setReading(false); setWritten(null); setPicked(null); setInvalid(''); setLeaving(false); loaded.retry() }
  const save = async (value: Written) => {
    setWritten(value); setLeaving(false)
    const saved = await run(async key => {
      // 写完以后别人又存过一版：不能直接存，重读后先问是不是这只
      if (!value.confirmed && (await readBoxConfiguration(api, gateway)).revision !== revision) throw { reasonCode: 'VERSION_CONFLICT', status: 409 }
      // 不走塘上下文：没权限时它会停住，再存就发不出去了。哪台盒子、哪条记录都已定好
      const reply = await explained(adminApi.mutate<{ revision?: number }>(`${path}/${encodeURIComponent(value.changeId)}/apply?unit_id=${encodeURIComponent(unit?.unit_id ?? '')}`, 'POST', { physical_asset_id: probe.device_id, confirmed: value.confirmed === true }, { idempotencyKey: key }), TEXT)
      if (!Number.isInteger(reply?.revision)) throw { reasonCode: 'ADMIN_RESPONSE_INVALID' }
      return true as const
    }, async () => {
      const now = await readBoxConfiguration(api, gateway)
      if (now.configuration.devices.find(item => item.asset_id === probe.asset_id)?.modbus_address === value.address) return true
      if (now.revision !== revision) restart()
      return undefined
    })
    if (saved) onDone(`地址已改成 ${value.address}，要重新校准${device.enabled ? '' : '，记得恢复使用这只探头'}`)
  }
  if (written && leaving) return <DialogForm {...frame} submitLabel="仍然关掉" closeLabel="先不关" danger onSubmit={() => onDone(UNSAVED, { pending: true })} onClose={() => setLeaving(false)}><p><strong>{UNSAVED}。</strong></p></DialogForm>
  // 重复存不会多改，所以结果不明时也能关
  if (written) return <DialogForm {...frame} submitLabel="再存一次" closeLabel="关闭" busy={busy} error={error} onSubmit={() => { void save(written) }} onClose={() => setLeaving(true)}>
    <p>{busy ? `探头已经是地址 ${written.address}，正在存盒子设置…` : <strong>{UNSAVED}。</strong>}</p>
  </DialogForm>

  const bus = device.bus_id, old = device.modbus_address
  const others = configuration.devices.filter(item => item.bus_id === bus && item.asset_id !== probe.asset_id).map(item => item.modbus_address)
  // 记录里没有探头编号，只能按这几项认；读到的是这台盒子最新一条，所以后面没有别的改址
  const left = task && task.request_id !== ignored && task.profile_id === profile && task.bus_id === bus && task.old_address === old && task.new_address !== undefined
    && !others.includes(task.new_address)
    && !['FAILED', 'EXPIRED'].includes(task.status) && task.reconciled_address !== old ? { ...task, new_address: task.new_address } : null
  // 写完以后别人又存过设置的，更认不准，要人认、再读通新地址
  const current = left?.config_revision === revision
  const startOver = () => { setIgnored(task?.request_id ?? ''); restart() }
  const again = <Button variant="text" onClick={startOver}>重新选地址</Button>
  const done = left && (left.status === 'APPLIED' || left.reconciled_address === left.new_address)
  if (left && picked === null && done && !current) {
    const check = async () => {
      const mine = ++trial.current, live = () => trial.current === mine
      setInvalid(''); setReading(true)
      try {
        const result = await runDiagnosticRead(api, gateway, { busId: bus, address: left.new_address, block: diagnosticBlock(device.template.blocks) ?? { block_id: '', function: 3, start: 0, count: 1 } }, { current: live })
        if (!live() || result.kind === 'stale') return
        if (result.kind === 'done' && result.state.status === 'OK') return void save({ address: left.new_address, changeId: left.request_id, confirmed: true })
        setInvalid(result.kind === 'done' && result.state.status === 'FAILED' ? `地址 ${left.new_address} 读不到，不是这只或没接好。` : '盒子没有回应，请确认盒子在线后再试。')
      } catch (reason) {
        if (!live()) return
        const refused = diagnosticRequestError(reason)
        setInvalid(refused.kind === 'unsynced' ? '盒子还没收到最新设置，收到后再试。' : refused.text)
      } finally { if (live()) setReading(false) }
    }
    return <DialogForm {...frame} submitLabel={reading ? '正在试读…' : '是这只'} closeLabel="关闭" disabled={reading} error={invalid} actions={<Button variant="text" onClick={startOver}>不是</Button>} onSubmit={() => { void check() }}>
      <p>上次把地址从 {old} 改成 {left.new_address} 已经写进探头，但没存上。是这只吗？</p>
    </DialogForm>
  }
  if (left && picked === null && done) return <DialogForm {...frame} submitLabel="再存一次" closeLabel="关闭" actions={again} onSubmit={() => { void save({ address: left.new_address, changeId: left.request_id }) }}>
    <p>上次已经把地址 {old} 的探头改成 {left.new_address}，盒子设置还没存，现在读不到数。不是这只就重新选地址。</p>
  </DialogForm>
  const next = picked ?? left?.new_address
  const resumed = picked === null ? left : null, asking = leaving && sent
  const finish = (address: number, changeId: string) => { if (resumed?.request_id === changeId && !current) restart(); else void save({ address, changeId }) }
  // 问要不要关时只是藏起来，不能拆掉：还在等写入的结果
  if (next !== undefined) return <DialogForm {...frame} submitLabel={asking ? '仍然关掉' : undefined} closeLabel={asking ? '先不关' : '关闭'} danger={asking} actions={!asking && again} onSubmit={() => onDone(MAYBE, { pending: true })} onClose={() => asking ? setLeaving(false) : sent ? setLeaving(true) : onClose()}>
    {asking && <p><strong>探头地址可能已经改了，盒子设置还没存。</strong></p>}
    <div hidden={asking}>
      {resumed && <p>接着上次改的地址。不是这只就重新选地址。</p>}
      <SensorAddressMaintenance key={next} gatewayId={gateway} configuration={configuration} ready={applied} onApplied={(address, _bus, changeId) => finish(address, changeId)} preset={{ profile, busId: bus, oldAddress: old, newAddress: next }} resume={resumed?.request_id} onSent={now => { setSent(now); if (!now) setLeaving(false) }} />
    </div>
  </DialogForm>

  const used = [...others, old]
  const address = typed ?? String(freeAddress(used) ?? '')
  const pick = () => validAddress(address) ? used.includes(Number(address)) ? setInvalid('这个地址已经有探头了，请换一个。') : setPicked(Number(address)) : setInvalid('地址要在 1 到 247 之间。')
  const waiting = profile === 'HK_TH_ID_000A_V1' && device.enabled ? '先停用这只探头，等盒子收到新设置后再来改地址。' : applied ? '' : '盒子还没收到最新设置，收到后再来改地址。'
  return <DialogForm {...frame} submitLabel={waiting ? undefined : '下一步'} error={invalid} onSubmit={pick}>
    {waiting ? <p>{waiting}</p> : <><p>现在是地址 {old}，改完要重新校准。</p><NumberField label="改成" value={address} onChange={event => { setInvalid(''); setTyped(event.target.value) }} /></>}
  </DialogForm>
}
