  // Compare the current draft, never trigger rating, blur, Enter or address
  // resolution. A destination hub alone is not a confirmed transport route.
  function bestFact(root, key) {
    const visibleOne = (panel, selector) => {
      const nodes = [...panel.querySelectorAll(selector)].filter(el => el.offsetWidth);
      return nodes.length === 1 ? nodes[0] : null;
    };
    if (key === "address_region" || key === "address_town") {
      const selector = key === "address_region" ?
        "div#acceptCanton input.ant-select-search__field" : "input#townName";
      return visibleOne(root, selector)?.value.trim() || null;
    }
    // The page duplicates dispSiteId on a hidden input. Never read the ID as a name.
    const selector = key === "destination_site" ? "div#dispSiteId.ant-select" :
      key === "warehouse_line" ? "div#fillingWarehouseLine.ant-select" : null;
    if (!selector) return null;
    const box = visibleOne(root, selector);
    const rendered = box && visibleOne(box, ".ant-select-selection__rendered");
    if (!rendered || box.getAttribute("aria-expanded") === "true" ||
        [...rendered.querySelectorAll("input, [contenteditable=true], [class*=placeholder]")]
          .some(el => el.offsetWidth)) return null;
    const text = rendered.innerText.trim();
    return text && !/[\u0000-\u001f]|^(请选择|请输入)/.test(text) ? text : null;
  }

  async function review(page) {
    const facts = {
      destination_site: ["目的网点", "目的站点", "派件网点"],
      address_region: [], address_town: [], warehouse_line: [],
      route: ["计划路由", "路由名称", "运输路由"],
      package_type_lines: ["包装类型", "包装方式", "包装"],
      delivery_method: ["送货方式", "配送方式", "派送方式"],
    };
    const keys = Object.keys(after).filter(k => !Object.hasOwn(facts, k));
    const read = target => {
      const fields = Object.fromEntries(keys.map(k => [k, target.fields[k]?.read()]));
      if (keys.some(k => !fields[k] || fields[k] !== after[k])) return null;
      const observed = {};
      for (const [key, names] of Object.entries(facts)) {
        let value = platform === "best" && (!names.length || key === "destination_site")
          ? bestFact(target.root, key) : names.length ? labelledValue(target.root, names) : null;
        // The entry page names BuyerDestinationDotName as 目的网点. Do not
        // use BuyerDestinationDistributionName (目的分拨) in its place.
        if (platform === "yunda" && key === "destination_site") {
          const dot = one(target.root, 'input[name="BuyerDestinationDotName"]');
          if (dot?.offsetWidth && dot.value && value && value !== dot.value.trim()) return null;
          if (dot?.offsetWidth && dot.value) value = dot.value.trim();
        }
        observed[key] = value;
      }
      const price = labelledValue(target.root, ["系统报价", "系统价格", "系统运费"], {readOnly: true});
      return {fields, observed, price};
    };
    if (page.number && (typeof page.root[marker] !== "function" || !page.root[marker](page, keys)))
      return stop("unbound_form");
    const first = read(page);
    if (!first) return stop("draft_mismatch");
    await new Promise(done => setTimeout(done, 500));
    const end = resolve();
    if (Date.now() >= task.expires || end?.root !== page.root || end.number !== page.number ||
        JSON.stringify(read(end)) !== JSON.stringify(first)) return stop("review_changed");
    const checks = {}, verified = [...keys];
    for (const [key, value] of Object.entries(first.observed)) {
      checks[key] = !value ? "unavailable" : !Object.hasOwn(after, key) ? "observed" :
        value === after[key] ? "matched" : "mismatch";
      if (checks[key] === "matched") verified.push(key);
    }
    // Show only the literal current system quote. A freight/total input, a
    // zero default in an editable box or an uncontrolled label is not a quote.
    const quote = first.price?.match(/^[¥￥]?\s*((?:0|[1-9][0-9]{0,7})(?:\.[0-9]{1,2})?)\s*元?$/);
    return {status: "reviewed", platform, submitted: false, retry_allowed: false,
      verified_fields: verified, checks, quote_accepted: false,
      displayed_quote: quote && verified.length === Object.keys(after).length ? quote[1] : null};
  }
