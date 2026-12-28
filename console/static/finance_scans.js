// Originals stay in the operator's private inbox until the selected target is filed.
(() => {
  "use strict";
  const main = document.querySelector(".main-content:not([hidden])") || document;
  const root = main.querySelector("[data-finance-ledger]");
  const api = root?.financeApi;
  if (!api || api.openScans) return;
  const {button, get, send} = api;
  const base = "/finance/scans/";
  const names = {order:"开单",voucher:"凭证",cash:"出纳登记",payroll:"工资表",asset:"资产卡片",pickup:"接货费用",statement:"结算单"};
  const node = (tag, text="", cls="") => {
    const item = document.createElement(tag);
    if (cls) item.className = cls;
    if (text) item.textContent = text;
    return item;
  };
  function bar(...items) {
    const result = node("div","","finance-toolbar");
    result.append(...items);
    return result;
  }
  function field(label, item) {
    const wrap = node("label","","finance-field");
    wrap.append(node("span",label,"finance-control-caption"),item);
    item.setAttribute("aria-label",label);
    return wrap;
  }
  function control(tag, label) {
    const item = node(tag,"","review-input");
    item.setAttribute("aria-label",label);
    return item;
  }
  const toItems = pages => pages.map(p => ({id:p.id,revision:p.revision,...(p.line_no?{line_no:p.line_no}:{})}));
  const stats = pages => pages.length + " 份 · " + pages.reduce((n,p)=>n + p.pages,0) + " 页";
  async function original(area,page,target) {
    const query = new URLSearchParams({area,id:page.id});
    if (target) query.set("target",target);
    const response = await api.request(base + "file?" + query,{credentials:"same-origin"});
    if (!response.ok) {
      const info = await response.json().catch(()=>({}));
      throw new Error(info.message || "原件读取失败，请刷新。");
    }
    return URL.createObjectURL(await response.blob());
  }
  async function inspect(area,page,target,save) {
    const url = await original(area,page,target);
    const dialog = node("dialog","","finance-dialog fs-inspect");
    const body = node("div","","finance-dialog-body");
    const head = node("header","","finance-dialog-head");
    const status = node("p","","finance-status");
    status.setAttribute("role","status");
    const command = (label,fn,primary=false) => button(label,fn,primary?"primary-btn":"ghost-btn",status);
    const finish = () => dialog.close();
    head.append(node("h2",page.file_name),command("关闭",finish));
    const download = node("a","下载原件","ghost-btn");
    download.href=url;
    download.download=page.file_name;
    const foot=node("footer","","finance-dialog-actions");
    foot.append(download);
    body.append(head);
    if (page.mime_type === "application/pdf") {
      body.append(node("p","共 "+page.pages+" 页。请下载并核对原始 PDF。","section-note"));
    } else {
      const frame=node("div","","fs-frame");
      const canvas=node("canvas");
      canvas.setAttribute("aria-label","扫描原件预览");
      const image=new Image();
      image.src=url;
      let turns=page.transform?.turns||0, crop=page.transform?.crop?.slice()||[0,0,1,1];
      const draw = () => {
        if (!image.naturalWidth) return;
        const w=image.naturalWidth, h=image.naturalHeight;
        const [a,b,c,d]=crop;
        const scale=Math.min(1600 / Math.max(w,h),1);
        const sw=Math.max(1,Math.round((c-a)*w*scale)), sh=Math.max(1,Math.round((d-b)*h*scale));
        canvas.width=turns%2?sh:sw; canvas.height=turns%2?sw:sh;
        const ctx=canvas.getContext("2d");
        ctx.translate(canvas.width/2,canvas.height/2);
        ctx.rotate(turns*Math.PI/2);
        ctx.drawImage(image,a*w,b*h,(c-a)*w,(d-b)*h,-sw/2,-sh/2,sw,sh);
      };
      image.onload=draw;
      image.onerror=()=>{status.textContent="无法显示原件，请核实文件。";};
      frame.append(canvas);
      body.append(frame);
      const controls=bar();
      if (save) {
        const ranges=["左侧","顶部","右侧","底部"].map((name,i)=>{
          const input=control("input",name);
          input.type="range"; input.min=0; input.max=95;
          input.value=String(Math.round((i<2?crop[i]:1-crop[i])*100));
          input.oninput=()=>{
            const amount=Number(input.value)/100;
            if (amount + (i<2?1-crop[i+2]:crop[i-2]) > 0.97) {
              input.value=String(Math.round((i<2?crop[i]:1-crop[i])*100));
              return;
            }
            crop[i]=i<2?amount:1-amount;draw();
          };
          controls.append(field(name+"裁边",input));
          return input;
        });
        controls.classList.add("fs-crops");
        body.append(controls);
        foot.append(command("还原",()=>{turns=0;crop=[0,0,1,1];ranges.forEach(r=>{r.value=0;});draw();}));
      }
      foot.append(command("旋转",()=>{turns=(turns+1)%4;draw();}));
      if (save) foot.append(command("保存裁正",async()=>{await save({turns,crop});finish();},true));
    }
    body.append(status,foot);dialog.append(body);root.append(dialog);
    dialog.setAttribute("aria-label","核对原件");
    dialog.onclose=()=>{URL.revokeObjectURL(url);dialog.remove();};
    dialog.showModal();
  }

  async function transmit(job) {
    if (!job.file.size || job.file.size>20*1024*1024) throw new Error("文件为空或超过 20 MB。");
    const response = await api.request(base+"upload",{
      method:"POST",credentials:"same-origin",body:job.file,
      headers:{"Content-Type":"application/octet-stream","X-Requested-With":"XMLHttpRequest",
        "X-Browser-Request-UUID":job.meta.request_id,
        "X-Document-Metadata":encodeURIComponent(JSON.stringify(job.meta))},
    });
    const data=await response.json().catch(()=>({}));
    if (!response.ok || !data.ok) throw new Error(data.message||"未收到保存结果，请重试这一页。");
    return data.data;
  }

  function openScans(options={}) {
    const {area, select, onFiled, paper=false, mode="inbox"}=options;
    const targets = options.targets?.length ? options.targets : options.target ? [options.target] : [];
    const initialBook=root.dataset.bookId, company=root.dataset.company;
    const dialog=node("dialog","","finance-dialog fs-desk");
    const body=node("div","","finance-dialog-body");
    const header=node("header","","finance-dialog-head");
    const title = paper ? "扫描手写单" : names[area]+"附件";
    const status=node("p","","finance-status fs-status");
    const notice=node("p","","section-note");
    const message=(text,bad=false)=>{status.textContent=text;status.classList.toggle("is-error",bad);};
    status.setAttribute("role","status");
    dialog.setAttribute("aria-label",title);
    const cmd=(label,fn,primary=false)=>button(label,fn,primary?"primary-btn":"ghost-btn",status);
    const writable=api.canManage && !options.readOnly;
    const tabId=()=>crypto.randomUUID();
    const slots=targets.map(r=>({target:r,label:r.label || names[area]+" #"+r.id,batch:tabId(),tag:tabId(),picked:[]}));
    if (select) slots.push({label:options.label||"待保存"+names[area],batch:options.batch||tabId(),tag:tabId(),picked:(options.picked||[]).map(p=>p.id)});
    const inbox={label:"集中扫描 · 待分配",batch:tabId(),tag:tabId(),picked:[]};
    let active=slots[0]||inbox, group=active, currentDocuments=[], loaded=!active.target, documentEpoch=0;
    let items=[], members=[], history=[], currentLoad, processing=false, session, position=0, running=0, cancelled=false;
    const errors=[], files=new Map(), live=()=>dialog.open && dialog.isConnected && initialBook===root.dataset.bookId && !cancelled;
    const assertBook=()=>{if (!live()) throw new Error("当前页面或账套已切换，请重新打开。");};
    const chosen=()=>group.picked.map(id=>items.find(p=>p.id===id)).filter(Boolean);
    const selectedPage=p=>group.picked.includes(p.id);
    const release=()=>{for (const url of files.values()) URL.revokeObjectURL(url);files.clear();};
    const stop=()=>{session?.close();session=null;phone.hidden=true;pair.disabled=false;layout.classList.remove("has-camera");};
    async function close() {
      if (processing || running) {message("请等待正在传输的原件，已接收的文件将保留在暂存区。");return;}
      if (errors.length && !await window.boyiAsk("还有未上传成功的文件，确定放弃这些文件并关闭？")) return;
      dialog.close();
    }
    header.append(node("h2",title),node("span",company,"section-note fs-company"),node("span","","finance-spacer"),cmd("关闭",close));
    const toolbar=bar(), selector=control("select","当前单据"), source=control("select","扫描方式");
    slots.forEach((s,i)=>selector.add(new Option(s.label,String(i))));
    source.add(new Option(paper?"每张图录一票":"按单据连拍","direct"));
    source.add(new Option("集中拍后分配","pool"));
    source.value=slots.length?"direct":"pool";
    const btnNext=cmd("下一张",advance);
    if (slots.length>1) toolbar.append(field("当前单据",selector),btnNext);
    else if (slots.length) toolbar.append(node("strong",active.label,"fs-label"));
    if (slots.length && writable) toolbar.append(source);
    const input=node("input");
    input.type="file"; input.multiple=true; input.hidden=true;
    input.accept=paper?"image/jpeg,image/png":"image/jpeg,image/png,application/pdf";
    const choose=cmd("上传附件",()=>input.click());
    const pair=cmd("手机扫描",connect);
    if (writable) toolbar.append(choose,pair,input);
    const layout=node("div","","fs-layout");
    const phone=node("div","","fs-phone");phone.hidden=true;
    const qr=node("img");qr.alt="使用手机浏览器扫码连接";qr.hidden=true;
    const video=node("video");video.autoplay=true;video.playsInline=true;video.muted=true;
    const photo=node("button","拍一页","primary-btn");photo.type="button";photo.disabled=true;
    photo.onclick=()=>session?.shoot();
    const approve=node("button","","primary-btn");approve.type="button";approve.hidden=true;
    const phoneText=node("p","","section-note");phoneText.setAttribute("role","status");
    const cameraCount=node("p","","fs-label");
    phone.append(qr,video,phoneText,cameraCount,bar(approve,photo,cmd("结束连接",stop)));
    const right=node("div","","fs-right");
    const tabs=bar(),list=node("div","","fs-list"), failures=node("div","","fs-failures");
    const filter=control("select","暂存分组");
    const foot=node("footer","","finance-dialog-actions");
    const reason=control("input","补充原因");reason.placeholder="补充原件原因";reason.maxLength=255;
    const primary=cmd(select?(paper?"核对并录入":"随凭证保存"):"归档到当前单据",submit,true);
    const fileNow=cmd("按分组归档",fileGroups);
    let tab=writable?"inbox":"filed";
    const pending=cmd("个人暂存",()=>{tab="inbox";render();});
    const filed=cmd("已归档",()=>{tab="filed";render();});
    const summary=node("span","","section-note");
    const extra=node("details","","finance-disclosure fs-manage");
    const transfer=control("select","接手人");
    const groupName=control("input","新分组");groupName.maxLength=120;groupName.placeholder="分组名称";
    const trail=node("div","","section-note");
    const pool=()=>[...slots,inbox];
    const owner=id=>slots.find(s=>s.picked.includes(id));
    const pagesOf=s=>s.picked.map(id=>items.find(p=>p.id===id)).filter(Boolean);
    const drop=ids=>pool().forEach(s=>{s.picked=s.picked.filter(id=>!ids.includes(id));});
    const replaceView=async()=>{
      if (!writable) return;
      const data=await get(base+"inbox?area="+area);
      assertBook();
      items=data.items;members=data.members;history=data.handoffs;
      const ids=new Set(items.map(p=>p.id));
      pool().forEach(s=>{s.picked=s.picked.filter(id=>ids.has(id));});
      position=Math.max(position,...items.map(p=>p.position_no));
      transfer.replaceChildren(new Option("选择接手人",""));
      members.forEach(m=>transfer.add(new Option(m.name+" · #"+m.id,String(m.id))));
      trail.replaceChildren(...history.map(h=>node("p","#"+h.page_id+" · "+h.actor_name+" 移交 "+h.owner_before+" → "+h.owner_after+" · "+h.created_at)));
    };
    async function documents(slot) {
      const data=await get(base+"documents?area="+area+"&target="+encodeURIComponent(slot.target.id));
      assertBook();
      if (slot.target.revision!=null && slot.target.revision!==data.revision)
        throw new Error(slot.label+" 已变化，请刷新后重新核对。");
      slot.revision=data.revision;slot.required=data.reason_required;slot.canFile=data.can_upload;
      return data.items;
    }
    async function loadTarget() {
      const epoch=++documentEpoch, slot=active;
      loaded=!slot.target;currentDocuments=[];render();
      if (!slot.target) return;
      const data=await documents(slot);
      if (epoch!==documentEpoch) return;
      loaded=true;currentDocuments=data;render();
    }
    function switchGroup() {
      group=source.value==="pool"?inbox:active;
      tab=writable?"inbox":"filed";filter.value="";render();
    }
    function change(index) {
      if (processing || !slots[index]) return;
      selector.value=String(index);active=slots[index];reason.value="";
      switchGroup();
      loadTarget().catch(err=>message(err.message,true));
    }
    function advance() {
      if (group===inbox || !live()) return;
      change(slots.indexOf(active)+1);
    }
    selector.onchange=()=>change(Number(selector.value));
    source.onchange=switchGroup;
    filter.onchange=()=>render();
    function context() {
      return {tag:group.tag,title:company+" · "+group.label+" · "+stats(pagesOf(group)),
        hasNext:group!==inbox && slots.indexOf(group)<slots.length-1 && !processing};
    }
    const received=new Map();
    function connect() {
      assertBook();
      if (!window.LineCamera || !window.RTCPeerConnection) throw new Error("当前浏览器无法连接手机，请使用支持实时连接的浏览器。");
      stop();
      phone.hidden=false;layout.classList.add("has-camera");
      qr.hidden=true;approve.hidden=true;photo.disabled=true;
      phoneText.textContent="正在生成一次性二维码…";
      const endpoint=base+"camera?book_id="+encodeURIComponent(initialBook)+"&area="+area;
      const connection=window.LineCamera({video,qr,approve,endpoint,
        say:text=>{phoneText.textContent=text;},
        ready:on=>{photo.disabled=!on;if (on) pair.disabled=true;},
        receive:(blob,info)=>{
          assertBook();
          if (connection!==session) throw new Error("配对已失效。");
          const dest=pool().find(s=>s.tag===info.tag)||inbox;
          if (received.has(info.id)) return received.get(info.id);
          const promise=enqueue(blob,dest,info.name||"手机扫描-"+Date.now()+".jpg");
          received.set(info.id,promise);
          return promise;
        },
        disconnected:()=>{photo.disabled=true;pair.disabled=false;},
        batch:{current:context,next:advance},
      });
      session=connection;
      renderCounts();
    }
    let chain=Promise.resolve();
    function enqueue(file,dest,name) {
      const seq=++position;
      const job={file,dest,meta:{area,file_name:name,batch:paper?tabId():dest.batch,position_no:seq,
        group_name:(paper?"手写单 "+seq:dest.label).slice(0,120),request_id:tabId()}};
      return schedule(job);
    }
    function schedule(job) {
      ++running;renderCounts();
      const run=chain.then(async()=>{
        await currentLoad;
        assertBook();
        const page=await transmit(job);
        assertBook();
        if (!items.some(p=>p.id===page.id)) items.push(page);
        const dest=job.dest;
        if (!page.duplicate && !owner(page.id) && !dest.picked.includes(page.id)) {
          dest.picked.push(page.id);
          dest.picked.sort((a,b)=> {
            const p=items.find(r=>r.id===a), q=items.find(r=>r.id===b);
            return p.batch===q.batch?p.position_no-q.position_no:0;
          });
        }
        tab="inbox";filter.value="";
        message(page.duplicate?"暂存区已有相同原件，请核对归属。":"已接收 "+page.file_name+" · "+dest.label);
      }).catch(error=>{
        if (live()) {
          errors.push({job,why:error.message});
          message("有文件未接收，请查看失败原因。",true);
        }
        throw error;
      }).finally(()=>{--running;if (live()) render();});
      chain=run.catch(()=>{});
      return run;
    }
    input.onchange=()=>{
      const dest=group;
      for (const file of input.files) enqueue(file,dest,file.name).catch(()=>{});
      input.value="";
    };

    async function exclusive(work) {
      if (running || processing) throw new Error("请等待本次操作完成。");
      processing=true;renderCounts();
      try {await currentLoad;assertBook();await work();}
      finally {processing=false;if (live()) render();}
    }
    function mutation(op,pages,data={}) {
      if (!pages.length) throw new Error("请先选择文件。");
      return send(base+op,{area,items:toItems(pages),...data});
    }
    async function arrange(pages,dest,batch,name,transform) {
      const selection=toItems(pages);
      if (transform) selection.forEach(p=>{if (p.id===transform.id) p.transform=transform.value;});
      await mutation("arrange",pages,{batch,group_name:name.slice(0,120),items:selection});
      assertBook();
      drop(pages.map(p=>p.id));
      if (dest) dest.picked.push(...pages.map(p=>p.id));
      await replaceView();
      filter.value="";
    }
    const assign=cmd("分配至当前单据",()=>exclusive(async()=>{
      const pages=chosen();
      if (!pages.length) throw new Error("请勾选集中扫描的原件。");
      await arrange([...pagesOf(active),...pages],active,active.batch,active.label);
      message("已分配给 "+active.label+"，归档前仍可调整。");
    }));
    const undo=cmd("撤销分配",()=>exclusive(async()=>{
      await arrange(chosen(),null,inbox.batch,inbox.label);
      message("已撤销，原件保留在暂存区。");
    }));
    const groupBtn=cmd("保存分组",()=>exclusive(async()=>{
      const name=groupName.value.trim();
      if (!name) throw new Error("请先填写分组名称。");
      await arrange(chosen(),group,tabId(),name);
      groupName.value="";message("已保存分组及页序。");
    }));
    async function remove(op) {
      const pages=chosen(), hand=op==="transfer";
      if (!pages.length) throw new Error("请先选择原件。");
      if (hand && !transfer.value) throw new Error("请选择接手人。");
      if (!await window.boyiAsk(hand?"将 "+stats(pages)+" 移交给 "+transfer.selectedOptions[0].text+"？移交后由接手人分配。":"确定舍弃 "+stats(pages)+"？这些原件将离开暂存区。")) return;
      assertBook();
      await mutation(op,pages,hand?{user_id:Number(transfer.value),batch:tabId()}:{});
      await replaceView();
      message(hand?"已移交选中原件。":"已舍弃选中原件。");
    }
    extra.append(node("summary","分组、移交与舍弃"),
      bar(groupName,groupBtn,transfer,cmd("移交所选",()=>exclusive(()=>remove("transfer"))),
        cmd("舍弃所选",()=>exclusive(()=>remove("discard")))),trail);
    async function fileOne(slot) {
      const pages=pagesOf(slot);
      if (!pages.length) return;
      const latest=await documents(slot);
      if (!slot.canFile) throw new Error(slot.label+" 目前不能追加原件。");
      if (slot.required && !reason.value.trim()) {
        reason.hidden=false;reason.focus();
        throw new Error(slot.label+" 请注明补充原件原因。");
      }
      const result=await mutation("file",pages,{target:slot.target.id,target_revision:slot.revision,
        reason:reason.value.trim()});
      const ids=pages.map(p=>p.id);
      items=items.filter(p=>!ids.includes(p.id));
      drop(ids);
      if (active===slot) currentDocuments=latest.concat(pages);
      message(slot.label+" 已归档 "+result.count+" 份，共 "+result.pages+" 页。");
      await onFiled?.(slot.target,result);
    }
    function submit() {
      return exclusive(async()=>{
        if (group===inbox) throw new Error("请先选择按单据连拍，核对附件归属。");
        if (select) {
          const pages=chosen();
          if (paper && !pages.length) throw new Error("请勾选手写单。");
          if (paper && pages.some(p=>p.mime_type==="application/pdf")) throw new Error("请为每票选择单独的 JPG 或 PNG 原件。");
          await select(pages,group.batch);
          dialog.close();return;
        }
        await fileOne(active);
        tab="filed";await loadTarget();
      });
    }
    function fileGroups() {
      return exclusive(async()=>{
        const groups=slots.filter(s=>s.picked.length);
        if (!groups.length) throw new Error("请先分配原件。");
        if (!await window.boyiAsk("确认逐张归档到 "+groups.length+" 张单据？未分配的原件继续保留在暂存区。")) return;
        for (const slot of groups) {assertBook();await fileOne(slot);}
        message("已完成 "+groups.length+" 张单据的原件归档。");
        await loadTarget();
      });
    }
    function move(page,delta) {
      return exclusive(async()=>{
        const ordered=chosen(), index=ordered.indexOf(page), next=index+delta;
        if (index<0 || next<0 || next>=ordered.length) return;
        [ordered[index],ordered[next]]=[ordered[next],ordered[index]];
        await arrange(ordered,group,group.batch,group.label);
      });
    }
    function preview(page,archived) {
      const edit=value=>exclusive(async()=>{
        const members=items.filter(p=>p.batch===page.batch);
        const pages=toItems(members);
        pages.find(p=>p.id===page.id).transform=value;
        await mutation("arrange",members,{batch:page.batch,group_name:page.group_name,items:pages});
        await replaceView();
      });
      return inspect(area,page,archived?active.target.id:null,archived?null:edit);
    }
    const observer=new IntersectionObserver(entries=>entries.forEach(async entry=>{
      const img=entry.target;
      if (!entry.isIntersecting) return;
      observer.unobserve(img);
      try {
        if (files.has(img.page.id)) {
          img.src=files.get(img.page.id);return;
        }
        const url=await original(area,img.page,img.fileTarget);
        if (!live() || !img.isConnected) {URL.revokeObjectURL(url);return;}
        if (files.size>=48) {
          const oldest=files.keys().next().value;
          URL.revokeObjectURL(files.get(oldest));files.delete(oldest);
        }
        files.set(img.page.id,url);img.src=url;
      } catch {img.alt="预览失败";}
    }),{root:list,rootMargin:"100px"});
    function row(page,archived) {
      const item=node("div","","fs-file");
      const index=group.picked.indexOf(page.id), belongs=owner(page.id);
      if (!archived) {
        const check=control("input","选择 "+page.file_name);
        check.type="checkbox";check.checked=index>=0;
        check.disabled=Boolean(belongs && belongs!==group)||processing;
        check.onchange=()=>{
          if (check.checked && !owner(page.id)) {
            drop([page.id]);group.picked.push(page.id);
          } else if (!check.checked) drop([page.id]);
          render();
          list.querySelector('[data-page="'+page.id+'"]')?.focus({preventScroll:true});
        };
        check.dataset.page=page.id;
        item.append(check);
      }
      const view=cmd("预览",()=>preview(page,archived));
      view.className="fs-thumb";view.setAttribute("aria-label","预览 "+page.file_name);
      if (page.mime_type!=="application/pdf") {
        const img=node("img");img.alt="原图";
        img.page=page;img.fileTarget=archived?active.target.id:undefined;
        img.style.transform="rotate("+(page.transform?.turns||0)*90+"deg)";
        view.replaceChildren(img);observer.observe(img);
      } else view.textContent="PDF";
      const info=node("div","","fs-info");
      info.append(node("strong",(index>=0 && !archived?(index+1)+". ":"")+page.file_name),
        node("span",page.pages+" 页 · "+(archived?page.filed_at||"已归档":belongs?.label||page.group_name||"待分配")+
          (page.transform?" · 已裁正":""),"section-note"));
      item.append(view,info);
      const actions=bar();
      if (index>=0 && !archived) {
        if (index>0) actions.append(cmd("上移",()=>move(page,-1)));
        if (index<group.picked.length-1) actions.append(cmd("下移",()=>move(page,1)));
      }
      actions.append(cmd(archived||page.mime_type==="application/pdf"?"查看":"裁正",()=>preview(page,archived)));
      item.append(actions);
      return item;
    }
    const selectAll=cmd("全选本组",()=>{
      for (const p of visibleItems()) if (!owner(p.id) && !selectedPage(p)) {
        drop([p.id]);group.picked.push(p.id);
      }
      render();
    });
    const clear=cmd("取消勾选",()=>{group.picked=[];render();});
    const visibleItems=()=>items.filter(p=>!filter.value || (filter.value==="unassigned"?!owner(p.id):p.batch===filter.value));
    function renderCounts() {
      const filedTab=tab==="filed", pooling=group===inbox;
      const selected=chosen(), busy=processing || running>0;
      pending.textContent="个人暂存 "+items.length;
      filed.textContent="已归档 "+(loaded?currentDocuments.length:"…");
      pending.setAttribute("aria-pressed",String(!filedTab));filed.setAttribute("aria-pressed",String(filedTab));
      summary.textContent=(filedTab?stats(currentDocuments):"已选 "+stats(selected))+(running?" · 传输中 "+running:"")+(errors.length?" · 失败 "+errors.length:"");
      photo.hidden=phone.hidden;
      pair.disabled=processing || Boolean(session && !phone.hidden && video.srcObject);
      choose.disabled=processing;
      input.disabled=processing;
      cameraCount.textContent=context().title;session?.sync();
      btnNext.disabled=!context().hasNext;
      source.disabled=selector.disabled=processing;
      filter.hidden=selectAll.hidden=clear.hidden=extra.hidden=filedTab || !writable;
      selectAll.disabled=clear.disabled=processing;
      assign.hidden=!slots.length || !pooling || !writable || filedTab;
      undo.hidden=pooling || !selected.length || filedTab || !writable;
      primary.hidden=pooling || !writable || filedTab;
      primary.disabled=busy || (!selected.length && (paper || !select)) || !loaded || (active.target && !active.canFile);
      fileNow.hidden=slots.length<2 || !writable || filedTab;
      fileNow.disabled=busy || !slots.some(s=>s.picked.length);
      assign.disabled=busy || !selected.length;
      undo.disabled=busy;
      reason.hidden=!writable || filedTab || !slots.some(s=>s.required);
    }
    function render() {
      const keep=filter.value;
      filter.replaceChildren(new Option("全部分组",""),new Option("未分配","unassigned"));
      const seen=new Set();
      for (const p of items) if (!seen.has(p.batch)) {
        seen.add(p.batch);
        filter.add(new Option((p.group_name||"待分配")+" · "+p.batch.slice(0,6),p.batch));
      }
      filter.value=seen.has(keep)||keep==="unassigned"?keep:"";
      renderCounts();
      const archived=tab==="filed";
      const shown=archived?currentDocuments:visibleItems().sort((a,b)=>
        (selectedPage(a)?group.picked.indexOf(a.id):Infinity)-(selectedPage(b)?group.picked.indexOf(b.id):Infinity));
      observer.disconnect();
      const authorized=new Set(shown.map(p=>p.id));
      for (const [id,url] of files) if (!authorized.has(id)) {
        URL.revokeObjectURL(url);files.delete(id);
      }
      const pos=list.scrollTop;
      list.replaceChildren(...shown.map(p=>row(p,archived)));
      if (!shown.length) list.append(node("p",archived?(loaded?"尚未通过暂存区归档附件。":"正在核对单据…"):
        "此分组暂无原件。可一次选择多个文件，或连接手机连续拍摄。","section-note fs-empty"));
      list.scrollTop=pos;
      failures.replaceChildren(...errors.map(e=>bar(node("span",e.job.meta.file_name+" · "+e.why,"section-note"),
        cmd("重试本页",async()=>{errors.splice(errors.indexOf(e),1);await schedule(e.job);}),
        cmd("移除",()=>{errors.splice(errors.indexOf(e),1);render();}))));
      notice.textContent=archived?"点击查看可下载未裁切的原件。":(group===inbox&&slots.length?
        "集中扫描后，选择当前单据并勾选原件，再点分配。切回按单据连拍可核对页序、撤销分配。":
        "JPG、PNG"+(paper?"，每张图片录一票":"、PDF")+"，单份不超过 20 MB。上传后先存入本账套个人暂存区，关闭不会丢失已接收的原件。");
    }
    tabs.append(...(writable?[pending]:[]),...(targets.length?[filed]:[]),filter,selectAll,clear);
    foot.append(summary,node("span","","finance-spacer"),reason,undo,assign,fileNow,primary);
    right.append(tabs,list,failures,extra);
    layout.append(phone,right);
    body.append(header,toolbar,notice,layout,status,foot);
    dialog.append(body);root.append(dialog);
    const changed=new MutationObserver(()=>{if (!live()) dialog.close();});
    function cleanup() {
      if (cancelled) return;
      cancelled=true;stop();changed.disconnect();observer.disconnect();release();received.clear();
      window.removeEventListener("pagehide",cleanup);
      desks.delete(cleanup);dialog.remove();
    }
    changed.observe(root,{attributes:true,attributeFilter:["data-book-id"]});
    desks.add(cleanup);
    window.addEventListener("pagehide",cleanup);
    dialog.addEventListener("cancel",event=>{event.preventDefault();close();});
    dialog.onclose=cleanup;
    dialog.showModal();
    currentLoad=replaceView().then(()=>{render();});
    currentLoad.catch(err=>message(err.message,true));
    loadTarget().catch(err=>message(err.message,true));
    if (writable && mode==="file") input.click();
    if (writable && mode==="camera") {
      try {connect();} catch(error) {message(error.message,true);}
    }
    return dialog;
  }
  const desks=new Set();
  window.ConsoleUI?.onPageCleanup?.(()=>{for (const close of desks) close();});
  function scanButton(area,target,label="附件",after) {
    return button(label,()=>openScans({area,target,onFiled:after,readOnly:!api.canManage}));
  }
  Object.assign(api,{openScans,scanButton,scanItems:toItems,scanStats:stats,viewScan:inspect,scanUrl:original});
})();
