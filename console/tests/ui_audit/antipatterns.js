// 后台界面反模式检查（2026-12-02）：在已渲染的页面里按计算后的样式找“看着不对”的写法。
// 规则来源：DESIGN.md 禁止项（用户 12-02：不要左侧彩色竖条、刷新时数据不要变灰）、Impeccable 反模式目录、
// Ant Design 字阶（最小 12px）与 DESIGN.md 移动端触控 44px。只读页面，不改 DOM；每条规则最多带 8 个例子。
// 返回 { findings: [{rule, selector, text, detail}], counts: {rule: 总数} }。
// 传入 scopeSelector 时只查该元素内部（打开的对话框），整页才有的检查（横向溢出、自带弹窗）跳过。
(scopeSelector) => {
  const scope = scopeSelector ? document.querySelector(scopeSelector) : document.body;
  const MAX_EXAMPLES = 8;
  const mobile = window.innerWidth <= 480;
  const findings = [];
  const counts = {};

  const part = (node) => {
    let label = node.tagName.toLowerCase();
    if (node.id) return `${label}#${node.id}`;
    const classes = [...node.classList].filter((name) => !/^(is-|bf-busy$)/.test(name)).slice(0, 2);
    if (classes.length) return `${label}.${classes.join(".")}`;
    const data = [...node.attributes].find((attribute) => attribute.name.startsWith("data-") && attribute.name.length < 32);
    return data ? `${label}[${data.name}]` : label;
  };
  const describe = (element) => {
    const parts = [];
    for (let node = element, depth = 0; node && node.nodeType === 1 && depth < 3; node = node.parentElement, depth += 1) {
      parts.unshift(part(node));
      if (node.id) break;
    }
    return parts.join(" > ");
  };
  const snippet = (element) => String(element.innerText || element.value || element.getAttribute("aria-label") || "")
    .replace(/\s+/g, " ").trim().slice(0, 40);
  const add = (rule, element, detail) => {
    counts[rule] = (counts[rule] || 0) + 1;
    if (counts[rule] <= MAX_EXAMPLES) findings.push({ rule, selector: describe(element), text: snippet(element), detail });
  };

  const rgba = (value) => {
    const text = String(value || "");
    const srgb = text.match(/color\(srgb ([\d.]+) ([\d.]+) ([\d.]+)(?: \/ ([\d.]+))?/);
    if (srgb) return [srgb[1] * 255, srgb[2] * 255, srgb[3] * 255, srgb[4] === undefined ? 1 : Number(srgb[4])];
    const match = text.match(/rgba?\(([^)]+)\)/);
    if (!match) return null;
    const parts = match[1].split(/[\s,/]+/).filter(Boolean).map(Number);
    return [parts[0], parts[1], parts[2], parts[3] === undefined ? 1 : parts[3]];
  };
  // 有颜色（不是灰/白/黑、也不是很淡的底色）：RGB 三个分量相差超过 28，且不透明度不低于 0.35。
  const colorful = (value) => {
    const color = rgba(value);
    return Boolean(color) && color[3] >= 0.35 && Math.max(color[0], color[1], color[2]) - Math.min(color[0], color[1], color[2]) > 28;
  };
  const shown = (element) => {
    const box = element.getBoundingClientRect();
    if (box.width < 1 || box.height < 1) return false;
    if (typeof element.checkVisibility === "function") {
      return element.checkVisibility({ opacityProperty: true, visibilityProperty: true });
    }
    const style = getComputedStyle(element);
    return style.visibility !== "hidden" && style.display !== "none";
  };
  const ownText = (element) => [...element.childNodes]
    .filter((node) => node.nodeType === 3).map((node) => node.textContent).join("").replace(/\s+/g, "");
  const isControl = (element) => element.matches("input, select, textarea, button, [role='button'], [role='switch']");
  const animating = (element) => element.getAnimations().some((animation) => animation.playState === "running");

  const elements = [...scope.querySelectorAll("*")].filter((element) => !["SCRIPT", "STYLE", "TEMPLATE", "NOSCRIPT"].includes(element.tagName));
  const cards = new Set();

  for (const element of elements) {
    if (!shown(element)) continue;
    const style = getComputedStyle(element);
    const box = element.getBoundingClientRect();

    // 1. 侧边彩色竖条：彩色左/右粗边框、内阴影竖条、贴边的窄条伪元素。
    for (const side of ["Left", "Right"]) {
      const width = parseFloat(style[`border${side}Width`]);
      const opposite = parseFloat(style[side === "Left" ? "borderRightWidth" : "borderLeftWidth"]);
      const color = style[`border${side}Color`];
      if (width >= 2 && style[`border${side}Style`] !== "none" && colorful(color) && box.height >= 16
          && (width > opposite + 0.5 || color !== style.borderTopColor)) {
        add("side-stripe", element, `${side === "Left" ? "左" : "右"}边框 ${width}px ${color}`);
      }
    }
    if (style.boxShadow.includes("inset")) {
      for (const shadow of style.boxShadow.split(/,(?![^(]*\))/)) {
        if (!shadow.includes("inset")) continue;
        const color = shadow.match(/(rgba?|color)\([^)]*\)/)?.[0];
        const offsets = shadow.replace(/(rgba?|color)\([^)]*\)/, "").match(/-?[\d.]+px/g)?.map(parseFloat) || [];
        if (color && colorful(color) && Math.abs(offsets[0] || 0) >= 2 && Math.abs(offsets[0]) <= 8 && !offsets[1] && !offsets[2]) {
          add("side-stripe", element, `内阴影竖条 ${shadow.trim()}`);
        }
      }
    }
    for (const pseudo of ["::before", "::after"]) {
      const mark = getComputedStyle(element, pseudo);
      if (mark.content === "none" || mark.content === "normal" || mark.display === "none") continue;
      if (mark.position !== "absolute" && mark.position !== "fixed") continue;
      const width = parseFloat(mark.width);
      let height = parseFloat(mark.height);
      if (!Number.isFinite(height) && mark.top !== "auto" && mark.bottom !== "auto") {
        height = box.height - (parseFloat(mark.top) || 0) - (parseFloat(mark.bottom) || 0);
      }
      const left = parseFloat(mark.left);
      const right = parseFloat(mark.right);
      const atEdge = (Number.isFinite(left) && left <= 4) || (Number.isFinite(right) && right <= 4);
      if (width >= 1.5 && width <= 6 && height >= 12 && atEdge && colorful(mark.backgroundColor)) {
        add("side-stripe", element, `${pseudo} 竖条 ${width}×${Math.round(height)}px ${mark.backgroundColor}`);
      }
    }

    // 2. 内容变淡/变灰：加载中整块变淡，或有文字的整块透明度很低（禁用控件、进出场动画除外）。
    const opacity = Number(style.opacity);
    const busy = element.matches("[aria-busy='true'], .bf-busy");
    if (busy && (opacity < 0.95 || /grayscale|opacity|blur/.test(style.filter))) {
      add("dimmed-content", element, `加载中整块变淡 opacity=${style.opacity} filter=${style.filter}`);
    } else if (opacity < 0.6 && (element.innerText || "").replace(/\s+/g, "").length >= 6
        && !element.matches(":disabled, [disabled], [aria-disabled='true']")
        && !element.closest("[disabled], [aria-disabled='true'], .is-leaving") && !animating(element)
        && Number(getComputedStyle(element.parentElement || document.body).opacity) >= 0.99) {
      add("dimmed-content", element, `整块透明度 ${style.opacity}`);
    }

    // 3. 渐变文字、装饰渐变、毛玻璃、transition: all、回弹缓动。
    const clip = style.backgroundClip || style.webkitBackgroundClip;
    if (clip === "text" && style.backgroundImage.includes("gradient(")) add("gradient-text", element, style.backgroundImage.slice(0, 80));
    else if (style.backgroundImage.includes("gradient(") && box.width * box.height > 2000
        && !/skeleton|shimmer|loading/.test(String(element.className))) {
      add("decorative-gradient", element, style.backgroundImage.slice(0, 80));
    }
    if (/blur\(/.test(style.backdropFilter || "")) add("glass", element, `backdrop-filter: ${style.backdropFilter}`);
    const transitionProperties = style.transitionProperty.split(",").map((value) => value.trim());
    const durations = style.transitionDuration.split(",").map(parseFloat);
    if (transitionProperties.includes("all") && durations.some((value) => value > 0)) add("transition-all", element, `transition: ${style.transition.slice(0, 60)}`);
    for (const timing of [style.transitionTimingFunction, style.animationTimingFunction]) {
      const curve = timing.match(/cubic-bezier\(([^)]+)\)/);
      if (!curve) continue;
      const [, y1, , y2] = curve[1].split(",").map(Number);
      if (y1 < 0 || y1 > 1 || y2 < 0 || y2 > 1) { add("bounce-easing", element, timing); break; }
    }

    // 4. 字太小：自身带文字、字号小于 12px（Ant Design 字阶最小 12px）。
    if (ownText(element).length >= 2 && parseFloat(style.fontSize) < 12) add("tiny-text", element, `字号 ${style.fontSize}`);

    // 5. 文字被截掉却没有省略号（给读屏软件的 1px 隐藏文字除外）。
    const screenReaderOnly = box.width <= 2 || box.height <= 2 || style.clip !== "auto" || style.clipPath !== "none";
    if (!screenReaderOnly && ownText(element).length >= 2 && /hidden|clip/.test(style.overflowX) && style.textOverflow !== "ellipsis"
        && element.scrollWidth > element.clientWidth + 2) {
      add("clipped-text", element, `内容宽 ${element.scrollWidth}px，显示宽 ${element.clientWidth}px`);
    }

    // 6. 手机上点按区域小于 44px（DESIGN.md 移动触控目标）：段落里的文字链接、被更大的可点区域包住的除外。
    const onScreen = box.bottom > 0 && box.right > 0 && box.left < window.innerWidth;
    if (mobile && onScreen && element.matches("a[href], button, input:not([type='hidden']), select, textarea, summary, [role='button'], [role='tab']")
        && (Math.round(box.width) < 44 || Math.round(box.height) < 44)) {
      const inline = element.matches("a") && style.display === "inline" && ownText(element.parentElement || element).length > ownText(element).length;
      const label = element.closest("label");
      const wrapped = label && label !== element && label.getBoundingClientRect().height >= 44;
      const outer = element.parentElement?.closest("a[href], button, label, [role='button']");
      const outerBox = outer?.getBoundingClientRect();
      if (!inline && !wrapped && !(outerBox && outerBox.width >= 44 && outerBox.height >= 44)) {
        add("touch-target", element, `${Math.round(box.width)}×${Math.round(box.height)}px`);
      }
    }

    // 7a. 同一按钮区不止一个主按钮（Ant Design：一个按钮区最多一个主按钮）。
    // 分体按钮（主按钮＋右侧下拉箭头，Ant Design Dropdown.Button）算一个：下拉箭头不计。
    const primaries = [...element.children].filter((child) => child.matches(".primary-btn, .btn--brand") && shown(child)
      && !child.matches('[aria-haspopup="menu"]'));
    if (primaries.length >= 2) add("multi-primary", element, primaries.map((child) => snippet(child) || "（无文字）").join(" / "));

    // 7. 卡片套卡片：有圆角、有边框或阴影、有底色的块里面又是同样的块。
    const radius = parseFloat(style.borderTopLeftRadius);
    const framed = (parseFloat(style.borderTopWidth) >= 1 && style.borderTopStyle !== "none") || style.boxShadow !== "none";
    const filled = (rgba(style.backgroundColor)?.[3] || 0) > 0.5;
    // DESIGN.md §5 例外：提示条、空状态占位、消息流里的消息卡（列表项）不算卡片。
    const exempt = element.matches('[role="alert"], [role="status"], [class*="alert"], [class*="notice"], [class*="banner"], '
      + '[class*="empty"], [class*="placeholder"]') || (element.tagName === "LI" && /^(UL|OL)$/.test(element.parentElement?.tagName || ""))
      // 对话框的直接子元素是对话框面板（dialog 本身做透明遮罩时），不是卡片。
      || element.parentElement?.tagName === "DIALOG";
    if (!exempt && !isControl(element) && element.tagName !== "DIALOG" && radius >= 6 && framed && filled && box.width >= 160 && box.height >= 60) {
      for (let parent = element.parentElement; parent && parent !== document.body; parent = parent.parentElement) {
        if (parent.tagName === "DIALOG") break;
        if (cards.has(parent)) { add("nested-card", element, `外层 ${part(parent)}`); break; }
      }
      cards.add(element);
    }
  }

  // 10. 看不见的勾选框/单选框（2026-12-03：全站 `input { appearance: none }` 去掉了原生外观，没自己画框的
  // 勾选框只剩一块透明区域——安装扩展的“我了解并允许以上访问”就是这样）。看得见的勾选框必须有原生外观，
  // 或自己画了边框/底色/阴影/伪元素。透明度为 0 的自定义开关不在 shown() 范围内。
  for (const input of scope.querySelectorAll("input[type='checkbox'], input[type='radio']")) {
    // 不按尺寸判断：没设宽高的勾选框去掉原生外观后是 0×0，正是最典型的看不见。
    // 只跳过有意隐藏的：display/visibility/透明度隐藏（自绘开关）、读屏专用的裁切。
    if (typeof input.checkVisibility === "function"
      ? !input.checkVisibility({ opacityProperty: true, visibilityProperty: true }) : !input.getClientRects().length) continue;
    const style = getComputedStyle(input);
    const box = input.getBoundingClientRect();
    if (style.clipPath !== "none" || style.clip !== "auto") continue;
    if (style.appearance !== "none" && style.webkitAppearance !== "none") continue;
    const border = ["Top", "Right", "Bottom", "Left"].some((side) => parseFloat(style[`border${side}Width`]) >= 0.5
      && style[`border${side}Style`] !== "none" && (rgba(style[`border${side}Color`])?.[3] || 0) > 0.2);
    const fill = (rgba(style.backgroundColor)?.[3] || 0) > 0.2 || style.backgroundImage !== "none";
    const shadow = style.boxShadow !== "none" || (style.outlineStyle !== "none" && parseFloat(style.outlineWidth) >= 1);
    const pseudo = ["::before", "::after"].some((name) => {
      const mark = getComputedStyle(input, name);
      return mark.content !== "none" && mark.content !== "normal" && mark.display !== "none";
    });
    if (!border && !fill && !shadow && !pseudo) add("invisible-control", input, `${input.type} 没有原生外观也没有自绘边框（${Math.round(box.width)}×${Math.round(box.height)}px）`);
  }

  // 8. 页面被撑出横向滚动。
  const root = document.documentElement;
  if (!scopeSelector && root.scrollWidth > root.clientWidth + 1) add("page-overflow", document.body, `页面宽 ${root.scrollWidth}px，屏幕宽 ${root.clientWidth}px`);

  // 9. 浏览器自带的 confirm/alert/prompt（由测试前注入的记录器统计）。
  for (const call of scopeSelector ? [] : window.__uiAuditNative || []) {
    counts["native-dialog"] = (counts["native-dialog"] || 0) + 1;
    if (counts["native-dialog"] <= MAX_EXAMPLES) findings.push({ rule: "native-dialog", selector: call.kind, text: call.message, detail: `window.${call.kind}()` });
  }
  return { findings, counts, viewport: { width: window.innerWidth, height: window.innerHeight }, mobile };
}
