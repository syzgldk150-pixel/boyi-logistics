'use strict';
// No proof, assignment or financial status is ever written by a route operation.
const tripStorage=()=>local()?'practiceTrip23':'driverTrip23';
let tripState=null, picking=null, tripJob=null;
function tripForDay(saved,day) {
  if(saved.day===day)return saved;
  // Older route caches have no day. Retain a trip only if it still contains
  // a current assignment. Delivery evidence outlives the route in both cases.
  if(!saved.day&&(local()||own().some(r=>saved.pick?.includes(routeMember(r)))))return {...saved,day};
  return {...saved,day,pick:null,held:[],back:false,run:null,limit:null,estimate:null};
}
function trip() {
  const day=stationDay();
  if(tripState?.profile===state.profile)return tripState=tripForDay(tripState,day);
  const text=localStorage.getItem(tripStorage());
  let unreadable=false;
  if(text) {
    try {
      const saved=JSON.parse(local()?text:vault(text,false));
      if(saved.profile===state.profile)return tripState=tripForDay(saved,day);
    } catch {unreadable=true;flash('路线进度读取失败，请核对未拍照的货物',true);}
  }
  return tripState={profile:state.profile,day,pick:null,later:[],undo:[],unreadable,back:false,held:[],run:null,estimate:null};
}
function changeTrip(patch) {
  const next={...trip(),...patch};
  try {
    const s=JSON.stringify(next);
    localStorage.setItem(tripStorage(),local()?s:vault(s,true));
  } catch {throw Error('无法保存本趟进度，请检查手机存储空间');}
  tripState=next;
}
function forgetTripView() {
  cancelTripJob();
  tripState=picking=null;
}
const laterPhoto=r=>mine(r)&&canDeliver(r)&&!toRetake(r)&&trip().later.includes(routeMember(r));
function selectedTickets() {
  const pick=trip().pick;
  const chosen=pick&&new Set(pick);
  return routeReady().filter(r=>!chosen||chosen.has(routeMember(r)));
}
function tripStops() {
  const {held}=trip();
  const rows=selectedTickets();
  const groups=stops(rows.filter(r=>!held.includes(routeMember(r))),order);

  // Selecting a single ticket must not hide conflicting coordinates for the same address.
  const conflicts=new Set((trip().pick?stops(routeReady()):groups).filter(([r])=>r.conflictingPoint).map(([r])=>stopAddress(r)));
  for(const group of groups)if(conflicts.has(stopAddress(group[0])))
    group[0]={...group[0],lng:null,lat:null,conflictingPoint:true};
  return markStopConflicts(groups);
}
function markStopConflicts(groups) {
  // AMap can assign the same gate to several different buildings. Keep their bills separate.
  const positions=new Map();
  for(const group of groups) {
    const r=group[0];
    if(!hasAddress(r))group[0]={...r,lng:null,lat:null};
    else if(point(r)) {
      const key=r.lng.toFixed(6)+','+r.lat.toFixed(6);
      const other=positions.get(key);
      if(other) {
        for(const item of [group,other])item[0]={...item[0],lng:null,lat:null,sharedPoint:true};
      } else positions.set(key,group);
    }
  }
  return groups;
}
const tripKeys=groups=>groups.flat().map(routeMember);
function chooseTrip() {
  const groups=stops(routeReady());
  const checked=new Set(selectedTickets().map(r=>r.no));
  picking={groups,checked,key:planKey(groups),profile:state.profile};
  modal('选择本趟货物',`<div class="trip-choose">
    <label class="check"><input type="checkbox" id="tripAll">全选待送</label>
    <output id="pickedCount"></output></div><div class="trip-list">
    ${groups.map((group,i)=>`<div class="trip-option">
      <label><input type="checkbox" data-group="${i}"><span>${esc(group[0].address||'地址待核')}</span></label>
      ${group.map(r=>`<label class="trip-item">${group.length>1?`<input type="checkbox" data-ticket="${esc(r.no)}">`:''}
        <span>${esc(r.recipient||'收货人待核')} · ${r.total} 件 · ${esc(tail(r))}</span></label>`).join('')}
      ${point(group[0])?'':tag('待定位','warn')}</div>`).join('')}</div>
    ${btn('pickTrip','确定本趟','brandBtn wide gap','check')}`);
  updateChoices();
}
function updateChoices(el) {
  const {groups,checked}=picking;
  const toggle=rows=>rows.forEach(r=>el.checked?checked.add(r.no):checked.delete(r.no));
  if(el?.id==='tripAll')toggle(groups.flat());
  else if(el?.dataset.group!=null)toggle(groups[+el.dataset.group]);
  else if(el?.dataset.ticket)el.checked?checked.add(el.dataset.ticket):checked.delete(el.dataset.ticket);
  function mark(box,rows) {
    const n=rows.filter(r=>checked.has(r.no)).length;
    box.checked=n===rows.length;
    box.indeterminate=!!n&&!box.checked;
    return n>0;
  }
  mark($('#tripAll'),groups.flat());
  let count=0;
  sheet.querySelectorAll('[data-group]').forEach((box,i)=>{if(mark(box,groups[i]))count++;});
  sheet.querySelectorAll('[data-ticket]').forEach(box=>box.checked=checked.has(box.dataset.ticket));
  $('#pickedCount').textContent=`${count} 站 · ${checked.size} 票`;
  $('#sheet [data-act="pickTrip"]').disabled=!checked.size;
}
function saveChoices() {
  const groups=stops(routeReady());
  if(!picking||picking.profile!==state.profile||locked||picking.key!==planKey(groups))
    throw Error('货物已变更，请重新选择');
  const pick=groups.flat().filter(r=>picking.checked.has(r.no)).map(routeMember);
  if(!pick.length)throw Error('请先选择要送的货物');
  const before=selectedTickets();
  if(trip().pick&&!heldTickets().length&&before.length===pick.length&&before.every(r=>picking.checked.has(r.no))) {
    sheet.close();picking=null;return;
  }
  const newTrip=trip().pick&&!before.length;
  changeTrip({pick,held:[],estimate:null,run:null,back:newTrip?false:trip().back,limit:newTrip?null:trip().limit});
  sheet.close();picking=null;
  go('route');
}
function postponeStop(id,confirm=false) {
  const single=tab==='home',row=find(id);
  if(single&&(!row||!mine(row)||!inScope(row,'pending')||waitingReport(row)))
    throw Error('这票状态已变化，请同步后核对');
  const group=single?[row]:currentStops(routeView).find(([r])=>r.no===id);
  if(!group)throw Error('站点已变化，请刷新路线');
  if(group.length>1&&!confirm) {
    modal('勾选实际已送的货物',`<h3>${esc(group[0].address)}</h3>
      ${group.map(r=>`<label class="trip-later"><input type="checkbox" data-later="${esc(r.no)}" checked>
      <span>${esc(r.recipient)} · ${r.total} 件 · ${esc(tail(r))}</span></label>`).join('')}
      <p>只标记已送的票，稍后仍需拍照签收。</p>${btn('markLater','确定已送','brandBtn wide','check',id)}`);
    return;
  }
  const selected=confirm?[...sheet.querySelectorAll('[data-later]:checked')].map(x=>x.dataset.later):[id];
  const chosen=group.filter(r=>selected.includes(r.no));
  if(!chosen.length)throw Error('请选择已送的货物');
  const anchor=single?basketAnchor(id):null;
  const previous=own().filter(laterPhoto).map(routeMember);
  const undo=(trip().undo||[]).filter(key=>!chosen.some(r=>progressKey(r)===key));
  changeTrip({later:[...previous,...chosen.map(routeMember)],undo,estimate:null});
  sheet.close();render(anchor);
  if(!single)window.scrollTo(0,0);
  queueDeliveryProgress();
  flash(`已记 ${chosen.length} 票待补拍，可在「需处理」撤销`);
}
function undoLater(r) {
  if(!r||!laterPhoto(r))throw Error('运单状态已变化，请刷新');
  const key=routeMember(r),{pick,held,later,undo=[]}=trip();
  const anchor=basketAnchor(r.no);
  changeTrip({later:later.filter(k=>k!==key),undo:local()?[]:[...new Set([...undo,progressKey(r)])],
    pick:pick?[...new Set([...pick,key])]:null,held:held.filter(k=>k!==key),run:null,estimate:null});
  if(tab==='home')render(anchor);
  else go('route');
  queueDeliveryProgress();
  flash('已放回待送达');
}
const heldTickets=()=>selectedTickets().filter(r=>trip().held.includes(routeMember(r)));
const pointIssue=r=>r.sharedPoint?'不同地址定位重合':r.conflictingPoint?'同址坐标不一致':'未定位';
function heldPanel() {
  const held=heldTickets();
  if(!held.length)return '';
  return `<section class="card trip-held"><h2>${ico('alert-circle')} 暂未排入 · ${held.length} 票</h2>
    ${held.map(r=>`<div class="row"><span>${esc(r.address||'地址待核')} · ${esc(tail(r))}</span>
      ${btn('cargo','详情','link','',r.no)}</div>`).join('')}
    ${btn('restoreStops','重新加入路线','wide gap','rotate-ccw')}</section>`;
}
function requireLocated(groups,action) {
  const missing=groups.filter(([r])=>!point(r));
  if(!missing.length)return true;
  const count=groups.length-missing.length;
  modal('有 '+missing.length+' 站需要定位',`<p>请核对地址或联系办公室校正。先送其余站点时，这些货物会留在「暂未排入」。${trip().back?'未排入的货物处理前，暂不导航回站。':''}</p>
    ${missing.map(([r])=>`<p>${esc(r.address||'地址待核')} · ${esc(tail(r))} · ${pointIssue(r)}</p>`).join('')}
    ${count?btn('skipMissing','先送已定位的 '+count+' 站','brandBtn wide','navigation',action):''}
    ${btn('close','返回核对','wide gap')}`);
  return false;
}
