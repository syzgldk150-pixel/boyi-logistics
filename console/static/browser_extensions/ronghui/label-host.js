(() => {
  'use strict';
  const origins = ['https://boyi.homes', 'https://100.107.181.3:8443'];
  if (!origins.includes(location.origin)) return;
  const child = window !== window.top;
  if (child && (location.ancestorOrigins.length !== 1 || location.ancestorOrigins[0] !== location.origin)) return;

  // The Console can switch modules without replacing this document.
  window.addEventListener('message', async event => {
    const data = event.data;
    if (event.source !== window || event.origin !== location.origin || !event.isTrusted ||
        data?.type !== 'boyi:original-label' || typeof data.requestId !== 'string' ||
        !(location.pathname === '/ocr/boyi/frame' || (!child && location.pathname === '/electronic-labels'))) return;
    const {requestId, platform, number, kind} = data;
    if (!/^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/i.test(requestId)) return;
    let ok = false;
    if (navigator.userActivation.isActive && Object.keys(data).length === 5) {
      try {
        const response = await chrome.runtime.sendMessage({type:'open-original-label', requestId, platform, number, kind});
        ok = response?.ok === true;
      } catch {
        // A detached extension context cannot open the requested tab.
      }
    }
    const message = ok ? '已打开原站标签页，请核实登录和运单后在原站确认打印。若需要登录，请登录后回到博益重新打开。' :
      '未能确认原站标签页已打开。请核对单号、原页助手版本和已打开的标签页。';
    window.postMessage({type:'boyi:original-label-result', requestId, ok, message}, location.origin);
  });
})();
