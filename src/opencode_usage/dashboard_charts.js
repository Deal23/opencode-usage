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
/* include:model_trends */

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
  const colors=distributionColors;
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
let activityLeft=60, activityWidth=725,activityCanvas=850;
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
  let svg=`<svg viewBox="0 0 690 ${height}" role="group" aria-label="${calendarYear} 年每日 token 热力图"><defs><linearGradient id="calendar-scale"><stop offset="0%" stop-color="var(--calendar)"/><stop offset="100%" stop-color="var(--heat)"/></linearGradient></defs>`;
  ['周一','周二','周三','周四','周五','周六','周日'].forEach((label,i)=>svg+=`<text x="0" y="${top+i*rowHeight+14}" style="font-size:10px">${label}</text>`);
  for(let t=begin;t<end;t+=dayMs) {
    const date=new Date(t), index=Math.round((t-begin)/dayMs), key=date.toISOString().slice(0,10), value=byDate.get(key)||{total:0,cost:0};
    const x=left+Math.floor((start+index)/7)*cell, y=top+(start+index)%7*rowHeight, inRange=(!from||key>=from)&&(!to||key<=to);
    if(date.getUTCDate()===1) svg+=`<text x="${x}" y="14" style="font-size:10px">${date.getUTCMonth()+1}月</text>`;
    const alpha=max && value.total ? .2+.75*value.total/max : 0;
    svg+=`<rect x="${x}" y="${y}" width="10" height="17" rx="2" fill="${inRange?'var(--calendar)':'var(--soft)'}"/>`;
    if(inRange) svg+=`<rect x="${x}" y="${y}" width="10" height="17" rx="2" fill="var(--heat)" fill-opacity="${alpha}" data-day="${key}" role="button" tabindex="${key===calendarFocus?0:-1}" aria-label="${key}，${compactToken(value.total)} token，查看会话"><title>${key}：${compactToken(value.total)} token，${costLabel(value.cost,value.missing)} · 点击查看会话</title></rect>`;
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
  showActivityDay(target.dataset.day,null,'sessions'); if(!$('#activity-dialog').open) $('#activity-dialog').showModal();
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
  hideTrendTip();
  trendTips.length=0;
  const daily = DATA.daily;
  const costBars=trendByModel&&distributionMetric==='cost';
  $('#trend-status').hidden=true;
  $('#trend-status').innerHTML='';
  if(!daily.length&&trendByModel)setDistributionScope('trend',[]);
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
  for(let t=start;t<=end;t+=86400000) {
    const date=new Date(t).toISOString().slice(0,10);
    days.push(trendByModel?modelPeriod(date):byDate.get(date)||{date,total:0,cost:0});
  }
  const sumTokens=days.reduce((s,d)=>s+d.total,0), sumMissing=days.reduce((s,d)=>s+(d.missing||0),0);
  const peakKey=costBars?'cost':'total',peakTitle=costBars?'最高花费日':'最高用量日';
  const peakDay=days.reduce((best,d)=>d[peakKey]>best[peakKey]?d:best,days[0]);
  const action=trendByModel?'查看模型分布':'查看会话';
  const amount=n=>'¥'+(n>=100000?compactToken(n):n.toFixed(2));
  const peakEmpty=costBars?(sumMissing?'缺价':'¥0.00'):'无用量';
  let peakStat=`<span>${peakTitle}</span><strong>${peakEmpty}</strong>`;
  if(peakDay[peakKey]>0) {
    const value=costBars?costLabel(peakDay.cost,peakDay.missing):compactToken(peakDay.total);
    peakStat=`<span>${peakTitle} <time>${peakDay.date.replaceAll('-','/')}</time></span><strong><button type="button" class="detail-link" data-day="${peakDay.date}" aria-controls="activity-dialog" aria-haspopup="dialog" aria-label="${peakTitle} ${peakDay.date.replaceAll('-','/')} · ${value}${costBars?'':' token'}，${action}" title="${value}">${costBars?amount(peakDay.cost):value}</button></strong>`;
  }
  $('#activity-stats').innerHTML=`
    <div class="activity-stat"><span title="含无用量日期">日均 Token</span><strong>${compactToken(Math.round(sumTokens/days.length))}</strong></div>
    <div class="activity-stat"><span>总 Token 用量</span><strong>${compactToken(sumTokens)}</strong></div>
    <div class="activity-stat">${peakStat}</div>`;
  const firstDate=days[0].date, lastDate=days[days.length-1].date;
  const w=trendCanvasWidth(),displayWidth=activityChart.clientWidth||w,h=w<540?220:260,R=65,T=trendChartTop(w,displayWidth),B=38;
  const axisTitleY=T-10*w/Math.max(1,displayWidth);
  const nice = n => {if(!n)return 1; const p=10**Math.floor(Math.log10(n/4)), v=n/4;return [1,2,5,10].map(x=>x*p).find(x=>x>=v)};
  let chartDays=days;
  if(hourSpan) {
    chartDays=Array.from({length:hourSpan},(_,i)=>{
      const index=hourOffset+i, date=new Date(start+Math.floor(index/24)*dayMs).toISOString().slice(0,10), hour=((index%24)+24)%24;
      return trendByModel?modelPeriod(date,hour):{date,hour,total:0,cost:0,missing:0};
    });
    if(!trendByModel){
      const hourly=new Map(chartDays.map(d=>[d.date+'/'+d.hour,d]));
      DATA.rows.forEach(r=>{const d=hourly.get(r.d+'/'+r.h);if(d){d.total+=r.tot;d.cost+=r.cost;d.missing+=r.cost_missing?1:0;}});
    }
  }
  const maxTokens=Math.max(0,...chartDays.map(d=>d.total)), maxCost=Math.max(0,...chartDays.map(d=>d.cost));
  const maxMain=costBars?maxCost:maxTokens;
  const step=nice(maxMain), ceil=Math.ceil(maxMain/step)*step||step*4;
  const costStep=nice(maxCost), costCeil=Math.ceil(maxCost/costStep)*costStep||costStep*4;
  const money=n=>n.toFixed(2);
  const axisLabel=costBars?n=>'¥'+Number(n.toPrecision(4)):compactToken;
  // Reserve both axes in either mode so dates and pointer targets stay aligned.
  const L=w<540?68:84, pw=w-L-R, ph=h-T-B;
  activityLeft=L;activityWidth=pw;activityCanvas=w;
  const plotTitle=trendByModel?`${hourSpan?'每小时':'每日'}模型分布 · ${costBars?'参考费用':'Token'}`:'每日 token 与花费';
  $('#activity-chart').setAttribute('aria-label',`${plotTitle}，左右方向键移动`);
  const knownOnly=costBars&&chartDays.some(d=>d.missing);
  const unit=costBars?'人民币':'token';
  const firstTick=chartDays[0].date,lastTick=chartDays[chartDays.length-1].date;
  const tickDate=date=>w<420&&firstTick!==lastTick?shortDate(date):date;
  const range=hourSpan?tickDate(firstTick)+(firstTick===lastTick?'':' 至 '+tickDate(lastTick)):'';
  const chartNote=[range,knownOnly?'仅已知费用':''].filter(Boolean).join(' · ');
  let svg=`<svg viewBox="0 0 ${w} ${h}" role="group" aria-label="${plotTitle}">`;
  svg+=`<text class="trend-axis-title" x="${L-8}" y="${axisTitleY}" text-anchor="end">${unit}</text>`;
  if(!trendByModel){
    svg+=`<text class="trend-axis-title" x="${w-R+8}" y="${axisTitleY}">人民币</text>`;
    if(chartNote)svg+=`<text class="trend-axis-note" x="${w-R-8}" y="${axisTitleY}" text-anchor="end">${chartNote}</text>`;
  }else if(chartNote)svg+=`<text class="trend-axis-note" x="${w-8}" y="${axisTitleY}" text-anchor="end">${chartNote}</text>`;
  for(let n=0;n<=ceil+step/100;n+=step) {const y=T+ph-n/ceil*ph;svg+=`<line x1="${L}" y1="${y}" x2="${w-R}" y2="${y}" stroke="var(--grid)"/><text class="trend-axis-tick" x="${L-8}" y="${y+4}" text-anchor="end">${axisLabel(n)}</text>`;}
  if(!trendByModel)for(let n=0;n<=costCeil+costStep/100;n+=costStep) {const y=T+ph-n/costCeil*ph;svg+=`<text class="trend-axis-tick" x="${w-R+8}" y="${y+4}">¥${money(n)}</text>`;}
  const slot=pw/chartDays.length,bw=Math.min(slot,Math.max(.5,slot*.7)), label=d=>d.hour===undefined?d.date:`${d.date} ${String(d.hour).padStart(2,'0')}:00–${String(d.hour+1).padStart(2,'0')}:00`;
  const selectedIndex=chartDays.findIndex(d=>d.date===activitySelected&&(d.hour===undefined||d.hour===activitySelectedHour)),chartFocus=selectedIndex>=0?selectedIndex:0;
  const distribution=trendByModel?stackSeries(chartDays):null;
  const series=distribution?.series;
  if(distribution)svg+=trendLegendSvg(distribution.legend,w,L,R,displayWidth);
  else svg+=trendOverviewLegendSvg(w,L,R,displayWidth,axisTitleY);
  let targets='';
  chartDays.forEach((d,i)=>{
    const x=L+i*slot+(slot-bw)/2,bh=d.total/ceil*ph;
    const period=label(d),description=`${compactToken(d.total)} token，${costLabel(d.cost,d.missing)}`;
    let summary='',tip='';
    if(series){
      const bar=stackedBar(d,series,x,bw,T+ph,ph/ceil);
      svg+=bar.svg;
      summary=bar.parts.map(m=>`\n${esc(m.name)}：${m.label} · ${m.share}`).join('');
      trendTips.push({period,description,parts:bar.parts});
      tip=` data-tip="${i}"`;
    }else if(d.total)svg+=`<rect x="${x}" y="${T+ph-bh}" width="${bw}" height="${bh}" fill="var(--bar)"/>`;
    const title=series?'':`<title>${period}：${description} · 点击${action}</title>`;
    targets+=`<rect x="${L+i*slot}" y="${T}" width="${slot}" height="${ph}" fill="transparent" data-day="${d.date}"${d.hour===undefined?'':` data-hour="${d.hour}"`}${tip} role="button" tabindex="${i===chartFocus?0:-1}" aria-label="${period}，${description}${summary}，${action}">${title}</rect>`;
  });
  if(!trendByModel&&maxCost)svg+=`<polyline fill="none" stroke="var(--cost-line)" stroke-width="2" points="${chartDays.map((d,i)=>`${L+(i+.5)*slot},${T+ph-d.cost/costCeil*ph}`).join(' ')}"/>`;
  svg+=targets;
  if(hourSpan){
    const tickStep=Math.max(1,Math.ceil(chartDays.length/Math.max(2,Math.floor(pw/92))));
    chartDays.forEach((d,k)=>{
      if(k%tickStep===0)svg+=`<text x="${Math.min(w-42,L+(k+.5)*slot)}" y="${h-10}" text-anchor="middle">${d.date.slice(5)} ${String(d.hour).padStart(2,'0')}:00</text>`;
    });
  }else dateTicks(days,Math.min(days.length<=7?7:5,Math.max(2,Math.floor(pw/48)))).forEach(k=>{
    svg+=`<text x="${L+(k+.5)*slot}" y="${h-10}" text-anchor="middle">${shortDate(days[k].date)}</text>`;
  });
  $('#activity-chart').innerHTML=svg+`<rect id="activity-selection" y="${T}" height="${ph}" fill="#4f5fdc" fill-opacity="0.2" stroke="#4f5fdc" visibility="hidden" pointer-events="none"/></svg>`;
  if($('#activity-dialog').open) {if(heatmapView==='calendar' || (activitySelected>=firstDate && activitySelected<=lastDate) || (hourSpan && chartDays.some(d=>d.date===activitySelected))) showActivityDay(activitySelected,activitySelectedHour,activityView); else $('#activity-dialog').close();}
  if(heatmapView==='calendar') {drawCalendar(daily);return;}
  $('#activity-summary').textContent='';
  const globalTokens=daily.reduce((sum,d)=>sum+d.total,0);
  renderActivityInsights(daily,totalDays,globalTokens,DATA.rows);
  const matrix=Array.from({length:7},()=>Array(24).fill(0));
  DATA.activity_hours.forEach(r=>{matrix[r.weekday][r.hour]+=r.total;});
  const max=Math.max(0,...matrix.flat()), hw=850,hh=260, ml=55,mr=20,mt=20,mb=80,cw=(hw-ml-mr)/24,ch=(hh-mt-mb)/7;
  const compact=compactToken;
  let heat=`<svg viewBox="0 0 ${hw} ${hh}" role="img" aria-label="按星期和小时统计的 token 热力图"><defs><linearGradient id="heat-scale"><stop offset="0%" stop-color="var(--card)"/><stop offset="100%" stop-color="var(--heat)"/></linearGradient></defs>`;
  const week=['周一','周二','周三','周四','周五','周六','周日'];
  matrix.forEach((row,y)=>{heat+=`<text x="${ml-8}" y="${mt+(y+.65)*ch}" text-anchor="end">${week[y]}</text>`;row.forEach((value,x)=>{const alpha=max ? 0.91*value/max : 0;heat+=`<rect x="${ml+x*cw+1}" y="${mt+y*ch+1}" width="${cw-2}" height="${ch-2}" rx="3" fill="var(--card)" stroke="var(--grid)"/><rect x="${ml+x*cw+1}" y="${mt+y*ch+1}" width="${cw-2}" height="${ch-2}" rx="3" fill="var(--heat)" fill-opacity="${alpha}"><title>${week[y]} ${x}:00 — ${compact(value)} token</title></rect>`;});});
  for(let x=0;x<24;x++) heat+=`<text x="${ml+(x+.5)*cw}" y="${mt+7*ch+18}" text-anchor="middle">${x}</text>`;
  const scaleX=ml, scaleY=hh-37, scaleW=hw-ml-mr;
  heat+=`<text x="${scaleX}" y="${scaleY-8}">累计 token</text><rect x="${scaleX}" y="${scaleY}" width="${scaleW}" height="10" rx="5" fill="url(#heat-scale)"/><text x="${scaleX}" y="${scaleY+26}">0</text><text x="${scaleX+scaleW/2}" y="${scaleY+26}" text-anchor="middle">${compact(max/2)}</text><text x="${scaleX+scaleW}" y="${scaleY+26}" text-anchor="end">${compact(max)}</text>`;
  $('#activity-heatmap').innerHTML=heat+'</svg>';
}
const inActivityPeriod=(row,date,hour)=>row.d===date && (hour==null || row.h===hour);
function showActivityDay(date,hour=null,view=trendByModel?'models':'sessions') {
  hideTrendTip();
  activitySelected=date;activitySelectedHour=hour;activityView=view;
  const detail=$('#activity-day-detail'),scope=hour===null?'当日':'该小时';
  const period=hour===null?'':` ${String(hour).padStart(2,'0')}:00–${String(hour+1).padStart(2,'0')}:00`;
  $('#activity-dialog-title').textContent=date+period;
  document.querySelectorAll('#activity-view button').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.view===view)));
  $('#day-model-tools').hidden=view!=='models';
  detail.onclick=null;
  function totals(day){
    const prefix=view==='models'&&day.available.size>day.models.size?'可见模型':scope;
    return `<div class="activity-stats"><div class="activity-stat"><span>${prefix}总用量</span><strong>${compactToken(day.total)} Token</strong></div><div class="activity-stat"><span>${prefix}总参考花费</span><strong>${costLabel(day.cost,day.missing)}</strong>${day.missing?`<span>${nf(day.missing)} 条缺价，仅已知部分</span>`:''}</div></div>`;
  }
  if(view==='models'){
    const day=modelPeriod(date,hour);
    setDistributionScope('day',[day]);
    detail.innerHTML=totals(day);
    renderDayModels(detail,day);
    return;
  }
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
  detail.innerHTML=totals(daily)+(rows.length?`<div class="scroll" tabindex="0" role="region" aria-label="会话消耗列表"><table><thead><tr><th class="l">会话</th><th>消息数</th><th>Token</th><th>参考花费</th><th class="l">模型占比</th></tr></thead><tbody>${rows.map((s,i)=>`<tr><td class="l"><button type="button" class="detail-link" data-session="${i}" title="${esc(s.id)}" aria-controls="message-details">${esc(s.title)}</button></td><td>${nf(s.messages)}</td><td>${compactToken(s.total)}</td><td>${costLabel(s.cost,s.missing)}${s.missing?'（'+s.missing+' 条缺价）':''}</td><td class="l">${[...s.models].sort((a,b)=>b[1].total-a[1].total).map(([name,value])=>`${esc(name)} · 用量 ${s.total?(value.total/s.total*100).toFixed(1):'0.0'}% · 花费 ${value.missing?costLabel(value.cost,value.missing):(s.cost?(value.cost/s.cost*100).toFixed(1)+'%':'—')}`).join('<br>')}</td></tr>`).join('')}</tbody></table></div>`:`<p class="note">${hour===null?'当天':'该小时'}没有匹配的会话用量。</p>`);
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
activityChart.onpointerover=showTrendTip;
activityChart.onpointerleave=hideTrendTip;
activityChart.addEventListener('focusin',showTrendTip);
activityChart.addEventListener('focusout',hideTrendTip);
document.addEventListener('keydown',event=>{if(event.key==='Escape')hideTrendTip();});
if(typeof window!=='undefined'){
  window.addEventListener('scroll',hideTrendTip,true);
  window.addEventListener('resize',hideTrendTip);
}
function trendCanvasWidth(){
  const width=activityChart.clientWidth;
  return width&&width<540?Math.max(320,width):850;
}
if(typeof ResizeObserver!=='undefined'){
  new ResizeObserver(()=>{
    if(activityChart.clientWidth&&trendCanvasWidth()!==activityCanvas&&DATA.daily.length)scheduleActivityDraw();
  }).observe(activityChart);
}
let activityDrag=null;
function clearActivityPreset() {document.querySelectorAll('#activity-controls button').forEach(button=>button.setAttribute('aria-pressed','false'));}
function chartX(event) {
  const svg=activityChart.querySelector('svg'), rect=svg.getBoundingClientRect();
  return Math.max(0,Math.min(1,((event.clientX-rect.left)*activityCanvas/rect.width-activityLeft)/activityWidth));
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
  hideTrendTip();
  if(event.button!==0 || !DATA.daily.length || !event.target.closest('svg') || event.target.closest('.trend-legend')) return;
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
