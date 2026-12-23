(() => {
  'use strict';
  const $=s=>document.querySelector(s), box=$('#dd-dialog'), filter=$('#dd-filter');
  const edit=$('#dd').dataset.edit==='1', base='/dispatch/drivers/';
  const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
  const button=(id,text,style='ghost-btn',no='')=>`<button type="button" class="${style}" data-dd="${id}" data-no="${esc(no)}">${esc(text)}</button>`;
  const field=(label,id,value='',type='text')=>`<label>${label}<input type="${type}" id="dd-${id}" value="${esc(value)}" autocomplete="off"></label>`;
  const print={waiting:'排队中',sending:'打印中',queued:'打印机已接收',unknown:'出纸待核',failed:'未打印'};
  const proof={retake:'待司机重拍',pilot:'试跑待核',review:'人工核对',checked:'试跑已核',ready:'待提交',sending:'提交中',verify:'回查中',unknown:'结果待核',signed:'已核实'};
  const actions={contact:'联系异常',dial:'点击拨号',match:'人工认单',print:'申请打印',claim:'接单',problem:'问题件审核',problem_result:'问题件回查',release:'取消接单',assign:'改派',issue:'派送异常',proof:'上传照片',checked:'试跑核对',verify:'融辉回查',retake:'要求重拍',print_result:'打印结果',sign_result:'签收结果',location:'纠正位置',resolve:'恢复派送'};
  const canPublish=$('#dd').dataset.publish==='1';
  const problemStates={review:'待办公室处理',ready:'等待上传融辉',sending:'正在处理',failed:'上传失败',unknown:'结果不明，禁止重传',verify:'等待回查',verified:'融辉已核实',closed:'已结束'};
  let data,active='全部',current,loading=false,writing=false;
  const value=name=>$('#dd-'+name).value;
  const options=()=>data.drivers.map(d=>`<option value="${d.id}">${esc(d.name)}${d.bound?' · 已登录':''}</option>`).join('');
  const late=r=>r.overdue===true;
  const checkMoney=r=>!r.signed&&[r.pay,r.cod].some(v=>!/^0+(?:\.0+)?$/.test(String(v??'').trim()));
  const abnormal=r=>r.issue||r.retakeReason||r.reason||r.printReason||['unknown','review'].includes(r.proofState)||['unknown','failed'].includes(r.print);
  const tabs={'全部':()=>true,'待接单':r=>!r.driverId,'派送中':r=>r.driverId&&!r.proof&&!r.issue,'应签未签':r=>r.r13&&!r.signed,
    '逾期未签':late,'收款核实':checkMoney,'打印异常':r=>['unknown','failed'].includes(r.print),'需重拍':r=>!!r.retakeReason,'待核照片':r=>r.proofId&&r.proofState!=='signed','异常':abnormal,'已签收':r=>r.signed};
  async function request(action,payload) {
    const headers={'Content-Type':'application/json','X-Requested-With':'XMLHttpRequest'};
    if(action==='printer-test'||action==='printer-save')headers['X-Browser-Request-UUID']=payload.requestId||crypto.randomUUID();
    const resp=await fetch(base+action,{method:payload?'POST':'GET',headers,
      body:payload?JSON.stringify(payload):undefined,cache:'no-store',signal:AbortSignal.timeout(action.startsWith('printer-')?40000:20000)});
    const result=await resp.json();
    if(!resp.ok||result.error)throw Error(result.error||result.message||'请求失败，请刷新后核对');
    return result;
  }
  function render() {
    if(!data)return;
    const term=filter.elements.query.value.trim().toUpperCase(),driver=filter.elements.driver.value;
    const all=data.rows.filter(r=>(!driver||String(r.driverId)===driver)&&[r.no,r.address,r.goods,r.recipient].join(' ').toUpperCase().includes(term));
    $('#dd-tabs').innerHTML=((data.reports||[]).length?button('reports','司机问题件 '+data.reports.length,'dd-warn'):'')+((data.inbox||[]).length?button('inbox','待认单 '+data.inbox.length,'dd-warn'):'')+Object.keys(tabs).map(k=>`<button type="button" data-dd="filter" data-no="${k}" aria-pressed="${k===active}">${k} ${all.filter(tabs[k]).length}</button>`).join('');
    const rows=all.filter(tabs[active]).sort((a,b)=>Number(late(b))-Number(late(a))||(a.due||'末').localeCompare(b.due||'末'));
    const cols=['运单 / 到货日','货物与收货地址','到货件数','司机','签收联','签收进度','应签时间','操作'];
    $('#dd-body').innerHTML=rows.length?`<table><thead><tr>${cols.map(x=>`<th>${x}</th>`).join('')}</tr></thead><tbody>${rows.map(r=>{
      const fields=[esc(r.no)+`<small>${esc(r.date)}</small>`,esc(r.goods)+`<small>${esc(r.address)}</small>`,
        `${r.arrived??'—'} / ${r.total??'—'}${!r.total||r.total!==r.arrived?'<small class="dd-warn">未到齐</small>':''}`,
        esc(r.name||'待接单')+`<small>本单拨号 ${esc(r.dialCount??'待核')} 次</small>`,print[r.print]||'待打印',
        `<span class="${abnormal(r)?'dd-warn':r.signed?'dd-good':''}">${esc(r.issue||(r.signed?'已签收':proof[r.proofState]||(r.driverId?'派送中':'待派')))}</span><small>${esc(r.retakeReason||r.reason||r.printReason)}</small>`,
        `<span class="${late(r)?'dd-warn':''}">${esc(r.due||(r.r13?'待核时间':'—'))}</span>`,
        button('detail',r.proofId?'查看照片':'查看详情','dd-text',r.no)];
      return `<tr>${fields.map((v,i)=>`<td data-label="${cols[i]}"><div>${v}</div></td>`).join('')}</tr>`;
    }).join('')}</tbody></table>`:'<div class="dd-empty">当前筛选条件下没有运单</div>';
  }
  async function refresh() {
    if(loading||box.open)return;
    loading=true;
    try {
      const result=await request('data');
      if(box.open)return;
      if(!Array.isArray(result?.drivers)||!Array.isArray(result?.rows)||typeof result.automatic!=='boolean'||
         !result.arrival||!result.r13)
        throw Error('派送数据不完整，请刷新重试。');
      data=result;
      const driver=filter.elements.driver,old=driver.value;
      driver.innerHTML='<option value="">全部司机</option>'+options();driver.value=old;
      $('#dd-sync').textContent=`${data.automatic?'正常单自动提交':'试跑核对'} · 到货 ${data.arrival} · 应签 ${data.r13} · 每分钟刷新`;
      render();
    } catch(e){
      data=null;
      $('#dd-tabs').replaceChildren();
      $('#dd-body').replaceChildren();
      filter.elements.driver.innerHTML='<option value="">全部司机</option>';
      const reason=e.name==='TimeoutError'?'请求超时，请刷新重试。':
        e instanceof TypeError||e instanceof SyntaxError?'网络或响应异常，请刷新重试。':e.message;
      $('#dd-sync').textContent='读取失败。'+reason;
    }
    finally {loading=false;}
  }
  function modal(title,html) {
    $('#dd-error').hidden=false;
    $('#dd-title').textContent=title;$('#dd-content').innerHTML=html;$('#dd-error').textContent='';
    if(!box.open)box.showModal();
  }
  const choice=(label,empty='')=>`<label>${label}<select id="dd-driver">${empty}${options()}</select></label>`;
  const who=()=>Number(value('driver'));
  function account() {
    modal('司机账号',data.drivers.length?
      choice('选择派件账单中的司机')+field('登录账号','login')+field('设置新密码，至少 8 位','password','','password')+
      `<p>设置或重置密码后，原手机退出登录。也可生成五分钟有效的一次性绑定码。</p><div class="dd-actions">${button('saveAccount','保存账号','primary-btn')}${button('activate','生成绑定码')}${button('statement','查看对账')}${button('disable','停用登录')}</div>`:
      '请先在财务的派件账单里登记司机。');
    if(data.drivers.length){const fill=()=>{$('#dd-login').value=data.drivers.find(d=>d.id===who())?.login_name||'';$('#dd-password').value='';};
      $('#dd-driver').onchange=fill;fill();}
  }
  function routeFields() {
    const settings=data.routeSettings;
    if(!settings)return '<p>未读取到导航设置，请刷新后核对。</p>';
    const point=settings.station;
    return `<section class="dd-route-settings" aria-labelledby="dd-route-title">
      <h3 id="dd-route-title" class="section-title">多点导航</h3>
      <p>请从高德地图核实网点车辆入口的 GCJ-02 坐标。两项都留空时，司机无法选择送完回站。</p>
      <div class="dd-station">
        ${field('入口经度','station-lng',point?.lng)}${field('入口纬度','station-lat',point?.lat)}
      </div>
      ${field('每段导航点数（含终点）','capacity',settings.capacity,'number')}
      <p>可填 1 至 50，以司机手机的高德地图实测为准。如果导航漏点，请调小点数。</p>
    </section>`;
  }
  function routeConfig() {
    if(!data.routeSettings)return {};
    const x=value('station-lng').trim(),y=value('station-lat').trim(),capacity=Number(value('capacity'));
    if(!Number.isInteger(capacity)||capacity<1||capacity>50)throw Error('每段导航点数应为 1 至 50 的整数。');
    if(!x&&!y)return {routeSettings:{station:null,capacity}};
    if(!x||!y)throw Error('入口经度和纬度需一起填写，或同时留空。');
    const lng=Number(x),lat=Number(y);
    if(![x,y].every(v=>/^\d+(?:\.\d{1,7})?$/.test(v))||!(lng>73&&lng<136&&lat>3&&lat<54))
      throw Error('请核实高德入口经纬度，最多保留七位小数。');
    return {routeSettings:{station:{lng,lat},capacity}};
  }
  function printerSettings() {
    const panel=$('#dd-printer'),general=$('#dd-general');
    if(!panel)return;
    const tab=$('#dd-printer-tab'),other=$('#dd-general-tab'),fields=panel.querySelector('fieldset');
    const host=$('#dd-print-host'),select=$('#dd-print-name'),status=$('#dd-print-status');
    const detect=$('#dd-print-detect'),save=$('#dd-print-save'),test=$('#dd-print-test'),reload=$('#dd-print-reload');
    let saved,generation=0,ready=false,pending=false;
    const current=id=>id===generation&&panel.isConnected&&box.open;
    function tell(message,tone='') {
      status.textContent=message;
      status.className=tone;
    }
    function buttons() {
      test.disabled=pending||!ready||!select.value;
      save.disabled=test.disabled||(saved.source==='saved'&&host.value.trim()===saved.host&&select.value===saved.printer);
    }
    function clear() {
      generation++;
      ready=false;
      host.removeAttribute('aria-invalid');
      window.BoyiFeedback.buttonBusy(detect,false);
      select.replaceChildren(new Option('请先检测连接',''));
      select.disabled=true;
      buttons();
      tell('请检测连接，获取这台电脑的打印机。');
    }
    function apply(config) {
      if(typeof config?.host!=='string'||typeof config.printer!=='string'||!config.printer||
          !['default','saved'].includes(config.source)||typeof config.revision!=='string'||!/^[0-9a-f]{32}$/.test(config.revision))
        throw Error('打印设置不完整，请重新读取。');
      saved=config;
      host.value=config.host;
      const label=config.source==='default'?'沿用原设置 ':'当前设置 ';
      $('#dd-print-current').textContent=config.host?label+config.printer+' · '+config.host:'尚未设置门店打印电脑';
    }
    const failure=error=>error.name==='TimeoutError'?'请求超时，请检查连接。':
      error instanceof TypeError||error instanceof SyntaxError?'网络或响应异常，请检查连接。':error.message;
    async function load() {
      const id=++generation;
      reload.hidden=true;
      tell('正在读取打印设置…');
      try {
        const result=await request('printer-read',{});
        if(!current(id))return;
        apply(result);
        fields.disabled=false;
        if(saved.host)scan();
        else tell('填写门店电脑地址后，点击「检测连接」。');
      } catch(error) {
        if(!current(id))return;
        tell(failure(error),'dd-warn');
        reload.hidden=false;
      }
    }
    async function scan() {
      if(detect.disabled||fields.disabled)return;
      const address=host.value.trim(),previous=select.value;
      clear();
      const id=generation,parts=address.split('.');
      if(parts.length!==4||parts[0]!=='100'||!parts.every(s=>/^(0|[1-9]\d{0,2})$/.test(s)&&Number(s)<256)||
          Number(parts[1])<64||Number(parts[1])>127) {
        host.setAttribute('aria-invalid','true');
        tell('请输入有效的 Tailscale IPv4 地址，不含端口。','dd-warn');
        host.focus();
        return;
      }
      window.BoyiFeedback.buttonBusy(detect,true,'检测中…');
      tell('正在连接门店电脑…');
      try {
        const {printers}=await request('printer-detect',{host:address});
        if(!current(id))return;
        if(!Array.isArray(printers)||printers.some(n=>typeof n!=='string'||!n.trim()))
          throw Error('打印机列表不完整，请重新检测。');
        if(!printers.length)throw Error('打印服务在线，未找到打印机。请检查门店电脑的打印机设置。');
        const counts=new Map();
        for(const name of printers)counts.set(name,(counts.get(name)||0)+1);
        const choices=[...counts].map(([name,n])=>{
          const option=new Option(n>1?name+'（同名，无法选择）':name,name);
          option.disabled=n>1;
          return option;
        });
        select.replaceChildren(new Option('请选择打印机',''),...choices);
        const preferred=previous||(saved.host===address?saved.printer:'');
        select.value=counts.get(preferred)===1?preferred:'';
        ready=choices.some(option=>!option.disabled);
        select.disabled=!ready;
        buttons();
        if(!ready)tell('所有打印机都存在同名，请在门店电脑区分名称后重新检测。','dd-warn');
        else if(counts.size!==printers.length)tell('同名打印机已禁用，请选择名称唯一的打印机。','dd-warn');
        else if(preferred&&!select.value)tell('打印服务在线，未找到原打印机。请重新选择。','dd-warn');
        else tell('打印服务在线 · 找到 '+printers.length+' 台打印机','dd-good');
      } catch(error) {
        if(current(id))tell(failure(error),'dd-warn');
      } finally {
        if(current(id))window.BoyiFeedback.buttonBusy(detect,false);
      }
    }
    async function write(isTest) {
      const trigger=isTest?test:save;
      if(pending||trigger.disabled||!ready)return;
      const id=generation,target={host:host.value.trim(),printer:select.value};
      pending=fields.disabled=other.disabled=reload.disabled=true;
      window.BoyiFeedback.buttonBusy(trigger,true,isTest?'发送中…':'保存中…');
      buttons();
      tell(isTest?'正在发送一张测试页…':'正在复核打印机并保存…');
      try {
        const reply=isTest?await request('printer-test',{...target,requestId:crypto.randomUUID()}):
          await request('printer-save',{...target,revision:saved.revision});
        if(!current(id))return;
        if(isTest){
          const queued=reply?.state==='queued';
          tell(queued?'测试页已发送至 '+target.printer+'，请核对出纸。':reply?.reason||'打印结果不明，请先核对出纸，勿重复打印。',queued?'dd-good':'dd-warn');
        } else {
          if(reply?.host!==target.host||reply.printer!==target.printer||reply.source!=='saved')throw Error('保存结果不一致，请重新读取。');
          apply(reply);
          reload.hidden=true;
          tell('已保存，司机下次打印将使用这台打印机。','dd-good');
        }
      } catch(error) {
        if(!current(id))return;
        const uncertain=error.name==='TimeoutError'||error instanceof TypeError||error instanceof SyntaxError;
        const advice=isTest?' 未自动重试，请先核对出纸。':' 请重新读取后核对。';
        tell(failure(error)+(uncertain?advice:''),'dd-warn');
        if(!isTest)reload.hidden=false;
      } finally {
        if(current(id)){
          pending=fields.disabled=other.disabled=reload.disabled=false;
          window.BoyiFeedback.buttonBusy(trigger,false);
          buttons();
        }
      }
    }
    function switchTo(printing) {
      if(pending||panel.hidden!==printing)return;
      tab.setAttribute('aria-pressed',String(printing));
      other.setAttribute('aria-pressed',String(!printing));
      panel.hidden=!printing;
      general.hidden=printing;
      $('#dd-error').hidden=printing;
      if(printing&&!generation)load();
    }
    tab.onclick=()=>switchTo(true);
    other.onclick=()=>switchTo(false);
    reload.onclick=()=>{clear();fields.disabled=true;$('#dd-print-current').textContent='';load();};
    host.oninput=clear;
    host.onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing&&!e.repeat)scan();};
    detect.onclick=scan;
    select.onchange=()=>{
      buttons();
      tell(!select.value?'请选择打印机。':save.disabled?'当前使用 '+select.value:'已选 '+select.value+'，保存后生效。');
    };
    save.onclick=()=>write(false);
    test.onclick=()=>write(true);
  }
  function config() {
    modal('派送设置',$('#dd-printer-template').innerHTML+
      '<section id="dd-general" aria-labelledby="dd-general-tab"><p>按北京时间计算，应签日过后仍未签收，次日计入「逾期未签」。</p>'+
      `<label>签收方式<select id="dd-auto"><option value="0">办公室签收（试跑核对）</option><option value="1">正常单自动提交融辉签收</option></select></label>
      <div id="dd-auto-info" hidden><p>仅自动提交开启后新上传的正常单。异常单由办公室核实。</p>
      ${data.automatic?'':field('启用时请输入“核对后启用”','confirm')}
      <span id="dd-confirm-error" class="dd-warn" role="alert"></span></div>`+routeFields()+button('saveConfig','保存设置','primary-btn')+'</section>');
    printerSettings();
    const mode=$('#dd-auto'),confirm=$('#dd-confirm');
    function clearError(){
      $('#dd-confirm-error').textContent='';
      confirm?.removeAttribute('aria-invalid');
    }
    if(confirm){
      confirm.setAttribute('aria-describedby','dd-confirm-error');
      confirm.oninput=clearError;
    }
    mode.value=data.automatic?'1':'0';
    $('#dd-auto-info').hidden=!data.automatic;
    mode.onchange=()=>{
      $('#dd-auto-info').hidden=mode.value!=='1';
      if(confirm)confirm.value='';
      clearError();
      $('#dd-error').textContent='';
    };
    if(data.routeSettings){
      for(const input of box.querySelectorAll('.dd-station input'))input.inputMode='decimal';
      Object.assign($('#dd-capacity'),{min:'1',max:'50',step:'1'});
    }
  }
  const problemStatus=state=>problemStates[state]||'状态待核';
  const confirmed=r=>r.driver_confirmed===true||r.driver_confirmed===1;
  const allowProblem=(r,op)=>{
    if(!canPublish||!Number.isSafeInteger(r.id)||r.id<=0||!Number.isSafeInteger(r.attempt)||r.attempt<0||!r.tracking_number)return false;
    if(op==='verifyProblem')return r.state==='unknown';
    if(op==='closeProblem')return r.state==='review'||r.state==='failed';
    return op==='publishProblem'&&r.state==='failed'&&confirmed(r)&&(r.guid===''||r.guid===null);
  };
  async function contactPhoto(id) {
    const result=await request('contact-image/'+encodeURIComponent(id));
    if(typeof result.image!=='string'||!result.image.startsWith('data:image/jpeg;base64,'))throw Error('通话截图内容无效，请重新核对');
    const img=new Image();
    img.src=result.image;
    try {await img.decode();} catch {throw Error('通话截图无法显示，请重新核对');}
    return img;
  }
  async function showReport(r) {
    const retry=allowProblem(r,'publishProblem');
    modal('司机问题件详情',`<div class="dd-report" data-report="${esc(r.id)}">
      <p>${esc(r.tracking_number)} · ${esc(r.name)} · ${esc(r.created_at)}</p>
      <h3 class="section-title">${esc(r.problem_type)} · ${esc(problemStatus(r.state))}</h3>
      <p>融辉归属　${esc(r.owner_type||'待核')}</p>
      <p class="dd-description">${esc(r.description)}</p>
      ${r.reason?`<p class="dd-warn">${r.state==='failed'?'失败原因　':''}${esc(r.reason)}</p>`:''}
      <div class="dd-evidence" role="status">正在读取通话截图…</div>
      <div class="dd-actions">
        ${allowProblem(r,'verifyProblem')?button('verifyProblem','只回查融辉','primary-btn',r.id):''}
        ${allowProblem(r,'closeProblem')?button('closeProblem','结束审核','ghost-btn',r.id):''}
      </div></div>`);
    box.scrollTop=0;
    const evidence=$('.dd-evidence');
    try {
      const image=await contactPhoto(r.id);
      if(!box.open||!evidence.isConnected)return;
      image.alt='待核对的通话截图';
      evidence.replaceChildren(image);
      if(retry)$('#dd-content .dd-actions').insertAdjacentHTML('afterbegin',button('publishProblem','核对后重试','primary-btn',r.id));
    } catch(error) {
      if(!box.open||!evidence.isConnected)return;
      evidence.textContent='读取通话截图失败。'+error.message;
      evidence.classList.add('dd-warn');
    }
  }
  async function problemAction(r,op) {
    const panel=$('#dd-content .dd-report');
    if(!panel||panel.dataset.report!==String(r.id)||!allowProblem(r,op))throw Error('当前记录不可操作，请刷新核对');
    if(op==='publishProblem') {
      if(!panel.querySelector('.dd-evidence img'))throw Error('请先核对原始通话截图');
      const ok=await window.boyiAsk(`运单 ${r.tracking_number}。请确认司机说明和通话截图无误，且融辉还没有登记本次问题件。重试将沿用原说明和同一张截图。`,
        {title:'重试上传融辉？',ok:'确认重试'});
      if(!ok)return;
    }
    if(op==='closeProblem'&&!await window.boyiAsk('保留本次联系记录和截图，不再上传融辉。此操作不会恢复派送。',
        {title:'结束本次审核？',ok:'确认结束'}))return;
    if(!box.open||!panel.isConnected)return;
    try {
      await request(op,{eventId:r.id,no:r.tracking_number,attempt:r.attempt});
    } catch(error) {
      // A failed response is not proof that the office did not accept a retry.
      panel.querySelector('.dd-actions')?.remove();
      const reason=error.name==='TimeoutError'?'请求超时':error instanceof TypeError||error instanceof SyntaxError?'网络或响应异常':error.message;
      throw Error(reason+'。请关闭后刷新核对结果，避免重复操作。');
    }
    box.close();
    window.BoyiFeedback?.toast(op==='closeProblem'?'已结束审核':op==='verifyProblem'?'已申请回查融辉':'已申请重试，请稍后核对融辉结果');
    return refresh();
  }
  async function journal(no) {
    const log=await request('history'+(no?'?no='+encodeURIComponent(no):''));
    const totals=log.dials||[];
    const summary=`<h3 class="section-title">${no?'本单':'全部运单'}拨号记录</h3>
      <p>按司机累计点击次数，时间来自手机。打开拨号界面不代表已接通。</p>
      ${totals.map(d=>`<div class="dd-line"><strong>${esc(d.name)} · 点击 ${esc(d.count)} 次</strong><span>打开拨号 ${esc(d.opened)} 次</span><small>最近 ${esc(d.last)}</small></div>`).join('')||'<p>暂无拨号记录</p>'}
      <h3 class="section-title">最近 200 条操作</h3>`;
    return summary+(log.events.map(e=>`<div class="dd-line"><span>${esc(e.actor)} · ${esc(actions[e.action]||e.action)} ${esc(e.action==='problem_result'?(problemStates[e.detail]||e.detail):(print[e.detail]||proof[e.detail]||e.detail))}</span>
      <small>${esc(e.tracking_number)} · ${esc(e.tappedAt||e.created_at)}</small>
      ${e.problemType?`<div>${esc(e.problemType)} · ${esc(problemStatus(e.problemState))}<br>${esc(e.description)}</div>`:''}
      ${e.hasImage?button('screen','查看通话截图','dd-text',e.id):''}</div>`).join('')||'暂无操作记录');
  }
  async function detail(no) {
    const r=data.rows.find(x=>x.no===no);current=r;
    const history=await journal(no);
    const pictures=r.proofId?(await request('proof/'+r.proofId)).images:[];
    const amount=v=>v==null?'待核':'¥'+esc(v);
    modal(no,`<p>派送司机 ${esc(r.name||'待接单')} · ${esc(r.method||'方式待核')} · ${esc(r.goods||'品名待核')} · 共 ${r.total??'—'} 件，已到 ${r.arrived??'—'} 件</p>
      <p>收货人 ${esc(r.recipient||'待核')} · ${esc(r.phone||r.phoneHint||'电话待核')}<br>${esc(r.address)}</p>
      <p>结算重量 ${r.weight==null?'待核':esc(r.weight)+' kg'} · 到付运费 ${amount(r.pay)} · 代收货款 ${amount(r.cod)}</p>
      <p>${esc(r.retakeReason||r.reason||r.issue||r.printReason)} ${r.receipt==null?'回单要求待核':r.receipt?'需要回单 · '+esc(r.receiptCode||'回单号待核'):'无需回单'} ${r.partialClaim?' · 接单时未到齐':''}</p>
      ${pictures.map((src,i)=>`<img alt="${i?'回单':'签收单'}" src="${esc(src)}">`).join('')}
      ${edit?`<div class="dd-actions">${r.proofId&&r.proofState==='pilot'?button('checked','试跑核对通过','primary-btn'):''}
      ${r.proofId&&!['ready','sending','signed','verify'].includes(r.proofState)?button('verify','只回查融辉'):''}
      ${!r.signed&&['checked','pilot','review'].includes(r.proofState)?button('askRetake','要求重拍'):''}
      ${r.issue?button('resolve','恢复派送'):''}${!r.proof?button('transfer','分配或改派')+button('point','校正位置'):''}</div>`:''}
      ${history}`);
  }
  async function handle(op,no) {
    if(op==='close'){box.close();return;}
    if(!data)return refresh();
    if(op==='reports')return modal('司机问题件',data.reports.map(r=>
      `<div class="dd-line dd-report-line"><span>${esc(r.tracking_number)} · ${esc(r.name)}<br>${esc(r.problem_type)} · ${esc(problemStatus(r.state))}</span>
      ${button('report','核对详情','dd-text',r.id)}</div>`).join(''));
    if(['report','publishProblem','verifyProblem','closeProblem'].includes(op)){
      const r=data.reports.find(x=>String(x.id)===no);
      if(!r)throw Error('记录已变化，请刷新后查看');
      if(op==='report'){showReport(r);return;}
      return problemAction(r,op);
    }
    if(op==='screen'){
      const trigger=$('#dd-content [data-dd="screen"][data-no="'+no+'"]');
      const image=trigger.parentElement.querySelector('img');
      if(image){image.remove();trigger.textContent='查看通话截图';return;}
      const preview=await contactPhoto(no);
      if(!box.open||!trigger.isConnected)return;
      preview.alt='司机提交的通话截图';
      trigger.parentElement.append(preview);trigger.textContent='收起通话截图';
      return;
    }
    if(op==='filter'){active=no;render();return;}
    if(op==='inbox')return modal('待认单照片',data.inbox.map(i=>`<div class="dd-line"><span>${esc(i.name)} · ${esc(i.created_at)}</span>${button('identify','查看照片','ghost-btn',i.id)}</div>`).join(''));
    if(op==='identify'){
      const item=data.inbox.find(i=>i.id===no);
      const photos=await request('proof/'+no);
      const choices=data.rows.filter(r=>r.driverId===item.driver_id&&!r.proof&&!r.issue&&r.total&&r.total===r.arrived);
      return modal('人工认单 · '+item.name,`<img alt="待认单签收照" src="${esc(photos.images[0])}">${edit?`<label>核对本人的运单<select id="dd-order"><option value="">请选择</option>${choices.map(r=>`<option value="${esc(r.no)}">${esc(r.no)} · ${esc(r.address)}</option>`).join('')}</select></label><p>关联后交人工复核，不自动提交融辉。</p>${button('match','确认关联','primary-btn',no)}`:''}`);
    }
    if(op==='match'){
      const r=data.rows.find(x=>x.no===value('order'));
      if(!r)throw Error('请先核对并选择运单');
      await request('match',{no:r.no,version:r.version,proofId:no});box.close();return refresh();
    }
    if(op==='account')return account();
    if(op==='settings')return config();
    if(op==='detail')return detail(no);
    if(op==='log')return modal('派送操作与拨号记录',await journal(''));
    if(op==='disable')return modal('停用登录',`<p>${esc(data.drivers.find(d=>d.id===who()).name)} 的手机将退出登录，保留运单和账单。</p>`+button('revoke','确认停用','primary-btn',who()));
    if(op==='transfer')return modal('分配或改派',choice('派送司机','<option value="">退回公共待派</option>')+button('assign','确认分配','primary-btn'));
    if(op==='point')return modal('校正高德位置',field('经度','lng',current.lng)+field('纬度','lat',current.lat)+button('location','保存位置','primary-btn'));
    if(op==='askRetake')return modal('要求重拍',`<p>保留原图和记录，将这票退回司机重拍。</p><label>重拍原因（可选）<input id="dd-retakeReason" maxlength="100" placeholder="例如签名未拍全"></label>`+button('retake','确认退回','primary-btn'));
    if(op==='statement'){
      const summary=await request('statement/'+who());
      const show=v=>v==null?'待计算':'¥'+esc(v);
      return modal('司机对账 · '+data.drivers.find(d=>d.id===who()).name,
        `<p>应付余额 ${show(summary.balance)} · 到付运费 ${show(summary.collect)} · 待核 ${show(summary.pending)} · ${summary.missing} 票待计算</p>`+
        summary.items.map(r=>`<div class="dd-line"><strong>${esc(r.no)} · ${esc(r.state)}</strong><span>应付 ${show(r.payable)}</span>
        <small>派费 ${show(r.delivery)} · 增值服务 ${show(r.value)} · 其他增值 ${show(r.extra)} · 到付 ${show(r.collect)}</small></div>`).join(''));
    }
    if(op==='activate'){
      const {qr}=await request(op,{driver:who()});
      modal('扫码登录', '<canvas width="300" height="300" aria-label="一次性绑定码"></canvas><p>请本人使用博益派送扫码，五分钟有效。</p>');
      const ctx=$('#dd-content canvas').getContext('2d'),matrix=new ZXing.QRCodeWriter().encode(qr,ZXing.BarcodeFormat.QR_CODE,300,300,new Map());
      ctx.fillStyle='white';ctx.fillRect(0,0,300,300);ctx.fillStyle='black';
      for(let y=0;y<300;y++)for(let x=0;x<300;x++)if(matrix.get(x,y))ctx.fillRect(x,y,1,1);
      return;
    }
    if(op==='saveAccount')await request('account',{driver:who(),login:value('login'),password:value('password')});
    else if(op==='revoke')await request(op,{driver:Number(no)});
    else if(op==='saveConfig'){
      const automatic=value('auto')==='1',confirm=automatic&&!data.automatic?value('confirm').trim():'';
      if(automatic&&!data.automatic&&confirm!=='核对后启用'){
        $('#dd-error').textContent='';
        $('#dd-confirm-error').textContent='请输入“核对后启用”以开启自动签收。';
        $('#dd-confirm').setAttribute('aria-invalid','true');
        $('#dd-confirm').focus();
        $('#dd-confirm').scrollIntoView({block:'center'});
        return;
      }
      await request('settings',{automatic,confirm,...routeConfig()});
    }
    else await request(op,{no:current.no,version:current.version,proofId:current.proofId,
      ...(op==='retake'?{reason:value('retakeReason').trim()}:op==='assign'?{driver:who()}:op==='location'?{lng:value('lng'),lat:value('lat')}:{})});
    box.close();window.BoyiFeedback?.toast('已保存');await refresh();
  }
  document.addEventListener('click',async e=>{
    const el=e.target.closest('[data-dd]');if(!el||writing)return;
    writing=true;
    // Keep the dialog opener focused so the browser can restore it on close.
    if(el.dataset.dd!=='settings')el.disabled=true;
    try{await handle(el.dataset.dd,el.dataset.no);}
    catch(error){$(box.open?'#dd-error':'#dd-sync').textContent=error.message;}
    finally{
      writing=false;el.disabled=false;
      if(box.open&&el.isConnected&&['publishProblem','closeProblem'].includes(el.dataset.dd))el.focus({preventScroll:true});
    }
  });
  box.addEventListener('close',()=>{$('#dd-content').replaceChildren();});
  filter.onsubmit=e=>{e.preventDefault();refresh();};filter.oninput=render;
  setInterval(()=>{if(!document.hidden)refresh();},60000);refresh();
})();
