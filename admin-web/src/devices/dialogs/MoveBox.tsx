// 换地方，也用来把没装的盒子装上。探头默认一起走；要留几只在原处时走原来的逐步流程。
import { useContext, useState } from 'react'
import { Button } from '../../design'
import { canSyncConfig, type TransferOptions } from '../../deviceBoard/api'
import BoxMoveDialog from '../../deviceBoard/BoxMoveDialog'
import { PermissionContext } from '../../PermissionContext'
import { TRY_AGAIN, useCommand } from '../../useCommand'
import { devicesApi, isBox } from '../devices.api'
import type { BoxDialogProps } from './dialogProps'
import { DialogForm, explained, Option, Reading, useFreshDetail, useLoaded } from './shared'

export function MoveBoxDialog({ client, org, detail, onClose, onDone }: BoxDialogProps) {
  const { box, unit, station, probes } = detail
  const { fresh, reread } = useFreshDetail(client, org, detail)
  const functions = useContext(PermissionContext)
  const loaded = useLoaded(async () => {
    const query = new URLSearchParams({ kind: 'DEPLOY', source_id: box.gateway_id })
    const [options, board] = await Promise.all([client.request<Pick<TransferOptions, 'units'>>(client.organizationPath(org, '/collection/options?' + query)), devicesApi.board(client, org)])
    return { units: options.units.filter(item => String(item.station_id) === station.station_id), items: board.items }
  }, [client, org, box.gateway_id, station.station_id])
  const [chosen, setChosen] = useState(''), [staying, setStaying] = useState(false)
  const { run, busy, uncertain, error } = useCommand<{ change_id: string }>(undefined, undefined, TRY_AGAIN)
  const items = loaded.data?.items ?? [], units = (loaded.data?.units ?? []).filter(item => item.unit_id !== unit?.unit_id)
  const target = units.find(item => item.unit_id === (chosen || (units.length === 1 ? units[0].unit_id : '')))
  const boxesIn = (unitId?: string) => items.filter(row => isBox(row) && row.installed && row.unit_id === unitId && row.gateway_id !== box.gateway_id)

  if (staying) return <BoxMoveDialog client={client} org={org} device={fresh.box} items={items} units={units} canSync={canSyncConfig(functions, org)} onClose={onClose} onDone={onDone} />
  const submit = async () => {
    if (!target) return
    const body = { target_unit_id: target.unit_id, occurred_at: new Date().toISOString(), reason: unit ? '换地方' : '装上', expected: fresh.box.expected ?? [] }
    const result = await run(key => explained(devicesApi.moveBox(client, org, box.gateway_id, body, key)),
      async () => (await reread()).unit?.unit_id === target.unit_id ? { change_id: '' } : undefined)
    if (result) onDone(`现在装在${target.name}`)
  }
  const none = loaded.data && !units.length
  return <DialogForm title={unit ? '换地方' : '装到塘或地块'} description={box.name} submitLabel={none ? undefined : unit ? '换过去' : '装上'} disabled={!target} busy={busy} uncertain={uncertain} error={error} onSubmit={() => { void submit() }} onClose={onClose}>
    {!loaded.data ? <Reading {...loaded} /> : none ? <p>这个基地没有{unit ? '别的' : '可用的'}塘或地块。</p> : <>
      <div className="devices-options" role="radiogroup" aria-label="换到哪里">{units.map(item => <Option key={item.unit_id} name="move-box" value={item.unit_id} title={item.name} side={boxesIn(item.unit_id).length > 0 && '已有盒子'} checked={item === target} onSelect={setChosen} />)}</div>
      {unit && probes.length > 0 && <p className="devices-muted">探头跟着一起走。{boxesIn(unit.unit_id).length > 0 && <Button size="sm" variant="text" onClick={() => setStaying(true)}>有探头留在原处</Button>}</p>}
    </>}
  </DialogForm>
}
