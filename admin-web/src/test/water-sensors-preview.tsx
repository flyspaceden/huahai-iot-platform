// 仅供本地视觉验收，不包含生产或实物数据。
import { createRoot } from 'react-dom/client'
import { adminApi } from '../api'
import { ScreenView } from '../ScreenWorkspace'
import WaterMonitorWorkbench, { type WaterSnapshot } from '../WaterMonitor'
import '../styles.css'
import '../screens.css'
if (!import.meta.env.DEV || !['127.0.0.1','localhost'].includes(location.hostname)) throw new Error('LOCAL_QA_ONLY')
const channels=[
  {channel_id:'ph-single',asset_id:'probe-single',model_name:'独立pH探头',modbus_address:3,name:'水质PH',metric_code:41202,unit:'—',value:7.3},
  {channel_id:'ph-combo',asset_id:'probe-combo',model_name:'氨氮三合一',modbus_address:7,name:'水质PH',metric_code:41202,unit:'—',value:8.7},
  {channel_id:'algae',asset_id:'probe-algae',model_name:'RS-BA-N01-2',modbus_address:8,name:'蓝绿藻浓度',metric_code:41209,unit:'cells/mL',value:1914},
].map(c=>({...c,gateway_id:'g',gateway_code:'GW-01',point_id:'pond-east',point_name:'1号塘东侧',bus_id:'rs485-1',config_revision:10,binding_revision:1,observed_at:new Date().toISOString(),quality:'SUSPECT',source_type:'TEST_GENERATOR'}))
const rules=channels.map(c=>({metric_code:c.metric_code,channel_id:c.channel_id,minimum:null,maximum:c.metric_code===41202?8.5:null,duration_seconds:60,recovery_seconds:60,freshness_seconds:120,max_gap_seconds:90,min_samples:2,hysteresis:.1,binding:c}))
const metrics=channels.map((c,i)=>({...c,key:c.channel_id,label:c.name,calibration_state:'UNVERIFIED',status:i===1?'breach':i===2?'unconfigured':'normal',detail:'本地测试规则',rule:rules[i],history:[]}))
const snapshot:WaterSnapshot={station_id:'qa',source_type:'DEVICE',data_truth:'FIELD_UNVERIFIED',purpose:'COMMISSIONING',version:1,state_version:1,config:{enabled:true,unit_name:'淡水塘 · 本地测试',note:'全部为测试夹具',rules},candidates:channels,metrics,events:[],checked_at:new Date().toISOString(),evaluation_mode:'ON_REFRESH',poll_seconds:15}
Object.assign(adminApi,{mode:'api',read:async(request:string)=>{if(request.includes('/series?'))return {revision_id:'r',items:[]};throw new Error('LOCAL_QA_READ_UNAVAILABLE')},mutate:async()=>{throw new Error('本地预览不保存配置')}})
const monitor=new URLSearchParams(location.search).has('monitor')
createRoot(document.getElementById('root')!).render(<div className="screens-shell"><p style={{margin:0,padding:8,background:'#edc879',color:'#263c30'}}>本地视觉核验 · 全部为测试数据 · 未连接现场设备</p>{monitor?<div className="platform-command appearance-light"><WaterMonitorWorkbench stationId="qa" snapshot={snapshot} error="" refresh={()=>{}} roles={['PLATFORM_SUPER_ADMIN']}/></div>:<ScreenView slug="qa" station="淡水塘 · 本地测试" stationDetails={{station_id:'qa',province:'广东省',city:'阳江市'}} config={{schema_version:1,title:'淡水塘 · 本地测试',company_name:'华海农业',footer:'本地测试数据',theme:'forest',font_size:'normal',layout:'standard',modules:['overview','metrics','trends','devices'],metric_codes:[],refresh_seconds:30,trend_hours:6}} channels={channels} snapshot={{revision_id:'r',data_truth:'TEST_ONLY',truth_label:'本地测试数据',observations:channels,alerts:[],module_status:{inspections:'DISABLED',advice:'DISABLED'}}}/>}</div>)
