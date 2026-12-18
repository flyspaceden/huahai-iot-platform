import { useState } from 'react'
import { usePondApi } from '../../AdminPondContext'
import { changeBus, type CollectionConfig } from '../../collectionConfig'
import { Select } from '../../design'
import { useCommand } from '../../useCommand'
import { readBoxConfiguration, saveBoxConfiguration } from './boxConfiguration'
import type { BoxDialogProps } from './dialogProps'
import { DialogForm, InBoxPond, portName, Reading, useLoaded } from './shared'

export const BusParamsDialog = (props: BoxDialogProps) => <InBoxPond detail={props.detail}><BusParams {...props} /></InBoxPond>

type Bus = CollectionConfig['buses'][number]
const RATES = [1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200]

function BusParams({ detail: { box }, onClose, onDone }: BoxDialogProps) {
  const api = usePondApi()
  const loaded = useLoaded(() => readBoxConfiguration(api, box.gateway_id), [box.gateway_id])
  const [edits, setEdits] = useState<Record<string, Partial<Bus>>>({})
  const { run, busy, uncertain, error } = useCommand<true>()
  const { configuration, revision = 0, empty } = loaded.data ?? {}
  const changed = configuration && Object.entries(edits).reduce((config, [busId, edit]) => {
    const bus = { ...config.buses.find(item => item.bus_id === busId)!, ...edit }
    return changeBus(config, busId, bus.baudrate, bus.parity, bus.stop_bits)
  }, configuration)
  const dirty = changed !== configuration
  const submit = async () => {
    if (!changed) return
    if (!uncertain && !dirty && !empty) return onClose()
    const saved = await run(key => saveBoxConfiguration(api, box.gateway_id, changed, revision, key), async () => { loaded.retry(); return undefined })
    if (saved) onDone('已保存，盒子收到后生效')
  }
  return <DialogForm title="改通信参数" description={box.name} submitLabel="保存" disabled={!uncertain && !changed} busy={busy} uncertain={uncertain} error={error} onSubmit={() => { void submit() }} onClose={onClose}>
    {!changed ? <Reading {...loaded} /> : <>
      {changed.buses.map(bus => {
        const name = portName(bus.bus_id, changed.buses), edit = (value: Partial<Bus>) => setEdits(all => ({ ...all, [bus.bus_id]: { ...all[bus.bus_id], ...value } }))
        return <div className="device-dialog-port" role="group" aria-label={name || '通信参数'} key={bus.bus_id}>{name && <strong>{name}</strong>}
          <Select label="波特率" value={String(bus.baudrate)} onChange={event => edit({ baudrate: Number(event.target.value) })} options={[...new Set([...RATES, bus.baudrate])].map(rate => ({ value: String(rate), label: String(rate) }))} />
          <Select label="校验" value={bus.parity} onChange={event => edit({ parity: event.target.value })} options={[{ value: 'N', label: '无校验' }, { value: 'E', label: '偶校验' }, { value: 'O', label: '奇校验' }]} />
          <Select label="停止位" value={String(bus.stop_bits)} onChange={event => edit({ stop_bits: Number(event.target.value) })} options={[{ value: '1', label: '1' }, { value: '2', label: '2' }]} />
        </div>
      })}
      <p>要和探头说明书上写的一致，改错了整路探头都读不到。</p>
      {dirty && changed.devices.length > 0 && <p>改过的那一路，探头要重新校准。</p>}
    </>}
  </DialogForm>
}
