const priceLabels={input:'输入',output:'输出',reasoning:'推理',cache_read:'缓存读',cache_write:'缓存写'};
const priceRates=r=>Object.entries(priceLabels).map(([k,label])=>`${label} ${r[k]??'—'}`).join(' · ');
const priceAmount=n=>n==null?'缺价':`¥${Number(n.toPrecision(10))}`;
const effectiveLabel=day=>day==='0001-01-01'?'不限起始日期':`${day} 起`;
let priceData,priceIndex=null,priceView='latest',pricePage=0,priceRows=[],priceSpecial=null;
const chosenMessages=new Set();
const chosenRules=new Set();
function showPriceEditor(show){
  $('#price-editor').hidden=!show;
  $('.price-toolbar').hidden=show&&priceView!=='recalc';
  $('#price-list').hidden=$('#price-search').hidden=$('#price-new').hidden=show||priceView==='history';
  $('#prices-status').hidden=show;
  const feedback=$('#price-feedback');
  feedback.textContent='';
  if(show)$('#price-editor').append(feedback);
  else $('#prices-status').after(feedback);
  $('#prices-dialog').scrollTop=0;
}
function priceTab(view){
  if(!priceData)return;
  priceView=view;
  for(const key of ['files','latest','unpriced','history','recalc'])$('#price-'+key).setAttribute('aria-pressed',String(view===key));
  $('#price-journal').hidden=view!=='history';
  $('#price-content').hidden=view==='history';
  $('#price-tools').hidden=view!=='files';
  showPriceEditor(false);
  $('#price-search').value='';
  if(view==='history'){$('#prices-status').textContent='';loadJournal(0);return;}
  if(view==='recalc'){
    fillPrice();
    $('#price-override').checked=true;
    $('#lock-scope').value='all';$('#lock-mode').value='auto';
    priceMode();
    return;
  }
  renderPrices();
}
function priceProviders(provider){
  const shared=priceData.shared||[];
  return shared.includes(provider)?shared:[provider];
}
function matchingPrice(provider,model,day){
  let index=null;
  for(const name of priceProviders(provider)){
    for(const i of priceData.byModel.get(JSON.stringify([name,model]))||[]){
      const date=priceData.rules[i].effective_from;
      if(date<=day&&(index===null||date>priceData.rules[index].effective_from))index=i;
    }
  }
  return index;
}
function editModel(provider,model,day,missing=false){
  const index=matchingPrice(provider,model,day);
  const latest=priceData.latest.find(r=>r.provider===provider&&r.model===model);
  const group=priceData.missing.find(r=>r.provider===provider&&r.model===model);
  const suggest=latest?.date===day&&latest.suggested;
  if(index!==null)fillPrice(priceData.rules[index],index,provider);
  else fillPrice({provider,model,effective_from:day,...suggest});
  const hints=[];
  if(group&&(missing||index===null)){
    hints.push(`${nf(group.messages)} 条缺价，涉及${group.fields.map(k=>priceLabels[k]).join('、')}单价。`);
  }
  if(latest?.live){
    if(index===null&&suggest)hints.push('已按最近有用量的消息预填该档美元单价。');
    hints.push('OpenCode 实时价格优先。此处只修改 OCU 的参考价。');
  }
  $('#price-hint').textContent=hints.join(' ');
}
function renderPrices(){
  if(!priceData)return;
  const showLatest=priceView==='latest',missing=priceView==='unpriced';
  const q=$('#price-search').value.trim().toLowerCase(),items=showLatest?priceData.latest:missing?priceData.missing:priceData.rules;
  const cards=[],columns=missing?['缺价','Token','所需单价']:showLatest?['适用单价']:Object.values(priceLabels);
  items.forEach((r,i)=>{
    const names=priceView==='files'?priceProviders(r.provider):[r.provider];
    if(![...names,r.model,r.source,r.effective_from,r.date].join(' ').toLowerCase().includes(q))return;
    const index=showLatest?matchingPrice(r.provider,r.model,r.date):null;
    const advanced=!!r.pricing_type;
    const info=missing?(r.first===r.last?r.first:`${r.first} 至 ${r.last}`):showLatest?`${r.date} · ${r.tier}`:
      `${effectiveLabel(r.effective_from)} · ${r.currency||'CNY'}${r.multiplier!=null&&r.multiplier!==1?' × '+r.multiplier:''}`;
    const detail=showLatest&&r.sample_provider&&r.sample_provider!==r.provider?` · 共用 ${esc(r.sample_provider)}`:
      r.pricing_type==='deepseek_legacy'?' · 峰谷价':advanced||r.context_rates?' · 分档':'';
    const label=missing||showLatest&&r.unpriced?'补充价格':showLatest&&index===null?'自定价格':'编辑价格';
    const button=`<button type="button" data-price-index="${i}">${label}</button>`;
    const values=missing?[`${nf(r.messages)} 条`,compactToken(r.tokens),r.fields.map(k=>priceLabels[k]).join('、')]:
      showLatest?[r.rates||'—']:Object.keys(priceLabels).map(k=>r[k]??'—');
    const cells=values.map((v,j)=>{
      const contents=showLatest?`<div class="unit-prices">${v.split('  ·  ').map(item=>`<span>${esc(item)}</span>`).join('')}</div>`:esc(v);
      return `<td class="${showLatest?'l ':''}price-value" data-label="${columns[j]}">${contents}</td>`;
    }).join('');
    cards.push(`<tr class="price-card"><td class="l">${priceView==='files'?`<input type="checkbox" aria-label="选择 ${esc(r.provider)} / ${esc(r.model)} ${esc(r.effective_from)}" value="${i}" ${chosenRules.has(i)?'checked':''}> `:''}
      <b>${esc(r.provider)} / ${esc(r.model)}</b><br><span class="muted">${esc(info)}</span>${detail}</td>
      <td>${button}</td>${cells}${missing?'':`<td class="l price-origin" data-label="来源">${esc(r.source||'—')}</td>`}</tr>`);
  });
  const note=showLatest?'按最近用量匹配 · 元 / 百万 Token':missing?'按缺价 Token 数排序':'每百万 Token 单价，— 表示未知';
  $('#prices-status').textContent=`${nf(cards.length)} 项 · ${note}`;
  const empty=missing&&!q?(ORIGINAL.rows.some(r=>r.cost_missing)?'台账中没有待补价模型，请刷新报告。':'暂无缺价模型。'):'没有匹配的价格，可切换视图或手动新增。';
  $('#price-rules').innerHTML=cards.length?`<table class="rates-${priceView}"><thead><tr><th class="l">供应商 / 模型</th><th>操作</th>${columns.map(k=>`<th>${k}</th>`).join('')}${missing?'':'<th class="l">来源</th>'}</tr></thead><tbody>${cards.join('')}</tbody></table>`:`<p class="note">${empty}</p>`;
  $('#price-rules').scrollTop=0;
}
function priceMode(){
  const override=$('#price-override').checked,editing=priceIndex!==null;
  $('#price-override').parentElement.hidden=priceView==='recalc'||!!priceSpecial;
  $('#price-copy').hidden=!editing||!!priceSpecial||override;
  $('#price-summary').hidden=!editing;
  $('#price-identity').classList.toggle('editing',editing);
  $('#price-provider').parentElement.hidden=$('#price-model').parentElement.hidden=editing;
  $('#price-date-field').hidden=editing||override;
  $('#price-rule-fields').hidden=override;
  if(editing){
    const r=priceData.rules[priceIndex];
    const provider=override?$('#price-provider').value:priceProviders(r.provider).join('、');
    $('#price-summary b').textContent=`${provider} / ${r.model}`;
    $('#price-summary p').textContent=override?'仅对所选消息生效':
      [effectiveLabel(r.effective_from),priceSpecial?r.currency||'CNY':'',r.source].filter(Boolean).join(' · ');
  }
  $('#price-messages').hidden=!override;
  $('#price-editor-title').textContent=override?'指定消息':editing?'编辑价格':'新增价格';
  $('#price-save').textContent=override?'预览费用':'预览修改';
  $('#price-feedback').textContent='';
  const useRate=!override||$('#lock-mode').value==='rate';
  $('#amount-field').hidden=$('#lock-mode').value!=='total';
  $('#lock-batch').hidden=$('#lock-scope').value!=='all';
  $('#lock-explicit').hidden=!$('#lock-batch').hidden;
  $('#price-advanced').hidden=$('#price-unit').hidden=$('#price-base').hidden=!useRate;
  $('#price-currency').parentElement.hidden=!useRate||!!priceSpecial;
  $('#price-free').hidden=!useRate||!!priceSpecial;
  if(priceView==='recalc')$('#price-editor-title').textContent='重算历史费用';
  if(override&&$('#lock-scope').value==='all'&&!$('#lock-project').options.length){
    $('#lock-device').replaceChildren(new Option('全部设备',''),...ORIGINAL.devices.map(d=>new Option(d.name,d.id)));
    $('#lock-device').value=$('#gdevice').value;
    $('#lock-project').replaceChildren(new Option('全部项目',''),...[...new Set(ORIGINAL.rows.map(projectPath))].sort().map(p=>new Option(projectName(p),'p'+p)));
    $('#lock-project').value=selectedProject===null?'':'p'+selectedProject;
  }
  renderPriceMessages();
}
function fillPrice(r={},index=null,usageProvider=r.provider){
  showPriceEditor(true);
  priceIndex=index;
  priceSpecial=r.pricing_type?r:null;
  $('#price-hint').textContent='';
  // Keep message selection on the original channel even when editing a shared rule.
  $('#price-provider').value=usageProvider??'';
  $('#price-model').value=r.model??'';
  $('#price-date').value=r.effective_from??'';
  for(const id of ['provider','model','date'])$('#price-'+id).readOnly=index!==null;
  $('#price-currency').value=r.currency??'CNY';
  $('#price-currency').disabled=!!priceSpecial;
  $('#price-fx').parentElement.hidden=$('#price-currency').value!=='USD';
  $('#price-source').value=r.source??'';
  $('#price-factor').value=r.multiplier??1;
  $('#price-fx').value=r.fixed_fx??'';
  $('#price-tiers').replaceChildren();
  (r.context_rates||[]).forEach(addTier);
  $('#price-advanced').open=!!(r.context_rates||r.fixed_fx||r.multiplier!=null);
  chosenMessages.clear();
  $('#lock-mode').value='rate';$('#lock-scope').value='ids';$('#lock-amount').value='';
  $('#lock-start').value=$('#gfrom').value;$('#lock-end').value=$('#gto').value;
  $('#lock-session').value='';$('#lock-missing').checked=false;$('#lock-exclude').checked=true;
  $('#lock-project').replaceChildren();
  for(const k in priceLabels)$('#price-'+k).value=r[k]??'';
  renderBands(priceSpecial);
  $('#price-override').checked=false;
  $('#price-journal').hidden=true;
  $('#price-query').value='';
  priceMode();
}
async function loadPrices(view='latest'){
  $('#prices-panel').hidden=false;
  showPriceEditor(false);
  $('#price-journal').hidden=$('#price-content').hidden=true;$('#prices-status').textContent='正在加载价格…';
  $('#prices-status').hidden=false;
  priceData=null;
  try{
    const data=await manageRequest('prices-get');
    priceData=data;
    chosenRules.clear();displayRuleSelection();
    $('#price-path').textContent=data.path;
    data.byModel=new Map();
    data.rules.forEach((r,i)=>{
      const key=JSON.stringify([r.provider,r.model]);
      if(!data.byModel.has(key))data.byModel.set(key,[]);
      data.byModel.get(key).push(i);
    });
    $('#price-unpriced').textContent=data.missing.length?`待补价 ${nf(data.missing.length)}`:'待补价';
    priceTab(view==='latest'&&!data.latest.length?'files':view);
  }catch(e){$('#prices-status').textContent=e.message;}
}
function openPrices(view='latest'){
  const dialog=$('#prices-dialog');
  dialog.showModal();return loadPrices(view);
}
$('#prices-open').onclick=()=>openPrices();
$('#prices-close').onclick=()=>$('#prices-dialog').close();
$('#price-back').onclick=()=>{
  if(priceView==='recalc')priceTab('latest');
  else showPriceEditor(false);
  $('#price-'+priceView).focus();
};
$('#price-currency').onchange=()=>{
  $('#price-fx').parentElement.hidden=$('#price-currency').value!=='USD';
};
for(const tab of ['files','latest','unpriced','history','recalc'])$('#price-'+tab).onclick=()=>priceTab(tab);
$('#price-search').oninput=renderPrices;
function displayRuleSelection(){
  $('#rule-selection').hidden=!chosenRules.size;
  $('#rule-selection span').textContent=`已选 ${nf(chosenRules.size)} 条（含其他搜索结果）`;
  $('#rule-adjust').hidden=$('#rule-delete').hidden=!chosenRules.size;
  $('#rule-adjust').disabled=$('#rule-delete').disabled=!chosenRules.size;
}
$('#price-rules').onchange=e=>{
  if(e.target.type!=='checkbox')return;
  const index=Number(e.target.value);
  if(e.target.checked)chosenRules.add(index);else chosenRules.delete(index);
  displayRuleSelection();
};
$('#rule-clear').onclick=()=>{chosenRules.clear();displayRuleSelection();renderPrices();};
$('#price-new').onclick=()=>{if(priceData){fillPrice({effective_from:DATA.today});$('#price-provider').focus();}};
$('#price-rules').onclick=event=>{
  const button=event.target.closest('button[data-price-index]');
  if(!button)return;
  const i=Number(button.dataset.priceIndex);
  if(priceView==='unpriced'){
    const {provider,model,first}=priceData.missing[i];
    editModel(provider,model,first,true);
  }else if(priceView==='latest'){
    const {provider,model,date,unpriced}=priceData.latest[i];
    const group=unpriced&&matchingPrice(provider,model,date)===null&&priceData.missing.find(r=>r.provider===provider&&r.model===model);
    editModel(provider,model,group?.first||date,!!group);
  }else fillPrice(priceData.rules[i],i);
  $('#price-input').focus();
};
function renderPriceMessages(page=0){
  const body=$('#price-rows');
  body.replaceChildren();priceRows=[];
  if(!$('#price-override').checked||$('#lock-scope').value==='all')return;
  const provider=$('#price-provider').value.trim(),model=$('#price-model').value.trim(),q=$('#price-query').value.trim().toLowerCase();
  const rows=DATA.rows.filter(r=>(!provider||r.prov===provider)&&(!model||r.model===model)&&
    (!q||[r.t,r.message_id,r.sid,r.title,r.devices,r.proj].join(' ').toLowerCase().includes(q)));
  pricePage=page;
  priceRows=rows.slice(page*100,(page+1)*100);
  body.innerHTML=priceRows.map((r,i)=>`<tr>
    <td class="l"><label><input type="checkbox" value="${i}" ${chosenMessages.has(r.message_id)?'checked':''} aria-label="选择消息 ${esc(r.message_id)}"> ${esc(r.t)}</label></td>
    <td>${priceAmount(r.cost_missing?null:r.cost)}<br><span class="price-origin">${esc(r.price_source)}</span></td><td>${nf(r.tot)}</td>
    <td class="l">${esc(r.title||r.sid)}<br><span class="muted">${esc(r.message_id)}</span></td><td class="l">${esc(r.devices)}</td></tr>`).join('');
  body.closest('.scroll').scrollTop=0;
  $('#price-count').textContent=rows.length?`${nf(rows.length)} 条 · 第 ${page+1} / ${Math.ceil(rows.length/100)} 页`:'没有匹配的消息，请核对模型和全局筛选。';
  $('#price-prev').disabled=!page;$('#price-next').disabled=(page+1)*100>=rows.length;
  displayChosen();
  if(ORIGINAL.paged&&priceRows.some(row=>row.price_source==null)){
    const shown=priceRows;
    messageDetails(shown).then(records=>{
      if(shown===priceRows)body.querySelectorAll('.price-origin').forEach((el,i)=>el.textContent=records[i].price_source);
    }).catch(e=>{if(shown===priceRows)$('#price-feedback').textContent=e.message;});
  }
}
function displayChosen(){$('#selected-count').textContent=`已选 ${nf(chosenMessages.size)} 条（包含其他页）`;}
$('#price-rows').onchange=e=>{
  const id=priceRows[Number(e.target.value)].message_id;
  if(e.target.checked)chosenMessages.add(id);else chosenMessages.delete(id);
  displayChosen();
};
$('#price-page-all').onclick=()=>{priceRows.forEach(r=>chosenMessages.add(r.message_id));renderPriceMessages(pricePage);};
$('#price-clear').onclick=()=>{chosenMessages.clear();renderPriceMessages(pricePage);};
$('#lock-mode').onchange=$('#lock-scope').onchange=priceMode;
$('#price-override').onchange=priceMode;
for(const id of ['provider','model','query'])$('#price-'+id).oninput=()=>{if(id!=='query')chosenMessages.clear();renderPriceMessages();};
$('#price-prev').onclick=()=>renderPriceMessages(pricePage-1);
$('#price-next').onclick=()=>renderPriceMessages(pricePage+1);
$('#price-save').onclick=async()=>{
  const button=$('#price-save'),status=$('#price-feedback'),override=$('#price-override').checked;
  button.disabled=true;status.textContent='';
  try{
    const rule={provider:$('#price-provider').value.trim(),model:$('#price-model').value.trim(),currency:$('#price-currency').value};
    const mode=$('#lock-mode').value;
    if(!override||mode==='rate'){
      for(const k in priceLabels){
        const field=$('#price-'+k);
        if(field.parentElement.hidden)continue;
        if(!field.reportValidity())return;
        if(field.value!=='')rule[k]=field.valueAsNumber;
      }
      readAdvanced(rule);
    }
    const payload={rule},action=override?'prices-override':'prices';
    if(override){
      payload.mode=mode;
      if(mode==='total'){
        payload.amount=$('#lock-amount').valueAsNumber;
        if(!Number.isFinite(payload.amount)||payload.amount<0)throw Error('请输入每条消息的非负人民币金额。');
      }
      if($('#lock-scope').value==='ids'){
        payload.ids=[...chosenMessages];
        if(!payload.ids.length)throw Error('请勾选要覆盖的消息。');
      }else{
        payload.filters={start:$('#lock-start').value,end:$('#lock-end').value,device:$('#lock-device').value,
          session:$('#lock-session').value.trim(),missing:$('#lock-missing').checked,exclude_locked:$('#lock-exclude').checked};
        if($('#lock-project').value)payload.filters.project=$('#lock-project').value.slice(1);
      }
    }else{
      if(priceIndex!==null)rule.provider=priceData.rules[priceIndex].provider;
      rule.effective_from=$('#price-date').value;
      rule.source=$('#price-source').value.trim()||'用户手动输入';
      payload.version=priceData.version;payload.replace_index=priceIndex;
      if(priceSpecial)payload.bands=readBands();
    }
    const request=override?priceJob:manageRequest;
    const preview=await request(action+'-preview',payload);
    let title,message=`${rule.provider||'全部供应商'} / ${rule.model||'全部模型'}\n`;
    if(!override&&priceProviders(rule.provider).length>1)message+=`${priceProviders(rule.provider).join('、')} 共用此价格。\n`;
    if(!override||mode==='rate')message+=`${rule.currency} / 百万 Token · 倍率 ${rule.multiplier??1}\n${priceRates(rule)}\n`;
    for(const tier of rule.context_rates||[])message+=`上下文 > ${nf(tier.above)}：${priceRates(tier)}\n`;
    if(rule.fixed_fx)message+=`锁定汇率 ${rule.fixed_fx}\n`;
    if(override){
      title=`${$('#lock-mode').selectedOptions[0].textContent} · ${nf(preview.count)} 条消息？`;
      if(payload.filters)message+=`${payload.filters.start||'最早'} 至 ${payload.filters.end||'最新'} · ${$('#lock-device').selectedOptions[0].textContent} · ${$('#lock-project').selectedOptions[0].textContent} · ${payload.filters.session||'全部会话'}\n`;
      message+=`匹配 ${preview.matched} · 已锁定 ${preview.locked} · 跳过 ${preview.skipped} · 本次含缺价 ${preview.missing} · 重算后缺价 ${preview.unresolved}\n已知合计 ${priceAmount(preview.before)} → ${priceAmount(preview.after)}，变化 ${priceAmount(preview.after-preview.before)}\n`;
      if(mode==='total')message+=`每条消息锁定 ${priceAmount(payload.amount)}。\n`;
      if(preview.count>100)message+=`下方仅展示前 100 条，确认将应用 ${nf(preview.count)} 条。\n`;
      message+='将先备份台账。原始费用、其他消息及价格文件保持不变。\n\n';
      message+=preview.changes.map(c=>`${c.id}：${priceAmount(c.before)} → ${priceAmount(c.after)}`).join('\n');
      payload.digest=preview.digest;
    }else{
      const old=priceData.rules[payload.replace_index];
      title=old?'确认修改价格？':'确认新增价格？';
      if(old)message+=`原单价（${old.currency||'CNY'}）：${priceRates(old)}\n将先备份价格文件。\n`;
      if(payload.bands)message+=bandPreview(priceSpecial,payload.bands);
      message+=`${effectiveLabel(rule.effective_from)}，预计补算 ${preview.count} 条缺价消息。已定价历史不变。\n${priceData.path}`;
    }
    if(!await askAction(title,message))return;
    status.textContent='正在保存…';
    const result=await request(action+'-save',{...payload,confirm:true});
    if(result.reload||(ORIGINAL.paged&&result.updated)){saveFilterState();location.reload();return;}
    const costs=new Map(Object.entries(result.costs||{}));
    if(costs.size){
      for(const row of ORIGINAL.rows)if(costs.has(row.message_id)){
        row.cost=costs.get(row.message_id)??0;row.cost_missing=costs.get(row.message_id)==null;
        row.lock=override&&mode!=='auto'?mode:null;
        row.price_source=row.cost_missing?'缺价':row.lock?$('#lock-mode').selectedOptions[0].textContent:'自动计价';
        delete row.saving;
        delete row.locked_rate;
        if(result.details?.[row.message_id])Object.assign(row,result.details[row.message_id]);
      }
      applyGlobal();
    }
    await loadPrices(priceView==='recalc'?'latest':priceView);
    status.textContent=result.message;
    $('#refresh-status').textContent=result.message;
  }catch(e){status.textContent=e.message;}finally{button.disabled=false;}
};
/* include:price_tools */
