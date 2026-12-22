let DATA = @@DATA@@;
const ORIGINAL = DATA;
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
    if(!result.ok){status.textContent='刷新未完全成功：'+(result.errors||[]).join('；');return;}
    saveFilterState();location.reload();
  } catch(e){status.textContent='刷新失败：'+e.message;} finally {button.disabled=false;}
};
$('#version-check').onclick=async()=>{
  const button=$('#version-check'),status=$('#refresh-status');button.disabled=true;status.textContent='正在检查更新…';
  try {const result=await manageRequest('version-check');status.textContent=result.message;}
  catch(e){status.textContent='检查更新失败：'+e.message;} finally {button.disabled=false;}
};
async function openSettings(atPrices=false){
  const dialog=$('#settings-dialog'), fields=['settings-timezone','settings-rate','settings-updates','sync-exchange','sync-price-file','active-price-file','price-file-save','prices-load','sync-price-mode','sync-metadata','sync-relay','sync-compress','device-name','source-path','workspace-path','export-dir','export-compress','export-keep-latest','export-dir-save','backup-compress','backup-settings-save','open-workspace','migrate-workspace','settings-save','sync-save','device-save','source-save'];
  dialog.showModal();fields.forEach(id=>$('#'+id).disabled=true);$('#settings-status').textContent='正在加载设置…';
  try{
    const data=await manageRequest('settings-get');
    $('#settings-timezone').value=data.timezone_offset;$('#settings-rate').value=data.usd_to_cny;$('#settings-updates').checked=data.check_updates;
    $('#sync-exchange').value=data.exchange;$('#sync-price-file').value=data.price_sync_file;$('#active-price-file').value=data.active_price_file;$('#sync-price-mode').value=data.price_sync_mode;
    $('#sync-metadata').checked=data.sync_metadata;$('#sync-relay').checked=data.relay_history;$('#sync-compress').checked=data.compress_snapshots;
    $('#device-name').value=data.device_name;$('#source-path').value=data.db;$('#workspace-path').value=data.workspace;$('#workspace-path').title=data.workspace;
    $('#export-dir').value=data.export_dir;$('#export-compress').checked=data.compress_exports;$('#price-path').textContent=data.price_path;
    $('#backup-compress').checked=data.compress_backups===true;
    fields.forEach(id=>$('#'+id).disabled=false);$('#settings-status').textContent='';
    $('#export-keep-latest').checked=data.keep_latest_custom_export===true;
    $('#export-keep-latest').disabled=typeof data.keep_latest_custom_export!=='boolean';
    // This report may be served by an older OCU without the backup preference.
    if(typeof data.compress_backups!=='boolean'){
      $('#backup-compress').disabled=true;$('#backup-settings-save').disabled=true;
    }
    // Both reads use the workspace operation lock; finish settings-get before loading prices.
    if(atPrices && dialog.open){const load=$('#prices-load');load.closest('details').open=true;load.focus();load.click();}
  }catch(e){$('#settings-status').textContent=e.message;}
}
$('#settings-open').onclick=()=>openSettings();
$('#settings-close').onclick=()=>$('#settings-dialog').close();
let priceMissing=[];
async function loadPrices(){
  const data=await manageRequest('prices-get');
  $('#price-path').textContent=data.path;
  priceMissing=data.missing;
  const select=$('#price-missing');select.replaceChildren(new Option('请选择或手动输入',''));
  priceMissing.forEach((g,i)=>select.add(new Option(`${g.provider} / ${g.model} · ${g.messages} 条 · ${g.tokens.toLocaleString()} token`,String(i))));
  $('#price-rules').textContent=JSON.stringify(data.rules,null,2);
  $('#prices-panel').hidden=false;
  $('#prices-status').textContent=priceMissing.length?`${nf(priceMissing.length)} 个缺价模型`:'暂无缺价模型';
}
$('#prices-load').onclick=async()=>{try{await loadPrices();}catch(e){$('#prices-panel').hidden=false;$('#prices-status').textContent=e.message;}};
$('#price-missing').onchange=event=>{if(event.target.value==='')return;const g=priceMissing[Number(event.target.value)];if(!g)return;$('#price-provider').value=g.provider;$('#price-model').value=g.model;$('#price-date').value=g.first;$('#prices-status').textContent=`${g.first} 至 ${g.last} · 涉及：${g.fields.join('、')}。`};
$('#price-save').onclick=async()=>{
  const button=$('#price-save'),status=$('#prices-status');button.disabled=true;
  try{
    const rule={provider:$('#price-provider').value.trim(),model:$('#price-model').value.trim(),effective_from:$('#price-date').value,currency:$('#price-currency').value,source:$('#price-source').value.trim()||'用户手动输入'};
    for(const k of ['input','output','reasoning','cache_read','cache_write']){const v=$('#price-'+k).value.trim();if(v!=='')rule[k]=Number(v);}
    const preview=await manageRequest('prices-preview',{rule});
    if(!confirm(`将保存价格到 ${$('#price-path').textContent}，预计补算 ${preview.count} 条。已定价历史不变，历史回算仅为估算。确认？`))return;
    const result=await manageRequest('prices-save',{rule,confirm:true});
    await loadPrices();status.textContent=result.message;
  }catch(e){status.textContent=e.message;}finally{button.disabled=false;}
};
function settingsStatus(element){return element.closest('details')?.querySelector('.group-status') || $('#settings-status');}
async function runSetting(id,action,data={}){
  const button=$('#'+id),status=settingsStatus(button);button.disabled=true;status.textContent='正在处理…';
  try{const result=await manageRequest(action,data);status.textContent=result.message || '已更新，刷新报告后生效。';}
  catch(e){status.textContent=e.message;}finally{button.disabled=false;}
}
function askAction(title,message,options={}){
  return new Promise(resolve=>{
    const dialog=$('#confirm-dialog'), input=$('#confirm-input');
    $('#confirm-title').textContent=title;$('#confirm-message').textContent=message;
    input.hidden=!options.input;input.value=options.value||'';input.placeholder=options.placeholder||'';
    let accepted=false;
    $('#confirm-cancel').onclick=()=>dialog.close();
    $('#confirm-accept').onclick=()=>{accepted=true;dialog.close();};
    dialog.onclose=()=>resolve(accepted?(options.input?input.value:true):null);
    dialog.showModal();if(options.input)input.focus();else $('#confirm-cancel').focus();
  });
}
$('#settings-save').onclick=()=>runSetting('settings-save','settings-save',{timezone_offset:Number($('#settings-timezone').value),usd_to_cny:Number($('#settings-rate').value),check_updates:$('#settings-updates').checked});
$('#price-file-save').onclick=async()=>{const path=$('#active-price-file').value;if(!path.trim()&&!confirm('切回本地价格时会尝试合并共享规则；若共享文件不可用，本地规则可能过期。继续？'))return;await runSetting('price-file-save','price-file-save',{path,confirm_local:path.trim()?'':'LOCAL'});};
$('#sync-save').onclick=async()=>{const metadata=$('#sync-metadata').checked;if($('#sync-price-mode').value!=='append'&&!confirm('将以同步文件覆盖或整体替换本地价格，操作前会备份。确认继续？'))return;if(metadata&&!confirm('共享会话标题和项目路径包含隐私，仅用于可信设备。确认开启？'))return;await runSetting('sync-save','sync-save',{exchange:$('#sync-exchange').value,price_sync_file:$('#sync-price-file').value,price_sync_mode:$('#sync-price-mode').value,confirm_price_overwrite:$('#sync-price-mode').value!=='append',sync_metadata:metadata,relay_history:$('#sync-relay').checked,compress_snapshots:$('#sync-compress').checked,confirm_metadata:metadata});};
$('#device-save').onclick=()=>runSetting('device-save','device-save',{name:$('#device-name').value});
$('#source-save').onclick=()=>runSetting('source-save','source-save',{path:$('#source-path').value});
$('#open-workspace').onclick=()=>runSetting('open-workspace','open-workspace');
$('#install-update').onclick=async()=>{
  if(await askAction('更新程序','只更新程序，不清理工作目录；台账按原策略备份。更新期间请勿退出 OCU。'))
    await runSetting('install-update','install-update',{confirm:true});
};
$('#migrate-workspace').onclick=async()=>{const path=prompt('输入尚不存在的新工作目录路径：');if(!path)return;if(!confirm('将备份并复制工作目录，原目录保留。迁移后须退出并重新运行 OCU，继续？'))return;const button=$('#migrate-workspace');button.disabled=true;settingsStatus($('#migrate-workspace')).textContent='正在迁移，请勿退出 OCU…';try{const result=await manageRequest('migrate-workspace',{path,confirm:true});settingsStatus($('#migrate-workspace')).textContent=result.message;}catch(e){settingsStatus($('#migrate-workspace')).textContent=e.message;}finally{button.disabled=false;}};
$('#export-dir').oninput=()=>{$('#export-keep-latest').checked=false;};
$('#export-dir-save').onclick=()=>runSetting('export-dir-save','export-dir-save',{path:$('#export-dir').value,compress_exports:$('#export-compress').checked,keep_latest_custom_export:$('#export-keep-latest').checked});
$('#export-snapshot').onclick=()=>runSetting('export-snapshot','export-snapshot',{path:$('#snapshot-path').value,include_metadata:$('#snapshot-metadata').checked});
$('#backup-settings-save').onclick=()=>runSetting('backup-settings-save','backup-settings-save',{compress_backups:$('#backup-compress').checked});
$('#import-snapshot').onclick=async()=>{const button=$('#import-snapshot');button.disabled=true;try{const path=await manageRequest('choose-snapshot');if(!path)return;const result=await manageRequest('import-preview',{path}), p=result.preview;if(!await askAction("导入快照",`来源：${p.device}\n新增 ${p.added} · 更新 ${p.updated} · 重复 ${p.same}\n确认导入？`))return;let alias='';if(result.legacy){alias=await askAction('快照来源','输入旧快照来源设备名称：',{input:true,value:p.device});if(!alias)return;}const done=await manageRequest('import-confirm',{path,digest:result.digest,alias});settingsStatus($('#import-snapshot')).textContent=done.message;}catch(e){settingsStatus($('#import-snapshot')).textContent=e.message;}finally{button.disabled=false;}};
$('#settings-actions').onclick=async event=>{const button=event.target.closest('button[data-action]');if(!button)return;button.disabled=true;settingsStatus($('#settings-actions')).textContent='正在处理…';try{let data={};if(button.dataset.action==='backup-restore'){const list=(await manageRequest('backup-list')).backups;if(!list.length){settingsStatus($('#settings-actions')).textContent='暂无备份。';return;}const value=await askAction('选择备份',list.map((name,i)=>`${i+1}. ${name}`).join('\n'),{input:true,placeholder:'输入备份编号'});if(value===null)return;if(!/^[1-9]\d*$/.test(value)||Number(value)>list.length)throw Error('备份编号无效。');if(await askAction('恢复备份','恢复会回退台账，当前台账将先备份。输入 RESTORE 确认。',{input:true,placeholder:'RESTORE'})!=='RESTORE')return;data={name:list[Number(value)-1],confirm:'RESTORE'};}const result=await manageRequest(button.dataset.action,data);settingsStatus($('#settings-actions')).textContent=result.message;}catch(e){settingsStatus($('#settings-actions')).textContent=e.message;}finally{button.disabled=false;}};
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
function dateTicks(days, maxLabels=6) {
  if (!days.length) return [];
  const minimum = Math.max(1, Math.ceil((days.length - 1) / Math.max(1, maxLabels - 1)));
  const candidates = [1, 2, 3, 5, 7, 10, 14, 21, 30, 60, 90, 180, 365];
  const interval = candidates.find(n => n >= minimum) || Math.ceil(minimum / 365) * 365;
  const ticks = [];
  for (let i = 0; i < days.length; i += interval) ticks.push(i);
  return ticks;
}
const shortDate = date => date.slice(5).replace('-', '/');

function modelDistributionGroups(key) {
  const groups=new Map();
  DATA.models.forEach(m=>{const id=modelKey(m.model,m.prov);if(!groups.has(id)) groups.set(id,{name:modelName(m.prov,m.model),value:0,missing:0,rows:[]});const group=groups.get(id);group.value+=m[key];group.missing+=m.missing||0;group.rows.push(m);});
  return [...groups.values()].filter(g=>key!=='total'||g.value>0).sort((a,b)=>b.value-a.value || a.name.localeCompare(b.name));
}
function renderModelDistribution(selector, key, format) {
  const sorted=modelDistributionGroups(key);
  const total=sorted.reduce((sum,m)=>sum+m.value,0);
  const top=sorted.slice(0,5);
  const rest=sorted.slice(5).reduce((sum,m)=>sum+m.value,0),restMissing=sorted.slice(5).reduce((sum,m)=>sum+m.missing,0);
  if(sorted.length>5) top.push({name:'其他模型',value:rest,missing:restMissing});
  const colors=['#4f5fdc','#29b9a5','#a78bfa','#f5b86b','#e67791','#aab5ca'];
  $(selector).innerHTML=`<div class="distribution-list">${top.map((m,i)=>{const share=total?m.value/total*100:0,value=format(m.value,m.missing);return `<button type="button" class="distribution-row" data-model-index="${i}" aria-label="${esc(m.name)}，${value}，占比 ${share.toFixed(1)}%，查看模型消耗"><span class="distribution-name">${esc(m.name)}</span><span class="distribution-value">${value} · ${share.toFixed(1)}%</span><span class="distribution-track"><i style="width:${share}%;background:${colors[i]}"></i></span></button>`;}).join('')||'暂无用量'}</div>${key==='cost'&&sorted.some(m=>m.missing)?'<p class="note">费用占比仅按已知部分计算；缺价不代表免费。</p>':''}`;
}
function showDistributionModels(key,index){
  const sorted=modelDistributionGroups(key);
  const groups=index===5?sorted.slice(5):sorted.slice(index,index+1);
  const rows=groups.flatMap(group=>[...group.rows].sort((a,b)=>b[key]-a[key]));
  $('#model-dialog-title').textContent=index===5?'其他模型消耗':(groups[0]?.name||'模型')+' · 供应商消耗';
  $('#model-dialog-rows').innerHTML=rows.map(m=>`<tr><td title="${compactToken(m.total)}">${compactToken(m.total)}</td><td title="${m.missing?m.missing+' 条缺价':'价格已知'}">${costLabel(m.cost,m.missing)}</td><td class="l">${esc(m.prov)} / ${esc(m.model)}</td></tr>`).join('')||'<tr><td colspan="3">暂无用量</td></tr>';
  if(!$('#model-dialog').open) $('#model-dialog').showModal();
}
[['#model-distribution','total'],['#model-cost-distribution','cost']].forEach(([selector,key])=>{
  const container=$(selector);container.onclick=event=>{const target=event.target.closest('[data-model-index]');if(target) showDistributionModels(key,Number(target.dataset.modelIndex));};
});
$('#model-dialog-close').onclick=()=>$('#model-dialog').close();
renderModelDistribution('#model-distribution','total',n=>compactToken(n)+' token');
renderModelDistribution('#model-cost-distribution','cost',(n,missing)=>costLabel(n,missing));

let activitySpan=0, activityOffset=0, activitySelected='', activitySelectedHour=null;
let hourSpan=0, hourOffset=0;
let heatmapView='hours', calendarYear=0;
let activityLeft=60, activityWidth=725;
const dayMs=86400000;
function drawCalendar(days) {
  const first=Number(days[0].date.slice(0,4)), last=Number(days[days.length-1].date.slice(0,4));
  if(!calendarYear || calendarYear<first || calendarYear>last) calendarYear=last;
  $('#calendar-year').innerHTML=Array.from({length:last-first+1},(_,i)=>`<option value="${last-i}">${last-i} 年</option>`).join('');
  $('#calendar-year').value=String(calendarYear);
  const byDate=new Map(days.map(d=>[d.date,d])), yearDays=days.filter(d=>d.date.startsWith(String(calendarYear)));
  const from=$('#gfrom').value,to=$('#gto').value;
  const calendarFocus=yearDays.some(d=>d.date===activitySelected)?activitySelected:(yearDays[yearDays.length-1]?.date||(to&&to.startsWith(String(calendarYear))?to:from&&from.startsWith(String(calendarYear))?from:String(calendarYear)+'-12-31'));
  const max=Math.max(0,...yearDays.map(d=>d.total)), begin=Date.UTC(calendarYear,0,1), end=Date.UTC(calendarYear+1,0,1);
  const start=(new Date(begin).getUTCDay()+6)%7, cell=12, left=38, top=24, height=211, rowHeight=19;
  let svg=`<svg viewBox="0 0 690 ${height}" role="group" aria-label="${calendarYear} 年每日 token 热力图"><defs><linearGradient id="calendar-scale"><stop offset="0%" stop-color="#edf0f7"/><stop offset="1%" stop-color="#ced4f5"/><stop offset="100%" stop-color="#5c70ec"/></linearGradient></defs>`;
  ['周一','周二','周三','周四','周五','周六','周日'].forEach((label,i)=>svg+=`<text x="0" y="${top+i*rowHeight+14}" style="font-size:10px">${label}</text>`);
  for(let t=begin;t<end;t+=dayMs) {
    const date=new Date(t), index=Math.round((t-begin)/dayMs), key=date.toISOString().slice(0,10), value=byDate.get(key)||{total:0,cost:0};
    const x=left+Math.floor((start+index)/7)*cell, y=top+(start+index)%7*rowHeight, inRange=(!from||key>=from)&&(!to||key<=to);
    if(date.getUTCDate()===1) svg+=`<text x="${x}" y="14" style="font-size:10px">${date.getUTCMonth()+1}月</text>`;
    const alpha=max && value.total ? .2+.75*value.total/max : 0;
    svg+=`<rect x="${x}" y="${y}" width="10" height="17" rx="2" fill="${inRange?'#edf0f7':'#f8f9fb'}"/>`;
    if(inRange) svg+=`<rect x="${x}" y="${y}" width="10" height="17" rx="2" fill="#5468ed" fill-opacity="${alpha}" data-day="${key}" role="button" tabindex="${key===calendarFocus?0:-1}" aria-label="${key}，${compactToken(value.total)} token，查看会话"><title>${key}：${compactToken(value.total)} token，${costLabel(value.cost,value.missing)} · 点击查看会话</title></rect>`;
  }
  const scaleX=45, scaleW=629;
  svg+=`<text x="${scaleX}" y="174" style="font-size:10px">每日 token</text><rect x="${scaleX}" y="181" width="${scaleW}" height="8" rx="4" fill="url(#calendar-scale)"/><text x="${scaleX}" y="206" style="font-size:10px">0</text><text x="${scaleX+scaleW/2}" y="206" text-anchor="middle" style="font-size:10px">${compactToken(max/2)}</text><text x="${scaleX+scaleW}" y="206" text-anchor="end" style="font-size:10px">${compactToken(max)}</text></svg>`;
  $('#activity-heatmap').innerHTML=svg;
  const firstDate=String(calendarYear)+'-01-01', lastDate=String(calendarYear)+'-12-31';
  const rangeStart=from && from>firstDate?from:firstDate, rangeEnd=to && to<lastDate?to:lastDate;
  const count=rangeStart<=rangeEnd?Math.round((Date.parse(rangeEnd+'T00:00:00Z')-Date.parse(rangeStart+'T00:00:00Z'))/dayMs)+1:0;
  const total=yearDays.reduce((sum,d)=>sum+d.total,0), cost=yearDays.reduce((sum,d)=>sum+d.cost,0), missing=yearDays.reduce((sum,d)=>sum+(d.missing||0),0);
  renderActivityInsights(yearDays,count,total,DATA.rows.filter(r=>r.d>=firstDate && r.d<=lastDate));
  $('#activity-summary').textContent=`${calendarYear} 年 · 总 token：${compactToken(total)} · 参考花费：${costLabel(cost,missing)}`;
}
function renderActivityInsights(days,count,total,rows) {
  const cached=rows.reduce((sum,r)=>sum+r.cr,0), modelUsage=new Map();
  rows.forEach(r=>{const key=r.prov+' / '+r.model; modelUsage.set(key,(modelUsage.get(key)||0)+r.tot);});
  const topModel=[...modelUsage.entries()].sort((a,b)=>b[1]-a[1])[0], activeDays=days.filter(d=>d.total>0).length;
  $('#activity-insights').innerHTML=`<div class="activity-stat"><span>活跃天数</span><strong>${activeDays} / ${count} 天</strong></div><div class="activity-stat"><span>缓存读占总 token</span><strong>${total ? (cached/total*100).toFixed(1) : '0.0'}%</strong></div><div class="activity-stat"><span>主要使用模型</span><strong>${total && topModel ? esc(topModel[0]) : '无用量'}</strong></div>`;
}
$('#calendar-year').onchange=event=>{calendarYear=Number(event.target.value);drawActivity();};
document.querySelectorAll('#heatmap-controls button').forEach(button=>button.onclick=()=>{
  heatmapView=button.dataset.view;
  document.querySelectorAll('#heatmap-controls button').forEach(b=>b.setAttribute('aria-pressed',String(b===button)));
  $('#calendar-nav').hidden=heatmapView!=='calendar';
  drawActivity();
});
function openHeatmapDay(event) {
  const target=event.target.closest('[data-day]'); if(!target) return;
  if(event.type==='keydown' && event.key!=='Enter' && event.key!==' ') return;
  if(event.type==='keydown') event.preventDefault();
  showActivityDay(target.dataset.day); if(!$('#activity-dialog').open) $('#activity-dialog').showModal();
}
$('#activity-heatmap').onclick=openHeatmapDay;
let activityDrawPending=false;
function scheduleActivityDraw() {
  if(activityDrawPending)return;
  activityDrawPending=true;
  const run=()=>{activityDrawPending=false;drawActivity();};
  if(typeof requestAnimationFrame==='function')requestAnimationFrame(run);else setTimeout(run,16);
}
function moveChartFocus(event) {
  const target=event.target.closest?.('[data-day]');
  if(!target || !target.matches?.('[data-day]') || !['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(event.key))return false;
  const options=[...event.currentTarget.querySelectorAll('[data-day]')],index=options.indexOf(target);
  if(index<0 || !options.length)return false;
  if(event.currentTarget!==$('#activity-heatmap') && !['ArrowLeft','ArrowRight'].includes(event.key))return false;
  const step=event.currentTarget===$('#activity-heatmap')
    ? {ArrowLeft:-7,ArrowRight:7,ArrowUp:-1,ArrowDown:1}[event.key]
    : (event.key==='ArrowLeft'?-1:1);
  const next=options[Math.max(0,Math.min(options.length-1,index+step))];next.focus();event.preventDefault();return true;
}
$('#activity-heatmap').onkeydown=event=>{if(!moveChartFocus(event))openHeatmapDay(event);};
function drawActivity() {
  const daily = DATA.daily;
  if (!daily.length) { ['activity-chart','activity-heatmap','activity-stats','activity-insights'].forEach(id=>$('#'+id).innerHTML='');$('#activity-summary').textContent='无匹配数据';$('#calendar-nav').hidden=true;if($('#activity-dialog').open) $('#activity-dialog').close();return; }
  $('#calendar-nav').hidden=heatmapView!=='calendar';
  const first=Date.parse(daily[0].date+'T00:00:00Z'), last=Date.parse(daily[daily.length-1].date+'T00:00:00Z');
  const totalDays=Math.round((last-first)/dayMs)+1;
  activitySpan=activitySpan ? Math.min(Math.max(1,activitySpan),totalDays) : totalDays;
  activityOffset=Math.min(Math.max(0,activityOffset),totalDays-activitySpan);
  if(activitySpan!==1) {hourSpan=0;hourOffset=0;}
  if(hourSpan) {hourSpan=Math.max(6,Math.min(24,hourSpan));hourOffset=Math.max(-activityOffset*24,Math.min((totalDays-activityOffset)*24-hourSpan,hourOffset));}
  const start=first+activityOffset*dayMs, end=start+(activitySpan-1)*dayMs;
  const byDate=new Map(daily.map(r=>[r.date,r])), days=[];
  for(let t=start;t<=end;t+=86400000) {const date=new Date(t).toISOString().slice(0,10);days.push(byDate.get(date)||{date,total:0,cost:0});}
  const sumTokens=days.reduce((s,d)=>s+d.total,0), sumCost=days.reduce((s,d)=>s+d.cost,0), sumMissing=days.reduce((s,d)=>s+(d.missing||0),0);
  const peakDay=days.reduce((best,d)=>d.total>best.total?d:best,days[0]);
  let peakValue='无用量';
  if(peakDay.total>0) {
    const tokens=compactToken(peakDay.total);
    peakValue=`<button type="button" class="detail-link" data-day="${peakDay.date}" aria-controls="activity-dialog" aria-haspopup="dialog" aria-label="最高用量日 ${peakDay.date.replaceAll('-','/')} · ${tokens} token，查看当日会话">${shortDate(peakDay.date)} · ${tokens}</button>`;
  }
  $('#activity-stats').innerHTML=`<div class="activity-stat"><span>日均 token（含无用量日期）</span><strong>${compactToken(Math.round(sumTokens/days.length))}</strong></div><div class="activity-stat"><span>日均参考花费</span><strong>${costLabel(sumCost/days.length,sumMissing)}</strong></div><div class="activity-stat"><span>最高用量日</span><strong>${peakValue}</strong></div>`;
  const firstDate=days[0].date, lastDate=days[days.length-1].date;
  const w=850,h=260,R=65,T=20,B=38;
  const nice = n => {if(!n)return 1; const p=10**Math.floor(Math.log10(n/4)), v=n/4;return [1,2,5,10].map(x=>x*p).find(x=>x>=v)};
  let chartDays=days;
  if(hourSpan) {
    chartDays=Array.from({length:hourSpan},(_,i)=>{const index=hourOffset+i, date=new Date(start+Math.floor(index/24)*dayMs).toISOString().slice(0,10), hour=((index%24)+24)%24;return {date,hour,total:0,cost:0,missing:0};});
    const hourly=new Map(chartDays.map(d=>[d.date+'/'+d.hour,d]));
    DATA.rows.forEach(r=>{const d=hourly.get(r.d+'/'+r.h);if(d){d.total+=r.tot;d.cost+=r.cost;d.missing+=r.cost_missing?1:0;}});
  }
  const maxTokens=Math.max(0,...chartDays.map(d=>d.total)), maxCost=Math.max(0,...chartDays.map(d=>d.cost));
  const step=nice(maxTokens), ceil=Math.ceil(maxTokens/step)*step||step*4;
  const costStep=nice(maxCost), costCeil=Math.ceil(maxCost/costStep)*costStep||costStep*4;
  const money=n=>n.toFixed(2);
  const axisToken=compactToken;
  let tokenLabelLength=0;
  for(let n=0;n<=ceil+step/100;n+=step) tokenLabelLength=Math.max(tokenLabelLength,axisToken(n).length);
  const L=Math.max(60,tokenLabelLength*8+20), pw=w-L-R, ph=h-T-B;
  activityLeft=L; activityWidth=pw;
  let svg=`<svg viewBox="0 0 ${w} ${h}" role="group" aria-label="每日 token 与花费"><text x="${L}" y="12">token${hourSpan?' · '+chartDays[0].date+(chartDays[0].date!==chartDays[chartDays.length-1].date?' 至 '+chartDays[chartDays.length-1].date:''):''}</text><text x="${w-R}" y="12" text-anchor="end">人民币</text>`;
  for(let n=0;n<=ceil+step/100;n+=step) {const y=T+ph-n/ceil*ph;svg+=`<line x1="${L}" y1="${y}" x2="${w-R}" y2="${y}" stroke="#e9edf5"/><text x="${L-8}" y="${y+4}" text-anchor="end">${axisToken(n)}</text>`;}
  for(let n=0;n<=costCeil+costStep/100;n+=costStep) {const y=T+ph-n/costCeil*ph;svg+=`<text x="${w-R+8}" y="${y+4}">¥${money(n)}</text>`;}
  const slot=pw/chartDays.length,bw=Math.max(.5,slot*.7), label=d=>d.hour===undefined?d.date:`${d.date} ${String(d.hour).padStart(2,'0')}:00–${String(d.hour+1).padStart(2,'0')}:00`;
  const selectedIndex=chartDays.findIndex(d=>d.date===activitySelected&&(d.hour===undefined||d.hour===activitySelectedHour)),chartFocus=selectedIndex>=0?selectedIndex:0;
  chartDays.forEach((d,i)=>{const x=L+i*slot+(slot-bw)/2, bh=d.total/ceil*ph; if(d.total) svg+=`<rect x="${x}" y="${T+ph-bh}" width="${bw}" height="${bh}" fill="#aebbee"><title>${label(d)}：${compactToken(d.total)} token，${costLabel(d.cost,d.missing)}</title></rect>`;});
  if(maxCost) svg+=`<polyline fill="none" stroke="#d45e71" stroke-width="2" points="${chartDays.map((d,i)=>`${L+(i+.5)*slot},${T+ph-d.cost/costCeil*ph}`).join(' ')}"/>`;
  chartDays.forEach((d,i)=>{svg+=`<rect x="${L+i*slot}" y="${T}" width="${slot}" height="${ph}" fill="transparent" data-day="${d.date}"${d.hour===undefined?'':` data-hour="${d.hour}"`} role="button" tabindex="${i===chartFocus?0:-1}" aria-label="${label(d)}，${compactToken(d.total)} token，查看会话"><title>${label(d)}：${compactToken(d.total)} token，${costLabel(d.cost,d.missing)} · 点击查看会话</title></rect>`;});
  if(hourSpan) {const tickStep=Math.max(1,Math.ceil(chartDays.length/8));chartDays.forEach((d,k)=>{if(k%tickStep===0) svg+=`<text x="${L+(k+.5)*slot}" y="${h-10}" text-anchor="middle">${d.date.slice(5)} ${String(d.hour).padStart(2,'0')}:00</text>`;});}
  else dateTicks(days,days.length<=7?7:5).forEach(k=>{const x=L+(k+.5)*slot; svg+=`<text x="${x}" y="${h-10}" text-anchor="middle">${shortDate(days[k].date)}</text>`;});
  $('#activity-chart').innerHTML=svg+'<rect id="activity-selection" y="20" height="202" fill="#4f5fdc" fill-opacity="0.2" stroke="#4f5fdc" visibility="hidden" pointer-events="none"/></svg>';
  if($('#activity-dialog').open) {if(heatmapView==='calendar' || (activitySelected>=firstDate && activitySelected<=lastDate) || (hourSpan && chartDays.some(d=>d.date===activitySelected))) showActivityDay(activitySelected,activitySelectedHour); else $('#activity-dialog').close();}
  if(heatmapView==='calendar') {drawCalendar(daily);return;}
  $('#activity-summary').textContent='';
  const globalTokens=activitySpan===totalDays?sumTokens:daily.reduce((sum,d)=>sum+d.total,0);
  renderActivityInsights(daily,totalDays,globalTokens,DATA.rows);
  const matrix=Array.from({length:7},()=>Array(24).fill(0));
  DATA.activity_hours.forEach(r=>{matrix[r.weekday][r.hour]+=r.total;});
  const max=Math.max(0,...matrix.flat()), hw=850,hh=260, ml=55,mr=20,mt=20,mb=80,cw=(hw-ml-mr)/24,ch=(hh-mt-mb)/7;
  const compact=compactToken;
  let heat=`<svg viewBox="0 0 ${hw} ${hh}" role="img" aria-label="按星期和小时统计的 token 热力图"><defs><linearGradient id="heat-scale"><stop offset="0%" stop-color="#ffffff"/><stop offset="100%" stop-color="#6677ef"/></linearGradient></defs>`;
  const week=['周一','周二','周三','周四','周五','周六','周日'];
  matrix.forEach((row,y)=>{heat+=`<text x="${ml-8}" y="${mt+(y+.65)*ch}" text-anchor="end">${week[y]}</text>`;row.forEach((value,x)=>{const alpha=max ? 0.91*value/max : 0;heat+=`<rect x="${ml+x*cw+1}" y="${mt+y*ch+1}" width="${cw-2}" height="${ch-2}" rx="3" fill="#fff" stroke="#e9edf5"/><rect x="${ml+x*cw+1}" y="${mt+y*ch+1}" width="${cw-2}" height="${ch-2}" rx="3" fill="#5468ed" fill-opacity="${alpha}"><title>${week[y]} ${x}:00 — ${compact(value)} token</title></rect>`;});});
  for(let x=0;x<24;x++) heat+=`<text x="${ml+(x+.5)*cw}" y="${mt+7*ch+18}" text-anchor="middle">${x}</text>`;
  const scaleX=ml, scaleY=hh-37, scaleW=hw-ml-mr;
  heat+=`<text x="${scaleX}" y="${scaleY-8}">累计 token</text><rect x="${scaleX}" y="${scaleY}" width="${scaleW}" height="10" rx="5" fill="url(#heat-scale)"/><text x="${scaleX}" y="${scaleY+26}">0</text><text x="${scaleX+scaleW/2}" y="${scaleY+26}" text-anchor="middle">${compact(max/2)}</text><text x="${scaleX+scaleW}" y="${scaleY+26}" text-anchor="end">${compact(max)}</text>`;
  $('#activity-heatmap').innerHTML=heat+'</svg>';
}
const inActivityPeriod=(row,date,hour)=>row.d===date && (hour==null || row.h===hour);
function showActivityDay(date,hour=null) {
  activitySelected=date; activitySelectedHour=hour;
  const sessions=new Map();
  DATA.rows.forEach(r=>{
    if(!inActivityPeriod(r,date,hour))return;
    if(!sessions.has(r.sid)) sessions.set(r.sid,{id:r.sid,title:r.title||'未命名会话',total:0,cost:0,missing:0,messages:0,models:new Map()});
    const s=sessions.get(r.sid); s.total+=r.tot; s.cost+=r.cost; s.messages++; s.missing+=r.cost_missing?1:0;
    const model=r.prov+' / '+r.model, usage=s.models.get(model)||{total:0,cost:0,missing:0};
    usage.total+=r.tot; usage.cost+=r.cost; usage.missing+=r.cost_missing?1:0; s.models.set(model,usage);
  });
  const rows=[...sessions.values()].sort((a,b)=>b.total-a.total||String(a.id).localeCompare(String(b.id)));
  const daily=rows.reduce((sum,s)=>({total:sum.total+s.total,cost:sum.cost+s.cost,missing:sum.missing+s.missing}),{total:0,cost:0,missing:0});
  const period=hour===null?'当日':`${String(hour).padStart(2,'0')}:00–${String(hour+1).padStart(2,'0')}:00`;
  $('#activity-dialog-title').textContent=`${date}${hour===null?'':' '+period} · 会话消耗`;
  const detail=$('#activity-day-detail'), scope=hour===null?'当日':'该小时';
  detail.innerHTML=`<div class="activity-stats"><div class="activity-stat"><span>${scope}总用量</span><strong>${compactToken(daily.total)} Token</strong></div><div class="activity-stat"><span>${scope}总参考花费</span><strong>${costLabel(daily.cost,daily.missing)}</strong>${daily.missing?`<span>${nf(daily.missing)} 条缺价，仅已知部分</span>`:''}</div></div>`+(rows.length?`<div class="scroll" tabindex="0" role="region" aria-label="会话消耗列表"><table><thead><tr><th class="l">会话</th><th>消息数</th><th>Token</th><th>参考花费</th><th class="l">模型占比</th></tr></thead><tbody>${rows.map((s,i)=>`<tr><td class="l"><button type="button" class="detail-link" data-session="${i}" title="${esc(s.id)}" aria-controls="message-details">${esc(s.title)}</button></td><td>${nf(s.messages)}</td><td>${compactToken(s.total)}</td><td>${costLabel(s.cost,s.missing)}${s.missing?'（'+s.missing+' 条缺价）':''}</td><td class="l">${[...s.models].sort((a,b)=>b[1].total-a[1].total).map(([name,value])=>`${esc(name)} · 用量 ${s.total?(value.total/s.total*100).toFixed(1):'0.0'}% · 花费 ${value.missing?costLabel(value.cost,value.missing):(s.cost?(value.cost/s.cost*100).toFixed(1)+'%':'—')}`).join('<br>')}</td></tr>`).join('')}</tbody></table></div>`:`<p class="note">${hour===null?'当天':'该小时'}没有匹配的会话用量。</p>`);
  detail.onclick=event=>{
    const button=event.target.closest('button[data-session]');
    if(!button)return;
    // Read the original ID and title, not text normalized by the HTML parser.
    const session=rows[Number(button.dataset.session)];
    $('#activity-dialog').close();
    openMessageScope({kind:'session',date,hour,sid:session.id,title:session.title});
  };
}
const activityChart=$('#activity-chart');
let activityDrag=null;
function clearActivityPreset() {document.querySelectorAll('#activity-controls button').forEach(button=>button.setAttribute('aria-pressed','false'));}
function chartX(event) {
  const svg=activityChart.querySelector('svg'), rect=svg.getBoundingClientRect();
  return Math.max(0,Math.min(1,((event.clientX-rect.left)*850/rect.width-activityLeft)/activityWidth));
}
function zoomActivity(direction,anchor) {
  if(!DATA.daily.length) return;
  clearActivityPreset();
  if(hourSpan || (activitySpan===1 && direction<0)) {
    const current=hourSpan||24;
    const next=direction<0 ? Math.max(6,Math.floor(current*.75)) : Math.max(current+1,Math.ceil(current*1.33));
    if(next>24) {activityOffset+=Math.floor((hourOffset+anchor*current)/24);hourSpan=0;hourOffset=0;activityOffset-=Math.round(anchor*5);activitySpan=6;}
    else {hourOffset+=Math.round(anchor*(current-next));hourSpan=next;}
    scheduleActivityDraw();return;
  }
  const next=direction<0 ? Math.max(1,Math.floor(activitySpan*0.75)) : Math.max(activitySpan+1,Math.ceil(activitySpan*1.33));
  if(direction<0 && next<6 && activitySpan>1) {
    if(activitySpan<=6){activityOffset+=Math.min(activitySpan-1,Math.floor(anchor*activitySpan));activitySpan=1;hourSpan=24;hourOffset=0;}
    else {activityOffset+=Math.round(anchor*(activitySpan-6));activitySpan=6;}
    scheduleActivityDraw();return;
  }
  activityOffset+=Math.round(anchor*(activitySpan-next));activitySpan=next;scheduleActivityDraw();
}
activityChart.onwheel=event=>{if(!DATA.daily.length) return;event.preventDefault();zoomActivity(event.deltaY,chartX(event));};
function moveActivity(direction) {
  if(!DATA.daily.length) return;
  clearActivityPreset();
  if(hourSpan) hourOffset+=direction; else activityOffset+=direction;
  scheduleActivityDraw();
}
$('#trend-zoom-in').onclick=()=>zoomActivity(-1,.5);
$('#trend-zoom-out').onclick=()=>zoomActivity(1,.5);
let panTimer=null, panRepeat=null;
function stopTrendPan(){clearTimeout(panTimer);clearInterval(panRepeat);panTimer=null;panRepeat=null;}
[['#trend-left',-1],['#trend-right',1]].forEach(([selector,direction])=>{
  const button=$(selector);
  button.onclick=event=>{if(event.detail===0) moveActivity(direction);};
  button.onpointerdown=event=>{if(event.button!==0) return;stopTrendPan();moveActivity(direction);button.setPointerCapture(event.pointerId);panTimer=setTimeout(()=>{panRepeat=setInterval(()=>moveActivity(direction),100);},350);};
  button.onpointerup=stopTrendPan;button.onpointercancel=stopTrendPan;button.onlostpointercapture=stopTrendPan;button.onblur=stopTrendPan;
});
activityChart.onpointerdown=event=>{
  if(event.button!==0 || !DATA.daily.length || !event.target.closest('svg')) return;
  activityDrag={start:chartX(event),clientX:event.clientX,offset:hourSpan?hourOffset:activityOffset,span:hourSpan||activitySpan,hourly:!!hourSpan,box:event.shiftKey,moved:false};
  activityChart.setPointerCapture(event.pointerId);
};
activityChart.onpointermove=event=>{
  if(!activityDrag) return;
  const drag=activityDrag,x=chartX(event);if(Math.abs(event.clientX-drag.clientX)<4 && !drag.moved) return;
  drag.moved=true;
  if(drag.box){const rect=activityChart.querySelector('#activity-selection');rect.setAttribute('x',activityLeft+activityWidth*Math.min(drag.start,x));rect.setAttribute('width',activityWidth*Math.abs(drag.start-x));rect.setAttribute('visibility','visible');}
  else {if(drag.hourly) hourOffset=drag.offset+Math.round((drag.start-x)*drag.span);else activityOffset=drag.offset+Math.round((drag.start-x)*drag.span);scheduleActivityDraw();}
};
activityChart.onpointerup=event=>{
  if(!activityDrag) return;
  const drag=activityDrag,x=chartX(event);activityDrag=null;
  if(drag.moved){clearActivityPreset();if(drag.box){const left=Math.min(drag.start,x),right=Math.max(drag.start,x);if(drag.hourly || drag.span===1){const span=drag.hourly?drag.span:24, offset=drag.hourly?drag.offset:0, first=Math.min(span-1,Math.floor(left*span)),last=Math.min(span-1,Math.floor(right*span));hourSpan=Math.max(6,last-first+1);hourOffset=offset+Math.floor((first+last+1-hourSpan)/2);}else{const first=Math.min(drag.span-1,Math.floor(left*drag.span)),last=Math.min(drag.span-1,Math.floor(right*drag.span)),count=last-first+1;if(count===1){activityOffset=drag.offset+first;activitySpan=1;hourSpan=24;hourOffset=0;}else{activitySpan=Math.min(drag.span,Math.max(6,count));activityOffset=drag.offset+Math.max(0,Math.min(drag.span-activitySpan,Math.floor((first+last+1-activitySpan)/2)));}}}drawActivity();}
  else {const first=Date.parse(DATA.daily[0].date+'T00:00:00Z');if(hourSpan){const index=hourOffset+Math.min(hourSpan-1,Math.floor(x*hourSpan));showActivityDay(new Date(first+(activityOffset+Math.floor(index/24))*dayMs).toISOString().slice(0,10),((index%24)+24)%24);}else{const index=Math.min(activitySpan-1,Math.floor(x*activitySpan));showActivityDay(new Date(first+(activityOffset+index)*dayMs).toISOString().slice(0,10));}if(!$('#activity-dialog').open) $('#activity-dialog').showModal();}
  activityChart.releasePointerCapture(event.pointerId);
};
activityChart.onpointercancel=()=>{activityDrag=null;drawActivity();};
function selectActivityDay(event) { const target=event.target.closest('[data-day]'); if(target) {showActivityDay(target.dataset.day,target.dataset.hour===undefined?null:Number(target.dataset.hour));if(!$('#activity-dialog').open) $('#activity-dialog').showModal();} }
$('#activity-stats').onclick=selectActivityDay;
function activityKeydown(event) {
  if(event.key==='ArrowLeft'||event.key==='ArrowRight'){event.preventDefault();if(event.currentTarget===activityChart && event.target!==activityChart) activityChart.focus();moveActivity(event.key==='ArrowLeft'?-1:1);}
  else if(event.currentTarget===activityChart && (event.key==='Enter'||event.key===' ')){event.preventDefault();selectActivityDay(event);}
}
activityChart.onkeydown=event=>{if(!moveChartFocus(event))activityKeydown(event);};$('#trend-controls').onkeydown=activityKeydown;
$('#activity-close').onclick=()=>$('#activity-dialog').close();
document.querySelectorAll('#activity-controls button').forEach(button=>button.onclick=()=>{
  document.querySelectorAll('#activity-controls button').forEach(b=>b.setAttribute('aria-pressed',String(b===button)));
  const daily=DATA.daily, span=Number(button.dataset.days);
  hourSpan=0;hourOffset=0;
  if(!daily.length){activitySpan=0;activityOffset=0;drawActivity();return;}
  const total=Math.round((Date.parse(daily[daily.length-1].date+'T00:00:00Z')-Date.parse(daily[0].date+'T00:00:00Z'))/dayMs)+1;
  activitySpan=span?Math.min(span,total):total;activityOffset=total-activitySpan;drawActivity();
});
drawActivity();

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
if(typeof location!=='undefined' && location.protocol==='http:' && location.hostname==='127.0.0.1' && location.hash.slice(1)) {
  refreshManagedSessions().then(()=>manageRequest('settings-get')).then(settings=>settings.check_updates?manageRequest('version-check'):null).then(result=>{if(result && result.message.startsWith('发现新版本')) $('#refresh-status').textContent=result.message;}).catch(()=>{});
}
else {
  $('#readonly-banner').hidden=false;
  ['refresh-report','version-check','settings-open','manage-delete','empty-refresh'].forEach(id=>{const button=$('#'+id);button.disabled=true;button.classList?.add('readonly-action');button.title='请从 OCU 打开交互式看板';});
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
  <td title="仅计有 token 的消息">${nf(m.messages)}</td><td class="l">${esc(m.model)}</td><td class="l muted">${esc(m.prov)}</td><td>${compactToken(m.input)}</td><td>${compactToken(m.output)}</td><td>${compactToken(m.cache)}</td>
</tr>`).join('');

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
  const label=missing?'仅缺价':`仅此会话：${scope.date}${hour} · ${scope.title}`;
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
$('#message-prices').onclick=()=>openSettings(true);
document.querySelectorAll('#tab th').forEach(th => {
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
    return !q || [r.model,r.prov,r.title,r.proj,r.devices,r.message_id,r.sid].map(value=>String(value??'')).join(' ').toLowerCase().includes(q);
  });
  return sortRows(rows,sortK,sortAsc);
}

function render(rows=messageRows()){
  clearTimeout(searchTimer);searchTimer=null;
  markSort('#tab',sortK,sortAsc);
  const sum = rows.reduce((s, r) => s + r.tot, 0);
  $('#count').textContent = `${nf(rows.length)} 条 · ${compactToken(sum)} token`;
  $('#export-status').textContent='';
  const limit = 100;
  page=Math.min(page,Math.max(0,Math.ceil(rows.length/limit)-1));
  $('#tab tbody').innerHTML = rows.slice(page*limit, (page+1)*limit).map(r => `<tr>
    <td><b>${compactToken(r.tot)}</b></td><td>${r.cost_missing ? '未知（缺价）' : '¥'+r.cost.toFixed(2)}</td><td class="l muted">${r.t}</td>
    <td class="l">${messageScope?.kind==='missing'?esc(r.prov)+' / ':''}${esc(r.model)}</td>
    <td class="l" title="${esc(r.title)}">${esc((r.title||'—').slice(0,32))}</td>
    <td>${compactToken(r.in)}</td><td>${compactToken(r.out)}</td><td>${compactToken(r.reason)}</td>
    <td>${compactToken(r.cr)}</td><td class="l">${esc(r.devices)}</td><td class="l muted" title="${esc(r.proj)}">${esc((r.proj||'—').replace(/\\/g,'/').split('/').slice(-1)[0])}</td>
  </tr>`).join('');
  $('#page-controls').hidden=rows.length<=limit;
  $('#page-label').textContent=`第 ${page+1} / ${Math.max(1,Math.ceil(rows.length/limit))} 页`;
  $('#page-prev').disabled=page===0; $('#page-next').disabled=(page+1)*limit>=rows.length;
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
function saveFilterState() {
  try {
    sessionStorage.setItem(filterStateKey,JSON.stringify({version:1,datePreset,project:selectedProject,from:$('#gfrom').value,to:$('#gto').value,device:$('#gdevice').value,compare:$('#compare-previous').checked,
      providers:{values:selectedFilterValues('gprovider'),mode:selectedFilterMode('gprovider')},
      models:{values:selectedFilterValues('gmodel'),mode:selectedFilterMode('gmodel')}}));
  } catch(e) {}
}
function restoreFilterState() {
  try {
    const state=JSON.parse(sessionStorage.getItem(filterStateKey)||'null');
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
  renderPeriodComparison();
  const input=rows.reduce((n,r)=>n+r.in,0),cache=rows.reduce((n,r)=>n+r.cr,0);
  const money=n=>n.toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2});
  const values=[compactToken(total),compactToken(rows.reduce((n,r)=>n+r.out,0)),compactToken(cache),nf(rows.length),
    allMissing(comparisonState.now)?'缺价':'¥'+money(cost),'$'+money(rows.reduce((n,r)=>n+r.original_cost,0))];
  document.querySelectorAll('.k-value').forEach((e,i)=>e.textContent=values[i]);
  const notes=[`${DATA.days.length} 个活跃日`,`输入 ${compactToken(input)}`,`占总 token ${total?Math.round(100*cache/total):0}%`,
    `${DATA.sessions.filter(s=>s.total>0).length} 个会话有 token 用量`,missing?`${nf(missing)} 条缺价未计入`:'',''];
  kpiNotes.forEach((e,i)=>e.textContent=notes[i]);
  kpiNotes[4].hidden=!missing;
  $('#device-summary').innerHTML=DATA.devices.map(d=>`<p>${esc(d.name)} · ${nf(d.messages)} 条 · ${compactToken(d.total)} token · ${costLabel(d.cost,d.missing)}${d.missing?` · ${nf(d.missing)} 条缺价`:''}</p>`).join('')||'无匹配数据';
  activitySpan=0;activityOffset=0;if($('#activity-dialog').open) $('#activity-dialog').close();if($('#model-dialog').open) $('#model-dialog').close();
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
restoreFilterState();applyGlobal();
