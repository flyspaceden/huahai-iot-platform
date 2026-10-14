import { useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import catalog from '../../src/huahai_iot_admin/data/aquatic_feed_knowledge.json'
import './pathogen-knowledge.css'

const limitText = ({ min, max }: { min: number | null; max: number | null }) => min === null ? `≤${max!.toFixed(1)}` : max === null ? `≥${min.toFixed(1)}` : `${min.toFixed(1)}—${max.toFixed(1)}`

function FeedSources({ ids }: { ids: string[] }) {
  return <ul className="kb-sources">{ids.map(id => {
    const source = catalog.sources.find(s => s.id === id)!
    return <li key={id}><a href={source.url} target="_blank" rel="noopener noreferrer">{source.title}</a><small>{source.version}；{source.locator}<br/>{source.review}</small></li>
  })}</ul>
}

export function FeedKnowledgeWorkspace({ stationName }: { stationName: string }) {
  const [tab, setTab] = useState('standards')
  const [species, setSpecies] = useState('all')
  const [query, setQuery] = useState('')
  const matchSpecies = (scope: string[]) => species === 'all' || scope.includes('all') || scope.includes(species)
  const matchText = (value: string) => value.toLowerCase().includes(query.trim().toLowerCase())
  const standards = catalog.sources.filter(s => ['国家推荐性标准', '国家强制性标准', '国际安全规范', '国际自愿认证'].includes(s.kind) && matchSpecies(s.scope) && matchText(`${s.title} ${s.version} ${s.kind}`))
  const tables = catalog.national_tables.filter(t => (species === 'all' || t.species === species) && matchText(`${t.title} ${t.standard} ${t.rows.map(r => r.metric).join(' ')}`))
  const profiles = catalog.nutrition_profiles.filter(p => (species === 'all' || p.species === species) && matchText(`${p.metric} ${p.stage} ${p.basis} 罗非鱼`))
  const literature = catalog.sources.filter(s => !['国家推荐性标准', '国家强制性标准', '国际安全规范', '国际自愿认证'].includes(s.kind) && matchSpecies(s.scope) && matchText(`${s.title} ${s.version} ${s.kind}`))
  return <div className="kb-workspace feed-knowledge">
    <div className="kb-intro"><div><h2>按鱼种和阶段，查饲料营养依据</h2><p>先确认养的是什么鱼、鱼有多大，再核对饲料和样品的口径。</p></div><span>资料核对 {catalog.reviewed_on}<br/>知识版 {catalog.version}</span></div>
    <nav className="kb-tabs" aria-label="饲料知识库栏目">{[['standards', '国标与国际规范'], ['nutrition', '营养与文献'], ['rules', '现场分析参考']].map(([id, name]) => <button type="button" key={id} aria-pressed={tab === id} onClick={() => setTab(id)}>{name}</button>)}</nav>
    <div className="kb-layout"><section className="kb-content">
      {tab !== 'rules' && <div className="kb-search"><label>查找饲料资料<input type="search" placeholder="标准编号、名称或营养指标" value={query} onChange={e => setQuery(e.target.value)}/></label><label>养殖鱼种<select value={species} onChange={e => setSpecies(e.target.value)}><option value="all">全部鱼种</option>{catalog.species.map(s => <option value={s.id} key={s.id}>{s.name}</option>)}</select></label></div>}
      {tab === 'standards' && <div className="kb-metrics">
        <h3>国家标准与国际规范目录</h3><p>{catalog.policy.principle}</p><p className="kb-caution">{catalog.policy.source_boundary}</p>
        <h3>已核对的国标数值条款</h3>{tables.map(t => <article key={t.id}><h4>{t.title}</h4><small>{t.standard}；{t.locator}</small><p>{t.basis}</p><div className="kb-table-scroll" role="region" aria-label={t.title} tabIndex={0}><table><caption>{t.title}（原表单位 %）</caption><thead><tr><th scope="col">指标</th>{t.stages.map(s => <th scope="col" key={s.id}>{s.label}</th>)}</tr></thead><tbody>{t.rows.map(r => <tr key={r.metric}><th scope="row">{r.metric}</th>{r.limits.map((l, i) => <td key={t.stages[i].id}>{limitText(l)}</td>)}</tr>)}</tbody></table></div><p className="kb-caution">{t.note} 当前未启用自动判定。</p><FeedSources ids={[t.source]}/></article>)}
        {!tables.length && <p>当前筛选没有已核对的国标数值条款，不以其他鱼种或研究值代填。</p>}
        <h3>依据目录与核对状态</h3>
        <p role="status">{standards.length} 项依据；题录状态按 {catalog.reviewed_on} 查询结果记录。</p>
        {standards.map(s => <article key={s.id}><header><h4>{s.version}</h4><span>{s.kind}</span></header><p>{s.title}</p><small>{s.standard_status}；{s.issued && `发布 ${s.issued}`} {s.effective && `／实施 ${s.effective}`}</small><p>{s.review}</p><a href={s.url} target="_blank" rel="noopener noreferrer">查看{s.publisher}来源</a><small>{s.locator}</small></article>)}
        {!standards.length && <p>没有匹配资料，请更换关键词或鱼种。</p>}
      </div>}
      {tab === 'nutrition' && <div className="kb-metrics">
        <h3>罗非鱼营养研究参考</h3><p>FAO 表2为尼罗罗非鱼的历史研究汇编。以下不是中国国标限值，也不是土塘自动配方；所有数值保留质量基准与适用条件。</p>
        {profiles.length ? <div className="kb-table-scroll" role="region" aria-label="营养研究参考表" tabIndex={0}><table><caption>FAO 尼罗罗非鱼表2摘录（研究参考）</caption><thead><tr>{['指标', '阶段／体重', '原表值', '计量基准'].map(c => <th scope="col" key={c}>{c}</th>)}</tr></thead><tbody>{profiles.map(p => <tr key={p.id}><th scope="row">{p.metric}</th><td>{p.stage}<small>{p.weight_note}</small></td><td>{p.value_min === p.value_max ? p.value_min : `${p.value_min}—${p.value_max}`}{p.unit}</td><td>{p.basis}</td></tr>)}</tbody></table></div> : <p role="status">当前筛选暂无已核对的数值条目，不套用其他鱼种的需求；可查看国标目录及通用文献。</p>}
        {profiles.length > 0 && <FeedSources ids={['fao-tilapia']}/>}
        <h3>营养知识条目</h3>{catalog.topics.map(t => <article key={t.id}><h4>{t.title}</h4><ul>{t.facts.map(f => <li key={f}>{f}</li>)}</ul><FeedSources ids={t.sources}/></article>)}
        <h3>原始研究与技术资料</h3><p>文献结论保留试验场景；缺少全文的项目只作为书目线索。</p>{literature.map(s => <article key={s.id}><h4>{s.title}</h4><small>{s.kind}；{s.publisher}；{s.version}</small><p>{s.review}</p><a href={s.url} target="_blank" rel="noopener noreferrer">阅读资料来源</a><small>{s.locator}</small></article>)}
        {!literature.length && <p>当前筛选没有文献条目，请更换关键词或鱼种。</p>}
      </div>}
      {tab === 'rules' && <div className="kb-metrics">
        <h3>后续现场分析参考规则</h3><p className="kb-caution">全部为待审核草案，尚未启用。{catalog.policy.evidence_boundary}</p><p>{catalog.policy.alignment}</p>
        {catalog.reference_rules.map(r => <article key={r.id}><h4>{r.title}</h4><small>待审核 · 未启用</small><h4>所需证据</h4><ul>{r.inputs.map(i => <li key={i}>{i}</li>)}</ul><h4>核查线索</h4><p>{r.trigger}</p><h4>复核步骤</h4><ol>{r.checks.map(c => <li key={c}>{c}</li>)}</ol><FeedSources ids={r.sources}/></article>)}
        <p>允许输出：{catalog.policy.allowed_outputs.join('、')}。不生成：{catalog.policy.excluded_outputs.join('、')}。</p>
      </div>}
    </section><aside className="kb-evidence"><header><span>当前基地</span><h3>{stationName || '未选择基地'}</h3></header><h4>连接哪些现场证据</h4><ol><li>土塘与批次：鱼种、分塘去向、数量和抽样体重。</li><li>饲料批次：营养保证值、样品检测、生产批号与储存。</li><li>投喂与水质：实际重量、残饵、时间及同塘传感器数据。</li><li>人工复核：适用标准条款、检测口径及处置记录。</li></ol><p>当前为知识资料浏览，尚未读取上述现场证据进行营养分析。</p><footer>传感器不能直接检测饲料营养或替代饲料安全检验。缺少本塘证据时不输出合格结论，不调度投喂设备。</footer></aside></div>
  </div>
}

export default function AquaticFeedKnowledge({ stationName, appearance = 'light' }: { stationName: string; appearance?: 'light' | 'dark' }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const opener = useRef<HTMLButtonElement>(null)
  const [opened, setOpened] = useState(false)
  return <section className="kb-entry" aria-label="水产饲料营养知识库入口"><strong>查标准、看营养、核对投喂证据</strong><p>{catalog.species.length} 种鱼的国标目录 · 国际规范 · 营养研究</p><div className="kb-entry-actions"><button type="button" ref={opener} onClick={() => { setOpened(true); dialog.current?.showModal() }}>打开饲料营养知识库</button></div><p className="kb-entry-note">当前仅供查阅，现场分析参考规则未启用。</p>{createPortal(<dialog ref={dialog} className={'kb-dialog' + (appearance === 'dark' ? ' kb-dark' : '')} aria-label={catalog.title} onClose={() => { setOpened(false); opener.current?.focus() }}><header className="kb-dialog-header"><strong>华海农科 · 水产饲料营养知识库</strong><button type="button" onClick={() => dialog.current?.close()}>返回指挥大屏</button></header>{opened && <FeedKnowledgeWorkspace stationName={stationName}/>}</dialog>, document.body)}</section>
}
