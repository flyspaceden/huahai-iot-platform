import {useMemo,useState} from 'react'
import {createRoot} from 'react-dom/client'
import {adminApi} from '../api'
import AdminSidebar from '../AdminSidebar'
import {AdminPondContext,type AdminPondValue} from '../AdminPondContext'
import GatewayOnboardingWorkspace from '../GatewayOnboardingWorkspace'
import SensorConfigurationWorkspace, { CollectionEditor } from '../SensorConfigurationWorkspace'
import type { SensorTemplate } from '../collectionConfig'
import GatewayApplicationWorkspace from '../GatewayApplicationWorkspace'
import {GatewaySerial} from '../gatewaySerial'
import type {Gateway,Station} from '../types'
import '../styles.css'
import '../admin-responsive.css'

// 独立合成布局入口；在真实组件挂载前封锁所有API写入、真实API网络和串口。
const org='10000000-0000-4000-8000-000000000001',base='10000000-0000-4000-8000-000000000002',unit='10000000-0000-4000-8000-000000000003',gw='10000000-0000-4000-8000-000000000004'
const station:Station={id:base,organizationId:org,code:'LAYOUT-BASE',name:'合成布局·用于较长中文基地名称的只读测试',organization:'合成布局公司',status:'ACTIVE',source:'TEST_GENERATOR',freshness:'合成',gatewayCount:1,sensorCount:1}
const gateway:Gateway={id:gw,stationId:base,unitId:unit,nodeId:'layout-node',code:'LAYOUT-GW',name:'合成布局采集盒子',stationCode:station.code,serialNo:'LAYOUT-NOT-A-REAL-DEVICE',status:'正常',firmware:'layout-only',lastSeen:'',source:'TEST_GENERATOR'}
const configuration={node_id:'layout-node',buses:[{bus_id:'rs485-1',baudrate:9600,data_bits:8,parity:'N',stop_bits:1}],devices:[]}
const template:SensorTemplate={template_id:'layout-model',version:1,source_ref:'SYNTHETIC_LAYOUT_ONLY',blocks:[{block_id:'both',function:3,start:0,count:2}],outputs:['temperature','humidity'].map((name,i)=>({channel_key:name,metric_code:41301+i,unit:i?'%VWC':'℃',block_id:'both',register_offset:i,data_type:'u16',byte_order:'AB',scale:.1,offset:0,reject_negative:false}))}
const models=[{organization_id:org,model_name:'合成温湿度探头（仅布局）',template}],points=[{point_id:'10000000-0000-4000-8000-000000000005',name:'合成较长测点名称'}]
const attempts:{path:string;method:string}[]=[],blockedReads:string[]=[]
function read(path:string):unknown{
 const route=path.split('?')[0]
 if(route.startsWith('/gateway-install'))return[{bundle_id:'layout-bundle',version:'1.1.0',target_hardware:'ED1-V1'}]
 if(route.includes('gateway-onboardings'))return[]
 if(route.includes('sensor-model'))return{published:models}
 if(route.includes('measurement-points'))return points
 if(route.endsWith('/configuration'))return{desired_revision:1,reported_revision:1,sync_status:'APPLIED',payload:JSON.stringify({...configuration,devices:[{asset_id:'10000000-0000-4000-8000-000000000006',point_id:points[0].point_id,bus_id:'rs485-1',modbus_address:1,interval_seconds:60,enabled:true,template,channels:template.outputs.map((output,i)=>({channel_id:'10000000-0000-4000-8000-00000000000'+(7+i),channel_key:output.channel_key,binding_revision:1,enabled:true}))}]}),node_id:'layout-node',binding_current:true}
 if(route.includes('address-changes'))return null
 if(route==='/gateway-app-releases')return[{version:'1.1.0',target_hardware:'ED1-V1'}]
 if(route.includes('app-deploy')||route.includes('/app'))return{deployment_version:2,deployment_id:'layout-deployment',status:'HEALTHY',active_version:'1.0.0',previous_version:'0.9.0',desired_version:'1.0.0',capability_ready:true,local_health:'HEALTHY',cloud_confirmation:false}
 return[]
}
Object.assign(adminApi,{mode:'api',read:async<T,>(path:string)=>read(path) as T,readPage:async<T,>(path:string)=>({data:read(path) as T,nextCursor:null}),mutate:async(path:string,method:string)=>{attempts.push({path,method});throw new Error('LAYOUT_ONLY_WRITE_BLOCKED')}})
Object.assign(GatewaySerial,{choosePort:async()=>{throw new Error('LAYOUT_ONLY_SERIAL_BLOCKED')}})
const originalFetch=window.fetch.bind(window)
window.fetch=(input,init)=>{const url=new URL(typeof input==='string'?input:input instanceof URL?input.href:input.url,location.href);if(url.pathname.startsWith('/api/')){const method=init?.method??(input instanceof Request?input.method:'GET');if(method==='GET'&&url.pathname.endsWith('/settings'))return Promise.resolve(new Response(JSON.stringify({data:{station_id:base,organization_id:org,business_timezone:'Asia/Shanghai',version:1}}),{status:200,headers:{'Content-Type':'application/json'}}));if(!['GET','HEAD'].includes(method))attempts.push({path:url.pathname,method});else blockedReads.push(url.pathname);return Promise.reject(new Error('LAYOUT_ONLY_NETWORK_BLOCKED'))}return originalFetch(input,init)}
Object.assign(window,{__layoutWriteAttempts:attempts,__layoutBlockedReads:blockedReads})
function Layout(){
 const allowed=['gateway-onboarding','sensor-config','gateway-apps'] as const
 const [view,setView]=useState<typeof allowed[number]>(()=>allowed.find(v=>v===new URLSearchParams(location.search).get('view'))??'gateway-onboarding')
 const [editor,setEditor]=useState(new URLSearchParams(location.search).get('editor')==='true')
 const pond=useMemo<AdminPondValue>(()=>({unit:{unit_id:unit,station_id:base,organization_id:org,code:'LAYOUT-POND',name:'合成布局塘口',status:'ACTIVE'},station,gateways:[gateway],gatewaysLoading:false,gatewaysError:'',canWrite:true,scope:{view},scopeKey:'layout-only:'+view,isCurrent:()=>true,refresh:()=>{}}),[view])
 return <div className="app-shell"><AdminSidebar page={view} availablePages={[...allowed]} onSelect={key=>{if(allowed.includes(key as typeof view)){setEditor(false);setView(key as typeof view)}}} footer={<span>合成布局，禁止写入</span>}/><div className="main-wrap"><header className="topbar"><strong>合成组件布局验证</strong><span>不是实际权限、设备或发布验收</span></header><main><p role="status" style={{padding:12,background:'#fff4d8',border:'1px solid #d5bb77'}}>仅合成数据与只读options；所有API写入、真实网络API、串口操作已封锁。</p><AdminPondContext.Provider value={pond}>{view==='gateway-onboarding'?<GatewayOnboardingWorkspace accountId="layout-only-account" station={station} roles={['PLATFORM_SUPER_ADMIN']} onReady={()=>{}}/>:view==='sensor-config'?<><SensorConfigurationWorkspace station={station} gateways={[gateway]} roles={['PLATFORM_SUPER_ADMIN']}/><button type="button" onClick={()=>setEditor(true)}>查看合成采集表单布局</button></>:<GatewayApplicationWorkspace station={station} gateways={[gateway]} roles={['PLATFORM_SUPER_ADMIN']}/>}</AdminPondContext.Provider></main></div>{editor&&<AdminPondContext.Provider value={pond}><CollectionEditor edit={{configuration:{node_id:'layout-node',buses:[{bus_id:'rs485-1',baudrate:9600,data_bits:8,parity:'N',stop_bits:1}],devices:[]},revision:1}} gatewayId={gw} stationId={base} models={models} points={points} metrics={[]} preferredTemplateKey="layout-model:1" onClose={()=>setEditor(false)} onSaved={()=>{throw new Error('LAYOUT_ONLY_WRITE_BLOCKED')}}/></AdminPondContext.Provider>}</div>
}
createRoot(document.getElementById('layout-root')!).render(<Layout/>)
