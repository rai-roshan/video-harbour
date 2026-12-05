function filenameLabel(source) {
  let name = new URL(source).pathname.replace(/\/+$/, "").split("/").pop();
  try { name = decodeURIComponent(name); } catch { return ""; }
  name = name.replace(/\.[^.]+$/, "").replace(/[_+-]+/g, " ").replace(/\s+/g, " ").trim();
  if (/^(master|index|manifest|playlist|video|audio|stream|media|chunklist|rendition|segment)(?:\s+\d+)?$/i.test(name)) return "";
  return name.length <= 100 && !/^[a-f0-9]{16,}$/i.test(name) ? name : "";
}

function labelItems(items, pageTitle) {
  const labelsByFormat = new Map();
  // Give the earliest discovery the first label even when newer items appear above it.
  return [...items].reverse().map((item, index) => {
    const base = item.mediaTitle || filenameLabel(item.url) || pageTitle?.trim() || `Video ${index + 1}`;
    const format = item.kind === "direct" ? item.suffix.toUpperCase() : item.kind.toUpperCase() + " stream";
    const used = labelsByFormat.get(format) || new Set();
    let label = base;
    for (let number = 2; used.has(label.toLowerCase()); number++) label = `${base} (${number})`;
    used.add(label.toLowerCase());
    labelsByFormat.set(format, used);
    return {item, label, format};
  }).reverse();
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

const bridge = message => chrome.runtime.sendNativeMessage("local.videoharbor.bridge", {
  version:1, ...message
});
const playing = item => Object.values(item.players || {}).some(player => player.playing);
const hopLabel = ({host, status}) => host ? `${host} HTTP ${status}` : `HTTP ${status}`;
const hopChain = hops => hops.map(hopLabel).join(" → ");

async function hashURL(url) {
  if (!url) return null;
  const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(url.split("#")[0]));
  return Array.from(new Uint8Array(bytes), byte => byte.toString(16).padStart(2, "0")).join("");
}

function probeLabel(result, chromeTargetHash) {
  const chain = hopChain(result.hops || []);
  if (!result.ok) return [chain, result.error].filter(Boolean).join(" → ");
  let target;
  if (chromeTargetHash) {
    if (result.hops?.length === 1) target = "No delivery URL issued";
    else if (result.targetHash) target = result.targetHash === chromeTargetHash
      ? "Same delivery URL as Chrome" : "Different delivery URL from Chrome";
  }
  return [chain || hopLabel(result), result.mime, result.contentRange, target].filter(Boolean).join(" · ");
}

function referrerContext(item) {
  const seen = item.observation;
  if (!seen) return {};
  const referrers = [...(seen.redirects || []), seen]
    .filter(hop => hop.endpoint && hop.referer)
    .map(({endpoint, referer}) => ({endpoint, referer}));
  return referrers.length ? {referrers} : {};
}

function sourceDetails(item, description) {
  const lines = [description, `Mac handoff URL · ${redactedURL(item.url)}`];
  if (item.playerURL) lines.push(`Player source · ${item.playerURL}`);
  const seen = item.observation;
  if (seen) {
    lines.push(`Observed in Chrome · ${new Date(seen.time).toLocaleString()}`);
    [...(seen.redirects || []), seen].forEach((hop, index) => {
      const fallback = index === 0 && seen.redirects?.length ? item.url : item.deliveryURL || item.url;
      lines.push(`${index + 1}. HTTP ${hop.status} · ${hop.url || (hop === seen || index === 0 ? redactedURL(fallback) : hop.host)}`);
      if (hop.referer) lines.push(`   Referrer · ${hop.referer}`);
    });
  }
  return lines.join("\n");
}

function createRow() {
  const row = element("section");
  const title = element("strong");
  const metadata = element("small");
  const actions = element("div", "", "actions");
  const download = element("button", "Download", "primary");
  const quality = element("select");
  for (const value of [0, 2160, 1080, 720, 480]) {
    const option = element("option", value ? `Up to ${value}p` : "Best available");
    option.value = value;
    quality.append(option);
  }
  const more = element("details");
  const summary = element("summary", "More");
  const showDetails = element("button", "Source Details");
  const compare = element("button", "Compare requests");
  more.append(summary, showDetails, compare);
  more.addEventListener("keydown", event => {
    if (event.key === "Escape" && more.open) {
      more.open = false;
      summary.focus();
      event.preventDefault();
      event.stopPropagation();
    }
  });
  const status = element("p", "", "status");
  status.setAttribute("role", "status");
  const diagnostic = element("p", "", "status");
  diagnostic.setAttribute("role", "status");
  const details = element("div", "", "source-details");
  details.hidden = true;
  const heading = element("strong", "Source Details");
  const trace = element("pre");
  const copy = element("button", "Copy diagnostics");
  const closeDetails = element("button", "Close");
  const copyStatus = element("p", "", "status");
  copyStatus.setAttribute("role", "status");
  details.append(heading, trace, copy, closeDetails, copyStatus);
  actions.append(download, quality, more);
  row.append(title, metadata, actions, status, diagnostic, details);
  const options = element("details");
  options.append(element("summary", "Output and tracks"));
  function picker(name, values) {
    const label = element("label", name + " ");
    const select = element("select");
    for (const [value, text] of values) select.add(new Option(text, value));
    label.append(select);
    options.append(label);
    return select;
  }
  const container = picker("Container", [["mkv","MKV"], ["mp4","MP4 when compatible"]]);
  const audio = picker("Audio", [["","Default audio"]]);
  const subtitle = picker("Subtitles", [["","None"]]);
  const tracks = element("button", "Find available tracks");
  options.append(tracks);
  const group = element("details");
  const groupLabel = element("summary");
  const children = element("div");
  group.append(groupLabel, children);
  const duration = element("span");
  row.insertBefore(duration, actions);
  row.append(options, group);
  const view = {options, group, groupLabel, children, duration, row, title, metadata, download,
    quality, compare, summary, trace, details};

  showDetails.onclick = () => {
    trace.textContent = sourceDetails(view.item, metadata.textContent);
    details.hidden = false;
    more.open = false;
    copyStatus.textContent = "";
    copy.focus();
  };
  closeDetails.onclick = () => { details.hidden = true; summary.focus(); };
  copy.onclick = async () => {
    try {
      await navigator.clipboard.writeText(trace.textContent);
      copyStatus.textContent = "Diagnostics copied.";
    } catch {
      copyStatus.textContent = "Couldn’t copy automatically. Select the details to copy them.";
    }
  };

  tracks.onclick = async () => {
    tracks.disabled = true;
    try {
      const reply = await bridge({action:"trackChoices", url:view.item.url});
      if (reply.error) throw Error(reply.error);
      for (const [select, codes] of [[audio, reply.audio], [subtitle, reply.subtitle]]) {
        for (const code of codes.split(",").filter(Boolean)) select.add(new Option(code, code));
      }
      diagnostic.textContent = reply.audio || reply.subtitle ? "" : "This stream advertises no language choices.";
      tracks.hidden = true;
    } catch {
      diagnostic.textContent = "Couldn’t read tracks. Check the Mac bridge or retry.";
    } finally { tracks.disabled = false; }
  };
  // aria-disabled keeps focus on the active control while the bridge responds.
  function busy(control, value) {
    if (value) control.setAttribute("aria-disabled", "true");
    else control.removeAttribute("aria-disabled");
  }
  download.onclick = async () => {
    if (download.hasAttribute("aria-disabled")) return;
    const {item, pageTitle} = view;
    busy(download, true);
    status.textContent = "Sending…";
    try {
      const result = await bridge({
        id:item.id, url:item.url, kind:item.kind, suffix:item.suffix,
        ...(item.kind === "direct" ? referrerContext(item) :
          {container:container.value, audio:audio.value, subtitle:subtitle.value}),
        quality:item.kind === "direct" ? 0 : Number(quality.value), title:pageTitle || "Video"
      });
      status.textContent = result.ok
        ? (result.inserted === false ? "Already queued. See Downloads on your Mac." : "Added to queue.")
        : result.error || "Couldn’t add this video. Try again.";
    } catch {
      status.textContent = "Mac app unavailable. Run the bridge installer, then try again.";
    } finally {
      busy(download, false);
    }
  };
  compare.onclick = async () => {
    if (compare.hasAttribute("aria-disabled")) return;
    const item = view.item;
    const {url, deliveryURL, observation:seen} = item;
    more.open = false;
    summary.focus();
    if (!seen || seen.media === false) {
      diagnostic.textContent = "No successful Chrome request for this source yet. Reload the page and play the video.";
      return;
    }
    busy(compare, true);
    const age = Math.max(0, Math.round((Date.now() - seen.time) / 1000));
    const headers = seen.headers === null ? "unavailable" : seen.headers.join(", ") || "none";
    const chain = hopChain([...(seen.redirects || []), seen]);
    const browser = `Chrome · ${chain}${seen.cached ? " (cached)" : ""} · ${age}s ago. Observed headers · ${headers}.`;
    diagnostic.textContent = browser + " Checking from the Mac…";
    try {
      const chromeTargetHash = await hashURL(deliveryURL);
      const result = await bridge({action:"compareDirect", url});
      diagnostic.textContent = browser + ` Mac GET · ${probeLabel(result, chromeTargetHash)}.`;
      const scope = referrerContext(item);
      if ([401, 403, 404, 410].includes(result.status) && scope.referrers) {
        const referred = await bridge({action:"compareDirect", url, ...scope});
        const sent = referred.refererSent ? "" : " · Referrer not sent";
        diagnostic.textContent += ` Mac GET with Referer · ${probeLabel(referred, chromeTargetHash)}${sent}.`;
      } else if (result.status === 404 && seen.headers?.includes("range")) {
        const ranged = await bridge({action:"compareDirect", url, range:true});
        diagnostic.textContent += ` Mac GET with Range · ${probeLabel(ranged, chromeTargetHash)}.`;
      }
    } catch {
      diagnostic.textContent += " Mac bridge unavailable. Run the bridge installer, then try again.";
    } finally {
      busy(compare, false);
    }
  };
  return view;
}

(async () => {
  const [tab] = await chrome.tabs.query({active:true,currentWindow:true});
  const empty = document.querySelector("#empty");
  if (!tab || ![tab.url, tab.pendingUrl].some(url => /^https?:/.test(url || ""))) {
    empty.textContent = "Open a website with a video to use Video Harbor.";
    return;
  }
  const key = String(tab.id);
  chrome.runtime.onMessage.addListener((m,s,reply) => {
    if (m.type === "parseDashPreview") reply(dashPreview(m.text));
  });
  const requested = new Set();
  const rows = new Map();
  const list = document.querySelector("#items");

  function render(items) {
    empty.textContent = items.length ? "" : "Start playing a video on this page to find its source.";
    const ids = new Set(items.map(i => i.id));
    for (const [id, view] of rows) {
      if (ids.has(id)) continue;
      view.row.remove();
      rows.delete(id);
      requested.delete(id);
    }

    const ordered = labelItems(items, tab.title);
    const focused = document.activeElement;
    const parent = new Map();
    for (const {item} of ordered) {
      if (item.kind !== "hls" || item.variants?.some(v => v.url)) continue;
      const masters = items.filter(m => m.id !== item.id && m.variants?.some(v => v.url === item.url));
      if (masters.length === 1) parent.set(item.id, masters[0].id);
    }
    // Place master rows first so a linked rendition always has a mounted parent.
    const active = new Set(items.filter(playing).flatMap(i => [i.id, parent.get(i.id)]));
    ordered.sort((a,b) => Number(parent.has(a.item.id)) - Number(parent.has(b.item.id)) ||
      Number(active.has(b.item.id)) - Number(active.has(a.item.id)) ||
      Number(a.item.kind === "direct") - Number(b.item.kind === "direct"));
    const positions = new Map();
    for (const {item, label, format} of ordered) {
      if (!rows.has(item.id)) rows.set(item.id, createRow());
      const view = rows.get(item.id);
      view.item = item;
      view.pageTitle = tab.title;
      const direct = item.kind === "direct";
      view.title.textContent = view.title.title = label;
      view.download.setAttribute("aria-label", `Download ${label}`);
      view.quality.setAttribute("aria-label", `Quality for ${label}`);
      view.summary.setAttribute("aria-label", `More options for ${label}`);
      view.quality.hidden = direct;
      view.compare.hidden = !direct;
      view.options.hidden = direct;
      const seconds = Math.floor(item.duration || item.manifestDuration || 0);
      const clock = [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60];
      view.duration.textContent = seconds ? "Duration " + clock.map(n => String(n).padStart(2, "0")).join(":") : "";
      const count = [...parent.values()].filter(id => id === item.id).length;
      view.group.hidden = !count;
      view.groupLabel.textContent = "Renditions (" + count + ")";
      const info = resolutionLabels(item, items);
      view.metadata.textContent = [format, info.available, playing(item) && !info.playing ? "Playing" : ""].filter(Boolean).join(" · ");
      view.metadata.title = info.hover;
      if (info.playing) view.metadata.append(document.createElement("br"), info.playing);
      if (!view.details.hidden) {
        const text = sourceDetails(item, view.metadata.textContent);
        if (view.trace.textContent !== text) view.trace.textContent = text;
      }
      if (!direct && !item.variants && !requested.has(item.id)) {
        requested.add(item.id);
        chrome.runtime.sendMessage({type:"inspectManifest", tab:tab.id, id:item.id}).catch(console.error);
      }
      const owner = rows.get(parent.get(item.id));
      const target = owner ? owner.children : list;
      if (owner && playing(item)) owner.group.open = true;
      const position = positions.get(target) || 0;
      const before = target.children[position] || null;
      if (before !== view.row) {
        if (target.moveBefore && view.row.isConnected) target.moveBefore(view.row, before);
        else target.insertBefore(view.row, before);
      }
      positions.set(target, position + 1);
    }
    if (focused?.isConnected && focused !== document.activeElement) focused.focus({preventScroll:true});
  }

  let changed = false;
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area !== "session" || !changes[key]) return;
    changed = true;
    render(changes[key].newValue || []);
  });
  const stored = await chrome.storage.session.get(key);
  if (!changed) render(stored[key] || []);
})().catch(() => {
  document.querySelector("#empty").textContent = "Couldn’t read this tab’s media sources. Reopen Video Harbor to try again.";
});
