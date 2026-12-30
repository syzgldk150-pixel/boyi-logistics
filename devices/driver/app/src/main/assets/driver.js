'use strict';
const $ = s => document.querySelector(s);
const root=$('#root'), sheet=$('#sheet');
const esc = s => String(s ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const ico = (name,size=21) => feather.icons[name].toSvg({width:size,height:size,'stroke-width':1.9,'aria-hidden':'true'});
const btn = (action, label, style='', icon='', id='', disabled=false) =>
  `<button type="button" data-act="${action}" data-id="${esc(id)}" class="${style}" ${disabled?'disabled':''}>${icon?ico(icon):''}${esc(label)}</button>`;
const tag = (s,kind='') => `<span class="tag ${kind}">${esc(s)}</span>`;
const tail = r => '尾号 '+r.no.slice(-4);
const mine = r => r.owner==='me'&&currentDeliveryDay(r);
const local = () => state.profile==='demo';
function vault(value,encrypt) {
  const output=window.Driver?.vault?.(value,encrypt);
  if (!output) throw Error('手机加密存储不可用，请联系办公室');
  return output;
}
let state=demoRun(), account=null, road=null, locked=false, welcome=false;
function recover() {
  const cache=localStorage.getItem('runV2');
  if (cache) {
    state=JSON.parse(vault(cache,false));
    delete state.poolOrder; // Before 2.4 the public list also saved route rankings.
    locked=localStorage.getItem('loginExpired')==='1'||window.Driver?.hasSession?.(state.profile)===false;
  }
  else {
    const previous=JSON.parse(localStorage.getItem('run')||'null');
    if (previous?.profile==='demo') {
      const sample=demoRun();
      state={...previous,signPublication:sample.signPublication,
        rows:previous.rows.map(r=>({...sample.rows.find(x=>x.no===r.no),...r}))};
    }
    else if (previous) networkError='旧版清单已隔离，旧照片请联系办公室核对';
    welcome=!!window.Driver;
  }
}
let tab='home', filter='all', query='', order='';
let busy=false, syncing=false, noticeTimer, networkError='', pending=[], initialized=false;
let cameraMode='', target='', preview='', signImage='', media=null, backTo='home';
const persist = () => {
  if (local()) localStorage.setItem('run',JSON.stringify(state));
  else localStorage.setItem('runV2',vault(JSON.stringify(state),true));
};
const find = no => state.rows.find(r=>r.no===no);
const own = () => state.rows.filter(mine);
const matchesTask = (item,r) => item.no===r.no&&item.version===r.version;
const hasLocal = r => pending.some(p=>matchesTask(p,r)&&!p.blocked);
const delivered = r => r.signed || r.hasProof || r.proof || hasLocal(r);
function toRetake(r) {
  if (delivered(r)) return '';
  const rejected=pending.find(p=>matchesTask(p,r)&&p.blocked==='RETAKE');
  return r.retakeReason || rejected?.error || (rejected || r.proofState==='retake'?'请重新拍照':'');
}
const canDeliver = r => complete(r) && !r.issue && !delivered(r);
// A returned photo can be taken again without sending the driver back to that address.
const ready = () => own().filter(canDeliver);
const routeReady = () => own().filter(r=>inScope(r,'pending'));
const available = () => poolWarning()?[]:state.rows.filter(inPool);
let scope='all';
const scopeNames={all:'已接单',signed:'已签收',pending:'待送达',check:'需处理'};
const printAttention=r=>!delivered(r)&&(printCheck(r)||['unknown','failed'].includes(r.print));
const needsCheck=r=>!r.signed&&!!(toRetake(r)||laterPhoto(r)||printAttention(r)||
  [...contacts,...pending].some(p=>p.blocked&&matchesTask(p,r)));
function inScope(r,key) {
  switch(key) {
    case 'signed': return !!r.signed;
    case 'pending': return canDeliver(r)&&!toRetake(r)&&!laterPhoto(r);
    case 'check': return needsCheck(r);
    default: return !r.signed;
  }
}
const basketRows=()=>own().filter(r=>inScope(r,scope));
const printPicks=new Map(), noPaper=new Map();
const printStamp=r=>JSON.stringify([r.version,r.print,r.print==='unknown'?r.printReason:'']);
const confirmedNoPaper=r=>r.print==='unknown'&&noPaper.get(r.no)===printStamp(r);
const printAvailable=(r,original)=>mine(r)&&!laterPhoto(r)&&!r.issue&&!toRetake(r)&&!delivered(r)&&
  printCheck(r)===original;
function printEligible(r,repeat,original) {
  if(!printAvailable(r,original))return false;
  if(!repeat)return !r.print;
  if(r.print!=='unknown')return ['queued','demo','failed'].includes(r.print);
  // Only a replay with the same request ID can carry a previous confirmation.
  return original?original.orders.some(o=>matchesTask(o,r)&&o.confirmedNoPaper===true):confirmedNoPaper(r);
}
const freshPrint=r=>printEligible(r,false);
const canReprint=r=>printEligible(r,true);
const printable=r=>freshPrint(r)||canReprint(r);
const picked=r=>printPicks.get(r.no)===printStamp(r)&&printable(r);
const speak = event => { if (localStorage.getItem('mute')!=='1') window.Driver?.speak?.(event); };
function flash(message,fail=false) {
  const node=$('#notice');
  node.textContent=message;
  node.className=fail?'error':'';
  node.hidden=false;
  clearTimeout(noticeTimer);
  noticeTimer=setTimeout(()=>node.hidden=true,fail?5400:2700);
}
function modal(title, content) {
  sheet.innerHTML=`<div class="row"><h2 id="sheetTitle">${esc(title)}</h2>${btn('close','关闭','link')}</div>${content}`;
  if (!sheet.open) sheet.showModal();
}
function ask(title,info,action,label,no) {
  modal(title,`<p>${esc(info)}</p>${btn(action,label,'primary wide','',no)}`);
}
let seq=0, loginGeneration=0;
const waiters=new Map();
window.onOffice=(id,text)=>{
  const done=waiters.get(id);
  if (done) {waiters.delete(id); done(JSON.parse(text));}
};
async function request(action, data={}) {
  if (!window.Driver) throw Error('请在安卓 APP 中连接办公室');
  const requestProfile=state.profile, session=loginGeneration;
  const reply=await new Promise(resolve=>{
    waiters.set(++seq,resolve);
    Driver.send(seq,action,JSON.stringify(data));
  });
  if (session!==loginGeneration||requestProfile!==state.profile)throw Error('账号已变化，请重新同步');
  if (reply.expired) {
    loginGeneration++;
    profileSummary=null;
    localStorage.setItem('loginExpired','1');
    const draft=action!=='recognize'&&proofCamera()&&!shot.id&&(signImage||preview)?{
      id:randomId(),profile:state.profile,no:signImage?target:'',version:signImage?shot.version:0,
      sign:signImage||preview,receipt:shot.receipt||null,source:'manual',manual:true,
      blocked:'DRAFT',error:'登录失效，照片未上传，请先核对'}:null;
    locked=true;account=null;road=null;clearRoutePlan(true);
    go('home');shot={};
    if(draft) {
      await saveCapture(draft);
      await loadPending();
    }
  }
  if (reply.error) throw Object.assign(Error(reply.error),{code:reply.code,expired:reply.expired});
  if(locked&&!['login','pair'].includes(action))throw Error('登录已失效，请重新登录');
  return reply;
}
function update(reply, pairing=false, printingBatch=false) {
  if (!Array.isArray(reply.rows) || !reply.profile || reply.profile==='demo' ||
      (!pairing && reply.profile!==state.profile)) throw Error('办公室返回的清单不匹配，请重新绑定');
  if (!pairing && reply.rows.some(r=>mine(r)&&!r.signed&&!r.physicalConfirmed&&complete(r)&&!complete(find(r.no)||{}))) {
    speak('arrived');flash('有货已到齐，请到「送货」查看');
  }
  if(pairing){loginGeneration++;profileSummary=null;localStorage.removeItem('loginExpired');}
  if(!pairing||reply.profile===state.profile) reply.printChecks=state.printChecks||[];
  if(!printingBatch)noPaper.clear();
  locked=false;state=reply;
  mergeDeliveryProgress();
  applyPendingReports();
  state.updated=Date.now();
  persist();
  networkError='';
}
const proofDB = new Promise((resolve,reject)=>{
  const db=indexedDB.open('boyi-photos',1);
  db.onupgradeneeded=()=>db.result.createObjectStore('pending',{keyPath:'id'});
  db.onsuccess=()=>resolve(db.result);
  db.onerror=()=>reject(Error('相机存储不可用'));
});
async function storeProof(method,value) {
  if (method==='put' && !local()) value={id:value.id,encrypted:vault(JSON.stringify(value),true)};
  const db=await proofDB;
  return new Promise((resolve,reject)=>{
    const tx=db.transaction('pending',method==='getAll'?'readonly':'readwrite');
    const table=tx.objectStore('pending');
    const req=method==='getAll'?table.getAll():table[method](value);
    tx.oncomplete=()=>resolve(req.result);
    tx.onabort=()=>reject(Error('照片未保存，请检查手机剩余空间'));
  });
}
async function loadPending() {
  const saved=(await storeProof('getAll')).filter(p=>!local() || !p.encrypted)
    .map(p=>p.encrypted?JSON.parse(vault(p.encrypted,false)):p).filter(p=>p.profile===state.profile);
  contacts=saved.filter(p=>p.kind==='dial'||p.kind==='contact').sort((a,b)=>a.at-b.at||Number(a.kind==='contact')-Number(b.kind==='contact'));
  pending=saved.filter(p=>!p.kind);
  applyPendingReports();
}
// Decide once at launch. Never jump pages after a claim, sync or scan.
function landingTab() {
  return own().some(r=>!r.signed)||hasUploads()||state.unmatched?.length||
    state.printChecks?.length||trip().back?'home':'pool';
}
function syncButton() {
  const time=state.updated?new Date(state.updated).toLocaleString('zh-CN',{
    month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false})+' 同步':'等待同步';
  const status=networkError?'同步异常':time;
  return `<button type="button" data-act="refresh" class="link sync-now" aria-label="大祥S站 ${esc(status)}，点击同步清单">
    <span>大祥S站<small class="${networkError?'sync-error':'sync'}">${esc(status)}</small></span>
    ${ico('refresh-cw',21)}</button>`;
}
function syncWarning() {
  return networkError?`<div class="sync warning" role="alert">${esc(networkError)} · 以下为手机保存的清单</div>`:'';
}
function base(body) {
  const tabs=[['pool','接单','package'],['home','送货','truck'],['route','路线','navigation'],['more','我的','user']];
  const active=tab==='account'?'more':tab;
  const parent=tab==='account'?'more':null;
  const showSync=!local()&&active!=='more';
  const name=showSync&&state.name?`<small class="driver-name">${esc(state.name)}</small>`:'';
  const brand=parent?btn('parent','返回'+tabs.find(([key])=>key===parent)[1],'link parent','arrow-left'):
    `<div class="brand"><img src="assets/boyi-logistics-logo-7e1f2994.webp" alt=""><span>博益派送${name}</span></div>`;
  const tools=active==='more'?'<span class="station">大祥S站</span>':local()?
    btn('login','练习 · 登录','link mode','log-in'):syncButton();
  const syncNote=showSync?`<div id="syncAlert">${syncWarning()}</div>`:'';
  return `<div class="workspace"><header class="app-bar">${brand}${tools}</header>
    <main class="${tab}-main">${syncNote}${body}</main>
    <nav aria-label="工作页面">${tabs.map(([t,n,i])=>`<button data-act="tab" data-id="${t}" ${t===active?'aria-current="page"':''}>
      <span>${ico(i,25)}</span>${n}</button>`).join('')}</nav></div>`;
}
// The same controls and list reflow without recreating inputs or ticket state on resize.
function taskPanes(tools, list) {
  return `<div class="task-panes"><div class="task-tools">${tools}</div>
    <div class="task-list">${list}</div></div>`;
}
const shown = value => value==null || String(value).trim()==='' ? '待核' : esc(value);
function quantity(r) {
  if(r.scanStamp||r.scanClaim)return liveQuantity(r);
  const total=Number.isInteger(r.total)&&r.total>0?r.total:'待核';
  const arrived=Number.isInteger(r.arrived)?r.arrived:'待核';
  return '共 '+total+' 件 · 已到 '+arrived+' 件';
}
function arrive(r) {
  if(r.physicalConfirmed)return tag(r.arrivalReview?'已点齐 · 已上报':'已点齐 · 已核实','ok');
  if (!Number.isInteger(r.arrived)||!Number.isInteger(r.total)||r.total<1||r.arrived<0||r.arrived>r.total) return tag('件数待核','warn');
  return tag(complete(r)?'已到齐':'未到齐',complete(r)?'ok':'warn');
}
function charge(label,value) {
  const raw=String(value??'').trim();
  const valid=/^\d+(?:\.\d+)?$/.test(raw);
  const [yuan,fen='']=raw.split('.');
  const text=valid?'¥'+yuan+'.'+fen.padEnd(2,'0').replace(/^(\d{2}\d*?)0+$/,'$1'):'待核';
  return `<div class="charge ${valid&&Number(raw)===0?'zero':''}"><span>${label}</span><strong>${esc(text)}</strong></div>`;
}
function codCharge(value) {
  const raw=String(value??'').trim();
  return /^\d+(?:\.\d+)?$/.test(raw)&&/[1-9]/.test(raw)?charge('代收货款',raw):'';
}
function problemInfo(r) {
  const items=r.problems;
  if (!Array.isArray(items)||!items.length) return r.problemError?'<p class="minor">问题件同步失败，请稍后刷新</p>':'';
  const headline='有问题件 · '+items.length+' 条';
  const stamp=r.problemTime?`<div class="minor">融辉查询时间 ${esc(r.problemTime)}</div>`:'';
  const lines=[['title','主题'],['category','归属类型'],['reason','问题原因'],['site','登记网点'],['registrar','登记人'],
    ['noticeSite','通知网点'],['status','处理状态'],['viewed','查看状态'],['replyStatus','回复状态'],
    ['reply','回复内容'],['replier','回复人'],['replied','回复时间'],['result','处理结果'],['remark','备注'],['picture','是否有图']];
  const body=items.map((item,index)=>`<article>
    <b>${index+1}. ${shown(item.type)}</b><div class="minor">${shown(item.registered)}</div>
    ${lines.filter(([key])=>item[key]).map(([key,name])=>`<div><small>${name}</small> ${esc(item[key])}</div>`).join('')}
    </article>`).join('');
  return `<details class="problems has-problems" data-bill="${esc(r.no)}">
    <summary>${ico('file-text',19)}${headline}<span>${ico('chevron-down',20)}</span></summary>
    ${body}${stamp}</details>`;
}
function charges(r) {
  const missing=[r.pay,...(r.cod==null||r.cod===''?[]:[r.cod])].some(v=>!/^\d+(?:\.\d+)?$/.test(String(v??'').trim()));
  const office=mine(r)&&(r.officePhones||[]).map((n,i)=>/^\+?\d{5,15}$/.test(n)?
    btn('office','联系办公室'+(r.officePhones.length>1?' '+n:''),'link','phone',r.no+'|'+i):'').join('');
  return `<div class="charges">${charge('到付运费',r.pay)}${codCharge(r.cod)}</div>
    ${missing&&mine(r)?`<div class="collection-hint">收款信息不完整，请先联系办公室。${office||'本站电话待核'}</div>`:''}`;
}
function reminders(r) {
  const showSign=!r.signed&&hasSignClass(r)&&!publicationWarning();
  return `<div class="tags">
    ${r.issue?tag(r.issue,'warn'):''}
    ${waitingReport(r)?tag(waitingReport(r).blocked?'异常未上报':'异常待传','warn'):''}
    ${showSign?tag(...signTags.get(r.signClass)):''}
    ${r.receipt===false?'':tag(r.receipt?'需要回单':'回单待核','warn')}
    </div>`;
}
function senderInfo(r,manage=false) {
  if(!mine(r))return '';
  const history=btn('history','拨号、异常、打印及签收记录','history link wide','clock',r.no);
  return `<details class="problems sender" data-bill="${esc(r.no)}">
    <summary>${ico('users',19)}${manage?'发货方及运单详情':'发货人及发货网点'}<span>${ico('chevron-down',20)}</span></summary>
    ${contactRows(r,['sender','senderSite'])}
  </details>
  ${history}`;
}
async function showHistory(r) {
  if(!r||!mine(r))throw Error('请同步后查看本人已接的运单');
  const list=local()?{events:[]} :await request('history',{no:r.no,version:r.version});
  if(!Array.isArray(list.events))throw Error('记录读取失败，请重试');
  const labels={dial:'拨号',contact:'联系异常',issue:'派送状态',print:'打印',proof:'签收照片'};
  const localEvents=[...contacts,...pending].filter(p=>matchesTask(p,r))
    .map(p=>({action:p.kind||'proof',at:p.at?new Date(p.at).toLocaleString('zh-CN',{hour12:false}):'',
      detail:p.error||(local()?'练习记录':'本机待上传')}));
  const events=[...localEvents,...list.events];
  modal('本次接单记录',`<h3>${esc(r.no)}</h3><p>拨号记录仅表示点击或打开拨号界面。</p>
    ${events.map(e=>`<article class="upload-item"><b>${esc(labels[e.action]||'操作')}</b>
      · ${esc(e.detail)}${e.hasImage?' · 已附截图':''}<div class="minor">${esc(e.at)}</div></article>`).join('')||
      (local()?'练习模式不上传真实操作':'暂无操作记录')}`);
}
function weightText(r) {
  return r.weight==null||String(r.weight).trim()===''?'待核':esc(String(r.weight).replace(/(\.\d*?)0+$/,'$1').replace(/\.$/,''))+' kg';
}
function detailWarning(r) {
  return r.detailError?'<p class="warning">融辉详情读取失败，请核实后再收款。</p>':'';
}
function info(r) {
  return `<div class="cargo">
    <div class="cargo-id"><span>运单号 <bdi>${esc(r.no)}</bdi></span>${arrive(r)}</div>
    <h3>${esc(r.address||'地址待核')}</h3>
    ${contactRows(r)}
    <div class="cargo-count">${quantity(r)}</div>
    ${charges(r)}${reminders(r)}
    ${detailWarning(r)}
    ${r.r13&&r.due?`<p class="minor">规划应签时间 ${esc(r.due)}</p>`:''}
    <div class="cargo-goods"><small>货物名称</small> <b>${shown(r.goods)}</b></div>
    <div class="cargo-metrics"><span><small>派送方式</small> ${shown(r.method)}</span><span><small>结算重量</small> ${weightText(r)}</span></div>
    ${problemInfo(r)}${senderInfo(r)}
  </div>`;
}
const printing = r => r.print==='sending';
function releaseBlock(r) {
  if(!r||!mine(r))return '接单状态已变化';
  if(delivered(r)||toRetake(r)||laterPhoto(r))return printText(r);
  if(waitingReport(r))return '请先同步联系异常';
  if(printCheck(r))return '请先核对打印结果';
  if(printing(r))return '打印结束后可取消';
  return '';
}
function releaseButton(r,scan=false) {
  const block=releaseBlock(r);
  if(block)return scan||waitingReport(r)||printCheck(r)||printing(r)?`<span class="minor">${esc(block)}</span>`:'';
  return btn('release',scan?'撤销本次接单':'撤销接单',scan?'link cancel-job':'cancel-job','corner-up-left',r.no);
}
function title(text,side='') {return `<div class="row heading"><h1>${text}</h1>${side}</div>`;}
function stopTicket(r) {
  return `<article class="stop-ticket cargo">
    ${contactRows(r)}
    <div class="stop-quantity"><b>${esc(r.goods||'货名待核')} · ${r.total} 件</b>
      ${btn('cargo',tail(r)+' 详情','link quiet','',r.no)}</div>
    ${charges(r)}${reminders(r)}
    ${r.detailError?'<p class="warning">详情同步失败，收款前请联系办公室。</p>':''}
  </article>`;
}
// A short label must never replace the full delivery address or hide missing charges.
const pieceCount=r=>complete(r)&&!r.arrivalReview?r.total+' 件':quantity(r);
function ticketTitle(r) {
  return `<div class="ticket-title"><b>${shown(r.recipient)}</b><span>${shown(r.goods)} · ${pieceCount(r)}</span></div>`;
}
function home() {
  const list=own();
  const stats=Object.entries(scopeNames).map(([key,label])=>{
    const n=list.filter(r=>inScope(r,key)).length;
    return `<button type="button" data-act="details" data-id="${key}" aria-pressed="${scope===key}" aria-label="${label} ${n} 票">
      <span>${label}</span><strong class="${key==='check'&&n?'alert-value':''}">${n}</strong></button>`;
  }).join('');
  const rows=list.filter(r=>inScope(r,scope));
  const locate=rows.length?btn('locateTicket','找运单','','search'):'';
  const batch=scope!=='signed'&&ready().length?
    btn('photo','集中拍单签收','batch-camera','camera'):'';
  return taskPanes(`<h1 class="task-heading">今日送货</h1>
    <section class="card overview" aria-label="今日派送进度"><div class="stats">${stats}</div>
      <div class="delivery-tools">${locate}${batch}</div></section>`, `
    ${!local()&&state.proofProtocol!==2&&!pending.length?'<p class="warning">后台待升级，签收照片将先保存在手机。</p>':''}
    ${transferStatus()}${basket(rows)}
    ${local()?'<p class="hint">练习数据仅保存在此手机，不会真实打印或签收。</p>':''}`);
}
// Only the verified publication defines today's duty. A planned date may be weeks old.
function publicationWarning() {
  const report=state.signPublication;
  if(!report)return '当前清单缺少应签信息，请同步或联系办公室更新后台。';
  if(report.state!=='ready')return report.message||
    (report.state==='syncing'?'应签明细同步中，请稍后刷新。':'应签明细暂不可用，请联系办公室核实。');
  if(report.day!==stationDay())return '今日应签明细尚未同步，请刷新清单。';
  return '';
}
const signTags=new Map([
  ['due',['今日应签','due']],['exempt',['今日免责','ok']],['future',['未到应签日']],
]);
const hasSignClass=r=>r.r13===true && signTags.has(r.signClass);
const poolCandidate=r=>!r.owner&&!r.signed&&r.method!=='自提'&&r.signClass!=='pickup'&&r.r13!==false;
const inPool=r=>poolCandidate(r)&&hasSignClass(r);
function poolWarning() {
  return publicationWarning()||(state.rows.some(r=>poolCandidate(r)&&!hasSignClass(r))
    ?'待派单缺少应签判断，请刷新清单。':'');
}
function poolButtons() {
  const unknown=!!poolWarning(),rows=available();
  const counts={all:rows.length,today:0,exempt:0};
  for(const r of rows){
    if(r.signClass==='due')counts.today++;
    else if(r.signClass==='exempt')counts.exempt++;
  }
  return [['all','全部'],['today','今日应签'],['exempt','今日免责']].map(([id,label])=>{
    const active=filter===id;
    const style=(active?'active':'')+(rows.length>=100?' tall-count':'');
    return `<button type="button" data-act="filter" data-id="${id}" class="${style}" aria-pressed="${active}"><span>${label}</span> <span>${unknown?'—':counts[id]}</span></button>`;
  }).join('');
}
function matchesTicket(r,term,phone) {
  return [r.address,r.no,r.goods,r.recipient,phone].join(' ').toUpperCase().includes(term.trim().toUpperCase());
}
function matchesPool(r) {
  return (filter==='all'||r.signClass===(filter==='today'?'due':filter)) && matchesTicket(r,query,r.phoneHint);
}
// Collect address conflicts across all unclaimed tickets, even outside the current filter.
let searchView=null;
const poolViewKey=()=>JSON.stringify(available().map(r=>[
  r.no,r.version,r.address,r.lng,r.lat,matchesPool(r)
]));
function poolAddress(r) {
  if(!hasAddress(r))return '<h3>地址待核</h3>';
  return `<h3><button type="button" class="pool-search" data-act="poolSearch" data-id="${esc(r.no)}"
    aria-label="在地图上查看${esc(r.address)}">${ico('map-pin')}<span>${esc(r.address)}</span>${ico('chevron-right',18)}</button></h3>`;
}
function searchPoolAddress(id) {
  if(locked||tab!=='pool'||searchView?.profile!==state.profile||searchView.key!==poolViewKey())
    throw Error('待派清单已变化，请重新核对');
  const head=markStopConflicts(groupStops(available())).find(group=>group.some(r=>r.no===id&&matchesPool(r)))?.[0];
  if(!head||!hasAddress(head))throw Error('地址已变化，请重新核对');
  const url=point(head)?`https://uri.amap.com/marker?position=${head.lng},${head.lat}&src=boyi&callnative=1`:amapUrl([head]);
  outside(url,'无法查看地址，请检查高德地图或浏览器');
}
function poolCallButton(r) {
  return phoneSuffix(r).length===4?btn('poolCall','打电话','pool-call','phone',r.no):tag('电话待核','warn');
}
function billNumber(no) {
  return `<bdi aria-label="运单号 ${esc(no)}">${esc(no.slice(0,-4))}<strong>${esc(no.slice(-4))}</strong></bdi>`;
}
function poolBill(r) {
  const suffix=phoneSuffix(r);
  // Empty COD means no collection. Unknown freight or a failed lookup must remain visible.
  const zero=v=>/^0+(?:\.0+)?$/.test(String(v??'').trim());
  const fee=zero(r.pay)&&(!String(r.cod??'').trim()||zero(r.cod))&&!r.detailError?'':charges(r);
  return `<section class="card pick-ticket" data-bill="${esc(r.no)}" data-version="${esc(r.version)}">
    <div class="cargo">
      <div class="pick-head">${reminders(r)}${arrive(r)}</div>
      ${poolAddress(r)}
      ${ticketTitle(r)}
      <div class="pick-id">${billNumber(r.no)}
        ${suffix.length===4?`<span>电话尾号 ${esc(suffix)}</span>`:''}
        ${btn('cargo','详情','link ticket-info','chevron-right',r.no)}</div>
      ${fee}${detailWarning(r)}
      <div class="actions driver-tools">${poolCallButton(r)}${btn('claim','接单','brandBtn','package',r.no)}</div>
      ${dialSummary(r)}${problemInfo(r)}
    </div></section>`;
}
function listCards() {
  const warning=poolWarning();
  if(warning) {
    searchView=null;
    return `<section class="card warning" role="status">${esc(warning)}
      ${canLiveScan()?'<p>仓库有实物时，可扫一张子单查整票。</p>':''}</section>`;
  }
  searchView={profile:state.profile,key:poolViewKey()};
  const html=available().filter(matchesPool).map(poolBill).join('');
  if(html)return html;
  const reset=query.trim()?btn('clearQuery','清空搜索','wide gap','x'):
    filter!=='all'?btn('filter','查看全部待派单','wide gap','package','all'):'';
  return `<section class="card empty">没有符合条件的待派单${reset}</section>`;
}
function poolFooter() {
  const count=own().filter(r=>!r.signed).length;
  return count?btn('tab','查看已接单 '+count+' 票','wide','inbox','home'):'';
}
function pool() {
  return taskPanes(`<h1 class="task-heading">待派货物</h1>
    <div class="pool-tools">${btn('scan','扫码接单','brandBtn wide','maximize','',!!poolWarning()&&!canLiveScan())}</div>
    <label class="search">${ico('search')}<input id="query" type="search" placeholder="搜单号、电话尾号或地址" aria-label="搜单号、姓名、电话尾号、地址或品名" value="${esc(query)}"></label>
    <div class="filters pool-filters" role="group" aria-label="按应签状态筛选">${poolButtons()}</div>`,
    `<div id="cards">${listCards()}</div>
    <div id="poolFooter" class="dock pick-dock">${poolFooter()}</div>`);
}
function printText(r) {
  if(laterPhoto(r))return '已送 · 待补拍';
  if(toRetake(r))return '需要重拍';
  if(r.signed)return '融辉已签收'+(r.receipt?(r.receiptSent?' · 回单已核':' · 回单待核'):'');
  if (hasLocal(r)) return local()?'体验已拍照':'照片待传';
  if (r.proof||r.hasProof) {
    if (local()) return '体验已拍照';
    return ({review:'照片待核对',unknown:'提交结果待核',pilot:'已上传 · 试跑待核',checked:'已核对 · 待签收',ready:'待提交融辉',sending:'提交中'})[r.proofState]||'照片已上传';
  }
  if(printCheck(r))return '打印结果待核';
  if(r.issue)return '暂停派送';
  return {waiting:'排队中',sending:'打印中',failed:'打印失败',queued:'打印机已接收',unknown:'出纸待核',demo:'已模拟打印'}[r.print] || '待打印';
}
function printFeedback(r) {
  if(delivered(r))return '';
  const batch=printCheck(r);
  if(batch)return '<div class="print-feedback warning">原打印请求待核对。'+
    (batch.retry?btn('retryPrint','原批次重试（'+batch.orders.length+' 票）','wide','printer',r.no):
      btn('refresh','查询打印结果','wide','refresh-cw'))+'</div>';
  const failed=r.print==='failed', uncertain=r.print==='unknown';
  const reason=r.printReason||(failed?'打印没有完成，请先核对出纸。':uncertain?'请先检查是否已出纸，避免重复打印。':'');
  if(!reason&&!failed&&!uncertain)return '';
  if(uncertain&&confirmedNoPaper(r))return '<p class="print-feedback warning">已确认未出纸，可勾选补打。</p>';
  const check=uncertain&&printAvailable(r)?btn('noPaper','确认未出纸','wide','check',r.no):'';
  return `<div class="print-feedback warning"><p>${esc(reason)}</p>${check}</div>`;
}
function basketHeader(r) {
  const status=tag(printText(r),r.signed?'ok':needsCheck(r)||hasLocal(r)?'warn':'');
  const bill=billNumber(r.no);
  const mark=printable(r)?`<label class="check">
    <input type="checkbox" data-pick="${esc(r.no)}" ${picked(r)?'checked':''}
      aria-label="${canReprint(r)?'选中补打':'选中打印'} ${esc(r.no)}">${bill}</label>`:bill;
  return `<div class="cargo-id print-state">${mark}${releaseButton(r)}
    <div class="ticket-status">${status}${r.signed?'':arrive(r)}</div></div>`;
}
function basketActions(r,station) {
  if(delivered(r))return printCheck(r)?'<p class="minor">打印结果待核，请同步后查看。</p>':'';
  const later=laterPhoto(r),redo=toRetake(r),waiting=waitingReport(r);
  const issue=!later&&!waiting&&!redo?btn('issue',r.issue?'恢复派送':'送不了','link',r.issue?'play-circle':'alert-circle',r.no):'';
  const photo=canDeliver(r)&&!waiting?btn('photo',redo?'重新拍照':later?'补拍签收单':'拍照签收','brandBtn','camera',r.no):'';
  const nav=station&&hasAddress(station)?btn('nav',point(station)?'导航':'查地址','nav-start',point(station)?'navigation':'search',r.no):'';
  const delay=station&&!waiting?btn('later','已送，稍后拍','link','clock',r.no):'';
  return `${printFeedback(r)}
    ${redo?`<p class="print-feedback warning">退回原因 · ${esc(redo)}</p>`:''}
    ${later?'<p class="minor">已移出导航，仍需拍照签收。</p>':''}
    ${!complete(r)&&canLiveScan()&&!r.issue&&!waiting&&warehouseMain(r.no)?
      btn('checkArrival','核对到货，点齐后上报','wide gap','package',r.no):
      !complete(r)?'<p class="minor">货物到齐后可上传签收单</p>':''}
    ${station&&!hasAddress(station)?'<p class="minor">请联系办公室核实地址</p>':''}
    ${photo?`<div class="ticket-actions">${nav}${photo}</div>`:''}
    ${issue||delay?`<div class="stop-extras">${issue}${delay}</div>`:''}
    ${later?btn('undoLater','撤销已送，放回路线','link wide','rotate-ccw',r.no):''}`;
}
function basketCard(r,station) {
  return `<section class="card basket-card cargo" data-bill="${esc(r.no)}" data-stamp="${esc(printStamp(r))}"
    data-version="${esc(r.version)}" data-paused="${!!r.issue}">
    ${basketHeader(r)}
    <h3>${esc(r.address||'地址待核')}</h3>
    ${contactRows(r)}
    <div class="basket-facts">
      <b>${shown(r.goods)}</b><span class="cargo-count">${!r.signed?pieceCount(r):quantity(r)}</span>
      <small>${shown(r.method)} · 结算 ${weightText(r)}</small>
    </div>
    ${charges(r)}${reminders(r)}${detailWarning(r)}
    ${basketActions(r,station)}
    ${problemInfo(r)}${senderInfo(r,true)}
  </section>`;
}
// Selection only covers the visible filter and the exact reviewed ticket/print state.
function changePicks(el) {
  if(busy||tab!=='home') {el.checked=!el.checked;return;}
  const choices=root.querySelectorAll('.basket-card input[data-pick]');
  const inputs=el.id==='all'?choices:[el];
  for(const input of inputs) {
    const r=find(input.dataset.pick);
    if(!r||!inScope(r,scope)||!printable(r)||printStamp(r)!==input.closest('.basket-card').dataset.stamp) {
      render();flash('打印状态已变化，请重新核对',true);return;
    }
  }
  for(const input of inputs) {
    const no=input.dataset.pick;
    input.checked=el.checked;
    if(el.checked)printPicks.set(no,printStamp(find(no)));
    else printPicks.delete(no);
  }
  // Selecting a ticket should not rebuild a long list or lose the keyboard focus.
  const selected=basketRows().filter(picked), count=selected.length;
  if(count!==printPicks.size){render();return;}
  $('#all').checked=count===choices.length;
  $('#all').indeterminate=count>0&&count<choices.length;
  $('.print-options .minor').textContent=selectionHint(count,choices.length);
  $('#printAction').outerHTML=printAction(selected);
}
const selectionHint=(n,total)=>n?'已选 '+n+' / '+total+' 票':'可打印 '+total+' 票';
function printAction(selected) {
  const count=selected.length;
  if(!count)return '<div id="printAction" hidden></div>';
  const copies=selected.filter(canReprint).length;
  const label='打印已选 '+count+' 票'+(copies?' · 含补打 '+copies+' 票':count===1?' · '+tail(selected[0]):'');
  const action=btn('batch',label,'primary wide','printer',count===1?selected[0].no:'');
  return `<div class="dock" id="printAction">${action}</div>`;
}
function basket(rows) {
  const eligible=rows.filter(printable);
  const selected=eligible.filter(picked), valid=new Set(selected.map(r=>r.no));
  for(const no of printPicks.keys())if(!valid.has(no))printPicks.delete(no);
  if(!rows.length)return scope==='all'?
    `<section class="card empty"><h2>还没有接单</h2>${btn('tab','去接单','brandBtn wide gap','package','pool')}</section>`:
    `<section class="card empty">今日暂无${scopeNames[scope]}的运单
      ${btn('tab','查看已接单','wide gap','inbox','home')}</section>`;

  const count=selected.length, total=eligible.length;
  const toolbar=total?`<div class="row print-options">
    <label class="check"><input type="checkbox" id="all" ${count===total?'checked':count?'data-partial':''}>全选</label>
    <span class="minor" aria-live="polite">${selectionHint(count,total)}</span></div>`:'';
  // A trip controls the leading order, never the membership of the delivery list.
  const order=displayRoute().flat();
  const ranks=new Map(order.map((r,i)=>[r.no,i]));
  rows.sort((a,b)=>(ranks.get(a.no)??Infinity)-(ranks.get(b.no)??Infinity));
  const stations=deliveryStations();
  deliveryView=routeSnapshot(stations);
  const byTicket=new Map(stations.flatMap(group=>group.map(r=>[r.no,group[0]])));
  return toolbar+rows.map(r=>basketCard(r,byTicket.get(r.no))).join('')+printAction(selected);
}
// Search the displayed tickets without changing the scope of Select all or reordering the route.
function locateTicket() {
  const current=new Map(basketRows().map(r=>[r.no,r]));
  const rows=[];
  for(const card of root.querySelectorAll('.basket-card')) {
    const r=current.get(card.dataset.bill);
    if(r&&String(r.version)===card.dataset.version)rows.push({
      no:r.no,version:r.version,address:r.address,recipient:r.recipient,goods:r.goods,
      suffix:numbersFor(r,'recipient')[0]?.slice(-4)||phoneSuffix(r)
    });
  }
  modal('找运单',`<label class="search">${ico('search')}
      <input id="ticketQuery" type="search" autocomplete="off" placeholder="单号、姓名、地址、品名或尾号"
        aria-label="搜单号、姓名、电话尾号、地址或品名" autofocus></label>
    <div class="minor" id="ticketCount" role="status"></div>
    <div id="ticketMatches" data-height="${window.innerHeight}" data-scope="${esc(scope)}" data-session="${loginGeneration}" data-profile="${esc(state.profile)}"></div>`);
  const input=$('#ticketQuery'),results=$('#ticketMatches');
  function update() {
    const matches=rows.filter(r=>matchesTicket(r,input.value,r.suffix));
    $('#ticketCount').textContent=scopeNames[scope]+' · '+matches.length+' 票';
    results.innerHTML=matches.map(r=>`<button type="button" data-act="jumpTicket" data-id="${esc(r.no)}" data-version="${esc(r.version)}">
      <span><b>${shown(r.recipient)}</b>${r.suffix?' · 尾号 '+esc(r.suffix):''}</span>
      <span>${shown(r.address)}</span>
      <span class="minor">${billNumber(r.no)} · ${shown(r.goods)}</span>${ico('chevron-right',18)}</button>`).join('')||
      '<p>当前筛选中没有匹配的运单，请换个关键词。</p>';
    results.scrollTop=0;
  }
  input.addEventListener('input',update);
  update();
  input.focus();
  sheet.addEventListener('close',()=>{if(!sheet.open&&input.isConnected)sheet.replaceChildren();},{once:true});
}
function jumpTicket(r) {
  const panel=$('#ticketMatches');
  const result=panel&&r&&Array.from(panel.children).find(el=>el.dataset.id===r.no);
  const card=r&&Array.from(root.querySelectorAll('.basket-card')).find(el=>el.dataset.bill===r.no);
  if(!sheet.open||locked||welcome||tab!=='home'||!result||!card||!mine(r)||!inScope(r,scope)||
     panel.dataset.profile!==state.profile||panel.dataset.session!==String(loginGeneration)||panel.dataset.scope!==scope||
     result.dataset.version!==String(r.version)||card.dataset.version!==result.dataset.version)
    throw Error('运单已变化，请重新查找');
  const height=Number(panel.dataset.height);
  sheet.close();
  card.tabIndex=-1;
  card.focus({preventScroll:true});
  const align=()=>card.scrollIntoView({block:'start'});
  align();
  // Android adjustResize can restore the sticky header or both panes after the click.
  if(window.innerHeight>=height)return;
  const watch=new AbortController();
  const stop=()=>watch.abort();
  const options={signal:watch.signal,passive:true};
  window.addEventListener('resize',()=>{
    if(document.activeElement===card)align();
    if(window.innerHeight>=height)stop();
  },options);
  for(const event of ['pointerdown','wheel','keydown'])window.addEventListener(event,stop,options);
  setTimeout(stop,1000);
}
function more() {return profilePage();}
function loginFields() {
  return `<label class="search">${ico('user')}<input id="user" autocomplete="username" aria-label="司机账号" placeholder="司机账号" maxlength="40"></label>
    <label class="search">${ico('lock')}<input id="pass" type="password" autocomplete="current-password" aria-label="密码" placeholder="密码" maxlength="128"></label>`;
}
function welcomeScreen() {
  return `<header class="app-bar"><div class="brand"><img src="assets/boyi-logistics-logo-7e1f2994.webp" alt="">博益派送</div></header>
    <main class="start"><h1>司机登录</h1><p>邵阳大祥S站</p>
    <section class="card">${networkError?`<p class="warning">${esc(networkError)}</p>`:''}
    ${loginFields()}
    ${btn('enter','登录','wide brandBtn gap','log-in')}
    ${btn('pair','扫描后台绑定码','wide gap','maximize')}</section>
    ${btn('practice','先用示例练习','link wide','package')}</main>`;
}
function listAnchor(selector,no) {
  const cards=Array.from(root.querySelectorAll(selector));
  const top=Math.max(0,$('.app-bar')?.getBoundingClientRect().bottom||0);
  const index=cards.findIndex(el=>no?el.dataset.bill===no:el.getBoundingClientRect().bottom>top);
  if(index<0)return null;
  const card=cards[index];
  return {scope,profile:state.profile,selector,no:card.dataset.bill,top:card.getBoundingClientRect().top,
    next:cards[index+1]?.dataset.bill,scroll:window.scrollY};
}
function basketAnchor(no) {
  return tab==='home'&&!cameraMode?listAnchor('.basket-card',no):null;
}
function visibleListAnchor() {
  // At the top, let a new sync warning appear above the list instead of scrolling past it.
  if(window.scrollY<=0)return null;
  return tab==='pool'?listAnchor('.pick-ticket'):basketAnchor();
}
function restoreListPosition(anchor) {
  if(!anchor||anchor.profile!==state.profile)return;
  const cards=Array.from(root.querySelectorAll(anchor.selector));
  const current=cards.find(el=>el.dataset.bill===anchor.no);
  const item=current||cards.find(el=>el.dataset.bill===anchor.next);
  const top=current?anchor.top:Math.max($('.app-bar').getBoundingClientRect().bottom,anchor.top);
  window.scrollTo(0,item?window.scrollY+item.getBoundingClientRect().top-top:anchor.scroll);
}
let renderedDay;
function refreshPoolList() {
  const anchor=visibleListAnchor();
  // Keep the search caret and soft keyboard while refreshing tickets and counts.
  renderedDay=stationDay();
  if(!local()) {
    $('.sync-now').outerHTML=syncButton();
    $('#syncAlert').innerHTML=syncWarning();
  }
  $('.pool-tools button').disabled=!!poolWarning()&&!canLiveScan();
  $('.pool-filters').innerHTML=poolButtons();
  $('#poolFooter').innerHTML=poolFooter();
  $('#cards').innerHTML=listCards();
  restoreListPosition(anchor);
}
function refreshDay() {
  if(!initialized||welcome||locked||busy||cameraMode||sheet.open||document.hidden||
     renderedDay===stationDay())return;
  if($('#query:focus'))refreshPoolList();
  else render();
  sync();
}
function render(anchor=visibleListAnchor()) {
  if (cameraMode) return;
  document.documentElement.dataset.large=String(localStorage.getItem('largeText')!=='0');
  renderedDay=stationDay();
  if (welcome) {root.innerHTML=welcomeScreen();return;}
  if (locked) {root.innerHTML=`<main>${title('司机登录')}<section class="card"><p>登录已失效，请重新登录。待传照片留在本机。</p>${btn('login','重新登录','wide primary')}</section></main>`;return;}
  if(tab==='account' && account){root.innerHTML=base(account.month?monthlyWallet():wallet());return;}
  const key=el=>el.className+':'+el.dataset.bill;
  const expanded=new Set(Array.from(root.querySelectorAll('details[data-bill][open]'),key));
  const accountOpen=tab==='more'&&!!root.querySelector('.profile-account[open]');
  root.innerHTML=base(({home,pool,route:routes,more})[tab]());
  if(accountOpen&&$('.profile-account'))$('.profile-account').open=true;
  for(const el of root.querySelectorAll('input[data-partial]'))el.indeterminate=true;
  for(const el of root.querySelectorAll('details[data-bill]'))el.open=expanded.has(key(el));
  restoreListPosition(anchor);
}
function closeView() {
  if (sheet.open) sheet.close();
  stopLive();
  if(cameraMode==='scan')shot={};
  preview=''; signImage=''; cameraMode=''; target='';
}
function restoreBasket(anchor) {
  if(!anchor||locked||welcome||state.profile!==anchor.profile)return;
  closeView();
  tab='home';scope=anchor.scope;
  render(anchor);
}
function foldTickets() {
  for(const el of root.querySelectorAll('details[data-bill][open]'))el.open=false;
}
function showDelivery(view) {
  if(tab!=='home'||view!==scope)return go('home',view);
  // Reopening the same list collapses details without discarding reviewed print choices.
  foldTickets();
  window.scrollTo(0,0);
}
function go(t,view='all') {
  closeView();
  foldTickets();
  printPicks.clear();noPaper.clear();
  tab=t;scope=view;
  render(null); window.scrollTo(0,0);
  if (t==='more') refreshProfile();
  else profileSummary=null;
}
function outside(url,error='请在手机上检查地图或拨号应用') {
  const opened=!!window.Driver?.open(url);
  if (!opened) flash(error,true);
  return opened;
}
async function transact(action,rows,reprint=false,reason='',batch=null) {
  if (syncing) throw Error('正在同步，请稍后再试');
  if (!rows.length || !rows.every(Boolean)) throw Error('请重新检查待处理的运单');
  const orders=batch?.orders||rows.map(r=>({no:r.no,version:r.version,
    ...(action==='release'?{print:r.print||''}:{}),
    ...(action==='print'&&reprint&&confirmedNoPaper(r)?{confirmedNoPaper:true}:{})}));
  if(action==='print')for(const r of rows)noPaper.delete(r.no);
  if (local()) {
    for (const r of rows) {
      if (action==='issue') r.issue=reason;
      if (action==='claim') r.owner='me';
      if (action==='release') { r.owner=''; r.issue=''; r.version++; }
      if (action==='print') r.print='demo';
    }
    persist();
  } else {
    const requestId=batch?.requestId||randomId();
    if(action==='print') {
      state.printChecks=state.printChecks||[];
      if(batch)batch.retry=false;
      else state.printChecks.push({requestId,orders,reprint});
      persist();
    }
    try {
      const reply=await request(action,{orders,reprint,reason,requestId});
      update(reply,false,action==='print'&&!batch);
      if(action==='print')forgetPrint(requestId);
      if (reply.message) flash(reply.message);
      return reply.message || '';
    } catch(e) {
      networkError=e.message;
      if (action==='print') {
        if(e.code&&!batch)forgetPrint(requestId);
        else if(!locked) {
          setTimeout(sync,0);
          throw Object.assign(Error('打印结果待核，请先检查出纸。'+e.message),{pendingCount:orders.length});
        }
      }
      throw e;
    }
  }
  return '';
}
function checkClaimable(r) {
  if (!r) throw Error('待派清单里没有这个条码，请核对');
  if (delivered(r))throw Error('这票已签收或已提交签收照片');
  if (r.owner) { speak('duplicate');throw Error(mine(r)?'这票已接单':'已被其他司机接单'); }
  const warning=poolWarning();
  if(warning||!inPool(r))throw Error(warning||'该票不在当前应签派送清单中，请同步核对');
}
async function claim(r) {
  checkClaimable(r);
  await transact('claim',[r]);
  const accepted=find(r.no);
  if (!accepted || !mine(accepted)) throw Error('接单未确认，请同步后查看');
  window.Driver?.buzz();
  speak(complete(r)?'claim':'partial');
  return accepted;
}
async function printRows(rows) {
  if(!rows.length||rows.some(r=>!picked(r)))throw Error('打印状态已变化，请同步后核对');
  const anchor=basketAnchor();
  // The API accepts one print mode per request. A single tap submits both modes,
  // with the same 50-ticket limit and durable request checks for each batch.
  const batches=[];
  for(const reprint of [false,true]) {
    const items=rows.filter(r=>canReprint(r)===reprint);
    for(let i=0;i<items.length;i+=50)batches.push({reprint,items:items.slice(i,i+50)});
  }
  let count=0,message;
  try {
    for(const [i,{items,reprint}] of batches.entries()) {
      const group=items.map(o=>{
        const r=find(o.no);
        if(!r||!picked(r)||!inScope(r,scope)||canReprint(r)!==reprint)
          throw Error('运单状态已变，请核对余下票数');
        return r;
      });
      if(!local())flash('正在提交第 '+(i+1)+' / '+batches.length+' 批，共 '+rows.length+' 票');
      message=await transact('print',group,reprint);
      count+=group.length;
      for(const r of group)printPicks.delete(r.no);
    }
  } catch(e) {
    const uncertain=e.pendingCount||0, unsent=rows.length-count-uncertain;
    const status='已提交 '+count+' 票，'+(uncertain?'待核对 '+uncertain+' 票，':'')+'未提交 '+unsent+' 票。';
    throw Error(status+e.message);
  } finally {
    // An acknowledgement may span the sub-batches of this tap, never another tap.
    noPaper.clear();
  }
  render(anchor);
  flash(local()?'已模拟打印 '+count+' 票，未实际出纸':batches.length===1&&message?message:'已提交 '+count+' 票，请查看打印状态');
}
function openProof(no) {
  const r=find(no);
  if (no && (!r || !mine(r) || !canDeliver(r) || waitingReport(r))) throw Error('请确认货物已接单、到齐且未拍过');
  if (!ready().length) {
    flash('暂无可签收的货物，请先接单，货物到齐后再拍照。',true);
    return;
  }
  camera('sign',no);
}
async function releaseOrder(r,stamp) {
  if(releaseBlock(r)||stamp!==printStamp(r))throw Error('货物状态已变，请同步核对');
  const id=r.no;
  await transact('release',[r]);
  if(find(id)?.owner==='me')throw Error('撤销未确认，请返回同步清单');
  if(sheet.open)sheet.close();
  printPicks.delete(id);road=null;
  if(order===id){order='';localStorage.removeItem('first');}
}
async function handle(action,id,card) {
  const r=find(id);
  if(card&&['photo','issue','release','later','undoLater','nav','checkArrival'].includes(action)&&
     (!r||!mine(r)||card.dataset.bill!==id||card.dataset.version!==String(r.version)||
      card.dataset.paused!==String(!!r.issue)))throw Error('派送状态已变化，请核对后再操作');
  switch(action) {
    case 'login': case 'enter': case 'logout': case 'exitAccount': case 'account': case 'issue': case 'reason':
      await extraAction(action,id);break;
    case 'feeToday': case 'feeMonthly': case 'monthQuery': case 'feeItems': case 'feeHistory': case 'feeForm': case 'feePick': case 'feeRemove': case 'feeSubmit':
    case 'monthDispute': case 'monthConfirm': case 'monthSubmit': await feeAction(action,id);break;
    case 'checkUpdate': appUpdates.check(true);break;
    case 'installUpdate': appUpdates.start();break;
    case 'cancelUpdate': appUpdates.cancel();break;
    case 'retryUpdate': sheet.close();appUpdates.check(true,true);break;
    case 'practice': welcome=false;go(landingTab());break;
    case 'close': sheet.close(); break;
    case 'locateTicket': locateTicket();break;
    case 'jumpTicket': jumpTicket(r);break;
    case 'tab':
      if(id==='home')showDelivery(tab==='home'&&$('.basket-card')?scope:'all');
      else go(id);
      if(id==='pool'&&!local()&&(networkError||Date.now()-state.updated>15000))setTimeout(sync,0);
      break;
    case 'parent': go('more');break;
    case 'details': showDelivery(id);break;
    case 'clearQuery': {
      const search=$('#query');
      search.value='';
      search.dispatchEvent(new Event('input',{bubbles:true}));
      search.focus();
      break;
    }
    case 'filter': filter=id; render(null); window.scrollTo(0,0);break;
    case 'continuous': localStorage.setItem('continuous',localStorage.getItem('continuous')==='1'?'0':'1');render();break;
    case 'largeText': localStorage.setItem('largeText',localStorage.getItem('largeText')==='0'?'1':'0');render();break;
    case 'voice': localStorage.setItem('mute',localStorage.getItem('mute')==='1'?'0':'1');render();break;
    case 'refresh':
      noPaper.clear();
      if(tab==='more')refreshProfile();
      setTimeout(sync,0); break;
    case 'transfers':
      go('more');$('#transfers')?.scrollIntoView({block:'start'});break;
    case 'scan': camera('scan'); break;
    case 'checkArrival': await checkMyArrival(r); break;
    case 'pair':
      if (syncing) throw Error('正在同步，请稍后再试');
      camera('pair'); break;
    case 'poolCall':
      if(sheet.open)sheet.close();
      await dialFromPool(cameraMode==='scan'?scanCandidate(id):r);
      break;
    case 'claim': {
      if(!r||r.owner||r.signed||tab!=='pool'||!card||card.dataset.bill!==id||card.dataset.version!==String(r.version))
        throw Error('此单已变化，请查看最新清单');
      const row=await claim(r);
      render();
      flash(freshPrint(row)?'已接 '+tail(row)+'，可继续接单':'已接 '+tail(row)+'，请先查看打印状态');
      break;
    }
    case 'release': {
      const block=releaseBlock(r);
      if(block)throw Error(block+'，暂时不能取消接单');
      if(cameraMode==='scan') {
        await changeScan(id,true);
        break;
      }
      modal('确认撤销接单？',`<h3>${esc(r.no)}</h3><p>${esc(r.recipient)} · ${esc(r.address)}</p>
        <p>${r.scanClaim&&!r.r13?'撤销后其他司机可重新扫码接单。':'撤销后回到公共待派，其他司机可以接单。'}${r.print==='waiting'?'同时撤回还在排队的打印任务。':r.print?'请把已打印的纸单交回办公室。':''}</p>
        <div class="actions">${btn('close','保留接单')}${btn('doRelease','确认撤销','primary','',id)}</div>`);
      sheet.querySelector('[data-act=doRelease]').dataset.stamp=printStamp(r);
      break;
    }
    case 'doRelease':
      await releaseOrder(r,sheet.querySelector('[data-act=doRelease]')?.dataset.stamp);
      render();flash(r.scanClaim&&!r.r13?'已撤销，可重新扫码接单':'已取消接单，货物已回到接单列表');
      break;
    case 'cargo':
      if(cameraMode==='scan'&&shot.choice?.live)modal('货物信息',info(scanCandidate(id)));
      else if(r&&(!r.owner||mine(r)))modal('货物信息',info(r));
      break;
    case 'noPaper':
      if(tab!=='home'||syncing||!r||r.print!=='unknown'||!printAvailable(r)||!inScope(r,scope)||
         card?.dataset.bill!==id||card.dataset.stamp!==printStamp(r))
        throw Error('打印状态已变化，请重新核对');
      noPaper.set(id,printStamp(r));render(basketAnchor(id));break;
    case 'retryPrint': noPaper.clear();await retryPrint(id);break;
    case 'continueDraft': {
      const p=pending.find(p=>p.id===id&&p.blocked==='DRAFT');
      const row=p&&find(p.no);
      if(!row||!mine(row)||!matchesTask(p,row)||!canDeliver(row))throw Error('这票已变化，请联系办公室核对');
      sheet.close();
      target=row.no;backTo=tab;signImage=p.sign;
      shot={id:p.id,source:'manual',profile:state.profile,day:stationDay(),version:p.version,receipt:p.receipt,uncertain:true};
      cameraMode=row.receipt!==false&&!p.receipt?'receipt':'sign';
      preview=cameraMode==='receipt'?'':p.sign;
      showCamera();
      break;
    }
    case 'sendDraft': {
      const p=pending.find(p=>p.id===id&&p.blocked==='DRAFT');
      if(!p||p.no||syncing)throw Error('请先同步后核实照片');
      const {blocked,error,...photo}=p;
      await storeProof('put',photo);await loadPending();sheet.close();render();setTimeout(sync,0);
      break;
    }
    case 'settled': ask('已与办公室核实？','确认这条记录已线下处理后，将清除本机这条未上传的记录。','discardLocal','已核实，清除本机记录',id);break;
    case 'discardLocal': await resolveLocal(id);break;
    case 'history': await showHistory(r);break;
    case 'office': {
      const [no,n]=id.split('|'),row=find(no),tel=row?.officePhones?.[Number(n)];
      if(!row||!mine(row)||!/^\+?\d{5,15}$/.test(tel))throw Error('请先核对办公室电话');
      outside('tel:'+tel);break;
    }
    case 'batch': {
      const rows=basketRows().filter(picked);
      if(tab!=='home'||rows.length!==printPicks.size)throw Error('所选运单已变化，请重新选择');
      const picks=root.querySelectorAll('.basket-card input[data-pick]:checked');
      if((id&&(rows.length!==1||rows[0].no!==id))||rows.length!==picks.length||
         !Array.from(picks).every(el=>{
           const item=find(el.dataset.pick);
           return item&&rows.includes(item)&&el.closest('.basket-card').dataset.stamp===printStamp(item);
         }))throw Error('所选运单已变化，请重新选择');
      await printRows(rows);break;
    }
    case 'chooseTrip': case 'pickTrip': case 'later': case 'markLater': case 'undoLater':
    case 'toggleBack': case 'smart': case 'navigateTrip': case 'cancelPlan': case 'reduceTrip':
    case 'setLimit': case 'skipMissing': case 'restoreStops': case 'endTrip':
      await tripAction(action,id);break;
    case 'poolSearch': searchPoolAddress(id);break;
    case 'nav': case 'first': case 'road':
    case 'stopUp': case 'stopDown': await routeAction(action,id);break;
    case 'call': await dial(id);break;
    case 'pickScreen': $('#contact-file').click();break;
    case 'removeScreen': delete contactDraft.screen;$('#contact-preview').hidden=true;$('#contact-preview').removeAttribute('src');
      $('[data-act="pickScreen"]').textContent=reportText(contactDraft)?'选择通话截图（必填）':'选择通话截图';$('[data-act="removeScreen"]').remove();break;
    case 'saveReport': await saveReport(id);break;
    case 'photo': openProof(id);break;
    case 'review': {
      const p=pending.find(x=>x.id===id);
      if(!p)throw Error('照片已上传，请同步查看进度');
      modal('已存照片',`${p.blocked==='DRAFT'?btn(p.no?'continueDraft':'sendDraft',p.no?'继续核对':'交办公室认单','primary wide','send',p.id):''}<img class="evidence" alt="签收单" src="${esc(p.sign)}">${p.receipt?`<img class="evidence" alt="回单" src="${esc(p.receipt)}">`:''}`);break;
    }
    case 'reset': ask('重置体验数据？','只会清除本机虚构运单和对应的体验照片。','clear','确认重置');break;
    case 'clear':
      if (!local()) return;
      for (const p of pending) await storeProof('delete',p.id);
      localStorage.removeItem('practiceTrip23');clearRoutePlan();pending=[]; state=demoRun(); order=''; filter='all';query='';localStorage.removeItem('first');persist();go(landingTab());break;
    default: await cameraAction(action,id);
  }
}
document.addEventListener('click',async e=>{
  const el=e.target.closest('button[data-act]');
  if (!el || busy || !initialized) return;
  if (el.dataset.act!=='close') $('#notice').hidden=true;
  busy=true;el.setAttribute('aria-busy','true');
  try {await handle(el.dataset.act,el.dataset.id||'',el.closest('.basket-card, .pick-ticket'));}
  catch(e) {
    if (sheet.open && $('#feeError')) $('#feeError').textContent=e.message;
    else if (el.dataset.act==='saveReport'&&sheet.open&&$('#contact-error')) $('#contact-error').textContent=e.message;
    else {if (sheet.open) sheet.close();flash(e.message,true); if (!cameraMode) render();}
  }
  finally {busy=false;el.removeAttribute('aria-busy');}
});
document.addEventListener('input',e=>{
  if (e.target.id==='query') {
    query=e.target.value;
    $('#cards').innerHTML=listCards();
    // A pinned search field may be edited while the list is many screens down.
    if (getComputedStyle($('.task-tools')).position==='sticky') window.scrollTo(0,0);
  }
});
document.addEventListener('change',e=>{
  const el=e.target;
  if(el.id==='all'||el.dataset.pick)changePicks(el);
});
window.driverBack=()=>{
  if (busy) return true;
  if (appUpdates.inProgress()) {appUpdates.cancel();return true;}
  if (sheet.open) sheet.close();
  else if (cameraMode) exitCamera();
  else if (tab==='account') go('more');
  else if (tab==='home'&&scope!=='all')go('home');
  else if(!locked&&!welcome&&tab!==landingTab())go(landingTab());
  else return false;
  return true;
};
window.addEventListener('DOMContentLoaded', async()=>{
  try {
    recover();
    await loadPending();
    if(!locked&&!welcome)tab=landingTab();
    initialized=true;
    render();
    await sync();
  }
  catch(e) {root.textContent='本机存储暂不可用，请检查剩余空间后重新打开。';}
});
setInterval(()=>{
  refreshDay();
  if (!local() && (state.printChecks?.length||own().some(r=>['waiting','sending'].includes(r.print)))) sync();
},6000);
setInterval(sync,45000);
window.addEventListener('online',sync);
document.addEventListener('visibilitychange',()=>{if(!document.hidden){refreshDay();sync();}});

function randomId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)),x=>x.toString(16).padStart(2,'0')).join('');
}
async function signedIn(result) {
  update(result,true);welcome=false;
  await loadPending();
  clearRoutePlan(true);road=account=null;filter='all';query=order='';
  localStorage.removeItem('first');
  go(landingTab());flash('已登录 '+state.name);setTimeout(sync,0);
}
// Practice statements are created only in the offline demo, never on a failed request.
function practiceStatement() {
  const sample={delivery:'10.00',value:'3.00',extra:'2.00',collect:'60.00',payable:'15.00'};
  const forms=own().filter(delivered);
  const example=n=>({delivery:(10*n).toFixed(2),value:(3*n).toFixed(2),extra:'0.00',collect:'0.00',payable:(13*n).toFixed(2)});
  const preview=example(forms.length);
  return {...sample,balance:sample.payable,pending:preview.payable,preview:forms.length?preview:null,items:[
    ...forms.map(r=>({...example(1),no:r.no,date:'本次练习',state:'待核'})),
    {...sample,no:'示例运单 001',date:'往期示例',state:'已确认'}
  ]};
}
function wallet() {
  const amount=v=>v==null?'待计算':'¥'+esc(String(v).replace(/(\.\d\d)0+$/,'$1'));
  const parts=r=>`<div class="row"><span>派费</span><strong>${amount(r.delivery)}</strong></div>
      <div class="row"><span>增值服务</span><strong>${amount(r.value)}</strong></div>
      ${Number(r.extra)?`<div class="row"><span>其他增值费</span><strong>${amount(r.extra)}</strong></div>`:''}
      <div class="row"><span>到付运费</span><strong>${amount(r.collect)}</strong></div>`;
  return title('我的账户',btn('account','刷新','link','refresh-cw'))+
    (local()?'<p class="warning">练习账单 · 虚构金额。每拍一票示例单，待核增加派费 10 元和增值服务 3 元。</p>':'')+
    `<section class="card wallet"><h2>应付余额</h2><strong class="balance">${amount(account.balance)}</strong>
     ${parts(account)}
     <p class="hint">仅含已确认未付款的单。到付运费单列，不抵扣余额。${account.missingCollect?esc(account.missingCollect)+' 票到付未记录。':''}</p></section>
    <section class="card wallet"><div class="row"><h2>待核金额</h2><strong>${amount(account.pending)}</strong></div>
    ${account.preview?parts(account.preview):''}
    <p class="hint">暂未计入余额。${account.missing?esc(account.missing)+' 票待计算。':''}</p></section>
    <h2>逐票明细</h2>${account.items.map(r=>`<section class="card wallet"><div class="row"><h3>${esc(r.no)}</h3>${tag(r.state,r.state==='待核'?'warn':'ok')}</div>
    <p class="minor">${esc(r.date)}${r.bill?' · 结算单 #'+esc(r.bill):''}</p>${parts(r)}
    <div class="row"><b>应付</b><strong>${amount(r.payable)}</strong></div>
    ${r.freightPay!=null&&r.collect==null?`<p>运单到付 ${amount(r.freightPay)} · 待对账</p>`:''}
    ${r.reason?`<p class="warning">${esc(r.reason)}</p>`:''}</section>`).join('')||'<p class="hint">暂无派费记录</p>'}`;
}
async function extraAction(action,id) {
  switch(action) {
    case 'login': modal('司机登录',`${loginFields()}${btn('enter','登录','wide primary gap','log-in')}`);break;
    case 'enter': {
      if(syncing) throw Error('正在同步，请稍后再试');
      const result=await request('login',{login:$('#user').value.trim(),password:$('#pass').value,expected:hasUploads()&&!local()?state.profile:''});
      await signedIn(result);break;
    }
    case 'logout':
      if(syncing || hasUploads() || state.printChecks?.length) throw Error('请先同步照片、联系记录和待核打印任务再退出');
      ask('退出司机账号？','已上传的单据和账单仍保留在后台。','exitAccount','确认退出');break;
    case 'exitAccount':
      if(syncing||hasUploads()||state.printChecks?.length) throw Error('请先同步待处理记录');
      await request('logout');Driver.logout();loginGeneration++;profileSummary=null;welcome=true;localStorage.removeItem('runV2');localStorage.removeItem('loginExpired');localStorage.removeItem('first');account=road=null;
      clearRoutePlan(true);state=demoRun();order=query='';networkError='';filter='all';await loadPending();go('home');break;
    case 'account': await openAccount();break;
    case 'issue': {
      const row=find(id);
      if(!row||!mine(row)||delivered(row)||waitingReport(row)||laterPhoto(row))throw Error('派送状态已变化，请同步核对');
      if(row.issue) {
        const anchor=basketAnchor(id);
        await transact('issue',[row]);
        render(anchor);
      } else chooseReason(row);
      break;
    }
    case 'reason': editReport(id);break;

  }
}
