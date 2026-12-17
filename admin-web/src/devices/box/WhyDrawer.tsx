// 查原因：盒子离线或数据晚了时照着看的三步。“再看看”只是重新读状态。
import { useState } from 'react'
import { Button, Drawer } from '../../design'
import type { BoxDetail } from '../devices.api'

const NETWORK = { WIFI: '灯不对，多半是 WiFi 换了名字或密码。', LTE: '灯不对，看天线和 SIM 卡有没有插好。' }
const ICONS = {
  power: 'M12 3v8M7 6a8 8 0 1 0 10 0',
  network: 'M4 10a12 12 0 0 1 16 0M7.5 14a7 7 0 0 1 9 0M12 18.5v.01',
  restart: 'M20 12a8 8 0 1 1-2.5-5.8M20 3v5h-5',
}

export default function WhyDrawer({ detail, reread, onBack, onReport, onClose }: {
  detail: BoxDetail; reread: () => Promise<BoxDetail>
  /** 盒子联系上了。 */
  onBack: () => void
  onReport?: () => void; onClose: () => void
}) {
  const [busy, setBusy] = useState(false), [result, setResult] = useState('')
  const mode = detail.settings.hardware?.network_mode
  const look = async () => {
    setBusy(true); setResult('')
    try {
      const { box } = await reread()
      if (box.state !== 'OFFLINE' && box.state !== 'DELAYED') return onBack()
      setResult('盒子还没有联系上。')
    } catch { setResult('最新状态没有读出来，请再点一次。') } finally { setBusy(false) }
  }
  const steps: Array<[keyof typeof ICONS, string, string]> = [
    ['power', '看电源灯', '不亮就查电源和插头。'],
    ['network', '看网络灯', mode ? NETWORK[mode] : '灯不对，WiFi 盒子看 WiFi 有没有改过，4G 盒子看天线和 SIM 卡。'],
    ['restart', '断电重启', '等两分钟，联网后数据会自己补上来。'],
  ]
  return <Drawer open title="查原因" description={detail.box.name} onClose={onClose}
    footer={<>{onReport && <Button onClick={onReport}>修不好，报修</Button>}<Button variant="primary" loading={busy} onClick={() => { void look() }}>重启好了，再看看</Button></>}>
    <ol className="box-steps">{steps.map(([icon, title, text]) => <li key={icon}><svg viewBox="0 0 24 24" aria-hidden="true"><path d={ICONS[icon]} /></svg><div><strong>{title}</strong><p>{text}</p></div></li>)}</ol>
    {result && <p role="status">{result}</p>}
  </Drawer>
}
