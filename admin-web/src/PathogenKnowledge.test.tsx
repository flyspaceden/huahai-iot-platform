import catalog from '../../src/huahai_iot_admin/data/pathogen_knowledge.json'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { expect, it } from 'vitest'
import PathogenKnowledge, { KnowledgeWorkspace, type KnowledgeAssessment } from './PathogenKnowledge'
import { knowledgeDemo } from './KnowledgeDemo'
const assessment: KnowledgeAssessment = {
 knowledge_version:catalog.version,status:'review',summary:'发现待复核的环境风险线索',mode:'ENVIRONMENT_REFERENCE',evaluation_mode:'ON_REFRESH',checked_at:new Date().toISOString(),gaps:['尚未绑定养殖品种','标定待核验'],actions:['人工复测水样'],findings:[{id:'p1',kind:'pathogen',title:'候选条件命中',point_id:'a',point_name:'测试测点',pathogen_ids:['ich'],review_status:'REVIEW_REQUIRED',sources:['user-water'],detail:'仅供排查，不表示感染',evidence:[{key:'do',label:'溶解氧',value:3,unit:'mg/L',observed_at:new Date().toISOString(),quality:'SUSPECT',calibration_state:'UNVERIFIED',channel_id:'c',point_id:'a'}]}]
}
it('只读观测未提供环境评价时展示知识入口，不承诺等待自动分析',()=>{
 render(<PathogenKnowledge stationId="station" stationName="测试基地" snapshot={null} error="" deviceSource onRefresh={()=>{}}/>)
 expect(screen.getByText('浏览病原知识与风险依据')).toBeVisible()
 expect(screen.queryByText('等待当前基地有效环境分析')).not.toBeInTheDocument()
 expect(screen.getByRole('button',{name:'打开知识库'})).toBeEnabled()
 expect(screen.getByRole('button',{name:'独立模拟演示'})).toBeEnabled()
})
it('searches and filters structural pathogen entries and exposes limitations',()=>{
 render(<KnowledgeWorkspace stationName="测试基地"/>)
 fireEvent.change(screen.getByLabelText('类别'),{target:{value:'virus'}})
 expect(screen.getByText('4 个病原档案')).toBeInTheDocument()
 fireEvent.change(screen.getByRole('searchbox'),{target:{value:'IHNV'}})
 expect(screen.getByText('1 个病原档案')).toBeInTheDocument()
 expect(screen.getByText(/不能套用细菌或其他病毒高温规则/)).toBeInTheDocument()
 fireEvent.change(screen.getByRole('searchbox'),{target:{value:'unknownxxxx'}})
 expect(screen.getByText(/没有匹配条目/)).toBeInTheDocument()
})
it('opens source corrections and separate water sediment and food scope',()=>{
 render(<KnowledgeWorkspace stationName="测试基地"/>)
 fireEvent.click(screen.getByRole('button',{name:'水质与底泥指标'}))
 expect(screen.getByRole('heading',{name:'总氨氮'})).toBeInTheDocument()
 expect(screen.getByText(/EC不是盐度/)).toBeInTheDocument()
 fireEvent.click(screen.getByRole('button',{name:'来源与纠错'}))
 expect(screen.getByText(/编号、年份与名称不匹配/)).toBeInTheDocument()
 expect(screen.getByText(/17 条原文/)).toBeInTheDocument()
})
it('links observed evidence to a pathogen dossier without implying diagnosis',()=>{
 render(<KnowledgeWorkspace stationName="测试基地" assessment={assessment} deviceSource/>)
 expect(screen.getByText('候选条件命中')).toBeInTheDocument()
 fireEvent.click(within(screen.getByLabelText('相关病原排查目录')).getByRole('button',{name:'小瓜虫'}))
 expect(screen.getByRole('heading',{name:'小瓜虫'})).toBeInTheDocument()
 expect(screen.getByText(/尚无离线持续通知/)).toBeInTheDocument()
})
it.each([{error:'网络中断',deviceSource:true},{error:'',deviceSource:false}])('hides cached findings when unavailable or not device data (%s)',props=>{
 render(<KnowledgeWorkspace stationName="测试基地" assessment={assessment} {...props}/>)
 expect(screen.queryByText('候选条件命中')).not.toBeInTheDocument()
})
it('rejects an incompatible assessment version',()=>{
 render(<KnowledgeWorkspace stationName="测试基地" assessment={{...assessment,knowledge_version:'old'}} deviceSource/>)
 expect(screen.getByRole('alert')).toHaveTextContent('版本不一致')
 expect(screen.queryByText('候选条件命中')).not.toBeInTheDocument()
})
it('expires an old assessment rather than displaying old risk findings',()=>{
 render(<KnowledgeWorkspace stationName="测试基地" assessment={{...assessment,checked_at:'2020-01-01T00:00:00Z'}} deviceSource/>)
 expect(screen.getByRole('alert')).toHaveTextContent('分析已过期')
 expect(screen.queryByText('候选条件命中')).not.toBeInTheDocument()
})
it('shows nitrogen knowledge and draft warning rules without equipment selection',()=>{
 render(<KnowledgeWorkspace stationName="测试基地"/>)
 fireEvent.click(screen.getByRole('button',{name:'氨氮与氮循环'}))
 expect(screen.getByRole('heading',{name:'土塘氮循环与诱因排查'})).toBeInTheDocument()
 const table=screen.getByRole('table',{name:'附录A2摘录：NH3为0.020mg/L时对应的总氨参考浓度'})
 expect(within(table).getByRole('row',{name:'30℃ 2.5 0.81 0.27 0.099 0.045'})).toBeInTheDocument()
 expect(screen.getByRole('heading',{name:'后续现场风险预警参考规则'})).toBeInTheDocument()
 expect(screen.getByText(/全部为待审核草案，尚未启用/)).toBeInTheDocument()
 expect(screen.queryByRole('heading',{name:'氨氮传感器量程与计量能力'})).not.toBeInTheDocument()
 expect(screen.queryByText(/RS-NHN/)).not.toBeInTheDocument()
 expect(screen.getByText(/不写入真实采样、病例或检测报告/)).toBeInTheDocument()
 fireEvent.click(screen.getByRole('button',{name:'来源与纠错'}))
 expect(screen.getAllByText('表格_20261012.csv').length).toBeGreaterThan(0)
 expect(screen.getAllByText('表格_20261012 (1).csv').length).toBeGreaterThan(0)
})

it('finds marine velvet under parasites without promoting an image or temperature to a diagnosis',()=>{
 render(<KnowledgeWorkspace stationName="测试海水基地"/>)
 expect(screen.getByText('21 个病原档案')).toBeInTheDocument()
 fireEvent.change(screen.getByLabelText('类别'),{target:{value:'parasite'}})
 expect(screen.getByText('9 个病原档案')).toBeInTheDocument()
 fireEvent.change(screen.getByRole('searchbox'),{target:{value:'海水天鹅绒病'}})
 const title='眼点淀粉卵甲藻（淀粉卵涡鞭虫／海水天鹅绒病）'
 expect(screen.getByRole('heading',{name:title})).toBeInTheDocument()
 expect(screen.getByText(/属于寄生性甲藻，不是病毒/)).toBeInTheDocument()
 expect(screen.getByText(/蓝色、大小或单幅视频截图均不足以定种/)).toBeInTheDocument()
 expect(screen.getByText(/未建立或启用温区／月份预警/)).toBeInTheDocument()
 expect(screen.queryByText('原材料候选温区')).not.toBeInTheDocument()
 fireEvent.change(screen.getByRole('searchbox'),{target:{value:'amyloodinium ocellatum'}})
 expect(screen.getByRole('heading',{name:title})).toBeInTheDocument()
 fireEvent.change(screen.getByLabelText('类别'),{target:{value:'virus'}})
 expect(screen.queryByRole('heading',{name:title})).not.toBeInTheDocument()
 expect(screen.getByText(/没有匹配条目/)).toBeInTheDocument()
})

it('keeps Amyloodinium knowledge traceable and out of automatic rules and freshwater demo findings',()=>{
 const entry=catalog.entries.find(e=>e.id==='amyloodinium')!
 expect(entry.category).toBe('parasite')
 expect(entry.temperature).toBeNull()
 expect(entry.sources).toHaveLength(7)
 expect(entry.sources.every(id=>catalog.sources.some(s=>s.id===id))).toBe(true)
 const user=catalog.sources.find(s=>s.id==='user-amylo-20261017')!
 expect(user.sha256).toMatch(/^[a-f0-9]{64}$/)
 expect(user.status).toContain('非病原检出')
 expect(user.status).toContain('漳州')
 expect(JSON.stringify(catalog.reference_rules)).not.toContain('amyloodinium')
 for(const scenario of knowledgeDemo)for(const step of scenario.steps){
  expect(step.assessment.knowledge_version).toBe(catalog.version)
  expect(step.assessment.findings.every(f=>!f.pathogen_ids.includes('amyloodinium'))).toBe(true)
 }
 expect([entry.caution,...entry.actions].join(' ')).not.toMatch(/\d+(?:\.\d+)?\s*(?:mg\/L|ppm|毫克\/升)/)
})
