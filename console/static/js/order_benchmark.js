/* Super-admin only. A batch never touches the manual form or any order ID. */
(() => {
  "use strict";
  const groups = { handwriting: "手写单", printed: "印刷表单", screenshot: "客户截图" };
  const splits = { development: "调试", evaluation: "正式评测" };
  const example = [{ file: "sample.png", group: "printed", split: "development",
    fields: { sender_name: "示例甲", sender_phone: "13900000000", receiver_name: "示例乙",
      receiver_phone: "13800000000", receiver_address: "示例市测试区样本路12号", goods_name_lines: "纸盒",
      package_type_lines: "纸箱", quantity_lines: "2", weight_kg: "10.5", volume_m3: "0.12" } }];
  function download(name, value) {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2)], { type: "application/json" }));
    a.download = name;
    a.click();
    window.setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }
  async function dataset(files) {
    const manifests = files.filter(f => f.name.toLowerCase().endsWith(".json"));
    if (manifests.length !== 1 || manifests[0].size > 500000) throw new Error("请选择一份 JSON 核对清单。");
    const items = JSON.parse(await manifests[0].text());
    if (!Array.isArray(items) || !items.length || items.length > 100) throw new Error("每批可对比 1 到 100 张图片。");
    const names = new Set();
    const digests = new Set();
    for (const [i, item] of items.entries()) {
      const matching = files.filter(f => f.name === item?.file);
      if (matching.length !== 1 || names.has(item.file) || !Object.hasOwn(groups, item.group)
          || !Object.hasOwn(splits, item.split) || !item.fields || !Object.keys(item.fields).length) {
        throw new Error("清单第 " + (i + 1) + " 条的文件、分组或核对字段不完整或重复。");
      }
      names.add(item.file);
      const image = matching[0];
      if (!image.size || image.size > 8388608 || !/^image\/(png|jpeg|webp)$/.test(image.type)) {
        throw new Error("清单第 " + (i + 1) + " 张需为不超过 8 MB 的 JPG、PNG 或 WebP 图片。");
      }
      const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", await image.arrayBuffer()));
      const digest = Array.from(hash, v => v.toString(16).padStart(2, "0")).join("");
      if (digests.has(digest)) throw new Error("清单含相同图片，请分开调试样本与正式样本并去重。");
      digests.add(digest);
      item.image = image;
    }
    return items;
  }
  function init(dialog, { api, node, button, readImage }) {
    const $ = selector => dialog.querySelector(selector);
    const box = $("[data-order-engines]");
    const batch = $("[data-order-benchmark]");
    const files = $("[data-order-samples]");
    const consent = $("[data-order-consent]");
    const run = $("[data-order-run]");
    const save = $("[data-order-export]");
    const progress = $("[data-order-benchmark-progress]");
    const report = $("[data-order-report]");
    let configured = false, measuring = false, stop = false, results = null;
    let generation = 0, switching = null;
    const activeDialog = id => dialog.open && id === generation;
    function controls() {
      run.disabled = !measuring && (!configured || !consent.checked || !files.files.length);
      run.textContent = measuring ? "此张完成后停止" : "开始对比";
      files.disabled = consent.disabled = measuring;
      box.inert = measuring || Boolean(switching);
      save.hidden = !results?.records?.length || measuring;
    }
    function show(data, id) {
      if (!activeDialog(id)) return;
      box.replaceChildren();
      box.classList.add("order-engine-list");
      for (const entry of data.engines) {
        const row = node("div", "order-row order-engine-row");
        const label = node("span", "", entry.model);
        const active = entry.engine === data.engine;
        if (!entry.configured) label.append(node("span", "order-caption", " · 未配置"));
        row.append(label);
        if (active) row.append(node("span", "order-pill", "当前引擎"));
        else if (data.admin) {
          const choose = button("设为默认", async () => {
            if (!await window.boyiAsk("此后后台和飞书的开单图片将使用 " + entry.model + "。是否切换？",
              { ok: "切换引擎" })) return;
            if (!activeDialog(id) || switching || measuring) return;
            switching = api({ action: "switch", engine: entry.engine });
            controls();
            try { show(await switching, id); }
            catch (error) { if (activeDialog(id)) window.boyiNotify(error.message); }
            finally { switching = null; controls(); }
          });
          choose.disabled = !entry.configured;
          row.append(choose);
        }
        box.append(row);
      }
      batch.hidden = !data.admin;
      configured = data.admin && data.engines.length === 2 && data.engines.every(e => e.configured);
      if (!configured && data.admin) progress.textContent = "两套引擎都配置后可开始对比。";
      controls();
    }
    function renderReport(items) {
      report.replaceChildren();
      for (const row of items) {
        const part = node("section", "order-report-item");
        const counts = row.counts || {};
        part.append(node("h3", "", row.model + " · " + groups[row.group] + " · " + splits[row.split]));
        const attempted = row.attempted ?? row.samples;
        if (!attempted) {
          part.append(node("div", "", "未配置，未取得实测成绩。"));
          report.append(part);
          continue;
        }
        if (attempted < row.samples) part.append(node("div", "", "实际评测 " + attempted + " / " + row.samples + " 张。"));
        part.append(node("div", "", "整票免修改 " + row.usable + "/" + attempted +
          " · 识别失败 " + row.failed + " · 收发颠倒 " + row.swapped));
        part.append(node("div", "", "错填 " + (counts.wrong || 0) + " · 多填 " + (counts.extra || 0) +
          " · 漏填 " + (counts.missing || 0) + " · 待核对 " + (counts.uncertain || 0)));
        part.append(node("div", "order-caption", "每票平均修改 " + row.mean_changes + " 项 · 中位 " +
          row.median_ms + " ms · P95 " + row.p95_ms + " ms · 费用待核实"));
        report.append(part);
      }
    }
    async function measure() {
      if (measuring) { stop = true; run.disabled = true; return; }
      if (!configured || !consent.checked) return;
      measuring = true;
      stop = false;
      controls();
      report.replaceChildren();
      progress.textContent = "正在核对样本文件…";
      results = { records: [], results: [] };
      try {
        const samples = await dataset(Array.from(files.files));
        results.total = samples.length;
        for (const sample of samples) {
          if (stop) break;
          progress.textContent = "正在对比第 " + (results.records.length + 1) + " / " + samples.length + " 张…";
          const record = await api({ action: "compare", image: await readImage(sample.image),
            group: sample.group, split: sample.split, fields: sample.fields, approved_sample: true });
          results.records.push(record);
        }
        if (results.records.length) {
          const summary = await api({ action: "report", records: results.records });
          results.results = summary.results;
          renderReport(summary.results);
        }
        progress.textContent = "已完成 " + results.records.length + " / " + samples.length + " 张。未更改默认模型。";
      } catch (error) {
        progress.textContent = "已停止。已完成 " + results.records.length + " 张。" +
          (error instanceof SyntaxError ? "清单 JSON 格式无效。" : error.message);
      } finally {
        measuring = false;
        consent.checked = false;
        controls();
      }
    }
    files.addEventListener("change", () => {
      consent.checked = false;
      results = null;
      report.replaceChildren();
      progress.textContent = configured ? "" : "两套引擎都配置后可开始对比。";
      controls();
    });
    consent.addEventListener("change", controls);
    run.addEventListener("click", measure);
    save.addEventListener("click", () => download("order-ocr-report.json", results));
    $("[data-order-example]").addEventListener("click", () => download("samples.json", example));
    dialog.addEventListener("close", () => { stop = true; files.value = ""; consent.checked = false; });
    return async () => {
      const id = ++generation;
      dialog.showModal();
      batch.hidden = true;
      configured = false;
      if (!measuring && !results) progress.textContent = "";
      box.textContent = "正在读取当前引擎…";
      if (switching) await switching.catch(() => {});
      if (!activeDialog(id)) return;
      try { show(await api({ action: "settings" }), id); }
      catch (error) { if (activeDialog(id)) box.textContent = error.message; }
    };
  }
  const initialized = new WeakMap();
  window.BoyiOrderBenchmark = {
    open(dialog, helpers) {
      if (!initialized.has(dialog)) initialized.set(dialog, init(dialog, helpers));
      return initialized.get(dialog)();
    },
  };
})();
