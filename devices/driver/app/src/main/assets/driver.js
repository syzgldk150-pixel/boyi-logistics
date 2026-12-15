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
let state = JSON.parse(localStorage.getItem('run') || 'null') || demoRun();
let tab='home', filter='all', query='', order=localStorage.getItem('first')||'', chosen=null;
let busy=false, syncing=false, noticeTimer, networkError='', pending=[], initialized=false;
let cameraMode='', target='', preview='', signImage='', media=null, backTo='home';
const persist = () => localStorage.setItem('run',JSON.stringify(state));
const find = no => state.rows.find(r=>r.no===no);
const own = () => state.rows.filter(mine);
const hasLocal = r => pending.some(p=>p.no===r.no);
const delivered = r => r.proof || hasLocal(r);
const ready = () => own().filter(r=>complete(r) && !delivered(r));
const route = () => stops(ready(),order);
const available = () => state.rows.filter(r=>!r.owner);
const selected = () => own().filter(r=>!r.print && !delivered(r) && (!chosen || chosen.has(r.no)));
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
  if (reply.error) throw Error(reply.error);
  return reply;
}
function update(reply, pairing=false) {
  if (!Array.isArray(reply.rows) || !reply.profile || reply.profile==='demo' ||
      (!pairing && reply.profile!==state.profile)) throw Error('办公室返回的清单不匹配，请重新绑定');
  state=reply;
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
  pending=(await storeProof('getAll')).filter(p=>p.profile===state.profile);
}
async function sync() {
  if (local() || syncing || busy || cameraMode || sheet.open || document.hidden) return;
  syncing=true;
  try {
    const list=await request('list');
    update(list);
    for (const p of pending) {
      if (cameraMode || document.hidden) break;
      const row=find(p.no);
      if (!row || !mine(row) || row.version!==p.version || !complete(row)) {
        networkError='有照片的单据已变化，请联系办公室核对';
        continue;
      }
      try {
        const ack=await request('proof',p);
        if (ack.id!==p.id) throw Error('办公室未确认照片');
        await storeProof('delete',p.id);
        row.proof=true;
        persist();
      } catch (e) { networkError=e.message; break; }
    }
    await loadPending();
  } catch (e) { networkError=e.message; }
  finally { syncing=false; if (!cameraMode && !sheet.open && !busy && !$('#query:focus')) render(); }
}
function base(body) {
  const tabs=[['home','首页','home'],['pool','待派','package'],['basket','领取区','inbox'],['route','路线','map'],['more','更多','grid']];
  return `<header><div class="brand"><img src="assets/boyi-logistics-logo-7e1f2994.webp" alt="">博益派送</div>
    ${local()?btn('pair','体验模式 · 绑定','link mode','link-2'):btn('refresh',state.name,'link','refresh-cw')}</header>
    <main>${local()?'':`<div class="sync ${networkError?'warning':''}">${networkError?esc(networkError)+' · 以下为手机保存的清单':('大祥S站 · '+new Date(state.updated).toLocaleString('zh-CN',{hour12:false})+' 同步')}${pending.length?' · '+pending.length+' 票照片待传':''}</div>`}${body}</main>
    <nav>${tabs.map(([t,n,i])=>`<button data-act="tab" data-id="${t}" ${t===tab?'aria-current="page"':''}><span>${ico(i,22)}</span>${n}</button>`).join('')}</nav>`;
}
function arrive(r) {
  if (!Number.isInteger(r.arrived)) return tag('到货件数待核','warn');
  return tag((complete(r)?'已到齐 ':'未到齐 ')+r.arrived+'/'+r.total+' 件',complete(r)?'ok':'warn');
}
function info(r) {
  return `<h3>${esc(r.address)}</h3><div class="meta">${tail(r)}<b>·</b>${esc(r.goods || '品名待核')}</div>
    <div class="tags">${arrive(r)}${r.receipt===false?'':tag(r.receipt?'需要回单':'回单待核','warn')}${r.pay?tag('到付 ¥'+r.pay,'warn'):''}</div>`;
}
function callNav(r) {
  return `<div class="actions">${btn('call','打电话','','phone',r.no,!r.phone)}${btn('nav',point(r)?'导航':'查地址','primary','navigation',r.no)}</div>`;
}
function title(text,side='') {return `<div class="row heading"><h1>${text}</h1>${side}</div>`;}
function home() {
  const next=route()[0];
  const list=own();
  const saved=list.filter(delivered).length;
  const stats=[['已领取',list.length],['已拍照',saved],['待送达',list.length-saved]];
  return title('我的派送','<span class="minor">邵阳大祥S站</span>')+
    `<section class="card overview"><div class="stats">${stats.map(([l,n])=>`<div><strong>${n}</strong>${l}</div>`).join('')}</div>
    ${btn('photo','拍照签收','brandBtn huge wide','camera')}</section>
    <div class="actions shortcuts">${btn('scan','扫码领货','','maximize')}${btn('tab','待派货物','','package','pool')}</div>
    ${next?`<section class="card next"><div class="row"><h2>${ico('map-pin')} 下一站</h2>${tag(next.length+' 票')}</div>
       ${info(next[0])}${callNav(next[0])}</section>${btn('tab','查看我的路线','wide','map','route')}`:
    `<section class="card empty">${ico('truck',38)}<h2>${list.length?'暂无可送的货物':'开始领取今天的货物'}</h2>
     <p>${list.length?'未到齐的货物可在领取区查看。':'扫货物条码加入领取区，装好车后一起打印。'}</p>${btn('tab','查看领取区','wide','inbox','basket')}</section>`}
    ${local()?'<p class="hint">体验数据仅保存在此手机，不发出真实打印或签收。</p>':''}`;
}
function listCards() {
  const rows=available().filter(r=>(filter==='all'||(filter==='partial'?!complete(r):complete(r))) &&
      (r.address+' '+r.no+' '+r.goods).toUpperCase().includes(query.trim().toUpperCase()));
  return rows.map(r=>`<section class="card">${info(r)}<div class="actions">
    ${btn('claim','仅领取','','',r.no)}${btn('one','领取并打印','primary','printer',r.no)}</div></section>`).join('') ||
    '<section class="card empty">没有符合条件的待派单</section>';
}
function pool() {
  return title('待派货物',btn('poolmap','地图','link','map'))+
    `${btn('scan','扫码领货','wide brandBtn','maximize')}
    <label class="search">${ico('search')}<input id="query" type="search" placeholder="地址、运单号或品名" aria-label="查找货物" value="${esc(query)}"></label>
    <div class="filters">${[['all','全部 '+available().length],['full','已到齐'],['partial','未到齐']].map(([k,t])=>btn('filter',t,k===filter?'active':'','',k)).join('')}</div>
    <div id="cards">${listCards()}</div>`;
}
function printText(r) {
  if (hasLocal(r)) return '照片待传';
  if (r.proof) return local()?'体验已拍照':'照片已交办公室';
  return {queued:'已交打印机',unknown:'出纸待核',demo:'已模拟打印'}[r.print] || '待打印';
}
function basket() {
  const rows=own(), count=selected().length;
  const canPrint=rows.filter(r=>!r.print&&!delivered(r));
  return title('领取区',btn('scan','继续扫码','link','maximize'))+
    (rows.length?`<div class="row"><label class="check"><input type="checkbox" id="all" ${count&&count===canPrint.length?'checked':''} ${canPrint.length?'':'disabled'}>全选待打印</label><span class="minor">已选 ${count} 票</span></div>
    ${rows.sort((a,b)=>Number(!!a.print||delivered(a))-Number(!!b.print||delivered(b))).map(r=>`<section class="card">
    <div class="row">${(!r.print && !delivered(r))?`<label class="check"><input type="checkbox" data-pick="${esc(r.no)}" ${(!chosen||chosen.has(r.no))?'checked':''}>待打印</label>`:tag(printText(r),r.print==='unknown'||hasLocal(r)?'warn':'ok')}
      ${delivered(r)?'':btn('release','退回待派','link quiet','',r.no)}</div>${info(r)}
    ${delivered(r)?'':`<div class="actions">${r.print?btn('again','补打','','printer',r.no):''}${complete(r)?btn('photo','拍签收单','','camera',r.no):''}</div>`}</section>`).join('')}
    <div class="dock">${btn('batch','批量打印（'+count+' 票）','primary wide','printer','',!count)}</div>`:
      `<section class="card empty">${ico('inbox',36)}<h2>还没有领取货物</h2>${btn('scan','扫码领货','wide primary','maximize')}</section>`);
}
function routes() {
  const seq=route();
  const waiting=own().filter(r=>!complete(r)&&!delivered(r)).length;
  return title('我的路线',btn('map','地图','link','map'))+
    `<p class="minor">${seq.length} 站 · ${ready().length} 票待送 · ${waiting} 票未齐或待核</p>
    <p class="hint">按点位远近建议顺序，可点“先送这里”调整。道路和限行以导航核实为准。</p>
    ${seq.map((group,i)=>`<section class="card"><div class="row"><h2>${ico('map-pin')} ${i===0?'下一站':'第 '+(i+1)+' 站'}</h2>
      ${i?btn('first','先送这里','link','arrow-up',group[0].no):tag(group.length+' 票')}</div>
      <h3>${esc(group[0].address)}</h3>${group.map(r=>`<div class="row delivery"><span>${tail(r)} · ${r.total} 件${r.receipt?' · 回单':''}${r.pay?' · 到付 ¥'+esc(r.pay):''}</span>${btn('photo','拍照','link','camera',r.no)}</div>`).join('')}
      ${callNav(group[0])}</section>`).join('')||btn('tab','去领取货物','wide primary','package','pool')}`;
}
function more() {
  return title('更多')+`<section class="card"><h2>${esc(state.name)} · ${local()?'体验模式':'大祥S站'}</h2>
    <p>${local()?'体验模式使用虚构运单，可用示例条码练习。':'领货和打印请连接办公室网络。照片会在 APP 打开且连回办公室后传送。'}</p>
    ${btn('pair',local()?'扫码绑定办公室':'重新绑定办公室','wide primary','link-2')}
    ${local()?btn('reset','重置体验数据','wide gap','refresh-ccw'):btn('refresh','同步清单和照片','wide gap','refresh-cw')}</section>
    <section class="card"><div class="row"><h2>语音提示</h2>${btn('voice',localStorage.getItem('mute')==='1'?'开启语音':'关闭语音','',localStorage.getItem('mute')==='1'?'volume-x':'volume-2')}</div></section>
    <section class="card"><h2>签收照片</h2>
    <p>${local()?'体验照片只留在手机，重置体验时清除。':'办公室收到照片后，仍需在融辉完成签收。'}</p>
    ${pending.map(p=>`<div class="row"><span>${esc(p.no)} · ${local()?'已保存':'待传'}</span>${btn('review','查看','link','',p.no)}</div>`).join('')||'<p>无待传照片</p>'}</section>
    <p class="hint">博益派送 0.1.0 · 内部试用版</p>`;
}
function render() {
  if (cameraMode) return;
  root.innerHTML=base(({home,pool,basket,route:routes,more})[tab]());
}
function go(t) {
  if (sheet.open) sheet.close();
  stopLive();
  preview=''; signImage=''; cameraMode=''; target='';
  tab=t;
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
async function transact(action,rows,reprint=false) {
  if (syncing) throw Error('正在同步，请稍后再试');
  if (!rows.length || !rows.every(Boolean)) throw Error('请重新检查待处理的运单');
  const orders=rows.map(r=>({no:r.no,version:r.version}));
  if (local()) {
    for (const r of rows) {
      if (action==='claim') r.owner='me';
      if (action==='release') { r.owner=''; r.print=''; }
      if (action==='print') r.print='demo';
    }
    persist();
  } else {
    try {
      const reply=await request(action,{orders,reprint});
      update(reply);
      if (reply.message) flash(reply.message,true);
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
  const message=await transact('print',rows,reprint);
  chosen=null;
  go('basket');
  if (!message) flash(local()?'已模拟打印 '+rows.length+' 票，未实际出纸':'已交打印机，请核对实际出纸');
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
    case 'close': sheet.close(); break;
    case 'tab': go(id);break;
    case 'filter': filter=id; render();break;
    case 'voice': localStorage.setItem('mute',localStorage.getItem('mute')==='1'?'0':'1');render();break;
    case 'refresh': setTimeout(sync,0); break;
    case 'scan': camera('scan'); break;
    case 'pair':
      if (syncing) throw Error('正在同步，请稍后再试');
      camera('pair'); break;
    case 'one':
    case 'claim': {
      const row=await claim(r);render();
      if (action==='one') await printRows([row]);
      else flash('已加入领取区');
      break;
    }
    case 'release': ask('退回待派列表？','退回后其他司机可以领取这票货。已出纸的签收单请交回办公室。','doRelease','确认退回',id);break;
    case 'doRelease': sheet.close(); await transact('release',[r]); render();flash('已退回待派列表');break;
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
    case 'first': order=id;localStorage.setItem('first',id);go('route');break;
    case 'call': if (r.phone) outside('tel:'+r.phone);break;
    case 'photo': openProof(id);break;
    case 'review': {
      const p=pending.find(x=>x.no===id);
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
  catch(e) {if (sheet.open) sheet.close();flash(e.message,true); if (!cameraMode) render();}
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
  try {await loadPending();initialized=true;render();await sync();}
  catch(e) {root.textContent='本机存储暂不可用，请检查剩余空间后重新打开。';}
});
setInterval(sync,45000);
window.addEventListener('online',sync);
