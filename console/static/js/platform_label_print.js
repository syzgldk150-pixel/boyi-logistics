(function (global) {
  "use strict";

  // Original-site labels (融辉/韵达): Agent reads the platform's own label and
  // returns its C-Lodop calls. Only these calls are applied; no platform script
  // runs here. The list matches agent/agent/tms_runtime/platform_waybill_print.py.
  const CALLS = new Set([
    "PRINT_INITA", "SET_PRINT_PAGESIZE", "SET_PRINT_MODE", "SET_SHOW_MODE", "NEWPAGE",
    "ADD_PRINT_TEXT", "ADD_PRINT_HTM", "ADD_PRINT_LINE", "ADD_PRINT_IMAGE", "ADD_PRINT_BARCODE",
    "ADD_PRINT_RECT", "SET_PRINT_STYLEA", "SET_PREVIEW_WINDOW",
  ]);
  const SETTINGS_KEY = "shipnow.manual.printerSettings";

  function checkedCalls(label) {
    const calls = Array.isArray(label?.calls) ? label.calls : [];
    if (!calls.length || calls[0]?.[0] !== "PRINT_INITA") throw new Error("原站面单数据不完整");
    calls.forEach((call) => {
      const [name, args] = Array.isArray(call) ? call : [];
      if (!CALLS.has(name) || !Array.isArray(args)
          || !args.every((arg) => ["string", "number", "boolean"].includes(typeof arg))) {
        throw new Error("原站面单含未核实的打印指令");
      }
    });
    return calls;
  }

  function savedPrinterName() {
    try {
      return String((JSON.parse(localStorage.getItem(SETTINGS_KEY) || "{}") || {}).printer_name || "");
    } catch {
      return "";
    }
  }

  // Opens the C-Lodop preview of the label. Resolves once the preview is open
  // with ``printed``: a promise of how many times the operator printed from it
  // (C-Lodop reports it when the preview closes; null when not reported).
  let pendingPreview = false;
  async function preview(label) {
    const calls = checkedCalls(label);
    if (pendingPreview) throw new Error("请先关闭上一票原站预览。");
    if (!global.BoyiCLodop?.getInstance) throw new Error("请先安装并启动 C-Lodop。");
    pendingPreview = true;
    let lodop, callback;
    try {
      lodop = await global.BoyiCLodop.getInstance();
      if (!lodop) throw new Error("未连接到 C-Lodop 打印服务。");
      calls.forEach(([name, args]) => {
        if (typeof lodop[name] !== "function") throw new Error("请升级 C-Lodop，当前版本不支持 " + name);
        lodop[name](...args);
      });
      const printer = global.BoyiWaybillPrint?.findPrinterIndex?.(lodop, savedPrinterName());
      if (printer !== null && printer !== undefined) lodop.SET_PRINTER_INDEX(printer);
      let task;
      const printed = new Promise(resolve => {
        callback = (id, value) => {
          if (lodop.On_Return !== callback || (typeof task === "string" && task && task !== String(id))) return;
          lodop.On_Return = null;
          pendingPreview = false;
          const count = (typeof value === "string" && /^\d+$/.test(value)) ? Number(value) : value;
          resolve(Number.isSafeInteger(count) && count >= 0 ? count : null);
        };
        lodop.On_Return = callback;
      });
      task = lodop.PREVIEW();
      if (task === false) throw new Error("未能打开 C-Lodop 预览。");
      return { printed };
    } catch (error) {
      pendingPreview = false;
      if (callback && lodop?.On_Return === callback) lodop.On_Return = null;
      throw error;
    }
  }

  async function record(url, ref, count, name, report) {
    if (count === null) return report("未取得打印结果，未登记原站打印次数。请在原站核对。", true);
    if (!count) return report(name + "预览已关闭，未打印。");
    report("已打印，正在记录" + name + "原站打印次数…");
    try {
      const requestId = crypto.randomUUID();
      const response = await fetch(url, {
        method: "POST", headers: { "Content-Type": "application/json", "X-Browser-Request-UUID": requestId },
        body: JSON.stringify({ request_id: requestId, print_ref: ref }),
        signal: AbortSignal.timeout(65000), redirect: "error",
      });
      const result = await response.json();
      const verified = response.ok && result?.ok === true;
      report(result?.message || (verified ? "已记录原站打印次数。" : "打印记录未核实，请在原站查询。"), !verified);
    } catch {
      report("面单已打印，打印次数回写结果未知，请在原站核对。勿重复打印。", true);
    }
  }

  async function openLabel(label, dataUrl, report) {
    if (!/^\/waybills\/[1-9]\d*\/print-data\?source=(manual|ronghui|yunda)$/.test(dataUrl) ||
        !/^[a-f0-9]{64}$/.test(label?.print_ref || "")) throw new Error("原站面单信息已变化，请重新查询。");
    const name = label.platform_name || "平台";
    const { printed } = await preview(label);
    report("已打开" + name + "原站面单预览，请在预览中确认打印。");
    const logUrl = dataUrl.replace("/print-data?", "/platform-print-log?");
    printed.then(count => record(logUrl, label.print_ref, count, name, report));
  }

  async function recheck(target) {
    const { platform, number, kind, queryNumber, id, source, originalOnly, chooseSite } = target;
    // The BY binding, receipt status or operator permission may have changed since the previous lookup.
    if (!/^[a-zA-Z0-9-]{4,40}$/.test(queryNumber || "")) throw new Error("查询单号缺失，请重新查询。");
    const response = await fetch("/electronic-labels/lookup?" + new URLSearchParams({ number: queryNumber }), {
      cache: "no-store", redirect: "error", signal: AbortSignal.timeout(10000),
    });
    const data = await response.json();
    if (!response.ok || data?.ok !== true) throw new Error(data?.message || "无法复核运单，请重新查询。");
    if (data.can_print !== true) throw new Error("当前没有标签打印权限。");
    const row = data.waybill, info = data.original;
    const matched = row && !originalOnly && row.id === id && row.source === source && row.waybill_no === queryNumber &&
      row.platform === platform && row.platform_no === number && row.label_types?.includes(kind) &&
      (kind !== "receipt" || row.receipt_required === true);
    const linked = source === "manual" && Number.isSafeInteger(id) && id > 0 && info?.manual_id === id;
    const allowOriginal = originalOnly || (target.issued && (kind !== "main" || platform === "best"));
    const original = allowOriginal && row === null && info?.query_number === queryNumber && info.number === number &&
      Array.isArray(info.platforms) && info.platforms.includes(platform) &&
      (chooseSite ? info.platforms.length > 1 && queryNumber === number && !info.manual_id :
        info.platforms.length === 1 && (linked || (originalOnly && !id && !info.manual_id && queryNumber === number))) &&
      (kind !== "receipt" || info.receipt_required === true);
    if (!matched && !original) throw new Error("运单绑定或标签状态已变化，请重新查询。");
  }

  async function openOriginal(target, report) {
    const { platform, number, kind } = target;
    const supported = platform === "best" ? kind === "main" :
      ["ronghui", "yunda"].includes(platform) && ["child", "receipt"].includes(kind);
    if (!supported || typeof number !== "string" || !/^[a-zA-Z0-9-]{4,40}$/.test(number)) {
      throw new Error("原站或单号未核实，请重新查询。");
    }
    await recheck(target);
    return new Promise((resolve, reject) => {
      const requestId = crypto.randomUUID();
      function stop() {
        clearTimeout(timeout);
        global.removeEventListener("message", receive);
      }
      function receive(event) {
        const reply = event.data;
        if (event.source !== global || event.origin !== location.origin || !event.isTrusted ||
            reply?.type !== "boyi:original-label-result" || reply.requestId !== requestId) return;
        stop();
        if (reply.ok !== true) {
          reject(new Error("未确认打开原站，请检查原页助手及现有标签页。"));
          return;
        }
        report("已打开原站。请核对账号、单号和件数后在原站打印。需要登录时，请登录后回到博益重新打开。");
        resolve();
      }
      const timeout = setTimeout(() => {
        stop();
        reject(new Error("未收到原页助手回应。请检查已打开的标签页，安装或更新到 0.4.14 及以上版本后刷新。"));
      }, 6000);
      global.addEventListener("message", receive);
      global.postMessage({ type: "boyi:original-label", requestId, platform, number, kind }, location.origin);
    });
  }

  async function openForWaybill(target, report) {
    const { id, source, platform, number, kind = "main" } = target;
    if (kind !== "main" || platform === "best") return openOriginal({ ...target, kind }, report);
    if (!/^[1-9]\d*$/.test(String(id)) || !["manual", "yunda", "ronghui"].includes(source) ||
        !["ronghui", "yunda"].includes(platform) || (source !== "manual" && source !== platform)) {
      throw new Error("运单来源未核实，请重新查询。");
    }
    await recheck({ ...target, kind });
    const path = "/waybills/" + id + "/print-data?source=" + source;
    const response = await fetch(path, { cache: "no-store", redirect: "error", signal: AbortSignal.timeout(65000) });
    const data = await response.json();
    if (!response.ok || data?.ok !== true) throw new Error(data?.message || "未能读取原站主面单。");
    if (data.platform_label?.platform !== platform || data.platform_label?.waybill_no !== number) {
      throw new Error("绑定的平台或主单号已变化，请重新查询。");
    }
    await openLabel(data.platform_label, path, report);
  }

  global.BoyiPlatformLabel = { preview, checkedCalls, openLabel, openForWaybill, openOriginal };
})(window);
