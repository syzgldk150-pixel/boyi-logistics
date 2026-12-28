// Original files remain separate from the posting payload and its paper count.
(() => {
  "use strict";
  const main = document.querySelector(".main-content:not([hidden])") || document;
  const root = main.querySelector("[data-finance-ledger]");
  const api = root?.financeApi;
  if (!api || api.openDocuments) return;
  const dialog = main.querySelector("[data-documents-dialog]");
  const preview = main.querySelector("[data-doc-preview]");
  const $ = selector => dialog.querySelector(selector);
  const status = $("[data-doc-status]");
  const list = $("[data-doc-list]");
  const pending = $("[data-doc-queue]");
  const submit = $("[data-doc-submit]");
  let voucher, details, queue = [], revision = 0, working = false, previewUrl;
  const path = action => `/finance/vouchers/${voucher.id}/${action}`;
  const node = (name, text, cls) => {
    const element = document.createElement(name);
    if (text !== undefined) element.textContent = text;
    if (cls) element.className = cls;
    return element;
  };
  const command = (text, fn) => api.button(text, fn, "ghost-btn", status);
  const setMessage = (text, alert=false) => {
    status.textContent = text || "";
    status.classList.toggle("is-error", alert);
  };
  const dropPreview = () => {
    preview.querySelector("[data-doc-image]").removeAttribute("src");
    preview.querySelector("[data-doc-download]").removeAttribute("href");
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = null;
  };
  preview.addEventListener("close", dropPreview);
  preview.querySelector("[data-preview-close]").onclick = () => preview.close();
  window.ConsoleUI?.onPageCleanup?.(dropPreview);
  const close = async () => {
    if (working) { setMessage("正在上传，请等当前文件处理完成。"); return; }
    if (queue.length && !await window.boyiAsk(`还有 ${queue.length} 份文件未上传，确定放弃？`)) return;
    revision++;
    queue = [];
    pending.replaceChildren();
    list.replaceChildren();
    dialog.close();
  };
  $("[data-doc-close]").onclick = close;
  dialog.addEventListener("cancel", event => { event.preventDefault(); close(); });
  api.trackEdits(() => working || queue.length > 0);

  function describe(line) {
    if (!line) return "整张凭证";
    const side = api.units(line.debit) ? `借 ${api.exactMoney(line.debit)}` : `贷 ${api.exactMoney(line.credit)}`;
    return [`第 ${line.line_no} 行`, [line.account_code,line.account_name].filter(Boolean).join(" "), side,
      line.summary, line.party_name, line.project_name, line.waybill_no].filter(Boolean).join(" · ");
  }
  function bindingNote(field) {
    const text = node("span", "", "section-note finance-doc-correspondence");
    text.setAttribute("aria-live", "polite");
    const sync = () => {
      text.textContent = field.value && field.value !== "pending" ? field.selectedOptions[0]?.textContent : "";
      text.hidden = !text.textContent;
    };
    field.addEventListener("change", sync);
    sync();
    return text;
  }
  function selector(name, value, needsChoice=false) {
    const field = node("select", undefined, "review-input");
    field.setAttribute("aria-label", name + " 的对应分录");
    field.add(new Option("整张凭证", ""));
    for (const line of details.lines) field.add(new Option(describe(line), String(line.line_no)));
    if (needsChoice) {
      const prompt = new Option("请核对后重新选择…", "pending");
      prompt.disabled = true;
      field.prepend(prompt);
      field.value = "pending";
    } else field.value = value == null ? "" : String(value);
    return field;
  }
  function itemRow(name, note, actions) {
    const row = node("div", undefined, "finance-doc-row");
    const title = node("div");
    title.append(node("strong", name), node("span", note, "section-note"));
    const commands = node("div", undefined, "finance-doc-controls");
    commands.append(...actions);
    row.append(title, commands);
    return row;
  }

  async function showFile(key, name, pdf=false) {
    const token = revision;
    const response = await api.request(path("document?key=" + encodeURIComponent(key)), {credentials:"same-origin"});
    if (token !== revision) return;
    const mime = response.headers.get("Content-Type")?.split(";")[0];
    if (!response.ok || !["application/pdf", "image/png", "image/jpeg"].includes(mime))
      throw new Error((await response.json().catch(() => ({}))).message || "无法读取原件，请稍后再试。");
    const blob = await response.blob();
    if (token !== revision) return;
    setMessage("");
    const link = preview.querySelector("[data-doc-download]");
    dropPreview();
    previewUrl = URL.createObjectURL(blob);
    link.href = previewUrl;
    link.download = name;
    if (pdf || mime === "application/pdf") {
      link.click();
      const url = previewUrl;
      previewUrl = null;
      link.removeAttribute("href");
      window.setTimeout(() => URL.revokeObjectURL(url), 30000);
      return;
    }
    preview.querySelector("h2").textContent = name;
    const image = preview.querySelector("[data-doc-image]");
    image.alt = name;
    image.src = previewUrl;
    preview.showModal();
  }

  function editBinding(row, scan) {
    if (row.querySelector("select") || working) return;
    const field = selector(scan.file_name, scan.line_no, scan.needs_review);
    const tools = node("div", undefined, "finance-doc-binding");
    const save = command("保存对应", async () => {
      if (field.value === "pending") throw new Error("请选择整张凭证或对应分录。");
      const target = field.value ? Number(field.value) : null;
      const token = revision;
      await api.send(path("rebind"), {expected_revision:details.revision, scan_revision:scan.revision, scan_id:scan.id, line_no:target});
      if (token === revision) { await refresh(); setMessage("对应关系已保存。"); }
    });
    tools.append(field, bindingNote(field), save, command("取消", () => tools.remove()));
    row.append(tools);
    field.focus();
  }
  function render() {
    const {paper_count:paper, scans, sources, lines} = details;
    const pages=scans.every(s=>s.pages!=null)?" · "+scans.reduce((sum,s)=>sum+s.pages,0)+" 页":"";
    $("[data-doc-counts]").textContent = `纸质 ${paper ?? "未填"} 张　补传 ${scans.length} 份${pages}　业务来源 ${sources.length} 份`;
    $("[data-doc-add]").hidden = !details.can_upload || !api.canManage;
    api.refreshDocumentCount?.(voucher.id, scans.length);
    list.replaceChildren();
    if (details.read_only_reason) list.append(node("p", details.read_only_reason, "section-note"));
    if (details.can_upload && !details.can_rebind) list.append(node("p", "已审核，只能追加原件。", "section-note"));
    for (const scan of scans) {
      const pdf = scan.mime_type === "application/pdf";
      const info = scan.needs_review ? `待核对 · 原第 ${scan.line_no} 行 ${scan.previous?.account_code || ""} ${scan.previous?.summary || ""}` :
        describe(lines.find(line => line.line_no === scan.line_no));
      const buttons = [command(pdf ? "下载 PDF" : "查看", () => showFile("scan-"+scan.id, scan.file_name, pdf))];
      if (details.can_rebind && api.canManage) buttons.push(command(scan.needs_review ? "核对分录" : "改挂", () => editBinding(row, scan)));
      const row = itemRow(scan.file_name, `${info} · ${scan.created_by} · ${scan.created_at}`, buttons);
      if (scan.needs_review) row.classList.add("needs-review");
      list.append(row);
    }
    if (sources.length) list.append(node("h3", "业务来源"));
    for (const item of sources) {
      const range = item.lines?.length ? `第 ${item.lines.join("、")} 行` : "整张凭证";
      const buttons = item.available ? [command("查看", () => showFile(item.key, item.label, item.mime_type === "application/pdf"))] : [];
      list.append(itemRow(item.label, [range, item.reference, item.issue].filter(Boolean).join(" · "), buttons));
    }
    if (!scans.length && !sources.length)
      list.append(node("p", details.can_upload ? "还没有电子原件。选择文件后，可逐份对应到分录。" : "没有可查阅的电子原件。", "section-note"));
  }
  function browse(mode) {
    if (working || !details?.can_upload) return;
    api.openScans({area:"voucher",mode,target:{id:voucher.id,revision:details.revision,
      label:voucher.voucher_no||"凭证草稿 #"+voucher.id},onFiled:refresh});
  }
  $("[data-doc-pair]").onclick=()=>browse("camera");
  $("[data-doc-inbox]").onclick=()=>browse("inbox");
  async function refresh() {
    const token = revision;
    const data = await api.get(path("documents"));
    if (token !== revision) return;
    if (details && details.revision !== data.revision) {
      for (const q of queue) {
        q.needsChoice = true;
        q.error = "凭证已更新，请重新指定对应关系。";
      }
    }
    details = data;
    render();
    renderQueue();
  }

  function syncSubmit() {
    submit.disabled = working || !queue.length || !details?.can_upload || !api.canManage || queue.some(q => q.needsChoice);
  }
  function renderQueue() {
    syncSubmit();
    pending.replaceChildren();
    $("[data-doc-submitbar]").hidden = !queue.length;
    submit.textContent = `${queue.some(q => q.error) ? "重试" : "上传"} ${queue.length} 份原件`;
    for (const q of queue) {
      const field = selector(q.file.name, q.line, q.needsChoice);
      field.onchange = () => {
        q.line = field.value ? Number(field.value) : null;
        q.request_id = crypto.randomUUID();
        if (q.needsChoice) {
          q.needsChoice = false;
          q.error = "";
          row.classList.remove("needs-review");
          row.querySelector(".section-note").textContent = "待上传";
        }
        syncSubmit();
      };
      const remove = command("移除", () => { queue = queue.filter(x => x !== q); renderQueue(); });
      const row = itemRow(q.file.name, q.error || "待上传", [field, remove]);
      row.firstElementChild.append(bindingNote(field));
      if (q.error) row.classList.add("needs-review");
      pending.append(row);
    }
  }
  for (const [button, input] of [["browse","files"], ["photo","camera"]]) {
    const picker = $(`[data-doc-${input}]`);
    $(`[data-doc-${button}]`).onclick = () => picker.click();
    picker.onchange = () => {
      if (working) return;
      for (const file of picker.files) queue.push({file, line:null, request_id:crypto.randomUUID()});
      picker.value = "";
      setMessage(""); renderQueue();
    };
  }
  $("[data-doc-clear]").onclick = async () => {
    if (working || !await window.boyiAsk("清空待上传文件？已挂入凭证的原件会保留。")) return;
    queue = []; renderQueue(); setMessage("");
  };
  async function upload(q) {
    if (!q.file.size || q.file.size > 20 * 1024 * 1024) throw new Error("单个文件需大于 0 且不超过 20 MB。");
    const metadata = {file_name:q.file.name, expected_revision:details.revision, line_no:q.line, request_id:q.request_id};
    const response = await api.request(path("upload"), {
      method:"POST", credentials:"same-origin", body:q.file,
      headers:{"Content-Type":"application/octet-stream", "X-Requested-With":"XMLHttpRequest",
        "X-Browser-Request-UUID":q.request_id, "X-Document-Metadata":encodeURIComponent(JSON.stringify(metadata))},
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok || !result.ok) throw new Error(result.message || "未确认上传结果，请重试。");
    return result.data;
  }
  submit.onclick = async () => {
    syncSubmit();
    if (submit.disabled) return;
    working = true;
    const items = [...queue];
    let done = 0, duplicates = 0;
    dialog.querySelectorAll("button,select").forEach(n => { n.disabled = true; });
    try {
      for (const [index, q] of items.entries()) {
        setMessage(`正在上传 ${index+1}/${items.length} · ${q.file.name}`);
        try {
          const result = await upload(q);
          if (result.duplicate) duplicates++; else done++;
          queue = queue.filter(x => x !== q);
        } catch (err) { q.error = err.message; }
      }
      renderQueue();
      await refresh();
      setMessage(`已上传 ${done} 份${duplicates ? "，已有 "+duplicates+" 份" : ""}${queue.length ? "，未完成 "+queue.length+" 份" : ""}。`, Boolean(queue.length));
    } catch (err) { setMessage("上传后未能刷新清单。" + err.message, true); }
    finally {
      working = false;
      dialog.querySelectorAll("button,select").forEach(n => { n.disabled = false; });
      syncSubmit();
    }
  };
  api.openDocuments = async item => {
    if (!item?.id || dialog.open) return;
    voucher = item;
    const token = ++revision;
    $("h2").textContent = "原始单据 · " + (item.voucher_no || "草稿 #" + item.id);
    $("[data-doc-counts]").textContent = "";
    $("[data-doc-add]").hidden = true;
    details = null; queue = []; renderQueue();
    dialog.showModal();
    setMessage("正在读取单据…");
    try { await refresh(); if (token === revision) setMessage(""); }
    catch (err) {
      if (token !== revision) return;
      setMessage(err.message, true);
      list.append(command("重新读取", async () => { await refresh(); setMessage(""); }));
    }
  };
})();
