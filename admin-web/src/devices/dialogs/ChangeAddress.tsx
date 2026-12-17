// 改已装探头的地址：先写进探头，再改盒子的设置。写完没存设置就关掉的，下次打开接着存。
import { useContext, useState } from 'react'
import { adminApi } from '../../api'
import { usePondApi } from '../../AdminPondContext'
import { editProbeDevice, type PublishedModel } from '../../collectionConfig'
import { Button, NumberField } from '../../design'
import { PermissionContext } from '../../PermissionContext'
import SensorAddressMaintenance from '../../SensorAddressMaintenance'
import { useCommand } from '../../useCommand'
import { canDo, type ModelExtras } from '../devices.api'
import { readBoxConfiguration, saveBoxConfiguration } from './boxConfiguration'
import type { BoxDialogProps } from './dialogProps'
import { DialogForm, freeAddress, InBoxPond, Reading, useLoaded, validAddress } from './shared'

export const ChangeAddressDialog = (props: BoxDialogProps) => <InBoxPond detail={props.detail}><ChangeAddress {...props} /></InBoxPond>

type Task = { status: string; profile_id?: string; bus_id?: string; old_address?: number; new_address?: number; reconciled_address?: number | null }

function ChangeAddress({ org, detail: { box }, probe, onClose, onDone }: BoxDialogProps) {
  const api = usePondApi(), functions = useContext(PermissionContext), gateway = box.gateway_id
  // 写完探头必须改盒子的设置，没有这个权限就不让写，免得探头改了、盒子还按老地址读
  const allowed = canDo({ functions, farm: new Set() }, org, 'CONFIGURE')
  const loaded = useLoaded(async () => {
    const [saved, task, models] = await Promise.all([
      readBoxConfiguration(api, gateway), api.read<Task | null>(`/gateways/${encodeURIComponent(gateway)}/address-changes`),
      adminApi.read<{ published: Array<PublishedModel & Partial<ModelExtras>> }>(`/sensor-model-templates?organization_id=${encodeURIComponent(org)}&summary=true`),
    ])
    const profile = models.published.find(model => model.template.template_id === probe?.template_id && model.template.version === probe.template_version)?.address_profile ?? null
    return { saved, task, profile }
  }, [gateway, org, probe?.asset_id])
  const [typed, setTyped] = useState<string | null>(null), [picked, setPicked] = useState<number | null>(null), [invalid, setInvalid] = useState('')
  const [written, setWritten] = useState<number | null>(null)
  const { run, busy, uncertain, error } = useCommand<true>()
  if (!probe) return null

  const frame = { title: '改探头地址', description: `${box.name} / ${probe.name}`, onClose }
  if (!loaded.data) return <DialogForm {...frame}><Reading {...loaded} /></DialogForm>
  const { saved: { configuration, revision, applied }, task, profile } = loaded.data
  const device = configuration.devices.find(item => item.asset_id === probe.asset_id)
  const problem = !profile ? '这种探头不能在这里改地址。' : !allowed ? '改地址还要改盒子的设置，请有“网关与采集配置”权限的人来做。' : !device ? '盒子的设置里没有这只探头。' : ''
  if (problem || !profile || !device) return <DialogForm {...frame}><p>{problem}</p></DialogForm>

  const save = async (address: number) => {
    setWritten(address)
    const next = editProbeDevice(configuration, probe.asset_id, { address })
    const result = await run(key => saveBoxConfiguration(api, gateway, next, revision, key), async () => {
      loaded.retry()
      const now = (await readBoxConfiguration(api, gateway)).configuration.devices.find(item => item.asset_id === probe.asset_id)
      return now?.modbus_address === address || undefined
    })
    if (result) onDone(`地址已改成 ${address}${device.enabled ? '' : '，记得恢复使用这只探头'}`)
  }
  if (written !== null) return <DialogForm {...frame} submitLabel="存到盒子" busy={busy} uncertain={uncertain} error={error} onSubmit={() => { void save(written) }}><p>探头已经是地址 {written}，还要存到盒子的设置里。</p></DialogForm>

  const bus = device.bus_id, old = device.modbus_address
  // 上次给这只探头写过（写成了没存，或结果还不确定）：接着那一次，不重新挑地址
  const left = task && task.profile_id === profile && task.bus_id === bus && task.old_address === old && !['FAILED', 'EXPIRED'].includes(task.status) && task.reconciled_address !== old ? task.new_address : undefined
  const next = picked ?? left
  if (next !== undefined) return <DialogForm {...frame} actions={picked !== null && <Button variant="text" onClick={() => { setPicked(null); loaded.retry() }}>重新选地址</Button>}>
    <SensorAddressMaintenance key={next} gatewayId={gateway} configuration={configuration} ready={applied} onApplied={address => { void save(address) }} preset={{ profile, busId: bus, oldAddress: old, newAddress: next }} />
  </DialogForm>

  const used = configuration.devices.filter(item => item.bus_id === bus).map(item => item.modbus_address)
  const address = typed ?? String(freeAddress(used) ?? '')
  const pick = () => validAddress(address) ? used.includes(Number(address)) ? setInvalid('这个地址已经有探头了，请换一个。') : setPicked(Number(address)) : setInvalid('地址要在 1 到 247 之间。')
  const waiting = profile === 'HK_TH_ID_000A_V1' && device.enabled ? '先停用这只探头，等盒子收到新设置后再来改地址。' : applied ? '' : '盒子还没收到最新设置，收到后再来改地址。'
  return <DialogForm {...frame} submitLabel={waiting ? undefined : '下一步'} error={invalid} onSubmit={pick}>
    {waiting ? <p>{waiting}</p> : <><p>现在是地址 {old}。</p><NumberField label="改成" value={address} onChange={event => { setInvalid(''); setTyped(event.target.value) }} /></>}
  </DialogForm>
}
