async function openSettings(){
  const dialog=$('#settings-dialog'), fields=['settings-timezone','settings-rate','settings-updates','fx-history','sync-exchange','sync-price-file','active-price-file','price-file-save','sync-price-mode','sync-metadata','sync-relay','sync-compress','device-name','source-path','workspace-path','export-dir','export-compress','export-keep-latest','export-dir-save','backup-compress','backup-settings-save','open-workspace','migrate-workspace','settings-save','sync-save','device-save','source-save'];
  dialog.showModal();fields.forEach(id=>$('#'+id).disabled=true);$('#settings-status').textContent='正在加载设置…';
  try{
    const data=await manageRequest('settings-get');
    $('#fx-history').value=Object.entries(data.fx_history||{}).sort().map(([day,fx])=>`${day} ${fx}`).join('\n');
    $('#settings-timezone').value=data.timezone_offset;$('#settings-rate').value=data.usd_to_cny;$('#settings-updates').checked=data.check_updates;
    $('#sync-exchange').value=data.exchange;$('#sync-price-file').value=data.price_sync_file;$('#active-price-file').value=data.active_price_file;$('#sync-price-mode').value=data.price_sync_mode;
    $('#sync-metadata').checked=data.sync_metadata;$('#sync-relay').checked=data.relay_history;$('#sync-compress').checked=data.compress_snapshots;
    $('#device-name').value=data.device_name;$('#source-path').value=data.db;$('#workspace-path').value=data.workspace;$('#workspace-path').title=data.workspace;
    $('#export-dir').value=data.export_dir;$('#export-compress').checked=data.compress_exports;
    $('#backup-compress').checked=data.compress_backups===true;
    fields.forEach(id=>$('#'+id).disabled=false);$('#settings-status').textContent='';
    $('#export-keep-latest').checked=data.keep_latest_custom_export===true;
    $('#export-keep-latest').disabled=typeof data.keep_latest_custom_export!=='boolean';
    // This report may be served by an older OCU without the backup preference.
    if(typeof data.compress_backups!=='boolean'){
      $('#backup-compress').disabled=true;$('#backup-settings-save').disabled=true;
    }
  }catch(e){$('#settings-status').textContent=e.message;}
}
$('#settings-open').onclick=()=>openSettings();
$('#settings-close').onclick=()=>$('#settings-dialog').close();
/* include:prices */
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
    const details=$('#confirm-details');
    details.hidden=!options.details;details.open=false;
    details.querySelector('pre').textContent=options.details||'';
    input.hidden=!options.input;input.value=options.value||'';input.placeholder=options.placeholder||'';
    let accepted=false;
    $('#confirm-cancel').onclick=()=>dialog.close();
    $('#confirm-accept').onclick=()=>{accepted=true;dialog.close();};
    dialog.onclose=()=>resolve(accepted?(options.input?input.value:true):null);
    dialog.showModal();if(options.input)input.focus();else $('#confirm-cancel').focus();
  });
}
$('#settings-save').onclick=()=>{
  const history={};
  for(const line of $('#fx-history').value.split('\n')){
    if(!line.trim())continue;
    const [date,fx,extra]=line.trim().split(/\s+/);
    if(extra||!/^\d{4}-\d{2}-\d{2}$/.test(date)||!Number.isFinite(Number(fx))||Number(fx)<=0||history[date]){
      $('#fx-history').closest('details').open=true;
      settingsStatus($('#settings-save')).textContent='每行填写唯一的生效日期和正数汇率。';
      $('#fx-history').focus();return;
    }
    history[date]=Number(fx);
  }
  runSetting('settings-save','settings-save',{fx_history:history,timezone_offset:Number($('#settings-timezone').value),usd_to_cny:Number($('#settings-rate').value),check_updates:$('#settings-updates').checked});
};
$('#price-file-save').onclick=async()=>{
  const path=$('#active-price-file').value,button=$('#price-file-save'),status=settingsStatus(button);
  if(!path.trim()&&!confirm('切回本地价格时会尝试合并共享规则；若共享文件不可用，本地价格可能过期。继续？'))return;
  button.disabled=true;
  try{
    let done;
    try{done=await manageRequest('price-file-save',{path,confirm_local:path.trim()?'':'LOCAL'});}
    catch(e){
      if(path.trim()||!e.message.includes('价格规则冲突')||!await askAction('合并共享价格？',e.message))throw e;
      done=await manageRequest('price-file-save',{path,merge_shared:true});
    }
    status.textContent=done.message;
  }catch(e){status.textContent=e.message;}finally{button.disabled=false;}
};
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
$('#settings-actions').onclick=async event=>{
  const button=event.target.closest('button[data-action]');
  if(!button)return;
  const status=settingsStatus(button);
  button.disabled=true;status.textContent='正在处理…';
  try{status.textContent=(await manageRequest(button.dataset.action)).message;}
  catch(e){status.textContent=e.message;}finally{button.disabled=false;}
};
