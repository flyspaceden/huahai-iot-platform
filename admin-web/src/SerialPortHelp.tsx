// 选串口的提示（加盒子向导第 2 步与旧版技术接入页共用）：点“连接盒子”之前说清楚列表里哪一项是盒子；
// 没选到（取消或列表里没有盒子）时给排查清单和“重新选择”。只是提示与流程文案，串口协议与行为不变。
import { Button } from './design'
import './probe-notice.css'

export const SERIAL_PORT_HINT = '弹出的列表里，盒子在 Mac 上一般显示为 cu.usbserial-…，在 Windows 上是名称里带 USB 的 COM 口。看不到这一项就先取消。'

/** 浏览器串口选择窗口被取消、或没有选中任何串口（Web Serial 的 NotFoundError）。 */
export function noPortChosen(error: unknown): boolean {
  for (let current: unknown = error, depth = 0; current && depth < 3; depth++) {
    if (typeof current === 'object' && 'name' in current && (current as { name?: unknown }).name === 'NotFoundError') return true
    current = typeof current === 'object' && 'cause' in current ? (current as { cause?: unknown }).cause : undefined
  }
  return false
}

export function SerialPortHint() {
  return <p className="serial-port-hint">{SERIAL_PORT_HINT}</p>
}

export function SerialPortTroubleshoot({ onRetry, disabled }: { onRetry: () => void; disabled?: boolean }) {
  return (
    <div className="probe-notice" data-tone="warn" role="group" aria-label="没有选到盒子的串口">
      <p className="probe-notice__title">没有选到盒子的串口</p>
      <p>列表里找不到盒子时，按顺序试一下：</p>
      <ol aria-label="串口排查清单">
        <li>换一根能传数据的 Type-C 线（只能充电的线不行）。</li>
        <li>不要经过转接头或扩展坞，直接插在电脑上。</li>
        <li>换一个 USB 口。</li>
        <li>关闭 Thonny 等占用串口的软件。</li>
        <li>Mac 可在「系统信息 → USB」里确认电脑有没有识别到盒子。</li>
      </ol>
      <div className="probe-notice__actions"><Button variant="primary" disabled={disabled} onClick={onRetry}>重新选择</Button></div>
    </div>
  )
}
