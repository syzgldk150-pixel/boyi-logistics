'use strict';
let ignoredScan='', liveCode='', liveTime=0, liveMessage='', announced='', lastAnnouncement=0;
let shot={};
const proofCamera=()=>cameraMode==='sign'||cameraMode==='receipt';
const freshLive=()=>Date.now()-liveTime<1100?liveCode:'';
function clearLiveCode() {
  liveCode='';liveTime=0;liveMessage='';
}
let blankFrames=0, timer=0, generation=0, lastRead='', lastTime=0, qrReader, barReader, scanning=false;
const frame=document.createElement('canvas');
function decode(source,qr=false) {
  const z=window.ZXing;
  function reader(kinds) {
    const h=new Map([[z.DecodeHintType.POSSIBLE_FORMATS,kinds],[z.DecodeHintType.TRY_HARDER,true]]);
    const rr=new z.MultiFormatReader();rr.setHints(h);return rr;
  }
  if (!barReader) barReader=reader([z.BarcodeFormat.CODE_128,z.BarcodeFormat.CODE_39]);
  if (!qrReader) qrReader=reader([z.BarcodeFormat.QR_CODE]);
  const rr=qr?qrReader:barReader;
  const bitmap=new z.BinaryBitmap(new z.HybridBinarizer(new z.HTMLCanvasElementLuminanceSource(source)));
  try {return rr.decodeWithState(bitmap).getText();}catch{return '';}finally{rr.reset();}
}
function capture(video,crop) {
  const w=video.videoWidth,h=video.videoHeight;
  const height=crop?Math.floor(h*0.48):h;
  const scale=Math.min(1,(crop?1080:1920)/Math.max(w,height));
  frame.width=w*scale;frame.height=height*scale;
  frame.getContext('2d',{willReadFrequently:true}).drawImage(video,0,(h-height)/2,w,height,0,0,frame.width,frame.height);
}
function stopLive() {
  generation++; clearInterval(timer);clearLiveCode();
  if (proofCamera() && !preview) cameraMsg(liveHint());
  media?.getTracks().forEach(t=>t.stop());
  media=null;
}
function camera(mode,no='') {
  const order=mode==='sign' && no && find(no);
  shot=order?{version:order.version,anchor:basketAnchor(no)}:{batch:mode==='sign'&&!no,anchor:mode==='sign'?basketAnchor():null};
  announced=ignoredScan='';blankFrames=0;lastRead='';
  backTo=tab;cameraMode=mode;target=no;signImage='';preview='';
  showCamera();
}
function returnFromCamera(destination) {
  const anchor=shot.anchor;
  shot={};
  if (anchor) restoreBasket(anchor);
  else go(destination);
  setTimeout(sync,0);
}
function exitCamera() {
  if (signImage || preview) {
    ask('放弃未保存的照片？','离开前可继续拍摄并保存。','leave','放弃并离开');
  } else returnFromCamera(backTo);
}
function cameraMsg(html) {
  const box=$('#cameraMsg'); if (box) box.innerHTML=html;
}
const scanHint='对准主单或子单的一维条码';
function scanSummary(r,code) {
  const child=code!==r.no, suffix=phoneSuffix(r);
  return `<div class="camera-order">
    <div class="row"><b>${child?'主单':'运单'} ${esc(r.no)}</b>${btn('cargo','详情','link','chevron-right',r.no)}</div>
    ${child?`<div class="minor">子单 ${esc(code)}</div>`:''}
    <h3>${esc(r.address||'地址待核')}</h3>
    <div><b>${shown(r.recipient)}</b>${suffix.length===4?` · 电话尾号 ${suffix}`:''}</div>
    <div class="minor">${shown(r.goods)} · ${r.scanStamp?weightText(r):quantity(r)}</div>
  </div>`;
}
function showScanChoice(r) {
  if(shot.choice.live)return showLiveChoice(r);
  $('.scan-camera').classList.add('choosing');
  $('.scan-camera .tip').textContent='核对这票货，接单或跳过后继续扫码';
  cameraMsg(`${scanSummary(r,shot.choice.code)}${dialSummary(r)}
    <div class="actions driver-tools scan-actions">
      ${btn('skipScan','跳过','link quiet','',r.no)}
      ${poolCallButton(r)}
      ${btn('scanClaim','接单','brandBtn','package',r.no)}
    </div>`);
}
function finishScan(no,message) {
  const restart=!!shot.lookup;
  delete shot.choice;
  delete shot.lookup;
  ignoredScan=no;blankFrames=0;
  $('.scan-camera').classList.remove('choosing','warehouse');
  $('.scan-camera .tip').textContent=scanHint;
  cameraMsg(message);
  $('#scanBtns').innerHTML=scanFooter();
  if(restart){window.scrollTo(0,0);startLive();}
}
function scanFooter() {
  const amount=own().filter(r=>!r.signed).length;
  return btn('typed','输入单号','','edit-3')+btn('tab',amount?'已接单（'+amount+' 票）':'查看已接单','primary','inbox','home');
}
function showCamera() {
  stopLive();
  if (proofCamera()) return showProofCamera();
  const scan=cameraMode==='scan',pair=cameraMode==='pair';
  const name=pair?'绑定办公室':shot.focus?'核对到货':'连续扫码';
  const instruction=pair?'请对准博益后台的绑定码':scanHint;
  root.innerHTML=`<div class="camera${scan?' scan-camera':''}"><header>${btn('exit','返回','link','chevron-left')}<h2>${name}</h2>${local()?tag('体验','warn'):'<span></span>'}</header>
    <p class="tip">${instruction}</p>
    <div class="view ${scan?'line':''}"><video autoplay playsinline muted></video><div class="finder"></div></div>
    <div class="controls"><div id="cameraMsg" role="status">${pair?'绑定码由后台生成，五分钟有效':canLiveScan()?'扫一张子单查整票，核对后再接单':'扫码后可先打电话，点「接单」才会接单'}</div>
    <div id="permission"></div>
    ${scan?`<div class="actions" id="scanBtns">${scanFooter()}</div>`:''}
    ${local()&&scan?btn('examples','用示例条码练习','link wide','bar-chart-2'):''}</div></div>`;
  window.scrollTo(0,0);
  if(!shot.focus)startLive();
}
async function startLive() {
  if(shot.lookup||shot.focus||shot.review)return;
  stopLive(); const ticket=generation;
  const video=$('video');
  if (!video || !cameraMode || document.hidden) return;
  try {
    const stream=await navigator.mediaDevices.getUserMedia({audio:false,video:{facingMode:{ideal:'environment'},width:{ideal:1920},height:{ideal:1440}}});
    if (generation!==ticket) {stream.getTracks().forEach(t=>t.stop());return;}
    media=stream;video.srcObject=media;await video.play();
    if (generation!==ticket) return;
    $('#permission').textContent='';
    timer=setInterval(readFrame,300);
  } catch {
    if (generation!==ticket) return;
    stopLive();
    $('#permission').innerHTML=`<p>无法打开相机，请允许相机权限并关闭其他拍摄应用。</p>${btn('retry','重试相机','wide','camera')}`;
  }
}
async function takeCode(text) {
  if(cameraMode!=='scan'||shot.choice||shot.review)return;
  const code=text.trim().toUpperCase(), r=matchCode(code,state.rows);
  if(canLiveScan()&&warehouseMain(code))return lookupScan(code);
  if(!r)throw Error('未匹配到唯一运单，请核对主单号或返回同步清单');
  checkClaimable(r);
  // Keep the decision across camera restarts, including a trip to the system dialer.
  shot.choice={no:r.no,version:r.version,profile:state.profile,code,suffix:phoneSuffix(r)};
  delete shot.undo;
  showScanChoice(r);
}
function scanCandidate(id) {
  const choice=shot.choice;
  const r=choice&&(choice.live||matchCode(choice.code,state.rows));
  if(cameraMode!=='scan'||locked||!r||choice.profile!==state.profile||choice.no!==id||
      !matchesTask(choice,r)||choice.suffix!==phoneSuffix(r)||(r.owner&&!choice.live)||delivered(r))
    throw Error('运单已变化，请跳过并返回同步清单');
  return r;
}
async function changeScan(id,undo=false,mode='claim') {
  const r=undo?find(id):scanCandidate(id);
  if(undo&&(cameraMode!=='scan'||locked||!r||shot.undo?.no!==id||
      shot.undo.profile!==state.profile||shot.undo.stamp!==printStamp(r)))
    throw Error('货物状态已变，请同步核对');
  if(syncing)throw Error('正在同步，请稍后再试');
  try {
    if(undo) {
      await releaseOrder(r,shot.undo.stamp);
      delete shot.undo;
      finishScan(id,'已取消接单，请扫下一票或手动输入单号');
      return;
    }
    const code=shot.choice.code,alreadyMine=!!r.owner;
    const row=shot.choice.live?await claimScan(r,mode):await claim(r);
    const message=mode==='confirm'?'已上报办公室，可派送':mode==='wait'?'接单成功，等待到齐':
      alreadyMine?'已核对到齐，可派送':'接单成功';
    if(shot.focus){returnFromCamera(backTo);flash(message);return;}
    if(!alreadyMine)shot.undo={no:row.no,stamp:printStamp(row),profile:state.profile};
    finishScan(row.no,`<div class="row"><div class="positive">${ico('check-circle')} ${message}</div>
      ${alreadyMine?'':releaseButton(row,true)}</div>${scanSummary(row,code)}`);
  } catch(e) {
    if(cameraMode!=='scan')throw e;
    if(!undo&&shot.choice?.live&&e.code==='CONFLICT') {
      delete shot.choice;
      liveDisplay('请重新核对');
      cameraMsg(`<b>${esc(id)}</b><p class="warning">${esc(e.message)}</p>
        <div class="actions">${btn('skipScan',shot.focus?'返回送货':'跳过','link')}
          ${btn('refreshScan','刷新到货','primary','refresh-cw')}</div>`);
      return;
    }
    // The server may already have applied the write. Do not offer to submit it again.
    shot={review:true};
    $('.scan-camera').classList.add('choosing');
    $('.scan-camera .tip').textContent='请先同步清单，核对这票货的状态';
    cameraMsg(`<b>${esc(id)} · ${undo?'撤销':'接单'}未确认</b>
      <p class="warning">${esc(e.message)}</p>${btn('exit','返回同步清单','wide primary','refresh-cw')}`);
  }
}
async function readFrame() {
  const v=$('video');
  if (scanning||busy||shot.choice||shot.review||!media||!v||v.readyState<2||sheet.open) {
    if (proofCamera() && liveMessage && !freshLive()) {clearLiveCode();cameraMsg(liveHint());}
    return;
  }
  capture(v,cameraMode==='scan');
  if (proofCamera()) return readProofFrame();
  const code=decode(frame,cameraMode==='pair');
  if (cameraMode==='scan' && ignoredScan) {
    if (!code) {
      if (++blankFrames>=5) ignoredScan='';
      return;
    }
    blankFrames=0;
    if ((warehouseMain(code.trim().toUpperCase())||matchCode(code,state.rows)?.no)===ignoredScan) return;
    ignoredScan='';
  }
  if (!code || (code===lastRead && Date.now()-lastTime<3500)) return;
  lastRead=code; lastTime=Date.now();
  scanning=busy=true;
  try {
    if (cameraMode==='pair') {
      if (!code.startsWith('BOYI2|')) throw Error('请扫描办公室配对码');
      const result=await request('pair',{qr:code,expected:hasUploads() && !local()?state.profile:''});
      await signedIn(result);
    } else await takeCode(code);
  } catch(e) {cameraMsg(`<p class="warning">${esc(e.message)}</p>`);}
  finally {scanning=busy=false;}
}
async function cameraAction(action,id) {
  switch(action) {
    case 'exit': exitCamera();break;
    case 'leave': returnFromCamera(backTo);break;
    case 'retry': await startLive();break;
    case 'examples':
      modal('选择示例条码',state.rows.map(r=>btn('example',tail(r)+' · '+r.address,'wide gap','',r.no)).join(''));break;
    case 'scanClaim': await changeScan(id);break;
    case 'scanWait': await changeScan(id,false,'wait');break;
    case 'refreshScan':
      if(cameraMode==='scan'&&shot.lookup)await lookupScan(shot.lookup);
      break;
    case 'askArrival': askArrival(id);break;
    case 'confirmArrival': await changeScan(id,false,'confirm');break;
    case 'skipScan':
      if(cameraMode!=='scan')break;
      if(shot.focus)return returnFromCamera(backTo);
      if(shot.choice?.no===id||shot.lookup)finishScan(shot.choice?.no||warehouseMain(shot.lookup),'已跳过，请扫下一票');
      break;
    case 'typed':
      modal('输入完整运单号',`<label class="search"><input id="manual" aria-label="主单或子单号" placeholder="主单或子单号" maxlength="40" autocomplete="off"></label>${btn('add','查看运单','wide primary')}`);
      $('#manual').focus();break;
    case 'example':
    case 'add': {
      const code=action==='example'?id:$('#manual').value;
      sheet.close();
      await takeCode(code); break;
    }
    default: if (proofCamera()) await proofAction(action,id);
  }
}
window.resumeDriver=()=>{
  if (!initialized) return;
  if (cameraMode && !preview && !media) startLive();
  else if (!cameraMode) sync();
};
document.addEventListener('visibilitychange',()=>document.hidden?stopLive():resumeDriver());

// ZXing 的整图解码命中第一个码便返回。沿多条扫描线继续读到行尾，
// 同一主单的子码只算一票，按下快门后再对两个方向加密采样。
function photoCodes(source,final=false) {
  const z=window.ZXing, found=new Set();
  const hints=new Map([[z.DecodeHintType.POSSIBLE_FORMATS,[z.BarcodeFormat.CODE_128,z.BarcodeFormat.CODE_39]]]);
  const reader=new z.MultiFormatOneDReader(hints);
  function scanLine(y,line) {
    for (let pass=0;pass<4;pass++) {
      let result;
      try {result=reader.decodeRow(y,line,hints);} catch {return;}
      found.add(result.getText().trim().toUpperCase());
      const points=result.getResultPoints(),end=Math.ceil(points[points.length-1].getX());
      if (!(end>0 && end<line.getSize()-64)) return;
      // The last result point lies inside the stop symbol. Clear through its
      // trailing quiet zone, otherwise ZXing can mistake the residue for a new start.
      const limit=Math.min(line.getSize(),end+Math.ceil(2*(end-points[0].getX())/result.getText().length));
      let cut=end,widest=0;
      for (let x=end;x<limit;) {
        const white=line.getNextUnset(x),next=line.getNextSet(white);
        if (next-white>widest) {widest=next-white;cut=white;}
        x=next+1;
      }
      if (cut>=line.getSize()-64) return;
      line.getBitArray().fill(0,0,Math.floor(cut/32));
      for (let x=cut-cut%32;x<cut;x++) if (line.get(x)) line.flip(x);
    }
  }
  function scan(canvas) {
    const bitmap=new z.BinaryBitmap(new z.HybridBinarizer(new z.HTMLCanvasElementLuminanceSource(canvas)));
    const lines=final?48:18;
    for (let i=1;i<lines;i++) {
      const y=Math.floor(canvas.height*i/lines);
      let row;
      try {row=bitmap.getBlackRow(y,null);} catch {continue;}
      scanLine(y,row.clone());
      row.reverse();scanLine(y,row);
    }
  }
  scan(source);
  if (final) {
    const rotated=document.createElement('canvas');
    rotated.width=source.height;rotated.height=source.width;
    const ctx=rotated.getContext('2d');
    ctx.translate(rotated.width,0);ctx.rotate(Math.PI/2);ctx.drawImage(source,0,0);
    scan(rotated);
    if (!found.size) {
      const single=decode(source);
      if (single) found.add(single.trim().toUpperCase());
    }
  }
  return [...found];
}
function documentCodes(codes) {
  const mains=new Set(),receipts=new Set();
  for (const text of codes) {
    const main=/^((?:R\d{11}|RC\d{10}|200\d{7}))(?:\d{4})?$/.exec(text);
    if (main) mains.add(main[1]);
    else if (/^H[A-Z0-9-]+$/.test(text)) receipts.add(text);
  }
  return {mains:[...mains],receipts:[...receipts]};
}
function blockedReason(row) {
  if (!row) return '未在清单中找到该单，请核对单号';
  if (row.signed) return '这票已经签收，请换下一票';
  if (row.owner!=='me') return row.owner?'这票已被其他司机接单':'这票还未接单，请先接单';
  // Only an already captured sign photo may finish its receipt/confirmation
  // across midnight. No new ticket can be started from yesterday's snapshot.
  if (!currentDeliveryDay(row)&&!(signImage&&target===row.no&&shot.version===row.version&&
      shot.profile===state.profile&&shot.day&&shot.day!==stationDay()))
    return '已跨日，请退出相机同步今日清单';
  if (row.no===target && shot.version!=null && shot.version!==row.version) return '运单已更新，请退出并同步后重新拍摄';
  if (delivered(row)) return '这票已经拍过，请换下一票';
  if (!complete(row)) return '货物还未到齐，暂不能签收';
  return row.issue?'这票有异常，请先联系办公室':'';
}
function identifyPhoto(codes) {
  const {mains,receipts}=documentCodes(codes);
  if (mains.length>1) return {error:'画面里有多票运单，请只拍一票'};
  const no=mains[0],h=receipts[0];
  if (cameraMode==='receipt') {
    const r=find(target);
    if (receipts.length>1 || (no && no!==target) ||
        (h && r?.receiptCode && r.receiptCode!==h) ||
        (h && state.rows.some(row=>row.no!==target && row.receiptCode===h))) {
      return {error:'回单与本票不符，请换成本票回单'};
    }
    const error=blockedReason(r);
    if (error) return {error};
    return h && r.receiptCode===h?{key:h,row:r}:{};
  }
  if (!no) return {error:h?'这是回单，请先拍签收单':''};
  const row=matchCode(no,state.rows);
  const error=blockedReason(row);
  if (error) return {error};
  if (receipts.length>1 || (h&&row.receiptCode&&row.receiptCode!==h))
    return {error:'签收单上的回单号不一致，请只拍本票'};
  if (target && target!==no) return {error:'拍错运单，请对准本票签收单'};
  return {key:no,row};
}
function announceProof(key) {
  if (key!==announced || Date.now()-lastAnnouncement>4500) {
    window.Driver?.buzz?.();speak('recognized');
  }
  announced=key;lastAnnouncement=Date.now();
}
function proofFocus(r) {
  return `<div class="proof-focus">${esc(shot.anchor?tail(r):r.no)} · ${shown(r.recipient)}</div>`;
}
function liveHint() {
  if (cameraMode==='receipt') return '请拍全回单和条码';
  const r=find(target);
  return r?proofFocus(r)+'请对准本票签收单':'对准签收单，自动识别';
}
function readProofFrame() {
  const {key,row,error}=identifyPhoto(photoCodes(frame));
  liveCode=key||'';liveTime=Date.now();
  const message=key||error||'empty';
  if (message===liveMessage) return;
  liveMessage=message;
  if (key) {
    announceProof(key);
    const detail=cameraMode==='sign'?`<div class="live-cargo">
      <b>${shown(row.recipient)}</b><span>${shown(row.goods)}</span><strong>${row.total} 件</strong>
      </div><div class="live-address">${shown(row.address)}</div>`:'';
    cameraMsg(`<div class="positive">${ico('check-circle')} 已识别 · ${esc(tail(row))}</div>${detail}`);
  } else if (error) {
    const expected=cameraMode==='sign'&&find(target);
    cameraMsg((expected?proofFocus(expected):'')+`<strong class="warning">${esc(error)}</strong>`);
  } else cameraMsg(liveHint());
}

function proofSummary(row) {
  const phone=String(row.phone||'').replace(/\D/g,'');
  const hint=phone.length>=4?'电话尾号 '+phone.slice(-4):row.phoneHint||'电话待核';
  const need=row.receipt===true?'需要回单':row.receipt===false?'无需回单':'回单待核';
  return `<div class="proof-summary">
    <div class="row"><bdi>${esc(row.no)}</bdi>${tag(need,row.receipt===false?'':'warn')}</div>
    <div class="row"><b>${shown(row.recipient)}</b><span>${esc(hint)}</span></div>
    <strong>${shown(row.address)}</strong>
    <div>${shown(row.goods)} · ${quantity(row)}</div>
    ${charges(row)}
    ${row.detailError?'<p class="warning">费用详情读取失败，请联系办公室核实。</p>':''}
  </div>`;
}
function photoTile(type,label,img) {
  return `<div><button type="button" data-act="zoomProof" data-id="${type}" aria-label="放大${label}"><img alt="${label}" src="${esc(img)}"></button>
    ${btn('retake','重拍'+label,'wide','rotate-ccw',type)}</div>`;
}
function showProofCamera() {
  const ret=cameraMode==='receipt', r=find(target);
  const name=ret?'拍回单':'拍照签收';
  const title=preview?shot.problem?'核对照片':'确认签收':name;
  const header=`<header>${btn('exit','返回','link','chevron-left')}<h2>${title}</h2>${local()?tag('体验','warn'):'<span></span>'}</header>`;
  const warning=message=>`<p class="warning" role="status">${esc(message)}</p>`;
  let body;
  if (!preview) {
    const step=ret?(r?.receipt===null?'回单要求待核':'第 2 张 · 拍回单'):
      r?.receipt===true&&!shot.receipt?'第 1 张 · 拍签收单':'拍签收单';
    const instruction=ret?(r?.receipt===null?'有回单请再拍一张':'拍全回单和条码'):'拍全纸张、条码和客户签名';
    const help=ret && !shot.receipt && r?.receipt===null?btn('noSecond','没有回单，交办公室核实','wide gap'):'';
    body=`<p class="tip"><b>${step}</b>${instruction}</p>
      <div class="view"><video autoplay playsinline muted></video><div class="finder"></div></div>
      <div class="controls">
        ${ret&&r?'<div class="saved-sign">签收单已拍好</div>'+proofFocus(r):''}
        <div id="cameraMsg" class="${ret?'':'sign-hint'}" role="status">${liveHint()}</div>
        <div id="permission"></div>
        ${ret?btn('retake','重拍签收单','link wide','rotate-ccw','sign'):
          r?.receipt===true&&!shot.receipt?'<div class="more-paper">还要拍 1 张回单</div>':''}
        <div class="shutterRow">${btn('shoot','拍照','shutter','camera')}</div>${help}
      </div>`;
  } else if (shot.problem) {
    body=`<div class="view"><img alt="待核照片" src="${esc(preview)}"></div>
      <div class="controls">${shot.anchor&&r?proofFocus(r):''}${warning(shot.problem)}
      ${btn('retake','重新拍摄','wide primary','camera',cameraMode)}
      ${shot.desk?btn('askDesk','交办公室认单','wide gap','send'):''}
      ${shot.retry?btn('readNumber','再试一次文字识别','link wide','search'):''}</div>`;
  } else {
    const reasons=[];
    if (shot.source==='ocr') reasons.push('仅识别到文字，交办公室核对。');
    if (shot.source==='manual'||shot.source==='preview') reasons.push('照片条码不清，交办公室核对。');
    if (shot.uncertain) reasons.push(shot.receipt?'回单归属无法确认，交办公室核对。':'回单要求待核，交办公室核实。');
    body=`<div class="proof-photos">${photoTile('sign','签收单',signImage)}${shot.receipt?photoTile('receipt','回单',shot.receipt):''}</div>
      <div class="controls">${proofSummary(r)}${reasons.length?warning(reasons.join('')):''}
      <div class="proof-submit">
        ${btn('accept','本人签收并入户 · 确认上传','brandBtn wide','check')}
        ${btn('otherHandover','其他签收情况','wide')}
      </div></div>`;
  }
  root.innerHTML=`<div class="camera proof-camera ${preview?'frozen':''}">${header}${body}</div>`;
  window.scrollTo(0,0);
  if (!preview) startLive();
}
function rejectPhoto(message,desk=false,retry=false) {
  shot.problem=message;
  shot.desk=desk && !local() && !signImage;
  shot.retry=retry && !local();
  showCamera();
}
function matchSign(row,source) {
  const error=blockedReason(row);
  if (error) return rejectPhoto(error);
  if ((target && target!==row.no) || (shot.hint && shot.hint!==row.no)) {
    return rejectPhoto('识别出的单号不一致，请重新拍摄或交办公室核实。',true);
  }
  if (shot.receipt && preview===shot.receipt) return rejectPhoto('两张照片相同，请另拍签收单');
  target=row.no;
  shot.source=source;
  shot.profile=state.profile;shot.day=stationDay();
  shot.version=row.version;
  shot.problem='';
  signImage=preview;
  if (row.receipt!==false && !shot.receipt && !shot.skipped) {
    cameraMode='receipt';preview='';
    speak('receipt');
  }
  showCamera();
}
async function recognizePhoto() {
  const row=find(shot.hint||target);
  let message='条码未读清，请重拍或交办公室核实。';
  if (!local() && navigator.onLine) {
    const crop=document.createElement('canvas');
    crop.width=frame.width;crop.height=Math.min(frame.height,Math.max(320,Math.floor(frame.height*.45)));
    crop.getContext('2d').drawImage(frame,0,(crop.height-frame.height)/2);
    const ticket=shot,photo=preview,profile=state.profile;
    rejectPhoto('条码未读清，正在识别单号文字…');
    try {
      const reply=await request('recognize',{crop:crop.toDataURL('image/jpeg',.85)});
      if (ticket!==shot || cameraMode!=='sign' || !preview) return;
      const recognized=typeof reply.no==='string'?matchCode(reply.no,state.rows):null;
      if (!recognized) return rejectPhoto('文字未能匹配唯一运单，请重拍或交办公室核实。',true);
      return matchSign(recognized,'ocr');
    } catch(e) {
      if (e.expired) {
        // The login gate has already cleared the view. A draft never uploads on its own.
        await saveCapture({id:randomId(),profile,no:'',version:0,sign:photo,receipt:null,
          blocked:'DRAFT',error:'登录失效，请先核对照片',manual:true,source:'manual'});
        await loadPending();
        shot={};flash('登录已失效，照片已暂存，请登录后在「我的」中核对。',true);
        return;
      }
      if (ticket!==shot || cameraMode!=='sign' || !preview) return;
      if (e.code==='OCR_CONFLICT'||e.code==='RETAKE') return rejectPhoto(e.message,true);
      message='未能识别单号。'+e.message;
    }
  } else if (!navigator.onLine) message='手机离线，照片可先保存，联网后交办公室认单。';
  // A recent preview or an explicitly selected task is only a review hint.
  if (row && !blockedReason(row)) return matchSign(row,shot.hint?'preview':'manual');
  rejectPhoto(message,true,true);
}

async function shootProof() {
  const video=$('video');
  if (!media||!video||video.readyState<2) throw Error('请等待相机开启');
  const hint=freshLive();
  capture(video,false);
  preview=frame.toDataURL('image/jpeg',.89);
  stopLive();
  shot.problem='';
  const result=identifyPhoto(photoCodes(frame,true));
  if (result.error) return rejectPhoto(result.error);
  if (cameraMode==='sign') {
    shot.hint=hint;
    if (!result.row) return recognizePhoto();
    if (!hint) announceProof(result.key);
    return matchSign(result.row,'barcode');
  }
  if (preview===signImage) return rejectPhoto('两张照片相同，请另拍回单');
  if (result.key && !hint) announceProof(result.key);
  shot.receipt=preview;
  shot.uncertain=!result.key || find(target)?.receipt!==true;
  showCamera();
}
async function finishProof(desk,personal) {
  if (!preview || (desk?!shot.desk:!!shot.problem)) return;
  const r=find(target);
  if (!desk && (!signImage || blockedReason(r) || shot.version!==r.version || (r.receipt===true && !shot.receipt))) {
    throw Error('运单或照片发生变化，请核对');
  }
  const manual=desk || !currentDeliveryDay(r) || !personal || shot.source!=='barcode' || !!shot.uncertain;
  const capture=shot;
  if (!capture.id) capture.id=randomId();
  try {
    await saveCapture({id:capture.id,no:desk?'':r.no,version:desk?0:r.version,profile:state.profile,
      sign:desk?preview:signImage,receipt:desk?null:capture.receipt||null,
      source:desk?'manual':capture.source,manual,handover:personal?'本人入户':'线下核实'});
  } catch(e) {capture.id='';throw e;}
  await loadPending();
  window.Driver?.buzz?.();speak('saved');
  returnFromCamera('home');
  if (capture.batch && backTo==='home' && !desk && localStorage.getItem('continuous')==='1' && ready().length) camera('sign');
  flash(local()?'体验照片已保存，未上传融辉':manual?'照片已加密保存，联网后交办公室核对':'照片已加密保存，联网后自动上传');
}
async function proofAction(action,id) {
  switch(action) {
    case 'shoot': await shootProof();break;
    case 'retake':
      if (id==='receipt' && !signImage) return;
      cameraMode=id==='receipt'?'receipt':'sign';
      shot.problem='';preview='';showCamera();break;
    case 'zoomProof':
      modal(id==='sign'?'签收单':'回单',`<img class="evidence" alt="放大照片" src="${esc(id==='sign'?signImage:shot.receipt)}">`);
      break;
    case 'noSecond':
      if (!signImage || find(target)?.receipt!==null || shot.receipt) return;
      shot.uncertain=shot.skipped=true;preview=signImage;showCamera();break;
    case 'readNumber':
      if (preview && shot.retry) await recognizePhoto();
      break;
    case 'askDesk': await finishProof(true,false);break;
    case 'accept': await finishProof(false,true);break;
    case 'otherHandover':
      ask('其他签收情况','代收、未入户等情况将交办公室核实。','reviewHandover','确认上传，交办公室核实');break;
    case 'reviewHandover': await finishProof(false,false);break;
  }
}
