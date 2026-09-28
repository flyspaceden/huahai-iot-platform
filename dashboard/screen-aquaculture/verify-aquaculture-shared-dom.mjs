#!/usr/bin/env node
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import vm from 'node:vm';
import {AquacultureSharedClient} from './aquaculture-shared-client.js';
const require=createRequire(new URL('../../admin-web/package.json',import.meta.url));
const {JSDOM}=require('jsdom');
const stationId='db-yangjiang';
const fixture=(code='yangjiang_station_01')=>({station_id:stationId,station_code:code,source_type:'TEST_GENERATOR',data_truth:'TEST_ONLY',updated_at:'2026-09-07T09:40:00Z',units:[{
  id:'pompano-unit',station_id:stationId,species_name:'黄特鲳',unit_name:'阳江演示网箱',growth_stage:'成鱼',version:7,rule_version:3,run_id:'run-4',
  rule:{metric_key:'do',metric_name:'溶解氧',unit:'mg/L',min:5,max:null,duration_seconds:300,recovery_seconds:600,basis_note:'演示阈值，生产适用性待审核'},
  metrics:[{key:'do',name:'溶解氧',unit:'mg/L',value:5.8,min:5,max:null}],
  readings:[{id:'r1',offset_seconds:0,value:4.5,unit:'mg/L',quality:'GOOD'},{id:'r2',offset_seconds:600,value:5.8,unit:'mg/L',quality:'GOOD'}],
  evaluation:{status:'recovered',risk_status:'recovered',event_id:'event-4',last_value:5.8,triggered_at_seconds:300,recovered_at_seconds:600,transitions:[{type:'triggered',at_seconds:300},{type:'recovered',at_seconds:600}]},ack:null,
}]});
const dom=new JSDOM(readFileSync(new URL('./index.html',import.meta.url),'utf8'),{url:'http://127.0.0.1/?alerts=shared&station=yangjiang_station_01',runScripts:'outside-only',pretendToBeVisual:true});
const {window}=dom,doc=window.document,requests=[],instances=[];
let response=fixture(),defer=null;
window.matchMedia=()=>({matches:false});window.setInterval=()=>1;window.clearInterval=()=>{};
window.ResizeObserver=class {observe(){}disconnect(){}};window.requestAnimationFrame=fn=>fn();
window.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
window.HTMLDialogElement.prototype.close=function(){this.open=false;this.dispatchEvent(new window.Event('close'));};
window.fetch=async(url,options={})=>{requests.push({url:String(url),options});return {ok:false,status:503};};
window.AquacultureSharedClient=class extends AquacultureSharedClient {
  constructor(options){super({...options,fetcher:async(url,init)=>{requests.push({url:String(url),options:init});if(defer)return new Promise(resolve=>{defer.resolve=resolve;});return {ok:true,json:async()=>response};}});instances.push(this);}
};
const run=(file,wrapped=false)=>{const code=readFileSync(new URL(file,import.meta.url),'utf8').replace(/^import .*;\n/gm,'');vm.runInContext(wrapped?`(()=>{${code}\n})()`:code,dom.getInternalVMContext(),{filename:file});};
const flush=async()=>{for(let i=0;i<12;i++)await Promise.resolve();};
const q=selector=>{const node=doc.querySelector(selector);assert(node,`missing ${selector}`);return node;};
const click=selector=>q(selector).click();
try{
  run('./app.js');run('./aquaculture-shared.js',true);await flush();
  assert.equal(q('#siteSelect').value,'yangjiang','admin station code maps to dashboard selection');
  assert.equal(q('#aquaSharedStation').value,'yangjiang');assert(q('#aquaSharedDialog').open);
  const sharedRequests=()=>requests.filter(item=>item.url.endsWith('/aquaculture'));
  assert(sharedRequests().length>0);assert(sharedRequests().every(item=>item.url==='/api/iot/v1/stations/yangjiang_station_01/aquaculture'));
  assert.match(q('#aquaSharedPond').textContent,/阳江演示网箱/);
  assert.match(q('#aquaSharedMetrics').textContent,/5\.8 mg\/L/);
  assert.match(q('#aquaSharedVersion').textContent,/数据版本 7.*规则版本 3.*run-4/);
  assert.match(q('#aquaSharedAck').textContent,/已恢复.*未登记确认/);
  response=fixture();response.units[0].evaluation.status='critical';response.units[0].evaluation.risk_status='critical';click('#aquaSharedRefresh');await flush();
  assert.equal(q('.aqua-entry').dataset.risk,'critical','unacknowledged severe rule marks the screen entry');
  assert.equal(q('#aquaSharedMetrics .aqua-metric').dataset.pulse,'true','only severe unacknowledged metric pulses');
  click('#aquaSharedRefresh');await flush();assert.equal(q('#aquaSharedMetrics .aqua-metric').dataset.pulse,'false','polling does not restart a severe pulse');
  assert.doesNotMatch(q('#aquaSharedAck').textContent,/待后台确认/);
  assert.equal(q('#aquaSharedChart svg').getAttribute('role'),'img');
  assert.match(q('#aquaSharedTimeline').textContent,/09:05.*09:10/);
  assert(![...doc.querySelectorAll('#aquaSharedDialog button')].some(button=>/应用|确认巡检|保存/.test(button.textContent)),'public view offers no mutations');
  // Inconsistent unit scope is rejected; previously rendered snapshot remains explicitly stale.
  response=fixture();response.units[0].station_id='other-base';click('#aquaSharedRefresh');await flush();
  assert.match(q('.aqua-summary').textContent,/不可用/);assert.match(q('#aquaSharedSync').textContent,/已过期/);
  assert.equal(q('#aquaSharedStatus').textContent,'结果已过期');
  assert.match(q('#aquaSharedPond').textContent,/阳江演示网箱/);
  // Switch station to clear the old snapshot; malformed metric arrays must not partially render.
  response=fixture('aquaculture_station_01');response.units[0].metrics=null;q('#siteSelect').value='aquaculture';q('#siteSelect').dispatchEvent(new window.Event('change',{bubbles:true}));await flush();
  assert.match(q('.aqua-summary').textContent,/不可用/);assert(q('#aquaSharedWorkspace').hidden);
  assert.equal(q('#aquaSharedUnits').children.length,0);
  // Re-read valid data, then close with an in-flight request: no late result may reopen/update view.
  response=fixture('aquaculture_station_01');click('#aquaSharedRefresh');await flush();assert(!q('#aquaSharedWorkspace').hidden);
  assert.notEqual(instances[0].timer,null,'visible view schedules polling');
  defer={};click('#aquaSharedRefresh');await flush();const activeRequest=sharedRequests().at(-1);
  const before=q('#aquaSharedVersion').textContent;click('#aquaSharedClose');
  assert.equal(instances[0].timer,null);assert(activeRequest.options.signal.aborted);assert(!q('#aquaSharedDialog').open);
  const newer=fixture();newer.units[0].version=99;defer.resolve({ok:true,json:async()=>newer});await flush();
  assert.equal(q('#aquaSharedVersion').textContent,before,'closed view ignores late response');
  assert(requests.every(item=>!item.options.method||item.options.method==='GET'),'all observed requests read-only');
  console.log('PASS shared DOM: real app mapping, full unit rendering, recovered acknowledgment, rejected malformed scope/metrics, read-only controls and close cancellation');
}finally{for(const client of instances)client.stop();await flush();window.close();}
