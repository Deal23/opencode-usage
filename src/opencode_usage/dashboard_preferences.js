// The local server uses a new port each run; keep workspace preferences on disk.
let preferences={favorites:[],hidden:[],panels:{}},preferenceTimer,preferencesReady=false;
function storePreferences(){
  if(!preferencesReady)return;
  preferences.sort={sortK,sortAsc,currentKey,currentAsc,summarySort};
  try{localStorage.setItem('ocu-view',JSON.stringify(preferences));}catch(e){}
  if(!$('#settings-open').disabled){
    clearTimeout(preferenceTimer);
    preferenceTimer=setTimeout(()=>manageRequest('view-save',{view:preferences}).catch(e=>$('#refresh-status').textContent=e.message),400);
  }
}
function setTheme(dark){
  document.documentElement.classList.toggle('dark',dark);
  $('#theme-toggle').setAttribute('aria-pressed',String(dark));
  $('#theme-toggle').title=dark?'切换浅色模式':'切换深色模式';
  $('#theme-toggle span').textContent=dark?'浅色模式':'深色模式';
  preferences.dark=dark;
}
function showFinance(open){
  $('#cost-panel').hidden=!open;
  $('.activity-layout').hidden=open;
  $('#nav-overview').setAttribute('aria-pressed',String(!open));
  $('#nav-costs').setAttribute('aria-pressed',String(open));
  renderCosts();
}
$('#nav-overview').onclick=()=>showFinance(false);
$('#nav-costs').onclick=()=>showFinance(true);
$('#nav-sync').onclick=()=>{
  $('#settings-dialog').close();
  const panel=$('#sync-status').closest('details');panel.open=true;panel.querySelector('summary').focus();
};
$('#theme-toggle').onclick=()=>{setTheme(!preferences.dark);storePreferences();};
function listFavorites(){
  $('#favorites').replaceChildren(...(preferences.favorites.length?preferences.favorites.map((v,i)=>new Option(v.name,i)):[new Option('暂无收藏','')]));
  $('#favorites').disabled=$('#favorite-load').disabled=$('#favorite-remove').disabled=!preferences.favorites.length;
}
$('#favorite-save').onclick=async()=>{
  const name=await askAction('收藏当前筛选','请输入名称。会保存所选项目和筛选条件。',{input:true});
  if(!name?.trim())return;
  preferences.favorites.push({name:name.trim(),state:currentFilterState()});
  listFavorites();$('#favorites').selectedIndex=preferences.favorites.length-1;storePreferences();
};
$('#favorite-load').onclick=()=>{
  const saved=preferences.favorites[$('#favorites').value];
  if(saved&&restoreFilterState(saved.state))applyGlobal();
};
$('#favorite-remove').onclick=()=>{
  if($('#favorites').value!==''){preferences.favorites.splice(Number($('#favorites').value),1);listFavorites();storePreferences();}
};
function updateColumns(){
  const style=$('#column-style')||document.createElement('style');
  style.id='column-style';
  style.textContent=preferences.hidden.filter(i=>Number.isInteger(i)&&i>0&&i<=12).map(i=>`#tab tr>:nth-child(${i}){display:none}`).join('');
  document.head.append(style);
}
function initPreferences(view){
  if(view&&Array.isArray(view.favorites)&&Array.isArray(view.hidden)&&view.panels)preferences=view;
  restoreDistribution(preferences.distribution);
  setTheme(!!preferences.dark);listFavorites();
  $('#cost-threshold').value=preferences.threshold??50;
  $('#cost-threshold').onchange=()=>{preferences.threshold=Number($('#cost-threshold').value);storePreferences();};
  $('#column-options').innerHTML='<b>消息列</b>'+Array.from(document.querySelectorAll('#tab th'),(th,i)=>
    `<label><input type="checkbox" value="${i+1}" ${preferences.hidden.includes(i+1)?'':'checked'}> ${esc(th.textContent)}</label>`).join('');
  $('#column-options').onchange=()=>{
    preferences.hidden=Array.from(document.querySelectorAll('#column-options input:not(:checked)'),el=>Number(el.value));
    updateColumns();storePreferences();
  };
  updateColumns();
  document.querySelectorAll('.panel-list>.sync-panel').forEach((panel,i)=>{
    if(typeof preferences.panels[i]==='boolean')panel.open=preferences.panels[i];
    panel.addEventListener('toggle',()=>{preferences.panels[i]=panel.open;storePreferences();});
  });
  if(preferences.sort){
    const saved=preferences.sort;
    if([...document.querySelectorAll('#tab th[data-k]')].some(th=>th.dataset.k===saved.sortK)){
      sortK=saved.sortK;sortAsc=!!saved.sortAsc;
    }
    currentKey=saved.currentKey||currentKey;currentAsc=!!saved.currentAsc;
    for(const key of Object.keys(summarySort))if(saved.summarySort?.[key])summarySort[key]=saved.summarySort[key];
    renderCurrent();renderSummaries();render();
  }
  document.querySelectorAll('th[data-k]').forEach(el=>el.addEventListener('click',storePreferences));
  preferencesReady=true;
}
let scheduledAt;
async function checkScheduled(){
  if(document.hidden||document.querySelector('dialog[open]')||$('#view-options').open||$('#refresh-report').disabled)return;
  try{
    const {last}=await manageRequest('schedule-get');
    const changed=scheduledAt!==undefined&&last.at&&last.at!==scheduledAt;
    scheduledAt=last.at||'';
    if(!changed)return;
    if(!last.ok)$('#refresh-status').textContent='定时刷新未完全成功：'+last.errors.join('；');
    if(!last.updated)return;
    if(document.activeElement?.matches('input,select,textarea')||messageScope||$('#q').value){
      $('#refresh-status').textContent+=' 报告已更新，重新加载页面查看。';return;
    }
    if(!last.ok)sessionStorage.setItem('ocu-refresh-warning',$('#refresh-status').textContent);
    saveFilterState();location.reload();
  }catch(e){/* A busy workspace retries on the next check. */}
}
async function scheduleInfo(){
  try{
    const data=await manageRequest('schedule-get');
    $('#auto-minutes').value=data.minutes;$('#sync-locks').checked=data.pricing;
    const last=Date.parse(data.last.at)>=(Date.parse(data.sync.at)||0)?data.last:data.sync;
    $('#auto-status').textContent=last.at?`上次刷新 ${new Date(last.at).toLocaleString()} · ${last.ok?'成功':(last.errors||[]).join('；')}`:'尚无刷新记录。';
    $('#auto-save').disabled=false;
  }catch(e){$('#auto-status').textContent=e.message;}
}
$('#auto-save').onclick=async()=>{
  const pricing=$('#sync-locks').checked;
  if(pricing&&!await askAction('交换锁定记录？','会共享手动单价、金额和消息 ID。请确保交换目录仅供可信设备使用。'))return;
  try{
    const data=await manageRequest('schedule-save',{minutes:$('#auto-minutes').valueAsNumber,pricing,confirm:true});
    $('#auto-status').textContent=data.message;
  }catch(e){$('#auto-status').textContent=e.message;}
};
async function backupList(message=''){
  const panel=$('#backup-table'),status=$('#backup-info');
  status.textContent=message+' 正在校验备份…';
  try{
    const rows=await manageRequest('backup-inspect');
    panel.innerHTML=financeTable(['日期','备份 / 原因','大小','消息','校验','操作'],rows.map((r,i)=>[
      esc(r.at?.replace('T',' ')||'日期未知'),esc(r.name),backupSize(r.size),r.count==null?'—':nf(r.count),
      `<span class="${r.valid?'verified':'invalid'}">${esc(r.status)}</span>`,
      r.valid?`<button data-restore="${i}">${r.complete?'恢复副本':'恢复台账'}</button>`:'—']),'暂无备份，可在上方创建');
    const invalid=rows.filter(r=>!r.valid).length;
    status.textContent=message+` 共 ${rows.length} 份${invalid?`，${invalid} 份未通过校验`:''}。`;
    panel.onclick=async e=>{
      const row=rows[e.target.dataset.restore];if(!row)return;
      const token=await askAction(row.complete?'恢复到新目录':'替换当前台账',`${row.name}\n输入 RESTORE 确认。`,{input:true});
      if(token!=='RESTORE')return;
      try{
        const result=await manageRequest(row.complete?'workspace-recover':'backup-restore',{name:row.name,confirm:row.complete?true:token});
        status.textContent=result.message;
      }catch(err){status.textContent=err.message;}
    };
  }catch(e){status.textContent=message+e.message;}
}
function backupSize(bytes){
  if(bytes==null)return '—';
  const units=['B','KiB','MiB','GiB','TiB'];
  let i=0;
  while(bytes>=1024&&i<units.length-1){bytes/=1024;i++;}
  return `${nf(Number(bytes.toFixed(1)))} ${units[i]}`;
}
$('#nav-backups').onclick=()=>{$('#backups-dialog').showModal();backupList();};
$('#check-backups').onclick=()=>backupList();
for(const [id,action] of [['snapshot-workspace','workspace-backup'],['snapshot-ledger','backup-create']]){
  $('#'+id).onclick=async e=>{
    const button=e.currentTarget;button.disabled=true;
    try{await backupList((await manageRequest(action)).message);}
    catch(err){$('#backup-info').textContent=err.message;}finally{button.disabled=false;}
  };
}
document.querySelectorAll('[data-close-dialog]').forEach(b=>b.onclick=()=>b.closest('dialog').close());
if(typeof window!=='undefined'){
  const offline=$('#settings-open').disabled;
  $('#nav-expenses').disabled=$('#nav-backups').disabled=offline;
  if(offline){
    for(const id of ['prices-open','nav-expenses','nav-backups','refresh-report','settings-open'])$('#'+id).hidden=true;
    $('#view-options summary').textContent='常用筛选与表格列';
  }
  $('#refresh-options').hidden=offline;
  $('#auto-save').disabled=true;
  $('#view-options').ontoggle=()=>{if(!offline&&$('#view-options').open)scheduleInfo();};
  let saved;
  try{
    saved=JSON.parse(localStorage.getItem('ocu-view')||'null');
    const warning=sessionStorage.getItem('ocu-refresh-warning');
    if(warning){$('#refresh-status').textContent=warning;sessionStorage.removeItem('ocu-refresh-warning');}
  }catch(e){}
  if(offline)initPreferences(saved);
  else {
    startingRequests.finally(()=>manageRequest('view-get').then(view=>initPreferences(view||saved),()=>initPreferences(saved)).then(checkScheduled));
    setInterval(checkScheduled,30000);
  }
}
