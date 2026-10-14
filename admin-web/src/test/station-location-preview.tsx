import { createRoot } from 'react-dom/client'
import { AssetWorkspace } from '../AssetWorkspace'
import GatewayStationCreate from '../GatewayStationCreate'
import type { AdminSnapshot } from '../types'
import { useState } from 'react'
import '../styles.css'
if(!import.meta.env.DEV || !['127.0.0.1','localhost'].includes(location.hostname)) throw new Error('Loopback preview only')
const data={organizations:[{id:'local-org',name:'本地验证公司',status:'ACTIVE',source:'ADMIN_MANAGED'}],stations:[],gateways:[],sensors:[],batches:[],protocolMetrics:[]} as unknown as AdminSnapshot
function Preview(){const [gateway,setGateway]=useState(false);return <main style={{padding:'24px'}}><p>本地表单验证：公司与建档请求为夹具，地图来自公共行政区数据，不创建真实基地。</p><button onClick={()=>setGateway(true)}>验证网关入口新建基地</button><AssetWorkspace kind="stations" data={data} roles={['PLATFORM_SUPER_ADMIN']} onRefresh={()=>{}}/>{gateway&&<GatewayStationCreate onCreated={()=>setGateway(false)} onClose={()=>setGateway(false)}/>}</main>}
createRoot(document.getElementById('root')!).render(<Preview/> )
