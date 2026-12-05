/* Installed Chrome extension → native messaging host → fresh macOS app → offline files. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const os = require("node:os");
const http = require("node:http");
const {spawn, execFileSync: run} = require("node:child_process");
const {until, cdp} = require("./browser-fixture.cjs");

(async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(),"vh-handoff-"));
  const app = path.join(root, "Video Harbor.app");
  const profile = path.join(root,"profile");
  const data = path.join(root,"queue");
  const db = path.join(data,"queue.sqlite");
  const output = path.join(root,"saved");
  const files = path.join(root,"media");
  const id = "cdmobcemjkogndkbhngnihclkackpkpf";
  const hostDir = path.join(profile,"NativeMessagingHosts");
  fs.mkdirSync(hostDir,{recursive:true});
  for (const dir of [files, data, output]) fs.mkdirSync(dir);
  run("/usr/bin/ditto",["build/Video Harbor.app",app]);
  const res = path.join(app,"Contents/Resources");
  const plist = path.join(app,"Contents/Info.plist");
  const bundleID = "local.videoharbor.fixture." + path.basename(root).toLowerCase();
  run("/usr/bin/plutil",["-replace","CFBundleIdentifier","-string",bundleID,plist]);
  run("/usr/bin/plutil",["-insert","LSEnvironment","-json",JSON.stringify({VIDEO_HARBOR_DATA:data}),plist]);
  run("/usr/bin/codesign",["--force","--sign","-",app]);
  const sql = query => run("/usr/bin/sqlite3",["-cmd",".timeout 5000",db,query],{encoding:"utf8"}).trim();
  // Only configure the destination. The app or bridge must initialize the queue.
  sql("CREATE TABLE preferences(key TEXT PRIMARY KEY,value TEXT NOT NULL); INSERT INTO preferences VALUES('destination','" +
    output.replaceAll("'","''") + "');");
  const ff = (...args)=>run(path.join(res,"bin/ffmpeg"),["-nostdin","-v","error",...args],{cwd:files});
  ff("-f","lavfi","-i","testsrc2=size=160x90:rate=10","-f","lavfi","-i","sine=frequency=440","-t","4",
    "-c:v","libx264","-g","10","-c:a","aac","clip.mp4");
  ff("-i","clip.mp4","-map","0","-c","copy","-f","hls","-hls_time","1","-hls_playlist_type","vod","movie.m3u8");
  ff("-i","clip.mp4","-map","0","-c","copy","-f","dash","-seg_duration","1","movie.mpd");
  let conditional=0, outage=false, hold=true, comparing=false, entryGone=false;
  const probeRequests=[];
  const server=http.createServer((req,resp)=>{
    const name=path.posix.basename(req.url.split("?")[0]);
    const macRequest=req.headers["user-agent"]==="VideoHarbor/0.1";
    if (macRequest) probeRequests.push([name, req.headers.referer, req.headers.cookie, req.headers.range]);
    if(name==="watch") {resp.setHeader("Content-Type","text/html");resp.end('<title>Queue fixture</title><video title="Lecture"></video><video src="/second.mp4" title="Other video"></video>');return;}
    if(name==="entry"){
      if (macRequest && req.headers.referer!==start+"/watch") {resp.writeHead(404);resp.end();return;}
      const followup = comparing && macRequest;
      if (followup && entryGone) {resp.writeHead(410);resp.end();return;}
      const target = followup ? "/clip.mp4?fixture=fresh" : "/clip.mp4?fixture=secret";
      resp.writeHead(302,{Location:target, "Cache-Control":"no-store", "Referrer-Policy":"origin"});resp.end();return;
    }
    const file=path.join(files,name==="second.mp4"?"clip.mp4":name);
    if(!fs.existsSync(file)){resp.writeHead(404);resp.end();return;}
    if(macRequest && name==="clip.mp4" && req.headers.referer!==start+"/"){
      resp.writeHead(404);resp.end();return;
    }
    const serve=()=>{
      const etag='"'+name+'"';
      if(req.headers["if-none-match"]===etag){conditional++;resp.writeHead(304,{ETag:etag});resp.end();return;}
      if(name==="movie1.ts" && !outage){outage=true;resp.writeHead(503);resp.end();return;}
      const mime={mp4:"video/mp4",m3u8:"application/vnd.apple.mpegurl",mpd:"application/dash+xml",ts:"video/mp2t"}[name.split(".").pop()];
      const bytes=fs.readFileSync(file);
      if(req.headers.range==="bytes=0-" && name==="clip.mp4"){
        resp.writeHead(206,{"Content-Type":mime,"Content-Length":bytes.length,
          "Content-Range":`bytes 0-${bytes.length-1}/${bytes.length}`,ETag:etag});
        resp.end(bytes);return;
      }
      resp.writeHead(200,{"Content-Type":mime||"application/octet-stream","Content-Length":bytes.length,ETag:etag});
      resp.end(bytes);
    };
    if(name==="clip.mp4" && macRequest && hold && !comparing){
      const timer=setInterval(()=>{if(!hold){clearInterval(timer);serve();}},50);
      resp.on("close",()=>clearInterval(timer));
    } else serve();
  });
  await new Promise(resolve=>server.listen(0,"127.0.0.1",resolve));
  const start="http://127.0.0.1:"+server.address().port;
  const manifest=path.join(hostDir,"local.videoharbor.bridge.json");
  const install=host=>fs.writeFileSync(manifest,JSON.stringify({name:"local.videoharbor.bridge",description:"Fixture",
    type:"stdio",path:host,allowed_origins:["chrome-extension://"+id+"/"]}));
  install(path.join(root,"absent"));
  const browser=spawn(process.argv[2],["--headless","--no-first-run","--no-default-browser-check","--user-data-dir="+profile,
    "--load-extension="+path.resolve("extension"),"--remote-debugging-port=0",start+"/watch?page=private"],{env:{...process.env,VIDEO_HARBOR_DATA:data},stdio:"ignore"});
  const sockets=[];
  try {
    const portFile=path.join(profile,"DevToolsActivePort");
    await until(()=>fs.existsSync(portFile));
    const port=fs.readFileSync(portFile,"utf8").split("\n")[0];
    const prefix="chrome-extension://"+id;
    const attach=async url=>{
      const target=await until(async()=>(await (await fetch("http://127.0.0.1:"+port+"/json/list")).json()).find(t=>t.url===url));
      const client=await cdp(target.webSocketDebuggerUrl); sockets.push(client.ws); return client.evalCode;
    };
    const page=await attach(start+"/watch?page=private"), bg=await attach(prefix+"/background.js");
    await page('document.querySelector("video").src="/entry"');
    const items=()=>bg("(async()=>{const [tab]=await chrome.tabs.query({active:true});return (await chrome.storage.session.get(String(tab.id)))[tab.id] || []})()");
    const source=await until(async()=>(await items()).find(item=>item.deliveryURL===start+"/clip.mp4?fixture=secret"))
      .catch(async error=>{throw new Error("No redirected media row: " + JSON.stringify(await items()),{cause:error});});
    assert.equal(source.url,start+"/entry");
    assert.equal(source.observation.status,206);
    assert.equal(source.observation.redirects[0].referer,start+"/watch");
    assert.equal(source.observation.referer,start+"/");
    assert.deepEqual(source.observation.redirects.map(hop=>hop.status),[302]);
    assert(!(await items()).some(item=>item.url===source.deliveryURL));
    await page("Promise.all(['/movie.m3u8','/movie.mpd'].map(url=>fetch(url).then(r=>r.text())))");
    await bg('chrome.tabs.create({url:'+JSON.stringify(prefix+"/popup.html")+',active:false})');
    const popup=await attach(prefix+"/popup.html");
    const send=async text=>{
      const row=`[...document.querySelectorAll('section')].find(s=>s.querySelector('strong').textContent===${JSON.stringify(text)} || s.querySelector('small').textContent.startsWith(${JSON.stringify(text)}))`;
      await until(()=>popup(`Boolean(${row})`));
      return popup(`(async()=>{const row=${row};await row.querySelector('.primary').onclick();return row.querySelector('.status').textContent})()`);
    };
    assert.match(await send("Lecture"),/unavailable/);
    install(path.join(res,"engine.py"));
    const compare=()=>popup(`(async()=>{
      const row=[...document.querySelectorAll('section')].find(s=>s.querySelector('strong').textContent==='Lecture');
      await [...row.querySelectorAll('button')].find(b=>b.textContent==='Compare requests').onclick();
      return [...row.querySelectorAll('.status')].map(p=>p.textContent).join(' ');
    })()`);
    comparing=true;
    const diagnostic=await compare();
    assert.match(diagnostic,/Chrome · .*HTTP 302 → .*HTTP 206/);
    assert.match(diagnostic,/Mac GET · .*HTTP 404 · No delivery URL issued/);
    assert.match(diagnostic,/Mac GET with Referer · .*HTTP 302 → .*HTTP 200.*Different delivery URL from Chrome/);
    assert.deepEqual(probeRequests,[
      ["entry",undefined,undefined,undefined],
      ["entry",start+"/watch",undefined,undefined], ["clip.mp4",start+"/",undefined,undefined]
    ]);
    assert(!diagnostic.includes("fixture=fresh"));
    entryGone=true;
    probeRequests.length=0;
    const gone=await compare();
    assert.match(gone,/Mac GET with Referer · .*HTTP 410 · No delivery URL issued/);
    assert(!gone.includes("Different delivery URL"));
    comparing=false;
    const details=await popup(`(()=>{
      const row=[...document.querySelectorAll('section')].find(s=>s.querySelector('strong').textContent==='Lecture');
      [...row.querySelectorAll('button')].find(b=>b.textContent==='Source Details').onclick();
      return row.querySelector('.source-details pre').textContent;
    })()`);
    assert.match(details,/Mac handoff URL · .*\/entry/);
    assert.match(details,/HTTP 302 · .*\/entry\n   Referrer · .*\/watch\n2\. HTTP 206 · .*\/clip\.mp4\?\[redacted\]/);
    assert(!details.includes("fixture=secret"));
    assert(!details.includes("page=private"));
    for(const text of ["Lecture","HLS stream","DASH stream"]) assert.match(await send(text),/Added to queue/);
    assert.match(await send("Lecture"),/Already queued/);
    assert.equal(sql("SELECT count(*) FROM jobs"),"3");
    assert.equal(sql("SELECT url FROM jobs WHERE kind='direct'"),start+"/entry");
    assert.deepEqual(JSON.parse(sql("SELECT referrers FROM direct_request_context")),[
      {endpoint:start+"/entry",referer:start+"/watch"},
      {endpoint:start+"/clip.mp4",referer:start+"/"}
    ]);
    browser.kill();
    hold=false;
    await until(()=>{const failed=sql("SELECT detail FROM jobs WHERE state='Failed'");if(failed) throw Error(failed);
      return sql("SELECT count(*) FROM jobs WHERE state='Complete'")==="3";},600);
    assert(outage && conditional>0,"HLS outage should reuse at least one revalidated segment");
    const direct=sql("SELECT output FROM jobs WHERE kind='direct'");
    assert.deepEqual(fs.readFileSync(direct),fs.readFileSync(path.join(files,"clip.mp4")));
    const trace=sql("SELECT hops FROM direct_attempts");
    const hops=JSON.parse(trace);
    assert.deepEqual(hops.map(hop=>[hop.status,hop.url,hop.refererSent]),[
      [302,start+"/entry",true], [200,start+"/clip.mp4?[redacted]",true]
    ]);
    const commands=hops.map(hop=>JSON.parse(run("/usr/bin/python3",[
      "-c","import json, shlex, sys; print(json.dumps(shlex.split(sys.argv[1])))",hop.curl
    ])));
    assert.deepEqual(commands.map(args=>args[args.indexOf("--url")+1]),[
      start+"/entry",start+"/clip.mp4?fixture=secret"
    ]);
    assert(commands.every(args=>args.includes("Accept-Encoding: identity") &&
      args.includes("User-Agent: VideoHarbor/0.1") && args.includes("Host: "+new URL(start).host) &&
      args.includes("Connection: close") && !args.some(arg=>arg.startsWith("Cookie:"))));
    assert(commands[0].includes("Referer: "+start+"/watch"));
    assert(commands[1].includes("Referer: "+start+"/"));
    for(const outputFile of sql("SELECT output FROM jobs").split("\n")) ff("-i",outputFile,"-map","0:v","-map","0:a","-f","null","-");
    console.log("First run, missing bridge, multi-video selection, duplicate handoff, browser closure and playable MP4/HLS/DASH passed.");
  } finally {
    hold=false;for(const ws of sockets)ws.close(); browser.kill();server.closeAllConnections();server.close();
    const binary=path.join(app,"Contents/MacOS/VideoHarbor");
    for(const line of run("ps",["-axo","pid=,command="],{encoding:"utf8"}).split("\n")){
      const match=line.trim().match(/^(\d+)\s+(.*)$/);
      if(match && match[2]===binary) process.kill(Number(match[1]));
    }
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
