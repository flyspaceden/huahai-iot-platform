import {expect,it} from 'vitest'
import {stationActivity,STATION_ACTIVITY_WINDOW_MS} from './stationActivity'
import type {Gateway,Station,TelemetryRecord} from './types'
const now=Date.parse('2026-10-09T10:00:00+08:00')
const station:Station={code:'own',name:'示例基地',organization:'华海',status:'ACTIVE',source:'DEVICE',freshness:'刚刚',gatewayCount:1,sensorCount:0}
const gateway:Gateway={id:'g',code:'g',name:'g',stationCode:'own',serialNo:'s',status:'正常',firmware:'2',lastSeen:'最后数据待核验',source:'DEVICE'}
const fact:TelemetryRecord={id:'t',stationCode:'own',sensorCode:'p',gatewayId:'g',channelId:'c',metric:'溶解氧',value:'3.92',observedAt:'2026-10-09T09:59:50+08:00',kind:'实时',source:'DEVICE'}
const availability={gateways:true,telemetry:true}
it('recognizes fresh V2 device readings with zero legacy sensor registry entries',()=>{
 expect(stationActivity(station,[gateway],[fact],availability,now).label).toBe('在线')
})
it('does not promote old readings, future timestamps, or registration alone to online',()=>{
 expect(stationActivity(station,[gateway],[{...fact,observedAt:new Date(now-STATION_ACTIVITY_WINDOW_MS-1).toISOString()}],availability,now).label).toBe('数据较早')
 expect(stationActivity(station,[gateway],[{...fact,observedAt:new Date(now+3600000).toISOString()}],availability,now).label).toBe('数据较早')
 expect(stationActivity(station,[gateway],[],availability,now).label).toBe('等待采样')
})
it('never uses another base or test/manual records as device liveness evidence',()=>{
 for(const row of [{...fact,stationCode:'foreign'},{...fact,gatewayId:undefined},{...fact,source:'TEST_GENERATOR' as const},{...fact,source:'MANUAL' as const}])expect(stationActivity(station,[gateway],[row],availability,now).label).toBe('等待采样')
 expect(stationActivity({...station,source:'TEST_GENERATOR'},[gateway],[{...fact,source:'TEST_GENERATOR'}],availability,now).label).toBe('测试数据')
})
it('distinguishes communication from sampling, missing reads, and isolation',()=>{
 expect(stationActivity(station,[{...gateway,lastSeen:fact.observedAt}],[],availability,now).label).toBe('通信在线')
 expect(stationActivity(station,[{...gateway,status:'已隔离'}],[fact],availability,now).label).toBe('网关已隔离')
 expect(stationActivity(station,[gateway],[fact],{gateways:true,telemetry:false},now).label).toBe('待核验')
 expect(stationActivity(station,[],[],availability,now).label).toBe('尚未接入')
})
it('respects disabled station records and does not use an isolated gateway reading',()=>{
 expect(stationActivity({...station,status:'INACTIVE'},[gateway],[fact],availability,now).label).toBe('已停用')
 expect(stationActivity(station,[gateway,{...gateway,id:'isolated',status:'已隔离'}],[{...fact,gatewayId:'isolated'}],availability,now).label).toBe('等待采样')
})
