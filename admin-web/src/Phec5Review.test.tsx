import { webcrypto } from 'node:crypto'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { TemplateEditor, type Draft } from './SensorTemplateWorkspace'
import { phec5Draft, phec5Metrics, temperatureReview } from './test/phec5-fixture'
const { mutate } = vi.hoisted(() => ({ mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read: vi.fn(), mutate } }))
beforeEach(() => { vi.stubGlobal('crypto', webcrypto); mutate.mockReset().mockImplementation(async (_path: string, _method: string, body: object) => ({ ...body, draft_id: 'phec5', revision: 2, status: 'DRAFT' })) })
afterEach(() => vi.unstubAllGlobals())

it('shows five values but requires physical EC range and temperature-source review before publication', async () => {
  render(<TemplateEditor inline organizationId="test-org" draft={phec5Draft()} gateways={[]} metrics={phec5Metrics} onClose={() => {}} onDone={() => {}} onPublished={() => {}} />)
  expect(screen.getByRole('region', { name: '当前识别结果' })).toHaveTextContent('5 个测量指标')
  expect(screen.getByRole('region', { name: '当前识别结果' })).toHaveTextContent('总溶解固体（TDS）（ppm）')
  expect(screen.getByLabelText('水体电导率实物量程')).toHaveValue('')
  expect(screen.getByRole('button', { name: '检查连接' })).toBeDisabled()
  fireEvent.change(screen.getByLabelText('水体电导率实物量程'), { target: { value: '1-2000' } })
  expect(screen.getAllByLabelText('倍率')[1]).toHaveValue(.1)
  fireEvent.change(screen.getByLabelText('水体电导率实物量程'), { target: { value: '10-20000' } })
  expect(screen.getAllByLabelText('倍率')[1]).toHaveValue(1)
  fireEvent.click(screen.getByLabelText(temperatureReview))
  fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1))
  const payload = mutate.mock.calls[0][2] as Draft
  expect(payload.unresolved_issues).toEqual([])
  expect(payload.evidence.at(-1)?.excerpt).toContain(`已人工核对：${temperatureReview}`)
  expect(payload.candidate?.outputs.map(o => o.metric_code)).toEqual([41202, 41204, 41201, 41210, 41211])
  expect(screen.queryByLabelText(/我已核对原文、地址/)).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '确认读数并继续接入' })).toBeDisabled()
})

it.each([['INCOMPLETE', '资料补齐后显示读数'], ['INVALID', '原始回复和填的寄存器对不上，请核对']])('样例读不出数时说人话，不露代码：%s', (status, text) => {
  const source = { ...phec5Draft(), sample_preview: [{ status, reason_code: 'TEMPLATE_OR_SAMPLE_INCOMPLETE' }] } as Draft
  render(<TemplateEditor inline organizationId="test-org" draft={source} gateways={[]} metrics={phec5Metrics} onClose={() => {}} onDone={() => {}} onPublished={() => {}} />)
  expect(screen.getByText(text)).toBeVisible()
  expect(screen.queryByText(/TEMPLATE_OR_SAMPLE/)).toBeNull()
})

it('没识别出厂家：那一格留空，能先存草稿，填了厂家才能发布', async () => {
  const source = phec5Draft()
  const ready = {
    ...source, manufacturer: '待人工确认', unresolved_issues: [],
    candidate: { template_id: source.template_id, version: 1, source_ref: source.source_ref, blocks: source.candidate!.blocks, outputs: source.candidate!.outputs.map(output => ({ ...output, scale: output.metric_code === 41204 ? 1 : output.scale })) },
    sample_frames: [{ sample_id: 'sample-read-1', block_id: 'read-1', raw_hex: '14030a0287074600f703a30400914e' }],
    sample_preview: [{ sample_id: 'sample-read-1', status: 'DECODED', values: { water_41202_3_0: 6.47 } }],
  } as Draft
  render(<TemplateEditor inline organizationId="test-org" draft={ready} gateways={[]} metrics={phec5Metrics} onClose={() => {}} onDone={() => {}} onPublished={() => {}} />)
  const maker = screen.getByLabelText('厂家'), publish = screen.getByRole('button', { name: '确认读数并继续接入' })
  expect(maker).toHaveValue('')
  expect(publish).toBeDisabled()
  expect(screen.getByText(/请填厂家，没有标注就写未标注厂家/)).toBeVisible()
  fireEvent.change(maker, { target: { value: '待人工确认' } })
  expect(publish).toBeDisabled()
  fireEvent.change(screen.getByLabelText('原文摘录与核对依据'), { target: { value: '铭牌' } })
  fireEvent.change(maker, { target: { value: '' } })
  fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1))
  expect(mutate.mock.calls[0][2].manufacturer).toBe('待人工确认')
  fireEvent.change(maker, { target: { value: '未标注厂家' } })
  expect(publish).toBeEnabled()
  expect(screen.queryByText(/请填厂家/)).toBeNull()
})

it('继续接入先保存已采用读数，保存失败用原操作重试，成功后才发布', async () => {
  const source = phec5Draft()
  const candidate = {
    template_id: source.template_id, version: 1, source_ref: source.source_ref,
    blocks: source.candidate!.blocks,
    outputs: source.candidate!.outputs.map(output => ({ ...output, scale: output.metric_code === 41204 ? 1 : output.scale })),
  }
  const ready: Draft = {
    ...source, candidate, unresolved_issues: ['无'],
    evidence: [...source.evidence, { evidence_id: 'review', kind: 'MANUAL', source_ref: source.source_ref, sha256: 'b'.repeat(64), locator: '用户确认', excerpt: 'K=10，地址20，9600。' }],
    sample_frames: [{ sample_id: 'sample-read-1', block_id: 'read-1', raw_hex: '14030a0287074600f703a30400914e' }],
    sample_preview: [{ sample_id: 'sample-read-1', status: 'DECODED', values: { water_41202_3_0: 6.47 } }],
  }
  const published = vi.fn()
  mutate.mockRejectedValueOnce(new Error('network'))
    .mockImplementationOnce(async (_path: string, _method: string, body: object) => ({ ...body, draft_id: ready.draft_id, revision: 2, status: 'DRAFT', sample_preview: ready.sample_preview }))
    .mockResolvedValueOnce({ template_id: ready.template_id, version: 1 })
  render(<TemplateEditor inline organizationId="test-org" draft={ready} gateways={[]} metrics={phec5Metrics} onClose={() => {}} onDone={() => {}} onPublished={published} />)
  expect(screen.getByLabelText('尚未解决的问题（一行一项）')).toHaveValue('')
  expect(screen.queryByLabelText(/我已核对原文、地址/)).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '确认读数并继续接入' }))
  await screen.findByRole('alert')
  expect(mutate).toHaveBeenCalledTimes(1)
  expect(published).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '确认读数并继续接入' }))
  await waitFor(() => expect(published).toHaveBeenCalledWith('phec5:1'))
  expect(mutate.mock.calls[0].slice(0, 4)).toEqual(mutate.mock.calls[1].slice(0, 4))
  expect(mutate.mock.calls[1][2].unresolved_issues).toEqual([])
  expect(mutate.mock.calls[2][0]).toBe('/sensor-model-templates/drafts/phec5/publish')
  expect(mutate.mock.calls[2][2]).toEqual({ expected_revision: 2, confirmed: true })
})


it('保存期间退出编辑器，保存完成后停止自动发布', async () => {
  const source = phec5Draft()
  const ready: Draft = {
    ...source, unresolved_issues: ['无'],
    candidate: { template_id: source.template_id, version: 1, source_ref: source.source_ref,
      blocks: source.candidate!.blocks, outputs: source.candidate!.outputs.map(output => ({ ...output, scale: output.metric_code === 41204 ? 1 : output.scale })) },
    evidence: [...source.evidence, { evidence_id: 'review', kind: 'MANUAL', source_ref: source.source_ref, sha256: 'b'.repeat(64), locator: '用户确认', excerpt: 'K=10，地址20，9600。' }],
    sample_frames: [{ sample_id: 'sample-read-1', block_id: 'read-1', raw_hex: '14030a0287074600f703a30400914e' }],
    sample_preview: [{ sample_id: 'sample-read-1', status: 'DECODED', values: { water_41202_3_0: 6.47 } }],
  }
  let finish!: (value: unknown) => void
  mutate.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  const published = vi.fn()
  const view = render(<TemplateEditor inline organizationId="test-org" draft={ready} gateways={[]} metrics={phec5Metrics} onClose={() => {}} onDone={() => {}} onPublished={published} />)
  fireEvent.click(screen.getByRole('button', { name: '确认读数并继续接入' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1))
  view.unmount()
  await act(async () => finish({ ...ready, revision: 2, unresolved_issues: [] }))
  expect(mutate).toHaveBeenCalledTimes(1)
  expect(published).not.toHaveBeenCalled()
})

function readyIssueDraft(): Draft {
 const source=phec5Draft()
 return {...source,unresolved_issues:[],candidate:{template_id:source.template_id,version:1,source_ref:source.source_ref,blocks:source.candidate!.blocks,outputs:source.candidate!.outputs.map(o=>({...o,scale:o.metric_code===41204?1:o.scale}))},evidence:[...source.evidence,{evidence_id:'review',kind:'MANUAL',source_ref:source.source_ref,sha256:'b'.repeat(64),locator:'用户确认',excerpt:'实物与连接已核对'}],sample_frames:[{sample_id:'sample-read-1',block_id:'read-1',raw_hex:'14030a0287074600f703a30400914e'}],sample_preview:[{sample_id:'sample-read-1',status:'DECODED',values:{water_41202_3_0:6.47}}]}
}
it.each(['无','  无  ','\n无\n'])('新填写占位“%s”也能直接继续，不需手动删除',async value=>{
 const ready=readyIssueDraft(),published=vi.fn()
 mutate.mockImplementation(async(path:string,_method:string,body:object)=>path.endsWith('/publish')?{template_id:ready.template_id,version:1}:{...ready,...body,revision:2})
 render(<TemplateEditor inline organizationId="test-org" draft={ready} gateways={[]} metrics={phec5Metrics} onClose={()=>{}} onDone={()=>{}} onPublished={published}/> )
 fireEvent.change(screen.getByLabelText('尚未解决的问题（一行一项）'),{target:{value}})
 const next=screen.getByRole('button',{name:'确认读数并继续接入'})
 expect(next).toBeEnabled();fireEvent.click(next)
 await waitFor(()=>expect(published).toHaveBeenCalledWith('phec5:1'))
 expect(mutate.mock.calls[0][2].unresolved_issues).toEqual([])
 expect(mutate.mock.calls[1][2]).toEqual({expected_revision:2,confirmed:true})
})
it('无响应等真实问题不能当占位删除，明确提示并停止发布',()=>{
 const ready=readyIssueDraft()
 render(<TemplateEditor inline organizationId="test-org" draft={ready} gateways={[]} metrics={phec5Metrics} onClose={()=>{}} onDone={()=>{}} onPublished={()=>{}}/> )
 fireEvent.change(screen.getByLabelText('尚未解决的问题（一行一项）'),{target:{value:'无\n无响应\n无法读取'}})
 expect(screen.getByRole('button',{name:'确认读数并继续接入'})).toBeDisabled()
 expect(screen.getByRole('region',{name:'当前识别结果'})).toHaveTextContent('无响应')
 expect(screen.getByRole('region',{name:'当前识别结果'})).toHaveTextContent('无法读取')
 expect(mutate).not.toHaveBeenCalled()
})
