const filterOptions=id=>$('#'+id+'-options');
const filterLabels={gprovider:'供应商',gmodel:'模型'};
const deviceNames=new Map((ORIGINAL.devices||[]).map(d=>[d.id,d.name]));
function selectedFilterValues(id) {
  return [...filterOptions(id).querySelectorAll('input[type=checkbox]')].filter(input=>input.checked&&!input.hasAttribute('data-filter-all')).map(input=>input.value);
}
function selectedFilterMode(id) {
  return $('#'+id+'-mode').value==='exclude'?'exclude':'include';
}
function syncFilterMenu(id,allLabel=filterLabels[id]) {
  const count=selectedFilterValues(id).length,mode=selectedFilterMode(id);
  $('#'+id+' span').textContent=count?`${mode==='exclude'?'排除':'已选'} ${count} 个${allLabel}`:`全部${allLabel}`;
  filterOptions(id).querySelector('[data-filter-all]').checked=!count;
}
function updateFilterSearch(id) {
  const options=filterOptions(id),query=$('#'+id+'-search').value.trim().toLowerCase();let count=0;
  options.querySelectorAll('label').forEach(label=>{
    const input=label.querySelector('input[type=checkbox]');
    if(input.hasAttribute('data-filter-all'))return;
    const match=!query||input.value.toLowerCase().includes(query)||label.textContent.toLowerCase().includes(query);
    label.hidden=!match;if(match)count++;
  });
  $('#'+id+'-result').textContent=`${query?'找到':'共'} ${count} 个${filterLabels[id]}`;
  $('#'+id+'-search-clear').hidden=!query;
}
function populateFilterMenu(id,allLabel,entries) {
  const options=filterOptions(id);
  options.insertAdjacentHTML('beforeend',entries.map(([value,label])=>`<label><input type="checkbox" value="${esc(value)}">${esc(label)}</label>`).join(''));
  options.onchange=event=>{
    if(event.target.matches('[data-filter-all]')&&event.target.checked)options.querySelectorAll('input[type=checkbox]:not([data-filter-all])').forEach(input=>{input.checked=false;});
    syncFilterMenu(id,allLabel);applyGlobal();
  };
  $('#'+id+'-mode').onchange=()=>{syncFilterMenu(id,allLabel);applyGlobal();};
  $('#'+id+'-search').oninput=()=>updateFilterSearch(id);
  $('#'+id+'-search-clear').onclick=()=>{$('#'+id+'-search').value='';updateFilterSearch(id);$('#'+id+'-search').focus();};
  updateFilterSearch(id);
}
populateFilterMenu('gprovider','供应商',[...new Set(ORIGINAL.rows.map(r=>r.prov))].sort().map(value=>[value,value]));
const modelOptions=new Map();ORIGINAL.rows.forEach(r=>{const key=modelKey(r.model,r.prov);if(!modelOptions.has(key)) modelOptions.set(key,modelName(r.prov,r.model));});
populateFilterMenu('gmodel','模型',[...modelOptions].sort((a,b)=>a[1].localeCompare(b[1])));
['gprovider','gmodel'].forEach(id=>{
  $('#'+id).onclick=()=>{
    if($('#'+id+'-dialog').open)return;
    $('#'+id+'-search').value='';updateFilterSearch(id);
    $('#'+id).setAttribute('aria-expanded','true');$('#'+id+'-dialog').showModal();
  };
  $('#'+id+'-close').onclick=()=>$('#'+id+'-dialog').close();
  $('#'+id+'-dialog').onclose=()=>$('#'+id).setAttribute('aria-expanded','false');
});
const filterStateKey='ocusage-dashboard-filters-v1';
let datePreset=''; // Only an explicitly selected shortcut follows the report date.
let selectedProject=null; // null: all projects; empty string: no recorded path.
const projectPath=row=>row.proj||'';
const projectName=path=>path||'未知项目';
function syncProjectChip() {
  const chip=$('#gproject-clear'),label=selectedProject===null?'':projectName(selectedProject);
  chip.hidden=selectedProject===null;
  chip.querySelector('span').textContent=label?'项目：'+label:'';
  chip.title=label?'清除项目筛选：'+label:'';chip.setAttribute('aria-label',chip.title);
}
$('#gproject-clear').onclick=()=>{selectedProject=null;applyGlobal();$('#gdate').focus();};
function currentFilterState() {
  return JSON.stringify({version:1,datePreset,project:selectedProject,from:$('#gfrom').value,to:$('#gto').value,
    device:$('#gdevice').value,compare:$('#compare-previous').checked,
    providers:{values:selectedFilterValues('gprovider'),mode:selectedFilterMode('gprovider')},
    models:{values:selectedFilterValues('gmodel'),mode:selectedFilterMode('gmodel')}});
}
function saveFilterState() {
  try {sessionStorage.setItem(filterStateKey,currentFilterState());} catch(e) {}
}
function restoreFilterState(serialized) {
  try {
    const state=JSON.parse(serialized??sessionStorage.getItem(filterStateKey)??'null');
    if(!state||state.version!==1)return false;
    selectedProject=typeof state.project==='string'&&ORIGINAL.rows.some(r=>projectPath(r)===state.project)?state.project:null;
    setDateRange(state.datePreset,state.from,state.to);
    $('#gdevice').value=typeof state.device==='string'?state.device:'';
    $('#compare-previous').checked=state.compare===true;
    ['gprovider','gmodel'].forEach(id=>{
      const saved=id==='gprovider'?state.providers:state.models;
      const available=new Set([...filterOptions(id).querySelectorAll('input[type=checkbox]')].filter(input=>!input.hasAttribute('data-filter-all')).map(input=>input.value));
      const values=Array.isArray(saved?.values)?saved.values.filter(value=>available.has(value)):[];
      filterOptions(id).querySelectorAll('input[type=checkbox]').forEach(input=>{input.checked=input.hasAttribute('data-filter-all')?!values.length:values.includes(input.value);});
      $('#'+id+'-mode').value=saved?.mode==='exclude'?'exclude':'include';syncFilterMenu(id);
    });
    return true;
  } catch(e) {return false;}
}
const latestReportDate=()=>ORIGINAL.rows.reduce((latest,row)=>row.d>latest?row.d:latest,'');
function shiftReportDate(date,days) {
  const value=new Date(date+'T00:00:00Z');value.setUTCDate(value.getUTCDate()+days);return value.toISOString().slice(0,10);
}
// Compare inclusive report-calendar dates, independent of the browser's timezone or DST.
function previousPeriod(from,to) {
  if(from.length!==10||to.length!==10||from>to)return null;
  const first=Date.parse(from+'T00:00:00Z'),last=Date.parse(to+'T00:00:00Z'),days=(last-first)/dayMs+1;
  if(!Number.isInteger(days)||days<1||first-days*dayMs<Date.parse('0001-01-01T00:00:00Z'))return null;
  if(new Date(first).toISOString().slice(0,10)!==from||new Date(last).toISOString().slice(0,10)!==to)return null;
  return {from:shiftReportDate(from,-days),to:shiftReportDate(from,-1)};
}
// Toggling the comparison must not reset chart zoom, table pages or the current CSV.
let comparisonState, rankedChangeModels=[];
const changeLimit=5;
const signed=(n,format)=>(n>0?'+':n<0?'−':'')+format(Math.abs(n));
const yuan=n=>'¥'+(n>0&&n<0.0001?n.toPrecision(2):n.toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:4}));
const allMissing=s=>s.missing>0&&!s.priced;
function periodDeltas(now,old,tokenFormat) {
  function delta(a,b,format,allowRate=true){
    // Suppress floating-point noise for money, never round away an integer Token delta.
    const change=format===yuan&&Math.abs(a-b)<=Math.max(a,b)*Number.EPSILON?0:a-b;
    const rate=b>0&&now.count&&old.count&&allowRate?change/b*100:NaN;
    return signed(change,format)+(Number.isFinite(rate)?`（${signed(rate,n=>n.toFixed(1)+'%')}）`:'');
  }
  return {tokens:delta(now.total,old.total,tokenFormat),cost:allMissing(now)||allMissing(old)?'无法比较':delta(now.cost,old.cost,yuan,!now.missing&&!old.missing)};
}
const byMagnitude=(a,b)=>Math.abs(b.delta)-Math.abs(a.delta);
const compareRaw=(a,b)=>a<b?-1:a>b?1:0;
const byModelChange=(a,b)=>byMagnitude(a,b)||compareRaw(a.prov,b.prov)||compareRaw(a.model,b.model);
const bySessionChange=(a,b)=>byMagnitude(a,b)||compareRaw(a.id,b.id);
function keepTopChange(ranked,row,order) {
  if(ranked.length===changeLimit && order(row,ranked[changeLimit-1])>=0)return;
  ranked.push(row);ranked.sort(order);
  if(ranked.length>changeLimit)ranked.pop();
}
function changeTable(label,firstHeading,rows,firstCell) {
  const body=rows.map(r=>`<tr><td>${firstCell(r)}${r.previous===null?'<small>本期新增</small>':''}</td><td>${nf(r.current)}</td><td>${nf(r.previous??0)}</td><td>${signed(r.delta,nf)}</td></tr>`).join('');
  return `<div class="scroll" tabindex="0" role="region" aria-label="${esc(label)}"><table><thead><tr><th>${esc(firstHeading)}</th><th>本期 Token</th><th>上期 Token</th><th>差额</th></tr></thead><tbody>${body}</tbody></table></div>`;
}
function renderChangeModels(up,down) {
  rankedChangeModels=[...up,...down];
  $('#no-model-change').hidden=rankedChangeModels.length>0;
  const button=m=>`<button type="button" class="session-button" data-change-model="${rankedChangeModels.indexOf(m)}" aria-controls="change-sessions" aria-pressed="false">${esc(m.prov)} / ${esc(m.model)}</button>`;
  const group=(label,rows)=>`<section><h3>${label}（前 ${changeLimit}）</h3>${rows.length?changeTable(label,'供应商 / 模型',rows,button):`<p>无${label}。</p>`}</section>`;
  $('#change-models').innerHTML=rankedChangeModels.length
    ? `<div class="model-split">${group('增长模型',up)}${group('下降模型',down)}</div>`
    : '<p>本期与上期各模型的 Token 用量均无变化。</p>';
}
function renderChangeSessions(model) {
  const {from,to,inScope}=comparisonState,prior=previousPeriod(from,to),sessions=new Map();
  // The periods are adjacent. Aggregate only this raw provider/model pair, and only on click.
  for(const r of ORIGINAL.rows){
    if(r.prov!==model.prov||r.model!==model.model||r.d<prior.from||r.d>to||!inScope(r))continue;
    let s=sessions.get(r.sid);
    if(!s){s={id:r.sid,title:'',current:0,previous:null};sessions.set(r.sid,s);}
    if(r.title && (!s.title||r.d>=from))s.title=r.title;
    if(r.d<from)s.previous=(s.previous??0)+r.tot;else s.current+=r.tot;
  }
  const ranked=[],direction=model.delta>0?'增长':'下降';
  for(const s of sessions.values()){
    s.delta=s.current-(s.previous??0);
    if(Math.sign(s.delta)===Math.sign(model.delta))keepTopChange(ranked,s,bySessionChange);
  }
  const panel=$('#change-sessions'),name=s=>`${esc(s.title||'未命名会话')}<small>${esc(s.id)}</small>`;
  panel.innerHTML=`<h3>${esc(model.prov)} / ${esc(model.model)} · ${direction}贡献会话（前 ${changeLimit}）</h3>`+changeTable(direction+'贡献会话','会话',ranked,name);
  panel.hidden=false;
}
$('#change-models').onclick=event=>{
  const button=event.target.closest('button[data-change-model]');
  if(!button)return;
  const model=rankedChangeModels[Number(button.dataset.changeModel)];
  if(!model)return;
  $('#change-models').querySelectorAll('button[data-change-model]').forEach(b=>b.setAttribute('aria-pressed',String(b===button)));
  renderChangeSessions(model);
};
function renderPeriodComparison() {
  comparisonState.previous=null;
  resetSummaryCopy(); // A filter or the comparison toggle changed, including while permission was pending.
  const box=$('#period-comparison'),breakdown=$('#period-breakdown'),sessions=$('#change-sessions');
  box.hidden=!$('#compare-previous').checked;
  const {from,to,inScope,now}=comparisonState,prior=!box.hidden && previousPeriod(from,to);
  sessions.hidden=true;sessions.innerHTML='';breakdown.hidden=!prior;
  if(!prior){
    breakdown.open=false;rankedChangeModels=[];$('#change-models').innerHTML='';
    box.textContent=box.hidden?'':'对比上期：请选择近 7 天、近 30 天或可与上期对比的完整起止日期。';
    return;
  }
  const old={total:0,cost:0,missing:0,count:0,priced:false},byModel=new Map();
  for(const m of DATA.models)byModel.set(ledgerModelKey(m),{prov:m.prov,model:m.model,current:m.total,previous:null});
  for(const r of ORIGINAL.rows){
    if(r.d<prior.from||r.d>prior.to||!inScope(r))continue;
    old.count++;old.total+=r.tot;old.cost+=r.cost;
    if(r.cost_missing)old.missing++;else if(r.tot||r.cost)old.priced=true;
    const key=ledgerModelKey(r);
    let m=byModel.get(key);
    if(!m){m={prov:r.prov,model:r.model,current:0,previous:null};byModel.set(key,m);}
    // null means no matching record; a recorded zero is not new usage.
    m.previous=(m.previous??0)+r.tot;
  }
  let growth=0,ties=0;
  const up=[],down=[];
  for(const m of byModel.values()){
    m.delta=m.current-(m.previous??0);
    if(!m.delta)continue;
    keepTopChange(m.delta>0?up:down,m,byModelChange);
    if(m.delta>growth){growth=m.delta;ties=1;}
    else if(m.delta===growth)ties++;
  }
  const top=up[0];
  comparisonState.previous={range:prior,totals:old};
  const hasMissing=now.missing||old.missing,changes=periodDeltas(now,old,compactToken);
  const costValue=s=>!s.count?'无记录':allMissing(s)?'缺价':yuan(s.cost);
  const metric=(label,value,detail)=>`<div class="activity-stat"><span>${label}</span><strong>${esc(value)}</strong><span>${esc(detail)}</span></div>`;
  const notes=[];
  if(!now.count||!old.count)notes.push(`${!now.count?'本期无匹配记录。':''}${!old.count?'上期无匹配记录。':''}`);
  if(hasMissing)notes.push(`本期 ${nf(now.missing)} 条、上期 ${nf(old.missing)} 条缺价；只比较已知费用，不计算费用变化率。`);
  box.innerHTML=`本期 ${esc(from)} 至 ${esc(to)} · 上期 ${prior.from} 至 ${prior.to}<div class="activity-stats">`+
    metric('Token 变化',changes.tokens,`本期 ${compactToken(now.total)} / 上期 ${compactToken(old.total)}`)+
    metric('已知参考费用变化',changes.cost,`本期 ${costValue(now)} / 上期 ${costValue(old)}`)+
    metric('Token 增量最大的模型',top?`${top.prov} / ${top.model}`:'无正增量',top?`较上期 +${compactToken(growth)} Token${ties>1?' · '+nf(ties)+' 个模型并列':''}`:'')+
    '</div>'+notes.join(' ');
  renderChangeModels(up,down);
}

// Only dates and aggregates belong in the clipboard; never copy visible DOM, filter values or rows.
function buildUsageSummary() {
  const {from,to,now,previous}=comparisonState;
  if(!now.count)return '';
  let range;
  if(from&&to)range=`${from} 至 ${to}`;
  else {
    let first=DATA.rows[0].d,last=first;
    for(const {d} of DATA.rows){if(d<first)first=d;if(d>last)last=d;}
    range=(from?`自 ${from} 起`:to?`截至 ${to}`:'全部日期')+`（匹配记录：${first}${last===first?'':' 至 '+last}）`;
  }
  const offset=DATA.timezone_offset,zone=Number.isFinite(offset)?`UTC${offset>=0?'+':''}${offset}`:'报表时区';
  const fee=allMissing(now)?'无法估算':yuan(now.cost)+(now.missing?'（仅已知部分）':'');
  const lines=['OCU 用量摘要（当前筛选）',`日期：${range} · ${zone}`,
    `总 Token：${nf(now.total)} · 消息：${nf(now.count)} 条 · 活跃 ${nf(DATA.days.length)} 天`,
    `参考费用（非账单）：${fee} · 缺价 ${nf(now.missing)} 条`];
  if(previous){
    const {range:prior,totals:old}=previous,changes=periodDeltas(now,old,nf);
    lines.push(`上期：${prior.from} 至 ${prior.to}${old.count?'':'（无匹配记录）'}${old.missing?' · 缺价 '+nf(old.missing)+' 条':''}`,
      `较上期：Token ${changes.tokens} · 已知参考费用 ${changes.cost}`);
  }
  return lines.join('\n');
}
const copyButton=$('#copy-usage-summary'),copyStatus=$('#summary-copy-status'),copyDialog=$('#summary-copy-dialog'),copyText=$('#summary-copy-text');
let copyRevision=0;
function resetSummaryCopy() {
  copyRevision++;copyButton.disabled=!comparisonState.now.count;copyStatus.textContent='';
  if(copyDialog.open)copyDialog.close();
  copyText.value='';
}
copyButton.onclick=async()=>{
  const text=buildUsageSummary();if(!text)return;
  const revision=++copyRevision;
  copyStatus.textContent='';
  try {
    await navigator.clipboard.writeText(text);
    if(revision===copyRevision)copyStatus.textContent='用量摘要已复制。';
  } catch {
    if(revision!==copyRevision)return;
    copyText.value=text;
    if(!copyDialog.open)copyDialog.showModal();
    copyText.focus();copyText.select();
  }
};
$('#summary-copy-close').onclick=()=>copyDialog.close();
copyDialog.onclose=()=>{if(!copyDialog.open)copyText.value='';};

function setDateRange(preset,from='',to='') {
  datePreset=['7','30','month'].includes(preset)?preset:'';
  if(datePreset){
    to=latestReportDate();
    from=to && (datePreset==='month'?to.slice(0,7)+'-01':shiftReportDate(to,1-Number(datePreset)));
  }
  $('#gfrom').value=typeof from==='string'?from:'';
  $('#gto').value=typeof to==='string'?to:'';
}
function syncDatePresets() {
  const from=$('#gfrom').value,to=$('#gto').value,selected=datePreset||(!from&&!to?'all':'');
  let label=from&&to?`${shortDate(from)} – ${shortDate(to)}`:from?`自 ${shortDate(from)}`:to?`至 ${shortDate(to)}`:'全部日期';
  document.querySelectorAll('.date-presets button').forEach(button=>{
    const active=button.dataset.dateRange===selected;
    button.setAttribute('aria-pressed',String(active));
    if(active && datePreset)label=button.textContent;
  });
  const trigger=$('#gdate');
  trigger.querySelector('span').textContent=label;
  trigger.title=`日期筛选：${from||'不限'} 至 ${to||'不限'}`;
  trigger.setAttribute('aria-label',`日期筛选：${label}`);
}
function applyDatePreset(range) {setDateRange(range);applyGlobal();}
document.querySelectorAll('.date-presets button').forEach(button=>button.onclick=()=>applyDatePreset(button.dataset.dateRange));
$('#gdate').onclick=()=>{
  if($('#gdate-dialog').open)return;
  $('#gdate').setAttribute('aria-expanded','true');$('#gdate-dialog').showModal();
};
$('#gdate-close').onclick=()=>$('#gdate-dialog').close();
$('#gdate-clear').onclick=()=>applyDatePreset('all');
$('#gdate-dialog').onclose=()=>$('#gdate').setAttribute('aria-expanded','false');
// Device IDs keep identically named machines distinct.
$('#gdevice').innerHTML += (ORIGINAL.devices||[]).map(d=>`<option value="${esc(d.id)}">${esc(d.name)}</option>`).join('');
function applyGlobal() {
  const from=$('#gfrom').value,to=$('#gto').value,device=$('#gdevice').value;
  const invalidDates=!!from&&!!to&&from>to;
  $('#date-error').hidden=!invalidDates;$('#gfrom').setAttribute('aria-invalid',String(invalidDates));$('#gto').setAttribute('aria-invalid',String(invalidDates));
  const providers=new Set(selectedFilterValues('gprovider')),selectedModels=new Set(selectedFilterValues('gmodel'));
  const excludeProviders=selectedFilterMode('gprovider')==='exclude',excludeModels=selectedFilterMode('gmodel')==='exclude';
  const matches=(value,selected,exclude)=>!selected.size||(exclude?!selected.has(value):selected.has(value));
  const inScope=r=>(selectedProject===null||projectPath(r)===selectedProject)&&
    (!device||(r.device_ids||[]).includes(device))&&matches(r.prov,providers,excludeProviders)&&
    matches(modelKey(r.model,r.prov),selectedModels,excludeModels);
  const rows=invalidDates?[]:ORIGINAL.rows.filter(r=>(!from||r.d>=from)&&(!to||r.d<=to)&&inScope(r));
  const hasUsageOrCost=r=>r.tot || r.cost || r.cost_missing;
  const empty=!rows.some(hasUsageOrCost),noData=!ORIGINAL.rows.some(hasUsageOrCost);
  const readOnly=$('#readonly-banner').hidden===false;
  $('#local-scope-note').hidden=!from&&!to&&!device&&!providers.size&&!selectedModels.size&&selectedProject===null;
  $('#filter-empty').hidden=!empty;
  $('#filter-empty-title').textContent=invalidDates?'日期范围无效':noData?'暂无用量数据':'没有符合筛选条件的数据';
  $('#filter-empty-note').textContent=invalidDates?'开始日期不能晚于结束日期，请重新选择。':noData&&readOnly?'请在 OCU 主菜单刷新报告并采集用量。':'';
  $('#empty-reset').hidden=noData;$('#empty-refresh').hidden=!(noData&&!readOnly);$('#empty-refresh').disabled=readOnly;
  clearMessageScope();
  syncDatePresets();syncProjectChip();
  const models=new Map(),sessions=new Map(),projects=new Map(),daily=new Map(),hours=new Map(),devices=new Map();
  let total=0,cost=0,missing=0,priced=false;
  rows.forEach(r=>{
    total+=r.tot;cost+=r.cost;
    if(r.cost_missing)missing++;else if(r.tot||r.cost)priced=true;
    // Keep ledger groups distinct; only filters and distributions combine display aliases.
    const key=ledgerModelKey(r);
    if(!sessions.has(r.sid))sessions.set(r.sid,{id:r.sid,title:r.title||'未命名会话',project:r.proj,models:new Set(),devices:new Set(),messages:0,total:0,input:0,output:0,cache:0,cost:0,missing:0,last:r.t});
    const s=sessions.get(r.sid);s.models.add(r.prov+'/'+r.model);s.devices.add(r.devices);s.last=s.last>r.t?s.last:r.t;
    s.messages++;
    if(hasUsageOrCost(r)) {
      if(!models.has(key))models.set(key,{prov:r.prov,model:r.model,total:0,input:0,output:0,cache:0,messages:0,cost:0,missing:0});
      const m=models.get(key);if(r.tot)m.messages++;
      for(const v of [m,s]){v.total+=r.tot;v.input+=r.in;v.output+=r.out;v.cache+=r.cr;v.cost+=r.cost;v.missing+=r.cost_missing?1:0;}
      if(!daily.has(r.d))daily.set(r.d,{date:r.d,total:0,cost:0,missing:0,input:0,output:0,reasoning:0,cache_read:0,cache_write:0});
      const d=daily.get(r.d);d.total+=r.tot;d.cost+=r.cost;d.missing+=r.cost_missing?1:0;d.input+=r.in;d.output+=r.out;d.reasoning+=r.reason;d.cache_read+=r.cr;d.cache_write+=r.cw;
    }
    const proj=projectPath(r);if(!projects.has(proj))projects.set(proj,{path:proj,name:projectName(proj),total:0,messages:0,sessions:new Set(),devices:new Set()});
    const p=projects.get(proj);p.total+=r.tot;p.messages++;p.sessions.add(r.sid);p.devices.add(r.devices);
    if(r.tot) {
      const weekday=(new Date(r.d+'T00:00:00Z').getUTCDay()+6)%7,hkey=r.d+'/'+r.h;
      if(!hours.has(hkey))hours.set(hkey,{date:r.d,weekday,hour:r.h,total:0});hours.get(hkey).total+=r.tot;
    }
    (r.device_ids||[]).forEach(id=>{if(!devices.has(id))devices.set(id,{id,name:deviceNames.get(id)||id,messages:0,total:0,cost:0,missing:0});const d=devices.get(id);d.messages++;d.total+=r.tot;d.cost+=r.cost;d.missing+=r.cost_missing?1:0;});
  });
  const days=[...daily.values()].sort((a,b)=>a.date.localeCompare(b.date));
  DATA={...ORIGINAL,rows,models:[...models.values()].map(m=>({...m,share:100*m.total/(total||1)})).sort((a,b)=>b.total-a.total),sessions:[...sessions.values()].filter(s=>s.total||s.cost||s.missing).map(s=>({...s,models:[...s.models].join(', '),devices:[...s.devices].join(', ')})).sort((a,b)=>b.total-a.total),projects:[...projects.values()].map(p=>({...p,sessions:p.sessions.size,devices:[...p.devices].join(', ')})).sort((a,b)=>b.total-a.total),daily:days,days:days.filter(d=>d.total>0).map(d=>d.date),activity_hours:[...hours.values()],devices:[...devices.values()]};
  comparisonState={from,to,inScope,now:{total,cost,missing,count:rows.length,priced}};
  if(typeof window!=='undefined')renderCosts();
  renderPeriodComparison();
  const input=rows.reduce((n,r)=>n+r.in,0),cache=rows.reduce((n,r)=>n+r.cr,0);
  const money=n=>n.toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2});
  const values=[compactToken(total),compactToken(rows.reduce((n,r)=>n+r.out,0)),compactToken(cache),nf(rows.length),
    allMissing(comparisonState.now)?'缺价':'¥'+money(cost),'$'+money(rows.reduce((n,r)=>n+r.original_cost,0))];
  document.querySelectorAll('.k-value').forEach((e,i)=>e.textContent=values[i]);
  const notes=[`${DATA.days.length} 个活跃日`,`输入 ${compactToken(input)}`,`占总 token ${total?Math.round(100*cache/total):0}%`,
    `${nf(DATA.sessions.filter(s=>s.total>0).length)} 个会话有用量`,missing?`${nf(missing)} 条缺价未计入`:'',''];
  kpiNotes.forEach((e,i)=>e.textContent=notes[i]);
  kpiNotes[4].hidden=!missing;
  $('#device-summary').innerHTML=DATA.devices.map(d=>`<p>${esc(d.name)} · ${nf(d.messages)} 条 · ${compactToken(d.total)} token · ${costLabel(d.cost,d.missing)}${d.missing?` · ${nf(d.missing)} 条缺价`:''}</p>`).join('')||'无匹配数据';
  activitySpan=0;activityOffset=0;hourSpan=0;hourOffset=0;
  if($('#activity-dialog').open) $('#activity-dialog').close();if($('#model-dialog').open) $('#model-dialog').close();
  document.querySelectorAll('#activity-controls button').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.days==='0')));
  tablePages.mtab=tablePages.ptab=tablePages.stab=0;
  renderSummaries();renderModelDistribution('#model-distribution','total',n=>compactToken(n)+' token');renderModelDistribution('#model-cost-distribution','cost',(n,missing)=>costLabel(n,missing));drawActivity();page=0;render();saveFilterState();
}
['gfrom','gto'].forEach(id=>$('#'+id).onchange=()=>{datePreset='';applyGlobal();});
$('#gdevice').onchange=applyGlobal;
$('#compare-previous').onchange=()=>{renderPeriodComparison();saveFilterState();};
$('#greset').onclick=()=>{
  setDateRange('all');$('#gdevice').value='';selectedProject=null;
  $('#compare-previous').checked=false;
  ['gprovider','gmodel'].forEach(id=>{filterOptions(id).querySelectorAll('input[type=checkbox]').forEach(input=>{input.checked=input.hasAttribute('data-filter-all');});$('#'+id+'-mode').value='include';syncFilterMenu(id);$('#'+id+'-search').value='';updateFilterSearch(id);});
  ['gprovider','gmodel'].forEach(id=>{if($('#'+id+'-dialog').open)$('#'+id+'-dialog').close();});
  if($('#gdate-dialog').open)$('#gdate-dialog').close();
  applyGlobal();
};
$('#empty-reset').onclick=()=>$('#greset').onclick();
