'use strict';
// The public list never changes the driver's selected trip, navigation progress or return setting.
function poolGroups() {
  // Resolve conflicts over the whole list before searching. A filter must not hide a conflicting pin.
  return markStopConflicts(stops(available())).filter(group=>group.some(matchesPool));
}
const poolEligible=group=>group.every(r=>!r.issue&&!delivered(r)&&!toRetake(r));
const poolRankKey=(r,head)=>JSON.stringify([routeMember(r),head.lng,head.lat]);
const poolViewKey=()=>JSON.stringify(available().map(r=>[
  routeMember(r),r.lng,r.lat,r.total,r.arrived,poolEligible([r]),matchesPool(r)
]));
let searchView=null;
function orderedPoolCards() {
  const groups=poolGroups();
  if(!groups.length)return '';
  const ranks=new Map(state.poolOrder.ranks.flatMap((keys,i)=>keys.map(key=>[key,i])));
  const ordered=[],unsorted=[],missing=[];
  for(const group of groups) {
    const head=group[0],rank=ranks.get(poolRankKey(head,head));
    const visible=group.filter(matchesPool);
    const entry={head,rank,visible};
    if(!point(head))missing.push(entry);
    else if(rank!=null&&poolEligible(group)&&group.every(r=>ranks.get(poolRankKey(r,head))===rank))ordered.push(entry);
    else unsorted.push(entry);
  }
  ordered.sort((a,b)=>a.rank-b.rank);
  const card=({head,visible},label)=>{
    return `<section class="card pool-stop${point(head)?'':' pool-unlocated'}">
      <div class="row"><h2>${esc(label)} · ${visible.length} 票</h2></div>
      ${poolAddress(head)}
      ${visible.map(r=>poolBill(r,true)).join('')}</section>`;
  };
  const retry=unsorted.length||missing.length?btn('sortPool','重新排','link','refresh-cw'):'';
  const summary=ordered.length?`<strong>${ico('check-circle',18)}驾车推荐 · ${ordered.length} 站</strong>`:'';
  return `<div class="pool-overview">${summary}${retry}
    ${unsorted.length?`<span>未排序 ${unsorted.length} 站</span>`:''}
    ${missing.length?btn('poolMissing','未定位 '+missing.length+' 站','link','arrow-down'):''}</div>`+
    ordered.map((entry,i)=>card(entry,'第 '+(i+1)+' 站')).join('')+
    (unsorted.length?'<h2 class="pool-rest">未排序</h2>'+unsorted.map(e=>card(e,'未排序')).join(''):'')+
    (missing.length?`<h2 class="pool-rest" tabindex="-1" id="poolMissing">未定位地址 · ${missing.length} 站</h2>`+
      missing.map(e=>card(e,hasAddress(e.head)?pointIssue(e.head):'请联系办公室核对')).join(''):'');
}
function poolAddress(r) {
  if(!hasAddress(r))return '<h3>地址待核</h3>';
  return `<h3><button type="button" class="pool-search" data-act="poolSearch" data-id="${esc(r.no)}"
    aria-label="在地图上查看${esc(r.address)}">${ico('map-pin')}<span>${esc(r.address)}</span>${ico('chevron-right',18)}</button></h3>`;
}
function searchPoolAddress(id) {
  if(locked||tab!=='pool'||searchView?.profile!==state.profile||searchView.key!==poolViewKey())
    throw Error('待派清单已变化，请重新核对');
  const head=poolGroups().find(group=>group.some(r=>r.no===id))?.[0];
  if(!head||!hasAddress(head))throw Error('地址已变化，请重新核对');
  const url=point(head)?`https://uri.amap.com/marker?position=${head.lng},${head.lat}&src=boyi&callnative=1`:amapUrl([head]);
  outside(url,'无法查看地址，请检查高德地图或浏览器');
}
function startPoolPlan() {
  if(local())throw Error('请登录后使用高德路线排序');
  if(state.poolRouteProtocol!==1)throw Error('请先同步清单，若仍无法排序请联系办公室更新后台');
  if(syncing)throw Error('正在同步，请稍后再试');
  if(!available().some(matchesPool))throw Error('没有符合条件的待派单');
  const job={pool:true,session:loginGeneration,profile:state.profile,key:poolViewKey()};
  runPlanning(job,'待派按路线排',()=>calculatePool(job));
}
function assertPool(job) {
  assertPlanning(job);
  if(tab!=='pool'||job.profile!==state.profile||job.key!==poolViewKey())
    throw Error('待派清单已变化，请重新排序');
}
async function refreshPool(job) {
  const list=await request('list');
  assertPool(job);
  update(list);
  if(state.poolRouteProtocol!==1)throw Error('请联系办公室更新派送后台');
  job.key=poolViewKey();
}
async function locatePool(job,groups) {
  const missing=groups.filter(g=>poolEligible(g)&&hasAddress(g[0])&&
    !g[0].sharedPoint&&!g[0].conflictingPoint&&!point(g[0])).flat();
  let failed=0;
  for(let i=0;i<missing.length;i+=8) {
    const orders=missing.slice(i,i+8).map(({no,version})=>({no,version}));
    progressText(`正在定位待派地址 · 已处理 ${i} / ${missing.length} 票`,i,missing.length);
    const reply=await request('route',{scope:'pool',step:'locate',orders});
    assertPool(job);
    const counts=[reply.located,reply.unresolved,reply.failed];
    if(!counts.every(n=>Number.isSafeInteger(n)&&n>=0)||counts.reduce((a,b)=>a+b,0)!==orders.length)
      throw Error('地址定位结果不完整，请重新同步');
    failed+=reply.failed;
  }
  if(missing.length) {
    progressText('正在核对最新待派清单…',1);
    await refreshPool(job);
  }
  return failed;
}
async function calculatePool(job) {
  const origin=await phoneOrigin(job);
  assertPool(job);
  progressText('正在同步待派清单…');
  try {
    await refreshPool(job);
    const groups=poolGroups();
    if(!groups.length)throw Error('已没有符合条件的待派单');
    if(groups.length>100)throw Error('一次最多排 100 个地址，请先搜索或筛选');
    const failed=await locatePool(job,groups);
    const current=poolGroups();
    if(!current.length)throw Error('已没有符合条件的待派单');
    const located=current.filter(g=>poolEligible(g)&&point(g[0]));
    if(located.length>100)throw Error('一次最多排 100 个地址，请先搜索或筛选');
    let sorted=[];
    if(located.length) {
      const body={scope:'pool',returnToStation:false,station:null,stops:located.map(g=>({
        address:stopAddress(g[0]),lng:g[0].lng,lat:g[0].lat,orders:g.map(({no,version})=>({no,version}))
      }))};
      ({sorted}=await roadOrder(body,located,origin,()=>assertPool(job)));
      assertPool(job);
      // A coworker may have claimed an unlocated bill while road distances were being calculated.
      progressText('正在核对待派顺序…',1);
      await refreshPool(job);
    }
    assertPool(job);
    // Only ranks and their ticket identities go into the encrypted list. Never store the GPS fix.
    const previous=state.poolOrder;
    state.poolOrder={day:stationDay(),ranks:sorted.map(group=>group.map(r=>poolRankKey(r,group[0])))};
    try {persist();}
    catch {
      state.poolOrder=previous;
      throw Error('未能保存待派顺序，请检查手机存储空间');
    }
    tripJob=null;sheet.close();go('pool');
    if(failed)flash(`有 ${failed} 票定位查询失败，请核对下方未定位地址`,true);
    else if(!sorted.length)flash('暂无可规划的站点，请核对地址和派送状态',true);
  } catch(e) {
    if(e.code==='ROUTE_CHANGED'&&tripJob===job)await refreshPool(job);
    throw e;
  }
}
