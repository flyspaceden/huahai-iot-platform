// 改盒子的 WiFi：盒子用 USB 接在这台电脑上，只经串口改，不经过平台。
import { adminApi } from '../api'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Button, Dialog } from '../design'
import { NO_WIFI, wifiProblem, WifiRejected, type Wifi } from '../boxWifi'
import { legacyEd1, matchModel } from '../boxModels'
import { devicesApi, lookupQuery } from '../devices/devices.api'
import { GatewaySerial, stalledText } from '../gatewaySerial'
import { SerialPortHint, SerialPortTroubleshoot, noPortChosen } from '../SerialPortHelp'
import { uiError } from '../uiError'
import { reasonOf } from '../useCommand'
import { deviceName, type Device } from './api'
import WifiFields from './WifiFields'
import '../pondBoard/pondBoard.css'
import './box-move.css'

export const OTHER_BOX = '插着的不是这台盒子，请换成这台，或到它自己的页面里改。'
/** 没查成：网络断了、太频繁。登录失效和没权限照原来的说法。 */
const asked = <T,>(request: Promise<T>, undone: string): Promise<T> => Promise.race([request, new Promise<never>((_, reject) => { setTimeout(() => reject(new Error('timeout')), 12000) })]).catch((reason: unknown) => {
  const code = reasonOf(reason)
  if (/^AUTH_|FORBIDDEN/.test(code)) throw reason
  throw new Error(code === 'RATE_LIMITED' ? '查得太频繁了，请过几分钟再试。' : `没有查到插着的是哪台盒子，${undone}。请检查网络后再点一次。`)
})

/** 这口塘的接入记录里对不上时，像加盒子那样按机身编号再认一次；不是这台、认不出都停下。undone：停下时说哪件事没做。 */
export async function recognize(serial: GatewaySerial, device: Device, undone = 'WiFi 没有改'): Promise<void> {
  const known = await asked(devicesApi.installBundles(), undone), machine = await serial.identify()
  const model = matchModel(machine, known) ?? legacyEd1(machine)
  const lookup = model && await asked(devicesApi.lookupBox(device.unit_id!, lookupQuery(model, await serial.probe(model)), crypto.randomUUID()), undone)
  if (lookup && 'gateway_id' in lookup && lookup.gateway_id === device.gateway_id) return
  if (lookup && ['INSTALLED', 'NEW', 'SCRAPPED', 'DETACHED_SAME_BASE', 'DETACHED_OTHER_BASE'].includes(lookup.state)) throw new Error(OTHER_BOX)
  throw new Error(`认不出插着的是哪台盒子，${undone}，请联系平台。`)
}

/** 插着的是不是点开的这台：按盒子里的接入会话编号查接入记录；查不到或读不了就是 null。 */
export async function isSameBox(session: string | null, device: Device): Promise<boolean | null> {
  if (!session || !device.station_id || !device.unit_id) return null
  const path = '/gateway-onboardings?' + new URLSearchParams({ station_id: device.station_id, unit_id: device.unit_id })
  const signal = AbortSignal.timeout(12000)
  // 普通列表要查看权限，initial 列表只要新增权限，能读到哪份用哪份
  const lists = await Promise.allSettled([path, path + '&initial=true'].map(p => adminApi.read<Array<{ id: string; gateway_id: string }>>(p, signal)))
  const row = lists.flatMap(l => (l.status === 'fulfilled' && Array.isArray(l.value) ? l.value : [])).find(r => r.id === session)
  return row ? row.gateway_id === device.gateway_id : null
}

export default function BoxWifiDialog({ device, onClose, onDone }: { device: Device; onClose: () => void; onDone: (message: string) => void }) {
  const [wifi, setWifi] = useState<Wifi>(NO_WIFI)
  const [wifiError, setWifiError] = useState('')
  const [error, setError] = useState('')
  const [portMissing, setPortMissing] = useState(false), [stalled, setStalled] = useState(false)
  const [busy, setBusy] = useState(false)
  const alive = useRef(true), serial = useRef<GatewaySerial | null>(null)
  useEffect(() => { alive.current = true; return () => { alive.current = false; void serial.current?.close() } }, [])
  const blocked = !GatewaySerial.supported() ? '请在电脑上用 Chrome 或 Edge 打开后台，再连接盒子。' : !device.unit_id ? '这台盒子没装，先装好再改 WiFi。' : ''
  const formId = 'box-wifi-form'

  async function submit(event?: FormEvent) {
    event?.preventDefault()
    if (busy || blocked) return
    const problem = wifiProblem(wifi)
    if (problem) { setWifiError(problem); return }
    setBusy(true); setError(''); setWifiError(''); setPortMissing(false); setStalled(false)
    try {
      // 选串口必须紧跟点击；窗口已关掉就不再打开串口
      serial.current = await GatewaySerial.choosePort()
      await serial.current.activate(() => { if (!alive.current) throw new Error('已取消。') })
      const same = await isSameBox(await serial.current.installedSession(), device)
      if (same === false) throw new Error(OTHER_BOX)
      if (same === null) await recognize(serial.current, device)
      await serial.current.rewriteWifi(wifi)
      if (alive.current) onDone(`WiFi 已改好：${deviceName(device)}。盒子正在重启。`)
    } catch (reason) {
      if (!alive.current) return
      if (reason instanceof WifiRejected) setWifiError(reason.message)
      else if (noPortChosen(reason) && !serial.current) setPortMissing(true)
      else { setWifi(w => ({ ...w, password: '' })); setError(uiError(reason, '盒子连接已中断，请检查 USB 线后重试。')) }
    } finally {
      const running = await serial.current?.release() ?? true; serial.current = null
      if (alive.current) { setBusy(false); setStalled(!running) }
    }
  }

  return (
    <Dialog open onClose={onClose} title={`改 WiFi · ${deviceName(device)}`} closeOnScrim={false}
      footer={<>
        <Button onClick={onClose}>取消</Button>
        <Button variant="primary" type="submit" form={formId} loading={busy} disabled={!!blocked}>{busy ? '正在修改…' : '连接盒子并修改'}</Button>
      </>}>
      <form id={formId} className="device-move" onSubmit={e => void submit(e)} noValidate>
        {blocked ? <p className="board-error" role="alert">{blocked}</p> : <SerialPortHint />}
        <WifiFields value={wifi} error={wifiError} disabled={busy} onChange={value => { setWifi(value); setWifiError('') }} />
        {portMissing && <SerialPortTroubleshoot onRetry={() => void submit()} disabled={busy} />}
        {error && <p className="board-error" role="alert">{error}</p>}
        {stalled && <p>{stalledText('改')}</p>}
      </form>
    </Dialog>
  )
}
