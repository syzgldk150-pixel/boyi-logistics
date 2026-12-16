'use strict';
// Contact events and signature photos share encrypted storage, but never share an upload endpoint.
let contacts=[], contactSend=null, contactDraft=null;
const hasUploads=()=>pending.length>0||contacts.length>0;
const waitingReport=r=>contacts.find(c=>c.kind==='contact'&&c.no===r.no&&c.version===r.version);
const contactReasons=['电话不通','收货人要求延迟派送','联系不上','客户拒收','改天送','地址有误','货物异常'];

function applyPendingReports() {
  for (const row of own()) {
    const report=waitingReport(row);
    if(report&&!row.proof)row.issue=report.reason;
  }
}
async function flushContacts() {
  if(local()||locked) return;
  if(contactSend) return contactSend;
  contactSend=(async()=>{
    while(contacts.length&&!locked) {
      const entry=contacts[0];
      const reply=await request('contact',entry);
      if(reply.id!==entry.id)throw Error('联系记录尚未确认');
      await storeProof('delete',entry.id);
      contacts=contacts.filter(c=>c.id!==entry.id);
      if(entry.kind==='contact' && reply.active===false)flash('已记录，派送状态已变化，请同步核对');
    }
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
function contactChoices(r,afterDial=false) {
  const reasons=afterDial?contactReasons.slice(0,2):contactReasons;
  return reasons.map(reason=>btn('reason',reason,'wide gap','',r.no+'|'+reason)).join('');
}
async function dial(r) {
  if(!r||!mine(r)||!r.phone)throw Error('暂无可拨打的电话');
  const entry=contactEvent(r,'dial');
  entry.opened=!local()&&!!window.Driver?.open('tel:'+r.phone.replace(/\s/g,''));
  let warning='';
  try {await saveContact(entry);}
  catch {warning='本机未能保存拨号记录，请检查存储空间。';}
  if(locked)return;
  contactDraft={no:r.no,dialId:warning?null:entry.id};
  const hint=local()?'练习模式不会拨出电话':entry.opened?'通话结束后，可在这里登记异常。':'未能打开拨号，请检查手机。';
  modal('联系收货人',`<p>${esc(r.recipient)} · ${esc(r.phone)}<br>${esc(r.no)}</p>
    <p>${hint}</p>${warning?`<p class="warning">${warning}</p>`:''}
    ${btn('close','返回派送','primary wide','check')}
    ${!delivered(r)&&!waitingReport(r)?contactChoices(r,true):''}`);
}
function chooseReason(r) {
  contactDraft=null;
  modal('选择未送达原因',`<p>${esc(r.no)} · ${esc(r.recipient)}</p>${contactChoices(r)}`);
}
function editReport(id) {
  const [no,reason]=id.split('|'),r=find(no);
  if(!r||!mine(r)||delivered(r)||waitingReport(r)||!contactReasons.includes(reason))throw Error('请同步核对这票货物');
  const dialId=contactDraft?.no===no?contactDraft.dialId:null;
  contactDraft={...contactEvent(r,'contact'),dialId,reason};
  modal(reason,`<section class="contact-report"><b>${esc(no)}</b>
    <p>${shown(r.recipient)} · ${esc(r.address)}</p>
    <input hidden type="file" id="contact-file" accept="image/png,image/jpeg,image/webp">
    <img id="contact-preview" alt="通话截图预览" hidden>
    <div class="actions">${btn('pickScreen','选择通话截图','wide','image')}</div>
    <p class="hint">截图选填。请只保留本次联系信息，遮住其他人的号码。</p>
    <p id="contact-error" role="alert"></p>
    ${btn('saveReport',local()?'模拟提交':'提交给办公室','wide primary','check',no)}</section>`);
}
async function prepareScreen(input) {
  const file=input.files?.[0], draft=contactDraft;
  if(!file||!draft)return;
  const submit=$('[data-act="saveReport"]'), pick=$('[data-act="pickScreen"]'), error=$('#contact-error');
  submit.disabled=pick.disabled=true;
  error.textContent='';
  const url=URL.createObjectURL(file);
  try {
    if(!['image/png','image/jpeg','image/webp'].includes(file.type)||file.size>16000000)throw Error();
    const image=new Image();image.src=url;await image.decode();
    if(draft!==contactDraft||!input.isConnected)return;
    const scale=Math.min(1,1920/Math.max(image.naturalWidth,image.naturalHeight));
    const canvas=document.createElement('canvas');
    canvas.width=Math.round(image.naturalWidth*scale);canvas.height=Math.round(image.naturalHeight*scale);
    if(Math.min(canvas.width,canvas.height)<150)throw Error();
    const context=canvas.getContext('2d');
    context.fillStyle='white';context.fillRect(0,0,canvas.width,canvas.height);
    context.drawImage(image,0,0,canvas.width,canvas.height);
    const jpeg=canvas.toDataURL('image/jpeg',0.89);
    if(!jpeg.startsWith('data:image/jpeg;')||jpeg.length>5300000)throw Error();
    draft.screen=jpeg;
    $('#contact-preview').src=jpeg;$('#contact-preview').hidden=false;
    pick.textContent='重新选择';
    if(!$('[data-act="removeScreen"]'))pick.insertAdjacentHTML('afterend',btn('removeScreen','移除截图','link'));
  } catch {error.textContent='截图无法使用，请重新选择清晰的图片。';}
  finally {URL.revokeObjectURL(url);input.value='';submit.disabled=pick.disabled=false;}
}
async function saveReport(no) {
  const r=find(no),entry=contactDraft;
  if(!entry||entry.no!==no||!r||entry.version!==r.version||!mine(r)||delivered(r)||waitingReport(r))
    throw Error('派送状态已变化，请同步核对');
  entry.at=Date.now();
  await saveContact(entry);
  r.issue=entry.reason;persist();
  contactDraft=null;
  go('basket');
  flash(local()?'已模拟登记，未上传':'已保存在手机，联网后同步给办公室');
}
document.addEventListener('change',e=>{if(e.target.id==='contact-file')prepareScreen(e.target);});
sheet.addEventListener('close',()=>{if(!sheet.open){contactDraft=null;sheet.replaceChildren();}});
