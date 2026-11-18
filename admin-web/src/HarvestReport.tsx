import {abbreviateIdentifier} from './identifierText'
import Identifier from './Identifier'
import { uiError } from './uiError'
import { useEffect, useState } from 'react'
import { adminApi } from './api'
import type { KnowledgeAssessment } from './PathogenKnowledge'
export type HarvestReport = {
 schema_version: 1; report_kind: 'HARVEST_DRAFT'; generated_at: string; station_id: string; station_name: string;
 batch_id: string; batch_code: string; commodity: string; batch_status: string; planned_started_at: string | null;
 knowledge_version: string; evidence_hash: string; market_basis: string; conclusion_code: string; conclusion: string;
 process_conclusion: string; product_conclusion: string; can_finalize: false;
 requirements: {id: string; title: string; required: string; status: string}[];
 standards: {number: string; name: string; scope: string; note: string; url: string; review_status: string}[];
 inspections: {inspection_id: string; item: string; revision: number; status: string; source_type: string; payload_hash: string; finalized_at: string | null; cancelled: boolean; superseded: boolean}[];
 environment_appendix: {scope: string; checked_at: string; assessment?: KnowledgeAssessment;
  readings: {key: string; label: string; unit: string; value: number | null; observed_at: string | null; quality: string; calibration_state: string; point_name?: string}[]};
 limitations: string[];
}
type Envelope = {station_id: string; batches: {batch_id: string; batch_code: string; commodity: string; status: string}[]; report: HarvestReport | null}
import { reportHtml } from './harvestReportExport'
export { reportHtml } from './harvestReportExport'
export function HarvestReportPreview({report}: {report: HarvestReport}) {
 const download = () => {const blob = new Blob([reportHtml(report)], {type:'text/html;charset=utf-8'}); const url = URL.createObjectURL(blob); const a = document.createElement('a'); a.href=url; a.download='出栏报告草稿-'+report.batch_code.replace(/[^\w\u4e00-\u9fff-]/g,'_')+'.html'; document.body.appendChild(a); a.click(); a.remove(); setTimeout(()=>URL.revokeObjectURL(url),1000)}
 return <section className="kb-report"><header><h3><Identifier value={String(report.batch_code??'—')}/> · 出栏全流程报告草稿</h3><p>品种：{report.commodity} · 基地：{report.station_name}</p></header><p className="kb-caution"><strong>{report.conclusion}</strong></p><p>{report.process_conclusion}</p><p>{report.product_conclusion}</p><button type="button" className="kb-refresh" onClick={download}>下载报告草稿（可打印为PDF）</button><h4>生产流程与证据完整性</h4>{report.requirements.map(r=><article key={r.id}><strong>{r.title}</strong><small>{r.status}</small><p>{r.required}</p></article>)}<h4>国家标准基线</h4>{report.standards.map(s=><article key={s.number}><a href={s.url} target="_blank" rel="noopener noreferrer">{s.number} {s.name}</a><p>{s.scope}。{s.note}</p><small>{s.review_status}</small></article>)}<h4>已有检测记录</h4>{report.inspections.length?report.inspections.map(i=><p key={i.inspection_id}>{i.item} · {i.status} · 第{i.revision}版{i.cancelled?' · 已取消':i.superseded?' · 已被替代':''}</p>):<p>暂无本批次检测记录。</p>}<h4>生成与审核</h4><p>生成时间：{report.generated_at}。正式定稿尚未开放；补齐全周期归档、标准审核、用药及检测证据后再申请出具。</p><ul>{report.limitations.map(l=><li key={l}>{l}</li>)}</ul></section>
}
export default function HarvestReportPanel({stationId, deviceSource}: {stationId?: string; deviceSource: boolean}) {
 const [data,setData]=useState<Envelope|null>(null),[batch,setBatch]=useState(''),[error,setError]=useState(''),[loading,setLoading]=useState(false)
 useEffect(()=>{let active=true;setData(null);setError('');if(!stationId||!deviceSource||adminApi.mode!=='api')return;setLoading(true)
 const path='/water-monitor/'+encodeURIComponent(stationId)+'/harvest-report'+(batch?'?batch_id='+encodeURIComponent(batch):'')
 void adminApi.read<Envelope>(path).then(v=>{if(!v||v.station_id!==stationId||!Array.isArray(v.batches)||v.report&&(v.report.station_id!==stationId||v.report.batch_id!==batch||v.report.report_kind!=='HARVEST_DRAFT'||v.report.can_finalize!==false))throw new Error('报告来源或批次不匹配');if(active)setData(v)}).catch(e=>{if(active)setError(uiError(e, '报告证据读取失败'))}).finally(()=>{if(active)setLoading(false)})
 return()=>{active=false}
 },[stationId,deviceSource,batch])
 return <div className="kb-report-panel"><h3>从投苗到出栏，每个结论都有依据</h3><p>默认以中国国家标准为基线，按本基地真实批次整理报告。环境监测、病害风险和产品检验分别评价。</p>{!deviceSource?<p className="kb-caution">当前为演示或未选择真实设备基地；不生成真实出栏报告。</p>:<><label>选择养殖批次<select value={batch} onChange={e=>setBatch(e.target.value)}><option value="">请选择本基地批次</option>{data?.batches.map(b=><option key={b.batch_id} value={b.batch_id}>{abbreviateIdentifier(String(b.batch_code??'—'))} · {b.commodity}</option>)}</select></label>{loading&&<p role="status">正在读取批次证据…</p>}{error&&<p role="alert">{error}；不能以缺失数据生成合格结论。</p>}{!loading&&!error&&data&&!data.batches.length&&<p>本基地尚无真实养殖批次，请先在后台建立批次档案。</p>}{data?.report&&data.report.batch_id===batch&&!error&&<HarvestReportPreview report={data.report}/>}</>}<h4>正式报告结论规则</h4><ul><li>证据不足、未核验或缺测：待补齐，不写合格。</li><li>存在适用项目未通过：标明项目、依据与处置记录。</li><li>适用项目证据齐全并全部满足，经责任主体审核后，限定范围写明符合所列标准。</li></ul></div>
}
