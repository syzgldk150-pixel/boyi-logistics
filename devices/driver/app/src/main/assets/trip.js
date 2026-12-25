'use strict';
const hasPlanner=()=>state.routeProtocol===1&&!local();
const stationPoint=()=>state.routeSettings?.station;
const returningToStation=()=>trip().back&&!heldTickets().length;
function stationForTrip() {
  if(!returningToStation())return null;
  const station=stationPoint();
  if(!point(station||{})) throw Error('请联系办公室在派送设置中标定回站入口');
  return {lng:station.lng,lat:station.lat};
}
function tripBody(groups) {
  return {stops:groups.map(g=>({lng:g[0].lng,lat:g[0].lat,
    orders:g.map(({no,version})=>({no,version}))})),returnToStation:returningToStation(),station:stationForTrip()};
}
function cancelTripJob() {
  const job=tripJob;
  tripJob=null;
  if(job?.stop) job.stop();
}
function phoneOrigin(job) {
  return new Promise((resolve,reject)=>{
    const id=++seq;
    const finish=position=>{
      clearTimeout(timer);
      job.stop=job.located=null;
      if(position?.error)reject(Error(position.error));
      else if(!point(position||{})||position.coordsys!=='gps')reject(Error('未获取当前位置，请到室外重试'));
      else resolve({lng:position.lng,lat:position.lat,coordsys:'gps'});
    };
    job.id=id;job.located=finish;
    job.stop=()=>{
      window.Driver?.cancelLocation?.(id);
      finish({error:'定位已取消'});
    };
    const timer=setTimeout(()=>{
      window.Driver?.cancelLocation?.(id);
      finish({error:'定位超时，请到室外重试或按当前顺序导航'});
    },25000);
    if(!window.Driver?.locate)finish({error:'请升级安卓 APP 后使用当前位置'});
    else Driver.locate(id);
  });
}
window.onDriverLocation=(id,result)=>{
  if(tripJob?.id===id)tripJob.located?.(result);
};
function stopSignature(group) {
  const r=group[0];
  return JSON.stringify([stopAddress(r),r.lng,r.lat,group.map(routeMember).sort()]);
}
const stationKey=s=>s?[s.lng,s.lat].join():null;
function travelTotals(groups,estimate,station=returningToStation()?stationPoint():null) {
  if(!estimate||!groups.length||groups.length!==estimate.keys.length||
      estimate.station!==stationKey(station))return null;
  const ids=groups.map(g=>estimate.keys.indexOf(stopSignature(g))+1);
  if(ids.includes(0)||new Set(ids).size!==ids.length)return null;
  if(station)ids.push(groups.length+1);
  let distance=0,duration=0,prev=0;
  for(const dest of ids) {
    const meters=estimate.distances[prev][dest],seconds=estimate.durations[prev][dest];
    if(![meters,seconds].every(v=>Number.isSafeInteger(v)&&v>=0))return null;
    distance+=meters;duration+=seconds;prev=dest;
  }
  return {distance,duration};
}
function progressText(text,done=0,total=1) {
  $('#tripProgress').textContent=text;
  const bar=$('#tripBar');
  bar.max=total;bar.value=done;
}
function startPlanning(groups) {
  if(!hasPlanner())throw Error('请先升级派送后台并同步清单');
  if(!groups.length||groups.length>100)throw Error('每趟可规划 1 至 100 个地址，请调整选单');
  if(!requireLocated(groups,'smart'))return;
  const job={view:routeView,body:tripBody(groups),session:loginGeneration};
  runPlanning(job,'智能规划',()=>calculateTrip(job,groups));
}
function assertPlanning(job) {
  if(tripJob!==job||!sheet.open||!$('#tripProgress')||locked||job.session!==loginGeneration)
    throw Error('派送清单已变化，请重新规划');
}
function runPlanning(job,title,calculate) {
  tripJob=job;
  modal(title,`<p id="tripProgress" role="status">正在获取当前位置…</p><progress id="tripBar"></progress>
    <p class="minor">仅本次规划使用手机位置，不会持续定位。请留在本页。</p>
    ${btn('cancelPlan','取消规划','wide')}`);
  $('#sheet [data-act="close"]').hidden=true;
  calculate().catch(e=>{
    if(tripJob!==job)return;
    tripJob=null;sheet.close();render();
    flash(e.message||'规划失败，请重试',true);
  });
}
async function calculateTrip(job,groups) {
  const assertCurrent=()=>{
    assertPlanning(job);
    if(JSON.stringify(tripBody(currentStops(job.view)))!==JSON.stringify(job.body))
      throw Error('派送清单已变化，请重新规划');
  };
  const origin=await phoneOrigin(job);
  const {sorted,estimate}=await roadOrder(job.body,groups,origin,assertCurrent);
  assertCurrent();
  saveRoutePlan(sorted,'smart',true);
  changeTrip({pick:trip().pick||tripKeys(groups),estimate,run:null});
  tripJob=null;sheet.close();go('route');
  flash('整趟路线已排好，可手动调整顺序');
}
// Both lists use the same directed road matrix and independently verify the server's totals.
async function roadOrder(body,groups,origin,assertCurrent) {
  const requestBody={...body,origin};
  const n=groups.length,size=1+n+Number(body.returnToStation);
  const matrix=()=>Array.from({length:size},()=>Array(size).fill(null));
  const distances=matrix(),durations=matrix();
  for(let i=0;i<size;i++)distances[i][i]=durations[i][i]=0;
  for(let dest=1;dest<size;dest++) {
    assertCurrent();
    progressText(`正在查询驾车路线 · ${dest} / ${size-1}`,dest-1,size-1);
    let column;
    for(let attempt=0;attempt<2;attempt++) {
      try {
        column=await request('route',{...requestBody,step:'column',dest});
        break;
      } catch(e) {
        if(attempt||e.code!=='ROUTE_TRANSIENT')throw e;
        assertCurrent();
        progressText(`网络不稳，正在重试第 ${dest} 个点…`,dest-1,size-1);
        await new Promise(resolve=>setTimeout(resolve,1200));
        assertCurrent();
      }
    }
    assertCurrent();
    if(column.dest!==dest||![column.distances,column.durations].every(v=>Array.isArray(v)&&v.length===size))
      throw Error('高德距离数据不完整，请重新规划');
    if(column.ticket)requestBody.ticket=column.ticket;
    for(let from=0;from<size;from++) {
      const m=column.distances[from],s=column.durations[from];
      if(from<=n&&!(from===0&&dest>n)&&(![m,s].every(v=>Number.isSafeInteger(v)&&v>=0)||
        (from===dest&&(m||s)))) throw Error('有路段无法计算，请核对站点');
      distances[from][dest]=m;durations[from][dest]=s;
    }
  }
  progressText('正在比较派送顺序…',1);
  const answer=await request('route',{...requestBody,step:'plan',distances,durations});
  assertCurrent();
  const ids=answer.order;
  if(!Array.isArray(ids)||ids.length!==n||new Set(ids).size!==n||
    ids.some(k=>!Number.isInteger(k)||k<1||k>n))throw Error('规划结果不完整，路线未变更');
  const sorted=ids.map(k=>groups[k-1]);
  const estimate={keys:groups.map(stopSignature),station:stationKey(body.station),distances,durations};
  const totals=travelTotals(sorted,estimate,body.station);
  if(!totals||totals.distance!==answer.distance||totals.duration!==answer.duration)
    throw Error('规划里程或时间核对失败，路线未变更');
  return {sorted,estimate};
}
// The old API supplies no capacity. Use only the explicitly labelled manual mode there.
const manualNavigation=()=>!local()&&state.routeProtocol==null&&!!window.Driver?.openRoute;
const configuredLimit=()=>manualNavigation()?6:state.routeSettings?.capacity;
function segmentLimit() {
  const limit=configuredLimit();
  if(!Number.isInteger(limit)||limit<1||limit>50)throw Error('请联系办公室核对高德每段站数');
  return Math.min(limit,trip().limit||limit);
}
function segmentOf(groups) {
  const limit=segmentLimit();
  const keys=groups.map(group=>group.map(routeMember));
  const saved=trip().run;
  const slots=keys.map(g=>saved?.slots.findIndex(s=>g.some(k=>s.includes(k)))??-1);
  const same=!!saved&&slots.every((k,i)=>k>=0&&(!i||slots[i-1]<k));
  const first=same?(slots[0]??saved.slots.length):0;
  const run=same&&saved.capacity===limit&&first>=(saved.offset||0)?saved:
    {slots:same?saved.slots:keys,capacity:limit,launched:-1,offset:first};
  const part=Math.floor((first-(run.offset||0))/limit);
  const beyond=(run.offset||0)+(part+1)*limit;
  const points=[];
  for(let i=0;i<groups.length;i++) {
    const index=same?slots[i]:i;
    if(index>=beyond)break;
    const {lng,lat}=groups[i][0];
    points.push({lng,lat,stopNumber:index+1});
  }
  const last=points[points.length-1]?.stopNumber;
  const range=points.length>1?`第 ${first+1}–${last} 站`:points.length?`第 ${first+1} 站`:'';
  const returning=returningToStation()&&(!groups.length||run.slots.length<beyond);
  if(returning)points.push({...stationForTrip(),depot:true});
  const label=!groups.length?'返回网点':run.launched===part?'继续本段':
    run.launched>=0?'继续下一段':points.length===1?'高德导航':'高德多点导航';
  return {run,points,part,label,range:range+(returning&&range?' · 含回站':'')};
}
async function navigateTrip(groups) {
  if(!window.Driver?.openRoute||(!hasPlanner()&&!manualNavigation()))throw Error('请先升级 APP 和派送后台');
  if(manualNavigation()&&trip().back)throw Error('回站导航需升级派送后台');
  if(!groups.length&&!returningToStation())throw Error('请先选择本趟货物');
  if(groups.length>100)throw Error('每趟最多 100 个地址，请调整选单');
  if(!requireLocated(groups,'navigateTrip'))return;
  const view=routeView,segment=segmentOf(groups);
  if(manualNavigation()) {
    // Old servers know the authenticated delivery list. Always re-read it before exporting points.
    const fresh=await request('list');
    update(fresh);
    if(!manualNavigation())throw Error('派送后台已升级，请重新查看路线');
  } else {
    const body=tripBody(groups);
    const result=await request('route',{...body,step:'check'});
    const settings=result.routeSettings;
    if(!result.ok||settings?.capacity!==state.routeSettings.capacity||
       (body.returnToStation&&(settings.station?.lng!==body.station.lng||settings.station?.lat!==body.station.lat)))
      throw Error('站点或派送设置已变化，请同步后再导航');
  }
  const checked=currentStops(view);
  if(JSON.stringify(segmentOf(checked).points)!==JSON.stringify(segment.points))
    throw Error('站点或派送设置已变化，请同步后再导航');
  if(document.hidden)throw Error('请回到路线页面再打开高德');
  const failure=Driver.openRoute(JSON.stringify(segment.points));
  if(failure!=='')throw Error(failure||'高德打开失败，请检查地图应用');
  changeTrip({run:{...segment.run,launched:segment.part},pick:trip().pick||tripKeys(groups)});
  if(groups.length&&road?.kind==='preview')saveRoutePlan(groups,'started');
  render();
}
function tripPanel(groups,mode) {
  const {estimate,run,pick}=trip();
  const held=heldTickets(),back=returningToStation();
  const total=routeReady().length,tickets=groups.flat().length;
  const more=total-selectedTickets().length;
  const later=own().filter(laterPhoto).length;
  const delay=later?btn('details','待补拍 '+later+' 票','wide notice-action','camera','check'):'';
  if(!total&&!back)return delay;
  const panel=`<div class="row trip-summary"><div><strong>${groups.length} 站 · ${tickets} 票</strong>
      <p>${more?`另有 ${more} 票未选`:tickets?'本趟待送':held.length?'请核对暂未排入的货物':'本趟已送完'}</p></div>
      ${total?btn('chooseTrip',pick?'调整选单':'选择本趟','trip-select','check-square'):''}</div>`;
  let tools='';
  const manual=manualNavigation();
  if((hasPlanner()||manual)&&(groups.length||back)) {
    const valid=point(stationPoint()||{});
    const returning=held.length?'<p class="minor">尚有货物未排入，暂不导航回站。</p>':`<button class="trip-return" type="button" data-act="toggleBack" role="switch" aria-checked="${back}">
      送完返回网点<span>${back?'已开':'已关'}</span></button>`;
    const totals=hasPlanner()&&travelTotals(groups,estimate);
    const info=totals?`<div class="trip-totals"><strong>${(totals.distance/1000).toFixed(1)} 公里</strong>
      <span>约 ${Math.ceil(totals.duration/60)} 分钟</span></div><p class="minor">从规划时的位置出发${back?'，含回站':''}，仅计驾驶时间。</p>`:
      `<p class="minor">${esc(mode)}。${groups.length?'里程与时间待计算。':''}</p>`;
    const needsPlan=groups.length&&!manual&&!totals&&!run;
    const plan=groups.length&&!manual?
      btn('smart',needsPlan?'智能规划':'重新规划',needsPlan?'brandBtn':'','compass','',back&&!valid):'';
    let nav;
    try {
      const seg=segmentOf(groups);
      nav=`${groups.length>1?`<div class="row trip-part"><span>${esc(seg.range)}</span>
        ${btn('reduceTrip','每段 '+segmentLimit()+' 点','link quiet','chevron-down')}</div>`:''}
        <div class="trip-actions">${plan}
          ${btn('navigateTrip',seg.label,needsPlan?'trip-go':'trip-go brandBtn','navigation')}</div>
        ${seg.points.length>1?`<p class="minor trip-verify">请在高德核对 ${seg.points.length} 个点及顺序，漏点时可调小每段点数。</p>`:''}`;
    } catch(e){nav=`<div class="trip-actions">${plan}</div><p class="warning">${esc(e.message)}</p>`;}
    tools=manual?
      `<p class="minor">${esc(mode)}。按当前顺序导航，智能规划和回站需升级后台。</p>`+nav:
      (groups.length?returning+info:'')+nav+(!groups.length?btn('endTrip','结束本趟','link wide'):'');
  } else if(groups.length) {
    const limit=roadLimit(groups);
    tools=`<p class="minor">${esc(mode)}。</p>`+
      (local()?'<p class="minor">练习模式可选单、手动调序和标记待补拍。智能规划和多点导航需登录。</p>':
        `<p class="warning">智能规划和多点导航需升级派送后台。</p>`+
        (limit?'':btn('road','从第一站起按道路距离排序','wide route-road','navigation')));
  }
  return `<section class="card trip-box">${panel}${tools}</section>`+delay;
}
function changeCapacity() {
  const capacity=configuredLimit();
  const options=Array.from({length:capacity},(_,i)=>capacity-i);
  modal('每段导航点数',`<p>高德显示不全时，可减少每段点数。返回网点占一个点，已送进度会保留。</p>
    <div class="trip-limits">${options.map(n=>btn('setLimit',n===1?'单站':n+' 点',n===segmentLimit()?'primary':'','',n)).join('')}</div>`);
}
async function tripAction(action,id) {
  switch(action) {
    case 'chooseTrip':return chooseTrip();
    case 'pickTrip':return saveChoices();
    case 'later':case 'markLater':return postponeStop(id,action==='markLater');
    case 'undoLater':return undoLater(find(id));
    case 'cancelPlan':cancelTripJob();sheet.close();render();return;
    case 'reduceTrip':return changeCapacity();
    case 'setLimit':
      if(!Number.isInteger(+id)||+id<1||+id>configuredLimit())throw Error('请检查每段站数');
      changeTrip({limit:+id===configuredLimit()?null:+id});
      sheet.close();render();return;
    case 'toggleBack':
      if(heldTickets().length)throw Error('请先核对暂未排入的货物');
      if(!trip().back&&!point(stationPoint()||{}))throw Error('请联系办公室在派送设置中标定回站入口');
      changeTrip({back:!trip().back,estimate:null,run:null});
      render();return;
    case 'restoreStops':
      changeTrip({held:[],estimate:null,run:null});go('route');return;
    case 'endTrip':
      if(currentStops(routeView).length)throw Error('本趟还有待送站点');
      changeTrip({back:false,run:null,estimate:null,limit:null});render();return;
    case 'skipMissing':{
      const groups=currentStops(routeView);
      const missing=groups.filter(([r])=>!point(r));
      if(!missing.length||missing.length===groups.length||!['smart','navigateTrip'].includes(id))
        throw Error('站点已变更，请重新核对');
      changeTrip({held:[...trip().held,...tripKeys(missing)],pick:trip().pick||tripKeys(groups),estimate:null,run:null});
      sheet.close();render();return tripAction(id);
    }
    case 'smart':return startPlanning(currentStops(routeView));
    case 'navigateTrip':return navigateTrip(currentStops(routeView));
  }
}
sheet.addEventListener('close',()=>{
  if(!sheet.open) {
    cancelTripJob();picking=null;
  }
});
sheet.addEventListener('change',e=>{
  if(picking&&e.target.matches('#tripAll,[data-group],[data-ticket]'))updateChoices(e.target);
});
