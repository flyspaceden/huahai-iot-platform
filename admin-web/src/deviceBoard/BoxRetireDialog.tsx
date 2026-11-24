// 盒子拆回 / 报废：盒子连同上面的探头一起离开所在塘，之前的数据和报表都保留。
// 拆回以后还能“装到塘”；报废同时停用盒子（不能再上报），这里不能恢复。权限与换塘相同，不需要第二人审批。
import { useState, type FormEvent } from 'react'
import type { FarmClient } from '../api/farm'
import { Button, Checkbox, Dialog, TextField, Textarea } from '../design'
import { plainError } from '../pondBoard/api'
import { nowInputValue, toInstant } from '../pondBoard/time'
import { deviceApi, deviceName, transferErrors, type Device, type Disposition } from './api'

const codeOf = (reason: unknown) => (reason && typeof reason === 'object' && 'reasonCode' in reason ? String((reason as { reasonCode: unknown }).reasonCode) : '')

export default function BoxRetireDialog({ client, org, device, disposition, items, onClose, onDone }: {
  client: FarmClient; org: string
  /** 要拆回 / 报废的盒子 */
  device: Device
  disposition: Disposition
  /** 设备中心当前清单：数这个盒子上的探头 */
  items: Device[]
  onClose: () => void
  onDone: (message: string) => void
}) {
  const scrap = disposition === 'SCRAPPED'
  const verb = scrap ? '报废' : '拆回'
  const name = deviceName(device)
  const pond = device.unit_name ? `「${device.unit_name}」` : '所在塘'
  const probes = items.filter(d => d.kind === 'SENSOR' && d.installed && d.gateway_id === device.gateway_id).length
  const leaving = probes ? `这个盒子和它上面的 ${probes} 只探头` : '这个盒子'
  const [when, setWhen] = useState(nowInputValue)
  const [reason, setReason] = useState('')
  const [confirmed, setConfirmed] = useState(false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const formId = 'box-retire-form'

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (busy) return
    if (!reason.trim()) { setError(`请写一句为什么${verb}，例如“${scrap ? '盒子烧坏，已换新盒子' : '送修'}”`); return }
    let occurredAt: string
    try { occurredAt = toInstant(when) } catch { setError('请填写正确的时间'); return }
    if (Date.parse(occurredAt) > Date.now() + 60_000) { setError('时间不能晚于现在'); return }
    if (scrap && !confirmed) { setError('请先勾选“我确认这个盒子不再使用”'); return }
    setBusy(true); setError('')
    try {
      const result = await deviceApi.retire(client, org, device.gateway_id, disposition, { occurred_at: occurredAt, reason: reason.trim(), expected: device.expected })
      const alerts = result.closed_alerts ? `，${result.closed_alerts} 条离线预警已关闭` : ''
      onDone(scrap ? `已报废：${name}${alerts}。` : `已拆回：${name}${alerts}。以后可以用“装到塘”重新安装。`)
    } catch (reason) {
      setError(transferErrors[codeOf(reason)] ?? plainError(reason, `${verb}没有成功，请稍后重试。`))
      setBusy(false)
    }
  }

  return (
    <Dialog open onClose={onClose} title={`${verb} · ${name}`} role={scrap ? 'alertdialog' : 'dialog'} closeOnScrim={false} closeDisabled={busy}
      footer={<>
        <Button onClick={onClose} disabled={busy}>取消</Button>
        <Button variant={scrap ? 'danger' : 'primary'} type="submit" form={formId} loading={busy}>{busy ? '保存中…' : `确认${verb}`}</Button>
      </>}>
      <form id={formId} className="device-move" onSubmit={e => void submit(e)} noValidate>
        <p className="board-muted">
          {device.installed
            ? `${verb}后，${leaving}会${scrap ? '永久' : ''}离开${pond}，工作台和预警不再显示它们；之前的数据和报表都保留。`
            : `这个盒子已经拆回，不在任何塘里。`}
          {scrap ? '盒子会被停用，不能再上报数据。' : '以后可以用“装到塘”重新安装。'}
        </p>
        {scrap && <p className="device-retire__warn">报废后不能在这里恢复。如需复用探头，请在别的盒子上用“加探头”重新添加。</p>}
        {scrap && device.open_orders > 0 && <p className="device-move__pending">{`这个盒子还有 ${device.open_orders} 张未完成的维修单，报废不会自动关闭它们，请在“维修单”里处理。`}</p>}
        <TextField label={`${verb}的时间`} type="datetime-local" value={when} onChange={e => setWhen(e.target.value)} />
        <Textarea label={`为什么${verb}`} value={reason} maxLength={2000} onChange={e => setReason(e.target.value)}
          placeholder={scrap ? '例如：盒子烧坏，已换新盒子' : '例如：送修，先换上备用盒子'} />
        {scrap && <Checkbox label="我确认这个盒子不再使用" checked={confirmed} onChange={e => setConfirmed(e.target.checked)} />}
        {error && <p className="board-error" role="alert">{error}</p>}
      </form>
    </Dialog>
  )
}
