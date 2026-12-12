(() => {
  const root = document.querySelector('.main-content:not([hidden]) [data-automation-loading]');
  if (!root || root.dataset.bound) return;
  root.dataset.bound = 'true';
  const ui = window.ConsoleUI;
  const live = window.BoyiLiveRead;
  const request = ui.pageRequest();
  const message = root.querySelector('[data-list-message]');
  const button = root.querySelector('[data-list-retry]');
  const skeleton = root.querySelector('[data-list-skeleton]');
  const reader = live.create(root, {
    once: true, timeout: 22000,
    async read(signal) {
      const url = new URL(window.location.href);
      if (!['/automations', '/workspaces/automations'].includes(url.pathname.replace(/\/$/, ''))) {
        throw live.failure(400, { message: '请从自动化页面重新打开。' });
      }
      message.textContent = '正在读取自动化任务…';
      button.hidden = true;
      root.setAttribute('aria-busy', 'true');
      skeleton.hidden = false;
      const response = await request(url.href, {
        headers: { Accept: 'text/html', 'X-Requested-With': 'ConsolePartialNavigation', 'X-Boyi-Automation-List': '1' },
        signal, cache: 'no-store'
      });
      if (response.redirected) throw live.failure(401);
      if (!response.ok) throw live.failure(response.status, await response.json().catch(() => null));
      const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
      if (doc.body.classList.contains('login-page')) throw live.failure(401);
      if (!doc.querySelector('.app-shell .main-content .auto-page')) throw live.failure(502);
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
        ? '暂时无法获取自动化任务。' + (err.status ? err.message : '网络连接中断。') + '正在重试。'
        : err.message;
      button.hidden = !retry;
      root.querySelector('[data-list-login]').hidden = err.status !== 401;
    }
  });
  button.addEventListener('click', reader.load);
  reader.load();
})();
