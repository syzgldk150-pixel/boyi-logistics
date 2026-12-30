'use strict';
// Contact events and signature photos share encrypted storage, but never share an upload endpoint.
let contacts=[], contactSend=null, contactDraft=null;
const hasUploads=()=>pending.length>0||contacts.length>0;
const waitingReport=r=>contacts.find(c=>c.kind==='contact'&&c.no===r.no&&c.version===r.version);
const problemDescriptions={
  '电话不通':'收货人电话不通，暂未送达。',
  '收货人要求延迟派送':'收货人要求延迟派送，暂未送达。'
};
const officeReasons=['客户拒收','地址有误','货物异常'];
const contactReasons=[...Object.keys(problemDescriptions),...officeReasons];
const reportText=entry=>entry.target==='recipient'?problemDescriptions[entry.reason]||'':'';
// Older clients saved contact-only notes without authorising an external problem report.
const problemReport=entry=>entry?.kind==='contact' && (entry.submitProblem===true || typeof entry.description==='string');
const waitingForProblemUpgrade=entry=>problemReport(entry) && state.problemReportProtocol!==1;
const upgradeHint='说明和截图已加密保存在手机，等待后台升级。';
const contactLabels={recipient:'收货人',sender:'发货人',senderSite:'发货网点'};
function numbersFor(r,role) {
  if(!mine(r))return [];
  const numbers=role==='recipient'?[r.phone]:r[role+'Phones'];
  return Array.isArray(numbers)?numbers.filter(n=>typeof n==='string'&&/^\+?[0-9]{5,15}$/.test(n)):[];
}
const phoneSuffix = r => String(r.phoneHint||'').replace(/\D/g,'').slice(-4);
const otherDial = r => r.recipientDials?.find(d=>!d.mine);
function dialSummary(r) {
  const calls=r.recipientDials;
  if(!calls?.length)return '';
  const recent=otherDial(r)||calls[0];
  const line=d=>{
    const status={opened:'已打开拨号',failed:'未打开拨号',pending:'已点拨号'}[d.state];
    return `<div class="dial-line"><b>${d.mine?'我':esc(d.name)}</b><span>${esc(d.at)}</span>
      <span>${esc(status)} · 点过 ${esc(d.count)} 次</span></div>`;
  };
  const style='dial-summary'+(recent.mine?' self':'');
  if(calls.length===1)return `<div class="${style}">${line(recent)}</div>`;
  return `<details class="${style}"><summary>${line(recent)}
    <span>共 ${calls.length} 人点过拨号 ${ico('chevron-down',16)}</span></summary>
    ${calls.filter(d=>d!==recent).map(line).join('')}</details>`;
}
function contactRows(r,roles=['recipient']) {
  return roles.filter(role=>mine(r)||role==='recipient').map(role=>{
    const suffix=phoneSuffix(r);
    const prompt=mine(r)?'电话待核':'暂无可拨打的电话';
    const poolCall=!r.owner && suffix.length===4?
      btn('poolCall','拨打 · 尾号 '+suffix,'link pool-call','phone',r.no):'';
    const held=role==='recipient'&&mine(r)&&waitingForProblemUpgrade(waitingReport(r));
    const phones=numbersFor(r,role).map((number,i)=>btn('call',number,'link contact-number','phone',r.no+'|'+role+'|'+i));
    return `<div class="contact"><span><small>${contactLabels[role]}</small> <b>${shown(r[role])}</b></span>
      <div class="numbers">${phones.join('')||poolCall||`<span class="minor">${esc(prompt)}</span>`}</div></div>
      ${role==='recipient'?dialSummary(r):''}
      ${held?`<p class="warning">${upgradeHint}</p>`:''}`;
  }).join('');
}
function issueLabel(entry) {
  return entry.target&&entry.target!=='recipient'?contactLabels[entry.target]+' · '+entry.reason:entry.reason;
}
function applyPendingReports() {
  for (const row of own()) {
    const report=waitingReport(row);
    if(report&&!row.proof)row.issue=issueLabel(report);
  }
}
async function flushContacts() {
  if(local()||locked) return;
  if(contactSend) return contactSend;
  contactSend=(async()=>{
    const held=new Set(),seen=new Set();
    let problem;
    // Keep dial -> report order per assignment. A rejected ticket cannot stall a different ticket.
    while(!locked) {
      // A driver may finish the report while its dial is still being acknowledged.
      const entry=contacts.find(item=>!seen.has(item.id));
      if(!entry)break;
      seen.add(entry.id);
      if(waitingForProblemUpgrade(entry))continue;
      const key=entry.no+'|'+entry.version;
      if(entry.blocked||held.has(key)) {
        held.add(key);
        if(!entry.blocked&&entry.dialId&&contacts.some(c=>c.id===entry.dialId&&c.blocked))
          await rejectUpload(entry,'CONFLICT','对应拨号记录未获确认，请联系办公室');
        continue;
      }
      try {
        const reply=await request('contact',entry);
        if(reply.id!==entry.id)throw Error('联系记录尚未确认');
        if(problemReport(entry) && reply.problemReportProtocol!==1)
          throw Error('后台尚未确认问题说明和截图，记录已保留在手机，请联系办公室核对');
        await storeProof('delete',entry.id);
        contacts=contacts.filter(c=>c.id!==entry.id);
        if(entry.kind==='contact' && reply.active===false)flash('已记录，派送状态已变化，请同步核对');
      } catch(e) {
        held.add(key);problem=e;
        if(e.code&&e.code!=='PROBLEM_BUSY')await rejectUpload(entry,e.code,e.message);
        if(e.expired)break;
      }
    }
    if(problem)throw problem;
  })();
  try {await contactSend;} finally {contactSend=null;}
}
function sendContacts() {
  flushContacts().catch(e=>{networkError=e.message;}).finally(()=>{
    if(!cameraMode&&!sheet.open&&!busy&&!$('#query:focus'))render();
  });
}
function contactEvent(r,kind) {
  return {kind,id:randomId(),no:r.no,version:r.version,profile:state.profile,at:Date.now()};
}
async function saveContact(entry) {
  if(local())return;
  await storeProof('put',entry);
  await loadPending();
  sendContacts();
}
function contactChoices(r,role) {
  const choices=(heading,reasons,group='')=>`<p class="minor reason-heading">${heading}</p>
    <div class="contact-choices ${group}">${reasons.map(reason=>btn('reason',reason,'wide','',r.no+'|'+reason)).join('')}</div>`;
  if(role&&role!=='recipient')return choices('交办公室处理',['电话不通']);
  return choices('提交融辉问题件 · 需通话截图',Object.keys(problemDescriptions),'report-reasons')+
    choices('交办公室处理',officeReasons);
}
async function dialFromPool(r) {
  const preview=cameraMode==='scan'&&r&&shot.choice?.live===r;
  if(!r||r.owner||(!preview&&(!inPool(r)||poolWarning()))||delivered(r))throw Error('这票已不在待派，请同步清单');
  if(local())return flash('练习模式不会拨出电话，也不会接单');
  if(state.poolDialProtocol!==1)throw Error('请先同步清单，若仍无法拨号请联系办公室更新后台');
  const entry={...contactEvent(r,'dial'),target:'recipient',poolDial:true};
  flash('正在获取收货人电话…');
  const reply=await request('contact',{...entry,...(preview?scanFields(r):{}),seenOther:otherDial(r)?.lastId||''});
  $('#notice').hidden=true;
  const current=preview?scanCandidate(r.no):find(r.no);
  if(!current||(!preview&&(!inPool(current)||poolWarning()))||delivered(current)||!matchesTask(entry,current)||
     reply.id!==entry.id||!matchesTask(entry,reply))throw Error('待派清单已变化，请刷新后再拨打');
  if(reply.changed) {
    if(!Array.isArray(reply.recipientDials)||!reply.recipientDials.some(d=>!d.mine&&d.lastId))
      throw Error('拨号记录已变化，请同步清单');
    current.recipientDials=reply.recipientDials;
    if(!preview)persist();
    if(cameraMode==='scan')showScanChoice(scanCandidate(r.no));
    else render();
    modal('同事刚点过拨号',`<p>${shown(current.recipient)} · ${esc(current.no)}</p>${dialSummary(current)}
      <p class="minor">请先和同事核对，避免重复联系。拨号记录不代表电话已接通。</p>
      <div class="actions">${btn('close','暂不拨打','primary')}${btn('poolCall','仍要拨打','','phone',r.no)}</div>`);
    return;
  }
  const suffix=phoneSuffix(current);
  if(typeof reply.phone!=='string'||!/^\+?[0-9]{5,15}$/.test(reply.phone)||
     suffix.length!==4||!reply.phone.endsWith(suffix))throw Error('收货人电话已变化，请同步清单后再拨打');
  if(document.hidden)throw Error('请回到接单页重新拨打');
  // Never persist the returned number. Only the outcome may need an offline retry.
  entry.opened=!!window.Driver?.open('tel:'+reply.phone);
  try {await saveContact(entry);}
  catch {flash('拨号结果未能保存，请检查手机存储空间',true);}
  if(!entry.opened)throw Error('未能打开拨号，请检查手机拨号应用');
}
async function dial(id) {
  const [no,role='recipient',index='0']=id.split('|'),r=find(no);
  const phone=r&&Object.keys(contactLabels).includes(role)&&numbersFor(r,role)[Number(index)];
  if(!phone)throw Error('暂无可拨打的电话');
  const entry={...contactEvent(r,'dial'),target:role};
  entry.opened=!local()&&!!window.Driver?.open('tel:'+phone);
  let warning='';
  try {await saveContact(entry);}
  catch {warning='本机未能保存拨号记录，请检查存储空间。';}
  if(locked)return;
  contactDraft={no,version:r.version,target:role,dialId:warning?null:entry.id};
  const hint=local()?'练习模式不会拨出电话':entry.opened?'通话结束后，可在这里登记异常。':'未能打开拨号，请检查手机。';
  modal('联系'+contactLabels[role],`<p>${shown(r[role])} · ${esc(phone)}<br>${esc(no)}</p>
    <p>${hint}</p>${warning?`<p class="warning">${warning}</p>`:''}
    ${btn('close','返回派送','primary wide','check')}
    ${!delivered(r)&&!waitingReport(r)?contactChoices(r,role):''}`);
}
function chooseReason(r) {
  if(!r||!mine(r)||delivered(r)||waitingReport(r))throw Error('请同步核对这票货物');
  contactDraft={no:r.no,version:r.version,target:'recipient'};
  modal('选择未送达原因',`<p>${esc(r.no)} · ${esc(r.recipient)}</p>${contactChoices(r)}`);
}
function editReport(id) {
  const [no,reason]=id.split('|'),r=find(no);
  if(!r||!mine(r)||delivered(r)||waitingReport(r)||!contactReasons.includes(reason))throw Error('请同步核对这票货物');
  if(contactDraft&&(contactDraft.no!==no||contactDraft.version!==r.version))throw Error('接单已变化，请同步清单');
  const role=contactDraft?.target||'recipient';
  if(role!=='recipient' && reason!=='电话不通')throw Error('请核对联系对象');
  contactDraft={...contactEvent(r,'contact'),target:role,dialId:contactDraft?.dialId||null,reason};
  const text=reportText(contactDraft);
  const upgrade=text&&!local()&&state.problemReportProtocol!==1;
  const submit=local()?'模拟提交（不上传）':text?'提交融辉问题件':'提交给办公室';
  const note=!text?'截图选填。提交后暂停派送，可在「送货」中恢复。':
    local()?'练习模式不会上传说明或截图。':'将把说明和截图上传融辉，提交后暂停派送。';
  modal(issueLabel(contactDraft),`<section class="contact-report">
    <b>${esc(no)} · ${shown(r[role])}</b>
    <p class="minor">${shown(r.address)}</p>
    ${text?`<label for="contact-description" class="report-label">
        <b>问题说明（可修改）</b><span id="contact-length">${[...text].length}/200</span>
      </label>
      <textarea id="contact-description" rows="2" required aria-describedby="report-help contact-error">${esc(text)}</textarea>
      <div id="report-help" class="minor">可用手机键盘语音输入，最多 200 字。</div>`:''}
    <input hidden type="file" id="contact-file" accept="image/png,image/jpeg,image/webp">
    <img id="contact-preview" alt="通话截图预览" hidden>
    <div class="actions">${btn('pickScreen',text?'选择通话截图（必填）':'选择通话截图','wide','image')}</div>
    <p class="hint">${esc(note)}请遮住截图中的无关号码。</p>
    ${upgrade?'<p class="warning">后台待升级。点击提交后先加密保存在手机，升级后自动提交融辉。</p>':''}
    <p id="contact-error" role="alert"></p>
    ${btn('saveReport',submit,'wide primary','check',no)}</section>`);
  sheet.scrollTop=0;
}
document.addEventListener('input',event=>{
  if(event.target.id!=='contact-description')return;
  const count=[...event.target.value.trim()].length;
  $('#contact-length').textContent=count+'/200';
  $('#contact-error').textContent=count>200?'问题说明最多 200 字，请精简。':'';
});
async function imageForOffice(file,minEdge) {
  const url=URL.createObjectURL(file);
  try {
    if(!['image/png','image/jpeg','image/webp'].includes(file.type)||file.size>16000000)throw Error();
    const image=new Image();image.src=url;await image.decode();
    const scale=Math.min(1,1920/Math.max(image.naturalWidth,image.naturalHeight));
    const canvas=document.createElement('canvas');
    canvas.width=Math.round(image.naturalWidth*scale);canvas.height=Math.round(image.naturalHeight*scale);
    if(Math.min(canvas.width,canvas.height)<minEdge)throw Error();
    const context=canvas.getContext('2d');
    context.fillStyle='white';context.fillRect(0,0,canvas.width,canvas.height);
    context.drawImage(image,0,0,canvas.width,canvas.height);
    const jpeg=canvas.toDataURL('image/jpeg',0.89);
    if(!jpeg.startsWith('data:image/jpeg;')||jpeg.length>5300000)throw Error();
    return jpeg;
  } finally {URL.revokeObjectURL(url);}
}
async function prepareScreen(input) {
  const file=input.files?.[0], draft=contactDraft;
  if(!file||!draft)return;
  const submit=$('[data-act="saveReport"]'), pick=$('[data-act="pickScreen"]'), error=$('#contact-error');
  submit.disabled=pick.disabled=true;
  error.textContent='';
  // Never send an earlier screenshot if the replacement fails to decode.
  delete draft.screen;
  $('#contact-preview').hidden=true;
  $('#contact-preview').removeAttribute('src');
  $('[data-act="removeScreen"]')?.remove();
  pick.textContent=reportText(draft)?'选择通话截图（必填）':'选择通话截图';
  try {
    const jpeg=await imageForOffice(file,150);
    if(draft!==contactDraft||!input.isConnected)return;
    draft.screen=jpeg;
    $('#contact-preview').src=jpeg;$('#contact-preview').hidden=false;
    pick.textContent='重新选择';
    if(!$('[data-act="removeScreen"]'))pick.insertAdjacentHTML('afterend',btn('removeScreen','移除截图','link'));
    submit.scrollIntoView({block:'nearest'});
  } catch {error.textContent='截图无法使用，请重新选择清晰的图片。';}
  finally {input.value='';submit.disabled=pick.disabled=false;}
}
async function saveReport(no) {
  const r=find(no),entry=contactDraft;
  if(!entry||entry.no!==no||!r||entry.version!==r.version||!mine(r)||delivered(r)||waitingReport(r))
    throw Error('派送状态已变化，请同步核对');
  if(reportText(entry)) {
    const text=$('#contact-description')?.value.trim();
    if(!text)throw Error('请填写问题说明，可用手机键盘语音输入。');
    if([...text].length>200)throw Error('问题说明最多 200 字，请精简。');
    if(/[\x00-\x08\x0b\x0c\x0e-\x1f]/.test(text))throw Error('问题说明中有无效字符，请修改。');
    if(!entry.screen)throw Error('请先选择通话截图，再提交问题件。');
    entry.description=text;
    // Only this explicit submission authorises forwarding. Never infer consent when replaying old notes.
    if(!local())entry.submitProblem=true;
  }
  const anchor=basketAnchor(no);
  entry.at=Date.now();
  await saveContact(entry);
  r.issue=issueLabel(entry);persist();
  contactDraft=null;
  if(anchor)restoreBasket(anchor);
  else go('home');
  flash(local()?'已模拟登记，未上传':waitingForProblemUpgrade(entry)?upgradeHint:
    problemReport(entry)?'已加密保存在手机，待提交融辉。请在「送货」查看结果。':'已保存在手机，联网后同步给办公室');
}
document.addEventListener('change',e=>{if(e.target.id==='contact-file')prepareScreen(e.target);});
sheet.addEventListener('close',()=>{if(!sheet.open){contactDraft=null;sheet.replaceChildren();}});
