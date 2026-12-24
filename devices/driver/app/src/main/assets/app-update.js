'use strict';

// Only the signed-in device can fetch an update. The bridge owns the download
// endpoint, file and installer. Never hand it a server-supplied URL or path.
const appUpdates=(()=>{
  let nextCheck=0, session=-1, prompted=0, checking=null, offer=null, installing=false;
  const supported=()=>typeof window.Driver?.versionCode==='function' && typeof Driver.installUpdate==='function';
  const signedIn=()=>initialized&&!locked&&!welcome&&!local()&&supported()&&Driver.hasSession?.(state.profile)!==false;
  const filteringPool=()=>filter!=='all'||$('#query:focus')||window.scrollY>0;
  const idle=manual=>!document.hidden&&!sheet.open&&!cameraMode&&!contactSend&&!syncing&&
    (manual||((tab==='home'&&!printPicks.size)||(tab==='pool'&&!query&&!filteringPool()))&&!busy&&!networkError&&!state.printChecks?.length);
  function parseRelease(value) {
    if(value===null)return null;
    const {packageName,versionCode,versionName,size,sha256,notes}=value;
    if(packageName!=='cn.boyi.driver'||!Number.isSafeInteger(versionCode)||versionCode<1||versionCode>2100000000||
      typeof versionName!=='string'||!/^\d+\.\d+\.\d+$/.test(versionName)||versionName.length>32||
      !Number.isSafeInteger(size)||size<1||size>64*1024*1024||
      typeof sha256!=='string'||!/^[a-f0-9]{64}$/.test(sha256)||
      typeof notes!=='string'||Array.from(notes).length>300)throw Error('版本信息不完整');
    return {packageName,versionCode,versionName,size,sha256,notes};
  }
  function panel(title,content) {
    sheet.innerHTML=`<section id="appUpdate"><h2 id="sheetTitle">${esc(title)}</h2>${content}</section>`;
    if(!sheet.open)sheet.showModal();
  }
  function promptUpdate() {
    const {versionName,size,notes}=offer;
    const mb=Math.max(0.1,size/1048576).toFixed(1);
    panel('博益派送有新版本',`<p class="update-version">${esc(versionName)} · ${mb} MB</p>
      ${notes.trim()?`<p class="update-notes">${esc(notes.trim())}</p>`:''}
      <p class="minor">下载后请在手机上确认安装，无需卸载旧版。</p>
      <div class="actions">${btn('close','稍后')}${btn('installUpdate','立即更新','brandBtn','download')}</div>`);
  }
  async function check(manual=false,retry=false) {
    if(!signedIn()||installing)return;
    if(!idle(manual)) {
      if(manual)flash('正在同步，请稍后再检查更新');
      return;
    }
    const generation=loginGeneration, requestedTab=tab;
    if(session!==generation) {session=generation;nextCheck=prompted=0;checking=null;}
    if(!manual&&(checking||Date.now()<nextCheck))return;
    if(manual)flash('正在检查更新…');
    if(!checking)checking=request('app-update');
    const job=checking;
    const current=()=>requestedTab===tab&&generation===loginGeneration&&signedIn()&&idle(manual);
    try {
      const result=await job;
      if(!current())return;
      const release=parseRelease(result.release);
      nextCheck=Date.now()+15*60*1000;
      const installed=Driver.versionCode();
      if(!Number.isSafeInteger(installed)||installed<1)throw Error('无法获取当前版本');
      if(!release||release.versionCode<=installed) {
        if(manual)flash(release?'已是最新版本':'暂未发布更新');
        return;
      }
      if(!manual&&prompted===release.versionCode)return;
      prompted=release.versionCode;
      const same=retry&&offer?.sha256===release.sha256&&offer.versionCode===release.versionCode;
      offer=release;
      if(manual)$('#notice').hidden=true;
      promptUpdate();
      if(same)start();
    } catch {
      if(!current())return;
      nextCheck=Date.now()+5*60*1000;
      if(manual)flash('暂时无法检查更新，请稍后重试',true);
    } finally {
      if(checking===job)checking=null;
    }
  }
  function start() {
    if(installing||!offer||!sheet.open||!$('#appUpdate'))return;
    if(session!==loginGeneration||!signedIn())throw Error('请重新登录后再检查更新');
    installing=true;
    panel('正在下载新版',`<progress max="100" value="0" aria-label="下载进度"></progress>
      <p id="appUpdateStatus" role="status">已下载 0%</p><p class="minor">下载完成后，手机会提示安装。</p>
      ${btn('cancelUpdate','取消下载','wide')}`);
    try {Driver.installUpdate(JSON.stringify(offer));}
    catch {onDriverUpdate('error',0,'无法开始下载，请稍后重试。');}
  }
  function cancel() {
    const button=$('#appUpdate [data-act="cancelUpdate"]');
    if(!installing||!button||button.disabled)return;
    button.disabled=true;
    button.textContent='正在取消…';
    Driver.cancelUpdate();
  }
  window.onDriverUpdate=(status,percent,message)=>{
    if(!installing)return;
    const done=status==='installing'||status==='cancelled';
    if(done||status==='error')installing=false;
    if(!sheet.open||!$('#appUpdate')||session!==loginGeneration)return;
    if(done)sheet.close();
    else if(status==='error') {
      panel('更新未完成',`<p>${esc(message||'下载失败，请检查网络后重试。')}</p>
        <div class="actions">${btn('close','稍后')}${btn('retryUpdate','重试','brandBtn','refresh-cw')}</div>`);
    } else if(status==='permission') {
      panel('允许安装新版','<p>请在手机设置中打开「允许来自此来源的应用」，然后返回博益派送继续安装。</p>');
    } else if(status==='downloading'&&$('#appUpdateStatus')) {
      const progress=Math.min(100,Math.max(0,Math.floor(percent)||0));
      if(progress===100)$('#appUpdate [data-act="cancelUpdate"]')?.remove();
      $('#appUpdate progress').value=progress;
      $('#appUpdateStatus').textContent=progress===100?'下载完成，正在校验…':'已下载 '+progress+'%';
    }
  };
  sheet.addEventListener('cancel',e=>{if(installing){e.preventDefault();cancel();}});
  return {supported,check,start,cancel,inProgress:()=>installing};
})();
