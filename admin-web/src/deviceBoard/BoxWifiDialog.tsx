// 改盒子的 WiFi：盒子用 USB 接在这台电脑上，只经串口改，不经过平台。
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Button, Dialog } from '../design'
import { NO_WIFI, wifiProblem, WifiRejected, type Wifi } from '../boxWifi'
import { GatewaySerial } from '../gatewaySerial'
import { SerialPortHint, SerialPortTroubleshoot, noPortChosen } from '../SerialPortHelp'
import { uiError } from '../uiError'
import { deviceName, type Device } from './api'
import WifiFields from './WifiFields'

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
      await serial.current.rewriteWifi(wifi)
      if (alive.current) onDone(`WiFi 已改好：${deviceName(device)}。盒子正在重启。`)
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
