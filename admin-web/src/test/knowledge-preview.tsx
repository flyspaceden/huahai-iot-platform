// Local QA only; not included in the production build.
import {createRoot} from 'react-dom/client'
import {useState} from 'react'
import {KnowledgeWorkspace, type KnowledgeAssessment} from '../PathogenKnowledge'
import {HarvestReportPreview, type HarvestReport} from '../HarvestReport'
import fixture from './fixtures/harvest-report.json'
if (!import.meta.env.DEV || !['localhost','127.0.0.1'].includes(location.hostname)) throw new Error('Local QA only')
function Preview(){
 const [report,setReport]=useState(false)
 const now=new Date().toISOString()
 const assessment={...fixture.environment_appendix.assessment,checked_at:now,findings:fixture.environment_appendix.assessment.findings.map(f=>({...f,evidence:f.evidence.map(e=>({...e,observed_at:now}))}))} as KnowledgeAssessment
 return <><p style={{padding:12,background:'#fff1d6',color:'#644810',margin:0}}>本地功能验收 · 全部读数与批次为测试夹具 · 不代表任何真实基地</p><main className="kb-dialog" style={{position:'static',margin:'16px auto',width:'96%',height:'auto',maxHeight:'none'}}><header className="kb-dialog-header"><strong>华海知识库与报告预览</strong><button onClick={()=>setReport(!report)}>{report?'查看知识库':'查看报告样式'}</button></header>{report?<div className="kb-workspace"><HarvestReportPreview report={fixture as HarvestReport}/></div>:<KnowledgeWorkspace stationName="本地演示基地" assessment={assessment} deviceSource/>}</main></>
}
createRoot(document.getElementById('root')!).render(<Preview/> )
