// 派件运费结算单 PDF（2026-12-03 用户定）：派件账单“司机结算”的结算单明细与手机扫码分单结算页共用。
// 正式单用已生成的结算快照，核对草稿用 candidates 返回的待填、已确认行和已确认合计。这里只排版。
// 到付是司机代收的到付款，只列出、不进应付，是否抵扣由人工决定（迁移 099 之前的结算单显示“未记录”）。
// 排版与生成 PDF 由 static/table_pdf.js 完成。
(function () {
  "use strict";

  const NUMERIC = /^-?\d{1,15}(\.\d{1,8})?$/;
  // 服务器金额字符串（最多 4 位小数）→ 千分位、两位小数、四舍五入；与派件账单页面显示一致。
  function money(value) {
    const raw = String(value ?? "").trim();
    if (!NUMERIC.test(raw)) return "—";
    const negative = raw.startsWith("-");
    const [whole, frac = ""] = raw.replace("-", "").split(".");
    let units = BigInt(whole || "0") * 100n + BigInt((frac + "00").slice(0, 2));
    if (Number((frac + "000").charAt(2)) >= 5) units += 1n;
    const digits = units.toString().padStart(3, "0");
    const body = `${digits.slice(0, -2).replace(/\B(?=(\d{3})+(?!\d))/g, ",")}.${digits.slice(-2)}`;
    return negative && units > 0n ? `-${body}` : body;
  }
  const weight = (value) => {
    if (value == null || value === "") return "—";
    const raw = String(value);
    return raw.includes(".") ? raw.replace(/0+$/, "").replace(/\.$/, "") : raw;
  };
  const toPay = (value) => (value == null ? "未记录" : money(value));
  const minute = (value) => String(value || "").replace("T", " ").slice(0, 16);
  const STATUS = { settled: ["已结算，未付款", "warn"], paid: ["已付款", "ok"], void: ["已作废", "danger"] };

  function dateSource(row) {
    if (row.date_source === "settlement") return "融辉结算日";
    if (row.date_source === "arrival") return "首次到货日";
    if (row.date_source === "manual" || row.entry_source === "manual") return "人工指定";
    return "原记录";
  }

  const COLUMNS = [{ label: "序号", width: 0.6, align: "right" }, { label: "单号", width: 1.7 }, { label: "计费日期", width: 1.3 },
    { label: "件数", width: 0.7, align: "right" }, { label: "结算重量", width: 1.1, align: "right" },
    { label: "派送费", width: 1, align: "right" }, { label: "增值费", width: 1, align: "right" },
    { label: "其他增值费", width: 1.6, align: "right" }, { label: "应付合计", width: 1.1, align: "right" },
    { label: "到付", width: 1, align: "right" }];

  function lineCells(line, index, draft) {
    const pending = draft && line.manual_pending;
    const amount = (value) => pending && value == null ? "待填" : money(value);
    return [String(index + 1), draft ? { text: line.tracking_number, sub: pending ? "待填" : "已确认" } : line.tracking_number,
      { text: line.arrival_date ?? "待填", sub: line.arrival_date ? dateSource(line) : "" },
      String(line.pieces ?? "—"), line.settlement_weight == null ? "—" : `${weight(line.settlement_weight)} kg`,
      amount(line.delivery_fee), amount(line.value_added_total), { text: money(line.extra_fee ?? 0), sub: line.extra_fee_reason || "" },
      amount(line.payable_total), toPay(line.to_pay_amount)];
  }

  function draftSpec(data, draft) {
    const pending = data.manual_pending;
    const lines = [...pending, ...data.confirmed];
    const totals = data.totals;
    if (!lines.length || totals?.count !== data.confirmed.length ||
        new Set(lines.map((line) => line.tracking_number)).size !== lines.length ||
        lines.some((line) => !line.tracking_number) ||
        ["delivery", "value_added", "extra", "payable", "to_pay"].some((key) => !NUMERIC.test(String(totals[key])))) {
      throw new Error("草稿明细或合计不完整，请重新打开核对。");
    }
    return {
      title: "派件运费结算草稿",
      status: { text: "仅供核对", tone: "warn" },
      facts: [["司机", data.driver.name], ["草稿", draft?.name || "未分组运单"],
        ["单数", `共 ${lines.length} 单`], ["进度", `已确认 ${data.confirmed.length} 单，待填 ${pending.length} 单`]],
      columns: COLUMNS,
      rows: lines.map((line, index) => lineCells(line, index, true)),
      totals: ["", "已确认合计", "", "", "", money(totals.delivery), money(totals.value_added), money(totals.extra),
        money(totals.payable), toPay(totals.to_pay)],
      notes: ["合计只包含已确认的运单。待填表示尚未录入，0.00 表示已填零元。到付单列，不计入应付。",
        "本表供核对使用，未生成正式结算单。金额单位为元。"],
      footer: `博益物流 · 派件运费结算草稿 · 仅供核对 · ${new Date().toLocaleString("zh-CN", { hour12: false })}`,
    };
  }

  function spec(data) {
    const [label, tone] = STATUS[data.status] || [data.status, ""];
    const facts = [["司机", data.driver_name], ["结算单号", `#${data.id}`],
      ["计费日期", `${data.arrival_from} 至 ${data.arrival_to}`], ["单数", String(data.item_count)],
      ["生成", `${data.created_by || ""} ${minute(data.created_at)}`.trim()]];
    if (data.status === "paid") facts.push(["付款", `${data.paid_by || ""} ${minute(data.paid_at)}`.trim()]);
    if (data.status === "void") facts.push(["作废", `${data.voided_by || ""} ${minute(data.voided_at)}`.trim()]);
    if (data.note) facts.push(["备注", data.note]);
    return {
      title: "派件运费结算单",
      status: { text: label, tone },
      facts,
      columns: COLUMNS,
      rows: (data.lines || []).map((line, index) => lineCells(line, index, false)),
      totals: ["", "合计", "", "", "", money(data.delivery_total), money(data.value_added_total), money(data.extra_fee_total ?? 0),
        money(data.payable_total), toPay(data.to_pay_total)],
      notes: ["应付合计＝派送费＋增值费＋其他增值费。到付为司机代收的到付款，只列出供核对，是否从应付中抵扣由双方核对后确定。",
        "金额单位：元。数据为生成结算单时的快照。"],
      signatures: ["司机签字", "经办人", "日期"],
      footer: `博益物流 · 派件运费结算单 #${data.id} · 导出于 ${new Date().toLocaleString("zh-CN", { hour12: false })}`,
    };
  }

  function filename(data) {
    return `派件运费结算单_${data.id}_${String(data.driver_name || "").replace(/[\\/:*?"<>|]/g, "_")}.pdf`;
  }

  window.BoyiDeliverySettlementPdf = {
    spec,
    draftSpec,
    filename,
    dateSource,
    download: (data) => window.BoyiTablePdf.download(spec(data), filename(data)),
  };
})();
