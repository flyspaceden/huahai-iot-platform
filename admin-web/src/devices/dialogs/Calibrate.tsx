import { useContext, useState } from 'react'
import { useAdminPond } from '../../AdminPondContext'
import { ChannelCalibrationDialog } from '../../ChannelCalibrationDialog'
import { PermissionContext } from '../../PermissionContext'
import { canDo } from '../devices.api'
import type { BoxDialogProps } from './dialogProps'
import { DialogForm, InBoxPond, Option } from './shared'

export const CalibrateDialog = (props: BoxDialogProps) => <InBoxPond detail={props.detail}><Calibrate {...props} /></InBoxPond>

function Calibrate({ org, detail, probe, onClose, onDone }: BoxDialogProps) {
  const pond = useAdminPond(), functions = useContext(PermissionContext)
  const channels = probe?.channels.filter(channel => channel.enabled) ?? []
  const [chosen, setChosen] = useState(''), [channelId, setChannelId] = useState(channels.length === 1 ? channels[0].channel_id : ''), [saved, setSaved] = useState(false)
  if (!probe) return null
  if (probe.state === 'DISABLED') return <DialogForm title="校准" description={probe.name} onClose={onClose}><p>这只探头已停用，先恢复再校准。</p></DialogForm>
  const channel = channels.find(item => item.channel_id === channelId)
  if (channel) return <ChannelCalibrationDialog target={{ gatewayId: detail.box.gateway_id, channelId, title: `${probe.name} ${channel.label}` }} onSaved={() => setSaved(true)} onClose={() => saved ? onDone('校准已存下') : onClose()}
    canWrite={pond?.canWrite === true && canDo({ functions, farm: new Set() }, org, 'CALIBRATE')} />
  return <DialogForm title="校准" description={probe.name} submitLabel="下一步" disabled={!chosen} onSubmit={() => setChannelId(chosen)} onClose={onClose}>
    <div className="devices-options" role="radiogroup" aria-label="校准什么">{channels.map(item => <Option key={item.channel_id} name="calibrate" value={item.channel_id} title={item.label} checked={chosen === item.channel_id} onSelect={setChosen} />)}</div>
  </DialogForm>
}
