(() => {
  'use strict';
  if (window !== window.top || window.opener) return;
  const nav = performance.getEntriesByType('navigation')[0];
  if (!nav || nav.type !== 'navigate' || nav.redirectCount) return;

  const original = location.href;
  const controller = new AbortController();
  const cancel = () => controller.abort();
  // A login round trip (including BEST's same-document router), refresh or
  // history restoration must never turn into a delayed print request.
  window.addEventListener('pagehide', cancel, {once:true, signal:controller.signal});
  window.addEventListener('popstate', cancel, {signal:controller.signal});
  window.navigation?.addEventListener('navigatesuccess', () => {
    if (location.href !== original) cancel();
  }, {signal:controller.signal});

  function ready(platform) {
    if (document.readyState === 'loading') return false;
    if (platform === 'ronghui') return document.querySelector('#mainTabs') && document.querySelector('#mainMenu a.menu-title');
    if (platform === 'yunda') return document.querySelector('[name="LogisticsId"]');
    if (platform !== 'best') return false;
    const visible = selector => Array.from(document.querySelectorAll(selector)).filter(node => node.getClientRects().length);
    const fields = visible('textarea.ant-input').filter(node => node.placeholder.startsWith('可输入运单号'));
    const buttons = visible('button').map(node => node.innerText.replace(/\s/g, ''));
    return fields.length === 1 && visible('.ant-tabs-tab-active').some(node => node.innerText.trim() === '运单补打') &&
      ['查询', '批量打印子单', '打印标签'].every(text => buttons.includes(text));
  }

  async function receive() {
    const task = await chrome.runtime.sendMessage({type:'claim-original-label'});
    if (!task?.expires || controller.signal.aborted) return cancel();
    const {platform, number, kind, expires} = task;
    const observer = new MutationObserver(deliver);
    const timer = setTimeout(cancel, Math.max(0, expires - Date.now()));
    controller.signal.addEventListener('abort', () => {
      clearTimeout(timer);
      observer.disconnect();
    }, {once:true});
    function deliver() {
      if (controller.signal.aborted || location.href !== original || Date.now() >= expires) return cancel();
      if ([...document.querySelectorAll('input[type=password]')].some(el => el.getClientRects().length)) return cancel();
      if (!ready(platform)) return;
      cancel();
      window.dispatchEvent(new CustomEvent('boyi:original-label-native', {detail:{platform, number, kind}}));
    }
    observer.observe(document, {childList:true, subtree:true, attributes:true});
    document.addEventListener('DOMContentLoaded', deliver, {once:true, signal:controller.signal});
    deliver();
  }
  receive().catch(cancel);
})();
