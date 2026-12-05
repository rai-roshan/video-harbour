// Shared by the service worker, popup and isolated content script.
function dimensions(width, height) {
  width = Number(width);
  height = Number(height);
  return Number.isSafeInteger(width) && width > 0 && Number.isSafeInteger(height) && height > 0
    ? {width, height} : null;
}

function hlsVariants(text, base) {
  const variants = [];
  let size = null, pending = false;
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (line.startsWith("#EXT-X-STREAM-INF:")) {
      // Quoted attributes such as CODECS can contain commas.
      pending = true;
      const attributes = line.slice(line.indexOf(":") + 1).match(/(?:[^,"]|"[^"]*")+/g) || [];
      const value = attributes.map(a => a.trim()).find(a => /^RESOLUTION=\d+x\d+$/i.test(a));
      size = value ? dimensions(...value.split("=")[1].split(/x/i)) : null;
    } else if (line && !line.startsWith("#")) {
      if (pending) {
        try { variants.push({...size, url:new URL(line, base).href}); } catch {}
      }
      pending = false;
      size = null;
    }
  }
  return variants;
}

function dashPreview(text) {
  const doc = new DOMParser().parseFromString(text, "application/xml");
  if (doc.documentElement.localName !== "MPD") return {variants:[]};
  const variants = [];
  for (const set of doc.getElementsByTagNameNS("*", "AdaptationSet")) {
    for (const rep of set.children) {
      if (rep.localName !== "Representation") continue;
      const attr = name => rep.getAttribute(name) || set.getAttribute(name);
      const type = attr("contentType") || attr("mimeType")?.split("/")[0];
      if (type && type !== "video" && type !== "application") continue;
      const size = dimensions(attr("width"), attr("height"));
      if (size) variants.push(size);
    }
  }
  const match = /^PT(?:(\d+(?:\.\d+)?)H)?(?:(\d+(?:\.\d+)?)M)?(?:(\d+(?:\.\d+)?)S)?$/
    .exec(doc.documentElement.getAttribute("mediaPresentationDuration") || "");
  const duration = match && doc.documentElement.getAttribute("type") !== "dynamic"
    ? Number(match[1] || 0)*3600 + Number(match[2] || 0)*60 + Number(match[3] || 0) : null;
  return {variants, duration};

}

function resolutionLabels(item, items) {
  const exact = size => size.width + " × " + size.height;
  if (item.kind === "direct") return {available:item.size ? exact(item.size) : "", hover:"", playing:""};
  const sizes = (item.variants || []).filter(v => v.height && v.width);
  for (const master of items) {
    for (const variant of master.variants || []) if (variant.url === item.url && variant.height && variant.width) sizes.push(variant);
  }
  sizes.sort((a,b) => a.height - b.height || a.width - b.width);
  const heights = [...new Set(sizes.map(s => s.height + "p"))];
  const players = Object.values(item.players || {}).filter(size => size.width && size.height);
  const active = players.find(size => size.playing);
  const selected = active || players.at(-1);
  return {available:heights.length ? "Available: " + heights.join(", ") : "",
    hover:[...new Set(sizes.map(exact))].join(", "), playing:selected ? (active ? "Playing: " : "Player resolution: ") + exact(selected) : ""};
}
