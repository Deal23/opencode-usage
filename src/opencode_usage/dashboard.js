let DATA = @@DATA@@;
const ORIGINAL = DATA;
// OCU compact view: keep only chart/filter fields until the selected page is requested.
if(DATA.paged){
  DATA.rows=DATA.points.map(([key,t,message_id,input,out,reason,cr,cw,cost,original_cost,missing,saving,lock,source],index)=>{
    const [sid,prov,model,title,proj,devices,device_ids]=DATA.groups[key];
    return {sid,prov,model,title,proj,devices,device_ids,t,d:t.slice(0,10),h:Number(t.slice(11,13)),message_id,
      in:input,out,reason,cr,cw,tot:input+out+reason+cr+cw,cost,original_cost,cost_missing:!!missing,saving,lock,index,
      price_source:DATA.price_sources?.[source]};
  });
  delete DATA.points;delete DATA.groups;delete DATA.price_sources;
}
const nf = n => n.toLocaleString('zh-CN');
const compactToken=n=>{const units=['','K','M','B','T','P','E'];let value=n, unit=0;if(Math.abs(n)<1e3)return nf(n);while(Math.abs(value)>=1000&&unit<units.length-1){value/=1000;unit++;}if(Math.abs(value)>=999.995&&unit<units.length-1){value/=1000;unit++;}return value.toFixed(2)+' '+units[unit];};
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const costLabel=(amount,missing=0)=>missing?(Number(amount)>0?`¥${Number(amount).toFixed(2)}（仅已知部分）`:'缺价'):`¥${Number(amount).toFixed(2)}`;
document.querySelector('#device-summary').innerHTML = (DATA.devices||[]).map(d=>`<p>${esc(d.name)} · ${nf(d.messages)} 条 · ${compactToken(d.total)} token · ${costLabel(d.cost,d.missing)}${d.missing?` · ${nf(d.missing)} 条缺价`:''}</p>`).join('');
let managedSessions=[], manageReady=false, selectingSessions=false;
const selectedSessions=new Set();
function setCurrentSessions(rows) {
  const next=rows.map(row=>({...row}));
  ORIGINAL.current_sessions=next;DATA.current_sessions=next;
}
function reconcileManagedSessions(items) {
  const liveIds=new Set(items.map(item=>item.id));
  const byId=new Map(items.map(item=>[item.id,item]));
  const rows=(ORIGINAL.current_sessions||[]).map(row=>{
    const item=byId.get(row['会话ID']);
    if(!item)return {...row};
    byId.delete(row['会话ID']);
    const next={...row};
    if(typeof item.title==='string' && item.title.trim())next['会话标题']=item.title.trim();
    const directory=item.location?.directory;if(typeof directory==='string' && directory)next['目录']=directory;
    return next;
  });
  setCurrentSessions(rows);
  for(const id of selectedSessions)if(!liveIds.has(id))selectedSessions.delete(id);
}
async function manageRequest(action, data={}) {
  if(location.protocol!=='http:' || location.hostname!=='127.0.0.1' || !location.hash.slice(1)) throw Error('请从 OCU 主菜单打开交互式看板，并保持 OCU 运行。');
  const response=await fetch('/'+action,{method:'POST',headers:{'Content-Type':'application/json','X-OCU-Token':location.hash.slice(1)},body:JSON.stringify(data)});
  const result=await response.json();
  if(!response.ok) throw Error(result.error || '操作失败。');
  return result.data;
}
async function loadManagedSessions() {
  managedSessions=await manageRequest('list');
  reconcileManagedSessions(managedSessions);
  manageReady=true;
  renderCurrent();
  $('#manage-status').textContent='';
}
async function refreshManagedSessions(){try{await loadManagedSessions();}catch(e){manageReady=false;managedSessions=[];renderCurrent();$('#manage-status').textContent=e.message;}}
// Focus the disclosure instead of navigating to a fragment: the local server uses the URL hash.
$('#view-local').onclick=()=>{const panel=$('#local-sessions');panel.open=true;panel.querySelector('summary').focus();};
$('#refresh-report').onclick=async()=>{
  const button=$('#refresh-report'), status=$('#refresh-status');
  button.disabled=true;status.textContent='正在刷新报告…';
  try {
    const result=await manageRequest('refresh-report');
    if(!result.ok){
      status.textContent='刷新未完全成功：'+(result.errors||[]).join('；');
      if(!result.report_updated)return;
      try{sessionStorage.setItem('ocu-refresh-warning',status.textContent);}catch(e){return;}
    }
    saveFilterState();location.reload();
  } catch(e){status.textContent='刷新失败：'+e.message;} finally {button.disabled=false;}
};
$('#version-check').onclick=async()=>{
  const button=$('#version-check'),status=$('#refresh-status');button.disabled=true;status.textContent='正在检查更新…';
  try {const result=await manageRequest('version-check');status.textContent=result.message;}
  catch(e){status.textContent='检查更新失败：'+e.message;} finally {button.disabled=false;}
};
/* include:settings */
function selectionMode(enabled){selectingSessions=enabled;selectedSessions.clear();$('#manage-delete').hidden=enabled;$('#manage-confirm').hidden=!enabled;$('#manage-cancel').hidden=!enabled;renderCurrent();$('#manage-status').textContent=enabled?'勾选要删除的会话。':'';}
$('#manage-delete').onclick=()=>{if(manageReady) selectionMode(true);else $('#manage-status').textContent='请先连接会话。';};
$('#manage-cancel').onclick=()=>selectionMode(false);
$('#currenttab').onchange=event=>{const box=event.target.closest('input[data-index]');if(!box)return;const item=managedSessions[Number(box.dataset.index)];if(!item)return;if(box.checked)selectedSessions.add(item.id);else selectedSessions.delete(item.id);$('#manage-status').textContent=`已选择 ${selectedSessions.size} 个会话。`;};
$('#manage-confirm').onclick=async()=>{
  const ids=[...selectedSessions];if(!ids.length){$('#manage-status').textContent='请先勾选会话。';return;}
  try {
    const affected=await manageRequest('preview-batch-delete',{ids});
    if(await askAction('删除会话','将删除以下会话及其对话，已采集的用量保留：\n'+affected.map(s=>s.title+' · '+s.id).join('\n')+'\n输入 DELETE 确认。',{input:true,placeholder:'DELETE'})!=='DELETE') return;
    $('#manage-confirm').disabled=true;
    await manageRequest('batch-delete',{ids,affected:affected.map(s=>s.id)});
    const deleted=new Set(affected.map(s=>s.id));
    setCurrentSessions((ORIGINAL.current_sessions||[]).filter(row=>!deleted.has(row['会话ID'])));
    selectionMode(false);await loadManagedSessions();$('#manage-status').textContent='会话已删除。';
  } catch(e) {$('#manage-status').textContent=e.message;} finally {$('#manage-confirm').disabled=false;}
};
async function sessionAction(target){
  const item=managedSessions[Number(target.dataset.index)]; if(!item) return;
  const action=target.dataset.action, data={id:item.id};
  try {
    if(action==='rename') {const title=prompt('输入新标题：',item.title); if(title===null || !title.trim()) return; data.title=title;}
    target.disabled=true;
    await manageRequest(action,data);
    if(action==='rename') setCurrentSessions((ORIGINAL.current_sessions||[]).map(row=>row['会话ID']===item.id?{...row,'会话标题':data.title.trim()}:row));
    if(action==='rename') await loadManagedSessions();
    $('#manage-status').textContent=action==='rename'?'会话已重命名。':'已打开。';
  } catch(e) {$('#manage-status').textContent=e.message;} finally {target.disabled=false;}
}
$('#currenttab').onclick=event=>{const target=event.target.closest('button[data-action="open"], [data-session-action]');if(target)sessionAction(target);};
$('#currenttab').onkeydown=event=>{const target=event.target.closest('[data-session-action]');if(target && (event.key==='Enter' || event.key===' ')){event.preventDefault();sessionAction(target);}};
const modelName = (provider,name) => String(provider ?? '').toLowerCase()==='opencode' && String(name ?? '').toLowerCase()==='deepseek-v4.1-flash-free' ? 'deepseek-flash' : name;
const modelKey = (name,provider) => String(modelName(provider,name) ?? '').toLowerCase();
const ledgerModelKey = r => JSON.stringify([r.prov,r.model]);
function sortRows(rows,key,asc){return [...rows].sort((a,b)=>{const x=a[key],y=b[key];return (typeof x==='number'?(x-(y??0)):String(x??'').localeCompare(String(y??'')))*(asc?1:-1);});}
function markSort(selector,key,asc){document.querySelectorAll(selector+' th[data-k]').forEach(th=>{const active=th.dataset.k===key;th.classList.toggle('sort-active',active);th.dataset.direction=active?(asc?'▲':'▼'):'';th.setAttribute('aria-sort',active?(asc?'ascending':'descending'):'none');});}
$('#report-warnings').innerHTML=(DATA.warnings||[]).map(w=>`<p class="explain">${esc(w)}</p>`).join('');
function syncTime(value) {
  if (!value) return '未提供';
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return '时间无效';
  return new Date(date.getTime() + (DATA.timezone_offset ?? 8)*3600000).toISOString().slice(0,16).replace('T',' ').replaceAll('-','/');
}
function renderSync() {
  const published = DATA.sync?.published, label = $('#published-snapshot');
  label.hidden = !(['json','gzip'].includes(published?.format) && Number.isSafeInteger(published.bytes) && published.bytes >= 0);
  label.textContent = label.hidden ? '' : `本机上次发布：${published.format === 'gzip' ? 'gzip' : 'JSON'} · ${published.bytes.toLocaleString('zh-CN')} 字节（不代表对端已收到）`;
  $('#sync-status').innerHTML=Object.entries(DATA.sync?.devices||{}).filter(([id])=>!DATA.local_device_id || id!==DATA.local_device_id).map(([id,d])=>{
    const known=(DATA.devices||[]).find(device=>device.id===id);
    const name=(d.name && d.name!==id ? d.name : known?.name && known.name!==id ? known.name : '未命名设备');
    const state=d.collection_ok===false?'已接收 · 对方采集失败':d.stale? (d.checked_at?'已接收 · 超过 24 小时未检查':'已接收 · 快照超过 24 小时') : '已接收';
    const times=[['快照时间',d.exported_at],['本机接收',d.received_at]];
    if(d.checked_at) times.push(['最近检查',d.checked_at]);
    return `<section class="sync-device"><div class="sync-heading"><strong>${esc(name)}</strong><span class="sync-state${d.collection_ok===false||d.stale?' warn':''}">${state}</span></div><dl class="sync-times">${times.map(([label,time])=>`<div><dt>${label}</dt><dd>${esc(syncTime(time))}</dd></div>`).join('')}</dl></section>`;
  }).join('')||'尚未接收其他设备数据';
}
renderSync();
const completeness=DATA.completeness;
if(completeness) $('#completeness').innerHTML=`来源 ${completeness.attributed}/${completeness.messages} 条消息 · 标题 ${completeness.titled}/${completeness.sessions} 个会话 · 项目 ${completeness.projects}/${completeness.sessions} 个会话<br>标题或项目缺失不影响已记录用量。以上为全台账统计，时区 ${esc(DATA.timezone)}。`;

// 使用固定天数间隔，刻度位置与实际日期一致；不强行添加末日标签。
/* include:charts */
const tablePages={currenttab:0,mtab:0,ptab:0,stab:0};
const tableRenderers={currenttab:()=>renderCurrent(),mtab:()=>renderSummaries(),ptab:()=>renderSummaries(),stab:()=>renderSummaries()};
Object.keys(tablePages).forEach(id=>{
  $('#'+id).closest('.card').insertAdjacentHTML('beforeend',`<div class="pagination" id="${id}-pagination" hidden><button type="button" id="${id}-prev">上一页</button><span id="${id}-page"></span><button type="button" id="${id}-next">下一页</button></div>`);
  $('#'+id+'-prev').onclick=()=>{tablePages[id]--;tableRenderers[id]();};
  $('#'+id+'-next').onclick=()=>{tablePages[id]++;tableRenderers[id]();};
});
function tablePage(id,rows) {
  const pages=Math.max(1,Math.ceil(rows.length/100));
  tablePages[id]=Math.max(0,Math.min(tablePages[id],pages-1));
  $('#'+id+'-pagination').hidden=pages<=1;
  $('#'+id+'-page').textContent=`第 ${tablePages[id]+1} / ${pages} 页`;
  $('#'+id+'-prev').disabled=tablePages[id]===0;$('#'+id+'-next').disabled=tablePages[id]>=pages-1;
  return rows.slice(tablePages[id]*100,(tablePages[id]+1)*100);
}
let currentKey = '总token', currentAsc = false;
function renderCurrent() {
  const rows = [...DATA.current_sessions].sort((a,b) => {
    const x=a[currentKey], y=b[currentKey], direction=currentAsc ? 1 : -1;
    return (typeof x === 'number' ? x-y : String(x).localeCompare(String(y))) * direction;
  });
  $('#currenttab tbody').innerHTML = tablePage('currenttab',rows).map((r,i) => {
    const index=managedSessions.findIndex(s=>s.id===r['会话ID']),title=r['会话标题']||'未命名会话';
    const control=index<0 ? (manageReady?'未匹配':'') : selectingSessions ? `<input type="checkbox" aria-label="选择 ${esc(title)}" data-index="${index}" ${selectedSessions.has(r['会话ID'])?'checked':''}>` : `<button type="button" class="session-button" data-action="open" data-index="${index}">打开会话</button>`;
    const field=(action,verb,label,detail=label)=>index<0 ? `<span title="${esc(detail)}">${esc(label)}</span>` :
      `<span class="session-editable" tabindex="0" role="button" data-session-action data-action="${action}" data-index="${index}" aria-label="${verb}：${esc(label)}" title="${verb}：${esc(detail)}">${esc(label)}</span>`;
    return `<tr><td><div class="session-actions">${tablePages.currenttab*100+i+1} ${control}</div></td><td>${compactToken(r['总token'])}</td><td>${Number.isFinite(r['已记录花费CNY'])?`¥${r['已记录花费CNY'].toFixed(2)}`:'—'}</td><td class="l">${esc(r['最近更新北京时间'])}</td><td class="l">${field('rename','重命名会话',title,r['会话ID'])}</td><td class="l">${esc(r['设备'])}</td><td class="l">${field('directory','打开目录',r['目录'])}</td></tr>`;
  }).join('');
  markSort('#currenttab',currentKey,currentAsc);
}
document.querySelectorAll('#currenttab th[data-k]').forEach(th => th.onclick = () => {
  if (currentKey === th.dataset.k) currentAsc = !currentAsc;
  else { currentKey = th.dataset.k; currentAsc = true; }
  tablePages.currenttab=0;renderCurrent();
});
renderCurrent();
let startingRequests;
if(typeof location!=='undefined' && location.protocol==='http:' && location.hostname==='127.0.0.1' && location.hash.slice(1)) {
  startingRequests=refreshManagedSessions().then(()=>manageRequest('settings-get')).catch(()=>null);
  startingRequests.then(settings=>settings?.check_updates?manageRequest('version-check'):null).then(result=>{
    if(result && result.message.startsWith('发现新版本')&&!$('#refresh-status').textContent)$('#refresh-status').textContent=result.message;
  }).catch(()=>{});
}
else {
  $('#readonly-banner').hidden=false;
  ['refresh-report','version-check','settings-open','prices-open','manage-delete','empty-refresh'].forEach(id=>{const button=$('#'+id);button.disabled=true;button.classList?.add('readonly-action');button.title='请从 OCU 打开交互式看板';});
}
$('#empty-refresh').onclick=()=>$('#refresh-report').onclick();

const summarySort={mtab:{key:'total',asc:false},ptab:{key:'total',asc:false},stab:{key:'total',asc:false}};
Object.keys(summarySort).forEach(id=>document.querySelectorAll('#'+id+' th[data-k]').forEach(th=>th.onclick=()=>{const state=summarySort[id],key=th.dataset.k;state.asc=state.key===key?!state.asc:!['total','cost','input','output','cache','messages','sessions','share'].includes(key);state.key=key;tablePages[id]=0;renderSummaries();}));
function renderSummaries() {
const sessionRows=sortRows(DATA.sessions,summarySort.stab.key,summarySort.stab.asc);
$('#stab tbody').innerHTML = tablePage('stab',sessionRows).map((s, i) => `<tr>
  <td>${tablePages.stab*100+i+1}</td><td><b>${compactToken(s.total)}</b></td><td title="${s.missing?s.missing+' 条缺价':'价格已知'}">${costLabel(s.cost,s.missing)}</td><td>${nf(s.messages)}</td><td class="muted">${esc(s.last)}</td><td class="l" title="${esc(s.project)} · ${esc(s.id)}">${esc(s.title)}</td><td class="l">${esc(s.devices)}</td><td class="l" title="${esc(s.models)}">${esc(s.models)}</td><td>${compactToken(s.input)}</td><td>${compactToken(s.output)}</td><td>${compactToken(s.cache)}</td></tr>`).join('');

// 模型排行
$('#mtab tbody').innerHTML = tablePage('mtab',sortRows(DATA.models,summarySort.mtab.key,summarySort.mtab.asc)).map((m,i) => `<tr>
  <td>${tablePages.mtab*100+i+1}</td><td>${compactToken(m.total)}</td><td title="${m.missing?m.missing+' 条缺价':'价格已知'}">${costLabel(m.cost,m.missing)}</td>
  <td><div class="bar" aria-hidden="true" title="${m.share.toFixed(2)}%"><i style="width:${Math.max(0,Math.min(100,m.share)).toFixed(1)}%"></i></div>
      <span class="muted" style="font-size:11px">${m.share.toFixed(2)}%</span></td>
  <td title="仅计有 token 的消息">${nf(m.messages)}</td><td class="l">${esc(m.model)} ${$('#settings-open').disabled?'':`<button data-model-price="${i}" class="detail-link">价格</button>`}</td><td class="l muted">${esc(m.prov)}</td><td>${compactToken(m.input)}</td><td>${compactToken(m.output)}</td><td>${compactToken(m.cache)}</td>
</tr>`).join('');
$('#mtab tbody').onclick=e=>{
  const i=e.target.dataset.modelPrice;
  if(i!=null)openPriceFor(sortRows(DATA.models,summarySort.mtab.key,summarySort.mtab.asc)[tablePages.mtab*100+Number(i)]);
};

// The page index points to the original project key, not the displayed or truncated path.
const maxP=DATA.projects.reduce((max,p)=>Math.max(max,p.total),1);
const projectPage=tablePage('ptab',sortRows(DATA.projects,summarySort.ptab.key,summarySort.ptab.asc));
const tbody=$('#ptab tbody');
tbody.innerHTML=projectPage.map((p,i)=>`<tr data-project-index="${i}">
  <td>${tablePages.ptab*100+i+1}</td><td>${compactToken(p.total)}</td><td>${nf(p.sessions)}</td><td>${nf(p.messages)}</td><td class="l"><button type="button" class="session-button project-link" title="${esc(p.path||'没有记录项目路径')}">${esc(p.name)}</button></td><td class="l">${esc(p.devices)}</td>
  <td><div class="bar"><i style="width:${(p.total/maxP*100).toFixed(1)}%"></i></div></td>
</tr>`).join('');
tbody.onclick=event=>{
  const row=event.target.closest('tr[data-project-index]');
  if(!row)return;
  selectedProject=projectPage[Number(row.dataset.projectIndex)].path;
  applyGlobal();$('#gproject-clear').focus();
};
Object.keys(summarySort).forEach(id=>markSort('#'+id,summarySort[id].key,summarySort[id].asc));
}

let sortK='t', sortAsc=false, page=0, searchTimer, messageScope=null;
const messageList=$('#tab').closest('.scroll');
$('#q').oninput=()=>{clearTimeout(searchTimer);page=0;searchTimer=setTimeout(render,150);};

// A drilldown only borrows the message table. Switching targets keeps the original return view.
function openMessageScope(scope) {
  const query=$('#q'),chip=$('#message-scope-clear');
  const previous=messageScope?.previous || {query:query.value,sortK,sortAsc,page,top:messageList.scrollTop,left:messageList.scrollLeft};
  messageScope={...scope,previous};
  const missing=scope.kind==='missing',hour=scope.hour==null?'':` ${String(scope.hour).padStart(2,'0')}:00`;
  const label=missing?'仅缺价':`仅此${scope.kind==='model'?'模型':'会话'}：${scope.date}${hour} · ${scope.title}`;
  chip.querySelector('span').textContent=label;chip.title='清除条件：'+label;chip.setAttribute('aria-label',chip.title);
  $('#message-prices').hidden=!missing || $('#settings-open').disabled;
  $('#message-details').open=true;$('#message-scope').hidden=false;
  query.value='';sortK=missing?'t':'tot';sortAsc=false;page=0;
  render();messageList.scrollTop=0;messageList.scrollLeft=0;chip.focus();
}
function clearMessageScope() {
  if(!messageScope)return;
  const previous=messageScope.previous;
  $('#q').value=previous.query;({sortK,sortAsc,page}=previous);
  messageScope=null;$('#message-scope').hidden=true;
  return previous;
}
// Keep the server-rendered warning as plain text when JavaScript is unavailable.
const kpiNotes=[...document.querySelectorAll('.k-sub')];
kpiNotes[4].innerHTML='<button type="button" class="detail-link" id="missing-details" aria-controls="message-details" title="查看缺价消息" hidden></button>';
kpiNotes[4]=$('#missing-details');
kpiNotes[4].onclick=()=>openMessageScope({kind:'missing'});
$('#message-scope-clear').onclick=()=>{
  const previous=clearMessageScope();if(!previous)return;
  render();messageList.scrollTop=previous.top;messageList.scrollLeft=previous.left;$('#q').focus();
};
$('#message-prices').onclick=()=>openPrices('unpriced');
document.querySelectorAll('#tab th[data-k]').forEach(th => {
  th.onclick = () => {
    const k = th.dataset.k;
    if (sortK === k) sortAsc = !sortAsc; else { sortK = k; sortAsc = false; }
    render();
  };
});

function messageRows(){
  const q=$('#q').value.trim().toLowerCase(),scope=messageScope;
  const rows=!scope&&!q ? DATA.rows : DATA.rows.filter(r=>{
    if(scope?.kind==='missing' && !r.cost_missing)return false;
    if(scope?.kind==='session' && (r.sid!==scope.sid || !inActivityPeriod(r,scope.date,scope.hour)))return false;
    if(scope?.kind==='model' && (!inActivityPeriod(r,scope.date,scope.hour) || modelKey(r.model,r.prov)!==scope.key ||
      (!r.tot&&!r.cost&&!r.cost_missing)))return false;
    return !q || [r.model,r.prov,r.title,r.proj,r.devices,r.message_id,r.sid].map(value=>String(value??'')).join(' ').toLowerCase().includes(q);
  });
  return sortRows(rows,sortK,sortAsc);
}

let detailRequest=0;
async function messageDetails(rows){
  if(!ORIGINAL.paged||!rows.length)return rows;
  const details=await manageRequest('report-page',{version:ORIGINAL.paged,indices:rows.map(r=>r.index)});
  return rows.map((r,i)=>({...r,...details[i]}));
}
function render(rows=messageRows()){
  clearTimeout(searchTimer);searchTimer=null;
  markSort('#tab',sortK,sortAsc);
  const sum = rows.reduce((s, r) => s + r.tot, 0);
  $('#count').textContent = `${nf(rows.length)} 条 · ${compactToken(sum)} token`;
  $('#export-status').textContent='';
  const limit = 100;
  page=Math.min(page,Math.max(0,Math.ceil(rows.length/limit)-1));
  const shown=rows.slice(page*limit, (page+1)*limit);
  const request=++detailRequest;
  if(ORIGINAL.paged){
    $('#tab tbody').innerHTML='';
    if($('#message-details').open&&shown.length){
      messageDetails(shown).then(records=>{
        if(request===detailRequest)drawMessages(records);
      }).catch(e=>{if(request===detailRequest)$('#count').textContent=e.message;});
    }
  }else drawMessages(shown);
  $('#page-controls').hidden=rows.length<=limit;
  $('#page-label').textContent=`第 ${page+1} / ${Math.max(1,Math.ceil(rows.length/limit))} 页`;
  $('#page-prev').disabled=page===0; $('#page-next').disabled=(page+1)*limit>=rows.length;
}
if(ORIGINAL.paged){
  $('#message-details').addEventListener('toggle',()=>{if($('#message-details').open)render();});
  if(ORIGINAL.rows.length && ORIGINAL.rows[0].price_source==null)$('#tab th[data-k="price_source"]').removeAttribute('data-k');
}
function drawMessages(shown){
  $('#tab tbody').innerHTML = shown.map((r,i) => `<tr>
    <td><b>${compactToken(r.tot)}</b></td><td>${r.cost_missing ? '未知（缺价）' : '¥'+r.cost.toFixed(2)} ${$('#settings-open').disabled?'':`<button class="detail-link" data-row-price="${i}">改价</button>`}</td><td class="l muted">${r.t}</td>
    <td class="l">${messageScope?.kind==='missing'||messageScope?.kind==='model'?esc(r.prov)+' / ':''}${esc(r.model)}</td>
    <td class="l" title="${esc(r.title)}">${esc((r.title||'—').slice(0,32))}</td>
    <td>${compactToken(r.in)}</td><td>${compactToken(r.out)}</td><td>${compactToken(r.reason)}</td>
    <td>${compactToken(r.cr)}</td><td class="l">${esc(r.devices)}</td><td class="l muted" title="${esc(r.proj)}">${esc((r.proj||'—').replace(/\\/g,'/').split('/').slice(-1)[0])}</td>
    <td class="l">${esc(r.price_source)}${r.locked_rate?`<details><summary>锁定详情</summary><pre>${esc(JSON.stringify(r.locked_rate,null,2))}</pre></details>`:''}</td></tr>`).join('');
  $('#tab tbody').onclick=e=>{
    const i=e.target.dataset.rowPrice;
    if(i!=null)openPriceFor(shown[Number(i)]);
  };
}
$('#tab').closest('.card').insertAdjacentHTML('beforeend','<div class="pagination" id="page-controls" hidden><button id="page-prev">上一页</button><span id="page-label"></span><button id="page-next">下一页</button></div>');
$('#page-prev').onclick=()=>{page--;render();}; $('#page-next').onclick=()=>{page++;render();};
const csvHeaders=['消息ID','时间','日期','小时','会话ID','会话标题','项目','供应商','模型','输入token','输出token','推理token','缓存读token','缓存写token','总token','原记录费用USD','参考费用CNY','费用状态','设备来源'];
function csvCell(value) {
  let text=String(value??'');
  if(typeof value==='string' && /^[=+\-@]/.test(text))text="'"+text;
  return /[",\r\n]/.test(text)?'"'+text.replace(/"/g,'""')+'"':text;
}
function buildFilteredCsv(rows=messageRows()) {
  const lines=[csvHeaders,...rows.map(r=>[r.message_id,r.t,r.d,r.h,r.sid,r.title,r.proj,r.prov,r.model,r.in,r.out,r.reason,r.cr,r.cw,r.tot,r.original_cost,r.cost_missing?'':r.cost,r.cost_missing?'缺价':'已知',r.devices])];
  return '\uFEFF'+lines.map(row=>row.map(csvCell).join(',')).join('\r\n');
}
function exportFilteredCsv() {
  const status=$('#export-status');
  try {
    const rows=messageRows();if(searchTimer)render(rows);
    if(!rows.length){status.textContent='没有可导出的消息。';return;}
    if(typeof Blob==='undefined' || typeof URL==='undefined' || !URL.createObjectURL)throw Error('当前浏览器不支持文件下载。');
    const blob=new Blob([buildFilteredCsv(rows)],{type:'text/csv;charset=utf-8;'}),url=URL.createObjectURL(blob),link=document.createElement('a');
    link.href=url;link.download='ocusage-filtered-'+new Date().toISOString().slice(0,10)+'.csv';link.style.display='none';
    document.body.appendChild(link);
    try{link.click();}finally{link.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);}
    status.textContent=`已导出 ${nf(rows.length)} 条消息。`;
  } catch(e) {status.textContent='导出失败：'+e.message;}
}
$('#export-filtered').onclick=exportFilteredCsv;
document.querySelectorAll('#currenttab th[data-k],#mtab th[data-k],#ptab th[data-k],#stab th[data-k],#tab th[data-k]').forEach(th=>{
  th.tabIndex=0;th.title='点击或按 Enter / Space 排序';
  th.onkeydown=event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();th.click();}};
});
/* include:filters */
/* include:finance */
/* include:preferences */
restoreFilterState();applyGlobal();
