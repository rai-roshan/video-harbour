const assert = require("node:assert/strict");
const {spawn, execFileSync} = require("node:child_process");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const {setTimeout: delay} = require("node:timers/promises");

const {until, cdp} = require("./browser-fixture.cjs");

(async () => {
  const root = fs.mkdtempSync(path.join(require("node:os").tmpdir(), "vh-resolution-"));
  const resources = path.resolve("build/Video Harbor.app/Contents/Resources");
  const fixture = path.join(root,"fixture.mp4");
  execFileSync(path.join(resources,"bin/ffmpeg"),["-v","error","-f","lavfi","-i","color=size=64x96","-t","0.5","-c:v","libx264",fixture]);
  const media=fs.readFileSync(fixture);
  const source = "/portrait.mp4";
  const landscape = path.join(root,"landscape.mp4");
  execFileSync(path.join(resources,"bin/ffmpeg"),["-v","error","-f","lavfi","-i","color=size=128x72","-t","0.5","-c:v","libx264",landscape]);
  const landscapeMedia = fs.readFileSync(landscape);
  let adaptiveMedia = null;
  const counts = {};
  const fixtures = {
    "/adaptive": ["application/vnd.apple.mpegurl", '#EXTM3U\n#EXT-X-STREAM-INF:CODECS="avc1,mp4a",RESOLUTION=1280x720\nchild.m3u8\n#EXT-X-STREAM-INF:RESOLUTION=640x360\nlow.m3u8'],
    "/child.m3u8": ["application/vnd.apple.mpegurl","#EXTM3U\n"],
    "/expired.m3u8": ["application/vnd.apple.mpegurl","#EXTM3U\n"],
    "/movie.mpd": ["application/dash+xml", '<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" mediaPresentationDuration="PT1H2M3S"><Period><AdaptationSet contentType="video" width="1920" height="1080"><Representation/><Representation width="1280" height="720"/></AdaptationSet><AdaptationSet contentType="audio"><Representation width="1" height="1"/></AdaptationSet></Period></MPD>'],
  };
  const server=http.createServer((req,res)=>{
    res.setHeader("Cache-Control","no-store");
    if(req.url==="/"){res.setHeader("Content-Type","text/html");res.end("<title>Local clips</title><body></body>");}
    else if(req.url===source || req.url==="/other.mp4"){
      res.setHeader("Content-Type","video/mp4");res.end(media);
    } else if(req.url === "/adaptive" && adaptiveMedia){
      res.setHeader("Content-Type","video/mp4");res.end(adaptiveMedia);
    } else if(fixtures[req.url]){
      counts[req.url]=(counts[req.url]||0)+1;
      if(req.url==="/expired.m3u8" && counts[req.url]>1) res.statusCode=403;
      res.setHeader("Content-Type",fixtures[req.url][0]);res.end(fixtures[req.url][1]);
    } else {res.statusCode=404;res.end();}
  });
  await new Promise(resolve=>server.listen(0,"127.0.0.1",resolve));
  const start="http://127.0.0.1:"+server.address().port;
  const id="cdmobcemjkogndkbhngnihclkackpkpf";
  const browser=spawn(process.argv[2],["--headless","--no-first-run","--no-default-browser-check","--user-data-dir="+path.join(root,"profile"),"--remote-debugging-port=0","--load-extension="+path.resolve("extension"),start],{stdio:"ignore"});
  const sockets=[];
  try {
    const portPath=path.join(root,"profile/DevToolsActivePort");
    await until(()=>fs.existsSync(portPath));
    const port=fs.readFileSync(portPath,"utf8").split("\n")[0];
    const list=async()=> (await fetch("http://127.0.0.1:"+port+"/json/list")).json();
    const extension="chrome-extension://"+id;
    const service=await until(async()=> (await list()).find(t=>t.url===extension+"/background.js"));
    const bg=await cdp(service.webSocketDebuggerUrl); sockets.push(bg.ws);
    const fixtureTab=await until(async()=> (await list()).find(t=>t.url===start+"/"));
    const fixturePage=await cdp(fixtureTab.webSocketDebuggerUrl); sockets.push(fixturePage.ws);
    await fixturePage.evalCode(`Promise.all(${JSON.stringify(Object.keys(fixtures))}.map(url=>fetch(url).then(r=>r.text())))`);
    await fixturePage.evalCode(`(() => {
      for (const [url,title] of [["/portrait.mp4","Portrait"],["/other.mp4","Second player"]]) {
        const video = document.createElement("video");
        video.title=title; video.preload="auto"; video.src=url; document.body.append(video);
      }
    })()`);
    const getItems="(async()=>{const [t]=await chrome.tabs.query({active:true,currentWindow:true});return (await chrome.storage.session.get(String(t.id)))[t.id]||[];})()";
    await until(async()=> (await bg.evalCode(getItems)).filter(x=>x.size?.height===96).length===2);
    await bg.evalCode(`chrome.tabs.create({url:${JSON.stringify(extension+"/popup.html")},active:false})`);
    const target=await until(async()=> (await list()).find(t=>t.url===extension+"/popup.html"));
    const popup=await cdp(target.webSocketDebuggerUrl); sockets.push(popup.ws);
    const labels=()=>popup.evalCode("[...document.querySelectorAll('section small')].map(n=>n.textContent)");
    try {
      await until(async()=> (await labels()).includes("DASH stream · Available: 720p, 1080p"));
    } catch (error) {
      console.error("Observed media labels", await labels());
      throw error;
    }
    const visible=await labels();
    assert(visible.includes("HLS stream · Available: 360p, 720p"));
    assert(visible.includes("HLS stream · Available: 720p"));
    assert(await popup.evalCode("!!document.querySelector('section details section')"));

    assert(visible.includes("HLS stream"));
    assert.equal(visible.filter(s=>s==="MP4 · 64 × 96").length,2);
    assert(await popup.evalCode("[...document.querySelectorAll('section')].every(s=>!s.querySelector('button').disabled)"));

    for (const scheme of ["light","dark"]) {
      await popup.command("Emulation.setEmulatedMedia",{features:[{name:"prefers-color-scheme",value:scheme}]});
      assert.equal(await popup.evalCode("getComputedStyle(document.body).backgroundColor"),
        scheme === "light" ? "rgb(255, 255, 255)" : "rgb(23, 35, 40)");
      const {nodes} = await popup.command("Accessibility.getFullAXTree");
      assert(nodes.some(n=>n.role.value==="button" && n.name.value.startsWith("Download ")));
      assert(nodes.some(n=>n.role.value==="combobox" && n.name.value.startsWith("Quality for ")));
      await popup.evalCode("document.querySelector('button.primary').focus()");
      await popup.command("Input.dispatchKeyEvent",{type:"keyDown",key:"Tab",code:"Tab",windowsVirtualKeyCode:9});
      await popup.command("Input.dispatchKeyEvent",{type:"keyUp",key:"Tab",code:"Tab",windowsVirtualKeyCode:9});
      assert(await popup.evalCode("document.activeElement.matches('select,summary')"));
    }
    const firstStream = "[...document.querySelectorAll('section')].find(row=>row.querySelector('small').textContent.startsWith('DASH'))";
    await popup.evalCode(`(() => {
      const select = (${firstStream}).querySelector('select');
      select.value = '720';
      select.focus();
    })()`);
    await fixturePage.evalCode(`(() => {
      const video = document.querySelector('video');
      video.muted = true;
      video.loop = true;
      return video.play();
    })()`);
    await until(async()=> (await labels())[0] === "MP4 · 64 × 96 · Playing");
    assert(await popup.evalCode(`(() => {
      const select = (${firstStream}).querySelector('select');
      return document.activeElement === select && select.value === '720';
    })()`));
    await fixturePage.evalCode("document.querySelector('video').pause()");
    await until(async()=> !(await labels()).some(s=>s.endsWith(" · Playing")));

    // Simulate the bridge results while checking the real popup request and per-row feedback.
    assert.equal(await popup.evalCode(`(${firstStream}).querySelector(":scope > span").textContent`), "Duration 01:02:03");
    const send = response => popup.evalCode(`(async () => {
      const row = (${firstStream});
      chrome.runtime.sendNativeMessage = async (name, request) => {
        window.lastQueueRequest = {name, request};
        ${response}
      };
      await row.querySelector('button').onclick();
      return {message:row.querySelector('[role=status]').textContent, ...window.lastQueueRequest};
    })()`);
    await popup.evalCode(`(async () => {
      const row = (${firstStream});
      chrome.runtime.sendNativeMessage = async () => ({audio:"en,fr", subtitle:"es"});
      await [...row.querySelectorAll('button')].find(b=>b.textContent==="Find available tracks").onclick();
      const controls = row.querySelectorAll("details label select");
      controls[0].value="mp4"; controls[1].value="fr"; controls[2].value="es";
    })()`);
    const added = await send("return {ok:true, inserted:true};");
    assert.equal(added.message, "Added to queue.");
    assert.equal(added.name, "local.videoharbor.bridge");
    assert.equal(added.request.url, start + "/movie.mpd");
    assert.equal(added.request.quality, 720);
    assert.deepEqual([added.request.container,added.request.audio,added.request.subtitle],["mp4","fr","es"]);
    assert.match((await send("return {ok:true, inserted:false};")).message, /^Already queued/);
    assert.match((await send("throw Error('Unavailable');")).message, /^Mac app unavailable/);
    assert(await popup.evalCode(`[...document.querySelectorAll('section')].filter(row=>row.querySelector('[role=status]').textContent).length === 1`));

    // Serve real video bytes to the player at the manifest URL to exercise exact URL matching.
    adaptiveMedia = landscapeMedia;
    await fixturePage.evalCode("document.querySelector('video').src='/adaptive'");
    await delay(500);
    await until(async()=> (await labels()).some(s=>s.includes("Player resolution: 128 × 72")));
    adaptiveMedia = media;
    await fixturePage.evalCode("document.querySelector('video').load()");
    await until(async()=> (await labels()).some(s=>s.includes("Player resolution: 64 × 96")));
    await fixturePage.evalCode("fetch('/other.mp4').then(r=>r.blob()).then(b=>document.querySelector('video').src=URL.createObjectURL(b))");
    await until(async()=> !(await labels()).some(s=>s.includes("Player resolution:")));
    const requests={...counts};
    assert(Object.values(requests).every(n=>n===2));
    await popup.evalCode("setTimeout(()=>location.reload(),0)");
    await delay(400);
    await until(async()=> (await labels()).includes("DASH stream · Available: 720p, 1080p"));
    assert.deepEqual(counts,requests);
    await bg.evalCode(`(async () => {
      const [tab] = await chrome.tabs.query({active:true,currentWindow:true});
      const items = (await chrome.storage.session.get(String(tab.id)))[tab.id];
      const master = items.find(i => i.variants?.some(v=>v.url?.endsWith('/child.m3u8')));
      await chrome.storage.session.set({[tab.id]:[...items,{...master,id:crypto.randomUUID(),url:master.url+'?another'}]});
    })()`);
    await until(async()=> await popup.evalCode("document.querySelectorAll('section details section').length === 0"));
    await fixturePage.evalCode("setTimeout(()=>location.reload(),0)");
    await until(async()=> !(await bg.evalCode(getItems)).length);
    console.log("Verified source ranking, focus, row quality and feedback, resolutions, manifest caching, and navigation.");
  } finally {
    for(const ws of sockets) ws.close();
    browser.kill(); server.closeAllConnections(); server.close();
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
