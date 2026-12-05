function redactedURL(source) {
  const url = new URL(source);
  return url.protocol + "//" + url.host + url.pathname + (url.search ? "?[redacted]" : "");
}

function identify(registry, raw, mime = "", mediaElement = false) {
  let url;
  try { url = new URL(raw); } catch { return null; }
  if (!["https:", "http:"].includes(url.protocol) || url.username || url.password) return null;
  const ext = url.pathname.split("/").pop().split(".").pop().toLowerCase();
  mime = mime.split(";")[0].trim().toLowerCase();
  if (ext === "m3u8" || /mpegurl/.test(mime)) return {kind:"hls", suffix:"m3u8"};
  if (ext === "mpd" || mime === "application/dash+xml") return {kind:"dash", suffix:"mpd"};
  if (["m4s","cmfv","cmfa"].includes(ext) || mime === "text/html") return null;
  const suffix = registry.extensions[ext] ?? registry.mime[mime];
  if (typeof suffix === "string" || mediaElement || /^(video|audio)\//.test(mime)) return {kind:"direct", suffix:typeof suffix === "string" ? suffix : "media"};
  return null;
}
