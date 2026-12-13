(() => {
  const root = document.querySelector("#lw");
  if (!root || root.dataset.started) return;
  root.dataset.started = "1";
  const q = (sel, base = root) => base.querySelector(sel);
  const canEdit = root.dataset.edit === "1";
  const path = "/line-waybills/";
  const today = () => new Intl.DateTimeFormat("sv-SE",{timeZone:"Asia/Shanghai"}).format(new Date());
  const display = value => value === null || value === undefined || value === "" ? "—" : String(value);
  const money = value => {
    if(value==null) return "待确认";
    const [whole,decimal]=String(value).split(".");
    return whole.replace(/\B(?=(\d{3})+(?!\d))/g,",")+(decimal?"."+decimal:"");
  };
  const node = (tag,text,css) => {
    const el=document.createElement(tag);
    if (text != null) el.textContent=text;
    if (css) el.className=css;
    return el;
  };
  const button = (text,action) => {
    const el=node("button",text,"lw-action");
    el.type="button";
    el.onclick=action;
    return el;
  };
  const info=q("#lw-info"), output=q("[data-output]"), list=q("#lw-rows"), form=q("#lw-filter"), msg=q("#lw-message");
  const err = (dialog,text="") => { q(".lw-error",dialog).textContent=text; };
  const tell = text => window.boyiNotify ? window.boyiNotify(text) : (msg.hidden=false,msg.textContent=text);
  const open = (dialog,title) => {
    if (title) q("h2",dialog).textContent=title;
    err(dialog);
    if (!dialog.open) dialog.showModal();
  };
  root.querySelectorAll("[data-dismiss]").forEach(el => el.onclick=()=>el.closest("dialog").close());
  async function api(action,body,signal) {
    const headers={"X-Requested-With":"XMLHttpRequest"};
    if (body?.request_id) headers["X-Browser-Request-UUID"]=body.request_id;
    let data=body;
    if (body && !(body instanceof FormData)) {
      headers["Content-Type"]="application/json";
      data=JSON.stringify(body);
    }
    const res=await fetch(path+action,{method:body?"POST":"GET",body:data,headers,signal:signal || AbortSignal.timeout(90000)});
    const result=await res.json().catch(()=>({}));
    if (!res.ok || !result.ok) throw new Error(result.message || "服务暂不可用，请重新查询。");
    return result;
  }
  const guarded = async (dialog,control,task) => {
    if (dialog.dataset.saving) return;
    dialog.dataset.saving="1";
    err(dialog);
    control.disabled=true;
    const stop=e=>e.preventDefault();
    dialog.addEventListener("cancel",stop);
    dialog.querySelectorAll("[data-dismiss]").forEach(btn=>btn.disabled=true);
    try { await task(); }
    catch (e) {err(dialog,e.message);}
    finally {
      delete dialog.dataset.saving; control.disabled=false;
      dialog.removeEventListener("cancel",stop);
      dialog.querySelectorAll("[data-dismiss]").forEach(btn=>btn.disabled=false);
    }
  };
  function table(headers,rows) {
    const el=node("table"), head=el.createTHead().insertRow(),body=el.createTBody();
    headers.forEach(h=>head.append(node("th",h)));
    for (const row of rows) {
      const tr=body.insertRow();
      for (const value of row) tr.insertCell().append(value instanceof Node ? value : display(value));
    }
    return el;
  }
  let current=1,filter="",active,infoVersion=0;
  info.onclose=()=>{infoVersion++;output.replaceChildren();};
  function photo(url,title) {
    const img=node("img");
    img.alt=title;
    img.src=url;
    img.onerror=()=>err(info,"原件读取失败，请检查 NAS 后重试。");
    img.onclick=()=>img.classList.toggle("lw-full");
    output.replaceChildren(img);
    open(info,title);
  }
  function showPhotos(row) {
    const choose=kind=>{
      photo(path+"image?id="+row.id+"&kind="+kind,"原单 · "+row.own_no);
      output.prepend(button("原图",()=>choose("original")),button("扫描图",()=>choose("scan")));
    };
    choose("scan");
  }
  async function details(row) {
    const v=++infoVersion;
    open(info,"运单记录 · "+row.own_no);
    output.replaceChildren(node("p","正在读取修改记录…"));
    try {
      const history=await api("history?id="+row.id);
      if (infoVersion!==v) return;
      output.replaceChildren(node("p","博益单号 "+display(row.boyi_no)+"　支付方式 "+display(row.payment)+"　到长沙 "+display(row.arrival)));
      for (const item of history.rows) {
        const s=item.snapshot, contact=s.contact_snapshot;
        output.append(node("h3",item.created_at+"　"+item.action+"　"+item.actor),
          node("p",[s.open_date,s.destination,display(s.pieces)+" 件",s.company,s.downstream,
            contact?.address,contact?.contact_name,contact?.phone_numbers,"收入 "+money(s.revenue),"成本 "+money(s.cost),
            s.confirmed?"已核对":"待确认"].map(display).join(" · ")));
      }
    } catch(e){if(v===infoVersion){output.replaceChildren();err(info,e.message);}}
  }
  function render(row) {
    const tr=node("tr");
    const company=row.contact_id?row.company:row.company?row.company+"（待绑定）":"未绑定";
    const values=[row.open_date,row.own_no,row.destination,row.pieces,money(row.revenue),company,row.downstream || "待补充",
      money(row.cost)+(row.cost!=null && !row.confirmed?" · 待确认":""),row.archive,""];
    values.forEach((value,index)=>{
      const cell=tr.insertCell();
      cell.dataset.label=q("thead tr",list.closest("table")).cells[index].textContent;
      if (index!==9) cell.textContent=display(value);
      if ((index===5 && !row.contact_id)||(index===6 && !row.downstream)||(index===7 && !row.confirmed)) cell.className="lw-warn";
      if(index===8 && row.archive!=="未存档"){
        cell.replaceChildren(button(row.archive,()=>showPhotos(row)));
      }
    });
    const actions=tr.lastChild;
    if (canEdit) {
      actions.append(button(row.contact_id && row.downstream ? "编辑":"绑定分流",()=>edit(row)));
      if (row.archive==="未存档") actions.append(button("扫描",()=>scan(row)));
      if (row.archive==="待存档") actions.append(button("重试存档",async e=>{
        e.target.disabled=true;
        try {
          const result=await api("retry",{id:row.id});
          tell(result.archived?"两份图片已存档。":"NAS 暂不可用，原图仍在待存档队列。");
          await load();
        } catch (ex) {tell(ex.message);} finally {e.target.disabled=false;}
      }));
    }
    actions.append(button("记录",()=>details(row)));
    return tr;
  }
  async function load(page=current) {
    active?.abort();
    const request=active=new AbortController(),pager=q(".lw-pager");
    const params=new URLSearchParams(new FormData(form));
    params.set("filter",filter);params.set("page",page);
    list.replaceChildren(); pager.hidden=true;
    q("#lw-count").textContent=""; msg.hidden=false;msg.textContent="正在读取专线运单…";
    const timer=setTimeout(()=>request.abort(),30000);
    try {
      const result=await api("list?"+params,null,request.signal);
      if (request!==active) return;
      if (!Array.isArray(result.rows) || !Number.isInteger(result.total)) throw new Error("运单列表数据不完整，请重试。");
      current=page;
      list.replaceChildren(...result.rows.map(render));
      msg.hidden=!!result.rows.length;
      msg.textContent="当前条件下没有专线运单。";
      q("#lw-count").textContent="共 "+result.total+" 票";
      pager.hidden=result.total<=50;
      q("span",pager).textContent=page+" / "+Math.max(1,Math.ceil(result.total/50));
      q("[data-prev]").disabled=page===1;
      q("[data-next]").disabled=page*50>=result.total;
    } catch(e){
      if (request===active) msg.replaceChildren(e.name==="AbortError"?"读取超时":e.message,button("重新查询",()=>load(page)));
    } finally {clearTimeout(timer);}
  }
  form.onsubmit=e=>{e.preventDefault();load(1);};
  form.onreset=()=>setTimeout(()=>q('[data-filter=""]').click(),0);
  q("[data-prev]").onclick=()=>load(current-1);
  q("[data-next]").onclick=()=>load(current+1);
  root.querySelectorAll("[data-filter]").forEach(el=>el.onclick=()=>{
    filter=el.dataset.filter;
    root.querySelectorAll("[data-filter]").forEach(other=>other.setAttribute("aria-pressed",String(other===el)));
    load(1);
  });
  async function importDraft(row,date) {
    const ver=++infoVersion;
    open(info,"导入财务账簿 · "+row.own_no);
    output.replaceChildren(node("p","正在读取可用科目…"));
    try {
      const accounts=(await api("accounts")).rows;
      if (infoVersion!==ver) return;
      const form=node("form"), grid=node("div",null,"lw-grid");
      const field=(title,key,choices)=>{
        const label=node("label",title), choose=node("select");
        choose.name=key; choose.required=true;
        choose.add(new Option("请选择",""));
        for(const [code,name] of choices) choose.add(new Option(name,code));
        label.append(choose);grid.append(label);
      };
      field("目标账簿","ledger",[["current","当前财务账簿"]]);
      const account=(label,key,types)=>field(label,key,accounts.filter(a=>types.includes(a.account_type)).map(a=>[a.code,a.code+" "+a.name]));
      if (!row.boyi_id && Number(row.revenue)>0) {
        account("借方 · 收款或应收 "+money(row.revenue),"receipt",["cash","bank","fund","receivable"]);
        account("贷方 · 运费收入 "+money(row.revenue),"income",["income"]);
      }
      if (Number(row.cost)>0) {
        account("借方 · 中转成本 "+money(row.cost),"cost",["cost","expense"]);
        account("贷方 · 付款或应付 "+money(row.cost),"settlement",["cash","bank","fund","payable"]);
      }
      const submit=node("button","确认生成凭证草稿","primary-btn");
      submit.type="submit";
      const foot=node("footer");foot.append(button("返回汇总",()=>daily(date)),submit);
      form.append(grid,node("p",row.boyi_id?"博益单收入须先在开单确认核对。本次仅导入专线成本。":"生成草稿后请在凭证页复核科目和辅助信息，再提交记账。"),foot);
      output.replaceChildren(form);
      const request_id=crypto.randomUUID();
      form.onsubmit=e=>{
        e.preventDefault();
        guarded(info,submit,async()=>{
          const data=Object.fromEntries(new FormData(form));
          const result=await api("draft",{...data,id:row.id,revision:row.revision,request_id});
          tell("已生成凭证草稿 #"+result.data.voucher_id);
          load();await daily(date);
        });
      };
    }catch(e){if (infoVersion===ver) {output.replaceChildren();err(info,e.message);}}
  }
  function accounting(row,date) {
    if (row.voucher_status && row.voucher_status!=="deleted") return (row.voucher_status==="draft"?"草稿":"凭证")+" #"+row.voucher_id;
    if (row.confirmed && root.dataset.finance==="1") return button("导入账簿",()=>importDraft(row,date));
    return "未导入";
  }
  async function review(date) {
    const v=++infoVersion;
    open(info,"每日总开单核对 · "+date);
    output.replaceChildren(node("p","正在匹配平台扣款…"));
    try {
      const d=(await api("review?date="+date)).data;
      if (infoVersion!==v) return;
      const showCharges=r=>{
        const checks=node("form");
        const back=button("返回汇总",()=>review(date));
        checks.append(back,node("h3",r.channel+" · "+r.number),
          node("p","勾选本票实际扣款和退款。负数为扣款，正数为退回。其他票及无关项目请勿勾选。"));
        const chosen=()=>[...checks.querySelectorAll("input:checked")].map(c=>Number(c.value));
        const total=node("p"), submit=node("button","确认所选成本","primary-btn");
        const update=()=>{
          const selected=chosen();
          submit.disabled=!selected.length;
          let amount=0n;
          for(const c of r.charges.filter(c=>selected.includes(c.id))){
            const [integer,cents=""]=c.amount.replace("-","").split(".");
            amount+=(c.amount.startsWith("-")?1n:-1n)*BigInt(integer+cents.padEnd(4,"0"));
          }
          const digits=(amount<0n?-amount:amount).toString().padStart(5,"0");
          total.textContent=selected.length?"本票净成本 "+(amount<0n?"-":"")+digits.slice(0,-4)+"."+digits.slice(-4)+" 元":"尚未选择扣款项目";
        };
        for(const item of r.charges){
          const label=node("label",null,"lw-check"), check=node("input");
          check.type="checkbox";check.value=item.id;check.checked=r.selected.includes(item.id);check.onchange=update;
          label.append(check,item.date+"　"+item.label+"　"+item.amount+" 元");checks.append(label);
        }
        update();checks.append(total,submit);
        checks.onsubmit=e=>{
          e.preventDefault();
          guarded(info,submit,async()=>{
            await api("charges",{request_id:crypto.randomUUID(),date,id:r.id,revision:r.revision,fingerprint:r.fingerprint,selected:chosen()});
            await review(date);
          });
        };
        err(info);output.replaceChildren(checks);
      };
      output.replaceChildren(button("返回专线汇总",()=>daily(date)),
        node("p","只汇总已登记专线和博益开单。关联票只计一次，平台费用取已导入财务流水，未匹配的成本待确认。"),
        node("p","已确认收入 "+money(d.revenue)+"（待核 "+d.revenue_pending+" 票）　已确认成本 "+money(d.cost)+"（待核 "+d.cost_pending+" 票）"));
      if (!d.rows.length) output.append(node("p","该日没有开单记录。"));
      else output.append(table(["来源","自有单号","平台单号","收入","成本","扣款核对"],
        d.rows.map(r=>[r.channel,r.own_no,r.number,money(r.revenue),money(r.cost),r.conflict?"同号多票，请核对":
          r.charges?.length?button("核对 "+r.charges.length+" 项",()=>showCharges(r)):r.number?"未匹配":"—"])));
    }catch(e){if (infoVersion===v){output.replaceChildren();err(info,e.message);}}
  }
  async function daily(date=today()) {
    const v=++infoVersion;
    open(info,"每日开单汇总 · 长沙专线");
    const label=node("label","开单日 "), input=node("input");
    input.type="date"; input.value=date; input.setAttribute("aria-label","开单日");
    input.onchange=()=>{if (input.value) daily(input.value);};
    label.append(input);
    const result=node("div");
    output.replaceChildren(label,result);
    result.textContent="正在核对…";
    try {
      const d=await api("daily?date="+date);
      if (v!==infoVersion) return;
      result.replaceChildren(node("p","共 "+d.rows.length+" 票　已确认 "+d.confirmed+" 票　待确认 "+d.pending+" 票"));
      if (root.dataset.finance==="1") result.append(button("核对每日总开单及平台扣款",()=>review(date)));
      if (d.confirmed) {
        const x=node("a","导出已确认明细","ghost-btn");
        x.href=path+"daily.xlsx?date="+date;
        result.append(node("p","已确认运费收入 "+money(d.revenue)+" 元　中转成本 "+money(d.cost)+" 元"),x);
      }
      if (d.rows.length) result.append(table(["自有单号","博益单号","目的地","收入","成本","收支状态","财务凭证"],
        d.rows.map(r=>[r.own_no,r.boyi_no,r.destination,money(r.revenue),money(r.cost),r.confirmed?"已确认":"待确认",accounting(r,date)])));
    }catch(e){if (v===infoVersion){result.replaceChildren();err(info,e.message);}}
  }
  let editVersion=0;
  async function edit(row={}) {
    const dialog=q("#lw-edit"), form=q("#lw-data"), fields=form.elements, v=++editVersion;
    form.reset();
    for (const el of fields) if (el.name && el.name!=="confirmed") el.value=row[el.name]??"";
    fields.confirmed.checked=!!row.confirmed;
    fields.own_no.readOnly=!!row.id;
    fields.boyi_no.readOnly=!!row.boyi_no;
    fields.open_date.value=row.open_date || today();
    const select=fields.contact_id, address=q("[data-contact]"), submit=q("[type=submit]",form);
    address.textContent="正在读取长沙专线网点…"; submit.disabled=true;
    select.replaceChildren(new Option("未绑定",""));
    open(dialog,row.id?"运单资料 · "+row.own_no:"新增长沙专线运单");
    dialog.onclose=()=>editVersion++;
    try {
      const contacts=(await api("contacts")).rows;
      if (v!==editVersion) return;
      if (row.contact_snapshot) {
        const idx=contacts.findIndex(c=>c.id===row.contact_id);
        if (idx>=0) contacts.splice(idx,1);
        contacts.unshift(row.contact_snapshot);
      }
      for(const c of contacts) select.add(new Option(c.company_name+" · "+c.service_area,String(c.id)));
      select.value=row.contact_id||"";
      select.onchange=()=>{
        const c=contacts.find(c=>String(c.id)===select.value);
        address.textContent=c?[c.address,c.contact_name,c.phone_numbers].filter(Boolean).join("　"):
          row.company && !row.contact_id?"导入公司："+row.company+"，请选择对应网点。":"未绑定的运单可稍后补齐分流信息。";
      };
      select.onchange();submit.disabled=false;
    } catch(e){ if(v===editVersion) err(dialog,e.message);return; }
    q("[data-electronic]").onclick=async e=>guarded(dialog,e.target,async()=>{
      const number=fields.boyi_no.value.trim();
      if (!number) throw new Error("请先填写博益电子单号。");
      const data=(await api("electronic?boyi_no="+encodeURIComponent(number))).row;
      if(fields.boyi_no.value.trim()!==number) return;
      if (!fields.own_no.value) fields.own_no.value=data.waybill_no;
      for (const key of ["open_date","destination","pieces","payment"]) {
        if(data[key] && (!fields[key].value || (key==="open_date" && !row.id))) fields[key].value=data[key];
      }
      if (!fields.revenue.value && data.freight_fee) fields.revenue.value=data.freight_fee;
      fields.confirmed.checked=false;
      address.textContent="已带入博益单资料，请核对收入、开单日和支付方式。";
    });
    form.oninput=e=>{if(["revenue","cost","boyi_no","payment","open_date"].includes(e.target.name)) fields.confirmed.checked=false;};
    form.onsubmit=e=>{
      e.preventDefault();
      guarded(dialog,submit,async()=>{
        const data=Object.fromEntries(new FormData(form));
        if(!row.contact_id && row.company && !data.contact_id) delete data.contact_id;
        await api("save",{...data,confirmed:fields.confirmed.checked,id:row.id,revision:row.revision});
        dialog.close();tell("运单资料已保存。");load(1);
      });
    };
  }
  function importing(){
    const dialog=q("#lw-import"),upload=q("#lw-upload"),preview=q("[data-preview]"),commit=q("[data-commit]"),stats=q("[data-stats]");
    let rows=[];
    const clear=()=>{preview.replaceChildren();stats.textContent="";commit.disabled=true;rows=[];};
    clear();upload.reset(); open(dialog);
    const selected=()=>[...preview.querySelectorAll("input:checked")].map(box=>rows[Number(box.value)]);
    const recount=()=>{
      stats.textContent="读取 "+rows.length+" 行，已选 "+selected().length+" 票，需核对 "+rows.filter(r=>r.blocked).length+" 行。金额导入后仍需人工确认。";
      commit.disabled=!selected().length;
    };
    upload.onchange=clear;
    upload.onsubmit=e=>{
      e.preventDefault();clear();
      guarded(dialog,q("[type=submit]",upload),async()=>{
        const submitted=new FormData(upload);
        const result=await api("preview",submitted);
        if(submitted.get("sheet")!==upload.elements.sheet.files[0] || submitted.get("open_date")!==upload.elements.open_date.value) return;
        rows=result.rows;
        preview.append(table(["选择","行号","运单号","开单日","目的地","收入","成本","中转公司","下游单号","处理"],
          rows.map((r,i)=>{
            const label=node("label"), box=node("input");
            box.type="checkbox";box.value=i;box.checked=!r.blocked;box.disabled=!!r.blocked;
            box.setAttribute("aria-label","选择第 "+r.line+" 行");box.onchange=recount;label.append(box);
            return [label,r.line,r.own_no,r.open_date,r.destination,r.revenue,r.cost,r.company,r.downstream,r.blocked || r.hint];
          })));
        recount();
      });
    };
    commit.onclick=()=>guarded(dialog,commit,async()=>{
      const r=await api("import",{items:selected()});
      dialog.close();tell("已核对并导入 "+r.count+" 票。");load(1);
    });
  }
  const scan=row=>window.LineScan({root,q,api,photo,today,open,err,guarded,load,row});
  document.querySelectorAll("[data-lw]").forEach(el=>el.onclick=()=>{
    ({daily:()=>daily(),import:importing,add:()=>edit(),scan:()=>scan(null)})[el.dataset.lw]();
  });
  load();
})();
