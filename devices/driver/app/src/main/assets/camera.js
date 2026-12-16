'use strict';
let unknownImage='',numberCrop='', ignoredScan='';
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
  generation++; clearInterval(timer);
  media?.getTracks().forEach(t=>t.stop());
  media=null;
}
function camera(mode,no='') {
  unknownImage=numberCrop=ignoredScan='';backTo=tab;cameraMode=mode;target=no;signImage='';preview='';lastRead='';
  showCamera();
}
function exitCamera() {
  if (signImage || preview) {
    ask('放弃未保存的照片？','离开前可继续拍摄并保存。','leave','放弃并离开');
  } else {go(backTo);setTimeout(sync,0);}
}
function cameraMsg(html) {
  const box=$('#cameraMsg'); if (box) box.innerHTML=html;
}
function cameraSummary(r) {
  return `<div class="camera-order"><div class="row"><b>${esc(r.no)}</b>${btn('cargo','货物详情','link','list',r.no)}</div>
    <div>${shown(r.recipient)} · ${shown(r.goods)} · ${quantity(r)}</div><div>${esc(r.address)}</div>
    ${cameraMode==='scan'?releaseButton(r,true):''}</div>`;
}
function scanFooter() {
  return btn('typed','输入单号','','edit-3')+btn('tab','领取区（'+own().length+'）','primary','inbox','basket');
}
function showCamera() {
  stopLive();
  const scan=cameraMode==='scan',pair=cameraMode==='pair',ret=cameraMode==='receipt',r=find(target);
  const name=pair?'绑定办公室':scan?'连续扫码':ret?'拍回单':'拍照签收';
  const instruction=pair?'请对准博益后台的绑定码':scan?'对准货物的一维条码，扫完继续下一件':ret?'请拍全回单，第 2 张':'请拍全签收单、条码和客户签名';
  root.innerHTML=`<div class="camera"><header>${btn('exit','返回','link','chevron-left')}<h2>${name}</h2>${local()?tag('体验','warn'):'<span></span>'}</header>
    <p class="tip">${instruction}</p>
    <div class="view ${scan?'line':''}">${preview?`<img alt="检查照片" src="${esc(preview)}">`:
       '<video autoplay playsinline muted></video><div class="finder"></div>'}</div>
    <div class="controls"><div id="cameraMsg" role="status">${r?cameraSummary(r):pair?'绑定码由后台生成，五分钟有效':scan?'识别后自动加入领取区，不立即打印':'对准单号，自动识别'}</div>
    <div id="permission"></div>
    ${preview&&!local()&&(ret||r.receipt===false)?'<label class="handover"><input id="personal" type="checkbox">本人签收，送货入户</label>':''}
    ${preview?`<div class="actions">${btn('retake','重拍','','rotate-ccw')}${btn('accept',!ret&&r.receipt!==false?'下一张回单':'确认保存','primary',!ret&&r.receipt!==false?'camera':'check')}</div>`:
      scan?`<div class="actions" id="scanBtns">${scanFooter()}</div>`:pair?'':`<div class="shutterRow">${btn('shoot','拍照','shutter','camera')}</div>`}
    ${local()&&scan?btn('examples','用示例条码练习','link wide','bar-chart-2'):''}
    ${!preview&&!scan&&!ret&&!pair?btn('choose','手动选单','link wide','list'):''}</div></div>`;
  window.scrollTo(0,0);
  if (!preview) startLive();
}
async function startLive() {
  stopLive(); const ticket=generation;
  const video=$('video');
  if (!video || !cameraMode || document.hidden) return;
  try {
    const stream=await navigator.mediaDevices.getUserMedia({audio:false,video:{facingMode:{ideal:'environment'},width:{ideal:1920},height:{ideal:1440}}});
    if (generation!==ticket) {stream.getTracks().forEach(t=>t.stop());return;}
    media=stream;video.srcObject=media;await video.play();
    if (generation!==ticket) return;
    $('#permission').textContent='';
    if (cameraMode!=='receipt') timer=setInterval(readFrame,300);
  } catch {
    if (generation!==ticket) return;
    stopLive();
    $('#permission').innerHTML=`<p>无法打开相机，请允许相机权限并关闭其他拍摄应用。</p>${btn('retry','重试相机','wide','camera')}`;
  }
}
async function takeCode(text) {
  const row=await claim(matchCode(text,state.rows));
  ignoredScan=row.no;
  cameraMsg(`<div class="positive">${ico('check-circle')} 已加入领取区</div>${cameraSummary(row)}`);
  $('#scanBtns').innerHTML=scanFooter();
}
async function readFrame() {
  const v=$('video');
  if (scanning||busy||!media||!v||v.readyState<2||sheet.open) return;
  capture(v,cameraMode==='scan');
  const code=decode(frame,cameraMode==='pair');
  if (cameraMode==='scan' && ignoredScan) {
    if (!code) {
      if (++blankFrames>=5) ignoredScan='';
      return;
    }
    blankFrames=0;
    if (matchCode(code,state.rows)?.no===ignoredScan) return;
    ignoredScan='';
  }
  if (!code || (code===lastRead && Date.now()-lastTime<3500)) return;
  lastRead=code; lastTime=Date.now();
  if (cameraMode==='sign') {
    const r=matchCode(code,ready());
    if (r && (!target || target===r.no)) {
      cameraMsg(`<div class="positive">${ico('check-circle')} 已识别 · ${tail(r)}</div>${cameraSummary(r)}`);
    } else cameraMsg('单号与待送运单不符，请对准本票签收单');
    return;
  }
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
    case 'leave': go(backTo);setTimeout(sync,0);break;
    case 'retry': await startLive();break;
    case 'examples':
      modal('选择示例条码',state.rows.map(r=>btn('example',tail(r)+' · '+r.address,'wide gap','',r.no)).join(''));break;
    case 'typed':
      modal('输入完整运单号',`<label class="search"><input id="manual" placeholder="主单或子单号" maxlength="40" autocomplete="off"></label>${btn('add','加入领取区','wide primary')}`);
      $('#manual').focus();break;
    case 'example':
    case 'add': {
      const code=action==='example'?id:$('#manual').value;
      sheet.close();
      await takeCode(code); break;
    }
    case 'choose':modal('选择本次签收的运单',ready().map(r=>btn('pick',tail(r)+' · '+r.address,'wide gap','',r.no)).join(''));break;
    case 'pick':sheet.close();target=id;showCamera();break;
    case 'askDesk': {
      if(!unknownImage||local())return;
      const id=randomId();
      await storeProof('put',{id,no:'',version:0,profile:state.profile,sign:unknownImage,receipt:null});
      unknownImage=numberCrop='';
      await loadPending();speak('saved');go('home');
      flash('照片已保存，联网后交办公室认单');setTimeout(sync,0);break;
    }
    case 'readNumber': {
      if(!unknownImage||local())return;
      try {
        const reply=await request('recognize',{crop:numberCrop});
        const row=ready().find(r=>r.no===reply.no);
        if(!row)throw Error('未唯一识别本人的待送单');
        target=row.no;preview=unknownImage;sheet.close();showCamera();
        cameraMsg(`<p class="warning">请确认识别的单号</p>${cameraSummary(row)}`);
      } catch(e) {$('#ocrResult').textContent=e.message;}
      break;
    }
    case 'shoot': {
      const v=$('video');
      if (!media||!v||v.readyState<2) throw Error('请等待相机开启');
      capture(v,false);
      const code=decode(frame);
      if (cameraMode==='sign') {
        const match=code?matchCode(code,ready()):null;
        if (code && (!match || (target&&match.no!==target))) throw Error('条码与本票不符，请重新拍摄');
        if (!match && !target) {
          if(local())throw Error('未读清条码，请靠近重拍或手动选单');
          unknownImage=frame.toDataURL('image/jpeg',.89);
          const crop=document.createElement('canvas');
          crop.width=frame.width;crop.height=Math.max(320,Math.floor(frame.height*.45));
          crop.getContext('2d').drawImage(frame,0,(crop.height-frame.height)/2);
          numberCrop=crop.toDataURL('image/jpeg',.85);
          modal('没读清条码',`<img class="evidence" alt="待核照片" src="${esc(unknownImage)}">
            <p id="ocrResult">可将照片中间的单号区域交给后台识别。</p>
            ${btn('readNumber','识别单号','wide primary','search')}${btn('askDesk','交办公室认单','wide gap','send')}
            ${btn('close','重新拍摄','wide gap','camera')}`);
          return;
        }
        target=match?.no||target;
      } else if (code) {
        const other=matchCode(code,state.rows);
        if (other && other.no!==target) throw Error('回单指向另一票，请核对');
      }
      const row=find(target);
      if (!row || !mine(row) || !complete(row) || delivered(row)) throw Error('该单当前不可拍摄，请同步');
      preview=frame.toDataURL('image/jpeg',.89);showCamera();
      if (!code && cameraMode==='sign') cameraMsg(`<p class="warning">条码未读清，请确认运单</p>${cameraSummary(row)}`);
      break;
    }
    case 'retake': preview='';showCamera();break;
    case 'noSecond':
      if (!signImage || find(target)?.receipt!==null) return;
      preview=signImage;signImage='';
      // The office checks the unknown requirement. This never marks a platform signature.
    case 'accept': {
      const r=find(target);
      if (!preview || !r || !mine(r) || delivered(r) || !complete(r)) throw Error('运单或照片发生变化，请核对');
      if (action==='accept' && cameraMode==='sign' && r.receipt!==false) {
        signImage=preview;preview='';cameraMode='receipt';showCamera();
        if (r.receipt) speak('receipt');
        if (r.receipt===null) cameraMsg(`<p class="warning">回单要求待核，若有回单请再拍一张。</p>${cameraSummary(r)}${btn('noSecond','没有回单，交办公室核实','wide gap')}`);
        return;
      }
      const id=randomId();
      await storeProof('put',{id,no:r.no,version:r.version,profile:state.profile,
        sign:signImage||preview,receipt:signImage?preview:null,handover:$('#personal')?.checked?'本人入户':'线下核实'});
      await loadPending();
      window.Driver?.buzz();speak('saved');go('home');
      if (localStorage.getItem('continuous')==='1' && ready().length) camera('sign');
      flash(local()?'体验照片已保存，未上传融辉':'照片已加密保存，联网后传给博益后台');
      setTimeout(sync,0);
      break;
    }
  }
}
window.resumeDriver=()=>{
  if (!initialized) return;
  if (cameraMode && !preview && !media) startLive();
  else if (!cameraMode) sync();
};
document.addEventListener('visibilitychange',()=>document.hidden?stopLive():resumeDriver());
