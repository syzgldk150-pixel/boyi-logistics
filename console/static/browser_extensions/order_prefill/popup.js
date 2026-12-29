/* Only the two top-level tabs explicitly activated by the operator are eligible. */
"use strict";
const titles = {ronghui: "融辉", yunda: "韵达", best: "百世"};
const sites = {
  ronghui: "https://tms.ronghuiwl.com/module/index",
  yunda: "https://kyinms.yunda56.com/ky_inms/public/index.php/business/waybill/entry/indexNew.html",
  best: "https://v5.800best.com/baseService/transOrder/networkProductOrder",
};
const keys = ["sender_name", "sender_phone", "receiver_name", "receiver_phone", "receiver_address",
  "goods_name_lines", "quantity_lines", "weight_kg", "volume_m3"];
const context = document.getElementById("context");
const state = document.getElementById("state");
const action = document.getElementById("action");
const cancel = document.getElementById("cancel");
const exact = (fields) => Array.isArray(fields) && fields.length === keys.length && keys.every(k => fields.includes(k));
const unavailable = "无法核实本票或当前页面。请回到本人后台核对选中的方案，检查两个独立页签后再办理。";
const uncertain = "未能核实页面结果。请人工核对原页，切勿重复填入或提交。";
const storage = chrome.storage.session;

async function active() {
  const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
  if (!tab?.url || tab.pendingUrl || tab.status !== "complete" || tab.incognito) throw new Error();
  const url = new URL(tab.url);
  if (url.protocol !== "https:" || url.username || url.password) throw new Error();
  return {tabId: tab.id, site: url.origin + url.pathname};
}

// Runs in the isolated extension world on the signed Console page only. A page
// can nominate an order reference, never a script, destination or arbitrary body.
async function signedDesk(expected) {
  if (window !== window.top || location.origin !== "https://boyi.homes") return null;
  let doc;
  if (location.pathname === "/ocr/boyi/frame") doc = document;
  else if (["/ocr", "/workspaces/ocr"].includes(location.pathname)) {
    const frames = [...document.querySelectorAll("iframe")].filter(el =>
      el.offsetWidth && el.offsetHeight && el.contentDocument?.location.origin === location.origin
      && el.contentDocument.location.pathname === "/ocr/boyi/frame");
    if (frames.length === 1) doc = frames[0].contentDocument;
  }
  if (!doc || doc.querySelector("dialog[open]") || document.querySelector("dialog[open]")) return null;
  const panels = doc.querySelectorAll("[data-quote-panel][data-order-prefill]");
  if (panels.length !== 1 || !panels[0].getClientRects().length) return null;
  const panel = panels[0], stamp = panel.dataset.orderPrefill;
  const {id, version, offer, platform} = JSON.parse(stamp);
  if (!/^[0-9a-f-]{36}$/.test(id) || !Number.isSafeInteger(version) || version < 1 ||
      !/^[0-9a-zA-Z._-]{1,80}$/.test(offer) || !["ronghui", "yunda", "best"].includes(platform)) return null;
  if (!expected) return {id, version, offer, platform};
  const matches = row => row?.id === id && row.version === version && row.offer === offer && row.platform === platform;
  if (!matches(expected)) return null;
  const response = await fetch("/waybills/order", {
    method: "POST", credentials: "same-origin", cache: "no-store", redirect: "error",
    headers: {"Content-Type": "application/json", "X-Browser-Request-UUID": crypto.randomUUID()},
    body: JSON.stringify({action: "prefill", id, version, offer}), signal: AbortSignal.timeout(12000),
  });
  if (!response.ok || !response.headers.get("content-type")?.includes("application/json")) return null;
  const reply = await response.json();
  if (!panel.isConnected || panel.dataset.orderPrefill !== stamp || reply?.ok !== true || !matches(reply.data)) return null;
  return reply.data.fields;
}

async function run(tabId, documentId, func, args, world = "ISOLATED") {
  const target = documentId ? {tabId, documentIds: [documentId]} : {tabId};
  const replies = await chrome.scripting.executeScript({target, func, args, world});
  const reply = replies[0];
  if (replies.length !== 1 || reply.frameId !== 0 || !reply.result || !reply.documentId ||
      (documentId && reply.documentId !== documentId)) throw new Error();
  return reply;
}

function promptAction(label, fn) {
  action.textContent = label;
  action.hidden = false;
  action.onclick = async () => {
    action.disabled = cancel.disabled = true;
    action.hidden = cancel.hidden = true;
    try {
      await navigator.locks.request("boyi-order-fill", {ifAvailable: true}, async lock => {
        if (!lock) throw new Error();
        await fn();
      });
    } catch {
      state.textContent = unavailable;
    }
  };
}

async function pending() {
  const {ticket} = await storage.get("ticket");
  if (!ticket || !Number.isSafeInteger(ticket.expires) || ticket.expires <= Date.now()) return null;
  return ticket;
}

async function start() {
  const tab = await active();
  const ticket = await pending();
  if (ticket) {
    cancel.hidden = false;
    cancel.onclick = async () => {
      action.hidden = cancel.hidden = true;
      if ((await pending())?.nonce === ticket.nonce) await storage.remove("ticket");
      state.textContent = "本次预填已取消，后台草稿仍保留。";
    };
  }
  if (["https://boyi.homes/ocr", "https://boyi.homes/ocr/boyi/frame", "https://boyi.homes/workspaces/ocr"].includes(tab.site)) {
    const source = await run(tab.tabId, null, signedDesk, [null]);
    const {id, platform} = source.result;
    context.textContent = titles[platform] + " · 草稿尾号 " + id.slice(-6);
    state.textContent = ticket ? "已有待填的一票，请取消或先核对原票。" :
      "先核对本票所选方案。仅保留交接编号 2 分钟，不保存客户资料。";
    if (!ticket) promptAction("接收本票", async () => {
      const again = await run(tab.tabId, source.documentId, signedDesk, [null]);
      if (JSON.stringify(again.result) !== JSON.stringify(source.result) || await pending()) throw new Error();
      await storage.set({ticket: {ref: source.result, sourceTab: tab.tabId, sourceDoc: source.documentId,
        nonce: crypto.randomUUID(), expires: Date.now() + 120000}});
      state.textContent = "请保留后台页面，切到本人已打开的" + titles[platform] + "独立录入页，再点本扩展。" +
        (platform === "ronghui" ? "打开或刷新融辉录入页可能领号。" : "");
    });
    return;
  }
  if (!ticket) {
    state.textContent = "请先在博益后台选定本票方案，再点本扩展接收。没有待填记录或记录已过期。";
    return;
  }
  const {platform, id} = ticket.ref;
  if (!Object.hasOwn(sites, platform) || sites[platform] !== tab.site || tab.tabId === ticket.sourceTab) {
    state.textContent = "当前不是本票对应的独立原站录入页，未发送客户资料。";
    return;
  }
  context.textContent = titles[platform] + " · 草稿尾号 " + id.slice(-6);
  state.textContent = "请核对当前网点账号、草稿尾号和空白录入页。只填收发姓名与手机、收件地址、货名、件数、重量和体积。";
  promptAction("已核对账号，填入 9 项", async () => {
    if ((await pending())?.nonce !== ticket.nonce || (await active()).tabId !== tab.tabId) throw new Error();
    await storage.remove("ticket");
    state.textContent = "正在核对原页和本人草稿…";
    const params = {platform, expires: ticket.expires, before: {}, after: {}, mode: "inspect"};
    const inspect = await run(tab.tabId, null, runOrderForm, [params], "MAIN");
    const info = inspect.result;
    if (info.status !== "inspected" || info.platform !== platform || info.submitted !== false ||
        !exact(info.available) || (info.has_number && info.allocation_check_empty !== true)) {
      state.textContent = "未能核实独立录入页、可填字段或已有单号。未填入，请本人核对原页。";
      return;
    }
    const {result: fields} = await run(ticket.sourceTab, ticket.sourceDoc, signedDesk, [ticket.ref]);
    if (!exact(Object.keys(fields)) || keys.some(k => typeof fields[k] !== "string" || !fields[k]) ||
        Date.now() >= ticket.expires || (await active()).tabId !== tab.tabId) throw new Error();
    state.textContent = "正在填写和回读，请保持页面不动…";
    try {
      const operate = async mode => (await run(tab.tabId, inspect.documentId, runOrderForm,
        [{...params, mode, after: fields}], "MAIN")).result;
      const fill = await operate("fill");
      if (fill.status === "blocked" && fill.submitted === false && Array.isArray(fill.written) &&
          !fill.written.length && ["conflicting_fields", "other_draft_present"].includes(fill.reason)) {
        state.textContent = "原页已有不同资料，未填入或覆盖。请核对当前运单和本人草稿。";
        return;
      }
      if (fill.status !== "human_required" || fill.platform !== platform || fill.submitted !== false ||
          !exact(fill.verified_fields)) throw new Error();
      const check = await operate("review");
      if (check.status !== "reviewed" || check.platform !== platform || check.submitted !== false ||
          check.quote_accepted !== false || !exact(check.verified_fields)) throw new Error();
      state.textContent = "9 项已在原页回读一致。未保存、未提交。请核对地址匹配、包装、服务和原站最终费用。";
    } catch {
      state.textContent = uncertain;
    }
  });
}
start().catch(() => { state.textContent = unavailable; });
