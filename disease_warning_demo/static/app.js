const $ = id => document.getElementById(id)
const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]))
const labels = {pass:'符合此条款',breach:'条款不符合',insufficient:'数据不足',high:'建议调查',watch:'关注',low:'线索较低'}
let scenarios = []
let state = null
let playing = null
let busy = false

async function request(path, method = 'GET', body) {
  const response = await fetch(path, {method, headers: body ? {'Content-Type':'application/json'} : {}, body: body ? JSON.stringify(body) : undefined})
  if (!response.ok) {
    let data = {}
    try { data = await response.json() } catch {}
    throw new Error(typeof data.detail === 'string' ? data.detail : `请求失败 (${response.status})`)
  }
  return response.json()
}

function error(message) { const banner=$('error-banner');banner.textContent=message;banner.hidden=false }
function clearError() { $('error-banner').hidden=true }
function halt() { if (playing) clearInterval(playing);playing=null;$('play-button').textContent='自动播放' }
function selectedSector() { return state?.sector || 'aquaculture' }

function updateScenarios(sector) {
  const available = scenarios.filter(row => row.sector === sector)
  const current = $('scenario-select').value
  $('scenario-select').innerHTML=available.map(row => `<option value="${escapeHtml(row.id)}">${escapeHtml(row.label)}</option>`).join('')
  $('scenario-select').value = available.some(row => row.id === current) ? current : available[0]?.id
  updateScenarioSummary()
}

function updateScenarioSummary() {
  const selected=scenarios.find(row=>row.id===$('scenario-select').value)
  $('scenario-summary').textContent=selected?.summary || ''
}

function renderChart(payload) {
  const key=payload.sector==='aquaculture'?'do':'leaf_wet_hours'
  const unit=payload.sector==='aquaculture'?'mg/L':'小时'
  const label=payload.sector==='aquaculture'?'溶解氧':'叶面湿润时长'
  const threshold=payload.sector==='aquaculture'?5:6
  const upper=payload.sector==='aquaculture'?8:10
  const rows=payload.trace
  const W=680,H=173,left=38,right=12,top=16,bottom=29
  const innerW=W-left-right,innerH=H-top-bottom
  const x=i=>left+(rows.length===1?0:i*innerW/(rows.length-1))
  const y=value=>top+(upper-Math.max(0,Math.min(upper,value)))*innerH/upper
  let lines=[];let segment=[]
  rows.forEach((row,i)=>{
    const value=row.quality?.[key] && row.quality[key]!=='GOOD'?null:row.values[key]
    if (value==null) {if(segment.length)lines.push(segment);segment=[]}
    else segment.push([x(i),y(value)])
  })
  if(segment.length)lines.push(segment)
  const poly=lines.map(part=>`<polyline fill="none" stroke="#177c74" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round" points="${part.map(p=>p.join(',')).join(' ')}"/>`).join('')
  const guide=`<line x1="${left}" x2="${W-right}" y1="${y(threshold)}" y2="${y(threshold)}" stroke="#c6943b" stroke-width="1.1" stroke-dasharray="5 5"/>`
  const area=payload.sector==='aquaculture'?'国标5 mg/L参考线；24小时要求另见下方':'6小时为本DEMO暖湿观察假设'
  $('trace-caption').textContent=`${label}（${unit}） · ${area}`
  const tick=[0,Math.floor((rows.length-1)/2),rows.length-1].map(i=>`<text x="${x(i)}" y="${H-5}" text-anchor="${i===0?'start':i===rows.length-1?'end':'middle'}">${escapeHtml(rows[i].at.slice(5,16).replace('T',' '))}</text>`).join('')
  $('chart').innerHTML=`<svg role="img" aria-label="${escapeHtml(label)}过去${rows.length}小时曲线" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none"><line x1="${left}" x2="${W-right}" y1="${y(0)}" y2="${y(0)}" stroke="#d4e1dc"/><text x="0" y="${top+4}">${upper}</text><text x="9" y="${y(0)}">0</text>${guide}<text x="${W-right}" y="${y(threshold)-6}" text-anchor="end">${threshold}</text>${poly}${tick}</svg>`
}

function renderRules(payload) {
  $('rule-list').innerHTML=payload.rules.map(rule=>`<article class="rule-row ${escapeHtml(rule.status)}"><div><span class="state-chip">${labels[rule.status]}</span><h3>${escapeHtml(rule.label)}</h3><small>${escapeHtml(rule.source.id)} · ${escapeHtml(rule.source.clause)}</small></div><div><p>${escapeHtml(rule.detail)}</p><a href="${escapeHtml(rule.source.url)}" target="_blank" rel="noopener noreferrer">核对标准原文</a></div></article>`).join('')
  $('scope-note').textContent=payload.scope_note+' '+payload.simulation_note
}

function renderSignals(payload) {
  $('signal-list').innerHTML=payload.signals.map(signal=>`<article class="signal-row ${escapeHtml(signal.level)}"><div><span class="state-chip">${labels[signal.level]}</span><h3>${escapeHtml(signal.title)}</h3><small>${escapeHtml(signal.source.label)}</small></div><div><p>${escapeHtml(signal.reason)}</p><p class="section-caption">${escapeHtml(signal.source.note)}</p><a href="${escapeHtml(signal.source.url)}" target="_blank" rel="noopener noreferrer">查看研究依据</a></div></article>`).join('')
}

function renderEvents(payload) {
  const open=payload.events.filter(item=>item.status==='OPEN').length
  $('event-count').textContent=`${open} 条待处理 · 共 ${payload.events.length} 条记录`
  $('event-list').innerHTML=payload.events.length? [...payload.events].reverse().map(item=>`<article class="event ${item.status==='RESOLVED'?'resolved':''}"><header><strong>${escapeHtml(item.label)}</strong><small>${item.status==='OPEN'?'进行中':'已恢复'}</small></header><p>${escapeHtml(item.detail)}</p><time>开始 ${escapeHtml(item.first_seen_at.slice(5,16).replace('T',' '))} · ${escapeHtml(item.severity)}</time>${item.ack?`<p>已确认：${escapeHtml(item.ack.note)}</p>`:item.status==='OPEN'?`<label for="ack-${escapeHtml(item.id)}">巡检说明</label><input id="ack-${escapeHtml(item.id)}" maxlength="500" placeholder="例如：已复核仪表读数"><button type="button" data-ack="${escapeHtml(item.id)}">确认事件</button>`:''}</article>`).join(''):'<p class="empty-copy">当前没有事件。选择异常场景并推进时钟可查看预警流程。</p>'
  $('task-list').innerHTML=payload.tasks.length?[...payload.tasks].reverse().map(task=>`<article class="task"><strong>${escapeHtml(task.text)}</strong><p>${task.status==='DONE'?'已完成：'+escapeHtml(task.note||''):'待完成 · 关联事件 '+escapeHtml(task.event_id)}</p>${task.status==='OPEN'?`<label for="task-note-${escapeHtml(task.id)}">处理结果</label><input id="task-note-${escapeHtml(task.id)}" maxlength="500" placeholder="记录复测或采样情况"><button type="button" data-task="${escapeHtml(task.id)}">完成任务</button>`:''}</article>`).join(''):'<p class="empty-copy">预警出现时，复核或采样任务会列在这里。</p>'
  $('audit-list').innerHTML=payload.audit.length?[...payload.audit].reverse().map(row=>`<li>${escapeHtml(row.at.slice(5,16).replace('T',' '))} · ${escapeHtml(row.type)} · ${escapeHtml(row.label||row.note||row.event_id||row.task_id)}</li>`).join(''):'<li>场景尚无事件。</li>'
}

function render(payload) {
  state=payload
  const sector=payload.sector
  $('sector-aquaculture').classList.toggle('active',sector==='aquaculture')
  $('sector-plant').classList.toggle('active',sector==='plant')
  $('sector-aquaculture').setAttribute('aria-pressed',String(sector==='aquaculture'))
  $('sector-plant').setAttribute('aria-pressed',String(sector==='plant'))
  $('sector-name').textContent=sector==='aquaculture'?'水产养殖':'作物种植'
  $('unit-name').textContent=payload.unit
  $('host-name').textContent=`${payload.host} · ${payload.scenario.label}`
  $('clock-time').textContent=`第 ${payload.step} 小时`
  $('clock-date').textContent=`演示时间 ${payload.observed_at.slice(5,16).replace('T',' ')}`
  $('seed-input').value=payload.seed
  $('step-button').disabled=payload.step>=payload.max_step
  $('fast-button').disabled=payload.step>=payload.max_step
  if(payload.step>=payload.max_step)halt()
  const selected=$('scenario-select').value
  if(!scenarios.some(item=>item.id===selected && item.sector===sector))updateScenarios(sector)
  $('scenario-select').value=payload.scenario.id
  updateScenarioSummary()
  const bad=payload.metrics.filter(row=>row.quality!=='GOOD')
  $('quality-summary').textContent=bad.length?`${bad.length} 项读数待复核`:`${payload.metrics.length} 项测试读数已接收`
  $('metric-grid').className=`metric-grid ${sector}`
  $('metric-grid').innerHTML=payload.metrics.map(row=>`<div class="metric ${row.quality!=='GOOD'?'bad':''}"><small>${escapeHtml(row.label)}</small><strong>${row.value==null?'—':escapeHtml(row.value)}</strong><span class="unit">${escapeHtml(row.unit)}</span>${row.quality!=='GOOD'?`<span class="quality">数据质量 ${escapeHtml(row.quality)}</span>`:''}</div>`).join('')
  const active=payload.events.filter(item=>item.status==='OPEN')
  const breached=payload.rules.some(row=>row.status==='breach')
  const insufficient=payload.rules.some(row=>row.status==='insufficient')||payload.signals.some(row=>row.level==='insufficient')
  const high=payload.signals.some(row=>row.level==='high')
  const watch=payload.signals.some(row=>row.level==='watch')
  const stateLabel=breached?'标准条款不符合':high?'病害线索需调查':insufficient?'数据不足':watch?'关注环境线索':'本轮规则正常'
  const overview=document.querySelector('.overview-state')
  overview.className='overview-state'+(breached||high?' breach':insufficient?' insufficient':'')
  $('overall-state').textContent=stateLabel
  const anyDetected=payload.pathogen_evidence==='detected'||payload.parasite_evidence==='detected'
  $('state-explainer').textContent=`${active.length} 条进行中事件 · 病原证据 ${anyDetected?'模拟检出':'未检测'}`
  renderChart(payload);renderRules(payload);renderSignals(payload);renderEvents(payload)
}

async function mutate(path,body) {
  if(busy)return
  busy=true;clearError()
  try {render(await request(path,'POST',body))}
  catch(exc){error(exc.message||String(exc))}
  finally{busy=false}
}

async function resetTo(scenarioId) {
  halt()
  const seed=Number($('seed-input').value)
  if(!Number.isSafeInteger(seed)||seed<0||seed>1000000){error('随机种子须为0到1000000之间的整数。');return}
  await mutate('/api/reset',{scenario_id:scenarioId,seed})
}

async function start() {
  try {
    scenarios=(await request('/api/scenarios')).scenarios
    updateScenarios('aquaculture')
    render(await request('/api/state'))
  }catch(exc){error(`演示服务不可用：${exc.message||exc}`);return}
  $('scenario-select').addEventListener('change',updateScenarioSummary)
  $('load-button').addEventListener('click',()=>resetTo($('scenario-select').value))
  $('sector-aquaculture').addEventListener('click',()=>resetTo(scenarios.find(item=>item.sector==='aquaculture').id))
  $('sector-plant').addEventListener('click',()=>resetTo(scenarios.find(item=>item.sector==='plant').id))
  $('step-button').addEventListener('click',()=>mutate('/api/advance',{steps:1}))
  $('fast-button').addEventListener('click',()=>mutate('/api/advance',{steps:Math.min(8,state.max_step-state.step)}))
  $('play-button').addEventListener('click',()=>{
    if(playing){halt();return}
    if(state.step>=state.max_step)return
    $('play-button').textContent='暂停播放'
    playing=setInterval(()=>{if(state.step>=state.max_step){halt();return}void mutate('/api/advance',{steps:1})},1300)
  })
  document.addEventListener('click',event=>{
    const ack=event.target.closest('[data-ack]')
    if(ack){const id=ack.dataset.ack;const input=$("ack-"+id);if(input.value.trim().length<2){error('请至少填写两个字的巡检说明。');return}void mutate(`/api/events/${encodeURIComponent(id)}/ack`,{note:input.value.trim()});return}
    const task=event.target.closest('[data-task]')
    if(task){const id=task.dataset.task;const input=$("task-note-"+id);if(input.value.trim().length<2){error('请至少填写两个字的处理结果。');return}void mutate(`/api/tasks/${encodeURIComponent(id)}/complete`,{note:input.value.trim()})}
  })
}

void start()
