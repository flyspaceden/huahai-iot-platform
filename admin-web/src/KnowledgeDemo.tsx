import data from './pathogenDemoData.json'
import type { KnowledgeAssessment } from './PathogenKnowledge'
import catalog from '../../src/huahai_iot_admin/data/pathogen_knowledge.json'

// 演示包与真实接口分离，不能作为WaterSnapshot或批次报告输入。
export const knowledgeDemo = data.knowledge_version === catalog.version
  && data.source_type === 'TEST_GENERATOR' && data.data_truth === 'TEST_ONLY'
  && data.purpose === 'KNOWLEDGE_DEMO' ? data.scenarios : []
export type DemoScenario = (typeof knowledgeDemo)[number]
export const demoAssessment = (scenario: DemoScenario, step: number) => scenario.steps[step].assessment as KnowledgeAssessment

export default function KnowledgeDemo({scenario, step, playing, onScenario, onStep, onPlay, onChoose}: {
  scenario: DemoScenario; step: number; playing: boolean; onScenario: (id: string) => void;
  onStep: (step: number) => void; onPlay: () => void; onChoose: (id: string) => void;
}) {
  const frame = scenario.steps[step]
  const related = [...new Set(frame.assessment.findings.flatMap(f => f.pathogen_ids))]
  const points = scenario.steps.slice(0, step + 1).flatMap((s, i) => {
    const value = s.metrics.find(m => m.key === 'do')?.value
    return value === null || value === undefined ? [] : [`${45+i*106},${190-value*23}`]
  })
  return <section className="kb-demo" aria-label="知识库数据演示">
    <div className="kb-demo-scenarios" aria-label="演示场景">{knowledgeDemo.map(s => <button key={s.id} type="button" aria-pressed={s.id === scenario.id} onClick={() => onScenario(s.id)}>{s.title}</button>)}</div>
    <header><h3>{scenario.title}</h3><p>{scenario.summary}</p></header>
    <div className="kb-demo-metrics">{frame.metrics.map(m => <article key={m.key}><span>{m.label}</span><strong>{m.value ?? '—'}<small>{m.unit === '—' ? '' : m.unit}</small></strong><small>{m.value === null ? '演示缺测' : '模拟读数'}</small></article>)}</div>
    <div className="kb-demo-chart"><h4>模拟溶氧变化</h4><svg viewBox="0 0 620 225" role="img" aria-label="模拟溶氧变化曲线"><line x1="45" x2="585" y1="190" y2="190"/><line x1="45" x2="585" y1="75" y2="75" strokeDasharray="6 5" className="kb-demo-threshold"/><text x="45" y="65">材料参考线 5 mg/L · 非国标符合性结论</text>{[0,2,4,6].map(v => <g key={v}><text x="12" y={194-v*23}>{v}</text></g>)}<polyline points={points.join(' ')} fill="none"/>{points.map((p,i) => {const [cx,cy]=p.split(',');return <circle key={i} cx={cx} cy={cy} r="4"/>})}{scenario.steps.map((s,i) => <text key={i} x={45+i*106} y="216" textAnchor="middle">{s.minute}分钟</text>)}</svg></div>
    <div className="kb-demo-replay"><button type="button" onClick={onPlay}>{playing ? '暂停回放' : step === scenario.steps.length - 1 ? '重新播放' : '播放变化过程'}</button><label>回放进度<input type="range" min="0" max={scenario.steps.length-1} value={step} onChange={e => onStep(Number(e.target.value))}/></label><strong>第 {frame.minute} 分钟</strong></div>
    <h4>这一帧说明了什么</h4><p>{frame.assessment.findings.length ? frame.assessment.summary : '当前没有满足连续条件的线索；不代表没有病原或感染风险。'}</p>
    <div className="kb-related">{related.map(id => <button type="button" key={id} onClick={() => onChoose(id)}>查看{catalog.entries.find(e => e.id === id)?.name ?? id}</button>)}</div>
    <p className="kb-demo-boundary">病毒风险还需宿主、接触史及实验室检测，不能由这些模拟水质数值判断。</p>
  </section>
}
