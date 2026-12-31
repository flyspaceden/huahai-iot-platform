// 联网方式：远程改，或盒子接在这台电脑上用 USB 改。密码只在输入框的状态里：远程的加密后才提交，USB 的只经串口。
import { useId, useState } from 'react'
import { linkName, networkProblem, otherLink, passwordLost, REFILL, RENAMED, savedSsid, usesLink, type BoxNetwork, type Link, type NetworkForm } from '../../boxNetwork'
import { wifiName } from '../../boxWifi'
import { BAD_RELEASE, canSwitchNetwork, GOING_BACK } from '../../boxProgram'
import { newer } from '../../versions'
import { Button, Checkbox, FormRow, Segmented, TextField } from '../../design'
import { sealPassword } from '../../networkSeal'
import { SerialPortHint, SerialPortTroubleshoot } from '../../SerialPortHelp'
import { reasonOf, useCommand } from '../../useCommand'
import { devicesApi, type NetworkBody } from '../devices.api'
import type { BoxDialogProps } from './dialogProps'
import { DialogForm, InBoxPond, Reading } from './shared'
import { useBoxUsb } from './useBoxUsb'
import { NO_PROGRAM, programDone, useProgram } from './useProgram'
import '../../deviceBoard/wifi-fields.css'

const USB_ONLY = '现在不能远程改 WiFi 密码，请用 USB 改'
/** 这两种是明确没存上；后一种回 503，不改状态码会被当成“不确定存上没有”而锁住表单。 */
const refused = <T,>(request: Promise<T>, refill: string): Promise<T> => request.catch((error: unknown) => {
  const reasonCode = reasonOf(error), text = reasonCode === 'WIFI_PASSWORD_REQUIRED' ? refill : reasonCode === 'DEPENDENCY_NOT_READY' ? USB_ONLY : ''
  throw text ? Object.assign(new Error(text), { reasonCode, status: 409 }) : error
})

function initial({ desired, reported }: BoxNetwork, savedHex: string | null): NetworkForm {
  // 现场改过，或盒子里的设置丢了：先填盒子现在存着的，免得一保存又换回旧的
  const hex = desired?.status === 'OVERRIDDEN' ? reported?.wifi_ssid_hex ?? desired.wifi_ssid_hex : desired?.wifi_ssid_hex ?? savedHex
  return { primary: desired?.primary ?? reported?.link ?? 'WIFI', backup: desired?.backup ?? false, lteApn: desired?.lte_apn ?? '', wifiSsid: wifiName(hex ?? null), wifiPassword: '' }
}

export const BoxNetworkDialog = (props: BoxDialogProps) => <InBoxPond detail={props.detail}><Network {...props} /></InBoxPond>

function Network({ client, org, detail, onClose, onDone }: BoxDialogProps) {
  const network = detail.settings.network!
  // 程序太旧的盒子只能用 USB 改；它不报联网情况，WiFi 名称看上线时报的那个
  const old = network.support === 'UNSUPPORTED', savedHex = (old ? detail.settings.wifi_ssid_hex : network.reported?.wifi_ssid_hex) ?? null
  const [form, setForm] = useState(() => initial(network, savedHex)), [invalid, setInvalid] = useState(''), [shown, setShown] = useState(false)
  const { run, busy, uncertain, error } = useCommand<BoxNetwork>()
  // USB 的登记单独一份：结果不明时，“保存”不能把它当成远程的重发
  const usb = useCommand<BoxNetwork>()
  const port = useBoxUsb(detail, '联网方式没有改', '改'), { step } = port, [leaving, setLeaving] = useState(false)
  const program = useProgram(org, detail, old)
  const secretId = useId(), hintId = useId()
  const change = (patch: Partial<NetworkForm>) => { setForm(old => ({ ...old, ...patch })); setInvalid(''); port.clear() }
  // 密码框不用 type="password"：浏览器会把保存的后台登录密码填进来，只用样式遮住
  const plain = { autoComplete: 'off', autoCapitalize: 'off', autoCorrect: 'off', spellCheck: false } as const
  const lte = usesLink(form, 'LTE'), wifi = usesLink(form, 'WIFI'), lost = passwordLost(network, form.wifiSsid)
  // 旧程序只会用装机时的 WiFi：只改 WiFi 照原来的写法，用到 4G 要先换程序
  const replacing = old && lte, onlyWifi = old && !lte, target = canSwitchNetwork(program.target) ? program.target : undefined
  // 盒子报过的版本已经会用 4G：平台上有没有更新的都不用换
  const capable = canSwitchNetwork(detail.settings.app?.active_version)
  const kept = !lost && !onlyWifi && savedSsid(form.wifiSsid, savedHex)

  const renew = wifi && !(kept && !form.wifiPassword), refill = lost ?? (savedSsid(form.wifiSsid, network.desired?.wifi_ssid_hex ?? savedHex) ? REFILL : RENAMED)
  const bodyOf = (via: NetworkBody['via'], sealed: string | null): NetworkBody => ({ primary: form.primary, backup: form.backup, lte_apn: lte ? form.lteApn : '', wifi_ssid: wifi ? form.wifiSsid : null, wifi_password_sealed: sealed, keep_wifi_password: wifi && !renew, via })
  const save = (body: NetworkBody) => (key: string) => refused(devicesApi.saveNetwork(client, org, detail.box.gateway_id, body, key), refill)

  const submit = async () => {
    port.clear()
    const problem = networkProblem(form, savedHex, lost)
    if (renew && !network.seal_key && form.wifiSsid) return setInvalid(USB_ONLY)
    if (problem) return setInvalid(problem)
    let sealed: string | null = null
    try { if (renew) sealed = await sealPassword(network.seal_key!, detail.box.gateway_id, form.wifiPassword) } catch (reason) { return setInvalid((reason as Error).message) }
    // 每次加密结果不同：结果不明再点时，useCommand 发的还是上次这份
    if (await run(save(bodyOf('REMOTE', sealed)))) onDone('联网方式已保存')
  }

  // 离线的盒子取不到、没有加密钥匙时改不了密码，都要到现场插 USB；登记了还没写进去的，盒子又上线了也要能接着写
  const offline = detail.box.state === 'OFFLINE', offerUsb = old || offline || !network.seal_key || network.desired?.via === 'USB' && network.desired.status === 'PENDING'
  const noProgram = !replacing || capable || target || program.loading ? '' : !program.allowed ? '要先换程序才能用 4G，你的账号不能给盒子换程序，请找公司负责人。' : program.failed ? '' : NO_PROGRAM
  const usbBlocked = port.blocked || noProgram
  const byUsb = () => {
    if (usbBlocked || replacing && !target && !capable) return
    const problem = networkProblem(form, onlyWifi ? null : savedHex, lost)
    if (problem) return setInvalid(problem)
    setInvalid('')
    const secret = { ssid: form.wifiSsid, password: form.wifiPassword }
    const settings = { primary: form.primary, backup: form.backup, lteApn: lte ? form.lteApn : '', wifi: wifi ? secret : null }
    void port.start(async (box, report) => {
      const trying = form.primary === 'LTE' ? '正在试连 4G，可能要几分钟…' : '正在试连 WiFi…'
      // 平台记的可能是旧的：以盒子里实际的程序为准
      const now = await box.programNow()
      // 等着试的比在用的还旧，就是在退回；这时写了，旧程序不看，新程序也不一定再跑
      if (now.pending && newer(now.active ?? '', now.pending)) {
        await box.clearHalfRecords()
        throw new Error(GOING_BACK)
      }
      const oldWifi = onlyWifi && !canSwitchNetwork(now.pending ?? now.active), swap = replacing && !canSwitchNetwork(now.active)
      // 以前写过或登记过联网设置（多半是 4G 写到一半）：要一起改掉，不然换了新程序会去用那份
      if (oldWifi && !now.network && network.desired?.status !== 'PENDING') {
        report(trying)
        await box.rewriteWifi(secret)
        return () => onDone('WiFi 已改好，盒子正在重启')
      }
      if (swap && !target) throw new Error(NO_PROGRAM)
      const found = swap ? await program.look(box, target!) : null
      if (found && !found.release.files.some(file => file.path === 'net_switch.py')) throw new Error(BAD_RELEASE)
      report(trying)
      // 试通了才登记：没试通的不顶掉后台上一版，也不留一条“等现场用 USB 写入”
      await box.tryNetwork(settings)
      let backupOk = true
      if (form.primary === 'LTE' && wifi && form.wifiPassword) {
        report('正在试连备用 WiFi…')
        backupOk = await box.tryBackupWifi(secret)
      }
      const tail = backupOk ? '' : '。备用 WiFi 没连上，请核对名称和密码。盒子重启后会自己再试'
      const release = found?.release
      if (release) {
        if (found!.state === 'NEED') await box.copyProgram(release, report)
        if (!await program.register(release.version)) return undefined
      }
      report('正在写进盒子，别拔线…')
      const wanted = (await usb.run(save(bodyOf('USB', null))))?.desired
      if (!wanted) return undefined
      // 重发时回的是现在的状态：中间别人又存过，就不能拿他的版本号写这份内容
      if (wanted.via !== 'USB' || wanted.primary !== form.primary || wanted.backup !== form.backup || wifi && !savedSsid(form.wifiSsid, wanted.wifi_ssid_hex)) throw new Error('别人刚改过联网方式，请关掉这个窗口重新打开。')
      // 先写设置再装程序：旧程序不看这个文件，断在中间照旧启动；反过来，新程序会先用装机的 WiFi 去连，只有 4G 的地方连不上
      // 填了 WiFi 密码、也试通了，就连装机 WiFi 一起改：旧程序只认它，新程序退回旧程序后也连得上
      await box.writeNetworkSettings({ ...settings, version: wanted.version }, wifi && form.wifiPassword && backupOk ? secret : undefined)
      if (release) await box.installProgram(release)
      await box.restart()
      return () => release ? onDone(programDone(release.version) + tail, { pending: false, written: wanted.version, upgrade: true }) : onDone('已写进盒子，盒子正在重启' + tail, { pending: false, written: wanted.version })
    })
  }

  // 登记结果不明又接不上盒子时要能走开：后台多一条没写进去的设置，再写一次就对上了
  const leave = () => { if ((usb.uncertain || program.uncertain) && !leaving) setLeaving(true); else onClose() }
  const held = usb.uncertain || program.uncertain
  return <DialogForm title="联网方式" submitLabel={old ? '用 USB 改' : '保存'} busy={busy || old && !!step} uncertain={uncertain || held || !!step} closable={!uncertain && !step} disabled={old ? !!usbBlocked || replacing && !target && !capable : held || !!step}
    error={invalid || port.error || usb.error || program.error || error}
    actions={offerUsb && !old && <Button loading={!!step} disabled={busy || uncertain || !!usbBlocked} onClick={byUsb}>用 USB 改</Button>} onSubmit={() => { if (old) byUsb(); else void submit() }} onClose={leave}>
    {offline && !old && <p className="devices-muted">盒子离线，上线后才会取。急用请到现场用 USB 改。</p>}
    {offerUsb && usbBlocked && <p className="devices-muted">{usbBlocked}</p>}
    <FormRow label="主用"><Segmented label="主用" value={form.primary} options={(['LTE', 'WIFI'] as const).map(value => ({ value, label: linkName[value] }))} onChange={value => change({ primary: value as Link })} /></FormRow>
    <Checkbox label={`断了自动换到 ${linkName[otherLink(form.primary)]}`} checked={form.backup} onChange={event => change({ backup: event.target.checked })} />
    {lte && <TextField {...plain} label="4G 接入点" placeholder="一般不用填" value={form.lteApn} onChange={event => change({ lteApn: event.target.value.trim() })} />}
    {wifi && <>
      <TextField {...plain} label="WiFi 名称（2.4G）" required value={form.wifiSsid} onChange={event => change({ wifiSsid: event.target.value })} />
      <FormRow label="WiFi 密码" htmlFor={secretId} hintId={hintId} hint={!old && !network.seal_key && USB_ONLY}>
        <div className="wifi-fields__secret">
          <input {...plain} id={secretId} type="text" value={form.wifiPassword} placeholder={kept ? '已保存，不改就留空' : undefined} aria-describedby={old || network.seal_key ? undefined : hintId}
            className={shown || !form.wifiPassword ? 'ds-control ds-input' : 'ds-control ds-input wifi-fields__masked'} onChange={event => change({ wifiPassword: event.target.value })} />
          <Button aria-label={shown ? '隐藏密码' : '显示密码'} onClick={() => setShown(old => !old)}>{shown ? '隐藏' : '显示'}</Button>
        </div>
      </FormRow>
    </>}
    {replacing && target && !capable && <p>盒子现在的程序{program.state?.active_version && ` ${program.state.active_version} `}用不了 4G。会先换成 {target}，再写联网方式，一共要几分钟。</p>}
    {replacing && !capable && program.loading && <p role="status" className="devices-muted">正在看有没有新程序…</p>}
    {replacing && !capable && program.failed && <Reading {...program} />}
    {offerUsb && !usbBlocked && (port.portMissing ? <SerialPortTroubleshoot onRetry={byUsb} /> : <SerialPortHint />)}
    {port.stalled && <p>{port.stalled}</p>}
    {step && <p role="status">{step}</p>}
    {leaving && !step && <p role="status">后台可能已经记下这次修改，盒子里还没写。确定要关就再点一次，以后打开这里再用 USB 改一次。</p>}
  </DialogForm>
}
