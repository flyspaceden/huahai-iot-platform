// 换一台新盒子：用没装的旧盒子顶上，或去接一台全新的。做到哪由后端现算，断了打开再点“接着做”。
import { useState } from 'react'
import { Button, Pill } from '../../design'
import { reasonOf, TRY_AGAIN, useCommand } from '../../useCommand'
import { devicesApi, isBox, openDevice, openInstall, type BoxRow, type Disposition, type Replacement } from '../devices.api'
import type { BoxDialogProps } from './dialogProps'
import { DialogForm, explained, Option, Reading, useLoaded } from './shared'

const BRAND_NEW = 'new'
const OLD_BOX: Record<Disposition, string> = { DETACHED: '旧盒子会拆回，放在“没装”里。', SCRAPPED: '旧盒子会报废，不能恢复。' }

export function ReplaceBoxDialog(props: BoxDialogProps) {
  const { client, org, detail: { box } } = props
  const [started, setStarted] = useState<Replacement | null>(null)
  const open = useLoaded(async () => box.replacement_id ? devicesApi.replacement(client, org, box.replacement_id) : null, [client, org, box.replacement_id])
  const current = started ?? open.data
  if (current) return <Progress {...props} value={current} onChange={setStarted} touched={started !== null} />
  if (open.data === undefined) return <DialogForm title="换一台新盒子" description={box.name} onClose={props.onClose}><Reading {...open} /></DialogForm>
  return <Choose {...props} onStarted={setStarted} />
}

function Choose({ client, org, detail, order, onClose, onStarted }: BoxDialogProps & { onStarted: (value: Replacement) => void }) {
  const { box, unit, station } = detail, scrapOld = order?.resolution === 'RETIRED', old_disposition: Disposition = scrapOld ? 'SCRAPPED' : 'DETACHED'
  const board = useLoaded(() => devicesApi.board(client, org), [client, org])
  const spare = (board.data?.items ?? []).filter((row): row is BoxRow => isBox(row) && row.state === 'NOT_INSTALLED' && row.station_id === station.station_id && row.gateway_id !== box.gateway_id)
  const [chosen, setChosen] = useState('')
  const target = chosen || (board.data && !spare.length ? BRAND_NEW : '')
  const { run, busy, uncertain, error } = useCommand<Replacement>(undefined, undefined, TRY_AGAIN)
  const submit = async () => {
    if (target === BRAND_NEW) {
      onClose()
      return openInstall('add-box', { station_id: station.station_id, unit_id: unit?.unit_id, replace: box.gateway_id, old_disposition, order_id: order?.order_id })
    }
    const body = { old_gateway_id: box.gateway_id, new_gateway_id: target, old_disposition, ...(order ? { order_id: order.order_id } : {}) }
    const result = await run(key => explained(devicesApi.replaceBox(client, org, body, key).then(value => ({ ...value, old_disposition }))).catch(async (reason: unknown) => {
      // 别人已经开始换了：接着那一张做
      const found = reasonOf(reason) === 'REPLACEMENT_OPEN' ? (await devicesApi.box(client, org, box.gateway_id)).box.replacement_id : null
      if (!found) throw reason
      return devicesApi.replacement(client, org, found)
    }))
    if (result) onStarted(result)
  }
  return <DialogForm title="换一台新盒子" description={[box.name, unit?.name ?? station.name].join('，')} submitLabel={target === BRAND_NEW ? '下一步' : '换上'} danger={scrapOld && target !== BRAND_NEW} disabled={!target} busy={busy} uncertain={uncertain} error={error} onSubmit={() => { void submit() }} onClose={onClose}>
    {!board.data ? <Reading {...board} /> : <>
      <div className="devices-options" role="radiogroup" aria-label="换成哪台">
        {spare.map(row => <Option key={row.gateway_id} name="replace-box" value={row.gateway_id} title={row.name} note={row.serial_no} side={<Pill>{row.state_label}</Pill>} checked={target === row.gateway_id} onSelect={setChosen} />)}
        <Option name="replace-box" value={BRAND_NEW} title="接一台全新的" note="用 USB 接到这台电脑" checked={target === BRAND_NEW} onSelect={setChosen} />
      </div>
      <p>探头和设置照搬到新盒子。{target && target !== BRAND_NEW && '拿来顶替的盒子原来有探头的，会先取下，不能撤销。'}</p>
      <p>{scrapOld ? <strong>{OLD_BOX.SCRAPPED}</strong> : OLD_BOX.DETACHED}</p>
    </>}
  </DialogForm>
}

function Progress({ client, org, detail, value, touched, onChange, onClose, onDone }: BoxDialogProps & { value: Replacement; touched: boolean; onChange: (value: Replacement) => void }) {
  const { run, busy, uncertain, error } = useCommand<Replacement>(undefined, undefined, TRY_AGAIN)
  const { replacement_id, state, steps, blocked, old_disposition } = value, done = state === 'DONE', pending = Boolean(value.pending_reason)
  // 名字只读一次：换完后新盒子会改用旧盒子的名字
  const target = useLoaded(async () => (await devicesApi.board(client, org)).items.find(row => isBox(row) && row.gateway_id === value.new_gateway_id)?.name, [client, org, value.new_gateway_id])
  const title = '换一台新盒子', message = '换好了，探头和设置已搬到新盒子' + (pending ? '，盒子上线后会收到新设置' : '')
  const keep = (next: Replacement) => onChange({ ...next, old_disposition: next.old_disposition ?? old_disposition })
  const act = async (send: typeof devicesApi.continueReplacement) => {
    const next = await run(key => explained(send(client, org, replacement_id, key)), async () => {
      keep(await devicesApi.replacement(client, org, replacement_id))
      return undefined
    })
    if (next?.state === 'CANCELLED') onDone('已取消，没有换', { pending: false })
    else if (next) keep(next)
  }
  const close = () => done ? onDone(message, { pending }) : state === 'CANCELLED' ? onDone('已取消，没有换', { pending: false }) : touched ? onDone('还没换完，可以接着做', { pending: true }) : onClose()
  // 探头一开始搬就不能取消，由后端把关；这里先不给按钮
  const cancellable = state === 'OPEN' && !steps.some(step => step.done && ['MOVE_PROBES', 'SAVE_NEW'].includes(step.code))
  return <DialogForm title={title} description={detail.box.name} closeLabel="关闭" submitLabel={done ? '看新盒子' : state === 'OPEN' ? '接着做' : undefined} busy={busy} uncertain={uncertain} error={error}
    actions={cancellable && !busy && !uncertain && <Button variant="text" onClick={() => { void act(devicesApi.cancelReplacement) }}>不换了</Button>}
    onSubmit={() => { if (done) { onDone(message, { pending }); openDevice(value.new_gateway_id) } else void act(devicesApi.continueReplacement) }} onClose={close}>
    {state === 'OPEN' && (target.data || old_disposition) && <p>{target.data && `换成 ${target.data}。`}{old_disposition && OLD_BOX[old_disposition]}</p>}
    <ol className="device-dialog-steps" aria-label="换盒进度">{steps.map(step => <li key={step.code} data-done={step.done}><span>{step.label}</span><Pill tone={step.done ? 'ok' : 'neutral'}>{step.done ? '做完了' : '还没做'}</Pill></li>)}</ol>
    {state === 'CANCELLED' && <p>已取消，没有换。</p>}
    {blocked && !done && <p role="note">{blocked.text}</p>}
  </DialogForm>
}
