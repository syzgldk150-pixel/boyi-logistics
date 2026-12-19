(() => {
  const root = document.querySelector('[data-monitoring-dashboard]');
  if (!root) return;
  const pageRoot = root.closest('.main-content');
  const pageFetch = window.ConsoleUI?.pageRequest ? window.ConsoleUI.pageRequest() : window.fetch.bind(window);
  const find = (name) => root.querySelector(`[data-monitoring-${name}]`);
  const els = {
    metrics: Array.from(root.querySelectorAll('[data-monitoring-metric]')),
    updated: find('updated'),
    systems: find('systems'), detailTitle: find('detail-title'), detailSubtitle: find('detail-subtitle'),
    items: find('items'), itemsStatus: find('items-status'), pagination: find('pagination'),
    pageLabel: find('page-label'), prev: find('prev'), next: find('next'), open: find('open'), reload: find('reload'),
    refresh: document.querySelector('[data-monitoring-refresh]'), agentStatus: find('agent-status'), more: find('more'),
    syncFlags: find('sync-flags'), sourceAlert: find('source-alert'), sourceSwitch: find('source-switch'),
    pendingMore: root.querySelector('[data-overview-pending-more]'),
    pendingMetric: root.querySelector('[data-overview-pending-metric]'),
    create: find('create'), createPanel: find('create-panel'),
    progress: find('progress'), skeleton: find('skeleton')
  };
  const feedback = window.BoyiFeedback || null;
  const createLabels = { 'ronghui:complaints_filed': '新增投诉', 'ronghui:appeals': '新增申诉' };
  // Cards by kind across both platforms (用户 2026-11-27): 工单 / 问题件 / 投诉·仲裁 / 调拨件 / 待确认 / 公告.
  // Each card sums only its own disjoint categories; a note lists the parts (韵达催单 is shown, never summed).
  const metricDefs = {
    'work': { label: '工单', tone: 'warning',
      sum: ['ronghui:work_response', 'ronghui:work_processing', 'yunda:work_orders'],
      note: [[['ronghui:work_response', 'ronghui:work_processing'], '融辉'], [['yunda:work_orders'], '韵达'],
        [['yunda:work_order_replies'], '催单']],
      hint: '融辉四个账号收到的待响应、待处理工单与韵达收到的工单；韵达催单待回复只列出，不计入合计' },
    'problems': { label: '问题件', tone: 'warning', sum: ['ronghui:problems', 'yunda:problems'],
      note: [[['ronghui:problems'], '融辉'], [['yunda:problems'], '韵达']],
      hint: '融辉收到且我方未回复的问题件与韵达发布给我的未完结问题件' },
    'complaints': { label: '投诉·仲裁', tone: 'warning',
      sum: ['ronghui:complaints_against', 'ronghui:complaints_filed', 'ronghui:appeals', 'yunda:arbitrations'],
      note: [[['ronghui:complaints_against', 'ronghui:complaints_filed'], '投诉'], [['ronghui:appeals'], '申诉'],
        [['yunda:arbitrations'], '仲裁']],
      hint: '融辉被投诉方与投诉方未完结投诉、融辉未完结申诉、韵达未结束仲裁' },
    'transfers': { label: '调拨件', tone: 'warning', sum: ['ronghui:orders', 'ronghui:pickups', 'yunda:transfers'],
      note: [[['ronghui:orders'], '待接单'], [['ronghui:pickups'], '代取件'], [['yunda:transfers'], '调拨件']],
      hint: '融辉“订单管理”等我方接的单、我方下单未揽收的代取件与韵达待接单的调拨件（待接单的后台会自动接单）' },
    'announcements': { label: '公告', tone: 'info', sum: ['ronghui:announcements'], note: [] }
  };
  const live = window.BoyiLiveRead;
  let itemRetryTimer, itemAttempt = 0, blocked = false;
  let latestSnapshotKey = '';
  let latestItemsSnapshotKey = '';
  let latestSnapshot = null;
  let activeCategory = null;
  let activeOpenUrl = '';
  let currentPage = 1;
  let displayedItemsKey = '';
  let itemsRequest = null;
  let itemsRequestSeq = 0;
  let disposed = false;
  // Message-center tabs: one source filter plus the customer-service “待确认” tab.
  let activeSource = 'all';
  let pendingState = { loading: Boolean(els.pendingMetric), available: false, total: null };
  let pendingActive = false;
  // There are no category tabs (2026-11-19): the list always merges the pending problems and every
  // category with messages, narrowed only by the 全部/韵达/融辉 switch. A metric card can still narrow it to
  // its own categories; a removable chip then shows that filter. “加载更多” reads the next page of every
  // category that has more.
  let allActive = true;
  let cardFilter = '';   // a metric card's key: the merged list shows only that card's categories
  let pendingItems = [];
  let latestAllKey = '';
  let allEntries = [];   // [{item, category}] read so far in the merged list
  // Inline replies to problem items (用户 2026-11-27): drafts survive re-renders and collapsing; while a card is
  // expanded the merged list is not redrawn (the next render waits), and a sent reply hides its form until the item leaves.
  const replyDrafts = new Map();   // itemKey -> {text, status, uuid, sending, error}
  const repliedItems = new Map();  // itemKey -> what was done (shown as is)
  const processedItems = new Map();  // action key -> “已响应”等
  let deferredRender = null;
  let lastFailures = [];
  let createSignature = '';
  let allPages = new Map(); // categoryKey -> {category, page, hasMore}

  function pageHidden() {
    return disposed || document.hidden || Boolean(pageRoot?.hidden);
  }

  function setText(el, text) {
    if (el && el.textContent !== String(text)) el.textContent = String(text);
  }

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) setText(node, text);
    return node;
  }

  function fmt(value) {
    return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value.toLocaleString('zh-CN') : '—';
  }

  function categoryKey(item) {
    return `${item?.system || ''}:${item?.category_id || ''}`;
  }

  function safeOpenUrl(value) {
    if (!value) return '';
    try {
      const url = new URL(value);
      const official = ['ronghuiwl.com', 'yunda56.com'].some((host) => url.hostname === host || url.hostname.endsWith(`.${host}`));
      // 韵达仲裁系统原页固定在 8090 端口；其他地址不允许端口。
      const portAllowed = !url.port || (url.hostname === 'kyzc.yunda56.com' && url.port === '8090');
      return url.protocol === 'https:' && official && !url.username && !url.password && portAllowed ? url.href : '';
    } catch (_) {
      return '';
    }
  }

  function setOpenUrl(value) {
    activeOpenUrl = safeOpenUrl(value);
    els.open.disabled = !activeOpenUrl;
    els.open.hidden = !activeOpenUrl;  // 合并列表没有单一原页时不显示，避免一个灰按钮占位
  }

  function setItemsStatus(text, status = '', stale = false) {
    setText(els.itemsStatus, text);
    els.itemsStatus.dataset.status = status;
    els.itemsStatus.dataset.stale = String(stale);
  }

  // 交互反馈（用户 2026-12-02：交互生硬）：列表为空时显示占位卡片，已有内容时保留并变浅、顶部细进度条；
  // 刷新时没变的卡片原样保留（展开的正文、滚动位置不丢），新出现的淡入；展开/收起有高度过渡；处理成功闪绿并弹提示。
  const motionOK = () => typeof Element.prototype.animate === 'function'
    && !window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;

  function animateHeight(node, from, to, after) {
    if (!motionOK()) { after?.(); return; }
    node.style.overflow = 'hidden';
    node.style.boxSizing = 'border-box';
    const animation = node.animate([{ height: `${from}px`, opacity: from ? 1 : 0 }, { height: `${to}px`, opacity: to ? 1 : 0 }],
      { duration: 200, easing: 'cubic-bezier(.2, .8, .2, 1)' });
    let finished = false;
    const done = () => {
      if (finished) return;
      finished = true;
      node.style.overflow = '';
      node.style.boxSizing = '';
      after?.();
    };
    animation.onfinish = done;
    animation.oncancel = done;
  }

  function animateOpen(detail) {
    if (!motionOK() || detail.hidden) return;
    animateHeight(detail, 0, detail.getBoundingClientRect().height);
  }

  // 收起时内容立刻移走（不留第二份表单），只用一块空白把高度平滑收回去。
  function animateClose(detail) {
    if (!motionOK() || detail.hidden) return;
    const height = detail.getBoundingClientRect().height;
    if (!height) return;
    const ghost = element('div', 'monitor-inline-ghost');
    ghost.setAttribute('aria-hidden', 'true');
    ghost.style.height = `${height}px`;
    detail.after(ghost);
    animateHeight(ghost, height, 0, () => ghost.remove());
  }

  function replay(node, className) {
    if (!motionOK()) return;
    node.classList.remove(className);
    void node.offsetWidth;  // 重新开始动画
    node.classList.add(className);
    node.addEventListener('animationend', () => node.classList.remove(className), { once: true });
  }

  function flashDone(row, text) {
    if (row?.isConnected) replay(row, 'is-just-done');
    if (text) feedback?.toast(text, { tone: 'success' });
  }

  // 换列表内容：键与内容都没变的卡片沿用原节点，新出现的卡片淡入。
  function swapItems(rows) {
    const old = new Map();
    Array.from(els.items.children).forEach((node) => {
      if (node.dataset.monitoringItemKey) old.set(node.dataset.monitoringItemKey, node);
    });
    const next = rows.map((row) => {
      const key = row.dataset.monitoringItemKey;
      const previous = key ? old.get(key) : null;
      if (previous && previous.dataset.signature && previous.dataset.signature === row.dataset.signature
          && !previous.classList.contains('is-expanded')) return previous;
      if (old.size && key && !old.has(key)) replay(row, 'is-entering');
      return row;
    });
    els.items.replaceChildren(...next);
  }

  function setItemsBusy(busy) {
    els.items.setAttribute('aria-busy', String(busy));
    const filled = els.items.childElementCount > 0;
    if (els.skeleton) els.skeleton.hidden = !(busy && !filled);
    if (els.progress) els.progress.hidden = !(busy && filled);
    els.reload.classList.toggle('is-busy', busy);
    els.reload.disabled = busy || !(allActive || activeCategory?.items_supported);
    els.prev.disabled = busy || currentPage <= 1;
    els.next.disabled = busy || els.next.dataset.hasMore !== 'true';
  }

  function setRefreshing(busy) {
    if (!els.refresh) return;
    els.refresh.disabled = busy;
    els.refresh.classList.toggle('is-loading', busy);
    els.refresh.setAttribute('aria-busy', String(busy));
  }

  async function fetchItemsJson(url, controller) {
    // Each category has its own deadline. Cancelling the tab still stops the whole group.
    const child = new AbortController();
    const abort = () => child.abort();
    controller.signal.addEventListener('abort', abort, { once: true });
    const timeout = setTimeout(abort, 55000);
    const slow = setTimeout(() => {
      if (itemsRequest?.controller === controller && !pageHidden()) setItemsStatus(live.slowText);
    }, 8000);
    try {
      const response = await pageFetch(url, { credentials: 'same-origin', signal: child.signal, cache: 'no-store' });
      const payload = await live.json(response);
      if (child.signal.aborted) throw live.failure(504);
      return payload;
    } finally {
      clearTimeout(timeout);
      clearTimeout(slow);
      controller.signal.removeEventListener('abort', abort);
    }
  }

  function retryItems(retry, load) {
    clearTimeout(itemRetryTimer);
    if (!retry) { itemAttempt = 0; return; }
    if (!pageHidden() && !blocked) itemRetryTimer = setTimeout(load, live.delays[itemAttempt++] || 60000);
  }

  function renderSummaryUnavailable(error, retry) {
    if (pageHidden()) return;
    blocked = !retry;
    latestSnapshot = null;
    latestSnapshotKey = latestAllKey = latestItemsSnapshotKey = '';
    allEntries = [];
    allPages.clear();
    activeCategory = null;
    clearItems();
    renderMetrics([]);
    setSyncFlags(null);
    setSourceAlert([]);
    setText(els.updated, retry ? '同步失败，正在重试' : '同步已暂停');
    if (els.updated) els.updated.dataset.status = 'error';
    els.agentStatus.hidden = false;
    const message = retry ? '监控数据暂时无法获取，正在重试。' : error.message;
    setText(els.detailSubtitle, activeSource === 'all' ? '韵达 · 融辉 全部待办，按时间排序' : `${shortSource('', activeSource)} 全部待办，按时间排序`);
    const notice = els.agentStatus.querySelector('.notice-copy span');
    setText(notice, message);
    if (notice && error.status === 401) {
      const login = element('a', 'text-link', '重新登录');
      login.href = '/login';
      notice.append(' ', login);
    }
    if (els.refresh) els.refresh.hidden = blocked;
    els.reload.hidden = blocked;
    if (els.more) els.more.hidden = true;
    if (els.create) { els.create.replaceChildren(); createSignature = ''; }
    if (els.createPanel) { els.createPanel.hidden = true; els.createPanel.replaceChildren(); }
    els.systems.replaceChildren(element('span', 'monitor-total', '待办总数 —'));
    if (pendingActive) {
      root.dispatchEvent(new CustomEvent('overview:pending-render', { detail: { list: els.items, status: els.itemsStatus } }));
    } else {
      renderAll([retry ? '暂时无法读取各平台消息。' : message]);
    }
  }

  function setSourceAlert(lines, status = '') {
    if (!els.sourceAlert) return;
    const text = lines.filter(Boolean).join('；');
    setText(els.sourceAlert, text);
    els.sourceAlert.dataset.status = status;
    els.sourceAlert.hidden = !text;
  }

  function sourceTag(label, system) {
    const tag = element('span', 'monitor-source-tag', label || system || '来源');
    tag.dataset.system = system || '';
    return tag;
  }


  function sourcePendingItems() {
    return pendingItems.filter((item) => activeSource === 'all' || (item.platform === 'yunda' ? 'yunda' : 'ronghui') === activeSource);
  }

  function allTabCount(shown) {
    if (pendingState.loading || !latestSnapshot || latestSnapshot.systems.some((system) =>
      (activeSource === 'all' || activeSource === system.system) && ['partial', 'error', 'auth_required'].includes(system.status))) return null;
    if (pendingState.available && (pendingState.total === null ||
        (activeSource !== 'all' && pendingState.total > pendingItems.length))) return null;
    const counts = shown.map((item) => item.count);
    if (pendingState.available) counts.push(activeSource === 'all' ? pendingState.total : sourcePendingItems().length);
    return counts.every((value) => typeof value === 'number') ? counts.reduce((sum, value) => sum + value, 0) : null;
  }




  function shortSource(label, system) {
    if (system === 'yunda') return '韵达';
    if (system === 'ronghui') return '融辉';
    return String(label || system || '').split(' ')[0];
  }

  function allCategories(snapshot) {
    return (Array.isArray(snapshot?.systems) ? snapshot.systems : []).flatMap((system) =>
      (Array.isArray(system.categories) && !system.stale && !['error', 'auth_required'].includes(system.status)
        ? system.categories : []).filter((item) => !item.stale).map((item) => ({
        ...item, count: item.status === 'partial' ? null : item.count,
        items_supported: item.items_supported && !['error', 'auth_required'].includes(item.status),
        system: system.system, source_label: system.label || system.system,
        source_status: system.status, source_message: system.message, source_updated_at: system.updated_at,
        stale: Boolean(item.stale || system.stale || snapshot.stale)
      }))
    );
  }

  function renderMetrics(categories) {
    const byId = new Map(categories.map((item) => [item.category_id, item]));
    els.metrics.forEach((node) => {
      const def = metricDefs[node.dataset.monitoringMetric];
      if (!def) return;
      const sumOf = (ids) => {
        const counts = ids.map((id) => byId.get(id)?.count);
        return counts.every((value) => typeof value === 'number') ? counts.reduce((sum, value) => sum + value, 0) : null;
      };
      const total = sumOf(def.sum);
      setText(node.querySelector('[data-monitoring-metric-value]'), fmt(total));
      node.dataset.tone = def.tone && total > 0 ? def.tone : 'neutral';
      if (def.note.length) {
        setText(node.querySelector('[data-monitoring-metric-note]'),
          def.note.map(([ids, label]) => `${label} ${fmt(sumOf(ids))}`).join(' · '));
      }
      if (def.hint) node.title = def.hint;
      const active = !pendingActive && allActive && cardFilter === node.dataset.monitoringMetric;
      node.classList.toggle('is-active', active);
      node.setAttribute('aria-pressed', String(active));
    });
    els.pendingMetric?.classList.toggle('is-active', pendingActive);
  }

  function selectCategory(item) {
    if (!item) return;
    if (pendingActive || allActive || categoryKey(item) !== categoryKey(activeCategory)) { clearItems(); currentPage = 1; }
    pendingActive = false;
    allActive = false;
    cardFilter = '';
    if (els.pendingMore) els.pendingMore.hidden = true;
    activeCategory = item;
    if (els.more) els.more.hidden = true;
    renderTabs(latestSnapshot, allCategories(latestSnapshot));
    renderMetrics(allCategories(latestSnapshot));
    fetchItems();
  }

  // Only consume pages supplied with this exact response. Manual reads,
  // category changes, retries and pagination always make fresh requests.
  function firstPage(pages, category, page) {
    if (page !== 1 || !pages || category.count == null) return null;
    const value = pages[category.category_id];
    if (value?.ok !== true || value.status !== 'ok' || value.stale || value.cached ||
        value.system !== category.system || value.category_id !== category.category_id ||
        value.updated_at !== category.source_updated_at || value.page !== 1 || value.page_size !== 20 ||
        value.total !== category.count || !Array.isArray(value.items) ||
        value.items.length !== Math.min(value.total, 20) || value.has_more !== (value.total > 20)) return null;
    return value;
  }

  function renderSnapshot(snapshot, pages) {
    if (pageHidden()) return;
    if (!Array.isArray(snapshot?.systems) || !snapshot.systems.length || snapshot.stale) throw live.failure(502);
    const key = JSON.stringify(snapshot);
    if (key === latestSnapshotKey) return;
    latestSnapshotKey = key;
    latestSnapshot = snapshot;
    els.agentStatus.hidden = true;
    const updated = snapshot.updated_at ? `最后同步 ${snapshot.updated_at}` : '等待同步';
    setText(els.updated, updated);
    if (els.updated) els.updated.dataset.status = snapshot.stale ? 'stale' : 'ok';
    const categories = allCategories(snapshot);
    if (snapshot.systems.some((row) => row.stale || ['partial', 'error', 'auth_required'].includes(row.status))) {
      clearItems();
      allEntries = [];
      allPages.clear();
    }
    const previousKey = categoryKey(activeCategory);
    const sourceCategories = categories.filter((item) => activeSource === 'all' || item.system === activeSource);
    activeCategory = pendingActive || allActive ? null : sourceCategories.find((item) => categoryKey(item) === previousKey) || null;
    if (!pendingActive && !allActive && !activeCategory) allActive = true;
    renderTabs(snapshot, categories);
    const alerts = (Array.isArray(snapshot.systems) ? snapshot.systems : [])
      .filter((system) => system.status === 'error' || system.status === 'auth_required' || system.stale || (system.message && system.status !== 'ok'))
      .map((system) => [system.label || system.system, system.message || system.status_label, system.stale ? '缓存已过期' : '']
        .filter(Boolean).join(' · '));
    setSourceAlert(alerts, alerts.length ? 'warning' : '');
    setSyncFlags(snapshot);
    renderMetrics(categories);
    if (window.feather) window.feather.replace();
    if (pendingActive) {
      root.dispatchEvent(new CustomEvent('overview:pending-render', { detail: { list: els.items, status: els.itemsStatus } }));
      return;
    }
    if (allActive || !activeCategory) {
      const allKey = JSON.stringify([snapshot.updated_at, activeSource, cardFilter]);
      if (allKey !== latestAllKey) { latestAllKey = allKey; fetchAll(false, pages); }
      return;
    }
    if (categoryKey(activeCategory) !== previousKey) {
      currentPage = 1;
      clearItems();
    }
    const itemsSnapshotKey = JSON.stringify([snapshot.updated_at, activeCategory, currentPage]);
    if (itemsSnapshotKey !== latestItemsSnapshotKey) {
      latestItemsSnapshotKey = itemsSnapshotKey;
      fetchItems(false, pages);
    }
  }

  function setSyncFlags(snapshot) {
    if (!els.syncFlags) return;
    const flags = [snapshot?.stale ? '缓存已过期' : '', snapshot?.refreshing ? '后台刷新中' : ''].filter(Boolean);
    setText(els.syncFlags, flags.join(' · '));
    els.syncFlags.hidden = !flags.length;
  }

  function renderTabs(snapshot, categories) {
    const visible = categories.filter((item) => activeSource === 'all' || item.system === activeSource);
    const shown = visible.filter((item) => item.count !== 0);
    const nodes = [];
    const total = allTabCount(shown);
    if (allActive && cardFilter) {
      const chip = element('button', 'monitor-filter-chip');
      chip.type = 'button';
      chip.dataset.monitoringClearFilter = '';
      chip.title = '显示全部消息';
      chip.append(element('span', '', metricDefs[cardFilter]?.label || '分类'), element('span', 'monitor-filter-chip-x', '×'));
      nodes.push(chip);
    } else if (allActive) {
      nodes.push(element('span', 'monitor-total', total === null ? '待办总数 —' : `共 ${fmt(total)} 条待办`));
    } else {
      // A metric card narrowed the list; the chip says to what and clears it.
      const chip = element('button', 'monitor-filter-chip');
      chip.type = 'button';
      chip.dataset.monitoringClearFilter = '';
      chip.title = '显示全部消息';
      const label = pendingActive ? '待确认 · 客服问题件'
        : `${shortSource(activeCategory?.source_label, activeCategory?.system)} · ${activeCategory?.title || '消息分类'}`;
      chip.append(element('span', '', label), element('span', 'monitor-filter-chip-x', '×'));
      nodes.push(chip);
    }
    if (snapshot && !snapshot.systems?.length) nodes.push(element('p', 'monitor-empty', '当前没有可读取的消息来源。'));
    els.systems.replaceChildren(...nodes);
    // 分类自带的原页工具栏（融辉投诉方登记/申诉登记“新增”、韵达工单“接单”）收成标题栏的次级“新建”菜单
    // （frontend-spec 70 §5，2026-12-01）；只列该分类在当前来源与卡片筛选下可见、且原页允许的动作。
    const cardIds = cardFilter ? metricDefs[cardFilter]?.sum || [] : null;
    if (els.create && window.OriginalPageActions) {
      const entries = visible.filter((item) => item.actions && (!cardIds || cardIds.includes(item.category_id)))
        .flatMap((item) => (Array.isArray(item.actions.specs) ? item.actions.specs : []).filter((spec) => !spec.blocked).map((spec) => {
          const short = createLabels[item.category_id];
          return { category: item, spec, label: short && spec.label === '新增' ? short : `${shortSource('', item.system)}${spec.label}` };
        }));
      const signature = JSON.stringify(entries.map(({ category, spec, label }) => [categoryKey(category), opKey(spec), label, category.actions.account_id]));
      if (signature !== createSignature) {
        createSignature = signature;
        if (expandedEntry?.create && !collapseItem({ focus: false })) createSignature = '';
        els.create.replaceChildren(...(entries.length ? [menuWrap('新建', 'monitor-action-btn monitor-create-toggle', entries, openCreate)] : []));
      }
    }
    els.sourceSwitch?.querySelectorAll('[data-source]').forEach((button) => {
      const active = button.dataset.source === activeSource;
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-pressed', String(active));
    });
  }

  function openCreate({ category, spec }, trigger) {
    // 新建表单在消息流顶部展开，仍不跳页、不弹窗；与消息卡共用“同一时间只展开一处”。
    const panel = els.createPanel;
    if (!panel) return;
    const operation = `create|${categoryKey(category)}|${opKey(spec)}`;
    if (expandedEntry?.operation === operation) { collapseItem(); return; }
    if (expandedEntry && !collapseItem({ focus: false })) return;
    expandedEntry = { key: operation, row: null, detail: panel, trigger, operation, create: true };
    trigger.setAttribute('aria-controls', panel.id);
    panel.hidden = false;
    const draft = actionDrafts.get(operation) || {};
    actionDrafts.set(operation, draft);
    const actions = category.actions;
    window.OriginalPageActions.openInline(panel, spec, { platform: actions.platform, account_id: actions.account_id, item: actions.item },
      () => { actionDrafts.delete(operation); fetchSummary(true); },
      { draft, onClose: () => { if (expandedEntry?.operation === operation) collapseItem(); } });
    panel.scrollIntoView({ block: 'nearest' });
    focusFirstField(panel);
  }

  function selectPending() {
    if (!pendingState.available) return;
    clearItems();
    cardFilter = '';
    pendingActive = true;
    allActive = false;
    activeCategory = null;
    renderTabs(latestSnapshot, allCategories(latestSnapshot));
    renderMetrics(allCategories(latestSnapshot));
    setText(els.detailSubtitle, '问题件处理 · 等待回复的问题件，按等待时间排序');
    setItemsStatus('正在读取待确认问题件…');
    if (els.pendingMore) els.pendingMore.hidden = false;
    if (els.more) els.more.hidden = true;
    root.dispatchEvent(new CustomEvent('overview:pending-render', { detail: { list: els.items, status: els.itemsStatus } }));
  }

  function dropExpandedCard() {
    // 列表整个替换（换来源/筛选/分页）时先收起展开的卡片；草稿保留，发送中的回复结果仍会记到 repliedItems。
    if (!expandedEntry || expandedEntry.create) return;
    releaseReply();
    const { row, detail } = expandedEntry;
    expandedEntry = null;
    detail.replaceChildren();
    detail.hidden = true;
    syncExpanded(row, false);
  }

  function clearItems() {
    clearTimeout(itemRetryTimer);
    dropExpandedCard();
    deferredRender = null;
    itemsRequest?.controller.abort();
    itemsRequest = null;
    itemsRequestSeq += 1;
    displayedItemsKey = '';
    els.items.replaceChildren();
    els.pagination.hidden = true;
    els.next.dataset.hasMore = 'false';
    setOpenUrl('');
    setItemsBusy(false);
  }

  // 主次（用户 2026-11-28）：记录当前状态下“轮到我做”的那一个动作是主按钮；待我处理的记录左侧标色。
  // 列表不分组、不折叠（用户 2026-11-28），仍按时间倒序。
  // 只看原页按钮本身是否可用（spec.blocked 由 shared/original_page_actions.py 按原页规则给出），不另猜状态。
  const primaryOperations = [
    'work_order:respond', 'work_order:finish', 'complaint_against:reply',
    'cssp:prompt_resp', 'cssp:first_reply', 'cssp:reply_handling', 'cssp:statement',
    'cssp_cui:reply', 'transfer:accept', 'order:accept', 'arbitration:redeclare'
  ];

  function primarySpec(item) {
    const specs = Array.isArray(item?.actions?.specs) ? item.actions.specs : [];
    return specs.find((spec) => !spec.blocked && primaryOperations.includes(`${spec.kind}:${spec.operation}`)) || null;
  }

  // 本身就是“收到、等我处理”的分类（收到的工单、催单、问题件、被投诉、待接单调拨件）；投诉方登记、申诉、代取件、
  // 仲裁等是“等对方处理”，其中仲裁“退单,可继续申报”等有主按钮时也算待我处理。
  const attentionCategories = [
    'ronghui:work_response', 'ronghui:work_processing', 'ronghui:problems', 'ronghui:complaints_against',
    'yunda:work_orders', 'yunda:work_order_replies', 'yunda:problems', 'yunda:transfers', 'ronghui:orders'
  ];

  function needsMe(item, category) {
    return attentionCategories.includes(category?.category_id)
      || Boolean(item?.reply && typeof item.reply === 'object' && !repliedItems.has(replyKey(item))) || Boolean(primarySpec(item));
  }

  function kindLabel(category) {
    // “仲裁 · 未结束”之类的分类名只留类别，状态单独显示。
    return String(category?.title || '消息').split(/\s*·\s*/)[0];
  }

  // ---- 消息卡与卡片内原位展开（frontend-spec 70，2026-12-01）----
  // 每张卡：[状态][平台]……[未读点][时间][展开箭头] / 标题 / 一句正文 / 运单上下文 / [稍后][更多][主操作][原页]。
  // 点主操作或卡片空白处，处理区在这张卡里展开；同一时间只展开一条，Esc 或“收起”收起并把焦点还给触发按钮。
  // 处理区复用原有表单：问题件 ProblemReplyForm，其余 OriginalPageActions.openInline（字段、校验、请求不变）。
  // 收起时销毁表单，草稿留在 replyDrafts / actionDrafts；展开期间列表不重绘，收起后再画。
  let expandedEntry = null;   // {key, row, detail, trigger, operation, replyKey}
  const actionDrafts = new Map();  // `${itemKey}|${kind:operation}` -> {values, requestId}
  const snoozed = new Set();       // 本页点了“稍后”的条目：排到列表末尾；只在本页，刷新页面后恢复
  let detailSeq = 0;

  function itemKeyOf(item, category) {
    return `${category?.system || ''}:${category?.category_id || ''}:${item?.id ?? ''}`;
  }

  function opKey(spec) {
    return `${spec.kind}:${spec.operation}`;
  }

  function visibleSpecs(item) {
    // 原页会拦下的按钮不显示（原页是点了才提示，结果相同）；只列当前状态允许的动作。
    if (!window.OriginalPageActions || !item?.actions || typeof item.actions !== 'object') return [];
    return (Array.isArray(item.actions.specs) ? item.actions.specs : []).filter((spec) => !spec.blocked);
  }

  function canReply(item) {
    return Boolean(item?.reply && typeof item.reply === 'object' && window.ProblemReplyForm && !repliedItems.has(replyKey(item)));
  }

  function actionStatusKey(item) {
    return `${item.actions.platform}:${item.actions.account_id}:${item.actions.item?.external_id || item.id}`;
  }

  function platformTag(system, label) {
    const tag = element('span', 'monitor-platform-tag');
    tag.dataset.system = system || '';
    tag.append(element('span', 'monitor-platform-dot'), document.createTextNode(shortSource(label, system) || '来源'));
    return tag;
  }

  function textButton(className, text, title) {
    const button = element('button', `monitor-card-text ${className}`, text);
    button.type = 'button';
    if (title) button.title = title;
    return button;
  }

  function closeMenus(except = null) {
    root.querySelectorAll('.monitor-more-menu:not([hidden])').forEach((menu) => {
      if (menu === except) return;
      menu.hidden = true;
      menu.parentElement?.querySelector('[aria-haspopup="menu"]')?.setAttribute('aria-expanded', 'false');
    });
  }

  function menuWrap(label, buttonClass, entries, onPick) {
    // “更多”与“新建”的下拉：真实动作逐项列出，选中后在卡片（或消息流顶部）展开。
    const wrap = element('div', 'monitor-menu-wrap');
    const toggle = element('button', buttonClass, label);
    toggle.type = 'button';
    toggle.setAttribute('aria-haspopup', 'menu');
    toggle.setAttribute('aria-expanded', 'false');
    const menu = element('div', 'monitor-more-menu');
    menu.setAttribute('role', 'menu');
    menu.hidden = true;
    entries.forEach((entry) => {
      const option = element('button', 'action-button is-quiet monitor-menu-item', entry.label);
      option.type = 'button';
      option.setAttribute('role', 'menuitem');
      option.dataset.operation = entry.spec.operation;
      option.addEventListener('click', () => {
        menu.hidden = true;
        toggle.setAttribute('aria-expanded', 'false');
        onPick(entry, toggle);
      });
      menu.append(option);
    });
    toggle.addEventListener('click', () => {
      const open = menu.hidden;
      closeMenus(menu);
      menu.hidden = !open;
      toggle.setAttribute('aria-expanded', String(open));
      if (open) menu.querySelector('button')?.focus();
    });
    wrap.append(toggle, menu);
    return wrap;
  }

  function createMessageItem(item, expandedDetails, category = activeCategory) {
    const attention = needsMe(item, category);
    const key = itemKeyOf(item, category);
    const row = element('li', `monitor-item monitor-card${attention ? ' is-attention' : ''}`);
    row.dataset.sortTime = String(item.occurred_at || '');
    row.dataset.monitoringItemKey = key;
    row.dataset.system = category?.system || '';
    if (snoozed.has(key)) row.classList.add('is-snoozed');
    const title = item.title || '消息';
    const detailId = `monitor-detail-${++detailSeq}`;
    const replyable = canReply(item);
    const specs = visibleSpecs(item);
    const primary = replyable ? null : primarySpec(item);
    const expandable = replyable || specs.length > 0;
    const defaultOperation = replyable ? 'reply' : primary ? opKey(primary) : specs[0] ? opKey(specs[0]) : '';

    // 第一行：状态、平台；右侧未读点、时间、展开箭头。
    const head = element('div', 'monitor-item-head');
    const status = element('span', 'monitor-item-status', item.status_label || '状态未确认');
    // 仲裁按韵达原页图例上色（Agent 给出 status_tone）：退单/中心不受理 红、结算审核通过 绿；罚款金额>5000 另加橙色标签。
    const platformTone = ['danger', 'success'].includes(item.status_tone) ? item.status_tone : '';
    status.dataset.tone = platformTone || (attention ? 'attention' : 'neutral');
    head.append(status, platformTag(category?.system, category?.source_label));
    if (item.large_amount === true) {
      const amount = element('span', 'monitor-item-status', '罚款金额>5000');
      amount.dataset.tone = 'amount';
      head.append(amount);
    }
    const aside = element('div', 'monitor-item-aside');
    if (attention) {
      const dot = element('span', 'monitor-item-unread');
      dot.setAttribute('role', 'img');
      dot.title = '待我处理';
      dot.setAttribute('aria-label', '待我处理');
      aside.append(dot);
    }
    aside.append(element('span', 'monitor-item-time', item.occurred_at || '时间未提供'));
    if (expandable) {
      const chevron = element('button', 'monitor-item-chevron');
      chevron.type = 'button';
      chevron.setAttribute('aria-controls', detailId);
      chevron.setAttribute('aria-expanded', 'false');
      chevron.setAttribute('aria-label', `展开处理：${title}`);
      const icon = element('i');
      icon.setAttribute('data-feather', 'chevron-down');
      chevron.append(icon);
      chevron.addEventListener('click', () => toggleItem(row, item, category, defaultOperation, chevron, true));
      aside.append(chevron);
    }
    head.append(aside);
    row.append(head, element('div', 'monitor-item-title', title));

    const body = element('div', 'monitor-item-body');
    const content = String(item.content || '').trim();
    if (!content) {
      body.append(element('p', 'monitor-item-content is-empty', '原系统未提供消息正文。'));
    } else if (content !== title && content.length <= 120 && !content.includes('\n')) {
      body.append(element('p', 'monitor-item-content', content));
    } else if (content !== title) {
      const details = element('details');
      details.dataset.itemId = String(item.id || '');
      details.open = expandedDetails.has(String(item.id || ''));
      const summary = element('summary', 'monitor-item-summary');
      summary.title = '展开或收起完整正文';  // 展开后预览文字隐藏，摘要仍要有名称
      summary.append(element('span', 'monitor-item-preview', content), element('span', 'monitor-item-hint', '展开查看完整正文'));
      details.append(summary, element('p', 'monitor-item-content', content));
      body.append(details);
    }
    if (item.waybill_no) {
      // 运单 / 类型上下文。
      const context = element('div', 'monitor-item-meta');
      context.append(element('span', 'monitor-item-waybill', `运单 ${item.waybill_no}`), element('span', 'monitor-item-type', kindLabel(category)));
      body.append(context);
    }
    row.append(body);

    // 底部：左边类别；右边固定顺序 稍后 → 更多 → 主操作 → 原页。
    const foot = element('div', 'monitor-item-foot');
    const kind = element('span', 'monitor-item-kind', `${kindLabel(category)} · ${item.status_label || '状态未确认'}`);
    kind.dataset.system = category?.system || '';
    if (item.source_label) kind.title = item.source_label;
    foot.append(kind);
    const ops = element('div', 'monitor-card-actions');
    const later = textButton('monitor-card-later', snoozed.has(key) ? '恢复' : '稍后',
      '本页暂时移到列表末尾，不改变原系统状态；刷新页面后恢复');
    later.addEventListener('click', () => snooze(row, key, later));
    ops.append(later);
    const others = specs.filter((spec) => !primary || opKey(spec) !== opKey(primary));
    if (others.length) {
      ops.append(menuWrap('更多', 'monitor-card-text monitor-card-more',
        others.map((spec) => ({ spec, label: spec.label })),
        ({ spec }, toggle) => expandItem(row, item, category, opKey(spec), toggle)));
    }
    if (replyable) {
      const toggle = element('button', 'monitor-reply-toggle action-button is-primary monitor-card-primary', '回复');
      toggle.type = 'button';
      toggle.setAttribute('aria-label', `回复问题件：${item.title || item.waybill_no || ''}`);
      toggle.setAttribute('aria-controls', detailId);
      toggle.setAttribute('aria-expanded', 'false');
      toggle.addEventListener('click', () => toggleItem(row, item, category, 'reply', toggle));
      ops.append(toggle);
    } else if (primary) {
      const button = element('button', 'action-button is-primary monitor-card-primary', primary.label);
      button.type = 'button';
      button.dataset.operation = primary.operation;
      button.setAttribute('aria-controls', detailId);
      button.setAttribute('aria-expanded', 'false');
      button.addEventListener('click', () => toggleItem(row, item, category, opKey(primary), button));
      ops.append(button);
    }
    const openUrl = safeOpenUrl(item.open_url);
    if (openUrl) {
      const link = element('a', 'monitor-item-link monitor-card-text');
      link.href = openUrl;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      link.title = '在原系统中打开这条记录';
      link.setAttribute('aria-label', `在原系统中打开：${title}`);
      link.append(document.createTextNode('原页'));
      const icon = element('i');
      icon.setAttribute('data-feather', 'arrow-up-right');
      link.append(icon);
      ops.append(link);
    }
    foot.append(ops);
    row.append(foot);
    if (item.reply && typeof item.reply === 'object' && repliedItems.has(replyKey(item))) {
      status.replaceChildren(document.createTextNode('已回复'));
      status.dataset.tone = 'done';
      row.append(element('p', 'monitor-reply-done', repliedItems.get(replyKey(item))));
    }
    if (item.actions && typeof item.actions === 'object' && processedItems.has(actionStatusKey(item))) {
      status.replaceChildren(document.createTextNode(processedItems.get(actionStatusKey(item))));
      status.dataset.tone = 'done';
    }
    // 刷新时据此判断能否沿用原卡片（数据、类别、稍后、已回复/已处理都一样才沿用）。
    row.dataset.signature = JSON.stringify([item, category ? [category.system, category.category_id, category.source_label, category.title] : null,
      snoozed.has(key), attention, item.reply && typeof item.reply === 'object' ? repliedItems.get(replyKey(item)) || '' : '',
      item.actions && typeof item.actions === 'object' ? processedItems.get(actionStatusKey(item)) || '' : '']);

    const detail = element('div', 'monitor-inline');
    detail.id = detailId;
    detail.dataset.inlineDetail = '';
    detail.hidden = true;
    row.append(detail);
    if (expandable) {
      row.classList.add('is-expandable');
      // 点卡片空白处展开（按钮、链接、正文展开、处理区本身不算）。
      row.addEventListener('click', (event) => {
        if (!row.classList.contains('is-expandable')) return;
        if (event.target.closest('button, a, input, select, textarea, label, summary, [data-inline-detail], .monitor-more-menu')) return;
        if (window.getSelection?.().toString()) return;
        toggleItem(row, item, category, defaultOperation,
          row.querySelector('.monitor-card-primary') || row.querySelector('.monitor-item-chevron'), true);
      });
    }
    return row;
  }

  function snooze(row, key, button) {
    if (expandedEntry?.row === row) collapseItem({ focus: false });
    if (snoozed.has(key)) {
      snoozed.delete(key);
      row.classList.remove('is-snoozed');
      button.textContent = '稍后';
      if (expandedEntry) return;  // 展开期间不重排，收起后按时间重画
      renderAll(lastFailures);
      return;
    }
    snoozed.add(key);
    row.classList.add('is-snoozed');
    button.textContent = '恢复';
    els.items.append(row);
    replay(row, 'is-entering');
    button.focus();
  }

  function syncExpanded(row, open) {
    row.classList.toggle('is-expanded', open);
    row.querySelectorAll('[aria-controls]').forEach((node) => node.setAttribute('aria-expanded', String(open)));
    const chevron = row.querySelector('.monitor-item-chevron');
    if (chevron) {
      const title = row.querySelector('.monitor-item-title')?.textContent || '';
      chevron.setAttribute('aria-label', `${open ? '收起' : '展开处理'}：${title}`);
    }
  }

  function toggleItem(row, item, category, operation, trigger, anyOperation = false) {
    // 再点同一个主操作 / 箭头 / 卡片空白处收起；点另一个动作则在同一张卡里切换。
    if (expandedEntry?.row === row && (anyOperation || expandedEntry.operation === operation)) { collapseItem(); return; }
    expandItem(row, item, category, operation, trigger);
  }

  function expandItem(row, item, category, operation, trigger) {
    closeMenus();
    if (expandedEntry && expandedEntry.row !== row && !collapseItem({ focus: false })) return;
    if (expandedEntry?.row === row) {
      if (!releaseReply()) return;
      renderDetail(row, item, category, operation);
      focusFirstField(expandedEntry.detail);
      return;
    }
    const detail = row.querySelector('[data-inline-detail]');
    if (!detail) return;
    expandedEntry = { key: row.dataset.monitoringItemKey, row, detail, operation, replyKey: item.reply ? replyKey(item) : '',
      trigger: trigger || row.querySelector('.monitor-card-primary') || row.querySelector('.monitor-item-chevron') };
    detail.hidden = false;
    syncExpanded(row, true);
    renderDetail(row, item, category, operation);
    animateOpen(detail);
    focusFirstField(detail);
  }

  function focusFirstField(container) {
    const field = container.querySelector('textarea:not([readonly]), input:not([readonly]):not([type="hidden"]), select');
    (field || container.querySelector('button'))?.focus({ preventScroll: false });
  }

  function renderDetail(row, item, category, operation) {
    const { detail } = expandedEntry;
    expandedEntry.operation = operation;
    const specs = visibleSpecs(item);
    const choices = [...(canReply(item) ? [{ op: 'reply', label: '回复', operation: 'reply' }] : []),
      ...specs.map((spec) => ({ op: opKey(spec), label: spec.label, operation: spec.operation, spec }))];
    const nodes = [];
    if (choices.length > 1) {
      // 动作切换：只显示当前状态允许的动作（frontend-spec 70c）。
      const tabs = element('div', 'monitor-inline-tabs');
      tabs.setAttribute('role', 'group');
      tabs.setAttribute('aria-label', '处理动作');
      choices.forEach((choice) => {
        const tab = element('button', 'monitor-inline-tab', choice.label);
        tab.type = 'button';
        tab.dataset.operation = choice.operation;
        tab.setAttribute('aria-pressed', String(choice.op === operation));
        if (choice.op === operation) tab.classList.add('is-active');
        tab.addEventListener('click', () => {
          if (choice.op === expandedEntry?.operation) return;
          if (!releaseReply()) return;
          renderDetail(row, item, category, choice.op);
          focusFirstField(detail);
        });
        tabs.append(tab);
      });
      tabs.append(element('span', 'monitor-inline-hint', '仅显示当前状态允许的动作'));
      nodes.push(tabs);
    }
    const slot = element('div', 'monitor-inline-slot');
    nodes.push(slot);
    detail.replaceChildren(...nodes);
    if (operation === 'reply') {
      const key = replyKey(item);
      const draft = replyDrafts.get(key) || { values: window.ProblemReplyForm.freshDraft(item.reply.form), uuid: '' };
      draft.open = true;
      replyDrafts.set(key, draft);
      expandedEntry.replyKey = key;
      slot.before(problemFiles(item));
      slot.before(aiSuggestion(item));
      slot.append(replyForm(item, key, draft));
      return;
    }
    const spec = specs.find((candidate) => opKey(candidate) === operation);
    if (!spec) { slot.append(element('p', 'monitor-inline-hint', '这个动作当前不可用，请刷新后再试。')); return; }
    const statusKey = actionStatusKey(item);
    const draftKey = `${row.dataset.monitoringItemKey}|${operation}`;
    const draft = actionDrafts.get(draftKey) || {};
    actionDrafts.set(draftKey, draft);
    const context = { platform: item.actions.platform, account_id: item.actions.account_id, item: item.actions.item };
    window.OriginalPageActions.openInline(slot, spec, context, (done) => {
      actionDrafts.delete(draftKey);
      processedItems.set(statusKey, `已${done.label}`);
      const status = row.querySelector('.monitor-item-status');
      if (status) { status.replaceChildren(document.createTextNode(`已${done.label}`)); status.dataset.tone = 'done'; }
      flashDone(row, `已${done.label}${item.waybill_no ? ` · 运单 ${item.waybill_no}` : ''}`);
    }, { draft, onClose: () => { if (expandedEntry?.detail === detail && expandedEntry.operation === operation) collapseItem(); } });
  }

  // 问题件图片（用户 2026-12-01）：展开问题件时按客服页同一只读详情接口读取一次附件，图片经同源预览显示在卡片内；
  // 附件解析规则在 problem_attachments.js（客服页共用）。读取失败写明原因并可重试，不影响回复。
  const problemFileCache = new Map();  // replyKey -> {state: 'loading'|'ok'|'error', items, error}

  // AI 建议回复（用户 2026-12-02）：与客户服务共用 problem_ai.js 同一个组件和接口；起草的回复填进空的回复框，
  // 发送时带上建议编号。展开期间重绘沿用同一结果，收起再打开时由服务端核对变化并复用建议。
  const aiControllers = new Map();  // replyKey -> ProblemAI controller

  function aiSuggestion(item) {
    const box = element('section', 'monitor-ai');
    const key = replyKey(item);
    const replyBox = () => box.parentElement?.querySelector('.monitor-reply .reply-form-text');
    const existing = aiControllers.get(key);
    if (existing) { existing.attach(box); return box; }
    const reply = item.reply;
    aiControllers.set(key, window.ProblemAI.mount(box, {
      platform: reply.platform, account_id: reply.account_id,
      external_id: reply.external_id, source_direction: reply.source_direction,
      waybill_no: reply.waybill_no, registered_at: reply.registered_at,
    }, {
      fetch: pageFetch,
      replyText: () => replyDrafts.get(key)?.values.reply_text || '',
      fillReply: (text, explicit) => {
        const draft = replyDrafts.get(key);
        if (!draft) return;
        draft.values.reply_text = text;
        const area = replyBox();
        if (area) { area.value = text; area.dispatchEvent(new Event('input', { bubbles: true })); }
        draft.autoFilled = explicit ? null : text;
      },
    }));
    return box;
  }

  function problemFiles(item) {
    const box = element('section', 'monitor-problem-files');
    box.setAttribute('aria-label', '问题件附件');
    const key = replyKey(item);
    const paint = () => {
      if (!box.isConnected && box.childElementCount) return;
      const entry = problemFileCache.get(key);
      const head = element('div', 'monitor-problem-files-head');
      head.append(element('span', 'monitor-problem-files-title', '问题件附件'));
      if (!entry || entry.state === 'loading') {
        head.append(element('span', 'monitor-inline-hint', '正在读取原平台附件…'));
        box.replaceChildren(head);
        return;
      }
      if (entry.state === 'error') {
        head.append(element('span', 'monitor-problem-files-error', `附件读取失败：${entry.error}`));
        const retry = textButton('monitor-problem-files-retry', '重试');
        retry.addEventListener('click', () => { problemFileCache.delete(key); load(); });
        head.append(retry);
        box.replaceChildren(head);
        return;
      }
      const images = entry.items.filter((file) => window.ProblemAttachments.isImage(file));
      const files = entry.items.filter((file) => !window.ProblemAttachments.isImage(file));
      head.append(element('span', 'monitor-inline-hint', entry.items.length
        ? `图片 ${images.length} 张${files.length ? `，其他附件 ${files.length} 个` : ''}` : '原平台没有附件'));
      const nodes = [head];
      if (images.length) {
        // 点缩略图直接弹窗看大图（2026-12-04 用户：不要在卡片里再往下展开一张图）。
        const viewer = element('dialog', 'monitor-problem-viewer native-modal');
        viewer.setAttribute('aria-label', '问题件图片');
        const panel = element('div', 'monitor-problem-viewer-panel');
        const big = element('img');
        big.alt = '问题件图片';
        const caption = element('div', 'monitor-problem-viewer-bar');
        const closeViewer = () => { if (viewer.open) viewer.close(); };
        const show = (index) => {
          const file = images[(index + images.length) % images.length];
          viewer.dataset.index = String((index + images.length) % images.length);
          big.src = file.preview;
          big.alt = file.label || '问题件图片';
          const prev = textButton('', '上一张');
          prev.disabled = images.length < 2;
          prev.addEventListener('click', () => show(Number(viewer.dataset.index) - 1));
          const next = textButton('', '下一张');
          next.disabled = images.length < 2;
          next.addEventListener('click', () => show(Number(viewer.dataset.index) + 1));
          const original = element('a', 'monitor-card-text', '原图');
          original.href = file.preview;
          original.target = '_blank';
          original.rel = 'noopener noreferrer';
          const close = textButton('', '关闭');
          close.addEventListener('click', closeViewer);
          // 换图会重建按钮：焦点留在原来那个按钮上，方向键和 Esc 仍然有效。
          const focused = caption.contains(document.activeElement) ? document.activeElement.textContent : '';
          caption.replaceChildren(element('span', 'monitor-inline-hint',
            `${file.label || '图片'} · 第 ${Number(viewer.dataset.index) + 1} / ${images.length} 张`), prev, next, original, close);
          if (!viewer.open) viewer.showModal();
          const again = [prev, next, original, close].find((node) => node.textContent === focused);
          if (again) again.focus();
        };
        big.addEventListener('error', () => { big.alt = '图片加载失败'; });
        // 点遮罩关闭；Esc 只关图片，不连带收起卡片。
        viewer.addEventListener('click', (event) => { if (event.target === viewer) closeViewer(); });
        viewer.addEventListener('keydown', (event) => {
          if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); closeViewer(); }
          else if (event.key === 'ArrowLeft' && images.length > 1) show(Number(viewer.dataset.index) - 1);
          else if (event.key === 'ArrowRight' && images.length > 1) show(Number(viewer.dataset.index) + 1);
        });
        viewer.addEventListener('close', () => { big.removeAttribute('src'); });
        panel.append(big, caption);
        viewer.append(panel);
        const gallery = element('div', 'monitor-problem-thumbs');
        images.forEach((file, index) => {
          const thumb = element('button', 'monitor-problem-thumb');
          thumb.type = 'button';
          thumb.title = file.label || `图片 ${index + 1}`;
          thumb.setAttribute('aria-label', `查看图片：${file.label || index + 1}`);
          const img = element('img');
          img.src = file.preview;
          img.alt = file.label || `图片 ${index + 1}`;
          img.loading = 'lazy';
          img.addEventListener('error', () => thumb.classList.add('is-broken'));
          thumb.append(img);
          thumb.addEventListener('click', () => show(index));
          gallery.append(thumb);
        });
        nodes.push(gallery, viewer);
      }
      if (files.length) {
        const list = element('div', 'monitor-problem-file-links');
        files.forEach((file, index) => {
          const link = element('a', 'monitor-card-text', file.label || `附件 ${index + 1}`);
          link.href = file.href;
          link.target = '_blank';
          link.rel = 'noopener noreferrer';
          list.append(link);
        });
        nodes.push(list);
      }
      box.replaceChildren(...nodes);
    };
    const load = async () => {
      problemFileCache.set(key, { state: 'loading' });
      paint();
      const reply = item.reply;
      const row = { platform: reply.platform, account_id: reply.account_id, raw: {} };
      try {
        const response = await pageFetch('/customer-service/problems/detail', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json',
            'X-Browser-Request-UUID': window.crypto?.randomUUID ? window.crypto.randomUUID() : String(Date.now()) },
          body: JSON.stringify({ platform: reply.platform, account_id: reply.account_id,
            item: { platform: reply.platform, account_id: reply.account_id, external_id: reply.external_id,
              source_direction: reply.source_direction, waybill_no: reply.waybill_no, status: reply.status,
              registered_at: reply.registered_at || '' } })
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok || data.ok === false) throw new Error(data.message || data.error?.message || `HTTP ${response.status}`);
        const items = window.ProblemAttachments.collect(row, data.details || data.detail || [])
          .map((file) => ({ ...file, preview: window.ProblemAttachments.previewHref(file.href, row) }));
        problemFileCache.set(key, { state: 'ok', items });
      } catch (error) {
        problemFileCache.set(key, { state: 'error', error: error.message || '读取失败' });
      }
      paint();
    };
    if (!window.ProblemAttachments) {
      box.hidden = true;
    } else if (problemFileCache.get(key)?.state === 'ok' || problemFileCache.get(key)?.state === 'loading') {
      paint();
      if (problemFileCache.get(key).state === 'loading') {
        // 上次读取尚未结束：结束后会重画缓存里的同一个 key，这里稍后再画一次。
        const wait = window.setInterval(() => {
          if (problemFileCache.get(key)?.state !== 'loading') { window.clearInterval(wait); if (box.isConnected) paint(); }
          if (!box.isConnected) window.clearInterval(wait);
        }, 300);
      }
    } else {
      load();
    }
    return box;
  }

  function releaseReply() {
    // 回复发送中不能收起或切换（结果要写回同一个表单）；其他情况保留草稿、关闭表单。
    if (expandedEntry?.operation !== 'reply') return true;
    const draft = replyDrafts.get(expandedEntry.replyKey);
    if (draft?.values?.sending) return false;
    const key = expandedEntry.replyKey;
    const controller = aiControllers.get(key);
    if (draft) {
      draft.open = false;
      // Reopening verifies fresh evidence on the server. Preserve human edits and unknown write retries.
      if (!draft.uuid && !draft.values.error && draft.autoFilled && draft.autoFilled === draft.values.reply_text) {
        draft.values.reply_text = '';
      }
    }
    controller?.cancel();
    aiControllers.delete(key);
    return true;
  }

  function collapseItem({ focus = true } = {}) {
    if (!expandedEntry) return true;
    if (!releaseReply()) return false;
    const { row, detail, trigger } = expandedEntry;
    expandedEntry = null;
    animateClose(detail);
    detail.replaceChildren();
    detail.hidden = true;
    if (row) syncExpanded(row, false);
    else if (trigger) trigger.setAttribute('aria-expanded', 'false');
    if (focus && trigger?.isConnected) trigger.focus();
    flushDeferredRender();
    return true;
  }

  function onKeydown(event) {
    if (event.key !== 'Escape' || event.defaultPrevented) return;
    if (root.querySelector('.monitor-more-menu:not([hidden])')) {
      const open = root.querySelector('.monitor-more-menu:not([hidden])');
      closeMenus();
      open.parentElement?.querySelector('[aria-haspopup="menu"]')?.focus();
      return;
    }
    if (expandedEntry && !document.querySelector('dialog[open]')) collapseItem();
  }

  function onDocumentClick(event) {
    if (!event.target.closest?.('.monitor-menu-wrap')) closeMenus();
  }

  function replyKey(item) {
    const reply = item.reply || {};
    return [reply.platform, reply.account_id, reply.source_direction, reply.external_id].join(':');
  }

  function flushDeferredRender() {
    if (expandedEntry || !deferredRender) return;
    const run = deferredRender;
    deferredRender = null;
    run();
  }

  function replyForm(item, key, draft) {
    // The original page's reply form (console/static/problem_reply_form.js, 2026-11-27), mounted in the card.
    const form = element('div', 'monitor-reply');
    const fields = element('div', 'monitor-reply-fields');
    window.ProblemReplyForm.render(fields, item.reply.form, draft.values, {
      accountId: item.reply.account_id,
      item: { external_id: item.reply.external_id, waybill_no: item.reply.waybill_no, registered_at: item.reply.registered_at },
      saveLabel: '发送回复',
      cancelLabel: '收起',
      onForwarded: () => { repliedItems.set(key, '已转发通知网点'); },
      onSave: () => sendReply(item, key, draft, form),
      onCancel: () => { if (expandedEntry?.operation === 'reply') collapseItem(); }
    });
    fields.querySelector('.reply-form-text')?.addEventListener('input', () => { draft.autoFilled = null; });
    form.append(fields);
    return form;
  }

  async function sendReply(item, key, draft, form) {
    if (draft.values.sending) return;
    const reply = item.reply;
    const fieldsNode = form.querySelector('.monitor-reply-fields');
    const invalid = window.ProblemReplyForm.validate(fieldsNode, reply.form, draft.values);
    if (invalid) {
      draft.values.error = invalid;
      form.replaceWith(replyForm(item, key, draft));
      return;
    }
    const payload = window.ProblemReplyForm.payload(fieldsNode, reply.form, draft.values);
    const replyText = payload.reply_text || '已提交提货/司机信息';
    // A retry after an unknown network result keeps the request id, so the server reads back the same
    // request instead of replying twice; a reply the server answered (even with a failure) gets a new id.
    draft.uuid = draft.uuid || (window.crypto?.randomUUID ? window.crypto.randomUUID() : String(Date.now()));
    draft.values.sending = true;
    draft.values.error = '';
    let current = replyForm(item, key, draft);
    form.replaceWith(current);
    try {
      const response = await pageFetch('/customer-service/problems/reply', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Browser-Request-UUID': draft.uuid },
        body: JSON.stringify({
          platform: reply.platform, account_id: reply.account_id,
          item: { platform: reply.platform, account_id: reply.account_id, external_id: reply.external_id,
            source_direction: reply.source_direction, waybill_no: reply.waybill_no, status: reply.status,
            registered_at: reply.registered_at || '' },
          ai_suggestion_id: aiControllers.get(key)?.suggestionId() || null,
          payload
        })
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || data.ok === false) {
        draft.uuid = '';
        throw new Error(data.message || data.error?.message || `回复失败（${response.status}）`);
      }
      repliedItems.set(key, `已回复：${replyText}`);
      aiControllers.get(key)?.cancel();
      aiControllers.delete(key);
      const aiCase = data.ai_case || {};
      const learned = aiCase.recorded ? '已存入案例库，AI 会参考这次回复' : (aiCase.message || '');
      replyDrafts.delete(key);
      const row = current.closest('li');
      if (row) {
        row.querySelector('.monitor-reply-toggle')?.remove();
        if (!visibleSpecs(item).length) {
          row.classList.remove('is-expandable');
          row.querySelector('.monitor-item-chevron')?.remove();
        }
        const status = row.querySelector('.monitor-item-status');
        if (status) { status.replaceChildren(document.createTextNode('已回复')); status.dataset.tone = 'done'; }
        row.querySelector('.monitor-reply-done')?.remove();
        const done = element('p', 'monitor-reply-done', `已回复：${replyText}`);
        if (learned) done.append(element('small', `monitor-reply-learned${aiCase.recorded ? '' : ' is-missed'}`, learned));
        row.querySelector('.monitor-item-foot')?.after(done);
      }
      flashDone(row, `已回复${reply.waybill_no ? ` · 运单 ${reply.waybill_no}` : ''}${learned ? `。${learned}` : ''}`);
      const focusTarget = row?.querySelector('.monitor-item-chevron') || row?.querySelector('.monitor-card-later');
      if (expandedEntry?.row === row) collapseItem({ focus: false });
      else current.remove();
      if (focusTarget?.isConnected) focusTarget.focus();
    } catch (error) {
      draft.values.sending = false;
      draft.values.error = draft.uuid
        ? '网络中断，不确定是否已提交；请先到原平台核对，再点“发送回复”（会按同一请求核对，不会重复回复）'
        : `${error.message || '回复失败'}；内容已保留，可重试`;
      const next = replyForm(item, key, draft);
      current.replaceWith(next);
      current = next;
    }
  }

  async function fetchItems(force = false, pages = null) {
    if (pendingActive || !activeCategory || pageHidden()) return;
    const selected = activeCategory;
    const key = `${categoryKey(selected)}:${currentPage}`;
    if (itemsRequest?.key === key && !force) return;
    itemsRequest?.controller.abort();
    const seq = ++itemsRequestSeq;
    setText(els.detailSubtitle, `${selected.source_label} · ${selected.title || '消息分类'} · ${selected.status_label || '状态未确认'}`);
    setOpenUrl(selected.open_url);
    if (!selected.items_supported) {
      clearItems();
      setOpenUrl(selected.open_url);
      setItemsStatus(selected.message || selected.source_message || '此分类暂未提供消息正文，请打开原系统查看。');
      return;
    }
    const preserve = displayedItemsKey === key;
    if (!preserve) {
      els.items.replaceChildren();
      els.pagination.hidden = true;
    }
    setItemsBusy(true);
    setItemsStatus(preserve ? '正在更新消息…' : '正在读取消息正文…');
    const controller = new AbortController();
    itemsRequest = { key, controller };
    const params = new URLSearchParams({ system: selected.system, category_id: selected.category_id, page: String(currentPage) });
    params.set('force', '1');
    try {
      const payload = firstPage(pages, selected, currentPage) ||
        await fetchItemsJson(`/monitoring/items?${params}`, controller);
      if (seq !== itemsRequestSeq) return;
      setText(els.detailSubtitle, `${selected.source_label} · ${selected.title || '消息分类'} · ${payload.status_label || selected.status_label || '状态未确认'}`);
      if (payload.ok === false) throw new Error(payload.message || '该来源的消息读取失败');
      if (!Array.isArray(payload.items)) throw new Error('消息响应不完整，请稍后刷新');
      setOpenUrl(payload.open_url || selected.open_url);
      const expanded = new Set(Array.from(els.items.querySelectorAll('details[open]')).map((node) => node.dataset.itemId));
      dropExpandedCard();
      swapItems(payload.items.map((item) => createMessageItem(item, expanded)));
      if (window.feather) window.feather.replace();
      retryItems(false);
      displayedItemsKey = key;
      const stale = Boolean(payload.stale || selected.stale);
      const updated = payload.updated_at ? `更新于 ${payload.updated_at}` : '更新时间未提供';
      const note = payload.items.length ? (payload.message || '') : (payload.message || '当前分类没有待处理消息或新回复。');
      setItemsStatus([note, updated, stale ? '缓存已过期，等待同步' : ''].filter(Boolean).join(' · '), payload.status || '', stale);
      els.pagination.hidden = !payload.items.length && currentPage === 1;
      setText(els.pageLabel, `第 ${currentPage} 页${typeof payload.total === 'number' ? ` · 共 ${fmt(payload.total)} 条` : ' · 总量待确认'}`);
      els.next.dataset.hasMore = String(payload.has_more === true);
    } catch (error) {
      if (seq !== itemsRequestSeq || pageHidden()) return;
      const message = error?.name === 'AbortError' ? '消息读取超时，请刷新重试' : (error.message || '消息读取失败');
      clearItems();
      setItemsStatus(message, 'error');
      if (error.status === 401 || error.status === 403) blocked = true;
      retryItems(error.retryable !== false, fetchItems);
      els.next.dataset.hasMore = 'false';
    } finally {
      if (seq === itemsRequestSeq) {
        itemsRequest = null;
        setItemsBusy(false);
      }
    }
  }

  function sortTime(node) {
    const time = Date.parse(String(node.dataset.sortTime || '').replace(' ', 'T'));
    return Number.isFinite(time) ? time : -Infinity;
  }

  async function readCategoryPage(category, page, controller, force) {
    const params = new URLSearchParams({ system: category.system, category_id: category.category_id, page: String(page) });
    params.set('force', '1');
    try {
      const payload = await fetchItemsJson(`/monitoring/items?${params}`, controller);
      if (payload.ok === false) throw new Error(payload.message || '读取失败');
      if (!Array.isArray(payload.items)) throw new Error('响应不完整');
      return { category, page, payload };
    } catch (error) {
      return { category, page, retryable: error.retryable !== false, status: error.status, error: error?.name === 'AbortError' ? '读取超时' : (error.message || '读取失败') };
    }
  }

  function renderAll(failed) {
    lastFailures = failed;
    if (expandedEntry) { deferredRender = () => renderAll(failed); return; }
    const expanded = new Set(Array.from(els.items.querySelectorAll('details[open]')).map((node) => node.dataset.itemId));
    const rows = allEntries.map(({ item, category }) => createMessageItem(item, expanded, category));
    if (pendingState.available && !cardFilter) {
      const holder = document.createElement('ul');
      root.dispatchEvent(new CustomEvent('overview:pending-render', { detail: { list: holder, status: null, platform: activeSource } }));
      Array.from(holder.children).forEach((node) => { node.classList.add('is-attention'); rows.push(node); });
    }
    // “稍后”的条目排在最后，其余按时间倒序。
    rows.sort((a, b) => (Number(a.classList.contains('is-snoozed')) - Number(b.classList.contains('is-snoozed')))
      || (sortTime(b) - sortTime(a)));
    swapItems(rows);
    if (window.feather) window.feather.replace();
    displayedItemsKey = 'all';
    const more = [...allPages.values()].some((entry) => entry.hasMore);
    if (els.more) els.more.hidden = !more;
    const notes = [];
    if (pendingState.loading && !cardFilter) notes.push('正在读取待确认问题件…');
    if (pendingState.failure && !cardFilter) notes.push(pendingState.failure);
    if (!rows.length && !failed.length && !notes.length && latestSnapshot?.systems.every(
      (item) => !['error', 'partial', 'auth_required'].includes(item.status))) notes.push('目前没有待处理消息。');
    if (failed.length) notes.push(latestSnapshot ? `以下来源读取失败：${failed.join('；')}` : failed.join('；'));
    setItemsStatus(notes.join('；'), failed.length ? 'error' : '');  // 副标题已写“按时间排序”，正常时不再多一行
  }

  function failures(results) {
    return results.filter((result) => result.error || result.payload?.status === 'partial')
      .map(({ category, error, payload }) => `${shortSource(category.source_label, category.system)}·${category.title || '消息分类'}${error || payload.message || '部分数据不可用'}`);
  }

  async function fetchAll(force = false, pages = null) {
    if (!allActive || pageHidden() || blocked || !latestSnapshot) return;
    clearTimeout(itemRetryTimer);
    itemsRequest?.controller.abort();
    const seq = ++itemsRequestSeq;
    const controller = new AbortController();
    itemsRequest = { key: 'all', controller };
    const cardIds = cardFilter ? metricDefs[cardFilter]?.sum || [] : null;
    const categories = allCategories(latestSnapshot)
      .filter((item) => (activeSource === 'all' || item.system === activeSource) && item.items_supported && item.count !== 0
        && (!cardIds || cardIds.includes(item.category_id)));
    setText(els.detailSubtitle, activeSource === 'all' ? '韵达 · 融辉 全部待办，按时间排序' : `${shortSource('', activeSource)} 全部待办，按时间排序`);
    setOpenUrl('');
    els.pagination.hidden = true;
    els.next.dataset.hasMore = 'false';
    setItemsBusy(true);
    setItemsStatus(els.items.childElementCount ? '正在更新消息…' : '正在读取消息正文…');
    const results = await Promise.all(categories.map((category) => {
      const payload = firstPage(pages, category, 1);
      return payload ? { category, page: 1, payload } : readCategoryPage(category, 1, controller, force);
    }));
    if (seq !== itemsRequestSeq || pageHidden()) return;
    allEntries = [];
    allPages = new Map();
    results.forEach(({ category, payload }) => {
      if (!payload) return;
      payload.items.forEach((item) => allEntries.push({ item, category }));
      allPages.set(categoryKey(category), { category, page: 1, hasMore: payload.has_more === true });
    });
    const denied = results.find((result) => [401, 403].includes(result.status));
    if (denied) {
      renderSummaryUnavailable(live.failure(denied.status), false);
      return;
    }
    if (results.some((result) => result.error || result.payload?.status === 'partial')) {
      dropExpandedCard();
      deferredRender = null;
    }
    renderAll(failures(results));
    retryItems(results.some((result) => result.retryable), () => fetchAll(true));
    if (seq === itemsRequestSeq) {
      itemsRequest = null;
      setItemsBusy(false);
    }
  }

  async function loadMoreAll() {
    if (!allActive || itemsRequest || pageHidden()) return;
    const pending = [...allPages.values()].filter((entry) => entry.hasMore);
    if (!pending.length) return;
    const seq = ++itemsRequestSeq;
    const controller = new AbortController();
    itemsRequest = { key: 'all-more', controller };
    setItemsBusy(true);
    if (els.more) els.more.disabled = true;
    const results = await Promise.all(pending.map((entry) => readCategoryPage(entry.category, entry.page + 1, controller, false)));
    if (els.more) els.more.disabled = false;
    if (seq !== itemsRequestSeq || pageHidden()) return;
    const denied = results.find((result) => [401, 403].includes(result.status));
    if (denied) { renderSummaryUnavailable(live.failure(denied.status), false); return; }
    const seen = new Set(allEntries.map(({ item, category }) => `${categoryKey(category)}:${item.id}`));
    results.forEach(({ category, page, payload }) => {
      const entry = allPages.get(categoryKey(category));
      if (!payload) return;
      payload.items.forEach((item) => {
        const key = `${categoryKey(category)}:${item.id}`;
        if (!seen.has(key)) { seen.add(key); allEntries.push({ item, category }); }
      });
      entry.page = page;
      entry.hasMore = payload.has_more === true;
    });
    renderAll(failures(results));
    retryItems(results.some((result) => result.retryable), () => fetchAll(true));
    itemsRequest = null;
    setItemsBusy(false);
  }

  function selectCard(key) {
    if (!metricDefs[key]) return;
    clearItems();
    allEntries = [];
    allPages = new Map();
    allActive = true;
    pendingActive = false;
    activeCategory = null;
    cardFilter = cardFilter === key ? '' : key;  // clicking the active card again shows everything
    if (els.pendingMore) els.pendingMore.hidden = true;
    renderTabs(latestSnapshot, allCategories(latestSnapshot));
    renderMetrics(allCategories(latestSnapshot));
    latestAllKey = JSON.stringify([latestSnapshot?.updated_at, activeSource, cardFilter]);
    fetchAll();
  }

  function selectAll() {
    if (allActive && !cardFilter) return;
    cardFilter = '';
    clearItems();
    allEntries = [];
    allPages = new Map();
    allActive = true;
    pendingActive = false;
    activeCategory = null;
    if (els.pendingMore) els.pendingMore.hidden = true;
    renderTabs(latestSnapshot, allCategories(latestSnapshot));
    renderMetrics(allCategories(latestSnapshot));
    latestAllKey = JSON.stringify([latestSnapshot?.updated_at, activeSource, cardFilter]);
    fetchAll();
  }

  function stopUpdates() {
    clearTimeout(itemRetryTimer);
    itemsRequest?.controller.abort();
    itemsRequest = null;
    itemsRequestSeq += 1;
    setItemsBusy(false);
    setRefreshing(false);
  }

  const summary = live.create(root, {
    read: async (signal) => {
      if (blocked) throw live.failure(403);
      return live.json(await pageFetch('/monitoring/summary?systems=yunda,ronghui&force=1&prefer_cached=0&first_pages=1',
        { credentials: 'same-origin', signal, cache: 'no-store' }));
    },
    pause: stopUpdates,
    slow: (message) => setText(els.updated, message),
    success(snapshot) {
      if (!Array.isArray(snapshot.systems)) throw live.failure(502);
      latestItemsSnapshotKey = latestSnapshotKey = latestAllKey = '';
      const { first_pages: pages, ...summaryData } = snapshot;
      renderSnapshot(summaryData, pages);
      return !snapshot.systems.some((system) => ['error', 'partial'].includes(system.status));
    },
    error: renderSummaryUnavailable
  });

  function fetchSummary() { return summary.load(); }

  els.open.addEventListener('click', () => {
    if (activeOpenUrl) window.open(activeOpenUrl, '_blank', 'noopener,noreferrer');
  });
  els.reload.addEventListener('click', () => {
    if (pendingActive) { root.dispatchEvent(new CustomEvent('overview:pending-reload')); return; }
    if (!latestSnapshot) { fetchSummary(); return; }
    if (allActive) { fetchAll(true); return; }
    fetchItems(true);
  });
  els.prev.addEventListener('click', () => { if (currentPage > 1) { currentPage -= 1; fetchItems(); } });
  els.next.addEventListener('click', () => { if (els.next.dataset.hasMore === 'true') { currentPage += 1; fetchItems(); } });
  els.systems.addEventListener('click', (event) => {
    if (event.target.closest('[data-monitoring-clear-filter]')) selectAll();
  });
  els.more?.addEventListener('click', loadMoreAll);
  els.sourceSwitch?.addEventListener('click', (event) => {
    const button = event.target.closest('[data-source]');
    if (!button || button.dataset.source === activeSource) return;
    activeSource = button.dataset.source;
    if (!allActive) { selectAll(); return; }
    latestSnapshotKey = '';
    if (latestSnapshot) renderSnapshot(latestSnapshot); else renderTabs(null, []);
  });
  els.pendingMetric?.addEventListener('click', selectPending);
  function onPendingState(event) {
    const detail = event.detail || {};
    pendingState = { failure: detail.failure, available: Boolean(detail.available), total: typeof detail.total === 'number' ? detail.total : null };
    pendingItems = Array.isArray(detail.items) ? detail.items : [];
    if (!pendingState.available && pendingActive) {
      pendingActive = false;
      allActive = true;
      latestAllKey = '';
      allEntries = [];
      allPages = new Map();
      if (els.pendingMore) els.pendingMore.hidden = true;
      latestSnapshotKey = '';
      if (latestSnapshot) renderSnapshot(latestSnapshot);
      return;
    }
    renderTabs(latestSnapshot, allCategories(latestSnapshot));
    if (detail.failure && !pendingActive) {
      els.items.querySelectorAll('.monitor-item--pending').forEach((node) => node.remove());
    }
    if (allActive && !itemsRequest && (latestSnapshot || lastFailures.length)) renderAll(lastFailures);
    if (pendingActive) root.dispatchEvent(new CustomEvent('overview:pending-render', { detail: { list: els.items, status: els.itemsStatus } }));
  }
  root.addEventListener('overview:pending', onPendingState);
  document.addEventListener('keydown', onKeydown);
  document.addEventListener('click', onDocumentClick);
  els.metrics.forEach((node) => node.addEventListener('click', () => selectCard(node.dataset.monitoringMetric)));
  els.refresh?.addEventListener('click', () => {
    setRefreshing(true);
    root.dispatchEvent(new CustomEvent('overview:pending-reload'));
    fetchSummary().finally(() => setRefreshing(false));
  });
  window.ConsoleUI?.onPageCleanup(() => {
    disposed = true;
    stopUpdates();
    root.removeEventListener('overview:pending', onPendingState);
    document.removeEventListener('keydown', onKeydown);
    document.removeEventListener('click', onDocumentClick);
  });
  fetchSummary();
})();
