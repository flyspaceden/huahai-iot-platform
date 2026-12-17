import { useState } from 'react'
import { Checkbox } from '../../design'
import { TRY_AGAIN, useCommand } from '../../useCommand'
import { devicesApi, type Disposition } from '../devices.api'
import type { BoxDialogProps } from './dialogProps'
import { DialogForm, explained, Option, useFreshDetail } from './shared'

export function RetireBoxDialog({ client, org, detail, order, onClose, onDone }: BoxDialogProps) {
  const { box } = detail, count = detail.probes.length
  const { fresh, reread } = useFreshDetail(client, org, detail)
  const [choice, setChoice] = useState<Disposition>(order?.resolution === 'RETIRED' || !box.installed ? 'SCRAPPED' : 'DETACHED')
  // 两步的按钮在同一个位置，要勾选才能点，免得连点两下就报废
  const [confirming, setConfirming] = useState(false), [understood, setUnderstood] = useState(false)
  const { run, busy, uncertain, error } = useCommand<object>(undefined, undefined, TRY_AGAIN)
  const scrap = choice === 'SCRAPPED', title = box.installed ? '拆回或报废' : '报废'
  const submit = async () => {
    if (scrap && !confirming) return setConfirming(true)
    const body = { occurred_at: new Date().toISOString(), reason: order?.title || (scrap ? '报废' : '拆回'), expected: fresh.box.expected ?? [] }
    const result = await run(key => explained(devicesApi.retireBox(client, org, box.gateway_id, choice, body, key)), async () => {
      const next = (await reread()).box
      return (scrap ? next.scrapped : !next.installed) ? {} : undefined
    })
    if (result) onDone(scrap ? '已报废' : '已拆回，放在“没装”里')
  }
  const kept = <p>{count > 0 && `${count} 只探头会停止读数。`}以前的数据都保留。</p>
  if (confirming) return <DialogForm title="确认报废" description={box.name} submitLabel="确认报废" danger disabled={!understood} busy={busy} uncertain={uncertain} error={error} onSubmit={() => { void submit() }} onClose={onClose}>
    {kept}<Checkbox label="我知道报废后不能恢复" checked={understood} onChange={event => setUnderstood(event.target.checked)} />
  </DialogForm>
  return <DialogForm title={title} description={box.name} submitLabel={scrap ? '报废' : '拆回'} danger={scrap} busy={busy} uncertain={uncertain} error={error} onSubmit={() => { void submit() }} onClose={onClose}>
    <div className="devices-options" role="radiogroup" aria-label={title}>
      {box.installed && <Option name="retire-box" value="DETACHED" title="拆回" note="以后还能装" checked={!scrap} onSelect={() => setChoice('DETACHED')} />}
      <Option name="retire-box" value="SCRAPPED" title="报废" note="不再使用，不能恢复" checked={scrap} onSelect={() => setChoice('SCRAPPED')} />
    </div>{kept}
  </DialogForm>
}
