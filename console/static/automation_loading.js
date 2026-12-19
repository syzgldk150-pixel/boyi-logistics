(() => {
  const options = (signal, directory) => ({
    headers: {
      Accept: 'text/html', 'X-Requested-With': 'ConsolePartialNavigation',
      [directory ? 'X-Boyi-Account-Page' : 'X-Boyi-Automation-List']: '1'
    },
    signal, cache: 'no-store'
  });

  // On a cold visit start the same authenticated GET alongside shell assets.
  // Only this document may consume it, once. Hidden pages discard the result.
  let first;
  if (document.currentScript?.hasAttribute('data-initial-list') && document.readyState !== 'complete' && !window.BoyiLiveRead) {
    const abort = () => first?.controller.abort();
    if (!document.hidden && ['/automations', '/workspaces/automations'].includes(location.pathname.replace(/\/$/, ''))) {
      const controller = new AbortController();
      const url = location.href;
      first = { url, controller, response: fetch(url, options(controller.signal, false)).catch(() => null) };
      window.addEventListener('pagehide', abort, { once: true });
      document.addEventListener('visibilitychange', abort, { once: true });
    }
    const timeout = setTimeout(abort, 22000);
    document.addEventListener('DOMContentLoaded', () => {
      clearTimeout(timeout);
      window.removeEventListener('pagehide', abort);
      document.removeEventListener('visibilitychange', abort);
      if (document.hidden) abort();
      mount();
    }, { once: true });
  } else {
    mount();
  }

  function mount() {
    const root = document.querySelector('.main-content:not([hidden]) :is([data-automation-loading], [data-directory-loading])');
    if (!root || root.dataset.bound) { first?.controller.abort(); return; }
    root.dataset.bound = 'true';
    const directory = root.hasAttribute('data-directory-loading');
    const pages = directory
      ? { '/automation-accounts': '.automation-account-page', '/modules/customer-service': '[data-customer-service-workbench]' }
      : { '/automations': '.auto-page', '/workspaces/automations': '.auto-page' };
    const ui = window.ConsoleUI;
    const live = window.BoyiLiveRead;
    const request = ui.pageRequest();
    if (root.dataset.listScripts) ui.preloadPageScripts(JSON.parse(root.dataset.listScripts));
    const message = root.querySelector('[data-list-message]');
    const button = root.querySelector('[data-list-retry]');
    const skeleton = root.querySelector('[data-list-skeleton]');
    const reader = live.create(root, {
      once: true, timeout: 22000,
      async read(signal) {
        const url = new URL(window.location.href);
        const selector = pages[url.pathname.replace(/\/$/, '')];
        if (!selector) throw live.failure(400, { message: '请重新打开此页面。' });
        message.textContent = directory ? '正在读取业务账号…' : '正在读取自动化任务…';
        button.hidden = true;
        root.setAttribute('aria-busy', 'true');
        skeleton.hidden = false;
        const pending = first;
        first = null;
        let response;
        if (pending && pending.url === url.href && !pending.controller.signal.aborted) {
          signal.addEventListener('abort', () => pending.controller.abort(), { once: true });
          response = await pending.response;
          if (!response) throw live.failure(0);
        } else {
          pending?.controller.abort();
          response = await request(url.href, options(signal, directory));
        }
        if (response.redirected) throw live.failure(401);
        if (!response.ok) throw live.failure(response.status, await response.json().catch(() => null));
        const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
        if (doc.body.classList.contains('login-page')) throw live.failure(401);
        if (!doc.querySelector('.app-shell .main-content ' + selector)) throw live.failure(502);
        return { url, doc };
      },
      slow(text) { message.textContent = text; },
      success({ url, doc }) {
        if (url.href !== window.location.href) return false;
        ui.navigateContent(url, { reload: true, pushState: false, automationDocument: doc });
      },
      error(err, retry) {
        skeleton.hidden = true;
        root.setAttribute('aria-busy', 'false');
        message.textContent = retry
          ? (directory ? '暂时无法获取业务账号。' : '暂时无法获取自动化任务。') + (err.status ? err.message : '网络连接中断。') + '正在重试。'
          : err.message;
        button.hidden = !retry;
        root.querySelector('[data-list-login]').hidden = err.status !== 401;
      }
    });
    button.addEventListener('click', reader.load);
    reader.load();
  }
})();
