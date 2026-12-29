// Reference totals follow dashboard filters. Cash entries use an explicit calendar month.
function financeMetrics(target,items){
  $(target).innerHTML=items.map(([label,value,note])=>`<div class="activity-stat"><span>${esc(label)}</span><strong>${esc(value)}</strong><span>${esc(note||'')}</span></div>`).join('');
}
function financeTable(headers,rows,empty='暂无匹配记录'){
  const columns=headers.map(esc);
  const head=columns.map(k=>`<th scope="col">${k}</th>`).join('');
  const body=rows.map(cells=>`<tr>${cells.map((v,i)=>`<td data-label="${columns[i]}">${v}</td>`).join('')}</tr>`).join('');
  return `<table class="finance-table"><thead><tr>${head}</tr></thead><tbody>${body||`<tr class="empty-row"><td colspan="${columns.length}">${esc(empty)}</td></tr>`}</tbody></table>`;
}
const pct=(n,total)=>total?`${(100*n/total).toFixed(1)}%`:'—';
function renderCosts(){
  if($('#cost-panel').hidden)return;
  const today=DATA.today,week=shiftReportDate(today,-((new Date(today+'T00:00:00Z').getUTCDay()+6)%7));
  const dim=$('#cost-group').value,groups=new Map();
  const periods=[[today,'今日'],[week,'本周'],[today.slice(0,7)+'-01','本月']].map(([start,label])=>({start,label,cost:0,missing:0}));
  let total=0,unknown=0,saving=0,read=0,context=0,estimated=0;
  for(const r of DATA.rows){
    total+=r.tot;unknown+=r.cost_missing?r.tot:0;
    read+=r.cr;context+=r.in+r.cr+r.cw;
    if(r.saving!=null){saving+=r.saving;estimated+=r.cr;}
    for(const p of periods)if(r.d>=p.start&&r.d<=today){p.cost+=r.cost;p.missing+=Number(r.cost_missing);}
    const keys=dim==='device'?r.device_ids:[dim==='project'?projectName(r.proj):dim==='model'?`${r.prov} / ${r.model}`:r.prov];
    for(const key of keys){
      if(!groups.has(key))groups.set(key,{key,total:0,priced:0,missing:0,cost:0,usd:0,tokenCost:0});
      const g=groups.get(key);
      g.total+=r.tot;g.cost+=r.cost;g.usd+=r.original_cost;
      if(r.cost_missing)g.missing+=r.tot;
      else if(r.tot){g.priced+=r.tot;g.tokenCost+=r.cost;}
    }
  }
  financeMetrics('#cost-metrics',[...periods.map(p=>[p.label+'参考费用',costLabel(p.cost,p.missing),p.missing?`${p.missing} 条缺价`:'']),
    ['缺价 Token',pct(unknown,total),compactToken(unknown)],['缓存命中率',pct(read,context),compactToken(read)],
    ['缓存预计节省',estimated?yuan(saving):'—',`覆盖 ${pct(estimated,read)} 缓存读`]]);
  const latest=DATA.daily[DATA.daily.length-1],previous=DATA.daily[DATA.daily.length-2],alert=$('#cost-alert');
  alert.textContent='';
  if(previous?.cost>0&&shiftReportDate(previous.date,1)===latest.date){
    const change=100*(latest.cost/previous.cost-1);
    if(change>0&&change>=Number($('#cost-threshold').value))
      alert.textContent=`提醒：${latest.date} 已知费用较前一日增长 ${change.toFixed(1)}%，请核对用量和缺价情况。`;
  }
  const rows=[...groups.values()].sort((a,b)=>b.cost-a.cost).map(g=>[
    esc(dim==='device'?deviceNames.get(g.key)||g.key:g.key),compactToken(g.total),'$'+g.usd.toFixed(4),
    costLabel(g.cost,g.missing),g.priced?yuan(g.tokenCost*1e6/g.priced):'—',pct(g.missing,g.total)]);
  $('#cost-table').innerHTML=financeTable([$('#cost-group').selectedOptions[0].textContent,'Token','原始费用 USD','参考费用 CNY','每百万已定价 Token','缺价占比'],rows,'此范围内暂无用量');
}
$('#cost-group').onchange=$('#cost-threshold').oninput=renderCosts;
let cashBook={rows:[]},editingExpense=null;
const cashFields=['provider','date','amount','end','kind','note'];
function resetExpense(){
  editingExpense=null;$('#expense-heading').textContent='新增记录';
  $('#expense-form').reset();
  $('#expense-date').value=$('#expense-month').value===DATA.today.slice(0,7)?DATA.today:$('#expense-month').value+'-01';
  $('#expense-provider').value=$('#expense-filter').value;
}
function renderExpenses(){
  const month=$('#expense-month').value,provider=$('#expense-filter').value;
  const groups=new Map(),table=[];
  const group=p=>{
    if(!groups.has(p))groups.set(p,{name:p,spent:0,value:0,missing:0,balance:0});
    return groups.get(p);
  };
  for(const row of ORIGINAL.rows)if(row.d.startsWith(month)&&(!provider||provider===row.prov)){
    const g=group(row.prov);g.value+=row.cost;g.missing+=Number(row.cost_missing);
  }
  for(const row of [...cashBook.rows].sort((a,b)=>b.date.localeCompare(a.date))){
    if(provider&&provider!==row.provider)continue;
    const g=group(row.provider);
    if(row.date.slice(0,7)<=month){
      if(['充值','赠送'].includes(row.kind))g.balance+=row.amount;
      if(row.kind==='余额抵扣')g.balance-=row.amount;
    }
    if(!row.date.startsWith(month)&&!(row.kind==='订阅'&&row.end>=month+'-01'&&row.date.slice(0,7)<month))continue;
    if(row.date.startsWith(month)&&['充值','订阅','按量付费'].includes(row.kind))g.spent+=row.amount;
    if(row.kind==='月预算')g.budget=row.amount;
    table.push([esc(row.provider),esc(row.date),esc(row.kind),yuan(row.amount),esc(row.end||'—'),esc(row.note),
      `<button data-edit="${esc(row.id)}">编辑</button> <button data-remove="${esc(row.id)}">删除</button>`]);
  }
  const all=[...groups.values()];
  const sum=k=>all.reduce((n,g)=>n+g[k],0);
  $('#expense-overview').innerHTML='<div class="activity-stats" id="expense-kpis"></div><div id="expense-by-provider" class="scroll"></div>';
  financeMetrics('#expense-kpis',[['实际支出',yuan(sum('spent'))],['参考费用',costLabel(sum('value'),sum('missing'))],['月末余额',yuan(sum('balance'))]]);
  $('#expense-by-provider').innerHTML=financeTable(['供应商','实际支出','预算','参考费用','余额'],all.map(g=>[
    esc(g.name),yuan(g.spent),g.budget==null?'—':yuan(g.budget)+(Math.round(g.spent*100)>Math.round(g.budget*100)?' <strong class="over-budget">已超支</strong>':''),costLabel(g.value,g.missing),yuan(g.balance)]),'当月暂无用量或支出');
  $('#expense-rows').innerHTML=financeTable(['供应商','日期','类型','金额','到期日','备注','操作'],table,'当月暂无支出记录');
}
function setBook(book){
  cashBook=book;
  const names=[...new Set([...ORIGINAL.rows.map(r=>r.prov),...book.rows.map(r=>r.provider)])].sort();
  const filter=$('#expense-filter'),previous=filter.value;
  filter.replaceChildren(new Option('全部供应商',''),...names.map(n=>new Option(n,n)));
  if(names.includes(previous))filter.value=previous;
  $('#expense-providers').replaceChildren(...names.map(n=>new Option(n,n)));
  renderExpenses();resetExpense();
}
$('#nav-expenses').onclick=async()=>{
  $('#expenses-dialog').showModal();$('#expense-status').textContent='正在加载…';
  $('#expense-month').value=DATA.today.slice(0,7);
  try{setBook(await manageRequest('expenses-get'));$('#expense-status').textContent='';}
  catch(e){$('#expense-status').textContent=e.message;}
};
$('#expense-month').onchange=$('#expense-filter').onchange=()=>{renderExpenses();resetExpense();};
$('#expense-reset').onclick=resetExpense;
async function saveExpense(action,id,row){
  try{
    const book=await manageRequest(action,{id,row,version:cashBook.version,confirm:true});
    if(row){$('#expense-month').value=row.date.slice(0,7);$('#expense-filter').value='';}
    setBook(book);$('#expense-status').textContent='支出记录已更新。';
  }catch(e){$('#expense-status').textContent=e.message;}
}
$('#expense-form').onsubmit=async event=>{
  event.preventDefault();
  const row=Object.fromEntries(cashFields.map(k=>[k,$('#expense-'+k).value.trim()]));
  row.amount=Number(row.amount);
  await saveExpense('expenses-save',editingExpense,row);
};
$('#expense-rows').onclick=async e=>{
  const {edit,remove}=e.target.dataset, row=cashBook.rows.find(r=>r.id===(edit||remove));
  if(!row)return;
  if(edit){
    editingExpense=edit;$('#expense-heading').textContent='编辑记录';
    for(const key of cashFields)$('#expense-'+key).value=row[key]|| (key==='amount'?0:'');
    $('#expense-provider').focus();
  }else if(await askAction('删除支出记录？',`${row.date} · ${row.provider} · ${row.kind} · ${yuan(row.amount)}`)){
    await saveExpense('expenses-delete',remove);
  }
};
