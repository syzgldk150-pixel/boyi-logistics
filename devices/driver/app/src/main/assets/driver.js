'use strict';
const $ = s => document.querySelector(s);
const root=$('#root'), sheet=$('#sheet');
const esc = s => String(s ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const ico = (name,size=21) => feather.icons[name].toSvg({width:size,height:size,'stroke-width':1.9,'aria-hidden':'true'});
const btn = (action, label, style='', icon='', id='', disabled=false) =>
  `<button type="button" data-act="${action}" data-id="${esc(id)}" class="${style}" ${disabled?'disabled':''}>${icon?ico(icon):''}${esc(label)}</button>`;
const tag = (s,kind='') => `<span class="tag ${kind}">${esc(s)}</span>`;
const tail = r => '尾号 '+r.no.slice(-4);
const mine = r => r.owner==='me';
const local = () => state.profile==='demo';
function vault(value,encrypt) {
  const output=window.Driver?.vault?.(value,encrypt);
  if (!output) throw Error('手机加密存储不可用，请联系办公室');
  return output;
}
let state=demoRun(), account=null, road=null, locked=false, welcome=false;
function recover() {
  const cache=localStorage.getItem('runV2');
  if (cache) state=JSON.parse(vault(cache,false));
  else {
    const previous=JSON.parse(localStorage.getItem('run')||'null');
    if (previous?.profile==='demo') {
      const sample=demoRun().rows;
      state={...previous,rows:previous.rows.map(r=>({...sample.find(x=>x.no===r.no),...r}))};
    }
    else if (previous) networkError='旧版清单已隔离，旧照片请联系办公室核对';
    welcome=!!window.Driver;
  }
}
let tab='home', filter='all', query='', order=localStorage.getItem('first')||'', chosen=null;
let busy=false, syncing=false, noticeTimer, networkError='', pending=[], initialized=false;
let cameraMode='', target='', preview='', signImage='', media=null, backTo='home';
const persist = () => {
  if (local()) localStorage.setItem('run',JSON.stringify(state));
  else localStorage.setItem('runV2',vault(JSON.stringify(state),true));
};
const find = no => state.rows.find(r=>r.no===no);
const own = () => state.rows.filter(mine);
const hasLocal = r => pending.some(p=>p.no===r.no);
const delivered = r => r.proof || hasLocal(r);
const ready = () => own().filter(r=>complete(r) && !r.issue && !delivered(r));
const planKey = list => JSON.stringify(list.map(g=>[g[0].no,g[0].lng,g[0].lat]));
const route = () => {
  const list=stops(ready(),order);
  if (!road || planKey(list)!==road.key) return list;
  return road.ids.map(no=>list.find(g=>g[0].no===no));
};
const available = () => state.rows.filter(r=>!r.owner);
let scope='all';
const scopeNames={all:'已领取',saved:'已拍照',pending:'待送达',check:'需要核对'};
const needsCheck=r=>!!r.issue||['unknown','failed'].includes(r.print);
const inScope=(r,key)=>key==='saved'?delivered(r):key==='pending'?!delivered(r):key==='check'?needsCheck(r):true;
const basketRows=()=>own().filter(r=>inScope(r,scope));
const freshPrint=r=>!r.issue&&!r.print&&!delivered(r);
const selected=()=>basketRows().filter(r=>freshPrint(r)&&(!chosen||chosen.has(r.no)));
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
let seq=0;
const waiters=new Map();
window.onOffice=(id,text)=>{
  const done=waiters.get(id);
  if (done) {waiters.delete(id); done(JSON.parse(text));}
};
async function request(action, data={}) {
  if (!window.Driver) throw Error('请在安卓 APP 中连接办公室');
  const reply=await new Promise(resolve=>{
    waiters.set(++seq,resolve);
    Driver.send(seq,action,JSON.stringify(data));
  });
  if (reply.expired) {sheet.close();locked=true;account=null;road=null;render();}
  if (reply.error) throw Error(reply.error);
  return reply;
}
function update(reply, pairing=false) {
  if (!Array.isArray(reply.rows) || !reply.profile || reply.profile==='demo' ||
      (!pairing && reply.profile!==state.profile)) throw Error('办公室返回的清单不匹配，请重新绑定');
  if (!pairing && reply.rows.some(r=>mine(r)&&complete(r)&&!complete(find(r.no)||{}))) {
    speak('arrived');flash('有新到齐的货物，请查看领取区');
  }
  locked=false;state=reply;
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
async function sync() {
  if (locked || local() || syncing || busy || cameraMode || sheet.open || document.hidden) return;
  syncing=true;
  try {
    let contactError='';
    try {await flushContacts();}catch(e){contactError=e.message;}
    if(locked)return;
    const list=await request('list');
    update(list);
    if(contactError)networkError=contactError;
    for (const p of pending) {
      if (cameraMode || document.hidden) break;
      const row=find(p.no);
      if (row && !row.proof && (!mine(row) || row.version!==p.version || !complete(row))) {
        networkError='有照片的单据已变化，请联系办公室核对';
        continue;
      }
      try {
        const ack=await request('proof',p);
        if (ack.id!==p.id) throw Error('办公室未确认照片');
        await storeProof('delete',p.id);
        if (row) {row.proof=true;row.proofState=ack.state;}
        persist();
      } catch (e) { networkError=e.message; if (locked) break; }
    }
    await loadPending();
  } catch (e) { networkError=e.message; }
  finally { syncing=false; if (!cameraMode && !sheet.open && !busy && !$('#query:focus')) render(); }
}
function base(body) {
  const tabs=[['home','首页','home'],['pool','待派','package'],['basket','领取区','inbox'],['route','路线','map'],['more','更多','grid']];
  return `<header><div class="brand"><img src="assets/boyi-logistics-logo-7e1f2994.webp" alt="">博益派送</div>
    ${local()?btn('login','体验 · 登录','link mode','log-in'):btn('refresh',state.name,'link','refresh-cw')}</header>
    <main>${local()?'':`<div class="sync ${networkError?'warning':''}">${networkError?esc(networkError)+' · 以下为手机保存的清单':('大祥S站 · '+new Date(state.updated).toLocaleString('zh-CN',{hour12:false})+' 同步')}${pending.length?' · '+pending.length+' 票照片待传':''}${contacts.length?' · '+contacts.length+' 条联系记录待传':''}</div>`}${body}</main>
    <nav>${tabs.map(([t,n,i])=>`<button data-act="tab" data-id="${t}" ${t===tab?'aria-current="page"':''}><span>${ico(i,22)}</span>${n}</button>`).join('')}</nav>`;
}
const shown = value => value==null || String(value).trim()==='' ? '待核' : esc(value);
function quantity(r) {
  const total=Number.isInteger(r.total)&&r.total>0?r.total:'待核';
  const arrived=Number.isInteger(r.arrived)?r.arrived:'待核';
  return '共 '+total+' 件 · 已到 '+arrived+' 件';
}
function arrive(r) {
  if (!Number.isInteger(r.arrived)||!Number.isInteger(r.total)||r.total<1||r.arrived>r.total) return tag('件数待核','warn');
  return tag(complete(r)?'已到齐':'未到齐',complete(r)?'ok':'warn');
}
function charge(label,value) {
  const raw=String(value??'').trim();
  const valid=/^\d+(?:\.\d+)?$/.test(raw);
  const [yuan,fen='']=raw.split('.');
  const text=valid?'¥'+yuan+'.'+fen.padEnd(2,'0').replace(/^(\d{2}\d*?)0+$/,'$1'):'待核';
  return `<div class="charge ${valid&&Number(raw)===0?'zero':''}"><span>${label}</span><strong>${esc(text)}</strong></div>`;
}
function problemInfo(r) {
  const found=Array.isArray(r.problems), items=found?r.problems:[];
  const headline=!found?'问题件待核':items.length?'有问题件 · '+items.length+' 条':'未登记问题件';
  const stamp=r.problemTime?`<div class="minor">融辉查询时间 ${esc(r.problemTime)}</div>`:'';
  const lines=[['title','主题'],['category','归属类型'],['reason','问题原因'],['site','登记网点'],['registrar','登记人'],
    ['noticeSite','通知网点'],['status','处理状态'],['viewed','查看状态'],['replyStatus','回复状态'],
    ['reply','回复内容'],['replier','回复人'],['replied','回复时间'],['result','处理结果'],['remark','备注'],['picture','是否有图']];
  const body=items.map((item,index)=>`<article>
    <b>${index+1}. ${shown(item.type)}</b><div class="minor">${shown(item.registered)}</div>
    ${lines.filter(([key])=>item[key]).map(([key,name])=>`<div><small>${name}</small> ${esc(item[key])}</div>`).join('')}
    </article>`).join('');
  const empty=found?'本票未查到融辉问题件。':r.problemError?'融辉问题件查询失败，请稍后同步或联系办公室。':'尚未同步融辉问题件，请稍后刷新。';
  return `<details class="problems ${items.length?'has-problems':''}" data-bill="${esc(r.no)}">
    <summary>${ico('file-text',19)}${headline}<span>${ico('chevron-down',20)}</span></summary>
    ${body||`<p>${empty}</p>`}${stamp}</details>`;
}
function info(r) {
  const weight=r.weight==null||String(r.weight).trim()===''?'待核':esc(String(r.weight).replace(/(\.\d*?)0+$/,'$1').replace(/\.$/,''))+' kg';
  return `<div class="cargo">
    <div class="cargo-id"><span>运单号 <bdi>${esc(r.no)}</bdi></span>${arrive(r)}</div>
    <h3>${esc(r.address||'地址待核')}</h3>
    ${contactRows(r)}
    <div class="cargo-goods"><small>货物名称</small> <b>${shown(r.goods)}</b></div>
    <div class="cargo-metrics"><span><small>派送方式</small> ${shown(r.method)}</span><span><small>结算重量</small> ${weight}</span></div>
    <div class="cargo-count">${quantity(r)}</div>
    <div class="charges">${charge('到付运费',r.pay)}${charge('代收货款',r.cod)}</div>
    ${r.detailError?'<p class="warning">融辉详情读取失败，请核实后再收款。</p>':''}
    <div class="tags">${r.issue?tag(r.issue,'warn'):''}${r.r13?tag(r.due?'应签 '+r.due.slice(5):'应签','warn'):''}${r.receipt===false?'':tag(r.receipt?'需要回单':'回单待核','warn')}</div>
    ${problemInfo(r)}
  </div>`;
}
const printing = r => r.print==='sending';
function releaseButton(r,scan=false) {
  if (!mine(r)||delivered(r)) return '';
  if (waitingReport(r))return '<span class="minor">联系异常待传</span>';
  if (printing(r)) return '<span class="minor">打印结束后可取消</span>';
  return btn('release',scan?'撤销本次接单':'取消接单','link cancel-job','corner-up-left',r.no);
}
function callNav(r) {
  return `<div class="actions">${btn('call','打给收货人','','phone',r.no,!r.phone)}${btn('nav',point(r)?'导航':'查地址','primary','navigation',r.no)}</div>`;
}
function title(text,side='') {return `<div class="row heading"><h1>${text}</h1>${side}</div>`;}
function home() {
  const next=route()[0];
  const list=own();
  const stats=['all','saved','pending'].map(key=>{
    const n=list.filter(r=>inScope(r,key)).length;
    return `<button type="button" data-act="details" data-id="${key}" aria-label="${scopeNames[key]} ${n} 票，查看明细"><strong>${n}</strong><span>${scopeNames[key]}${ico('chevron-right',15)}</span></button>`;
  }).join('');
  return title('我的派送','<span class="minor">邵阳大祥S站</span>')+
    `<section class="card overview"><div class="stats">${stats}</div>
    ${btn('photo','拍照签收','brandBtn huge wide','camera')}</section>
    <div class="actions shortcuts">${btn('scan','扫码领货','','maximize')}${btn('tab','待派货物','','package','pool')}</div>
    ${list.some(needsCheck)?btn('details','查看需要核对的货物','wide gap','alert-circle','check'):''}
    ${next?`<section class="card next"><div class="row"><h2>${ico('map-pin')} 下一站</h2>${tag(next.length+' 票')}</div>
       ${info(next[0])}${callNav(next[0])}<div class="cargo-end">${releaseButton(next[0])}</div></section>${btn('tab','查看我的路线','wide','map','route')}`:
    `<section class="card empty">${ico('truck',38)}<h2>${list.length?'暂无可送的货物':'开始领取今天的货物'}</h2>
     <p>${list.length?'未到齐的货物可在领取区查看。':'扫货物条码加入领取区，装好车后一起打印。'}</p>${btn('tab','查看领取区','wide','inbox','basket')}</section>`}
    ${btn('account','我的账户与对账','wide gap','credit-card')}
    ${local()?btn('pair','扫描后台绑定码','link wide','maximize'):''}
    ${local()?'<p class="hint">体验数据仅保存在此手机，不发出真实打印或签收。</p>':''}`;
}
function listCards() {
  const rows=available().filter(r=>(filter==='all'||(filter==='partial'?!complete(r):complete(r))) &&
      [r.address,r.no,r.goods,r.recipient,r.phoneHint].join(' ').toUpperCase().includes(query.trim().toUpperCase()));
  return rows.map(r=>`<section class="card">${info(r)}<div class="actions">
    ${btn('claim','仅领取','','',r.no)}${btn('one',r.print?'领取并补打':'领取并打印','primary','printer',r.no)}</div></section>`).join('') ||
    '<section class="card empty">没有符合条件的待派单</section>';
}
function pool() {
  return title('待派货物',btn('poolmap','地图','link','map'))+
    `${btn('scan','扫码领货','wide brandBtn','maximize')}
    <label class="search">${ico('search')}<input id="query" type="search" placeholder="单号、姓名、电话尾号、地址或品名" aria-label="查找货物" value="${esc(query)}"></label>
    <div class="filters">${[['all','全部 '+available().length],['full','已到齐'],['partial','未到齐']].map(([k,t])=>btn('filter',t,k===filter?'active':'','',k)).join('')}</div>
    <div id="cards">${listCards()}</div>`;
}
function printText(r) {
  if (r.issue&&!r.print) return '暂停派送';
  if (hasLocal(r)) return local()?'体验已拍照':'照片待传';
  if (r.proof) {
    if (local()) return '体验已拍照';
    if (r.signed) return '融辉已签收'+(r.receipt?(r.receiptSent?' · 回单已核':' · 回单待核'):'');
    return ({review:'照片待核对',unknown:'提交结果待核',pilot:'已上传 · 试跑待核',checked:'已核对 · 待签收',ready:'待提交融辉',sending:'提交中'})[r.proofState]||'照片已上传';
  }
  return {waiting:'排队中',sending:'打印中',failed:'打印失败',queued:'打印机已接收',unknown:'出纸待核',demo:'已模拟打印'}[r.print] || '待打印';
}
function printFeedback(r) {
  if(delivered(r))return '';
  const failed=r.print==='failed', uncertain=r.print==='unknown';
  const reason=r.printReason||(failed?'打印没有完成，请先核对出纸。':uncertain?'请先检查是否已出纸，避免重复打印。':'');
  if(!reason&&!failed&&!uncertain)return '';
  const retry=!r.issue&&(failed||uncertain)?btn('again',failed?'重新打印':'核对后补打','wide primary','printer',r.no):'';
  return `<div class="print-feedback warning"><p>${esc(reason)}</p>${retry}</div>`;
}
function basketCard(r) {
  const mark=freshPrint(r)?`<label class="check"><input type="checkbox" data-pick="${esc(r.no)}" ${(!chosen||chosen.has(r.no))?'checked':''}>待打印</label>`:
    tag(printText(r),needsCheck(r)||hasLocal(r)?'warn':['waiting','sending'].includes(r.print)?'':'ok');
  const again=!r.issue&&['queued','demo'].includes(r.print)?btn('again','补打','','printer',r.no):'';
  return `<section class="card">
    <div class="row print-state">${mark}${releaseButton(r)}</div>${printFeedback(r)}${info(r)}
    ${delivered(r)?'':`<div class="actions">${again}${complete(r)&&!r.issue?btn('photo','拍签收单','','camera',r.no):''}</div>`}
    ${!delivered(r)&&!waitingReport(r)?btn('issue',r.issue?'恢复派送':'未送达 · 登记原因','link wide','alert-circle',r.no):''}</section>`;
}
function basket() {
  const rows=basketRows(), count=selected().length, printable=rows.filter(freshPrint).length;
  const heading=scope==='all'?title('领取区',btn('scan','继续扫码','link','maximize')):
    title(scopeNames[scope]+'（'+rows.length+' 票）',btn('tab','查看全部','link','','basket'));
  if(!rows.length)return heading+(scope==='all'?
    `<section class="card empty">还没有领取货物${btn('scan','扫码领货','wide primary gap','maximize')}</section>`:
    `<section class="card empty">暂无${scopeNames[scope]}的货物${btn('tab','返回首页','wide gap','home','home')}</section>`);
  const select=printable?`<div class="row"><label class="check"><input type="checkbox" id="all" ${count===printable?'checked':''}>全选待打印</label><span class="minor">已选 ${count} 票</span></div>`:'';
  const priority=r=>delivered(r)?3:needsCheck(r)?0:freshPrint(r)?1:2;
  const dock=printable?`<div class="dock">${count?btn('batch','批量打印（'+count+' 票）','primary wide','printer'):
    btn('pickAll','选择全部待打印（'+printable+' 票）','wide','check-square')}</div>`:'';
  return heading+select+rows.sort((a,b)=>priority(a)-priority(b)).map(basketCard).join('')+dock;
}
function routes() {
  const seq=route();
  const waiting=own().filter(r=>!complete(r)&&!delivered(r)).length;
  return title('我的路线',btn('map','地图','link','map'))+
    `<p class="minor">${seq.length} 站 · ${ready().length} 票待送 · ${waiting} 票未齐或待核</p>
    <p class="hint">${road&&road.key===planKey(stops(ready(),order))?'按高德驾车距离建议顺序。':'按点位远近建议顺序。'}可点“先送这里”调整，限行以导航为准。</p>
    ${!local()&&seq.length>1?btn('road','按道路距离排路线','wide gap','navigation'):''}
    ${seq.map((group,i)=>`<section class="card"><div class="row"><h2>${ico('map-pin')} ${i===0?'下一站':'第 '+(i+1)+' 站'}</h2>
      ${i?btn('first','先送这里','link','arrow-up',group[0].no):tag(group.length+' 票')}</div>
      ${group.map(r=>`<div class="delivery">${info(r)}
        <div class="actions">${btn('photo','拍照签收','primary','camera',r.no)}${btn('nav',point(r)?'导航':'查地址','','navigation',r.no)}</div>
        <div class="cargo-end">${releaseButton(r)}</div></div>`).join('')}
      </section>`).join('')||btn('tab','去领取货物','wide primary','package','pool')}`;
}
function more() {
  return title('更多')+btn('account','我的账户与对账','wide brandBtn','credit-card')+(local()?btn('login','账号登录','wide gap','log-in'):'')+`<section class="card"><h2>${esc(state.name)} · ${local()?'体验模式':'大祥S站'}</h2>
    <p>${local()?'体验模式使用虚构运单，可用示例条码练习。':'手机联网即可领货和打印。照片保存在本机，联网并打开 APP 后自动上传。'}</p>
    ${btn('pair',local()?'扫码绑定办公室':'重新绑定办公室','wide primary','link-2')}
    ${local()?btn('reset','重置体验数据','wide gap','refresh-ccw'):btn('refresh','同步清单和照片','wide gap','refresh-cw')}</section>
    <section class="card"><div class="row"><h2>语音提示</h2>${btn('voice',localStorage.getItem('mute')==='1'?'开启语音':'关闭语音','',localStorage.getItem('mute')==='1'?'volume-x':'volume-2')}</div></section>
    <section class="card"><div class="row"><h2>连续拍单</h2>${btn('continuous',localStorage.getItem('continuous')==='1'?'关闭连拍':'开启连拍','','camera')}</div><p>同一站送多票时，保存一票后继续拍下一票。</p></section>
    <section class="card"><h2>签收照片</h2>
    <p>${local()?'体验照片只留在手机，重置体验时清除。':'已上传和融辉签收分别显示，待核对的单据由办公室处理。'}</p>
    ${pending.map(p=>`<div class="row"><span>${esc(p.no||'待认单')} · ${local()?'已保存':'待传'}</span>${btn('review','查看','link','',p.id)}</div>`).join('')||'<p>无待传照片</p>'}</section>
    ${local()?'':btn('logout','退出账号','wide gap','log-out')}
    <p class="hint">博益派送 2.1.1 · 内部试用版</p>`;
}
function welcomeScreen() {
  return `<header><div class="brand"><img src="assets/boyi-logistics-logo-7e1f2994.webp" alt="">博益派送</div></header>
    <main class="start"><h1>司机登录</h1><p>邵阳大祥S站</p>
    <section class="card">${networkError?`<p class="warning">${esc(networkError)}</p>`:''}
    <label class="search">${ico('user')}<input id="user" autocomplete="username" placeholder="司机账号" maxlength="40"></label>
    <label class="search">${ico('lock')}<input id="pass" type="password" autocomplete="current-password" placeholder="密码" maxlength="128"></label>
    ${btn('enter','登录','wide brandBtn gap','log-in')}
    ${btn('pair','扫描后台绑定码','wide gap','maximize')}</section>
    ${btn('practice','先用示例练习','link wide','package')}</main>`;
}
function render() {
  if (cameraMode) return;
  if (welcome) {root.innerHTML=welcomeScreen();return;}
  if (locked) {root.innerHTML=`<main>${title('司机登录')}<section class="card"><p>登录已失效，请重新登录。待传照片留在本机。</p>${btn('login','重新登录','wide primary')}</section></main>`;return;}
  if(tab==='account' && account){root.innerHTML=base(account.month?monthlyWallet():wallet());return;}
  const expanded=new Set(Array.from(root.querySelectorAll('.problems[open]'),el=>el.dataset.bill));
  root.innerHTML=base(({home,pool,basket,route:routes,more})[tab]());
  for(const el of root.querySelectorAll('.problems'))el.open=expanded.has(el.dataset.bill);
}
function go(t,view='all') {
  if (sheet.open) sheet.close();
  stopLive();
  preview=''; signImage=''; cameraMode=''; target='';
  for(const el of root.querySelectorAll('.problems[open]'))el.open=false;
  tab=t;scope=view;
  render(); window.scrollTo(0,0);
}
function mapChoices(groups) {
  const located=groups.map(g=>g[0]).filter(point);
  const missing=groups.length-located.length;
  modal('配送地图',`<p>${located.length} 个已定位地址${missing?'，另有 '+missing+' 个地址需逐站查找':''}。仅将坐标和序号交给高德。</p>
    ${Array.from({length:Math.ceil(located.length/10)},(_,i)=>btn('points','查看第 '+(i*10+1)+'–'+Math.min(i*10+10,located.length)+' 个点','wide primary gap','map',i)).join('')}
    ${groups.filter(g=>!point(g[0])).map(g=>btn('nav',g[0].address,'wide gap','search',g[0].no)).join('')}`);
  mapChoices.rows=located;
}
function outside(url) {
  if (!window.Driver || !Driver.open(url)) flash('请在手机上检查地图或拨号应用',true);
}
async function transact(action,rows,reprint=false,reason='') {
  if (syncing) throw Error('正在同步，请稍后再试');
  if (!rows.length || !rows.every(Boolean)) throw Error('请重新检查待处理的运单');
  const orders=rows.map(r=>({no:r.no,version:r.version,...(action==='release'?{print:r.print||''}:{})}));
  if (local()) {
    for (const r of rows) {
      if (action==='issue') r.issue=reason;
      if (action==='claim') r.owner='me';
      if (action==='release') { r.owner=''; r.issue=''; r.version++; }
      if (action==='print') r.print='demo';
    }
    persist();
  } else {
    try {
      const reply=await request(action,{orders,reprint,reason,requestId:randomId()});
      update(reply);
      if (reply.message) flash(reply.message);
      return reply.message || '';
    } catch(e) {
      networkError=e.message;
      if (action==='print' && !e.message.includes('未打印')) throw Error('请核对出纸并同步后再操作。'+e.message);
      throw e;
    }
  }
  return '';
}
async function claim(r) {
  if (!r) throw Error('待派清单里没有这个条码，请核对');
  if (r.owner) { speak('duplicate');throw Error(mine(r)?'这票已在领取区':'已被其他司机领取'); }
  await transact('claim',[r]);
  if (chosen) chosen.add(r.no);
  window.Driver?.buzz();
  speak(complete(r)?'claim':'partial');
  return find(r.no);
}
async function printRows(rows,reprint=false) {
  if (rows.length>50) throw Error('请每批选择不超过 50 票');
  if(!rows.length||rows.some(r=>!r||!mine(r)||r.issue||delivered(r)||
      (reprint?!['failed','unknown','queued','demo'].includes(r.print):!freshPrint(r))))throw Error('打印状态已变化，请同步后核对');
  if(!local())flash('正在提交 '+rows.length+' 票打印，请稍候');
  let message;
  try {message=await transact('print',rows,reprint);}
  catch(e) {if(tab!=='basket')go('basket');throw e;}
  chosen=null;
  go('basket');
  if (!message) flash(local()?'已模拟打印 '+rows.length+' 票，未实际出纸':'已提交 '+rows.length+' 票，请查看打印状态');
}
function openProof(no) {
  const r=find(no);
  if (no && (!r || !mine(r) || !complete(r) || delivered(r))) throw Error('请确认货物已领取、到齐且未拍过');
  if (!ready().length) {
    ask('暂无可签收的货物','先领货，到齐后再拍照。已拍的单据在领取区查看。','tab','去待派列表','pool');
    return;
  }
  camera('sign',no);
}
async function handle(action,id) {
  const r=find(id);
  switch(action) {
    case 'login': case 'enter': case 'logout': case 'exitAccount': case 'account': case 'issue': case 'reason': case 'road':
      await extraAction(action,id);break;
    case 'monthQuery': case 'feeItems': case 'feeHistory': case 'feeForm': case 'feePick': case 'feeRemove': case 'feeSubmit':
    case 'monthDispute': case 'monthConfirm': case 'monthSubmit': await feeAction(action,id);break;
    case 'practice': welcome=false;go('home');break;
    case 'close': sheet.close(); break;
    case 'tab': go(id);break;
    case 'details': go('basket',id);break;
    case 'pickAll': chosen=null;render();break;
    case 'filter': filter=id; render();break;
    case 'continuous': localStorage.setItem('continuous',localStorage.getItem('continuous')==='1'?'0':'1');render();break;
    case 'voice': localStorage.setItem('mute',localStorage.getItem('mute')==='1'?'0':'1');render();break;
    case 'refresh': if(tab==='account')await extraAction('account','');else setTimeout(sync,0); break;
    case 'scan': camera('scan'); break;
    case 'pair':
      if (syncing) throw Error('正在同步，请稍后再试');
      camera('pair'); break;
    case 'one':
    case 'claim': {
      if (action==='one' && r.print) {
        ask('领取并补打？',r.no+' 已申请过打印。请先核实纸单，避免重复出纸。','claimAgain','确认领取并补打',id);
        break;
      }
      const row=await claim(r);render();
      if (action==='one') await printRows([row]);
      else flash('已加入领取区');
      break;
    }
    case 'claimAgain': {
      sheet.close();const row=await claim(r);render();await printRows([row],true);break;
    }
    case 'release': {
      if(!r||!mine(r)||delivered(r)||waitingReport(r)||printing(r))throw Error('请同步核对该票的签收和打印状态');
      modal('确认取消接单？',`<h3>${esc(r.no)}</h3><p>${esc(r.recipient)} · ${esc(r.address)}</p>
        <p>取消后回到公共待派，其他司机可以领取。${r.print==='waiting'?'同时撤回还在排队的打印任务。':r.print?'请把已打印的纸单交回办公室。':''}</p>
        <div class="actions">${btn('close','保留接单')}${btn('doRelease','确认取消','primary','',id)}</div>`);
      break;
    }
    case 'doRelease': {
      if(!r||!mine(r)||delivered(r)||waitingReport(r)||printing(r))throw Error('货物状态已变，请同步核对');
      await transact('release',[r]);sheet.close();chosen?.delete(id);road=null;
      if (order===id) {order='';localStorage.removeItem('first');}
      if (cameraMode==='scan') {
        ignoredScan=id;
        cameraMsg('已取消接单，请扫下一票或手动输入单号');
        $('#scanBtns').innerHTML=scanFooter();
      } else {render();flash('已取消接单，货物已回到待派列表');}
      break;
    }
    case 'cargo': if(r)modal('货物信息',info(r));break;
    case 'again': ask('确认补打？','请先检查 '+tail(r)+' 的出纸情况，避免重复打印。','reprint','确认补打',id);break;
    case 'reprint': sheet.close();await printRows([r],true);break;
    case 'batch': await printRows(selected());break;
    case 'poolmap': mapChoices(stops(available()));break;
    case 'map': mapChoices(route());break;
    case 'points': {
      const points=mapChoices.rows.slice(+id*10,+id*10+10);
      const url=points.length===1?'https://uri.amap.com/marker?position='+points[0].lng+','+points[0].lat+'&name='+encodeURIComponent('送货点')+'&src=boyi':amapUrl(points);
      sheet.close();outside(url);break;
    }
    case 'nav': if (sheet.open) sheet.close();outside(amapUrl(r?[r]:[]));break;
    case 'first': road=null;order=id;localStorage.setItem('first',id);go('route');break;
    case 'call': await dial(id);break;
    case 'pickScreen': $('#contact-file').click();break;
    case 'removeScreen': delete contactDraft.screen;$('#contact-preview').hidden=true;$('#contact-preview').removeAttribute('src');
      $('[data-act="pickScreen"]').textContent='选择通话截图';$('[data-act="removeScreen"]').remove();break;
    case 'saveReport': await saveReport(id);break;
    case 'photo': openProof(id);break;
    case 'review': {
      const p=pending.find(x=>x.id===id);
      modal('已存照片',`<img class="evidence" alt="签收单" src="${esc(p.sign)}">${p.receipt?`<img class="evidence" alt="回单" src="${esc(p.receipt)}">`:''}`);break;
    }
    case 'reset': ask('重置体验数据？','只会清除本机虚构运单和对应的体验照片。','clear','确认重置');break;
    case 'clear':
      if (!local()) return;
      for (const p of pending) await storeProof('delete',p.id);
      pending=[]; state=demoRun(); chosen=null; order=''; filter='all';query='';localStorage.removeItem('first');persist();go('home');break;
    default: await cameraAction(action,id);
  }
}
document.addEventListener('click',async e=>{
  const el=e.target.closest('button[data-act]');
  if (!el || busy || !initialized) return;
  if (el.dataset.act!=='close') $('#notice').hidden=true;
  busy=true;el.setAttribute('aria-busy','true');
  try {await handle(el.dataset.act,el.dataset.id||'');}
  catch(e) {
    if (sheet.open && $('#feeError')) $('#feeError').textContent=e.message;
    else if (el.dataset.act==='saveReport'&&sheet.open&&$('#contact-error')) $('#contact-error').textContent=e.message;
    else {if (sheet.open) sheet.close();flash(e.message,true); if (!cameraMode) render();}
  }
  finally {busy=false;el.removeAttribute('aria-busy');}
});
document.addEventListener('input',e=>{
  if (e.target.id==='query') {query=e.target.value;$('#cards').innerHTML=listCards();}
});
document.addEventListener('change',e=>{
  const el=e.target;
  if (el.id==='all') chosen=el.checked?null:new Set();
  else if (el.dataset.pick) {
    if (!chosen) chosen=new Set(selected().map(r=>r.no));
    if (el.checked) chosen.add(el.dataset.pick);else chosen.delete(el.dataset.pick);
  } else return;
  render();
});
window.driverBack=()=>{
  if (busy) return true;
  if (sheet.open) sheet.close();
  else if (cameraMode) exitCamera();
  else if (tab!=='home') go('home');
  else return false;
  return true;
};
window.addEventListener('DOMContentLoaded', async()=>{
  try {recover();await loadPending();initialized=true;render();await sync();}
  catch(e) {root.textContent='本机存储暂不可用，请检查剩余空间后重新打开。';}
});
setInterval(()=>{
  if (!local() && own().some(r=>['waiting','sending'].includes(r.print))) sync();
},6000);
setInterval(sync,45000);
window.addEventListener('online',sync);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)sync();});

function randomId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)),x=>x.toString(16).padStart(2,'0')).join('');
}
async function signedIn(result) {
  update(result,true);welcome=false;
  await loadPending();
  chosen=road=account=null;filter='all';query=order='';
  localStorage.removeItem('first');
  go('home');flash('已登录 '+state.name);setTimeout(sync,0);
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
      <div class="row"><span>到付代收</span><strong>${amount(r.collect)}</strong></div>`;
  return title('我的账户',btn('account','刷新','link','refresh-cw'))+
    (local()?'<p class="warning">练习账单 · 虚构金额。每拍一票示例单，待核增加派费 10 元和增值服务 3 元。</p>':'')+
    `<section class="card wallet"><h2>应付余额</h2><strong class="balance">${amount(account.balance)}</strong>
     ${parts(account)}
     <p class="hint">仅含已确认未付款的单。到付代收单列，不抵扣余额。${account.missingCollect?esc(account.missingCollect)+' 票到付未记录。':''}</p></section>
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
    case 'login': modal('司机登录',`<label class="search"><input id="user" autocomplete="username" placeholder="司机账号" maxlength="40"></label><label class="search"><input id="pass" type="password" autocomplete="current-password" placeholder="密码" maxlength="128"></label>${btn('enter','登录','wide primary gap','log-in')}`);break;
    case 'enter': {
      if(syncing) throw Error('正在同步，请稍后再试');
      const result=await request('login',{login:$('#user').value.trim(),password:$('#pass').value,expected:hasUploads()&&!local()?state.profile:''});
      await signedIn(result);break;
    }
    case 'logout':
      if(syncing || hasUploads()) throw Error('请先同步照片和联系记录再退出');
      ask('退出司机账号？','已上传的单据和账单仍保留在后台。','exitAccount','确认退出');break;
    case 'exitAccount':
      if(syncing||hasUploads()) throw Error('请等照片和联系记录传完');
      await request('logout');Driver.logout();welcome=true;localStorage.removeItem('runV2');localStorage.removeItem('first');account=road=chosen=null;
      state=demoRun();order=query='';networkError='';filter='all';await loadPending();go('home');break;
    case 'account':
      if (local()) {account=practiceStatement();go('account');}
      else {
        if(tab!=='account') feePanel='items';
        await getMonth(tab==='account'&&account?.month?account.month:feeMonth());
      }
      break;
    case 'issue':
      if (find(id).issue) {await transact('issue',[find(id)]);render();break;}
      chooseReason(find(id));break;
    case 'reason': editReport(id);break;
    case 'road': {
      const sorted=stops(ready(),order);
      const ids=sorted.map(g=>g[0].no);
      const answer=await request('route',{ids});
      if(answer.ids.length!==ids.length||ids.some(n=>!answer.ids.includes(n))) throw Error('路线已变化，请同步');
      road={...answer,key:planKey(sorted)};render();break;
    }
  }
}
