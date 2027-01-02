// Standalone original sites only. Query one exact number and leave printing to the operator.
(() => {
  'use strict';
  if (window !== window.top) return;
  const visible = el => Boolean(el?.getClientRects().length);
  const single = (items, message) => {
    if (items.length > 1) throw new Error(message);
    return items[0];
  };
  async function until(read, message, limit = 15000) {
    const deadline = performance.now() + limit;
    do {
      const result = read();
      if (result) return result;
      await new Promise(resolve => setTimeout(resolve, 150));
    } while (performance.now() < deadline);
    throw new Error(message);
  }
  function notice(text, failed = false) {
    const box = document.createElement('div');
    box.setAttribute('role', failed ? 'alert' : 'status');
    box.dataset.boyiLabelNotice = '1';
    Object.assign(box.style, {
      position: 'fixed', bottom: '12px', left: '12px', maxWidth: 'min(460px, 82vw)',
      padding: '10px 14px', zIndex: '2147483646', background: 'Canvas', color: 'CanvasText',
      border: '1px solid currentColor', borderRadius: '6px', font: '14px/1.6 system-ui'
    });
    const close = document.createElement('button');
    close.type = 'button';
    close.textContent = '关闭提示';
    close.style.marginLeft = '12px';
    close.onclick = () => box.remove();
    box.append(document.createTextNode(text), close);
    document.body.append(box);
    if (!failed) setTimeout(() => box.remove(), 10000);
  }

  async function ronghui(number, kind) {
    const title = kind === 'child' ? '电子标签打印' : '回单打印';
    const call = kind === 'child' ? 'FIDN_FACE_SINGLE_PRINT' : 'FIDN_FACE_SINGLE_PRINT_RETURN';
    const menu = await until(() => single([...document.querySelectorAll('#mainMenu a.menu-title')]
      .filter(el => !el.closest('.compact-menu') && el.textContent.trim() === title &&
        el.closest('ul')?.parentElement?.querySelector('.menu-text')?.textContent.trim() === '运单管理'),
    '原站打印菜单不唯一。'), '没有找到对应打印菜单，请确认账号权限。');
    const tabs = window.mini?.get('mainTabs');
    if (!tabs) throw new Error('未找到融辉原站页签。');
    const tab = single(tabs.getTabs().filter(x => x.title === title), '原站打印页签不唯一。');
    if (tab) tabs.activeTab(tab);
    else menu.click();
    const page = await until(() => {
      const active = tabs.getActiveTab();
      if (active?.title !== title) return;
      const frame = tabs.getTabBodyEl(active)?.querySelector('iframe')?.contentWindow;
      if (frame?.location.pathname !== '/widget/home' || frame.location.origin !== location.origin) return;
      const grid = frame.mini?.get('datagrid');
      if (grid && frame.document.readyState === 'complete' && typeof frame.getQueryParam === 'function') return frame;
    }, '打印页没有就绪，请检查原站登录状态。');
    const grid = page.mini.get('datagrid');
    const field = page.mini.get('searchOrderInput');
    const button = page.document.getElementById('searchBtn');
    const url = new URL(grid.getUrl(), location.origin);
    if (url.origin !== location.origin || url.searchParams.get('id') !== call ||
        url.pathname !== '/dataQuery/findPageByCallId' ||
        page.mini.get('CODE_TYPE')?.getValue() !== 'BILL_CODE' || !field || field.getValue() ||
        button?.textContent.trim() !== '查询' || grid.getSelecteds().length) {
      throw new Error('原站查询条件或页面已变化，请手动核对。');
    }
    field.setValue(number);
    if (page.getQueryParam()?.BILL_CODE !== number) throw new Error('融辉未接受该主单号。');
    let loaded = false;
    const onLoad = () => { loaded = true; };
    grid.on('load', onLoad);
    try {
      button.click();
      await until(() => loaded, '融辉查询未完成，请核实原站提示。');
    } finally {
      grid.un('load', onLoad);
    }
    const endpoint = new URL(grid.getUrl(), location.origin);
    const expected = kind === 'child' ? '/dataQuery/findAllByCallId' : '/dataQuery/findPageByCallId';
    if (endpoint.origin !== location.origin || endpoint.pathname !== expected || endpoint.searchParams.get('id') !== call) {
      throw new Error('融辉查询页面已变化，请手动核对。');
    }
    const rows = grid.getData();
    if (!rows.length) throw new Error('融辉没有返回可打印记录，请核对单号及打印条件。');
    if (tabs.getActiveTab()?.title !== title || field.getValue() !== number || rows.length !== 1 ||
        Number(grid.getTotalCount()) !== 1 || rows[0].BILL_CODE !== number || grid.getSelecteds().length ||
        (kind === 'receipt' && !String(rows[0].R_BILLCODE || '').trim())) {
      throw new Error('融辉未精确匹配一票可用运单，请手动核对。');
    }
    grid.select(rows[0]);
    if (grid.getSelecteds().length !== 1 || grid.getSelecteds()[0].BILL_CODE !== number) {
      throw new Error('请在融辉原页核对并选择运单。');
    }
    notice(kind === 'child' ? '已选中该票，请点「打印面单-预览」，按原站提示核对件号。' :
      '已选中该票，请点「打印预览」核对回单。');
  }

  async function yunda(number, kind) {
    const method = kind === 'child' ? 'tip' : 'returnLabel';
    await until(() => typeof window.active?.[method] === 'function' && window.layui?.layer,
      '韵达打印组件未就绪，请核对原站登录状态。');
    const lookup = '/ky_inms/public/index.php/business/waybill/batch_print/list.html';
    const previous = location.href;
    const res = await fetch(lookup, {
      method: 'POST', mode: 'same-origin', credentials: 'same-origin', redirect: 'error',
      signal: AbortSignal.timeout(15000), headers: { 'X-Requested-With': 'XMLHttpRequest' },
      body: new URLSearchParams({ 'LogisticsId[]': number, page: '1', rows: '20' })
    });
    if (!res.ok) throw new Error('韵达查询失败，请检查原站登录状态。');
    const result = await res.json();
    const row = result?.rows?.[0];
    if (previous !== location.href || ![1, '1'].includes(result?.total) || result.rows?.length !== 1 ||
        String(row?.Logistics_Id) !== number || !/^\d+$/.test(String(row?.Id))) {
      throw new Error('韵达未精确匹配一票，请核对单号及账号。');
    }
    // Original entry buttons pass the main number for child selection and the internal row ID for receipts.
    if (kind === 'child') window.active.tip(number);
    else window.active.returnLabel(row.Id);
  }

  async function best(number) {
    const buttons = name => [...document.querySelectorAll('button')].filter(b => visible(b) && b.innerText.trim() === name);
    const area = await until(() => {
      if (![...document.querySelectorAll('.ant-tabs-tab-active')].some(t => visible(t) && t.innerText.trim() === '运单补打') ||
          !buttons('批量打印子单').length || !buttons('打印标签').length) return;
      return single([...document.querySelectorAll('textarea.ant-input')].filter(el =>
        visible(el) && el.placeholder.startsWith('可输入运单号')), '百世单号输入框不唯一。');
    }, '百世运单补打页未就绪，请核对原站登录状态。');
    const query = single(buttons('查询'), '百世查询按钮不唯一。');
    const rows = () => [...document.querySelectorAll('.ant-table-body tbody tr.ant-table-row')].filter(visible);
    if (area.value || area.disabled || !query || query.disabled || rows().length) {
      throw new Error('百世已有查询条件或页面已变化，请手动核对。');
    }
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
    setter.call(area, number);
    area.dispatchEvent(new Event('input', { bubbles: true }));
    await new Promise(resolve => setTimeout(resolve, 150));
    if (area.value.trim() !== number || !visible(query) || query.disabled) throw new Error('百世未接受该主单号。');
    query.click();
    const row = await until(() => {
      const found = rows();
      if (found.length > 1) throw new Error('百世查询返回多票，请手动核对。');
      return found[0]?.cells[1]?.textContent.trim() === number && found[0].querySelector('input[type=checkbox]')?.checked
        ? found[0] : null;
    }, '百世未选中唯一对应的主单，请核对原站查询结果。');
    if (!row.isConnected || !buttons('打印标签').some(b => !b.disabled)) {
      throw new Error('该票当前不可打印，请核对百世原站提示。');
    }
    notice('已选中该票，请核对后使用「打印标签」或主单、子单打印。');
  }

  window.addEventListener('boyi:original-label-native', event => {
    const { platform, number, kind } = event.detail || {};
    if (typeof number !== 'string' || !/^[A-Za-z0-9-]{4,40}$/.test(number)) return;
    const route = location.origin + location.pathname;
    let action;
    if (route === 'https://tms.ronghuiwl.com/module/index' &&
        platform === 'ronghui' && ['child', 'receipt'].includes(kind)) action = ronghui;
    if (route === 'https://kyinms.yunda56.com/ky_inms/public/index.php/business/waybill/entry/indexNew.html' &&
        platform === 'yunda' && ['child', 'receipt'].includes(kind)) action = yunda;
    if (route === 'https://v5.800best.com/baseService/others/printSupplement' &&
        platform === 'best' && kind === 'main') action = best;
    if (!action) return;
    action(number, kind).catch(error => notice(error instanceof Error && /^[\u4e00-\u9fff]/.test(error.message)
      ? error.message : '打开原站标签失败，请在平台核对。未自动打印。', true));
  }, { once: true });
})();
