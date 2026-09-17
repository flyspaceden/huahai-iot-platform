import assert from 'node:assert/strict';
import {HuahaiDashboardClient} from './huahai-dashboard-client.js';
let seq=0;
const timers=new Map(),requests=[];
globalThis.window={location:{origin:'https://huahainongke.com'},
 setTimeout(fn,ms){const id=++seq;timers.set(id,{fn,ms});return id;},
 clearTimeout(id){timers.delete(id);}};
globalThis.WebSocket=class{close(){this.closed=true;}};
globalThis.fetch=async url=>{
 requests.push(String(url));
 let body=[];
 if(String(url).endsWith('/metrics')) body=[
  {code:41301,storage:['tdengine'],display_interval_seconds:1800},
  {code:41302,storage:['tdengine'],display_interval_seconds:1800}];
 return {ok:true,json:async()=>body};
};
const deltas=[];
const client=new HuahaiDashboardClient({stationId:'yangjiang_field_01',onDelta:e=>deltas.push(e)});
await client.start();
assert.equal([...timers.values()].filter(t=>t.ms===30000).length,1);
assert.equal([...timers.values()].filter(t=>t.ms===1800000).length,0);
const [id,timer]=[...timers].find(([,t])=>t.ms===30000);
timers.delete(id);await timer.fn();
assert(requests.some(url=>url.endsWith('/latest?codes=41301,41302')));
assert.equal(deltas.at(-1).event,'telemetry.snapshot');
assert.equal([...timers.values()].filter(t=>t.ms===30000).length,1);
client.stop();assert.equal(timers.size,0);
console.log('REFRESH_30_SECONDS_OK: actual polling, reschedule, stop; independent of 1800s metadata');
