'use strict';
// Real driver preferences contain order numbers and addresses and share the account cache's vault.
const routeCache = () => local()?'practiceRoute22':'driverRoute22';
// Coordinates can be corrected mid-trip. They invalidate navigation, not the driver's order.
const routeMember = r => JSON.stringify([r.no,r.version,stopAddress(r)]);
const planKey = groups => JSON.stringify(groups.map(g=>g.map(r=>
  [r.no,r.version,r.address,r.lng,r.lat,r.conflictingPoint,r.sharedPoint,r.total,r.arrived])));
let routeView=null, deliveryView=null;
const deliveryStations=()=>markStopConflicts(groupStops(routeReady()));
function clearRoutePlan(keepEncrypted=false) {
  forgetTripView();
  road=routeView=deliveryView=null;
  order='';
  localStorage.removeItem('first');
  localStorage.removeItem('practiceRoute22');
  if(!keepEncrypted)localStorage.removeItem('driverRoute22');
}
function loadRoutePlan() {
  if (road?.profile===state.profile) return road;
  road=null;
  localStorage.removeItem('first');
  const saved=localStorage.getItem(routeCache());
  if (!saved) return null;
  try {
    const plan=JSON.parse(local()?saved:vault(saved,false));
    if (plan.profile===state.profile && Array.isArray(plan.keys)) {
      // 2.2 also stored longitude and latitude after the first three fields.
      plan.keys=plan.keys.map(key=>{
        const [no,version,address]=JSON.parse(key);
        return routeMember({no,version,address});
      });
      return road=plan;
    }
  } catch {
    flash('上次的路线顺序无法读取，请重新安排',true);
  }
  localStorage.removeItem(routeCache());
  return null;
}
function saveRoutePlan(groups,kind,explicit=false) {
  const keys=groups.flat().map(routeMember);
  if (road?.profile===state.profile && road.kind===kind && keys.length===road.keys.length &&
      keys.every((key,i)=>key===road.keys[i])) return;
  const next={profile:state.profile,kind,keys};
  const text=JSON.stringify(next);
  try {
    localStorage.setItem(routeCache(),local()?text:vault(text,true));
  } catch {
    // The home screen must remain usable if the device cannot persist an automatic suggestion.
    if (explicit) throw Error('路线未能保存，请检查手机存储空间');
    flash('路线仅在本次打开时有效，请检查手机存储空间',true);
  }
  road=next;
}
function route() {
  const groups=tripStops();
  const plan=loadRoutePlan();
  if (!groups.length) {
    if (plan) localStorage.removeItem(routeCache());
    road=null;
    return groups;
  }
  const ranks=new Map(plan?.keys.map((key,i)=>[key,i]));
  const rank=g=>g.reduce((best,r)=>Math.min(best,ranks.get(routeMember(r))??Infinity),Infinity);
  const sameTrip=groups.some(g=>Number.isFinite(rank(g)));
  let kind=sameTrip?plan.kind:'preview';
  // Recompute while loading the van. Once a stop is delivered (even offline or removed
  // from the next server list), keep the remaining trip instead of starting from row one.
  if (sameTrip && kind==='preview') {
    const present=new Set(state.rows.map(r=>r.no));
    if (own().some(r=>(delivered(r)||laterPhoto(r))&&ranks.has(routeMember(r))) ||
        plan.keys.some(key=>!present.has(JSON.parse(key)[0]))) kind='started';
  }
  if (kind!=='preview') groups.sort((a,b)=>rank(a)-rank(b));
  saveRoutePlan(groups,kind);
  return groups;
}
function routeSnapshot(groups) {
  return {profile:state.profile,tab,key:planKey(groups)};
}
function displayRoute() {
  const groups=route();
  routeView=routeSnapshot(groups);
  return groups;
}
function currentStops(view) {
  const message='站点已更新，请核对后重新操作';
  if (!view || locked || view.profile!==state.profile || view.tab!==tab) throw Error(message);
  const groups=route();
  if (view.key!==planKey(groups)) throw Error(message);
  return groups;
}
function roadLimit(groups) {
  if (groups.length<2) return '两站以上可按道路距离排序';
  if (groups.length>10) return '高德道路排序支持 2 至 10 站，当前可手动调序';
  if (groups.some(([r])=>!point(r))) return '有站点未定位，可查地址或手动调序';
  if (new Set(groups.map(([r])=>r.lng+','+r.lat)).size<groups.length) return '不同地址定位重合，请手动调序';
  return '';
}
function routeTicket(r) {
  const issue=r.problems?.length?tag('问题件 '+r.problems.length+' 条','warn'):'';
  return `<div class="delivery"><div class="row"><bdi>${esc(r.no)}</bdi>${issue}</div>
    ${stopTicket(r)}</div>`;
}
function laterButton(r) {
  return btn('later','本站已送，稍后拍照','wide trip-later-button','check-circle',r.no);
}
function onTripNumber(group,index) {
  const slot=trip().run?.slots.findIndex(row=>group.some(r=>row.includes(routeMember(r))));
  return slot>=0?slot+1:index+1;
}
function routeStation(group,index,total) {
  const r=group[0], located=point(r);
  const marker=index?ico('map-pin'):'<span class="next-stop">下一站</span>';
  return `<section class="card route-stop" data-stop="${esc(r.no)}"${index?'':' aria-current="step"'}>
    <div class="row"><h2>${marker} 第 ${onTripNumber(group,index)} 站 · ${group.length} 票</h2>
      ${btn('nav',located?'高德导航':hasAddress(r)?'查地址':'地址待核','link',located?'navigation':'search',r.no,!located&&!hasAddress(r))}</div>
    <div class="route-address">
      <h3>${esc(r.address||'地址待核')}</h3>
      ${total>1?`<div class="route-sort">${index?btn('first','先送这里','link','',r.no):''}
        ${btn('stopUp','上移','link','arrow-up',r.no,index===0)}
        ${btn('stopDown','下移','link','arrow-down',r.no,index===total-1)}</div>`:''}
    </div>
    ${located?'':`<p class="minor">${pointIssue(r)}，${hasAddress(r)?'请核对高德搜索结果':'请联系办公室核实地址'}</p>`}
    ${group.map(routeTicket).join('')}${laterButton(r)}</section>`;
}
function routes() {
  const groups=displayRoute();
  const waiting=own().filter(r=>!delivered(r)&&!toRetake(r)&&!canDeliver(r));
  const paused=waiting.length?`<section class="card route-paused">
    <div class="row"><h2>暂停派送 · ${waiting.length} 票</h2>${btn('details','查看已接单','link','chevron-right','all')}</div>
    ${waiting.map(r=>`<div class="row"><span>${esc(r.no)}<br>${esc(r.issue||'件数未齐或待核')}</span>
      ${btn('cargo','查看','link','',r.no)}</div>`).join('')}</section>`:'';
  const located=groups.filter(([r])=>point(r)).length;
  const mode=road?.kind==='smart'?'沿用上次规划的顺序':road?.kind==='manual'?'已按你的顺序安排':road?.kind==='amap'?'按上次高德驾车距离排序':
    road?.kind==='started'?'保留出发时的建议顺序':!located?'目前按清单顺序':
    located<groups.length?'按点位远近建议顺序，未定位站点排在后面':'按点位远近建议顺序';
  const tools=tripPanel(groups,mode);
  const list=heldPanel()+groups.map((g,i)=>routeStation(g,i,groups.length)).join('')+paused+
    (routeReady().length||waiting.length||trip().back||own().some(laterPhoto)?'':`<section class="card empty"><h2>暂无待送货物</h2>
      <p>${own().length?'点「送货」查看进度。':'接单后可以规划路线。'}</p></section>`);
  return tools&&list?taskPanes('<h1 class="task-heading">我的路线</h1>'+tools,list):title('我的路线')+tools+list;
}

async function routeAction(action,id) {
  const groups=currentStops(routeView);
  if (action==='nav') {
    // A card can belong to a later trip, or be a second ticket for one stop.
    const stations=tab==='home'?deliveryStations():groups;
    if(tab==='home'&&(deliveryView?.profile!==state.profile||deliveryView.key!==planKey(stations)))
      throw Error('站点已更新，请核对后重新操作');
    const station=stations.find(group=>group.some(r=>r.no===id))?.[0];
    if (!station) throw Error('站点已更新，请核对后重新操作');
    const opened=outside(amapUrl([station]));
    if (opened && point(station) && road?.kind==='preview' && groups.some(g=>g.some(r=>r.no===id))) saveRoutePlan(groups,'started');
    return opened;
  }
  if (action==='road') {
    const reason=roadLimit(groups);
    if (local()||reason) throw Error(reason||'请登录后使用高德道路排序');
    const ids=groups.map(([r])=>r.no),profile=state.profile,key=planKey(groups);
    const answer=await request('route',{ids});
    if (profile!==state.profile || locked || key!==planKey(route())) throw Error('货物已变更，请重新排序');
    const sorted=answer.ids;
    if (!Array.isArray(sorted)||sorted[0]!==ids[0]||sorted.length!==ids.length||
        new Set(sorted).size!==ids.length||!sorted.every(no=>ids.includes(no))) throw Error('规划结果不完整，路线未变更');
    saveRoutePlan(sorted.map(no=>groups[ids.indexOf(no)]),'amap',true);
    render();
    return;
  }
  const index=groups.findIndex(([r])=>r.no===id);
  const next=action==='first'?0:index+(action==='stopUp'?-1:1);
  if (index<0||next<0||next>=groups.length) throw Error('站点已变化，请刷新路线');
  groups.splice(next,0,...groups.splice(index,1));
  saveRoutePlan(groups,'manual',true);
  if(trip().run)changeTrip({run:null});
  render();
  document.querySelectorAll('.route-stop')[next]?.scrollIntoView({block:'start'});
  flash('已调到第 '+(next+1)+' 站');
}
