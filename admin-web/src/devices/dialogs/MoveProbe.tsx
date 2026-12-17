// 换到别的盒子。默认不给哪一路和地址，由后端保持原地址、挑一路没占用的；每一路都占了才要先改探头地址。
import { useState } from 'react'
import { NumberField, Pill } from '../../design'
import { TRY_AGAIN, useCommand } from '../../useCommand'
import { devicesApi, isBox, type BoxChange, type BoxRow, type BoxState, type RelocationBody } from '../devices.api'
import { stateTone } from '../stateTone'
import type { BoxDialogProps } from './dialogProps'
import { changeDone, DialogForm, explained, freeAddress, mergeExpected, Option, Reading, useFreshDetail, useLoaded, validAddress } from './shared'

const ONLINE: BoxState[] = ['NORMAL', 'PROBE_NO_DATA', 'NO_PROBE', 'NEEDS_REVIEW']

export function MoveProbeDialog({ client, org, detail, probe, onClose, onDone }: BoxDialogProps) {
  const { box, station } = detail
  const { fresh, reread } = useFreshDetail(client, org, detail)
  const board = useLoaded(() => devicesApi.board(client, org), [client, org])
  // 直接装在基地上的盒子只接气象站
  const fits = (row: BoxRow) => row.place !== 'STATION' || probe?.use_kind === 'WEATHER'
  const boxes = (board.data?.items ?? []).filter((row): row is BoxRow => isBox(row) && row.installed && row.station_id === station.station_id && row.gateway_id !== box.gateway_id && ONLINE.includes(row.state) && fits(row))
  const [chosen, setChosen] = useState(''), [typed, setTyped] = useState<string | null>(null), [invalid, setInvalid] = useState('')
  const target = boxes.find(row => row.gateway_id === (chosen || (boxes.length === 1 ? boxes[0].gateway_id : '')))
  const there = useLoaded(async () => target ? devicesApi.box(client, org, target.gateway_id) : null, [client, org, target?.gateway_id])
  const { run, busy, uncertain, error } = useCommand<BoxChange | true>(undefined, undefined, TRY_AGAIN)
  if (!probe) return null
  const latest = fresh.probes.find(item => item.device_id === probe.device_id) ?? probe

  // 只看通信参数相同的那几路：别的路后端也不会放
  const here = fresh.technical?.buses.find(bus => bus.bus_id === latest.bus_id)
  const ports = here ? (there.data?.technical?.buses ?? []).filter(bus => (['baudrate', 'data_bits', 'parity', 'stop_bits'] as const).every(key => bus[key] === here[key])) : []
  const usedOn = (busId: string) => (there.data?.probes ?? []).filter(item => item.bus_id === busId && item.device_id !== probe.device_id).map(item => item.address)
  const taken = ports.length > 0 && ports.every(port => usedOn(port.bus_id).includes(latest.address))
  const room = taken ? ports.map(port => ({ busId: port.bus_id, address: freeAddress(usedOn(port.bus_id)) })).find(item => item.address !== undefined) : undefined
  const address = typed ?? String(room?.address ?? '')

  const submit = async () => {
    if (!target) return
    const body: RelocationBody = { reason: '换到别的盒子', expected: mergeExpected(latest.expected, there.data?.box.expected ?? target.expected), target_gateway_id: target.gateway_id }
    if (taken && !uncertain) {
      const port = validAddress(address) ? ports.find(item => !usedOn(item.bus_id).includes(Number(address))) : undefined
      if (!port) return setInvalid(validAddress(address) ? '这个地址也有探头了，请换一个。' : '地址要在 1 到 247 之间。')
      Object.assign(body, { target_bus_id: port.bus_id, target_modbus_address: Number(address) })
    }
    const result = await run<BoxChange | true>(key => explained(devicesApi.moveProbe(client, org, probe.device_id, body, key)), async () => {
      board.retry(); there.retry()
      return (await reread()).probes.some(item => item.device_id === probe.device_id) ? undefined : true
    })
    if (result) onDone(...changeDone(result, '已经换好'))
    // 没换成可能是那台盒子刚加了探头，重新看哪个地址空着
    else there.retry()
  }
  const none = board.data && !boxes.length
  return <DialogForm title="换到别的盒子" description={`${box.name} / ${probe.name}`} submitLabel={none ? undefined : taken ? '地址改好了，换过去' : '换过去'} disabled={!uncertain && (!target || !there.data && !there.failed)}
    busy={busy} uncertain={uncertain} error={invalid || error} onSubmit={() => { void submit() }} onClose={onClose}>
    {!board.data ? <Reading {...board} /> : none ? <p>这个基地没有别的在线盒子。</p> : <>
      <div className="devices-options" role="radiogroup" aria-label="换到哪台盒子">{boxes.map(row => <Option key={row.gateway_id} name="move-probe" value={row.gateway_id} title={row.name} note={row.unit_name ?? row.station_name}
        side={<Pill tone={stateTone(row.state)}>{row.state_label}</Pill>} checked={row === target} onSelect={value => { setChosen(value); setTyped(null); setInvalid('') }} />)}</div>
      {taken && <><p role="note">那台盒子上已经有地址 {latest.address} 的探头。{room ? `先把这只探头的地址改成 ${room.address}，再换过去。` : '没有空的地址了。'}</p>
        <NumberField label="改好的地址" value={address} onChange={event => { setInvalid(''); setTyped(event.target.value) }} /></>}
      <p className="devices-muted">从现在起，读数算到新盒子所在的地方。</p>
    </>}
  </DialogForm>
}
