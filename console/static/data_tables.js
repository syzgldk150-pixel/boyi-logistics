/* Host-owned column icons. Never inspect or transform the values in business rows. */
(function () {
  "use strict";

  if (!window.feather?.icons || !window.ResizeObserver) return;
  const fields = {
    "hash": "单号 运单号 运单编号 编号 单据号 条码 单据编号 订单编号 凭证号 凭证编号",
    "calendar": "日期 开单日期 最后更新 更新时间 最近动态 最近结算日期 最近结算时间 扫描日期 签收时间 创建时间 结算日期 交易时间 记账日期",
    "clock": "时间 扫描时间 到达时间 操作时间 处理时间 耗时",
    "map-pin": "网点 到站 目的网点 目的地 地区 目的站 派送网点 寄件网点 收货地址 发货地址 地址",
    "user": "收货人 发货人 客户 司机 联系人 姓名 关联人员 业务员 负责人 操作人",
    "credit-card": "结算方式 结算类型 付款方式 账户 账号 登录账号 业务账号 银行账户",
    "dollar-sign": "费用（元） 费用 应付金额 运费 应收金额 金额 结算金额 收入 支出 余额 期初余额 期末余额",
    "package": "货物 货物名称 件数 品名 数量 包装",
    "layers": "类别 类型 来源 问题类型 业务类型 平台 系统 一级费用项目 二级费用项目",
    "circle": "状态 运单状态 回单状态 审核状态 照片状态 签收确认 处理状态 账号状态 是否启用",
    "image": "照片 回单 签收/回单",
    "file-text": "标题 摘要 内容 问题内容 备注 说明 明细 文件名 科目名称 名称",
    "bar-chart-2": "占比 比例 完成率",
    "list": "笔数 总数 明细数",
    "truck": "车牌号 线路 车辆 车牌 车次 运输方式",
    "phone": "手机号码 手机号 联系电话 电话",
    "shield": "权限 角色 访问范围",
  };
  const names = new Map();
  for (const [icon, labels] of Object.entries(fields)) {
    for (const text of labels.split(" ")) names.set(text, icon);
  }
  const known = new WeakMap();
  const icons = new Map();
  const selector = "thead th";
  function glyph(name) {
    if (!icons.has(name)) {
      const svg = window.feather.icons[name].toSvg({
        class: "table-field-icon", width: 15, height: 15, "stroke-width": 1.65,
        "aria-hidden": "true", focusable: "false",
      });
      // Only the built-in Feather library and literal icon names reach this parser.
      icons.set(name, new DOMParser().parseFromString(svg, "image/svg+xml").documentElement);
    }
    return document.importNode(icons.get(name), true);
  }

  const sizes = new ResizeObserver(entries => {
    for (const entry of entries) {
      const item = known.get(entry.target);
      if (item) item.icon.classList.toggle("is-visible", entry.contentRect.width >= item.required);
    }
  });

  function prepare(th) {
    if (!th.isConnected || !th.closest(".main-content, dialog") || th.closest("[role=presentation], [data-grid-plain]")) return;
    const prev = known.get(th);
    if (prev && prev.icon.parentNode === th) {
      sizes.observe(th);
      return;
    }
    if (prev) {
      sizes.unobserve(th);
      known.delete(th);
    }
    if (th.childElementCount || th.colSpan > 1 || th.rowSpan > 1) return;
    const label = th.textContent.replace(/\s+/g, "");
    const name = names.get(label);
    if (!name) return;
    const icon = glyph(name);
    // Common 13px Chinese labels occupy one em per ideograph. Reserve a gap
    // and the icon. Narrow fixed columns keep their original text and width.
    known.set(th, { icon, required: Array.from(label).length * 13 + 24 });
    th.prepend(icon);
    sizes.observe(th);
  }

  function scan(node, added) {
    if (node.nodeType !== Node.ELEMENT_NODE) return;
    function visit(th) {
      if (added) prepare(th);
      else if (!th.isConnected) sizes.unobserve(th);
    }
    if (node.matches("th") && (!added || node.closest("thead"))) visit(node);
    else if (!node.matches("tbody, tfoot, td, svg, path") && !node.closest("tbody, tfoot")) {
      node.querySelectorAll(node.matches("thead, thead tr") ? "th" : selector).forEach(visit);
    }
  }

  document.querySelectorAll(selector).forEach(prepare);
  new MutationObserver(changes => {
    for (const change of changes) {
      if (change.target.closest?.("tbody, tfoot")) continue;
      if (change.target.matches?.(selector)) prepare(change.target);
      for (const node of change.removedNodes) scan(node, false);
      for (const node of change.addedNodes) scan(node, true);
    }
  }).observe(document.body, { childList: true, subtree: true });
})();
