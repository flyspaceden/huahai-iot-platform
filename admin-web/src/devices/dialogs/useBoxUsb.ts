// 弹窗里插 USB 改盒子共用的一段：选串口、核对是不是这台、显示做到哪、断了怎么说。
import { useEffect, useRef, useState } from 'react'
import { isSameBox, OTHER_BOX, recognize } from '../../deviceBoard/BoxWifiDialog'
import { GatewaySerial, stalledText } from '../../gatewaySerial'
import { noPortChosen } from '../../SerialPortHelp'
import { uiError } from '../../uiError'
import type { BoxDetail } from '../devices.api'

/** what：停下时说哪件事没做，如“联网方式没有改”；verb：没做完的事，如“改”。 */
export function useBoxUsb(detail: BoxDetail, what: string, verb: string) {
  const [step, setStep] = useState(''), [error, setError] = useState(''), [portMissing, setPortMissing] = useState(false), [stalled, setStalled] = useState('')
  const serial = useRef<GatewaySerial | null>(null), alive = useRef(true)
  useEffect(() => { alive.current = true; return () => { alive.current = false; void serial.current?.close() } }, [])
  const blocked = !GatewaySerial.supported() ? '用 USB 改，要在电脑上用 Chrome 或 Edge 打开后台。' : !detail.unit ? '这台盒子没装，先装好再用 USB 改。' : ''
  const clear = () => { setError(''); setPortMissing(false); setStalled('') }
  /** 必须紧跟点击调用。work 返回做完后要说的话；没返回就是停在半路，由调用方自己说明。 */
  const start = async (work: (box: GatewaySerial, report: (text: string) => void) => Promise<(() => void) | undefined>) => {
    if (step || blocked) return
    clear(); setStep('正在连接盒子…')
    const device = { ...detail.box, unit_id: detail.unit!.unit_id }
    try {
      // 选串口必须紧跟点击；窗口已关掉就不再打开串口
      const box = serial.current = await GatewaySerial.choosePort()
      await box.activate(() => { if (!alive.current) throw new Error('已取消。') })
      const same = await isSameBox(await box.installedSession(), device)
      if (same === false) throw new Error(OTHER_BOX)
      if (same === null) await recognize(box, device, what)
      const done = await work(box, text => { if (alive.current) setStep(text) })
      if (alive.current) done?.()
    } catch (reason) {
      if (!alive.current) return
      if (noPortChosen(reason) && !serial.current) setPortMissing(true)
      else setError(uiError(reason, '盒子连接已中断，请检查 USB 线后重试。'))
    } finally {
      const running = await serial.current?.release() ?? true; serial.current = null
      if (alive.current) { setStep(''); if (!running) setStalled(stalledText(verb)) }
    }
  }
  return { step, error, stalled, portMissing, blocked, clear, start }
}
