// 派件账单“刷新金额”（2026-12-03 用户：先保存了，后来补申请的增值费要能刷新补上；定为全部按最新重算）。
// 电脑“司机结算”和手机扫码页共用：按单号把已确认、没进结算单的单交给 Agent 按融辉最新数据重新确认。
(() => {
  "use strict";
  const BATCH = 200; // 与 Agent 一次最多处理的单数一致
  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch]);
  const money = (value) => {
    if (value == null || value === "") return "—";
    const [whole, frac = ""] = String(value).split(".");
    return `${whole}.${(frac + "00").slice(0, 2)}`;
  };

  // post(url, body) 由页面提供（带同源与请求标识）。多于 200 单时分批依次刷新；onBill 收到每批刷新后的账单。
  async function run(codes, post, onBill = null) {
    const merged = { results: [], refreshed: 0, unchanged: 0, skipped: 0, failed: 0, bill: null };
    for (let index = 0; index < codes.length; index += BATCH) {
      const data = await post("/finance/delivery-bills/refresh", { codes: codes.slice(index, index + BATCH) });
      merged.results.push(...(data.results || []));
      for (const key of ["refreshed", "unchanged", "skipped", "failed"]) merged[key] += data[key] || 0;
      merged.bill = data.bill || merged.bill;
      if (onBill && data.bill) onBill(data.bill);
    }
    return merged;
  }

  function summary(result) {
    const parts = [`更新 ${result.refreshed} 单`, `没变化 ${result.unchanged} 单`];
    if (result.skipped) parts.push(`不用刷新 ${result.skipped} 单`);
    if (result.failed) parts.push(`没刷新 ${result.failed} 单`);
    return `已按融辉最新数据刷新：${parts.join("，")}`;
  }

  function html(result) {
    const changed = result.results.filter((item) => item.outcome === "refreshed");
    const other = result.results.filter((item) => item.outcome === "failed" || item.outcome === "skipped");
    if (!changed.length && !other.length) return `<p class="db-hint" role="status">${esc(summary(result))}。</p>`;
    const rows = changed.map((item) => `<tr><td>${esc(item.tracking_number)}</td>
      <td class="num">${esc(money(item.before.value_added_total))} → <b>${esc(money(item.after.value_added_total))}</b></td>
      <td class="num">${esc(money(item.before.payable_total))} → <b>${esc(money(item.after.payable_total))}</b></td></tr>`).join("");
    const notes = other.map((item) => `<li><b>${esc(item.tracking_number)}</b> ${esc(item.message)}</li>`).join("");
    return `<details class="db-refresh-result" open><summary>${esc(summary(result))}</summary>
      ${changed.length ? `<table class="pb-table db-mini"><thead><tr><th>单号</th><th>增值费</th><th>应付合计</th></tr></thead><tbody>${rows}</tbody></table>` : ""}
      ${notes ? `<ul class="db-refresh-notes">${notes}</ul>` : ""}</details>`;
  }

  window.DeliveryRefresh = { run, summary, html };
})();
