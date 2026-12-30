'use strict';
// The preview is scoped to the current camera decision. It never joins the published pool.
const canLiveScan=()=>!local()&&state.scanProtocol===1;
const warehouseMain=code=>/^(R\d{11}|RC\d{10}|200\d{7})(?:\d{4})?$/.exec(code)?.[1];
function liveQuantity(r) {
  if(!Number.isInteger(r.total)||r.total<1||!(r.arrived===null||Number.isInteger(r.arrived)))return '件数待核';
  const count=r.arrived===null?'融辉到货无数据':'融辉已到 '+r.arrived+' 件';
  const missing=!r.physicalConfirmed&&r.arrived!==null&&r.total>r.arrived?'，还差 '+(r.total-r.arrived)+' 件':'';
  return `共 ${r.total} 件 · ${count}${missing}`;
}
function scanFields(r) {
  return {scanCode:r.scanCode,scanStamp:r.scanStamp};
}
function liveDisplay(hint) {
  $('.scan-camera').classList.add('choosing','warehouse');
  $('.scan-camera .tip').textContent=hint;
  window.scrollTo(0,0);
}
async function lookupScan(code) {
  const current=shot;
  delete current.undo;
  delete current.choice;
  current.lookup=code;
  stopLive();
  liveDisplay('正在查询融辉');
  cameraMsg(`<b>${esc(code)}</b><p>正在核对货物信息和到货件数…</p>`);
  try {
    const result=await request('scan-lookup',{scanCode:code});
    if(cameraMode!=='scan'||current!==shot||current.lookup!==code)return;
    const r=result.row;
    if(result.profile!==state.profile||!r||r.no!==warehouseMain(code)||code!==r.scanCode||
       !r.scanStamp||!Number.isInteger(r.version)||!Number.isInteger(r.total)||r.total<=0||
       !(r.arrived===null||Number.isInteger(r.arrived)&&r.arrived>=0&&r.arrived<=r.total)||
       !['','me'].includes(r.owner)||r.signed||r.proof||r.phone)
      throw Error('查货信息不完整，请重新查询');
    if(current.focus&&(!matchesTask(current.focus,r)||!r.owner))throw Error('接单状态已变化，请返回同步清单');
    current.choice={no:r.no,version:r.version,profile:state.profile,code,suffix:phoneSuffix(r),live:r};
    showScanChoice(r);
  } catch(e) {
    if(cameraMode!=='scan'||current!==shot)throw e;
    liveDisplay('未能核实这票货');
    cameraMsg(`<b>${esc(code)}</b><p class="warning">${esc(e.message)}</p>
      <div class="actions">${btn('skipScan',current.focus?'返回送货':'继续扫码','link')}
      ${btn('refreshScan','重新查询','primary','refresh-cw')}</div>`);
  }
}
function showLiveChoice(r) {
  const owner=!!r.owner, full=complete(r), saved=find(r.no);
  const accepted=owner&&saved&&matchesTask(r,saved)&&mine(saved)&&complete(saved);
  liveDisplay(owner?'已接单 · 核对到货':'核对货物后再接单');
  const action=accepted?btn('tab','查看已接单','wide primary','inbox','home'):
    full?btn('scanClaim',owner?'到货已齐，更新送货':'接单','wide brandBtn','package',r.no):
    btn('askArrival',owner?'实物已到齐，上报办公室':'实物已到齐，上报并接单','wide brandBtn','check-circle',r.no);
  cameraMsg(`<div class="cargo live-ticket"><div>
    ${scanSummary(r,r.scanCode)}
    <div class="live-arrival ${full?'positive':'warning'}">${liveQuantity(r)}</div>
    ${charges(r)}${dialSummary(r)}</div><div>
    <div class="actions driver-tools live-tools">
      ${owner?'':poolCallButton(r)}${btn('refreshScan','刷新到货',owner?'wide':'','refresh-cw',r.no)}
    </div>
    ${!full&&!accepted?'<p class="minor">请按整票点数，找齐全部货物后再上报。</p>':''}
    ${action}
    ${!owner&&!full?btn('scanWait','先接单，等待到齐','wide gap','clock',r.no):''}
    ${btn('skipScan',shot.focus?'返回送货':'跳过，继续扫码','wide link','',r.no)}
  </div></div>`);
}
function askArrival(id) {
  const r=scanCandidate(id);
  if(!r.scanStamp||complete(r))throw Error('到货情况已变化，请刷新到货');
  modal('已点齐全部 '+r.total+' 件？',`<b>${esc(r.no)} · ${shown(r.goods)}</b>
    <p>${liveQuantity(r)}</p>
    <p>确认已找到全部 ${r.total} 件。上报后可直接派送，由办公室核实并补扫到件。</p>
    ${btn('confirmArrival',r.owner?'确认点齐并上报':'确认点齐，上报并接单','brandBtn wide','check-circle',r.no)}
    ${btn('close','还没点齐','wide link')}`);
}
async function claimScan(r,mode) {
  const data={...scanFields(r),no:r.no,version:r.version,mode};
  if(mode==='confirm')data.confirmedTotal=r.total;
  if(sheet.open)sheet.close();
  $('.scan-camera .tip').textContent='正在核对最新到货，请稍候';
  const result=await request('scan-claim',data);
  update(result);
  const row=find(r.no);
  if(!row||!mine(row)||row.version!==r.version+(r.owner?0:1)||
     (mode==='confirm'&&!row.physicalConfirmed))throw Error('请同步后核对接单和到货状态');
  window.Driver?.buzz();
  speak(complete(row)?'claim':'partial');
  return row;
}
async function checkMyArrival(r) {
  if(!canLiveScan()||!r||!mine(r)||delivered(r)||r.issue||complete(r)||syncing)
    throw Error('请同步后再核对到货');
  const code=r.scanCode||r.no;
  if(warehouseMain(code)!==r.no)throw Error('请联系办公室核对单号');
  shot={focus:{no:r.no,version:r.version},anchor:basketAnchor(r.no)};
  backTo=tab;cameraMode='scan';
  showCamera();
  await lookupScan(code);
}
