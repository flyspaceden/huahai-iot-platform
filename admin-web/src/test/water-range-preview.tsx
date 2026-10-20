// Local visual fixture only; not imported by the production entrypoint.
import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import { adminApi } from '../api'
import { TemplateEditor } from '../SensorTemplateWorkspace'
import type { Draft } from '../SensorTemplateWorkspace'
import type { Gateway, ProtocolMetric } from '../types'
import '../styles.css'

if (!import.meta.env.DEV || !['127.0.0.1', 'localhost'].includes(location.hostname)) throw new Error('LOCAL_QA_ONLY')
Object.assign(adminApi, { mode: 'api', read: async () => { throw new Error('LOCAL_TEST_NO_NETWORK') }, mutate: async () => { throw new Error('LOCAL_TEST_NO_SUBMIT') } })
const metrics: ProtocolMetric[] = [{ code: '41207', name: '氨氮', unit: 'mg/L', status: '生效', version: 'v2.1', source: 'TEST_GENERATOR' }, { code: '41203', name: '浊度', unit: 'NTU', status: '生效', version: 'v2.1', source: 'TEST_GENERATOR' }, { code: '41201', name: '水温', unit: '℃', status: '生效', version: 'v2.1', source: 'TEST_GENERATOR' }]
const gateway = { id: 'qa', code: 'QA', name: '本地模拟盒子', source: 'TEST_GENERATOR' } as Gateway
function fixture(turbidity: boolean): Draft {
  const name = turbidity ? '浊度' : '氨氮'
  const issue = `${name}实物量程待确认；请选择铭牌或厂家确认的量程，不能按说明书示例猜测。`
  const unit = turbidity ? 'NTU' : 'mg/L'
  return { draft_id: 'qa', revision: 1, status: 'DRAFT', template_id: 'qa', organization_id: 'qa', manufacturer: '待人工确认', model_name: turbidity ? 'RS-ZD-N01-1 浊度变送器' : 'RS-NHN-N01-4 氨氮变送器', source_ref: '本地测试说明书', description: '', evidence: [], sample_frames: [], unresolved_issues: [issue, '请核对实物型号、地址和现场有效回复。'], candidate: { template_id: 'qa', version: 1, source_ref: '本地测试说明书', blocks: [{ block_id: 'read-1', function: 3, start: 0, count: turbidity ? 2 : 3 }], outputs: [
    { channel_key: 'concentration', metric_code: turbidity ? 41203 : 41207, unit, block_id: 'read-1', register_offset: 0, data_type: 'u16', byte_order: 'AB', scale: 0, offset: 0, reject_negative: false },
    { channel_key: 'temperature', metric_code: 41201, unit: '℃', block_id: 'read-1', register_offset: turbidity ? 1 : 2, data_type: 's16', byte_order: 'AB', scale: .1, offset: 0, reject_negative: false },
  ], ...{ range_options: [{ channel_key: 'concentration', label: `${name}实物量程`, issue, page: turbidity ? 9 : 10, options: (turbidity ? ['50', '200', '1000', '4000'] : ['10', '100', '1000']).map(value => ({ value, label: `0–${value} ${unit}`, scale: turbidity ? value === '50' ? .01 : .1 : value === '1000' ? .1 : .01 })) }] } } }
}
function Preview() {
  const [turbidity, setTurbidity] = useState(false)
  return <main className="page-section"><p className="boundary-note">本地界面测试，TEST_ONLY：不连接云端，不发送真实试采，不生成真实读数。</p><nav className="mutation-footer"><button onClick={() => setTurbidity(false)}>氨氮说明书</button><button onClick={() => setTurbidity(true)}>浊度说明书</button></nav><TemplateEditor key={String(turbidity)} organizationId="qa" draft={fixture(turbidity)} metrics={metrics} gateways={[gateway]} inline onClose={() => {}} onDone={() => {}} onPublished={() => {}} /></main>
}
createRoot(document.getElementById('root')!).render(<Preview />)
