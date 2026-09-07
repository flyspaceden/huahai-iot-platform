import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import {species,stages,readingsFor} from './aquaculture-demo-data.js';
import {evaluate,ruleFor} from './aquaculture-alert-engine.js';
const expected=['normal','candidate','active','critical','recovering','recovered','stale'];
for(const fish of species){
  for(const [i,s] of stages.entries()){
    const r=evaluate(readingsFor(fish,s.end),ruleFor(fish),(s.end*5+(s.stale?10:0))*60000);
    assert.equal(r.status,expected[i],`${fish.name}/${s.label}`);
  }
}
const fish=species[0],rule=ruleFor(fish),rows=readingsFor(fish,4);
assert.equal(evaluate([rows[2],rows[2]],rule,rows[2].at).status,'candidate','duplicate cannot confirm');
assert.equal(evaluate([...rows].reverse(),rule,rows.at(-1).at).eventId,evaluate(rows,rule,rows.at(-1).at).eventId,'late order deterministic');
assert.equal(evaluate([{...rows[2],value:8}],rule,rows[2].at).status,'attention','inclusive boundary outside ideal is attention');
assert.equal(evaluate([{...rows[2],value:8.4}],rule,rows[2].at).status,'critical','critical first point');
assert.equal(evaluate([rows[2],{...rows[3],at:rows[2].at+20*60000}],rule,rows[2].at+20*60000).status,'candidate','gap resets persistence');
assert.equal(evaluate(rows,rule,40*60000).riskStatus,'active','stale preserves active risk');
assert.equal(evaluate([],rule,0).status,'stale','no data not healthy');
assert.equal(evaluate([{...rows[0],quality:'BAD'}],rule,0).status,'quality','bad data not healthy');
assert.equal(evaluate(readingsFor(fish,6),rule,30*60000).status,'recovering','single recovery not resolution');
assert.equal(evaluate(rows,rule,rows.at(-1).at).eventId,evaluate([...rows,rows.at(-1)],rule,rows.at(-1).at).eventId,'event dedup');
const require=createRequire(new URL('../../admin-web/package.json',import.meta.url));
const {JSDOM}=require('jsdom');
const dom=new JSDOM('<div class="alerts-panel"></div><div class="header-actions"></div><strong id="headerSiteName">武汉</strong><select id="siteSelect"><option value="aquaculture">武汉</option><option value="yangjiang">阳江</option><option value="guilin">桂林</option></select>',{url:'https://huahainongke.com/screen/',runScripts:'outside-only'});
const code=readFileSync(new URL('./aquaculture-alert-demo.js',import.meta.url),'utf8').replace(/^import .*;\n/gm,'');
dom.window.species=species;dom.window.stages=stages;dom.window.readingsFor=readingsFor;dom.window.evaluate=evaluate;dom.window.ruleFor=ruleFor;
dom.window.HTMLDialogElement.prototype.showModal=function(){this.open=true};dom.window.HTMLDialogElement.prototype.close=function(){this.open=false;this.dispatchEvent(new dom.window.Event('close'))};
dom.window.eval(code);
const doc=dom.window.document;
assert.equal(doc.querySelector('#aquaStatus').textContent,'持续预警');
doc.querySelector('#aquaAck').click();assert.match(doc.querySelector('#aquaAckState').textContent,/已记录巡检/);assert.equal(doc.querySelector('#aquaStatus').textContent,'持续预警');
doc.querySelector('[data-fish=pompano]').click();assert.equal(doc.querySelector('#siteSelect').value,'yangjiang');assert.equal(doc.querySelector('#aquaStatus').textContent,'严重');
doc.querySelector('[data-stage=recovered]').click();assert.equal(doc.querySelector('#aquaStatus').textContent,'已恢复');
doc.querySelector('[data-stage=stale]').click();assert.equal(doc.querySelector('#aquaStatus').textContent,'采样中断');
doc.querySelector('#aquaReset').click();assert.equal(doc.querySelector('#aquaStatus').textContent,'正常');
assert.match(doc.querySelector('.aqua-disclosure').textContent,/不代表现场采样/);
dom.window.close();
console.log('PASS: 28 species/scenario cases, 10 engine edge checks, UI acknowledgment/base-link/recovery/stale/reset and source labeling.');
