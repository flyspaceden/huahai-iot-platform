// 联网方式：远程改。密码只在输入框的状态里，加密后才提交；明文不进请求、存储、日志和报错。
import { useId, useState } from 'react'
import { linkName, networkProblem, otherLink, passwordLost, REFILL, RENAMED, savedSsid, usesLink, type BoxNetwork, type Link, type NetworkForm } from '../../boxNetwork'
import { wifiName } from '../../boxWifi'
import { Button, Checkbox, FormRow, Segmented, TextField } from '../../design'
import { sealPassword } from '../../networkSeal'
import { reasonOf, useCommand } from '../../useCommand'
import { devicesApi } from '../devices.api'
import type { BoxDialogProps } from './dialogProps'
import { DialogForm } from './shared'
import '../../deviceBoard/wifi-fields.css'

const USB_ONLY = '现在不能远程改 WiFi 密码，请用 USB 改'
/** 这两种是明确没存上；后一种回 503，不改状态码会被当成“不确定存上没有”而锁住表单。 */
const refused = <T,>(request: Promise<T>, sameName: boolean): Promise<T> => request.catch((error: unknown) => {
  const reasonCode = reasonOf(error), text = reasonCode === 'WIFI_PASSWORD_REQUIRED' ? (sameName ? REFILL : RENAMED) : reasonCode === 'DEPENDENCY_NOT_READY' ? USB_ONLY : ''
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
  const secretId = useId(), hintId = useId()
  const change = (patch: Partial<NetworkForm>) => { setForm(old => ({ ...old, ...patch })); setInvalid('') }
  // 密码框不用 type="password"：浏览器会把保存的后台登录密码填进来，只用样式遮住
  const plain = { autoComplete: 'off', autoCapitalize: 'off', autoCorrect: 'off', spellCheck: false } as const
  const lte = usesLink(form, 'LTE'), wifi = usesLink(form, 'WIFI'), lost = passwordLost(network, form.wifiSsid), kept = !lost && savedSsid(form.wifiSsid, savedHex)

  const submit = async () => {
    const renew = wifi && !(kept && !form.wifiPassword)
    const problem = networkProblem(form, savedHex, lost)
    if (renew && !network.seal_key && form.wifiSsid) return setInvalid(USB_ONLY)
    if (problem) return setInvalid(problem)
    let sealed: string | null = null
    try { if (renew) sealed = await sealPassword(network.seal_key!, detail.box.gateway_id, form.wifiPassword) } catch (reason) { return setInvalid((reason as Error).message) }
    const body = { primary: form.primary, backup: form.backup, lte_apn: lte ? form.lteApn : '', wifi_ssid: wifi ? form.wifiSsid : null, wifi_password_sealed: sealed, keep_wifi_password: wifi && !renew, via: 'REMOTE' as const }
    // 每次加密结果不同：结果不明再点时，useCommand 发的还是上次这份
    if (await run(key => refused(devicesApi.saveNetwork(client, org, detail.box.gateway_id, body, key), savedSsid(form.wifiSsid, network.desired?.wifi_ssid_hex ?? savedHex)))) onDone('联网方式已保存')
  }

  return <DialogForm title="联网方式" submitLabel="保存" busy={busy} uncertain={uncertain} error={invalid || error} onSubmit={() => { void submit() }} onClose={onClose}>
    {/* 任务 15 的“用 USB 改”按钮放在这句旁边 */}
    {detail.box.state === 'OFFLINE' && <p className="devices-muted">盒子离线，上线后才会取。急用请到现场用 USB 改。</p>}
    <FormRow label="主用"><Segmented label="主用" value={form.primary} options={(['LTE', 'WIFI'] as const).map(value => ({ value, label: linkName[value] }))} onChange={value => change({ primary: value as Link })} /></FormRow>
    <Checkbox label={`断了自动换到 ${linkName[otherLink(form.primary)]}`} checked={form.backup} onChange={event => change({ backup: event.target.checked })} />
    {lte && <TextField {...plain} label="4G 接入点" placeholder="一般不用填" value={form.lteApn} onChange={event => change({ lteApn: event.target.value.trim() })} />}
    {wifi && <>
      <TextField {...plain} label="WiFi 名称（2.4G）" required value={form.wifiSsid} onChange={event => change({ wifiSsid: event.target.value })} />
      <FormRow label="WiFi 密码" htmlFor={secretId} hintId={hintId} hint={!network.seal_key && USB_ONLY}>
        <div className="wifi-fields__secret">
          <input {...plain} id={secretId} type="text" value={form.wifiPassword} disabled={!network.seal_key} placeholder={!kept ? undefined : network.seal_key ? '已保存，不改就留空' : '已保存'} aria-describedby={network.seal_key ? undefined : hintId}
            className={shown || !form.wifiPassword ? 'ds-control ds-input' : 'ds-control ds-input wifi-fields__masked'} onChange={event => change({ wifiPassword: event.target.value })} />
          <Button disabled={!network.seal_key} aria-label={shown ? '隐藏密码' : '显示密码'} onClick={() => setShown(old => !old)}>{shown ? '隐藏' : '显示'}</Button>
        </div>
      </FormRow>
    </>}
  </DialogForm>
}
