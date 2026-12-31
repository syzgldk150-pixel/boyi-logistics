/* Same in-memory preview in the signed Console and the user's one-shot workstation window.
 * There is no business request, local storage, image path, or callable confirmation flag. */
(() => {
  "use strict";
  const root = document.querySelector("[data-problem-review]");
  if (!root || root.dataset.bound) return;
  root.dataset.bound = "1";
  const config = JSON.parse(root.dataset.config);
  delete root.dataset.config;
  const local = root.dataset.local === "1";
  const accounts = config.accounts;
  const prompt = document.querySelector("[data-harness-message]");
  const compose = document.querySelector("[data-harness-form]");
  const badge = document.querySelector("[data-review-staged]");
  const dialog = document.createElement(local ? "section" : "dialog");
  dialog.className = "problem-check";
  dialog.setAttribute("aria-labelledby", "problem-check-title");
  // This markup is constant. All user text, original filenames and source labels are added through DOM APIs.
  dialog.innerHTML = `
    <header><div><span class="pc-kicker">博益物流 <span>·</span> 本机预览</span>
      <h2 id="problem-check-title">核对问题件</h2></div>
      <button type="button" data-prv="close" class="pc-close" aria-label="关闭并清空">×</button>
    </header>
    <p class="pc-context" data-prv="context" role="status"></p>
    <form autocomplete="off" novalidate>
      <div class="pc-fields">
        <label>业务账号<select name="account" required><option value="">选择平台和网点</option></select></label>
        <label>运单号<input name="waybill" required maxlength="36" spellcheck="false" placeholder="仅限一票"></label>
      </div>
      <label class="pc-content">问题件内容<textarea name="content" required rows="3" maxlength="500"
          placeholder="按实际情况填写，可在此粘贴原图"></textarea></label>
      <details data-prv="extra"><summary>分类和通知网点</summary>
        <div class="pc-fields">
          <label><span data-prv="category">问题类型</span><input name="category" maxlength="60"></label>
          <label>责任类型<input name="owner_type" maxlength="60"></label>
          <label>通知网点编码<input name="codes" maxlength="96"></label>
          <label>通知网点名称<input name="site" maxlength="80"></label>
        </div>
      </details>
      <div class="pc-uploads" data-prv="drop">
        <div><strong>现场图片</strong> <span data-prv="count"></span>
          <p data-prv="limits"></p></div>
        <input hidden type="file" multiple accept="image/png,image/jpeg,image/gif" aria-label="选择问题件现场图片" data-prv="files">
        <button class="pc-button" type="button" data-prv="pick">选择图片</button>
      </div>
      <ul class="pc-pictures" data-prv="pictures"></ul>
      <p class="pc-summary" data-prv="summary" role="status" hidden></p>
      <footer><div>图片仅在本机预览<br>15 分钟后自动清空</div>
      <button class="pc-button pc-primary" data-prv="check" type="submit">核对资料</button></footer>
    </form>`;
  root.append(dialog);
  const ui = key => dialog.querySelector('[data-prv="' + key + '"]');
  const form = dialog.querySelector("form");
  const { account, waybill, content, category, owner_type: ownerType, codes, site } = form.elements;
  for (const entry of accounts) account.add(new Option(entry.label, entry.account_id));
  let selected = [], staged = [], binding = null, version = 0, timer = null, busy = false;
  let stagedTarget = null, discarded = false;
  const accountRow = () => accounts.find(a => a.account_id === account.value);
  const platform = () => accountRow()?.platform;
  const limits = () => config.limits[platform()] || config.preview_limit;
  const code = () => waybill.value.trim().toUpperCase();
  const valid = () => Boolean(platform() && new RegExp(config.numbers[platform()]).test(code()));
  const key = () => account.value + "|" + code();

  function note(text, error = false) {
    ui("summary").textContent = text;
    ui("summary").hidden = !text;
    ui("summary").classList.toggle("pc-error", error);
  }
  function context(value) {
    ui("context").textContent = value || "只核对输入资料，尚未查询原站。图片不会上传，问题件不会发布。";
  }
  function update() {
    const rh = platform() === "ronghui", yd = platform() === "yunda";
    for (const field of [site, ownerType]) field.closest("label").hidden = !rh;
    codes.closest("label").hidden = !yd && !rh;
    codes.placeholder = yd ? "1 至 3 个，用逗号分隔" : "一个原站编码";
    ui("category").textContent = yd ? "原站类型编码" : "问题类型";
    const [count, size] = limits();
    ui("limits").textContent = "支持粘贴、拖放 · JPG / PNG / GIF · " + count + " 张以内，单张 ≤ " + size / 1048576 + " MB";
    ui("count").textContent = selected.length ? selected.length + " / " + count : "";
    ui("pick").disabled = busy || selected.length >= count;
    ui("check").disabled = busy;
  }
  function resetImages() {
    version++;
    for (const item of selected) URL.revokeObjectURL(item.url);
    selected = [];
    binding = null;
    busy = false;
    ui("pictures").replaceChildren();
    ui("files").value = "";
    update();
  }
  function renderImages() {
    ui("pictures").replaceChildren();
    for (const item of selected) {
      const row = document.createElement("li"), preview = document.createElement("img");
      preview.alt = "待核对的图片";
      preview.src = item.url;
      const caption = document.createElement("span");
      caption.textContent = item.file.name;
      const digest = document.createElement("small");
      digest.textContent = "SHA-256 · " + item.sha.slice(0, 12);
      digest.title = item.sha;
      caption.append(digest);
      const remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = "移除";
      remove.setAttribute("aria-label", "移除 " + item.file.name);
      remove.addEventListener("click", () => {
        if (busy) return;
        URL.revokeObjectURL(item.url);
        selected = selected.filter(i => i !== item);
        if (!selected.length) binding = null;
        renderImages();
        note("");
        ui("pick").focus();
      });
      row.append(preview, caption, remove);
      ui("pictures").append(row);
    }
    update();
  }
  async function readImage(file) {
    const ext = file.name.split(".").pop().toLowerCase();
    const mime = { jpg: "jpeg", jpeg: "jpeg", png: "png", gif: "gif" }[ext];
    if (!mime || (file.type && file.type !== "image/" + mime) || file.name.length > 255
        || /[/\\\x00-\x1f\u202a-\u202e\u2066-\u2069]/.test(file.name)) throw Error("请选择 JPG、PNG 或 GIF 原图。");
    if (platform() === "yunda" && !/^[a-zA-Z0-9\-._一-龥]+$/.test(file.name)) throw Error("请核对韵达图片文件名。");
    if (!file.size || file.size > limits()[1]) throw Error("图片为空或大于当前大小上限。");
    const buffer = await file.arrayBuffer();
    const bytes = new Uint8Array(buffer);
    const signatures = { png: [137,80,78,71,13,10,26,10], jpeg: [255,216,255], gif: [71,73,70,56] };
    if (!signatures[mime].every((value, i) => bytes[i] === value)) throw Error("图片内容与扩展名不一致。");
    if (!crypto.subtle) throw Error("此浏览器无法在本机核对图片，请使用安全连接。");
    const sha = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", buffer)),
      b => b.toString(16).padStart(2, "0")).join("");
    const url = URL.createObjectURL(file), img = new Image();
    try {
      img.src = url;
      await img.decode();
      if (!img.naturalWidth || !img.naturalHeight) throw Error();
      return { file, sha, url };
    } catch {
      URL.revokeObjectURL(url);
      throw Error("图片无法打开，请重新选择原图。");
    }
  }
  async function add(files) {
    if (busy || !files.length) return;
    if (!valid()) { note("请先核对业务账号和运单号，再选择图片。", true); return; }
    if (selected.length + files.length > limits()[0]) { note("图片数量超过当前上限。", true); return; }
    const generation = ++version, batch = [];
    busy = true;
    binding = key();
    update();
    note("正在本机核对图片…");
    try {
      for (const file of files) {
        const item = await readImage(file);
        batch.push(item);
        if (generation !== version || key() !== binding) return;
        if ([...selected, ...batch].some(x => x !== item && x.sha === item.sha)) throw Error("含有重复图片，本批未加入。");
      }
      selected.push(...batch.splice(0));
      renderImages();
      note("");
    } catch (e) {
      if (generation === version) note(e.message || "图片核对失败，本批未加入。", true);
    } finally {
      for (const item of batch) URL.revokeObjectURL(item.url);
      if (generation === version) { busy = false; update(); }
    }
  }

  function infer(message) {
    const parts = /(?:问题件内容|问题内容|问题描述|内容|原因)(?:是|为)?[\s:：,，]*/.exec(message);
    const original = (parts ? message.slice(0, parts.index) : message).toUpperCase();
    const head = original.replace(/\s/g, "");
    const content = parts ? message.slice(parts.index + parts[0].length).trim() : "";
    const aliases = accounts.flatMap(a => [...a.aliases, a.account_id].map(alias => [alias.toUpperCase(), a]))
      .sort(([x], [y]) => y.length - x.length);
    let rest = head;
    const found = new Set();
    for (const [alias, row] of aliases) {
      if (rest.includes(alias)) { found.add(row); rest = rest.replaceAll(alias, ""); }
    }
    const platforms = Object.keys(config.labels).filter(p => head.includes(config.labels[p]) || [...found].some(a => a.platform === p));
    // A prefix or a space is significant. Never trim a longer identifier down to a valid number.
    const withoutCount = original.replace(/(^|[^A-Z0-9])[1-9]\s*张(?:现场)?(?:原图|图片|照片|图)/g, "$1 ");
    const candidates = (withoutCount.match(/[A-Z0-9_./-]+/g) || []).filter(t => /[0-9]|^RC/.test(t));
    const otherSite = /分部|二级|三级|分公司|营业部|支公司|分拨中心/.test(rest);
    const match = !otherSite && found.size === 1 && platforms.length === 1 ? [...found][0] : null;
    const number = candidates.length === 1 && match && new RegExp(config.numbers[match.platform]).test(candidates[0])
      ? candidates[0] : "";
    return { account_id: match?.account_id || "", waybill_no: number, content,
      issue: platforms.length > 1 || found.size > 1 || candidates.length > 1 };
  }
  const changedTarget = "账号或单号已变更，原图片已清除。请重新选择。";
  function checkStaged(draft, typing = false) {
    if (!staged.length) return;
    const target = draft.account_id && draft.waybill_no && !draft.issue ? draft.account_id + "|" + draft.waybill_no : "";
    if (stagedTarget && stagedTarget !== target) {
      clearStaged();
      discarded = true;
      badge.hidden = false;
      badge.textContent = changedTarget;
    } else if (target && (!typing || !prompt.value.trim().toUpperCase().endsWith(draft.waybill_no))) {
      // A 9-digit number can be the unfinished prefix of a 12-digit one.
      stagedTarget = target;
    }
  }
  function clearStaged() {
    staged = [];
    stagedTarget = null;
    discarded = false;
    if (badge) { badge.hidden = true; badge.textContent = ""; }
  }
  function erase() {
    clearTimeout(timer);
    clearStaged();
    resetImages();
    form.reset();
    ui("extra").open = false;
    note("");
    context("");
    update();
  }
  function finish(expired) {
    if (local && !form.isConnected) return;
    erase();
    if (local) {
      dialog.replaceChildren();
      const done = document.createElement("p");
      done.textContent = expired ? "预览已到期，资料已清空。未上传或登记。" : "资料已清空，未上传或登记。可以关闭此窗口。";
      dialog.append(done);
    } else if (dialog.open) {
      dialog.close();
    }
  }
  function arm() {
    clearTimeout(timer);
    timer = setTimeout(() => finish(true), config.expires_in * 1000);
  }
  function stage(files) {
    const [count, size] = config.limits.ronghui;
    const maxCount = Math.max(count, config.limits.yunda[0], config.preview_limit[0]);
    if (!files.length || !badge) return;
    if (staged.length + files.length > maxCount || files.some(f => !f.size || f.size > size)) {
      badge.hidden = false;
      badge.textContent = "未加入所选图片，请检查数量和大小" + (staged.length ? " · 已选 " + staged.length + " 张，点击清空" : "");
      return;
    }
    const draft = infer(prompt.value.trim());
    checkStaged(draft);
    staged.push(...files);
    discarded = false;
    checkStaged(draft);
    badge.hidden = false;
    badge.textContent = staged.length + " 张待核对图片 · 仅本机 · 点击清空";
    if (prompt) prompt.focus();
    arm();
  }
  function show(data, files, lostImages = false) {
    erase();
    account.value = data.account_id || "";
    waybill.value = data.waybill_no || "";
    content.value = data.content || "";
    category.value = data.category || "";
    ownerType.value = data.owner_type || "";
    site.value = data.notify_site || "";
    codes.value = (data.notify_site_codes || []).join("，");
    ui("extra").open = Boolean(category.value || ownerType.value || site.value || codes.value);
    update();
    if (!local) dialog.showModal();
    arm();
    if (data.issue) context("识别到多个平台、账号或单号。请每次核对一票，不会自动选取或附图。");
    else if (platform() === "best") context("百世登记须由本人在原站核对。这里仅预览，未查单、上传或登记。");
    if (lostImages) note(changedTarget, true);
    else if (files.length && !data.issue && valid()) add(files);
    else if (files.length) note("还未绑定唯一账号和单号，图片未加入。核对后请重新选择。", true);
    if (!platform()) account.focus();
    else if (!valid()) waybill.focus();
    else if (!content.value) content.focus();
    else ui("pick").focus();
  }
  function changed() {
    if (binding && binding !== key()) {
      resetImages();
      note(changedTarget, true);
    } else note("");
    update();
  }
  account.addEventListener("change", () => {
    for (const field of [category, ownerType, codes, site]) field.value = "";
    context(platform() === "best" ? "百世只预览，登记请由本人在原站核对。" : "");
    changed();
  });
  waybill.addEventListener("input", changed);
  form.addEventListener("input", e => { if (e.target !== waybill && e.target !== ui("files")) note(""); });
  ui("pick").addEventListener("click", () => ui("files").click());
  ui("files").addEventListener("change", e => { const files = [...e.target.files]; e.target.value = ""; add(files); });
  dialog.addEventListener("paste", e => {
    if (!e.clipboardData?.files.length) return;
    e.preventDefault();
    add([...e.clipboardData.files]);
  });
  dialog.addEventListener("dragover", e => e.preventDefault());
  dialog.addEventListener("drop", e => { e.preventDefault(); add([...e.dataTransfer.files]); });
  ui("close").addEventListener("click", () => finish(false));
  dialog.addEventListener("cancel", e => { e.preventDefault(); finish(false); });
  form.addEventListener("submit", e => {
    e.preventDefault();
    if (busy) return;
    if (!valid()) { note("请核对业务账号和该平台的完整单号。", true); return; }
    if (!content.value.trim() || content.value.length > 500 || /[\u202a-\u202e\u2066-\u2069]/.test(content.value)) {
      note("请填写 1 至 500 字的真实问题件内容，移除不可见的方向控制符。", true); return;
    }
    if (selected.length && binding !== key()) { changed(); return; }
    const missing = [];
    if (!category.value.trim()) missing.push("问题类型");
    const tags = codes.value.trim().split(/[，、,\s]+/).filter(Boolean);
    if (platform() === "yunda") {
      if (category.value && !/^[1-9][0-9]{0,8}$/.test(category.value.trim())) { note("请核对韵达类型编码。", true); return; }
      if (["570", "572"].includes(category.value.trim())) missing.push("韵达原站专用字段");
      if (!tags.length) missing.push("通知网点编码");
      else if (tags.length > 3 || tags.some(t => !/^[1-9][0-9]{0,11}$/.test(t)) || new Set(tags).size !== tags.length) {
        note("韵达最多通知 3 个网点，请核对网点编码并去重。", true); return;
      }
    }
    if (platform() === "ronghui") {
      if (!ownerType.value.trim()) missing.push("责任类型");
      if (!site.value.trim()) missing.push("通知网点名称");
      if (!tags.length) missing.push("通知网点编码");
      else if (tags.length !== 1 || !/^[A-Za-z0-9_-]{1,30}$/.test(tags[0])) { note("请核对融辉唯一通知网点编码。", true); return; }
    }
    if (platform() === "best") missing.push("百世原站登记要求");
    ui("extra").open = true;
    note([accountRow().label, code(), selected.length + " 张原图"].join(" · ") + "\n"
      + (missing.length ? "待补充或核对" + "「" + missing.join("、") + "」。" : "已核对输入格式。")
      + "未核实原站，未上传或登记。");
    if (code().length >= 6 && code().length <= 36) {
      const lookup = document.createElement("span");
      lookup.dataset.prv = "lookup";
      lookup.textContent = "查近7天" + accountRow().label.replace(" · ", "") + "单号" + code() + "有没有登记过问题件";
      ui("summary").append("\n可单独询问助手（尚未查询）\n", lookup);
    }
  });
  window.addEventListener("pagehide", () => finish(false), { once: true });
  if (local) {
    const draft = JSON.parse(root.dataset.draft);
    delete root.dataset.draft;
    history.replaceState(null, "", "/");
    show(draft, []);
  } else {
    const input = document.querySelector("[data-review-file]");
    const showComposer = () => {
      const draft = infer((prompt?.value || "").trim());
      checkStaged(draft);
      show(draft, [...staged], discarded);
    };
    prompt?.addEventListener("input", e => {
      if (staged.length) checkStaged(infer(prompt.value.trim()), e.inputType === "insertText" && e.data?.length === 1);
    });
    prompt?.addEventListener("blur", () => {
      if (staged.length) checkStaged(infer(prompt.value.trim()));
    });
    document.querySelector("[data-review-open]")?.addEventListener("click", showComposer);
    document.querySelector("[data-review-pick]")?.addEventListener("click", () => input.click());
    input?.addEventListener("change", () => { stage([...input.files]); input.value = ""; });
    badge?.addEventListener("click", clearStaged);
    prompt?.addEventListener("paste", e => {
      if (!e.clipboardData?.files.length) return;
      e.preventDefault();
      stage([...e.clipboardData.files]);
    });
    compose?.addEventListener("dragover", e => e.preventDefault());
    compose?.addEventListener("drop", e => { e.preventDefault(); stage([...e.dataTransfer.files]); });
    compose?.addEventListener("submit", e => {
      if (!staged.length && /^(?:请|帮我|麻烦|给我|我想|\s)*(?:查|列出|看看|看下)/.test(prompt?.value || "")) return;
      if (!staged.length && !/(?:上传|登记|发布|提交|上报|新建|录入|附图).{0,180}问题件|问题件.{0,100}(?:上传|登记|发布|提交|上报|附图)/s.test(prompt?.value || "")) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      showComposer();
    }, true);
    document.querySelector("[data-harness-reset]")?.addEventListener("click", erase);
  }
})();
