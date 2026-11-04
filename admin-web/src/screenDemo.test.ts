import {expect,it} from 'vitest'
import {buildScreenDemo,demoSeries} from './screenDemo'
it('keeps every generated reading attributed and explicitly synthetic',()=>{
 const first=buildScreenDemo({station_id:'wuhan',station_name:'武汉水产基地',station_type:'AQUACULTURE'},1700000000000)
 const second=buildScreenDemo({station_id:'yangjiang',station_name:'阳江水产基地',station_type:'AQUACULTURE'},1700000000000)
 expect(first.snapshot.truth_label).toBe('演练数据 · 非现场采样')
 expect(first.snapshot.observations).toHaveLength(4)
 expect(first.snapshot.observations?.every(row=>row.station_id==='wuhan'&&row.source_type==='TEST_GENERATOR'&&row.data_truth==='TEST_ONLY')).toBe(true)
 expect(first.snapshot.observations?.[0].value).not.toBe(second.snapshot.observations?.[0].value)
 expect(first.channels.every(channel=>channel.gateway_id==='demo:wuhan')).toBe(true)
 expect(demoSeries('wuhan',41201,24,1700000000000)).toHaveLength(49)
})
it('uses relevant demo metrics per base type without inventing installed devices',()=>{
 expect(buildScreenDemo({station_id:'crop',station_name:'种植',station_type:'CROP'}).metrics.some(row=>row.code===41301)).toBe(true)
 expect(buildScreenDemo({station_id:'pig',station_name:'养殖',station_type:'LIVESTOCK'}).metrics.every(row=>row.code>=41100&&row.code<41200)).toBe(true)
 expect(buildScreenDemo({station_id:'empty',station_name:'未接入'}).snapshot.devices).toBeUndefined()
})

it('uses protocol units for legacy collected rows while preserving correction overlays', async()=>{
 const {unpublishedTelemetry}=await import('./screenDemo')
 const source={station_id:'real',gateway_id:'g',sensor_id:'s',metric_code:41206,observed_at:'2026-10-04T00:00:00Z',original:{value_text:'5.2',source_type:'DEVICE',quality:'SUSPECT'},effective_overlay:{display_value:'5.1',quality:'BAD',invalidated:true}}
 const data=unpublishedTelemetry({station_id:'real',station_name:'真实水产基地'},[source])
 expect(data.snapshot.observations?.[0]).toMatchObject({value:'5.1',unit:'mg/L',quality:'BAD',invalidated:true,original:source.original})
 expect(data.demo).not.toBe(true)
})
