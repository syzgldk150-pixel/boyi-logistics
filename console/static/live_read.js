// One owner for a visible page's read. No mutation or business command belongs here.
(() => {
  const delays = [2000, 5000, 15000];
  const slowText = '数据读取较慢，正在等待服务响应。';

  function failure(status, payload) {
    const auth = status === 401 || status === 403;
    const retryable = !auth && payload?.retryable !== false &&
      (!status || status >= 500 || [200, 408, 429].includes(status));
    const message = status === 401 ? '登录已失效，请重新登录。' : status === 403 ? '当前账号没有查看权限。'
      : payload?.message || '服务暂时无法响应。';
    return Object.assign(new Error(message), { status, retryable });
  }

  async function json(response) {
    if (response.redirected || response.status === 401 || response.status === 403) {
      throw failure(response.redirected ? 401 : response.status);
    }
    const data = await response.json().catch(() => null);
    if (data?.error_code === 'AUTH_REQUIRED') throw failure(200, { ...data, retryable: false });
    if (!response.ok || !data || data.ok === false || data.stale) throw failure(response.status, data);
    return data;
  }

  function create(root, { read, success, error, slow, pause, timeout = 55000, once = false }) {
    const page = root.closest('.main-content') || root;
    let timer, active, stopped = false, disposed = false, attempt = 0;
    const hidden = () => disposed || !root.isConnected || page.hidden || document.hidden;

    function stop() {
      clearTimeout(timer);
      active?.controller.abort();
      active = null;
      pause?.();
    }

    function load() {
      if (hidden() || stopped) return Promise.resolve();
      if (active) return active.promise;
      clearTimeout(timer);
      const controller = new AbortController();
      const request = { controller };
      active = request;
      const slowTimer = setTimeout(() => { if (active === request && !hidden()) slow?.(slowText); }, 8000);
      const limit = setTimeout(() => controller.abort(), timeout);
      request.promise = (async () => {
        let retry = false;
        try {
          const data = await read(controller.signal);
          if (active !== request || hidden()) return;
          if (controller.signal.aborted) throw failure(504);
          retry = success(data) === false;
          if (!retry) {
            attempt = 0;
            stopped = once;
          }
        } catch (err) {
          if (active !== request || hidden()) return;
          stopped = err.retryable === false;
          retry = !stopped;
          error(controller.signal.aborted ? failure(504, { message: '读取超时。' }) : err, retry);
        } finally {
          clearTimeout(limit);
          clearTimeout(slowTimer);
          if (active === request) {
            active = null;
            if (!hidden() && !stopped) timer = setTimeout(load, retry ? delays[attempt++] || 60000 : 60000);
          }
        }
      })();
      return request.promise;
    }

    function visibility() { if (hidden()) stop(); else load(); }
    function show(event) { if (event.persisted) visibility(); }
    const observer = new MutationObserver(visibility);
    observer.observe(page, { attributes: true, attributeFilter: ['hidden'] });
    document.addEventListener('visibilitychange', visibility);
    window.addEventListener('pagehide', stop);
    window.addEventListener('pageshow', show);
    window.ConsoleUI?.onPageCleanup?.(() => {
      disposed = true;
      stop();
      observer.disconnect();
      document.removeEventListener('visibilitychange', visibility);
      window.removeEventListener('pagehide', stop);
      window.removeEventListener('pageshow', show);
    });
    return { load };
  }
  window.BoyiLiveRead = { create, json, failure, delays, slowText };
})();
