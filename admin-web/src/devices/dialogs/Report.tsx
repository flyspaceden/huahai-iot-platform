import { useState } from 'react'
import { Select, Textarea } from '../../design'
import { useCommand } from '../../useCommand'
import { devicesApi, type WorkOrder } from '../devices.api'
import type { BoxDialogProps } from './dialogProps'
import { DialogForm } from './shared'

/** 维修单标题最多 100 个字，长的全文放在说明里。 */
const TITLE = 100

export function ReportDialog({ client, org, detail, probe, onClose, onDone }: BoxDialogProps) {
  const { box, probes } = detail
  const [target, setTarget] = useState(probe?.device_id ?? (box.state === 'PROBE_NO_DATA' && probes.some(item => item.device_id === box.next_device_id) ? box.next_device_id! : ''))
  const [text, setText] = useState(''), [invalid, setInvalid] = useState('')
  const { run, busy, uncertain, error } = useCommand<WorkOrder>()
  const submit = async () => {
    const said = text.trim()
    if (!said) return setInvalid('请写一句什么情况。')
    const body = { device_kind: target ? 'SENSOR' as const : 'GATEWAY' as const, device_id: target || box.device_id, ...(said.length > TITLE ? { title: said.slice(0, TITLE - 1) + '…', detail: said } : { title: said }) }
    if (await run(key => devicesApi.report(client, org, body, key))) onDone('已报修，在“维修单”里看进度')
  }
  return <DialogForm title="报修" description={box.name} submitLabel="报修" busy={busy} uncertain={uncertain} error={invalid || error} onSubmit={() => { void submit() }} onClose={onClose}>
    {probes.length > 0 && <Select label="哪里坏了" value={target} onChange={event => setTarget(event.target.value)} options={[{ value: '', label: '盒子' }, ...probes.map(item => ({ value: item.device_id, label: item.name }))]} />}
    <Textarea label="什么情况" required maxLength={2000} placeholder="例如：指示灯不亮" value={text} onChange={event => { setInvalid(''); setText(event.target.value) }} />
  </DialogForm>
}
