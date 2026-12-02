import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import catalog from '../../src/huahai_iot_admin/data/pathogen_knowledge.json'
import type { WaterSnapshot } from './WaterMonitor'
import './pathogen-knowledge.css'
import HarvestReportPanel from './HarvestReport'
import KnowledgeDemo, { knowledgeDemo, demoAssessment } from './KnowledgeDemo'
import { DrugSummary, PathogenImages, entryThumb } from './PathogenDrugGuide'
import { CropArchive, SpeciesSwitch, TilapiaArchive } from './SpeciesKnowledge'
import { cropCatalog, defaultSpecies, rememberSpecies, speciesOption, tilapiaCatalog } from './speciesKnowledgeData'
export type KnowledgeAssessment = {
  knowledge_version: string; status: 'insufficient' | 'review'; summary: string; mode: 'ENVIRONMENT_REFERENCE';
  evaluation_mode: 'ON_REFRESH'; checked_at: string; gaps: string[]; actions: string[];
  findings: {id: string; kind: string; title: string; point_id: string; point_name: string; pathogen_ids: string[];
    review_status: string; sources: string[]; detail: string;
    evidence: {key: string; label: string; value: number; unit: string; observed_at: string; quality: string; calibration_state: string; channel_id: string; point_id: string}[];
  }[];
}
export function isAssessmentFresh(assessment: KnowledgeAssessment | undefined, now: number) {
  if (!assessment) return false
  const fresh = (value: string) => { const age = now - Date.parse(value); return Number.isFinite(age) && age >= -5000 && age <= 120000 }
  return fresh(assessment.checked_at) && assessment.findings.every(f => f.evidence.every(e => fresh(e.observed_at)))
}
const time = (value: string) => new Date(value).toLocaleString('zh-CN', {timeZone: 'Asia/Shanghai', hour12: false})
const names: Record<string, string> = {parasite: '寄生虫', bacteria: '细菌', virus: '病毒'}
function Sources({ids}: {ids: string[]}) {
  return <ul className="kb-sources">{ids.map(id => {const s = catalog.sources.find(s => s.id === id); return s && <li key={id}>{s.url ? <a href={s.url} target="_blank" rel="noopener noreferrer">{s.title}</a> : <span>{s.title}</span>}<small>{s.locator} · {s.status}</small></li>})}</ul>
}
export function KnowledgeWorkspace({stationId, stationName, stationType, assessment, error = '', deviceSource = false, onRefresh, initialView = 'pathogens'}: {
  initialView?: 'pathogens' | 'demo'; stationId?: string; stationType?: string; stationName: string; assessment?: KnowledgeAssessment; error?: string; deviceSource?: boolean; onRefresh?: () => void
}) {
  const [tab, setTab] = useState<string>(initialView), [category, setCategory] = useState('all'), [query, setQuery] = useState(''), [selectedId, setSelectedId] = useState('ich')
  const [demoMode, setDemoMode] = useState(initialView === 'demo')
  // 品种：上次选过的优先，否则按基地类型给默认值；fish 即原有的鱼类通用病原档案
  const [species, setSpecies] = useState(() => defaultSpecies(stationType))
  const crop = speciesOption(species)?.group === 'CROP'
  const selectSpecies = (key: string) => {setSpecies(key); rememberSpecies(key)}
  const [scenarioId, setScenarioId] = useState('low-oxygen'), [step, setStep] = useState(4), [playing, setPlaying] = useState(false), [hasPlayed, setHasPlayed] = useState(false)
  const scenario = knowledgeDemo.find(s => s.id === scenarioId) ?? knowledgeDemo[0]
  const demo = demoMode && Boolean(scenario)
  useEffect(() => {
    if (!playing || !demo || tab !== 'demo') return
    const timer = setInterval(() => { if (!document.hidden) setStep(n => Math.min(n + 1, scenario.steps.length - 1)) }, 1600)
    return () => clearInterval(timer)
  }, [playing, demo, tab, scenario])
  useEffect(() => { if (scenario && step === scenario.steps.length - 1) setPlaying(false) }, [step, scenario])
  const selectTab = (id: string) => {
    setTab(id); setPlaying(false)
    if (id === 'demo') setDemoMode(true)
    if (id === 'report') setDemoMode(false)
  }
  const [now, setNow] = useState(Date.now())
  useEffect(() => { const timer = setInterval(() => setNow(Date.now()), 5000); return () => clearInterval(timer) }, [])
  const expired = Boolean(assessment) && !isAssessmentFresh(assessment, now)
  const compatible = assessment?.knowledge_version === catalog.version && assessment.mode === 'ENVIRONMENT_REFERENCE'
  const current = demo ? demoAssessment(scenario, step) : !error && !expired && deviceSource && compatible ? assessment : undefined
  const warning = demo ? '' : error || (expired ? '分析已过期，请刷新获取当前基地证据。' : '') || (assessment && !compatible ? '知识库与分析版本不一致，请刷新或联系管理员。' : '')
  const entries = catalog.entries.filter(e => (category === 'all' || e.category === category) && `${e.name} ${e.latin} ${e.hosts} ${e.signs}`.toLowerCase().includes(query.trim().toLowerCase()))
  const selected = entries.find(e => e.id === selectedId) ?? entries[0]
  const choose = (id: string) => {setPlaying(false); setTab('pathogens'); setSpecies('fish'); setCategory('all'); setQuery(''); setSelectedId(id)}
  return <div className="kb-workspace"><div className="kb-intro">{species === 'fish' ? <><div><h2>从水体变化，找到需要核查的病原</h2><p>按病原查条件、查证据、查下一步。环境线索需要与养殖品种、症状及检测结果一起判断。</p></div><span>整理候选版 {catalog.version}</span></> : <><div><h2>按品种查病虫害：看症状、怎么确认、怎么防，以及国家登记的用药。</h2></div><span>整理候选版 {crop ? cropCatalog.version : tilapiaCatalog.version}</span></>}</div>
    <nav className="kb-tabs" aria-label="知识库栏目">{[['pathogens',crop ? '病虫害档案' : '病原档案'],['demo','数据演示'],['metrics','水质与底泥指标'],['nitrogen','氨氮与氮循环'],['sources','来源与纠错'],...(import.meta.env.VITE_PATHOGEN_REPORTS_ENABLED === '1' ? [['report','出栏全流程报告']] : [])].map(([id, label]) => <button type="button" key={id} aria-pressed={tab === id} onClick={() => selectTab(id)}>{label}</button>)}</nav>
    {demo && <div className="kb-demo-banner" role="status"><strong>演练 · 模拟数据</strong><span>场景：{scenario.pond}。不代表“{stationName || '当前基地'}”现场情况，不计入真实告警或报告。</span><button type="button" onClick={() => {setDemoMode(false);setPlaying(false);setTab('pathogens')}}>退出演示，查看当前基地</button></div>}
    <div className="kb-layout"><section className="kb-content">{tab === 'demo' && (scenario ? <KnowledgeDemo scenario={scenario} step={step} playing={playing} onScenario={id => {setScenarioId(id);setStep(4);setPlaying(false);setHasPlayed(false)}} onStep={n => {setStep(n);setPlaying(false);setHasPlayed(true)}} onPlay={() => {if (!playing && (!hasPlayed || step === scenario.steps.length - 1)) setStep(0);setHasPlayed(true);setPlaying(!playing)}} onChoose={choose}/> : <p role="alert">演示版本不匹配，请重新加载。</p>)}{tab === 'pathogens' && <SpeciesSwitch value={species} onChange={selectSpecies}/>}{tab === 'pathogens' && species === 'tilapia' && <TilapiaArchive/>}{tab === 'pathogens' && crop && <CropArchive key={species} speciesKey={species}/>}{tab === 'pathogens' && species === 'fish' && <><div className="kb-search"><label>查找病原<input type="search" placeholder="输入名称、缩写、症状或宿主" value={query} onChange={e => setQuery(e.target.value)}/></label><label>类别<select value={category} onChange={e => setCategory(e.target.value)}><option value="all">全部类别</option>{catalog.categories.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label></div><div className="kb-browser"><nav className="kb-index" aria-label="病原目录"><p>{entries.length} 个病原档案</p>{entries.map(e => <button type="button" key={e.id} aria-pressed={selected?.id === e.id} onClick={() => setSelectedId(e.id)}>{(thumb => thumb ? <img className="kb-media-index" src={thumb} alt=""/> : <i className="kb-media-index" aria-hidden="true"/>)(entryThumb(e))}<span>{e.name}</span><small>{names[e.category]} · {e.latin}</small></button>)}{!entries.length && <p role="status">没有匹配条目，请更换关键词或类别。</p>}</nav>{selected && <article className="kb-dossier"><header><span className={'kb-category '+selected.category}>{names[selected.category]}</span><h3>{selected.name}</h3><p>{selected.latin}</p></header><PathogenImages key={selected.id} entry={selected}/><dl><dt>适用宿主／场景</dt><dd>{selected.hosts}</dd><dt>环境线索</dt><dd>{selected.conditions.join('、')}{selected.temperature && <p className="kb-temperature">原材料候选温区 <b>{selected.temperature.join('～')}℃</b></p>}<small>{selected.rule_status}</small></dd><dt>需要观察</dt><dd>{selected.signs}</dd><dt>如何核实</dt><dd>{selected.confirmation}</dd></dl><aside className="kb-caution"><strong>使用时注意</strong><p>{selected.caution}</p></aside><h4>核查与处置</h4><ol>{selected.actions.map(a => <li key={a}>{a}</li>)}</ol><DrugSummary entry={selected}/><h4>依据与审核状态</h4><Sources ids={selected.sources}/></article>}</div></>}
    {tab === 'metrics' && <div className="kb-metrics"><h3>已核对的国家标准条款</h3><p>国标条款与材料中的养殖参考值分别保留；尚需确认批次适用性和检测覆盖。</p>{catalog.national_clauses.map(c => <article key={c.id}><h4>{c.metric} · {c.standard}</h4><p>{c.requirement}</p><small>{c.clause}</small><p>{c.scope}</p><p>{c.evaluation}</p></article>)}<h3>指标按采样介质分开记录</h3><p>以下保留材料中的候选值。须核对适用物种、计量基准、方法和标准条款后才能发布生产规则。</p>{catalog.metrics.map(m => <article key={m.id}><header><h4>{m.name}</h4><span>{m.medium}</span></header><dl><dt>材料参考值</dt><dd>{m.proposed} <small>{m.unit}</small></dd><dt>采集方式</dt><dd>{m.collection}</dd></dl><p>{m.note}</p><small>{m.status}</small></article>)}</div>}
    {tab === 'nitrogen' && <div className="kb-metrics"><h3>氨氮与氮循环知识专题</h3><p>五份新增文件合并去重为五个专题；国标、材料参考与真实监测证据分别记录。</p>{catalog.environment_topics.map(t => <article key={t.id}><h4>{t.title}</h4><p>{t.summary}</p><ul>{t.facts.map(f => <li key={f}>{f}</li>)}</ul>{t.tables.map(table => <section key={table.id}><div className="kb-table-scroll" role="region" aria-label={table.title} tabIndex={0}><table><caption>{table.title}</caption><thead><tr>{table.columns.map(c => <th scope="col" key={c}>{c}</th>)}</tr></thead><tbody>{table.rows.map((row, i) => <tr key={i}>{row.map((cell, j) => j === 0 ? <th scope="row" key={j}>{cell}</th> : <td key={j}>{cell}</td>)}</tr>)}</tbody></table></div><p className="kb-caution">{table.note}</p><Sources ids={table.sources}/></section>)}<h4>核查步骤</h4><ol>{t.actions.map(a => <li key={a}>{a}</li>)}</ol><small>{t.status}</small><Sources ids={t.sources}/></article>)}<h3>后续现场风险预警参考规则</h3><p className="kb-caution">{catalog.reference_rules_policy.purpose}。全部为待审核草案，尚未启用。</p><p>{catalog.reference_rules_policy.alignment}</p><p>{catalog.reference_rules_policy.quality}</p><p>{catalog.reference_rules_policy.uncertainty}</p>{catalog.reference_rules.map(r => <article key={r.id}><h4>{r.title}</h4><small>待审核 · 未启用</small><h4>所需证据</h4><ul>{r.required_inputs.map(input => <li key={input}>{input}</li>)}</ul><h4>触发线索</h4>{r.reference_limit && <p>参考限值（待审核）：{r.reference_limit.metric} {r.reference_limit.value} {r.reference_limit.unit} · {r.reference_limit.standard}</p>}<p>{r.trigger}</p><h4>复核步骤</h4><ol>{r.checks.map(check => <li key={check}>{check}</li>)}</ol><Sources ids={r.sources}/></article>)}<p>允许输出：{catalog.reference_rules_policy.allowed_outputs.join('、')}。不生成：{catalog.reference_rules_policy.excluded_outputs.join('、')}。</p></div>}
    {tab === 'sources' && <div className="kb-audit"><h3>可追溯来源与待核验事项</h3><p>用户文件已合并去重为结构化知识条目，并保留各文件校验记录。原文中的建议、书目和能力目标均须核验，不作为已发布诊断模型。</p><Sources ids={catalog.sources.map(s => s.id)}/><h3>本次整理纠错</h3>{catalog.corrections.map(c => <article key={c.claim}><h4>{c.claim}</h4><p>{c.resolution}</p></article>)}<details><summary>查看 {catalog.references.length} 条原文标准及文献线索</summary>{catalog.references.map((r, i) => <p key={i}>{r.title}<small>{r.status}</small></p>)}</details><details><summary>原始文件校验记录</summary>{catalog.sources.filter(s => s.sha256).map(s => <p key={s.id}>{s.filename}<small className="kb-hash">SHA-256 {s.sha256}</small></p>)}</details></div>}
    {tab === 'report' && <HarvestReportPanel key={stationId} stationId={stationId} deviceSource={deviceSource}/>}
    </section><aside className="kb-evidence"><header><span>{demo ? '演示土塘 · 模拟数据' : '当前基地'}</span><h3>{demo ? scenario.pond : stationName || '未选择基地'}</h3></header><h4>{demo ? '模拟读数与知识库分析' : '传感器与知识库分析'}</h4>{warning ? <p className="kb-caution" role="alert">{warning} 当前不能评价风险。</p> : !demo && !deviceSource ? <p>当前为演示或未确认设备来源。可浏览知识，不用演示数据判断现场风险。</p> : !current ? <p>分析暂不可用，等待后台返回当前知识库版本的评价。</p> : <><p className="kb-assessment" role="status">{current.summary}</p><small>{demo ? '演示时间（北京）' : '评价时间（北京）'}{time(current.checked_at)}</small>{current.findings.map(f => <article className="kb-finding" key={f.id}><strong>{f.title}</strong><small>{f.point_name} · 待复核</small>{f.evidence.map(e => <p key={e.channel_id}>{e.label} <b>{e.value} {e.unit === '—' ? '' : e.unit}</b><small>采样 {time(e.observed_at)}<br/>{demo ? '模拟生成，非现场采样' : <>{e.quality === 'GOOD' ? '读数质量合格' : '读数质量待核验'} · {e.calibration_state === 'VERIFIED' ? '标定已核验' : '标定待核验'}</>}</small></p>)}<p>{f.detail}</p>{f.pathogen_ids.length > 0 && <div className="kb-related" aria-label="相关病原排查目录">{f.pathogen_ids.map(id => <button type="button" key={id} onClick={() => choose(id)}>{catalog.entries.find(e => e.id === id)?.name ?? id}</button>)}</div>}</article>)}{!current.findings.length && <p>尚无满足连续样本条件的线索；这不表示无病原或无感染风险。</p>}<h4>还需要哪些证据</h4><ul>{current.gaps.map(g => <li key={g}>{g}</li>)}</ul><h4>现在可以做什么</h4><ol>{current.actions.map(a => <li key={a}>{a}</li>)}</ol></>}{onRefresh && deviceSource && !demo && <button className="kb-refresh" type="button" onClick={onRefresh}>刷新当前基地分析</button>}<footer>{demo ? '所有读数和分析均为演示。演示不写入数据库、不发送通知、不生成合格结论。' : '环境风险参考，不作感染诊断或出口合格判定。当前随页面刷新评价，尚无离线持续通知。'}</footer></aside></div></div>
}
export default function PathogenKnowledge({stationId, stationName, snapshot, error, deviceSource, onRefresh, appearance = 'light'}: {
  appearance?: 'light' | 'dark'; stationId?: string; stationName: string; snapshot: WaterSnapshot | null; error: string; deviceSource: boolean; onRefresh: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null), opener = useRef<HTMLButtonElement>(null)
  const [opened, setOpened] = useState(false)
  const [initialView, setInitialView] = useState<'pathogens' | 'demo'>('pathogens')
  const open = (view: 'pathogens' | 'demo') => {setInitialView(view);setOpened(true);dialog.current?.showModal()}
  const assessment = snapshot?.knowledge_assessment
  const [now, setNow] = useState(Date.now())
  useEffect(() => { const timer = setInterval(() => setNow(Date.now()), 5000); return () => clearInterval(timer) }, [])
  const validSummary = assessment && assessment.knowledge_version === catalog.version && assessment.mode === 'ENVIRONMENT_REFERENCE' && isAssessmentFresh(assessment, now)
  return <section className="kb-entry" aria-label="病毒病菌寄生虫知识库入口"><div><strong>查病原、看依据、体验风险分析</strong><p>{catalog.entries.length} 个病原档案 · 氨氮与氮循环 · 水质与底泥</p></div><p className="kb-entry-status">{error ? '数据读取失败，暂不能评价' : !deviceSource ? '浏览病原知识与风险依据' : validSummary ? assessment.summary : '浏览病原知识与风险依据'}</p><div className="kb-entry-actions"><button ref={opener} type="button" onClick={() => open('pathogens')}>打开知识库</button><button type="button" onClick={() => open('demo')}>独立模拟演示</button></div><p className="kb-entry-note">模拟数据仅在独立演示中展示，不代表当前基地。</p>{createPortal(<dialog ref={dialog} className={'kb-dialog' + (appearance === 'dark' ? ' kb-dark' : '')} aria-label="病虫害知识库" onClose={() => {setOpened(false); opener.current?.focus()}}><header className="kb-dialog-header"><strong>华海农科 · 病虫害知识库</strong><button type="button" onClick={() => dialog.current?.close()}>返回指挥大屏</button></header>{opened && <KnowledgeWorkspace initialView={initialView} stationId={stationId} stationName={stationName} assessment={assessment} error={error} deviceSource={deviceSource} onRefresh={onRefresh}/>}</dialog>, document.body)}</section>
}
