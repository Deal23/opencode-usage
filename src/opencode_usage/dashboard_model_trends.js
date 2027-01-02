// Both distribution views use the same filtered messages, metric and model visibility.
let trendByModel=false,activityView='sessions',distributionMetric='total';
const hiddenModels=new Set();
const distributionOptions={trend:new Map(),day:new Map()};
const distributionColors=['#5566d9','#1ba698','#ae79df','#e9a042','#dc6381','#94a1ba'];
const bucketKey=(date,hour)=>hour==null?date:date+'/'+hour;
const emptyBucket=()=>({total:0,cost:0,missing:0,models:new Map()});
const bucketCache=new WeakMap();

function modelBuckets(hourly){
  // Reuse totals while panning or changing the metric. Applying global filters
  // replaces DATA.rows, so the old cache is no longer used.
  if(!bucketCache.has(DATA.rows))bucketCache.set(DATA.rows,new Map());
  const cache=bucketCache.get(DATA.rows);
  if(cache.has(hourly))return cache.get(hourly);
  const periods=new Map();
  for(const r of DATA.rows){
    if(!r.tot&&!r.cost&&!r.cost_missing)continue;
    const key=modelKey(r.model,r.prov);
    const period=bucketKey(r.d,hourly?r.h:null);
    if(!periods.has(period))periods.set(period,emptyBucket());
    const bucket=periods.get(period);
    if(!bucket.models.has(key))bucket.models.set(key,{
      key,name:modelName(r.prov,r.model),providers:new Set(),messages:0,total:0,cost:0,missing:0
    });
    const model=bucket.models.get(key);
    model.providers.add(r.prov);model.messages++;
    for(const item of [bucket,model]){
      item.total+=r.tot;item.cost+=r.cost;
      if(r.cost_missing)item.missing++;
    }
  }
  cache.set(hourly,periods);
  return periods;
}
function modelPeriod(date,hour=null){
  const bucket=modelBuckets(hour!=null).get(bucketKey(date,hour))||emptyBucket();
  // Keep the unhidden candidate list so a model can be re-enabled in its own period.
  const day={...bucket,date,available:bucket.models};
  if(hour!=null)day.hour=hour;
  if(hiddenModels.size){
    const visible=emptyBucket();
    for(const [key,m] of bucket.models){
      if(hiddenModels.has(key))continue;
      visible.models.set(key,m);
      visible.total+=m.total;visible.cost+=m.cost;visible.missing+=m.missing;
    }
    Object.assign(day,visible);
  }
  return day;
}
function setDistributionScope(id,periods){
  const options=distributionOptions[id];
  options.clear();
  for(const period of periods)for(const [key,m] of period.available){
    if(!options.has(key))options.set(key,{key,name:m.name,value:0,missing:0});
    const item=options.get(key);
    item.value+=m[distributionMetric];
    item.missing+=m.missing;
  }
  const hidden=[...options.keys()].filter(key=>hiddenModels.has(key)).length;
  const button=$('#'+id+'-visible');
  button.textContent=hidden?`显示模型 · 隐藏 ${hidden}`:'显示模型';
  button.disabled=!options.size;
  button.toggleAttribute('data-filtered',!!hidden);
  return hidden;
}
const modelValue=item=>distributionMetric==='cost'?costLabel(item.cost,item.missing):`${compactToken(item.total)} Token`;
const modelShare=(amount,total)=>total?`${(amount/total*100).toFixed(1)}%`:'—';
function stackSeries(days){
  const hidden=setDistributionScope('trend',days);
  const metric=distributionMetric;
  const sorted=[...distributionOptions.trend.values()].filter(m=>m.value&&!hiddenModels.has(m.key))
    .sort((a,b)=>b.value-a.value||a.name.localeCompare(b.name));
  const sum=sorted.reduce((s,m)=>s+m.value,0);
  sorted.forEach((m,i)=>{
    m.color=distributionColors[Math.min(i,5)];
    m.share=modelShare(m.value,sum);
    m.grouped=i>=5;
  });
  const series=sorted.slice(0,5);
  if(sorted.length>5)series.push({name:'其他模型',keys:new Set(sorted.slice(5).map(m=>m.key)),color:distributionColors[5]});
  if(!series.length){
    const empty=days.some(d=>d.models.size)?(metric==='cost'?(days.some(d=>d.missing)?'缺价，暂无已知费用':'参考费用为 ¥0.00'):'暂无 Token 用量'):
      hidden?'当前没有可见用量，可在「显示模型」中调整。':'当前范围暂无用量';
    $('#trend-status').innerHTML=`<span>${empty}</span>`;
    $('#trend-status').hidden=false;
  }
  return series;
}
function trendChartTop(w,displayWidth){
  const scale=w/Math.max(1,displayWidth||w),rows=w<540?3:2;
  return Math.max(w<540?72:48,(30+(rows-1)*16)*scale);
}
function trendLegendLabel(name,maxWidth,fontSize){
  let width=0,label='';
  for(const char of name){
    const size=char.codePointAt(0)>0x2e7f?fontSize:fontSize*.58;
    if(width+size>maxWidth-fontSize)return label+'…';
    label+=char;width+=size;
  }
  return label;
}
function trendLegendSvg(series,w,left,right,displayWidth){
  if(!series.length)return '';
  const scale=w/Math.max(1,displayWidth||w),narrow=w<540,columns=narrow?2:3;
  const cell=(w-left-right)/columns,rowHeight=16*scale,top=14*scale;
  const fontSize=11*scale,swatch=10*scale,gap=5*scale;
  return `<g class="trend-legend model-legend" role="list" aria-label="模型图例">${series.map((m,i)=>{
    const row=Math.floor(i/columns),itemsInRow=Math.min(columns,series.length-row*columns);
    const offset=itemsInRow===1?(columns-1)/2:0;
    const x=left+((i%columns)+offset)*cell,y=top+row*rowHeight;
    const label=trendLegendLabel(m.name,cell-gap-swatch-gap,fontSize);
    return `<g role="listitem" aria-label="${esc(m.name)}"><title>${esc(m.name)}</title><rect x="${x}" y="${y-8*scale}" width="${swatch}" height="${swatch}" rx="${2*scale}" fill="${m.color}"/><text x="${x+swatch+gap}" y="${y}" style="font-size:${fontSize}px">${esc(label)}</text></g>`;
  }).join('')}</g>`;
}
function trendOverviewLegendSvg(w,left,right,displayWidth,axisTitleY){
  const scale=w/Math.max(1,displayWidth||w),cell=(w-left-right)/2,y=axisTitleY/2+4*scale;
  const swatch=10*scale,gap=5*scale;
  return `<g class="trend-legend overview-legend" role="list" aria-label="趋势图例">
    <g role="listitem" aria-label="Token 柱"><rect x="${left}" y="${y-8*scale}" width="${swatch}" height="${swatch}" rx="${2*scale}" fill="var(--bar)"/><text x="${left+swatch+gap}" y="${y}" style="font-size:${11*scale}px">Token</text></g>
    <g role="listitem" aria-label="参考花费折线"><line x1="${left+cell}" y1="${y-3*scale}" x2="${left+cell+swatch}" y2="${y-3*scale}" stroke="var(--cost-line)" stroke-width="${2*scale}"/><text x="${left+cell+swatch+gap}" y="${y}" style="font-size:${11*scale}px">参考花费</text></g>
  </g>`;
}
function stackedBar(day,series,x,width,baseline,scale){
  const metric=distributionMetric,parts=[];
  let value=0,svg='';
  for(const m of series){
    let amount=day.models.get(m.key)?.[metric]||0;
    if(m.keys)for(const item of day.models.values())if(m.keys.has(item.key))amount+=item[metric];
    if(!amount)continue;
    value+=amount;
    svg+=`<rect x="${x}" y="${baseline-value*scale}" width="${width}" height="${amount*scale}" fill="${m.color}" aria-hidden="true"/>`;
    const entries=m.keys
      ?[...day.models.values()].filter(item=>m.keys.has(item.key)&&item[metric]).sort((a,b)=>b[metric]-a[metric]||a.name.localeCompare(b.name))
      :[{key:m.key,name:m.name,[metric]:amount}];
    for(const item of entries){
      const label=metric==='cost'?`¥${item[metric].toFixed(2)}`:`${compactToken(item[metric])} Token`;
      parts.push({name:item.name,color:m.color,label,share:modelShare(item[metric],day[metric])});
    }
  }
  return {svg,parts};
}

// The SVG targets already carry the same information for screen readers.
const trendTooltip=$('#trend-tooltip'),trendTips=[];
function hideTrendTip(){trendTooltip.hidden=true;}
function showTrendTip(event){
  const target=event.target.closest('[data-tip]');
  const tip=target&&trendTips[target.dataset.tip];
  if(!tip||activityDrag||event.pointerType==='touch')return hideTrendTip();
  const rows=tip.parts.map(m=>`<i style="background:${m.color}"></i><span>${esc(m.name)}</span><b>${m.label}</b><small>${m.share}</small>`).join('');
  trendTooltip.innerHTML=`<strong>${tip.period}</strong><small>${tip.description}</small>`+
    (rows?`<div class="trend-tip-rows">${rows}</div>`:'')+
    '<small class="trend-tip-action">点击查看模型分布</small>';
  trendTooltip.hidden=false;
  const rect=target.getBoundingClientRect(),width=trendTooltip.offsetWidth,height=trendTooltip.offsetHeight;
  const y=rect.top+rect.height/2;
  const gap=14,margin=8;
  let left=rect.right+gap,top=y-height/2;
  if(left+width>innerWidth-margin){
    left=rect.left-gap-width;
    if(left<margin){
      left=(innerWidth-width)/2;
      top=rect.top-height-gap;
      if(top<margin)top=rect.bottom+gap;
    }
  }
  trendTooltip.style.left=`${Math.max(margin,left)}px`;
  trendTooltip.style.top=`${Math.max(margin,Math.min(top,innerHeight-height-margin))}px`;
}
function renderDayModels(detail,day){
  const metric=distributionMetric,byCost=metric==='cost';
  const rows=[...day.models.values()].sort((a,b)=>b[metric]-a[metric]||a.name.localeCompare(b.name));
  if(!rows.length){
    detail.insertAdjacentHTML('beforeend',`<p class="note">${day.available.size?'当前没有可见用量，可在「显示模型」中调整。':'该时段暂无模型用量。'}</p>`);
    return;
  }
  const list=rows.map((m,i)=>{
    const share=day[metric]?m[metric]/day[metric]*100:0;
    const ratio=byCost&&m.missing&&!m.cost?'—':modelShare(m[metric],day[metric]);
    return `<button type="button" class="day-model" data-day-model="${i}" aria-controls="message-details" title="查看该模型的消息">
      <span><b>${esc(m.name)}</b><small>${esc([...m.providers].sort().join('、'))} · ${nf(m.messages)} 条消息</small></span>
      <span class="day-value">${modelValue(m)}<small>${ratio}</small></span>
      <span class="distribution-track"><i class="${byCost?'cost-bar':'token-bar'}" style="width:${share}%"></i></span></button>`;
  }).join('');
  detail.insertAdjacentHTML('beforeend',`<div class="day-models">${list}</div>`);
  detail.onclick=event=>{
    const button=event.target.closest('[data-day-model]');
    if(!button)return;
    const model=rows[Number(button.dataset.dayModel)];
    $('#activity-dialog').close();
    openMessageScope({kind:'model',date:day.date,hour:day.hour,key:model.key,title:model.name});
  };
}

function updateDistribution(){
  redrawDistribution();
  preferences.distribution={metric:distributionMetric,hidden:[...hiddenModels]};
  storePreferences();
}
function restoreDistribution(saved){
  distributionMetric=saved?.metric==='cost'?'cost':'total';
  hiddenModels.clear();
  if(Array.isArray(saved?.hidden))for(const key of saved.hidden)if(modelOptions.has(key))hiddenModels.add(key);
  redrawDistribution();
}
function redrawDistribution(){
  $('#trend-metric').value=$('#day-metric').value=distributionMetric;
  if(trendByModel)drawActivity();
  else if($('#activity-dialog').open&&activityView==='models')showActivityDay(activitySelected,activitySelectedHour,activityView);
}
function openDistributionPicker(id){
  const dialog=$('#distribution-picker'),options=$('#distribution-options'),query=$('#distribution-query');
  const trend=id==='trend',cost=distributionMetric==='cost';
  const models=[...distributionOptions[id].values()].sort((a,b)=>a.name.localeCompare(b.name));
  $('#distribution-scope').textContent=trend?`当前趋势 · ${cost?'已知费用':'Token'} 占比`:$('#activity-dialog-title').textContent;
  options.innerHTML=models.map((m,i)=>{
    const swatch=m.color?`<i style="background:${m.color}" aria-hidden="true"></i>`:'';
    const value=cost?costLabel(m.value,m.missing):nf(m.value)+' Token';
    const share=m.share||(cost&&m.missing?'缺价':'—');
    const info=trend&&!hiddenModels.has(m.key)?`<small title="${value}">${m.grouped?'其他模型 · ':''}${share}</small>`:'';
    return `<label><input type="checkbox" aria-label="${esc(m.name)}" value="${i}" ${hiddenModels.has(m.key)?'':'checked'}>${swatch}<span>${esc(m.name)}</span>${info}</label>`;
  }).join('');
  const inputs=[...options.querySelectorAll('input')];
  const count=()=>{
    $('#distribution-count').textContent=inputs.some(el=>!el.parentElement.hidden)?
      `显示 ${inputs.filter(el=>el.checked).length} / ${models.length} 个模型`:'没有匹配的模型';
  };
  query.value='';count();
  query.oninput=()=>{
    const q=query.value.trim().toLowerCase();
    inputs.forEach((el,i)=>el.parentElement.hidden=!models[i].key.includes(q));
    count();
  };
  options.onchange=count;
  $('#distribution-all').onclick=()=>{inputs.forEach(el=>el.checked=true);query.value='';query.oninput();count();};
  $('#distribution-done').onclick=()=>{
    inputs.forEach((el,i)=>{
      const key=models[i].key;
      if(el.checked)hiddenModels.delete(key);else hiddenModels.add(key);
    });
    dialog.close();updateDistribution();
  };
  dialog.showModal();options.scrollTop=0;query.focus();
}
for(const id of ['trend','day']){
  $('#'+id+'-metric').onchange=event=>{distributionMetric=event.target.value;updateDistribution();};
  $('#'+id+'-visible').onclick=()=>openDistributionPicker(id);
}
document.querySelectorAll('#trend-view button').forEach(button=>button.onclick=()=>{
  trendByModel=button.dataset.view==='models';
  document.querySelectorAll('#trend-view button').forEach(b=>b.setAttribute('aria-pressed',String(b===button)));
  $('#trend-key').hidden=trendByModel;
  $('#trend-model-tools').hidden=!trendByModel;
  drawActivity();
});
document.querySelectorAll('#activity-view button').forEach(button=>button.onclick=()=>{
  showActivityDay(activitySelected,activitySelectedHour,button.dataset.view);
});
