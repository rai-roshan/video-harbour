const playerIds = new WeakMap();
function inspect(player) {
  if (!(player instanceof HTMLMediaElement)) return;
  const labelledBy = player.getAttribute("aria-labelledby")?.trim().split(/\s+/)
    .map(id => player.getRootNode().getElementById(id)?.textContent || "").join(" ").trim();
  const mediaTitle = labelledBy || player.getAttribute("aria-label")?.trim() || player.title;
  const sources = [[player.currentSrc, ""], [player.src, ""]];
  for (const node of player.querySelectorAll("source[src]")) sources.push([node.src, node.type]);
  for (const [url, mime] of sources) {
    if (/^https?:/.test(url)) chrome.runtime.sendMessage({type:"source", url, mime, mediaTitle});
  }
  if (player instanceof HTMLVideoElement) {
    if (!playerIds.has(player)) playerIds.set(player, crypto.randomUUID());
    chrome.runtime.sendMessage({type:"playback", player:playerIds.get(player), url:player.currentSrc,
      duration:Number.isFinite(player.duration) ? player.duration : null,
      size:dimensions(player.videoWidth, player.videoHeight),
      playing:player.isConnected && !player.paused && !player.ended && !player.error});
  }
}
for (const event of ["loadstart","durationchange","loadedmetadata","playing","pause","ended","error","resize","emptied"]) document.addEventListener(event, e => inspect(e.target), true);
document.querySelectorAll("video,audio").forEach(inspect);

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (message.type === "parseDash") respond(dashPreview(message.text));
});
