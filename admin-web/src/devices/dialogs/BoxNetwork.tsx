// 联网方式：远程改，或盒子接在这台电脑上用 USB 改。密码只在输入框的状态里：远程的加密后才提交，USB 的只经串口。
import { useEffect, useId, useRef, useState } from 'react'
import { linkName, networkProblem, NetworkRejected, otherLink, passwordLost, REFILL, RENAMED, savedSsid, usesLink, type BoxNetwork, type Link, type NetworkForm } from '../../boxNetwork'
import { wifiName } from '../../boxWifi'
import { isSameBox, OTHER_BOX, recognize } from '../../deviceBoard/BoxWifiDialog'
import { Button, Checkbox, FormRow, Segmented, TextField } from '../../design'
import { GatewaySerial } from '../../gatewaySerial'
import { sealPassword } from '../../networkSeal'
import { noPortChosen, SerialPortHint, SerialPortTroubleshoot } from '../../SerialPortHelp'
import { uiError } from '../../uiError'
import { reasonOf, useCommand } from '../../useCommand'
import { devicesApi, type NetworkBody } from '../devices.api'
import type { BoxDialogProps } from './dialogProps'
import { DialogForm } from './shared'
import '../../deviceBoard/wifi-fields.css'

const USB_ONLY = '现在不能远程改 WiFi 密码，请用 USB 改'
/** 这两种是明确没存上；后一种回 503，不改状态码会被当成“不确定存上没有”而锁住表单。 */
const refused = <T,>(request: Promise<T>, refill: string): Promise<T> => request.catch((error: unknown) => {
  const reasonCode = reasonOf(error), text = reasonCode === 'WIFI_PASSWORD_REQUIRED' ? refill : reasonCode === 'DEPENDENCY_NOT_READY' ? USB_ONLY : ''
  throw text ? Object.assign(new Error(text), { reasonCode, status: 409 }) : error
})

function initial({ desired, reported }: BoxNetwork): NetworkForm {
  // 现场改过，或盒子里的设置丢了：先填盒子现在存着的，免得一保存又换回旧的
  const hex = desired?.status === 'OVERRIDDEN' ? reported?.wifi_ssid_hex ?? desired.wifi_ssid_hex : desired?.wifi_ssid_hex ?? reported?.wifi_ssid_hex
  return { primary: desired?.primary ?? reported?.link ?? 'WIFI', backup: desired?.backup ?? false, lteApn: desired?.lte_apn ?? '', wifiSsid: wifiName(hex ?? null), wifiPassword: '' }
}

export function BoxNetworkDialog({ client, org, detail, onClose, onDone }: BoxDialogProps) {
  const network = detail.settings.network!, savedHex = network.reported?.wifi_ssid_hex ?? null
  const [form, setForm] = useState(() => initial(network)), [invalid, setInvalid] = useState(''), [shown, setShown] = useState(false)
  const { run, busy, uncertain, error } = useCommand<BoxNetwork>()
  // USB 的登记单独一份：结果不明时，“保存”不能把它当成远程的重发
  const usb = useCommand<BoxNetwork>()
  const [step, setStep] = useState(''), [usbError, setUsbError] = useState(''), [portMissing, setPortMissing] = useState(false), [leaving, setLeaving] = useState(false)
  const serial = useRef<GatewaySerial | null>(null), alive = useRef(true)
  useEffect(() => { alive.current = true; return () => { alive.current = false; void serial.current?.close() } }, [])
  const secretId = useId(), hintId = useId()
  const change = (patch: Partial<NetworkForm>) => { setForm(old => ({ ...old, ...patch })); setInvalid(''); setUsbError('') }
  // 密码框不用 type="password"：浏览器会把保存的后台登录密码填进来，只用样式遮住
  const plain = { autoComplete: 'off', autoCapitalize: 'off', autoCorrect: 'off', spellCheck: false } as const
  const lte = usesLink(form, 'LTE'), wifi = usesLink(form, 'WIFI'), lost = passwordLost(network, form.wifiSsid), kept = !lost && savedSsid(form.wifiSsid, savedHex)

  const renew = wifi && !(kept && !form.wifiPassword), refill = lost ?? (savedSsid(form.wifiSsid, network.desired?.wifi_ssid_hex ?? savedHex) ? REFILL : RENAMED)
  const bodyOf = (via: NetworkBody['via'], sealed: string | null): NetworkBody => ({ primary: form.primary, backup: form.backup, lte_apn: lte ? form.lteApn : '', wifi_ssid: wifi ? form.wifiSsid : null, wifi_password_sealed: sealed, keep_wifi_password: wifi && !renew, via })
  const save = (body: NetworkBody) => (key: string) => refused(devicesApi.saveNetwork(client, org, detail.box.gateway_id, body, key), refill)

  const submit = async () => {
    setUsbError(''); setPortMissing(false)
    const problem = networkProblem(form, savedHex, lost)
    if (renew && !network.seal_key && form.wifiSsid) return setInvalid(USB_ONLY)
    if (problem) return setInvalid(problem)
    let sealed: string | null = null
    try { if (renew) sealed = await sealPassword(network.seal_key!, detail.box.gateway_id, form.wifiPassword) } catch (reason) { return setInvalid((reason as Error).message) }
    // 每次加密结果不同：结果不明再点时，useCommand 发的还是上次这份
    if (await run(save(bodyOf('REMOTE', sealed)))) onDone('联网方式已保存')
  }

  // 离线的盒子取不到、没有加密钥匙时改不了密码，都要到现场插 USB；登记了还没写进去的，盒子又上线了也要能接着写
  const offline = detail.box.state === 'OFFLINE', offerUsb = offline || !network.seal_key || network.desired?.via === 'USB' && network.desired.status === 'PENDING'
  const usbBlocked = !GatewaySerial.supported() ? '用 USB 改，要在电脑上用 Chrome 或 Edge 打开后台。' : !detail.unit ? '这台盒子没装，先装好再用 USB 改。' : ''
  const byUsb = async () => {
    if (step || usbBlocked) return
    const problem = networkProblem(form, savedHex, lost)
    if (problem) return setInvalid(problem)
    setInvalid(''); setUsbError(''); setPortMissing(false); setStep('正在连接盒子…')
    const device = { ...detail.box, unit_id: detail.unit!.unit_id }
    const settings = { primary: form.primary, backup: form.backup, lteApn: lte ? form.lteApn : '', wifi: wifi ? { ssid: form.wifiSsid, password: form.wifiPassword } : null }
    try {
      // 选串口必须紧跟点击；窗口已关掉就不再打开串口
      const box = serial.current = await GatewaySerial.choosePort()
      await box.activate(() => { if (!alive.current) throw new Error('已取消。') })
      const same = await isSameBox(await box.installedSession(), device)
      if (same === false) throw new Error(OTHER_BOX)
      if (same === null) await recognize(box, device, '联网方式没有改')
      setStep(form.primary === 'LTE' ? '正在试连 4G，可能要几分钟…' : '正在试连 WiFi…')
      // 试通了才登记：没试通的不顶掉后台上一版，也不留一条“等现场用 USB 写入”
      await box.tryNetwork(settings)
      setStep('正在写进盒子…')
      const wanted = (await usb.run(save(bodyOf('USB', null))))?.desired
      if (!wanted) return
      // 重发时回的是现在的状态：中间别人又存过，就不能拿他的版本号写这份内容
      if (wanted.via !== 'USB' || wanted.primary !== form.primary || wanted.backup !== form.backup || wifi && !savedSsid(form.wifiSsid, wanted.wifi_ssid_hex)) throw new Error('别人刚改过联网方式，请关掉这个窗口重新打开。')
      await box.writeNetworkSettings({ ...settings, version: wanted.version })
      await box.restart()
      if (alive.current) onDone('已写进盒子，盒子正在重启', { pending: false, usb: true })
    } catch (reason) {
      if (!alive.current) return
      if (reason instanceof NetworkRejected) setInvalid(reason.message)
      else if (noPortChosen(reason) && !serial.current) setPortMissing(true)
      else setUsbError(uiError(reason, '盒子连接已中断，请检查 USB 线后重试。'))
    } finally {
      await serial.current?.close(); serial.current = null
      if (alive.current) setStep('')
    }
  }

  // 登记结果不明又接不上盒子时要能走开：后台多一条没写进去的设置，再写一次就对上了
  const leave = () => { if (usb.uncertain && !leaving) setLeaving(true); else onClose() }
  return <DialogForm title="联网方式" submitLabel="保存" busy={busy} uncertain={uncertain || usb.uncertain || !!step} closable={!uncertain && !step} disabled={usb.uncertain || !!step} error={invalid || usbError || usb.error || error}
    actions={offerUsb && <Button loading={!!step} disabled={busy || uncertain || !!usbBlocked} onClick={() => { void byUsb() }}>用 USB 改</Button>} onSubmit={() => { void submit() }} onClose={leave}>
    {offline && <p className="devices-muted">盒子离线，上线后才会取。急用请到现场用 USB 改。</p>}
    {offerUsb && usbBlocked && <p className="devices-muted">{usbBlocked}</p>}
    <FormRow label="主用"><Segmented label="主用" value={form.primary} options={(['LTE', 'WIFI'] as const).map(value => ({ value, label: linkName[value] }))} onChange={value => change({ primary: value as Link })} /></FormRow>
    <Checkbox label={`断了自动换到 ${linkName[otherLink(form.primary)]}`} checked={form.backup} onChange={event => change({ backup: event.target.checked })} />
    {lte && <TextField {...plain} label="4G 接入点" placeholder="一般不用填" value={form.lteApn} onChange={event => change({ lteApn: event.target.value.trim() })} />}
    {wifi && <>
      <TextField {...plain} label="WiFi 名称（2.4G）" required value={form.wifiSsid} onChange={event => change({ wifiSsid: event.target.value })} />
      <FormRow label="WiFi 密码" htmlFor={secretId} hintId={hintId} hint={!network.seal_key && USB_ONLY}>
        <div className="wifi-fields__secret">
          <input {...plain} id={secretId} type="text" value={form.wifiPassword} placeholder={kept ? '已保存，不改就留空' : undefined} aria-describedby={network.seal_key ? undefined : hintId}
            className={shown || !form.wifiPassword ? 'ds-control ds-input' : 'ds-control ds-input wifi-fields__masked'} onChange={event => change({ wifiPassword: event.target.value })} />
          <Button aria-label={shown ? '隐藏密码' : '显示密码'} onClick={() => setShown(old => !old)}>{shown ? '隐藏' : '显示'}</Button>
        </div>
      </FormRow>
    </>}
    {offerUsb && !usbBlocked && (portMissing ? <SerialPortTroubleshoot onRetry={() => { void byUsb() }} /> : <SerialPortHint />)}
    {step && <p role="status">{step}</p>}
    {leaving && !step && <p role="status">后台可能已经记下这次修改，盒子里还没写。确定要关就再点一次，以后打开这里再用 USB 改一次。</p>}
  </DialogForm>
}
