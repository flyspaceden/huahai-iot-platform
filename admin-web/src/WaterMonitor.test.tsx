import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { adminApi } from './api'
import WaterMonitorWorkbench, { useWaterMonitor, verifyWaterSnapshot, WaterRuleEditor, type WaterSnapshot } from './WaterMonitor'
vi.mock('./api',()=>({adminApi:{mode:'api',read:vi.fn(),mutate:vi.fn(),restoreSession:vi.fn()}}))
const station='00000000-0000-4000-8000-000000000001',channel='00000000-0000-4000-8000-000000000002'
const rule={metric_code:41206,channel_id:channel,minimum:5,maximum:null,duration_seconds:60,recovery_seconds:60,freshness_seconds:120,max_gap_seconds:90,min_samples:2,hysteresis:0.1}
const fixture=():WaterSnapshot=>({station_id:station,source_type:'DEVICE',data_truth:'FIELD_UNVERIFIED',purpose:'COMMISSIONING',version:1,state_version:1,config:{enabled:true,unit_name:'联调水桶',note:'联调',rules:[rule]},candidates:[{gateway_id:'gateway',channel_id:channel,metric_code:41206,unit:'mg/L',config_revision:13,binding_revision:1,point_name:'实际溶氧探头'}],metrics:[{key:'do',label:'溶解氧',unit:'mg/L',value:4.2,observed_at:'2026-09-29T12:00:00Z',quality:'SUSPECT',calibration_state:'UNVERIFIED',status:'pending',detail:'读数越界，等待独立样本',rule,point_name:'实际溶氧探头',history:[{at:'2026-09-29T12:00:00Z',value:4.2,quality:'SUSPECT',gap_before:false}]}],events:[],checked_at:'2026-09-29T12:00:01Z',evaluation_mode:'ON_REFRESH',poll_seconds:15})
beforeEach(()=>{vi.mocked(adminApi.read).mockReset();vi.mocked(adminApi.mutate).mockReset();vi.mocked(adminApi.restoreSession).mockResolvedValue(null)})
it('keeps the same station snapshot while refreshing, reports failure and immediately clears another station', async () => {
  vi.mocked(adminApi.read).mockResolvedValueOnce(fixture())
  const {result, rerender} = renderHook(({id}) => useWaterMonitor(id), {initialProps:{id:station}})
  await waitFor(() => expect(result.current.snapshot?.station_id).toBe(station))
  let fail!: (reason: Error) => void
  vi.mocked(adminApi.read).mockImplementation(() => new Promise((_, reject) => { fail = reject }))
  act(() => result.current.refresh())
  expect(result.current.snapshot?.station_id).toBe(station)
  await act(async () => fail(new Error('读取超时')))
  expect(result.current.error).toBe('读取超时')
  expect(result.current.snapshot?.station_id).toBe(station)
  act(() => result.current.refresh())
  expect(result.current.error).toBe('读取超时')
  expect(result.current.snapshot?.station_id).toBe(station)
  rerender({id:'another-station'})
  expect(result.current.snapshot).toBeNull()
  expect(result.current.error).toBe('')
})
it('adds another same-metric probe explicitly without overwriting the existing rule',async()=>{
 const first='00000000-0000-4000-8000-000000000003',second='00000000-0000-4000-8000-000000000004'
 const v=fixture()
 const old={...rule,metric_code:41202,channel_id:first,minimum:6.5,maximum:8.5}
 v.config!.rules=[old]
 v.candidates=[
  {...v.candidates[0],channel_id:first,metric_code:41202,unit:'—',point_name:'1号塘东侧',model_name:'独立pH探头',modbus_address:3},
  {...v.candidates[0],channel_id:second,metric_code:41202,unit:'—',point_name:'1号塘东侧',model_name:'氨氮三合一',modbus_address:7},
 ]
 vi.mocked(adminApi.mutate).mockResolvedValue({station_id:station,version:2})
 render(<WaterRuleEditor snapshot={v} stationId={station} saved={()=>{}}/>)
 expect(screen.getByRole('checkbox',{name:/监测.*独立pH探头/})).toBeChecked()
 const added=screen.getByRole('checkbox',{name:/监测.*氨氮三合一/})
 expect(added).not.toBeChecked()
 fireEvent.click(added)
 fireEvent.click(screen.getByRole('button',{name:'保存联调规则'}))
 await waitFor(()=>expect(adminApi.mutate).toHaveBeenCalledTimes(1))
 const payload=vi.mocked(adminApi.mutate).mock.calls[0][2] as {rules:typeof old[]}
 expect(payload.rules).toHaveLength(2)
 expect(payload.rules[0]).toEqual(old)
 expect(payload.rules[1]).toMatchObject({channel_id:second,metric_code:41202,minimum:null,maximum:null})
})
it('rejects synthetic, wrong station and different purpose responses',()=>{
 expect(()=>verifyWaterSnapshot({...fixture(),source_type:'TEST_GENERATOR'} as unknown as WaterSnapshot,station)).toThrow()
 expect(()=>verifyWaterSnapshot({...fixture(),station_id:'another'},station)).toThrow()
 expect(()=>verifyWaterSnapshot({...fixture(),purpose:'PRODUCTION'} as unknown as WaterSnapshot,station)).toThrow()
})
it('shows real provisional readings and a real-time chart without simulated fish or salinity',()=>{
 render(<WaterMonitorWorkbench stationId={station} snapshot={fixture()} error="" refresh={()=>{}} roles={['VIEWER']}/>)
 expect(screen.getByText('4.2')).toBeInTheDocument()
 expect(screen.getByRole('img',{name:'真实水体采样曲线'})).toBeInTheDocument()
 expect(screen.getByText('标定 待核验')).toBeInTheDocument()
 expect(screen.queryByText('盐度')).not.toBeInTheDocument()
 expect(screen.queryByRole('button',{name:'配置联调规则'})).not.toBeInTheDocument()
})
it('saves physical channel rules with version and idempotency instead of sensor ids',async()=>{
 vi.mocked(adminApi.mutate).mockResolvedValue({station_id:station,version:2})
 const saved=vi.fn();render(<WaterRuleEditor snapshot={fixture()} stationId={station} saved={saved}/>)
 fireEvent.click(screen.getByRole('button',{name:'保存联调规则'}))
 await waitFor(()=>expect(saved).toHaveBeenCalled())
 expect(adminApi.mutate).toHaveBeenCalledWith('/water-monitor/'+station+'/configure','POST',expect.objectContaining({rules:[rule]}),{version:1,idempotencyKey:expect.any(String)})
})
it('clears readings and reports errors on a response outside the selected station',async()=>{
 vi.mocked(adminApi.read).mockResolvedValue({...fixture(),station_id:'wrong'})
 function Harness(){const s=useWaterMonitor(station);return <p>{s.error||s.snapshot?.metrics[0]?.value||'loading'}</p>}
 render(<Harness/>);expect(await screen.findByText('真实水体数据来源、范围或格式无效')).toBeInTheDocument();expect(screen.queryByText('4.2')).not.toBeInTheDocument()
})
