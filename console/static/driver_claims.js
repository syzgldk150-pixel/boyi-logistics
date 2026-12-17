// 司机申请由办公室核查。申报登记不向融辉发起写请求。
(() => {
  "use strict";
  const page = document.querySelector(".main-content:not([hidden])") || document;
  const root = page.querySelector("[data-delivery-bills]");
  if (!root) return;
  const fetchPage = window.ConsoleUI?.pageRequest ? window.ConsoleUI.pageRequest() : window.fetch.bind(window);
  const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[c]));
  const money = value => value == null ? "待核" : esc(String(value).replace(/(\.\d\d)0+$/, "$1"));
  const states = {pending:"待审核", approved:"待申报", rejected:"已驳回", declared:"已申报", credited:"已核准"};
  const replies = {disputed:"待回复", confirmed:"已确认", resolved:"已回复"};
  const bills = {confirmed:"待结算", settled:"待付款", paid:"已付款"};
  const superAdmin = root.dataset.superAdmin === "true";
  const day = () => new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10);
  const button = (op, text, id = "", primary = false) =>
    `<button type="button" class="${primary ? "primary-btn" : "ghost-btn"}" data-claim-op="${op}" data-id="${esc(id)}">${esc(text)}</button>`;
  const amount = value => `<td class="num">${money(value)}</td>`;
  const table = (labels, rows) => rows.length ?
    `<div class="pb-table-wrap dc-table-wrap"><table class="pb-table db-mini"><thead><tr>${labels.map(s=>`<th>${esc(s)}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>` :
    '<p class="dc-empty">无数据</p>';
  let dialog, data, active = "claims", running = false, generation = 0, returnFocus;
  const $ = selector => dialog.querySelector(selector);
  const name = id => esc(data.drivers.find(d=>d.id===id)?.name || "司机待核");
  const api = async (body, endpoint = "driver-claims") => {
    const requestId = crypto.randomUUID();
    const response = await fetchPage("/finance/delivery-bills/" + endpoint, {
      method:"POST", credentials:"same-origin",
      headers:{"X-Requested-With":"XMLHttpRequest","X-Browser-Request-UUID":requestId,"Content-Type":"application/json"},
      body:JSON.stringify({...body, request_id:requestId}),
    });
    const result = await response.json().catch(()=>({}));
    if (!response.ok || !result.ok || !result.data) throw new Error(result.message || result.error?.message ||
      (response.status === 403 ? "没有财务操作权限。" : "处理结果不明，请重新查询核对。"));
    return result.data;
  };
  function match(row) {
    const m = row.match;
    if (!m) return "";
    const shortfall = Number(m.short)>0 ? `<strong class="db-problem">少结 ${money(m.short)} 元</strong>` : "";
    const source = m.entries?.length ? `<details><summary>实结 ${money(m.actual)} 元</summary>${m.entries.map(e=>
      `<p>${esc(e.balance_date.slice(0,10))} · ${esc(e.balance_order)} · ${money(e.amount)} 元</p>`).join("")}</details>` : "暂无有效实结";
    return `${source}${shortfall}${m.issue?`<span class="db-sub">${esc(m.issue)}</span>`:""}
      ${m.baseline!=null?`<span class="db-sub">原单 ${money(m.baseline)} · 已补 ${money(m.prior)}</span>`:""}`;
  }
  function actions(row) {
    const id = row.id;
    if (row.status === "pending") return button("approve",row.kind==="other"?"核准金额":"审核通过",id,true)+button("reject","驳回",id);
    if (row.status === "approved") return button("declare","登记申报",id,true)+button("reject","驳回",id);
    if (row.status === "declared") return button("sync","更新实结",id)+
      (row.match?.refresh ? button("refresh","刷新派费",id) : "") +
      (Number(row.match?.delta)>0 ? button("adjust","补差 "+money(row.match.delta)+" 元",id,true) : "");
    return esc(row.review_note || "已处理");
  }
  function render() {
    const pane = $("[data-claim-rows]");
    const counts = {claims:data.claims.length, adjustments:data.adjustments.length, responses:data.responses.length};
    dialog.querySelectorAll("[data-claim-tab]").forEach(el=>{
      el.setAttribute("aria-pressed", String(active===el.dataset.claimTab));
      el.textContent = el.dataset.label+" "+counts[el.dataset.claimTab];
    });
    if (active==="claims") {
      pane.innerHTML = table(["司机 / 单号","项目 / 原因","申请金额","处理进度","登记申报","融辉实结","处理"],data.claims.map(row=>`<tr>
        <td>${name(row.driver_id)}<span class="db-sub">${esc(row.tracking_number)}</span></td>
        <td>${esc(row.fee_name)}<span class="db-sub">${row.kind==="other"?"其他增值费":"平台增值费"} · ${esc(row.reason)}</span>${row.has_photo?button("photo","查看照片",row.id):""}</td>
        ${amount(row.amount)}<td>${esc(row.platform_progress || states[row.status])}${row.driver_progress?`<span class="db-sub">${esc(row.driver_progress)}</span>`:""}${row.approved_amount!=null?`<span class="db-sub">核准 ${money(row.approved_amount)}</span>`:""}</td>
        <td>${row.declaration_date?`${esc(row.balance_type)} · ${money(row.declared_amount)}<span class="db-sub">${esc(row.declaration_date)}</span>`:"—"}</td>
        <td>${match(row)||"—"}</td><td><div class="dc-actions">${actions(row)}</div></td></tr>`));
    } else if (active==="adjustments") {
      pane.innerHTML = table(["补差单","司机 / 单号","费用","核定日期","应付金额","付款状态","操作"],data.adjustments.map(row=>`<tr>
        <td>#${esc(row.id)}<span class="db-sub">原结算单 #${esc(row.source_settlement_id)}</span></td>
        <td>${name(row.driver_id)}<span class="db-sub">${esc(row.tracking_number)}</span></td><td>${esc(row.fee_name)}</td>
        <td>${esc(row.business_date)}</td>${amount(row.amount)}<td>${esc(bills[row.status])}</td>
        <td>${row.status==="confirmed"?button("settle","生成结算单",row.id,true):row.status==="settled"?
        `<a class="ghost-btn" href="/modules/finance?driver_payment=adjustment&amp;source_id=${esc(row.id)}#imports">登记付款</a>`:esc(row.payment_date||"日期待核")}</td></tr>`));
    } else {
      pane.innerHTML = table(["司机","对账月份","状态","异议内容","处理回复"],data.responses.map(row=>`<tr>
        <td>${name(row.driver_id)}</td><td>${esc(row.month_start.slice(0,7))}</td><td>${esc(replies[row.status])}</td>
        <td>${esc(row.reason||"—")}</td><td>${row.status==="disputed"?button("resolve","回复异议",row.id):esc(row.reply||"—")}</td></tr>`));
    }
  }
  function renderMonth(report) {
    const s=report.summary;
    dialog.querySelectorAll("[data-claim-tab]").forEach(el=>el.setAttribute("aria-pressed","false"));
    $("[data-claim-rows]").innerHTML=`<h3>${esc(report.month)} 月账 · ${esc($("[name=driver_id]").selectedOptions[0].textContent)}</h3>
      <p>期初 ${money(s.opening)}　新增 ${money(s.accrued)}　付款 ${money(s.paid)}　期末 ${money(s.closing)}</p>
      ${s.unverifiedCount?`<p>${esc(s.unverifiedCount)} 笔历史付款日期待核，共 ${money(s.unverifiedPaid)} 元。请在财务核实付款日。</p>`:""}`+
      table(["日期","单号","费用","派费","增值费","其他","应付","状态","付款日期"],report.items.map(r=>
        `<tr><td>${esc(r.date)}</td><td>${esc(r.no||"未关联")}</td><td>${esc(r.name)}</td>${r.kind==="delivery"?
        amount(r.delivery)+amount(r.value)+amount(r.extra):"<td>—</td><td>—</td><td>—</td>"}${amount(r.payable)}
        <td>${esc(r.state)}</td><td>${esc(r.paymentDate||"—")}</td></tr>`));
  }
  async function load(epoch) {
    const driver = $("[name=driver_id]").value;
    const result = await api({action:"list",driver_id:driver,tracking_number:$("[name=tracking_number]").value.trim()});
    if (epoch!==generation || !dialog.open) return;
    if (!Array.isArray(result.claims)||!Array.isArray(result.adjustments)||!Array.isArray(result.responses))
      throw new Error("申请明细不完整，请重新查询。");
    data=result;
    $("[name=driver_id]").innerHTML='<option value="">全部司机</option>'+data.drivers.map(d=>
      `<option value="${esc(d.id)}" ${String(d.id)===driver?"selected":""}>${esc(d.name)}</option>`).join("");
    render();
  }
  function editor(action, row) {
    const other = row.kind==="other" && action==="approve";
    const declaration = action==="declare";
    const label = declaration?"登记申报":other?"核准其他增值费":action==="reject"?"驳回申请":action==="resolve"?"回复异议":"审核通过";
    const form = $("[data-claim-editor]");
    form.innerHTML=`<h3>${label} · ${name(row.driver_id)} · ${esc(row.tracking_number||row.month_start)}</h3>
      ${declaration?`<p>请先在融辉人工申报。此处仅登记申报结果。</p>
        <label class="pb-field">融辉结算类型<select name="balance_type" required><option value="">请选择</option>${data.types.map(t=>`<option>${esc(t)}</option>`).join("")}</select></label>
        <label class="pb-field">实际申报日期<input type="date" name="date" max="${day()}" required></label>`:
        `<label class="pb-field">${action==="resolve"?"处理回复（司机可见）":"审核说明（司机可见）"}<input name="note" maxlength="200" required></label>`}
      ${declaration||other?`<label class="pb-field">${other?"核准":"申报"}金额（元）<input name="amount" inputmode="decimal" required></label>`:""}
      ${other?'<label class="dc-check"><input type="checkbox" name="checked" required>已核对该费用未计入原单</label>':""}
      <button class="primary-btn" type="submit">${label}</button>${button("cancel","取消")}`;
    form.hidden=false;
    form.dataset.operation=action;
    form.dataset.id=row.id;
    form.querySelector("input,select")?.focus();
    form.scrollIntoView({block:"nearest"});
  }
  async function execute(el, action, key, submitted) {
    if (running || !dialog.open) return;
    const epoch=generation;
    const row = action==="settle" ? data?.adjustments.find(r=>r.id===key) :
      action==="resolve" ? data?.responses.find(r=>r.id===key) : data?.claims.find(r=>r.id===key);
    if (action==="photo") {
      running=true;
      window.BoyiFeedback.buttonBusy(el,true,"读取中…");
      try {
        const response=await api({action,id:key});
        if (epoch!==generation || !dialog.open) return;
        if (!response.photo || !/^[A-Za-z0-9+/]+=*$/.test(response.photo)) throw new Error("照片数据无效。");
        const preview=document.createElement("dialog");
        preview.className="db-dialog dc-photo";
        preview.setAttribute("aria-label","费用申请现场照片");
        preview.innerHTML=`<header class="db-dialog__head"><h2>${esc(row.tracking_number)} · ${esc(row.fee_name)}</h2>
          <button type="button" class="ghost-btn">关闭照片</button></header><div class="db-dialog__body"><img alt="申请现场照片"></div>`;
        preview.querySelector("img").src="data:image/jpeg;base64,"+response.photo;
        preview.querySelector("button").addEventListener("click",()=>preview.close());
        preview.addEventListener("close",()=>{preview.remove();el.focus();},{once:true});
        dialog.append(preview);
        preview.showModal();
      } catch (e) {
        if (epoch===generation && dialog.open) $("[data-claim-status]").textContent=e.message;
      } finally {
        window.BoyiFeedback.buttonBusy(el,false);
        if (epoch===generation) running=false;
      }
      return;
    }
    if (action==="cancel") { $("[data-claim-editor]").hidden=true;return; }
    if (row && ["approve","reject","declare","resolve"].includes(action) && !submitted) return editor(action,row);
    running=true;
    const pane=$("[data-claim-rows]");
    const status=$("[data-claim-status]");
    const form=$("[data-claim-editor]");
    status.textContent="";
    let writing=false, completed=false;
    try {
      if (action==="month" && !$("[name=driver_id]").value) {status.textContent="请先选择司机。";return;}
      if (!["list","month","sync"].includes(action)) {
        const msg = action==="adjust"?`确认独立补差 ${money(row.match.delta)} 元？原结算单金额保持不变。`:
          action==="settle"?`确认生成 ${money(row.amount)} 元补差结算单？`:action==="refresh"?"按当前实结与规则刷新该票派费？":
          action==="declare"?"确认已在融辉手工申报并登记本次金额？":"确认提交当前处理结果？";
        if (!await window.boyiAsk(msg,{ok:"确认提交"}) || epoch!==generation || !dialog.open) return;
      }
      window.BoyiFeedback.buttonBusy(el,true,action==="list"||action==="month"?"查询中…":"处理中…");
      window.BoyiFeedback.busy(pane,true);
      $("[data-claim-query]").inert=true;
      form.inert=true;
      if (!data) window.BoyiFeedback.loading(pane,{title:"正在读取司机申请…"});
      if (action==="month") {
        const report=await api({action,driver_id:$("[name=driver_id]").value,month:$("[name=month]").value});
        if (epoch===generation && dialog.open) {form.hidden=true;renderMonth(report);}
        return;
      }
      if (action!=="list") {
        writing=true;
        if (action==="sync"||action==="refresh") {
          const result=await api({codes:[row.tracking_number]},action==="sync"?"income-sync":"refresh");
          const error=result.issues?.[0]?.issue || result.results?.find(r=>r.outcome==="failed")?.message;
          if (error) throw new Error(error);
          status.textContent=result.results?.[0]?.message || "实结已更新，请核对匹配结果。";
        } else {
          const result=await api({action,id:row.id,revision:row.revision,basis:row.match?.basis,...submitted});
          if (result.adjustment_id) active="adjustments";
          status.textContent=result.on_bill?"已写入原单其他增值费，请重新查询并确认派费。":"已处理，请核对最新记录。";
        }
        completed=true;
      }
      if (epoch!==generation||!dialog.open) return;
      form.hidden=true;
      await load(epoch);
    } catch (e) {
      if (epoch!==generation||!dialog.open) return;
      data=null;
      pane.replaceChildren();
      form.hidden=true;
      status.textContent=(completed?"已保存，重新查询失败。":writing?"请重新查询核对处理结果。":"")+e.message;
    } finally {
      if (epoch===generation) {
        running=false;
        window.BoyiFeedback.buttonBusy(el,false);
        window.BoyiFeedback.busy(pane,false);
        $("[data-claim-query]").inert=false;
        form.inert=false;
      }
    }
  }
  window.openDriverClaims=()=>{
    if (root.dataset.canManage!=="true") return window.boyiNotify("需要财务操作权限。","error");
    if (dialog?.open) return;
    returnFocus=document.activeElement;
    generation++;
    running=false;data=null;active="claims";
    dialog=document.createElement("dialog");
    dialog.className="db-dialog db-dialog--full dc-dialog";
    dialog.setAttribute("aria-labelledby","dc-title");
    dialog.innerHTML=`<header class="db-dialog__head"><h2 id="dc-title">司机费用申请与月对账</h2>${button("close","关闭")}</header>
      <div class="db-dialog__body"><form class="db-cand-filter" data-claim-query>
      <label class="pb-field">司机<select name="driver_id"><option value="">全部司机</option></select></label>
      <label class="pb-field">申请单号<input name="tracking_number" maxlength="64" placeholder="运单号"></label>
      <button class="primary-btn" type="submit">查询</button>
      ${superAdmin?`<label class="pb-field">对账月份<input type="month" name="month" value="${day().slice(0,7)}"></label>${button("month","查看月账")}`:""}</form>
      <div class="dc-actions">${[["claims","费用申请"],["adjustments","补差结算"],["responses","月账反馈"]].map(([id,label])=>
        `<button type="button" class="ghost-btn" data-claim-tab="${id}" data-label="${label}">${label}</button>`).join("")}</div>
      <div role="status" data-claim-status></div>
      <form class="dc-editor db-cand-filter" data-claim-editor hidden></form><div data-claim-rows></div></div>`;
    root.append(dialog);
    const local=dialog;
    local.addEventListener("close",()=>{
      local.remove();
      if (local===dialog) {generation++;returnFocus?.focus();}
    });
    local.addEventListener("click",e=>{
      const el=e.target.closest("button");
      if (!el || e.isComposing) return;
      if (el.dataset.claimOp==="close") return dialog.close();
      if (running) return;
      if (el.dataset.claimTab && data) {
        active=el.dataset.claimTab;
        $("[data-claim-editor]").hidden=true;
        render();
      } else if (el.dataset.claimOp) execute(el,el.dataset.claimOp,Number(el.dataset.id));
    });
    $("[data-claim-query]").addEventListener("submit",e=>{e.preventDefault();execute(e.submitter,"list");});
    $("[data-claim-editor]").addEventListener("submit",e=>{
      e.preventDefault();
      const form=e.currentTarget;
      const body=Object.fromEntries(new FormData(form));
      if (body.checked) body.checked=true;
      execute(e.submitter,form.dataset.operation,Number(form.dataset.id),body);
    });
    local.showModal();
    execute($("[data-claim-query] [type=submit]"),"list");
  };
})();
