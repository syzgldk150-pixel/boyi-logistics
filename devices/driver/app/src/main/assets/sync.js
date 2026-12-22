'use strict';
// Keep unresolved requests inside the encrypted driver snapshot across process restarts.
function printCheck(r) {
  return state.printChecks?.find(batch=>batch.orders.some(o=>matchesTask(o,r)));
}
function forgetPrint(requestId) {
  state.printChecks=(state.printChecks||[]).filter(b=>b.requestId!==requestId);
  persist();
}
async function checkPrint(batch) {
  const {requestId,orders}=batch;
  const answer=await request('print-status',{requestId,orders});
  if(answer.requestId!==requestId||!Array.isArray(answer.rows)||answer.rows.length!==orders.length||
    !orders.every(o=>answer.rows.some(x=>matchesTask(x,o)&&typeof x.found==='boolean')))
    throw Error('未能核对这批打印结果，请先检查出纸情况');
  if(answer.rows.every(x=>x.found)) {
    for(const item of answer.rows) {
      const r=find(item.no);
      if(r&&mine(r)&&matchesTask(item,r)) {
        r.print=item.print;r.printReason=item.printReason;
      }
    }
    forgetPrint(requestId);
    return;
  }
  // Only the same request can be replayed. An older job is not a receipt for this one.
  batch.retry=answer.rows.every(x=>!x.found);
  persist();
}
async function retryPrint(no) {
  const r=find(no), batch=r&&printCheck(r);
  if(!batch||syncing||!batch.retry)throw Error('请先同步当前打印状态');
  await checkPrint(batch);
  if(!printCheck(r)) {render();flash('已查到原打印记录，无需重复提交');return;}
  if(!batch.retry) throw Error('打印结果不完整，请联系办公室');
  const rows=batch.orders.map(o=>find(o.no));
  if(!rows.every((item,i)=>item&&matchesTask(batch.orders[i],item)&&printEligible(item,batch.reprint,batch)))
    throw Error('原批次运单已变化，请联系办公室核对');
  await transact('print',rows,batch.reprint,'',batch);
  render();flash('已按原请求提交，请核对出纸');
}
async function saveCapture(photo) {
  // The rejected original survives storage errors and cancelled retakes.
  const old=pending.filter(p=>photo.no&&matchesTask(p,photo)&&p.blocked==='RETAKE');
  const record=local()?photo:{id:photo.id,encrypted:vault(JSON.stringify(photo),true)};
  const db=await proofDB;
  await new Promise((resolve,reject)=>{
    const tx=db.transaction('pending','readwrite'), table=tx.objectStore('pending');
    table.put(record);
    for(const p of old) table.delete(p.id);
    tx.oncomplete=resolve;
    tx.onabort=()=>reject(Error('保存失败，请检查手机剩余空间'));
  });
}
async function rejectUpload(p,blocked,error) {
  p.blocked=blocked;
  p.error=error;
  await storeProof('put',p);
}
async function uploadPhotos() {
  for(const p of pending) {
    if(locked||cameraMode||document.hidden)break;
    if(p.blocked)continue;
    const row=find(p.no);
    if(p.no&&(!row||!mine(row)||!matchesTask(p,row))) {
      await rejectUpload(p,'STALE_TASK','运单已取消或改派，请联系办公室核对');
      continue;
    }
    if(row&&!row.proof&&(!complete(row)||row.issue)) {
      await rejectUpload(p,'TASK_BLOCKED','货物未齐或已暂停派送，请联系办公室核对');
      continue;
    }
    try {
      const ack=await request('proof',p);
      if(ack.id!==p.id)throw Error('办公室未确认照片');
      if(row) {
        row.proof=row.hasProof=true;row.retakeReason='';
        if(ack.state)row.proofState=ack.state;
      } else if(ack.state==='unmatched') {
        state.unmatched=state.unmatched||[];
        if(!state.unmatched.some(item=>item.id===p.id))
          state.unmatched.push({id:p.id,at:ack.at||new Date().toLocaleString('zh-CN',{hour12:false})});
      }
      persist();
      await storeProof('delete',p.id);
    } catch(e) {
      networkError=e.message;
      if(locked)break;
      if(e.code)await rejectUpload(p,e.code,e.message);
      else break;
    }
  }
}
async function sync() {
  if(locked||local()||syncing||busy||cameraMode||sheet.open||document.hidden)return;
  syncing=true;
  try {
    let contactError='';
    try {await flushContacts();}catch(e){contactError=e.message;}
    if(locked)return;
    const list=await request('list');
    if(locked)return;
    const upgraded=state.problemReportProtocol!==1&&list.problemReportProtocol===1;
    update(list);
    if(upgraded&&contacts.some(problemReport)){
      try {await flushContacts();} catch(e){contactError=e.message;}
      if(locked)return;
    }
    if(contactError)networkError=contactError;
    for(const batch of state.printChecks||[]) {
      batch.orders=batch.orders.filter(o=>own().some(r=>matchesTask(o,r)));
      if(!batch.orders.length) {
        forgetPrint(batch.requestId);
        continue;
      }
      try {await checkPrint(batch);}catch(e){networkError=e.message;if(locked)return;}
    }
    // Older servers ignore assisted matching and cannot verify H-coded receipts.
    if(list.proofProtocol===2)await uploadPhotos();
    else if(pending.some(p=>!p.blocked))networkError='后台尚未支持回单核验，照片已保存在手机，尚未上传';
    await loadPending();
  } catch(e) {networkError=e.message;}
  finally {
    syncing=false;
    if(!cameraMode&&!sheet.open&&!busy) {
      if($('#query:focus')&&!locked) {
        // Keep the keyboard and selection intact while updating the entire list summary.
        $('.sync').textContent=syncText();
        $('.sync').classList.toggle('warning',!!networkError);
        for(const [id,label] of poolFilters())$('[data-act=filter][data-id='+id+']').textContent=label;
        $('.pool-tools button:last-child').outerHTML=poolSortButton();
        $('#cards').innerHTML=listCards();
      } else render();
    }
  }
}
function transferStatus() {
  const blocked=[...pending,...contacts].filter(p=>p.blocked);
  const toSend=[...pending,...contacts].filter(p=>!p.blocked);
  const waiting=state.unmatched||[];
  const text=[blocked.length?'上传未成功 '+blocked.length+' 条':'',
    toSend.length?'本机待上传 '+toSend.length+' 条':'',
    waiting.length?'待办公室认单 '+waiting.length+' 张':''].filter(Boolean).join(' · ');
  return text?btn('transfers',text,'wide notice-action',blocked.length?'alert-circle':'upload-cloud'):'';
}
function pendingList() {
  const records=[...pending,...contacts].map(p=>{
    const row=find(p.no);
    const retry=p.blocked==='RETAKE'&&row&&mine(row)&&matchesTask(p,row)&&canDeliver(row);
    const name=p.kind==='dial'?'拨号记录':p.kind==='contact'?'联系异常':'签收照片';
    return '<article class="upload-item"><b>'+esc(p.no||'待认单')+' · '+name+'</b>'+
      (p.blocked?'<p class="warning">'+esc(p.error)+'</p>':tag(local()?'已保存':waitingForProblemUpgrade(p)?'后台升级后补传':'待传','warn'))+
      '<div class="actions">'+(!p.kind?btn('review',p.blocked==='DRAFT'?'核对照片':'查看照片','','image',p.id):'')+
      (retry?btn('photo','重新拍照','primary','camera',p.no):
        p.blocked?btn('settled','已线下核实','','check',p.id):'')+'</div></article>';
  });
  for(const item of state.unmatched||[])records.push('<p>待办公室认单 · '+esc(item.at)+'</p>');
  return records.join('')||'<p>无待传记录</p>';
}
async function resolveLocal(id) {
  const item=[...pending,...contacts].find(p=>p.id===id&&p.blocked);
  if(!item||syncing)throw Error('请同步后核实记录');
  await storeProof('delete',id);
  await loadPending();
  sheet.close();render();setTimeout(sync,0);
}
