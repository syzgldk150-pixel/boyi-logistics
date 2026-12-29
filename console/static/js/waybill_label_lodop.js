(function (global) {
  "use strict";

  const template = global.WaybillLabelHtml;
  if (!template) throw new Error("Waybill Lodop renderer not loaded: shared template missing");
  const { width: WIDTH_MM, height: HEIGHT_MM, pageName: PAGE_NAME, backgroundUrl: BACKGROUND_URL, readSettings } = template;
  const CHINESE_FALLBACK_FONT = "SimHei";
  const BLACK = "#000000";
  const mm = (value) => `${value}mm`;

  const setupPage = (lodop) => {
    // Use the Boyi master size even when the queue last printed a platform label.
    lodop.SET_PRINT_PAGESIZE(0, WIDTH_MM, HEIGHT_MM, "CreateCustomPage");
    if (typeof lodop.SET_PRINT_MODE === "function") {
      lodop.SET_PRINT_MODE("POS_BASEON_PAPER", true);
    }
  };

  const escapeAttr = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[char]));

  const imageHtml = (src) => `<img border='0' src='${escapeAttr(src)}'>`;

  const applyTemplate = async (lodop, data = {}, settings = {}) => {
    const image = await template.buildPrintImage(data, settings);
    setupPage(lodop);
    lodop.ADD_PRINT_IMAGE("0mm", "0mm", WIDTH_MM, HEIGHT_MM, imageHtml(image));
    if (typeof lodop.SET_PRINT_STYLEA === "function") {
      lodop.SET_PRINT_STYLEA(0, "Stretch", 1);
    }
  };

  const addLine = (lodop, item) => {
    lodop.ADD_PRINT_LINE(
      mm(item.y1),
      mm(item.x1),
      mm(item.y2),
      mm(item.x2),
      item.style ?? 0,
      item.width ?? 1,
    );
  };

  const addText = (lodop, item, context) => {
    lodop.ADD_PRINT_TEXT(mm(item.y), mm(item.x), mm(item.w), mm(item.h), item.text);
    lodop.SET_PRINT_STYLEA(0, "FontName", CHINESE_FALLBACK_FONT);
    lodop.SET_PRINT_STYLEA(0, "FontSize", Math.max(5, Math.round(Number(item.size || 8) * context.fontScale)));
    lodop.SET_PRINT_STYLEA(0, "FontColor", item.color || BLACK);
    lodop.SET_PRINT_STYLEA(0, "Bold", item.bold ? 1 : 0);
    if (item.align) lodop.SET_PRINT_STYLEA(0, "Alignment", item.align);
  };

  // The solid box sits where the master's outer frame is printed (2.5mm from
  // the sides, 2mm from top and bottom); all four sides must print.
  const pageHeight = Number.parseFloat(HEIGHT_MM);
  const bottom = pageHeight - 2;
  const calibrationLines = [
    { x1: 2.5, y1: 2, x2: 72.5, y2: 2, style: 0, width: 2 },
    { x1: 2.5, y1: 2, x2: 2.5, y2: bottom, style: 0, width: 2 },
    { x1: 2.5, y1: bottom, x2: 72.5, y2: bottom, style: 0, width: 2 },
    { x1: 72.5, y1: 2, x2: 72.5, y2: bottom, style: 0, width: 2 },
    { x1: 2.5, y1: pageHeight / 2, x2: 72.5, y2: pageHeight / 2, style: 2, width: 1 },
    { x1: 37.5, y1: 2, x2: 37.5, y2: bottom, style: 2, width: 1 },
  ];

  const calibrationText = [
    { x: 6.5, y: 7, w: 62, h: 6, text: "博益物流主单校准页", size: 13, bold: true, align: 2 },
    { x: 6.5, y: 17, w: 62, h: 5, text: "这行应在标签上边，且从左到右阅读", size: 9, bold: true, align: 2 },
    { x: 6.5, y: 28, w: 62, h: 5, text: `版面 ${WIDTH_MM} × ${HEIGHT_MM}`, size: 9, align: 2 },
    { x: 6.5, y: 36, w: 62, h: 6, text: "外框四边应完整，左右留白相等", size: 8, align: 2 },
    { x: 5, y: 53, w: 20, h: 5, text: "左上", size: 10, bold: true },
    { x: 50, y: bottom - 7, w: 20, h: 5, text: "右下", size: 10, bold: true, align: 3 },
  ];

  const applyCalibration = (lodop, settings = {}) => {
    setupPage(lodop);
    const context = readSettings(settings);
    calibrationLines.forEach((item) => addLine(lodop, item));
    calibrationText.forEach((item) => addText(lodop, item, context));
  };

  global.WaybillLabelLodop = {
    width: WIDTH_MM,
    height: HEIGHT_MM,
    pageName: PAGE_NAME,
    backgroundUrl: BACKGROUND_URL,
    setupPage,
    applyTemplate,
    applyCalibration,
  };
})(window);
