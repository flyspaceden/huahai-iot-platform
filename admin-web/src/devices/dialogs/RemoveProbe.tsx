import { useState } from 'react'
import { TRY_AGAIN, useCommand } from '../../useCommand'
import { devicesApi, type BoxChange, type RemovalBody } from '../devices.api'
import type { BoxDialogProps } from './dialogProps'
import { changeDone, DialogForm, explained, Option, useFreshDetail } from './shared'

const REASONS: Array<[RemovalBody['reason_code'], string]> = [['BROKEN', '坏了'], ['UNUSED', '不用了']]

export function RemoveProbeDialog({ client, org, detail, probe, onClose, onDone }: BoxDialogProps) {
  const { fresh, reread } = useFreshDetail(client, org, detail)
  const [code, setCode] = useState<string>('')
  const { run, busy, uncertain, error } = useCommand<BoxChange | true>(undefined, undefined, TRY_AGAIN)
  if (!probe) return null
  const latest = fresh.probes.find(item => item.device_id === probe.device_id) ?? probe
  const submit = async () => {
    const [reason_code, reason] = REASONS.find(([value]) => value === code)!
    const body: RemovalBody = { reason_code, reason, expected: latest.expected ?? [] }
    const result = await run<BoxChange | true>(key => explained(devicesApi.removeProbe(client, org, probe.device_id, body, key)),
      async () => (await reread()).probes.some(item => item.device_id === probe.device_id) ? undefined : true)
    if (result) onDone(...changeDone(result, '已经取下'))
  }
  return <DialogForm title="取下探头" description={`${detail.box.name} / ${probe.name}`} submitLabel="取下" danger disabled={!code} busy={busy} uncertain={uncertain} error={error} onSubmit={() => { void submit() }} onClose={onClose}>
    <div className="devices-options" role="radiogroup" aria-label="为什么取下">{REASONS.map(([value, label]) => <Option key={value} name="remove-reason" value={value} title={label} checked={code === value} onSelect={setCode} />)}</div>
    <p>取下后不能撤销。同一只装回来会当成新探头，曲线重新开始。以前的数据都保留。</p>
  </DialogForm>
}
