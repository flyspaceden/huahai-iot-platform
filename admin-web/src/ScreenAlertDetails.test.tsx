import { fireEvent, render, screen, within } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import ScreenAlertDetails from './ScreenAlertDetails'
import type { WaterSnapshot } from './WaterMonitor'

const fixture = (): WaterSnapshot => ({
  station_id:'station-a',source_type:'DEVICE',data_truth:'FIELD_UNVERIFIED',purpose:'COMMISSIONING',version:1,state_version:1,
  config:{enabled:true,unit_name:'实际水体',note:'既有参考规则',rules:[]},candidates:[],checked_at:'2026-11-02T03:00:00Z',evaluation_mode:'ON_REFRESH',poll_seconds:15,
  metrics:Array.from({length:6},(_,index)=>({key:'probe-'+index,label:'溶解氧',unit:'mg/L',value:4.2+index,observed_at:'2026-11-02T03:00:00Z',quality:'SUSPECT',calibration_state:'UNVERIFIED',status:'pending',detail:'待连续样本复核',point_name:'一号塘',modbus_address:index+1,channel_id:'channel-'+index,gateway_id:'g',history:[{at:'2026-11-02T03:00:00Z',value:4.2+index,quality:'SUSPECT',gap_before:false}],rule:{metric_code:41206,channel_id:'channel-'+index,minimum:0,maximum:null,duration_seconds:60,recovery_seconds:60,freshness_seconds:120,max_gap_seconds:90,min_samples:2,hysteresis:0.1}})),
  events:Array.from({length:6},(_,index)=>({id:'event-'+index,key:'probe-'+index,kind:'quality',label:'环境记录'+index,detail:'需要复核的记录'+index,status:index<4?'OPEN':'RESOLVED',first_seen_at:'2026-11-02T02:00:00Z',resolved_at:index<4?undefined:'2026-11-02T03:00:00Z',context:'原始依据'+index})),
})
const props = () => ({stationId:'station-a',snapshot:fixture(),error:'',refresh:vi.fn(),monitoringEnabled:true,alerts:[],alertsAvailable:true,alertMessage:'当前无待处置告警',analysis:<p>原病害分析入口</p>})

it('keeps the overview compact, pages channels and opens the correct same-name physical probe', () => {
  render(<ScreenAlertDetails {...props()}/>)
  expect(document.querySelectorAll('.screen-alert-metrics article')).toHaveLength(4)
  expect(screen.queryByText('原病害分析入口')).not.toBeInTheDocument()
  const pager=screen.getByRole('navigation',{name:'预警内容分页'})
  fireEvent.click(within(pager).getByRole('button',{name:'下一页'}))
  expect(document.querySelectorAll('.screen-alert-metrics article')).toHaveLength(2)
  fireEvent.click(screen.getByRole('button',{name:/地址 06.*通道详情/}))
  expect(screen.getByText('9.2 mg/L')).toBeVisible()
  expect(screen.getByText('channel-5')).toBeVisible()
  fireEvent.click(screen.getByRole('button',{name:'返回预警总览'}))
  expect(screen.queryByText('9.2 mg/L')).not.toBeInTheDocument()
})

it('keeps resolved records reachable through paged history and shows the complete context on demand', () => {
  render(<ScreenAlertDetails {...props()}/>)
  fireEvent.click(screen.getByRole('button',{name:'事件记录'}))
  expect(document.querySelectorAll('.screen-alert-records article')).toHaveLength(2)
  expect(screen.queryByText('环境记录5')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button',{name:'全部记录（6）'}))
  expect(screen.getByText('环境记录5')).toBeVisible()
  fireEvent.click(screen.getAllByRole('button',{name:'查看记录详情'})[0])
  expect(screen.getByText('原始依据5')).toBeVisible()
  expect(screen.getByText('已恢复')).toBeVisible()
  expect(screen.getByText('结束（北京时间）')).toBeVisible()
})

it('shows existing zero and open-ended rule bounds without exposing a write operation', () => {
  render(<ScreenAlertDetails {...props()}/>)
  fireEvent.click(screen.getByRole('button',{name:'参考规则'}))
  expect(screen.getAllByText('0 ～ 未设上限 mg/L')).toHaveLength(4)
  fireEvent.click(screen.getAllByRole('button',{name:'查看完整依据'})[0])
  expect(screen.getByText('既有参考规则')).toBeVisible()
  expect(screen.getByText('持续 60 秒，至少 2 个独立样本')).toBeVisible()
  expect(screen.queryByRole('button',{name:/保存|配置联调规则/})).not.toBeInTheDocument()
  expect(screen.queryByText(/None/)).not.toBeInTheDocument()
})

it('opens only the selected curve, retains the selected page on refresh and defers legacy analysis', () => {
  const input=props(),view=render(<ScreenAlertDetails {...input}/>)
  fireEvent.click(screen.getByRole('button',{name:/地址 02.*曲线/}))
  expect(screen.getByRole('img',{name:'真实水体采样曲线'})).toBeVisible()
  expect(screen.getByText(/地址 02/)).toBeVisible()
  fireEvent.click(screen.getByRole('button',{name:'刷新监测数据'}))
  expect(input.refresh).toHaveBeenCalledOnce()
  view.rerender(<ScreenAlertDetails {...input} snapshot={{...input.snapshot,checked_at:'2026-11-02T03:00:15Z'}}/>)
  expect(screen.getByRole('img',{name:'真实水体采样曲线'})).toBeVisible()
  fireEvent.click(screen.getByRole('button',{name:'病害分析'}))
  expect(screen.getByText('原病害分析入口')).toBeVisible()
})

it('withdraws old readings on errors and rejects a different station while retaining prior event records', () => {
  const input=props(),view=render(<ScreenAlertDetails {...input} error="读取失败"/>)
  expect(document.querySelectorAll('.screen-alert-metrics article')).toHaveLength(0)
  expect(screen.getByRole('alert')).toHaveTextContent('当前读数与状态待复核')
  expect(document.querySelectorAll('.screen-alert-summary strong')[1]).toHaveTextContent('—')
  fireEvent.click(screen.getByRole('button',{name:'事件记录'}))
  expect(screen.getByText('环境记录3')).toBeVisible()
  view.rerender(<ScreenAlertDetails {...input} stationId="station-b"/>)
  expect(screen.queryByText('环境记录3')).not.toBeInTheDocument()
})

it('does not pretend to load device monitoring or offer a no-op refresh for a non-device or preview screen', () => {
  render(<ScreenAlertDetails {...props()} monitoringEnabled={false}/>)
  expect(screen.getByText(/当前暂无可展示的真实水体监测数据/)).toBeVisible()
  expect(screen.queryByText(/正在读取当前基地/)).not.toBeInTheDocument()
  expect(screen.queryByRole('button',{name:'刷新监测数据'})).not.toBeInTheDocument()
  expect(document.querySelectorAll('.screen-alert-metrics article')).toHaveLength(0)
  fireEvent.click(screen.getByRole('button',{name:'病害分析'}))
  expect(screen.getByText('原病害分析入口')).toBeVisible()
})

it('keeps an unavailable base-alert feed marked through the record list and full details', () => {
  render(<ScreenAlertDetails {...props()} alertsAvailable={false} alertMessage="快照刷新失败，保留上次记录" alerts={[{alert_id:'a',title:'先前告警',status:'OPEN'}]}/>)
  fireEvent.click(screen.getByRole('button',{name:'事件记录'}))
  expect(screen.getByText(/基地告警：快照刷新失败/)).toBeVisible()
  fireEvent.click(screen.getAllByRole('button',{name:'查看记录详情'})[0])
  expect(screen.getByText('先前告警')).toBeVisible()
  expect(screen.getByText(/基地告警：快照刷新失败/)).toBeVisible()
})
