import {render, screen, fireEvent, waitFor} from '@testing-library/react'
import {expect,it,vi} from 'vitest'
import HarvestReportPanel,{reportHtml,type HarvestReport} from './HarvestReport'
import fixture from './test/fixtures/harvest-report.json'
import {adminApi} from './api'
vi.mock('./api',()=>({adminApi:{mode:'api',read:vi.fn()}}))
it('exports escaped evidence, missing-evidence conclusion and no executable input',()=>{
 const html=reportHtml({...fixture,commodity:'<script>alert(1)</script>',batch_code:'"<img src=x onerror=alert(1)>'} as HarvestReport)
 expect(html).not.toContain('<script>');expect(html).not.toContain('<img')
 expect(html).toContain('&lt;script&gt;');expect(html).toContain('不能判定符合国家标准')
 expect(html).toContain('不代表实际投苗');expect(html).toContain('不是数字签章')
})
it('refuses report or batch responses from another station',async()=>{
 vi.mocked(adminApi.read).mockResolvedValue({station_id:'other',batches:[],report:null})
 render(<HarvestReportPanel stationId="a" deviceSource/>)
 await waitFor(()=>expect(screen.getByRole('alert')).toHaveTextContent('报告来源或批次不匹配'))
 expect(screen.queryByRole('button',{name:/下载/})).not.toBeInTheDocument()
})
it('loads an explicit batch and offers only a draft export',async()=>{
 vi.mocked(adminApi.read).mockImplementation(async path=>({station_id:'qa-station',batches:[{batch_id:'qa-batch',batch_code:'QA-REPORT-001',commodity:'草鱼'}],report:path.includes('batch_id=')?fixture:null}))
 render(<HarvestReportPanel stationId="qa-station" deviceSource/>)
 await screen.findByRole('option',{name:'QA-REPORT-001 · 草鱼'})
 fireEvent.change(screen.getByLabelText('选择养殖批次'),{target:{value:'qa-batch'}})
 expect(await screen.findByRole('button',{name:'下载报告草稿（可打印为PDF）'})).toBeInTheDocument()
 expect(screen.getByText(/正式定稿尚未开放/)).toBeInTheDocument()
})
