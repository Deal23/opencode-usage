// Lightweight DOM contract smoke test. Playwright covers the rendered layout.
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
// Windows text streams may use CRLF; HTML semantics are identical.
const html = fs.readFileSync(process.argv[2], 'utf8').replace(/\r\n/g, '\n');
const inlineScript = html.match(/<script>\n([\s\S]*?)\n<\/script>/)?.[1];
assert.ok(inlineScript, 'dashboard should contain one inline script');
assert.equal((html.match(/<style>/g)||[]).length, 1, 'dashboard should contain one inline stylesheet');
assert.equal((html.match(/<script>/g)||[]).length, 1, 'dashboard should not load external scripts');
assert.doesNotMatch(html, /<link\b[^>]*rel=["']stylesheet["']|<script\b[^>]*\bsrc=/, 'dashboard assets should remain inline');
assert.doesNotMatch(html, /@@(?:CSS|SCRIPT|DATA)@@/, 'dashboard template tokens should be rendered');
assert.match(html, /\.activity-layout\{display:grid/, 'dashboard CSS asset was not inlined');
assert.match(inlineScript, /^let DATA = .*;\nconst ORIGINAL = DATA;/, 'inline-script data contract changed');
assert.match(html, /<details\b[^>]*id="local-sessions"[^>]*\bopen\b[^>]*><summary>本机会话<\/summary>/, 'local sessions should default to expanded');
assert.ok(html.indexOf('<summary>本机会话</summary>') > html.indexOf('id="tab"'), 'local management should not interrupt filtered usage details');
assert.ok(!/id="(?:fprov|fmodel|from|to)"/.test(html), 'duplicate detail filters remain');
assert.ok(!html.includes('项目 / agent'), 'unsupported search hint remains');
assert.match(html, /id="gprovider-dialog-title">筛选供应商<\/h2>/, 'provider filter dialog title missing');
assert.match(html, /id="gmodel-dialog-title">筛选模型<\/h2>/, 'model filter dialog title missing');
for(const id of ['gprovider','gmodel']) {
  assert.ok(html.includes(`id="${id}-search"`), `${id} search missing`);
  assert.ok(html.includes(`id="${id}-result"`), `${id} result count missing`);
  assert.ok(html.includes(`id="${id}-dialog"`), `${id} dialog missing`);
}
assert.ok(html.includes('id="date-error"') && html.includes('id="filter-empty"'), 'date validation or empty state missing');
assert.ok(!html.includes('（当前全局筛选）') && !html.includes('按星期和小时汇总，颜色越深代表 token 越多') && !html.includes('全年按周排列，每格一天'), 'redundant heatmap hints remain');
assert.ok(!html.includes('<div class="card overview-panel"><h2>用量总览</h2>'), 'duplicate overview title remains');
assert.ok(!html.includes('提供商') && !html.includes('data-k="agent"') && !html.includes('data-k="dur"'), 'obsolete labels or columns remain');
assert.ok(html.includes('id="export-filtered"') && html.includes('导出当前筛选 CSV'), 'filtered CSV export missing');
assert.ok(html.includes('id="readonly-banner"') && html.includes('只读报告'), 'read-only banner missing');
assert.ok(!html.includes('date-preset-note') && !html.includes('不是当前日期'), 'redundant date note remains');
assert.ok(!html.includes('不受上方全局筛选影响') && !html.includes('删除会话不会清除已采集历史'), 'redundant local-session note remains');
assert.match(html, /id="gdate-dialog-title">日期筛选<\/h2>/, 'date filter dialog title missing');
assert.ok(html.includes('id="gdate-clear"') && html.includes('id="gdate-close"'), 'date filter actions missing');
assert.ok(html.includes('for="q"') && html.includes('id="count" role="status"'), 'message search label/live region missing');
for(const [option,action] of [['settings-updates','settings-save'],['snapshot-metadata','export-snapshot']]) {
  const index=html.indexOf(`id="${option}"`);
  assert.ok(index>=0 && index<html.indexOf(`id="${action}"`), `${option} should precede the action that applies it`);
}
assert.ok(html.includes('id="gfrom" aria-describedby="date-error"') && html.includes('id="gto" aria-describedby="date-error"'), 'date error association missing');
assert.ok((html.match(/class="scroll five-rows" tabindex="0" role="region"/g)||[]).length>=5, 'scroll regions are not focusable');
const embedded=JSON.parse(html.match(/let DATA = (.*);\nconst ORIGINAL = DATA;/)[1]);
assert.ok(!('message_sources' in embedded) && !('activity_daily' in embedded) && 'daily' in embedded, 'browser payload duplication remains');
const elements = new Map();
function element(selector) {
  if (!elements.has(selector)) elements.set(selector, {
    selector,value:'',innerHTML:'',textContent:'',dataset:{},children:[],open:false,checked:false,filterAll:false,classList:{toggle(){},add(){}},
    attributes:{},setAttribute(name,value){this.attributes[name]=String(value);},getAttribute(name){return this.attributes[name]??null;},
    hasAttribute(name){return name==='data-filter-all'&&this.filterAll===true;},addEventListener(){},
    insertAdjacentHTML(position,markup){
      if(!markup.includes('<label><input'))return;
      this.labels=[];
      this.checkboxes=[...markup.matchAll(/<input type="checkbox" value="([^"]*)">([^<]*)<\/label>/g)].map((match,index)=>{
        const input=element(this.selector+' option '+match[2]);input.value=match[1];
        const label=element(this.selector+' label '+index);label.textContent=match[2];label.hidden=false;label.input=input;this.labels.push(label);
        return input;
      });
      const all=element(this.selector.replace('-options','')+' all');all.filterAll=true;all.checked=true;all.input=all;
      this.checkboxes.unshift(all);
    },
    matches(selector){return selector==='[data-filter-all]'&&this.filterAll===true;},
    closest(){return this;},appendChild(){},replaceChildren(){},focus(){},showModal(){this.open=true;},close(){this.open=false;},
    querySelector(selector){return selector==='span'?element(this.selector+' span'):selector==='[data-filter-all]'?element(this.selector.replace('-options','')+' all'):selector==='input[type=checkbox]'&&this.input?this.input:element(selector);},
    querySelectorAll(selector){const checkboxes=this.checkboxes||[];return selector==='input[type=checkbox]'?checkboxes:selector==='input[type=checkbox]:not([data-filter-all])'?checkboxes.filter(input=>!input.filterAll):selector==='label'?this.labels||[]:[];},
    getBoundingClientRect(){return {left:0,width:850};},setPointerCapture(){},releasePointerCapture(){},
  });
  return elements.get(selector);
}
const document = {
  querySelector: element,
  querySelectorAll(selector) {
    if(selector==='.k-value') return Array.from({length:6},(_,i)=>element('kpi'+i));
    if(selector==='.k-sub') return Array.from({length:6},(_,i)=>element('kpisub'+i));
    if(selector==='#activity-controls button') return ['0','30','7'].map(days=>{const button=element('period'+days);button.dataset.days=days;return button;});
    if(selector==='#heatmap-controls button') return ['hours','calendar'].map(view=>{const button=element('heatmap'+view);button.dataset.view=view;return button;});
    if(selector==='.date-presets button') return ['all','7','30','month'].map(range=>{const button=element('date'+range);button.dataset.dateRange=range;button.textContent={all:'全部','7':'近 7 天','30':'近 30 天',month:'数据当月'}[range];return button;});
    return [];
  },
  addEventListener(){},
  createElement:()=>element('style'), head:element('head'),
};
// The obsolete chart has no container in the current template.
const query = document.querySelector;
document.querySelector = selector => selector==='#trend-chart' ? null : query(selector);
const storage=new Map();
const sessionStorage={getItem:key=>storage.get(key)||null,setItem:(key,value)=>storage.set(key,String(value)),removeItem:key=>storage.delete(key)};
let frameId=0;
const requestAnimationFrame=callback=>{callback();return ++frameId;};
function openReport(script=inlineScript) {
  // A reload gets fresh DOM and script state, but stays in the same tab.
  elements.clear();
  const context=vm.createContext({document, console, sessionStorage, requestAnimationFrame, setTimeout, clearTimeout, setInterval, clearInterval});
  vm.runInContext(script,context);
  return context;
}
const context=openReport();
// The unfiltered browser view must match the six cards rendered before JS runs.
const initialKpis=[...html.matchAll(/<div class="kpi"><div class="k-label">([^<]*)<\/div><div class="k-value">([^<]*)<\/div><div class="k-sub">([^<]*)<\/div><\/div>/g)];
assert.equal(initialKpis.length,6);
assert.match(initialKpis[4][1],/CNY/);assert.match(initialKpis[5][1],/USD/);
for(const [selector,column] of [['.k-value',2],['.k-sub',3]]) {
  const nodes=document.querySelectorAll(selector);
  if(selector==='.k-sub') nodes[4]=element('#missing-details'); // The static cost note now contains a button.
  assert.deepEqual(nodes.map(el=>el.textContent),initialKpis.map(match=>match[column]));
}
assert.equal(element('#manage-status').textContent,'','the page banner is enough for read-only sessions');
assert.equal(element('#local-scope-note').hidden,true);
element('#view-local').onclick();
assert.equal(element('#local-sessions').open,true,'the local sessions shortcut should open the disclosure');
vm.runInContext(`
const savedSync=DATA.sync, savedDevices=DATA.devices;
DATA.sync={devices:{'device-a':{name:'device-a',exported_at:'2026-11-12T14:12:57.783123+00:00',received_at:'2026-11-13T05:23:14.309563+00:00',stale:false}}};
DATA.devices=[{id:'device-a',name:'Mac <工作机>'}];
renderSync();
const syncHTML=document.querySelector('#sync-status').innerHTML;
if(!syncHTML.includes('Mac &lt;工作机&gt;') || syncHTML.includes('device-a')) throw Error('device name fallback/escaping failed');
if(!syncHTML.includes('2026/11/12 22:12') || syncHTML.includes('+00:00')) throw Error('readable sync time failed');
if(!syncHTML.includes('已接收') || syncHTML.includes('未提供检查时间') || syncHTML.includes('<dt>最近检查</dt>')) throw Error('legacy heartbeat display failed');
const publishedLabel=document.querySelector('#published-snapshot');
if(!publishedLabel.hidden) throw Error('legacy state should not guess snapshot size');
DATA.sync.published={format:'gzip',bytes:1234};renderSync();
if(publishedLabel.hidden||!publishedLabel.textContent.includes('gzip · 1,234 字节')) throw Error('gzip publication size missing');
DATA.sync.published={format:'json',bytes:4321};renderSync();
if(!publishedLabel.textContent.includes('JSON · 4,321 字节')) throw Error('plain publication size missing');
delete DATA.sync.published;renderSync();
if(!publishedLabel.hidden||publishedLabel.textContent) throw Error('stale publication info');
DATA.local_device_id='device-a';renderSync();
if(!document.querySelector('#sync-status').innerHTML.includes('尚未接收其他设备数据')) throw Error('local device should be hidden from sync status');
DATA.local_device_id=null;renderSync();
DATA.sync.devices['device-a'].checked_at='2026-11-13T05:25:00+00:00';
DATA.sync.devices['device-a'].collection_ok=false;
renderSync();
if(!document.querySelector('#sync-status').innerHTML.includes('对方采集失败')) throw Error('collection failure hidden');
if(syncTime('invalid')!=='时间无效' || syncTime(null)!=='未提供') throw Error('invalid sync time failed');
DATA.sync=savedSync;DATA.devices=savedDevices;renderSync();
applyGlobal();
if (DATA.rows.length !== ORIGINAL.rows.length) throw Error('reset lost rows');
function checkFilter(id,value,checked=true){const options=document.querySelector('#'+id+'-options');const input=options.querySelectorAll('input[type=checkbox]').find(input=>input.value===value);if(!input)throw Error('missing '+id+' option '+value);input.checked=checked;options.onchange({target:input});}
function setFilterMode(id,mode){const select=document.querySelector('#'+id+'-mode');select.value=mode;select.onchange();}
document.querySelector('#gprovider').onclick();
if(!document.querySelector('#gprovider-dialog').open)throw Error('provider filter dialog failed');
document.querySelector('#gprovider-close').onclick();
if(document.querySelector('#gprovider-dialog').open)throw Error('filter dialog close failed');
if(document.querySelector('#gdate span').textContent!=='全部日期')throw Error('default date trigger label failed');
document.querySelector('#gdate').onclick();
if(!document.querySelector('#gdate-dialog').open)throw Error('date filter dialog failed');
document.querySelector('#gdate-close').onclick();
if(document.querySelector('#gdate-dialog').open)throw Error('date filter dialog close failed');
document.querySelector('#gmodel-search').value='mod';updateFilterSearch('gmodel');
if(!document.querySelector('#gmodel-result').textContent.includes('找到 1 个模型') || document.querySelector('#gmodel-options').querySelectorAll('label').filter(label=>!label.hidden).length!==1)throw Error('filter search failed');
document.querySelector('#gmodel-search-clear').onclick();
if(!document.querySelector('#gmodel-result').textContent.includes('共 2 个模型') || document.querySelector('#gmodel-options').querySelectorAll('label').some(label=>label.hidden))throw Error('filter search clear failed');
checkFilter('gprovider','p');
if (DATA.rows.length !== 1 || DATA.rows[0].prov !== 'p') throw Error('single provider filter failed');
checkFilter('gprovider','q');
if (DATA.rows.length !== 3 || !DATA.rows.some(r=>r.prov==='p') || !DATA.rows.some(r=>r.prov==='q')) throw Error('provider union filter failed');
if (!document.querySelector('#gprovider span').textContent.includes('2 个供应商')) throw Error('provider selection count failed');
checkFilter('gmodel','model');
if (DATA.rows.length !== 2 || DATA.rows.some(r=>r.model!=='model')) throw Error('provider/model intersection failed');
checkFilter('gmodel','other');
if (DATA.rows.length !== 3) throw Error('model union filter failed');
const allProviders=document.querySelector('#gprovider-options').querySelector('[data-filter-all]');allProviders.checked=true;document.querySelector('#gprovider-options').onchange({target:allProviders});
if (selectedFilterValues('gprovider').length || DATA.rows.length !== 3) throw Error('all providers option failed');
setFilterMode('gprovider','exclude');checkFilter('gprovider','p');
if (DATA.rows.length !== 2 || DATA.rows.some(r=>r.prov==='p')) throw Error('single provider exclusion failed');
if (!document.querySelector('#gprovider span').textContent.includes('排除 1 个供应商')) throw Error('exclusion label failed');
setFilterMode('gmodel','exclude');checkFilter('gmodel','other',false);checkFilter('gmodel','model');
if (DATA.rows.length !== 1 || DATA.rows[0].model!=='other') throw Error('provider/model exclusion failed');
document.querySelector('#greset').onclick();
if (document.querySelector('#gprovider-mode').value!=='include' || document.querySelector('#gmodel-mode').value!=='include') throw Error('filter mode reset failed');
checkFilter('gprovider','p');checkFilter('gmodel','other');
if (DATA.rows.length !== 0 || DATA.models.length !== 0) throw Error('empty filter failed');
if (document.querySelector('#filter-empty').hidden || !document.querySelector('#filter-empty-title').textContent.includes('没有符合') || document.querySelector('#filter-empty-note').textContent || document.querySelector('#local-scope-note').hidden) throw Error('empty filtered state failed');
if (document.querySelector('#activity-chart').innerHTML !== '') throw Error('stale chart');
document.querySelector('#empty-reset').onclick();
if (!document.querySelector('#filter-empty').hidden) throw Error('empty state reset failed');
document.querySelector('#gdate').onclick();
document.querySelectorAll('.date-presets button').find(button=>button.dataset.dateRange==='7').onclick();
if (DATA.rows.length !== 3 || document.querySelector('#gfrom').value!=='1969-12-26' || document.querySelector('#gto').value!=='1970-01-01') throw Error('date preset failed');
if(!document.querySelector('#gdate span').textContent.includes('近 7 天'))throw Error('date trigger label failed');
document.querySelectorAll('.date-presets button').find(button=>button.dataset.dateRange==='month').onclick();
if (document.querySelector('#gfrom').value!=='1970-01-01') throw Error('month preset failed');
document.querySelector('#gdate-clear').onclick();
if (DATA.rows.length!==3 || document.querySelector('#gfrom').value || document.querySelector('#gto').value) throw Error('date clear failed');
document.querySelector('#gfrom').value='1970-01-02';document.querySelector('#gto').value='1970-01-01';applyGlobal();
if (DATA.rows.length!==0 || document.querySelector('#date-error').hidden || !document.querySelector('#filter-empty-title').textContent.includes('日期范围无效') || !document.querySelector('#filter-empty-note').textContent.includes('开始日期不能晚于结束日期')) throw Error('date validation failed');
document.querySelector('#gdate-close').onclick();
document.querySelector('#greset').onclick();
if (DATA.rows.length !== 3 || selectedFilterValues('gprovider').length || selectedFilterValues('gmodel').length) throw Error('filter reset failed');
const baseRows=ORIGINAL.rows, zero={...baseRows[0],model:'zero',tot:0,in:0,out:0,cr:0,cost:0,cost_missing:false};
{
  const toggle=$('#compare-previous'),box=$('#period-comparison'),breakdown=$('#period-breakdown');
  const ranking=$('#change-models'),contributions=$('#change-sessions');
  const buttons=()=>[...ranking.innerHTML.matchAll(/<button [^>]*data-change-model="([^"]+)"[^>]*>([^<]*)</g)];
  function chooseModel(name){
    const found=buttons().find(match=>match[2]===name);
    if(!found)throw Error('missing change model button: '+name);
    ranking.onclick({target:{closest:()=>({dataset:{changeModel:found[1]}})}});
    if(contributions.hidden)throw Error('contributions did not open: '+name);
    return contributions.innerHTML;
  }
  function expectChange(markup,marker,current,previous,delta,added=false){
    const rows=markup.split('<tr>').slice(1).map(row=>row.split('</tr>')[0]).filter(row=>row.includes(marker));
    const values=[current,previous,delta].map(v=>'<td>'+v+'</td>').join('');
    if(rows.length!==1||!rows[0].includes(values)||rows[0].includes('本期新增')!==added)throw Error('incorrect change for '+marker+': '+rows.join(' | '));
  }
  if(!box.hidden||!breakdown.hidden)throw Error('comparison must be opt-in');
  toggle.checked=true;toggle.onchange();
  if(box.hidden||!breakdown.hidden||!box.textContent.includes('完整起止日期'))throw Error('unbounded comparison needs a date range');
  if(!$('#local-scope-note').hidden)throw Error('comparison alone is not a scope filter');
  if(previousPeriod('2024-03-01','2024-03-01').from!=='2024-02-29'||previousPeriod('2026-01-01','2026-01-07').from!=='2025-12-25')throw Error('previous calendar interval failed');
  for(const pair of [['2026-01-02','2026-01-01'],['0001-01-01','0001-01-01'],['2024-02-30','2024-03-07'],['','2024-03-07'],['2024-03-01','']])if(previousPeriod(...pair))throw Error('invalid comparison: '+pair);
  const row=(d,model,tot,cost,extra={})=>({...zero,d,t:d+' 12:00',h:12,model,prov:'p',tot,in:tot,out:0,reason:0,cr:0,cw:0,cost,device_ids:['device-a'],...extra});
  const prior=[row('2024-02-23','model',200,8),row('2024-02-29','other',10,2)];
  const current=[row('2024-03-01','model',180,6),row('2024-03-07','other',60,5),row('2024-03-02','other',0,1)];
  ORIGINAL.rows=[...prior,...current,row('2024-02-22','other',900,90),row('2024-03-08','other',900,90),
    row('2024-02-28','other',900,90,{prov:'q'}),row('2024-02-28','other',900,90,{device_ids:['device-b']}),row('2024-03-05','other',900,90,{device_ids:['device-b']})];
  $('#gfrom').value='2024-03-01';$('#gto').value='2024-03-07';$('#gdevice').value='device-a';setFilterMode('gprovider','exclude');checkFilter('gprovider','q');
  const expectCompare=(...parts)=>{for(const part of parts)if(!box.innerHTML.includes(part))throw Error('comparison missing '+part+': '+box.innerHTML);};
  expectCompare('上期 2024-02-23 至 2024-02-29','+30（+14.3%）','+¥2.00（+20.0%）','p / other','+50 Token');
  if(DATA.rows.length!==3)throw Error('previous records leaked into current view');
  if(breakdown.hidden||breakdown.open||!contributions.hidden||contributions.innerHTML)throw Error('comparison must start collapsed without session details');
  breakdown.open=true;
  expectChange(ranking.innerHTML,'p / other',60,10,'+50');
  expectChange(chooseModel('p / other'),'<small>'+esc(zero.sid)+'</small>',60,10,'+50');
  checkFilter('gmodel','model');expectCompare('−20（−10.0%）','−¥2.00（−25.0%）','无正增量');
  if(!contributions.hidden||contributions.innerHTML||ranking.innerHTML.includes('p / other'))throw Error('model filter left a stale comparison');
  setFilterMode('gmodel','exclude');expectCompare('+50（+500.0%）','+¥4.00（+200.0%）');
  prior[1].cost=0;prior[1].cost_missing=true;applyGlobal();expectCompare('无法比较','上期 1 条缺价');
  prior[1].cost_missing=false;prior[1].tot=prior[1].in=0;applyGlobal();expectCompare('<strong>+60</strong>','<strong>+¥6.00</strong>');
  if(box.innerHTML.includes('%'))throw Error('zero baseline must not show rates');
  expectChange(ranking.innerHTML,'p / other',60,0,'+60'); // A zero-token baseline is still a record.
  ORIGINAL.rows=[...current,row('2024-02-25','other',40,5),row('2024-02-26','other',1,0,{cost_missing:true})];applyGlobal();expectCompare('<strong>+¥1.00</strong>','上期 1 条缺价');
  ORIGINAL.rows=current;applyGlobal();expectCompare('上期无匹配记录','<strong>+60</strong>');
  expectChange(ranking.innerHTML,'p / other',60,0,'+60',true);
  toggle.checked=false;restoreFilterState();if(!toggle.checked)throw Error('comparison opt-in not restored');
  ORIGINAL.rows=[...prior,row('2024-02-27','other',10,0,{cost_missing:true})];applyGlobal();expectCompare('本期无匹配记录','无法比较');
  $('#greset').onclick();$('#gfrom').value='2024-03-01';$('#gto').value='2024-03-07';
  const day='2024-03-07',oldDay='2024-02-24';
  const flat=Array.from({length:101},(_,i)=>row(day,'unchanged',1,0,{sid:'flat-'+i}));
  ORIGINAL.rows=[row(day,'same',30,2,{prov:'q'}),row('2024-03-02','same',10,1),row(oldDay,'same',20,1,{prov:'q'}),...flat,row(oldDay,'unchanged',101,0)];applyGlobal();
  $('#page-next').onclick();$('#stab-next').onclick();
  const csv=buildFilteredCsv(),rows=DATA.rows;activitySpan=2;toggle.checked=true;toggle.onchange();
  expectCompare('p / same','+10 Token · 2 个模型并列');
  breakdown.open=true;expectChange(chooseModel('q / same'),'<small>'+esc(zero.sid)+'</small>',30,20,'+10');
  if(activitySpan!==2||rows!==DATA.rows||csv!==buildFilteredCsv()||page!==1||tablePages.stab!==1)throw Error('comparison drill-down modified the current view');

  // Same titles, a zero baseline, and a larger opposing change. Other raw pairs share the same session IDs.
  const msg=(d,sid,tot,model='M<&',prov='<p>')=>row(d,model,tot,0,{sid,title:'<同名>',prov});
  ORIGINAL.rows=[msg(day,'id<2>',50),msg(oldDay,'id<2>',0),msg(day,'id<1>',30),msg(oldDay,'id<1>',20),msg(day,'id<1>',40),
    msg(day,'new',12),msg(oldDay,'opposite',100),msg(day,'id<1>',900,'M<&','q'),msg(oldDay,'id<1>',800,'m<&')];applyGlobal();
  const rawName='&lt;p&gt; / M&lt;&amp;',markup=chooseModel(rawName);
  expectChange(ranking.innerHTML,rawName,132,120,'+12');
  expectChange(markup,'id&lt;1&gt;',70,20,'+50');expectChange(markup,'id&lt;2&gt;',50,0,'+50');expectChange(markup,'<small>new</small>',12,0,'+12',true);
  if(!markup.includes('&lt;同名&gt;')||markup.includes('<同名>')||markup.includes('opposite')||markup.indexOf('id&lt;1&gt;')>markup.indexOf('id&lt;2&gt;'))throw Error('session escaping, direction or deterministic tie failed');
  expectChange(chooseModel('&lt;p&gt; / m&lt;&amp;'),'id&lt;1&gt;',0,800,'−800'); // Only the previous period saw this exact pair.

  ORIGINAL.rows=[row(day,'down6',25,0,{sid:'opposing-gain'})];
  for(let i=6;i>=0;i--){
    ORIGINAL.rows.push(row(day,'up'+i,i===6?1:10,0),row(oldDay,'down6',15,0,{sid:'loss-'+i}));
    if(i<6)ORIGINAL.rows.push(row(oldDay,'down'+i,50,0));
  }
  applyGlobal();expectCompare('p / up0','+10 Token · 6 个模型并列');
  const expected=['up0','up1','up2','up3','up4','down6','down0','down1','down2','down3'].map(m=>'p / '+m);
  if(buttons().map(match=>match[2]).join('|')!==expected.join('|')||!ranking.innerHTML.includes('增长模型（前 5）')||!ranking.innerHTML.includes('下降模型（前 5）'))throw Error('top five per direction or tie order failed');
  const losses=chooseModel('p / down6');
  if(!losses.includes('下降贡献会话（前 5）'))throw Error('contribution heading lost direction or limit');
  const lossIds=[...losses.matchAll(/<small>([^<]+)</g)].map(match=>match[1]);
  if(lossIds.join(',')!=='loss-0,loss-1,loss-2,loss-3,loss-4')throw Error('decline contributors must be the five largest losses, tied by ID');
  toggle.checked=false;toggle.onchange();
  if(!breakdown.hidden||breakdown.open||ranking.innerHTML||!contributions.hidden||contributions.innerHTML)throw Error('disabled comparison left stale models or sessions');
  toggle.checked=true;toggle.onchange();breakdown.open=true;chooseModel('p / up0');$('#gto').value='';$('#gto').onchange();
  if(!breakdown.hidden||ranking.innerHTML||!contributions.hidden||contributions.innerHTML||!box.textContent.includes('完整起止日期'))throw Error('incomplete dates left a stale breakdown');
  ORIGINAL.rows=[row(day,'same',10,0),row(oldDay,'same',10,0)];$('#gto').value=day;applyGlobal();
  if(breakdown.hidden||buttons().length||$('#no-model-change').hidden||!ranking.innerHTML.includes('无变化'))throw Error('missing unchanged-model state');
  ORIGINAL.rows=baseRows;$('#greset').onclick();if(!box.hidden||toggle.checked)throw Error('comparison reset failed');
}
ORIGINAL.rows=[...baseRows,zero];applyGlobal();
if(DATA.models.some(model=>model.model==='zero'))throw Error('zero-token model appeared after reset');
ORIGINAL.rows=[zero];applyGlobal();
if(DATA.daily.length || DATA.sessions.length || DATA.models.length || !document.querySelectorAll('.k-sub')[0].textContent.includes('0 个活跃日'))throw Error('zero-token active day/session semantics failed');
$('#readonly-banner').hidden=true;applyGlobal();
if($('#empty-refresh').hidden || $('#empty-refresh').disabled || $('#filter-empty-note').textContent)throw Error('interactive empty report needs only the refresh action');
$('#readonly-banner').hidden=false;
const fee={...baseRows[0],message_id:'fee',sid:'mixed',model:'mixed',in:0,out:0,reason:0,cr:0,cw:0,tot:0,original_cost:2,cost:14,cost_missing:false};
const usage={...fee,message_id:'used',in:10,tot:10,original_cost:0,cost:3};
const feeOnly={...fee,message_id:'solo',sid:'solo',model:'MIXED',d:'1970-01-02',original_cost:3,cost:21};
ORIGINAL.rows=[fee,usage,feeOnly];applyGlobal();
if(DATA.models.find(m=>m.model==='mixed')?.messages!==1 || DATA.sessions.find(s=>s.id==='mixed')?.messages!==2)throw Error('charge changed token or message counts');
for(const groups of [DATA.models,DATA.sessions,DATA.daily])if(groups.length!==2 || groups.find(g=>g.total===10)?.cost!==17 || groups.find(g=>g.total===0)?.cost!==21)throw Error('charge lost in grouped costs');
if(document.querySelectorAll('.k-value')[4].textContent!=='¥38.00' || DATA.days.length!==1 || DATA.activity_hours.length!==1)throw Error('mixed charge headline/activity mismatch');
document.querySelector('#gfrom').value=feeOnly.d;applyGlobal();
if(!document.querySelector('#filter-empty').hidden || DATA.days.length || !document.querySelectorAll('.k-sub')[3].textContent.startsWith('0 个') || !document.querySelector('#activity-insights').innerHTML.includes('无用量'))throw Error('cost-only date shown as empty or active');
if($('#activity-stats').innerHTML.includes('data-day='))throw Error('a zero-token peak must not be actionable');
const [hoursView,calendarView]=document.querySelectorAll('#heatmap-controls button');
if($('#activity-summary').textContent!=='')throw Error('default heatmap repeats overview totals');
calendarView.onclick();
if(modelDistributionGroups('total').length || modelDistributionGroups('cost')[0]?.value!==21 || !$('#activity-summary').textContent.includes('¥21.00'))throw Error('cost-only group lost or ranked by tokens');
hoursView.onclick();
if($('#activity-summary').textContent!=='')throw Error('returning to the hourly heatmap left a year summary');
if(!buildFilteredCsv().includes(',3,21,已知,') || document.querySelectorAll('.k-value')[4].textContent!=='¥21.00')throw Error('cost-only CSV and headline disagree');
document.querySelector('#gfrom').value='';
ORIGINAL.rows=baseRows.map(row=>({...row,cost:row.prov==='q'&&row.model==='model'?12:0,cost_missing:row.prov==='p'}));applyGlobal();
function expectCostKpi(value,note){
  const trigger=$('#missing-details');
  if(document.querySelectorAll('.k-value')[4].textContent!==value || trigger.textContent!==note || trigger.hidden!==!note || document.querySelectorAll('.k-sub')[5].textContent!=='')throw Error('incorrect cost KPI: expected '+value+' / '+note);
}
expectCostKpi('¥12.00','1 条缺价未计入');
if(DATA.models.find(model=>model.prov==='p').missing!==1 || DATA.sessions[0].missing!==1 || DATA.devices.find(device=>device.id==='device-a').missing!==1 || DATA.daily[0].missing!==1)throw Error('missing-price aggregates failed: '+JSON.stringify({models:DATA.models,sessions:DATA.sessions,devices:DATA.devices,daily:DATA.daily}));
if(!document.querySelector('#mtab tbody').innerHTML.includes('缺价') || !document.querySelector('#model-cost-distribution').innerHTML.includes('缺价'))throw Error('missing-price rendering failed');
document.querySelector('#model-cost-distribution').onclick({target:{closest:()=>({dataset:{modelIndex:'0'}})}});
if(!document.querySelector('#model-dialog-rows').innerHTML.includes('缺价'))throw Error('missing-price model dialog failed');
document.querySelector('#model-dialog-close').onclick();
checkFilter('gprovider','p');expectCostKpi('缺价','1 条缺价未计入');
setFilterMode('gprovider','exclude');expectCostKpi('¥12.00','');
checkFilter('gmodel','other');expectCostKpi('¥0.00','');
document.querySelector('#greset').onclick();expectCostKpi('¥12.00','1 条缺价未计入');
ORIGINAL.rows=baseRows;applyGlobal();
checkFilter('gprovider','p');saveFilterState();const persisted=sessionStorage.getItem(filterStateKey);document.querySelector('#greset').onclick();sessionStorage.setItem(filterStateKey,persisted);restoreFilterState();applyGlobal();
if(DATA.rows.length!==1 || DATA.rows[0].prov!=='p')throw Error('filter state restore failed');
document.querySelector('#greset').onclick();
document.querySelector('#gdevice').value='device-a';applyGlobal();
if (DATA.rows.some(r=>!r.device_ids.includes('device-a'))) throw Error('device filter failed');
document.querySelector('#gdevice').value='';applyGlobal();
document.querySelector('#q').value='does-not-exist';render();
if(messageRows().length!==0 || !$('#local-scope-note').hidden) throw Error('detail search should not change global scope');
document.querySelector('#q').value='';render();
const beforeCsv=DATA;
DATA={...DATA,rows:[{...ORIGINAL.rows[0],message_id:'=formula',title:'needle, "quoted"\\nline',cost:0,cost_missing:true}]};
document.querySelector('#q').value='needle';
const filteredCsv=buildFilteredCsv();
if(!filteredCsv.startsWith('\uFEFF') || !filteredCsv.includes('消息ID') || !filteredCsv.includes("'=formula") || !filteredCsv.includes('"needle, ""quoted""\\nline"') || !filteredCsv.includes('缺价'))throw Error('filtered CSV BOM/escaping/status failed');
DATA=beforeCsv;document.querySelector('#q').value='';render();
const saved=DATA;
DATA={...DATA,rows:[
  {d:'2026-01-02',sid:'s1',title:'<script>',tot:10,cost:1,cost_missing:false,cr:1,prov:'p',model:'m'},
  {d:'2026-01-02',sid:'s1',title:'<script>',tot:5,cost:0,cost_missing:true,cr:0,prov:'p',model:'m2'},
  {d:'2026-01-02',sid:'s2',title:'other',tot:3,cost:2,cost_missing:false,cr:0,prov:'p',model:'m'}
],daily:[{date:'2026-01-01',total:0,cost:0},{date:'2026-01-02',total:18,cost:3},{date:'2026-01-10',total:0,cost:0}],activity_hours:[]};
activitySpan=0;activityOffset=0;drawActivity();
document.querySelectorAll('#heatmap-controls button')[1].onclick();
let calendar=document.querySelector('#activity-heatmap').innerHTML;
if(!calendar.includes('2026-01-02') || !calendar.includes('周一') || !calendar.includes('18 token') || document.querySelector('#calendar-nav').hidden) throw Error('calendar heatmap failed');
if(!['周一','周二','周三','周四','周五','周六','周日'].every(day=>calendar.includes(day)) || !calendar.includes('viewBox="0 0 690 211"')) throw Error('calendar weekday labels or aligned height failed');
if(!calendar.includes('url(#calendar-scale)') || !calendar.includes('每日 token') || !document.querySelector('#activity-summary').textContent.includes('2026 年') || !document.querySelector('#activity-insights').innerHTML.includes('1 / 365 天')) throw Error('calendar scale or yearly insights failed');
activitySpan=1;activityOffset=0;drawActivity();
if(!document.querySelector('#activity-summary').textContent.includes('18') || !document.querySelector('#activity-insights').innerHTML.includes('1 / 365 天') || !document.querySelector('#activity-heatmap').innerHTML.includes('2026-01-02')) throw Error('calendar affected by trend zoom');
activitySpan=0;activityOffset=0;drawActivity();
function checkArrows(id,moves) {
  const chart=$(id),queryAll=chart.querySelectorAll;
  let focused,prevented;
  const cells=[...chart.innerHTML.matchAll(/data-day="([^"]+)"/g)].map(([,day])=>({closest(){return this;},matches:s=>s==='[data-day]',focus(){focused=day;}}));
  chart.querySelectorAll=s=>s==='[data-day]'?cells:[];
  for(const [index,key,expected] of moves){
    focused=null;prevented=false;
    chart.onkeydown({type:'keydown',currentTarget:chart,target:cells[index],key,preventDefault(){prevented=true;}});
    if(focused!==expected || prevented!==!!expected)throw Error(id+' '+key+' at '+index+' focused '+focused+' instead of '+expected);
  }
  chart.querySelectorAll=queryAll;
}
checkArrows('#activity-heatmap',[[7,'ArrowLeft','2026-01-01'],[7,'ArrowRight','2026-01-15'],[7,'ArrowUp','2026-01-07'],[7,'ArrowDown','2026-01-09'],[2,'ArrowLeft','2026-01-01'],[363,'ArrowRight','2026-12-31']]);
checkArrows('#activity-chart',[[1,'ArrowLeft','2026-01-01'],[1,'ArrowRight','2026-01-03'],[1,'ArrowDown',null]]);
let calendarPrevented=false;
document.querySelector('#activity-heatmap').onkeydown({type:'keydown',key:'Enter',preventDefault:()=>{calendarPrevented=true;},target:{closest:()=>({dataset:{day:'2026-01-02'}})}});
if(!calendarPrevented || !document.querySelector('#activity-dialog').open) throw Error('calendar keyboard selection failed');
document.querySelector('#activity-dialog').close();
DATA={...DATA,daily:[{date:'2025-12-30',total:1,cost:1},{date:'2026-01-02',total:18,cost:3}]};activitySpan=0;activityOffset=0;drawActivity();
if(!document.querySelector('#calendar-year').innerHTML.includes('2025 年') || !document.querySelector('#calendar-year').innerHTML.includes('2026 年')) throw Error('calendar year options failed');
document.querySelector('#calendar-year').onchange({target:{value:'2025'}});
calendar=document.querySelector('#activity-heatmap').innerHTML;
if(!calendar.includes('2025-12-30') || !calendar.includes('data-day="2025-01-01"') || document.querySelector('#calendar-year').value!=='2025' || (calendar.match(/data-day=/g)||[]).length!==365) throw Error('calendar year selection failed');
document.querySelector('#calendar-year').onchange({target:{value:'2026'}});
if(document.querySelector('#calendar-year').value!=='2026' || !document.querySelector('#activity-heatmap').innerHTML.includes('2026-12-31')) throw Error('calendar next year failed');
DATA={...DATA,daily:[{date:'2024-02-29',total:4,cost:1}]};activitySpan=0;drawActivity();
calendar=document.querySelector('#activity-heatmap').innerHTML;
if((calendar.match(/data-day=/g)||[]).length!==366 || !calendar.includes('2024-02-29')) throw Error('leap year calendar failed');
const gapBase=DATA;
DATA={...DATA,rows:[
  {d:'2024-01-02',sid:'gap-1',title:'gap',tot:1,cost:1,cost_missing:false,cr:0,prov:'p',model:'m'},
  {d:'2026-01-02',sid:'gap-2',title:'gap',tot:1,cost:1,cost_missing:false,cr:0,prov:'p',model:'m'}
],daily:[{date:'2024-01-02',total:1,cost:1},{date:'2026-01-02',total:1,cost:1}],activity_hours:[]};
calendarYear=2025;activitySpan=0;activityOffset=0;drawActivity();
if(!document.querySelector('#activity-heatmap').innerHTML.includes('2025 年每日 token 热力图') || !document.querySelector('#activity-summary').textContent.includes('总 token：0'))throw Error('gap year calendar failed');
DATA=gapBase;activitySpan=0;activityOffset=0;drawActivity();
DATA={...DATA,daily:[{date:'2026-01-01',total:0,cost:0},{date:'2026-01-02',total:18,cost:3},{date:'2026-01-10',total:0,cost:0}]};activitySpan=0;activityOffset=0;
document.querySelectorAll('#heatmap-controls button')[0].onclick();
if(!document.querySelector('#calendar-nav').hidden || !document.querySelector('#activity-heatmap').innerHTML.includes('热力图')) throw Error('hourly heatmap switch failed');
const hourlyHeat=document.querySelector('#activity-heatmap').innerHTML;
activitySpan=1;activityOffset=0;drawActivity();
if(document.querySelector('#activity-heatmap').innerHTML!==hourlyHeat)throw Error('weekly heatmap changed with trend zoom');
activitySpan=0;activityOffset=0;drawActivity();
if((document.querySelector('#activity-chart').innerHTML.match(/tabindex="0"/g)||[]).length!==1)throw Error('chart has too many tab stops');
const chartElement=document.querySelector('#activity-chart'), hit={closest:selector=>selector==='.trend-legend'?null:{dataset:{day:'2026-01-02'}}};
chartElement.onwheel({clientX:60,deltaY:-1,preventDefault(){}});
if(activitySpan!==7) throw Error('wheel zoom failed');
chartElement.onpointerdown({button:0,clientX:500,shiftKey:false,pointerId:1,target:hit});
chartElement.onpointermove({clientX:396});chartElement.onpointerup({clientX:396,pointerId:1});
if(activityOffset!==1) throw Error('drag pan failed');
const chart=document.querySelector('#activity-chart').innerHTML;
if((chart.match(/data-day=/g)||[]).length!==7 || !chart.includes('2026-01-02') || !chart.includes('2026-01-08')) throw Error('zoom and pan failed');
chartElement.onpointerdown({button:0,clientX:80,shiftKey:false,pointerId:1,target:hit});
chartElement.onpointerup({clientX:80,pointerId:1});
if(!document.querySelector('#activity-dialog').open) throw Error('dialog did not open');
if(!document.querySelector('#activity-dialog-title').textContent.includes('2026-01-02')) throw Error('pointer click selected wrong date');
let details=document.querySelector('#activity-day-detail').innerHTML;
if(!details.includes('&lt;script&gt;') || details.includes('<script>') || !details.includes('15') || !details.includes('1 条缺价')) throw Error('daily session details failed');
if(!details.includes('当日总用量</span><strong>18 Token') || !details.includes('当日总参考花费</span><strong>¥3.00') || !details.includes('1 条缺价，仅已知部分')) throw Error('daily totals failed');
if(!details.includes('模型占比</th>') || details.includes('仅统计当前筛选和当日消息')) throw Error('daily detail hint not simplified');
if(!details.includes('p / m · 用量 66.7% · 花费 100.0%') || !details.includes('p / m2 · 用量 33.3% · 花费 缺价')) throw Error('daily model shares failed');
if(details.indexOf('&lt;script&gt;')>details.indexOf('other')) throw Error('sessions not ranked by daily tokens');
DATA={...DATA,rows:DATA.rows.filter(r=>r.sid==='s2'),daily:[{date:'2026-01-02',total:3,cost:2}]};
drawActivity();details=document.querySelector('#activity-day-detail').innerHTML;
if(details.includes('&lt;script&gt;') || !details.includes('other') || !details.includes('3 Token') || !details.includes('¥2.00')) throw Error('selected-day details ignored filter');
let prevented=false;
document.querySelector('#activity-chart').onkeydown({key:'Enter',currentTarget:document.querySelector('#activity-chart'),preventDefault:()=>{prevented=true;},target:{closest:()=>({dataset:{day:'2026-01-02'}})}});
if(!prevented || !document.querySelector('#activity-day-detail').innerHTML.includes('other')) throw Error('keyboard day selection failed');
showActivityDay('2026-01-03');
if(!document.querySelector('#activity-day-detail').innerHTML.includes('当天没有匹配') || !document.querySelector('#activity-day-detail').innerHTML.includes('0 Token')) throw Error('empty day failed');
DATA={...DATA,rows:[{d:'2026-01-03',sid:'s3',title:'zero',tot:0,cost:0,cost_missing:true,prov:'p',model:'zero'}]};
showActivityDay('2026-01-03');
if(!document.querySelector('#activity-day-detail').innerHTML.includes('用量 0.0% · 花费 缺价')) throw Error('zero-cost model share failed');
document.querySelector('#activity-close').onclick();
if(document.querySelector('#activity-dialog').open) throw Error('dialog did not close');
DATA={...DATA,daily:[{date:'2026-01-01',total:0,cost:0},{date:'2026-01-10',total:0,cost:0}]};activitySpan=0;activityOffset=0;drawActivity();
document.querySelectorAll('#activity-controls button')[2].onclick();
if(activitySpan!==7 || activityOffset!==3) throw Error('week preset failed');
document.querySelectorAll('#activity-controls button')[0].onclick();
if(activitySpan!==10 || activityOffset!==0) throw Error('all preset failed');
document.querySelector('#trend-zoom-in').onclick();
if(activitySpan!==7) throw Error('zoom in button failed');
document.querySelector('#trend-zoom-out').onclick();
if(activitySpan!==10) throw Error('zoom out button failed');
document.querySelectorAll('#activity-controls button')[2].onclick();
document.querySelector('#trend-left').onpointerdown({button:0,pointerId:1});document.querySelector('#trend-left').onpointerup();
if(activityOffset!==2) throw Error('pan button failed');
let arrowPrevented=false;
document.querySelector('#trend-controls').onkeydown({key:'ArrowRight',currentTarget:document.querySelector('#trend-controls'),preventDefault:()=>{arrowPrevented=true;}});
if(!arrowPrevented || activityOffset!==3) throw Error('keyboard pan failed');
document.querySelectorAll('#activity-controls button')[0].onclick();
const plotX=fraction=>activityLeft+activityWidth*fraction;
chartElement.onpointerdown({button:0,clientX:plotX(.21),shiftKey:true,pointerId:1,target:hit});
chartElement.onpointermove({clientX:plotX(.51)});chartElement.onpointerup({clientX:plotX(.51),pointerId:1});
if(activityOffset!==1 || activitySpan!==6) throw Error('box zoom minimum failed');
chartElement.onpointerdown({button:0,clientX:plotX(.21),shiftKey:true,pointerId:1,target:hit});
chartElement.onpointermove({clientX:plotX(.23)});chartElement.onpointerup({clientX:plotX(.23),pointerId:1});
if(hourSpan!==24 || activitySpan!==1) throw Error('single day box zoom failed');
hourSpan=0;hourOffset=0;
DATA={...DATA,rows:[],daily:[],activity_hours:[]};drawActivity();
if(document.querySelector('#activity-chart').innerHTML!=='' || document.querySelector('#activity-summary').textContent!=='无匹配数据') throw Error('empty filtered window failed');
DATA=saved;activitySpan=0;activityOffset=0;activitySelected='';applyGlobal();
DATA={...DATA,rows:[{d:'2026-01-02',h:5,tot:10,cost:2},{d:'2026-01-02',h:6,tot:20,cost:3}],daily:[{date:'2026-01-02',total:30,cost:5}],activity_hours:[]};
activitySpan=1;activityOffset=0;hourSpan=0;hourOffset=0;drawActivity();
chartElement.onwheel({clientX:60,deltaY:-1,preventDefault(){}});
if(hourSpan!==18 || !chartElement.innerHTML.includes('2026-01-02 05:00–06:00：10 token，¥2.00')) throw Error('hourly zoom and aggregation failed: '+hourSpan+' '+chartElement.innerHTML.slice(-1200));
for(let i=0;i<20;i++) chartElement.onwheel({clientX:60,deltaY:-1,preventDefault(){}});
if(hourSpan!==6 || (chartElement.innerHTML.match(/data-day=/g)||[]).length!==6) throw Error('hourly zoom limit failed');
chartElement.onwheel({clientX:60,deltaY:1,preventDefault(){}});
if(hourSpan!==8) throw Error('hourly zoom out failed');
document.querySelectorAll('#activity-controls button')[0].onclick();
if(hourSpan!==0) throw Error('daily preset did not reset hourly zoom');
chartElement.onpointerdown({button:0,clientX:205,shiftKey:true,pointerId:1,target:hit});
chartElement.onpointermove({clientX:422.5});chartElement.onpointerup({clientX:422.5,pointerId:1});
if(hourSpan<6 || hourSpan>=24 || (chartElement.innerHTML.match(/data-day=/g)||[]).length!==hourSpan) throw Error('daily box zoom to hours failed');
chartElement.onpointerdown({button:0,clientX:205,shiftKey:true,pointerId:1,target:hit});
chartElement.onpointermove({clientX:220});chartElement.onpointerup({clientX:220,pointerId:1});
if(hourSpan!==6) throw Error('hourly box zoom minimum failed');
hourSpan=0;hourOffset=0;
DATA={...DATA,rows:[{d:'2026-01-01',h:23,sid:'a',title:'previous',tot:7,cost:1,cost_missing:false,prov:'p',model:'m',cr:0},{d:'2026-01-02',h:0,sid:'b',title:'current',tot:9,cost:2,cost_missing:false,prov:'p',model:'m',cr:0},{d:'2026-01-02',h:1,sid:'b',title:'current',tot:30,cost:5,cost_missing:false,prov:'p',model:'m',cr:0}],daily:[{date:'2026-01-01',total:7,cost:1},{date:'2026-01-02',total:39,cost:7}],activity_hours:[]};
activitySpan=1;activityOffset=1;hourSpan=6;hourOffset=0;drawActivity();
moveActivity(-1);
if(hourOffset!==-1 || !chartElement.innerHTML.includes('2026-01-01 23:00–24:00') || !chartElement.innerHTML.includes('2026-01-02 00:00–01:00') || !chartElement.innerHTML.includes('>token</text>') || !chartElement.innerHTML.includes('2026-01-01 至 2026-01-02')) throw Error('hourly cross-day pan or date label failed');
selectActivityDay({target:{closest:()=>({dataset:{day:'2026-01-02',hour:'0'}})}});
details=document.querySelector('#activity-day-detail').innerHTML;
if(!document.querySelector('#activity-dialog-title').textContent.includes('2026-01-02 00:00–01:00') || !details.includes('该小时总用量</span><strong>9 Token') || !details.includes('¥2.00') || details.includes('¥7.00')) throw Error('hourly consumption details failed');
drawActivity();
if(!document.querySelector('#activity-dialog-title').textContent.includes('00:00–01:00')) throw Error('hour selection lost on redraw');
document.querySelector('#activity-dialog').close();
chartElement.onpointerdown({button:0,clientX:70,shiftKey:false,pointerId:1,target:hit});chartElement.onpointerup({clientX:70,pointerId:1});
if(!document.querySelector('#activity-dialog-title').textContent.includes('2026-01-01 23:00–24:00')) throw Error('hourly pointer selection failed');
document.querySelector('#activity-dialog').close();hourSpan=0;hourOffset=0;
DATA=saved;activitySpan=0;activityOffset=0;activitySelected='';applyGlobal();
const models=Array.from({length:106},(_,i)=>({prov:'p',model:i===0?'<unsafe>':'model'+i,total:106-i,cost:i,input:0,output:0,cache:0,messages:1,share:1}));
DATA={...DATA,models,projects:[],sessions:[]};tablePages.mtab=0;renderSummaries();renderModelDistribution('#model-distribution','total',n=>nf(n));renderModelDistribution('#model-cost-distribution','cost',n=>nf(n));
if((document.querySelector('#mtab tbody').innerHTML.match(/<tr>/g)||[]).length!==100 || document.querySelector('#mtab-pagination').hidden) throw Error('model pagination failed');
document.querySelector('#mtab-next').onclick();
if((document.querySelector('#mtab tbody').innerHTML.match(/<tr>/g)||[]).length!==6) throw Error('second model page failed');
if(!document.querySelector('#model-distribution').innerHTML.includes('其他模型') || !document.querySelector('#model-distribution').innerHTML.includes('distribution-track')) throw Error('token distribution failed');
if(!document.querySelector('#model-cost-distribution').innerHTML.includes('其他模型')) throw Error('cost distribution failed');
document.querySelector('#model-distribution').onclick({target:{closest:()=>({dataset:{modelIndex:'0'}})}});
if(!document.querySelector('#model-dialog').open || !document.querySelector('#model-dialog-rows').innerHTML.includes('&lt;unsafe&gt;')) throw Error('model detail failed');
document.querySelector('#model-dialog-close').onclick();
document.querySelector('#model-cost-distribution').onclick({target:{closest:()=>({dataset:{modelIndex:'5'}})}});
if((document.querySelector('#model-dialog-rows').innerHTML.match(/<tr>/g)||[]).length!==101 || document.querySelector('#model-dialog-rows').innerHTML.includes('model105</td>')) throw Error('pie other detail failed');
document.querySelector('#model-dialog-close').onclick();
DATA={...DATA,models:[{prov:'provider-a',model:'shared',total:60,cost:2},{prov:'provider-b',model:'SHARED',total:50,cost:3},{prov:'provider-c',model:'other',total:100,cost:4}]};
renderModelDistribution('#model-distribution','total',n=>nf(n));
if(modelDistributionGroups('total')[0].value!==110 || modelDistributionGroups('cost')[0].value!==5) throw Error('model aggregation failed');
document.querySelector('#model-distribution').onclick({target:{closest:()=>({dataset:{modelIndex:'0'}})}});
if(!document.querySelector('#model-dialog-rows').innerHTML.includes('provider-a') || !document.querySelector('#model-dialog-rows').innerHTML.includes('provider-b')) throw Error('aggregated provider detail failed');
document.querySelector('#model-dialog-close').onclick();
DATA={...DATA,models};
if(modelName('opencode','deepseek-v4.1-flash-free')!=='deepseek-flash' || modelName('other','deepseek-v4.1-flash-free')!=='deepseek-v4.1-flash-free') throw Error('deepseek distribution alias failed');
DATA={...DATA,models:[{prov:'opencode',model:'deepseek-v4.1-flash-free',total:40,cost:0},{prov:'deepseek',model:'deepseek-flash',total:60,cost:1}]};
if(modelDistributionGroups('total').length!==1 || modelDistributionGroups('total')[0].value!==100 || modelDistributionGroups('total')[0].rows.length!==2) throw Error('deepseek provider aggregation failed');
DATA={...DATA,models};
 if(compactToken(999)!=='999' || compactToken(1500)!=='1.50 K' || compactToken(2000000)!=='2.00 M' || compactToken(3000000000)!=='3.00 B' || compactToken(1200000000000)!=='1.20 T' || compactToken(999999999)!=='1.00 B') throw Error('token unit formatting failed');
 DATA={...DATA,daily:[{date:'2026-01-02',total:999000000000,cost:0}],activity_hours:[],rows:[]};activitySpan=0;activityOffset=0;drawActivity();
 if(activityLeft<84 || activityWidth!==850-activityLeft-65 || chartX({clientX:activityLeft})!==0 || chartX({clientX:activityLeft+activityWidth})!==1) throw Error('token axis margin or interaction geometry failed');
 DATA={...DATA,current_sessions:[{'会话ID':'ses_a','会话标题':'<title>','总token':2,'已记录花费CNY':0,'目录':'/a/<b>'},{'会话ID':'ses_other','总token':1,'已记录花费CNY':0}]};
 renderCurrent();
 const offlineHTML=$('#currenttab tbody').innerHTML;
 if(offlineHTML.includes('只读') || offlineHTML.includes('data-action=') || !offlineHTML.includes('title="ses_a"') || !offlineHTML.includes('title="/a/&lt;b&gt;"'))throw Error('offline session metadata or actions incorrect');
 managedSessions=[{id:'ses_a',title:'a'}];manageReady=true;renderCurrent();
 const currentHTML=document.querySelector('#currenttab tbody').innerHTML;
 if(!currentHTML.includes('data-action="rename"') || !currentHTML.includes('data-action="open"') || !currentHTML.includes('未匹配') || !currentHTML.includes('&lt;title&gt;')) throw Error('inline session actions failed');
 for(const attr of ['aria-label="重命名会话：&lt;title&gt;"','title="重命名会话：ses_a"','aria-label="打开目录：/a/&lt;b&gt;"','title="打开目录：/a/&lt;b&gt;"'])if(!currentHTML.includes(attr))throw Error('missing session action metadata: '+attr);
 $('#manage-delete').onclick();if(!$('#manage-status').textContent.includes('勾选'))throw Error('missing deletion selection feedback');
 $('#manage-cancel').onclick();if($('#manage-status').textContent!=='')throw Error('idle session hint after cancelling selection');
 const shareModels=DATA.models;
 DATA={...DATA,models:[{prov:'p',model:'a',total:60,input:0,output:0,cache:0,cost:0,missing:0,messages:1,share:60},{prov:'p',model:'b',total:40,input:0,output:0,cache:0,cost:0,missing:0,messages:1,share:40}]};renderSummaries();
 if(!document.querySelector('#mtab tbody').innerHTML.includes('width:60.0%'))throw Error('model share bar is not actual share');
 DATA={...DATA,models:shareModels};
 setCurrentSessions([{'会话ID':'ses_a','会话标题':'old','总token':2,'已记录花费CNY':0},{'会话ID':'ses_other','会话标题':'delete','总token':1,'已记录花费CNY':0}]);
 reconcileManagedSessions([{id:'ses_a',title:'renamed',location:{directory:'/new'}}]);
 if(!ORIGINAL.current_sessions.some(row=>row['会话ID']==='ses_other'))throw Error('unmatched report session was silently discarded');
 setCurrentSessions(DATA.current_sessions.filter(row=>row['会话ID']!=='ses_other'));applyGlobal();
 if(ORIGINAL.current_sessions.some(row=>row['会话ID']==='ses_other') || DATA.current_sessions.some(row=>row['会话ID']==='ses_other'))throw Error('deleted local session resurrected after filtering');
 reconcileManagedSessions([{id:'ses_a',title:'renamed again',location:{directory:'/newer'}}]);applyGlobal();
 if(ORIGINAL.current_sessions.length!==1 || DATA.current_sessions[0]['会话标题']!=='renamed again' || ORIGINAL.current_sessions[0]['目录']!=='/newer')throw Error('managed session reconciliation failed');
 DATA={...DATA,models:shareModels};
summarySort.mtab={key:'cost',asc:false};tablePages.mtab=0;renderSummaries();
if(!document.querySelector('#mtab tbody').innerHTML.includes('<td>1</td><td>1</td>') || !document.querySelector('#mtab tbody').innerHTML.includes('model105')) throw Error('model ranking sort or numbering failed: '+document.querySelector('#mtab tbody').innerHTML.slice(0,500));
`,context);
assert.ok(elements.has('#page-label'));

// Shift the single-day fixture (including its aggregates) between same-tab reloads.
function reloadOn(day) {
  const data=day?JSON.stringify(embedded).replaceAll('1970-01-01',day):JSON.stringify({...embedded,rows:[],days:[],daily:[],activity_hours:[],models:[],sessions:[],projects:[],devices:[]});
  openReport(inlineScript.replace(/^let DATA = .*;/,()=>`let DATA = ${data};`));
}
const dateButtons=()=>document.querySelectorAll('.date-presets button');
const pick=range=>dateButtons().find(b=>b.dataset.dateRange===range).onclick();
function expectRange(from,to,range) {
  assert.deepEqual([element('#gfrom').value,element('#gto').value],[from,to]);
  const pressed=dateButtons().filter(b=>b.getAttribute('aria-pressed')==='true');
  assert.deepEqual(pressed.map(b=>b.dataset.dateRange),range?[range]:[]);
  if(range)assert.equal(element('#gdate span').textContent,range==='all'?'全部日期':pressed[0].textContent);
}
storage.set('ocusage-dashboard-filters-v1',JSON.stringify({version:1,from:'2024-03-01',to:'2024-03-07',compare:true,providers:{values:['p']}}));
reloadOn('2024-03-07');expectRange('2024-03-01','2024-03-07',null); // Legacy dates, not a shortcut.
reloadOn('2024-03-08');expectRange('2024-03-01','2024-03-07',null);
for(const [range,day,nextStart] of [['7','2024-03-07','2024-03-27'],['30','2024-03-30','2024-03-04'],['month','2024-03-07','2024-04-01']]) {
  reloadOn(day);pick(range);expectRange('2024-03-01',day,range); // Overlaps another preset.
  element('#gdevice').value='device-a';element('#gdevice').onchange();
  reloadOn('2024-04-02');expectRange(nextStart,'2024-04-02',range);
}
assert.equal(element('#gdevice').value,'device-a');
assert.match(element('#count').textContent,/^1 条/);
assert.match(element('#period-comparison').innerHTML,/本期 2024-04-01 至 2024-04-02 · 上期 2024-03-30 至 2024-03-31/);
const from=element('#gfrom');from.value='2024-03-31';from.onchange();from.value='2024-04-01';from.onchange();
expectRange('2024-04-01','2024-04-02',null);
assert.equal(element('#gdate span').textContent,'04/01 – 04/02');
reloadOn('2024-05-01');expectRange('2024-04-01','2024-04-02',null);
pick('30');reloadOn(null);expectRange('','','30');
assert.equal(element('#filter-empty-title').textContent,'暂无用量数据');
assert.match(element('#filter-empty-note').textContent,/OCU 主菜单/);
assert.equal(element('#empty-refresh').hidden,true);
reloadOn('2024-05-30');expectRange('2024-05-01','2024-05-30','30');
for(const id of ['#gdate-clear','#greset']) {
  pick('7');element(id).onclick();reloadOn('2024-06-01');expectRange('','','all');
}
// Project selection must survive reload by exact path, not label, sort position or basename.
storage.clear();
const projectRow=(message_id,proj,tot)=>({...embedded.rows[0],message_id,sid:message_id,proj,tot,in:tot,out:0,reason:0,cr:0,cw:0});
const special='/a/<app> & "q"';
const projectRows=[projectRow('a',special,9),projectRow('b','/b/<app> & "q"',10),projectRow('c','',2),projectRow('d',null,1),projectRow('literal','未知项目',5)];
function loadProjects(rows) {
  return openReport(inlineScript.replace(/^let DATA = .*;/,()=>`let DATA = ${JSON.stringify({...embedded,rows})};`));
}
function clickProject(index) {
  element('#ptab tbody').onclick({target:{closest:()=>({dataset:{projectIndex:String(index)}})}});
}
const visibleIds=ctx=>vm.runInContext("DATA.rows.map(r=>r.message_id).join(',')",ctx);
let report=loadProjects(projectRows);
assert.doesNotMatch(element('#ptab tbody').innerHTML,/<app>/);assert.match(element('#ptab tbody').innerHTML,/&lt;app&gt;/);
clickProject(1);assert.equal(visibleIds(report),'a');assert.equal(element('#gproject-clear').title,'清除项目筛选：'+special);
report=loadProjects(projectRows);assert.equal(visibleIds(report),'a');assert.equal(element('#gproject-clear').hidden,false);
element('#gproject-clear').onclick();assert.equal(visibleIds(report),'a,b,c,d,literal');
clickProject(3);assert.equal(visibleIds(report),'c,d'); // Missing paths differ even from a real directory literally named 未知项目.
assert.equal(element('#local-scope-note').hidden,false,'an empty project path is still a scope filter');
report=loadProjects(projectRows);assert.equal(visibleIds(report),'c,d');assert.equal(element('#gproject-clear').hidden,false);
element('#greset').onclick();clickProject(2);assert.equal(visibleIds(report),'literal');
report=loadProjects([projectRows[0]]);assert.equal(visibleIds(report),'a');assert.equal(element('#gproject-clear').hidden,true); // Stale project in another report.
const manyProjects=Array.from({length:102},(_,i)=>projectRow('m'+i,'/p/'+i,i+1));
report=loadProjects(manyProjects);element('#ptab-next').onclick();clickProject(1);assert.equal(visibleIds(report),'m0'); // Second page in descending order.
vm.runInContext("Object.defineProperty(globalThis,'sessionStorage',{get(){throw Error('storage denied');}}); $('#gproject-clear').onclick(); restoreFilterState();",report);
assert.equal(element('#gproject-clear').hidden,true); // Private browsing can still filter without storage.
// Sharing uses global aggregates, not table text, raw labels or message search results.
storage.clear();
const shareRow=(id,d,tot,cost,cost_missing=false)=>({...projectRow('private-msg-'+id,'/private/project',tot),d,t:d+' 12:00',cost,cost_missing,
  sid:'private-session',title:'private-title',devices:'private-device',device_ids:['private-id'],prov:'private-provider',model:'private-model'});
const share=loadProjects([shareRow('a','2024-03-01',2000,0),shareRow('old','2024-02-29',1001,2),shareRow('b','2024-03-02',50,0,true),shareRow('zero','2024-01-10',0,0)]);
const summary=()=>vm.runInContext('buildUsageSummary()',share);
const scopeDates=(from,to)=>{element('#gfrom').value=from;element('#gto').value=to;element('#gto').onchange();};
assert.match(summary(),/全部日期（匹配记录：2024-01-10 至 2024-03-02）/);
scopeDates('2024-03-01','2024-03-03');
assert.equal(element('kpi4').textContent,'¥0.00','known zero alongside a missing price is not an all-missing total');
assert.match(element('#missing-details').textContent,/1 条缺价/);
const weekly=summary();assert.match(weekly,/总 Token：2,050 · 消息：2 条/);assert.match(weekly,/¥0\.00（仅已知部分） · 缺价 1 条/);assert.doesNotMatch(weekly,/private|上期/);
vm.runInContext("$('#q').value='no-match';render();activitySpan=1;",share);assert.equal(summary(),weekly);
const beforeDrill=[...storage];element('#missing-details').onclick();
assert.equal(summary(),weekly,'a temporary message view must not change the shareable totals');
assert.equal(vm.runInContext('messageRows().map(r=>r.message_id).join()',share),'private-msg-b');
assert.deepEqual([...storage],beforeDrill,'viewing a message drilldown must not persist it');
element('#message-scope-clear').onclick();assert.equal(element('#q').value,'no-match');
element('#compare-previous').checked=true;element('#compare-previous').onchange();
assert.match(summary(),/上期：2024-02-27 至 2024-02-29/);assert.match(summary(),/Token \+1,049（\+104\.8%） · 已知参考费用 −¥2\.00$/);assert.doesNotMatch(summary(),/private/);
scopeDates('2024-03-02','2024-03-02');assert.match(summary(),/无法估算 · 缺价 1 条/);assert.match(summary(),/已知参考费用 无法比较/);
scopeDates('2024-02-29','2024-02-29');assert.match(summary(),/无匹配记录/);assert.doesNotMatch(summary(),/%/);
scopeDates('','2024-02-29');assert.match(summary(),/截至 2024-02-29/);assert.doesNotMatch(summary(),/上期/);
scopeDates('2024-01-10','2024-01-10');assert.equal(element('#copy-usage-summary').disabled,false);assert.match(summary(),/总 Token：0 · 消息：1 条/);assert.match(summary(),/¥0\.00 · 缺价 0 条/);

// A delayed permission refusal must not present yesterday's selection for manual copying.
let deny;
share.navigator={clipboard:{writeText:()=>new Promise((resolve,reject)=>{deny=reject;})}};
const copying=element('#copy-usage-summary').onclick();
scopeDates('2024-04-04','2024-03-01');assert.equal(element('#copy-usage-summary').disabled,true);assert.equal(summary(),'');
deny(Error('permission denied'));
copying.then(()=>{
  assert.equal(element('#summary-copy-dialog').open,false);assert.equal(element('#summary-copy-text').value,'');
  console.log('Dashboard script/filter smoke test passed');
}).catch(error=>{console.error(error);process.exitCode=1;});
