'use strict';

// The device sends only the selected month. Identity is resolved by the authenticated office session.
const feeMoney = value => value == null ? '待核' : '¥' + esc(String(value).replace(/(\.\d\d)0+$/, '$1'));
const feeRow = (label, value) => `<div class="row"><span>${esc(label)}</span><strong>${feeMoney(value)}</strong></div>`;
const feeMonth = () => new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 7);
const responseNames = {confirmed:'已确认', disputed:'异议待回复', resolved:'异议已回复'};
let feePanel = 'items';

async function getMonth(month) {
  if (!month || month > feeMonth()) throw Error('请选择本月或之前的月份');
  const profile = state.profile;
  try {
    const result = await request('monthly', {month});
    if (profile !== state.profile || locked) return;
    if (result.month !== month || !result.summary || !Array.isArray(result.items) || !result.digest)
      throw Error('账单不完整，请重新查询');
    account = result;
    go('account');
  } catch (e) {
    account = null;
    if (!locked) go('more');
    throw e;
  }
}
function monthlyWallet() {
  const {summary:s, month, items, responses, claims, unknownPayments} = account;
  const replied = responses.find(r => r.current && r.status === 'confirmed');
  const unresolved = responses.some(r => r.status === 'disputed');
  const nonempty = items.some(r=>r.state!=='待核') || Number(s.opening);
  const alerts = responses.map(r => `<p class="minor">${esc(r.date)} · ${esc(responseNames[r.status])}${r.current?'':' · 账单已更新，请重新核对'}
    ${r.reason?`<br>异议　${esc(r.reason)}`:''}${r.reply?`<br>回复　${esc(r.reply)}`:''}</p>`).join('');
  const amount = (label,value)=>feeRow(label,value);
  const line = r => `<section class="card wallet">
    <div class="row"><h3>${r.kind==="adjustment"?"补差 · ":r.kind==="pickup"?"发货 · ":""}${esc(r.name)}</h3>${tag(r.state,r.state==='待核'?'warn':'ok')}</div>
    <h3>${esc(r.no || '未关联单号')}</h3>
    <p class="minor">${esc(r.date)}${r.dateSource==="settlement"?" · 按融辉结算日计费":""}${r.bill?' · 结算单 #'+esc(r.bill):''}${r.paymentDate?' · '+esc(r.paymentDate)+' 付款':''}</p>
    ${r.kind==='delivery'?(r.delivery==null&&r.payable!=null?'<p>免派送费</p>':amount('派费',r.delivery))+amount('增值服务',r.value)+amount('其他增值费',r.extra)+amount('到付代收',r.collect):''}
    ${amount(r.state==='待核'?'预估应付':'应付金额',r.payable)}
    ${r.reason?`<p class="warning">${esc(r.reason)}</p>`:''}
    ${r.kind==='delivery'?btn('feeForm','申请增值费','wide gap','plus',r.no):''}</section>`;
  const claim = r => `<section class="card wallet"><div class="row"><h3>${esc(r.name)}</h3>${tag(r.state)}</div>
    <p>${esc(r.no)} · ${r.kind==='other'?'其他增值费':'平台增值费'}</p>
    <p class="minor">${esc(r.date)}　${esc(r.reason)}</p>${amount('申请金额',r.amount)}
    ${(r.adjustments||[]).map(a=>`<p>补差 #${esc(a.id)} · ${esc(a.date)} · ${feeMoney(a.amount)} · ${esc(a.state)}</p>`).join('')}
    ${r.approved!=null?amount('核准金额',r.approved):''}${r.note?`<p>审核意见　${esc(r.note)}</p>`:''}</section>`;
  return title('我的账户', btn('account','刷新','link','refresh-cw')) +
    `<div class="row monthChoice"><label>对账月份<input type="month" id="feeMonth" value="${esc(month)}" max="${feeMonth()}"></label>
    ${btn('monthQuery','查询','primary','search')}</div>
    <section class="card wallet"><h2>${esc(month)} 月末应付</h2><strong class="balance">${feeMoney(s.closing)}</strong>
    ${amount('期初余额',s.opening)}${amount('本月新增',s.accrued)}${amount('本月付款',s.paid)}
    ${unknownPayments.length?`<p class="warning">${esc(s.unverifiedCount)} 笔历史付款日期待核，共 ${feeMoney(s.unverifiedPaid)}。已从当前未付金额中扣除。</p>
      ${amount('本月已核实付款',s.knownPaid)}<details><summary>查看待核记录</summary>${unknownPayments.map(r=>`<p>${esc(r.no)} · ${feeMoney(r.payable)}</p>`).join('')}</details>`:''}
    ${amount('截至本月发生、目前未付',s.outstanding)}
    <p class="hint">派件按计费日，接货按接货日，补差按核定日。付款按实际付款日扣减，待核金额和到付代收单列。</p>
    ${alerts}<div class="actions">${btn('monthConfirm',replied?'已确认':'确认月账','primary','check','',!!replied||unresolved||!!unknownPayments.length||!nonempty)}
    ${btn('monthDispute','提出异议','','message-square','',unresolved)}</div></section>
    <div class="actions">${btn('feeItems','逐笔明细 '+items.length,feePanel==='items'?'primary':'')}
    ${btn('feeHistory','全部申请 '+claims.length,feePanel==='claims'?'primary':'')}</div>` +
    (feePanel==='items' ? (items.map(line).join('') || '<p class="hint">本月没有发生或付款明细</p>') :
      (claims.map(claim).join('') || '<p class="hint">暂无费用申请</p>'));
}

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
  if (local() || locked || !account?.month) throw Error('请登录并刷新月账后操作');
  if (action==='monthQuery') {feePanel='items';return getMonth($('#feeMonth').value);}
  if (action==='feeItems'||action==='feeHistory') {feePanel=action==='feeItems'?'items':'claims';render();return;}
  if (action==='feePick') { $('#feePhoto').click(); return; }
  if (action==='feeRemove') {
    $('[data-act="feePick"]').textContent='选择现场照片';
    $('#feePreview').removeAttribute('src');
    $('#feePreview').hidden=$('#feeRemove').hidden=true;
    return;
  }
  if (action==='feeForm') {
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
    const dispute=action==='monthDispute';
    modal(dispute?'提出异议':'确认月账',`<p>${esc(account.month)} 月末应付 ${feeMoney(account.summary.closing)}</p>
      ${dispute?'<label class="feeFields">请写明运单号或费用及原因<textarea id="feeReason" rows="4" maxlength="200"></textarea></label>':
      '<p>确认当前已核实的账目。后续有变化时可以再次核对。</p>'}
      <p id="feeError" class="warning" role="alert"></p>
      ${btn('monthSubmit',dispute?'提交异议':'确认无误','wide primary','check',dispute?'disputed':'confirmed')}`);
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
    const reason=$('#feeReason')?.value.trim()||'';
    if (id==='disputed'&&!reason) throw Error('请填写异议原因');
    result=await request('reconcile',{month:account.month,digest:account.digest,status:id,reason});
  }
  if (!result.id) throw Error('未收到确认，请刷新后核对');
  sheet.close();
  await getMonth(account.month);
  flash(action==='feeSubmit'?'已提交申请':id==='confirmed'?'已确认月账':'已提交异议');
}
