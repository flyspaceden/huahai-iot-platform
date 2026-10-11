// Local visual QA only; no server login, probe command or production import.
import { createRoot } from 'react-dom/client'
import CommandScreen from '../CommandScreen'
import { adminApi } from '../api'
import '../styles.css'
import '../screens.css'

if (!import.meta.env.DEV || !['localhost', '127.0.0.1'].includes(location.hostname)) throw new Error('Local QA only')
Object.assign(adminApi, { read: async () => { throw new Error('No cloud calls in weather QA') } })
const metrics = [
  { code: 41104, name: '风速', unit: 'm/s' },
  { code: 41115, name: '风向', unit: '°' },
  { code: 41103, name: '大气压力', unit: 'hPa' },
  { code: 41117, name: '雨量', unit: 'mm' },
  { code: 41101, name: '空气温度', unit: '℃' },
  { code: 41102, name: '相对湿度', unit: '%' },
]
const values = [12.5, 90, 1013, 1.2, 27.6, 65.8]
const channels = metrics.map(metric => ({ gateway_id: 'local-qa', channel_id: `qa-${metric.code}`, point_id: 'qa-weather', point_name: '本地气象样例测点', name: metric.name, metric_code: metric.code, unit: metric.unit }))
const observations = channels.map((channel, index) => ({ ...channel, value: values[index], quality: 'SUSPECT', source_type: 'TEST_GENERATOR', observed_at: new Date().toISOString() }))
const station = { station_id: 'qa-base', station_name: '本地气象样例基地', province: '广东省', city: '阳江市', source_type: 'TEST_GENERATOR', data_truth: 'TEST_ONLY', published_revision_id: 'qa' }
createRoot(document.getElementById('root')!).render(<div className="screens-shell">
  <p style={{ margin: 0, padding: 8, background: '#edc879', color: '#263c30' }}>本地视觉验收 · 全部为测试夹具，不代表真实气象站已接入</p>
  <CommandScreen scope="base" title="气象观测界面验收" preview stations={[station]} selectedId="qa-base"
    config={{ modules: ['overview', 'metrics'], refresh_seconds: 30, theme: 'forest' }}
    data={{ slug: 'local-weather-qa', boot: { revision: { revision_id: 'qa' } }, metrics, channels,
      snapshot: { revision_id: 'qa', observations, retrieved_at: new Date().toISOString(), module_status: { metrics: 'OK' } } }} />
</div>)
