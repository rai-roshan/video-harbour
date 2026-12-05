importScripts("formats.js", "resolution.js");
// Serialize per-tab updates so simultaneous response headers cannot lose candidates.
const registry = fetch(chrome.runtime.getURL("formats.json")).then(response => response.json());
const pending = new Map();
function serial(tab, action) {
  const work = (pending.get(tab) || Promise.resolve()).catch(() => {}).then(action);
  pending.set(tab, work);
  work.finally(() => { if (pending.get(tab) === work) pending.delete(tab); }).catch(console.error);
  return work;
}
const matchesURL = (item, url) => item.url === url || item.deliveryURL === url;
function record(tab, url, mime, element = false, mediaTitle = "", observation = null, entryURL = null) {
  if (tab < 0) return;
  serial(tab, async () => {
    const type = identify(await registry, url, mime, element);
    if (!type) return;
    const key = String(tab);
    let items = (await chrome.storage.session.get(key))[key] || [];
    const entry = type.kind === "direct" && entryURL ? entryURL : url;
    const redirected = entry !== url;
    const existing = items.find(i => i.url === entry)
      || items.find(i => redirected ? i.url === url : matchesURL(i, url));
    const label = typeof mediaTitle === "string" ? mediaTitle.trim().replace(/\s+/g, " ") : "";
    if (existing) {
      const improvedType = existing.kind === "direct" && type.kind !== "direct";
      const playerURL = element ? redactedURL(url) : null;
      if (improvedType || observation || (label && label !== existing.mediaTitle)
          || (playerURL && playerURL !== existing.playerURL)) {
        if (redirected) {
          existing.url = entry;
          existing.deliveryURL = url;
          Object.assign(existing, type);
          const duplicate = items.find(i => i !== existing && i.url === url);
          if (duplicate) {
            existing.mediaTitle ||= duplicate.mediaTitle;
            existing.playerURL ||= duplicate.playerURL;
            existing.players = {...duplicate.players, ...existing.players};
            existing.size ||= duplicate.size;
            existing.duration ??= duplicate.duration;
            items = items.filter(i => i !== duplicate);
            await chrome.action.setBadgeText({tabId:tab, text:String(items.length)});
          }
        }
        if (observation && (observation.media || existing.observation?.media !== true)) {
          // A range request directly to the delivery URL still belongs to this chain.
          if (!redirected && url === existing.deliveryURL) {
            observation.redirects = existing.observation?.redirects;
          }
          existing.observation = observation;
        }
        if (improvedType) Object.assign(existing, type);
        if (playerURL) existing.playerURL = playerURL;
        if (label) existing.mediaTitle = label;
        await chrome.storage.session.set({[key]:items});
      }
      return;
    }
    // TS is also a direct container. Expose it from the player, suppress network fragments.
    if (!element && type.suffix === "ts") return;
    const item = {url:entry, ...type, id:crypto.randomUUID(), mediaTitle:label, observation};
    if (redirected) item.deliveryURL = url;
    if (element) item.playerURL = redactedURL(url);
    items = [item, ...items].slice(0, 100);
    await chrome.storage.session.set({[key]:items});
    await chrome.action.setBadgeText({tabId:tab, text:String(items.length)});
  });
}
// Keep header presence and the referrer without its query. Redirects reuse request IDs.
const mediaFilter = {urls:["http://*/*", "https://*/*"], types:["media"]};
const sentMedia = new Map();
const mediaRedirects = new Map();
chrome.webRequest.onSendHeaders.addListener(d => {
  if (d.tabId < 0) return;
  const names = new Set(d.requestHeaders.map(h => h.name.toLowerCase()));
  const headers = ["range", "referer", "origin", "cookie", "authorization"].filter(h => names.has(h));
  let referer;
  const value = d.requestHeaders.find(h => h.name.toLowerCase() === "referer")?.value;
  if (value) {
    try {
      const parsed = new URL(value);
      if (["http:", "https:"].includes(parsed.protocol) && !parsed.username && !parsed.password) {
        referer = parsed.origin + parsed.pathname;
      }
    } catch { /* Ignore malformed referrers. */ }
  }
  sentMedia.set(d.requestId, {url:d.url, headers, referer});
}, mediaFilter, ["requestHeaders", "extraHeaders"]);

function observedHop(d) {
  const url = new URL(d.url);
  const sent = sentMedia.get(d.requestId);
  return {host:url.host, url:redactedURL(d.url), status:d.statusCode,
    endpoint:url.origin + url.pathname, referer:sent?.url === d.url ? sent.referer : undefined};
}

chrome.webRequest.onBeforeRedirect.addListener(d => {
  if (d.tabId < 0 || !/^https?:/.test(d.redirectUrl)) return;
  const chain = mediaRedirects.get(d.requestId) || {entry:d.url, hops:[]};
  chain.hops.push(observedHop(d));
  mediaRedirects.set(d.requestId, chain);
}, mediaFilter);
for (const event of [chrome.webRequest.onCompleted, chrome.webRequest.onErrorOccurred]) {
  event.addListener(d => {
    sentMedia.delete(d.requestId);
    mediaRedirects.delete(d.requestId);
  }, mediaFilter);
}
chrome.webRequest.onHeadersReceived.addListener(d => {
  if (d.statusCode < 200 || d.statusCode >= 300) return;
  const mime = d.responseHeaders?.find(h => h.name.toLowerCase() === "content-type")?.value;
  const sent = sentMedia.get(d.requestId);
  const chain = mediaRedirects.get(d.requestId);
  const observation = {
    ...observedHop(d),
    time:d.timeStamp, headers:sent?.url === d.url ? sent.headers : null,
    cached:d.fromCache === true, redirects:chain?.hops, media:d.type === "media"
  };
  record(d.tabId, d.url, mime, false, "", observation, chain?.entry);
}, {urls:["http://*/*","https://*/*"]}, ["responseHeaders"]);
chrome.webNavigation.onCommitted.addListener(d => {
  if (d.frameId === 0) serial(d.tabId, async () => {
    await chrome.storage.session.remove(String(d.tabId));
    await chrome.action.setBadgeText({tabId:d.tabId, text:""});
  });
});
chrome.tabs.onRemoved.addListener(tab => serial(tab, () => chrome.storage.session.remove(String(tab))));
function updatePlayback(tab, owner, url, size, playing, duration) {
  return serial(tab, async () => {
    const key = String(tab);
    const items = (await chrome.storage.session.get(key))[key] || [];
    let changed = false;
    for (const item of items) {
      const match = matchesURL(item, url) && (size || playing);
      const old = item.players?.[owner];
      if (match && (old?.width !== size?.width || old?.height !== size?.height || old?.playing !== playing || item.duration !== duration)) {
        item.players ||= {};
        item.players[owner] = {...size, playing};
        item.duration = duration;
        if (item.kind === "direct" && size) item.size = size;
        changed = true;
      } else if (!match && old) {
        delete item.players[owner];
        changed = true;
      }
    }
    if (changed) await chrome.storage.session.set({[key]:items});
  });
}

async function manifestText(response) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let text = "", bytes = 0;
  for (;;) {
    const {value, done} = await reader.read();
    if (done) return text + decoder.decode();
    bytes += value.length;
    if (bytes > 2 * 1024 * 1024) {
      await reader.cancel();
      throw Error("Manifest too large to preview");
    }
    text += decoder.decode(value, {stream:true});
  }
}

const inspections = new Map();
async function inspectManifest(tab, id) {
  const key = String(tab);
  const item = (await chrome.storage.session.get(key))[key]?.find(i => i.id === id);
  if (!item || item.kind === "direct" || item.variants) return;
  let variants = [], duration = null;
  try {
    const response = await fetch(item.url, {signal:AbortSignal.timeout(10000)});
    if (response.ok) {
      const text = await manifestText(response);
      if (item.kind === "hls") {
        variants = hlsVariants(text, response.url);
        if (/^#EXT-X-ENDLIST\s*$/m.test(text)) {
          const segments = [...text.matchAll(/^#EXTINF:([\d.]+),/gm)];
          duration = segments.reduce((sum, entry) => sum + Number(entry[1]), 0);
        }
      }
      else {
        // DOMParser is available in document contexts, including the isolated content script.
        const preview = await chrome.tabs.sendMessage(tab, {type:"parseDash", text}, {frameId:0})
          .catch(() => chrome.runtime.sendMessage({type:"parseDashPreview", text}));
        ({variants, duration} = preview);
      }
    }
  } catch { /* Missing or expired metadata still leaves a downloadable candidate. */ }
  await serial(tab, async () => {
    const items = (await chrome.storage.session.get(key))[key] || [];
    const current = items.find(i => i.id === id);
    if (!current) return; // Navigation replaced this candidate while the request ran.
    current.manifestDuration = Number.isFinite(duration) && duration > 0 ? duration : null;
    current.variants = Array.isArray(variants) ? variants : [];
    await chrome.storage.session.set({[key]:items});
  });
}

chrome.runtime.onMessage.addListener((m,s,reply) => {
  if (s.tab && m.type === "source") record(s.tab.id, m.url, m.mime, true, m.mediaTitle);
  if (s.tab && m.type === "playback") {
    updatePlayback(s.tab.id, s.frameId + ":" + m.player, m.url, dimensions(m.size?.width, m.size?.height), m.playing === true, Number.isFinite(m.duration) && m.duration > 0 ? m.duration : null);
  }
  if (m.type === "inspectManifest" && s.url === chrome.runtime.getURL("popup.html")) {
    if (!inspections.has(m.id)) {
      inspections.set(m.id, inspectManifest(m.tab, m.id).finally(() => inspections.delete(m.id)));
    }
    inspections.get(m.id).then(() => reply(true), () => reply(false));
    return true;
  }
});
