// 表格 PDF（2026-12-03，派件运费结算单起用）：在浏览器里把一张表画成 A4 横向页面并下载 .pdf，
// 不依赖服务器、不加第三方库。字用后台自带的 Inter＋思源黑体，每页画成一张图放进 PDF（字不能复制，看和打印不受影响）。
// 用法：BoyiTablePdf.download(spec, "文件名.pdf")，spec 见 build() 的说明。数据由调用方给出，这里只排版，不计算金额。
(function () {
  "use strict";

  const SCALE = 2;                       // 1pt 画 2px，打印清楚
  const PAGE_W = 841.89, PAGE_H = 595.28; // A4 横向（pt）
  const W = Math.round(PAGE_W * SCALE), H = Math.round(PAGE_H * SCALE);
  const MARGIN = 64;
  const FONT = '"Inter", "Source Han Sans SC UI", "Source Han Sans SC Common", "Source Han Sans SC", sans-serif';
  const INK = "#16181d", MUTED = "#5f6570", LINE = "#d5d8de", HEAD_BG = "#f2f3f5";
  const TONES = { ok: ["#2b7453", "#e6f2ec"], warn: ["#8a5a00", "#fbf1dc"], danger: ["#b42318", "#fbe9e7"], "": [MUTED, "#eef0f3"] };

  const font = (size, bold) => `${bold ? 700 : 400} ${size}px ${FONT}`;

  function cellText(cell) {
    if (cell == null) return { text: "", sub: "" };
    if (typeof cell === "object") return { text: String(cell.text ?? ""), sub: String(cell.sub ?? "") };
    return { text: String(cell), sub: "" };
  }

  // 按宽度折行（中文逐字、英文数字整段尽量不拆）。
  function wrap(ctx, text, width, maxLines) {
    const lines = [];
    let line = "";
    for (const char of Array.from(text)) {
      if (char === "\n") { lines.push(line); line = ""; continue; }
      if (ctx.measureText(line + char).width > width && line) { lines.push(line); line = char; } else line += char;
    }
    if (line || !lines.length) lines.push(line);
    if (lines.length > maxLines) {
      const kept = lines.slice(0, maxLines);
      let last = kept[maxLines - 1];
      while (last && ctx.measureText(last + "…").width > width) last = last.slice(0, -1);
      kept[maxLines - 1] = last + "…";
      return kept;
    }
    return lines;
  }

  // 单元格主文字放不下时先缩小字号（最多到 75%），仍放不下才折行。
  function fitMain(ctx, text, width, size) {
    for (let s = size; s >= size * 0.75; s -= 1) {
      ctx.font = font(s, false);
      if (ctx.measureText(text).width <= width) return { size: s, lines: [text] };
    }
    ctx.font = font(size * 0.75, false);
    return { size: size * 0.75, lines: wrap(ctx, text, width, 3) };
  }

  /*
   * spec = {
   *   title: "派件运费结算单",
   *   status: { text: "已付款", tone: "ok" | "warn" | "danger" | "" },
   *   facts: [["司机", "张师傅"], ...],             // 抬头下的信息，两列排
   *   columns: [{ label, width, align: "left" | "right" }],  // width 为相对宽度
   *   rows: [[cell, ...]],                           // cell 为文字或 { text, sub }（sub 为小字第二行）
   *   totals: [cell, ...],                           // 合计行，可省略
   *   notes: ["…"],                                  // 表后说明
   *   signatures: ["司机签字", "经办人", "日期"],    // 签字栏，可省略
   *   footer: "生成于 …",                            // 每页页脚左侧
   * }
   */
  function layout(ctx, spec) {
    const tableW = W - MARGIN * 2;
    const unit = tableW / spec.columns.reduce((sum, col) => sum + (col.width || 1), 0);
    const cols = spec.columns.map((col) => ({ ...col, w: (col.width || 1) * unit }));
    const pad = 12, size = 20, subSize = 17;
    const measure = (cells, bold) => cells.map((cell, index) => {
      const { text, sub } = cellText(cell);
      const inner = cols[index].w - pad * 2;
      const main = bold ? { size, lines: [text] } : fitMain(ctx, text, inner, size);
      ctx.font = font(subSize, false);
      const subLines = sub ? wrap(ctx, sub, inner, 4) : [];
      return { main, subLines, bold };
    });
    const height = (cells) => Math.max(48, ...cells.map((c) => 18 + c.main.lines.length * c.main.size * 1.3 + c.subLines.length * subSize * 1.3));
    const rows = spec.rows.map((row) => { const cells = measure(row, false); return { cells, h: height(cells) }; });
    const totals = spec.totals ? (() => { const cells = measure(spec.totals, true); return { cells, h: height(cells), total: true }; })() : null;
    return { cols, rows, totals, pad, size, subSize };
  }

  function drawRow(ctx, plan, row, y, header) {
    let x = MARGIN;
    if (header || row.total) {
      ctx.fillStyle = HEAD_BG;
      ctx.fillRect(MARGIN, y, W - MARGIN * 2, row.h);
    }
    row.cells.forEach((cell, index) => {
      const col = plan.cols[index];
      const right = col.align === "right";
      ctx.textAlign = right ? "right" : "left";
      const tx = right ? x + col.w - plan.pad : x + plan.pad;
      let ty = y + 9;
      ctx.fillStyle = header ? MUTED : INK;
      ctx.font = font(cell.main.size, header || cell.bold);
      ctx.textBaseline = "top";
      cell.main.lines.forEach((line) => { ctx.fillText(line, tx, ty); ty += cell.main.size * 1.3; });
      if (cell.subLines.length) {
        ctx.fillStyle = MUTED;
        ctx.font = font(plan.subSize, false);
        cell.subLines.forEach((line) => { ctx.fillText(line, tx, ty); ty += plan.subSize * 1.3; });
      }
      x += col.w;
    });
    ctx.strokeStyle = LINE;
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(MARGIN, y + row.h);
    ctx.lineTo(W - MARGIN, y + row.h);
    ctx.stroke();
    ctx.textAlign = "left";
    return y + row.h;
  }

  function drawHeader(ctx, spec) {
    let y = MARGIN;
    ctx.textBaseline = "top";
    ctx.fillStyle = INK;
    ctx.font = font(40, true);
    ctx.fillText(spec.title || "", MARGIN, y);
    if (spec.status?.text) {
      const [fg, bg] = TONES[spec.status.tone || ""] || TONES[""];
      ctx.font = font(22, true);
      const w = ctx.measureText(spec.status.text).width + 32;
      ctx.font = font(40, true);
      const left = MARGIN + ctx.measureText(spec.title || "").width + 24;
      ctx.fillStyle = bg;
      ctx.beginPath();
      ctx.roundRect ? ctx.roundRect(left, y + 4, w, 40, 8) : ctx.rect(left, y + 4, w, 40);
      ctx.fill();
      ctx.fillStyle = fg;
      ctx.font = font(22, true);
      ctx.fillText(spec.status.text, left + 16, y + 12);
    }
    y += 68;
    const facts = spec.facts || [];
    const colW = (W - MARGIN * 2) / 2;
    facts.forEach(([label, value], index) => {
      const x = MARGIN + (index % 2) * colW;
      const top = y + Math.floor(index / 2) * 38;
      ctx.font = font(20, false);
      ctx.fillStyle = MUTED;
      ctx.fillText(`${label}：`, x, top);
      const labelW = ctx.measureText(`${label}：`).width;
      ctx.fillStyle = INK;
      ctx.font = font(20, false);
      const lines = wrap(ctx, String(value ?? ""), colW - labelW - 24, 1);
      ctx.fillText(lines[0], x + labelW, top);
    });
    return y + Math.ceil(facts.length / 2) * 38 + 20;
  }

  function drawTail(ctx, spec, y) {
    y += 24;
    ctx.textBaseline = "top";
    ctx.font = font(18, false);
    ctx.fillStyle = MUTED;
    (spec.notes || []).forEach((note) => {
      wrap(ctx, note, W - MARGIN * 2, 3).forEach((line) => { ctx.fillText(line, MARGIN, y); y += 26; });
    });
    if (spec.signatures?.length) {
      y += 40;
      const colW = (W - MARGIN * 2) / spec.signatures.length;
      spec.signatures.forEach((label, index) => {
        const x = MARGIN + index * colW;
        ctx.font = font(20, false);
        ctx.fillStyle = INK;
        ctx.fillText(`${label}：`, x, y);
        const lw = ctx.measureText(`${label}：`).width;
        ctx.strokeStyle = INK;
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.moveTo(x + lw + 4, y + 26);
        ctx.lineTo(x + colW - 40, y + 26);
        ctx.stroke();
      });
      y += 40;
    }
    return y;
  }

  function tailHeight(spec) {
    const notes = (spec.notes || []).reduce((sum, note) => sum + Math.ceil(note.length / 80) * 26, 0);
    return 24 + notes + (spec.signatures?.length ? 80 : 0);
  }

  function drawFooter(ctx, spec, page, pages) {
    ctx.textBaseline = "alphabetic";
    ctx.font = font(16, false);
    ctx.fillStyle = MUTED;
    ctx.fillText(spec.footer || "", MARGIN, H - 32);
    ctx.textAlign = "right";
    ctx.fillText(`第 ${page} / ${pages} 页`, W - MARGIN, H - 32);
    ctx.textAlign = "left";
  }

  async function ensureFonts(spec) {
    if (!document.fonts?.load) return;
    const sample = [spec.title, spec.status?.text, ...(spec.facts || []).flat(), ...spec.columns.map((c) => c.label),
      ...spec.rows.flat().map((c) => { const t = cellText(c); return t.text + t.sub; }),
      ...(spec.totals || []).map((c) => cellText(c).text), ...(spec.notes || []), ...(spec.signatures || []), spec.footer,
      "第页0123456789：/…"].join("");
    const families = ['"Source Han Sans SC UI"', '"Source Han Sans SC Common"', '"Source Han Sans SC"', '"Inter"'];
    await Promise.all(families.flatMap((family) => [400, 700].map((weight) =>
      document.fonts.load(`${weight} 20px ${family}`, sample).catch(() => []))));
    await document.fonts.ready;
  }

  // 排好每一页，返回每页的 JPEG 字节。
  async function renderPages(spec) {
    await ensureFonts(spec);
    const canvas = document.createElement("canvas");
    canvas.width = W;
    canvas.height = H;
    const ctx = canvas.getContext("2d");
    const plan = layout(ctx, spec);
    const headerRow = { cells: spec.columns.map((col) => ({ main: { size: plan.size, lines: [col.label] }, subLines: [] })), h: 48 };
    const bottom = H - MARGIN - 20;
    // 先分页：第一页有抬头，之后每页重复表头；合计、说明、签字放最后一页，放不下另起一页。
    const pages = [];
    let current = { first: true, rows: [] };
    const headerBottom = drawHeader(ctx, spec);  // 只为量出抬头高度，画布之后会重画
    let y = headerBottom + headerRow.h;
    for (const row of plan.rows) {
      if (y + row.h > bottom && current.rows.length) {
        pages.push(current);
        current = { first: false, rows: [] };
        y = MARGIN + headerRow.h;
      }
      current.rows.push(row);
      y += row.h;
    }
    const tail = (plan.totals ? plan.totals.h : 0) + tailHeight(spec);
    if (y + tail > bottom) {
      pages.push(current);
      current = { first: false, rows: [], tailOnly: true };
    }
    current.last = true;
    pages.push(current);

    const images = [];
    for (const [index, page] of pages.entries()) {
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(0, 0, W, H);
      let top = page.first ? drawHeader(ctx, spec) : MARGIN;
      top = drawRow(ctx, plan, headerRow, top, true);
      for (const row of page.rows) top = drawRow(ctx, plan, row, top, false);
      if (page.last) {
        if (plan.totals) top = drawRow(ctx, plan, plan.totals, top, false);
        drawTail(ctx, spec, top);
      }
      drawFooter(ctx, spec, index + 1, pages.length);
      const url = canvas.toDataURL("image/jpeg", 0.92);
      images.push(Uint8Array.from(atob(url.slice(url.indexOf(",") + 1)), (c) => c.charCodeAt(0)));
    }
    return images;
  }

  // 最小 PDF：每页一张 JPEG 铺满。size 为页面（pt）与图片（px）尺寸，默认 A4 横向；记账凭证用 A4 纵向（2026-12-05）。
  function pdfBytes(images, size = { pageW: PAGE_W, pageH: PAGE_H, width: W, height: H }) {
    const encoder = new TextEncoder();
    const chunks = [];
    const offsets = [];
    let length = 0;
    const push = (part) => { const bytes = typeof part === "string" ? encoder.encode(part) : part; chunks.push(bytes); length += bytes.length; };
    const object = (id, body, stream) => {
      offsets[id] = length;
      push(`${id} 0 obj\n${body}\n`);
      if (stream) { push("stream\n"); push(stream); push("\nendstream\n"); }
      push("endobj\n");
    };
    push("%PDF-1.4\n%\xE2\xE3\xCF\xD3\n");
    const pageIds = images.map((_, index) => 3 + index * 3);
    object(1, "<< /Type /Catalog /Pages 2 0 R >>");
    object(2, `<< /Type /Pages /Count ${images.length} /Kids [${pageIds.map((id) => `${id} 0 R`).join(" ")}] >>`);
    images.forEach((jpeg, index) => {
      const pageId = pageIds[index], contentId = pageId + 1, imageId = pageId + 2;
      const content = encoder.encode(`q ${size.pageW} 0 0 ${size.pageH} 0 0 cm /Im0 Do Q`);
      object(pageId, `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${size.pageW} ${size.pageH}] /Resources << /XObject << /Im0 ${imageId} 0 R >> >> /Contents ${contentId} 0 R >>`);
      object(contentId, `<< /Length ${content.length} >>`, content);
      object(imageId, `<< /Type /XObject /Subtype /Image /Width ${size.width} /Height ${size.height} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length ${jpeg.length} >>`, jpeg);
    });
    const count = 3 + images.length * 3;
    const xref = length;
    push(`xref\n0 ${count}\n0000000000 65535 f \n`);
    for (let id = 1; id < count; id += 1) push(`${String(offsets[id]).padStart(10, "0")} 00000 n \n`);
    push(`trailer\n<< /Size ${count} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`);
    return new Blob(chunks, { type: "application/pdf" });
  }

  async function build(spec) {
    return pdfBytes(await renderPages(spec));
  }

  async function download(spec, filename) {
    const blob = await build(spec);
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = filename;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 10000);
    return blob;
  }

  // 其他排版（如记账凭证）自己画好每页 JPEG，再用这里合成 PDF。
  window.BoyiTablePdf = { build, download, fromImages: pdfBytes };
})();
