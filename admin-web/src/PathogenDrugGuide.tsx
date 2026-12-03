import { useState } from 'react'
import catalog from '../../src/huahai_iot_admin/data/pathogen_knowledge.json'
import { mediaUrl } from './pathogenMedia'

// 大屏只给领导和客户看：图片、药名、禁用清单、依据和免责声明。
// 剂量、疗程、休药期、不适用对象、备注一律不在这里渲染。
export type PathogenImage = {file: string; thumb: string; kind: string; caption: string; credit: string; license: string; source_url: string}
export type PathogenDrug = {name: string; type: string; prescription: boolean; applies_to: string; basis: string[]}
export type PathogenEntry = {
  images: PathogenImage[]
  treatment: {status: string; summary: string; drugs: PathogenDrug[]; prevention: string[]; basis: string[]}
}

const kinds: Record<string, string> = {MICROSCOPE: '显微照片', SYMPTOM: '症状照片', EM: '电镜照片', PEST: '虫体照片', FIELD: '田间照片'}
const types: Record<string, string> = {VACCINE: '疫苗', TCM: '中药', CHEMICAL: '化学药', DISINFECTANT: '消毒药'}

export type WithImages = {images: PathogenImage[]}

export function entryThumb(entry: WithImages) {
  const image = entry.images.find(i => mediaUrl(i.thumb))
  return image ? mediaUrl(image.thumb) : undefined
}

export function PathogenImages({entry}: {entry: WithImages}) {
  const images = entry.images.filter(i => mediaUrl(i.file))
  const [index, setIndex] = useState(0)
  const image = images[Math.min(index, images.length - 1)]
  if (!image) return <figure className="kb-media kb-media-empty"><div className="kb-media-placeholder">图片待补</div></figure>
  return <figure className="kb-media">
    <img className="kb-media-main" src={mediaUrl(image.file)} alt={image.caption} loading="lazy"/>
    <figcaption><span className="kb-media-kind">{image.credit ? kinds[image.kind] ?? '照片' : (kinds[image.kind] ?? '').replace('照片', '') || '图片'}</span>{image.caption}
      {image.credit && <small>图片：{image.credit} · 授权 {image.license} · <a href={image.source_url} target="_blank" rel="noopener noreferrer">原图出处</a></small>}
    </figcaption>
    {images.length > 1 && <div className="kb-media-thumbs" role="group" aria-label="切换图片">{images.map((i, n) => <button type="button" key={i.file} aria-pressed={i === image} aria-label={`第 ${n + 1} 张：${i.caption}`} onClick={() => setIndex(n)}><img src={mediaUrl(i.thumb) ?? mediaUrl(i.file)} alt=""/></button>)}</div>}
  </figure>
}

type SourceLookup = (id: string) => {title: string} | undefined
const pathogenSource: SourceLookup = id => catalog.sources.find(s => s.id === id)

function sourceTitles(ids: string[], find: SourceLookup) {
  return [...new Set(ids)].map(id => find(id)?.title).filter((t): t is string => Boolean(t))
}

// findSource：品种档案（如罗非鱼）有自己的出处表时传入，默认查病原库
export function DrugSummary({entry, findSource = pathogenSource}: {entry: PathogenEntry; findSource?: SourceLookup}) {
  const t = entry.treatment, guide = catalog.drug_guide
  const kinds = [t.drugs.some(d => d.type === 'VACCINE') && '疫苗', t.drugs.some(d => d.type === 'TCM') && '中药'].filter(Boolean)
  const label = t.status === 'VACCINE_PREVENTION' && kinds.length ? `国家批准${kinds.join('与')}` : '国家批准可用'
  // 用药依据与禁用依据合并成一个列表，避免和档案原有“依据与审核状态”出现两个相邻的“依据”标题
  const basis = sourceTitles([...t.basis, ...guide.banned.flatMap(b => b.basis)], findSource)
  return <section className="kb-drug" aria-label="国标用药参考">
    <h4>国标用药参考</h4>
    {t.status === 'NO_APPROVED_DRUG' ? <p className="kb-drug-status">目前没有国家批准的针对性药物</p>
      : t.status === 'NOT_IN_FISH' ? <p className="kb-drug-status">{t.summary}</p>
      : <>{t.drugs.length > 0 ? <><h5>{label}</h5><ul className="kb-drug-list">{t.drugs.map(d => <li key={d.name}><span>{d.name}</span><small>{types[d.type] ?? '兽药'}</small>{d.prescription && <b className="kb-drug-rx">处方药</b>}{d.applies_to && <em className="kb-drug-applies">适用：{d.applies_to}</em>}</li>)}</ul></> : <p className="kb-drug-status">{t.summary}</p>}</>}
    {t.prevention.length > 0 && <><h5>预防与管理</h5><ul className="kb-drug-notes">{t.prevention.map(p => <li key={p}>{p}</li>)}</ul></>}
    <details className="kb-drug-banned-box"><summary>禁止使用（{guide.banned.length} 项，点开查看）</summary>
      <ul className="kb-drug-banned">{guide.banned.map(b => <li key={b.name}>{b.name}</li>)}</ul>
    </details>
    {basis.length > 0 && <><h5>用药与禁用依据</h5><ul className="kb-drug-basis">{basis.map(title => <li key={title}>{title}</li>)}</ul></>}
    <small className="kb-drug-meta">对照 {guide.mingbaizhi_edition} · 核对日期 {guide.reviewed_on}</small>
    <p className="kb-drug-disclaimer">{guide.disclaimer}</p>
  </section>
}
