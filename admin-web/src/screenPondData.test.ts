import { expect,it } from 'vitest'
import { parseScreenPondHistoryChannels,parseScreenPondCatalog,parseScreenPondCritical,parseScreenPondSeries,parseScreenPondSnapshot } from './screenPondData'
import { pondCatalog,pondCritical,pondIds,pondSnapshot } from './screenPond.fixtures'
it('只接受当前认证公司基地的完整唯一塘目录，不把部分列表当授权交集',()=>{const c=pondCatalog();expect(parseScreenPondCatalog(c,pondIds.base,pondIds.organization)).toBe(c);for(const bad of [{...c,complete:false},{...c,total:3},{...c,items:[c.items[0],c.items[0]]},{...c,viewer_id:'姓名'},{...c,station_id:pondIds.baseB}])expect(()=>parseScreenPondCatalog(bad,pondIds.base,pondIds.organization)).toThrow();expect(()=>parseScreenPondCatalog(c,pondIds.base,pondIds.baseB)).toThrow()})
it('主塘snapshot验证scope/塘/指标与真实采样字段，不接受跨塘预警或demo',()=>{const c=pondCatalog(),s=pondSnapshot();expect(parseScreenPondSnapshot(s,c,pondIds.a)).toBe(s);for(const bad of [{...s,unit_id:pondIds.b},{...s,scope_fingerprint:'b'.repeat(64)},{...s,viewer_id:pondIds.viewerB},{...s,alerts:[{...s.alerts[0],unit_id:pondIds.b}]},{...s,observations:[{...s.observations[0],source_type:'TEST_GENERATOR'}]},{...s,channels:[{...s.channels[0],point_id:undefined}]}])expect(()=>parseScreenPondSnapshot(bad,c,pondIds.a)).toThrow();expect(parseScreenPondSnapshot({...s,module_status:{...s.module_status,alerts:'FORBIDDEN'},alert_page:null,alerts:[]},c,pondIds.a).alert_page).toBeNull()})
it('其他塘紧急仅限同基地其他授权塘ACTIVE CRITICAL非测试，主塘不可混入',()=>{const c=pondCatalog(),s=pondCritical(pondIds.a);expect(parseScreenPondCritical(s,c,pondIds.a)).toBe(s);for(const patch of [{severity:'WARNING'},{status:'RECOVERED'},{unit_id:pondIds.a},{station_id:pondIds.baseB},{unit_id:pondIds.asset},{test_only:true},{source_type:'TEST_GENERATOR'}])expect(()=>parseScreenPondCritical({...s,items:[{...s.items[0],...patch}]},c,pondIds.a)).toThrow();expect(()=>parseScreenPondCritical({...s,excluded_unit_id:null},c,pondIds.a)).toThrow()})
it('series严格绑定塘和四重通道身份，只有每桶末次实测，不冒充均值或总样本数',()=>{const c=pondCatalog(),s=pondSnapshot(),identity={point_id:pondIds.point,gateway_id:pondIds.gateway,channel_id:pondIds.channel,metric_code:41206,output_unit:'mg/L',unregistered_source:false,physical_asset_id:pondIds.asset,asset_id:pondIds.asset},result={...c,unit_id:pondIds.a,requested_identity:{...identity},items:s.observations,aggregated:false,module_status:'OK',aggregation_method:'LAST_OBSERVATION_PER_BUCKET',sampling:'LAST_OBSERVATION_PER_BUCKET'};expect(parseScreenPondSeries(result,c,pondIds.a,identity)).toBe(result);for(const bad of [{...result,aggregation_method:'MEAN'},{...result,aggregated:true},{...result,unit_id:pondIds.b},{...result,items:[{...s.observations[0],point_id:pondIds.asset}]}])expect(()=>parseScreenPondSeries(bad,c,pondIds.a,identity)).toThrow()})
it('受限channel名称和legacy设备复合键都是合法身份，不误限定为UUID',()=>{const c=pondCatalog(),s=pondSnapshot();s.channels[0].channel_id='oxygen.water-1:primary';s.observations[0].channel_id='oxygen.water-1:primary';s.devices[0].equipment_id=pondIds.gateway+':legacy-asset';expect(parseScreenPondSnapshot(s,c,pondIds.a)).toBe(s);for(const id of ['','空 格','/escape','a'.repeat(129)]){expect(()=>parseScreenPondSnapshot({...s,channels:[{...s.channels[0],channel_id:id}]},c,pondIds.a)).toThrow()}})
it('仅目录和快照一致证明TEST_ONLY生成基地时显示已存合成样本，现场不混入',()=>{const c=pondCatalog(),s=pondSnapshot();c.data_truth='TEST_ONLY';c.source_type='TEST_GENERATOR';c.test_only=true;c.synthetic_observations_allowed=true;c.truth_label='本地合成数据，不代表现场测量';c.station={...c.station,data_truth:c.data_truth,source_type:c.source_type};expect(parseScreenPondCatalog(c,pondIds.base)).toBe(c);const sample={...s,...c,unit_id:pondIds.a,unit:s.unit,observations:[{...s.observations[0],source_type:'TEST_GENERATOR',test_only:true,control_eligible:false}]};expect(parseScreenPondSnapshot(sample,c,pondIds.a)).toBe(sample);expect(()=>parseScreenPondSnapshot({...sample,test_only:false},c,pondIds.a)).toThrow();expect(()=>parseScreenPondSnapshot({...s,observations:sample.observations},pondCatalog(),pondIds.a)).toThrow();expect(()=>parseScreenPondCatalog({...c,synthetic_observations_allowed:false},pondIds.base)).toThrow()})
it('历史null实物来源与后来UUID来源必须明确区分，错误echo或混入注册实物不通过',()=>{const c=pondCatalog(),s=pondSnapshot(),identity={point_id:pondIds.point,gateway_id:pondIds.gateway,channel_id:pondIds.channel,metric_code:41206,output_unit:'mg/L',unregistered_source:true,asset_id:pondIds.asset},result={...c,unit_id:pondIds.a,requested_identity:{...identity,physical_asset_id:null},items:s.observations.map(row=>({...row,physical_asset_id:null})),aggregated:false,module_status:'OK',aggregation_method:'LAST_OBSERVATION_PER_BUCKET',sampling:'LAST_OBSERVATION_PER_BUCKET'};expect(parseScreenPondSeries(result,c,pondIds.a,identity)).toBe(result);expect(()=>parseScreenPondSeries({...result,requested_identity:{...result.requested_identity,unregistered_source:false}},c,pondIds.a,identity)).toThrow();expect(()=>parseScreenPondSeries({...result,items:s.observations},c,pondIds.a,identity)).toThrow();expect(()=>parseScreenPondSeries(result,c,pondIds.a,{...identity,physical_asset_id:pondIds.asset})).toThrow()})

it('索引更新状态必须明确不完整且没有数据，不能冒充空的完整查询',()=>{
 const c=pondCatalog(),s=pondSnapshot(),window={start:'2026-11-01T00:00:00Z',end:'2026-11-08T00:00:00Z'}
 const catalog={...c,unit_id:pondIds.a,retrieved_at:window.end,time_from:window.start,time_to:window.end,items:[],complete:false,read_only:true,module_status:'UPDATING'}
 expect(parseScreenPondHistoryChannels(catalog,c,pondIds.a,window)).toBe(catalog)
 for(const bad of [{...catalog,complete:true},{...catalog,items:s.channels},{...catalog,module_status:'NO_DATA'}])expect(()=>parseScreenPondHistoryChannels(bad,c,pondIds.a,window)).toThrow()
 const identity={point_id:pondIds.point,gateway_id:pondIds.gateway,channel_id:pondIds.channel,metric_code:41206,output_unit:'mg/L',unregistered_source:false,physical_asset_id:pondIds.asset,asset_id:pondIds.asset}
 const series={...c,unit_id:pondIds.a,requested_identity:identity,items:[],complete:false,module_status:'UPDATING',aggregated:false,sampling:'LAST_OBSERVATION_PER_BUCKET',aggregation_method:'LAST_OBSERVATION_PER_BUCKET'}
 expect(parseScreenPondSeries(series,c,pondIds.a,identity)).toBe(series)
 for(const bad of [{...series,complete:true},{...series,complete:undefined},{...series,items:s.observations},{...series,module_status:'NO_DATA'}])expect(()=>parseScreenPondSeries(bad,c,pondIds.a,identity)).toThrow()
})

it('历史目录绑定账号、配置、塘和完整时间窗，不接受截断或非授权来源',()=>{
 const c=pondCatalog(),window={start:'2026-11-01T00:00:00Z',end:'2026-11-02T00:00:00Z'}
 const r={...c,unit_id:pondIds.a,retrieved_at:new Date().toISOString(),time_from:window.start,time_to:window.end,items:pondSnapshot().channels,complete:true,read_only:true,module_status:'OK'}
 expect(parseScreenPondHistoryChannels(r,c,pondIds.a,window)).toBe(r)
 for(const bad of [{...r,unit_id:pondIds.b},{...r,viewer_id:pondIds.viewerB},{...r,revision_id:pondIds.asset},{...r,time_to:'2026-11-02T01:00:00Z'},{...r,complete:false},{...r,items:Array(1001).fill(r.items[0])},{...r,module_status:'FORBIDDEN'},{...r,items:[]}])expect(()=>parseScreenPondHistoryChannels(bad,c,pondIds.a,window)).toThrow()
})


it('8954真实目录允许空塘编号，仍核对身份与必需字段', async () => {
 const raw=(await import('./test/fixtures/screen-pond-null-code.json')).default
 const value=parseScreenPondCatalog(raw,raw.station_id)
 expect(value.items.map(item=>item.name)).toEqual(['演练A塘','演练B塘','演练C塘'])
 expect(value.items.every(item=>item.code===null)).toBe(true)
 for(const patch of [{code:7},{code:undefined},{unit_id:'wrong'},{name:null}])expect(()=>parseScreenPondCatalog({...raw,items:[{...raw.items[0],...patch}],total:1},raw.station_id)).toThrow()
 expect(()=>parseScreenPondCatalog({...raw,station_id:'20000000-0000-4000-8000-000000000002'},raw.station_id)).toThrow()
 expect(()=>parseScreenPondCatalog({...raw,items:[raw.items[0],raw.items[0]],total:2},raw.station_id)).toThrow()
})

it('地块没有塘口编号（pond_code 为 null）的紧急预警有效；编号是别的类型或缺失仍不接受',()=>{
 const c=pondCatalog(),s=pondCritical(),item={...s.items[0],pond_code:null},ok={...s,items:[item]}
 expect(parseScreenPondCritical(ok,c,'')).toBe(ok)
 for(const pond_code of [undefined,35])expect(()=>parseScreenPondCritical({...s,items:[{...item,pond_code}]},c,'')).toThrow()
})
