import catalog from '../../src/huahai_iot_admin/data/pathogen_knowledge.json'
import { fireEvent, render, screen, within, act, cleanup } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import PathogenKnowledge, { KnowledgeWorkspace } from './PathogenKnowledge'
import { knowledgeDemo } from './KnowledgeDemo'
import { adminApi } from './api'
vi.mock('./api', () => ({adminApi:{mode:'api', read:vi.fn(), mutate:vi.fn()}}))
afterEach(()=>{cleanup();vi.useRealTimers();vi.clearAllMocks()})
it('opens four versioned, isolated demo scenarios from the production knowledge component',()=>{
 render(<KnowledgeWorkspace stationName="真实基地甲" initialView="demo"/>)
 expect(screen.getByText('DEMO · 模拟数据')).toBeInTheDocument()
 expect(screen.getByText(/不代表“真实基地甲”现场情况/)).toBeInTheDocument()
 expect(within(screen.getByLabelText('演示场景')).getAllByRole('button')).toHaveLength(4)
 expect(screen.getByRole('img',{name:'模拟溶氧变化曲线'})).toBeInTheDocument()
 fireEvent.click(screen.getByRole('button',{name:'暖水与细菌排查'}))
 expect(screen.getByRole('button',{name:'查看嗜水气单胞菌'})).toBeInTheDocument()
 fireEvent.click(screen.getByRole('button',{name:'查看嗜水气单胞菌'}))
 expect(screen.getByRole('heading',{name:'嗜水气单胞菌'})).toBeInTheDocument()
 expect(screen.getByText('DEMO · 模拟数据')).toBeInTheDocument()
 expect(adminApi.read).not.toHaveBeenCalled();expect(adminApi.mutate).not.toHaveBeenCalled()
})
it('handles missing and recovery without claiming no infection and never opens a report',()=>{
 render(<KnowledgeWorkspace stationName="真实基地甲" initialView="demo"/>)
 fireEvent.click(screen.getByRole('button',{name:'数据不足'}))
 expect(screen.getByText(/模拟水温缺测/)).toBeInTheDocument()
 expect(screen.queryByLabelText('相关病原排查目录')).not.toBeInTheDocument()
 fireEvent.click(screen.getByRole('button',{name:'恢复观察'}))
 expect(screen.getByText(/不代表没有病原或感染风险/)).toBeInTheDocument()
 expect(screen.queryByRole('button',{name:'出栏全流程报告'})).not.toBeInTheDocument()
 fireEvent.click(screen.getByRole('button',{name:'退出演示，查看当前基地'}))
 expect(screen.queryByText('DEMO · 模拟数据')).not.toBeInTheDocument()
 expect(screen.getByRole('heading',{name:'真实基地甲'})).toBeInTheDocument()
 expect(screen.queryByText('演示土塘C')).not.toBeInTheDocument()
})
it('replays frames and stops on last frame without mutating real data',()=>{
 vi.useFakeTimers()
 render(<KnowledgeWorkspace stationName="甲" initialView="demo"/>)
 fireEvent.click(screen.getByRole('button',{name:'播放变化过程'}))
 expect(screen.getByText('第 0 分钟')).toBeInTheDocument()
 act(()=>vi.advanceTimersByTime(1600))
 expect(screen.getByText('第 1 分钟')).toBeInTheDocument()
 act(()=>vi.advanceTimersByTime(8000))
 expect(screen.getByText('第 5 分钟')).toBeInTheDocument()
 expect(screen.getByRole('button',{name:'重新播放'})).toBeInTheDocument()
 expect(adminApi.mutate).not.toHaveBeenCalled()
})
it('provides visible knowledge and demo buttons on the screen card',()=>{
 const showModal=vi.fn(function(this:HTMLDialogElement){this.setAttribute('open','')})
 vi.stubGlobal('HTMLDialogElement',window.HTMLDialogElement)
 HTMLDialogElement.prototype.showModal=showModal
 render(<PathogenKnowledge stationName="甲" snapshot={null} error="" deviceSource={false} onRefresh={()=>{}}/>)
 expect(screen.getByRole('button',{name:'打开知识库'})).toBeInTheDocument()
 expect(screen.queryByText('DEMO 场景预告 · 模拟读数')).not.toBeInTheDocument()
 expect(screen.queryByText('3.5 mg/L')).not.toBeInTheDocument()
 expect(screen.queryByText('20℃')).not.toBeInTheDocument()
 fireEvent.click(screen.getByRole('button',{name:'独立模拟演示'}))
 expect(showModal).toHaveBeenCalledOnce()
 expect(screen.getByLabelText('知识库数据演示')).toBeInTheDocument()
})
it('contains no live station ids or infection probability in demo assessments',()=>{
 expect(knowledgeDemo).toHaveLength(4)
 for(const scenario of knowledgeDemo)for(const step of scenario.steps){
  expect(JSON.stringify(step.assessment)).not.toMatch(/probability|infection_probability/)
  expect(step.assessment.findings.every(f=>f.point_id.startsWith('demo-'))).toBe(true)
 }
})
it('resumes a paused replay from the same frame',()=>{
 vi.useFakeTimers()
 render(<KnowledgeWorkspace stationName="甲" initialView="demo"/>)
 fireEvent.click(screen.getByRole('button',{name:'播放变化过程'}))
 act(()=>vi.advanceTimersByTime(3200))
 fireEvent.click(screen.getByRole('button',{name:'暂停回放'}))
 expect(screen.getByText('第 2 分钟')).toBeInTheDocument()
 fireEvent.click(screen.getByRole('button',{name:'播放变化过程'}))
 expect(screen.getByText('第 2 分钟')).toBeInTheDocument()
 act(()=>vi.advanceTimersByTime(1600))
 expect(screen.getByText('第 3 分钟')).toBeInTheDocument()
})
it('expires the screen summary when evidence expires before the evaluation timestamp',()=>{
 vi.useFakeTimers()
 const at=new Date().toISOString(),old=new Date(Date.now()-119000).toISOString()
 const snapshot={knowledge_assessment:{knowledge_version:catalog.version,mode:'ENVIRONMENT_REFERENCE',checked_at:at,summary:'旧风险摘要',findings:[{evidence:[{observed_at:old}]}]}} as unknown as import('./WaterMonitor').WaterSnapshot
 render(<PathogenKnowledge stationName="甲" snapshot={snapshot} error="" deviceSource onRefresh={()=>{}}/>)
 expect(screen.getByText('旧风险摘要')).toBeInTheDocument()
 act(()=>vi.advanceTimersByTime(6000))
 expect(screen.queryByText('旧风险摘要')).not.toBeInTheDocument()
 expect(screen.getByText('等待当前基地有效环境分析')).toBeInTheDocument()
})
