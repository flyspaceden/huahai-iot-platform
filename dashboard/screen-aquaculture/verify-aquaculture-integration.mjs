#!/usr/bin/env node
// DOM integration against the real dashboard; no network or production writes.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import vm from 'node:vm';
import {species,stages,readingsFor} from './aquaculture-demo-data.js';
import {evaluate,ruleFor} from './aquaculture-alert-engine.js';
const require=createRequire(new URL('../../admin-web/package.json',import.meta.url));
const {JSDOM}=require('jsdom');
const dom=new JSDOM(readFileSync(new URL('./index.html',import.meta.url),'utf8'),{
  url:'http://127.0.0.1/',runScripts:'outside-only',pretendToBeVisual:true,
});
const {window}=dom, doc=window.document;
const intervals=new Map();let nextTimer=0, hidden=false;
window.matchMedia=()=>({matches:false});
window.setInterval=(callback,delay)=>{const id=++nextTimer;intervals.set(id,{callback,delay});return id;};
window.clearInterval=id=>intervals.delete(id);
const requests=[];
window.fetch=async(url,options={})=>{requests.push({url:String(url),method:options.method??'GET'});return {ok:false,status:503};};
window.ResizeObserver=class {observe(){} disconnect(){}};
window.requestAnimationFrame=callback=>callback();
Object.defineProperty(doc,'hidden',{configurable:true,get:()=>hidden});
window.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
window.HTMLDialogElement.prototype.close=function(){this.open=false;this.dispatchEvent(new window.Event('close'));};
const run=(code,name)=>vm.runInContext(code,dom.getInternalVMContext(),{filename:name});
const withoutImports=code=>code.replace(/^import .*;\n/gm,'');
const q=selector=>{const element=doc.querySelector(selector);assert(element,`missing ${selector}`);return element;};
const click=selector=>q(selector).click();
const text=selector=>q(selector).textContent;
const selectedFish=()=>q('#aquaFishTabs [aria-pressed="true"]').dataset.fish;
const stage=()=>q('#aquaStages [aria-pressed="true"]').dataset.stage;
const selectSite=site=>{q('#siteSelect').value=site;q('#siteSelect').dispatchEvent(new window.Event('change',{bubbles:true}));};
const tickPlayback=()=>{for(const [id,timer] of [...intervals])if(timer.delay===3000&&intervals.has(id))timer.callback();};
const playbackTimers=()=>[...intervals.values()].filter(timer=>timer.delay===3000).length;
try {
  run(withoutImports(readFileSync(new URL('./app.js',import.meta.url),'utf8')),'app.js');
  // Capture per-station DOM values before the water demo is loaded.
  const baseline=new Map();
  const originalCounts=['registeredCount','connectedCount','gatewayCount','metricCount','attentionCount'].map(id=>text('#'+id));
  for(const site of ['aquaculture','yangjiang','guilin','crop']){
    selectSite(site);baseline.set(site,text('#metricCards'));
  }
  selectSite('aquaculture');
  Object.assign(window,{species,stages,readingsFor,evaluate,ruleFor});
  run(`(()=>{${withoutImports(readFileSync(new URL('./aquaculture-alert-demo.js',import.meta.url),'utf8'))}\n})()`,'aquaculture-alert-demo.js');
  assert.equal(text('#metricCards'),baseline.get('aquaculture'),'loading demo preserves dashboard KPIs');
  assert.match(text('.aqua-disclosure'),/不代表现场采样/);
  assert.match(text('.aqua-source'),/演示/);
  click('.aqua-top');assert.equal(q('#aquaDialog').open,true);
  selectSite('yangjiang');assert.equal(selectedFish(),'pompano','dropdown selects corresponding fish');
  click('.map-marker[data-site="guilin"]');assert.equal(selectedFish(),'mahseer','map selects corresponding fish');
  assert.equal(q('#siteSelect').value,'guilin');
  click('[data-fish="mandarin"]');assert.equal(q('#siteSelect').value,'aquaculture','fish switches dashboard station');
  assert.equal(q('.map-marker[data-site="aquaculture"]').getAttribute('aria-pressed'),'true');
  selectSite('aquaculture');assert.equal(selectedFish(),'mandarin','same-station refresh preserves selected fish');
  click('[data-fish="eel"]');selectSite('aquaculture');assert.equal(selectedFish(),'eel','same-station eel remains selected');
  selectSite('crop');assert.equal(q('#siteSelect').value,'crop','opening demo must not silently switch nonmatching station');
  assert.match(text('#aquaContext'),/无|未|没有/,'nonmatching station has explicit absence notice');
  assert.match(text('#aquaContext'),/演示|水产/);
  for(const site of ['aquaculture','yangjiang','guilin','crop']){
    selectSite(site);assert.equal(text('#metricCards'),baseline.get(site),`${site} dashboard KPIs unchanged by demo`);
  }
  click('[data-fish="eel"]');click('[data-stage="active"]');click('#aquaAck');
  assert.match(text('#aquaAckState'),/已记录|已确认/);
  assert.equal(text('#aquaStatus'),'持续预警','acknowledgment does not resolve water risk');
  assert.equal(q('#aquaAck').disabled,true,'same event cannot be acknowledged twice');
  click('[data-stage="recovering"]');assert.match(text('#aquaEventTitle'),/读数已回到恢复范围/);
  assert.doesNotMatch(text('#aquaEventTitle'),/偏高|偏低/);
  click('[data-stage="recovered"]');assert.equal(text('#aquaStatus'),'已恢复');
  const previousRun=text('#aquaRun');
  click('[data-stage="stale"]');assert.equal(text('#aquaStatus'),'采样中断');
  assert.notEqual(text('#aquaRun'),previousRun,'backward-time branch starts a new playback run');
  assert.equal(q('#aquaAck').disabled,false,'new run clears previous confirmation');
  assert.doesNotMatch(text('#aquaAckState'),/已记录巡检|已确认/);
  assert.doesNotMatch(text('#aquaTimeline'),/已确认：/,'old run actions are absent');
  // Record an inspection during recovery: its timestamp must follow recovery start.
  click('#aquaReset');click('[data-stage="recovering"]');click('#aquaAck');click('[data-stage="recovered"]');
  const log=[...q('#aquaTimeline').children].map(item=>item.textContent);
  const inspection=log.findIndex(line=>/已确认|巡检|安排现场/.test(line));
  const recovery=log.findIndex(line=>/09:30.*恢复/.test(line));
  assert(inspection>=0&&recovery>=0,'timeline includes recovery and inspection evidence');
  assert(inspection>=recovery,'inspection during recovery is not inserted before recovery start');
  const times=log.map(line=>line.match(/(\d{2}):(\d{2})/)).filter(Boolean).map(match=>Number(match[1])*60+Number(match[2]));
  assert.equal(times.length,log.length,'every event and inspection has a replay timestamp');
  assert.deepEqual(times,[...times].sort((a,b)=>a-b),'timeline is chronological');
  click('#aquaPlay');assert.equal(stage(),'normal','full playback always starts at normal');
  assert.equal(text('#aquaPlay'),'暂停回放');assert.equal(playbackTimers(),1);
  for(const expected of ['candidate','active','critical','recovering','recovered']){
    tickPlayback();assert.equal(stage(),expected,`playback reaches ${expected}`);
  }
  assert.equal(playbackTimers(),0,'playback stops on recovery');
  assert.match(text('#aquaPlay'),/完整回放.*正常至恢复/);
  click('#aquaPlay');tickPlayback();click('#aquaClose');const closedStage=stage();
  assert.equal(q('#aquaDialog').open,false);assert.equal(playbackTimers(),0,'closing pauses playback');
  tickPlayback();assert.equal(stage(),closedStage);
  click('.aqua-top');click('#aquaPlay');tickPlayback();hidden=true;doc.dispatchEvent(new window.Event('visibilitychange'));
  const backgroundStage=stage();assert.equal(playbackTimers(),0,'backgrounding pauses playback');
  tickPlayback();assert.equal(stage(),backgroundStage);hidden=false;doc.dispatchEvent(new window.Event('visibilitychange'));
  assert.equal(playbackTimers(),0,'foregrounding requires explicit replay restart');
  assert.deepEqual(['registeredCount','connectedCount','gatewayCount','metricCount','attentionCount'].map(id=>text('#'+id)),originalCounts,'all overview counters remain unchanged');
  assert.ok(requests.every(r=>r.method==='GET'),'demo emits no write requests');
  console.log('PASS: real dashboard dropdown/map/fish integration, source/KPI isolation, lifecycle logs and replay pause behavior');
} finally {await Promise.resolve();window.close();}
