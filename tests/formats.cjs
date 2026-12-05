const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const context = vm.createContext({URL});
vm.runInContext(fs.readFileSync("extension/formats.js", "utf8"), context);
const registry = JSON.parse(fs.readFileSync("extension/formats.json"));
const identify = (...args) => context.identify(registry, ...args);
for (const ext of ["mp4","mov","webm","mkv","avi","flv","wmv","3gp","mxf","m2ts"]) {
  assert.equal(identify("https://example.test/video." + ext + "?signed=1").suffix, ext);
}
assert.equal(identify("https://example.test/token","application/dash+xml").kind, "dash");
assert.equal(identify("https://example.test/token","application/vnd.apple.mpegurl").kind, "hls");
assert.equal(identify("https://example.test/token","video/webm; codecs=vp9").suffix, "webm");
assert.equal(identify("https://example.test/token","",true).suffix, "media");
for (const url of ["blob:https://example.test/123","file:///movie.mp4","https://example.test/chunk.m4s"]) {
  assert.equal(identify(url, "video/mp4"), null);
}
console.log("Format detection passed");

const popup = fs.readFileSync("extension/popup.js", "utf8");
vm.runInContext(popup.slice(0, popup.indexOf("(async () =>")), context);
const stream = {kind:"hls", suffix:"m3u8", url:"https://example.test/master.m3u8?token=" + "a".repeat(400)};
const direct = {kind:"direct", suffix:"mp4", url:"https://example.test/path/First%20Lesson.mp4"};
const rows = context.labelItems([stream, {...stream}, direct, {...direct, mediaTitle:"Opening credits"}], "Course");
assert.equal(rows[0].label, "Course (2)");
assert.equal(rows[1].label, "Course");
assert.equal(rows[2].label, "First Lesson");
assert.equal(rows[3].label, "Opening credits");
assert.equal(rows[0].item.url, stream.url);
assert.equal(context.labelItems([stream], "")[0].label, "Video 1");
console.log("Media labels passed");
