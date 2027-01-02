// The Console host: the public domain, or its Tailscale address while the domain is offline.
const BOYI_ORIGINS = ['https://boyi.homes', 'https://100.107.181.3:8443'];
const HOST = 'tms.ronghuiwl.com';
const BEST_HOST = 'v5.800best.com';
const activeTabs = new Set();
const bestTabs = new Set();
const ready = Promise.all([chrome.declarativeNetRequest.getSessionRules(),
  chrome.storage.session.get('best-embed-tabs')]).then(([rules, stored]) => {
  rules.forEach(rule => (rule.condition.tabIds || []).forEach(id => activeTabs.add(id)));
  (stored['best-embed-tabs'] || []).forEach(id => bestTabs.add(id));
});
const stats = {adapted:0, failed:0, captured:0};
globalThis.embedProofStats = stats;
function applicableDomain(domain, host = HOST) {
  const value = domain.replace(/^\./, '').toLowerCase();
  return host === value || host.endsWith('.' + value);
}
function existingCookieDetails(cookie, host = HOST) {
  const details = {url:'https://' + host + cookie.path, name:cookie.name,
    value:cookie.value, path:cookie.path, secure:true, sameSite:'no_restriction',
    httpOnly:cookie.httpOnly, storeId:cookie.storeId};
  if (!cookie.hostOnly) details.domain = cookie.domain;
  if (!cookie.session) details.expirationDate = cookie.expirationDate;
  if (cookie.partitionKey) details.partitionKey = cookie.partitionKey;
  return details;
}
function receivedCookieDetails(header, responseUrl) {
  const u = new URL(responseUrl);
  if (![HOST, BEST_HOST].includes(u.hostname) || u.protocol !== 'https:') return null;
  const parts = header.split(';');
  const pair = parts.shift();
  const equals = pair.indexOf('=');
  if (equals <= 0) return null;
  const details = {url:u.origin + u.pathname, name:pair.slice(0,equals).trim(),
    value:pair.slice(equals+1).trim(), secure:true, sameSite:'no_restriction',httpOnly:false};
  let maxAge;
  for (const piece of parts) {
    const split = piece.indexOf('=');
    const key = (split < 0 ? piece : piece.slice(0,split)).trim().toLowerCase();
    const value = split < 0 ? '' : piece.slice(split+1).trim();
    if (key === 'domain') { if (!applicableDomain(value, u.hostname)) return null; details.domain = value; }
    if (key === 'path' && value.startsWith('/')) details.path = value;
    if (key === 'httponly') details.httpOnly = true;
    if (key === 'expires' && Number.isFinite(Date.parse(value))) details.expirationDate = Date.parse(value)/1000;
    if (key === 'max-age' && /^-?\d+$/.test(value)) maxAge = Number(value);
    if (key === 'partitioned') return null;
  }
  if (maxAge !== undefined) details.expirationDate = maxAge <= 0 ? 1 : Date.now()/1000 + maxAge;
  return details;
}
async function adaptCookie(details) {
  try { await chrome.cookies.set(details); stats.adapted++; return true; }
  catch { stats.failed++; return false; }
}
chrome.cookies.onChanged.addListener(async ({removed, cookie}) => {
  if (removed || (cookie.secure && cookie.sameSite === 'no_restriction')) return;
  const host = applicableDomain(cookie.domain, HOST) ? HOST :
    applicableDomain(cookie.domain, BEST_HOST) ? BEST_HOST : null;
  if (!host) return;
  await ready;
  // Native pages also refresh login data with document.cookie. These writes
  // have no Set-Cookie response header and must retain the embed attributes.
  if ((host === HOST ? activeTabs : bestTabs).size) {
    await adaptCookie(existingCookieDetails(cookie, host));
  }
});
chrome.webRequest.onHeadersReceived.addListener(async response => {
  await ready;
  const host = new URL(response.url).hostname;
  if (!(host === HOST ? activeTabs : bestTabs).has(response.tabId)) return;
  const headers = (response.responseHeaders || []).filter(h => h.name.toLowerCase() === 'set-cookie');
  for (const header of headers) {
    if (typeof header.value !== 'string') continue;
    const details = receivedCookieDetails(header.value,response.url);
    if (details) { stats.captured++; await adaptCookie(details); }
  }
}, {urls:['https://' + HOST + '/*', 'https://' + BEST_HOST + '/*']}, ['responseHeaders','extraHeaders']);
chrome.runtime.onMessage.addListener((message, sender, reply) => {
  if (!['prepare-ronghui-embed', 'prepare-best-embed'].includes(message?.type)) return;
  const origin = new URL(sender.url || 'https://invalid.local');
  if (!BOYI_ORIGINS.includes(origin.origin) || sender.frameId !== 0 || !sender.tab) {
    reply({ok:false}); return;
  }
  (async () => {
    await ready;
    const tabId = sender.tab.id;
    const host = message.type === 'prepare-best-embed' ? BEST_HOST : HOST;
    if (host === BEST_HOST) {
      bestTabs.add(tabId);
      await chrome.storage.session.set({'best-embed-tabs':[...bestTabs]});
    } else {
      activeTabs.add(tabId);
      const currentRules = await chrome.declarativeNetRequest.getSessionRules();
      const tabIds = [...activeTabs];
      await chrome.declarativeNetRequest.updateSessionRules({
        removeRuleIds:currentRules.map(rule => rule.id),
        addRules:[
          {id:1,priority:1,action:{type:'upgradeScheme'},
            condition:{urlFilter:'|http://' + HOST + '/',tabIds}},
          {id:2,priority:2,action:{type:'modifyHeaders',responseHeaders:[
            {header:'location',operation:'set',value:'https://' + HOST + '/system/login'}]},
            condition:{requestDomains:[HOST],tabIds,responseHeaders:[
              {header:'location',values:['http://' + HOST + '/system/login*']}]} }
        ]
      });
    }
    const cookies = await chrome.cookies.getAll({domain:host});
    const results = await Promise.all(cookies.filter(c => applicableDomain(c.domain, host))
      .map(c => adaptCookie(existingCookieDetails(c, host))));
    reply({ok:results.every(Boolean)});
  })().catch(() => reply({ok:false}));
  return true;
});
chrome.tabs.onRemoved.addListener(async tabId => {
  labelTabs.delete(tabId);
  await ready;
  activeTabs.delete(tabId);
  bestTabs.delete(tabId);
  await chrome.storage.session.set({'best-embed-tabs':[...bestTabs]});
  const rules = await chrome.declarativeNetRequest.getSessionRules();
  const tabIds = [...activeTabs];
  await chrome.declarativeNetRequest.updateSessionRules({
    removeRuleIds:rules.map(rule => rule.id),
    addRules:tabIds.length ? rules.map(rule => ({...rule,condition:{...rule.condition,tabIds}})) : []
  });
  await chrome.storage.session.remove('original-login-' + tabId);
});

const ORIGINAL_ENTRIES = {
  ronghui: 'https://tms.ronghuiwl.com/module/index?mv=index',
  best: 'https://v5.800best.com/baseService/transOrder/networkProductOrder',
  yunda: 'https://kyinms.yunda56.com/ky_inms/public/index.php/business/waybill/entry/indexNew.html?page=tab&p=nil'
};
// A label request is independent of the embedded entry and login tabs. No
// number, callback URL or correlation parameter is placed in the carrier URL.
const LABEL_ENTRIES = {
  ronghui: ORIGINAL_ENTRIES.ronghui,
  yunda: ORIGINAL_ENTRIES.yunda,
  best: 'https://v5.800best.com/baseService/others/printSupplement'
};
const labelTTL = 20000;
const recentLabels = new Map();
const labelTabs = new Map();
const blankTabs = new Map();

async function openLabel(message, sender) {
  const {platform, kind, number, requestId} = message;
  const source = new URL(sender.url);
  // Chrome retains the content script's initial sender.url across pushState.
  // The top tab's URL is the current Console route, supplied by the browser.
  const top = new URL(sender.tab.url);
  const route = sender.frameId === 0 ? top.pathname : source.pathname;
  if (Object.keys(message).length !== 5 || !BOYI_ORIGINS.includes(source.origin) ||
      top.origin !== source.origin || !Number.isInteger(sender.tab.id) ||
      !(route === '/ocr/boyi/frame' || (sender.frameId === 0 && route === '/electronic-labels')) ||
      typeof requestId !== 'string' || !/^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/i.test(requestId) ||
      typeof number !== 'string' || !/^[A-Za-z0-9-]{4,40}$/.test(number) ||
      typeof platform !== 'string' || !Object.hasOwn(LABEL_ENTRIES, platform) ||
      !(platform === 'best' ? kind === 'main' : ['child', 'receipt'].includes(kind))) return {ok:false};
  const now = Date.now();
  for (const [id, expiry] of recentLabels) if (expiry <= now) recentLabels.delete(id);
  if (recentLabels.has(requestId)) return {ok:false};
  const expires = now + labelTTL;
  recentLabels.set(requestId, expires);
  const tab = await chrome.tabs.create({url:'about:blank'});
  // Wait for the blank document to finish before arming the one navigation.
  if (tab.status !== 'complete') {
    await new Promise((resolve, reject) => {
      const timeout = setTimeout(() => { blankTabs.delete(tab.id); reject(new Error('tab')); }, 3000);
      blankTabs.set(tab.id, () => { clearTimeout(timeout); resolve(); });
    });
  }
  // Never persist label data. Closing the tab or losing this worker cancels the hand-off.
  labelTabs.set(tab.id, {platform, number, kind, expires});
  setTimeout(() => labelTabs.delete(tab.id), labelTTL);
  try {
    await chrome.tabs.update(tab.id, {url:LABEL_ENTRIES[platform]});
  } catch (error) {
    labelTabs.delete(tab.id);
    throw error;
  }
  return {ok:true};
}

chrome.runtime.onMessage.addListener((message, sender, reply) => {
  if (message?.type === 'open-original-label') {
    openLabel(message, sender).then(reply, () => reply({ok:false}));
    return true;
  }
  if (message?.type !== 'claim-original-label') return;
  if (sender.frameId !== 0 || !sender.documentId) { reply(null); return; }
  const id = sender.tab?.id;
  // Consume before replying, without awaiting anything between lookup and removal.
  const task = labelTabs.get(id);
  labelTabs.delete(id);
  reply(task && sender.url === LABEL_ENTRIES[task.platform] && Date.now() < task.expires ? task : null);
});

// An initial load finishing without a receiver (for example SSO) consumes
// the opportunity. Signing in and revisiting a target never resumes a job.
chrome.tabs.onUpdated?.addListener((id, changes) => {
  if (changes.status !== 'complete') return;
  const blankReady = blankTabs.get(id);
  if (blankReady) {
    blankTabs.delete(id);
    blankReady();
    return;
  }
  labelTabs.delete(id);
});

chrome.runtime.onMessage.addListener((message, sender, reply) => {
  if (!['open-original-login', 'original-login-ready'].includes(message?.type)) return;
  const provider = message.provider;
  if (!Object.hasOwn(ORIGINAL_ENTRIES, provider) || sender.frameId !== 0 || !sender.tab) {
    reply({ok:false}); return;
  }
  const source = new URL(sender.url || 'https://invalid.local');
  (async () => {
    if (message.type === 'open-original-login') {
      if (!BOYI_ORIGINS.includes(source.origin) || !/^entry-\d+$/.test(message.entryId)) return {ok:false};
      // Store the destination before navigation, including an already logged-in page.
      const login = await chrome.tabs.create({url:'about:blank', openerTabId:sender.tab.id});
      const key = 'original-login-' + login.id;
      await chrome.storage.session.set({[key]:{
        hostTabId:sender.tab.id, entryId:message.entryId, provider
      }});
      await chrome.tabs.update(login.id, {url:ORIGINAL_ENTRIES[provider]});
      return {ok:true};
    }
    const expected = new URL(ORIGINAL_ENTRIES[provider]);
    const allowedPaths = provider === 'yunda' ? [expected.pathname,
      '/ky_inms/public/index.php/index/index.html'] : [expected.pathname];
    if (source.origin !== expected.origin || !allowedPaths.includes(source.pathname)) return {ok:false};
    const key = 'original-login-' + sender.tab.id;
    const pending = (await chrome.storage.session.get(key))[key];
    if (!pending || pending.provider !== provider) return {ok:false};
    const result = await chrome.tabs.sendMessage(pending.hostTabId, {
      type:'original-login-complete', provider, entryId:pending.entryId
    }, {frameId:0});
    if (!result?.ok) return {ok:false};
    await chrome.storage.session.remove(key);
    await chrome.tabs.update(pending.hostTabId, {active:true});
    await chrome.tabs.remove(sender.tab.id);
    return {ok:true};
  })().then(reply, () => reply({ok:false}));
  return true;
});
