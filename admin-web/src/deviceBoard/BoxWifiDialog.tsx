// 改盒子的 WiFi：盒子用 USB 接在这台电脑上，只经串口改，不经过平台。
import { adminApi } from '../api'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Button, Dialog } from '../design'
import { NO_WIFI, wifiProblem, WifiRejected, type Wifi } from '../boxWifi'
import { GatewaySerial } from '../gatewaySerial'
import { SerialPortHint, SerialPortTroubleshoot, noPortChosen } from '../SerialPortHelp'
import { uiError } from '../uiError'
import { deviceName, type Device } from './api'
import WifiFields from './WifiFields'
import '../pondBoard/pondBoard.css'
import './box-move.css'

/** 插着的是不是点开的这台：按盒子里的接入会话编号查接入记录；查不到或读不了就是 null。 */
async function isSameBox(session: string | null, device: Device): Promise<boolean | null> {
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
  const [portMissing, setPortMissing] = useState(false)
  const [busy, setBusy] = useState(false)
  const alive = useRef(true), serial = useRef<GatewaySerial | null>(null)
  useEffect(() => { alive.current = true; return () => { alive.current = false; void serial.current?.close() } }, [])
  const supported = GatewaySerial.supported()
  const formId = 'box-wifi-form'

  async function submit(event?: FormEvent) {
    event?.preventDefault()
    if (busy) return
    const problem = wifiProblem(wifi)
    if (problem) { setWifiError(problem); return }
    setBusy(true); setError(''); setWifiError(''); setPortMissing(false)
    try {
      // 选串口必须紧跟点击；窗口已关掉就不再打开串口
      serial.current = await GatewaySerial.choosePort()
      await serial.current.activate(() => { if (!alive.current) throw new Error('已取消。') })
      const same = await isSameBox(await serial.current.installedSession(), device)
      if (same === false) throw new Error('插着的不是这台盒子，请换成这台，或到它自己的页面里改。')
      await serial.current.rewriteWifi(wifi)
      if (alive.current) onDone(same ? `WiFi 已改好：${deviceName(device)}。盒子正在重启。` : '插着的这台盒子 WiFi 已改好，正在重启。')
    } catch (reason) {
      if (!alive.current) return
      if (reason instanceof WifiRejected) setWifiError(reason.message)
      else if (noPortChosen(reason) && !serial.current) setPortMissing(true)
      else { setWifi(w => ({ ...w, password: '' })); setError(uiError(reason, '盒子连接已中断，请检查 USB 线后重试。')) }
    } finally {
      await serial.current?.close(); serial.current = null
      if (alive.current) setBusy(false)
    }
  }

  return (
    <Dialog open onClose={onClose} title={`改 WiFi · ${deviceName(device)}`} closeOnScrim={false}
      footer={<>
        <Button onClick={onClose}>取消</Button>
        <Button variant="primary" type="submit" form={formId} loading={busy} disabled={!supported}>{busy ? '正在修改…' : '连接盒子并修改'}</Button>
      </>}>
      <form id={formId} className="device-move" onSubmit={e => void submit(e)} noValidate>
        {supported ? <SerialPortHint /> : <p className="board-error" role="alert">请在电脑上用 Chrome 或 Edge 打开后台，再连接盒子。</p>}
        <WifiFields value={wifi} error={wifiError} disabled={busy} onChange={value => { setWifi(value); setWifiError('') }} />
        {portMissing && <SerialPortTroubleshoot onRetry={() => void submit()} disabled={busy} />}
        {error && <p className="board-error" role="alert">{error}</p>}
      </form>
    </Dialog>
  )
}
