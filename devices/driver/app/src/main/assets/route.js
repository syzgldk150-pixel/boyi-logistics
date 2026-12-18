'use strict';
// Real driver preferences contain order numbers and addresses and share the account cache's vault.
const routeCache = () => local()?'practiceRoute22':'driverRoute22';
// Coordinates can be corrected mid-trip. They invalidate navigation, not the driver's order.
const routeMember = r => JSON.stringify([r.no,r.version,stopAddress(r)]);
const planKey = groups => JSON.stringify(groups.map(g=>g.map(r=>
  [r.no,r.version,r.address,r.lng,r.lat,r.conflictingPoint,r.sharedPoint,r.total,r.arrived])));
let routeView=null, mapView=null;
function clearRoutePlan(keepEncrypted=false) {
  forgetTripView();
  road=routeView=mapView=null;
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
function routeSnapshot(groups,source) {
  return {profile:state.profile,tab,source,key:planKey(groups)};
}
function displayRoute() {
  const groups=route();
  routeView=routeSnapshot(groups,'route');
  return groups;
}
const poolStops=()=>stops(available().filter(r=>!delivered(r)));
function currentStops(view) {
  const message='站点已更新，请核对后重新操作';
  if (!view || locked || view.profile!==state.profile || view.tab!==tab) throw Error(message);
  const groups=view.source==='pool'?poolStops():route();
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
  return `<section class="card route-stop" data-stop="${esc(r.no)}">
    <div class="row"><h2>${ico('map-pin')} 第 ${onTripNumber(group,index)} 站 · ${group.length} 票</h2>
      ${btn('nav',located?'高德导航':hasAddress(r)?'查地址':'地址待核','link',located?'navigation':'search',r.no,!located&&!hasAddress(r))}</div>
    <h3>${esc(r.address||'地址待核')}</h3>
    ${located?'':`<p class="minor">${pointIssue(r)}，${hasAddress(r)?'请核对高德搜索结果':'请联系办公室核实地址'}</p>`}
    ${total>1?`<div class="route-sort">${index?btn('first','先送这里','link','',r.no):tag('下一站','ok')}
      ${btn('stopUp','上移','link','arrow-up',r.no,index===0)}
      ${btn('stopDown','下移','link','arrow-down',r.no,index===total-1)}</div>`:''}
    ${group.map(routeTicket).join('')}${laterButton(r)}</section>`;
}
function routes() {
  const groups=displayRoute();
  const waiting=own().filter(r=>!delivered(r)&&!toRetake(r)&&!canDeliver(r));
  const paused=waiting.length?`<section class="card route-paused">
    <div class="row"><h2>暂停派送 · ${waiting.length} 票</h2>${btn('details','查看异常','link','chevron-right','check')}</div>
    ${waiting.map(r=>`<div class="row"><span>${esc(r.no)}<br>${esc(r.issue||'件数未齐或待核')}</span>
      ${btn('cargo','查看','link','',r.no)}</div>`).join('')}</section>`:'';
  const located=groups.filter(([r])=>point(r)).length;
  const mode=road?.kind==='smart'?'沿用上次规划的顺序':road?.kind==='manual'?'已按你的顺序安排':road?.kind==='amap'?'按上次高德驾车距离排序':
    road?.kind==='started'?'保留出发时的建议顺序':!located?'目前按清单顺序':
    located<groups.length?'按点位远近建议顺序，未定位站点排在后面':'按点位远近建议顺序';
  return title('我的路线',btn('map','地图','link','map','',!groups.length))+
    tripPanel(groups,mode)+heldPanel()+
    groups.map((g,i)=>routeStation(g,i,groups.length)).join('')+paused+
    (routeReady().length||waiting.length||trip().back||own().some(laterPhoto)?'':`<section class="card empty"><h2>暂无待送货物</h2>
      <p>${own().length?'在「已接单」查看派送进度。':'在「待派」接单后可规划路线。'}</p></section>`);
}

// Equirectangular projection for a local overview. The navigation app supplies the actual roads.
function routeOverview(points) {
  if (!points.length) return '';
  const lng=points.map(r=>r.lng),lat=points.map(r=>r.lat);
  const west=Math.min(...lng),east=Math.max(...lng),south=Math.min(...lat),north=Math.max(...lat);
  const ratio=Math.cos((north+south)*Math.PI/360);
  const scale=Math.min(264/((east-west)*ratio||Number.EPSILON),146/(north-south||Number.EPSILON));
  const labels=[];
  const dots=points.map(r=>{
    const x=150+(r.lng-(east+west)/2)*ratio*scale,y=90+((north+south)/2-r.lat)*scale;
    const near=labels.find(p=>Math.hypot(p.x-x,p.y-y)<30);
    if (near) near.count++;
    else labels.push({x,y,index:r.stopNumber,count:1});
    return `<circle cx="${x}" cy="${y}" r="3"/>`;
  });
  return `<svg class="route-overview" viewBox="0 0 300 180" role="img" aria-label="已定位站点分布，上北下南">
    ${dots.join('')}${labels.map(p=>`<g transform="translate(${p.x} ${p.y})"><circle r="14"/>
      <text y="5" text-anchor="middle">${p.index}${p.count>1?'+':''}</text></g>`).join('')}</svg>
    <p class="minor">位置示意 · 上北下南${labels.length<points.length?' · + 表示附近还有站点':''}。实际道路请看高德。</p>`;
}
function locatedStops(groups,source) {
  return groups.map((g,i)=>({lng:g[0].lng,lat:g[0].lat,stopNumber:source==='pool'?i+1:onTripNumber(g,i)})).filter(point);
}
function mapChoices(groups,source) {
  const rows=groups.map(([r])=>r);
  const located=locatedStops(groups,source);
  mapView=routeSnapshot(groups,source);
  const partial=groups.map(g=>g.filter(r=>!complete(r)).length);
  const batches=[];
  for (let i=0;i<located.length;i+=10) {
    const batch=located.slice(i,i+10);
    const range=batch.length===1?batch[0].stopNumber:batch[0].stopNumber+'–'+batch[batch.length-1].stopNumber;
    batches.push(btn('points','高德地图 · 第 '+range+' 站（'+batch.length+' 点）','wide primary gap','map',i/10));
  }
  modal('配送地图',`<p>共 ${groups.length} 站 · 已定位 ${located.length} 站 · 未定位 ${rows.length-located.length} 站</p>
    ${routeOverview(located)}${batches.join('')}
    ${rows.length?'':'<p>暂无可显示的配送站点</p>'}
    ${rows.map((r,i)=>`<div class="row map-stop"><div><strong>第 ${source==='pool'?i+1:onTripNumber(groups[i],i)} 站 · ${groups[i].length} 票</strong>
      ${point(r)?'':tag('未定位','warn')}${partial[i]?tag(partial[i]+' 票未齐或待核','warn'):''}<br>${esc(r.address||'地址待核')}</div>
      ${btn('nav',point(r)?'导航':hasAddress(r)?'查地址':'待核','link','',r.no,!point(r)&&!hasAddress(r))}</div>`).join('')}`);
}
async function routeAction(action,id) {
  if (action==='poolmap') return mapChoices(poolStops(),'pool');
  if (action==='map') return mapChoices(currentStops(routeView),'route');
  if (action==='points') {
    const groups=currentStops(sheet.open?mapView:null);
    const located=locatedStops(groups,mapView.source);
    const url=amapMarkers(located.slice(+id*10,+id*10+10));
    sheet.close();
    return outside(url);
  }
  if (action==='nav') {
    const view=sheet.open?mapView:routeView;
    const groups=currentStops(view);
    const station=groups.find(([r])=>r.no===id)?.[0];
    if (!station) throw Error('站点已更新，请核对后重新操作');
    const url=amapUrl([station]);
    if (sheet.open) sheet.close();
    const opened=outside(url);
    if (opened && point(station) && view.source==='route' && road?.kind==='preview') saveRoutePlan(groups,'started');
    return opened;
  }
  const groups=currentStops(routeView);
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
