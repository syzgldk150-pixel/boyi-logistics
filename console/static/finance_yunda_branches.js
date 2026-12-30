// 分部对账只读韵达。核对、认领和已补收记录由当前账套服务端保存。
(() => {
  "use strict";
  const main = document.querySelector(".main-content:not([hidden])") || document;
  const root = main.querySelector("[data-platform-bills][data-platform=yunda]");
  if (!root || root.dataset.ydReady) return;
  root.dataset.ydReady = "1";
  const $ = selector => root.querySelector(selector);
  const panel = $("[data-yd-panel]"), work = $("[data-yd-work]"), status = $("[data-yd-status]");
  const filters = $("[data-yd-filters]"), book = $("[data-yd-book]"), month = $("[data-yd-month]");
  const loadButton = $("[data-yd-load]"), pullButton = $("[data-yd-pull]");
  const fetch = window.ConsoleUI?.pageRequest ? window.ConsoleUI.pageRequest() : window.fetch.bind(window);
  const api = "/finance/yunda-branches";
  const previous = new Date();
  previous.setDate(1); previous.setMonth(previous.getMonth() - 1);
  month.value = previous.getFullYear() + "-" + String(previous.getMonth() + 1).padStart(2, "0");
  month.dispatchEvent(new Event("boyi:sync"));
  const label = {fee:"派费明细", credit:"原账派费", assessment:"测评考核", penalty:"其他罚款", adjustment:"已确认调整",return_service:"返货服务费"};
  const reviewLabel = {claim:"认领测评", collect:"登记已补收", resolve:"确认跨期处理"};
  const amount = cents => Number.isSafeInteger(cents)
    ? (cents / 100).toLocaleString("zh-CN", {minimumFractionDigits:2, maximumFractionDigits:2}) : "待核";
  const money = (title, key) => [title, row => amount(row[key]), "num"];
  const el = (tag, text = "", cls = "") => {
    const node = document.createElement(tag);
    node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };
  function button(text, action, cls = "ghost-btn") {
    const node = el("button", text, cls);
    node.type = "button"; node.addEventListener("click", action);
    return node;
  }
  let doc = null, generation = 0, books = [], watcher, activeButton;
  const current = () => books.find(b => String(b.id) === book.value);
  const canWrite = () => root.dataset.canManage === "true" && current() && !current().archived &&
    (current().role_code === "admin" || (current().role_code === "accountant" && current().can_assign));
  function say(text, error = false) {
    status.dataset.error = String(error);
    status.textContent = text;
  }
  function clear() {
    watcher?.disconnect();
    work.replaceChildren();
  }
  function busy(btn, on, message) {
    if (on) activeButton = btn;
    if (btn) window.BoyiFeedback?.buttonBusy(btn, on, message);
    filters.inert = work.inert = on;
    panel.setAttribute("aria-busy", String(on));
    if (!on) activeButton = null;
  }
  function reset() {
    generation++;
    busy(activeButton, false);
    clear(); doc = null;
    loadButton.disabled = !(book.value && month.value);
    pullButton.hidden = !canWrite();
    pullButton.disabled = !month.value;
    say(book.value ? "查看已保存的核对结果，或重新读取原站。重新读取会保留已确认的处理记录。" : "请选择有权限的账套。");
  }
  async function request(url, payload = null, download = false) {
    const headers = book.value ? {"X-Finance-Book": book.value} : {};
    const options = {cache:"no-store", headers, signal:AbortSignal.timeout(90000)};
    if (payload) {
      const id = crypto.randomUUID();
      headers["X-Browser-Request-UUID"] = id;
      headers["Content-Type"] = "application/json";
      options.method = "POST"; options.body = JSON.stringify({...payload, request_id:id});
    }
    const response = await fetch(url, options);
    if (download && response.ok && response.headers.get("Content-Type")?.includes("spreadsheetml")) return response;
    const body = await response.json().catch(() => ({}));
    if (!response.ok || !body.ok || download) throw new Error(body.message || "未能读取账单，请检查权限及服务状态。");
    return body.data;
  }
  async function start() {
    reset();
    const turn = generation;
    say("正在读取可用账套…");
    try {
      const available = await request("/finance/books");
      if (turn !== generation) return;
      books = available.filter(b => ["admin", "accountant", "reader"].includes(b.role_code));
      const selected = book.value || new URLSearchParams(location.search).get("book_id");
      book.replaceChildren(new Option("选择账套", ""));
      books.forEach(b => book.add(new Option(b.name, b.id)));
      if (books.some(b => String(b.id) === selected)) book.value = selected;
      else if (books.length === 1) book.value = String(books[0].id);
      reset();
      if (!books.length) say("没有可查看的账套，请联系账套管理员。", true);
      else if (book.value) load(false);
    } catch (error) {
      if (turn === generation) { book.replaceChildren(new Option("账套加载失败", "")); reset(); say(error.message, true); }
    }
  }
  async function load(refresh) {
    if (!book.value || !month.value || (refresh && !canWrite())) return;
    const turn = ++generation, btn = refresh ? pullButton : loadButton;
    const period = month.value;
    doc = null; clear(); busy(btn,true,refresh ? "正在核对…" : "读取中…");
    say(refresh ? "正在读取韵达原站，完成校验后保存本月结果。" : "正在读取已存账单…");
    try {
      if (refresh) {
        const {job} = await request(api + "/pull", {month:period});
        if (!job) throw new Error("未取得本次查询进度。");
        while (turn === generation) {
          const progress = await request(api + "/progress?" + new URLSearchParams({job,month:period}));
          if (turn !== generation) return;
          if (progress.status === "ready") break;
          if (progress.status !== "running") throw new Error(progress.message || "本次原站读取未完成。");
          say(progress.message);
          await new Promise(resolve => setTimeout(resolve, 1500));
        }
      }
      if (turn !== generation) return;
      const data = await request(api + "?" + new URLSearchParams({month:period}));
      if (turn !== generation) return;
      if (!data) {
        say(canWrite() ? "本账套该月尚未保存账单。点击“读取原站并核对”开始。" : "该月尚未保存账单，请联系有分配权的会计读取原站。");
        return;
      }
      if (data.month !== period || !Array.isArray(data.branches) || !data.revision) throw new Error("账期或明细结构不一致，请重新核对。");
      doc = data;
      say(period + "　" + current().name + "　保存于 " + data.created_at.slice(0,19) + "　金额单位为元");
      overview();
    } catch (error) {
      if (turn === generation) { clear(); doc = null; say(error.message, true); }
    } finally {
      if (turn === generation) busy(btn, false);
    }
  }

  function table(parent, title, columns, rows, empty = "本期无数据", total = null) {
    watcher?.disconnect();
    if (!rows.length) { parent.append(el("p", empty, "pb-state")); return; }
    const wrap = el("div", "", "pb-table-wrap");
    wrap.dataset.scrollLabel = title;
    const grid = el("table", "", "pb-table");
    grid.setAttribute("aria-label", title);
    const head = grid.createTHead().insertRow();
    for (const [name,, cls] of columns) {
      const th = el("th", name, cls); th.scope = "col"; head.append(th);
    }
    const body = grid.createTBody();
    if (total) {
      const tr = grid.createTFoot().insertRow();
      for (const [i,[,read,cls]] of columns.entries()) {
        const cell = el(i ? "td" : "th", i === 0 ? "已核合计" : [2,columns.length-1].includes(i) ? "" : String(read(total)),cls);
        if (!i) cell.scope = "row";
        tr.append(cell);
      }
    }
    let shown = 0;
    const more = button("加载更多", display);
    more.dataset.ydMore = "1"; more.className = "pb-link";
    function display() {
      for (const row of rows.slice(shown, shown + 80)) {
        const tr = body.insertRow();
        for (const [,read,cls] of columns) {
          const value = read(row);
          const td = tr.insertCell();
          if (value instanceof Node) td.append(value);
          else td.textContent = value == null || value === "" ? "—" : String(value);
          if (cls) td.className = cls;
        }
        shown++;
      }
      more.textContent = "已显示 " + shown + " / " + rows.length + " 条，加载更多";
      if (shown >= rows.length) { more.remove(); watcher?.disconnect(); }
    }
    wrap.append(grid,more); parent.append(wrap);
    display();
    if (more.isConnected && window.IntersectionObserver) {
      watcher = new IntersectionObserver(items => { if (items.some(item => item.isIntersecting)) display(); }, {root:wrap});
      watcher.observe(more);
    }
  }
  function titlebar(title, back = true) {
    const bar = el("div", "", "yd-tools");
    if (back) bar.append(button("返回汇总", overview, "pb-link"));
    bar.append(el("h2", title));
    work.append(bar);
    return bar;
  }
  function overview() {
    clear();
    const bar = titlebar("分部汇总", false);
    bar.append(button("待核与认领 " + doc.pending.length, () => issueView("pending")),
               button("人工记录 " + doc.actions.length, () => issueView("actions")),
               button("已排除 " + doc.excluded.length, () => issueView("excluded")));
    const rowset = doc.branches.map(b => ({...b,...b.summary}));
    const links = b => {
      const actions = el("span");
      const open = button("明细", () => detail(b), "pb-link");
      const save = button("导出 Excel", () => download(b, save), "pb-link");
      save.disabled = !b.rows.length;
      actions.append(open,save);
      return actions;
    };
    table(work, "分部汇总", [
      ["分部", b => button(b.name, () => detail(b), "pb-link")],
      ["本期补退", b => b.delta === null ? "待核" : b.delta < 0 ? "分部应补 " + amount(-b.delta) :
        b.delta > 0 ? "退给分部 " + amount(b.delta) : "无需补退", "num"],
      ["操作", links], ["票数", b => b.count, "num"], money("应得派费","fee"), money("原账派费","credit"),money("返货服务费收入","return_service"),
      money("派费调整","fee_change"), money("测评考核","assessment"), money("其他罚款","penalty"),
      money("平台已扣","paid"), money("已登记补收","collected"), money("已确认调整","adjustment"),
      money("已核净额","net"), ["分部编码", b => b.code],
    ], rowset, "本期无分部账单。", doc.totals);
    const info=el("details"), checks=doc.checks;
    info.append(el("summary","取数与核对依据"));
    const names={primary_waybill:"一级运单交易", primary_cash:"一级资金流水",secondary_cash:"二级资金流水",
      secondary_waybill:"二级单号交易明细",secondary_bill:"二级对账单",customer:"客服奖罚",dispatch:"派件运单费用表",send:"寄件运单费用表",branches:"账户清单"};
    info.append(el("p",Object.entries(checks.counts).map(([k,n]) => names[k]+" "+n+" 条").join("，")+"。"));
    info.append(el("p","二级对账单缺票时，用派件运单费用表补查。已匹配 "+checks.fallback_count+" 票，涉及派费 "+
      amount(checks.fallback_fee)+" 元、费用 "+amount(checks.fallback_penalty)+" 元。"));
    if (checks.fee_unbounded) work.append(el("p","派费仍有无法对应的原账，补退金额待核。请先核对派费明细与原账。","pb-note"));
    work.append(info,el("p","返货服务费计入实收分部净额，已到账不再补付。已扣费用按实扣保留，未确认的调整不计入补退。导出仅含本分部已核项目。","pb-note"));
  }

  async function download(branch, btn) {
    const turn = generation;
    busy(btn,true,"导出中…");
    try {
      const response = await request(api + "/export?" + new URLSearchParams({
        month:doc.month, branch:branch.code, revision:doc.revision}), null, true);
      const blob = await response.blob();
      if (turn !== generation) return;
      const match = /filename\*=UTF-8''([^;]+)/i.exec(response.headers.get("Content-Disposition") || "");
      const link = el("a");
      link.download = match ? decodeURIComponent(match[1]) : doc.month + "_" + branch.name + "对账单.xlsx";
      link.href = URL.createObjectURL(blob);
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 30000);
    } catch (error) {
      if (turn === generation) say(error.message, true);
    } finally {
      if (turn === generation) busy(btn,false);
    }
  }

  const billNo = ["运单号", r => r.number || "未提供"];
  const trade = ["交易时间", r => r.time];
  const feeLabel = ["费用项目", r => r.sub || r.project];
  const proof = ["核对依据", r => [r.source,r.reason].filter(Boolean).join("。"), "yd-reason"];
  const serial = ["交易流水号", r => r.serial];
  function searchable(title, columns, rows) {
    const bar = el("div", "", "yd-tools"), field = el("label", "查找明细", "pb-field yd-scan");
    const input = el("input"), count = el("span", "", "pb-state"), target = el("div");
    input.type="search"; input.placeholder="运单号、流水号、日期或项目";
    field.append(input); bar.append(field, count); work.append(bar,target);
    count.setAttribute("role","status");
    const run = () => {
      const value = input.value.trim().toLowerCase();
      const visible = !value ? rows : rows.filter(r => [r.number,r.serial,r.primary_serial,r.time,r.project,r.sub,
        r.source,r.reason,r.actor,r.created_at,r.settlement,r.period,r.branch,...(r.references || [])].some(s => s && String(s).toLowerCase().includes(value)));
      count.textContent = value ? "匹配 " + visible.length + " / " + rows.length + " 条" : "共 " + rows.length + " 条";
      target.replaceChildren();
      table(target,title,columns,visible,value ? "未找到匹配的记录。" : "本期无此类记录。");
    };
    input.addEventListener("input",run);
    run();
  }

  function detail(b, kind = "fee") {
    clear();
    const bar = titlebar(b.name + "（" + b.code + "）");
    const save = button("导出本分部 Excel", () => download(b, save), "ghost-btn yd-export");
    save.disabled = !b.rows.length;
    bar.append(save);
    const choices = el("div", "", "yd-tools");
    for (const [key,title] of Object.entries(label)) {
      const btn = button(title, () => detail(b,key));
      btn.setAttribute("aria-pressed", String(key === kind)); choices.append(btn);
    }
    work.append(choices);
    const common = [billNo, trade, feeLabel];
    let columns;
    if (kind === "fee") {
      columns = [billNo, ["结算日", r => r.settlement],feeLabel, money("本项派费","amount"),
        ["整票应得", r => r.same_ticket ? "同票合并" : amount(r.ticket_fee),"num"],
        ["整票实入", r => r.same_ticket ? "同票合并" : r.ticket_credit == null ? "按分部核对" : amount(r.ticket_credit),"num"],
        ["整票差额", r => r.same_ticket ? "同票合并" : r.ticket_credit == null ? "按分部核对" : amount(r.ticket_fee-r.ticket_credit),"num"],
        trade,proof,serial];
    } else if (kind === "credit") {
      columns = [trade,feeLabel,money("实入派费","amount"),["原账暂留", r => amount(r.held ? r.amount : 0),"num"],serial];
    } else if (kind === "return_service") {
      columns = [...common,money("已入账收入","amount"),proof,["一级关联流水", r => r.primary_serial],serial];
    } else if (kind === "adjustment") {
      columns = [["原账期",r=>r.period], ...common, money("调整金额","amount"),proof,serial];
    } else {
      columns = [...common,money("应承担","amount"),money("平台已扣","paid"),
        ["已补收", r => amount(r.collected ?? 0),"num"],
        ["尚需补收",r=>amount(r.amount-r.paid-(r.collected ?? 0)),"num"],
        ["处理", r => canWrite() && r.state === "ready" && !r.collected && r.amount > r.paid
          ? button("登记已补收",e=>review(r,"collect",e.currentTarget),"pb-link") : r.collected ? "已登记" : "—"],
        proof, serial, ["一级关联流水", r=>r.primary_serial]];
    }
    searchable(label[kind], columns, b.rows.filter(r=>r.kind===kind));
    work.append(el("p","按当前筛选查看明细。导出包含所选分部本月全部已核项目。","pb-note"));
  }

  function issueView(kind) {
    clear();
    const title={pending:"待核与认领",actions:"人工处理记录",excluded:"已排除项目"}[kind];
    titlebar(title);
    const branchName = code => doc.branches.find(b => b.code === code)?.name || "待核实";
    const action = r => {
      if (!canWrite()) return "—";
      const key = r.state === "claim" ? "claim" : ["late","refund"].includes(r.state) ? "resolve" : "";
      return key ? button(reviewLabel[key], e => review(r,key,e.currentTarget), "pb-link") : "需补充原始凭证";
    };
    const cols = kind === "actions" ? [
      ["确认时间", r=>r.created_at.slice(0,19)], ["操作",r=>reviewLabel[r.kind]], ["分部",r=>branchName(r.branch)],
      money("登记金额","amount"), ["原账期",r=>r.period || r.month], billNo,feeLabel,
      ["核对依据",r=>r.reason,"yd-reason"], ["操作人",r=>r.actor],serial,
    ] : [
      billNo,feeLabel,money("原始金额","amount"), ["原因",r=>r.reason,"yd-reason"],
      ...(kind === "pending" ? [["处理",action],["抵扣金额",r => r.offset === null ? "待确认" : "—"]] : []),
      ["分部", r=>branchName(r.branch)],trade,["收付状态", r=>r.customer_status],
      ["备注标识",r=>(r.references || []).join("、")],serial,
    ];
    searchable(title,cols,doc[kind]);
    if (kind === "pending") work.append(el("p","备注标识仅供核对。跨期调整由财务核实后填写，确认前不计算抵扣。","pb-note"));
  }

  function review(line, kind, trigger) {
    work.querySelector(".yd-review")?.remove();
    const form=el("form","","yd-review"), inputs=el("div","","yd-inputs");
    const memo=el("p");
    const turn=generation;
    form.append(el("h2",reviewLabel[kind]),el("p",(line.sub || line.project)+"　"+line.time+"　"+
      amount(line.amount)+" 元　运单号 "+(line.number || "未提供")+"　流水 "+line.serial));
    if (line.previous?.length) {
      form.append(el("p","往期已登记补收。核实关联记录后手动填写本期处理金额。"));
    }
    function field(text,node) {
      const label=el("label",text,"pb-field");
      node.required=true; label.append(node); inputs.append(label);
      return node;
    }
    const branch=field("责任分部",el("select"));
    branch.add(new Option("请选择分部",""));
    doc.branches.forEach(b=>branch.add(new Option(b.name+"（"+b.code+"）",b.code)));
    if (line.branch) branch.value=line.branch;
    if (kind==="collect" || (kind==="resolve" && line.branch && !line.previous?.length)) branch.disabled=true;
    let period, value, previous;
    if (kind==="resolve") {
      if (line.previous?.length) {
        previous=field("关联补收记录",el("select"));
        previous.add(new Option("选择原始记录",""));
        line.previous.forEach(h=>{
          const name=doc.branches.find(b=>b.code===h.branch)?.name || h.branch;
          previous.add(new Option(h.month+" "+name+" "+amount(h.amount)+" 元 "+h.serial,h.id));
        });
        previous.onchange=()=>{
          const selected=line.previous.find(h=>String(h.id)===previous.value);
          if (selected) { branch.value=selected.branch; period.value=selected.month; period.dispatchEvent(new Event("boyi:sync")); }
        };
      }
      period=field("原账期",el("input"));period.type="month";period.max=doc.month;
    }
    if (kind!=="claim") {
      value=field(kind==="collect"?"实际补收金额（元）":"本期调整（元，退给分部填正数，补收填负数）",el("input"));
      value.inputMode="decimal";value.maxLength=16;
      if (kind==="collect") value.value=((line.amount-line.paid)/100).toFixed(2);
    }
    const reason=field("核对依据",el("input"));
    reason.parentElement.classList.add("yd-reason-field");reason.maxLength=300;
    reason.placeholder="填写凭证或确认记录";
    const tools=el("div","","yd-buttons");
    const cancel=button("取消",()=>{form.remove();trigger.focus()});
    const submit=el("button",reviewLabel[kind],"primary-btn");submit.type="submit";
    tools.append(cancel,submit);
    memo.setAttribute("role","alert");form.append(inputs,memo,tools);
    work.prepend(form);form.scrollIntoView({block:"nearest"});
    (branch.disabled ? reason : branch).focus({preventScroll:true});
    form.onsubmit=async event=>{
      event.preventDefault();
      if (!reason.value.trim()) {memo.textContent="请填写核对依据。";return;}
      const body={month:doc.month,revision:doc.revision,key:line.key,kind,branch:branch.value,reason:reason.value.trim()};
      if (period) body.period=period.value;
      if (previous) body.previous_id=Number(previous.value);
      if (value) {
        body.amount=value.value.trim();
        if (!/^-?\d{1,12}(\.\d{1,2})?$/.test(body.amount)) {memo.textContent="请输入金额，最多保留两位小数。";return;}
      }
      const ok=await window.boyiAsk("确认"+reviewLabel[kind]+"？"+branch.selectedOptions[0].text+
        "，金额 "+(value ? body.amount : amount(line.amount))+" 元。仅登记本账套，不操作韵达账户。",{ok:"确认登记",tone:"danger"});
      if (!ok || turn!==generation || !form.isConnected) return;
      busy(submit,true,"登记中…");
      try {
        await request(api+"/review",body);
        if(turn!==generation)return;
        window.boyiNotify("已保存核对记录。","success");
        busy(submit,false);
        await load(false);
      } catch(error) {
        if(turn===generation){busy(submit,false);memo.textContent=error.message+" 请重新查看账单核实处理结果。";}
      }
    };
  }
  filters.addEventListener("submit",event=>{event.preventDefault();load(false)});
  pullButton.addEventListener("click",()=>load(true));
  book.addEventListener("change",reset);
  month.addEventListener("change",reset);
  month.addEventListener("input",reset);
  root.addEventListener("boyi:branch-view",event=>{if(event.detail)start();else reset()});
})();
