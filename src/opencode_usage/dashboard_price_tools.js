// Historical operations are previewed against the current ledger, independent of the report snapshot.
async function priceJob(action,payload){
  const job=crypto.randomUUID?.()||crypto.getRandomValues(new Uint32Array(4)).join('-');
  const cancel=$('#job-cancel'),status=$('#price-feedback');
  cancel.hidden=false;cancel.disabled=false;
  cancel.onclick=async()=>{
    cancel.disabled=true;
    try{await manageRequest('job-cancel',{job});}catch(e){status.textContent=e.message;}
  };
  let active=true;
  const timer=setInterval(async()=>{
    try{
      const info=await manageRequest('job-status',{job});
      if(active&&info.id===job){
        status.textContent=`${info.phase} · ${nf(info.n)}`;
        if(info.phase==='提交费用')cancel.disabled=true;
      }
    }catch(e){/* The job response carries final status. */}
  },400);
  try{return await manageRequest(action,{...payload,job});}
  finally{active=false;clearInterval(timer);cancel.hidden=true;status.textContent='';}
}
function priceBands(rule){
  return rule.pricing_type==='deepseek_legacy'?[{condition:'峰时价',...rule.peak}]:rule.tiers||[];
}
function renderBands(rule){
  const container=$('#price-bands'),peak=rule?.pricing_type==='deepseek_legacy';
  const combined=!!rule&&!peak;
  $('#custom-tiers').hidden=!!rule;
  $('#price-advanced summary').textContent=rule?'更多选项 · 倍率与来源':'更多选项 · 倍率、阶梯与来源';
  $('#price-reasoning').parentElement.hidden=combined;
  $('#price-cache_write').parentElement.hidden=peak;
  $('#price-unit').textContent='每百万 Token 单价 · 0 表示免费。'+(peak?
    `以下为谷时价，${rule.window_start} 至 ${rule.window_end} 以外使用峰时价。`:
    combined?'推理按输出计费。':'留空表示未知。');
  const bands=rule?priceBands(rule):[];
  container.hidden=!bands.length;
  container.replaceChildren();
  if(!bands.length)return;
  const hint=document.createElement('p');hint.className='note';
  hint.textContent=peak?'峰时为北京时间工作日 09:00–12:00、14:00–18:00，沿用原节假日设置。':
    rule.pricing_type==='reverix_legacy'?'分档留空沿用上一层价格，工作日高峰价优先。':'每档独立计价，留空表示未知。';
  container.append(hint);
  for(const band of bands){
    const group=document.createElement('fieldset');
    const legend=document.createElement('legend');legend.textContent=band.condition;group.append(legend);
    const fields=document.createElement('div');fields.className='settings-fields';
    for(const [key,label] of Object.entries(priceLabels)){
      if($('#price-'+key).parentElement.hidden)continue;
      const field=document.createElement('label');field.textContent=label;
      const input=document.createElement('input');
      input.type='number';input.min='0';input.step='any';input.dataset.field=key;input.value=band[key]??'';
      field.append(input);fields.append(field);
    }
    group.append(fields);container.append(group);
  }
}
function readBands(){
  return Array.from($('#price-bands').querySelectorAll('fieldset'),group=>{
    const values={};
    for(const field of group.querySelectorAll('input')){
      if(!field.reportValidity())throw Error('请检查分档单价。');
      if(field.value!=='')values[field.dataset.field]=field.valueAsNumber;
    }
    return values;
  });
}
function bandPreview(rule,values){
  return priceBands(rule).map((band,i)=>{
    const changes=Object.entries(priceLabels).filter(([k])=>band[k]!==values[i][k])
      .map(([k,label])=>`${label} ${band[k]??'—'} → ${values[i][k]??'—'}`);
    return changes.length?`${band.condition}：${changes.join('、')}\n`:'';
  }).join('');
}
function addTier(tier={}){
  const entry=document.createElement('div');entry.className='settings-fields';
  entry.innerHTML=Object.entries({above:'上下文超过',...priceLabels}).map(([k,label])=>
    `<label>${label}<input type="number" data-field="${k}" step="${k==='above'?1:'any'}" min="0" value="${esc(tier[k]??'')}" ${k==='above'?'required':''}></label>`).join('')+'<button>移除此档</button>';
  entry.querySelector('button').onclick=()=>entry.remove();
  $('#price-tiers').append(entry);
}
function readAdvanced(rule){
  const factor=$('#price-factor'),fx=$('#price-fx');
  if(!factor.checkValidity()||(rule.currency==='USD'&&!fx.checkValidity()))throw Error('检查倍率及汇率。');
  if(factor.value!==''&&factor.valueAsNumber!==1)rule.multiplier=factor.valueAsNumber;
  if(rule.currency==='USD'&&fx.value!=='')rule.fixed_fx=fx.valueAsNumber;
  const tiers=[];
  for(const div of $('#price-tiers').children){
    const t={};
    for(const field of div.querySelectorAll('input')){
      if(!field.checkValidity())throw Error('检查各档阈值及单价。');
      if(field.value!=='')t[field.dataset.field]=field.valueAsNumber;
    }
    tiers.push(t);
  }
  if(tiers.length)rule.context_rates=tiers;
}
$('#tier-add').onclick=()=>addTier();
$('#price-copy').onclick=()=>{
  priceIndex=null;
  for(const id of ['provider','model','date'])$('#price-'+id).readOnly=false;
  $('#price-override').checked=false;priceMode();
  $('#price-feedback').textContent='修改供应商、模型或生效日期后保存新规则。';
  $('#price-model').focus();
};
$('#price-free').onclick=()=>{
  for(const k in priceLabels)$('#price-'+k).value='0';
  $('#price-tiers').replaceChildren();$('#price-factor').value=1;
};
async function openPriceFor(row){
  await openPrices();
  if(!priceData)return;
  const latest=priceData.latest.find(r=>r.provider===row.prov&&r.model===row.model);
  const day=row.d||latest?.date||DATA.today;
  $('#price-search').value=row.model;renderPrices();
  if(row.locked_rate)fillPrice({...row.locked_rate,effective_from:day});
  else if(row.message_id&&priceData.rules[matchingPrice(row.prov,row.model,day)]?.pricing_type){
    // A per-message fixed lock cannot represent the provider's calendar or bands.
    fillPrice({provider:row.prov,model:row.model,effective_from:day});
    $('#price-hint').textContent='此模型按分档计费。可指定本条单价、锁定总费用或恢复自动计价。';
  }else editModel(row.prov,row.model,day);
  if(row.message_id){
    chosenMessages.add(row.message_id);
    $('#price-override').checked=true;$('#price-query').value=row.message_id;
    if(row.lock==='total'){$('#lock-mode').value='total';$('#lock-amount').value=row.cost;}
    priceMode();$('#lock-mode').focus();
  }else $('#price-input').focus();
}
function describeChange({before,after}){
  const rule=after||before;
  const action=!after?'删除':!before?'新增':'修改';
  const title=`${action} ${rule.provider} / ${rule.model} · ${effectiveLabel(rule.effective_from)}`;
  if(!after||!before)return `${title}\n${rule.currency||'CNY'} × ${rule.multiplier??1} · ${priceRates(rule)}`;
  const labels={...priceLabels,currency:'币种',multiplier:'倍率',fixed_fx:'锁定汇率',source:'来源',
    peak:'峰时价',tiers:'供应商分档',context_rates:'上下文阶梯',pricing_type:'计价类型',holidays:'节假日',
    window_start:'开始日期',window_end:'结束日期',note:'备注',updated_at:'更新时间'};
  const changes=[];
  for(const key of new Set([...Object.keys(before),...Object.keys(after)])){
    if(JSON.stringify(before[key])===JSON.stringify(after[key]))continue;
    const name=labels[key]||key;
    if(typeof before[key]==='object'||typeof after[key]==='object')changes.push(`${name}已变化`);
    else changes.push(`${name} ${before[key]??(key==='multiplier'?1:'—')} → ${after[key]??(key==='multiplier'?1:'—')}`);
  }
  return `${title}\n${changes.join('、')}`;
}
function historySummary(e){
  if(e.kind==='messages')return `已知合计 ${priceAmount(e.details.before)} → ${priceAmount(e.details.after)}`;
  if(e.kind==='rules')return e.details.changes.map(describeChange).join('\n');
  return '';
}
async function loadJournal(offset){
  const panel=$('#price-journal');
  panel.textContent='正在读取历史…';
  try{
    const entries=await manageRequest('prices-history',{offset});
    if(priceView!=='history')return;
    $('#prices-status').textContent='撤销仅还原所选操作涉及的规则或消息。撤销规则不重算已保存的费用。';
    panel.innerHTML=entries.map((e,i)=>`<details class="settings-group">
      <summary>${esc(new Date(e.stamp).toLocaleString())} · ${esc(e.label)} · ${nf(e.count)} 条 ${e.undone?'（已撤销）':''}</summary>
      <p class="note" style="white-space:pre-wrap">${esc(historySummary(e))}</p>
      <details class="explain"><summary>查看原始记录</summary><pre>${esc(JSON.stringify(e.details,null,2))}</pre></details>
      ${e.undoable?`<button data-undo="${i}">撤销本次操作</button>`:''}</details>`).join('')||'暂无记录';
    if(offset||entries.length===50){
      panel.insertAdjacentHTML('beforeend',`<div class="toolbar"><button id="journal-prev" ${offset?'':'disabled'}>上一页</button><button id="journal-next" ${entries.length===50?'':'disabled'}>下一页</button></div>`);
      $('#journal-prev').onclick=()=>loadJournal(offset-50);
      $('#journal-next').onclick=()=>loadJournal(offset+50);
    }
    panel.querySelectorAll('[data-undo]').forEach(b=>b.onclick=async()=>{
      const e=entries[Number(b.dataset.undo)];
      if(!await askAction('撤销修改',`${e.label} · ${nf(e.count)} 条。确认还原？`))return;
      try{
        const done=await manageRequest('prices-undo',{id:e.id,confirm:true});
        if(done.reload){saveFilterState();location.reload();}
        else {await loadPrices('history');$('#price-feedback').textContent=done.message;}
      }catch(err){$('#prices-status').textContent=err.message;}
    });
  }catch(e){panel.textContent=e.message;}
}
function downloadPrices(name,text){
  const link=document.createElement('a');
  link.download=name;link.href=URL.createObjectURL(new Blob([text],{type:'text/plain;charset=UTF-8'}));
  link.click();setTimeout(()=>URL.revokeObjectURL(link.href),1000);
}
$('#rule-export').onclick=()=>downloadPrices('model-prices.json',JSON.stringify(priceData.rules,null,2));
$('#rule-csv').onclick=async()=>{
  try{downloadPrices('model-prices.csv','\ufeff'+(await manageRequest('prices-export')).csv);}
  catch(e){$('#prices-status').textContent=e.message;}
};
async function batchPrices(request){
  try{
    const payload={...request,version:priceData.version};
    const plan=await manageRequest('prices-batch-preview',payload);
    const diff=plan.changes.map(describeChange).join('\n\n');
    const title=request.remove?`删除 ${plan.count} 条价格规则？`:`保存 ${plan.count} 条，其中覆盖 ${plan.conflicts.length} 条？`;
    if(!await askAction(title,`将先备份现有价格。不会重算历史。\n${priceData.path}\n\n${diff}`,
        {details:JSON.stringify(plan.changes,null,2)}))return;
    const done=await manageRequest('prices-batch-save',{...payload,digest:plan.digest,confirm:true,overwrite:true});
    await loadPrices('files');
    $('#price-feedback').textContent=done.message;
  }catch(e){$('#prices-status').textContent=e.message;}
}
$('#rule-adjust').onclick=async()=>{
  const indices=[...chosenRules];
  if(!indices.length){$('#prices-status').textContent='先勾选要调整的价格。';return;}
  const text=await askAction('批量设置倍率',`将 ${indices.length} 条规则的倍率设置为（1 为原价，0.8 为八折）`,{input:true,value:'1'});
  if(text?.trim())await batchPrices({indices,multiplier:Number(text)});
};
$('#rule-import').onclick=()=>$('#rule-file').click();
$('#rule-delete').onclick=()=>{
  const indices=[...chosenRules];
  if(!indices.length){$('#prices-status').textContent='先勾选要删除的规则。';return;}
  batchPrices({indices,remove:true});
};
$('#rule-file').onchange=async e=>{
  const file=e.target.files[0];e.target.value='';
  if(!file)return;
  try{await batchPrices({text:await file.text()});}catch(err){$('#prices-status').textContent=err.message;}
};
