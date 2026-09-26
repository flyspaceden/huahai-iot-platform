// Local visual fixture only. Never included in the production entrypoint.
import { createRoot } from 'react-dom/client'
import ScreenOverview from '../ScreenOverview'
import { adminApi } from '../api'
import '../styles.css'
import '../screens.css'
if (!import.meta.env.DEV || !['localhost', '127.0.0.1'].includes(location.hostname)) throw new Error('Local QA only')
const stations = [{ station_id: 'a', station_name: '阳江设备联调点', province: '广东省', city: '阳江市', data_truth: 'TEST_ONLY', slug: 'a', published_revision_id: 'r', organization_id: 'company-a' }, { station_id: 'b', station_name: '长沙测试基地', province: '湖南省', city: '长沙市', latitude: 28, longitude: 113, data_truth: 'TEST_ONLY', organization_id: 'company-b' }]
const channels = [{ gateway_id: 'g', channel_id: 'temperature', point_name: '阳江ED1桌面联调探头', name: '土壤温度', metric_code: 41301, unit: '℃' }, { gateway_id: 'g', channel_id: 'humidity', point_name: '阳江ED1桌面联调探头', name: '土壤湿度', metric_code: 41302, unit: '%VWC' }, { gateway_id: 'g', channel_id: 'probe', point_name: '阳江五插针桌面联调测点', name: '土壤温度', metric_code: 41301, unit: '℃' }]
Object.assign(adminApi, { read: async (path: string) => {
  const url = new URL(path, location.origin), items = url.searchParams.has('organization_id') ? stations.filter(s => s.organization_id === url.searchParams.get('organization_id')) : stations
  if (path.startsWith('/screens?')) return { items, total: items.length, filters: { organizations: [{ organization_id: 'company-a', name: '本地测试甲公司' }, { organization_id: 'company-b', name: '本地测试乙公司' }] } }
  if (path.startsWith('/screen-overview?')) return { items, total: items.length, station_count: items.length, test_station_count: items.length, field_station_count: 0, unknown_station_count: 0, gateway_count: 2, sensor_count: 3 }
  if (path.endsWith('/bootstrap')) return { revision: { revision_id: 'r', config: { modules: ['metrics', 'trends', 'alerts'] } }, available_channels: channels }
  if (path.endsWith('/snapshot')) return { revision_id: 'r', retrieved_at: new Date().toISOString(), module_status: { inspections: 'DISABLED', advice: 'DISABLED', alerts: 'OK' }, observations: channels.map((channel, index) => ({ ...channel, value: [28.8, 99.5, 29.1][index], quality: 'SUSPECT', source_type: 'TEST_GENERATOR', observed_at: new Date().toISOString() })), alerts: [] }
  if (path.includes('/series?')) { const start = Date.parse(url.searchParams.get('time_from')!); return { revision_id: 'r', items: Array.from({ length: 48 }, (_, index) => ({ time_from_ms: start + index * 450000, time_to_ms: start + (index + 1) * 450000, value: 28 + Math.sin(index / 4) * .5, quality: 'SUSPECT' })) } }
  throw new Error('Unknown local fixture')
} })
createRoot(document.getElementById('root')!).render(<div className="screens-shell"><p style={{ margin: 0, background: '#edc879', padding: 5, color: '#263c30', fontSize: 12 }}>本地视觉验收 · 所有数据为测试夹具</p><ScreenOverview/></div>)
