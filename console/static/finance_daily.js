(() => {
  "use strict";
  const root = (document.querySelector(".main-content:not([hidden])") || document).querySelector("[data-finance-ledger]");
  if (!root?.financeApi || root.dataset.dailyReady) return;
  root.dataset.dailyReady = "true";
  const {$, get, send, loaders, activate, say, empty, cell, superAdmin} = root.financeApi;
  const day = $("[data-daily-date]");
  const runs = $("[data-daily-run]");
  const rows = $("[data-daily-rows]");
  const info = $("[data-daily-status]");
  const notes = $("[data-daily-notes]");
  const alert = $("[data-daily-alert]");
  const previous = new Date(Date.now() + 8 * 3600000 - 86400000);
  day.value = previous.toISOString().slice(0, 10);
  let history, version = 0;
  function render() {
    const current = history?.runs.find(r => String(r.id) === runs.value);
    notes.replaceChildren();
    info.textContent = history?.start_month ? "每天 09:00 核对上一业务日。处理后请重新核对。" : "总账尚未启用。";
    if (!current) { empty(rows, 3, "该日暂无核对记录。"); return; }
    info.textContent += "　" + current.actor + " · " + ({sent: "已发送异常提醒", failed: "提醒发送失败", queued: "发送状态待核实", none: "未发送提醒"}[current.delivery] || "");
    rows.replaceChildren(...current.items.map(item => {
      const row = document.createElement("tr");
      cell(row, item.label); cell(row, item.state); cell(row, item.detail);
      return row;
    }));
    for (const note of history.notes.filter(n => n.check_id === current.id)) {
      const line = document.createElement("p");
      line.textContent = note.actor + " · " + note.body;
      notes.append(line);
    }
  }
  loaders.daily = async () => {
    const request = ++version;
    history = null;
    runs.replaceChildren();
    notes.replaceChildren();
    if (alert) alert.hidden = true;
    info.textContent = "";
    empty(rows, 3, "正在查询…");
    try {
      const result = await get("/finance/daily-checks?date=" + encodeURIComponent(day.value));
      if (request !== version) return;
      history = result;
      runs.replaceChildren(...result.runs.map(r => new Option(r.created + " · " + r.actor, r.id)));
      if (alert && superAdmin) {
        alert.hidden = false;
        alert.textContent = result.notify ? "关闭飞书提醒" : "开启飞书提醒";
      }
      render();
    } catch (error) {
      if (request === version) empty(rows, 3, error.message);
    }
  };
  day.addEventListener("change", loaders.daily);
  runs.addEventListener("change", render);
  $("[data-daily-refresh]").addEventListener("click", loaders.daily);
  async function write(control, payload) {
    if (!history || history.day !== day.value) return;
    control.disabled = true;
    try {
      await send("/finance/daily-checks", {date: day.value, ...payload});
      if ($("[data-daily-note]")) $("[data-daily-note]").value = "";
      await loaders.daily();
    } catch (error) { say(error.message); } finally { control.disabled = false; }
  }
  $("[data-daily-check]")?.addEventListener("click", e => write(e.currentTarget, {}));
  $("[data-daily-add]")?.addEventListener("click", e => write(e.currentTarget, {id: Number(runs.value), note: $("[data-daily-note]").value.trim()}));
  alert?.addEventListener("click", async () => {
    if (history && await window.boyiAsk("更改每日核对异常的飞书提醒设置？")) await write(alert, {notify: !history.notify});
  });
  if (location.hash === "#daily") activate($("[data-tab=daily]"));
})();
