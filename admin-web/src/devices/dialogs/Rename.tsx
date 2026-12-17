import { useState } from 'react'
import { TextField } from '../../design'
import { useCommand } from '../../useCommand'
import { devicesApi } from '../devices.api'
import type { BoxDialogProps } from './dialogProps'
import { DialogForm, useFreshDetail } from './shared'

export function RenameDialog({ client, org, detail, onClose, onDone }: BoxDialogProps) {
  const { fresh, reread } = useFreshDetail(client, org, detail)
  const [name, setName] = useState(detail.box.name), [invalid, setInvalid] = useState('')
  const { run, busy, uncertain, error } = useCommand<true>()
  const submit = async () => {
    const wanted = name.trim()
    if (!wanted) return setInvalid('请填写盒子名称。')
    if (!uncertain && wanted === fresh.box.name) return onClose()
    const { box, unit } = fresh
    const saved = await run(key => devicesApi.renameBox(box.gateway_id, unit?.unit_id ?? null, wanted, box.gateway_version, key).then(() => true as const),
      async () => (await reread()).box.name === wanted || undefined)
    if (saved) onDone('名称已改好')
  }
  return <DialogForm title="改名称" submitLabel="保存" busy={busy} uncertain={uncertain} error={invalid || error} onSubmit={() => { void submit() }} onClose={onClose}>
    <TextField label="盒子名称" required maxLength={120} value={name} onChange={event => { setInvalid(''); setName(event.target.value) }} />
  </DialogForm>
}
