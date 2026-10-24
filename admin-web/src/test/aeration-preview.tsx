// 本地视觉夹具；不进入生产入口，不读写现场接口。
import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import AerationAdviceCard from '../AerationAdviceCard'
import fixtures from './aeration-fixtures.json'
import '../styles.css'
import '../screens.css'
import '../platform-command.css'

if (!import.meta.env.DEV || !['localhost', '127.0.0.1'].includes(location.hostname)) throw new Error('Local QA only')
function Preview() {
  const [scenario, setScenario] = useState<'high' | 'low' | 'error'>('high')
  const [appearance, setAppearance] = useState('light')
  const value = scenario === 'low' ? fixtures.low : fixtures.high
  return <div className="screens-shell">
    <main className={`platform-command command-theme-forest appearance-${appearance}`} style={{ minHeight: 0 }}>
      <p>本地视觉验收 · 以下全部为合成测试数据</p>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginBottom: 16 }}>
        <button onClick={() => setScenario('high')}>余量充足</button>
        <button onClick={() => setScenario('low')}>溶氧偏低</button>
        <button onClick={() => setScenario('error')}>读取中断</button>
        <button onClick={() => setAppearance(appearance === 'light' ? 'dark' : 'light')}>切换明暗</button>
      </div>
      <div style={{ maxWidth: 430 }}><AerationAdviceCard value={value} stationId={value.station_id}
        now={new Date(value.generated_at)} readError={scenario === 'error'} /></div>
    </main>
  </div>
}
createRoot(document.getElementById('root')!).render(<Preview />)
