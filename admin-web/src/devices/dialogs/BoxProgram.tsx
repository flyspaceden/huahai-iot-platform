// 插 USB 给装过的 ED2 盒子换程序：不用等盒子联网，也不动它的身份、探头和相机设置。
import { newer } from '../../versions'
import { SerialPortHint, SerialPortTroubleshoot } from '../../SerialPortHelp'
import type { BoxDialogProps } from './dialogProps'
import { DialogForm, InBoxPond, Reading } from './shared'
import { useBoxUsb } from './useBoxUsb'
import { programDone, useProgram } from './useProgram'

export const BoxProgramDialog = (props: BoxDialogProps) => <InBoxPond detail={props.detail}><Program {...props} /></InBoxPond>

function Program({ org, detail, onClose, onDone }: BoxDialogProps) {
  const program = useProgram(org, detail, true), usb = useBoxUsb(detail, '程序没有换', '装')
  const { state, target } = program, title = '用 USB 换程序'
  const replace = () => usb.start(async (box, report) => {
    const { release, state: found, active } = await program.look(box, target!)
    if (active && newer(active, release.version)) throw new Error(`盒子里已经是更新的 ${active}，不用换。`)
    if (found === 'NEED') await box.copyProgram(release, report)
    report('正在装新程序，别拔线…')
    if (!await program.register(release.version)) return undefined
    await box.installProgram(release)
    await box.restart()
    return () => onDone(programDone(release.version), { pending: false, upgrade: true })
  })
  if (!program.allowed) return <DialogForm title={title} onClose={onClose}><p>你的账号不能给盒子换程序，请找公司负责人。</p></DialogForm>
  if (!state) return <DialogForm title={title} onClose={onClose}><Reading {...program} /></DialogForm>
  return <DialogForm title={title} submitLabel={target ? '连接盒子并换程序' : undefined} busy={!!usb.step} disabled={!!usb.blocked} uncertain={program.uncertain} closable error={usb.error || program.error}
    onSubmit={() => { void replace() }} onClose={onClose}>
    <p className="device-dialog-version">{state.active_version ?? '版本未知'}{target && ` → ${target}`}</p>
    {!target ? <p>没有可换的新程序。</p> : <>
      <p>要几分钟，期间停止读数。没换成会照用原来的程序。</p>
      {usb.blocked ? <p className="devices-muted">{usb.blocked}</p> : usb.portMissing ? <SerialPortTroubleshoot onRetry={() => { void replace() }} /> : <SerialPortHint />}
      {usb.stalled && <p>{usb.stalled}</p>}
      {usb.step && <p role="status">{usb.step}</p>}
    </>}
  </DialogForm>
}
