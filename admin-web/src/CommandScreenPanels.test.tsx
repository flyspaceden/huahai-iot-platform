import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { act } from 'react'
import { ScreenAlertOverview, ScreenSensorOverview, compareScreenAlerts, measureAlertFit, screenAlertPlace, screenAlertStateLabel, sensorGridFit, sensorReadingStatus } from './CommandScreenPanels'
import { readingTiming } from './PlatformTelemetry'

it('prioritizes severe alerts, bounds the main screen summary and keeps every alert reachable', () => {
  const open = vi.fn()
  render(<ScreenAlertOverview snapshot={{alerts:[{alert_id:'a',title:'普通告警',severity:'WARNING'},{alert_id:'b',title:'严重告警',severity:'HIGH'},{alert_id:'c',title:'其他告警'},{alert_id:'d',title:'更多告警'}]}} water={null} readError="" unavailable="" onDetails={open}/>)
  const rows = screen.getAllByRole('button').filter(row => row.className === 'command-alert-item')
  expect(rows).toHaveLength(3)
  expect(rows[0]).toHaveTextContent('严重告警')
  expect(screen.getByRole('region', {name:'AI预警与处置'})).toHaveAttribute('data-level','critical')
  expect(screen.getByRole('button', {name:'还有 1 条预警，查看全部预警与处置'})).toHaveTextContent('还有 1 条')
  fireEvent.click(screen.getByRole('button', {name:'查看全部预警与处置（4）'}))
  expect(open).toHaveBeenCalledOnce()
})

it('shows unknown instead of zero or normal when the alert feed is unavailable', () => {
  render(<ScreenAlertOverview snapshot={{alerts:[],module_status:{alerts:'UNAVAILABLE'}}} water={null} readError="" unavailable="" onDetails={vi.fn()}/>)
  expect(screen.getAllByText('—')).toHaveLength(2)
  expect(screen.queryByText('0')).not.toBeInTheDocument()
  expect(screen.getByText('状态待核验')).toBeVisible()
  expect(screen.queryByText('当前无待处置记录')).not.toBeInTheDocument()
})

it('pages physical readings, preserves small values and hides invalidated measurements', () => {
  const observations = Array.from({length:7},(_,index)=>({gateway_id:'g',channel_id:String(index),metric_code:index,value:index ? index : 0.000123,quality:'SUSPECT',observed_at:new Date().toISOString(),invalidated:index === 1}))
  render(<ScreenSensorOverview observations={observations} channels={[]} metrics={[]} message="" onDetails={vi.fn()}/>)
  expect(screen.getByText('0.000123')).toBeVisible()
  expect(screen.getByText('观测已作废')).toBeVisible()
  expect(screen.getByText('1 / 2')).toBeVisible()
  fireEvent.click(screen.getByRole('button',{name:'下一组传感器'}))
  expect(screen.getByText('2 / 2')).toBeVisible()
  expect(screen.queryByText('0.000123')).not.toBeInTheDocument()
})

const runningHealth = { evaluation_state:'RUNNING' as const,last_evaluated_at:'2026-11-08T01:23:14Z',monitored_units:1,units_without_sensors:0,unknown_sensor_units:0,unconfigured_units:0,stale_units:0,rule_count:1,started_rule_count:1,pending_rule_count:0,unknown_rule_count:0,standard_incomplete_units:0,standard_conflict_units:0 }
const actualUnconfiguredHealth = { evaluation_state:'NOT_STARTED' as const,last_evaluated_at:null,monitored_units:0,units_without_sensors:0,unknown_sensor_units:1,unconfigured_units:1,stale_units:0,rule_count:0,started_rule_count:0,pending_rule_count:0,unknown_rule_count:0,standard_incomplete_units:1,standard_conflict_units:0 }
const noOtherAlerts = {items:[],available:true,message:'',hasMore:false}
it('真实未设置且未启动的health不能显示绿色持续监测',()=>{
 render(<ScreenAlertOverview snapshot={{alerts:[],module_status:{alerts:'OK'}}} water={null} readError="" unavailable="" otherAlerts={noOtherAlerts} pondHealth={actualUnconfiguredHealth} onDetails={vi.fn()}/>)
 expect(screen.getByRole('region',{name:'AI预警与处置'})).toHaveAttribute('data-level','unknown')
 expect(screen.getAllByText('预警未设置').length).toBeGreaterThan(0)
 expect(screen.queryByText('持续监测')).not.toBeInTheDocument()
})
it('配置和覆盖齐全、正常运行且无告警时才显示持续监测',()=>{
 render(<ScreenAlertOverview snapshot={{alerts:[],module_status:{alerts:'OK'}}} water={null} readError="" unavailable="" otherAlerts={noOtherAlerts} pondHealth={runningHealth} onDetails={vi.fn()}/>)
 expect(screen.getByRole('region',{name:'AI预警与处置'})).toHaveAttribute('data-level','quiet')
 expect(screen.getByText('持续监测')).toBeVisible()
})
it.each([
 [{...runningHealth,evaluation_state:'NOT_STARTED' as const},'监测未启动'],
 [{...runningHealth,evaluation_state:'STALE' as const},'监测中断'],
 [{...runningHealth,standard_incomplete_units:1},'标准未齐'],
 [{...runningHealth,standard_conflict_units:1},'标准冲突'],
 [{...runningHealth,stale_units:1},'数据中断'],
 [{...runningHealth,units_without_sensors:1},'探头未接入'],
 [{...runningHealth,unknown_sensor_units:1},'探头状态待核验'],
 [{...runningHealth,unknown_rule_count:1},'预警依据不足'],
 [{...runningHealth,pending_rule_count:1},'部分监测未启动'],
 [{...runningHealth,last_evaluated_at:null},'监测状态待核验'],
 [{...runningHealth,evaluation_state:'UNKNOWN' as typeof runningHealth.evaluation_state},'监测状态待核验'],
 [{...runningHealth,standard_incomplete_units:undefined},'监测覆盖待核验'],
 [null,'监测状态待核验'],
])('异常或未知的health保留非正常状态 %s', (pondHealth,label)=>{
 render(<ScreenAlertOverview snapshot={{alerts:[],module_status:{alerts:'OK'}}} water={null} readError="" unavailable="" otherAlerts={noOtherAlerts} pondHealth={pondHealth} onDetails={vi.fn()}/>)
 expect(screen.getByRole('region',{name:'AI预警与处置'})).toHaveAttribute('data-level','unknown')
 expect(screen.getAllByText(label).length).toBeGreaterThan(0)
 expect(screen.queryByText('持续监测')).not.toBeInTheDocument()
})
it('本塘已有紧急预警时健康状态不佳也不降低红色优先级',()=>{
 render(<ScreenAlertOverview snapshot={{alerts:[{alert_id:'a',title:'溶氧偏低',severity:'CRITICAL'}],module_status:{alerts:'OK'}}} water={null} readError="" unavailable="" otherAlerts={noOtherAlerts} pondHealth={actualUnconfiguredHealth} onDetails={vi.fn()}/>)
 expect(screen.getByRole('region',{name:'AI预警与处置'})).toHaveAttribute('data-level','critical')
 expect(screen.getByText('优先关注')).toBeVisible()
 expect(screen.getByText('预警未设置')).toBeVisible()
 expect(screen.getByRole('heading',{name:'溶氧偏低'})).toBeVisible()
})
it('基地其他紧急保持红色，不因本塘监测尚未启动而遗漏',()=>{
 render(<ScreenAlertOverview snapshot={{alerts:[],module_status:{alerts:'OK'}}} water={null} readError="" unavailable="" otherAlerts={{...noOtherAlerts,items:[{alert_id:'b',pond_name:'35号塘',title:'缺氧',severity:'CRITICAL'}]}} pondHealth={actualUnconfiguredHealth} onDetails={vi.fn()}/>)
 expect(screen.getByRole('region',{name:'AI预警与处置'})).toHaveAttribute('data-level','critical')
 expect(screen.getByRole('heading',{name:'35号塘 · 缺氧'})).toBeVisible()
})
it('旧非塘口大屏没有health合同仍保留原显示逻辑',()=>{
 render(<ScreenAlertOverview snapshot={{alerts:[],module_status:{alerts:'OK'}}} water={null} readError="" unavailable="" onDetails={vi.fn()}/>)
 expect(screen.getByRole('region',{name:'AI预警与处置'})).toHaveAttribute('data-level','quiet')
 expect(screen.getByText('持续监测')).toBeVisible()
})

it('塘口预警模块状态未知，即使health运行中也不标正常',()=>{
 render(<ScreenAlertOverview snapshot={{alerts:[],module_status:{alerts:'UNKNOWN'}}} water={null} readError="" unavailable="" otherAlerts={noOtherAlerts} pondHealth={runningHealth} onDetails={vi.fn()}/>)
 expect(screen.getByRole('region',{name:'AI预警与处置'})).toHaveAttribute('data-level','unknown')
 expect(screen.queryByText('持续监测')).not.toBeInTheDocument()
 expect(screen.getByLabelText('本塘预警数量')).toHaveTextContent('—')
})

it('按实际探头筛选同名指标，换探头重置分页并保留采样来源', () => {
 const observations = Array.from({length:8},(_,i)=>({gateway_id:'g',channel_id:String(i),metric_code:i,value:100+i,quality:'GOOD',observed_at:new Date().toISOString()}))
 const channels = observations.map((row,i)=>({gateway_id:'g',channel_id:row.channel_id,asset_id:i<7?'a':'b',bus_id:'rs485-1',modbus_address:i<7?4:20,name:'水温',point_name:'东侧'}))
 const {rerender}=render(<ScreenSensorOverview observations={observations} channels={channels} metrics={[]} message="暂无数据" onDetails={vi.fn()}/> )
 const select=screen.getByRole('combobox',{name:'按探头筛选'})
 expect(select.querySelectorAll('option')).toHaveLength(3)
 fireEvent.click(screen.getByRole('button',{name:'下一组传感器'}))
 fireEvent.change(select,{target:{value:JSON.stringify(['g','b'])}})
 expect(screen.getByText('1 项读数')).toBeVisible()
 expect(screen.getByRole('button',{name:/水温（地址20）/})).toBeVisible()
 expect(screen.queryByRole('button',{name:/水温（地址4）/})).not.toBeInTheDocument()
 rerender(<ScreenSensorOverview observations={observations.slice(0,7)} channels={channels.slice(0,7)} metrics={[]} message="暂无数据" onDetails={vi.fn()}/> )
 expect(select).toHaveValue('')
 expect(screen.getByText('7 项读数')).toBeVisible()
})

it('主屏读数卡只留指标、数值和状态点+多久前；未知及未来时刻不会显示成实时正常，精确时间放在悬停与详情',()=>{
 const now=Date.parse('2026-11-13T08:00:00+08:00'),clock=vi.spyOn(Date,'now').mockReturnValue(now)
 try{
  const observations=[{gateway_id:'g',channel_id:'old',metric_code:41201,value:22.6,quality:'GOOD',observed_at:'2026-11-13T07:40:00+08:00'},{gateway_id:'g',channel_id:'unknown',metric_code:41202,value:7.2,quality:'GOOD',observed_at:null},{gateway_id:'g',channel_id:'future',metric_code:41204,value:100,quality:'GOOD',observed_at:'2026-11-13T08:01:00+08:00'}]
  render(<ScreenSensorOverview observations={observations} channels={[]} metrics={[]} message="" onDetails={vi.fn()}/>)
  expect(screen.getByRole('heading',{name:'传感器最近读数'})).toBeVisible()
  const cards=['old','unknown','future'].map(id=>screen.getByRole('button',{name:new RegExp(id)}))
  expect(cards[0]).toHaveTextContent('20分钟前');expect(cards[0]).toHaveAttribute('data-tone','good');expect(cards[0]).not.toHaveTextContent('采样 07:40:00');expect(cards[0]).toHaveAttribute('title',expect.stringContaining('采样 07:40:00'))
  expect(cards[0]).toHaveAccessibleDescription(/22\.6.*样本质量良好.*20分钟前/)
  expect(cards[1]).toHaveTextContent('时间待核验');expect(cards[1]).toHaveAttribute('data-tone','warn')
  expect(cards[2]).toHaveTextContent('时间超前');expect(cards[2]).toHaveAttribute('data-tone','warn')
  for(const card of cards){expect(card).not.toHaveTextContent('刚刚');expect(card.querySelector('.reading-timing')).toBeNull()}
 }finally{clock.mockRestore()}
})
it('两个读数时钟 tick 之间到达的新样本按当前时间算，不误报时间超前',async()=>{
 vi.useFakeTimers();vi.setSystemTime(new Date('2026-11-13T08:00:00+08:00'))
 try{
  const row={gateway_id:'g',channel_id:'c',metric_code:41201,value:22.6,quality:'GOOD',observed_at:'2026-11-13T07:59:00+08:00'}
  const ui=render(<ScreenSensorOverview observations={[row]} channels={[]} metrics={[]} message="" onDetails={vi.fn()}/>)
  await act(async()=>{await vi.advanceTimersByTimeAsync(8000)})
  ui.rerender(<ScreenSensorOverview observations={[{...row,observed_at:'2026-11-13T08:00:07+08:00'}]} channels={[]} metrics={[]} message="" onDetails={vi.fn()}/>)
  expect(screen.getByRole('button',{name:/查看/})).toHaveTextContent('刚刚');expect(screen.queryByText(/时间超前/)).not.toBeInTheDocument()
 }finally{vi.useRealTimers()}
})
it('读数状态点：作废、质量异常、演示数据与可疑样本各有区分，年龄按分钟/小时/天收拢',()=>{
 const now=Date.parse('2026-11-13T08:00:00+08:00'),at=(iso:string)=>readingTiming(iso,now)
 expect(sensorReadingStatus({row:{invalidated:true,quality:'GOOD'},timing:at('2026-11-13T07:59:30+08:00')},now)).toEqual({tone:'bad',label:'观测已作废',age:''})
 expect(sensorReadingStatus({row:{quality:'BAD'},timing:at('2026-11-13T05:00:00+08:00')},now)).toEqual({tone:'bad',label:'质量异常',age:'3小时前'})
 expect(sensorReadingStatus({row:{quality:'MISSING'},timing:at('2026-11-10T08:00:00+08:00')},now)).toMatchObject({tone:'bad',age:'3天前'})
 expect(sensorReadingStatus({row:{quality:'SUSPECT'},timing:at('2026-11-13T07:59:30+08:00')},now)).toEqual({tone:'warn',label:'测量待核验',age:'刚刚'})
 expect(sensorReadingStatus({row:{quality:'GOOD',source_type:'TEST_GENERATOR'},timing:at('2026-11-13T07:58:00+08:00')},now)).toEqual({tone:'info',label:'演示数据',age:'2分钟前'})
 expect(sensorReadingStatus({row:{},timing:at('2026-11-13T07:58:00+08:00')},now)).toMatchObject({tone:'warn',label:'质量待核验'})
})
it('点读数卡打开详情并带上这一项；“全部指标与趋势”不带定位',()=>{
 const open=vi.fn()
 render(<ScreenSensorOverview observations={[{gateway_id:'g',channel_id:'do',metric_code:41204,value:6.2,quality:'GOOD',observed_at:new Date().toISOString()}]} channels={[{gateway_id:'g',channel_id:'do',name:'溶解氧',point_name:'东侧',modbus_address:3,bus_id:'rs485-1'}]} metrics={[]} message="" onDetails={open}/>)
 const card=screen.getByRole('button',{name:'查看 东侧 溶解氧（地址3） 趋势'})
 expect(card.querySelector('.command-sensor-address')).toHaveTextContent('（地址3）')
 fireEvent.click(card)
 expect(open).toHaveBeenLastCalledWith('g:do')
 fireEvent.click(screen.getByRole('button',{name:'全部指标与趋势'}))
 expect(open).toHaveBeenLastCalledWith()
})
it('每页张数按网格放得下的列×行计算，尺寸未知时不猜',()=>{
 expect(sensorGridFit({width:1390,height:88,cardWidth:300,cardHeight:40,columnGap:8,rowGap:8})).toEqual({columns:4,rows:2})
 expect(sensorGridFit({width:976,height:40,cardWidth:300,cardHeight:40,columnGap:8,rowGap:8})).toEqual({columns:3,rows:1})
 expect(sensorGridFit({width:200,height:30,cardWidth:260,cardHeight:40,columnGap:8,rowGap:8})).toEqual({columns:1,rows:1})
 expect(sensorGridFit({width:0,height:88,cardWidth:300,cardHeight:40,columnGap:8,rowGap:8})).toBeNull()
})
it.each([
 ['测试1号塘','基地 · 测试1号塘 · 溶氧中断','基地 · 测试1号塘 · 溶氧中断'],
 ['基地 · 测试1号塘','基地 / 测试1号塘 / 溶氧中断','基地 / 测试1号塘 / 溶氧中断'],
 ['1塘','11塘 · 溶氧中断','1塘 · 11塘 · 溶氧中断'],
 ['35号塘','溶氧中断','35号塘 · 溶氧中断'],
])('预警标题按完整位置分段去重且不吞其他塘：%s', (location_label,title,expected)=>{
 const row={alert_id:'event',location_label,title,severity:'CRITICAL'},before=JSON.stringify(row)
 render(<ScreenAlertOverview snapshot={{alerts:[]}} water={null} readError="" unavailable="" otherAlerts={{items:[row],available:true,message:'',hasMore:false}} onDetails={vi.fn()}/>)
 expect(screen.getByRole('heading',{name:expected})).toBeVisible();expect(screen.getByText('基地其他 · 待处置 · 优先')).toBeVisible();expect(JSON.stringify(row)).toBe(before)
})
it('两行指标名称保留完整可访问文本与真实数值',()=>{
 const name='总溶解固体（TDS）（地址20）'
 render(<ScreenSensorOverview observations={[{gateway_id:'g',channel_id:'tds',metric_code:41211,value:4737,observed_at:'2026-11-13T07:32:47+08:00',quality:'GOOD'}]} channels={[{gateway_id:'g',channel_id:'tds',name,point_name:'测试1号塘'}]} metrics={[]} message="" onDetails={vi.fn()}/>)
 const button=screen.getByRole('button',{name:'查看 测试1号塘 '+name+' 趋势'})
 expect(button.querySelector(':scope > span')).toHaveAttribute('title',name);expect(button).toHaveTextContent('4737');expect(button.querySelector(':scope > span')).toHaveTextContent(name)
})

it('摘要卡标签按处理状态：未认领待处置、有人处理中、已处理观察中；缺字段时退回待处置，计数叫“未恢复预警”', () => {
 const alerts=[
  {alert_id:'a',title:'溶氧偏低',severity:'WARNING',display_state:'OPEN',pond_name:'测试1'},
  {alert_id:'b',title:'氨氮升高',severity:'WARNING',display_state:'CLAIMED',location_label:'东区 · 3号高位池'},
  {alert_id:'c',title:'水温偏高',severity:'WARNING',display_state:'HANDLED',pond_code:'测试2'},
 ]
 render(<ScreenAlertOverview snapshot={{alerts,module_status:{alerts:'OK'}}} water={null} readError="" unavailable="" onDetails={vi.fn()}/>)
 const rows=screen.getAllByRole('button').filter(row=>row.className==='command-alert-item')
 expect(rows.map(row=>row.querySelector('span')?.textContent)).toEqual(['待处置','处理中','已处理·观察中'])
 // 塘名优先 pond_name，再 location_label；只有编号时直接显示编号，不拼“号塘”
 expect(screen.getByRole('heading',{name:'测试1 · 溶氧偏低'})).toBeVisible()
 expect(screen.getByRole('heading',{name:'东区 · 3号高位池 · 氨氮升高'})).toBeVisible()
 expect(screen.getByRole('heading',{name:'测试2 · 水温偏高'})).toBeVisible()
 expect(screen.queryByText(/测试1号塘|测试2号塘/)).not.toBeInTheDocument()
 expect(screen.getByText('未恢复预警')).toBeVisible()
 expect(screen.queryByText('待处置告警')).not.toBeInTheDocument()
})
it('处理状态与塘名的兜底规则', () => {
 expect(screenAlertStateLabel({})).toBe('待处置')
 expect(screenAlertStateLabel({handling:'CLAIMED'})).toBe('处理中')
 expect(screenAlertStateLabel({handling:'HANDLED'})).toBe('已处理·观察中')
 expect(screenAlertStateLabel({display_state:'OPEN',handling:'CLAIMED'})).toBe('待处置')
 expect(screenAlertPlace({pond_code:'35'})).toBe('35')
 expect(screenAlertPlace({pond_name:'',location_label:'',pond_code:''})).toBe('')
 expect(screenAlertPlace({pond_name:'5号塘',pond_code:'5'})).toBe('5号塘')
 // 塘名优先于 location_label（location_label 可能是编号拼出的位置）
 expect(screenAlertPlace({pond_name:'35号塘',location_label:'35',pond_code:'35'})).toBe('35号塘')
 expect(screenAlertPlace({location_label:'东区 · 3号',pond_code:'3'})).toBe('东区 · 3号')
})

const pondAlert=(id:string,severity:string,triggered_at:string)=>({alert_id:id,pond_name:'34号塘',title:'预警'+id,severity,triggered_at,display_state:'OPEN'})
it('塘口屏：本塘预警在其他塘紧急下方整组保留，严重在前、同级新的在前，放不下的收进“还有 N 条”',()=>{
 const open=vi.fn()
 const alerts=[pondAlert('旧普通','WARNING','2026-11-20T01:00:00Z'),pondAlert('新普通','WARNING','2026-11-20T03:00:00Z'),pondAlert('旧严重','CRITICAL','2026-11-20T00:00:00Z'),pondAlert('新严重','CRITICAL','2026-11-20T02:00:00Z')]
 render(<ScreenAlertOverview snapshot={{alerts,module_status:{alerts:'OK'}}} water={null} readError="" unavailable="" otherAlerts={{items:[{alert_id:'o',pond_name:'35号塘',title:'缺氧',severity:'CRITICAL'}],available:true,message:'',hasMore:false}} onDetails={open}/>)
 const main=screen.getByRole('region',{name:'本塘预警摘要'})
 expect([...main.querySelectorAll('.command-alert-item h3')].map(item=>item.textContent)).toEqual(['34号塘 · 预警新严重','34号塘 · 预警旧严重'])
 // 矮屏标题收成一行时，全文仍可悬停查看
 expect(main.querySelector('.command-alert-item h3')).toHaveAttribute('title','34号塘 · 预警新严重')
 fireEvent.click(screen.getByRole('button',{name:'还有 2 条本塘预警，查看全部预警与处置'}))
 expect(open).toHaveBeenCalledOnce()
 expect(screen.getByRole('region',{name:'本基地其他位置紧急摘要'})).toHaveTextContent('35号塘')
})
it('本塘预警后端还有下一页时，即使当前条目都放得下也提示还有更多',()=>{
 render(<ScreenAlertOverview snapshot={{alerts:[pondAlert('a','WARNING','2026-11-20T01:00:00Z')],module_status:{alerts:'OK'}}} water={null} readError="" unavailable="" mainHasMore otherAlerts={{items:[],available:true,message:'',hasMore:false}} onDetails={vi.fn()}/>)
 expect(screen.getByRole('region',{name:'本塘预警摘要'})).toHaveTextContent('还有更多')
 expect(screen.getByLabelText('本塘预警数量')).toHaveTextContent('≥1')
})
it('预警排序：严重在前，同级按触发时间新的在前，没有时间的排同级末尾',()=>{
 const rows=[{id:'a',critical:false,at:2},{id:'b',critical:true,at:-Infinity},{id:'c',critical:true,at:5},{id:'d',critical:false,at:-Infinity},{id:'e',critical:false,at:9}]
 expect([...rows].sort(compareScreenAlerts).map(row=>row.id)).toEqual(['c','b','e','a','d'])
})
it('按容器实际高度算出能完整放下几条：放得下全部时不留“还有”，放不下时给它让出一行',()=>{
 const make=(height:number,count:number)=>{
  const box=document.createElement('section');box.style.overflowY='hidden';box.style.rowGap='8px'
  Object.defineProperty(box,'clientHeight',{value:height});box.getBoundingClientRect=()=>({top:0,bottom:height,height} as DOMRect)
  for(let i=0;i<count;i++){const item=document.createElement('button');item.className='command-alert-item';item.getBoundingClientRect=()=>({top:i*108,bottom:i*108+100,height:100} as DOMRect);box.append(item)}
  const more=document.createElement('button');more.className='command-alert-more';more.getBoundingClientRect=()=>({top:0,bottom:36,height:36} as DOMRect);box.append(more)
  return box
 }
 expect(measureAlertFit(make(330,3),3,2,false)).toBe(3)
 expect(measureAlertFit(make(300,3),3,2,false)).toBe(2)
 expect(measureAlertFit(make(330,3),5,2,false)).toBe(2)
 expect(measureAlertFit(make(330,3),3,2,true)).toBe(2)
 expect(measureAlertFit(make(90,3),3,2,false)).toBe(0)
 const loose=make(330,3);loose.style.overflowY='visible'
 expect(measureAlertFit(loose,3,2,false)).toBe(2)
})
