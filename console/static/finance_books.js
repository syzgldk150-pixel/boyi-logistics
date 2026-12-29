(() => {
  "use strict";
  const main = document.querySelector(".main-content:not([hidden])") || document;
  const root = main.querySelector("[data-finance-ledger]");
  const api = root?.financeApi;
  if (!api || api.booksReady) return;
  api.booksReady = true;
  const {$, get, send, cell, button, activate, loaders, tabs, say, money, today, thisMonth} = api;
  const workspace = $("[data-workspace]"), groups = $("[data-book-groups]");
  const bookSelect = $("[data-book-select]"), month = $("[data-book-month]");
  const initial = new URL(location.href);
  const params = initial.searchParams;
  const area = initial.pathname.split("/")[3] || "ledger";
  root.dataset.area = area;
  const validMonth = s => /^\d{4}-(0[1-9]|1[0-2])$/.test(s || "");
  const period = validMonth(params.get("period")) ? params.get("period") : "";
  const day = /^\d{4}-\d\d-\d\d$/.test(params.get("day") || "") ? params.get("day") : "";
  const channels = {pending:"待确定",line:"长沙专线",ronghui:"融辉",yunda:"韵达",best:"百世"};
  const kinds = {revenue:"开单收入",cost:"运输成本",cash:"出纳流水",platform:"平台资金结算",xinxiang:"新湘结账单",delivery:"派件结算",history:"导入记录"};
  const roles = {accountant:"会计",cashier:"出纳",clerk:"开单员",reader:"只读"};
  const sections = {"做账":["vouchers","imports","pickups","parties"],"查账":["trial","ledger","journal","aux","aging"],
    "财务报表":["statements"],"期末处理":["transfers","periods"],"账套设置":["accounts","opening","settings"]};
  const external = {cashier:["cash"],funds:["bank","daily","cashreports"],assets:["assets"],payroll:["payroll"]};
  const xxId = /^[1-9]\d*$/.test(params.get("xinxiang_id") || "") ? params.get("xinxiang_id") : "";
  const state = {kind:xxId || params.get("kind")==="xinxiang" ? "xinxiang":"revenue", xinxiangId:xxId, day:day && (!period || day.startsWith(period)) ? day : "", search:params.get("number") || "", filter:"all", channel:"", page:1};
  let books = [], book, epoch = 0;
  let activePeriod = period || state.day.slice(0,7) || thisMonth();
  month.value = activePeriod;
  function useBusinessMonth(value) {
    if (!validMonth(value)) return;
    activePeriod = month.value = value;
    month.dispatchEvent(new Event("boyi:sync"));
    if (main.hidden || location.pathname !== initial.pathname) return;
    const url = new URL(location.href);
    url.searchParams.set("period", value);
    for (const key of ["day","number","status"]) url.searchParams.delete(key);
    history.replaceState(history.state, "", url);
  }
  api.useBusinessMonth = useBusinessMonth;
  const lastDay = value => `${value}-${String(new Date(Number(value.slice(0,4)), Number(value.slice(5,7)), 0).getDate()).padStart(2,"0")}`;
  api.periodDate = () => month.value === thisMonth() ? today() : lastDay(month.value);
  function setPeriod() {
    const start = month.value + "-01", end = api.periodDate();
    const update = (key, value, shared=false) => {
      const input = $(`[data-${key}]`);
      if (!input) return;
      input.value = value;
      input.dispatchEvent(new Event("boyi:sync"));
      if (shared) input.closest("label")?.classList.add("finance-period-mirror");
    };
    // List periods share the header. Range queries and transaction dates stay independent.
    for (const key of ["voucher", "trial", "journal", "asset", "report", "transfer", "period", "waybill"])
      update(key+"-month", month.value, true);
    for (const key of ["payroll-month","aux-start","aux-end","asset-ledger-start"]) update(key, month.value);
    update("payroll-year", month.value.slice(0,4));
    for (const key of ["ledger","statement","report","cash","bank","cashreport"]) {
      update(key+"-start", start);
      update(key+"-end", end);
    }
    for (const key of ["party-as-of","aging-as-of","bank-as-of","allocation-date"]) update(key, end);
    if (state.day) update("daily-date", state.day);
    month.dispatchEvent(new Event("boyi:sync"));
  }
  const el = (tag, text, name) => {
    const n = document.createElement(tag);
    if (text != null) n.textContent = text;
    if (name) n.className = name;
    return n;
  };
  const bar = (...nodes) => { const box = el("div", null, "finance-toolbar"); box.append(...nodes); return box; };
  const note = text => el("p", text, "section-note finance-book-note");
  const action = (label, fn, primary=false, status) => button(label,fn,primary?"primary-btn":"ghost-btn",status);
  function control(label, options, value, type="text") {
    const input = el(options ? "select":"input", null, "review-input");
    input.setAttribute("aria-label",label);
    if (options) for (const [key, text] of Object.entries(options)) input.add(new Option(text,key));
    else input.type = type;
    if (value != null) input.value = value;
    if (options && input.selectedIndex<0 && Object.hasOwn(options,"")) input.value="";
    const wrap = el("label",null,"finance-field");
    wrap.append(el("span",label,"finance-control-caption"),input);
    input.wrap = wrap;
    return input;
  }
  const check = label => {
    const input = el("input"); input.type="checkbox"; input.setAttribute("aria-label",label); return input;
  };
  function table(host, headings) {
    const box = el("div",null,"table-wrap finance-book-wrap"), t = el("table",null,"finance-table");
    const h=t.createTHead().insertRow();
    const financial = /^(金额|单价|总额|费用|收入|成本|运费|毛利|余额|借方|贷方|总成本|运费收入|分摊金额|实付|原成本|原收入|实际流水|录单运费|韵达实扣|差额|本次运费)$/;
    for (const text of headings) {
      const th=el("th",text);
      th.scope="col";
      if (financial.test(text)) th.classList.add("num");
      h.append(th);
    }
    const body=t.createTBody(); box.append(t); host.append(box);
    return (...values) => {
      const tr=body.insertRow();
      for (const v of values) {
        if (v instanceof HTMLInputElement && v.type==="checkbox") {
          const label=el("label",null,"finance-book-check");
          label.append(v);cell(tr,"").append(label);
        } else if (v instanceof Node) cell(tr,"").append(v);
        else if (Array.isArray(v)) cell(tr,"").append(...v);
        else cell(tr, v ?? "—", /^-?[\d,]+\.\d{2,4}$/.test(String(v)) ? "num" : "");
        const td = tr.lastElementChild;
        td.dataset.label = headings[td.cellIndex];
        if (financial.test(td.dataset.label)) td.classList.add("num");
      }
    };
  }
  function disclosure(title, ...elements) {
    const box = el("details", null, "finance-disclosure");
    box.append(el("summary", title), ...elements);
    return box;
  }
  function pair(title, subtitle) {
    const line = el("span", null, "finance-pair");
    line.append(el("span", title || "—"));
    if (subtitle) line.append(el("small", subtitle));
    return line;
  }
  function modal(title, fields, label, submit, opener) {
    const dialog=el("dialog",null,"finance-dialog"), content=el("div",null,"finance-dialog-body");
    const head=el("header",null,"finance-dialog-head"), heading=el("h2",title);
    dialog.setAttribute("aria-label",title);
    const status=el("p",null,"finance-status"); status.setAttribute("role","status");
    let saving=false;
    const close=submit ? api.protectDialog(dialog,()=>saving) : ()=>dialog.close();
    head.append(heading,action("关闭",close));
    const body=el("div",null,"finance-book-fields");
    for (const f of fields) body.append(f.wrap || f);
    content.append(head,body,status);
    if (submit) {
      const footer=el("footer",null,"finance-dialog-actions");
      footer.append(action("取消",close),action(label,async()=>{
        if (saving) return;
        saving=body.inert=true;
        try { if (await submit()!==false) dialog.close(); }
        finally { saving=body.inert=false; }
      },true,status));
      content.append(footer);
    }
    const last=opener || document.activeElement;
    dialog.append(content); root.append(dialog);
    dialog.onclose=()=>{
      dialog.remove();
      if (typeof last==="function") {
        const target=last();
        if (target?.isConnected) {
          target.focus({preventScroll:true});
          target.scrollIntoView({block:"center",inline:"center",behavior:"instant"});
        }
        return;
      }
      // A saved order refreshes its table. Recover the same action in the
      // new row, keeping its horizontal position available to the operator.
      if (last?.isConnected) { last.focus(); return; }
      if (!last?.dataset.orderAction) return;
      const target=Array.from(workspace.querySelectorAll("[data-order-action]"))
        .find(node=>node.dataset.orderAction===last.dataset.orderAction);
      if (target) {
        target.focus({preventScroll:true});
        target.scrollIntoView({block:"nearest",inline:"nearest"});
      }
    };
    dialog.showModal();
    return content;
  }
  function paginate(host, rows, display) {
    const pages=Math.max(1,Math.ceil(rows.length/50));
    state.page=Math.min(state.page,pages);
    const view=el("div");
    const render=()=>{
      view.replaceChildren();
      if (!rows.length) { view.append(note("当前条件下没有记录。")); return; }
      display(view,rows.slice((state.page-1)*50,state.page*50));
      if (pages>1) view.append(bar(action("上一页",()=>{state.page=Math.max(1,state.page-1);render();}),
        note("第 "+state.page+" / "+pages+" 页"),action("下一页",()=>{state.page=Math.min(pages,state.page+1);render();})));
    };
    host.append(view); render();
  }
  function openBook(b) {
    sessionStorage.setItem("finance.currentBook",String(b.id));
    const page={clerk:"/orders",cashier:"/cashier"}[b.role_code] || "";
    location.assign("/modules/finance"+page+"?book_id="+b.id);
  }
  function editBook(b) {
    const c=control("公司名称",null,b?.company), n=control("账套名称",null,b?.name);
    const tax=control("统一社会信用代码",null,b?.credit_code), memo=control("备注",null,b?.remark);
    const start=control("启用月份（留空暂不启用）",null,b?.start_month,"month");
    const fields=[c,n,tax,memo];
    if (!b) fields.push(start);
    modal(b?"编辑账套":"新增账套",fields,"保存",async()=>{
      await send("/finance/books",{action:b?"update":"create",id:b?.id,revision:b?.revision,
        company:c.value.trim(),name:n.value.trim(),credit_code:tax.value,remark:memo.value,start_month:start.value});
      await boot();
    });
  }
  function members(b) {
    const uid=control("后台人员编号",null,"","number"), role=control("岗位",{"":"请选择岗位",...roles,remove:"取消授权"});
    const assign=control("业务分配权限",{"0":"关闭","1":"允许会计分配"}), payroll=control("工资查阅",{"0":"岗位默认","1":"允许只读查阅"});
    const content=modal(b.name+" · 人员授权",[uid,role,assign,payroll],"保存权限",async()=>{
      if (!role.value || !uid.value) throw new Error("请填写人员编号并选择岗位。");
      if (role.value==="remove" && !await window.boyiAsk(`取消人员 ${uid.value} 对“${b.name}”的授权？`)) throw new Error("未取消授权。");
      await send("/finance/books/"+b.id+"/members",{revision:b.revision,user_id:uid.value,role:role.value,
        can_assign:role.value==="accountant" && assign.value==="1",can_payroll:role.value==="reader" && payroll.value==="1"});
      await boot();
    });
    const sync=()=>{
      assign.wrap.hidden=role.value!=="accountant";
      payroll.wrap.hidden=role.value!=="reader";
    };
    role.onchange=sync; sync();
    const row=table(content,["人员编号","岗位","专项权限","操作"]);
    for (const m of b.members || []) row(m.user_id,roles[m.role_code],m.can_assign?"业务分配":m.can_payroll?"工资查阅":"—",action("调整",()=>{
      uid.value=m.user_id; role.value=m.role_code; assign.value=m.can_assign?"1":"0"; payroll.value=m.can_payroll?"1":"0"; sync(); uid.focus();
    }));
  }
  function manage() {
    workspace.hidden=false; workspace.replaceChildren();
    const summary=bar(note(`共 ${books.length} 个账套 · 已启用 ${books.filter(b=>!b.archived&&b.start_month).length} 个`));
    summary.classList.add("finance-book-summary");
    if (api.superAdmin) summary.append(action("新增账套",()=>editBook(),true));
    workspace.append(summary);
    if (!books.length) { workspace.append(note(api.superAdmin?"可新增公司账套。":"请联系管理员分配公司账套。")); return; }
    const list=el("div",null,"finance-companies"); workspace.append(list);
    const row=table(list,["公司 / 账套","状态","已结账至","我的岗位","操作"]);
    for (const b of books) {
      const ops=[action(b.archived?"查阅账套":"进入账套",()=>openBook(b))];
      if (api.superAdmin) {
        ops.push(action("人员授权",()=>members(b)));
        if (!b.archived) ops.push(action("管理",()=>{
          const settings=action(b.start_month?"账套设置":"启用账套",()=>{
            location.assign("/modules/finance?book_id="+b.id+"#settings");
          });
          const actions=bar(action("编辑资料",()=>{ panel.closest("dialog").close(); editBook(b); }),settings);
          const archive=action("归档账套",async()=>{
            if (!await window.boyiAsk("归档 "+b.name+" 后将只能查阅和导出，确定归档？")) return;
            await send("/finance/books",{action:"archive",id:b.id,revision:b.revision});
            panel.closest("dialog").close(); await boot();
          });
          archive.classList.add("ghost-btn--danger");
          const panel=modal(b.name+" · 管理",[actions,disclosure("归档后仅可查阅",archive)]);
        }));
      }
      row(pair(b.company, (b.name===b.company?"":b.name+" · ")+"编号 "+b.id),
        b.archived?"已归档":b.start_month?b.start_month+" 启用":"未启用",b.last_closed||"尚未结账",roles[b.role_code] || "超级管理员",ops);
    }
  }
  const writable=()=>api.canManage && book && !book.archived;
  const accounting=()=>writable() && ["admin","accountant"].includes(book.role_code);
  const allocating=()=>accounting() && (api.superAdmin || book.can_assign);
  const num=v=>v==null?"—":money(v);
  const exactMoney = api.exactMoney;
  const rawFetch=async(url,opts)=>{
    const response=await api.request(url,opts);
    if(!response.ok) throw new Error((await response.json().catch(()=>({}))).message || "读取失败，请重试。");
    return response;
  };
  async function download(kind) {
    const pending=state.filter==="unassigned";
    const url="/finance/business/export?"+new URLSearchParams({month:month.value,day:state.day,kind,
      unassigned:pending?"1":"0",channel:state.channel,status:pending?"all":state.filter,search:state.search});
    const blob=await (await rawFetch(url)).blob(), a=el("a");
    a.href=URL.createObjectURL(blob); a.download=book.company+"-"+(state.day||month.value)+"-"+kind+".xlsx"; a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),1000);
  }
  let workbookPending=false, workbookSaving=false;
  api.trackEdits(()=>workbookPending || workbookSaving);
  function intake(best=false) {
    ++epoch; workspace.hidden=false; workspace.replaceChildren();
    const type=control("表格内容",{paper:"手写开单",platform:"平台开单",...(allocating()?{fees:"平台结算明细"}:{})},best?"fees":"paper");
    const platform=control("走货平台",{"":"从中转公司识别",ronghui:"融辉",yunda:"韵达",best:"百世"},best?"best":"");
    const account=control("业务账号"), date=control("指定开单日（可选）",null,"","date"), file=control("Excel 文件",null,"","file");
    file.accept=".xlsx";
    const view=el("div",null,"finance-intake-result"); let mapping={};
    const controls=bar();
    const returnToOrders=async()=>{
      if (workbookSaving || (workbookPending && !await window.boyiAsk("本次文件尚未导入，确定放弃并查看开单表？"))) return;
      workbookPending=false;
      if (best) {
        const url="/modules/finance/orders?"+new URLSearchParams({book_id:book.id,period:month.value,channel:"best"});
        return api.leaveFor(url,"查看百世开单");
      }
      await showOrders();
    };
    async function preview() {
      if (workbookSaving) return;
      const source=file.files[0];
      if (!source || !/\.xlsx$/i.test(source.name) || source.size>10*1024**2) throw new Error("请选择 10 MB 以内的 xlsx 表格。");
      if (["fees","platform"].includes(type.value) && !platform.value) throw new Error("请先指定走货平台。");
      const n=++epoch; view.replaceChildren(note("正在检查表头与金额…"));
      const options={mode:type.value,provider:platform.value,account:account.value.trim(),date:type.value==="fees"?"":date.value,mapping};
      const bytes=new TextEncoder().encode(JSON.stringify(options));
      let result;
      try {
        const response=await rawFetch("/finance/business/preview",{method:"POST",headers:{"X-Workbook-Options":Array.from(bytes,x=>x.toString(16).padStart(2,"0")).join("")},body:source});
        const payload=await response.json();
        if (!payload.ok || !Array.isArray(payload.data?.rows) || !Array.isArray(payload.data?.issues) || !Array.isArray(payload.data?.sheets)) throw new Error(payload.message || "表格检查结果异常，请重试。");
        result=payload.data;
      } catch (error) {
        if (n===epoch) view.replaceChildren(note(error.message || "表格检查失败，请重试。"));
        return;
      }
      if (n!==epoch) return;
      view.replaceChildren(); mapping={};
      const maps=el("div");
      for (const sheet of result.sheets) {
        mapping[sheet.signature]=sheet.columns;
        const details=el("details"), grid=el("div",null,"finance-book-fields");
        details.append(el("summary",sheet.title+" · 调整字段映射"),grid);
        for(const [key,label] of Object.entries(result.fields)) {
          const pick=control(label,{"":"不使用",...Object.fromEntries(sheet.headers.map((h,i)=>[i,(i+1)+" · "+h]))},sheet.columns[key]??"");
          pick.onchange=()=>{
            if(pick.value==="") delete sheet.columns[key]; else sheet.columns[key]=Number(pick.value);
            save.disabled=true;
            hint.textContent="字段对应已调整，请重新检查表格。";
          };
          grid.append(pick.wrap);
        }
        maps.append(details);
      }
      const hint=note("");
      const dates=[...new Set(result.rows.map(row=>row.open_date||row.business_date))].sort();
      const span=dates.length ? dates.length===1 ? dates[0] : dates[0]+" 至 "+dates.at(-1) : "无有效业务日期";
      const price=options.mode==="fees"?"流水净额 "+exactMoney(result.amount):options.mode==="platform"?
        "平台运费收入留空，须人工核实":"运费 "+exactMoney(result.revenue)+" · 中转费 "+exactMoney(result.cost);
      const save=action("确认导入",async()=>{
        const charges=options.mode==="fees";
        const pending=!charges && allocating() && unassigned.checked;
        const target=pending?"未分配开单":book.name;
        if (workbookSaving || n!==epoch || source!==file.files[0]) return;
        if (!await window.boyiAsk(`导入“${source.name}”至「${target}」？\n${span} · ${result.rows.length} 行 · ${price}`))return;
        if (n!==epoch || source!==file.files[0] || hint.textContent) return;
        workbookSaving=controls.inert=view.inert=true;
        try {
          const saved=await send("/finance/business/"+(charges?"charges":"orders"),{rows:result.rows,templates:mapping,file_hash:result.file_hash,unassigned:pending});
          if (!Array.isArray(saved?.rows) || saved.rows.length!==result.rows.length || !Number.isInteger(saved.duplicates))
            throw new Error("导入结果与所选行数不一致，请先核对开单记录。");
          const receipt=`${target} · 已处理 ${saved.rows.length} 行，重复 ${saved.duplicates} 行。`;
          ++epoch; workbookPending=false; file.value=""; mapping={};
          state.filter=pending?"unassigned":"all"; state.day=state.search=""; state.page=1;
          state.channel=best?"best":"";
          const periods=[...new Set(dates.map(d=>d.slice(0,7)))];
          if (periods.length===1) useBusinessMonth(periods[0]);
          if (best || periods.length>1) {
            view.replaceChildren(note(receipt+" "+span),...periods.map(value=>action("核对 "+value+" 开单",()=>{
              useBusinessMonth(value); return returnToOrders();
            })));
          } else { await showOrders(); say(receipt); }
        } finally { workbookSaving=controls.inert=view.inert=false; }
      },true);
      save.disabled=result.already_imported || !result.rows.length || result.issues.length>0;
      if(result.already_imported) {
        workbookPending=false;
        view.append(note("该文件已在本账套导入，请核对已有记录。"));
      }
      view.append(bar(note(`${span} · 有效 ${result.rows.length} 行 · 异常 ${result.issues.length} 行 · ${price}`),save),hint);
      if(result.issues.length) view.append(note(result.issues.join("\n")));
      view.append(maps);
      if(!result.rows.length) return;
      const detail=disclosure("查看 "+result.rows.length+" 行导入明细");
      detail.open=!best && result.rows.length<=10;
      view.append(detail);
      const row=table(detail,["工作表","行号","运单号","日期","下游单号","运费 / 费用","中转费"]);
      for (const r of result.rows) row(r.sheet,r.row,r.own_no || r.waybill,r.open_date || r.business_date,r.downstream,r.revenue || r.amount,r.cost);
    }
    const unassigned=check("先归集到未分配"), label=el("label","先归集到未分配","finance-check");
    label.prepend(unassigned); unassigned.checked=allocating(); label.hidden=!allocating() || type.value==="fees";
    const reset=()=>{
      ++epoch; mapping={}; workbookPending=!!file.files.length;
      view.replaceChildren(); label.hidden=!allocating() || type.value==="fees"; date.wrap.hidden=type.value==="fees";
    };
    for (const item of [type,platform,account,date,file,unassigned]) item.addEventListener("change",reset);
    account.addEventListener("input",reset);
    account.placeholder="表中已含账号可留空";
    controls.classList.add("finance-intake");
    if (best) workspace.append(bar(note("百世结算明细 · "+month.value),action("查看百世开单",returnToOrders)));
    else controls.append(type.wrap,platform.wrap);
    controls.append(account.wrap,date.wrap,file.wrap,label,action("检查表格",preview,true));
    if (!best) controls.append(action("返回开单表",returnToOrders));
    workspace.append(controls,note("每次最多 500 行。平台扣款为负、退回为正，检查通过后再导入。"),view);
    reset();
  }
  function toggle(label,checked=false) {
    const box=check(label);
    box.wrap=el("label",label,"finance-check");
    box.checked=checked;box.wrap.prepend(box);
    return box;
  }
  function partySelect(label,parties,current=null) {
    const input=control(label,{"":"请选择往来单位"},"");
    for (const entry of parties.filter(p=>p.is_active || p.id===current)) {
      const choice=new Option(api.partyLabel(entry)+" · #"+entry.id,String(entry.id));
      choice.disabled=!entry.is_active;input.add(choice);
    }
    input.value=current?String(current):"";
    return input;
  }
  const fmt=value=>{
    const a=value<0n?-value:value;
    return api.exactMoney((value<0n?"-":"")+(a/10000n)+"."+(a%10000n).toString().padStart(4,"0"));
  };
  const ui={el,bar,note,action,control,check,table,modal,channels,accounting,allocating,writable,
    state,month,useBusinessMonth,refresh:showOrders,disclosure,num,pair,toggle,partySelect,fmt,
    book:()=>book,refreshCash:showCash,refreshImports:importPage};
  const capture=api.installOrderCapture(ui), review=api.installOrderReview(ui);
  ui.postings=api.installOrderPosting(ui);
  ui.settlements=api.installSettlement(ui);
  async function showOrders() {
    const n=++epoch;
    workspace.hidden=false; workspace.replaceChildren(note("正在读取每日开单…"));
    const pending=state.filter==="unassigned";
    const excluded=state.filter==="excluded";
    const rows=await get("/finance/business/orders?"+new URLSearchParams({month:month.value,day:state.day,
      channel:state.channel,search:state.search,status:pending?"all":state.filter,unassigned:pending?"1":"0"}));
    if(n!==epoch) return;
    state.rows=rows;
    const search=control("运单号或客户",null,state.search,"search"), date=control("开单日",null,state.day,"date");
    const channel=control("走货渠道",{"":"全部渠道",...channels},state.channel);
    search.placeholder="自有单号 / 平台主子单号 / 客户或收件资料";
    search.wrap.classList.add("finance-field--search");
    const filter=control("状态",{all:"全部开单",pending:"待核对",confirmed:"已确认发货",revenue:"收入待确认",cost:"成本待确认",monthly:"月结待对账",delta:"待制证差额",issues:"异常处理",posted:"已入账",excluded:"已排除",...(allocating()?{unassigned:"待分配"}:{})},state.filter);
    const refresh=async()=>{
      state.day=date.value; state.search=search.value.trim(); state.channel=channel.value; state.filter=filter.value; state.page=1;
      if(state.day) useBusinessMonth(state.day.slice(0,7));
      await showOrders();
    };
    const queryButton=action("查询",refresh,true);
    search.onkeydown=event=>{if(event.key==="Enter"&&!event.isComposing){event.preventDefault();queryButton.click();}};
    filter.onchange=()=>queryButton.click();
    const conditions=[state.day,state.channel&&channels[state.channel]].filter(Boolean);
    const advanced=disclosure(conditions.join(" · ")||"日期和渠道",bar(date.wrap,channel.wrap,action("应用筛选",refresh,true)));
    const tools=bar(search.wrap,filter.wrap,queryButton,advanced);
    tools.classList.add("finance-order-search");
    if (conditions.length||state.search||state.filter!=="all") tools.append(action("清除筛选",()=>{
      search.value=date.value=channel.value=""; filter.value="all"; return refresh();
    }));
    const dataActions=bar();
    if(writable()) dataActions.append(action("Excel 导入",()=>intake()));
    if(allocating()) {
      const collectDate=control("归集日期",null,state.day || (month.value===thisMonth()?today():""),"date");
      dataActions.append(collectDate.wrap,action("归集电子单和专线单",async()=>{
        const day=collectDate.value;
        if(!day)throw new Error("请先指定归集日期。");
        if(!await window.boyiAsk(`归集 ${day} 的电子单和专线单？归集后请核对并分配账套。`))return;
        const result=await send("/finance/business/collect",{date:day});
        state.filter="unassigned"; state.day=day; state.search=state.channel=""; state.page=1;
        useBusinessMonth(day.slice(0,7));
        await showOrders();
        say("归集 "+result.created+" 票，待核实 "+result.conflicts.length+" 票 "+result.conflicts.join("、"));
      }));
    }
    const more=disclosure(writable()?"导入与导出":"导出",dataActions);
    more.classList.add("finance-order-exchange");
    tools.append(more);
    workspace.replaceChildren(tools);
    if(writable()&&!pending) {
      const intakeBar=capture.tools();
      if(accounting()) intakeBar.append(action("客户结算单",()=>ui.settlements.list()),action("待制证差额",()=>ui.postings.adjustments()));
      if(!excluded) intakeBar.append(action("全选筛选结果",()=>{
        for (const r of visible) selected.set(r.id,{id:r.id,revision:r.revision});
        for(const box of workspace.querySelectorAll(".finance-order-grid input[type=checkbox]")) {
          box.checked=true;box.closest("tr")?.classList.add("is-picked");
        }
        updateBatch();
      }));
      workspace.append(intakeBar);
    }
    const selected=new Map();
    const visible=rows;
    const total=(k,scope=visible)=>{
      const valid=scope.filter(r=>r[k]!=null);
      if (!valid.length) return "—";
      const value=valid.reduce((v,r)=>v+(r[k].startsWith("-")?-1n:1n)*api.units(r[k].replace(/^-/,"")),0n);
      const a=value<0n?-value:value;
      return money((value<0n?"-":"")+(a/10000n)+"."+(a%10000n).toString().padStart(4,"0"));
    };
    const totals=el("dl",null,"finance-order-totals");
    totals.setAttribute("aria-label","当前筛选结果汇总");
    const summary=(label,value,detail)=>{
      const group=el("div");
      group.append(el("dt",label),el("dd",value),el("dd",detail,"finance-order-detail"));
      totals.append(group);
    };
    const confirmed=visible.filter(r=>r.revenue!=null).length;
    const confirmedCosts=visible.filter(r=>r.total_cost!=null);
    const pendingCosts=visible.filter(r=>r.total_cost==null);
    const pendingFees=pendingCosts.some(r=>r.pickup_cost!=null&&api.units(r.pickup_cost.replace(/^-/,""))!==0n)
      ?" · 发货费 "+total("pickup_cost",pendingCosts)+" 未计入":"";
    const complete=visible.every(r=>r.margin!=null);
    summary("开单数量",visible.length+" 票","已确认发货 "+visible.filter(r=>r.dispatch_status==="confirmed").length+" 票 · 成本待确认 "+pendingCosts.length+" 票"+pendingFees);
    summary("已确认收入",total("revenue"),"收入已确认 "+confirmed+" 票 · 待补 "+(visible.length-confirmed)+" 票");
    summary("已确认总成本",total("total_cost"),confirmedCosts.length
      ?"运输 "+total("cost",confirmedCosts)+" · 发货 "+total("pickup_cost",confirmedCosts):"暂无已确认成本");
    summary("完整毛利",complete?total("margin"):"待计算","已核毛利 "+total("margin"));
    workspace.append(excluded?note("已排除 "+visible.length+" 票。保留处理记录，不计入有效开单。"):totals);
    const exportKind=control("导出当日或当月",{daily:"总开单表",channels:"渠道汇总",fees:"费用明细",issues:"异常清单"});
    dataActions.append(exportKind.wrap,action("导出 Excel",()=>download(exportKind.value)));
    const selectedCount=note("");
    const toolbar=bar(selectedCount);
    toolbar.classList.add("finance-order-batch");
    toolbar.hidden=true;
    function updateBatch() {
      toolbar.hidden=!selected.size;
      const picked=visible.filter(r=>selected.has(r.id));
      const amounts=picked.map(r=>r.revenue==null?null:api.units(r.revenue));
      const sum=amounts.some(v=>v==null)?null:amounts.reduce((a,b)=>a+b,0n);
      const amount=sum==null?"收入待核对":"收入 "+money(`${sum/10000n}.${String(sum%10000n).padStart(4,"0")}`);
      selectedCount.textContent=`已选 ${selected.size} 票 · ${amount}`;
    }
    if(allocating() && !excluded) {
      const target=control("分配到",Object.fromEntries(books.filter(x=>!x.archived&&(api.superAdmin||x.can_assign)).map(x=>[x.id,x.name])),book.id);
      toolbar.append(target.wrap,action("分配所选",async()=>{
        if(!selected.size||!target.value)throw new Error("请选择运单和目标账套。");
        const items=Array.from(selected.values()), dest=Number(target.value);
        if(!await window.boyiAsk(`将所选 ${items.length} 票分配到“${target.selectedOptions[0].text}”？请核对目标公司。`))return;
        await send("/finance/business/assignments",{target:dest,items});
        await showOrders();
      }));
    }
    if(!pending&&!excluded) review.batch(toolbar,()=>visible.filter(r=>selected.has(r.id)));
    if(accounting()&&!pending&&!excluded) toolbar.append(action("批量确认收入",()=>{
      const picked=visible.filter(r=>selected.has(r.id));
      if(!picked.length || picked.some(r=>r.revenue!=null)) throw new Error("请只选择待确认收入的运单。");
      const values=picked.map(r=>control(r.open_date+" · "+r.own_no+" 总运费",null,review.amountHint(r)));
      modal("逐票核实运费收入",values,"确认 "+picked.length+" 票收入",async()=>{
        const items=picked.map((r,i)=>({id:r.id,revision:r.revision,revenue:values[i].value}));
        await send("/finance/business/batch",{items});
        await showOrders();
      });
    }));
    toolbar.append(action("清空选择",()=>{
      selected.clear();updateBatch();
      workspace.querySelectorAll(".finance-order-grid tr.is-picked").forEach(tr=>{
        tr.querySelector("input").checked=false;tr.classList.remove("is-picked");
      });
    }));
    workspace.append(toolbar);
    paginate(workspace,visible,(host,list)=>{
      host.classList.add("finance-order-grid");
      const row=table(host,["选择","自有单号","客户","运费收入","总成本","毛利","状态","操作"]);
      for (const r of list) {
        const box=check(r.own_no); box.checked=selected.has(r.id);
        box.onchange=()=>{
          box.closest("tr").classList.toggle("is-picked",box.checked);
          if(box.checked) selected.set(r.id,{id:r.id,revision:r.revision});
          else selected.delete(r.id);
          updateBatch();
        };
        const ops=[action("原始资料",()=>modal(r.own_no,[
          note(`开单日 ${r.open_date} · 编号 ${r.id} · ${channels[r.channel]||"待确认"}`),
          note(`下游单号 ${r.downstream || "无"} · 客户 ${r.customer || "未填"}`),
          note(`原运输成本 ${num(r.cost)} · 接货等发货费用 ${num(r.pickup_cost)} · 总成本 ${num(r.total_cost)}`),
          note([r.carrier,r.provider_account,r.order_note,r.source_alert,r.exclude_reason].filter(Boolean).join(" · ")),
          ...(r.bound?[disclosure("已绑定平台单",el("pre",JSON.stringify(r.bound,null,2),"finance-raw-record"))]:[]),
          ...(r.entries||[]).map(e=>action((kinds[e.kind]||e.kind)+" · "+e.voucher_no,()=>api.openVoucher(e.voucher_id))),
          ...(r.deltas||[]).map(d=>d.voucher_id?action("差额 "+num(d.amount)+" · "+d.voucher_no,()=>api.openVoucher(d.voucher_id)):
            note("待入账差额 "+num(d.amount)+" · "+d.posting_date+" · "+d.reason)),
          ...(r.receipts||[]).map(t=>note(t.posting_date+" · "+(t.original_receipt?"退款":"收款")+" "+num(t.amount)+" · 登记 #"+t.registration_id)),
          disclosure("原始字段",el("pre",JSON.stringify(r.raw,null,2),"finance-raw-record"))
        ]))];
        if(!pending && ["admin","accountant","reader"].includes(book.role_code)) ops.push(action("修改记录",async()=>{
          const entries=await get("/finance/business/changes?id="+r.id);
          const content=modal(r.own_no+" · 修改前记录",[note(entries.length?"按修改时间倒序显示":"暂无修改记录。")]);
          if(!entries.length)return;
          const changes=table(content,["修改时间","人员编号","操作","原渠道","原收入","原成本"]);
          const labels={confirm:"确认收支",assign:"分配",link:"关联",refresh:"更新原单",merge_target:"合并来源",confirm_revenue:"确认收入",
            dispatch:"确认发货",edit:"修改与备注",bind:"匹配平台单",unbind:"解除绑定",exclude:"排除",remove:"删除误录",return:"退回修改",
            source_change:"原站变更",source_review:"核实变更",carrier:"承运往来",settlement:"对账结算"};
          for(const x of entries)changes(x.created_at,x.actor,labels[x.action]||x.action,channels[x.channel],num(x.revenue),num(x.cost));
        }));
        if(r.pickup_allocations?.length) ops.push(action("发货费用",()=>{
          const content=modal(r.own_no+" · 发货费用",[note("已计入本票总成本。")]);
          const line=table(content,["费用单号","趟次或业务编号","业务日","费用名称","分摊金额"]);
          for(const f of r.pickup_allocations) line(f.pickup_id,f.reference,f.business_date,f.fee_name,num(f.amount));
        }));
        if(!pending && !excluded) ops.push(...review.extraActions(r));
        if(accounting()&&!pending&&!excluded) {
          if(r.can_refresh)ops.push(action("更新原单",async()=>{
            if(!await window.boyiAsk("将重新读取原单并清除本票原复核结果，继续吗？")) return;
            await send("/finance/business/refresh",{id:r.id,revision:r.revision}); await showOrders();
          }));
          else {
            const verify=action("复核收支",()=>review.review(r,verify));
            ops.push(verify);
          }
        }
        for(const op of ops) op.dataset.orderAction=JSON.stringify([book.id,r.id,op.textContent]);
        const posting=Object.keys(r.posted).map(k=>kinds[k]).join("、");
        const missing=[r.revenue==null?"收入":"",r.cost==null?"成本":""].filter(Boolean);
        const openDelta=r.deltas?.some(d=>!d.voucher_id);
        const label=pending?"待分配":excluded?"已排除":r.issue || (openDelta?"差额待入账":
          r.dispatch_status==="pending"?"待核对":r.needs_charge_review?"待对扣款":
          r.settlement_type==="monthly" && !r.statement_id?"月结待对账":missing.length?"待补"+missing.join("、"):posting?posting+"已入账":"待入账");
        const status=el("span",label,"finance-badge");
        status.dataset.state=r.issue?"attention":posting&&!missing.length?"posted":"pending";
        const main=ops.find(op=>["更新原单","复核收支"].includes(op.textContent))||ops.find(op=>op.textContent==="修改与备注")||ops[0];
        const other=ops.filter(op=>op!==main);
        const more=action("更多",()=>modal(r.own_no+" · 业务操作",other.map(op=>{
          const button=action(op.textContent,()=>{
            button.closest("dialog").close();
            op.click();
          });
          return button;
        })));
        const number=pair(r.own_no,[r.open_date,review.sources[r.origin],"#"+r.id].filter(Boolean).join(" · "));
        const customer=pair(r.customer,[review.terms[r.settlement_type],r.carrier||channels[r.channel],
          r.provider_account,r.downstream!==r.own_no?r.downstream:"",r.order_note].filter(Boolean).join(" · "));
        const cost=pair(r.total_cost==null?"待计算":num(r.total_cost),[r.cost_mode==="accrual"?"核定成本":"",
          r.pickup_cost!=null?"运输 "+num(r.cost)+" · 发货 "+num(r.pickup_cost):""].filter(Boolean).join(" · "));
        const due=r.refund_due!=null && api.units(r.refund_due)>0n?"待退 "+num(r.refund_due):
          r.outstanding!=null?"未收 "+num(r.outstanding):"";
        const income=pair(r.revenue==null?"待确认":num(r.revenue),[
          r.quoted_price!=null?"暂定 "+num(r.quoted_price):"",due].filter(Boolean).join(" · "));
        const right=el("span",null,"fo-state");right.append(status);
        const extra=excluded?r.exclude_reason:posting?posting+"已入账":r.dispatch_status==="confirmed"?"已确认发货":"";
        if (extra && extra!==label) right.append(el("small",extra));
        const actions=[main];
        if(!pending) actions.push(review.shortcut(r));
        if(other.length) actions.push(more);
        row(box,number,customer,income,cost,r.margin==null?"待计算":num(r.margin),right,actions);
        if(excluded || !writable()) {
          box.disabled=true; box.closest("label").hidden=true; host.classList.add("finance-no-pick");
        }
        box.closest("tr").classList.toggle("is-picked",box.checked);
      }
    });
  }
  let cashGeneration=0, cashFilter="all";
  async function showCash() {
    const host=$("[data-book-register]"), date=$("[data-cash-start]").value, end=$("[data-cash-end]").value;
    const account=$("[data-cash-account]").value, stamp=++cashGeneration;
    const rows=await get("/finance/cash-registrations?"+new URLSearchParams({month:date.slice(0,7),start:date,end}));
    if(stamp!==cashGeneration || account!==$("[data-cash-account]").value ||
        date!==$("[data-cash-start]").value || end!==$("[data-cash-end]").value) return;
    const visible=rows.filter(r=>(r.account_code===account || r.transfer_account===account) && r.posting_date>=date && r.posting_date<=end);
    // 转入方按相反方向列示。打开原登记时仍使用原账户和原方向。
    const incoming=r=>(r.direction==="in")===(r.account_code===account);
    const filter=control("登记状态",{all:"全部登记",pending:"待复核",posted:"已入账",returned:"已退回"},cashFilter);
    const view=el("div",null,"finance-register-list");
    const render=()=>{
      cashFilter=filter.value;
      view.replaceChildren();
      const selected=visible.filter(v=>cashFilter==="all"||cashFilter===v.status);
      if(!selected.length) { view.append(note(cashFilter==="all"?"所选账户和日期内暂无登记。":"该状态下没有登记。")); return; }
      const row=table(view,["日期","摘要","收入","支出","运单号","状态","操作"]);
      for (const r of selected) {
        const ops=[api.scanButton("cash",{id:r.id,revision:r.revision,label:r.posting_date+" · "+r.summary})];
        if(r.attachment) ops.push(action("查看凭据",()=>{
          const image=el("img"); image.alt="收付款凭据"; image.src=r.attachment; image.style.maxWidth="100%"; modal("收付款凭据",[image]);
        }));
        if(r.voucher_id && book.role_code!=="cashier") ops.push(action("关联凭证",()=>api.openVoucher(r.voucher_id)));
        if(!r.voucher_id && writable() && ["cashier","admin"].includes(book.role_code) && !r.statement_id && !(api.units(r.allocated)>0n))
          ops.push(action(r.returned?"修正并重提":"修改",()=>api.editRegistration(r)));
        if(accounting() && r.status==="pending" && !(api.units(r.allocated)>0n)) ops.push(action("退回",()=>{
          const reason=control("退回原因");
          modal("退回修改",[note(`${r.posting_date} · ${r.summary} · ${exactMoney(r.amount)} 元`),reason],"退回",async()=>{
            if(!reason.value.trim()) throw new Error("请说明退回原因。");
            await send("/finance/cash-registrations",{id:r.id,revision:r.revision,reason:reason.value}); await showCash();
          });
        }));
        row(r.posting_date,r.summary,incoming(r)?exactMoney(r.amount):"—",!incoming(r)?exactMoney(r.amount):"—",
          r.waybill_no||"—",r.returned?"已退回 · "+r.returned:(r.voucher_id?"已入账":"待复核"),ops);
      }
    };
    const pending=visible.filter(x=>x.status==="pending");
    const delta=pending.reduce((sum,r)=>{
      const amount=api.units(r.amount);
      if (amount===null || !["in","out"].includes(r.direction)) throw new Error("登记金额或收支方向异常，请核对原登记。");
      return sum+(incoming(r)?amount:-amount);
    },0n);
    const scaled=v=>{ const a=v<0n?-v:v; return exactMoney((v<0n?"-":"")+(a/10000n)+"."+(a%10000n).toString().padStart(4,"0")); };
    const gl=host.dataset.closing;
    const amount=api.units(gl?.replace(/^-/,""));
    const ending=amount===null?null:(gl.startsWith("-")?-1n:1n)*amount;
    const meta=note(`待复核 ${pending.length} 笔 · 未入账净额 ${scaled(delta)} · 登记余额 ${ending===null?"待核对":scaled(ending+delta)}`);
    const actions=bar(filter.wrap,meta);
    if (["admin","accountant","cashier"].includes(book.role_code)) actions.append(action("客户结算单",()=>ui.settlements.list()));
    host.replaceChildren(actions,view);
    filter.onchange=render;
    render();
  }
  api.showCash=showCash;
  const driverKinds={delivery:"派件结算",delivery_clear:"派费核销",adjustment:"司机补差",pickup:"接货付款",
    pickup_cost:"接货转成本",delivery_income:"派件收入"};
  Object.assign(kinds,driverKinds);
  const driverQuery={driver:"",number:"",day:"",key:params.get("source_id")||"",payment:params.get("driver_payment")||"delivery"};
  if(params.has("driver_payment")) state.kind="payments";
  if(params.get("driver_view")==="profit") state.kind="profit";
  async function paymentList(host,n,toolbar){
    const kind=driverQuery.payment;
    const type=control("单据类型",{delivery:"派件结算",adjustment:"司机补差"},kind);
    const id=control("单据编号",null,driverQuery.key,"search");
    const query=new URLSearchParams({kind,id:driverQuery.key});
    const {rows,funds}=await get("/finance/driver-payments?"+query);
    if(n!==epoch)return;
    const refresh=()=>{driverQuery.payment=type.value;driverQuery.key=id.value.trim();state.page=1;return importPage();};
    host.replaceChildren(toolbar,bar(type.wrap,id.wrap,action("查询",refresh,true),
      action("全部待付",()=>{id.value="";return refresh();})),note("仅登记已实际付出的款项，不发起转账。历史已付单可补录付款信息。接货请在“接货及发货费用”登记付款。"));
    function pay(row){
      const day=control("实际付款日",null,today(),"date");
      const fund=control("资金账户",{"":"请选择",...Object.fromEntries(funds.map(x=>[x.account_code,x.display_name+" · "+x.account_code]))});
      const reference=control("流水号或现金凭单编号");
      reference.maxLength=128;
      const proof=control("付款凭据（可选）",null,null,"file");
      proof.accept="image/jpeg,image/png";
      const label=row.status==="paid"?"补录付款信息":"登记实际付款";
      const confirmText=book.company+" · "+row.driver_name+" · "+kinds[kind]+" #"+row.id+" · 一次付清 "+exactMoney(row.amount)+" 元";
      modal(label,[note(confirmText),day,fund,reference,proof],"确认登记",async()=>{
        if(!day.value || !fund.value || !reference.value.trim())throw new Error("请填写实际付款日期、资金账户和流水号。");
        const file=proof.files[0];
        if(file && (file.size>290*1024 || !["image/png","image/jpeg"].includes(file.type)))throw new Error("请上传 290 KB 以内的 PNG 或 JPG 凭据。");
        const attachment=file?await new Promise((resolve,reject)=>{
          const reader=new FileReader();reader.onload=()=>resolve(reader.result);reader.onerror=()=>reject(new Error("凭据读取失败。"));reader.readAsDataURL(file);
        }):null;
        await send("/finance/driver-payments",{kind,id:row.id,revision:row.revision,payment_date:day.value,
          amount:row.amount,account_code:fund.value,reference:reference.value.trim(),attachment});
        say("已登记 "+row.driver_name+" 的付款。请按实际付款月导入凭证，已计提派费请使用派费核销。");
        driverQuery.key="";
        await importPage();
      });
    }
    if(!rows.length){host.append(note("无待付款单据，请核对编号、公司或已付记录。"));return;}
    paginate(host,rows,(box,page)=>{
      const add=table(box,["单据编号","司机","业务日期","应付金额","状态","操作"]);
      for(const row of page)add(row.id,row.driver_name,row.business_date,exactMoney(row.amount),
        row.status==="paid"?"已付，日期待核":"待付款",action(row.status==="paid"?"补录信息":"登记付款",()=>pay(row)));
    });
  }
  async function profitPage(host,n,toolbar){
    const number=control("运单号",null,driverQuery.number,"search"), driver=control("司机姓名",null,driverQuery.driver,"search");
    const day=control("计费日",null,driverQuery.day,"date");
    const query=new URLSearchParams({month:month.value,number:driverQuery.number,driver:driverQuery.driver,day:driverQuery.day});
    const {rows,totals:t}=await get("/finance/delivery-profit?"+query);
    if(n!==epoch)return;
    const search=()=>{driverQuery.number=number.value.trim();driverQuery.driver=driver.value.trim();driverQuery.day=day.value;state.page=1;return importPage();};
    const details=row=>{
      const wrap=el("div",null,"finance-income-lines");
      if(row.issue)wrap.append(note(row.issue+"。下列平台明细为已保存记录，请核对后再使用。"));
      const line=table(wrap,["融辉结算时间","流水号","费用名称","金额","计入收入","凭证"]);
      const voucher=id=>id?action("查看 #"+id,()=>api.openVoucher(id)):"未入账";
      for(const d of row.details) line(d.balance_date.replace("T"," "),d.balance_order,d.balance_type,exactMoney(d.amount),d.included?"是":"否",d.included?voucher(d.voucher_id):"—");
      const cost=table(wrap,["司机费用","应付","结算单","实际付款日","凭证"]);
      cost("派送费",exactMoney(row.delivery_fee),row.settlement_id,row.payment_date,voucher(row.cost_voucher));
      cost("增值费",exactMoney(row.value_added_total),"同单","—","—");
      cost("其他增值费",exactMoney(row.extra_fee),"同单","—","—");
      for(const extra of row.adjustments) cost(extra.fee_name,exactMoney(extra.amount),"补差 #"+extra.id,extra.payment_date,voucher(extra.voucher_id));
      wrap.append(note("资金账户 "+(row.account_code||"待核")+" · 付款流水 "+(row.reference||"待核")));
      modal(row.tracking_number+" · 收支明细",[wrap]);
    };
    const sync=async list=>{
      const codes=list.map(r=>r.tracking_number);
      let checked=0,issues=0;
      try {
        for(let i=0;i<codes.length;i+=200){
          if(epoch!==n)return;
          const result=await send("/finance/delivery-bills/income-sync",{codes:codes.slice(i,i+200)});
          checked+=result.checked;issues+=result.issues.length;
          say("已核对 "+checked+" / "+codes.length+" 票，待核 "+issues+" 票");
        }
      } catch(error) {
        if(n===epoch)host.replaceChildren(toolbar,note("本次同步未完成，已核对 "+checked+" 票。"+error.message),
          action("重新读取已保存记录",importPage));
        return;
      }
      if(n===epoch)await importPage();
    };
    host.replaceChildren(toolbar,bar(number.wrap,driver.wrap,day.wrap,action("查询",search,true)));
    host.append(note("按计费月份查看整票累计收入和成本，含跨月补结。总账按各笔实际入账日归期。"));
    if(!rows.length){host.append(note("该期间没有匹配的派件。"));return;}
    host.append(bar(action("同步筛选结果的融辉实结",()=>sync(rows)),
      note(t.ready?"已核算 "+t.ready+" / "+t.count+" 票 · 收入 "+exactMoney(t.income)+" 元 · 司机成本 "+exactMoney(t.cost)+" 元 · 毛利 "+exactMoney(t.profit)+" 元":
        "已核算 0 / "+t.count+" 票 · 收入、司机成本及毛利待核算")));
    paginate(host,rows,(box,page)=>{
      const add=table(box,["计费日","运单号","司机","平台收入","司机成本","派件毛利","状态","操作"]);
      for(const row of page)add(row.arrival_date,row.tracking_number,row.driver_name,exactMoney(row.income),exactMoney(row.cost),
        row.profit==null?"待核算":exactMoney(row.profit),row.issue||(row.payment_date?"已付款":row.settlement_id?"已结算":"已确认"),
        [action("明细",()=>details(row)),action("同步",()=>sync([row]))]);
    });
  }
  let importEdits = false, importBusy = false;
  api.trackEdits(() => importEdits || importBusy);
  async function discardImport() {
    if (importBusy) throw new Error("当前凭证正在记账，请等待结果。");
    if (importEdits && !await window.boyiAsk("将清除本次所选业务与凭证预览，已确认的凭证保留。继续吗？")) return false;
    importEdits=false;
    return true;
  }
  async function importPage() {
    const n=++epoch, kind=state.kind, host=$("[data-panel=imports]");
    const toolbar=bar();
    toolbar.classList.add("finance-source-switch");
    const selectKind=async key=>{
      if (!await discardImport()) return;
      state.kind=key;state.search="";state.page=1;
      return importPage();
    };
    const driverOptions=Object.entries(driverKinds).filter(([key])=>allocating() || key.startsWith("pickup"));
    const driverKind=Object.hasOwn(driverKinds,kind);
    const driverNav=driverKind||kind==="payments"||kind==="profit";
    const categories=Object.fromEntries(Object.entries(kinds).filter(([key])=>!Object.hasOwn(driverKinds,key)));
    categories.driver="司机收付与毛利";
    const kindPicker=control("业务来源",categories,driverNav?"driver":kind);
    kindPicker.onchange=()=>{
      const chosen=kindPicker.value;
      kindPicker.value=driverNav?"driver":kind;
      selectKind(chosen==="driver"?(allocating()?"payments":"pickup"):chosen).catch(error=>say(error.message));
    };
    toolbar.append(kindPicker.wrap);
    const transport=kind==="revenue" || kind==="cost";
    if (accounting() && transport) toolbar.append(action("待制证差额",()=>ui.postings.adjustments()));
    if(driverNav){
      if(!allocating() && !kind.startsWith("pickup")){host.replaceChildren(toolbar,note("请选择有业务分配权限的账套。"));return;}
      const links=bar();
      links.classList.add("finance-driver-actions");
      if(allocating())links.append(action("登记付款",()=>selectKind("payments"),kind==="payments"),
        action("派件毛利",()=>selectKind("profit"),kind==="profit"));
      const source=control("待制证来源",{"":"请选择",...Object.fromEntries(driverOptions)},driverKind?kind:"");
      source.onchange=()=>{
        const value=source.value;
        source.value=driverKind?kind:"";
        if(value) selectKind(value).catch(error=>say(error.message));
      };
      links.append(source.wrap);
      toolbar.append(links);
    }
    host.replaceChildren(toolbar,note("正在读取业务…"));
    if (kind === "xinxiang") {
      const active = () => n === epoch && root.isConnected && state.kind === kind;
      try {
        await api.showXinxiang(ui, host, toolbar, {active, paginate, discardImport,
          edit:value => { importEdits = value; }, busy:value => { importBusy = value; }});
      } catch (error) {
        if (active()) host.replaceChildren(toolbar, note(error.message), action("重新读取", importPage));
      }
      return;
    }
    if(kind==="payments"||kind==="profit"){
      try {await (kind==="payments"?paymentList:profitPage)(host,n,toolbar);}
      catch(error){if(n===epoch)host.replaceChildren(toolbar,note(error.message),action("重试",importPage));}
      return;
    }
    const endpoint=kind==="history"?"imports/history":kind==="cash"?"cash-registrations":driverKind?"imports/driver":kind==="platform"?"imports/platform":"business/orders";
    let data;
    try {
      data=await get("/finance/"+endpoint+"?month="+month.value+(driverKind?"&kind="+kind:""));
      if (!Array.isArray(data)) throw new Error("业务清单格式异常，请重试。");
    } catch (error) {
      if (n===epoch) host.replaceChildren(toolbar,note(error.message),action("重新读取",importPage));
      return;
    }
    if(n!==epoch) return;
    host.replaceChildren(toolbar);
    if(kind==="history"){
      paginate(host,data,(div,rows)=>{
        const row=table(div,["日期","来源","来源编号","金额","分录起始行","凭证","状态"]);
        for(const r of rows) {
          const source=r.xinxiang_id?action("结账单 #"+r.xinxiang_id,()=>{
            state.xinxiangId=String(r.xinxiang_id);
            useBusinessMonth(r.xinxiang_end.slice(0,7));
            return selectKind("xinxiang");
          }):r.source_id;
          row(r.posting_date,kinds[r.kind]||({revenue_delta:"收入差额",cost_delta:"成本差额"})[r.kind],source,
            num(r.amount),r.line_no,action(r.voucher_no,()=>api.openVoucher(r.id)),
            !r.active?"已冲销":r.reviewed_at?"已审核":"待审核");
        }
      });
      return;
    }
    const records=data.filter(r=>{
      if(kind==="cash") return r.status==="pending"&&(!state.search||[r.summary,r.waybill_no,r.counterparty_name].some(v=>v?.includes(state.search)));
      if(driverKind) return !state.search||[r.own_no,r.customer,r.reference,r.label].some(x=>x?.includes(state.search));
      if(kind==="platform") return !state.search || [r.own_no,r.line_key,r.label].some(v=>v.includes(state.search));
      if(state.search&&![r.own_no,r.customer,r.downstream].some(v=>v?.includes(state.search))) return false;
      return ui.postings.eligible(r,kind);
    });
    const filter=control("来源单号或摘要",null,state.search,"search");
    filter.wrap.classList.add("finance-field--search");
    filter.placeholder="单号、摘要或客户";
    const submitSearch=action("查询",async()=>{
      if(!await discardImport())return;
      state.search=filter.value.trim();state.page=1;await importPage();
    });
    filter.onkeydown=event=>{if(event.key==="Enter"&&!event.isComposing){event.preventDefault();submitSearch.click();}};
    toolbar.append(filter.wrap,submitSearch);
    if(state.search)toolbar.append(action("清除",()=>{filter.value="";submitSearch.click();}));
    toolbar.append(note("可选 "+records.length+" 笔"));
    if(!records.length){
      host.append(note("该期间没有符合条件的待导入业务。"));
      if(kind==="revenue"||kind==="cost") host.append(action("前往开单确认",()=>api.leaveFor("/modules/finance/orders?"+new URLSearchParams({book_id:book.id,period:month.value,day:state.day,number:state.search}),"前往开单确认")));
      return;
    }
    if(kind==="platform")host.append(note("只列本期已计提应付、未结算的费用。选择应付及资金科目，退款时自动互换借贷方向。"));
    if(driverKind)host.append(note({
      delivery:"已付款按实际付款日入账，贷方自动使用付款账户。未付款仅允许计提应付，付款后请使用派费核销。",
      delivery_clear:"自动沿用原应付科目、往来单位和实际付款账户，核销时不再增加成本。",
      delivery_income:"按融辉结算日逐笔入账。选择收款或应收科目和收入科目，负数折让自动反向。",
      adjustment:"按实际付款日导入，贷方自动使用付款账户。",
      pickup:"已分摊按发货单计入成本，未分摊请先选暂挂科目。贷方自动使用付款账户。",
      pickup_cost:"沿用原暂挂科目，借方按分摊金额列入各发货单成本。"
    }[kind]));
    const chosen=new Map(), preview=el("div",null,"finance-import-preview"), controls=bar();
    let generation=0;
    const invalid=()=>{++generation;preview.replaceChildren();};
    controls.classList.add("finance-import-options");
    controls.hidden=true;
    const merge=control("生成方式",{"0":"逐笔生成","1":"同日同类合并"});
    const options={};
    if(kind!=="cash"&&!transport&&accounting()) {
      const [accounts,parties,projects]=await Promise.all([api.loadAccounts(),api.loadParties(),api.loadProjects()]);
      if(n!==epoch) return;
      const choices=Object.fromEntries(accounts.filter(x=>x.is_active&&!x.is_group).map(x=>[x.code,api.accountLabel(x)]));
      options.debit=control("借方科目",{"":"请选择",...choices},kind==="revenue"?"112203":kind==="platform"?"220201":"540101");
      options.credit=control("贷方科目",{"":"请选择",...choices},kind==="revenue"?"500101":kind==="platform"?"":"220202");
      options.party_id=control("往来单位",{"":"请选择",...Object.fromEntries(parties.filter(x=>x.is_active).map(x=>[x.id,x.name]))},"");
      options.project_id=control("项目",{"":"未指定",...Object.fromEntries(projects.filter(x=>x.is_active).map(x=>[x.id,x.name]))},"");
      options.site_code=control("网点"); options.business_line=control("业务线");
      if(driverKind)options.debit.value="";
      if(kind==="delivery_income")options.credit.value="500101";
      if(["adjustment","pickup","delivery_clear","pickup_cost"].includes(kind))options.credit.wrap.hidden=true;
      if(kind==="delivery_clear")options.debit.wrap.hidden=true;
      const extra=disclosure("辅助信息",bar(options.project_id.wrap,options.site_code.wrap,options.business_line.wrap));
      controls.append(options.debit.wrap,options.credit.wrap,options.party_id.wrap,extra);
    }
    const selectedCount=note("");
    const update=()=>{
      invalid();
      controls.hidden=!chosen.size || !accounting();
      importEdits=Boolean(chosen.size);
      let sum=0n;
      for (const r of chosen.values()) {
        const value=api.units(r.amount??r.payable_total??r[kind]??r.cost);
        if(value===null){ selectedCount.textContent="所选业务金额待核对";return; }
        const negative=(kind==="platform"&&!r.refund)||(kind==="delivery_income"&&r.signed_amount?.startsWith("-"));
        sum+=negative?-value:value;
      }
      const a=sum<0n?-sum:sum;
      selectedCount.textContent="已选 "+chosen.size+" 笔 · 合计 "+exactMoney((sum<0n?"-":"")+(a/10000n)+"."+(a%10000n).toString().padStart(4,"0"));
    };
    controls.prepend(selectedCount);
    if(!transport) controls.append(merge.wrap);
    controls.onchange=controls.oninput=update;
    filter.oninput=invalid;
    host.append(controls,preview);
    paginate(host,records,(wrap,rows)=>{
      wrap.classList.add("finance-import-grid");
      if(!accounting())wrap.classList.add("finance-no-pick");
      const add=table(wrap,["选择","业务日期","来源编号","单号或摘要","金额","往来单位","凭据"]);
      for(const r of rows) {
        const box=check("选择 "+r.id); box.checked=chosen.has(r.id); box.dataset.importId=r.id;
        box.disabled=!accounting() || r.committed;
        box.onchange=()=>{
          if(box.checked)chosen.set(r.id,r);else chosen.delete(r.id);
          box.closest("tr").classList.toggle("is-picked",box.checked);
          update();
        };
        const proof=transport?review.shortcut(r):r.attachment?action("核对凭据",()=>{const img=el("img");img.alt="收付款凭据";img.src=r.attachment;img.style.maxWidth="100%";modal("收付款凭据",[img]);}):"—";
        add(box,r.posting_date||r.open_date||r.arrival_to,r.id,kind==="platform"?[r.own_no,r.line_key,r.label,r.refund?"退款":"扣款","应付 "+r.payable].join(" · "):driverKind?[r.own_no,r.label,r.status==="settled"?"计提应付":"",r.waiting?"待分摊暂挂":"",r.account_code,r.reference,r.proof_ref].filter(Boolean).join(" · "):r.own_no||r.summary||"派件结算",(driverKind?exactMoney:num)(r.signed_amount??r.amount??r.payable_total??r[kind]??r.cost),r.customer||r.counterparty_name,proof);
      }
    });
    if(accounting() && transport) {
      controls.append(action("预览凭证",async()=>{
        if (state.search!==filter.value.trim()) throw new Error("搜索条件已变化，请先查询再选择。");
        await ui.postings.orders([...chosen.values()],kind,()=>{importEdits=false;return importPage();});
      },true));
      return;
    }
    if(accounting()) controls.append(action("预览凭证",async()=>{
      const items=Array.from(chosen.values(),r=>{
        const item={id:r.id,revision:r.revision};
        for(const [k,input] of Object.entries(options)) if(input.value) item[k]=k.endsWith("_id")?Number(input.value):input.value;
        if(driverKind && r.account_code)item.credit=r.account_code;
        if(kind==="delivery_clear")item.debit=r.payable;
        if(kind==="pickup_cost")item.credit=r.suspense;
        if((kind==="delivery_clear"||kind==="pickup_cost")&&r.party_id)item.party_id=r.party_id;
        return item;
      });
      if(!items.length) throw new Error("请选择需要导入的业务。");
      const merged=merge.value==="1";
      if (state.search!==filter.value.trim()) throw new Error("搜索条件已变化，请先查询再选择业务。");
      invalid();
      const current=generation;
      const parts=await send("/finance/imports/preview",{kind,items,merge:merged});
      if(n!==epoch || current!==generation)return;
      if(!Array.isArray(parts)||!parts.length)throw new Error("没有可确认的预览，请重新选择业务。");
      let saved=0;
      const draw=()=>{
        if(n!==epoch||current!==generation)return;
        preview.replaceChildren();
        if(!parts.length) {api.invalidateReports("/finance/vouchers");say("已记账 "+saved+" 张凭证，等待审核。");return importPage();}
        const p=parts[0], v=p.voucher;
        const header=el("strong",book.company+" · "+p.day+" · "+v.summary+" · 剩余 "+parts.length+" 张");
        preview.append(header);
        const add=table(preview,["序号","科目","摘要","运单","借方","贷方"]);
        for(const line of v.lines) add(line.line_no,line.account_code,line.summary,line.waybill_no,exactMoney(line.debit),exactMoney(line.credit));
        preview.append(action("确认本张记账",async()=>{
          if (n!==epoch || current!==generation || importBusy) return;
          importBusy=true;
          host.inert=true;
          try {
            await send("/finance/imports/commit",{kind,items:p.items,merge:merged,digest:p.digest});
            for(const item of p.items) {
              const record=chosen.get(item.id);
              if(record) record.committed=true;
              chosen.delete(item.id);
              const box=host.querySelector(`[data-import-id="${item.id}"]`);
              if(box){box.checked=false;box.disabled=true;box.closest("tr").classList.remove("is-picked");}
            }
            importEdits=Boolean(chosen.size);
            parts.shift(); saved++; api.invalidateReports("/finance/vouchers");
            await draw();
          } catch(error) {
            invalid();
            preview.append(note(`已确认 ${saved} 张。${error.message} 请核对导入记录后重新预览。`),
              action("查看导入记录",()=>selectKind("history")));
          } finally {importBusy=false;host.inert=false;}
        },true),action("返回修改",()=>{invalid();update();}));
        header.tabIndex=-1;
        requestAnimationFrame(()=>{
          if(n!==epoch || current!==generation || !header.isConnected) return;
          header.focus({preventScroll:true});
          const target=preview.offsetHeight>innerHeight-160?header:preview;
          target.scrollIntoView({block:"center",inline:"nearest"});
        });
      };
      if(n===epoch) await draw();
    },true));
  }
  loaders.imports=importPage;
  api.installPickups?.({el,bar,note,action,control,check,table,modal,accounting,month,rawFetch});
  function choose(key) {
    const tab=tabs.find(t=>t.dataset.tab===key);
    if(tab) activate(tab);
  }
  let returnPanel = "vouchers";
  api.showGroup=key=>{

    const outside=Object.entries(external).find(([,items])=>items.includes(key));
    if(outside && outside[0]!==area) {
      api.leaveFor("/modules/finance/"+outside[0]+"?book_id="+book.id+"&period="+month.value+"#"+key, "离开当前页面"); return false;
    }
    const name=Object.keys(sections).find(k=>sections[k].includes(key));
    if(name && area!=="ledger"){
      api.leaveFor("/modules/finance?book_id="+book.id+"&period="+month.value+"#"+key, "查看账簿");return false;
    }
    const visible=outside?outside[1]:sections[name]||[];
    const bar=root.querySelector(".finance-tabs");
    bar.hidden=visible.length<=1;
    for (const t of tabs) {
      t.hidden=!visible.includes(t.dataset.tab);
      t.style.order=String(visible.indexOf(t.dataset.tab));
    }
    for (const item of groups.children) {
      item.setAttribute("aria-pressed", String(item.textContent === name));
      item.className = item.textContent === name ? "primary-btn" : "ghost-btn";
    }
    const inSettings = name === "账套设置";
    if (name && !inSettings) returnPanel = key;
    const settings = $("[data-book-settings]");
    settings.setAttribute("aria-expanded", String(inSettings));
    settings.textContent = inSettings ? "收起账套设置" : "账套设置";
    api.lastPanel = key;
    if (key === "vouchers") $("[data-source-return]").hidden = true;
    if (!main.hidden && book && initial.pathname === location.pathname) {
      const url = new URL(location.href);
      if (url.hash || key !== (external[area]?.[0] || "vouchers")) url.hash = key;
      history.replaceState(history.state, "", url);
      if (initial.searchParams.has("book_id")) window.ConsoleUI?.updatePageQuery?.("book_id", String(book.id));
    }
    return true;
  };
  async function boot() {
    const titles={books:"账套管理",orders:"开单确认",cashier:"出纳日记账",funds:"资金对账",payroll:"工资管理",assets:"固定资产","best-bills":"百世对账单",ledger:"财务账簿"};
    const heading=main.querySelector("h1");
    if(heading && titles[area]) heading.textContent=titles[area];
    root.querySelectorAll("[data-panel]").forEach(p=>p.hidden=true);
    groups.replaceChildren();
    $("[data-book-toolbar]").hidden=area==="books";
    books=await get("/finance/books");
    if(area==="books") {manage();return;}
    if(!books.length) {
      $("[data-book-toolbar]").hidden=true;
      workspace.hidden=false;workspace.replaceChildren(note("当前账号没有可用账套，请联系管理员分配权限。"));return;
    }
    const explicitId = params.get("book_id");
    const remembered = sessionStorage.getItem("finance.currentBook");
    const candidate = books.find(item => String(item.id) === (explicitId || remembered));
    book = candidate || (!explicitId && books.length === 1 ? books[0] : null);
    bookSelect.replaceChildren(...books.map(b => new Option(b.name + (b.archived ? "（已归档）" : ""), b.id)));
    const settings = $("[data-book-settings]");
    const periodField = month.closest("label");
    const currentPeriod=()=>area==="payroll"?$("[data-payroll-month]").value:activePeriod;
    periodField.hidden = !book || area === "payroll";
    settings.hidden = true;
    bookSelect.onchange = async () => {
      const value = bookSelect.value;
      bookSelect.value = book?.id || "";
      if (!value || value === String(book?.id)) return;
      const url = new URL(initial.pathname, initial);
      if (period || currentPeriod() !== thisMonth()) url.searchParams.set("period", currentPeriod());
      url.searchParams.set("book_id", value);
      if (api.lastPanel && api.lastPanel !== (external[area]?.[0] || "vouchers")) url.hash = api.lastPanel;
      else if (!book && initial.hash) url.hash = initial.hash;
      if (await api.leaveFor(url.href, "切换账套")) bookSelect.value = value;
    };
    if (!book) {
      bookSelect.prepend(new Option("请选择公司账套", ""));
      bookSelect.value = "";
      workspace.hidden = false;
      workspace.replaceChildren(note(explicitId ? "该账套不存在或您没有访问权限，请在上方选择可用账套。" : "请在上方选择本次工作的公司账套。"));
      return;
    }
    api.applyBook(book);
    sessionStorage.setItem("finance.currentBook",String(book.id));
    bookSelect.value = book.id;
    const role = book.role_code;
    const message = book.archived ? "已归档，仅可查阅" : book.last_closed ? "已结账至 "+book.last_closed : book.start_month ? "启用月 "+book.start_month : "总账未启用";
    $("[data-book-state]").textContent = (roles[role] || "管理员") + " · " + message;
    const pages = {clerk:["orders"],cashier:["cashier","funds"]};
    if ((pages[role] && !pages[role].includes(area)) || (["payroll","assets"].includes(area) && role === "reader" && !book.can_payroll)) {
      workspace.hidden = true;
      periodField.hidden = true;
      workspace.replaceChildren(note("当前账套没有该岗位权限。"), action("进入我的岗位", () => openBook(book)));
      workspace.hidden = false;
      return;
    }
    settings.hidden = !["admin","accountant","reader"].includes(role) || area !== "ledger";
    settings.onclick = () => choose(sections["账套设置"].includes(api.lastPanel) ? returnPanel : "settings");
    setPeriod();
    month.onchange = async () => {
      const value = month.value;
      month.value = activePeriod;
      month.dispatchEvent(new Event("boyi:sync"));
      if (!validMonth(value) || value === activePeriod) return;
      const url = new URL(location.href);
      url.searchParams.set("book_id", book.id);
      url.searchParams.set("period", value);
      for (const key of ["day","number","source","source_id","driver_payment","from","xinxiang_id"]) url.searchParams.delete(key);
      if (state.kind === "xinxiang" && api.lastPanel === "imports") url.searchParams.set("kind", "xinxiang");
      else url.searchParams.delete("kind");
      url.hash = api.lastPanel || "";
      await api.leaveFor(url.href, "切换会计期间");
    };
    if (params.get("from") === "vouchers" && (params.has("source") || area === "orders")) {
      const back = $("[data-source-return]");
      const referrer = document.referrer ? new URL(document.referrer) : null;
      const cameFromLedger = history.length > 1 && referrer?.origin === location.origin && referrer.pathname === "/modules/finance";
      back.hidden = false;
      back.onclick = () => api.leaveFor(cameFromLedger ? null :
        `/modules/finance?book_id=${book.id}&period=${activePeriod}#vouchers`, "返回凭证列表");
    }
    if(area==="orders") {
      if (Object.hasOwn(channels,params.get("channel"))) state.channel=params.get("channel");
      if (params.get("status")==="unassigned" && allocating()) state.filter="unassigned";
      if (params.get("from")==="periods") {
        const back=$("[data-period-return]");
        back.hidden=false;
        back.onclick=()=>api.leaveFor(`/modules/finance?book_id=${book.id}&period=${activePeriod}&recheck=1#periods`,"复查结账");
      }
      await showOrders();return;
    }
    if(area==="best-bills") {
      if(!allocating()) {
        workspace.hidden=false;
        workspace.replaceChildren(note("归集百世明细需要业务分配权限。"),
          action("查看百世开单",()=>api.leaveFor("/modules/finance/orders?"+new URLSearchParams({book_id:book.id,period:month.value,channel:"best"}),"查看百世开单")));
        return;
      }
      intake(true);return;
    }
    if(area==="ledger") for(const [name,items] of Object.entries(sections)) {
      if(name!=="账套设置") groups.append(action(name,()=>choose(items[0])));
    }
    const target=initial.hash.slice(1);
    if(params.has("source") && external[area]?.includes(target)) {
      const voucher=target==="cash"?await get("/finance/vouchers/"+encodeURIComponent(params.get("source"))):
        {period_month:month.value,ref_id:params.get("source")};
      await api.focusVoucherSource(voucher,target);
      return;
    }
    if(target==="waybills") {location.replace(`/modules/finance/orders?book_id=${book.id}&period=${month.value}`);return;}
    if(area==="cashier" && (!writable() || role==="accountant")) $("[data-cash-new]")?.setAttribute("hidden","");
    choose(tabs.some(t=>t.dataset.tab===target)?target:external[area]?.[0] || "vouchers");
  }
  const onHash = () => {
    if (main.hidden || !book || location.pathname !== initial.pathname || !["ledger", ...Object.keys(external)].includes(area)) return;
    const target = location.hash.slice(1) || external[area]?.[0] || "vouchers";
    if (target !== api.lastPanel && tabs.some(t => t.dataset.tab === target)) choose(target);
  };
  window.addEventListener("hashchange", onHash);
  window.ConsoleUI?.onPageCleanup?.(() => window.removeEventListener("hashchange", onHash));
  main.addEventListener("console:querychange", async event => {
    const url = new URL(event.detail.url);
    if (!book || !url.search || area === "books") return;
    const old = new URL(initial.href);
    if (api.lastPanel) old.hash = api.lastPanel;
    if (!await api.leaveFor(url.href, "切换财务页面")) {
      history.replaceState(history.state, "", old);
      window.ConsoleUI?.updatePageQuery?.("book_id", String(book.id));
    }
  });
  boot().catch(error=>{say(error.message);workspace.hidden=false;workspace.replaceChildren(action("重新加载",boot));});
})();
