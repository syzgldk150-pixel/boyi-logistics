(() => {
  'use strict';
  const $=s=>document.querySelector(s), box=$('#dd-dialog'), filter=$('#dd-filter');
  const edit=$('#dd').dataset.edit==='1', base='/dispatch/drivers/';
  const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
  const button=(id,text,style='ghost-btn',no='')=>`<button type="button" class="${style}" data-dd="${id}" data-no="${esc(no)}">${esc(text)}</button>`;
  const field=(label,id,value='',type='text')=>`<label>${label}<input type="${type}" id="dd-${id}" value="${esc(value)}" autocomplete="off"></label>`;
  const print={waiting:'排队中',sending:'打印中',queued:'打印机已接收',unknown:'出纸待核',failed:'打印失败',cancelled:'已撤销'};
  const proof={retake:'待司机重拍',pilot:'试跑待核',review:'人工核对',checked:'试跑已核',ready:'待提交',sending:'提交中',verify:'回查中',unknown:'结果待核',signed:'已核实'};
  const actions={arrival_report:'实物点齐上报',arrival_close:'到货核实完成',handover:'跨天核实',day_release:'跨天退回待接单',delivery_mark:'送达标记',contact:'联系异常',dial:'点击拨号',match:'人工认单',print:'申请打印',claim:'接单',problem:'问题件审核',problem_result:'问题件回查',release:'取消接单',assign:'改派',issue:'派送异常',proof:'上传照片',review_sign:'复核提交融辉',checked:'试跑核对',verify:'融辉回查',retake:'要求重拍',print_result:'打印结果',sign_result:'签收结果',location:'纠正位置',resolve:'恢复派送'};
  const canPublish=$('#dd').dataset.publish==='1';
  const problemStates={review:'待办公室处理',ready:'等待上传融辉',sending:'正在处理',failed:'上传失败',unknown:'结果不明，禁止重传',verify:'等待回查',verified:'融辉已核实',closed:'已结束'};
  let data,active='全部',current,loading=false,writing=false;
  const value=name=>$('#dd-'+name).value;
  const options=()=>data.drivers.map(d=>`<option value="${d.id}">${esc(d.name)}${d.bound?' · 已登录':''}</option>`).join('');
  const classifications={due:'今日应签',exempt:'今日免责',future:'未到应签日',pickup:'自提','':'未到应签日'};
  const sheetTabs=new Set(['全部','待接单','今日应签','今日免责']);
  const reviewOnly=r=>r.signClass==='pickup'||!!r.abnormalSign;
  const openDelivery=r=>r.published&&!r.signed&&!reviewOnly(r)&&['due','exempt','future'].includes(r.signClass);
  const collectionFields=[['pay','到付'],['cod','代收']];
  // The API supplies decimal strings. Preserve precision and never treat a missing value as zero.
  function amountText(value) {
    const match=/^(\d+)(?:\.(\d+))?$/.exec(String(value??'').trim());
    return match?match[1]+'.'+(match[2]||'').padEnd(2,'0'):'';
  }
  const positive=amount=>/[1-9]/.test(amount);
  const checkMoney=r=>!r.signed&&collectionFields.some(([key])=>positive(amountText(r[key])));
  function collectionInfo(r) {
    const amounts=[],missing=[];
    const style=r.signed?'dd-amount dd-settled':'dd-amount';
    for(const [key,label] of collectionFields){
      const amount=amountText(r[key]);
      if(positive(amount))amounts.push('<strong class="'+style+'">'+label+' ¥'+amount+'</strong>');
      else if(!amount)missing.push(label);
    }
    if(!r.signed&&missing.length){
      const name=missing.length===2?'金额':missing[0];
      const reason=r.moneyStatus==='failed'?'查询失败':r.moneyStatus==='pending'?'待查询':'未获取';
      amounts.push('<em class="dd-money-note">'+name+reason+'</em>');
    }
    return amounts.join('');
  }
  // The office owns these tasks until delivery is checked. Keep the original driver for history.
  const handoverLabels={unknown:'送达待确认',delivered:'已送未签'};
  const handedOver=r=>!r.signed&&!r.receiptReviewOnly&&['unknown','delivered'].includes(r.handover);
  const exceptionTypes={
    '跨天待核':handedOver,
    '到货件数异常':r=>!!r.arrivalReports?.length,
    '司机上报':r=>!handedOver(r)&&!r.signed&&!!r.issue,
    '需重拍':r=>!handedOver(r)&&!r.signed&&(!!r.retakeReason||r.proofState==='retake'),
    '待核照片':r=>!handedOver(r)&&!!r.proofId&&!r.receiptReviewOnly&&['pilot','review','unknown'].includes(r.proofState),
  };
  const abnormal=r=>Object.values(exceptionTypes).some(matches=>matches(r));
  let exceptionFilter='全部异常';
  function filterExceptions(rows) {
    const group=$('#dd-exceptions');
    group.hidden=active!=='异常';
    if(group.hidden){group.replaceChildren();return rows;}
    const choices={'全部异常':()=>true,...exceptionTypes};
    group.innerHTML=Object.keys(choices).map(name=>
      `<button type="button" data-dd="exception" data-no="${name}" aria-pressed="${name===exceptionFilter}">${name} ${rows.filter(choices[name]).length}</button>`
    ).join('');
    return rows.filter(choices[exceptionFilter]);
  }
  const tabs={
    '全部':r=>r.published,
    '待接单':r=>openDelivery(r)&&r.claimable,
    '今日应签':r=>openDelivery(r)&&r.signClass==='due',
    '今日免责':r=>openDelivery(r)&&r.signClass==='exempt',
    '派送中':r=>!r.reportOnly&&!handedOver(r)&&!r.outsideReview&&!reviewOnly(r)&&r.driverId&&!r.signed&&!r.proof&&!r.issue,
    '待收款':r=>!reviewOnly(r)&&checkMoney(r),
    '异常':abnormal,
    '表外待核':r=>r.outsideReview,
    '已签收':r=>r.signed,
  };
  async function request(action,payload) {
    const headers={'Content-Type':'application/json','X-Requested-With':'XMLHttpRequest'};
    if(action==='printer-test'||action==='printer-save')headers['X-Browser-Request-UUID']=payload.requestId||crypto.randomUUID();
    const resp=await fetch(base+action,{method:payload?'POST':'GET',headers,
      body:payload?JSON.stringify(payload):undefined,cache:'no-store',signal:AbortSignal.timeout(action.startsWith('printer-')||action==='arrival-recheck'?40000:20000)});
    const result=await resp.json();
    if(!resp.ok||result.error)throw Error(result.error||result.message||'请求失败，请刷新后核对');
    return result;
  }
  const photoLabels={sign:'签收联',receipt:'回单'};
  const hasPhoto=(r,kind)=>r?.proofId&&(kind==='sign'||r.hasReceipt===true);
  function photoButton(r,kind) {
    const label=photoLabels[kind];
    if(!hasPhoto(r,kind))return `<span class="dd-no-photo" role="img" aria-label="未上传${label}">—</span>`;
    return `<button type="button" class="dd-thumbnail" data-dd="${kind}" data-no="${esc(r.no)}"
      aria-label="放大查看 ${esc(r.no)} 的${label}">
      <img src="${base}${kind}-thumb/${encodeURIComponent(r.proofId)}" alt="" decoding="async" loading="lazy">
    </button>`;
  }
  $('#dd-body').addEventListener('error',event=>{
    const thumb=event.target.closest('.dd-thumbnail');
    if(!thumb)return;
    thumb.textContent='预览失败';
    thumb.setAttribute('aria-label','预览失败，点击查看 '+thumb.dataset.no+' 的'+photoLabels[thumb.dataset.dd]+'原图');
    thumb.title='点击查看原图';
  },true);
  const canReviewSign=r=>edit&&r.canReviewSign===true&&r.proofState==='review'&&!!r.proofId&&!r.signed;
  function showPhoto(no,kind) {
    const label=photoLabels[kind];
    const row=data.rows.find(r=>r.no===no);
    if(!hasPhoto(row,kind))throw Error(label+'照片已变化，请刷新核对。');
    const review=kind==='sign'&&canReviewSign(row)
      ?`<div class="dd-review-link"><p>${esc(row.reason)}</p>${button('detail','复核签收','primary-btn',no)}</div>`:'';
    modal(label+' · '+no,review+`<div class="dd-photo-view"><p role="status">正在读取${label}…</p></div>`);
    const view=$('#dd-content .dd-photo-view');
    const image=new Image();
    image.alt='运单 '+no+' 的'+label;
    image.onload=()=>{if(view.isConnected&&box.open)view.replaceChildren(image);};
    image.onerror=()=>{if(view.isConnected&&box.open)view.firstChild.textContent=label+'读取失败，请关闭后刷新重试。';};
    image.src=base+kind+'-photo/'+encodeURIComponent(row.proofId);
  }
  const sheetHeaders=['运单编号','规划应签收时间','问题件类型','登记时间','内容','登记网点',
    '货物品名','包装类型','货物件数','收件人地址','送货方式','到货件数',photoLabels.sign,photoLabels.receipt];
  const emptyList='<div class="dd-empty">当前筛选条件下没有运单，请调整筛选。</div>';
  const photoClass=i=>i===12?'dd-sign':i===13?'dd-receipt':'';
  function sheetTable(rows) {
    if(!rows.length)return emptyList;
    return `<table class="customer-service-table dd-sheet" aria-label="飞书应签明细与签收凭证">
      <thead><tr>${sheetHeaders.map((name,i)=>`<th scope="col" class="${photoClass(i)}">${name}</th>`).join('')}</tr></thead>
      <tbody>${rows.sort((a,b)=>a.sheetOrder-b.sheetOrder).map(r=>{
        const state=classifications[r.signClass];
        const label=state+(r.sheetColor==='yellow'?'，件数不符':'');
        const fields=r.sheetCells.map(esc);
        fields[0]=`<button type="button" class="dd-waybill" data-dd="detail" data-no="${esc(r.no)}"
            title="${label} · 查看接单、打印和签收详情" aria-label="${fields[0]}，${label}，查看详情">${fields[0]}</button>`;
        fields.push(photoButton(r,'sign'),photoButton(r,'receipt'));
        return `<tr data-color="${esc(r.sheetColor)}">${fields.map((v,i)=>
          `<td class="${photoClass(i)}" data-label="${sheetHeaders[i]}">${v}</td>`).join('')}</tr>`;
      }).join('')}</tbody></table>`;
  }
  // Reports survive release and reassignment. They never become published sheet rows.
  function operationRows(driver) {
    const rows=new Map(data.rows.filter(r=>!driver||String(r.driverId)===driver).map(r=>[r.no,{...r}]));
    for(const report of data.arrivalReports||[]) {
      if(driver&&String(report.driverId)!==driver)continue;
      if(!rows.has(report.no))rows.set(report.no,{no:report.no,reportOnly:true,
        name:report.name,arrived:report.arrived,total:report.total});
      (rows.get(report.no).arrivalReports??=[]).push(report);
    }
    return Array.from(rows.values());
  }
  function render() {
    if(!data)return;
    const term=filter.elements.query.value.trim().toUpperCase(),driver=filter.elements.driver.value;
    const all=operationRows(driver).filter(r=>
      [r.no,r.address,r.goods,r.recipient,...(r.sheetCells||[]),...(r.arrivalReports||[]).map(a=>a.code)]
        .join(' ').toUpperCase().includes(term));
    const ready=data.signPublication?.state==='ready';
    const blocked=key=>!ready&&(sheetTabs.has(key)||key==='表外待核');
    $('#dd-tabs').innerHTML=((data.reports||[]).length?button('reports','司机问题件 '+data.reports.length,'dd-warn'):'')+
      ((data.inbox||[]).length?button('inbox','待认单 '+data.inbox.length,'dd-warn'):'')+
      Object.keys(tabs).map(k=>`<button type="button" data-dd="filter" data-no="${k}" aria-pressed="${k===active}">${k} ${blocked(k)?'待核':all.filter(tabs[k]).length}</button>`).join('');
    const rows=filterExceptions(all.filter(tabs[active]));
    const body=$('#dd-body');
    if(blocked(active)) {
      body.innerHTML=`<div class="dd-empty" role="status">${esc(data.signPublication?.message||'应签明细尚未核实，请稍后刷新。')}</div>`;
      return;
    }
    if(sheetTabs.has(active)) {
      body.innerHTML=sheetTable(rows);
      return;
    }
    renderOperations(rows);
  }
  function renderOperations(rows) {
    const cols=[
      ['bill','运单 / 到货日'],['cargo','货物与收货地址'],['pieces','到货件数'],['driver','司机'],
      ['sign',photoLabels.sign],['receipt',photoLabels.receipt],['progress','签收进度'],['due','应签时间'],['action','操作'],
    ];
    const compactHeadings={bill:'运单与货物',pieces:'件数 / 司机',progress:'进度 / 应签时间'};
    const heading=(key,label)=>compactHeadings[key]
      ?`<span class="dd-wide-heading">${label}</span><span class="dd-compact-heading">${compactHeadings[key]}</span>`:label;
    const line=(value,tag='span',style='')=>`<${tag} class="${style}" title="${esc(value)}">${esc(value)}</${tag}>`;
    const note=value=>value?line(value,'small'):'';
    $('#dd-body').innerHTML=rows.length?`<table class="customer-service-table dd-operations" aria-label="派送运单">
      <thead><tr>${cols.map(([key,label])=>`<th scope="col" class="dd-${key}">${heading(key,label)}</th>`).join('')}</tr></thead>
      <tbody>${rows.map(r=>{
        const progress=r.reportOnly?'到货待核':r.abnormalSign?'异常签收':r.outsideReview?'表外待核':handedOver(r)?'跨天待核':r.signed?'已签收':r.issue||(r.receiptReviewOnly?'回单待核':proof[r.proofState])||(r.driverId?'派送中':'待派');
        const signError=abnormal(r);
        const fields=[
          line(r.no)+note(r.date),
          r.reportOnly?line('司机点齐上报')+note(r.arrivalReports[0].code):line(r.goods||'—')+collectionInfo(r)+note(r.address),
          `<span>${esc(r.arrived??(r.scanClaim||r.reportOnly?'无数据':'—'))} / ${esc(r.total??'—')}</span>`+
            (r.arrivalReports?line('到货待核','small','dd-warn'):r.physicalConfirmed?note('已核实'):
              !r.total||r.total!==r.arrived?'<small class="dd-warn">未到齐</small>':''),
          line(r.name||(r.claimable?'待接单':'未分配'))+note(r.reportOnly?'上报人':`本单拨号 ${r.dialCount??'待核'} 次`),
          photoButton(r,'sign'),photoButton(r,'receipt'),
          line(progress,'span',r.signed?'dd-good':signError||r.outsideReview?'dd-warn':'')+
            (r.abnormalSign?note(r.abnormalSign.reason||r.reviewReason):r.outsideReview?note(r.reviewReason):handedOver(r)?note(handoverLabels[r.handover]):r.signed&&exceptionTypes['待核照片'](r)?line('签收照待核','small','dd-warn'):
              r.receiptReviewOnly?note(r.signed?'回单待核':''):note(r.retakeReason||r.reason)),
          line(r.due||(r.published?'待核时间':'—')),
          (r.arrivalReports?button('arrival','核实到货','dd-text customer-service-row-btn',r.no):'')+
            (r.reportOnly?'':button('detail',handedOver(r)&&edit?'核实详情':'查看详情','dd-text customer-service-row-btn',r.no)),
        ];
        return `<tr>${cols.map(([key,label],i)=>`<td class="dd-${key}" data-label="${label}"><div>${fields[i]}</div></td>`).join('')}</tr>`;
      }).join('')}</tbody></table>`:emptyList;
  }
  async function refresh() {
    if(loading||box.open)return;
    loading=true;
    try {
      const result=await request('data');
      if(box.open)return;
      if(!Array.isArray(result?.drivers)||!Array.isArray(result?.rows)||typeof result.automatic!=='boolean'||
         !result.arrival||!result.r13||('arrivalReports' in result&&!Array.isArray(result.arrivalReports)))
        throw Error('派送数据不完整，请刷新重试。');
      const publication=result.signPublication;
      const ready=publication?.state==='ready';
      if(ready&&result.rows.some(r=>typeof r.published!=='boolean'||(r.published&&
        (!Array.isArray(r.sheetCells)||r.sheetCells.length!==12||r.sheetCells[0]!==r.no||
         !Number.isInteger(r.sheetOrder)||r.sheetOrder<1||!Object.hasOwn(classifications,r.signClass)||
         !['red','yellow',''].includes(r.sheetColor)))))throw Error('应签明细不完整，请刷新核对。');
      const body=$('#dd-body');
      for(const key of ['red','yellow']){
        const color=publication?.[key+'Color'];
        body.style.setProperty('--dd-'+key,/^#[0-9a-f]{6}$/i.test(color)?color:'');
      }
      data=result;
      const driver=filter.elements.driver,old=driver.value;
      driver.innerHTML='<option value="">全部司机</option>'+options();driver.value=old;
      $('#dd-sync').innerHTML=`<span>${data.automatic?'正常单自动提交':'试跑核对'} · 每分钟刷新</span>
        <span>到货 ${esc(data.arrival)}</span><span class="${ready?'':'dd-warn'}">应签 ${esc(ready?publication.at:publication?.message||'尚未核实')}</span>`;
      render();
    } catch(e){
      data=null;
      $('#dd-tabs').replaceChildren();
      $('#dd-exceptions').hidden=true;
      $('#dd-exceptions').replaceChildren();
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
    $('#dd-content').scrollTop=0;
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
    const list=$('#dd-print-name'),status=$('#dd-print-status');
    const save=$('#dd-print-save'),test=$('#dd-print-test'),reload=$('#dd-print-reload');
    let saved,generation=0,pending=false;
    const current=id=>id===generation&&panel.isConnected&&box.open;
    // The station owns the connection. Keep full queue names for exact matching only.
    const label=name=>name.replace(/^\\\\[^\\]+\\/,'');
    const virtual=new Set(['导出为WPS PDF','OneNote (Desktop)','Microsoft XPS Document Writer','Microsoft Print to PDF','Fax']);
    const selected=()=>list.querySelector('input:checked')?.value;
    function tell(message,tone='') {
      status.textContent=message;
      status.className=tone;
    }
    function buttons() {
      test.disabled=pending||fields.disabled||!selected();
      save.disabled=test.disabled||(saved.source==='saved'&&selected()===saved.printer);
    }
    function apply(config) {
      if(typeof config?.host!=='string'||typeof config.printer!=='string'||!config.printer||
          !['default','saved'].includes(config.source)||typeof config.revision!=='string'||!/^[0-9a-f]{32}$/.test(config.revision))
        throw Error('打印设置不完整，请重新获取。');
      saved=config;
    }
    function markDefault() {
      list.querySelector('#dd-print-current')?.remove();
      const active=Array.from(list.querySelectorAll('input')).find(item=>item.value===saved.printer);
      if(!active)return;
      const badge=document.createElement('span');
      badge.id='dd-print-current';
      badge.textContent='当前默认';
      active.parentElement.append(badge);
    }
    function showPrinters(printers) {
      if(!Array.isArray(printers)||printers.some(n=>typeof n!=='string'||!label(n).trim()))
        throw Error('打印机列表不完整，请重新获取。');
      printers=printers.filter(name=>!virtual.has(label(name)));
      if(!printers.length)throw Error('未找到可用的签收联打印机，请检查门店电脑上的打印机。');
      const counts=new Map();
      for(const name of printers)counts.set(label(name),(counts.get(label(name))||0)+1);
      for(const name of new Set(printers)){
        const row=document.createElement('label'),radio=document.createElement('input'),text=document.createElement('span');
        radio.type='radio';
        radio.name='dd-printer';
        radio.value=name;
        radio.disabled=counts.get(label(name))>1;
        radio.checked=!radio.disabled&&saved.printer===name;
        text.textContent=label(name)+(radio.disabled?'（同名，无法选择）':'');
        row.append(radio,text);
        if(radio.checked)list.prepend(row);
        else list.append(row);
      }
      markDefault();
      fields.hidden=fields.disabled=false;
      save.hidden=test.hidden=false;
      buttons();
      if(counts.size!==printers.length){
        tell('有同名打印机，请联系管理员区分名称。','dd-warn');
        reload.hidden=false;
      } else if(!selected()){
        tell('原默认打印机「'+label(saved.printer)+'」不可用，请重新选择。','dd-warn');
        reload.hidden=false;
      } else tell('');
    }
    function failure(error) {
      if(error.name==='TimeoutError')return '请求超时，请检查连接。';
      if(error instanceof TypeError||error instanceof SyntaxError)return '网络或响应异常，请检查连接。';
      if(/C-Lodop|Tailscale/i.test(error.message))return '无法连接门店打印服务，请确认门店电脑已开机。';
      return error.message;
    }
    async function load() {
      if(pending)return;
      const id=++generation;
      reload.hidden=fields.disabled=fields.hidden=save.hidden=test.hidden=true;
      list.replaceChildren();
      buttons();
      tell('正在读取打印设置…');
      try {
        const result=await request('printer-read',{});
        if(!current(id))return;
        apply(result);
        if(!saved.host)throw Error('门店打印服务尚未开通，请联系管理员。');
        tell('正在获取打印机…');
        const reply=await request('printer-detect',{host:saved.host});
        if(current(id))showPrinters(reply?.printers);
      } catch(error) {
        if(!current(id))return;
        tell(failure(error),'dd-warn');
        reload.hidden=false;
      }
    }
    async function write(isTest) {
      const trigger=isTest?test:save;
      if(pending||trigger.disabled||!selected())return;
      const id=generation,target={host:saved.host,printer:selected()};
      pending=fields.disabled=other.disabled=reload.disabled=true;
      window.BoyiFeedback.buttonBusy(trigger,true,isTest?'发送中…':'保存中…');
      buttons();
      tell(isTest?'正在发送一张测试页…':'正在设置默认打印机…');
      try {
        const reply=isTest?await request('printer-test',{...target,requestId:crypto.randomUUID()}):
          await request('printer-save',{...target,revision:saved.revision});
        if(!current(id))return;
        if(isTest){
          const queued=reply?.state==='queued';
          tell(queued?'测试页已发送至「'+label(target.printer)+'」，请核对出纸。':reply?.reason||'打印结果不明，请先核对出纸，勿重复打印。',queued?'dd-good':'dd-warn');
        } else {
          if(reply?.host!==target.host||reply.printer!==target.printer||reply.source!=='saved')throw Error('保存结果不一致，请重新获取。');
          apply(reply);
          markDefault();
          reload.hidden=true;
          tell('已设为默认，司机下次打印签收联时生效。','dd-good');
        }
      } catch(error) {
        if(!current(id))return;
        const uncertain=error.name==='TimeoutError'||error instanceof TypeError||error instanceof SyntaxError;
        const advice=isTest?' 未自动重试，请先核对出纸。':' 请重新获取后核对。';
        tell(failure(error)+(uncertain?advice:''),'dd-warn');
        if(!isTest){
          list.replaceChildren();
          fields.hidden=save.hidden=test.hidden=true;
          reload.hidden=false;
        }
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
    reload.onclick=load;
    list.onchange=()=>{buttons();tell('');};
    save.onclick=()=>write(false);
    test.onclick=()=>write(true);
  }
  function config() {
    modal('派送设置',$('#dd-printer-template').innerHTML+
      '<section id="dd-general" aria-labelledby="dd-general-tab"><p>飞书应签明细中未到应签日的派送单到货后可提前接单，不计入今日应签或今日免责。已到应签日的未签派送单，除今日免责外均计入今日应签。免责按北京时间每日重新核对。</p>'+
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
  function assignmentHistory({assignments}) {
    const title='<h3 class="section-title">接单与改派记录</h3>';
    if(!Array.isArray(assignments))return title+'<p>接单记录未获取</p>';
    return title+(assignments.map(a=>`<div class="dd-line"><strong>${esc(actions[a.action]||a.action)} · ${esc(a.driver||'未分配')}</strong>
      <span>${esc(a.at)}</span><small>操作人 ${esc(a.actor||'待核')} · 接单版本 ${esc(a.revision??'待核')}</small></div>`).join('')||'<p>暂无接单记录</p>');
  }
  function printHistory({prints}) {
    if(!Array.isArray(prints))return '<h3 class="section-title">打印记录</h3><p>打印记录未获取</p>';
    const title=`<h3 class="section-title">打印记录 · ${prints.length} 次申请</h3>`;
    return title+(prints.map(p=>`<div class="dd-line"><strong>${p.reprint?'补打':'首打'} · ${esc(p.driver||'司机待核')} · ${esc(print[p.state]||'状态待核')}</strong>
      <span>${esc(p.at)}</span><small>接单版本 ${esc(p.revision??'待核')} · 更新于 ${esc(p.updatedAt||'待核')}${p.reason?' · '+esc(p.reason):''}</small></div>`).join('')||'<p>暂无打印申请</p>');
  }
  async function journal(no) {
    const log=await request('history'+(no?'?no='+encodeURIComponent(no):''));
    const totals=log.dials||[];
    const summary=(no?assignmentHistory(log)+printHistory(log):'')+`<h3 class="section-title">${no?'本单':'全部运单'}拨号记录</h3>
      <p>按司机累计点击次数，时间来自手机。打开拨号界面不代表已接通。</p>
      ${totals.map(d=>`<div class="dd-line"><strong>${esc(d.name)} · 点击 ${esc(d.count)} 次</strong><span>打开拨号 ${esc(d.opened)} 次</span><small>最近 ${esc(d.last)}</small></div>`).join('')||'<p>暂无拨号记录</p>'}
      <h3 class="section-title">最近 200 条操作</h3>`;
    return summary+(log.events.map(e=>`<div class="dd-line"><span>${esc(e.actor)} · ${esc(actions[e.action]||e.action)} ${esc(e.action==='problem_result'?(problemStates[e.detail]||e.detail):(print[e.detail]||proof[e.detail]||e.detail))}</span>
      <small>${esc(e.tracking_number)} · ${esc(e.tappedAt||e.created_at)}</small>
      ${e.problemType?`<div>${esc(e.problemType)} · ${esc(problemStatus(e.problemState))}<br>${esc(e.description)}</div>`:''}
      ${e.hasImage?button('screen','查看通话截图','dd-text',e.id):''}</div>`).join('')||'暂无操作记录');
  }
  const canVerify=r=>!['ready','sending','signed','verify'].includes(r.proofState);
  function handoverInfo(r) {
    if(!handedOver(r))return '';
    const pending=r.handover==='unknown';
    const photo=r.proofId?'已上传签收照':'缺签收照';
    const note=pending?'请先核实货物是否送达。':'请在融辉核实签收，确认已送达不会代替签收。';
    return `<section class="dd-handover" aria-label="跨天待核">
      <h3 class="section-title">跨天待核 · ${handoverLabels[r.handover]}</h3>
      <p>${r.claimedDay?esc(r.claimedDay)+' 接单 · ':''}${photo}${r.handoverReason?' · '+esc(r.handoverReason):''}</p>
      <p>${note}${!canVerify(r)?' 当前进度为'+esc(proof[r.proofState])+'。':''}</p>
      ${edit&&!reviewOnly(r)?`<div class="dd-actions">
        ${pending?button('handover','确认已送达','primary-btn','delivered'):''}
        ${r.canReturn===true&&r.published?button('handover','未送达，退回待接单','ghost-btn','return'):''}
        ${canVerify(r)?button('handover','只回查融辉','ghost-btn','verify'):''}
      </div>`:''}
    </section>`;
  }
  async function handoverAction(decision) {
    const r=current,panel=$('.dd-handover');
    if(!edit||!panel||!handedOver(r))return;
    if(decision==='return') {
      if(r.canReturn!==true||!await window.boyiAsk(
        `运单 ${r.no} · ${r.name}。请先核实货物未送达，退回后其他司机可以重新接单。`,
        {title:'确认未送达？',ok:'退回待接单',tone:'danger'}))return;
    } else if(decision==='delivered') {
      if(r.handover!=='unknown'||!await window.boyiAsk(
        `运单 ${r.no} · ${r.name}。确认后仍由办公室跟进，不会提交融辉签收。`,
        {title:'已核实货物送达？',ok:'确认已送达'}))return;
    } else if(decision!=='verify'||!canVerify(r))return;
    if(!box.open||!panel.isConnected)return;
    const key={no:r.no,version:r.version,proofId:r.proofId??null};
    const controls=panel.querySelector('.dd-actions');
    window.BoyiFeedback.buttonBusy(controls.querySelector('[data-no="'+decision+'"]'),true,'处理中…');
    controls.querySelectorAll('button').forEach(button=>button.disabled=true);
    try {
      if(decision==='verify'&&r.proofId)await request('verify',key);
      else await request('handover',{...key,handover:r.handover,decision});
    } catch(error) {
      const reason=error.name==='TimeoutError'?'请求超时':error instanceof TypeError||error instanceof SyntaxError?'网络或响应异常':error.message;
      const message=reason+'。请刷新核对结果，避免重复操作。';
      if(!box.open||!controls.isConnected)throw Error(message);
      // Keep the error at the point of action, above photos and up to 200 history entries.
      const warning=document.createElement('p');
      warning.className='dd-warn';
      warning.setAttribute('role','alert');
      warning.tabIndex=-1;
      warning.textContent=message;
      controls.replaceWith(warning);
      warning.focus();
      return;
    }
    box.close();
    window.BoyiFeedback?.toast({return:'已退回待接单',delivered:'已标记送达，请继续核实签收',verify:'已申请回查融辉，请稍后刷新核对签收结果'}[decision]);
    await refresh();
  }
  async function reviewSign() {
    const r=current, panel=$('#dd-review-sign');
    if(!panel||!canReviewSign(r))return;
    const images=[...$('#dd-content').querySelectorAll('.dd-original')];
    if(!panel.dataset.version||images.length!==(r.receipt?2:1)||images.some(img=>!img.complete||!img.naturalWidth)){
      throw Error('原图未加载完整，请重新打开详情核对。');
    }
    const message=`运单 ${r.no}，共 ${r.total} 件。我已核对单号、签名和${r.receipt?'回单，确认':'签收联，确认'}收件人本人签收并已送货入户。确认后将向融辉上传原图并办理签收。`;
    if(!await window.boyiAsk(message,{title:'确认提交融辉签收？',ok:'确认提交融辉'})){
      panel.querySelector('button')?.focus({preventScroll:true});
      return;
    }
    if(!box.open||!panel.isConnected||r!==current)return;
    const control=panel.querySelector('button');
    window.BoyiFeedback.buttonBusy(control,true,'正在提交…');
    try {
      const result=await request('review-sign',{no:r.no,version:r.version,proofId:r.proofId,
        photoVersion:panel.dataset.version,total:r.total,receipt:r.receipt,confirmed:true});
      if(result?.no!==r.no||result.state!=='ready')throw Error('未收到受理确认');
    } catch(error) {
      const reason=error.name==='TimeoutError'?'请求超时':error instanceof TypeError||error instanceof SyntaxError?'网络或响应异常':error.message;
      const message=reason+'。请刷新核对状态，勿重复提交。';
      if(!box.open||!panel.isConnected)throw Error(message);
      const warning=document.createElement('p');
      warning.setAttribute('role','alert');
      warning.className='dd-warn';warning.tabIndex=-1;warning.textContent=message;
      panel.replaceWith(warning);warning.focus();
      return;
    }
    if(box.open&&panel.isConnected)box.close();
    window.BoyiFeedback.toast('复核已受理，等待融辉确认。请稍后刷新查看签收进度。');
    await refresh();
  }
  async function detail(no) {
    const r=data.rows.find(x=>x.no===no);current=r;
    if(!r)throw Error('运单已变化，请刷新核对。');
    modal(no,'');
    const done=window.BoyiFeedback.loading($('#dd-content'),{title:'正在读取运单详情',rows:2});
    let history,photos;
    try {
      history=await journal(no);
      if(!box.open)return;
      photos=r.proofId?await request('proof/'+encodeURIComponent(r.proofId)):{images:[]};
    } finally {done();$('#dd-content').replaceChildren();}
    if(!box.open)return;
    const amount=v=>amountText(v)?'¥'+amountText(v):'待核';
    const status=r.abnormalSign?'异常签收':r.signed?'已签收':r.published?classifications[r.signClass]:
      r.outsideReview?'表外待核':'应签待核';
    const canAssign=data.signPublication?.state==='ready'&&openDelivery(r)&&r.dispatchable&&!r.proof&&!r.arrivalReview;
    const abnormal=r.abnormalSign;
    modal(no,`<p><strong>${esc(status)}</strong>${r.due?' · 规划应签收时间 '+esc(r.due):''}${r.signClass==='pickup'?' · 仅供查看':''}</p>
      ${abnormal?`<p class="dd-warn">${esc(abnormal.at)} · ${esc(abnormal.site||'网点待核')} · ${esc(abnormal.reason||'原因待核')}</p>`:''}
      ${r.reviewReason?`<p>${esc(r.reviewReason)}</p>`:''}
      <p>派送司机 ${esc(r.name||(r.claimable?'待接单':'未分配'))} · ${esc(r.method||'方式待核')} · ${esc(r.goods||'品名待核')} · 共 ${esc(r.total??'—')} 件，已到 ${esc(r.arrived??'—')} 件</p>
      <p>收货人 ${esc(r.recipient||'待核')} · ${esc(r.phone||r.phoneHint||'电话待核')}<br>${esc(r.address)}</p>
      <p>结算重量 ${r.weight==null?'待核':esc(r.weight)+' kg'} · 到付运费 ${amount(r.pay)} · 代收货款 ${amount(r.cod)}</p>
      ${data.arrivalReports?.some(a=>a.no===no)?button('arrival','核实到货件数','ghost-btn',no):''}
      ${handoverInfo(r)}
      <p>签收联打印 ${esc(print[r.print]||'待打印')}${r.printReason?' · '+esc(r.printReason):''}</p>
      <p>${esc(r.retakeReason||r.reason||r.issue)} ${r.receipt==null?'回单要求待核':r.receipt?'需要回单 · '+esc(r.receiptCode||'回单号待核'):'无需回单'} ${r.partialClaim?' · 接单时未到齐':''}</p>
      ${r.receiptReviewOnly?'<p>回单由办公室单独核实。</p>':''}
      ${photos.images.map((src,i)=>`<img class="dd-original" alt="${i?'回单':'签收单'}" src="${esc(src)}">`).join('')}
      ${canReviewSign(r)?`<section id="dd-review-sign" data-version="${esc(photos.photoVersion)}">
        <p class="dd-review-note">请核对单号、收件人签名和交付情况。已在融辉办理的，请只回查。</p>
        <div class="dd-actions">${button('reviewSign','复核并提交融辉','primary-btn')}</div></section>`:''}
      ${edit&&!reviewOnly(r)&&!handedOver(r)?`<div class="dd-actions">${r.proofId&&r.proofState==='pilot'?button('checked','试跑核对通过','primary-btn'):''}
      ${r.proofId&&canVerify(r)?button('verify','只回查融辉'):''}
      ${!r.signed&&['checked','pilot','review'].includes(r.proofState)?button('askRetake','要求重拍'):''}
      ${r.issue?button('resolve','恢复派送'):''}${canAssign?button('transfer','分配或改派')+button('point','校正位置'):''}</div>`:''}
      ${history}`);
  }
  const arrivalCount=(count,total)=>count==null?'无到货数据，开单 '+esc(total)+' 件':
    '已到 '+esc(count)+' / '+esc(total)+' 件';
  const verifiedArrival=r=>r.recheckedAt&&r.recheckedTotal===r.total&&r.recheckedArrived===r.total;
  function arrivalResult(r) {
    if(!r.recheckedAt)return '尚未重新查询融辉';
    return `${esc(r.recheckedAt)} · 融辉${arrivalCount(r.recheckedArrived,r.recheckedTotal)}${
      verifiedArrival(r)?' · 件数一致':r.recheckedTotal!==r.total?' · 开单件数变化，请核实':' · 请核实后再查'}`;
  }
  function showArrivals(no) {
    const reports=data.arrivalReports?.filter(a=>a.no===no);
    if(!reports?.length)throw Error('该上报已处理，请刷新');
    modal('到货件数异常',`<strong>${esc(no)}</strong>
      <p>司机已点齐实物，可继续派送。请核实实际到货，如有漏扫，请在融辉手动补扫，再回到这里重新查询。</p>
      ${reports.map(r=>`<section class="dd-arrival" data-report="${esc(r.id)}">
        <h3>${esc(r.name||'司机姓名待核')} · 确认点齐 ${esc(r.total)} 件</h3>
        <p>${esc(r.reportedAt)} 上报${r.active?'':' · 原派送任务已变更'}<br>扫描条码 ${esc(r.code)}</p>
        <p>上报时融辉${arrivalCount(r.arrived,r.total)}</p>
        <p role="status">${arrivalResult(r)}</p>
        ${edit?`<label>处理备注（选填）<input type="text" autocomplete="off" maxlength="100"></label>
          <div class="dd-actions">${button('recheckArrival','重新查询','ghost-btn',r.id)}
          <button type="button" class="primary-btn" data-dd="closeArrival" data-no="${esc(r.id)}"
            ${verifiedArrival(r)?'':'disabled'}>确认处理完成</button></div>`:''}
      </section>`).join('')}`);
  }
  async function processArrival(op,id) {
    const r=data.arrivalReports?.find(a=>String(a.id)===id);
    if(!edit||!r||!box.open||!Number.isSafeInteger(r.id))throw Error('请刷新并核对处理权限');
    const card=box.querySelector(`[data-report="${r.id}"]`),payload={id:r.id,no:r.no};
    if(!card)throw Error('上报记录已变化，请刷新');
    $('#dd-error').textContent='';
    if(op==='recheckArrival') {
      const status=card.querySelector('[role=status]'),close=card.querySelector('[data-dd=closeArrival]');
      status.textContent='正在查询融辉…';
      close.disabled=true;r.recheckedAt='';
      try {
        const result=await request('arrival-recheck',payload);
        if(!result.checkedAt||!Number.isInteger(result.total)||result.total<=0||
           !(result.arrived===null||Number.isInteger(result.arrived)&&result.arrived>=0&&result.arrived<=result.total))
          throw Error('回查结果不完整，请重新查询');
        Object.assign(r,{recheckedArrived:result.arrived,recheckedTotal:result.total,recheckedAt:result.checkedAt});
        status.innerHTML=arrivalResult(r);
        close.disabled=!verifiedArrival(r);
      } catch(error) {
        status.textContent='查询未成功，请核实后重查';
        throw error;
      }
      return;
    }
    if(!verifiedArrival(r))throw Error('请先重新查询，确认融辉到货件数一致');
    const result=await request('arrival-close',{...payload,note:card.querySelector('input').value.trim()});
    if(!result.closed)throw Error('处理结果未确认，请刷新核对');
    box.close();window.BoyiFeedback?.toast('已核实到货件数');await refresh();
  }
  async function handle(op,no) {
    if(op==='reviewSign')return reviewSign();
    if(!data)return refresh();
    if(op==='arrival')return showArrivals(no);
    if(op==='recheckArrival'||op==='closeArrival')return processArrival(op,no);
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
    if(op==='handover')return handoverAction(no);
    if(op==='exception'){
      exceptionFilter=no;render();
      $('#dd-exceptions [aria-pressed=true]').focus({preventScroll:true});
      return;
    }
    if(op==='filter'){
      active=no;exceptionFilter='全部异常';render();$('#dd-body').scrollTo(0,0);
      $('#dd-tabs [aria-pressed=true]').focus({preventScroll:true});
      return;
    }
    if(op==='inbox')return modal('待认单照片',data.inbox.map(i=>`<div class="dd-line"><span>${esc(i.name)} · ${esc(i.created_at)}</span>${button('identify','查看照片','ghost-btn',i.id)}</div>`).join(''));
    if(op==='identify'){
      const item=data.inbox.find(i=>i.id===no);
      const photos=await request('proof/'+no);
      const choices=data.rows.filter(r=>!reviewOnly(r)&&r.driverId===item.driver_id&&!r.proof&&!r.issue&&r.total&&(r.total===r.arrived||r.physicalConfirmed));
      return modal('人工认单 · '+item.name,`<img alt="待认单签收照" src="${esc(photos.images[0])}">${edit?`<label>核对本人的运单<select id="dd-order"><option value="">请选择</option>${choices.map(r=>`<option value="${esc(r.no)}">${esc(r.no)} · ${esc(r.address)}</option>`).join('')}</select></label><p>关联后交人工复核，不自动提交融辉。</p>${button('match','确认关联','primary-btn',no)}`:''}`);
    }
    if(op==='match'){
      const r=data.rows.find(x=>x.no===value('order'));
      if(!r)throw Error('请先核对并选择运单');
      await request('match',{no:r.no,version:r.version,proofId:no});box.close();return refresh();
    }
    if(op==='account')return account();
    if(op==='settings')return config();
    if(op==='sign'||op==='receipt')return showPhoto(no,op);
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
    const el=e.target.closest('[data-dd]');
    if(!el)return;
    if(el.dataset.dd==='close'){box.close();return;}
    if(writing)return;
    writing=true;
    // Keep the dialog opener focused so the browser can restore it on close.
    if(!['settings','sign','receipt','detail','handover','arrival','reviewSign'].includes(el.dataset.dd))el.disabled=true;
    try{await handle(el.dataset.dd,el.dataset.no);}
    catch(error){$(box.open?'#dd-error':'#dd-sync').textContent=error.message;}
    finally{
      writing=false;el.disabled=false;
      if(box.open&&el.isConnected&&['publishProblem','closeProblem','handover'].includes(el.dataset.dd))el.focus({preventScroll:true});
    }
  });
  box.addEventListener('close',()=>{if(!box.open)$('#dd-content').replaceChildren();});
  filter.onsubmit=e=>{e.preventDefault();refresh();};filter.oninput=render;
  setInterval(()=>{if(!document.hidden)refresh();},60000);refresh();
})();
