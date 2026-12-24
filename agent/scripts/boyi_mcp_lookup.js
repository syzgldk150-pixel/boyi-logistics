async () => {
  "use strict";
  const request = /*@TRANSFER@*/null;
  const stop = reason => ({status: "blocked", reason, submitted: false, retry_allowed: false});
  if (!request || window !== window.top || Date.now() >= request.expires) return stop("expired_or_embedded");
  const {platform, purpose, mode, number} = request;
  const key = location.origin + location.pathname;
  const unique = items => items.length === 1 ? items[0] : null;
  const visible = (root, selector) => [...root.querySelectorAll(selector)].filter(e => e.offsetWidth);
  const labelled = e => e?.innerText.replace(/\s/g, "") === "查询";
  const sleep = ms => new Promise(done => setTimeout(done, ms));
  const field = e => {
    if (!e || e.disabled || e.readOnly || !e.offsetWidth) return null;
    return {
      read: () => e.value.trim(),
      set: n => {
        const kind = e.tagName === "INPUT" ? HTMLInputElement : HTMLTextAreaElement;
        Object.getOwnPropertyDescriptor(kind.prototype, "value").set.call(e, n);
        e.dispatchEvent(new Event("input", {bubbles: true}));
      },
    };
  };

  const amendment = ["stage_amendment", "check_amendment"].includes(mode);
  /*@LABELS@*/
  /*@AMEND@*/
  function bind() {
    if (location.origin + location.pathname !== key || Date.now() >= request.expires) return null;
    if (platform === "ronghui" && key === "https://tms.ronghuiwl.com/module/index") {
      const title = {amend: "运单基础资料修改", print: "主面单打印", receipt: "回单查询"}[purpose];
      const w = unique(visible(document, "iframe"))?.contentWindow;
      if (!title || document.querySelector(".mini-tab-active")?.innerText.trim() !== title ||
          w?.location?.origin !== location.origin || w.location.pathname !== "/widget/home") return null;
      const search = w.mini?.get("searchOrderInput"), grid = w.mini?.get("datagrid");
      const button = unique(visible(w.document, "#searchBtn.mini-button"));
      if (!labelled(button) || !grid?.getColumns().some(c => c.field === "BILL_CODE") ||
          !search || search.getEnabled() !== true || !search.el.offsetWidth) return null;
      return {root: w.document, button,
        input: {read: () => String(search.getValue() ?? "").trim(), set: n => search.setValue(n)},
        rows: () => grid.getData().map(r => r.BILL_CODE), total: () => grid.getTotalCount(),
        record: () => gridRecord(grid.el, grid.getData(), grid.getColumns(), {
          number: ["BILL_CODE"], receiver_name: ["ACCEPT_MAN"], receiver_phone: ["ACCEPT_MAN_PHONE"],
        }),
      };
    }
    const yunda = {amend: "sendwaybill", receipt: "mailing", incoming_receipt: "receipt"}[purpose];
    if (platform === "yunda" && yunda &&
        key === "https://kyinms.yunda56.com/ky_inms/public/index.php/business/waybill/" + yunda + "/index.html") {
      const input = field(unique(visible(document, 'textarea#textareaBill[name="LogisticsId"]')));
      const button = unique(visible(document, "button#send_search_btn"));
      const grid = window.jQuery?.("#dg");
      if (!input || !labelled(button) || !grid?.length ||
          ![...grid.datagrid("getColumnFields", true), ...grid.datagrid("getColumnFields")].includes("Logistics_Id"))
        return null;
      return {root: grid[0], button, input, rows: () => grid.datagrid("getRows").map(r => r.Logistics_Id),
        total: () => grid.datagrid("getData").total,
        record: () => gridRecord(grid.datagrid("getPanel")[0], grid.datagrid("getRows"),
          [...grid.datagrid("getColumnFields", true), ...grid.datagrid("getColumnFields")]
            .map(name => grid.datagrid("getColumnOption", name)),
          {number: ["Logistics_Id"], receiver_name: ["Buyer_Name", "BuyerName"],
           receiver_phone: ["Buyer_Mobile", "BuyerMobile"]}),
      };
    }
    if (platform === "best") {
      const path = {amend: "alterOrderAndReturnGoods/orderAlter", print: "others/printSupplement",
        receipt: "others/podOrderManage", sign: "signFor/query", scan: "scan/queryAll"}[purpose];
      const role = {problem_received: "我是接收方", problem_reported: "我是登记方"}[purpose];
      if (role ? key !== "https://v5.800best.com/examineAndException/others/problemHandle"
        : !path || key !== "https://v5.800best.com/baseService/" + path) return null;
      let root = unique(visible(document, ".g-container"));
      if (!root) return null;
      const scan = purpose === "scan";
      if (scan || role) {
        const tab = unique(visible(root, ".ant-tabs-tab-active"));
        if (tab?.innerText.trim() !== (role || "扫描查询")) return null;
        root = unique(visible(root, ".ant-tabs-tabpane-active"));
      }
      if (!root) return null;
      if (purpose === "amend") {
        const search = unique(visible(root, 'input.J_key-code[placeholder="输入运单号并回车"]'));
        const input = field(search);
        const confirm = unique(visible(root, "button").filter(b => b.innerText.trim() === "提交修改"));
        if (amendment && search && confirm) {
          // The editable search box is never evidence of a loaded order.
          return {root, input: {read: () => search.value.trim()}, stageOnly: true, record: () => ({
            number: labelledValue(root, ["运单号", "运单编号"], {readOnly: true, exclude: search}),
            receiver_name: labelledValue(root, ["收件人姓名", "收货人", "收件人"]),
            receiver_phone: labelledValue(root, ["收件人手机", "收货电话", "收件电话"]),
          })};
        }
        // Enter could start an edit lock. Leave the original ticket untouched.
        return input && confirm?.disabled ? {root, input, stageOnly: true} : null;
      }
      const input = field(unique(visible(root, scan ? 'textarea[placeholder^="可输入扫描单号回车换行"]'
        : 'textarea[placeholder^="可输入运单号回车换行"]')));
      const button = unique(visible(root, 'button[type="button"]').filter(labelled));
      if (!input || !button) return null;
      // Ant renders separate copies for fixed columns and separate header/body tables.
      const scroll = unique(visible(root, ".ant-table-scroll"));
      if (!scroll) return null;
      const heading = unique(visible(scroll, ".ant-table-header thead tr:first-child"));
      const rowsBody = unique(visible(scroll, ".ant-table-body tbody"));
      if (!heading || !rowsBody) return null;
      const ticket = e => ["运单编号", "运单号"].includes(e.innerText.trim());
      const index = [...heading.children].findIndex(ticket);
      if ([...heading.children].filter(ticket).length !== 1 || [...heading.children].slice(0, index + 1).some(e => e.colSpan !== 1)) return null;
      if (scan && (index !== 0 || !["扫描编号", "扫描时间", "扫描类型"].every(name =>
        [...heading.children].some(e => e.innerText.trim() === name)))) return null;
      const columns = [...heading.children].map(e => e.innerText.trim());
      const statusIndex = columns.indexOf("处理状态");
      if (role && (statusIndex < 0 || columns.lastIndexOf("处理状态") !== statusIndex ||
          !["登记单号", "具体问题", "回复类型"].every(label => columns.includes(label)) ||
          [...heading.children].slice(0, statusIndex + 1).some(e => e.colSpan !== 1))) return null;
      const rows = () => visible(rowsBody, "tr").map(tr => tr.children[index]?.innerText.trim());
      const facts = () => {
        const tr = unique(visible(rowsBody, "tr"));
        if (!tr || !request.facts || tr.children.length !== columns.length || tr.children[index]?.innerText.trim() !== number ||
            [...tr.children, ...heading.children].some(e => e.colSpan !== 1)) return null;
        const result = {};
        for (const [field, [title, states]] of Object.entries(request.facts)) {
          const pos = columns.indexOf(title);
          if (pos < 0 || pos !== columns.lastIndexOf(title)) return null;
          const text = tr.children[pos].innerText.trim();
          result[field] = states ? (states.includes(text) ? text : null) :
            (/^(0|[1-9][0-9]{0,5})$/.test(text) ? Number(text) : null);
        }
        return result;
      };
      return {root, input, button, rows, facts, total: () => rows().length, statuses: () =>
        visible(rowsBody, "tr").map(tr => tr.children[statusIndex]?.innerText.trim())};
    }
    return null;
  }
  let attempted = false;
  try {
    const target = bind();
    if (!target) return stop("wrong_page_or_controls");
    if (amendment) return await inspectAmendment(target);
    if (mode === "inspect") return {status: "inspected", platform, purpose, stage_only: !!target.stageOnly,
      submitted: false};
    if (!number || !/^[A-Z0-9]{4,40}$/.test(number) || mode !== "locate") return stop("invalid_ticket");
    const initial = target.input.read();
    if (initial && initial !== number) return stop("different_number");
    if (!target.stageOnly && target.rows().length) return stop("previous_results");
    if (!initial) target.input.set(number);
    await sleep(200);
    const current = bind();
    if (current?.root !== target.root || current.input.read() !== number || Date.now() >= request.expires)
      return stop("input_mismatch");
    if (target.stageOnly) return {status: "number_staged", submitted: false, query_sent: false};
    if (current.button.disabled || current.rows().length || !labelled(current.button)) return stop("not_ready");
    attempted = true;
    current.button.click();
    for (let i = 0; i < 32; i++) {
      await sleep(250);
      const page = bind();
      if (page?.root !== target.root || page.input.read() !== number) break;
      const rows = page.rows();
      if (!rows.length) continue;
      if (platform === "best" && ["problem_received", "problem_reported"].includes(purpose)) {
        if (rows.length > 200 || rows.some(n => n !== number)) break;
        const states = page.statuses();
        const known = ["未处理", "处理中", "已处理", "未回复", "已回复", "待回复", "已完结", "待处理"];
        if (states.length !== rows.length) break;
        return {status: "problems_matched", platform, purpose, query_sent: true, submitted: false,
          visible_count: rows.length, complete: false, retry_allowed: false,
          states: states.map(s => known.includes(s) ? s : null)};
      }
      if (platform === "best" && purpose === "scan") {
        if (rows.length > 200 || rows.some(n => n !== number)) break;
        // Scans are one-to-many. A visible page is not a platform-wide total.
        return {status: "scans_matched", platform, purpose, query_sent: true, submitted: false,
          visible_count: rows.length, complete: false, retry_allowed: false};
      }
      if (rows.length !== 1 || String(rows[0]) !== number || String(page.total()) !== "1") break;
      const observed = platform === "best" && request.facts ? {visible_facts: page.facts()} : {};
      return {status: "row_matched", platform, purpose, query_sent: true, submitted: false, ...observed,
        evidence: "仅核对原页当前结果中唯一可见主单。未编辑、未打印、未签收、未处理回单。"};
    }
  } catch {
    // No raw DOM content or upstream error may leave the original site.
  }
  return {status: "unverified", query_attempted: attempted, submitted: false, retry_allowed: false};
}
