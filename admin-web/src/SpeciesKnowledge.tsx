import { useState } from 'react'
import { DrugSummary, PathogenImages, entryThumb, type WithImages } from './PathogenDrugGuide'
import {
  bannedRanges, cropEntries, cropSource, cropSpeciesInfo, speciesOptions, tilapiaCatalog, tilapiaEntries, tilapiaSource,
  type CropEntry, type KnowledgeSource, type SpeciesOption,
} from './speciesKnowledgeData'

// 大屏品种切换 + 作物档案 + 罗非鱼档案。作物药只显示药名、类型、登记作物、防治对象，
// 用量、施药方法、安全间隔期、次数、备注一律不渲染；药的常显提醒 warning 显示在药名下。

const groups = [['AQUATIC', '水产'], ['CROP', '种植']] as const
// 只有一个品种可选时不显示切换条（真实资料为空时页面与原来一致）
export function SpeciesSwitch({value, onChange, options = speciesOptions}: {value: string; onChange: (key: string) => void; options?: SpeciesOption[]}) {
  if (options.length <= 1) return null
  return <div className="kb-species" role="group" aria-label="品种">
    {groups.map(([group, label]) => {
      const items = options.filter(o => o.group === group)
      return items.length > 0 && <div className="kb-species-group" key={group}><span aria-hidden="true">{label}</span>
        {items.map(o => <button type="button" key={o.key} aria-pressed={value === o.key} onClick={() => onChange(o.key)}>{o.name}</button>)}</div>
    })}
  </div>
}

function SourceList({ids, find}: {ids: string[]; find: (id: string) => KnowledgeSource | undefined}) {
  const items = [...new Set(ids)].flatMap(id => find(id) ?? [])
  return <ul className="kb-sources">{items.map(s => <li key={s.id}>{s.url ? <a href={s.url} target="_blank" rel="noopener noreferrer">{s.title}</a> : <span>{s.title}</span>}{(s.locator || s.status) && <small>{[s.locator, s.status].filter(Boolean).join(' · ')}</small>}</li>)}</ul>
}

const cropCategories: Record<string, string> = {FUNGUS: '真菌', OOMYCETE: '卵菌', BACTERIA: '细菌', VIRUS: '病毒', NEMATODE: '线虫', OTHER: '其他病原', INSECT: '昆虫', MITE: '螨类'}
const cropKinds: Record<string, string> = {DISEASE: '病害', PEST: '虫害'}
const cropDrugTypes: Record<string, string> = {CHEMICAL: '化学', BIOLOGICAL: '生物', BOTANICAL: '植物源', MINERAL: '矿物源'}
const thumbOf = (entry: WithImages) => (thumb => thumb ? <img className="kb-media-index" src={thumb} alt=""/> : <i className="kb-media-index" aria-hidden="true"/>)(entryThumb(entry))

function CropDrugs({entry, guide}: {entry: CropEntry; guide: NonNullable<ReturnType<typeof cropSpeciesInfo>>['guide']}) {
  const t = entry.treatment, ranges = bannedRanges(guide.banned)
  return <section className="kb-drug" aria-label="登记药物参考">
    <h4>登记药物</h4>
    {t.drugs.length > 0
      ? <ul className="kb-drug-list kb-crop-drugs" aria-label="登记药物">{t.drugs.map(d => <li key={d.name}><span>{d.name}</span><small>{cropDrugTypes[d.type] ?? '农药'}</small>{d.warning && <em className="kb-drug-warning" role="note">{d.warning}</em>}<em className="kb-drug-applies">登记作物：{d.registered_crop}</em><em className="kb-drug-applies">防治对象：{d.target}</em>{d.group_basis && <em className="kb-drug-applies kb-drug-group">按大类登记：{d.group_basis}</em>}</li>)}</ul>
      : <><p className="kb-drug-status">未查到登记药物</p>{t.summary && <p>{t.summary}</p>}</>}
    <details className="kb-drug-banned-box"><summary>禁限用清单（{guide.banned.length} 项，点开查看）</summary>
      <ul className="kb-drug-banned">{guide.banned.filter(b => b.scope === 'ALL').map(b => <li key={b.name}>{b.name}</li>)}</ul>
      {ranges.length > 0 && <ul className="kb-drug-banned-scoped" aria-label="限定范围禁用">{ranges.map(([range, names]) => <li key={range}><strong>{names.join('、')}</strong><span>{range}</span></li>)}</ul>}
      {guide.edition && <small className="kb-drug-meta">{guide.edition}</small>}
    </details>
    {guide.reviewed_on && <small className="kb-drug-meta">核对日期 {guide.reviewed_on}</small>}
  </section>
}

export function CropArchive({speciesKey}: {speciesKey: string}) {
  const [kind, setKind] = useState('all'), [query, setQuery] = useState(''), [selectedId, setSelectedId] = useState('')
  const info = cropSpeciesInfo(speciesKey)
  if (!info) return <p role="status">该品种资料暂不可用。</p>
  const q = query.trim().toLowerCase()
  const entries = cropEntries(speciesKey).filter(e => (kind === 'all' || e.kind === kind) && `${e.name} ${(e.aliases ?? []).join(' ')} ${e.latin} ${e.signs}`.toLowerCase().includes(q))
  const selected = entries.find(e => e.id === selectedId) ?? entries[0]
  const basis = selected ? [...selected.sources, ...selected.treatment.basis, ...selected.treatment.drugs.flatMap(d => d.basis), ...(selected.quarantine?.basis ?? []), ...info.guide.banned.flatMap(b => b.basis)] : []
  return <>
    <div className="kb-search"><label>查找病虫害<input type="search" placeholder="输入名称、别名、学名或症状" value={query} onChange={e => setQuery(e.target.value)}/></label>
      <div className="kb-kind-filter" role="group" aria-label="病虫害分类">{[['all', '全部'], ['DISEASE', '病害'], ['PEST', '虫害']].map(([id, label]) => <button type="button" key={id} aria-pressed={kind === id} onClick={() => setKind(id)}>{label}</button>)}</div></div>
    <div className="kb-browser"><nav className="kb-index" aria-label="病虫害目录"><p>{entries.length} 个病虫害档案</p>{entries.map(e => <button type="button" key={e.id} aria-pressed={selected?.id === e.id} onClick={() => setSelectedId(e.id)}>{thumbOf(e)}<span>{e.name}</span><small>{cropKinds[e.kind] ?? e.kind} · {cropCategories[e.category] ?? e.category}</small></button>)}{!entries.length && <p role="status">没有匹配条目，请更换关键词或分类。</p>}</nav>
      {selected && <article className="kb-dossier"><header><span className={'kb-category' + (selected.kind === 'PEST' ? ' pest' : '')}>{cropKinds[selected.kind] ?? selected.kind} · {cropCategories[selected.category] ?? selected.category}</span><h3>{selected.name}</h3><p>{[info.species.name, selected.latin].filter(Boolean).join(' · ')}</p></header>
        <PathogenImages key={speciesKey + ':' + selected.id} entry={selected}/>
        <dl><dt>别名与学名</dt><dd>{[...(selected.aliases ?? []), selected.latin].filter(Boolean).join('、')}</dd><dt>为害部位</dt><dd>{selected.parts}</dd><dt>常发时期</dt><dd>{selected.period}</dd><dt>发生条件</dt><dd>{selected.conditions.join('、')}</dd><dt>症状</dt><dd>{selected.signs}</dd><dt>怎么确认</dt><dd>{selected.confirmation}</dd></dl>
        <h4>防治措施</h4><ol>{selected.actions.map(a => <li key={a}>{a}</li>)}</ol>
        {selected.quarantine && <aside className="kb-caution kb-quarantine"><strong>检疫提示</strong><p>{selected.quarantine.text}</p></aside>}
        <CropDrugs entry={selected} guide={info.guide}/>
        <h4>依据</h4><SourceList ids={basis} find={cropSource}/>
        <p className="kb-drug-disclaimer">{info.guide.disclaimer}</p>
      </article>}</div>
  </>
}

const tilapiaNames = () => Object.fromEntries(tilapiaCatalog.categories.map(c => [c.id, c.name]))
export function TilapiaArchive() {
  const [category, setCategory] = useState('all'), [query, setQuery] = useState(''), [selectedId, setSelectedId] = useState('')
  const names = tilapiaNames(), q = query.trim().toLowerCase()
  const entries = tilapiaEntries().filter(e => (category === 'all' || e.category === category) && `${e.name} ${e.latin} ${e.hosts} ${e.signs}`.toLowerCase().includes(q))
  const selected = entries.find(e => e.id === selectedId) ?? entries[0]
  return <>
    <div className="kb-search"><label>查找病原<input type="search" placeholder="输入名称、学名、症状或宿主" value={query} onChange={e => setQuery(e.target.value)}/></label><label>类别<select value={category} onChange={e => setCategory(e.target.value)}><option value="all">全部类别</option>{tilapiaCatalog.categories.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label></div>
    <div className="kb-browser"><nav className="kb-index" aria-label="罗非鱼病害目录"><p>{entries.length} 个罗非鱼病害档案</p>{entries.map(e => <button type="button" key={e.id} aria-pressed={selected?.id === e.id} onClick={() => setSelectedId(e.id)}>{thumbOf(e)}<span>{e.name}</span><small>{names[e.category] ?? e.category} · {e.latin}</small></button>)}{!entries.length && <p role="status">没有匹配条目，请更换关键词或类别。</p>}</nav>
      {selected && <article className="kb-dossier"><header><span className={'kb-category ' + selected.category}>{names[selected.category] ?? selected.category}</span><h3>{selected.name}</h3><p>{selected.latin}</p></header>
        <PathogenImages key={selected.id} entry={selected}/>
        <dl><dt>适用宿主／场景</dt><dd>{selected.hosts}</dd><dt>需要观察</dt><dd>{selected.signs}</dd><dt>如何核实</dt><dd>{selected.confirmation}</dd></dl>
        {selected.tilapia_note && <aside className="kb-caution"><strong>罗非鱼养殖提示</strong><p>{selected.tilapia_note}</p></aside>}
        {selected.reportable && <aside className="kb-caution kb-reportable"><strong>疫病上报提示</strong><p>{selected.reportable.text}</p></aside>}
        <h4>核查与处置</h4><ol>{selected.actions.map(a => <li key={a}>{a}</li>)}</ol>
        <DrugSummary entry={selected} findSource={tilapiaSource}/>
        <h4>依据与审核状态</h4><SourceList ids={[...selected.sources, ...selected.treatment.basis, ...(selected.reportable?.basis ?? [])]} find={tilapiaSource}/>
      </article>}</div>
  </>
}
