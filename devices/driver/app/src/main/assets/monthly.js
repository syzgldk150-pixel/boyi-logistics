'use strict';

// Money is calculated by the office. Preserve precision, including confirmed zeros.
function feeMoney(value,unknown='待核') {
  const raw=String(value??'').trim();
  if (!/^-?\d+(?:\.\d+)?$/.test(raw)) return unknown;
  const [whole,fraction='']=raw.split('.');
  return '¥'+whole+'.'+fraction.padEnd(2,'0').replace(/^(\d{2}\d*?)0+$/,'$1');
}
const feeRow = (label,value) => `<div class="row"><span>${esc(label)}</span><strong>${feeMoney(value)}</strong></div>`;
// The profile only needs a summary. Keep it separate from the selected month and its confirmation digest.
const feeDay=stationDay;
const feeMonth=()=>feeDay().slice(0,7);
let profileSummary=null;
function profileBalance() {
  const top=(label,link)=>`<span class="row"><span>${label}</span><span class="profile-enter">${link}${ico('chevron-right',20)}</span></span>`;
  const total=value=>`<strong class="profile-total">${value}</strong>`;
  const pair=(pending,label,delivery)=>`<span class="profile-pair">
    <span>待确认<strong>${pending}</strong></span><span>${label}<strong>${delivery}</strong></span></span>`;
  if (local()) {
    const practice=practiceStatement();
    return top('练习余额 · 虚构金额','查看练习账单')+total(feeMoney(practice.balance))+
      pair(feeMoney(practice.pending),'本次练习派费',feeMoney(practice.preview?.delivery,'无数据'));
  }
  const data=profileSummary;
  if (!data||data.profile!==state.profile||data.loading) {
    return top('我的账户','查看账单')+'<span class="profile-hint">正在读取账单…</span>';
  }
  if (data.error||data.date!==feeDay()) {
    return top('账单读取失败','重新查看')+
      `<span class="profile-hint">${esc(data.error||'日期已更换，请重新同步')}</span>`;
  }
  const t=data.today;
  if (!t) return data.outstanding==null?top('我的账户','查看月账'):
    top('截至本月发生、目前未付','查看月账')+total(feeMoney(data.outstanding));
  // Empty daily statements have no amounts AND no tickets. Never treat a real zero or an
  // unresolved amount on a known ticket as an empty statement.
  if (!t.count&&!t.balanceCount&&!t.pendingCount&&!t.confirmedCount&&!t.pendingMissing&&
      [t.balance,t.pending,t.delivery].every(value=>value==null||String(value).trim()===''))
    return top('暂无账单','查看账单');
  return top('可结算余额','查看账单')+total(feeMoney(t.balance,t.balanceCount?'待核':'无数据'))+
    pair(feeMoney(t.pending,t.pendingCount?'待计算':'无数据'),'今日派费',feeMoney(t.delivery,t.confirmedCount?'待核':'无数据'))+
    (t.pendingMissing?`<span class="profile-hint">${t.pendingMissing} 票待计算，暂未计入余额</span>`:'');
}
function profileSwitch(action,label,icon,checked) {
  return `<button type="button" class="profile-switch" role="switch" data-act="${action}" aria-checked="${checked}" aria-label="${label}">
    ${ico(icon,24)}<span>${label}</span><span class="profile-state">${checked?'已开':'已关'}</span>
    <span class="profile-track" aria-hidden="true"></span></button>`;
}
function profilePage() {
  const practice=local();
  const records=pending.length+contacts.length+(state.unmatched?.length||0);
  const attention=records||(!practice&&networkError);
  const syncTime=state.updated?new Date(state.updated).toLocaleString('zh-CN',{
    month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false}):'';
  const status=practice?'练习照片只保存在手机，重置后清除。':
    networkError?esc(networkError):syncTime?'清单同步 '+esc(syncTime):'联网后可同步清单和照片';
  const synced=!practice&&!attention&&syncTime;
  const transfers=`<section class="${attention?'card ':''}profile-transfers" id="transfers">
    <div class="row"><h2>${ico(synced?'check-circle':'upload-cloud',24)}
      ${synced?`<span>无待传记录<small>${esc(syncTime)} 同步</small></span>`:'上传记录'}</h2>
      ${practice?'':btn('refresh','手动同步','link','refresh-cw')}</div>
    ${synced?'':`<p class="${!practice&&networkError?'warning':'minor'}">${!practice&&!attention?'无待传记录 · ':''}${status}</p>`}
    ${attention?pendingList():''}
  </section>`;
  return `<div class="row heading profile-heading"><h1>我的</h1>
    <span>${esc(state.name)}${practice?' · 体验模式':''}</span></div>
    ${attention?transfers:''}
    <button type="button" class="card profile-balance" data-act="account" aria-live="polite">${profileBalance()}</button>
    <section class="card profile-options" aria-label="派送设置">
      ${profileSwitch('voice','语音提示','volume-2',localStorage.getItem('mute')!=='1')}
      ${profileSwitch('continuous','连续拍单','camera',localStorage.getItem('continuous')==='1')}
      ${localStorage.getItem('continuous')==='1'?'<p class="minor">仅在「集中拍单」时，保存后接着拍下一票。</p>':''}
      ${profileSwitch('largeText','大字模式','type',localStorage.getItem('largeText')!=='0')}
    </section>
    <section class="card profile-options" aria-label="更多设置">
      ${attention?'':transfers}
      ${!practice&&appUpdates.supported()?btn('checkUpdate','检查更新','profile-setting','refresh-cw'):''}
      ${practice?btn('login','账号登录','profile-setting','log-in'):''}
      <details class="profile-account">
        <summary>${ico('settings',24)}账号设置${ico('chevron-right')}</summary>
        ${btn('pair',practice?'扫码绑定办公室':'重新绑定办公室','profile-setting','link-2')}
        ${practice?btn('reset','重置体验数据','profile-setting','refresh-ccw'):btn('logout','退出账号','profile-setting','log-out')}
      </details>
    </section>
    <p class="profile-version minor">博益派送 ${esc(window.Driver?.versionName?.()||'2.4.3')} · 内部试用版</p>`;
}
function updateProfileBalance() {
  const button=$('.profile-balance');
  if (button) button.innerHTML=profileBalance();
}
async function refreshProfile() {
  if (tab!=='more'||locked||local()) {profileSummary=null;return;}
  const current={profile:state.profile,date:feeDay(),loading:true};
  profileSummary=current;
  updateProfileBalance();
  const active=()=>profileSummary===current&&tab==='more'&&state.profile===current.profile&&!locked;
  try {
    const result=await readMonth(current.date.slice(0,7));
    if (!active()) return;
    current.today=result.today;
    current.outstanding=result.summary.outstanding;
  } catch (error) {
    if (!active()) return;
    current.error=error.message||'请检查网络后重新同步';
  }
  current.loading=false;
  updateProfileBalance();
}
const responseNames = {confirmed:'已确认', disputed:'异议待回复', resolved:'异议已回复'};
let feePanel='items',feePage='today',feeQuery=0;
function feeTab(action,label,selected,disabled=false) {
  return `<button type="button" data-act="${action}" aria-pressed="${selected}"
    class="${selected?'active':''}" ${disabled?'disabled':''}>${esc(label)}</button>`;
}
function validDailyReport(result) {
  const t=result.today;
  if (!t) return true;
  const counts=['count','confirmedCount','pendingCount','pendingMissing','balanceCount','missingCod','missingCollect'];
  if (!Array.isArray(result.carry)||t.date!==feeDay()||!t.date.startsWith(result.month+'-')||
      !counts.every(key=>Number.isSafeInteger(t[key])&&t[key]>=0)) return false;
  const today=result.items.filter(r=>r.date===t.date&&r.kind==='delivery');
  const all=result.items.concat(result.carry).filter(r=>r.date<=t.date);
  return today.length===t.count && today.filter(r=>r.state!=='待核').length===t.confirmedCount &&
    all.filter(r=>r.state==='待核').length===t.pendingCount &&
    all.filter(r=>r.state==='已确认'||r.state==='已结算').length===t.balanceCount &&
    t.missingCod<=t.count && t.missingCollect<=t.count && t.pendingMissing<=t.pendingCount;
}
async function readMonth(month) {
  const result=await request('monthly',{month});
  if (!result||result.month!==month||!result.digest||!result.summary||typeof result.summary!=='object'||
      !['items','claims','responses','unknownPayments'].every(name=>Array.isArray(result[name]))||
      !validDailyReport(result))
    throw Error('账单不完整，请重新查询');
  return result;
}
async function openAccount() {
  if (local()) {account=practiceStatement();go('account');return;}
  if (tab!=='account'||!account?.month) {
    feePanel='items';
    feePage='today';
  }
  return getMonth(feePage==='today'?feeMonth():account.month,account?.saved);
}
async function getMonth(month,saved='') {
  if (!/^[1-9]\d{3}-(0[1-9]|1[0-2])$/.test(month)||month>feeMonth()) throw Error('请选择本月或之前的月份');
  const profile=state.profile,query=++feeQuery;
  const active=()=>query===feeQuery && tab==='account' && profile===state.profile && !locked;
  account={month,loading:true,saved};
  go('account');
  try {
    const result=await readMonth(month);
    if (!active()) return;
    account=result;
    // A previous office release only has a monthly statement. Never simulate a daily summary.
    if (!result.today) feePage='month';
    if (saved) flash(saved);
  } catch (e) {
    if (!active()) return;
    account={month,error:e.message||'暂时无法读取账单',saved};
  }
  render();
}

function feeLine(r) {
  const delivery=r.kind==='delivery';
  const title=(r.kind==='adjustment'?'补差 · ':r.kind==='pickup'?'发货 · ':'')+r.name;
  return `<section class="card wallet fee-ticket">
    <div class="row"><h2>${esc(title)}</h2>${tag(r.state,r.state==='待核'?'warn':'ok')}</div>
    <h3>${esc(r.no||'未关联单号')}</h3>
    <p class="minor">${esc(r.date)}${r.dateSource==='settlement'?' · 按融辉结算日计费':''}${r.bill?' · 结算单 #'+esc(r.bill):''}${r.paymentDate?' · '+esc(r.paymentDate)+' 付款':''}</p>
    ${delivery?(r.delivery==null&&r.payable!=null?'<p>免派送费</p>':feeRow('派费',r.delivery))+feeRow('增值服务费',r.value)+feeRow('其他增值费',r.extra):''}
    ${feeRow(r.state==='待核'?'预估应付':'应付金额',r.payable)}
    ${delivery?`<div class="charges">${charge('到付运费',r.collect)}${codCharge(r.cod)}</div>
      ${r.collect==null&&r.freightPay!=null?`<p class="minor">运单到付 ${feeMoney(r.freightPay)}，财务账单待核</p>`:''}`:''}
    ${r.reason?`<p class="warning">${esc(r.reason)}</p>`:''}
    ${delivery?btn('feeForm','申请增值费','wide fee-apply','plus',r.no):''}</section>`;
}
function feeClaim(r) {
  return `<section class="card wallet"><div class="row"><h3>${esc(r.name)}</h3>${tag(r.state)}</div>
    <p>${esc(r.no)} · ${r.kind==='other'?'其他增值费':'平台增值费'}</p>
    <p class="minor">${esc(r.date)}　${esc(r.reason)}</p>${feeRow('申请金额',r.amount)}
    ${(r.adjustments||[]).map(a=>`<p>补差 #${esc(a.id)} · ${esc(a.date)} · ${feeMoney(a.amount)} · ${esc(a.state)}</p>`).join('')}
    ${r.approved!=null?feeRow('核准金额',r.approved):''}${r.note?`<p>审核意见　${esc(r.note)}</p>`:''}</section>`;
}
function dailyWallet() {
  const {today:t,items,carry}=account;
  const booked=items.concat(carry).filter(r=>r.date<=t.date);
  const data={
    items:items.filter(r=>r.date===t.date&&r.kind==='delivery'),
    pending:booked.filter(r=>r.state==='待核'),
    balance:booked.filter(r=>r.state==='已确认'||r.state==='已结算')
  };
  const part=(label,value,count)=>`<div><span>${label}</span><strong>${feeMoney(value,count?'待核':'无数据')}</strong></div>`;
  const lines=data[feePanel]||data.items;
  const showCod=!t.missingCod&&!!codCharge(t.cod);
  const label=({items:'今日派件',pending:'待确认费用',balance:'未付款'})[feePanel];
  return `<section class="card wallet fee-current">
    <div class="row"><h2>可结算余额</h2>${btn('feeItems','未付 '+t.balanceCount+' 笔','link','chevron-right','balance')}</div>
    <strong class="balance">${feeMoney(t.balance,t.balanceCount?'待核':'无数据')}</strong>
    <p class="minor">含往月未付的派件、接货和补差。</p>
    <div class="row">${btn('feeItems','待确认费用 '+t.pendingCount+' 票','link','chevron-right','pending')}
      <strong>${feeMoney(t.pending,t.pendingCount?'待计算':'无数据')}</strong></div>
    ${t.pendingCount?`<p class="minor">预估费用未计入余额。${t.pendingMissing?(t.knownPending!=null?'已算 '+feeMoney(t.knownPending)+'，':'')+t.pendingMissing+' 票待计算。':''}</p>`:''}
    </section>
    <section class="card wallet fee-current">
    <div class="row"><h2>今日派件 · ${t.count} 票</h2><span class="minor">${esc(t.date)}</span></div>
    <div class="fee-pair">${part('今日派费',t.delivery,t.confirmedCount)}${part('增值服务费',t.value,t.confirmedCount)}</div>
    <p class="minor">按计费日统计，已确认 ${t.confirmedCount} 票。</p>
    <h2 class="fee-inflow">收款核对</h2>
    <div class="fee-pair">${part('到付运费',t.collect,t.count)}${showCod?part('代收货款',t.cod,t.count):''}</div>
    <p class="minor">到付按派件账单，收款不计入收入。${!showCod&&data.items.some(r=>codCharge(r.cod))?'货款请逐票核对。':''}</p>
    ${t.missingCollect?`<p class="warning">到付运费 ${t.missingCollect} 票待核，请查看逐票明细。</p>`:''}
    </section>
    <div id="feeLines" class="filters fee-switch">${feeTab('feeItems','今日逐票',feePanel==='items')}
      ${feeTab('feeHistory','全部申请 '+account.claims.length,feePanel==='claims')}</div>`+
    (feePanel==='claims'?feeClaims():`<h2 class="fee-section">${label} · ${lines.length} 笔</h2>`+
      (lines.map(feeLine).join('')||'<p class="hint">无数据</p>'));
}
const feeClaims=()=>account.claims.map(feeClaim).join('')||'<p class="hint">暂无费用申请</p>';
function monthWallet() {
  const {summary:s, month, items, responses, claims, unknownPayments} = account;
  const replied = responses.find(r => r.current && r.status === 'confirmed');
  const unresolved = responses.some(r => r.status === 'disputed');
  const nonempty = items.some(r=>r.state!=='待核') || Number(s.opening);
  const alerts = responses.map(r => `<p class="minor">${esc(r.date)} · ${esc(responseNames[r.status])}${r.current?'':' · 账单已更新，请重新核对'}
    ${r.reason?`<br>异议　${esc(r.reason)}`:''}${r.reply?`<br>回复　${esc(r.reply)}`:''}</p>`).join('');
  return `<div class="row monthChoice"><label>对账月份<input type="month" id="feeMonth" value="${esc(month)}" max="${feeMonth()}"></label>
    ${btn('monthQuery','查询','primary','search')}</div>
    <section class="card wallet fee-month-panel"><h2>${esc(month)} 月末应付</h2><strong class="balance">${feeMoney(s.closing)}</strong>
    ${feeRow('期初余额',s.opening)}${feeRow('本月新增',s.accrued)}${feeRow('本月付款',s.paid)}
    ${unknownPayments.length?`<p class="warning">${esc(s.unverifiedCount)} 笔历史付款日期待核，共 ${feeMoney(s.unverifiedPaid)}。已从当前未付金额中扣除。</p>
      ${feeRow('本月已核实付款',s.knownPaid)}<details><summary>查看待核记录</summary>${unknownPayments.map(r=>`<p>${esc(r.no)} · ${feeMoney(r.payable)}</p>`).join('')}</details>`:''}
    ${feeRow('截至本月发生、目前未付',s.outstanding)}
    <p class="hint">派件按计费日，接货按接货日，补差按核定日。付款按实际付款日扣减。待确认费用和收款不计入月末应付。</p>
    ${alerts}<div class="actions">${btn('monthConfirm',replied?'已确认':'确认月账','primary','check','',!!replied||unresolved||!!unknownPayments.length||!nonempty||s.closing==null)}
    ${btn('monthDispute','提出异议','','message-square','',unresolved)}</div></section>
    <div id="feeLines" class="filters fee-switch">${feeTab('feeItems','逐笔明细 '+items.length,feePanel==='items')}
    ${feeTab('feeHistory','全部申请 '+claims.length,feePanel==='claims')}</div>`+
    (feePanel==='items'?(items.map(feeLine).join('')||'<p class="hint">本月没有发生或付款明细</p>'):feeClaims());
}
function monthlyWallet() {
  const header=title('我的账户',btn('account','刷新','link','refresh-cw','',!!account.loading));
  if (account.loading) return header+`<p role="status">正在查询 ${esc(account.month)} 账单…</p>`;
  const monthOnly=account.month===feeMonth()&&!account.today&&!account.error;
  const tabs=`<div class="filters fee-switch">${feeTab('feeToday','今日账户',feePage==='today',monthOnly)}
    ${feeTab('feeMonthly','按月对账',feePage==='month')}</div>`;
  if (account.error) return title('我的账户')+tabs+`<section class="card fee-ledger-message">
    ${account.saved?`<h2>${esc(account.saved)}</h2><p>无需重复提交，刷新即可核对。</p>`:''}
    <p class="warning">${esc(account.month)} 账单刷新失败。${esc(account.error)}</p>
    ${btn('account','重新刷新','primary wide','refresh-cw')}</section>`;
  return header+tabs+(monthOnly?'<p class="minor">当前后台暂未提供今日分项，可先查看月账。</p>':'')+
    (feePage==='today'?dailyWallet():monthWallet());
}
document.addEventListener('change',e=>{
  if (e.target.id==='feeMonth' && e.target.value!==account?.month) {
    // Route changes through the shared click lock. The old month's actions disappear before the request.
    $('[data-act="monthQuery"]')?.click();
  }
});
document.addEventListener('change', async e=>{
  const input=e.target;
  if (input.id!=='feePhoto' || !input.files?.length) return;
  const submit=$('[data-act="feeSubmit"]'),preview=$('#feePreview'),message=$('#feeError');
  const pick=$('[data-act="feePick"]'),remove=$('#feeRemove');
  pick.disabled=remove.disabled=true;
  input.disabled=submit.disabled=true;
  message.textContent='';
  try {
    const jpeg=await imageForOffice(input.files[0],320);
    if (!input.isConnected || !sheet.open) return;
    preview.src=jpeg;
    preview.hidden=false;
    remove.hidden=false;
    pick.textContent='重新选择照片';
  } catch {
    message.textContent='照片无法使用，请改选清晰的 JPG、PNG 或 WebP 图片。';
  } finally {
    input.value='';
    pick.disabled=remove.disabled=input.disabled=submit.disabled=false;
  }
});
sheet.addEventListener('close',()=>{
  if ($('#feePreview')) $('#feePreview').removeAttribute('src');
});

async function feeAction(action,id) {
  if (local()||locked||!account?.month||account.loading) throw Error('请登录并刷新账单后操作');
  if (action==='feeToday'||action==='feeMonthly') {
    feePage=action==='feeToday'?'today':'month';
    feePanel='items';
    const selected=feePage==='today'?feeMonth():account.month;
    if (account.error||account.month!==selected||(feePage==='today'&&!account.today)) {
      return getMonth(selected,account.saved);
    }
    go('account');
    return;
  }
  if (account.error) throw Error('请先刷新账单');
  if (action==='monthQuery') {feePanel='items';return getMonth($('#feeMonth').value);}
  if (action==='feeItems'||action==='feeHistory') {
    feePanel=action==='feeHistory'?'claims':id||'items';
    render();
    $('#feeLines')?.scrollIntoView({block:'start'});
    return;
  }
  if (action==='feePick') { $('#feePhoto').click(); return; }
  if (action==='feeRemove') {
    $('[data-act="feePick"]').textContent='选择现场照片';
    $('#feePreview').removeAttribute('src');
    $('#feePreview').hidden=$('#feeRemove').hidden=true;
    return;
  }
  if (action==='feeForm') {
    if (!account.items.concat(account.carry||[]).some(r=>r.kind==='delivery'&&r.no===id))
      throw Error('运单已变更，请刷新账单');
    modal('申请增值费',`<p>${esc(id)}</p><div class="feeFields">
      <label>类别<select id="feeKind"><option value="platform">平台增值费</option><option value="other">其他增值费</option></select></label>
      <label>费用名称<input id="feeName" maxlength="60" placeholder="如上楼费、卸货费"></label>
      <label>申请金额（元）<input id="feeAmount" inputmode="decimal" placeholder="请输入金额"></label>
      <label>申请原因<textarea id="feeReason" maxlength="200" rows="3"></textarea></label>
      <span>现场照片（选填一张）</span><input type="file" hidden id="feePhoto" accept="image/jpeg,image/png,image/webp">
      ${btn('feePick','选择现场照片','wide','image')}
      <img id="feePreview" alt="现场照片预览" hidden>
      <button type="button" id="feeRemove" data-act="feeRemove" hidden>移除照片</button></div>
      <p class="hint">办公室审核后处理。平台费用以实际结算和适用规则为准。接货费请联系办公室登记。</p>
      <p id="feeError" class="warning" role="alert"></p>${btn('feeSubmit','提交申请','wide primary','send',id)}`);
    $('#feeError').dataset.request=randomId();
    return;
  }
  if (action==='monthDispute'||action==='monthConfirm') {
    if (feePage!=='month' || $('#feeMonth')?.value!==account.month) throw Error('所选月份已变化，请重新查询后核对');
    const dispute=action==='monthDispute';
    modal(dispute?'提出异议':'确认月账',`<p>${esc(account.month)} 月末应付 ${feeMoney(account.summary.closing)}</p>
      ${dispute?'<label class="feeFields">请写明运单号或费用及原因<textarea id="feeReason" rows="4" maxlength="200"></textarea></label>':
      '<p>确认当前已核实的账目。后续有变化时可以再次核对。</p>'}
      <p id="feeError" class="warning" role="alert"></p>
      ${btn('monthSubmit',dispute?'提交异议':'确认无误','wide primary','check',dispute?'disputed':'confirmed')}`);
    $('#feeError').dataset.month=account.month;
    $('#feeError').dataset.digest=account.digest;
    return;
  }
  let result;
  if (action==='feeSubmit') {
    const data={no:id,kind:$('#feeKind').value,name:$('#feeName').value.trim(),amount:$('#feeAmount').value.trim(),
      reason:$('#feeReason').value.trim(),requestId:$('#feeError').dataset.request};
    if (!data.name||!data.reason||!/^\d{1,7}(\.\d{1,4})?$/.test(data.amount)||Number(data.amount)<=0)
      throw Error('请填写费用名称、正数金额和申请原因');
    if ($('#feePreview').hasAttribute('src')) data.photo=$('#feePreview').src;
    result=await request('apply-fee',data);
    feePanel='claims';
  } else {
    const original=$('#feeError').dataset;
    if (action!=='monthSubmit'||original.month!==account.month||original.digest!==account.digest||
        $('#feeMonth')?.value!==original.month) throw Error('账单或月份已变化，请关闭后重新核对');
    const reason=$('#feeReason')?.value.trim()||'';
    if (id==='disputed'&&!reason) throw Error('请填写异议原因');
    result=await request('reconcile',{month:account.month,digest:account.digest,status:id,reason});
  }
  if (!result.id) throw Error('未收到确认，请刷新后核对');
  const saved=(action==='feeSubmit'?'已提交申请':id==='confirmed'?'已确认月账':'已提交异议')+' · #'+result.id;
  sheet.close();
  await getMonth(account.month,saved);
}
