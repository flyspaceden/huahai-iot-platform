// 相机设置：盒子用 USB 接在这台电脑上，只经串口写进盒子，不经过平台。相机密码只放在这个弹窗的状态里。
import { useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { cameraProblem, CameraRejected, DEFAULT_CAMERA, type CameraSettings } from '../../boxCamera'
import { isSameBox, OTHER_BOX, recognize } from '../../deviceBoard/BoxWifiDialog'
import { Button, Dialog, FormRow, NumberField, Segmented, TextField } from '../../design'
import { GatewaySerial, stalledText } from '../../gatewaySerial'
import { SerialPortHint, SerialPortTroubleshoot, noPortChosen } from '../../SerialPortHelp'
import { uiError } from '../../uiError'
import type { BoxDialogProps } from './dialogProps'
import '../../pondBoard/pondBoard.css'
import '../../deviceBoard/box-move.css'
import '../../deviceBoard/wifi-fields.css'

type Draft = Omit<CameraSettings, 'domeBootS' | 'presetWaitS'> & { domeBootS: string; presetWaitS: string }
const toDraft = (s: CameraSettings): Draft => ({ ...s, domeBootS: String(s.domeBootS), presetWaitS: String(s.presetWaitS) })
const seconds = (text: string) => text.trim() === '' ? Number.NaN : Number(text)
const toSettings = (d: Draft): CameraSettings => ({ ...d, domeBootS: seconds(d.domeBootS), presetWaitS: seconds(d.presetWaitS) })
const UNDONE = '相机设置没有写'

export function BoxCameraDialog({ detail, onClose, onDone }: BoxDialogProps) {
  const device = { ...detail.box, unit_id: detail.unit?.unit_id ?? null }
  const [draft, setDraft] = useState<Draft>(() => toDraft(DEFAULT_CAMERA))
  const [inputError, setInputError] = useState('')
  const [error, setError] = useState('')
  const [portMissing, setPortMissing] = useState(false), [stalled, setStalled] = useState(false)
  const [busy, setBusy] = useState(false)
  const [shown, setShown] = useState(false)
  const alive = useRef(true), serial = useRef<GatewaySerial | null>(null)
  useEffect(() => { alive.current = true; return () => { alive.current = false; void serial.current?.close() } }, [])
  const secretId = useId(), formId = 'box-camera-form'
  const blocked = !GatewaySerial.supported() ? '请在电脑上用 Chrome 或 Edge 打开后台，再连接盒子。' : !device.unit_id ? '这台盒子没装，先装好再写相机设置。' : ''
  const change = (patch: Partial<Draft>) => { setDraft(d => ({ ...d, ...patch })); setInputError('') }
  // 密码框不用 type="password"：浏览器会把保存的后台登录账号密码填进来，只用样式遮住（同 WiFi 密码框）
  const plain = { autoComplete: 'off', autoCapitalize: 'off', autoCorrect: 'off', spellCheck: false, disabled: busy } as const

  async function submit(event?: FormEvent) {
    event?.preventDefault()
    if (busy || blocked) return
    const settings = toSettings(draft), problem = cameraProblem(settings)
    if (problem) { setInputError(problem); return }
    setBusy(true); setError(''); setInputError(''); setPortMissing(false); setStalled(false)
    try {
      // 选串口必须紧跟点击；窗口已关掉就不再打开串口
      serial.current = await GatewaySerial.choosePort()
      await serial.current.activate(() => { if (!alive.current) throw new Error('已取消。') })
      const same = await isSameBox(await serial.current.installedSession(), device)
      if (same === false) throw new Error(OTHER_BOX)
      if (same === null) await recognize(serial.current, device, UNDONE)
      await serial.current.writeCameraSettings(settings)
      if (alive.current) onDone('已写进盒子，盒子正在重启')
    } catch (reason) {
      if (!alive.current) return
      if (reason instanceof CameraRejected) setInputError(reason.message)
      else if (noPortChosen(reason) && !serial.current) setPortMissing(true)
      else { setDraft(d => ({ ...d, password: '' })); setError(uiError(reason, '盒子连接已中断，请检查 USB 线后重试。')) }
    } finally {
      const running = await serial.current?.release() ?? true; serial.current = null
      if (alive.current) { setBusy(false); setStalled(!running) }
    }
  }

  return (
    <Dialog open onClose={onClose} title={`相机设置 · ${detail.box.name}`} closeOnScrim={false}
      footer={<>
        <Button onClick={onClose}>取消</Button>
        <Button variant="primary" type="submit" form={formId} loading={busy} disabled={!!blocked}>{busy ? '正在写…' : '写进盒子'}</Button>
      </>}>
      <form id={formId} className="device-move" onSubmit={e => void submit(e)} noValidate>
        {blocked ? <p className="board-error" role="alert">{blocked}</p> : <SerialPortHint />}
        <div className="wifi-fields">
          <TextField {...plain} label="相机用户名" required value={draft.user} onChange={e => change({ user: e.target.value })} />
          <FormRow label="相机密码" required htmlFor={secretId}>
            <div className="wifi-fields__secret">
              <input {...plain} id={secretId} type="text" required value={draft.password}
                className={shown ? 'ds-control ds-input' : 'ds-control ds-input wifi-fields__masked'} onChange={e => change({ password: e.target.value })} />
              <Button disabled={busy} aria-label={shown ? '隐藏密码' : '显示密码'} onClick={() => setShown(v => !v)}>{shown ? '隐藏' : '显示'}</Button>
            </div>
          </FormRow>
          <TextField {...plain} label="盒子网口地址" required value={draft.lanAddress} onChange={e => change({ lanAddress: e.target.value })} />
          <FormRow label="球机由继电器供电">
            <Segmented label="球机由继电器供电" value={draft.domeRelay ? 'yes' : 'no'} options={[{ value: 'yes', label: '是', disabled: busy }, { value: 'no', label: '否', disabled: busy }]}
              onChange={value => change({ domeRelay: value === 'yes' })} />
          </FormRow>
          {draft.domeRelay && <>
            <FormRow label="DO 通道">
              <Segmented label="DO 通道" value={String(draft.relayDo)} options={[{ value: '1', label: '1', disabled: busy }, { value: '2', label: '2', disabled: busy }]}
                onChange={value => change({ relayDo: value === '2' ? 2 : 1 })} />
            </FormRow>
            <NumberField {...plain} label="开机等待" unit="秒" inputMode="numeric" required value={draft.domeBootS} onChange={e => change({ domeBootS: e.target.value })} />
          </>}
          <NumberField {...plain} label="预置位等待" unit="秒" inputMode="numeric" required value={draft.presetWaitS} onChange={e => change({ presetWaitS: e.target.value })} />
          {inputError && <p className="wifi-fields__error" role="alert">{inputError}</p>}
        </div>
        {portMissing && <SerialPortTroubleshoot onRetry={() => void submit()} disabled={busy} />}
        {error && <p className="board-error" role="alert">{error}</p>}
        {stalled && <p>{stalledText('改')}</p>}
      </form>
    </Dialog>
  )
}
